"""R&D #139 step 1, marker failures: conditions (no look-ahead), Welch / Holm, and the select-then-confirm rule."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts", "backtesting"))
import marker_failure_study as mf  # noqa: E402


def bars(closes, opens=None, start="2010-01-04"):
    import datetime
    d0 = datetime.date.fromisoformat(start)
    days, k = [], 0
    while len(days) < len(closes):
        d = d0 + datetime.timedelta(days=k)
        k += 1
        if d.weekday() < 5:
            days.append(d.isoformat())
    return {"days": days, "c": list(closes), "o": list(opens or closes)}


class TestStats(unittest.TestCase):
    def test_welch_and_holm(self):
        w = mf.welch([1.0, 2.0, 3.0], [0.0, 0.0, 1.0])
        self.assertAlmostEqual(w["d"], 2.0 - 1 / 3)
        self.assertGreater(w["t"], 0)
        adj = mf.holm({"a": 0.01, "b": 0.04, "c": 0.03})
        self.assertAlmostEqual(adj["a"], 0.03)
        self.assertAlmostEqual(adj["c"], 0.06)
        self.assertAlmostEqual(adj["b"], 0.06)       # monotone: never below the earlier one


class TestConditions(unittest.TestCase):
    def test_no_look_ahead(self):
        c = [100.0 + 0.01 * (k % 3) for k in range(300)] + [99.5, 99.0, 98.5]   # calm, 1.5% under the high
        i = len(c) - 1
        before = mf.conditions_at(bars(c), i)
        self.assertFalse(before["deep_dd"] or before["high_vol"])          # so the future could flip both
        for future in ([1000.0, 10.0, 10.0], [10.0, 10.0], [1000.0]):    # a spike (high) and a crash (volatility)
            self.assertEqual(mf.conditions_at(bars(c + future), i), before, future)

    def test_each_condition(self):
        c = [100.0] * 260 + [99.0, 98.0, 96.0]       # a 4% fall over 3 days
        b = bars(c, opens=c[:-1] + [97.0])           # the 3rd red day opened 1% under the prior close
        cs = mf.conditions_at(b, len(c) - 1)
        self.assertTrue(cs["below_200d"])
        self.assertFalse(cs["deep_dd"])              # 4% under the high, not 15%
        self.assertTrue(cs["big_drop"])
        self.assertTrue(cs["gap_day3"])
        self.assertEqual(cs["friday"], b["days"][-1] and __import__("datetime").date.fromisoformat(b["days"][-1]).weekday() == 4)

    def test_earnings_season(self):
        self.assertTrue(mf.in_earnings_season("2020-04-15"))
        self.assertTrue(mf.in_earnings_season("2020-11-15"))
        self.assertFalse(mf.in_earnings_season("2020-03-01"))
        self.assertFalse(mf.in_earnings_season("2020-12-20"))


class TestDecide(unittest.TestCase):
    @staticmethod
    def evs(pairs, cond):
        base = dict.fromkeys(mf.CONDITIONS, False)
        return [("2010-01-01", o, {**base, cond: flag}) for o, flag in pairs]

    def test_a_real_split_is_selected_and_confirmed(self):
        good = [(0.5 + 0.01 * (k % 7), False) for k in range(120)]
        bad = [(-0.5 + 0.01 * (k % 7), True) for k in range(60)]
        f = {"discover": self.evs(good + bad, "below_200d"), "confirm": self.evs(good + bad, "below_200d")}
        r = mf.decide({"SPY": f, "QQQ": f})
        self.assertIn("below_200d", r["selected"])
        self.assertEqual(r["confirmed"], ["below_200d"])
        self.assertEqual(r["verdict"], "FILTER_FOUND")

    def test_a_split_that_flips_is_not_confirmed(self):
        good = [(0.5 + 0.01 * (k % 7), False) for k in range(120)]
        bad = [(-0.5 + 0.01 * (k % 7), True) for k in range(60)]
        flipped = [(-o, fl) for o, fl in good + bad]
        f = {"discover": self.evs(good + bad, "friday"), "confirm": self.evs(flipped, "friday")}
        r = mf.decide({"SPY": f, "QQQ": f})
        self.assertIn("friday", r["selected"])
        self.assertEqual(r["confirmed"], [])

    def test_a_filter_that_drops_most_events_is_not_confirmed(self):
        good = [(0.5 + 0.01 * (k % 7), False) for k in range(30)]
        bad = [(-0.5 + 0.01 * (k % 7), True) for k in range(150)]
        f = {"discover": self.evs(good + bad, "high_vol"), "confirm": self.evs(good + bad, "high_vol")}
        r = mf.decide({"SPY": f, "QQQ": f})
        self.assertEqual(r["confirmed"], [])         # keeps 1/6 of the events, under 40%

    def test_a_small_noisy_gain_is_not_confirmed(self):
        good = [(0.5 + 0.01 * (k % 7), False) for k in range(120)]
        bad = [(-0.5 + 0.01 * (k % 7), True) for k in range(60)]
        noisy = [((3.0 if k % 2 else -2.9), False) for k in range(120)] + [((3.0 if k % 2 else -3.0), True) for k in range(60)]
        f = {"discover": self.evs(good + bad, "earnings"), "confirm": self.evs(noisy, "earnings")}
        r = mf.decide({"SPY": f, "QQQ": f})
        self.assertIn("earnings", r["selected"])
        self.assertGreater(r["confirm"]["earnings"]["SPY"]["good_mean"], r["confirm"]["earnings"]["SPY"]["all_mean"])
        self.assertEqual(r["confirmed"], [])         # higher mean, but t far under 1.28

    def test_disagreeing_funds_are_not_selected(self):
        good = [(0.5 + 0.01 * (k % 7), False) for k in range(120)]
        bad = [(-0.5 + 0.01 * (k % 7), True) for k in range(60)]
        spy = {"discover": self.evs(good + bad, "gap_day3"), "confirm": self.evs(good + bad, "gap_day3")}
        qqq = {"discover": self.evs([(-o, fl) for o, fl in good + bad], "gap_day3"), "confirm": spy["confirm"]}
        self.assertNotIn("gap_day3", mf.decide({"SPY": spy, "QQQ": qqq})["selected"])


if __name__ == "__main__":
    unittest.main()
