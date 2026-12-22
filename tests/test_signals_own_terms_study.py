"""Tests for scripts/backtesting/signals_own_terms_study.py (R&D #152): each signal's own rule, the Connors trade
loop and its control, the long-horizon spacing, the golden-cross lag and the verdicts."""
import os
import sys
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "scripts", "backtesting")))
import signals_own_terms_study as s  # noqa: E402


class TestRsi(unittest.TestCase):
    def test_wilder_rsi(self):
        c = [10, 11, 12, 11, 10, 11]
        r = s.wilder_rsi(c, 2)
        self.assertIsNone(r[1])
        self.assertEqual(r[2], 100.0)                       # two gains, no loss
        # i=3: ag=(1*1+0)/2=0.5, al=(0*1+1)/2=0.5 -> 50
        self.assertAlmostEqual(r[3], 50.0)
        # i=4: ag=0.25, al=0.75 -> 25
        self.assertAlmostEqual(r[4], 25.0)


    def test_wilder_rsi_n3(self):
        c = [10, 11, 12, 13, 12]
        r = s.wilder_rsi(c, 3)
        self.assertEqual(r[3], 100.0)
        # i=4: ag=(1*2+0)/3=2/3, al=(0*2+1)/3=1/3 -> 100-100/(1+2)=66.67
        self.assertAlmostEqual(r[4], 100 - 100 / 3)


class TestTom(unittest.TestCase):
    def test_windows(self):
        days = ["2020-01-29", "2020-01-30", "2020-01-31", "2020-02-03", "2020-02-04", "2020-02-05", "2020-02-06"]
        self.assertEqual(s.tom_windows(days), [(1, 5)])     # 2nd-last Jan session -> 3rd Feb session

    def test_third_session_must_be_same_month(self):
        days = ["2020-01-30", "2020-01-31", "2020-02-03", "2020-02-04", "2020-03-02", "2020-03-03"]
        self.assertNotIn((0, 4), s.tom_windows(days))      # Feb has only 2 sessions here

    def test_needs_three_sessions(self):
        days = ["2020-01-30", "2020-01-31", "2020-02-03", "2020-02-04"]
        self.assertEqual(s.tom_windows(days), [])


class TestConnors(unittest.TestCase):
    def test_trade_loop(self):
        c = [10, 10, 9, 9, 12, 8, 13]
        rsi = [None, 50, 3, 3, 90, 2, 90]
        m200 = [5] * 7
        m5 = [100, 100, 100, 100, 11, 100, 12]
        self.assertEqual(s.connors_trades(c, rsi, m200, m5), [(2, 4), (5, 6)])   # no re-entry on 3 while in trade

    def test_needs_above_200(self):
        c = [10, 9, 12]
        self.assertEqual(s.connors_trades(c, [None, 3, 90], [None, 9.5, 5], [100, 100, 11]), [])

    def test_cut(self):
        c = [10, 9, 12]
        self.assertEqual(s.connors_trades(c, [None, 7, 90], [5, 5, 5], [100, 100, 11], 5.0), [])
        self.assertEqual(s.connors_trades(c, [None, 7, 90], [5, 5, 5], [100, 100, 11], 10.0), [(1, 2)])

    def test_random_control_holds(self):
        c = [100.0 * 1.01 ** i for i in range(50)]
        means = s.random_control(c, list(range(10)), [3, 3], n=5)
        for m in means:
            self.assertAlmostEqual(m, 1.01 ** 3 - 1)


class TestPatterns(unittest.TestCase):
    def test_td9_perfected(self):
        c = [100.0] * 4 + [99 - i for i in range(9)]
        lo = [x - 1 for x in c]
        r = s.td9_perfected(c, lo)
        self.assertEqual([t for t, x in enumerate(r) if x], [12])
        lo2 = list(lo)
        lo2[11], lo2[12] = 95.0, 95.0                       # bars 8/9 lows above bars 6/7 lows -> not perfected
        lo2[9], lo2[10] = 80.0, 80.0
        self.assertFalse(any(s.td9_perfected(c, lo2)))

    def hammer_series(self, confirm_close):
        n = 14
        c = [110.0 - i for i in range(n)]                    # decline
        o, h, lo = list(c), [x + 0.5 for x in c], [x - 0.5 for x in c]
        k = 12
        o[k], c[k], h[k], lo[k] = 98.0, 98.2, 98.21, 96.0   # body 0.2, lower 2.0, upper 0.01
        c[13] = confirm_close
        return o, h, lo, c

    def test_hammer_confirmed(self):
        self.assertTrue(s.hammer_confirmed(*self.hammer_series(99.0))[13])
        self.assertFalse(s.hammer_confirmed(*self.hammer_series(98.0))[13])   # no higher close

    def test_hammer_needs_decline(self):
        o, h, lo, c = self.hammer_series(99.0)
        c[2] = 90.0                                          # close 10 sessions before the hammer below it
        self.assertFalse(s.hammer_confirmed(o, h, lo, c)[13])

    def test_hammer_upper_shadow(self):
        o, h, lo, c = self.hammer_series(99.0)
        h[12] = 98.6                                         # upper 0.4 > 10% of range 2.6
        self.assertFalse(s.hammer_confirmed(o, h, lo, c)[13])


class TestLong(unittest.TestCase):
    def test_spacing_and_excess(self):
        days = [f"{2000 + i // 300}-01-01" for i in range(1500)]
        c = [100.0 + i for i in range(1500)]
        r = s.long_test([10, 20, 300], days, c, "2000-01-01", "2099-12-31", h=252, gap=252)
        self.assertEqual(r["n"], 2)                          # 20 is within 252 sessions of 10

    def test_midterm_entries(self):
        days = ["2022-09-30", "2022-10-03", "2022-10-04", "2024-10-01", "2026-09-30", "2026-10-01"]
        self.assertEqual(s.midterm_entries(days), [1, 5])


class TestGolden(unittest.TestCase):
    def test_lagged_and_cash(self):
        c = [100.0] * 250 + [110.0, 121.0]
        strat, bh = s.golden_curve(c, 0, len(c) - 1)
        self.assertEqual(len(strat), len(bh))
        self.assertAlmostEqual(bh[-2], 0.10)
        self.assertEqual(strat[-2], 0.0)                     # 50 == 200 at the prior close: not in
        self.assertGreater(strat[-1], 0)                     # in after the jump day's close

    def test_curve_stats(self):
        st = s.curve_stats([0.1, -0.5, 0.0])
        self.assertAlmostEqual(st["max_dd_pct"], -50.0)

    def test_golden_verdict(self):
        b = {"max_dd_pct": -50.0, "sharpe": 0.5}
        self.assertEqual(s.golden_verdict({"max_dd_pct": -40.0, "sharpe": 0.5}, b), "WORKS")
        self.assertEqual(s.golden_verdict({"max_dd_pct": -40.1, "sharpe": 0.6}, b), "NOT_SHOWN")
        self.assertEqual(s.golden_verdict({"max_dd_pct": -30.0, "sharpe": 0.49}, b), "NOT_SHOWN")


class TestVerdicts(unittest.TestCase):
    def test_bh_not_plain_cut(self):
        res = {k: {"n": 40, "p": p, "mean_ex_pct": 1.0} for k, p in
               (("A", 0.04), ("B", 0.5), ("C", 0.6), ("TD9_", 0.7))}
        kinds = {k: 30 for k in res}
        self.assertEqual(s.verdicts(res, kinds)["A"], "NOT_SHOWN")   # 0.04 > 1/4 x 0.05

    def test_rules(self):
        res = {"A": {"n": 40, "p": 0.001, "mean_ex_pct": 1.0},
               "B": {"n": 40, "p": 0.001, "mean_ex_pct": -1.0},
               "C": {"n": 5, "p": 0.001, "mean_ex_pct": 1.0},
               "TD9": {"n": 40, "p": 0.001, "hit": 0.7, "base": 0.6},
               "HAMMER": {"n": 40, "p": 0.4, "hit": 0.7, "base": 0.6}}
        kinds = {"A": 30, "B": 30, "C": 10, "TD9": 30, "HAMMER": 30}
        v = s.verdicts(res, kinds)
        self.assertEqual(v, {"A": "WORKS", "B": "NOT_SHOWN", "C": "TOO_FEW", "TD9": "WORKS", "HAMMER": "NOT_SHOWN"})


if __name__ == "__main__":
    unittest.main()
