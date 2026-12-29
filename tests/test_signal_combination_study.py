"""R&D #110 signal-combination study: cards, percentile ranks, equal-weight lists, concentration and the verdict."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts", "backtesting"))

import signal_combination_study as sc  # noqa: E402


def _bars(closes):
    days = [f"D{i:05d}" for i in range(len(closes))]
    return {"idx": {d: i for i, d in enumerate(days)}, "c": list(closes)}, days


class TestCards(unittest.TestCase):
    def test_near52_uses_the_last_252_closes_only(self):
        closes = [100.0] * 300
        closes[10] = 500.0                     # older than 252 sessions before day 299: ignored
        closes[100] = 200.0                    # inside the window
        closes[299] = 150.0
        b, days = _bars(closes)
        _mom, near, _lv = sc.cards_at(b, days[299])
        self.assertAlmostEqual(near, 150.0 / 200.0)

    def test_near52_window_edge(self):
        closes = [100.0] * 300
        closes[299 - sc.HIGH_WIN + 1] = 200.0  # the oldest close in the window counts
        b, days = _bars(closes)
        self.assertAlmostEqual(sc.cards_at(b, days[299])[1], 0.5)
        closes[299 - sc.HIGH_WIN + 1] = 100.0
        closes[299 - sc.HIGH_WIN] = 200.0      # one older: not in the window
        b, days = _bars(closes)
        self.assertAlmostEqual(sc.cards_at(b, days[299])[1], 1.0)

    def test_future_bars_do_not_count(self):
        closes = [100.0] * 300
        b, days = _bars(closes)
        before = sc.cards_at(b, days[280])
        closes2 = closes[:281] + [999.0] * 19
        b2, _ = _bars(closes2)
        self.assertEqual(sc.cards_at(b2, days[280]), before)

    def test_lowvol_is_minus_vol60_and_short_history_is_none(self):
        closes = [100.0 * (1.01 if k % 2 else 0.99) for k in range(300)]
        b, days = _bars(closes)
        mom_vol = sc.ms.signal_at(b, days[299])
        self.assertAlmostEqual(sc.cards_at(b, days[299])[2], -mom_vol[1])
        self.assertIsNone(sc.cards_at(b, days[sc.ms.LOOKBACK - 1]))


class TestRanks(unittest.TestCase):
    def test_percentile_ranks_with_ties(self):
        r = sc.pct_ranks({"a": 1.0, "b": 2.0, "c": 2.0, "d": 3.0})
        self.assertEqual(r, {"a": 0.0, "b": 0.5, "c": 0.5, "d": 1.0})
        self.assertEqual(sc.pct_ranks({"x": 7.0}), {"x": 0.5})

    def test_equal_weights_and_card_choice(self):
        row = {"A": (0.9, 0.5, -3.0), "B": (0.1, 1.0, -1.0), "C": (0.5, 0.8, -2.0)}
        s3 = sc.combo_scores(row, (0, 1, 2))
        self.assertAlmostEqual(s3["A"], (1.0 + 0.0 + 0.0) / 3)
        self.assertAlmostEqual(s3["B"], (0.0 + 1.0 + 1.0) / 3)
        self.assertAlmostEqual(s3["C"], (0.5 + 0.5 + 0.5) / 3)
        s2 = sc.combo_scores(row, (0, 1))
        self.assertAlmostEqual(s2["A"], 0.5)
        self.assertAlmostEqual(s2["B"], 0.5)

    def test_list_takes_the_top_ten_best_first_ties_by_symbol(self):
        row = {f"S{k:02d}": (k / 20, k / 20, -(20 - k)) for k in range(20)}
        row["ZZ"] = row["S19"]                  # tie with the best name
        ls = sc.combo_lists({"d": row}, (0, 1, 2))["d"]
        self.assertEqual(len(ls), sc.TOP)
        self.assertEqual(ls[:2], ["S19", "ZZ"])
        self.assertNotIn("S00", ls)

    def test_sig_view_matches_momentum_study_shape(self):
        cd = {"d": {"A": (0.3, 0.9, -2.5)}}
        self.assertEqual(sc.sig_from_cards(cd), {"d": {"A": (0.3, 2.5)}})


class TestJudging(unittest.TestCase):
    def test_top5_share(self):
        tr = [{"symbol": f"S{k}", "pnl_pct_equity": 1.0} for k in range(10)]
        self.assertAlmostEqual(sc.top5_share(tr), 0.5)
        tr.append({"symbol": "S0", "pnl_pct_equity": 10.0})
        self.assertAlmostEqual(sc.top5_share(tr), 15.0 / 20.0)
        self.assertIsNone(sc.top5_share([{"symbol": "A", "pnl_pct_equity": -1.0}]))
        self.assertIsNone(sc.top5_share([]))

    def _blocks(self, cagr=20.0, dd=-20.0, sharpe=1.0, h1=12.0, h2=25.0):
        full = {"strategy": {"cagr_pct": cagr, "max_drawdown_pct": dd, "sharpe": sharpe},
                "any": [5.0] * 94 + [10.0] * 6,           # 95th percentile = 10
                "spy": {"cagr_pct": 12.0, "max_drawdown_pct": -34.0}}
        halves = {"first": {"strategy": {"cagr_pct": h1}, "spy": {"cagr_pct": 10.0}},
                  "second": {"strategy": {"cagr_pct": h2}, "spy": {"cagr_pct": 14.0}}}
        return full, halves

    def test_all_checks_pass(self):
        full, halves = self._blocks()
        ch = sc.checks_for(full, halves, 0.9, 0.4)
        self.assertTrue(all(ch.values()), ch)
        self.assertEqual(sc.verdict(ch), "COMBO_WORKS")

    def test_each_check_can_fail(self):
        cases = {
            "1_beats_any_p95": dict(cagr=9.0),
            "2_beats_spy_without_deeper_drawdown": dict(dd=-35.0),
            "3_each_half_beats_spy": dict(h1=10.0),
            "4_sharpe_at_least_momentum": dict(sharpe=0.8),
        }
        for key, kw in cases.items():
            full, halves = self._blocks(**kw)
            ch = sc.checks_for(full, halves, 0.9, 0.4)
            self.assertFalse(ch[key], key)
            self.assertEqual(sc.verdict(ch), "INCONCLUSIVE")
        full, halves = self._blocks()
        self.assertFalse(sc.checks_for(full, halves, 0.9, 0.5)["5_top5_share_under_half"])
        self.assertFalse(sc.checks_for(full, halves, 0.9, None)["5_top5_share_under_half"])
        self.assertFalse(sc.checks_for(full, halves, None, 0.4)["4_sharpe_at_least_momentum"])

    def test_spy_cagr_alone_is_not_enough(self):
        full, halves = self._blocks(cagr=12.0)
        self.assertFalse(sc.checks_for(full, halves, 0.9, 0.4)["2_beats_spy_without_deeper_drawdown"])

    def test_sharpe_tie_passes(self):
        full, halves = self._blocks(sharpe=0.9)
        self.assertTrue(sc.checks_for(full, halves, 0.9, 0.4)["4_sharpe_at_least_momentum"])


class TestReport(unittest.TestCase):
    def test_yearly_returns_chain_from_the_prior_year_end(self):
        r = {"curve": [("2020-01-02", 100.0, 0), ("2020-12-31", 110.0, 0), ("2021-06-30", 99.0, 0),
                       ("2021-12-31", 121.0, 0)]}
        self.assertEqual(sc.yearly(r), {"2020": 10.0, "2021": 10.0})

    def test_overlap(self):
        self.assertAlmostEqual(sc.overlap({"d": ["A", "B"]}, {"d": ["B", "C"]}), 0.5)
        self.assertIsNone(sc.overlap({"d": []}, {}))


if __name__ == "__main__":
    unittest.main()
