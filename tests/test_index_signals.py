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


def _line(a, b, n):
    """n closes stepping from a toward b, ending on b."""
    return [a + (b - a) * (k + 1) / n for k in range(n)]


def _w(prior=110.0, low1=100.0, peak=106.0, low2=100.5, last=107.0, rebound=105.0):
    """A W: a prior high, a first low, a middle peak, a second low, then the last close."""
    return ([prior] * 140 + [low1] + _line(low1, peak, 20) + _line(peak, low2, 20) + _line(low2, rebound, 10)
            + [last])


class TestReclaim200(unittest.TestCase):
    def _c(self, last=101.0, run=None):
        run = run or [99.0] * ix.RECLAIM_BELOW_N
        return [100.0] * 250 + run + [last]

    def test_first_close_above_after_ten_below(self):
        self.assertTrue(ix.reclaim_200(self._c()))

    def test_not_when_one_of_the_ten_was_above(self):
        run = [99.0] * ix.RECLAIM_BELOW_N
        run[4] = 101.0
        self.assertFalse(ix.reclaim_200(self._c(run=run)))

    def test_ten_sessions_are_checked_not_nine(self):
        run = [99.0] * ix.RECLAIM_BELOW_N
        run[0] = 101.0                      # the oldest of the ten
        self.assertFalse(ix.reclaim_200(self._c(run=run)))

    def test_not_when_today_is_not_above(self):
        self.assertFalse(ix.reclaim_200(self._c(last=99.0)))
        self.assertFalse(ix.reclaim_200([100.0] * 261))   # equal to the mean is not above

    def test_needs_the_lookback(self):
        c = self._c()
        self.assertFalse(ix.reclaim_200(c[-(ix.RECLAIM_LOOKBACK - 1):]))
        self.assertTrue(ix.reclaim_200(c[-ix.RECLAIM_LOOKBACK:]))


class TestDoubleBottomW(unittest.TestCase):
    def test_breakout_over_the_middle_peak(self):
        self.assertTrue(ix.double_bottom_w(_w()))

    def test_not_before_the_breakout(self):
        self.assertFalse(ix.double_bottom_w(_w(last=105.5)))

    def test_lows_must_match_within_2_percent(self):
        self.assertFalse(ix.double_bottom_w(_w(low2=97.0)))
        self.assertTrue(ix.double_bottom_w(_w(low2=101.9)))

    def test_needs_a_real_middle_peak(self):
        self.assertFalse(ix.double_bottom_w(_w(peak=104.0, rebound=103.5, last=104.2)))   # 104 < 1.04 x 100.5
        self.assertTrue(ix.double_bottom_w(_w(peak=104.6, rebound=103.5, last=104.8)))

    def test_needs_a_drop_before_the_first_low(self):
        self.assertFalse(ix.double_bottom_w(_w(prior=106.0)))

    def test_fires_once_not_on_later_highs(self):
        c = _w() + [108.0]
        self.assertFalse(ix.double_bottom_w(c))

    def test_needs_the_lookback(self):
        self.assertFalse(ix.double_bottom_w(_w()[-(ix.W_LOOKBACK - 1):]))


if __name__ == "__main__":
    unittest.main()
