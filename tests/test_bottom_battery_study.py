"""Tests for scripts/backtesting/bottom_battery_study.py (R&D #151): signal rules, spacing, the hit-rate statistic,
Benjamini-Hochberg and the verdict."""
import math
import os
import sys
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "scripts", "backtesting")))
import bottom_battery_study as b  # noqa: E402


def flat(n, v=100.0):
    return [v] * n


class TestHelpers(unittest.TestCase):
    def test_first_fires_gap(self):
        cond = [False, True, True, False] + [False] * 16 + [True, True]
        self.assertEqual(b.first_fires(cond, 20), [1, 21])
        self.assertEqual(b.first_fires(cond, 2), [1, 20])

    def test_rolling_mean_matches_sma(self):
        x = [float(i * i % 7) for i in range(30)]
        rm = b.rolling_mean(x, 5)
        for t in range(30):
            self.assertEqual(rm[t] is None, b.sma(x, t, 5) is None)
            if rm[t] is not None:
                self.assertAlmostEqual(rm[t], b.sma(x, t, 5))

    def test_near_low(self):
        c = [100, 99, 98, 101] + [100] * 20
        self.assertTrue(b.near_low(c, 0, h=3))
        c2 = [100, 99, 96.9, 101] + [100] * 20
        self.assertFalse(b.near_low(c2, 0, h=3))


class TestIndexSignals(unittest.TestCase):
    def run_sig(self, c, o=None, h=None, lo=None, v=None):
        n = len(c)
        return b.index_signals(o or [None] * n, h or [None] * n, lo or [None] * n, c, v or [1.0] * n)

    def test_down5_and_td9(self):
        c = flat(10) + [100 - i for i in range(1, 12)]
        s = self.run_sig(c)
        self.assertEqual([t for t, x in enumerate(s["down5"]) if x][0], 14)   # 5th lower close
        self.assertEqual([t for t, x in enumerate(s["td9"]) if x], [18])      # 9th close below c[t-4]

    def test_dd10_cross_once(self):
        c = flat(300) + [95, 91, 89.9, 85, 92, 89]
        s = self.run_sig(c)
        self.assertEqual([t for t, x in enumerate(s["dd10_cross"]) if x], [302, 305])

    def test_cap_volume(self):
        c = flat(60) + [97.9]
        v = [100.0] * 60 + [200.0]
        self.assertTrue(self.run_sig(c, v=v)["cap_volume"][60])
        self.assertFalse(self.run_sig(flat(60) + [98.1], v=v)["cap_volume"][60])
        self.assertFalse(self.run_sig(c, v=[100.0] * 60 + [199.0])["cap_volume"][60])

    def test_key_reversal_and_hammer(self):
        n = 25
        c, lo, h, o = flat(n), flat(n, 99.0), flat(n, 101.0), flat(n)
        lo[24], c[24], o[24], h[24] = 95.0, 100.5, 100.0, 100.6
        s = self.run_sig(c, o=o, h=h, lo=lo)
        self.assertTrue(s["key_reversal"][24])
        self.assertTrue(s["hammer"][24])
        c2 = list(c)
        c2[24] = 99.9                                   # close below prior close: no key reversal
        self.assertFalse(self.run_sig(c2, o=o, h=h, lo=lo)["key_reversal"][24])

    def test_hammer_needs_top_third_close(self):
        n = 25
        c, lo, h, o = flat(n), flat(n, 99.0), flat(n, 101.0), flat(n)
        lo[24], o[24], c[24], h[24] = 95.0, 98.0, 98.2, 101.0   # shadow 3.0 >= 2x body 0.2, close at 54% of range
        self.assertFalse(self.run_sig(c, o=o, h=h, lo=lo)["hammer"][24])

    def test_back_above200(self):
        c = flat(230, 100.0)
        c[200:225] = [90.0] * 25
        c[225] = 120.0
        s = self.run_sig(c)
        self.assertTrue(s["back_above200"][225])
        self.assertFalse(any(s["back_above200"][:225]))

    def test_back_above200_needs_twenty_below(self):
        c = flat(230, 100.0)
        c[215:225] = [90.0] * 10
        c[225] = 120.0
        self.assertFalse(self.run_sig(c)["back_above200"][225])


class TestOtherSignals(unittest.TestCase):
    def test_vix(self):
        vix = [20.0] * 50 + [31.0, 29.0, None]
        s = b.vix_signals(vix, [None] * 53)
        self.assertTrue(s["vix_ge30"][50])
        self.assertTrue(s["vix_spike"][50])           # 31 >= 1.5 x 20
        self.assertTrue(s["vix_back_below30"][51])
        self.assertFalse(s["vix_ge30"][52])

    def test_term_structure(self):
        s = b.vix_signals([20, 21, 22, 23, 19.0], [20.5, 20, 20, 20, 20])
        self.assertEqual([t for t, x in enumerate(s["term_inversion"]) if x], [1])
        self.assertEqual([t for t, x in enumerate(s["inversion_end"]) if x], [4])

    def row(self, adv, dec, uv, dv, a50=50, nl=0):
        return {"n": 300, "n50": 100, "a50": a50, "n200": 100, "a200": 50, "n252": 100, "nl": nl,
                "adv": adv, "dec": dec, "uv": uv, "dv": dv}

    def test_lowry_trin_breadth_levels(self):
        rows = [self.row(100, 100, 1.0, 1.0)] * 9 + [self.row(10, 290, 5.0, 95.0, a50=10, nl=25)]
        s = b.breadth_signals(rows)
        self.assertTrue(s["lowry90"][9])
        self.assertFalse(s["lowry90"][8])
        self.assertTrue(s["pct50_lt15"][9])
        self.assertTrue(s["newlows_ge20"][9])
        self.assertFalse(s["trin10_ge13"][9])
        self.assertFalse(b.breadth_signals([self.row(100, 200, 50.0, 50.0)] * 10)["trin10_ge13"][9])   # TRIN 0.5
        self.assertTrue(b.breadth_signals([self.row(100, 100, 30.0, 70.0)] * 10)["trin10_ge13"][9])    # TRIN 2.33

    def test_lowry_needs_ninety(self):
        self.assertFalse(b.breadth_signals([self.row(50, 250, 15.0, 85.0)])["lowry90"][0])

    def test_zweig_thrust(self):
        rows = [self.row(30, 70, 1, 1)] * 15 + [self.row(95, 5, 1, 1)] * 10
        fired = [t for t, x in enumerate(b.breadth_signals(rows)["zweig_thrust"]) if x]
        self.assertTrue(fired)
        self.assertGreater(fired[0], 15)
        slow = [self.row(30, 70, 1, 1)] * 15 + [self.row(55, 45, 1, 1)] * 40 + [self.row(95, 5, 1, 1)] * 10
        self.assertFalse(any(b.breadth_signals(slow)["zweig_thrust"][56:]))   # started above 0.40: no thrust

    def test_midterm_and_tom(self):
        days = ["2022-09-30", "2022-10-03", "2022-10-04", "2023-10-02", "2026-10-01"]
        s = b.calendar_signals(days)
        self.assertEqual(s["midterm_oct"], [False, True, False, False, True])
        self.assertEqual(s["turn_of_month"], [True, False, True, True, True])

    def test_coppock_turn_up_below_zero(self):
        days, c = [], []
        price = 100.0
        for m in range(60):
            price *= 0.97 if 20 <= m < 40 else 1.01
            days.append(f"{2000 + m // 12}-{m % 12 + 1:02d}-28")
            c.append(price)
        fired = [t for t, x in enumerate(b.coppock_signal(days, c)) if x]
        self.assertTrue(fired)
        self.assertTrue(all(t >= 40 for t in fired))


class TestStats(unittest.TestCase):
    def test_evaluate_lift_and_z(self):
        days = [f"2000-{(i // 28) % 12 + 1:02d}-{i % 28 + 1:02d}" for i in range(400)]
        c = [100.0 + (i % 40) for i in range(400)]      # rises 39 days, drops, repeats
        res = b.evaluate([0, 40, 80], days, c, ("2000-01-01", (("all", "2000-01-01", "2000-12-31"),)))
        self.assertEqual(res["n"], 3)
        self.assertAlmostEqual(res["hit"], 1.0)
        self.assertAlmostEqual(res["lift"], 1.0 - res["base_hit"])
        self.assertGreater(res["z"], 0)

    def test_p_is_one_sided(self):
        days = [f"2000-{(i // 28) % 12 + 1:02d}-{i % 28 + 1:02d}" for i in range(400)]
        c = [100.0 + (i % 40) for i in range(400)]
        res = b.evaluate(list(range(0, 360, 40)), days, c, ("2000-01-01", (("all", "2000-01-01", "2000-12-31"),)))
        self.assertIsNotNone(res["z"])
        self.assertAlmostEqual(res["p"], 0.5 * math.erfc(res["z"] / math.sqrt(2)))

    def test_degenerate_base_gives_no_z(self):
        days = [f"2000-01-{i % 28 + 1:02d}" for i in range(60)]
        res = b.evaluate([0], days, [100.0] * 60, ("2000-01-01", (("all", "2000-01-01", "2000-12-31"),)))
        self.assertIsNone(res["z"])
        self.assertEqual(b.verdict({**res, "n": 0}, False), "INSUFFICIENT")

    def test_bh(self):
        self.assertEqual(b.bh_pass({"a": 0.001, "b": 0.02, "c": 0.04, "d": 0.5}, 0.05), {"a", "b"})
        self.assertEqual(b.bh_pass({"a": 0.3, "b": 0.5}), set())

    def good(self):
        return {"n": 40, "lift": 0.15, "mean": 2.0, "base_mean": 1.0,
                "eras": {"x": {"n": 10, "lift": 0.1}, "y": {"n": 5, "lift": -0.2}}}

    def test_verdict(self):
        self.assertEqual(b.verdict(self.good(), True), "HIGH_PROB")      # era y has < 8 signals: ignored
        self.assertEqual(b.verdict(self.good(), False), "NO")
        for k, v in (("lift", 0.099), ("mean", 0.9)):
            r = self.good()
            r[k] = v
            self.assertEqual(b.verdict(r, True), "NO", k)
        r = self.good()
        r["eras"]["y"]["n"] = 8
        self.assertEqual(b.verdict(r, True), "NO")
        r = self.good()
        r["n"] = 29
        self.assertEqual(b.verdict(r, True), "INSUFFICIENT")
        r = self.good()
        r["n"], r["lift"] = 30, 0.10
        self.assertEqual(b.verdict(r, True), "HIGH_PROB")


if __name__ == "__main__":
    unittest.main()
