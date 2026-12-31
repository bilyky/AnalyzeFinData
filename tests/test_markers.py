"""Markers (aether/markers.py): the registry, the history recomputed from bars, the per-fund view, the daily record,
and the web API reader."""
import random
import unittest
from unittest import mock

import data_api
from aether import marker_log, markers

RB = markers.MARKERS["rubber_band"]
DATES = [f"2030-01-{d:02d}" for d in range(1, 12)]
#          0     1     2     3     4     5     6     7     8     9     10
CLOSES = [10.0, 11.0, 10.0, 9.0, 8.0, 8.8, 9.0, 8.0, 7.0, 6.0, 5.0]   # 3rd red at 4 (next +10%); 4 reds at 7-10


class TestRegistry(unittest.TestCase):
    def test_rubber_band_entry(self):
        self.assertEqual((RB.rule, RB.funds, RB.horizon), ("R&D #138", ("SPY", "QQQ"), 1))
        self.assertEqual(set(RB.study), {"SPY", "QQQ"})

    def test_lookback_is_enough_for_the_rule(self):
        # with only `lookback` closes the rule must give the same answer as with the whole series
        for i in range(1, len(CLOSES)):
            whole = RB.detect(CLOSES[:i + 1])
            window = RB.detect(CLOSES[max(0, i - RB.lookback + 1):i + 1])
            self.assertEqual(whole, window, i)


class TestHistory(unittest.TestCase):
    def test_fired_days_and_next_day(self):
        h = markers.history(RB, DATES, CLOSES)
        self.assertEqual([e["date"] for e in h], ["2030-01-05", "2030-01-10"])   # index 4, and 9 (8,7,6 after 9.0)
        self.assertAlmostEqual(h[0]["next_pct"], 10.0)
        self.assertAlmostEqual(h[1]["next_pct"], (5.0 / 6.0 - 1) * 100)

    def test_last_bar_has_no_outcome_yet(self):
        h = markers.history(RB, DATES[:10], CLOSES[:10])
        self.assertIsNone(h[-1]["next_pct"])


class TestView(unittest.TestCase):
    def test_fund_view(self):
        v = markers.fund_view(RB, DATES, CLOSES, {"fired": {"n": 1, "mean": 0.01}})
        self.assertFalse(v["fired_today"])                    # 5 reds in a row at the end: not exactly 3
        self.assertEqual(v["red_streak"], 4)
        self.assertEqual(v["recent"]["fired"]["n"], 2)
        self.assertEqual(v["recent"]["all_days"]["n"], len(CLOSES) - 1)
        self.assertEqual(v["recent_events"][0]["date"], "2030-01-10")   # newest first
        self.assertEqual(v["shadow"]["fired"]["n"], 1)

    def test_view_runs_every_marker_and_fund(self):
        loads = []

        def load(sym):
            loads.append(sym)
            return DATES, CLOSES, CLOSES, CLOSES
        out = markers.view(load, marker_log)
        # rubber band (SPY, QQQ), RSI(2), golden cross, back above 200-day, double bottom
        self.assertEqual(loads, ["SPY", "QQQ", "SPY", "SPY", "SPY", "SPY"])
        self.assertEqual([m["id"] for m in out["markers"]], ["rubber_band", "rsi2", "below_golden_cross",
                                                           "reclaim_200", "double_bottom_w"])
        f = out["markers"][0]["funds"]
        self.assertEqual([x["fund"] for x in f], ["SPY", "QQQ"])
        self.assertIn("+0.38%", f[1]["study"])

    def test_record_today(self):
        data = {"SPY": (DATES[:5], CLOSES[:5]), "QQQ": (DATES, CLOSES)}
        entries, fired = markers.record_today(lambda s: (data[s][0], [], [], data[s][1]), marker_log)
        self.assertEqual([(e["symbol"], e["fired"], e["rule"]) for e in entries],
                         [("SPY", True, "R&D #138"), ("QQQ", False, "R&D #138"),
                          ("SPY", False, "R&D #152 RSI(2)"), ("SPY", False, "R&D #152 golden cross"),
                          ("SPY", False, "owner 2026-12-28 reclaim_200"),
                          ("SPY", False, "owner 2026-12-28 double_bottom_w")])
        self.assertEqual([(m.id, s, d) for m, s, d in fired], [("rubber_band", "SPY", "2030-01-05")])


class TestIndexMarkers(unittest.TestCase):
    """R&D #152's RSI(2) and golden-cross markers (owner 2026-12-26)."""

    def test_registry_entries(self):
        r, g = markers.MARKERS["rsi2"], markers.MARKERS["below_golden_cross"]
        self.assertEqual((r.funds, r.horizon, r.kind), (("SPY",), 3, "event"))
        self.assertEqual((g.funds, g.horizon, g.kind), (("SPY",), 20, "state"))
        self.assertEqual(set(r.study) | set(g.study), {"SPY"})

    def test_owner_markers_are_shadow_event_markers_on_spy(self):
        for mid in ("reclaim_200", "double_bottom_w"):
            m = markers.MARKERS[mid]
            self.assertEqual((m.funds, m.horizon, m.kind, m.status), (("SPY",), 60, "event", "shadow"), mid)

    def test_state_marker_alerts_only_on_the_first_bar(self):
        n = 260
        down = [300.0 - i for i in range(n)]                   # 50-day below 200-day on every late bar
        dates = [f"d{i:03d}" for i in range(n)]
        _e, fired = markers.record_today(lambda s: (dates, [], [], down), marker_log)
        self.assertNotIn("below_golden_cross", [m.id for m, _s, _d in fired])
        rising = [100.0 + i for i in range(n - 1)]             # 50-day above 200-day ...
        crash = rising + [-5000.0]                              # ... until one bar drags the 50-day below
        g = markers.MARKERS["below_golden_cross"]
        self.assertFalse(g.detect(rising))
        self.assertTrue(g.detect(crash))
        _e, fired = markers.record_today(lambda s: (dates, [], [], crash), marker_log)
        self.assertIn("below_golden_cross", [m.id for m, _s, _d in fired])

    def test_event_marker_alerts_on_consecutive_bars(self):
        c = [100.0 + 0.5 * i for i in range(220)]
        c += [c[-1] - 4, c[-1] - 12, c[-1] - 18]           # RSI(2) stays below 5 on the last two bars
        r = markers.MARKERS["rsi2"]
        self.assertTrue(r.detect(c[:-1]) and r.detect(c))
        dates = [f"d{i:03d}" for i in range(len(c))]
        _e, fired = markers.record_today(lambda s: (dates, [], [], c), marker_log)
        self.assertIn("rsi2", [m.id for m, _s, _d in fired])

    def test_lookback_is_enough_for_both(self):
        rng = random.Random(7)
        c = [100.0]
        for _ in range(600):
            c.append(c[-1] * (1 + rng.gauss(0.0004, 0.012)))
        for mid in ("rsi2", "below_golden_cross", "reclaim_200", "double_bottom_w"):
            m = markers.MARKERS[mid]
            for i in range(m.lookback, len(c)):
                self.assertEqual(m.detect(c[:i + 1]), m.detect(c[i - m.lookback + 1:i + 1]), (mid, i))


class TestApi(unittest.TestCase):
    def test_read_markers_uses_the_bars_and_never_raises(self):
        with mock.patch.object(data_api, "_cached", side_effect=lambda k, t, fn: fn()):
            with mock.patch("aether.risk_utils._load_ohlcv_bars", return_value=(DATES, CLOSES, CLOSES, CLOSES)):
                d = data_api.read_markers()
            self.assertEqual(d["markers"][0]["id"], "rubber_band")
            with mock.patch("aether.risk_utils._load_ohlcv_bars", side_effect=OSError("disk")):
                d = data_api.read_markers()
            self.assertEqual(d["markers"], [])
            self.assertIn("disk", d["error"])


if __name__ == "__main__":
    unittest.main()
