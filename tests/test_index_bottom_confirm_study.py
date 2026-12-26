"""Tests for scripts/backtesting/index_bottom_confirm_study.py (R&D #148): episodes and spacing, each signal's rule,
the first-fire window, the paired outcome (cash when no signal), the era base, false starts and the verdict."""
import datetime
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts", "backtesting"))
import index_bottom_confirm_study as ib  # noqa: E402


def days(n, start=datetime.date(1960, 1, 1)):
    return [(start + datetime.timedelta(days=i)).isoformat() for i in range(n)]


def wiggle(n, amp=0.001, level=100.0):
    c, x = [], level
    for i in range(n):
        x *= 1 + (amp if i % 2 else -amp)
        c.append(x)
    return c


class TestEpisodes(unittest.TestCase):
    def test_spacing_and_room(self):
        c = wiggle(400)
        for k in range(100, 400):
            c[k] *= 0.95
        for k in range(200, 400):
            c[k] *= 0.95
        eps = ib.episodes(c)
        self.assertEqual(eps[0], 100)
        self.assertTrue(all(b - a >= ib.GAP for a, b in zip(eps, eps[1:])))
        self.assertTrue(all(t + ib.WAIT + ib.H < len(c) for t in eps))


class TestSignals(unittest.TestCase):
    def test_s4_channel_break(self):
        c = [100.0] * 30
        c[25] = 101.0
        self.assertTrue(ib.s4(c, 25))
        self.assertFalse(ib.s4(c, 24))
        c[26] = 100.5
        self.assertFalse(ib.s4(c, 26))

    def test_s3_follow_through(self):
        c = [100.0] * 10 + [90.0, 91.0, 91.5, 92.0, 93.5]      # low at 10, k=14 is the 4th session after it
        v = [1.0] * 14 + [2.0]
        self.assertTrue(ib.s3(c, v, 0, 14))
        v2 = [1.0] * 15
        self.assertFalse(ib.s3(c, v2, 0, 14))                    # volume not higher
        c3 = list(c)
        c3[14] = 92.5                                            # +0.54%, under 1.25%
        self.assertFalse(ib.s3(c3, v, 0, 14))
        self.assertFalse(ib.s3(c, v, 0, 13))                     # only the 3rd session after the low

    def test_s3_not_on_the_3rd_session(self):
        c = [100.0] * 10 + [90.0, 91.0, 91.5, 93.0]            # k=13: +1.6% on volume, but only 3 sessions after the low
        v = [1.0] * 13 + [2.0]
        self.assertFalse(ib.s3(c, v, 0, 13))

    def test_s3_new_low_resets(self):
        c = [100.0] * 10 + [90.0, 91.0, 89.0, 90.0, 92.0]      # a lower close at 12: k=14 is the 2nd session after
        v = [1.0] * 14 + [2.0]
        self.assertFalse(ib.s3(c, v, 0, 14))

    def test_s2_higher_low_and_50d(self):
        c = [100.0] * 60 + [90.0] * 5 + [95.0] * 10 + [101.0]
        d = 60
        self.assertTrue(ib.s2(c, d, 75))
        c2 = list(c)
        c2[70] = 89.0                                            # a lower low inside the last 10
        self.assertFalse(ib.s2(c2, d, 75))
        self.assertFalse(ib.s2(c, d, 65))                        # k - 10 < d

    def test_s5_risk_back_to_normal(self):
        c = wiggle(150, amp=0.005)
        d = 100
        for k in range(d - 9, d + 11):
            c[k] = c[k - 1] * (1 + (0.03 if k % 2 else -0.03))   # wild around the dip
        self.assertFalse(ib.s5(c, d, d + 10))
        for k in range(d + 11, 150):
            c[k] = c[k - 1] * (1 + (0.001 if k % 2 else -0.001))
        self.assertTrue(ib.s5(c, d, d + 25))


class TestS5Threshold(unittest.TestCase):
    def test_still_above_the_calm_is_not_normal(self):
        c = wiggle(150, amp=0.005)
        d = 100
        for k in range(d + 1, 150):
            c[k] = c[k - 1] * (1 + (0.0075 if k % 2 else -0.0075))   # 1.5x the calm: not back to normal yet
        self.assertFalse(ib.s5(c, d, d + 25))


class TestS1CallsProduction(unittest.TestCase):
    def test_passes_recent_closes_and_day(self):
        seen = {}
        orig = ib.scoring.rsi_divergence_score

        def fake(ts, day):
            seen["ts"], seen["day"] = ts, day
            return 0.5
        ib.scoring.rsi_divergence_score = fake
        try:
            n = 200
            d, c = days(n), [100.0 + i for i in range(n)]
            self.assertTrue(ib.s1(d, c, 150))
        finally:
            ib.scoring.rsi_divergence_score = orig
        self.assertEqual(seen["day"], d[150])
        self.assertEqual(max(seen["ts"]), d[150])                 # nothing after the signal day
        self.assertEqual(len(seen["ts"]), ib.RSI_BARS)
        self.assertEqual(seen["ts"][d[150]]["4. close"], 250.0)

    def test_window_starts_the_day_after_the_dip(self):
        n = 200
        c = [100.0] * n
        c[80] = 101.0                                             # a channel break ON the dip day must not count
        self.assertIsNone(ib.first_fire(days(n), c, [1.0] * n, 80, "S4_channel_break"))


class TestOutcome(unittest.TestCase):
    def test_cash_when_no_signal_and_paired_D(self):
        n = 200
        c = [100.0] * n
        d = 80
        for k in range(d, n):
            c[k] = 96.0 - (k - d) * 0.05                          # keeps falling: S4 never fires
        rows = ib.evaluate(days(n), c, [1.0] * n, [d], "S4_channel_break", (("1960", "1960-01-01", "1960-12-31"),))
        r = rows[0]
        self.assertFalse(r["fired"])
        self.assertEqual(r["wait"], 0.0)
        self.assertAlmostEqual(r["D"], -r["dip"])
        self.assertGreater(r["D"], 0)                            # cash beat buying a falling market

    def test_fired_entry_outcome_and_false_start(self):
        n = 200
        c = [100.0] * n
        d = 80
        c[d] = 96.0
        for k in range(d + 1, n):
            c[k] = 96.0
        c[d + 5] = 101.0                                          # channel break on day d+5
        for k in range(d + 6, n):
            c[k] = 95.0                                           # then below the episode low (96): false start
        era = (("1960", "1960-01-01", "1960-12-31"),)
        r = ib.evaluate(days(n), c, [1.0] * n, [d], "S4_channel_break", era)[0]
        self.assertEqual(r["wait_days"], 5)
        self.assertAlmostEqual(r["wait"], (95.0 / 101.0 - 1) * 100)
        self.assertTrue(r["false_start"])
        base = ib.era_base(days(n), c, era, ib.H)["1960"]
        self.assertAlmostEqual(r["x"], r["wait"] - base)


def rows(ds, eras_cycle=("1953-1969", "1970-1989", "1990-2006", "2007-on"), x=1.0):
    return [{"D": dv, "era": eras_cycle[i % 4], "fired": True, "x": x} for i, dv in enumerate(ds)]


class TestJudge(unittest.TestCase):
    def test_confirms(self):
        self.assertEqual(ib.judge(rows([1.0, 1.2, 0.8, 1.1] * 10))["verdict"], "CONFIRMS")

    def test_t_bar(self):
        self.assertEqual(ib.judge(rows([1.0, -0.9, 1.0, -0.9] * 3))["verdict"], "NO")

    def test_t_between_one_and_bar_is_no(self):
        r = rows([2.0, 2.0, 2.0, 2.0, -1.6, -1.6, -1.6, -1.6] * 40)      # every era +0.2, t about 2
        j = ib.judge(r)
        self.assertTrue(1.0 < j["D"]["t"] < ib.T_PASS)
        self.assertTrue(j["b"])
        self.assertEqual(j["verdict"], "NO")

    def test_eras_rule(self):
        r = rows([3.0, 3.1, -0.1, -0.2] * 20)
        self.assertFalse(ib.judge(r)["b"])
        self.assertEqual(ib.judge(r)["verdict"], "NO")

    def test_beats_dip_only(self):
        self.assertEqual(ib.judge(rows([1.0, 1.2, 0.8, 1.1] * 10, x=-0.5))["verdict"], "BEATS_DIP_ONLY")


if __name__ == "__main__":
    unittest.main()
