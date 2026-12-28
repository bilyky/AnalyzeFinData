"""R&D #145 momentum top 10 in shadow: domain rule, use case, adapters, wiring and the Oracle note."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from aether import bootstrap, ledgers, risk_utils
from aether.services.research.adapters.momentum_jsonl import JsonlMomentumLog
from aether.services.research.adapters.ohlcv_bars import CachedBars
from aether.services.research.api import MomentumList, MomentumShadow, Pick
from aether.services.research.domain import momentum as m


def _days(n, start="2025-01-02"):
    """n consecutive weekday ISO dates from start."""
    import datetime
    d = datetime.date.fromisoformat(start)
    out = []
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d += datetime.timedelta(days=1)
    return out


class TestSignal(unittest.TestCase):
    def test_skip_month_and_short_history(self):
        c = [100.0] * 300
        self.assertIsNone(m.signal(c[:m.LOOKBACK]))
        c2 = list(c)
        c2[-1 - m.SKIP] = 130.0           # 21 sessions before the last close: counts
        for k in range(len(c2) - m.SKIP, len(c2)):
            c2[k] = 500.0                 # the skipped month: does not count
        mom, vol = m.signal(c2)
        self.assertAlmostEqual(mom, 0.3)
        self.assertGreater(vol, 0)

    def test_last_complete_month_end(self):
        self.assertEqual(m.last_complete_month_end(["2026-11-27", "2026-11-30", "2026-12-01", "2026-12-02"]),
                         "2026-11-30")
        self.assertIsNone(m.last_complete_month_end(["2026-12-01", "2026-12-02"]))
        self.assertIsNone(m.last_complete_month_end([]))


class TestBuildList(unittest.TestCase):
    def setUp(self):
        self.days = _days(340)            # 59 bars after as_of: longer than the skipped month, so a look-ahead shows
        self.as_of = self.days[280]

    def _bars(self, growth, tail=1.0):
        c = [100.0 * (1 + growth) ** (k / 340) for k in range(340)]
        c = c[:281] + [x * tail for x in c[281:]]
        return (self.days, c)

    def test_top_by_momentum_and_no_future_bars(self):
        bars = {f"S{k:02d}": self._bars(k / 10) for k in range(15)}
        bars["LATE"] = self._bars(-0.5, tail=100.0)      # only its future soars: must rank by the past
        lst = m.build_list(self.as_of, bars, "2026-12-21")
        self.assertEqual([p.symbol for p in lst.picks], [f"S{k:02d}" for k in range(14, 4, -1)])
        self.assertEqual(len(lst.picks), m.TOP)
        self.assertEqual(lst.universe, 16)
        self.assertNotIn("LATE", [p.symbol for p in lst.picks])

    def test_needs_a_bar_on_as_of(self):
        d, c = self._bars(5.0)
        gap = ([x for x in d if x != self.as_of], [v for x, v in zip(d, c, strict=True) if x != self.as_of])
        lst = m.build_list(self.as_of, {"GAP": gap, "OK": self._bars(0.1)}, "x")
        self.assertEqual([p.symbol for p in lst.picks], ["OK"])

    def test_roundtrip(self):
        lst = m.build_list(self.as_of, {"A": self._bars(0.2)}, "2026-12-21")
        self.assertEqual(MomentumList.from_dict(json.loads(json.dumps(lst.to_dict()))).picks[0].symbol, "A")
        self.assertEqual(lst.rule, "R&D #145")


class TestScore(unittest.TestCase):
    def test_excess_vs_spy_and_pending(self):
        days = _days(40)
        spy = (days, [100.0 + k for k in range(40)])                       # +20% from day 0 to day 20
        bars = {"A": (days, [50.0 * (1.5 if k >= 20 else 1.0) for k in range(40)]),   # +50%
                "B": (days[:10], [10.0] * 10)}                               # no exit bar: left out
        done = MomentumList(days[0], "x", 2, (Pick("A", 0.1, 3.0, 50.0), Pick("B", 0.1, 3.0, 10.0)))
        pend = MomentumList(days[30], "x", 2, (Pick("A", 0.1, 3.0, 50.0),))
        sc = m.score([done, pend], bars, spy)
        self.assertEqual(sc["lists"][0]["n"], 1)
        self.assertAlmostEqual(sc["lists"][0]["mean_excess"], 30.0)
        self.assertEqual(sc["lists"][1]["status"], "pending")
        self.assertEqual(sc["scored"], 1)
        self.assertEqual(sc["share_beating_spy"], 1.0)


class TestReview(unittest.TestCase):
    def _card(self, xs):
        return {"lists": [{"mean_excess": x} for x in xs] + [{"status": "pending"}]}

    def test_statuses(self):
        self.assertEqual(m.review(self._card([5.0] * 5))["status"], "WAIT")
        self.assertEqual(m.review(self._card([5.0] * 6))["status"], "GREEN")
        amber = m.review(self._card([5.0] * 6 + [-2.0] * 6))
        self.assertEqual(amber["status"], "AMBER")                  # 6-list mean -2.0 < -1.40, 12-list +1.5 fine
        self.assertAlmostEqual(amber["mean_last_6"], -2.0)
        self.assertEqual(m.review(self._card([5.0] * 7 + [-1.0] * 5))["status"], "GREEN")    # 6-list mean 0.0
        red = m.review(self._card([0.5] * 6 + [-1.0] * 6))         # 12-list mean -0.25 < -0.06
        self.assertEqual(red["status"], "RED")
        self.assertEqual(m.review(self._card([-0.2] * 6))["status"], "GREEN")   # 6-list -0.2 is above amber

    def test_red_before_amber_and_eligibility(self):
        rv = m.review(self._card([-3.0] * 12))
        self.assertEqual(rv["status"], "RED")
        self.assertFalse(rv["eligible_for_owner_review"])
        self.assertFalse(m.review(self._card([5.0] * 11))["eligible_for_owner_review"])    # needs 12 lists
        self.assertTrue(m.review(self._card([0.6] * 12))["eligible_for_owner_review"])     # at the bar
        self.assertFalse(m.review(self._card([0.59] * 12))["eligible_for_owner_review"])


class _FakeBars:
    def __init__(self, bars):
        self.b = bars
        self.reads = 0

    def symbols(self):
        return sorted(s for s in self.b if s != "SPY")

    def bars(self, s):
        self.reads += 1
        return self.b.get(s, ([], []))


class _FakeLog:
    def __init__(self):
        self.rows = []

    def read(self):
        return list(self.rows)

    def append(self, e):
        self.rows.append(e)


class TestUseCase(unittest.TestCase):
    def setUp(self):
        self.days = _days(300, "2025-11-03")
        c = [100.0 * 1.001 ** k for k in range(300)]
        self.bars = {"SPY": (self.days, c), "A": (self.days, c), "B": (self.days, [x * 0.99 for x in c])}

    def test_records_once_per_month(self):
        log = _FakeLog()
        svc = MomentumShadow(_FakeBars(self.bars), log)
        lst, st = svc.record("2026-12-21")
        self.assertEqual(st, "recorded")
        self.assertEqual(lst.as_of, m.last_complete_month_end(self.days))
        fb = _FakeBars(self.bars)
        _lst, st2 = MomentumShadow(fb, log).record("2026-12-22")
        self.assertEqual(st2, "already_recorded")
        self.assertEqual(len(log.rows), 1)
        self.assertEqual(fb.reads, 1)          # only SPY read on a day with nothing to do

    def test_nothing_to_record(self):
        log = _FakeLog()
        self.assertEqual(MomentumShadow(_FakeBars({"SPY": (["2026-12-01"], [1.0])}), log).record()[1],
                         "no_complete_month")
        short = {"SPY": self.bars["SPY"], "A": (self.days[-50:], [1.0] * 50)}
        self.assertEqual(MomentumShadow(_FakeBars(short), log).record()[1], "no_eligible_symbols")
        self.assertEqual(log.rows, [])


class TestAdapters(unittest.TestCase):
    def test_jsonl_log_roundtrip_and_bad_file(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "momentum_shadow.jsonl"
            log = JsonlMomentumLog(p)
            self.assertEqual(log.read(), [])
            log.append(MomentumList("2026-11-30", "2026-12-01", 5, (Pick("A", 0.5, 4.0, 10.0),)))
            self.assertEqual(log.read()[0].picks[0].symbol, "A")
            p.write_text("not json\n", encoding="utf-8")
            self.assertEqual(log.read(), [])

    def test_cached_bars_universe_and_split_adjusted_closes(self):
        with tempfile.TemporaryDirectory() as d:
            def write(sym, closes):
                days = _days(len(closes))
                ts = {day: {"1. open": str(c), "2. high": str(c), "3. low": str(c), "4. close": str(c),
                            "5. volume": "1000"} for day, c in zip(days, closes, strict=True)}
                (Path(d) / f"{sym}_daily.json").write_text(json.dumps({"Time Series (Daily)": ts}), encoding="utf-8")
            for s in ("SPY", "AAA", "MGPI", "TQQQ"):
                write(s, [10.0] * 30)
            write("SPLT", [100.0] * 20 + [50.0] * 20)        # a 2-for-1 split: adjusted, not a -50% move
            with mock.patch.object(risk_utils, "OHLCV_DIR", Path(d)):
                cb = CachedBars()
                syms = cb.symbols()
                _d, c = cb.bars("SPLT")
            self.assertIn("AAA", syms)
            self.assertIn("SPLT", syms)
            for gone in ("SPY", "MGPI"):
                self.assertNotIn(gone, syms)
            self.assertAlmostEqual(c[0], c[-1])


class TestWiring(unittest.TestCase):
    def test_bootstrap_uses_the_redirected_ledger_file(self):
        svc = bootstrap.research_momentum()
        self.assertEqual(Path(svc._log.path), Path(ledgers.MOMENTUM_SHADOW_FILE))
        self.assertNotEqual(Path(ledgers.MOMENTUM_SHADOW_FILE).parent.name, "Data")   # the harness redirect holds

    def test_oracle_note_only_when_recorded_and_never_raises(self):
        import aether_oracle
        lst = MomentumList("2026-11-30", "2026-12-01", 500, (Pick("NVDA", 1.2, 3.0, 100.0), Pick("A&B", 1.0, 3.0, 5.0)))
        fake = mock.Mock()
        fake.record.return_value = (lst, "recorded")
        fake.scorecard.return_value = {"review": m.review({"lists": []})}
        with mock.patch.object(aether_oracle.bootstrap, "research_momentum", return_value=fake):
            note = aether_oracle.momentum_shadow_section()
        self.assertIn("NVDA", note)
        self.assertIn("A&amp;B", note)
        self.assertIn("review starts at 6", note)
        fake.scorecard.return_value = {"review": m.review({"lists": [{"mean_excess": -2.0}] * 6})}
        with mock.patch.object(aether_oracle.bootstrap, "research_momentum", return_value=fake):
            note = aether_oracle.momentum_shadow_section()
        self.assertIn("<b>AMBER</b>", note)
        self.assertIn("last 6 lists -2.0", note)
        for status in ("already_recorded", "no_complete_month", "no_eligible_symbols"):
            fake.record.return_value = (None, status)
            with mock.patch.object(aether_oracle.bootstrap, "research_momentum", return_value=fake), \
                    mock.patch.object(aether_oracle._oracle_log, "warning") as warn:
                self.assertEqual(aether_oracle.momentum_shadow_section(), "")
            warn.assert_not_called()
        with mock.patch.object(aether_oracle.bootstrap, "research_momentum", side_effect=RuntimeError("boom")):
            self.assertEqual(aether_oracle.momentum_shadow_section(), "")


if __name__ == "__main__":
    unittest.main()
