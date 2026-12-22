"""R&D #145 momentum-with-stops study: signal timing, lists, controls, panel, regime and the verdict."""
import os
import random
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts", "backtesting"))

import momentum_stops_study as ms  # noqa: E402


def _bars(closes, start=0):
    days = [f"D{start + i:05d}" for i in range(len(closes))]
    return {"idx": {d: i for i, d in enumerate(days)}, "c": list(closes)}, days


class TestSignal(unittest.TestCase):
    def test_month_ends(self):
        days = ["2020-01-30", "2020-01-31", "2020-02-03", "2020-02-28", "2020-03-02"]
        self.assertEqual(ms.month_ends(days), ["2020-01-31", "2020-02-28", "2020-03-02"])

    def test_momentum_skips_the_last_month_and_ignores_future_bars(self):
        closes = [100.0] * 300
        b, days = _bars(closes)
        t = 280
        closes2 = list(closes)
        closes2[t - ms.SKIP] = 150.0          # inside the window: counts
        for k in range(t - ms.SKIP + 1, len(closes2)):
            closes2[k] = 999.0                # the skipped month and the future: must not count
        b2, _ = _bars(closes2)
        mom, _vol = ms.signal_at(b2, days[t])
        self.assertAlmostEqual(mom, 0.5)
        self.assertIsNone(ms.signal_at(b, days[ms.LOOKBACK - 1]))
        self.assertIsNotNone(ms.signal_at(b, days[ms.LOOKBACK]))

    def test_vol_uses_only_the_last_window(self):
        rng = random.Random(1)
        closes = [100.0]
        for _ in range(299):
            closes.append(closes[-1] * (1 + rng.uniform(-0.03, 0.03)))
        b, days = _bars(closes)
        t = 280
        _m, v1 = ms.signal_at(b, days[t])
        closes2 = closes[:t + 1] + [c * 5 for c in closes[t + 1:]]
        b2, _ = _bars(closes2)
        _m, v2 = ms.signal_at(b2, days[t])
        self.assertAlmostEqual(v1, v2)


class TestLists(unittest.TestCase):
    def setUp(self):
        self.row = {f"S{i:02d}": (i / 100.0, 50.0 - i) for i in range(40)}   # mom rises, vol falls with i
        self.sig = {"M1": self.row}

    def test_momentum_list_is_top_by_mom(self):
        lst = ms.momentum_lists(self.sig)["M1"]
        self.assertEqual(lst, [f"S{i:02d}" for i in range(39, 29, -1)])

    def test_hivol_pool_draws_only_from_the_most_volatile(self):
        pool = {f"S{i:02d}" for i in range(10)}   # top 20% of 40 = 8 -> max(TOP, 8) = 10 most volatile
        for seed in range(30):
            got = ms.random_lists(self.sig, random.Random(seed), "hivol")["M1"]
            self.assertEqual(len(got), ms.TOP)
            self.assertTrue(set(got) <= pool)
        anyp = set().union(*(ms.random_lists(self.sig, random.Random(s), "any")["M1"] for s in range(30)))
        self.assertGreater(len(anyp - pool), 0)

    def test_panel_scores_and_rank(self):
        lists = {"M1": ["S39", "S38"]}
        panel = ms.panel_from_lists(self.sig, lists)
        self.assertEqual(panel["S39"]["M1"], ms.IN_SCORE)
        self.assertEqual(panel["S00"]["M1"], ms.OUT_SCORE)
        self.assertGreaterEqual(sum(ms.IN_SCORE), 10.0)     # passes the DEFENSIVE threshold too
        self.assertLess(sum(ms.OUT_SCORE), 0)               # fires the soft exit
        rank = ms.rank_from_lists(lists)
        self.assertGreater(rank("S39", "M1", None), rank("S38", "M1", None))
        self.assertGreater(rank("S38", "M1", None), rank("S00", "M1", None))


class TestRegime(unittest.TestCase):
    def test_defensive_below_200_day_average(self):
        closes = [100.0] * 250 + [80.0] + [120.0]
        b, days = _bars(closes)
        f = ms.regime_fn(b)
        self.assertEqual(f(days[100]), "BALANCED")     # under 200 bars: no average yet
        self.assertEqual(f(days[250]), "DEFENSIVE")
        self.assertEqual(f(days[251]), "BALANCED")


class TestVerdict(unittest.TestCase):
    def _blk(self, s_cagr, s_dd=-20.0, spy_cagr=10.0, spy_dd=-30.0, hv=None, an=None):
        return {"strategy": {"cagr_pct": s_cagr, "max_drawdown_pct": s_dd},
                "hivol": hv if hv is not None else [float(x) for x in range(100)],
                "any": an if an is not None else [float(x) / 2 for x in range(100)],
                "spy": {"cagr_pct": spy_cagr, "max_drawdown_pct": spy_dd}}

    def test_all_gates_pass(self):
        full = self._blk(99.0)
        halves = {"a": self._blk(60.0), "b": self._blk(55.0)}
        v, checks = ms.verdict(full, halves)
        self.assertEqual(v, "MOMENTUM_WORKS", checks)

    def test_each_gate_can_fail(self):
        halves = {"a": self._blk(60.0), "b": self._blk(55.0)}
        self.assertEqual(ms.verdict(self._blk(90.0), halves)[0], "INCONCLUSIVE")                   # < hivol p95
        self.assertEqual(ms.verdict(self._blk(99.0, an=[x + 50.0 for x in range(100)]), halves)[0],
                         "INCONCLUSIVE")                                                         # < any p95
        self.assertEqual(ms.verdict(self._blk(99.0), {"a": self._blk(60.0), "b": self._blk(40.0)})[0],
                         "INCONCLUSIVE")                                                         # a half lags
        self.assertEqual(ms.verdict(self._blk(99.0, spy_cagr=120.0), halves)[0], "INCONCLUSIVE")   # < SPY
        self.assertEqual(ms.verdict(self._blk(99.0, s_dd=-40.0), halves)[0], "INCONCLUSIVE")       # deeper DD

    def test_percentile_of(self):
        self.assertEqual(ms.percentile_of(5.0, [1.0, 2.0, 8.0, 9.0]), 50.0)
        self.assertEqual(ms.percentile_of(2.0, [1.0, 2.0, 8.0, 9.0]), 37.5)
        self.assertEqual(ms.percentile_of(10.0, [1.0, 2.0]), 100.0)


if __name__ == "__main__":
    unittest.main()
