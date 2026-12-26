"""The ledger's JSON files (R&D #78 S7): the trade-DNA list and the failure rules.

Moved as-is from ``ai_portfolio_game`` (``log_closed_trade_dna``'s read-append-write and
``check_failure_rules``' read). The write is the old one (``open("w")``); making the ledger
writes atomic, as F1 did for the game state, is a follow-up.
"""
import json
from pathlib import Path


class JsonTradeLedger:
    """``TradeLedger`` over ``trade_history_dna.json`` (a JSON list of records)."""

    def __init__(self, path):
        self.path = Path(path)

    def records(self) -> list:
        if self.path.exists() and self.path.stat().st_size > 0:
            with open(self.path, "r", encoding="utf-8") as f:
                return json.load(f)
        return []

    def append(self, record: dict) -> None:
        records = self.records()  # an unreadable file raises: nothing is written over it
        records.append(record)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(records, f, indent=4)


class JsonFailureRules:
    """``FailureRulesSource`` over ``failure_dna_rules.json``."""

    def __init__(self, path):
        self.path = Path(path)

    def rules(self) -> list:
        """The active rules; [] when the file is missing or empty. Unreadable JSON raises."""
        if not self.path.exists() or self.path.stat().st_size == 0:
            return []
        with open(self.path, "r", encoding="utf-8") as f:
            return json.load(f)
