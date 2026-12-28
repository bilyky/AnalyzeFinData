"""R&D #144 beat-SPY record net of momentum: momentum known at t, the raw record, quintile matching, the
placebo and the pre-registered verdict."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts", "backtesting"))
import recent_record_momentum_study as rm  # noqa: E402


class TestPerStock(unittest.TestCase):
    def test_momentum_is_the_window_ending_at_t(self):
        x252 = [float(i) for i in range(400)]
        self.assertEqual(rm.momentum(x252, 300), 48.0)     # x252[t - 252]: close t-252 -> close t
        self.assertIsNone(rm.momentum(x252, 251))

    def test_record_is_raw_beat_spy_and_known_at_t(self):
        days = [f"2010-{1 + i // 28:02d}-{1 + i % 28:02d}" for i in range(400)]
        x = [1.0] * 400
        x[300] = -1.0                                     # outcome of the event at t=300: complete at 320
        x[330] = -1.0                                     # complete at 350: unknown at 330, known at 360
        x252 = [0.5] * 400
        ev = {"gap_up": [260, 280, 300, 330, 360]}
        rows = {r["t"]: r for r in rm.record_rows(days, ev, x, x252)}
        # at t=330: complete priors are 260, 280, 300 -> +, +, - -> 0.67 -> HOT
        self.assertEqual(rows[330]["lab"], "HOT")
        # at t=360: 260, 280, 300, 330 complete -> +, +, -, - -> 0.50 -> MID
        self.assertEqual(rows[360]["lab"], "MID")
        self.assertIsNone(rows[300]["lab"])               # only 260, 280 complete by 300
        self.assertEqual(rows[330]["mom"], 0.5)


def mk(month, sig, mom, out, lab):
    return {"day": f"{month}-15", "sig": sig, "mom": mom, "out": out, "lab": lab}


class TestMatching(unittest.TestCase):
    def momentum_world(self):
        """HOT events sit in high momentum, where every outcome is high: matched diff 0, unmatched > 0."""
        rows = []
        for m in range(1, 4):
            mo = f"2010-{m:02d}"
            for i in range(10):
                mom = float(i)
                out = 5.0 if i >= 5 else 0.0
                lab = "HOT" if i >= 7 or i in (5, 6) and m % 2 else "MID"
                rows.append(mk(mo, "gap_up", mom, out, lab))
            for i in range(10):
                rows.append(mk(mo, "red3", float(i) + 0.5, 5.0 if i >= 5 else 0.0, "HOT" if i >= 8 else "MID"))
        rm.assign_quintiles(rows)
        return rows

    def test_quintiles_split_each_month_by_momentum(self):
        rows = self.momentum_world()
        jan = sorted((r for r in rows if r["day"].startswith("2010-01")), key=lambda r: r["mom"])
        self.assertEqual([r["q"] for r in jan], [0] * 4 + [1] * 4 + [2] * 4 + [3] * 4 + [4] * 4)

    def test_matching_removes_a_pure_momentum_effect(self):
        rows = self.momentum_world()
        self.assertGreater(min(rm.matched_monthly(rows, matched=False).values()), 1.0)
        for d in rm.matched_monthly(rows).values():
            self.assertAlmostEqual(d, 0.0)

    def test_matching_keeps_a_record_effect_inside_a_quintile(self):
        rows = []
        for i in range(20):
            hot = i % 2 == 0
            rows.append(mk("2010-01", "gap_up", float(i), 3.0 if hot else 1.0, "HOT" if hot else "MID"))
        rm.assign_quintiles(rows)
        # inside each quintile (2 HOT at 3, 2 MID at 1): HOT 3 - all 2 = +1
        self.assertAlmostEqual(rm.matched_monthly(rows)["2010-01"], 1.0)

    def test_unrated_rows_are_ignored_and_months_need_5_hot(self):
        rows = [mk("2010-01", "s", float(i), 1.0, "HOT" if i < 4 else "MID") for i in range(10)]
        rows.append(mk("2010-01", "s", 99.0, 100.0, None))
        rm.assign_quintiles(rows)
        self.assertNotIn("q", rows[-1])
        self.assertEqual(rm.matched_monthly(rows), {})


class TestPlacebo(unittest.TestCase):
    def rows(self, informative):
        out = []
        for m in range(1, 13):
            for i in range(20):
                hot = (i % 4 == 0) if not informative else (i % 4 == 0)
                val = (3.0 if hot else 1.0) if informative else float(i % 3)
                out.append(mk(f"2010-{m:02d}", "gap_up", float(i), val, "HOT" if hot else "MID"))
        rm.assign_quintiles(out)
        return out

    def test_a_real_record_effect_beats_the_shuffle(self):
        rows = self.rows(True)
        s = rm.rr.summarize(rm.matched_monthly(rows))
        self.assertLess(rm.placebo_p(rows, s["mean"], n=50), 0.05)

    def test_noise_does_not(self):
        rows = self.rows(False)
        s = rm.rr.summarize(rm.matched_monthly(rows))
        self.assertGreater(rm.placebo_p(rows, s["mean"], n=50), 0.05)


class TestVerdict(unittest.TestCase):
    OK = {"months": 120, "t": 2.5, "mean": 0.3, "mean_first": 0.2, "mean_second": 0.4}
    BAD = {"months": 120, "t": 0.5, "mean": 0.05, "mean_first": -0.1, "mean_second": 0.2}

    def test_the_three_verdicts(self):
        self.assertEqual(rm.verdict(self.OK, 0.01, self.OK, 0.01), "SIGNAL_RECORD_PREDICTS")
        self.assertEqual(rm.verdict(self.BAD, 0.40, self.OK, 0.01), "MOMENTUM_ONLY")
        self.assertEqual(rm.verdict(self.BAD, 0.40, self.BAD, 0.40), "INCONCLUSIVE")

    def test_each_condition_of_a_pass(self):
        for change in ({"months": 59}, {"t": 1.95}, {"mean_first": -0.01}, {"mean_second": -0.01}, {"t": None}):
            self.assertFalse(rm.passes({**self.OK, **change}, 0.01), change)
        self.assertFalse(rm.passes(self.OK, 0.05))
        self.assertFalse(rm.passes(self.OK, None))
        self.assertTrue(rm.passes(self.OK, 0.049))


class TestWinsorize(unittest.TestCase):
    def test_clips_at_the_1st_and_99th_percentile(self):
        rows = [{"out": float(i)} for i in range(101)] + [{"out": 1000.0}]
        w = rm.winsorize(rows)
        self.assertEqual(max(r["out"] for r in w), 99.0)       # xs[int(0.99 * 101)]
        self.assertEqual(min(r["out"] for r in w), 1.0)


if __name__ == "__main__":
    unittest.main()
