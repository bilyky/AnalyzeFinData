"""R&D #107 earnings-drift shadow log: detection on recent report sessions, dedupe, the late flag, the use case,
the adapter and the Oracle section."""
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from aether import ledgers
from aether.services.research.adapters.drift_jsonl import JsonlDriftLog
from aether.services.research.domain import drift
from aether.services.research.drift_app import RecordDriftSignals

DAYS = [f"2026-11-{d:02d}" for d in range(1, 29)]        # 28 sessions


def series(closes, vols):
    return {d: {"4. close": str(c), "5. volume": str(v)} for d, c, v in zip(DAYS, closes, vols, strict=True)}


SPY = series([100.0] * 28, [1e6] * 28)


def jump(at, pct=0.08, vol=3.0):
    closes = [50.0] * 28
    for k in range(at, 28):
        closes[k] = 50.0 * (1 + pct)
    vols = [1000.0] * 28
    vols[at] = 1000.0 * vol
    return series(closes, vols)


class FakeCal:
    def __init__(self, sessions):
        self.h = {"symbols": {s: {"events": [{"first_session": d} for d in ds]} for s, ds in sessions.items()}}

    def load(self):
        return self.h


class FakeLog:
    def __init__(self, rows=None):
        self.rows = list(rows or [])

    def read(self):
        return list(self.rows)

    def append(self, rows):
        self.rows.extend(rows)


class TestDomain(unittest.TestCase):
    def test_up_on_a_recent_report_session(self):
        ts = jump(26)
        days = sorted(ts)
        sig = drift.recent_up_signals("X", days, [float(ts[d]["4. close"]) for d in days],
                                      [float(ts[d]["5. volume"]) for d in days], {d: 100.0 for d in days}, {DAYS[26]})
        self.assertEqual(len(sig), 1)
        self.assertEqual(sig[0]["report_session"], DAYS[26])
        self.assertEqual(sig[0]["entry_session"], DAYS[27])
        self.assertAlmostEqual(sig[0]["reaction"], 0.08)

    def test_small_or_thin_moves_and_old_sessions_are_not_signals(self):
        for ts, sess in ((jump(26, pct=0.04), DAYS[26]), (jump(26, vol=1.5), DAYS[26]), (jump(20), DAYS[20])):
            days = sorted(ts)
            self.assertEqual(drift.recent_up_signals("X", days, [float(ts[d]["4. close"]) for d in days],
                                                     [float(ts[d]["5. volume"]) for d in days],
                                                     {d: 100.0 for d in days}, {sess}), [])

    def test_entry_is_none_when_the_report_is_the_last_bar(self):
        ts = jump(27)
        days = sorted(ts)
        sig = drift.recent_up_signals("X", days, [float(ts[d]["4. close"]) for d in days],
                                      [float(ts[d]["5. volume"]) for d in days], {d: 100.0 for d in days}, {DAYS[27]})
        self.assertIsNone(sig[0]["entry_session"])

    def test_new_signals_dedupe_and_late_flag(self):
        a = {"symbol": "A", "report_session": DAYS[26], "entry_session": DAYS[27]}
        b = {"symbol": "B", "report_session": DAYS[27], "entry_session": None}
        out = drift.new_signals([a, b, a], [{"symbol": "C", "report_session": DAYS[1]}], today="2026-11-30")
        self.assertEqual([r["symbol"] for r in out], ["A", "B"])
        self.assertTrue(out[0]["late"])            # its entry close (11-28) passed before 11-30
        self.assertFalse(out[1]["late"])
        self.assertEqual(drift.new_signals([a], out, today="2026-12-01"), [])


class TestUseCase(unittest.TestCase):
    def _run(self, data, sessions, logged=None):
        log = FakeLog(logged)
        out = RecordDriftSignals(lambda s: data.get(s), FakeCal(sessions), log).run("2026-11-28")
        return out, log

    def test_logs_once_and_ignores_sessions_outside_spys_window(self):
        data = {"SPY": SPY, "A": jump(26), "OLD": jump(20), "NOCACHE": None}
        out, log = self._run(data, {"A": [DAYS[26]], "OLD": [DAYS[20]], "NOCACHE": [DAYS[26]]})
        self.assertEqual([r["symbol"] for r in out["new"]], ["A"])
        self.assertEqual(out["checked"], 1)
        self.assertEqual(out["new"][0]["seen_on"], "2026-11-28")
        out2 = RecordDriftSignals(lambda s: data.get(s), FakeCal({"A": [DAYS[26]]}), log).run("2026-11-29")
        self.assertEqual(out2["new"], [])
        self.assertEqual(len(log.rows), 1)

    def test_a_stale_cache_does_not_log_an_old_event(self):
        stale = {d: v for d, v in jump(22).items() if d <= DAYS[24]}     # a real jump, but 4+ sessions old
        out, _ = self._run({"SPY": SPY, "S": stale}, {"S": [DAYS[22]]})
        self.assertEqual(out["new"], [])

    def test_no_spy_raises(self):
        with self.assertRaises(RuntimeError):
            self._run({"A": jump(26)}, {"A": [DAYS[26]]})


class TestAdapter(unittest.TestCase):
    def test_round_trip_and_default_path_is_the_redirected_ledger(self):
        with tempfile.TemporaryDirectory() as td:
            log = JsonlDriftLog(os.path.join(td, "d.jsonl"))
            self.assertEqual(log.read(), [])
            log.append([{"symbol": "A", "report_session": "2026-11-27"}])
            log.append([])
            self.assertEqual(log.read(), [{"symbol": "A", "report_session": "2026-11-27"}])
        self.assertEqual(JsonlDriftLog().path, ledgers.DRIFT_SHADOW_FILE)
        self.assertNotIn(os.path.join("AnalyzeFinData", "Data"), str(ledgers.DRIFT_SHADOW_FILE).replace("_wt_", "x"))


class TestOracleSection(unittest.TestCase):
    def test_lists_new_signals_and_never_raises(self):
        import aether_oracle as ao
        row = {"symbol": "A<b>", "report_session": "2026-11-27", "reaction": 0.081, "vol_ratio": 3.2, "late": True}
        fake = mock.Mock()
        fake.run.return_value = {"checked": 5, "new": [row]}
        with mock.patch("aether.bootstrap.research_drift", return_value=fake):
            out = ao.drift_shadow_section()
        self.assertIn("A&lt;b&gt;", out)
        self.assertIn("+8.1% vs SPY", out)
        self.assertIn("seen late", out)
        fake.run.return_value = {"checked": 5, "new": []}
        with mock.patch("aether.bootstrap.research_drift", return_value=fake):
            self.assertEqual(ao.drift_shadow_section(), "")
        fake.run.side_effect = RuntimeError("no SPY bars")
        with mock.patch("aether.bootstrap.research_drift", return_value=fake):
            self.assertEqual(ao.drift_shadow_section(), "")


if __name__ == "__main__":
    unittest.main()
