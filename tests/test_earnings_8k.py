"""Earnings press-release labels (research service): exhibit choice, text, parsing, the queue, one label,
the LabelReleases use case with fake ports, the adapters, the script's exit code."""
import dataclasses
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from aether import ai_buildout, bootstrap, earnings_history, ledgers
from aether.services.research import api
from aether.services.research.adapters import ai_labeller, labels_jsonl, sec_edgar
from aether.services.research.domain import earnings as k8
from aether.services.research.domain.earnings import (FETCH_BLOCKED, FETCH_MISSING, FETCH_OK, FETCH_TRANSIENT,
                                                      EarningsEvent, FetchResult, LabelAnswer, LabelRecord,
                                                      ReleaseLabel)

_REPO = Path(__file__).resolve().parent.parent

CROX_ITEMS = [
    {"name": "0001334036-26-000058-index.html", "size": ""},
    {"name": "0001334036-26-000058.txt", "size": "900000"},
    {"name": "crox-20261029.htm", "size": "33369"},
    {"name": "croxq32026-pressrelease.htm", "size": "494994"},
    {"name": "crox-20261029_lab.xml", "size": "21880"},
]
TEXT = "Crocs reports record third quarter revenue. " * 20
OK_ANSWER = '{"results":"beat","guidance":"raised","tone":1}'


def _ev(acc, filed, primary="x.htm"):
    return {"filed": filed, "first_session": filed, "accession": acc, "primary_doc": primary}


def _rec(acc, status, version=k8.PROMPT_VERSION):
    return LabelRecord(accession=acc, status=status, prompt_version=version)


class FakeFilings:
    def __init__(self, index=None, doc=TEXT, blocked=False):
        self.idx = FetchResult({"directory": {"item": CROX_ITEMS}}, FETCH_OK) if index is None else index
        self.doc = doc if isinstance(doc, FetchResult) else FetchResult(doc, FETCH_OK)
        self.is_blocked = blocked
        self.calls = 0

    def blocked(self):
        return self.is_blocked

    def index(self, cik, accession):
        self.calls += 1
        return self.idx

    def document(self, cik, accession, name):
        self.calls += 1
        return self.doc


class FakeLabels:
    def __init__(self, rows=()):
        self.rows = list(rows)

    def read(self):
        return list(self.rows)

    def append(self, record):
        self.rows.append(record)


class FakeLabeller:
    def __init__(self, answer=OK_ANSWER, skipped=None):
        self.answer, self.skipped, self.seen = answer, skipped, []

    def label(self, system, text):
        self.seen.append(text)
        if self.answer is None:
            return LabelAnswer(None, skipped=self.skipped)
        return LabelAnswer(self.answer, provider="groq", model="gpt-oss-120b")


class FakeCalendar:
    def __init__(self, history):
        self.history, self.refreshed = history, 0

    def refresh(self):
        self.refreshed += 1

    def load(self):
        return self.history

    def status(self, history):
        return earnings_history.status(history)


def _app(filings=None, labels=None, labeller=None, history=None):
    return api.LabelReleases(filings or FakeFilings(), labels if labels is not None else FakeLabels(),
                             labeller or FakeLabeller(), FakeCalendar(history or {}), now=lambda: "2026-11-25T18:30:00")


CROX = EarningsEvent("CROX", 1334036, "0001334036-26-000058", "2026-10-29", "2026-10-29", "crox-20261029.htm")


class TestPieces(unittest.TestCase):
    def test_pick_exhibit(self):
        self.assertEqual(k8.pick_exhibit(CROX_ITEMS, "crox-20261029.htm"), "croxq32026-pressrelease.htm")
        items = [{"name": "a-ex991.htm", "size": "100"}, {"name": "results-release.htm", "size": "900"}]
        self.assertEqual(k8.pick_exhibit_ranked(items, "main.htm"), ("a-ex991.htm", 2))   # ex-99 beats a name hint
        self.assertEqual(k8.pick_exhibit_ranked([{"name": "other.htm", "size": "50"}], "main.htm"), ("other.htm", 0))
        self.assertEqual(k8.pick_exhibit([{"name": "main.htm", "size": "5"}], "main.htm"), None)
        self.assertEqual(k8.pick_exhibit([], None), None)

    def test_html_to_text(self):
        t = k8.html_to_text("<html><style>x{}</style><p>Revenue&nbsp;up&amp;away</p><div>Guidance raised</div></html>")
        self.assertEqual(t.splitlines(), ["Revenue up&away", "Guidance raised"])

    def test_parse_label(self):
        self.assertEqual(k8.parse_label('{"results":"beat","guidance":"raised","tone":2}'),
                         ReleaseLabel("beat", "raised", 2))
        self.assertEqual(k8.parse_label('```json\n{"results":"Miss","guidance":"lowered","tone":"-1"}\n```'),
                         ReleaseLabel("miss", "lowered", -1))
        for bad in ('{"results":"great","guidance":"raised","tone":1}', '{"results":"beat","guidance":"up","tone":1}',
                    '{"results":"beat","guidance":"raised","tone":3}', "no json here", None, ""):
            with self.subTest(bad=bad):
                self.assertIsNone(k8.parse_label(bad))

    def test_value_objects_are_frozen_and_rows_keep_their_shape(self):
        with self.assertRaises(dataclasses.FrozenInstanceError):
            CROX.sym = "X"
        row = LabelRecord.start(CROX, "t").to_dict()
        self.assertEqual(list(row), ["sym", "cik", "accession", "filed", "first_session", "prompt_version",
                                     "labeled_at"])           # optional keys only when set
        self.assertEqual(LabelRecord.from_dict({**row, "status": "ok", "unknown": 1}).status, "ok")

    def test_exit_code(self):
        for out, code in (({"stopped": "sec_blocked", "by_status": {}}, 1), ({"stopped": None, "by_status": {}}, 0),
                          ({"stopped": "ai_skipped", "by_status": {"ok": 3}}, 0)):
            with self.subTest(out=out):
                self.assertEqual(k8.exit_code(out), code)


class TestQueue(unittest.TestCase):
    def test_recent_first_then_backfill_and_retry_limit(self):
        hist = {"symbols": {"AAA": {"cik": 1, "events": [_ev("a1", "2026-11-20"), _ev("a2", "2026-11-24"),
                                                          _ev("a3", "2022-03-01"), _ev("a4", "2021-06-01"),
                                                          _ev("a5", "2019-01-01")]},
                            "BBB": {"cik": 2, "events": [_ev("b1", "2021-06-01"), _ev("b2", "2023-01-01")]}}}
        recs = [_rec("a3", "ok"), _rec("b2", "unparsed")] + [_rec("b1", "fetch_failed")] * k8.MAX_TRIES + \
               [_rec("a4", "ok", "v0")]           # another prompt: not done
        got = [e.accession for e in k8.due(hist, recs, "2026-11-25")]
        self.assertEqual(got, ["a2", "a1", "a4", "b2"])      # recent newest first; backfill oldest first; a5 too old
        self.assertIsInstance(k8.due(hist, recs, "2026-11-25")[0], EarningsEvent)

    def test_transient_and_blocked_do_not_use_up_tries(self):
        recs = [_rec("a1", "fetch_transient")] * 5 + [_rec("a2", "fetch_failed")] * k8.MAX_TRIES
        self.assertEqual(k8.progress(recs), (set(), {"a2": k8.MAX_TRIES}))

    def test_transient_failures_go_last_and_stop_at_the_cap(self):
        ev = lambda a, f: {"accession": a, "filed": f, "first_session": f}   # noqa: E731
        hist = {"symbols": {"AAA": {"cik": 1, "events": [ev("t1", "2022-01-05"), ev("u1", "2022-02-05"),
                                                         ev("u2", "2022-03-05"), ev("cap", "2021-06-05")]}}}
        recs = [_rec("t1", "fetch_transient")] + [_rec("cap", "fetch_transient")] * k8.MAX_TRANSIENT
        got = [e.accession for e in k8.due(hist, recs, "2026-11-25")]
        self.assertEqual(got, ["u1", "u2", "t1"])            # untried first (oldest first), then the failing one; cap gone
        self.assertEqual(k8.transient_tries(recs), {"t1": 1, "cap": k8.MAX_TRANSIENT})

    def test_failure_status(self):
        self.assertEqual([k8.failure_status(s) for s in (FETCH_BLOCKED, FETCH_MISSING, FETCH_TRANSIENT)],
                         ["sec_blocked", "fetch_failed", "fetch_transient"])


class TestLabelOne(unittest.TestCase):
    def _one(self, filings=None, labeller=None):
        return _app(filings=filings, labeller=labeller).label_one(CROX)

    def test_ok(self):
        r = self._one()
        self.assertEqual((r.status, r.results, r.guidance, r.tone, r.provider), ("ok", "beat", "raised", 1, "groq"))
        self.assertEqual((r.doc, r.pick_rank), ("croxq32026-pressrelease.htm", 1))
        self.assertEqual(r.prompt_version, k8.PROMPT_VERSION)
        self.assertEqual(r.model, "gpt-oss-120b")

    def test_prompt_has_no_ticker_or_date(self):
        lab = FakeLabeller()
        self._one(labeller=lab)
        self.assertNotIn("CROX", lab.seen[0])
        self.assertNotIn("2026-10-29", lab.seen[0])

    def test_failures_are_records(self):
        miss = lambda s: FetchResult(None, s)   # noqa: E731
        self.assertEqual(self._one(FakeFilings(index=FetchResult({"directory": {"item": []}}, FETCH_OK))).status,
                         "no_exhibit")
        self.assertEqual(self._one(FakeFilings(doc=miss(FETCH_MISSING))).status, "fetch_failed")
        self.assertEqual(self._one(FakeFilings(doc=miss(FETCH_TRANSIENT))).status, "fetch_transient")
        self.assertEqual(self._one(FakeFilings(doc=miss(FETCH_BLOCKED))).status, "sec_blocked")
        r = self._one(FakeFilings(index=miss(FETCH_TRANSIENT)))
        self.assertEqual((r.status, r.detail), ("fetch_transient", "index"))
        self.assertEqual(self._one(FakeFilings(doc="short")).status, "no_exhibit")
        self.assertEqual(self._one(labeller=FakeLabeller(None, "no provider")).status, "ai_skipped")
        self.assertEqual(self._one(labeller=FakeLabeller("I think it beat")).status, "unparsed")

    def test_an_exception_is_a_counted_failure(self):
        class Boom(FakeFilings):
            def index(self, cik, accession):
                raise ValueError("not an accession number")
        self.assertEqual(self._one(Boom()).status, "fetch_failed")

    def test_text_is_cut(self):
        lab = FakeLabeller()
        self._one(FakeFilings(doc="x" * 50000), lab)
        self.assertEqual(len(lab.seen[0]), k8.TEXT_CHARS)


class TestLabelReleases(unittest.TestCase):
    HIST = {"symbols": {"AAA": {"cik": 1, "events": [_ev("0000000001-26-000001", "2026-11-24"),
                                                      _ev("0000000001-26-000002", "2026-11-23"),
                                                      _ev("0000000001-26-000003", "2026-11-22")]}},
            "no_cik": [], "no_reports": [], "fetch_failed": []}

    def _run(self, filings=None, labeller=None, rows=(), max_n=10):
        store = FakeLabels(rows)
        out = _app(filings, store, labeller, self.HIST).run(max_n, today="2026-11-25")
        return out, store.rows[len(rows):]

    def test_ai_skip_stops_and_writes_nothing(self):
        out, rows = self._run(labeller=FakeLabeller(None, "no provider"))
        self.assertEqual((out["written"], out["stopped"], rows), (0, "ai_skipped", []))

    def test_block_stops_before_any_work(self):
        filings = FakeFilings(blocked=True)
        out, rows = self._run(filings)
        self.assertEqual((out["written"], out["stopped"], rows, filings.calls), (0, "sec_blocked", [], 0))

    def test_block_mid_run_stops_and_writes_nothing_for_that_report(self):
        out, rows = self._run(FakeFilings(doc=FetchResult(None, FETCH_BLOCKED)))
        self.assertEqual((out["written"], out["stopped"], rows), (0, "sec_blocked", []))

    def test_labels_are_written_in_order_up_to_max(self):
        out, rows = self._run(max_n=2)
        self.assertEqual((out["written"], out["stopped"], out["due"]), (2, None, 3))
        self.assertEqual([(r.status, r.accession) for r in rows],
                         [("ok", "0000000001-26-000001"), ("ok", "0000000001-26-000002")])

    def test_transient_failures_are_written_and_go_last(self):
        out, rows = self._run(FakeFilings(doc=FetchResult(None, FETCH_TRANSIENT)),
                              rows=[_rec("0000000001-26-000001", "fetch_transient")], max_n=3)
        self.assertEqual([r.accession for r in rows],
                         ["0000000001-26-000002", "0000000001-26-000003", "0000000001-26-000001"])
        self.assertEqual(out["by_status"], {"fetch_transient": 3})

    def test_no_history_is_a_note(self):
        out = _app(history={"symbols": {}}).run(5, today="2026-11-25")
        self.assertEqual(out["labelled"], 0)

    def test_refresh_history(self):
        app = _app(history=self.HIST)
        app.run(0, today="2026-11-25", refresh_history=True)
        self.assertEqual(app._calendar.refreshed, 1)


class TestAdapters(unittest.TestCase):
    def test_sec_adapter_returns_the_status_with_the_data(self):
        src = sec_edgar.SecEdgarFilings()
        acc = "0001334036-26-000058"
        cases = (("ok-data", False, "404", FETCH_OK), (None, False, "404", FETCH_MISSING),
                 (None, False, "5xx", FETCH_TRANSIENT), (None, False, "timeout", FETCH_TRANSIENT),
                 (None, True, "403", FETCH_BLOCKED))
        for data, blocked, last, want in cases:
            with self.subTest(last=last, blocked=blocked), \
                 mock.patch.object(ai_buildout, "filing_document", return_value=data), \
                 mock.patch.object(ai_buildout, "filing_index", return_value=data), \
                 mock.patch.object(ai_buildout, "sec_blocked", return_value=blocked), \
                 mock.patch.object(ai_buildout, "last_fetch_status", return_value=last):
                self.assertEqual(src.document(1, acc, "x.htm"), FetchResult(data, want))
                self.assertEqual(src.index(1, acc), FetchResult(data, want))

    def test_jsonl_store_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = labels_jsonl.JsonlLabelStore(Path(tmp) / "labels.jsonl")
            self.assertEqual(store.read(), [])
            rec = dataclasses.replace(LabelRecord.start(CROX, "t"), status="ok", tone=1, model="m")
            store.append(rec)
            self.assertEqual(store.read(), [rec])
            row = json.loads((Path(tmp) / "labels.jsonl").read_text(encoding="utf-8"))
            self.assertNotIn("detail", row)
            self.assertEqual((row["status"], row["tone"], row["model"]), ("ok", 1, "m"))

    def test_ai_labeller(self):
        lab = ai_labeller.AiStepLabeller()
        with mock.patch.object(ai_labeller.ai_step, "run", return_value=SimpleNamespace(
                text="{}", provider="groq", skipped=None)) as run, \
             mock.patch.object(ai_labeller.ai_client, "configured_providers", return_value={"groq": {"model": "g1"}}):
            self.assertEqual(lab.label("sys", "txt"), LabelAnswer("{}", "groq", "g1"))
        self.assertEqual(run.call_args.kwargs["tier"], "cheap")
        with mock.patch.object(ai_labeller.ai_step, "run", return_value=SimpleNamespace(
                text=None, provider=None, skipped="no provider")):
            self.assertEqual(lab.label("sys", "txt"), LabelAnswer(None, skipped="no provider"))

    def test_bootstrap_uses_the_redirected_labels_file(self):
        app = bootstrap.research_earnings()
        self.assertEqual(app._labels.path, Path(ledgers.EARNINGS_8K_LABELS_FILE))
        self.assertNotIn(str(_REPO / "Data"), str(app._labels.path))


class TestScript(unittest.TestCase):
    def _main(self):
        spec = importlib.util.spec_from_file_location("earnings_8k_labels",
                                                      _REPO / "scripts" / "monitoring" / "earnings_8k_labels.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod.main

    def test_flags_and_exit_code(self):
        main = self._main()
        fake = mock.Mock()
        fake.run.return_value = {"stopped": "sec_blocked", "by_status": {}}
        with mock.patch.object(bootstrap, "research_earnings", return_value=fake), mock.patch("sys.stdout"):
            self.assertEqual(main(["--max", "7", "--refresh-history"]), 1)
        fake.run.assert_called_once_with(7, refresh_history=True)
        fake.run.return_value = {"stopped": None, "by_status": {"ok": 2}}
        with mock.patch.object(bootstrap, "research_earnings", return_value=fake), mock.patch("sys.stdout"):
            self.assertEqual(main([]), 0)


class TestSecHelpers(unittest.TestCase):
    def test_accession_and_name_checks(self):
        with self.assertRaises(ValueError):
            ai_buildout.filing_index(1, "not-an-accession")
        with self.assertRaises(ValueError):
            ai_buildout.filing_document(1, "0001334036-26-000058", "../x.htm")

    def test_history_events_carry_the_accession(self):
        page = {"form": ["8-K"], "items": ["2.02"], "filingDate": ["2026-10-29"],
                "acceptanceDateTime": ["2026-10-29T11:02:04.000Z"], "accessionNumber": ["0001334036-26-000058"],
                "primaryDocument": ["crox-20261029.htm"]}
        ev = earnings_history.events_from_pages([page], ["2026-10-29"])[0]
        self.assertEqual((ev["accession"], ev["primary_doc"]), ("0001334036-26-000058", "crox-20261029.htm"))

    def test_last_fetch_status_records_404_and_5xx(self):
        def resp(code):
            def raise_for_status():
                if code >= 400:
                    raise RuntimeError(f"HTTP {code}")       # what requests does for an error status
            return SimpleNamespace(status_code=code, text="", json=lambda: {}, raise_for_status=raise_for_status)
        with mock.patch.object(ai_buildout, "_http_get", return_value=resp(404)), \
             mock.patch.object(ai_buildout, "_REQUEST_GAP_S", 0):
            ai_buildout._fetch("https://www.sec.gov/x")
        self.assertEqual(ai_buildout.last_fetch_status(), "404")
        with mock.patch.object(ai_buildout, "_http_get", return_value=resp(503)), \
             mock.patch.object(ai_buildout, "_REQUEST_GAP_S", 0), mock.patch.object(ai_buildout, "_RETRIES", 0):
            ai_buildout._fetch("https://www.sec.gov/x")
        self.assertIn(ai_buildout.last_fetch_status(), ("5xx", "error"))   # both read as temporary by the adapter


if __name__ == "__main__":
    unittest.main()
