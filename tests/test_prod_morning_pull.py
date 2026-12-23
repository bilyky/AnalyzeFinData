"""scripts/sync/prod_morning_pull.py: what to copy, safe extraction, backups, and the token report."""
import io
import json
import os
import shutil
import tarfile
import tempfile
import unittest
from argparse import Namespace
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from scripts.sync import prod_morning_pull as pmp

UTC = ZoneInfo("UTC")


def _tar(files: dict, extra=None) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as t:
        for name, text in files.items():
            data = text.encode("utf-8")
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mtime = 1_800_000_000
            t.addfile(info, io.BytesIO(data))
        for info in extra or []:
            t.addfile(info)
    return buf.getvalue()


class FakeRemote:
    """Stands in for Remote: a manifest plus files served from a dict, no SSH."""

    def __init__(self, bars: dict, files: dict, auth=None, mtime=1_800_000_000):
        self.host, self.bars, self.files, self.auth, self.mtime = "fake", bars, files, auth or {}, mtime
        self.fetched = []

    def manifest(self):
        return {"bars": {n: self.mtime for n in self.bars},
                "files": {r: (self.mtime if r in self.files else None) for r in pmp.REFERENCE_FILES},
                "auth": self.auth}

    def fetch(self, rels, into):
        self.fetched += rels
        src = {**{"Symbol_full/" + n: t for n, t in self.bars.items()}, **self.files}
        raw = _tar({r: src[r] for r in rels if r in src})
        with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as t:
            members = pmp.safe_members(t, set(rels))
            t.extractall(into, members=members, filter="data")
            return [m.name for m in members]


class TestPlan(unittest.TestCase):
    def test_copies_missing_and_clearly_newer_only(self):
        remote = {"A.json": 1000, "B.json": 2000, "C.json": 3000}
        local = {"A.json": 1000, "B.json": 2000 - pmp.MTIME_SLACK_S - 5, "C.json": 3000 - 10}
        self.assertEqual(pmp.plan_bar_updates(remote, {**local, "A.json": 1000}), ["B.json"])
        self.assertEqual(pmp.plan_bar_updates({"D.json": 1}, {}), ["D.json"])

    def test_dev_newer_is_never_overwritten(self):
        self.assertEqual(pmp.plan_bar_updates({"A.json": 1000}, {"A.json": 5000}), [])


class TestSafeMembers(unittest.TestCase):
    def test_only_requested_regular_files(self):
        link = tarfile.TarInfo("Symbol_full/X.json")
        link.type, link.linkname = tarfile.SYMTYPE, "../../secret"
        raw = _tar({"Symbol_full/A.json": "{}", "../evil.json": "{}", "Symbol_full/B.json": "{}"}, [link])
        with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as t:
            names = [m.name for m in pmp.safe_members(
                t, {"Symbol_full/A.json", "Symbol_full/X.json", "../evil.json"})]
        self.assertEqual(names, ["Symbol_full/A.json"])


class TestAuthReport(unittest.TestCase):
    NOW = datetime(2026, 12, 21, 15, 0, tzinfo=UTC)      # 10:00 ET

    def test_today_token_and_chaikin_days(self):
        exp = int(datetime(2026, 12, 24, 9, 33, tzinfo=UTC).timestamp())
        r = pmp.auth_report({"etrade_issued_date_et": "2026-12-21", "chaikin_exp": exp}, self.NOW)
        self.assertTrue(r["etrade_today"])
        self.assertAlmostEqual(r["chaikin_days_left"], 2.77, places=2)
        self.assertIn("RENEW SOON", r["lines"][1])

    def test_stale_or_missing(self):
        r = pmp.auth_report({"etrade_issued_date_et": "2026-12-18"}, self.NOW)
        self.assertFalse(r["etrade_today"])
        self.assertIn("NOT today", r["lines"][0])
        self.assertIn("expiry unknown", r["lines"][1])
        self.assertIn("none found", pmp.auth_report({}, self.NOW)["lines"][0])

    def test_et_date_not_utc_date(self):
        late = datetime(2026, 12, 22, 3, 0, tzinfo=UTC)   # still 12-21 in ET
        self.assertTrue(pmp.auth_report({"etrade_issued_date_et": "2026-12-21"}, late)["etrade_today"])


class TestRun(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.data, self.ohlcv = self.tmp / "Data", self.tmp / "Data" / "Symbol_full"
        self.ohlcv.mkdir(parents=True)
        self.now = datetime(2026, 12, 21, 15, 0, tzinfo=UTC)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _args(self, **kw):
        return Namespace(dry_run=kw.get("dry_run", False), no_bars=kw.get("no_bars", False))

    def test_replaces_older_bar_with_backup_and_keeps_prod_mtime(self):
        old = self.ohlcv / "SPY_daily.json"
        old.write_text('{"old": 1}', encoding="utf-8")
        os.utime(old, (1_700_000_000, 1_700_000_000))
        remote = FakeRemote({"SPY_daily.json": '{"new": 1}'}, {})
        st = pmp.run(self._args(), remote, self.data, self.ohlcv, now=self.now)
        self.assertEqual(json.loads(old.read_text()), {"new": 1})
        self.assertEqual(int(old.stat().st_mtime), 1_800_000_000)
        backups = list((self.data / "Backup").glob("*_prod_pull/Symbol_full/SPY_daily.json"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(json.loads(backups[0].read_text()), {"old": 1})
        self.assertEqual(st["bars"]["copied"], 1)

    def test_invalid_json_from_prod_is_skipped_and_dev_file_kept(self):
        keep = self.ohlcv / "QQQ_daily.json"
        keep.write_text('{"keep": 1}', encoding="utf-8")
        os.utime(keep, (1_700_000_000, 1_700_000_000))
        st = pmp.run(self._args(), FakeRemote({"QQQ_daily.json": "{broken"}, {}), self.data, self.ohlcv, now=self.now)
        self.assertEqual(json.loads(keep.read_text()), {"keep": 1})
        self.assertEqual((st["bars"]["copied"], st["bars"]["skipped_bad"]), (0, 1))

    def test_reference_files_go_to_the_drop_never_into_data(self):
        files = {"position_watch/invest_plan.json": '{"plan": "prod"}', "marker_shadow.jsonl": '{"a": 1}\n'}
        dev_plan = self.data / "position_watch" / "invest_plan.json"
        dev_plan.parent.mkdir(parents=True)
        dev_plan.write_text('{"plan": "dev"}', encoding="utf-8")
        pmp.run(self._args(no_bars=True), FakeRemote({}, files), self.data, self.ohlcv, now=self.now)
        drop = self.data / "prod_copy" / self.now.astimezone().strftime("%Y-%m-%d")
        self.assertEqual(json.loads((drop / "invest_plan_prod.json").read_text()), {"plan": "prod"})
        self.assertTrue((drop / "marker_shadow.jsonl").exists())
        self.assertEqual(json.loads(dev_plan.read_text()), {"plan": "dev"})
        self.assertFalse((self.data / "marker_shadow.jsonl").exists())

    def test_no_token_files_are_ever_requested(self):
        remote = FakeRemote({"SPY_daily.json": "{}"}, {"marker_shadow.jsonl": "{}\n"})
        pmp.run(self._args(), remote, self.data, self.ohlcv, now=self.now)
        self.assertFalse([r for r in remote.fetched if "etrade" in r or "session" in r])
        self.assertFalse((self.data / "etrade_tokens.json").exists())

    def test_dry_run_writes_nothing(self):
        remote = FakeRemote({"SPY_daily.json": "{}"}, {"marker_shadow.jsonl": "{}\n"})
        pmp.run(self._args(dry_run=True), remote, self.data, self.ohlcv, now=self.now)
        self.assertEqual(remote.fetched, [])
        self.assertEqual(list(self.ohlcv.iterdir()), [])
        self.assertFalse((self.data / "prod_pull_status.json").exists())

    def test_status_file_has_no_secret_fields(self):
        remote = FakeRemote({}, {}, auth={"etrade_issued_date_et": "2026-12-21", "chaikin_exp": 1_800_000_000})
        pmp.run(self._args(), remote, self.data, self.ohlcv, now=self.now)
        text = (self.data / "prod_pull_status.json").read_text()
        for word in ("oauth", "jsession", "jwt", "secret"):
            self.assertNotIn(word, text.lower())


if __name__ == "__main__":
    unittest.main()
