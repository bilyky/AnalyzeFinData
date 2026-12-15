"""Tests for scripts/backtesting/spy_dip_bounce_study.py (R&D #143): events and spacing, the era base, the outcome
and adverse move, the PASS test (each condition can fail it) and the marker decision."""
import datetime
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts", "backtesting"))
import spy_dip_bounce_study as sd  # noqa: E402


def days(n, start=datetime.date(2016, 1, 1)):
    return [(start + datetime.timedelta(days=i)).isoformat() for i in range(n)]


class TestEvents(unittest.TestCase):
    def test_threshold_spacing_and_exit(self):
        c = [100.0] * 12 + [96.0] * 40
        ev = sd.find_events(c)
        self.assertEqual(ev[0], 12)
        self.assertTrue(all(b - a >= sd.H for a, b in zip(ev, ev[1:])))
        self.assertTrue(all(t + sd.H < len(c) for t in ev))
        self.assertEqual(sd.find_events([100.0] * 12 + [97.5] * 20), [])
        self.assertEqual(sd.find_events([100.0] * 10 + [97.0] + [97.0] * 10), [10])   # exactly -3% counts

    def test_no_event_without_room_to_exit(self):
        self.assertEqual(sd.find_events([100.0] * 10 + [90.0] * 5), [])


class TestRun(unittest.TestCase):
    def test_outcome_excess_and_mae(self):
        n = 60
        c = [100.0] * 15 + [96.0] + [94.0] * 3 + [99.0] * (n - 19)
        res = sd.run(days(n), c)
        r = res["rows"][0]
        self.assertEqual(r["day"], days(n)[15])
        self.assertAlmostEqual(r["ret"], (99.0 / 96.0 - 1) * 100)
        self.assertAlmostEqual(r["mae"], (94.0 / 96.0 - 1) * 100)
        self.assertAlmostEqual(r["excess"], r["ret"] - res["base"]["2015-2022"])

    def test_mae_starts_after_entry(self):
        n = 60
        c = [100.0] * 15 + [96.0] + [98.0] * (n - 16)          # never below the entry close afterwards
        r = sd.run(days(n), c)["rows"][0]
        self.assertAlmostEqual(r["mae"], (98.0 / 96.0 - 1) * 100)

    def test_era_base(self):
        d = days(30)
        c = [100.0 + i for i in range(30)]
        b = sd.era_base(d, c, 10)
        exp = sum((c[t + 10] / c[t] - 1) * 100 for t in range(20)) / 20
        self.assertAlmostEqual(b["2015-2022"], exp)


def res(pooled_t=3.0, eras=(0.5, 0.5, 0.5, 0.5), gross=(1.0, 1.0, 1.0, 1.0)):
    names = [e[0] for e in sd.ERAS]
    return {"pooled": {"t": pooled_t}, "eras": {n: {"mean": m} for n, m in zip(names, eras, strict=True)},
            "gross": {n: {"mean": m} for n, m in zip(names, gross, strict=True)}}


class TestVerdict(unittest.TestCase):
    def test_pass(self):
        self.assertTrue(sd.passes(res()))

    def test_t_bar(self):
        self.assertFalse(sd.passes(res(pooled_t=2.3)))
        self.assertFalse(sd.passes(res(pooled_t=None)))

    def test_every_era_positive(self):
        self.assertFalse(sd.passes(res(eras=(0.5, 0.5, 0.5, -0.01))))
        self.assertFalse(sd.passes(res(eras=(-0.01, 0.5, 0.5, 0.5))))
        self.assertFalse(sd.passes(res(eras=(0.5, 0.5, None, 0.5))))

    def test_costs_in_recent_eras_only(self):
        self.assertFalse(sd.passes(res(gross=(1.0, 1.0, 0.05, 1.0))))
        self.assertFalse(sd.passes(res(gross=(1.0, 1.0, 1.0, 0.10))))
        self.assertTrue(sd.passes(res(gross=(0.0, 0.0, 0.2, 0.2))))

    def test_marker_decision(self):
        good, bad = res(), res(pooled_t=1.0)
        self.assertEqual(sd.decide(good, good)["marker"], "ADD_IN_SHADOW")
        self.assertEqual(sd.decide(good, bad), {"spy": "BOUNCE", "qqq": "NOT_CONFIRMED", "marker": "WAIT"})
        self.assertEqual(sd.decide(bad, good)["marker"], "DROP")


if __name__ == "__main__":
    unittest.main()
