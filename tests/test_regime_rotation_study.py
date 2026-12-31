"""R&D #158: the SPY / rotation switch, the SPY-or-cash control and the decision rule."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts", "backtesting"))

import regime_rotation_study as G


class TestSwitch(unittest.TestCase):
    def test_below_sma(self):
        spy = [100.0] * 199 + [99.0]
        self.assertTrue(G.below_sma(spy, 199))
        spy2 = [100.0] * 200
        self.assertFalse(G.below_sma(spy2, 199))      # equal to the average is not below
        self.assertIsNone(G.below_sma(spy, 198))

    def test_regime_chooser_holds_spy_above_and_rotation_below(self):
        up = [100.0 + k for k in range(250)]
        down = [300.0 - k for k in range(250)]
        rot = lambda i: {"XLE": 1 / 3}                # noqa: E731
        self.assertEqual(G.chooser_regime({}, up, rot)(249), {"SPY": 1.0})
        self.assertEqual(G.chooser_regime({}, down, rot)(249), {"XLE": 1 / 3})

    def test_cash_chooser(self):
        down = [300.0 - k for k in range(250)]
        self.assertEqual(G.chooser_cash(down)(249), {})
        self.assertEqual(G.chooser_cash([100.0 + k for k in range(250)])(249), {"SPY": 1.0})


class TestDecide(unittest.TestCase):
    spy = {"cagr": 0.08, "max_dd": -0.50, "halves": (0.02, 0.12)}
    cash = {"cagr": 0.07}

    def test_winner_needs_all_four(self):
        r = {"cagr": 0.10, "max_dd": -0.30, "halves": (0.05, 0.13)}
        self.assertEqual(G.decide(r, self.spy, self.cash, [0.05] * 96 + [0.2] * 4)["verdict"], "WINNER")
        self.assertEqual(G.decide(r, self.spy, self.cash, [0.05] * 94 + [0.2] * 6)["verdict"], "NOT_ADOPT")
        self.assertEqual(G.decide({**r, "max_dd": -0.51}, self.spy, self.cash, [0.05] * 100)["verdict"], "NOT_ADOPT")
        self.assertEqual(G.decide({**r, "max_dd": -0.50}, self.spy, self.cash, [0.05] * 100)["verdict"], "WINNER")
        self.assertEqual(G.decide({**r, "halves": (0.05, 0.12)}, self.spy, self.cash, [0.05] * 100)["verdict"], "NOT_ADOPT")
        self.assertEqual(G.decide({**r, "halves": (0.01, 0.2)}, self.spy, self.cash, [0.05] * 100)["verdict"], "NOT_ADOPT")
        self.assertEqual(G.decide(r, self.spy, {"cagr": 0.10}, [0.05] * 100)["verdict"], "NOT_ADOPT")


if __name__ == "__main__":
    unittest.main()
