"""R&D #131 ride the recovery: signal, the synthetic 3x series, the three exits, one trade at a time, the test."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts", "backtesting"))
import ride_recovery_study as rr  # noqa: E402

DAYS = [f"2010-{1 + i // 28:02d}-{1 + i % 28:02d}" for i in range(200)]


class TestSignal(unittest.TestCase):
    def test_needs_detector_and_close_above_prior_high(self):
        closes = [10, 11, 10.5, 12, 12.5]
        highs = [10.5, 11.5, 11.0, 12.2, 13.0]
        fire = {DAYS[1], DAYS[3], DAYS[4]}
        score = lambda ts, d: (1.0, ["RBR"]) if d in fire else (0.0, [])   # noqa: E731
        # t=1: 11 > 10.5 and fires; t=3: 12 > 11.0 and fires; t=4: 12.5 > 12.2 and fires; t=2 doesn't fire
        self.assertEqual(rr.signals({}, DAYS[:5], closes, highs, score=score), [1, 3, 4])
        self.assertEqual(rr.signals({}, DAYS[:5], [10, 10, 10, 10, 10], highs, score=score), [])

    def test_gap_cohort_only_when_asked(self):
        score = lambda ts, d: (0.0, ["RBR(gap,watch)"])                    # noqa: E731
        self.assertEqual(rr.signals({}, DAYS[:3], [1, 2, 3], [1, 1.5, 2.5], score=score), [])
        self.assertEqual(rr.signals({}, DAYS[:3], [1, 2, 3], [1, 1.5, 2.5], score=score, include_gap=True), [1, 2])


class TestSeries(unittest.TestCase):
    def test_synthetic_3x(self):
        s = rr.synthetic_3x([100.0, 110.0, 99.0])
        self.assertAlmostEqual(s[1], 100 * (1 + 0.30 - rr.FEE_3X))
        self.assertAlmostEqual(s[2], s[1] * (1 + 3 * (99 / 110 - 1) - rr.FEE_3X))


class TestExits(unittest.TestCase):
    def test_fixed_exit_and_stop(self):
        px = [100, 101, 102, 103, 104, 105, 106]
        r, k = rr.run_exit("E1_fixed", px, px, 0)
        self.assertEqual(k, 5)
        self.assertAlmostEqual(r, 0.05)
        px = [100, 95, 89, 120, 120, 120, 120]
        r, k = rr.run_exit("E1_fixed", px, px, 0)
        self.assertEqual(k, 2)
        self.assertAlmostEqual(r, -0.11)

    def test_top_exit_on_qqq_below_its_10_day_average(self):
        qqq = [100.0] * 10 + [110, 112, 114, 116, 105, 120]            # index 14: 105 < 10-day avg
        px = [float(x) for x in qqq]
        r, k = rr.run_exit("E2_top", px, qqq, 10)
        self.assertEqual(k, 14)
        self.assertAlmostEqual(r, 105 / 110 - 1)

    def test_trailing_exit_follows_the_peak(self):
        px = [100, 110, 120, 111, 109, 130]                           # peak 120 -> exit at 110.4 or below
        r, k = rr.run_exit("E3_trailing", px, px, 0)
        self.assertEqual(k, 4)
        self.assertAlmostEqual(r, 0.09)

    def test_data_ending_first_returns_none(self):
        self.assertIsNone(rr.run_exit("E1_fixed", [100, 101], [100, 101], 0))

    def test_one_trade_at_a_time(self):
        px = [100.0 + i for i in range(30)]
        tr = rr.trades("E1_fixed", px, px, [0, 2, 5, 6, 12])
        self.assertEqual([t for t, _r, _k in tr], [0, 6, 12])        # 2 and 5 fall inside the first trade


class TestVerdict(unittest.TestCase):
    def test_half_test_and_edge(self):
        days = ["2005-01-03"] * 3 + ["2015-01-05"] * 3
        tr = [(0, 0.05, 1), (1, 0.06, 2), (2, 0.07, 3), (3, 0.04, 4), (4, 0.05, 5), (5, 0.06, 6)]
        test = rr.half_test(tr, days, {"1999-2012": 0.01, "2013-on": 0.0})
        self.assertEqual(test["1999-2012"]["trades"], 3)
        self.assertAlmostEqual(test["1999-2012"]["excess_mean_pct"], 5.0)
        self.assertTrue(rr.edge(test))
        self.assertFalse(rr.edge({"a": {"t": 3.0, "excess_mean_pct": 1}, "b": {"t": 1.5, "excess_mean_pct": 1}}))
        self.assertFalse(rr.edge({"a": {"t": None, "excess_mean_pct": None}, "b": {"t": 3, "excess_mean_pct": 1}}))

    def test_describe_drawdown(self):
        d = rr.describe([(0, 0.10, 1), (2, -0.20, 3), (4, 0.05, 5)], ["2024-01-01"] * 6)
        self.assertAlmostEqual(d["max_drawdown_pct"], -20.0)
        self.assertEqual(d["trades"], 3)


if __name__ == "__main__":
    unittest.main()
