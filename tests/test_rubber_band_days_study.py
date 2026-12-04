"""R&D #138 rubber band days: streaks, events, the Part 1 rule, the ride timing and the Part 2 rule."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts", "backtesting"))
import rubber_band_days_study as rb  # noqa: E402


class TestStreaks(unittest.TestCase):
    def test_red_streak_and_flat_ends_it(self):
        self.assertEqual(rb.red_streak([10, 9, 8, 8, 7, 6, 5, 6]), [0, 1, 2, 0, 1, 2, 3, 0])

    def test_events_exactly_n_thinned_and_inside(self):
        c = [10, 9, 8, 7, 6, 5, 6, 5, 4, 3, 4, 5]
        idx = list(range(len(c)))
        self.assertEqual(rb.events(c, idx, 1), [3, 9])         # streak hits 3 at 3 and at 9 (4 and 5 are longer)
        self.assertEqual(rb.events(c, idx, 7), [3])            # 9 + 7 is past the data; nothing within 7 of 3 anyway
        self.assertEqual(rb.events(c, list(range(4, 12)), 1), [9])   # the era starts after the first event

    def test_events_thinned_at_h5(self):
        c = [10, 9, 8, 7, 8, 7, 6, 5, 6, 7, 8, 9, 10, 11]   # exact-3 streaks end at 3 and at 7 (4 apart)
        idx = list(range(len(c)))
        self.assertEqual(rb.events(c, idx, 1), [3, 7])
        self.assertEqual(rb.events(c, idx, 5), [3])          # 7 is within 5 sessions of 3: overlapping outcome


class TestPart1(unittest.TestCase):
    def test_outcome_is_minus_the_era_base(self):
        days = [f"2000-01-{d:02d}" for d in range(1, 13)]
        c = [10, 9, 8, 7, 7.7, 7.7, 7.7, 7.7, 7.7, 7.7, 7.7, 7.7]
        old = rb.ERAS, rb.HS
        rb.ERAS, rb.HS = (("all", "2000-01-01", "2000-12-31"),), (1,)
        self.addCleanup(lambda: (setattr(rb, "ERAS", old[0]), setattr(rb, "HS", old[1])))
        r = rb.part1(days, c)["by_h"]["H1"]["eras"]["all"]
        gross = 10.0
        base = sum((c[i + 1] / c[i] - 1) * 100 for i in range(11)) / 11
        self.assertAlmostEqual(r["gross_mean_pct"], gross)
        self.assertAlmostEqual(r["mean"], gross - base)


class TestRide(unittest.TestCase):
    def test_waits_one_session_for_a_red_close(self):
        old = rb.N_STEPS
        rb.N_STEPS = 2
        self.addCleanup(setattr, rb, "N_STEPS", old)
        c = [100, 101, 90, 95, 96]          # step 0 due at 1 (green): buy at 2 (90); step 1 due at 2 (red): buy at 2
        s = rb.ride(c, 1)
        self.assertAlmostEqual(s, ((2 / 90) / (1 / 101 + 1 / 90) - 1) * 100)

    def test_buys_late_even_if_not_red(self):
        old = rb.N_STEPS
        rb.N_STEPS = 1
        self.addCleanup(setattr, rb, "N_STEPS", old)
        c = [100, 101, 102, 103]
        self.assertAlmostEqual(rb.ride(c, 1), (101 / 102 - 1) * 100)   # waited one session, paid more

    def test_red_n_two_needs_a_second_red(self):
        old = rb.N_STEPS
        rb.N_STEPS = 1
        self.addCleanup(setattr, rb, "N_STEPS", old)
        c = [100, 99, 98, 97]
        self.assertAlmostEqual(rb.ride(c, 1, red_n=2), (99 / 98 - 1) * 100)   # 1 is only the 1st red
        self.assertAlmostEqual(rb.ride(c, 1, red_n=1), 0.0)

    def test_no_room_returns_none(self):
        self.assertIsNone(rb.ride([1.0] * 5, 0))


class TestPart3(unittest.TestCase):
    def test_qqq_verdict_reads_its_own_h1_pass(self):
        calls = []

        def fake_part1(days, c):
            calls.append(days[0])
            ok = days[0] == "q"
            return {"by_h": {"H1": {"pass": ok}, "H2": {"pass": True}}, "verdict": ""}
        old = rb.part1
        rb.part1 = fake_part1
        self.addCleanup(setattr, rb, "part1", old)
        self.assertEqual(rb.part3({"QQQ": (["q"], [1]), "IWM": (["i"], [1])})["verdict"], "CONFIRMED")
        self.assertEqual(rb.part3({"QQQ": (["x"], [1]), "IWM": (["q"], [1])})["verdict"], "NOT_CONFIRMED")
        self.assertEqual(rb.part3({"IWM": (["q"], [1])})["verdict"], "NOT_CONFIRMED")   # QQQ missing: not confirmed


class TestDecide(unittest.TestCase):
    def test_part2_rule(self):
        good = {"n": 50, "mean": 0.1, "t": 2.5}
        weak = {"n": 50, "mean": 0.1, "t": 1.5}
        neg = {"n": 20, "mean": -0.1, "t": -1.0}
        self.assertEqual(rb.decide2({"1999-2014": good, "2015-on": good, "2023-on": good}), "TIMING_HELPS")
        self.assertEqual(rb.decide2({"1999-2014": good, "2015-on": weak, "2023-on": good}), "NO_HELP")
        self.assertEqual(rb.decide2({"1999-2014": good, "2015-on": good, "2023-on": neg}), "NO_HELP")


if __name__ == "__main__":
    unittest.main()
