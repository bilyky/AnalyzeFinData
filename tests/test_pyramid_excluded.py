"""The pyramiding pass adds no shares to an excluded instrument (owner 2026-12-28).

PROD held DFEN (3x aerospace) when PR #372 added it to the exclusion list. The buy screen skips excluded funds, but the
pyramiding pass did not check the list, so a held one could still be scaled into. Two protected winners run through
the real daily run with the pyramiding gate forced to "yes": the ordinary stock gets its scale-in, DFEN does not.
"""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import ai_portfolio_game as game
from tests._helpers import research_workbook


def _row(sym, price, s10, l60):
    return [1, None, None, sym, "Retail", None, "Bu", None, None, None, price, None, None, None,
            None, None, None, None, None, None, "0", None, None, 0.30, s10, l60]


class TestNoPyramidIntoExcluded(unittest.TestCase):
    def test_excluded_fund_is_not_scaled_into(self):
        prices = {"DFEN": 60.0, "GNE": 20.0, "SPY": 500.0}
        state = {"balance": 9000.0, "equity": 10000.0, "queued_orders": [], "history": [],
                 "positions": {s: {"qty": 10, "cost": prices[s] * 0.8, "stop_loss": prices[s] * 0.85,
                                   "highest_close_since_acq": prices[s]} for s in ("DFEN", "GNE")}}
        self.assertTrue(game.instruments.is_excluded("DFEN"))
        self.assertFalse(game.instruments.is_excluded("GNE"))
        game._HEAL_ATTEMPTED.clear()
        with mock.patch.object(game, "is_market_hours", return_value=True), \
             mock.patch.object(game, "get_live_prices", return_value=prices), \
             mock.patch.object(game, "load_game", return_value=state), \
             mock.patch.object(game, "save_game"), \
             mock.patch.object(game, "update_excel_log"), \
             mock.patch.object(game.openpyxl, "load_workbook",
                               return_value=research_workbook(_row("DFEN", 60.0, 7.7, 5.0), _row("GNE", 20.0, 7.7, 5.0))), \
             mock.patch.object(game, "_heal_symbol_cache", return_value=False), \
             mock.patch.object(game, "workbook_staleness", return_value=None), \
             mock.patch.object(game.risk_utils, "calculate_atr", return_value=0.5), \
             mock.patch.object(game.risk_utils, "scale_out_plan", return_value=(0.0, "")), \
             mock.patch.object(game, "should_pyramid_into_winner", return_value=True), \
             mock.patch("ai_client.evaluate", return_value=""):
            game.run_daily_ai_management(force=True, manual_profile="BALANCED")
        adds = {t["symbol"] for t in state["history"] if t.get("type") == "BUY_SCALE_IN"}
        self.assertIn("GNE", adds, f"the control did not scale in, so this test proves nothing: {state['history']}")
        self.assertNotIn("DFEN", adds, f"scaled into an excluded fund: {state['history']}")


if __name__ == "__main__":
    unittest.main()
