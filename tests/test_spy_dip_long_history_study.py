"""Tests for scripts/backtesting/spy_dip_long_history_study.py (R&D #143 Part 3): the volatility-scaled dip, event
spacing and eras, the outcome vs the era base, the risk ratios, the PASS test and the decision table."""
import datetime
import math
import os
import statistics
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts", "backtesting"))
import spy_dip_long_history_study as lh  # noqa: E402


def days(n, start=datetime.date(1960, 1, 1)):
    return [(start + datetime.timedelta(days=i)).isoformat() for i in range(n)]


def wiggle(n, amp=0.002, level=100.0):
    c, x = [], level
    for i in range(n):
        x *= 1 + (amp if i % 2 else -amp)
        c.append(x)
    return c


class TestVolZ(unittest.TestCase):
    def test_scale(self):
        c = wiggle(100)
        t = 90
        c[t] = c[t - 10] * 0.97
        r = [c[k] / c[k - 1] - 1 for k in range(t - 10 - lh.VOL_WIN + 1, t - 10 + 1)]
        exp = -0.03 / (statistics.pstdev(r) * math.sqrt(10))
        self.assertAlmostEqual(lh.vol_z(c, t), exp)

    def test_uses_only_the_calm_before(self):
        c = wiggle(100)
        t = 90
        a = lh.vol_z(c, t)
        c2 = list(c)
        c2[t - 5] = c2[t - 5] * 0.5          # a wild bar inside the last 10 sessions doesn't change the scale
        c2[t] = c[t]
        self.assertAlmostEqual(lh.vol_z(c2, t), a)

    def test_none_without_history(self):
        self.assertIsNone(lh.vol_z(wiggle(50), 40))


class TestRun(unittest.TestCase):
    def test_events_spacing_era_and_excess(self):
        n = 200
        c = wiggle(n)
        for k in range(100, n):
            c[k] = c[k] * 0.95                # a 5% step down at bar 100
        d = days(n)
        res = lh.run(d, c, lh.drop_cond(c), (("1960", "1960-01-01", "1960-12-31"),))
        ts = [r["t"] for r in res["rows"]]
        self.assertEqual(ts[0], 100)
        self.assertTrue(all(b - a >= lh.H for a, b in zip(ts, ts[1:])))
        r = res["rows"][0]
        self.assertAlmostEqual(r["excess"], r["ret"] - res["base"]["1960"])

    def test_outside_eras_ignored(self):
        n = 200
        c = wiggle(n)
        for k in range(100, n):
            c[k] *= 0.95
        res = lh.run(days(n), c, lh.drop_cond(c), (("1999", "1999-01-01", "1999-12-31"),))
        self.assertEqual(res["rows"], [])


def res(t=3.0, eras=(0.5, 0.5, 0.5)):
    return {"pooled": {"t": t}, "eras": {n: {"mean": m} for (n, _, _), m in zip(lh.ERAS, eras, strict=True)}}


class TestVerdict(unittest.TestCase):
    def test_registered_bars(self):
        self.assertEqual((lh.T1_T, lh.T2_T, lh.T3_T), (2.0, 2.4, 2.4))

    def test_passes(self):
        self.assertTrue(lh.passes(res(), 2.0))
        self.assertFalse(lh.passes(res(t=1.99), 2.0))
        self.assertFalse(lh.passes(res(t=2.3), 2.4))
        self.assertFalse(lh.passes(res(eras=(0.5, -0.1, 0.5)), 2.0))
        self.assertFalse(lh.passes(res(eras=(0.5, None, 0.5)), 2.0))
        self.assertFalse(lh.passes(res(t=None), 2.0))

    def test_pooled_window(self):
        pooled = {"pooled": {"t": 2.5}, "eras": {"1953-on": {"mean": 0.3}}}
        self.assertTrue(lh.passes(pooled, 2.4, lh.POOLED))

    def test_decision_table(self):
        self.assertEqual(lh.decide(True, False, True)["verdict"], "CONFIRMED")
        self.assertEqual(lh.decide(True, True, True)["marker"], "PROPOSE_DIP_3PCT_MARKER")
        self.assertEqual(lh.decide(False, True, False)["marker"], "PROPOSE_DIP_2SIGMA_MARKER")
        self.assertEqual(lh.decide(False, True, True)["verdict"], "VOL_SCALED_ONLY")
        self.assertEqual(lh.decide(True, False, False)["verdict"], "OOS_ONLY")
        self.assertEqual(lh.decide(False, False, True)["verdict"], "NOT_CONFIRMED")


class TestRisk(unittest.TestCase):
    def test_vol_ratio_and_mae(self):
        n = 200
        c = wiggle(n, amp=0.001)
        for k in range(101, 111):
            c[k] = c[100] * (1 + (0.02 if k % 2 else -0.02))   # wild 10 sessions after bar 100
        d = days(n)
        era = (("1960", "1960-01-01", "1960-12-31"),)
        out = lh.risk(d, c, [{"t": 100, "era": "1960", "ret": -1.0}], era)
        self.assertGreater(out["vol_ratio_mean"], 2.0)
        self.assertAlmostEqual(out["mae_median"], -2.0, places=6)
        self.assertEqual(out["share_lower"], 1.0)


    def test_risk_window_is_the_next_h_returns(self):
        n = 200
        c = wiggle(n, amp=0.001)
        c[110] = c[109] * 1.05                 # only the 10th return after bar 100 is wild
        for k in range(111, n):
            c[k] = c[110]
        era = (("1960", "1960-01-01", "1960-12-31"),)
        out = lh.risk(days(n), c, [{"t": 100, "era": "1960", "ret": 1.0}], era)
        self.assertGreater(out["vol_ratio_mean"], 2.0)


if __name__ == "__main__":
    unittest.main()
