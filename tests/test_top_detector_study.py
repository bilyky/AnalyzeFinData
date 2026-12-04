"""R&D #134 top detector v2: correction episodes, the four exits and the ADOPT rule."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts", "backtesting"))
import top_detector_study as td  # noqa: E402


class TestEpisodes(unittest.TestCase):
    def test_first_correction_close_after_a_quiet_stretch(self):
        spy = [100.0] * 300 + [94.0] + [96.0] * 10 + [100.0] * 200 + [94.0] * 3
        eps = td.episodes(spy)
        self.assertEqual(eps[0], 300)                          # 6% under the high
        self.assertNotIn(301, eps)                             # still in the same correction
        self.assertEqual(len(eps), 2)                          # a second one after > H quiet sessions


class TestExits(unittest.TestCase):
    def setUp(self):
        self.old_h = td.H
        td.H = 10
        self.addCleanup(setattr, td, "H", self.old_h)

    def test_hold_and_stop(self):
        px = [100.0] * 260 + [100, 95, 91, 90, 99, 100, 101, 102, 103, 104, 105]
        e = 260
        self.assertAlmostEqual(td.run_exit("hold", px, px, e)[0], 0.05)
        r, k = td.run_exit("stop8", px, px, e)
        self.assertEqual(k - e, 2)                             # 91 is 9% under: out
        self.assertAlmostEqual(r, -0.09)

    def test_trailing_follows_the_peak(self):
        px = [100.0] * 260 + [100, 110, 120, 111, 109, 112, 113, 114, 115, 116, 117]
        r, k = td.run_exit("trail8", px, px, 260)
        self.assertEqual(k - 260, 4)                           # 109 <= 120 * 0.92
        self.assertAlmostEqual(r, 0.09)

    def test_top50_sells_below_the_50_day_after_a_new_high(self):
        spy = [100.0] * 260 + [101, 102, 103, 104, 90, 90, 90, 90, 90, 90, 90]
        r, k = td.run_exit("top50", spy, spy, 260)
        self.assertEqual(k - 260, 4)                           # new highs first, then a close under the 50-day
        self.assertAlmostEqual(r, 90 / 101 - 1)                # entry at the close of e (101)

    def test_top50_holds_under_the_50_day_before_a_new_high(self):
        spy = [100.0] * 260 + [95, 94, 93, 94, 95, 96, 97, 98, 99, 99.5, 99.8]
        r, k = td.run_exit("top50", spy, spy, 260)
        self.assertEqual(k - 260, 10)                          # no new high, no -8%: held to H
        self.assertAlmostEqual(r, 99.8 / 95 - 1)

    def test_top50_keeps_the_stop_before_a_new_high(self):
        spy = [100.0] * 260 + [95, 90, 86, 85, 85, 85, 85, 85, 85, 85, 85]
        r, k = td.run_exit("top50", spy, spy, 260)
        self.assertEqual(k - 260, 2)                           # 86 is 9.5% under 95
        self.assertAlmostEqual(r, 86 / 95 - 1)

    def test_too_late_returns_none(self):
        self.assertIsNone(td.run_exit("hold", [100.0] * 265, [100.0] * 265, 260))


class TestDecide(unittest.TestCase):
    def test_adopt_needs_better_worst_and_close_means_in_both_halves(self):
        days = ["2005-01-03", "2008-10-01", "2015-08-24", "2020-03-01"]
        rows = {"hold": [0.10, -0.30, 0.05, -0.20], "stop8": [0.10, -0.08, 0.05, -0.08],
                "trail8": [0.02, -0.08, 0.00, -0.08], "top50": [0.10, -0.29, 0.05, -0.20]}
        d = td.decide(rows, days)
        self.assertEqual(d["stop8"]["verdict"], "ADOPT")       # worst -8 vs -30, means higher
        self.assertEqual(d["top50"]["verdict"], "NOT_ADOPT")   # worst only 1 point better
        self.assertEqual(d["trail8"]["verdict"], "ADOPT")      # worst better; means 2005-12: -0.03 vs -0.10 ok


    def test_not_adopt_when_a_half_gives_up_too_much_return(self):
        days = ["2005-01-03", "2008-10-01", "2015-08-24", "2020-03-01"]
        rows = {"hold": [0.30, -0.30, 0.30, -0.20], "stop8": [0.00, -0.08, 0.00, -0.08],
                "trail8": [0.30, -0.30, 0.30, -0.20], "top50": [0.30, -0.30, 0.30, -0.20]}
        d = td.decide(rows, days)
        self.assertGreaterEqual(d["stop8"]["worst_gain_pts"], 3)
        self.assertFalse(d["stop8"]["means_ok_both_halves"])  # 2005-12 mean -4 vs 0
        self.assertEqual(d["stop8"]["verdict"], "NOT_ADOPT")


if __name__ == "__main__":
    unittest.main()
