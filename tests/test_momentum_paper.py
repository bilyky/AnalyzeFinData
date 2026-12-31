"""R&D #145 momentum top 10 as a paper portfolio: domain rows and summary, use case, adapters, wiring and the CLI."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from aether import bootstrap, ledgers
from aether.services.research.adapters import momentum_replay
from aether.services.research.adapters.momentum_paper_jsonl import JsonlPaperLog
from aether.services.research.adapters.momentum_replay import StudyReplay
from aether.services.research.api import MomentumPaper
from aether.services.research.domain import momentum_paper as mp

D = ["2026-06-17", "2026-06-18", "2026-06-19", "2026-06-22"]


def _replay(days=D, equity=(10000.0, 10100.0, 9900.0, 9800.0)):
    curve = [(d, e, 0.0 if k == 0 else 1500.0) for k, (d, e) in enumerate(zip(days, equity, strict=True))]
    return {"curve": curve,
            "trades": [{"symbol": "AA", "exit_date": days[2], "reason": "stop", "ret_pct": -20.0},
                       {"symbol": "BB", "exit_date": days[2], "reason": "momentum decay", "ret_pct": 3.0}],
            "positions": {"CC": {"qty": 2.123456, "entry": 50.0, "entry_date": days[1], "stop": 40.0, "last": 55.0}},
            "spy": (days, [100.0, 101.0, 102.0, 103.0], [100.5, 101.5, 102.5, 98.0]),
            "lists": {"2026-05-29": ["CC", "AA"]}}


class FakeReplay:
    def __init__(self, r):
        self.r = r
        self.calls = []

    def run(self, start, initial):
        self.calls.append((start, initial))
        return self.r


class MemLog:
    def __init__(self):
        self.rows = []

    def read(self):
        return list(self.rows)

    def append(self, rows):
        self.rows.extend(rows)


class TestSnapshotRows(unittest.TestCase):
    def test_first_record_writes_every_day_as_backfill(self):
        rows = mp.snapshot_rows(_replay(), set(), "2026-06-22", first_record=True)
        self.assertEqual([r["day"] for r in rows], D)
        self.assertTrue(all(r["backfill"] for r in rows))
        self.assertEqual((rows[0]["equity"], rows[1]["cash"]), (10000.0, 8600.0))

    def test_later_record_live_only_for_the_last_day(self):
        rows = mp.snapshot_rows(_replay(), set(D[:2]), "2026-06-22", first_record=False)
        self.assertEqual([(r["day"], r["backfill"]) for r in rows], [(D[2], True), (D[3], False)])

    def test_nothing_new_when_logged(self):
        self.assertEqual(mp.snapshot_rows(_replay(), set(D), "x", first_record=False), [])
        self.assertEqual(mp.snapshot_rows({"curve": []}, set(), "x", first_record=True), [])

    def test_exits_on_their_day_and_book_on_the_last(self):
        rows = mp.snapshot_rows(_replay(), set(), "x", first_record=True)
        self.assertEqual([e["symbol"] for e in rows[2]["exits"]], ["AA", "BB"])
        self.assertEqual(rows[1]["exits"], [])
        self.assertNotIn("positions", rows[2])
        self.assertEqual(rows[3]["positions"], [{"symbol": "CC", "qty": 2.1235, "entry": 50.0,
                                                 "entry_date": D[1], "stop": 40.0, "last": 55.0}])
        self.assertTrue(all(r["start"] == mp.START and r["initial"] == mp.INITIAL for r in rows))


class TestSummary(unittest.TestCase):
    def test_vs_spy_and_game(self):
        r = _replay()
        s = mp.summary(r, r["spy"], game_equity=9905.02)
        self.assertEqual((s["equity"], s["return_pct"], s["spy_return_pct"]), (9800.0, -2.0, -2.0))
        self.assertEqual((s["game_equity"], s["game_return_pct"]), (9905.02, -0.95))
        self.assertEqual((s["trades_closed"], s["stop_exits"], s["winners"], s["open"]), (2, 1, 1, ["CC"]))
        self.assertEqual(s["max_drawdown_pct"], round((9800 / 10100 - 1) * 100, 2))
        self.assertEqual((s["cash"], s["invested"]), (8300.0, 1500.0))

    def test_spy_from_the_first_open_and_no_game(self):
        r = _replay()
        s = mp.summary(r, (D, [0.0, 1, 1, 1], [1.0, 1, 1, 1]))
        self.assertNotIn("spy_return_pct", s)
        self.assertNotIn("game_equity", s)
        self.assertEqual(mp.summary({"curve": []}, ([], [], []))["status"], "no_data")

    def test_max_drawdown(self):
        self.assertEqual(mp.max_drawdown([("a", 100, 0), ("b", 120, 0), ("c", 90, 0), ("d", 130, 0)]), 90 / 120 - 1)
        self.assertEqual(mp.max_drawdown([("a", 100, 0), ("b", 110, 0)]), 0.0)


class TestUseCase(unittest.TestCase):
    def test_record_once_per_day_from_start(self):
        rep, log = FakeReplay(_replay()), MemLog()
        svc = MomentumPaper(rep, log)
        rows, s = svc.record(today="2026-06-22")
        self.assertEqual((len(rows), s["equity"]), (4, 9800.0))
        self.assertEqual(rep.calls[0], (mp.START, mp.INITIAL))
        again, _ = svc.record(today="2026-06-22")
        self.assertEqual((again, len(log.rows)), ([], 4))

    def test_next_day_is_live(self):
        log = MemLog()
        MomentumPaper(FakeReplay(_replay(D[:3], (10000.0, 10100.0, 9900.0))), log).record(today=D[2])
        MomentumPaper(FakeReplay(_replay()), log).record(today=D[3])
        self.assertEqual([(r["day"], r["backfill"]) for r in log.rows][-1], (D[3], False))
        self.assertTrue(all(r["backfill"] for r in log.rows[:3]))

    def test_report(self):
        log = MemLog()
        svc = MomentumPaper(FakeReplay(_replay()), log)
        svc.record(today=D[3])
        rep = svc.report(game_equity=10200.0)
        self.assertEqual((rep["log_rows"], rep["live_rows"], rep["game_return_pct"]), (4, 0, 2.0))
        self.assertEqual(sorted(rep["positions"]), ["CC"])
        self.assertEqual(rep["recent_lists"], {"2026-05-29": ["CC", "AA"]})


class TestAdapters(unittest.TestCase):
    def test_jsonl_log(self):
        with tempfile.TemporaryDirectory() as d:
            log = JsonlPaperLog(Path(d) / "sub" / "p.jsonl")
            self.assertEqual(log.read(), [])
            log.append([])
            self.assertFalse(log.path.exists())
            log.append([{"day": "a"}, {"day": "b"}])
            log.append([{"day": "c"}])
            self.assertEqual([r["day"] for r in log.read()], ["a", "b", "c"])
            log.path.write_text("not json\n", encoding="utf-8")
            self.assertEqual(log.read(), [])

    def test_study_replay_passes_the_study_rules(self):
        days = ["2026-05-29", "2026-06-16", "2026-06-17", "2026-06-18"]
        spy = {"idx": {d: i for i, d in enumerate(days)}, "o": [1.0, 2, 3, 4], "c": [1.5, 2.5, 3.5, 4.5]}
        w = {"bars": {"SPY": spy}, "calendar": days, "sig": "SIG", "profile": "PROF", "excluded": frozenset({"SPY"})}
        ms = mock.Mock(COST_BPS=10.0)
        ms.CFG.system_max_trade_risk_pct = 0.01
        ms.cached_symbols.return_value = ["A"]
        ms.load.return_value = w
        ms.momentum_lists.return_value = {"2026-05-29": ["A"], "2026-06-18": ["A"]}
        ms.panel_from_lists.return_value = "PANEL"
        ms.rank_from_lists.return_value = "RANK"
        pb = mock.Mock()
        pb.simulate.return_value = {"curve": [("2026-06-17", 10.0, 0.0)], "trades": [], "positions": {}}
        with mock.patch.object(momentum_replay, "_study", return_value=(ms, pb)):
            r = StudyReplay().run("2026-06-17", 10_000.0)
        ms.load.assert_called_once_with(["A"], "2026-05-17")
        args, kw = pb.simulate.call_args
        self.assertEqual(args, ("PANEL", w["bars"], ["2026-06-17", "2026-06-18"]))
        self.assertEqual(kw, {"risk_rules": True, "cost_bps": 10.0, "initial": 10_000.0,
                              "excluded": frozenset({"SPY"}), "max_trade_risk_pct": 0.01, "rank": "RANK",
                              "profile_fn": "PROF"})
        self.assertEqual(r["spy"], (days, [1.0, 2, 3, 4], [1.5, 2.5, 3.5, 4.5]))
        self.assertEqual(r["lists"], {"2026-05-29": ["A"]})   # the last bar's pseudo month end is left out
        self.assertEqual(r["curve"], [("2026-06-17", 10.0, 0.0)])

    def test_study_replay_before_start(self):
        days = ["2026-06-10"]
        w = {"bars": {"SPY": {"idx": {days[0]: 0}, "o": [1.0], "c": [1.0]}}, "calendar": days, "sig": {},
             "profile": None, "excluded": frozenset()}
        ms = mock.Mock(COST_BPS=10.0)
        ms.load.return_value = w
        ms.momentum_lists.return_value = {}
        pb = mock.Mock()
        with mock.patch.object(momentum_replay, "_study", return_value=(ms, pb)):
            r = StudyReplay().run("2026-06-17", 10_000.0)
        pb.simulate.assert_not_called()
        self.assertEqual((r["curve"], r["positions"]), ([], {}))

    def test_study_modules_load_lazily(self):
        ms, pb = momentum_replay._study()
        self.assertTrue(hasattr(ms, "momentum_lists") and hasattr(pb, "simulate"))


class TestWiring(unittest.TestCase):
    def test_bootstrap_uses_the_ledger_path_at_call_time(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(ledgers, "MOMENTUM_PAPER_FILE", Path(d) / "m.jsonl"):
            svc = bootstrap.research_momentum_paper()
            self.assertIsInstance(svc, MomentumPaper)
            self.assertEqual(svc._log.path, Path(d) / "m.jsonl")
            self.assertIsInstance(svc._replay, StudyReplay)

    def test_cli_record_and_report(self):
        import io
        import sys
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "monitoring"))
        import momentum_paper as cli
        log = MemLog()
        svc = MomentumPaper(FakeReplay(_replay()), log)
        out = io.StringIO()
        with mock.patch.object(cli.bootstrap, "research_momentum_paper", return_value=svc), \
                mock.patch.object(cli, "game_equity", return_value=9905.02), mock.patch("sys.stdout", out):
            self.assertEqual(cli.main(["--record"]), 0)
            self.assertEqual(cli.main([]), 0)
        first, second = out.getvalue().split("\n}\n", 1)
        self.assertEqual(json.loads(first + "}")["new_rows"], 4)
        self.assertEqual(json.loads(second)["game_return_pct"], -0.95)

    def test_cli_game_equity_is_optional(self):
        import sys
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "monitoring"))
        import momentum_paper as cli
        with mock.patch.object(cli.bootstrap, "bootstrap", side_effect=RuntimeError("no file")), \
                mock.patch("sys.stderr"):
            self.assertIsNone(cli.game_equity())


if __name__ == "__main__":
    unittest.main()
