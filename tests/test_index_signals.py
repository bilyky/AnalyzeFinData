"""aether/services/research/domain/index_signals.py: R&D #152's RSI(2) and golden-cross rules for the shadow markers."""
import os
import random
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts", "backtesting"))

import signals_own_terms_study as ot  # noqa: E402

from aether.services.research.domain import index_signals as ix  # noqa: E402


def _walk(n=500, seed=3):
    rng = random.Random(seed)
    c = [100.0]
    for _ in range(n - 1):
        c.append(c[-1] * (1 + rng.gauss(0.0003, 0.013)))
    return c


class TestRsi(unittest.TestCase):
    def test_matches_the_study_rsi(self):
        c = _walk()
        full = ot.wilder_rsi(c, 2)
        for i in range(150, len(c)):
            self.assertAlmostEqual(ix.wilder_rsi_last(c[:i + 1]), full[i], places=9)

    def test_all_gains_is_100(self):
        self.assertEqual(ix.wilder_rsi_last([1.0, 2.0, 3.0, 4.0]), 100.0)

    def test_too_short(self):
        self.assertIsNone(ix.wilder_rsi_last([1.0, 2.0]))


class TestConnors(unittest.TestCase):
    def test_fires_on_a_sharp_dip_in_an_uptrend(self):
        c = [100.0 + 0.5 * i for i in range(220)]
        c += [c[-1] - 4, c[-1] - 12]           # two red closes, still far above the 200-day mean
        self.assertLess(ix.wilder_rsi_last(c), ix.RSI_CUT)
        self.assertTrue(ix.connors_rsi2_entry(c))

    def test_not_below_the_200_day_mean(self):
        c = [300.0 - 0.5 * i for i in range(220)]
        c += [c[-1] - 3, c[-1] - 6]
        self.assertFalse(ix.connors_rsi2_entry(c))

    def test_not_when_rsi_is_high(self):
        self.assertFalse(ix.connors_rsi2_entry([100.0 + 0.5 * i for i in range(222)]))

    def test_needs_the_lookback(self):
        c = [100.0 + 0.5 * i for i in range(ix.RSI2_LOOKBACK - 3)] + [10.0, 9.0]
        self.assertFalse(ix.connors_rsi2_entry(c))


class TestGoldenCross(unittest.TestCase):
    def test_below_and_above(self):
        self.assertTrue(ix.below_golden_cross([300.0 - i for i in range(200)]))
        self.assertFalse(ix.below_golden_cross([100.0 + i for i in range(200)]))

    def test_needs_200_closes(self):
        self.assertFalse(ix.below_golden_cross([300.0 - i for i in range(199)]))

    def test_equal_means_is_not_below(self):
        self.assertFalse(ix.below_golden_cross([5.0] * 200))


if __name__ == "__main__":
    unittest.main()
