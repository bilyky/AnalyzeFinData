"""R&D #107 core + satellite: the monthly rebalance, the regime split and the proposal rule."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts", "backtesting"))
import core_satellite_study as cs  # noqa: E402

DAYS = ["2020-01-30", "2020-01-31", "2020-02-03", "2020-02-04"]


class TestCombine(unittest.TestCase):
    def test_flat_spy_satellite_doubles_then_rebalance_cost(self):
        spy = {d: 100.0 for d in DAYS}
        sat = [(DAYS[0], 1.0), (DAYS[1], 2.0), (DAYS[2], 2.0), (DAYS[3], 2.0)]
        c = cs.combine(sat, spy, 0.2)
        self.assertAlmostEqual(c[1][1], 0.8 + 0.4)                 # no rebalance inside January
        total = 1.2
        moved = abs(0.4 - 0.2 * total)
        self.assertAlmostEqual(c[2][1], total - moved * cs.COST)   # new month: rebalanced, cost paid
        self.assertAlmostEqual(c[3][1], c[2][1])

    def test_zero_weight_is_spy(self):
        spy = {d: 100.0 + k for k, d in enumerate(DAYS)}
        sat = [(d, 1.0 + k) for k, d in enumerate(DAYS)]
        c = cs.combine(sat, spy, 0.0)
        self.assertAlmostEqual(c[-1][1], spy[DAYS[-1]] / spy[DAYS[0]])

    def test_after_rebalance_parts_follow_their_own_moves(self):
        spy = {DAYS[0]: 100.0, DAYS[1]: 100.0, DAYS[2]: 100.0, DAYS[3]: 110.0}
        sat = [(d, 1.0) for d in DAYS]
        c = cs.combine(sat, spy, 0.4)
        self.assertAlmostEqual(c[3][1], 0.6 * 1.1 + 0.4)


class TestRegime(unittest.TestCase):
    def test_spy_above_ma_and_split(self):
        old = cs.MA_DAYS
        cs.MA_DAYS = 2
        self.addCleanup(setattr, cs, "MA_DAYS", old)
        spy = {DAYS[0]: 100.0, DAYS[1]: 102.0, DAYS[2]: 99.0, DAYS[3]: 99.0}
        above = cs.spy_above_ma(DAYS, spy)
        self.assertEqual(above, {DAYS[1]: True, DAYS[2]: False, DAYS[3]: False})
        curve = [(DAYS[0], 1.0), (DAYS[1], 1.03), (DAYS[2], 1.03), (DAYS[3], 1.03)]
        r = cs.regime_excess(curve, spy, above)
        self.assertEqual(len(r["above"]), 1)
        self.assertAlmostEqual(r["above"][0], 0.03 - 0.02)
        self.assertEqual(len(r["below"]), 2)


def _v(**kw):
    out = {f"{v}@{w:.2f}": {"verdict": "INCONCLUSIVE"} for v in cs.VARIANTS for w in cs.WEIGHTS}
    for k, verdict in kw.items():
        out[k.replace("_at_", "@").replace("p", ".")] = {"verdict": verdict}
    return out


class TestProposal(unittest.TestCase):
    def test_largest_contiguous_weight(self):
        v = {f"drift60@{w:.2f}": {"verdict": "BEATS_SPY"} for w in (0.10, 0.20)}
        verdicts = {**_v(), **v}
        self.assertEqual(cs.proposal(verdicts), {"variant": "drift60", "weight": 0.20})

    def test_a_pass_that_skips_a_smaller_weight_is_not_proposed(self):
        verdicts = {**_v(), "drift60_stop@0.40": {"verdict": "BEATS_SPY"}}
        self.assertIsNone(cs.proposal(verdicts))

    def test_no_pass_no_proposal(self):
        self.assertIsNone(cs.proposal(_v()))

    def test_decide_needs_both_halves(self):
        good = {"both": 0.9, "cagr": 1.0}
        self.assertEqual(cs.decide({"a": good, "b": good}), "BEATS_SPY")
        self.assertEqual(cs.decide({"a": good, "b": {"both": 0.79, "cagr": 1.0}}), "INCONCLUSIVE")
        self.assertEqual(cs.decide({"a": {"both": 0, "cagr": 0.2}, "b": {"both": 0, "cagr": 0.1}}), "LOSES")


if __name__ == "__main__":
    unittest.main()
