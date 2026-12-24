"""Tests for scripts/backtesting/rsi2_pgr_combo_study.py (R&D #155)."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts", "backtesting"))

import rsi2_pgr_combo_study as st  # noqa: E402


def _tr(month, ex, pgr=6, gc=True, entry=None):
    return {"month": month, "ex": ex, "pgr": pgr, "gc": gc, "entry": entry or f"{month}-15"}


class TestInputs(unittest.TestCase):
    def test_sma_list(self):
        self.assertEqual(st.sma_list([1, 2, 3, 4], 2), [None, 1.5, 2.5, 3.5])

    def test_row_before_is_strictly_before(self):
        rows = {"2024-01-02": {"dailyPgr": 6}, "2024-01-03": {"dailyPgr": 2}}
        rd = sorted(rows)
        self.assertEqual(st.pgr_before(rows, rd, "2024-01-03"), 6)   # not the same-day 2
        self.assertIsNone(st.pgr_before(rows, rd, "2024-01-02"))     # nothing before

    def test_row_before_gap_limit(self):
        rows = {"2024-01-02": {"dailyPgr": 6}}
        self.assertEqual(st.pgr_before(rows, ["2024-01-02"], "2024-01-07"), 6)  # 5 days
        self.assertIsNone(st.pgr_before(rows, ["2024-01-02"], "2024-01-08"))   # 6 days

    def test_pgr_out_of_range_is_unknown(self):
        rows = {"2024-01-02": {"dailyPgr": 0}}
        self.assertIsNone(st.pgr_before(rows, ["2024-01-02"], "2024-01-03"))

    def test_golden_map(self):
        days = [f"d{i:03d}" for i in range(260)]
        up = {"days": days, "c": [100 + i for i in range(260)]}
        down = {"days": days, "c": [400 - i for i in range(260)]}
        self.assertTrue(st.golden_map(up)["d259"])
        self.assertFalse(st.golden_map(down)["d259"])
        self.assertNotIn("d198", st.golden_map(up))


class TestVerdict(unittest.TestCase):
    def test_branches(self):
        self.assertEqual(st.verdict(200, 20, 200, 20, 2.5, (0.1, 0.2)), "HELPS")
        self.assertEqual(st.verdict(200, 20, 200, 20, 2.5, (0.1, -0.2)), "INCONCLUSIVE")
        self.assertEqual(st.verdict(200, 20, 200, 20, -2.5, (-0.1, -0.2)), "HURTS")
        self.assertEqual(st.verdict(200, 20, 200, 20, 1.5, (0.1, 0.2)), "INCONCLUSIVE")

    def test_insufficient(self):
        self.assertEqual(st.verdict(99, 20, 200, 20, 3.0, (1, 1)), "INSUFFICIENT")
        self.assertEqual(st.verdict(200, 11, 200, 20, 3.0, (1, 1)), "INSUFFICIENT")
        self.assertEqual(st.verdict(200, 20, 200, 20, None, (1, 1)), "INSUFFICIENT")

    def test_bar_is_inclusive(self):
        self.assertEqual(st.verdict(200, 20, 200, 20, 1.96, (0.1, 0.1)), "HELPS")


class TestBootstrap(unittest.TestCase):
    def test_difference_and_sign(self):
        trades = []
        for m in range(1, 25):
            mo = f"2023-{m:02d}" if m <= 12 else f"2024-{m - 12:02d}"
            trades += [_tr(mo, 1.0 + 0.01 * m, pgr=7), _tr(mo, -1.0 + 0.01 * m, pgr=2)]
        d, t = st.month_boot_t(trades, lambda x: x["pgr"] >= 6, lambda x: x["pgr"] < 6, n=300)
        self.assertAlmostEqual(d, 2.0)
        self.assertGreater(t, 5)

    def test_empty_side(self):
        trades = [_tr("2023-01", 1.0, pgr=7)]
        self.assertEqual(st.month_boot_t(trades, lambda x: x["pgr"] >= 6, lambda x: x["pgr"] < 6, n=10), (None, None))

    def test_run_test_halves_split(self):
        trades = []
        for m in range(1, 13):
            trades += [_tr(f"2023-{m:02d}", 1.0, pgr=7), _tr(f"2023-{m:02d}", 0.0, pgr=2)]
            trades += [_tr(f"2025-{m:02d}", -1.0, pgr=7), _tr(f"2025-{m:02d}", 0.0, pgr=2)]
        r = st.run_test(trades, lambda x: x["pgr"] >= 6, lambda x: x["pgr"] < 6)
        self.assertEqual([round(h, 6) for h in r["halves"]], [1.0, -1.0])
        self.assertEqual(r["n_good"], 24)
        self.assertEqual(r["months_good"], 24)


class TestTrades(unittest.TestCase):
    def test_trade_pgr_from_prior_day_and_excess(self):
        n = 230
        days = [f"2024-{1 + i // 28:02d}-{1 + i % 28:02d}" for i in range(n)]
        c = [100.0 + i * 0.5 for i in range(n)]
        c[220], c[221] = c[219] - 6, c[219] - 9        # sharp 2-day drop -> RSI(2) < 5, still above 200-day
        c[222] = c[219] + 5                            # close back above the 5-day mean
        b = {"days": days, "idx": {d: i for i, d in enumerate(days)}, "o": list(c), "c": c}
        spy = {"days": days, "idx": dict(b["idx"]), "c": [100.0 + i for i in range(n)]}
        rows = {days[220]: {"dailyPgr": 7, "cmf": 0.1}, days[221]: {"dailyPgr": 1, "cmf": -0.1}}
        tr, _ = st.symbol_trades("X", b, spy, {}, rows, days[0], days[-1])
        self.assertEqual(len(tr), 1)
        t = tr[0]
        self.assertEqual(t["entry"], days[221])
        self.assertEqual(t["pgr"], 7)                  # the day before entry, not the entry day's 1
        sr = (spy["c"][222] / spy["c"][221] - 1) * 100
        self.assertAlmostEqual(t["ex_raw"], (c[222] / c[221] - 1) * 100 - sr)

    def test_winsorize_bounds(self):
        lo, hi = st.winsorize(list(range(101)))
        self.assertEqual((lo, hi), (1, 99))


if __name__ == "__main__":
    unittest.main()
