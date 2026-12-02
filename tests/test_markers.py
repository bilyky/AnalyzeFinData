"""Markers (aether/markers.py): the registry, the history recomputed from bars, the per-fund view, the daily record,
and the web API reader."""
import unittest
from unittest import mock

import data_api
from aether import markers, rule_shadow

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
        out = markers.view(load, [], rule_shadow.score_signals)
        self.assertEqual(loads, ["SPY", "QQQ"])
        f = out["markers"][0]["funds"]
        self.assertEqual([x["fund"] for x in f], ["SPY", "QQQ"])
        self.assertIn("+0.38%", f[1]["study"])

    def test_record_today(self):
        data = {"SPY": (DATES[:5], CLOSES[:5]), "QQQ": (DATES, CLOSES)}
        entries, fired = markers.record_today(lambda s: (data[s][0], [], [], data[s][1]), rule_shadow.record_signal)
        self.assertEqual([(e["symbol"], e["fired"], e["rule"]) for e in entries],
                         [("SPY", True, "R&D #138"), ("QQQ", False, "R&D #138")])
        self.assertEqual([(m.id, s, d) for m, s, d in fired], [("rubber_band", "SPY", "2030-01-05")])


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
