"""Closed-trade records for the trade-DNA ledger (R&D #78 S7). Pure: no I/O.

Moved as-is from ``ai_portfolio_game.log_closed_trade_dna``: the record's keys, their order
and the arithmetic are unchanged, so the ledger file reads the same.
"""
import datetime


def closed_trade_record(symbol, cost, qty, sell_price, buy_dna, sell_date: str):
    """The ledger entry for one fully sold position, or None when it has no buy DNA."""
    if not buy_dna:
        return None
    buy_date = buy_dna.get("buy_date", sell_date)
    pnl_pct = round(((sell_price - cost) / cost) * 100, 2) if cost else 0.0
    holding_days = (datetime.date.fromisoformat(sell_date) - datetime.date.fromisoformat(buy_date)).days
    return {
        "symbol": symbol,
        "buy_date": buy_date,
        "sell_date": sell_date,
        "buy_price": cost,
        "sell_price": sell_price,
        "qty": qty,
        "pnl_pct": pnl_pct,
        "holding_days": holding_days,
        "buy_dna": buy_dna,
    }


BREAKER_TRIGGER = "CIRCUIT_BREAKER_TRIGGER"


def has_breaker_trigger(records, date: str) -> bool:
    """True if the ledger already holds a circuit-breaker trigger for ``date`` (one per day)."""
    return any(isinstance(r, dict) and r.get("type") == BREAKER_TRIGGER and r.get("date") == date for r in records)
