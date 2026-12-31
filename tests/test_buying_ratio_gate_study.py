"""Tests for scripts/backtesting/buying_ratio_gate_study.py (R&D #150): per-day cut-offs, the admit gate, the
panel mapping from process_symbol rows and the two-arm verdict rule."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "scripts", "backtesting")))
import buying_ratio_gate_study as g  # noqa: E402


BR = {"A": {"d1": 1.0, "d2": 5.0}, "B": {"d1": 2.0, "d2": 4.0}, "C": {"d1": 3.0, "d2": None},
      "D": {"d1": 4.0}}


class TestCutoffs(unittest.TestCase):
    def test_median_and_third_per_day(self):
        half = g.day_cutoffs(BR, 0.5)
        self.assertAlmostEqual(half["d1"], 2.5)
        self.assertAlmostEqual(half["d2"], 4.5)          # None ignored
        third = g.day_cutoffs(BR, 2.0 / 3.0)
        self.assertAlmostEqual(third["d1"], 3.0)

    def test_admit(self):
        adm = g.make_admit(BR, g.day_cutoffs(BR, 0.5))
        self.assertFalse(adm("A", "d1"))
        self.assertFalse(adm("B", "d1"))
        self.assertTrue(adm("C", "d1"))
        self.assertTrue(adm("D", "d1"))
        self.assertTrue(adm("A", "d2"))
        self.assertFalse(adm("C", "d2"))                 # no buying ratio -> blocked
        self.assertFalse(adm("Z", "d1"))                 # unknown symbol
        self.assertFalse(adm("A", "d9"))                 # no cut-off that day

    def test_admit_at_cutoff(self):
        adm = g.make_admit({"A": {"d": 2.0}}, {"d": 2.0})
        self.assertTrue(adm("A", "d"))

    def test_counting(self):
        f, st = g.counting(lambda s, d: s == "A")
        f("A", "d"), f("B", "d"), f("C", "d")
        self.assertEqual(st, {"calls": 3, "blocked": 2})


class TestPanel(unittest.TestCase):
    def test_symbol_rows_maps_br_s10_l60(self):
        rows = [("2024-01-02", 3.5, 1.0, 2.0) + (0,) * 12, ("2024-01-03", -1.0, 0.5, -0.5) + (0,) * 12]
        with mock.patch.object(g._br, "load_ohlcv", return_value={"x": 1}), \
                mock.patch.object(g._br, "process_symbol", return_value=rows):
            sym, s, b = g.symbol_rows(("AAA", 2023))
        self.assertEqual(sym, "AAA")
        self.assertEqual(s, {"2024-01-02": [1.0, 2.0], "2024-01-03": [0.5, -0.5]})
        self.assertEqual(b, {"2024-01-02": 3.5, "2024-01-03": -1.0})

    def test_no_ohlcv(self):
        with mock.patch.object(g._br, "load_ohlcv", return_value={}):
            self.assertEqual(g.symbol_rows(("AAA", 2023)), ("AAA", {}, {}))


class TestDecide(unittest.TestCase):
    def test_lone_pass_with_reversal_is_inconclusive(self):
        d = g.decide({"br_top_half": "BETTER_THAN", "br_top_third": "WORSE_THAN"})
        self.assertTrue(d["br_top_half"].startswith("INCONCLUSIVE"))
        self.assertEqual(d["br_top_third"], "WORSE_THAN")

    def test_pass_stands_otherwise(self):
        d = g.decide({"br_top_half": "BETTER_THAN", "br_top_third": "INCONCLUSIVE"})
        self.assertEqual(d["br_top_half"], "BETTER_THAN")
        d = g.decide({"br_top_half": "BETTER_THAN", "br_top_third": "BETTER_THAN"})
        self.assertEqual(d, {"br_top_half": "BETTER_THAN", "br_top_third": "BETTER_THAN"})


if __name__ == "__main__":
    unittest.main()
