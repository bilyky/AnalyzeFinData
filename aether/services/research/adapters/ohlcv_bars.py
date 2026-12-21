"""``BarsSource`` over the OHLCV cache (``Data/Symbol_full``): split-adjusted closes through
``risk_utils._load_ohlcv_bars``, the loader the Oracle's markers use. Transitional: it moves onto the market_data
service's ``OhlcvService`` once that serves split-adjusted bars.

The universe is every cached symbol except SPY (the benchmark), ``instruments.is_excluded`` names and the stale copies
of renamed tickers (their new tickers carry the same bars; found in R&D #141's audit), as in R&D #145's study."""
import glob
import os

from aether import instruments, risk_utils

STALE_ALIASES = ("MGPI", "IAC", "EVTV")


class CachedBars:
    """Lists and reads the same folder: ``risk_utils.OHLCV_DIR`` (read at call time)."""

    def symbols(self) -> list[str]:
        d = str(risk_utils.OHLCV_DIR)
        syms = sorted(os.path.basename(p)[:-len("_daily.json")] for p in glob.glob(os.path.join(d, "*_daily.json")))
        return [s for s in syms if s != "SPY" and s not in STALE_ALIASES and not instruments.is_excluded(s)]

    def bars(self, symbol: str) -> tuple[list, list]:
        dates, _h, _l, closes = risk_utils._load_ohlcv_bars(symbol)
        return list(dates), list(closes)
