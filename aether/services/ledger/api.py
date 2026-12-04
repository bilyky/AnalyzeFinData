"""Public interface of the ledger service (R&D #78 S7). API_VERSION follows semver."""
from aether.services.ledger.app import LedgerService
from aether.services.ledger.domain.trades import closed_trade_record
from aether.services.ledger.ports import FailureRulesSource, TradeLedger

API_VERSION = "0.1.0"

__all__ = ["API_VERSION", "FailureRulesSource", "LedgerService", "TradeLedger", "closed_trade_record"]
