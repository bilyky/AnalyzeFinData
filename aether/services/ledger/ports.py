"""Ports the ledger service depends on (ADR 0002: ``typing.Protocol``)."""
from typing import Protocol


class TradeLedger(Protocol):
    """The closed-trade DNA records, oldest first."""

    def records(self) -> list: ...

    def append(self, record: dict) -> None: ...


class FailureRulesSource(Protocol):
    """The learned "toxic pattern" rules the game checks before a buy."""

    def rules(self) -> list: ...
