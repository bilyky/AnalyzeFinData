"""R&D #132 pre-report rule in the portfolio: the flag, the sizing, the big-loss share and the verdict."""
import os
import sys
import unittest

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts", "backtesting"))
import pre_report_portfolio_study as pr  # noqa: E402

CAL = [f"2024-01-{d:02d}" for d in range(1, 29)]


class TestFlag(unittest.TestCase):
    def test_next_report_within_10_sessions(self):
        sessions = {"AAA": [CAL[15]], "BBB": [CAL[3]]}
        syms = np.array(["AAA", "AAA", "AAA", "AAA", "BBB", "CCC"])
        days = np.array([CAL[5], CAL[4], CAL[15], CAL[14], CAL[3], CAL[5]])
        flags = pr.pre_report_flags(syms, days, CAL, sessions)
        # AAA day 5 -> report 10 sessions later: flagged; day 4 -> 11 later: not; on the report day: not (next is none)
        # day 14 -> 1 later: flagged; BBB on its report day: not; CCC has no reports: not
        self.assertEqual(flags.tolist(), [True, False, False, True, False, False])


class TestPieces(unittest.TestCase):
    def test_half_size(self):
        f = pr.half_size_fn(frozenset({("AAA", CAL[1])}))
        self.assertEqual((f("AAA", CAL[1]), f("AAA", CAL[2])), (0.5, 1.0))

    def test_big_loss_share(self):
        self.assertEqual(pr.big_loss_share([{"ret_pct": -12}, {"ret_pct": -10}, {"ret_pct": 3}, {"ret_pct": -9.9}]), 0.5)
        self.assertIsNone(pr.big_loss_share([]))


def _m(dd, cagr, loss):
    return {"max_drawdown_pct": dd, "cagr_pct": cagr, "big_loss_share": loss}


class TestVerdict(unittest.TestCase):
    def _draws(self, variant_rows):
        return [{"train": {"current": _m(-15, 6, 0.10), "skip_pre": r}, "test": {"current": _m(-15, 6, 0.10), "skip_pre": r}}
                for r in variant_rows]

    def test_rates_and_labels(self):
        r = pr.rates(self._draws([_m(-12, 7, 0.08)] * 5), "skip_pre")
        self.assertEqual(r["train"], {"n": 5, "dd_ok": 1.0, "loss_ok": 1.0, "cagr_low": 0.0})
        self.assertEqual(pr.verdict(r), "RISK_HELPS")
        self.assertEqual(pr.verdict(pr.rates(self._draws([_m(-12, 5, 0.08)] * 5), "skip_pre")), "RISK_HELPS_AT_A_COST")
        self.assertEqual(pr.verdict(pr.rates(self._draws([_m(-20, 9, 0.05)] * 5), "skip_pre")), "RISK_HURTS")
        self.assertEqual(pr.verdict(pr.rates(self._draws([_m(-12, 7, 0.12)] * 5), "skip_pre")), "INCONCLUSIVE")

    def test_one_half_is_not_enough(self):
        draws = self._draws([_m(-12, 7, 0.08)] * 5)
        for d in draws:
            d["test"]["skip_pre"] = _m(-18, 7, 0.08)
        self.assertEqual(pr.verdict(pr.rates(draws, "skip_pre")), "INCONCLUSIVE")


if __name__ == "__main__":
    unittest.main()
