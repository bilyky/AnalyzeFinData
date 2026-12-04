"""Ledger service: closed-trade records as an event subscriber, and the failure rules (R&D #78 S7)."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import ai_portfolio_game as game
import aether.bootstrap as boot
from aether import ledgers
from aether.core import EventBus
from aether.services.ledger.adapters.json_files import JsonFailureRules, JsonTradeLedger
from aether.services.ledger.api import LedgerService, closed_trade_record
from aether.services.portfolio.api import PositionClosed

_DNA = {"buy_date": "2026-11-01", "pgr": "Bullish"}


def _event(**kw):
    base = dict(portfolio_id="ai_game", symbol="AAA", cost=10.0, qty=3, price=12.5, buy_dna=_DNA,
                sell_date="2026-11-25")
    base.update(kw)
    return PositionClosed(**base)


class TestRecord(unittest.TestCase):
    def test_record_keys_order_and_arithmetic(self):
        rec = closed_trade_record("AAA", 10.0, 3, 12.5, _DNA, "2026-11-25")
        self.assertEqual(list(rec), ["symbol", "buy_date", "sell_date", "buy_price", "sell_price", "qty",
                                     "pnl_pct", "holding_days", "buy_dna"])
        self.assertEqual((rec["pnl_pct"], rec["holding_days"]), (25.0, 24))

    def test_edges(self):
        self.assertIsNone(closed_trade_record("A", 1.0, 1, 1.0, None, "2026-11-25"))
        self.assertIsNone(closed_trade_record("A", 1.0, 1, 1.0, {}, "2026-11-25"))
        self.assertEqual(closed_trade_record("A", 0, 1, 1.0, {"x": 1}, "2026-11-25")["holding_days"], 0)  # no buy date
        self.assertEqual(closed_trade_record("A", 0, 1, 1.0, {"buy_date": "2026-11-25"}, "2026-11-25")["pnl_pct"], 0.0)


class _Files(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dna = Path(self._tmp.name) / "dna.json"
        self.rules = Path(self._tmp.name) / "rules.json"
        self.log = mock.Mock()
        self.svc = LedgerService(JsonTradeLedger(self.dna), JsonFailureRules(self.rules), log=self.log)


class TestTradeLedger(_Files):
    def test_subscriber_appends_and_logs(self):
        self.dna.write_text(json.dumps([{"symbol": "OLD"}]), encoding="utf-8")
        self.svc.record_closed_trade(_event())
        records = json.loads(self.dna.read_text(encoding="utf-8"))
        self.assertEqual([r["symbol"] for r in records], ["OLD", "AAA"])
        self.assertIn("Logged closed trade DNA for AAA", self.log.info.call_args[0][0])

    def test_no_buy_dna_writes_nothing(self):
        self.svc.record_closed_trade(_event(buy_dna=None))
        self.assertFalse(self.dna.exists())

    def test_an_unreadable_ledger_is_never_written_over(self):
        self.dna.write_text("{broken", encoding="utf-8")
        with self.assertRaises(ValueError):
            self.svc.record_closed_trade(_event())
        self.assertEqual(self.dna.read_text(encoding="utf-8"), "{broken")

    def test_bytes_match_the_old_writer(self):
        self.svc.record_closed_trade(_event())
        expected = json.dumps([closed_trade_record("AAA", 10.0, 3, 12.5, _DNA, "2026-11-25")], indent=4)
        self.assertEqual(self.dna.read_text(encoding="utf-8").replace("\r\n", "\n"), expected)


class TestFailureRules(_Files):
    def test_missing_empty_present_broken(self):
        self.assertEqual(self.svc.failure_rules(), [])
        self.rules.write_text("", encoding="utf-8")
        self.assertEqual(self.svc.failure_rules(), [])
        self.rules.write_text(json.dumps([{"field": "score"}]), encoding="utf-8")
        self.assertEqual(self.svc.failure_rules(), [{"field": "score"}])
        self.rules.write_text("[x", encoding="utf-8")
        with self.assertRaises(ValueError):
            self.svc.failure_rules()


class TestWiring(unittest.TestCase):
    def test_ledger_events_route_position_closed_to_the_ledger(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(ledgers, "TRADE_DNA_FILE", Path(d) / "dna.json"):
            bus = boot.ledger_events(log=mock.Mock())
            self.assertIsInstance(bus, EventBus)
            bus.publish([_event()])
            self.assertEqual(json.loads((Path(d) / "dna.json").read_text())[0]["symbol"], "AAA")

    def test_game_publishes_position_closed(self):
        bus = mock.Mock()
        with mock.patch.object(game, "ledger_events", return_value=bus):
            game.log_closed_trade_dna("AAA", {"cost": 10.0, "qty": 3, "buy_dna": _DNA}, 12.5, "2026-11-25")
        (event,), = bus.publish.call_args.args
        self.assertEqual(event, _event())

    def test_game_without_buy_dna_publishes_nothing_and_errors_are_warnings(self):
        bus = mock.Mock()
        with mock.patch.object(game, "ledger_events", return_value=bus):
            game.log_closed_trade_dna("AAA", {"cost": 1.0, "qty": 1}, 1.0, "2026-11-25")
        bus.publish.assert_not_called()
        bus.publish.side_effect = ValueError("ledger broken")
        with mock.patch.object(game, "ledger_events", return_value=bus), mock.patch.object(game, "_log") as log:
            game.log_closed_trade_dna("AAA", {"cost": 1.0, "qty": 1, "buy_dna": _DNA}, 1.0, "2026-11-25")
        self.assertIn("Failed to log trade DNA: ledger broken", log.warning.call_args[0][0])

    def test_failure_rules_come_from_the_ledger_service(self):
        with mock.patch.object(game, "ledger_service") as svc, \
                mock.patch.object(game, "_load_symbol_today_cache", return_value=None):
            svc.return_value.failure_rules.return_value = [{"field": "score", "condition": "less_than_5.0",
                                                            "reason": "low score"}]
            self.assertEqual(game.check_failure_rules("AAA", "Bullish", 4.0, 0.0, "Tech"), (True, "low score"))


if __name__ == "__main__":
    unittest.main()
