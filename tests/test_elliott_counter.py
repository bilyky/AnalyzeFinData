"""R&D #119 S1: the deterministic Elliott counter and the easy-match catalog."""
import json
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from aether import ledgers
from aether.services.research.adapters.elliott_catalog_files import FileCatalogStore
from aether.services.research.adapters.ohlcv_files import OhlcvFileBars
from aether.services.research.domain import elliott as e
from aether.services.research.elliott_app import (EASY_MIN_CLEAN, ElliottCatalog, bars_since_last_pivot, is_easy,
                                                  is_fresh, tier)


def series(path, steps=5, tail=()):
    """Daily closes walking linearly between the pivot prices in `path`, then `tail`."""
    c = []
    for a, b in zip(path, path[1:]):
        c += [a + (b - a) * k / steps for k in range(steps)]
    c.append(path[-1])
    c += list(tail)
    d0 = date(2020, 1, 1)
    return [(d0 + timedelta(days=i)).isoformat() for i in range(len(c))], c


UP = [100, 110, 104, 120, 112, 124]          # a textbook up-impulse (w4 stays above w1's top, 110)


class TestZigzag(unittest.TestCase):
    def test_pivots_alternate_and_last_is_provisional(self):
        d, c = series(UP, tail=[120, 116, 111])
        piv = e.zigzag(d, c, 0.05)
        self.assertEqual([p.kind for p in piv], ["L", "H", "L", "H", "L", "H", "L"])
        self.assertEqual([round(p.price) for p in piv[:6]], UP)
        self.assertTrue(all(p.confirmed for p in piv[:-1]))
        self.assertFalse(piv[-1].confirmed)

    def test_small_moves_make_no_pivot(self):
        d, c = series([100, 103, 101, 104])
        self.assertLessEqual(len(e.zigzag(d, c, 0.10)), 1)

    def test_a_pullback_under_the_threshold_confirms_no_high(self):
        d, c = series([100, 120, 115])          # -4.2% from the high, threshold 5%
        piv = e.zigzag(d, c, 0.05)
        self.assertEqual([(p.kind, p.confirmed) for p in piv], [("L", True), ("H", False)])

    def test_weekly_keeps_the_last_close_of_each_week(self):
        d = ["2026-12-14", "2026-12-15", "2026-12-18", "2026-12-21"]
        self.assertEqual(e.weekly(d, [1, 2, 3, 4]), (["2026-12-18", "2026-12-21"], [3, 4]))


class TestRules(unittest.TestCase):
    def test_textbook_up_passes_every_rule(self):
        self.assertTrue(all(e.check_rules(UP, True).values()))

    def test_each_rule_fails_on_its_own_breach(self):
        self.assertFalse(e.check_rules([100, 110, 99, 120, 112, 124], True)["w2_inside_w1"])
        self.assertFalse(e.check_rules([100, 110, 104, 120, 108, 124], True)["w4_no_overlap"])
        self.assertFalse(e.check_rules([100, 120, 110, 125, 115, 140], True)["w3_not_shortest"])
        self.assertFalse(e.check_rules([100, 110, 104, 108, 106, 112], True)["w3_beyond_w1"])

    def test_down_impulse_is_the_mirror(self):
        down = [124, 112, 120, 104, 110, 100]
        self.assertTrue(all(e.check_rules(down, False).values()))

    def test_clean_score_peaks_at_the_fibonacci_targets(self):
        perfect = [100, 110, 103.82, 120, 113.82, 123.82]     # w2/w1 .618, w3/w1 1.618, w4/w3 .382, w5/w1 1.0
        _, clean = e.ratios_and_clean(perfect, True)
        _, rough = e.ratios_and_clean([100, 110, 109, 140, 139, 141], True)
        self.assertGreater(clean, 0.95)
        self.assertLess(rough, 0.5)


class TestProjection(unittest.TestCase):
    def test_log_projection_never_crosses_zero(self):
        self.assertGreater(e.project(80, 205, 100, 1.618), 0)      # a deep decline, projected further down
        self.assertAlmostEqual(e.project(100, 100, 110, 1.0), 110)


class TestCount(unittest.TestCase):
    def setUp(self):
        e.TIMELINES["t5"] = ("daily", 0.05)

    def tearDown(self):
        e.TIMELINES.pop("t5", None)

    def test_complete_five_waves(self):
        d, c = series(UP, tail=[120, 116, 111])
        s = e.count(d, c, "t5")
        self.assertEqual((s.stage, s.direction), ("complete5", "up"))
        self.assertEqual(len(s.pivots), 6)

    def test_in_wave5_with_target_and_progress(self):
        d, c = series(UP[:5] + [118])          # beyond the wave-4 low (112), wave 5 under way
        s = e.count(d, c, "t5")
        self.assertEqual(s.stage, "in_wave5")
        self.assertAlmostEqual(s.target, 112 * 1.1, places=3)          # wave 5 = wave 1 in percentage terms
        self.assertAlmostEqual(s.progress, (118 - 112) / (112 * 1.1 - 112), places=3)

    def test_in_wave3(self):
        d, c = series([100, 110, 104, 113])
        s = e.count(d, c, "t5")
        self.assertEqual(s.stage, "in_wave3")
        self.assertAlmostEqual(s.target, 104 * 1.1 ** 1.618, places=3)

    def test_overlap_is_a_diagonal_not_an_impulse(self):
        d, c = series([100, 120, 108, 124, 115, 126], tail=[122, 118, 113])
        self.assertEqual(e.count(d, c, "t5").stage, "diagonal5")

    def test_overlap_without_shrinking_waves_is_no_count(self):
        d, c = series([100, 120, 108, 124, 115, 140], tail=[135, 130, 125])   # w5 (25) > w3 (16): no diagonal
        self.assertNotIn(e.count(d, c, "t5").stage, ("diagonal5", "complete5"))

    def test_point_in_time_uses_only_the_bars_given(self):
        d, c = series(UP, tail=[120, 116, 111])
        full = e.count(d, c, "t5")
        cut = e.count(d[:12], c[:12], "t5")
        self.assertNotEqual(full.stage, cut.stage)


class FakeBars:
    def __init__(self, data):
        self.data = data

    def symbols(self):
        return sorted(self.data)

    def closes(self, symbol, as_of=None):
        d, c = self.data[symbol]
        keep = [i for i, x in enumerate(d) if as_of is None or x <= as_of]
        return [d[i] for i in keep], [c[i] for i in keep]


class FakeStore:
    def __init__(self):
        self.saved, self.rows = {}, []

    def save(self, day, snap):
        self.saved[day] = snap
        return f"mem://{day}"

    def append_log(self, rows):
        self.rows += rows


class TestCatalog(unittest.TestCase):
    def _long(self, path, tail=()):
        """A year of flat-ish history, then the pattern, so MIN_BARS is met."""
        d, c = series(path, steps=8, tail=tail)
        pre = 300
        d0 = date(2019, 1, 1)
        pd = [(d0 + timedelta(days=i)).isoformat() for i in range(pre)]
        start = date.fromisoformat(pd[-1]) + timedelta(days=1)
        d = [(start + timedelta(days=i)).isoformat() for i in range(len(c))]
        return pd + d, [path[0]] * pre + c

    def test_easy_match_is_recorded_with_details_and_logged(self):
        perfect = [100, 140, 115.3, 180, 155.3, 195.3]     # .618/1.618/.382/1.0, every swing over 12%
        bars = FakeBars({"GOOD": self._long(perfect, tail=[185, 175, 168]), "FLAT": self._long([100, 101, 100, 101])})
        store = FakeStore()
        last = bars.data["GOOD"][0][-1]
        snap = ElliottCatalog(bars, store).run(as_of=last, day="2026-12-21")
        good = [r for r in snap["easy"] if r["symbol"] == "GOOD" and r["timeline"] == "medium"]
        self.assertEqual(len(good), 1, snap["easy"])
        self.assertEqual(good[0]["stage"], "complete5")
        self.assertGreaterEqual(good[0]["clean"], EASY_MIN_CLEAN)
        self.assertEqual(len(good[0]["pivots"]), 6)
        self.assertFalse([r for r in snap["easy"] if r["symbol"] == "FLAT"])
        self.assertIn("2026-12-21", store.saved)
        self.assertTrue(any(r["symbol"] == "GOOD" and r["timeline"] == "medium" for r in store.rows))
        self.assertEqual(set(store.rows[0]), {"run_day", "run_at", "as_of", "code_version", "symbol", "timeline", "stage", "direction",
                                              "easy", "tier", "clean", "progress", "target", "last_price", "last_date",
                                              "pivots", "note", "repro"})

    def test_every_detection_is_recorded_with_a_note_and_repro(self):
        ragged = [100, 150, 130, 260, 220, 280]     # rules hold, ratios far from Fibonacci: a count, not easy
        bars = FakeBars({"RAG": self._long(ragged, tail=[260, 240, 230])})
        store = FakeStore()
        last = bars.data["RAG"][0][-1]
        snap = ElliottCatalog(bars, store).run(as_of=last, day="d", command="cmd", code_version="abc1234")
        rag = [r for r in snap["detected"] if r["symbol"] == "RAG" and r["timeline"] == "medium"]
        self.assertEqual(len(rag), 1)
        self.assertFalse(rag[0]["easy"])
        self.assertNotIn(rag[0], snap["easy"])
        self.assertEqual(len(store.rows), len(snap["detected"]))
        self.assertIn("5 waves done", rag[0]["note"])
        self.assertIn("150.00", rag[0]["note"])
        d, c = bars.closes("RAG", last)
        self.assertEqual(rag[0]["repro"]["bars"], len(c))
        self.assertEqual(rag[0]["repro"]["last"], last)
        self.assertEqual(snap["repro"]["code_version"], "abc1234")
        self.assertEqual(snap["repro"]["command"], "cmd")

    def test_verify_reproduces_and_flags_changed_bars(self):
        perfect = [100, 140, 115.3, 180, 155.3, 195.3]
        bars = FakeBars({"GOOD": self._long(perfect, tail=[185, 175, 168])})
        last = bars.data["GOOD"][0][-1]
        app = ElliottCatalog(bars, FakeStore())
        snap = app.run(as_of=last, day="d")
        self.assertTrue(snap["detected"])
        self.assertEqual(app.verify(snap), [])
        d, c = bars.data["GOOD"]
        bars.data["GOOD"] = (d, c[:-1] + [c[-1] * 1.01])
        self.assertTrue(app.verify(snap))
        bars.data["GOOD"] = (d, c)
        snap["detected"][0]["stage"] = "in_wave3"
        self.assertTrue(any("count differs" in p for p in app.verify(snap)))

    def test_describe_names_scale_stage_pivots_and_rules(self):
        d, c = series(UP, tail=[120, 116, 111])
        e.TIMELINES["t5"] = ("daily", 0.05)
        try:
            txt = e.describe(e.count(d, c, "t5"))
        finally:
            e.TIMELINES.pop("t5", None)
        for part in ("t5 (daily closes, 5% swings)", "up impulse", "5 waves done", "L 100.00", "H 124.00", "Rules: all pass"):
            self.assertIn(part, txt)
        self.assertEqual(e.describe(e.WaveState(timeline="short")), "")

    def test_short_history_is_skipped(self):
        d, c = series(UP)
        snap = ElliottCatalog(FakeBars({"NEW": (d, c)}), FakeStore()).scan()
        self.assertEqual((snap["symbols_counted"], snap["symbols_skipped"]), (0, 1))

    def test_stale_or_ragged_counts_are_not_easy(self):
        s = e.WaveState(timeline="medium", stage="complete5", clean=0.9)
        self.assertTrue(is_easy(s, 10))
        self.assertFalse(is_easy(s, 91))
        self.assertFalse(is_easy(e.WaveState(timeline="medium", stage="complete5", clean=0.59), 10))
        self.assertFalse(is_easy(e.WaveState(timeline="medium", stage="diagonal5", clean=0.9), 10))

    def test_stale_series_is_skipped(self):
        bars = FakeBars({"OLD": self._long([100, 140, 115.3, 180, 155.3, 195.3], tail=[185, 175, 168])})
        last = bars.data["OLD"][0][-1]
        later = (date.fromisoformat(last) + timedelta(days=30)).isoformat()
        snap = ElliottCatalog(bars, FakeStore()).scan(as_of=later)
        self.assertEqual((snap["symbols_counted"], snap["symbols_stale"], snap["easy"]), (0, 1, []))

    def test_freshness_window(self):
        self.assertTrue(is_fresh("2026-12-18", "2026-12-21"))
        self.assertTrue(is_fresh("2026-12-11", "2026-12-21"))
        self.assertFalse(is_fresh("2026-12-10", "2026-12-21"))
        self.assertFalse(is_fresh(None, "2026-12-21"))

    def test_strong_tier_needs_a_late_stage_and_three_ratios(self):
        r3 = {"w2/w1": 0.6, "w3/w1": 1.6, "w4/w3": 0.4}
        self.assertEqual(tier(e.WaveState(timeline="medium", stage="in_wave5", ratios=r3)), "strong")
        self.assertEqual(tier(e.WaveState(timeline="medium", stage="in_wave3", ratios={"w2/w1": 0.6})), "easy")
        self.assertEqual(tier(e.WaveState(timeline="medium", stage="complete5", ratios={"w2/w1": 0.6, "w3/w1": 1.6})), "easy")

    def test_bars_since_last_pivot_counts_on_the_timeline(self):
        d = [(date(2026, 1, 5) + timedelta(days=i)).isoformat() for i in range(21)]
        s = e.WaveState(timeline="short", pivots=[e.Pivot(15, d[15], 1.0, "H")])
        self.assertEqual(bars_since_last_pivot(s, d), 5)


class _Store:
    symbol_dir = "."

    def __init__(self, ts):
        self.ts = ts

    def series(self, symbol):
        return self.ts


def _bar(o, c, v=1000, **kw):
    return {"1. open": o, "2. high": max(o, c), "3. low": min(o, c), "4. close": c, "5. volume": v, **kw}


class TestBarAdapter(unittest.TestCase):
    def test_drops_placeholders_adjusts_splits_and_cuts_as_of(self):
        ts = {"2026-09-01": _bar(160, 160), "2026-09-02": _bar(160, 160),
              "2026-09-03": _bar(80, 82),                        # a 2-for-1 split: open and close both halve
              "2026-09-04": _bar(82, 84),
              "2026-09-05": _bar(84, 84, v=0),                   # placeholder (no volume)
              "2026-09-08": _bar(84, 85, provisional=True)}      # placeholder (marker)
        d, c = OhlcvFileBars(_Store(ts)).closes("APH")
        self.assertEqual(d, ["2026-09-01", "2026-09-02", "2026-09-03", "2026-09-04"])
        self.assertAlmostEqual(c[0], 160 * 82 / 160, places=6)   # back-adjusted onto the new scale
        self.assertEqual(c[-1], 84)
        d2, _ = OhlcvFileBars(_Store(ts)).closes("APH", as_of="2026-09-02")
        self.assertEqual(d2, ["2026-09-01", "2026-09-02"])

    def test_missing_symbol_is_empty(self):
        self.assertEqual(OhlcvFileBars(_Store(None)).closes("NONE"), ([], []))


class TestFileStore(unittest.TestCase):
    def test_snapshot_and_log(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = FileCatalogStore(tmp)
            p = store.save("2026-12-21", {"easy": []})
            self.assertEqual(json.loads(Path(p).read_text())["easy"], [])
            store.append_log([{"symbol": "X"}])
            lines = Path(ledgers.ELLIOTT_CATALOG_LOG_FILE).read_text().splitlines()
            self.assertEqual(json.loads(lines[-1]), {"symbol": "X"})


if __name__ == "__main__":
    unittest.main()
