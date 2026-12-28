"""R&D #141 recent record per stock: events, the trailing base, what is known at t, labels, the monthly
statistic, the placebo and the pre-registered verdict."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts", "backtesting"))
import recent_record_study as rr  # noqa: E402


def row(sig, t, day, edge):
    return {"sig": sig, "t": t, "day": day, "edge": edge}


class TestEvents(unittest.TestCase):
    def test_red3_fires_on_the_first_session_of_a_run_only(self):
        c = [10, 11, 10.5, 10.2, 10.0, 9.8, 9.9]  # falls at t=2,3,4,5: the 3rd fall is t=4
        self.assertEqual(rr.extra_events(c)["red3"], [4])

    def test_high52_needs_a_new_252_session_high_and_a_20_session_gap(self):
        c = [100.0] * 251 + [101.0, 100.0, 102.0] + [100.0] * 30 + [103.0]
        ev = rr.extra_events(c)["high52"]
        self.assertEqual(ev[0], 251)
        self.assertNotIn(253, ev)           # 2 sessions after the last high: inside the gap
        self.assertIn(284, ev)              # 31 sessions after: a new event


class TestTrailingBase(unittest.TestCase):
    def test_uses_only_outcomes_complete_by_t(self):
        x = [1.0] * 300
        base = rr.trailing_base(x, h=5, win=10)
        changed = list(x)
        for u in range(296, 300):           # u > t - h for t = 300 - 1: not known at t
            changed[u] = 1000.0
        self.assertEqual(rr.trailing_base(changed, h=5, win=10)[299], base[299])
        changed[294] = 1000.0                # u = t - h is known at t
        self.assertNotEqual(rr.trailing_base(changed, h=5, win=10)[299], base[299])

    def test_needs_half_the_window(self):
        x = [None] * 20 + [2.0] * 4 + [None] * 10
        self.assertIsNone(rr.trailing_base(x, h=1, win=10)[30])
        x = [2.0] * 40
        self.assertEqual(rr.trailing_base(x, h=1, win=10)[30], 2.0)


class TestRecord(unittest.TestCase):
    def setUp(self):
        self.rows = [row("gap_up", 0, "2010-01-04", 1.0), row("gap_up", 20, "2010-02-02", -1.0),
                     row("gap_down", 25, "2010-02-09", 5.0), row("gap_up", 40, "2010-03-03", 2.0),
                     row("gap_up", 55, "2010-03-24", 3.0)]

    def test_prior_edges_are_same_signal_complete_and_in_the_lookback(self):
        # at t=55, h=20: t=40 ends at 60 > 55 (not known yet); gap_down is another signal
        self.assertEqual(rr.prior_edges(self.rows, 4, h=20, lookback=252), [1.0, -1.0])
        self.assertEqual(rr.prior_edges(self.rows, 4, h=20, lookback=40), [-1.0])

    def test_classify(self):
        self.assertIsNone(rr.classify([1.0, 1.0]))
        self.assertEqual(rr.classify([1.0, 1.0, -1.0]), "HOT")        # 0.67
        self.assertEqual(rr.classify([1.0, -1.0, -1.0]), "COLD")      # 0.33
        self.assertEqual(rr.classify([1, 1, 1, -1, -1]), "HOT")       # 0.60 exactly
        self.assertEqual(rr.classify([1, 1, -1, -1, -1]), "COLD")     # 0.40 exactly
        self.assertEqual(rr.classify([1, 1, -1, -1]), "MID")
        self.assertEqual(rr.classify([5.0, -1.0, -1.0], "mean"), "HOT")
        self.assertEqual(rr.classify([1.0, -1.0, -1.0], "mean"), "COLD")

    def test_adwin_label_ignores_outcomes_completing_after_the_event(self):
        # at t=35, h=20: t=0, 5, 10 are complete (3 = MIN_PRIOR); t=30 ends at 50
        rows = [row("s", t, "2010-01-04", 1.0) for t in (0, 5, 10, 30)] + [row("s", 35, "2010-02-01", 0.0)]
        rows_late = [dict(r) for r in rows]
        rows_late[3]["edge"] = -1000.0       # t=30 ends at 50 > 35: unknown at the last event
        self.assertEqual(rr.adwin_labels(rows, 20)[4], rr.adwin_labels(rows_late, 20)[4])
        self.assertEqual(rr.adwin_labels(rows, 20)[4], "HOT")
        rows_known = [dict(r) for r in rows]
        rows_known[0]["edge"] = rows_known[1]["edge"] = -1000.0
        self.assertEqual(rr.adwin_labels(rows_known, 20)[4], "COLD")


def month_rows(month, hot_edges, other_edges, sig="gap_up", key="lab"):
    out = [{"sig": sig, "day": f"{month}-10", "edge": e, "out": e, key: "HOT"} for e in hot_edges]
    return out + [{"sig": sig, "day": f"{month}-11", "edge": e, "out": e, key: "COLD"} for e in other_edges]


class TestMonthly(unittest.TestCase):
    def test_hot_minus_rated_and_the_minimum_hot_count(self):
        rows = month_rows("2010-01", [2.0] * 5, [0.0] * 5) + month_rows("2010-02", [9.0] * 4, [0.0] * 5)
        rows.append({"sig": "gap_up", "day": "2010-01-12", "edge": 100.0, "out": 100.0, "lab": None})  # unrated
        d = rr.monthly_diff(rows)
        self.assertEqual(list(d), ["2010-01"])                         # Feb has 4 HOT < 5
        self.assertAlmostEqual(d["2010-01"], 2.0 - 1.0)
        self.assertAlmostEqual(rr.monthly_diff(rows, base_group="COLD")["2010-01"], 2.0)

    def test_the_evaluated_outcome_is_the_raw_return_not_the_records_edge(self):
        # 2026-12-15 artifact: edge = x - a base that overlaps the record, so a HOT record lowers edge by itself
        rows = [{"sig": "s", "day": "2010-01-10", "edge": -5.0, "out": 1.0, "lab": "HOT"} for _ in range(5)]
        rows += [{"sig": "s", "day": "2010-01-11", "edge": 0.0, "out": 1.0, "lab": "COLD"} for _ in range(5)]
        self.assertAlmostEqual(rr.monthly_diff(rows)["2010-01"], 0.0)
        self.assertEqual(rr.placebo_p(rows, 0.0, n=20), 1.0)

    def test_event_rows_carry_the_raw_outcome(self):
        days = [f"2010-01-{d:02d}" for d in range(1, 31)]
        x = [float(i) for i in range(30)]
        base = [10.0] * 30
        r = rr.event_rows(days, {"gap_up": [5]}, x, base, h=3, start="2000-01-01")[0]
        self.assertEqual((r["edge"], r["out"]), (-5.0, 5.0))

    def test_summary_splits_at_2016(self):
        s = rr.summarize({"2015-12": 1.0, "2016-01": -3.0, "2016-02": -1.0})
        self.assertEqual((s["months_first"], s["months_second"]), (1, 2))
        self.assertAlmostEqual(s["mean_second"], -2.0)


class TestPlacebo(unittest.TestCase):
    def rows(self, informative):
        out = []
        for m in range(1, 13):
            mo = f"2010-{m:02d}"
            edges = [float(i) for i in range(20)]
            for i, e in enumerate(edges):
                # uninformative: the HOT edges average 9.5, the same as all 20
                hot = (i >= 14) if informative else (i in (0, 5, 9, 10, 14, 19))
                out.append({"sig": "gap_up", "day": f"{mo}-10", "edge": e, "out": e, "lab": "HOT" if hot else "MID"})
        return out

    def test_labels_that_pick_the_best_edges_beat_the_shuffle(self):
        rows = self.rows(True)
        obs = rr.summarize(rr.monthly_diff(rows))["mean"]
        self.assertLess(rr.placebo_p(rows, obs, n=100), 0.05)

    def test_uninformative_labels_do_not(self):
        rows = self.rows(False)
        obs = rr.summarize(rr.monthly_diff(rows))["mean"]
        self.assertGreater(rr.placebo_p(rows, obs, n=100), 0.05)


class TestVerdict(unittest.TestCase):
    BASE = {"months": 120, "t": 2.5, "mean": 0.4, "mean_first": 0.3, "mean_second": 0.5}

    def v(self, p=0.01, **kw):
        return rr.verdict({**self.BASE, **kw}, p)

    def test_predicts(self):
        self.assertEqual(self.v(), "RECORD_PREDICTS")

    def test_every_condition_is_needed(self):
        self.assertEqual(self.v(months=59), "INCONCLUSIVE")
        self.assertEqual(self.v(t=1.95), "INCONCLUSIVE")
        self.assertEqual(self.v(mean_first=-0.1), "INCONCLUSIVE")   # one half against: not robust
        self.assertEqual(self.v(mean_second=-0.1), "INCONCLUSIVE")
        self.assertEqual(self.v(p=0.05), "INCONCLUSIVE")           # the shuffle does as well
        self.assertEqual(self.v(p=None), "INCONCLUSIVE")

    def test_reverses(self):
        self.assertEqual(self.v(t=-2.5, mean=-0.4, mean_first=-0.3, mean_second=-0.5), "RECORD_REVERSES")
        self.assertEqual(self.v(t=-2.5, mean=-0.4, mean_first=0.3, mean_second=-0.5), "INCONCLUSIVE")


if __name__ == "__main__":
    unittest.main()
