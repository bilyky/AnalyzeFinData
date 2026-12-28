"""R&D #119 S2: point-in-time finished counts and the forward-test arithmetic."""
import random
import unittest
from datetime import date, timedelta

from aether.services.research.domain import elliott as e
from scripts.backtesting import elliott_forward_study as s


def series(path, steps=5, tail=(), d0=date(2020, 1, 1)):
    c = []
    for a, b in zip(path, path[1:]):
        c += [a + (b - a) * k / steps for k in range(steps)]
    c.append(path[-1])
    c += list(tail)
    return [(d0 + timedelta(days=i)).isoformat() for i in range(len(c))], c


UP = [100, 110, 104, 120, 112, 124]


def walk(seed, n=360):
    rng = random.Random(seed)
    c = [100.0]
    for _ in range(n - 1):
        c.append(c[-1] * (1 + rng.gauss(0, 0.02)))
    d0 = date(2010, 1, 1)
    return [(d0 + timedelta(days=i)).isoformat() for i in range(n)], c


class TestFinishedEvents(unittest.TestCase):
    def setUp(self):
        e.TIMELINES["t5"] = ("daily", 0.05)

    def tearDown(self):
        e.TIMELINES.pop("t5", None)

    def test_dated_at_the_bar_that_confirms_the_sixth_pivot(self):
        d, c = series(UP, tail=[120, 116, 111])
        ev = e.finished_events(d, c, "t5")
        self.assertEqual(len(ev), 1)
        x = ev[0]
        self.assertEqual((x["kind"], x["direction"]), ("complete5", "up"))
        # 124 at bar 25; the first close <= 124 * 0.95 = 117.8 is 116 at bar 27
        self.assertEqual(x["i"], 27)
        self.assertEqual(x["date"], d[27])
        self.assertEqual(x["p4"], 112)

    def test_matches_count_on_every_prefix(self):
        """The event list is exactly where count() on bars 0..t first reports each finished count."""
        total = 0
        for seed in (1, 2, 3, 4):
            d, c = walk(seed)
            ev = e.finished_events(d, c, "t5")
            seen, first = set(), []
            for t in range(len(c)):
                st = e.count(d[:t + 1], c[:t + 1], "t5")
                if st.stage in ("complete5", "diagonal5"):
                    key = tuple(p.i for p in st.pivots)
                    if key not in seen:
                        seen.add(key)
                        first.append((t, st.stage, key))
            got = [(x["i"], x["kind"]) for x in ev]
            self.assertEqual(got, [(t, k) for t, k, _ in first], f"seed {seed}")
            total += len(got)
        self.assertGreater(total, 3)

    def test_later_bars_do_not_change_earlier_events(self):
        d, c = walk(7, 400)
        full = e.finished_events(d, c, "t5")
        cut = 250
        alt = c[:cut + 1] + [x * 1.5 for x in c[cut + 1:]]
        early = [x for x in full if x["i"] <= cut]
        self.assertEqual([x for x in e.finished_events(d, alt, "t5") if x["i"] <= cut], early)


class TestArithmetic(unittest.TestCase):
    def test_signed_excess_sign_cost_and_range(self):
        dates = ["a", "b", "c"]
        c = [100.0, 90.0, 80.0]
        spy = {"a": 100.0, "b": 100.0, "c": 110.0}
        # stock -20%, SPY +10%: excess -30%; after an up-impulse (sign -1) that is +30% minus cost
        self.assertAlmostEqual(s.signed_excess(c, 0, 2, spy, dates, -1), 0.30 - s.COST)
        self.assertAlmostEqual(s.signed_excess(c, 0, 2, spy, dates, 1), -0.30 - s.COST)
        self.assertIsNone(s.signed_excess(c, 1, 2, spy, dates, 1))
        self.assertIsNone(s.signed_excess(c, 0, 2, {"a": 100.0}, dates, 1))

    def test_sign_of(self):
        self.assertEqual((s.sign_of("up"), s.sign_of("down")), (-1, 1))

    def test_thin_keeps_one_per_gap_per_key(self):
        ev = [{"symbol": "A", "timeline": "short", "kind": "complete5", "e": x} for x in (10, 15, 31, 40)]
        ev.append({"symbol": "B", "timeline": "short", "kind": "complete5", "e": 12})
        kept = s.thin(ev, 20)
        self.assertEqual([(x["symbol"], x["e"]) for x in kept], [("A", 10), ("A", 31), ("B", 12)])

    def test_month_stats_averages_each_month_first(self):
        rows = [("2020-01-02", 1.0), ("2020-01-03", 3.0), ("2020-02-01", 4.0), ("2020-03-01", 6.0)]
        m = s.month_stats(rows)
        self.assertEqual((m["events"], m["months"]), (4, 3))
        self.assertAlmostEqual(m["mean"], (2 + 4 + 6) / 3)
        self.assertAlmostEqual(m["t"], 4.0 / (2.0 / 3 ** 0.5))
        self.assertEqual(m["hit"], 1.0)
        self.assertIsNone(s.month_stats([])["mean"])

    def test_judge_needs_every_condition(self):
        good = {"mean": 0.01, "t": 2.5}
        dirs = {"up": 0.01, "down": 0.02}
        self.assertTrue(s.judge(good, good, 0.01, 0.005, dirs)["pass"])
        self.assertFalse(s.judge(good, {"mean": 0.01, "t": 1.9}, 0.01, 0.005, dirs)["pass"])
        self.assertFalse(s.judge({"mean": -0.01, "t": 3.0}, good, 0.01, 0.005, dirs)["pass"])
        self.assertFalse(s.judge(good, good, 0.004, 0.005, dirs)["pass"])
        self.assertFalse(s.judge(good, good, 0.01, 0.005, {"up": -0.001, "down": 0.02})["pass"])
        self.assertFalse(s.judge(good, good, 0.01, None, dirs)["pass"])

    def test_reach_looks_toward_the_predicted_side(self):
        c = [100.0] * 5 + [95.0] + [100.0] * 70
        self.assertTrue(s.reach(c, 0, 96.0, -1))
        self.assertTrue(s.reach(c, 0, 99.0, 1))
        self.assertFalse(s.reach(c, 0, 101.0, 1))
        self.assertIsNone(s.reach(c[:30], 0, 96.0, -1))

    def test_spy_regime(self):
        c = [100.0] * 199 + [50.0, 200.0]
        d = [str(i) for i in range(len(c))]
        r = s.spy_regime(d, c)
        self.assertNotIn("198", r)
        self.assertEqual((r["199"], r["200"]), ("below", "above"))


class FakeBars:
    def __init__(self, data):
        self.data = data

    def closes(self, sym, as_of=None):
        return self.data.get(sym, ([], []))

    def symbols(self):
        return list(self.data)


class TestCollect(unittest.TestCase):
    def setUp(self):
        e.TIMELINES["t5"] = ("daily", 0.05)

    def tearDown(self):
        e.TIMELINES.pop("t5", None)

    def test_entry_is_the_next_bar_after_the_count_is_known(self):
        d, c = series([100] * 2 + UP, tail=[120, 116, 111] + [110.0] * 300, d0=date(2010, 1, 1))
        spy = {x: 100.0 for x in d}
        events, series_ = s.collect(FakeBars({"X": (d, c)}), ["X"], spy)
        mine = [x for x in events if x["timeline"] == "t5"]
        self.assertEqual(len(mine), 1)
        x = mine[0]
        self.assertEqual(x["e"], d.index(x["date"]) + 1)
        self.assertEqual(x["entry_date"], d[x["e"]])
        self.assertAlmostEqual(x["x20"], -1 * (c[x["e"] + 20] / c[x["e"]] - 1) - s.COST)
        self.assertIn("X", series_)

    def test_events_before_the_start_are_dropped(self):
        d, c = series([100] * 2 + UP, tail=[120, 116, 111] + [110.0] * 300, d0=date(2001, 1, 1))
        events, _ = s.collect(FakeBars({"X": (d, c)}), ["X"], {x: 100.0 for x in d})
        self.assertEqual([x for x in events if x["timeline"] == "t5"], [])


if __name__ == "__main__":
    unittest.main()
