"""BarSource over the market-data OHLCV store (one ``Time Series (Daily)`` per symbol), split-adjusted."""
from __future__ import annotations

from pathlib import Path

from aether.risk_utils import split_adjust_ohlcv


def is_placeholder(bar) -> bool:
    """A close-only placeholder bar. Same test as ``bar_provenance.is_provisional`` (a root script, which
    aether/ may not import): the explicit ``provisional`` marker, else no volume."""
    if not isinstance(bar, dict):
        return False
    if bar.get("provisional"):
        return True
    try:
        return float(bar.get("5. volume", 0) or 0) <= 0
    except (TypeError, ValueError):
        return False


class OhlcvFileBars:
    """`store` is the market-data service's OhlcvStore (``series(symbol)`` -> the daily mapping or None)."""

    def __init__(self, store):
        self.store = store

    def symbols(self) -> list[str]:
        return sorted(p.name[: -len("_daily.json")] for p in Path(self.store.symbol_dir).glob("*_daily.json"))

    def closes(self, symbol: str, as_of: str | None = None) -> tuple[list[str], list[float]]:
        """(dates, closes) oldest first; ([], []) when missing or unreadable. Splits are back-adjusted onto
        the newest kept bar's scale after the `as_of` cut (point in time)."""
        dates, _, _, closes = self.ohlc(symbol, as_of)
        return dates, closes

    def ohlc(self, symbol: str, as_of: str | None = None) -> tuple[list, list, list, list]:
        """(dates, highs, lows, closes) oldest first, split-adjusted the same way; empty lists when missing."""
        try:
            ts = self.store.series(symbol) or {}
            dates = sorted(d for d, bar in ts.items() if not is_placeholder(bar) and (as_of is None or d <= as_of))
            if not dates:
                return [], [], [], []
            opens = [float(ts[d].get("1. open", 0) or 0) for d in dates]
            highs = [float(ts[d]["2. high"]) for d in dates]
            lows = [float(ts[d]["3. low"]) for d in dates]
            closes = [float(ts[d]["4. close"]) for d in dates]
        except (OSError, ValueError, KeyError, TypeError):
            return [], [], [], []
        h, lo, c = split_adjust_ohlcv(opens, highs, lows, closes)
        return dates, list(h), list(lo), list(c)
