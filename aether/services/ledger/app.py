"""Ledger use cases: record a closed trade (an event subscriber) and read the failure rules."""
from aether.logger import get_logger
from aether.services.ledger.domain.trades import closed_trade_record
from aether.services.ledger.ports import FailureRulesSource, TradeLedger


class LedgerService:
    def __init__(self, trades: TradeLedger, failure_rules: FailureRulesSource, log=None):
        self._trades = trades
        self._failure_rules = failure_rules
        self._log = log or get_logger("ai_game")

    def record_closed_trade(self, event) -> None:
        """Subscriber for ``portfolio.PositionClosed``: append the trade's DNA record.

        Errors propagate to the publisher (the event bus does not swallow them)."""
        record = closed_trade_record(event.symbol, event.cost, event.qty, event.price, event.buy_dna,
                                     event.sell_date)
        if record is None:
            return
        self._trades.append(record)
        self._log.info(f"Logged closed trade DNA for {event.symbol} to trade_history_dna.json.")

    def failure_rules(self) -> list:
        return self._failure_rules.rules()
