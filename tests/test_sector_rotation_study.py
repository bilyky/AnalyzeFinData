"""R&D #157 sector rotation: picking, the monthly run, metrics and the decision rule on hand-built series."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts", "backtesting"))

import sector_rotation_study as S


def days_n(n, start_month=1):
    """n trading-day labels, 21 per month, starting 2000-01."""
    out = []
    for k in range(n):
        m = start_month - 1 + k // 21
        out.append(f"{2000 + m // 12}-{m % 12 + 1:02d}-{k % 21 + 1:02d}")
    return out


class TestPick(unittest.TestCase):
    def test_top_by_12_1_momentum_with_skip(self):
        n = 300
        prices = {
            "A": [100 + 0.5 * k for k in range(n)],          # strongest
            "B": [100 + 0.3 * k for k in range(n)],
            "C": [100 + 0.1 * k for k in range(n)],
            "D": [100 - 0.05 * k for k in range(n)],         # falling
        }
        self.assertEqual(sorted(S.pick(prices, 299, top=2)), ["A", "B"])
        w = S.pick(prices, 299, top=2)
        self.assertAlmostEqual(w["A"], 0.5)

    def test_skip_ignores_the_last_month(self):
        n = 300
        a = [100.0] * n
        b = [100.0] * n
        for k in range(n - 21, n):        # A jumps only in the skipped last month
            a[k] = 200.0
        for k in range(n - 252, n - 21):  # B rose during the counted window
            b[k] = 100 + 50 * (k - (n - 252)) / 231   # +50% over the counted window
        b[n - 21:] = [b[n - 22]] * 21
        self.assertEqual(list(S.pick({"A": a, "B": b}, n - 1, top=1)), ["B"])

    def test_absolute_filter_leaves_cash(self):
        n = 300
        prices = {"A": [100 + 0.5 * k for k in range(n)], "D": [200 - 0.2 * k for k in range(n)]}
        w = S.pick(prices, 299, top=2)
        self.assertEqual(list(w), ["A"])
        self.assertAlmostEqual(sum(w.values()), 0.5)
        self.assertEqual(sorted(S.pick(prices, 299, top=2, abs_filter=False)), ["A", "D"])

    def test_no_pick_before_history(self):
        self.assertEqual(S.pick({"A": [1.0] * 100}, 99), {})


class TestRun(unittest.TestCase):
    def test_weights_start_the_session_after_the_month_end(self):
        days = days_n(63)
        a = [100.0] * 63
        b = [100.0] * 63
        for k in range(21, 63):
            a[k] = 100.0 * 1.01 ** (k - 20)
        # chooser always picks A fully; the first month end is index 20
        eq = S.run(days, {"A": a, "B": b}, lambda i: {"A": 1.0}, 0)
        self.assertAlmostEqual(eq[20], 1.0)            # nothing held before the month end
        self.assertAlmostEqual(eq[21], 1.0 * (1 - S.COST))   # switch at close 21: the 20->21 move not earned, cost paid
        self.assertAlmostEqual(eq[22], (1 - S.COST) * a[22] / a[21])

    def test_cost_on_money_traded_only(self):
        days = days_n(63)
        flat = [100.0] * 63
        eq = S.run(days, {"A": flat, "B": flat}, lambda i: {"A": 0.5, "B": 0.5}, 0)
        # one full buy-in (traded 1.0) after the first month end, then no trades (same weights, flat prices)
        self.assertAlmostEqual(eq[-1], 1 - S.COST)

    def test_weights_drift_between_rebalances(self):
        days = days_n(63)
        a = [100.0] * 63
        b = [100.0] * 63
        a[22], a[23] = 200.0, 300.0                    # A +100%, then +50%; B flat
        for k in range(24, 63):
            a[k] = 300.0
        eq = S.run(days, {"A": a, "B": b}, lambda i: {"A": 0.5, "B": 0.5}, 0)
        # bought 50/50 at close 21; drifted weights give 0.5*3 + 0.5 = 2.0 by close 23, not 1.875
        self.assertAlmostEqual(eq[23], (1 - S.COST) * 2.0)
        # the month-end rebalance at close 42 sells A back from 3/4 to 1/2: 0.5 of the money traded
        self.assertAlmostEqual(eq[42], (1 - S.COST) * 2.0 * (1 - S.COST * 0.5))

    def test_month_ends(self):
        self.assertEqual(S.month_ends(["2000-01-30", "2000-01-31", "2000-02-01", "2000-02-02"]), [1, 3])


class TestMetrics(unittest.TestCase):
    def test_cagr_and_drawdown(self):
        self.assertAlmostEqual(S.cagr([1.0, 1.21], 504), 0.1)
        self.assertAlmostEqual(S.max_drawdown([1, 2, 1, 3]), -0.5)

    def test_halves_split_at_2013(self):
        days = ["2012-12-28", "2012-12-31", "2013-01-02", "2013-01-03"]
        a, b = S.halves([1.0, 1.1, 1.21, 1.331], days, 0)
        self.assertAlmostEqual(a, 1.21 ** (252 / 2) - 1)
        self.assertAlmostEqual(b, 1.1 ** 252 - 1, delta=1e-6 * 1.1 ** 252)
        a2, _b2 = S.halves([1.0, 1.1, 1.32], ["2012-12-31", "2013-01-01", "2013-01-02"], 0)
        self.assertAlmostEqual(a2, 1.1 ** 252 - 1, delta=1e-6 * 1.1 ** 252)

    def test_common_days(self):
        days, px = S.common_days({"A": (["d1", "d2", "d3"], [1, 2, 3]), "B": (["d2", "d3", "d4"], [5, 6, 7])})
        self.assertEqual(days, ["d2", "d3"])
        self.assertEqual(px["B"], [5, 6])


class TestDecide(unittest.TestCase):
    spy = {"cagr": 0.08, "max_dd": -0.50, "halves": (0.02, 0.12)}
    ew = {"cagr": 0.07}

    def test_winner_needs_all_four(self):
        r = {"cagr": 0.11, "max_dd": -0.40, "halves": (0.05, 0.14)}
        self.assertEqual(S.decide(r, self.spy, self.ew, [0.05] * 96 + [0.2] * 4)["verdict"], "WINNER")
        self.assertEqual(S.decide(r, self.spy, self.ew, [0.05] * 94 + [0.2] * 6)["verdict"], "NOT_ADOPT")
        self.assertEqual(S.decide({**r, "max_dd": -0.55}, self.spy, self.ew, [0.05] * 100)["verdict"], "NOT_ADOPT")
        self.assertEqual(S.decide({**r, "halves": (0.01, 0.2)}, self.spy, self.ew, [0.05] * 100)["verdict"], "NOT_ADOPT")
        self.assertEqual(S.decide({**r, "halves": (0.02, 0.2)}, self.spy, self.ew, [0.05] * 100)["verdict"], "NOT_ADOPT")
        self.assertEqual(S.decide(r, self.spy, {"cagr": 0.12}, [0.05] * 100)["verdict"], "NOT_ADOPT")
        self.assertEqual(S.decide({**r, "max_dd": -0.50}, self.spy, self.ew, [0.05] * 100)["verdict"], "WINNER")


if __name__ == "__main__":
    unittest.main()
