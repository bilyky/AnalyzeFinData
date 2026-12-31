"""R&D #156 top-signal study: strategy, signals, breadth and the decision rule on hand-built series."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts", "backtesting"))

import top_signal_study as T


class TestSimulate(unittest.TestCase):
    def test_hold_follows_the_price(self):
        px = [100, 110, 99, 121]
        r = T.simulate(px, set(), 0, 3)
        self.assertAlmostEqual(r["eq"][-1], 1.21)
        self.assertEqual(r["trades"], [])

    def test_sell_then_buy_back_5_percent_lower(self):
        px = [100, 100, 98, 94, 90, 99]
        r = T.simulate(px, {1}, 0, 5)
        # out from day 1 (100) until the first close <= 95 (day 3 at 94), then rides 94 -> 99
        self.assertEqual(r["trades"], [(1, 3)])
        self.assertAlmostEqual(r["eq"][-1], (1 - T.COST / 2) ** 2 * 90 / 94 * 99 / 90)

    def test_buy_back_after_126_sessions_when_no_drop(self):
        px = [100.0] * 2 + [101.0] * 130
        r = T.simulate(px, {1}, 0, 131)
        self.assertEqual(r["trades"], [(1, 1 + T.REBUY_MAX)])

    def test_buy_back_exactly_5_percent_under(self):
        px = [100, 100, 95, 97]
        self.assertEqual(T.simulate(px, {1}, 0, 3)["trades"], [(1, 2)])

    def test_signal_while_out_is_ignored(self):
        px = [100, 100, 99, 98, 97, 96]
        r = T.simulate(px, {1, 3}, 0, 5)
        self.assertEqual(r["trades"], [(1, None)])

    def test_cost_is_charged_once_per_sale_and_buy_back(self):
        px = [100, 100, 94, 94]
        r = T.simulate(px, {1}, 0, 3)
        self.assertAlmostEqual(r["eq"][-1], (1 - T.COST / 2) ** 2)


class TestMetrics(unittest.TestCase):
    def test_max_drawdown(self):
        self.assertAlmostEqual(T.max_drawdown([1, 2, 1, 1.5, 0.5, 3]), -0.75)

    def test_half_returns_split_at_2013(self):
        days = ["2012-12-28", "2012-12-31", "2013-01-02", "2013-01-03"]
        a, b = T.half_returns([1.0, 1.1, 1.21, 1.331], days, 0)
        self.assertAlmostEqual(a, 0.21)
        self.assertAlmostEqual(b, 0.1)
        days2 = ["2012-12-31", "2013-01-01", "2013-01-02"]
        a2, b2 = T.half_returns([1.0, 1.1, 1.21], days2, 0)
        self.assertAlmostEqual(a2, 0.1)


class TestSignals(unittest.TestCase):
    def spy_near_high(self, n=300):
        return [100.0 + 0.01 * i for i in range(n)]

    def test_breadth_div_needs_near_high_low_and_falling_breadth(self):
        spy = self.spy_near_high()
        pct = [70.0] * 300
        i = 299
        pct[i] = 55.0
        self.assertTrue(T.sig_breadth_div(spy, pct, i))
        pct[i] = 60.0
        self.assertFalse(T.sig_breadth_div(spy, pct, i))      # not under 60
        pct[i], pct[i - T.BREADTH_LAG] = 55.0, 60.0
        self.assertFalse(T.sig_breadth_div(spy, pct, i))      # only 5 points lower
        pct[i - T.BREADTH_LAG] = 70.0
        spy2 = spy[:]
        spy2[i] = 0.9 * max(spy)
        self.assertFalse(T.sig_breadth_div(spy2, pct, i))     # SPY 10% under its high

    def test_breadth_div_none_before_history(self):
        self.assertIsNone(T.sig_breadth_div([100.0] * 10, [50.0] * 10, 9))

    def test_new_lows_averages_ten_sessions(self):
        spy = self.spy_near_high()
        nhnl = [0.05] * 300
        for k in range(290, 300):
            nhnl[k] = -0.01
        self.assertTrue(T.sig_new_lows(spy, nhnl, 299))
        nhnl[290] = 0.2
        self.assertFalse(T.sig_new_lows(spy, nhnl, 299))

    def test_vix_spike_needs_jump_from_calm_near_high(self):
        spy = self.spy_near_high()
        vix = [15.0] * 300
        vix[299] = 15.0 * 1.31
        self.assertTrue(T.sig_vix_spike(spy, vix, 299))
        vix[299] = 15.0 * 1.29
        self.assertFalse(T.sig_vix_spike(spy, vix, 299))
        vix2 = [25.0] * 300
        vix2[299] = 25.0 * 1.4
        self.assertFalse(T.sig_vix_spike(spy, vix2, 299))      # no calm close before
        vix[299] = 15.0 * 1.31
        spy2 = spy[:]
        spy2[299] = 0.9 * max(spy)
        self.assertFalse(T.sig_vix_spike(spy2, vix, 299))

    def test_flag123_uses_the_123_rule(self):
        n = 30
        spy = [100.0] * 24 + [99, 98, 97, 96, 95, 94]
        vix = [15.0] * 24 + [16, 17, 18, 19, 20, 22]
        gold = [50.0] * 24 + [49.5, 49.4, 49.3, 49.2, 49.1, 49.0]
        self.assertEqual(T.sig_flag123(spy, vix, gold, n - 1), T.se.classify(spy, vix, gold, None, n - 1) == "flag")
        self.assertIsNone(T.sig_flag123(spy, [None] * n, gold, n - 1))


class TestBreadth(unittest.TestCase):
    def test_counts_above_200_and_new_highs_lows(self):
        days = [f"d{k:04d}" for k in range(260)]
        up = (days, [float(k) for k in range(260)])            # always a new high, above its average
        down = (days, [float(1000 - k) for k in range(260)])   # always a new low, below its average
        short = (days[200:], [1.0] * 60)                       # too short to count
        br = T.breadth(days, {"UP": up, "DOWN": down, "SHORT": short})
        self.assertEqual(br["counted"][259], 2)
        self.assertAlmostEqual(br["pct_above_200"][259], 50.0)
        self.assertAlmostEqual(br["nhnl"][259], 0.0)
        self.assertIsNone(br["pct_above_200"][100])
        br2 = T.breadth(days, {"UP": up})
        self.assertAlmostEqual(br2["nhnl"][259], 1.0)

    def test_align_carries_last_close(self):
        self.assertEqual(T.align(["a", "b", "c", "d"], {"b": 2.0, "d": 4.0}), [None, 2.0, 2.0, 4.0])


class TestDecide(unittest.TestCase):
    hold = {"total": 1.0, "max_dd": -0.50, "halves": (0.3, 0.5)}

    def test_pass_needs_all_three(self):
        sig = {"total": 1.2, "max_dd": -0.40, "halves": (0.4, 0.5)}
        self.assertEqual(T.decide(sig, self.hold, [0.5] * 95 + [2.0] * 5)["verdict"], "TOP_SIGNAL")
        self.assertEqual(T.decide(sig, self.hold, [0.5] * 85 + [2.0] * 15)["verdict"], "NOT_ADOPT")
        self.assertEqual(T.decide({**sig, "max_dd": -0.48}, self.hold, [0.5] * 100)["verdict"], "NOT_ADOPT")
        self.assertEqual(T.decide({**sig, "halves": (0.2, 0.9)}, self.hold, [0.5] * 100)["verdict"], "NOT_ADOPT")

    def test_placebo_is_seeded(self):
        px = [100 + (k % 7) for k in range(200)]
        a = T.placebo_returns(px, list(range(1, 199)), 5, 0, 199, n=20)
        b = T.placebo_returns(px, list(range(1, 199)), 5, 0, 199, n=20)
        self.assertEqual(a, b)


if __name__ == "__main__":
    unittest.main()
