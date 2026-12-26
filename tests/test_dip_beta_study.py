"""Tests for scripts/backtesting/dip_beta_study.py (R&D #142): event detection and spacing, the control
grid, beta, eligibility and the trade return (next open to the 10th close), the within-date groups,
drawdown, the permutation p and the verdict (each condition can fail it)."""
import datetime
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts", "backtesting"))
import dip_beta_study as db  # noqa: E402


def days(n, start=datetime.date(2020, 1, 1)):
    return [(start + datetime.timedelta(days=i)).isoformat() for i in range(n)]


def bars(closes, opens=None, ds=None):
    ds = ds or days(len(closes))
    return {"days": ds, "idx": {d: i for i, d in enumerate(ds)}, "c": list(closes), "o": list(opens or closes)}


class TestEvents(unittest.TestCase):
    def test_threshold_and_spacing(self):
        c = [100.0] * 15 + [96.0] * 30           # t=15: 96/100-1 = -4% vs 10 sessions back
        ev = db.find_events(c)
        self.assertEqual(ev[0], 15)
        self.assertTrue(all(b - a >= db.HORIZON for a, b in zip(ev, ev[1:])))
        self.assertEqual(db.find_events([100.0] * 15 + [97.5] * 5), [])     # -2.5% is not a dip

    def test_exactly_minus_three_counts(self):
        self.assertEqual(db.find_events([100.0] * 10 + [97.0]), [10])

    def test_control_grid_skips_event_windows(self):
        ctrl = db.control_dates(100, [30], start=0)
        self.assertTrue(all(not (30 <= i <= 40) for i in ctrl))
        self.assertIn(20, ctrl)
        self.assertIn(50, ctrl)


class TestBetaAndRow(unittest.TestCase):
    def test_beta_slope(self):
        m = [0.01, -0.02, 0.015, -0.005, 0.02]
        self.assertAlmostEqual(db.beta([2 * x for x in m], m), 2.0)
        self.assertAlmostEqual(db.beta([-x + 0.001 for x in m], m), -1.0)
        self.assertIsNone(db.beta([0.01, 0.02], [0.0, 0.0]))

    def _spy(self, n):
        c = [100.0 * (1.01 if i % 2 else 0.995) ** (i % 7) + i * 0.01 for i in range(n)]
        return days(n), c

    def test_row_beta_and_trade_return(self):
        n = db.MIN_HISTORY + 40
        sd, sc = self._spy(n)
        stock = [50.0 * (sc[i] / sc[0]) ** 2 for i in range(n)]       # ~ beta 2 in log terms
        opens = list(stock)
        t = db.MIN_HISTORY + 5
        opens[t + 1] = 40.0
        stock[t + db.HORIZON] = 44.0
        r = db.stock_row(bars(stock, opens, sd), sd, sc, t)
        self.assertGreater(r[0], 1.5)
        self.assertAlmostEqual(r[2], 10.0)                        # 44 / 40 - 1, open t+1 to close t+10

    def test_beta_uses_no_future_bar(self):
        n = db.MIN_HISTORY + 40
        sd, sc = self._spy(n)
        stock = [50.0 * (sc[i] / sc[0]) ** 2 for i in range(n)]
        t = db.MIN_HISTORY + 5
        base = db.stock_row(bars(stock, None, sd), sd, sc, t)
        moved = list(stock)
        moved[t + 1] = stock[t] * 3                                # a huge move the day after the signal
        r = db.stock_row(bars(moved, stock, sd), sd, sc, t)
        self.assertAlmostEqual(r[0], base[0])                     # beta window ends at t

    def test_row_ineligible(self):
        n = db.MIN_HISTORY + 40
        sd, sc = self._spy(n)
        t = db.MIN_HISTORY + 5
        self.assertIsNone(db.stock_row(bars([4.0] * n, ds=sd), sd, sc, t))           # under $5
        self.assertIsNone(db.stock_row(bars([50.0] * n, ds=sd), sd, sc, 100))        # short history
        gap = [d for k, d in enumerate(sd) if k != t + 3]
        cl = [50.0 + k * 0.1 for k in range(len(gap))]
        self.assertIsNone(db.stock_row(bars(cl, ds=gap), sd, sc, t))                 # missing bar in window
        big = [50.0] * n
        big[t + db.HORIZON] = 150.0
        self.assertEqual(db.stock_row(bars(big, ds=sd), sd, sc, t), ("bad",))       # > +100% dropped


class TestGroupsAndStats(unittest.TestCase):
    def test_date_stats_terciles(self):
        rows = [(f"S{i}", float(i), 0.0, float(i)) for i in range(30)]
        hb, al, lb, top = db.date_stats(rows)
        self.assertAlmostEqual(hb, sum(range(20, 30)) / 10)
        self.assertAlmostEqual(al, sum(range(30)) / 30)
        self.assertAlmostEqual(lb, sum(range(10)) / 10)
        self.assertEqual(len(top), 10)
        self.assertIsNone(db.date_stats(rows[:29]))

    def test_date_stats_vol_key_and_drop(self):
        rows = [(f"S{i}", 0.0, float(i), float(-i)) for i in range(30)]
        hb, _, _, _ = db.date_stats(rows, key=1)
        self.assertAlmostEqual(hb, -sum(range(20, 30)) / 10)
        self.assertIsNone(db.date_stats(rows, drop_syms={"S0"}))

    def test_max_drawdown(self):
        self.assertAlmostEqual(db.max_drawdown([10, -50, 20]), -50.0)
        self.assertEqual(db.max_drawdown([1, 2, 3]), 0.0)

    def test_permutation_p(self):
        ctrl = [0.0] * 50 + [1.0] * 50
        self.assertLess(db.permutation_p(1.0, ctrl, 10), 0.01)
        self.assertGreater(db.permutation_p(0.0, ctrl, 10), 0.99)
        self.assertIsNone(db.permutation_p(1.0, [], 10))


def eras(*means):
    return {f"{a}-{z}": {"mean": m} for (a, z), m in zip(db.ERAS, means, strict=True)}


class TestVerdict(unittest.TestCase):
    GOOD = dict(e1={"mean": 1.0, "t_hac1": 3.0}, eras=eras(1, 1, 1, -0.5), e2_mean=0.5, dip_effect=0.8, perm_p=0.01)

    def v(self, **kw):
        return db.verdict(**{**self.GOOD, **kw})

    def test_edge(self):
        self.assertEqual(self.v(), "EDGE")

    def test_t_below_bar(self):
        self.assertEqual(self.v(e1={"mean": 1.0, "t_hac1": 1.9}), "INCONCLUSIVE")

    def test_eras(self):
        self.assertEqual(self.v(eras=eras(1, 1, -0.5, -0.5)), "INCONCLUSIVE")     # only 2 of 4 positive
        self.assertEqual(self.v(eras=eras(1, 1, 1, -1.2)), "INCONCLUSIVE")        # an era below -1.0
        self.assertEqual(self.v(eras=eras(1, 1, 1, None)), "INCONCLUSIVE")        # an era missing

    def test_vs_spy(self):
        self.assertEqual(self.v(e2_mean=-0.1), "INCONCLUSIVE")

    def test_beta_only(self):
        self.assertEqual(self.v(perm_p=0.2), "BETA_ONLY")
        self.assertEqual(self.v(dip_effect=-0.1), "BETA_ONLY")

    def test_no_edge(self):
        self.assertEqual(self.v(e1={"mean": -0.1, "t_hac1": -0.5}), "NO_EDGE")
        self.assertEqual(self.v(e1={"mean": 0.0, "t_hac1": 0.0}), "NO_EDGE")

    def test_risk_flag(self):
        self.assertEqual(db.risk_flag(-40.0, -20.0), "RISKY")
        self.assertEqual(db.risk_flag(-25.0, -20.0), "OK")


if __name__ == "__main__":
    unittest.main()
