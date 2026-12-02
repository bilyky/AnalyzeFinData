"""R&D #137 red / green timing: the signal state machine, the equity curve, the placebo and the verdict."""
import os
import random
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts", "backtesting"))
import red_green_timing_study as rg  # noqa: E402


class TestSignals(unittest.TestCase):
    def test_sell_on_third_red(self):
        c = [100, 101, 100, 99, 98, 97]
        self.assertEqual(rg.signals(c, 0.10), [1, 1, 1, 1, 0, 0])

    def test_flat_close_resets_the_streak(self):
        c = [100, 99, 98, 98, 97, 96]
        self.assertEqual(rg.signals(c, 0.10), [1, 1, 1, 1, 1, 1])

    def test_buy_on_second_green_only_when_deep(self):
        c = [100, 99, 98, 90, 91, 92, 93]            # sold at 90 (3rd red); 92 is 8% under 100: not deep
        self.assertEqual(rg.signals(c, 0.10), [1, 1, 1, 0, 0, 0, 0])
        c = [100, 99, 98, 85, 86, 87, 88]            # 87 is 13% under 100: buy at the 2nd green
        self.assertEqual(rg.signals(c, 0.10), [1, 1, 1, 0, 0, 1, 1])

    def test_any_green_variant_ignores_depth(self):
        c = [100, 99, 98, 97, 98, 99]
        self.assertEqual(rg.signals(c, None), [1, 1, 1, 0, 0, 1])

    def test_streak_restarts_after_a_switch(self):
        c = [100, 99, 98, 80, 79, 78, 77, 78, 79]    # sold at 80; the next reds don't matter in cash
        self.assertEqual(rg.signals(c, 0.10), [1, 1, 1, 0, 0, 0, 0, 0, 1])

    def test_high_is_the_last_252_sessions(self):
        old = rg.LOOKBACK
        rg.LOOKBACK = 3
        self.addCleanup(setattr, rg, "LOOKBACK", old)
        c = [200, 100, 99, 98, 97, 98, 99]           # 200 is out of the window by the buy day: not deep vs 99
        self.assertEqual(rg.signals(c, 0.10)[-1], 0)


class TestEquity(unittest.TestCase):
    def test_close_fills_and_costs(self):
        c = [100.0, 110.0, 99.0, 99.0]
        eq = rg.equity(c, [1, 1, 0, 0], cost=0.01)
        self.assertAlmostEqual(eq[1], 1.1)
        self.assertAlmostEqual(eq[2], 1.1 * 0.9 * 0.99)
        self.assertAlmostEqual(eq[3], eq[2])           # cash earns 0

    def test_next_open_fills(self):
        c = [100.0, 110.0, 120.0, 130.0]
        o = [100.0, 105.0, 125.0, 128.0]
        eq = rg.equity(c, [1, 0, 0, 0], cost=0.0, fills=o)   # sell decided at close 1, filled at open 2
        self.assertAlmostEqual(eq[1], 1.1)
        self.assertAlmostEqual(eq[2], 1.1 * 125 / 110)
        self.assertAlmostEqual(eq[3], eq[2])

    def test_metrics_drawdown(self):
        m = rg.metrics([1.0, 1.2, 0.9, 1.0], ["2020-01-01", "2020-01-02", "2020-01-03", "2021-01-01"])
        self.assertAlmostEqual(m["max_dd_pct"], -25.0)


class TestPlacebo(unittest.TestCase):
    def test_same_spells_and_length(self):
        pos = [1, 1, 1, 0, 0, 1, 0, 0, 0, 1, 1]
        p = rg.placebo(pos, random.Random(1))
        self.assertEqual(len(p), len(pos))
        self.assertEqual(sum(p), sum(pos))
        self.assertEqual(sorted(rg.spells(p)[0]), sorted(rg.spells(pos)[0]))
        self.assertEqual(sorted(rg.spells(p)[1]), sorted(rg.spells(pos)[1]))
        self.assertEqual(p[0], 1)

    def test_both_spell_lists_are_shuffled(self):
        pos = [1] * 1 + [0] * 5 + [1] * 2 + [0] * 6 + [1] * 3 + [0] * 7 + [1] * 4
        ins, outs = rg.spells(pos)
        seen_in, seen_out = set(), set()
        for s in range(30):
            pi, po = rg.spells(rg.placebo(pos, random.Random(s)))
            seen_in.add(tuple(pi))
            seen_out.add(tuple(po))
        self.assertGreater(len(seen_in), 1)
        self.assertGreater(len(seen_out), 1)


class TestDecide(unittest.TestCase):
    def h(self, rs, hs, p95, rdd=-20, hdd=-30, pdd=-25):
        return {"rule": {"sharpe": rs, "max_dd_pct": rdd}, "hold": {"sharpe": hs, "max_dd_pct": hdd},
                "placebo_sharpe_p95": p95, "placebo_dd_median": pdd}

    def test_verdicts(self):
        self.assertEqual(rg.decide({"a": self.h(1.0, 0.5, 0.8), "b": self.h(0.9, 0.6, 0.7)}), "TIMING_WORKS")
        self.assertEqual(rg.decide({"a": self.h(1.0, 0.5, 1.2), "b": self.h(0.9, 0.6, 0.7)}), "DEFENSIVE")
        self.assertEqual(rg.decide({"a": self.h(0.4, 0.5, 1.2), "b": self.h(0.4, 0.6, 0.7, rdd=-35)}), "NO_EDGE")
        self.assertEqual(rg.decide({"a": self.h(0.4, 0.5, 1.2, rdd=-26), "b": self.h(0.4, 0.6, 0.7)}), "NO_EDGE")


if __name__ == "__main__":
    unittest.main()
