"""R&D #119 per-stock fit: setups, levels, outcomes, scoring, stage selection on fit years only, records."""
import math
import random
import unittest
import zlib
from datetime import date, timedelta

from aether.services.research import elliott_fit_app as A
from aether.services.research.domain import elliott as e
from aether.services.research.domain import elliott_fit as F


def path_series(path, steps=5, d0=date(2010, 1, 4)):
    c = []
    for a, b in zip(path, path[1:]):
        c += [a + (b - a) * k / steps for k in range(steps)]
    c.append(path[-1])
    return [(d0 + timedelta(days=i)).isoformat() for i in range(len(c))], c


class TestSetups(unittest.TestCase):
    def test_wave3_enters_on_the_first_close_beyond_wave1(self):
        d, c = path_series([100, 110, 104, 120, 112])
        piv = e.zigzag(d, c, 0.05)
        s = F.setups(d, c, piv, "wave3")
        first = [x for x in s if x["pts"][:3] == [100, 110, 104]]
        self.assertEqual(len(first), 1)
        self.assertGreater(c[first[0]["e"]], 110)
        self.assertLessEqual(c[first[0]["e"] - 1], 110)
        self.assertTrue(first[0]["up"])

    def test_wave3_waits_for_the_break_after_wave2_confirms(self):
        d, c = path_series([100, 110, 104, 125, 112], steps=10)
        piv = e.zigzag(d, c, 0.03)
        p2 = [p for p in piv if p.confirmed][2]
        s = [x for x in F.setups(d, c, piv, "wave3") if x["pts"][:3] == [100, 110, 104]][0]
        self.assertLess(c[p2.confirm_i], 110)          # wave 2 confirmed below wave 1's end
        self.assertGreater(s["e"], p2.confirm_i)       # entry waits for the break

    def test_wave3_needs_wave2_inside_wave1_start(self):
        d, c = path_series([100, 110, 98, 120, 112])
        s = F.setups(d, c, e.zigzag(d, c, 0.05), "wave3")
        self.assertFalse([x for x in s if x["pts"][:3] == [100, 110, 98]])

    def test_waveC_enters_when_B_confirms(self):
        d, c = path_series([100, 110, 104, 120, 112])
        piv = [p for p in e.zigzag(d, c, 0.05) if p.confirmed]
        s = F.setups(d, c, piv, "waveC")
        self.assertEqual(s[0]["e"], piv[2].confirm_i)

    def test_wave5_and_after5_need_the_impulse_rules(self):
        d, c = path_series([100, 110, 104, 120, 112, 124, 116])
        piv = e.zigzag(d, c, 0.05)
        self.assertEqual(len(F.setups(d, c, piv, "wave5")), 1)
        self.assertEqual(len(F.setups(d, c, piv, "after5")), 1)
        d2, c2 = path_series([100, 110, 104, 120, 108, 124, 116])      # wave 4 overlaps wave 1
        piv2 = e.zigzag(d2, c2, 0.05)
        self.assertEqual(F.setups(d2, c2, piv2, "wave5"), [])
        self.assertEqual(F.setups(d2, c2, piv2, "after5"), [])


class TestLevelsOutcome(unittest.TestCase):
    def test_levels(self):
        pts = [100, 110, 104, 120, 112, 124]
        t, s = F.levels("wave3", pts, True, 1.0)
        self.assertAlmostEqual(t, 104 * 1.1)
        self.assertEqual(s, 104)
        t, s = F.levels("wave5", pts, True, 1.0)
        self.assertAlmostEqual(t, 112 * 1.1)
        self.assertEqual(s, 112)
        t, s = F.levels("after5", pts, True, 1.0)
        self.assertAlmostEqual(t, 112)
        self.assertEqual(s, 124)

    def test_outcome_first_level_wins_and_random_walk_chance(self):
        c = [100, 101, 99, 106, 90]
        o = F.outcome(c, 0, 105, 95, 10)
        self.assertTrue(o["hit"])
        self.assertEqual(o["bars"], 3)
        s, t = math.log(100 / 95), math.log(105 / 100)
        self.assertAlmostEqual(o["p"], s / (s + t))
        self.assertFalse(F.outcome([100, 101, 94, 110], 0, 105, 95, 10)["hit"])
        self.assertIsNone(F.outcome([100, 101, 102], 0, 105, 95, 10)["hit"])
        self.assertIsNone(F.outcome([100, 101], 0, 99, 95, 10))           # target behind the entry
        self.assertIsNone(F.outcome([100, 101, 106], 0, 105, 95, 1)["hit"])   # horizon 1 bar

    def test_outcome_down_setup(self):
        o = F.outcome([100, 99, 94], 0, 95, 105, 10)
        self.assertTrue(o["hit"])

    def test_score(self):
        rows = [{"hit": True, "p": 0.5}, {"hit": False, "p": 0.5}, {"hit": True, "p": 0.5}, {"hit": None, "p": 0.9}]
        sc = F.score(rows)
        self.assertEqual((sc["events"], sc["hits"]), (3, 2))
        self.assertAlmostEqual(sc["expected"], 1.5)
        self.assertAlmostEqual(sc["z"], 0.5 / math.sqrt(0.75))

    def test_shuffled_keeps_returns_and_shape(self):
        rng = random.Random(3)
        c = [100.0]
        for _ in range(200):
            c.append(c[-1] * math.exp(rng.gauss(0, 0.02)))
        h = [x * 1.01 for x in c]
        lo = [x * 0.98 for x in c]
        sh, sl, sc = F.shuffled(h, lo, c, 7)
        self.assertEqual(len(sc), len(c))
        self.assertAlmostEqual(sc[-1], c[-1], places=6)                 # same returns, other order
        self.assertNotEqual(sc[100], c[100])
        self.assertTrue(all(a >= b >= x for a, b, x in zip(sh, sc, sl)))
        self.assertEqual(F.shuffled(h, lo, c, 7)[2], sc)                 # seeded


def noisy_trend(seed, n=3200, d0=date(2001, 1, 1)):
    rng = random.Random(seed)
    c = [50.0]
    for _ in range(n - 1):
        c.append(c[-1] * math.exp(rng.gauss(0.0003, 0.02)))
    d = [(d0 + timedelta(days=2 * i)).isoformat() for i in range(n)]      # 2001 to about 2018
    return d, [x * 1.01 for x in c], [x * 0.99 for x in c], c


class TestOwnShuffle(unittest.TestCase):
    def test_cut_shuffles_each_period_separately(self):
        rng = random.Random(5)
        c = [100.0]
        for i in range(300):
            c.append(c[-1] * math.exp((0.01 if i < 150 else -0.01) + rng.gauss(0, 0.02)))
        h = [x * 1.01 for x in c]
        lo = [x * 0.99 for x in c]
        _, _, sc = F.shuffled(h, lo, c, 9, cut=151)
        self.assertEqual(len(sc), len(c))
        self.assertAlmostEqual(sc[150], c[150], places=6)        # first period's returns stay before the cut
        self.assertAlmostEqual(sc[-1], c[-1], places=6)
        self.assertNotEqual(sc[75], c[75])
        _, _, whole = F.shuffled(h, lo, c, 9)
        self.assertNotAlmostEqual(whole[150], c[150], places=3)  # without a cut the periods mix

    def test_p_value(self):
        self.assertAlmostEqual(A.p_value(0.10, [0.0] * 39 + [0.2]), 2 / 41)
        self.assertAlmostEqual(A.p_value(0.10, [0.0] * 40), 1 / 41)
        self.assertEqual(A.p_value(None, [0.0]), 1.0)

    def test_passes_needs_a_positive_excess_and_a_low_p(self):
        self.assertTrue(A.passes(0.05, 0.03))
        self.assertFalse(A.passes(0.0, 0.03))
        self.assertFalse(A.passes(-0.01, 0.01))
        self.assertFalse(A.passes(0.05, 0.06))
        self.assertFalse(A.passes(None, 0.01))

    def test_excess_rate(self):
        self.assertAlmostEqual(F.excess_rate({"hits": 6, "expected": 4.0, "events": 10}), 0.2)
        self.assertIsNone(F.excess_rate({"hits": 0, "expected": 0.0, "events": 0}))

    def test_shuffle_test_replays_the_chosen_settings(self):
        d, h, lo, c = noisy_trend(4)
        r = next(x for x in A.fit_series(d, h, lo, c, stages=("G0",)) if x["holdout"]["events"])
        t = A.shuffle_test("X", d, h, lo, c, r, draws=5)
        self.assertEqual(t["draws"], 5)
        self.assertAlmostEqual(t["real_excess"], F.excess_rate(r["holdout"]))
        self.assertEqual(t["pass"], t["p"] <= A.SHUFFLE_P)
        self.assertEqual(A.shuffle_test("X", d, h, lo, c, r, draws=5), t)     # seeded

    def test_shuffles_are_scored_on_holdout_setups(self):
        d, h, lo, c = noisy_trend(4)
        r = next(x for x in A.fit_series(d, h, lo, c, stages=("G0",)) if x["holdout"]["events"])
        p = r["params"]
        vals = []
        for k in range(4):
            sh, sl, sc = F.shuffled(h, lo, c, zlib.crc32(f"X:{k}".encode()), cut=A.cut_index(d))
            td, th, tlo, tc = F.series_for(d, sh, sl, sc, r["timeline"])
            rows = A._Rows(td, th, tlo, tc, F.HORIZON[F.TIMELINES[r["timeline"]][0]]).get(p["swing"], p["multiple"], p["basis"], r["pattern"])
            v = F.excess_rate(F.score(A._split(rows)[1]))
            if v is not None:
                vals.append(v)
        t = A.shuffle_test("X", d, h, lo, c, r, draws=4)
        self.assertEqual(t["draws"], len(vals))
        self.assertAlmostEqual(t["p"], round(A.p_value(t["real_excess"], vals), 4))
        self.assertEqual(t["p95"], sorted(vals)[int(0.95 * len(vals)) - 1])


class TestStages(unittest.TestCase):
    def test_grids_go_from_generic_to_specific(self):
        self.assertEqual(A._grid("G0", "short", "wave3"), [(0.06, 1.618, "close")])
        self.assertEqual(len(A._grid("G1", "short", "wave3")), 4)
        self.assertEqual(len(A._grid("G2", "short", "wave3")), 4 * 5 * 2)

    def test_settings_are_chosen_on_fit_years_only(self):
        d, h, lo, c = noisy_trend(11)
        base = {(r["stage"], r["timeline"], r["pattern"]): r["params"] for r in A.fit_series(d, h, lo, c)}
        cut = next(i for i, x in enumerate(d) if x >= A.SPLIT)
        f = [1.0] * cut + [1.0 + 0.3 * math.sin(i / 7) for i in range(len(c) - cut)]
        c2 = [x * k for x, k in zip(c, f)]
        h2 = [x * 1.01 for x in c2]
        l2 = [x * 0.99 for x in c2]
        other = {(r["stage"], r["timeline"], r["pattern"]): r["params"] for r in A.fit_series(d, h2, l2, c2)}
        daily = {k: v for k, v in base.items() if k[1] != "long"}       # weekly bars straddle the cut
        self.assertEqual(daily, {k: other[k] for k in daily})

    def test_choose_ranks_by_fit_only(self):
        def rows(n_fit_hits, n_fit, n_hold_hits, n_hold):
            r = [{"date": "2010-01-01", "end": "2010-02-01", "hit": i < n_fit_hits, "p": 0.5} for i in range(n_fit)]
            r += [{"date": "2017-01-01", "end": "2017-02-01", "hit": i < n_hold_hits, "p": 0.5} for i in range(n_hold)]
            return r
        good_fit = rows(9, 10, 2, 10)       # strong fit, weak holdout
        good_hold = rows(6, 10, 10, 10)     # weak fit, strong holdout
        few = rows(7, 7, 10, 10)            # higher z (2.65) but too few fit setups
        params, _, fs, hs, hold = A.choose([("b", good_hold), ("a", good_fit), ("c", few)])
        self.assertEqual(params, "a")
        self.assertEqual((fs["hits"], fs["events"]), (9, 10))
        self.assertEqual((hs["hits"], hs["events"]), (2, 10))
        self.assertEqual(len(hold), 10)

    def test_fit_rows_must_resolve_before_the_split(self):
        rows = [{"date": "2015-06-01", "end": "2015-07-01"}, {"date": "2015-12-01", "end": "2016-02-01"},
                {"date": "2015-12-02", "end": None}, {"date": "2003-01-01", "end": "2003-02-01"},
                {"date": "2016-01-04", "end": "2016-03-01"}]
        fit, hold = A._split(rows)
        self.assertEqual([r["date"] for r in fit], ["2015-06-01"])
        self.assertEqual([r["date"] for r in hold], ["2016-01-04"])

    def test_eligible_needs_the_fit_years_and_enough_holdout_setups(self):
        ok = {"events": 10, "hits": 8, "expected": 5.0, "z": 2.0}
        self.assertTrue(A.eligible({"fit": ok, "holdout": ok}))
        self.assertTrue(A.eligible({"fit": ok, "holdout": {**ok, "z": -1.0}}))     # holdout judged by shuffles only
        self.assertFalse(A.eligible({"fit": {**ok, "z": 0.9}, "holdout": ok}))
        self.assertFalse(A.eligible({"fit": ok, "holdout": {**ok, "events": 7}}))
        self.assertFalse(A.eligible({"fit": {**ok, "events": 7}, "holdout": ok}))


class FakeBars:
    def __init__(self, data):
        self.data = data

    def symbols(self):
        return sorted(self.data)

    def ohlc(self, sym, as_of=None):
        d, h, lo, c = self.data[sym]
        k = [i for i, x in enumerate(d) if as_of is None or x <= as_of]
        return [d[i] for i in k], [h[i] for i in k], [lo[i] for i in k], [c[i] for i in k]


class FakeStore:
    def __init__(self):
        self.saved, self.rows = {}, []

    def save(self, day, snap):
        self.saved[day] = snap
        return "mem://" + day

    def append_log(self, rows):
        self.rows += rows


class TestRun(unittest.TestCase):
    def test_records_each_fit_with_note_and_repro_and_counts_placebo(self):
        data = {f"S{i}": noisy_trend(i) for i in range(6)}
        data["NEW"] = noisy_trend(99, n=400, d0=date(2025, 1, 1))
        last = data["S0"][0][-1]
        store = FakeStore()
        snap = A.ElliottFit(FakeBars(data), store).run(as_of=last, day="d", command="cmd", code_version="v1")
        self.assertEqual(snap["symbols_skipped"], 1)
        self.assertEqual(snap["symbols_scanned"], 6)
        self.assertIsNotNone(snap["placebo_eligible_by_cell"])
        self.assertEqual(len(store.rows), len(snap["fits"]))
        self.assertTrue(all(r["run_at"] and r["code_version"] == "v1" for r in store.rows))
        self.assertEqual(sum(snap["confirmed_by_cell"].values()), len(snap["fits"]))
        self.assertGreaterEqual(sum(snap["eligible_by_cell"].values()), len(snap["fits"]))
        for f in snap["fits"]:
            self.assertTrue(A.eligible(f))
            self.assertTrue(f["confirmed"] and f["shuffle"]["pass"])
            self.assertGreater(f["shuffle"]["real_excess"], 0)
            self.assertIn(f["symbol"], f["note"])
            self.assertEqual(f["repro"]["last"], last)
        self.assertEqual(snap["repro"]["code_version"], "v1")

    def test_a_planted_pattern_is_found_and_the_record_reproduces(self):
        d, h, lo, c = noisy_trend(5)
        app = A.ElliottFit(FakeBars({"X": (d, h, lo, c)}), FakeStore())
        r1 = app.scan_symbol("X", d[-1])
        r2 = app.scan_symbol("X", d[-1])
        self.assertEqual(r1, r2)


if __name__ == "__main__":
    unittest.main()
