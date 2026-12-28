"""Public interface of the ledger service (R&D #78 S7). API_VERSION follows semver."""
from aether.services.ledger.app import LedgerService
from aether.services.ledger.domain.trades import BREAKER_TRIGGER, closed_trade_record, has_breaker_trigger
from aether.services.ledger.ports import FailureRulesSource, TradeLedger

API_VERSION = "0.2.0"  # 0.2: breaker trigger records

__all__ = ["API_VERSION", "BREAKER_TRIGGER", "FailureRulesSource", "LedgerService", "TradeLedger",
           "closed_trade_record", "has_breaker_trigger"]
