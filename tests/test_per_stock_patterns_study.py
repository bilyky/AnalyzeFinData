"""R&D #127 per-stock patterns: the t p-value, events, windows, the same-window base, the decision and verdict."""
import datetime
import os
import random
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts", "backtesting"))
import per_stock_patterns_study as ps  # noqa: E402


def bars(days, closes, opens=None):
    opens = opens or closes
    return {"days": days, "idx": {d: i for i, d in enumerate(days)}, "o": list(opens), "c": list(closes),
            "h": list(closes), "l": list(closes), "v": [1.0] * len(days)}


DAYS = ["2010-01-27", "2010-01-28", "2010-01-29", "2010-02-01", "2010-02-02", "2010-02-03"]


class TestT(unittest.TestCase):
    def test_known_values(self):
        self.assertAlmostEqual(ps.t_sf(2.0, 10), 0.03669, places=4)
        self.assertAlmostEqual(ps.t_sf(0.0, 5), 0.5, places=6)
        self.assertAlmostEqual(ps.t_sf(-2.0, 10), 1 - 0.03669, places=4)
        self.assertAlmostEqual(ps.t_sf(1.96, 100000), 0.025, places=3)

    def test_stats_two_sided(self):
        st = ps.stats([1.0, 2.0, 3.0, 2.0, 1.5])
        self.assertEqual(st["n"], 5)
        self.assertAlmostEqual(st["mean"], 1.9)
        self.assertAlmostEqual(st["p2"], 2 * ps.t_sf(abs(st["t"]), 4))
        self.assertEqual(st["median"], 2.0)


class TestEvents(unittest.TestCase):
    def test_gap_month_dow(self):
        closes = [10, 10, 10, 10, 10, 10]
        opens = [10, 10.3, 10, 9.7, 10, 10]
        b = bars(DAYS, closes, opens)
        ev = ps.raw_events(b, bars(DAYS, closes), [], None)
        self.assertEqual(ev["gap_up"], [1])
        self.assertEqual(ev["gap_down"], [3])
        self.assertEqual(ev["month_02"], [2])            # 01-29 is the last session before February
        self.assertEqual(ev["dow_mon"], [2])             # the session before Monday 02-01
        self.assertEqual(ev["dow_tue"], [3])

    def test_gap_needs_min_price(self):
        b = bars(DAYS, [4, 4, 4, 4, 4, 4], [4, 4.5, 4, 4, 4, 4])
        self.assertEqual(ps.raw_events(b, b, [], None)["gap_up"], [])

    def test_rsi_first_fire_only(self):
        b = bars(DAYS, [10] * 6)
        ev = ps.raw_events(b, b, [], [0, 1, 1, 0, -0.5, -1])
        self.assertEqual(ev["rsi_bull"], [1])
        self.assertEqual(ev["rsi_bear"], [4])

    def test_earnings_reaction_vs_spy(self):
        b = bars(DAYS, [10, 10, 10.5, 10, 9.0, 9.0])
        spy = bars(DAYS, [100, 100, 101, 100, 100, 100])
        ev = ps.raw_events(b, spy, ["2010-01-29", "2010-02-02", "2010-02-01"], None)
        self.assertEqual(ev["earn_up"], [2])            # +5% minus SPY +1% = +4%
        self.assertEqual(ev["earn_down"], [3, 4])       # -4.8% minus SPY -1.0% = -3.8%; -10% minus 0


class TestWindows(unittest.TestCase):
    def test_no_straddle(self):
        b = bars(DAYS, [10] * 6)
        self.assertTrue(ps.in_window(b, 0, 2, "2010-01-01", "2010-01-29"))
        self.assertFalse(ps.in_window(b, 1, 2, "2010-01-01", "2010-01-29"))
        self.assertFalse(ps.in_window(b, 4, 2, "2010-01-01", "2010-12-31"))   # exit past the data

    def test_thinned(self):
        self.assertEqual(ps.thinned([1, 2, 5, 6, 9], 4), [1, 5, 9])
        self.assertEqual(ps.thinned([1, 2, 3], 1), [1, 2, 3])

    def test_base_removes_drift(self):
        b = bars(DAYS, [10] * 6)
        x = [0.5, 0.5, 0.5, 0.5, 0.5, None]
        outs, days = ps.window_outcomes(b, x, [0, 2], 1, "2010-01-01", "2010-12-31")
        self.assertEqual(outs, [0.0, 0.0])
        self.assertEqual(days, ["2010-01-27", "2010-01-29"])

    def test_thinning_and_same_window_base(self):
        days = [f"2010-02-{d:02d}" for d in range(1, 13)] + [f"2021-03-{d:02d}" for d in range(1, 9)]
        b = bars(days, [10] * len(days))
        x = [1.0] * 12 + [5.0] * 8                    # the other window's level must not leak into this base
        x[2] = 4.0
        outs, ds = ps.window_outcomes(b, x, [0, 1, 2, 4], 3, "2010-01-01", "2019-12-31")
        base = sum(x[t] for t in range(9)) / 9        # entries 0..8: exit t+3 still inside the window
        self.assertEqual(ds, [days[0], days[4]])     # events 1 and 2 are fewer than 3 sessions after 0
        self.assertAlmostEqual(outs[0], x[0] - base)
        self.assertAlmostEqual(outs[1], x[4] - base)

    def test_rsi_series_reads_no_future_bar(self):
        rng = random.Random(1)
        days = [(datetime.date(2010, 1, 1) + datetime.timedelta(days=k)).isoformat() for k in range(200)]
        closes = [100.0]
        for _ in range(199):
            closes.append(closes[-1] * (1 + rng.uniform(-0.03, 0.03)))
        seen = []

        def spy_score(ts, date_str):                  # record what the live scorer is given for each bar
            seen.append((date_str, max(ts), len(ts)))
            return 0.0
        with mock.patch.object(ps.scoring, "rsi_divergence_score", side_effect=spy_score):
            out = ps.rsi_series(bars(days, closes))
        self.assertEqual(len(out), len(days))
        self.assertEqual(len(seen), len(days) - ps.RSI_BARS + 1)
        for k, (date_str, last, n) in enumerate(seen):
            t = ps.RSI_BARS - 1 + k
            self.assertEqual(date_str, days[t])       # scored as of bar t, stored at t
            self.assertEqual(last, days[t])           # no bar after t is passed in
            self.assertEqual(n, ps.RSI_BARS)
        self.assertTrue(any(ps.rsi_series(bars(days, closes))))   # the real scorer fires on this fixture

    def test_excess_vs_spy(self):
        b = bars(DAYS, [10, 11, 11, 11, 11, 11])
        spy = bars(DAYS, [100, 105, 105, 105, 105, 105])
        x = ps.excess_series(b, spy, 1)
        self.assertAlmostEqual(x[0], 5.0)
        self.assertIsNone(x[5])


class TestDecide(unittest.TestCase):
    def _row(self, dn, dmean, dp, cn, cmean, ct):
        return {"disc": {"n": dn, "mean": dmean, "p2": dp, "t": None},
                "conf": {"n": cn, "mean": cmean, "t": ct}}

    def test_rule(self):
        table = {("A", "gap_up|20"): self._row(30, 1.0, 1e-9, 10, 1.0, 3.0),       # confirmed up
                 ("B", "gap_down|20"): self._row(30, -1.0, 1e-9, 10, -1.0, -3.0),   # confirmed down ("dies")
                 ("C", "gap_up|20"): self._row(30, 1.0, 1e-9, 10, -1.0, -3.0),      # flips sign
                 ("D", "gap_up|20"): self._row(30, 1.0, 1e-9, 10, 0.1, 3.0),       # under the cost
                 ("E", "gap_up|20"): self._row(30, 1.0, 1e-9, 4, 1.0, 3.0),        # too few confirm events
                 ("F", "gap_up|20"): self._row(10, 1.0, 1e-9, 10, 1.0, 3.0),       # too few to test
                 ("G", "gap_up|5"): self._row(30, 1.0, 0.9, 10, 1.0, 3.0)}         # not discovered
        res = ps.decide(table)
        self.assertEqual(res["tested"], 6)
        self.assertEqual(sorted(res["confirmed"]), [("A", "gap_up|20"), ("B", "gap_down|20")])
        self.assertNotIn(("G", "gap_up|5"), res["discovered"])

    def test_verdict(self):
        self.assertEqual(ps.verdict(0, 0), "NONE")
        self.assertEqual(ps.verdict(10, 3), "PATTERNS_FOUND")
        self.assertEqual(ps.verdict(40, 3), "CHANCE_LEVEL")    # 3 is not > 2 x 0.05 x 40 = 4
        self.assertEqual(ps.verdict(10, 2), "CHANCE_LEVEL")

    def test_menu_size(self):
        self.assertEqual(len(ps.pattern_keys()), 18 * 3 + 5)


if __name__ == "__main__":
    unittest.main()
