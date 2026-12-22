"""Tests for scripts/backtesting/sp_swing_cycle_study.py (R&D #149): zigzag pivots and their confirmation days, the
swing-age signal, the spectral peak statistic, the pass rules and the verdict."""
import math
import os
import sys
import unittest

import numpy as np

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "scripts", "backtesting")))
import sp_swing_cycle_study as s  # noqa: E402


class TestZigzag(unittest.TestCase):
    def test_pivots_and_confirmation(self):
        c = [100, 104, 110, 108, 104, 100, 97, 99, 103, 106, 112]
        piv = s.zigzag(c, 0.05)
        # high at idx 2 (110) confirmed when close <= 104.5 -> idx 4 (104)
        self.assertEqual(piv[0], {"kind": "H", "idx": 2, "confirm": 4})
        # low at idx 6 (97) confirmed when close >= 101.85 -> idx 8 (103)
        self.assertEqual(piv[1], {"kind": "L", "idx": 6, "confirm": 8})
        self.assertEqual(len(piv), 2)

    def test_exact_five_percent_confirms(self):
        c = [100.0, 200.0, 200.0 * (1 - 0.05)]
        self.assertEqual(s.zigzag(c, 0.05), [{"kind": "H", "idx": 1, "confirm": 2}])

    def test_small_moves_make_no_pivot(self):
        self.assertEqual(s.zigzag([100, 102, 99, 101, 98.5, 100], 0.05), [])

    def test_down_swings_and_lengths(self):
        c = [100, 110, 104, 97, 103, 115, 108, 120]
        piv = s.zigzag(c, 0.05)
        sw = s.down_swings(piv)
        self.assertEqual(sw[0]["hi"], 1)
        self.assertEqual(sw[0]["lo"], 3)
        self.assertEqual(s.swing_lengths(piv, "H")[0], 2)


class TestSignalDay(unittest.TestCase):
    def test_fires_at_age_after_confirmation(self):
        sw = {"hi": 10, "hi_conf": 12, "lo": 30, "lo_conf": 33}
        self.assertEqual(s.signal_day(sw, 15, 100), 25)

    def test_confirmation_later_than_age_fires_on_confirmation(self):
        sw = {"hi": 10, "hi_conf": 20, "lo": 30, "lo_conf": 33}
        self.assertEqual(s.signal_day(sw, 5, 100), 20)

    def test_low_confirmed_first_fires_nothing(self):
        sw = {"hi": 10, "hi_conf": 12, "lo": 14, "lo_conf": 18}
        self.assertIsNone(s.signal_day(sw, 8, 100))   # day 18 == lo_conf -> already over
        self.assertEqual(s.signal_day(sw, 7, 100), 17)

    def test_running_swing_until_data_end(self):
        sw = {"hi": 10, "hi_conf": 12, "lo": None, "lo_conf": None}
        self.assertEqual(s.signal_day(sw, 5, 100), 15)
        self.assertIsNone(s.signal_day(sw, 95, 100))


class TestSpectrum(unittest.TestCase):
    def test_finds_planted_cycle(self):
        rng = np.random.default_rng(1)
        n = 6000
        x = rng.standard_normal(n) + 0.6 * np.sin(2 * math.pi * np.arange(n) / 40.0)
        v, p = s.max_peak(x, s.grid())
        self.assertAlmostEqual(p, 40, delta=4)
        self.assertGreater(v, 3)

    def test_white_noise_no_strong_peak(self):
        x = np.random.default_rng(2).standard_normal(6000)
        v, _ = s.max_peak(x, s.grid())
        self.assertLess(v, 3)

    def test_smooth_slope_is_not_a_peak(self):
        # AR(1) red noise: power rises toward low frequency but has no local peak
        rng = np.random.default_rng(3)
        e = rng.standard_normal(8000)
        x = np.zeros(8000)
        for t in range(1, 8000):
            x[t] = 0.3 * x[t - 1] + e[t]
        v, _ = s.max_peak(x, s.grid())
        self.assertLess(v, 3)

    def test_strong_red_noise_is_not_a_peak(self):
        # strongly persistent noise: power far above the global mean at long periods, but no local peak
        rng = np.random.default_rng(6)
        e = rng.standard_normal(8000)
        x = np.zeros(8000)
        for t in range(1, 8000):
            x[t] = 0.97 * x[t - 1] + e[t]
        v, _ = s.max_peak(x, s.grid())
        self.assertLess(v, 3)

    def test_shuffle_p(self):
        rng = np.random.default_rng(4)
        x = rng.standard_normal(3000) + 0.8 * np.sin(2 * math.pi * np.arange(3000) / 25.0)
        g = s.grid()
        obs, _ = s.max_peak(x, g)
        self.assertLessEqual(s.shuffle_p(x, obs, lambda y: s.max_peak(y, g)[0], n=50), 0.02)

    def test_scaled_returns_use_past_only(self):
        c = list(np.exp(np.cumsum(np.random.default_rng(5).standard_normal(60) * 0.01)) * 100)
        a = s.scaled_returns(c)
        c2 = c[:40] + [x * 3 for x in c[40:]]   # a jump on day 40 changes nothing before it
        b = s.scaled_returns(c2)
        k = 40 - 1 - s.VOL_WIN   # returns up to day 39 -> index 39 - VOL_WIN - ... keep strictly before the jump
        np.testing.assert_allclose(a[:k], b[:k])
        r = np.diff(np.log(c))
        self.assertAlmostEqual(a[0], r[s.VOL_WIN] / r[:s.VOL_WIN].std())


class TestNullAndTrainOnly(unittest.TestCase):
    def test_shuffle_p_is_high_on_noise(self):
        x = np.random.default_rng(7).standard_normal(3000)
        g = s.grid()
        obs, _ = s.max_peak(x, g)
        self.assertGreater(s.shuffle_p(x, obs, lambda y: s.max_peak(y, g)[0], n=40), 0.2)

    def test_t1_needs_both(self):
        self.assertTrue(s.t1_pass(0.05, 0.05))
        self.assertFalse(s.t1_pass(0.01, 0.06))
        self.assertFalse(s.t1_pass(0.06, 0.01))

    def test_d_star_sees_train_only(self):
        days = ["1979-12-27", "1979-12-28", "1979-12-31", "1980-01-02", "1980-01-03", "1980-01-04"]
        piv = [{"kind": "H", "idx": 0, "confirm": 1}, {"kind": "L", "idx": 2, "confirm": 3},
               {"kind": "H", "idx": 3, "confirm": 4}, {"kind": "L", "idx": 5, "confirm": 5}]
        self.assertEqual(s.train_down_lengths(days, piv), [2])        # the 1980 swing is TEST


class TestPassAndVerdict(unittest.TestCase):
    def good(self):
        return {"n": 40, "t": 2.5, "halves": {"a": {"mean": 0.5}, "b": {"mean": 0.2}}, "vs_confirm": 0.3}

    def test_pass(self):
        self.assertTrue(s.t2_pass(self.good()))

    def test_each_condition(self):
        for k, v in (("n", 29), ("t", 1.99), ("vs_confirm", -0.01)):
            r = self.good()
            r[k] = v
            self.assertFalse(s.t2_pass(r), k)
        r = self.good()
        r["halves"]["b"]["mean"] = -0.1
        self.assertFalse(s.t2_pass(r))

    def test_boundaries_pass(self):
        r = self.good()
        r["n"], r["t"] = 30, 2.0
        self.assertTrue(s.t2_pass(r))

    def test_decide(self):
        self.assertEqual(s.decide(True, True), "CYCLE_TIMES_DIP")
        self.assertEqual(s.decide(False, True), "SWING_AGE_ONLY")
        self.assertEqual(s.decide(True, False), "RHYTHM_ONLY")
        self.assertEqual(s.decide(False, False), "NO_CYCLE")


class TestT2Run(unittest.TestCase):
    def test_excess_vs_unconditional(self):
        days = [f"1990-01-{i:02d}" if i < 32 else f"1990-02-{i - 31:02d}" for i in range(1, 60)]
        c = [100.0] * 59
        for i in range(5, 59):
            c[i] = 110.0 if i < 10 else (100.0 if i < 20 else 100.0 + (i - 20))
        c[5] = 110.0
        piv = s.zigzag(c, 0.05)
        res = s.t2_run(days, c, piv, 3, h=5)
        self.assertEqual(res["n"], 1)
        row = res["rows"][0]
        self.assertEqual(row["age"], 5)            # high at day 5, confirm at day 10 (age 5 >= 3)
        self.assertAlmostEqual(row["ex"], row["ret"] - res["base"])


if __name__ == "__main__":
    unittest.main()
