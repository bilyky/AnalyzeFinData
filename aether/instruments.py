"""
Instrument classification.

TEMPORARY: leveraged / inverse / crypto ETFs are excluded from new long entries and
from the long swing-low support/resistance method, because a long-biased framework
underperforms on those (the level backtest showed SQQQ/BITO/BITI etc. at the bottom).
They are NOT stripped of risk levels — they still get an ATR-based stop/target, and
holdings stay protected. Exclusion only:
  1. skips them as new BUY candidates,
  2. skips them in the pyramiding pass (no scale-in to a held one; owner 2026-12-28), and
  3. routes their stop/target to the ATR method instead of the long swing-low.

This is a stopgap until a proper mean-reversion / volatility-band / inverse-aware
algorithm is built for these instruments (see the Aug-8 session in plans/roadmap.md).
"""

import json
from pathlib import Path
from aether import ai_client
from aether.logger import get_logger as _get_logger

_log = _get_logger("instruments")

_SCARCITY_CACHE_FILE = Path(__file__).resolve().parent.parent / "Data" / "scarcity_cache.json"

# Curated, extensible set of common leveraged / inverse ETFs.
_LEVERAGED_INVERSE = frozenset({
    "SQQQ", "TQQQ", "SPXU", "UPRO", "SPXL", "SPXS", "SDS", "SSO", "QID", "QLD",
    "SH", "PSQ", "TNA", "TZA", "URTY", "SRTY", "FAS", "FAZ", "SOXL", "SOXS",
    "LABU", "LABD", "TECL", "TECS", "NUGT", "DUST", "JNUG", "JDST", "GUSH", "DRIP",
    "YINN", "YANG", "TMF", "TMV", "FNGU", "FNGD", "WEBL", "WEBS", "UVXY", "SVXY",
    "VIXY", "UVIX", "SVIX", "BOIL", "KOLD", "UCO", "SCO",
    "DFEN", "VXX",   # 3x aerospace & defense; VIX futures (like VIXY). Found in the cache 2026-12-21 (R&D #142 audit).
})
_CRYPTO = frozenset({
    "BITO", "BITI", "BITX", "ETHU", "ETHD", "ETHE", "GBTC", "BTF", "YBTC", "ETHA",
    "ETHT",          # 2x ether (ProShares Ultra Ether); found in the cache 2026-12-21.
})

# In-process cache so repeated calls within one run never re-read the JSON file.
_scarcity_mem: dict | None = None


def _mem_cache() -> dict:
    global _scarcity_mem
    if _scarcity_mem is None:
        _scarcity_mem = _load_scarcity_cache()
    return _scarcity_mem


def classify(symbol) -> str:
    """Return 'crypto', 'leveraged_inverse', or 'normal'."""
    s = (symbol or "").upper().strip()
    if s in _CRYPTO:
        return "crypto"
    if s in _LEVERAGED_INVERSE:
        return "leveraged_inverse"
    return "normal"


def is_excluded(symbol) -> bool:
    """TEMPORARY: True for instruments where the long swing-low framework doesn't
    apply. They keep an ATR stop/target and are skipped only for new buys."""
    return classify(symbol) != "normal"


def _load_scarcity_cache() -> dict:
    if _SCARCITY_CACHE_FILE.exists():
        try:
            with open(_SCARCITY_CACHE_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}
    return {}


def _save_scarcity_cache(cache: dict):
    try:
        _SCARCITY_CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
        with open(_SCARCITY_CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump(cache, f, indent=4)
    except Exception as e:
        _log.warning(f"Warning: Failed to save scarcity cache: {e}")


def is_scarcity_asset(symbol: str, industry_str: str) -> bool:
    """True when the symbol belongs to Grantham's 'Hard Asset' Scarcity Core
    (metals, mining, agriculture, water, grid utilities, primary energy). Result
    is cached in-process and persisted to Data/scarcity_cache.json so AI is only
    called once per symbol across the lifetime of a run."""
    s = (symbol or "").upper().strip()
    ind = (industry_str or "").strip()

    if classify(s) != "normal":
        return False

    cache = _mem_cache()
    if s in cache:
        return cache[s]

    system = "You are a financial asset classifier. Output exactly 'YES' or 'NO'."
    user = (
        f"Does '{s}' (Industry: '{ind}') belong to the Hard Asset / Scarcity Core group?\n"
        "Group includes: metals, mining, agriculture, water utilities, grid/power transmission, "
        "uranium, rare earths, oil, gas, coal extraction.\n"
        "Respond with exactly YES or NO."
    )
    try:
        res = ai_client.evaluate(system, user, max_tokens=5, temperature=0.0, tier="cheap")
        result = "YES" in (res or "").strip().upper()
    except Exception as e:
        _log.warning(f"Warning: AI classification failed for {s}: {e}. Not caching — will retry next run.")
        return False   # don't persist a transient failure as a permanent NO

    cache[s] = result
    _save_scarcity_cache(cache)
    return result


_FRACTIONAL_ELIGIBLE = frozenset({
    "DIA", "SPY", "QQQ", "IWM",  # Major ETFs
    # S&P 100 Leaders
    "AAPL", "MSFT", "AMZN", "NVDA", "GOOGL", "GOOG", "META", "TSLA", "UNH", "JNJ", 
    "XOM", "JPM", "V", "PG", "AVGO", "MA", "HD", "CVX", "MRK", "ABBV", 
    "ADBE", "COST", "PEP", "KO", "ORCL", "AMD", "BAC", "WMT", "MCD", "CRM", 
    "TMO", "NFLX", "CSCO", "ACN", "ABT", "PM", "DIS", "T", "TXN", "COP", 
    "VZ", "BMY", "DHR", "AMGN", "C", "QCOM", "HON", "CAT", "NKE", "INTC", 
    "UNP", "LOW", "GE", "SPGI", "AXP", "GS", "MS", "EL", "BLK", "PLD", 
    "INTU", "DE", "AMAT", "ISRG", "MDLZ", "TJX", "LMT", "SBUX", "PFE", "SYK", 
    "GILD", "ADP", "NOW", "CVS", "CI", "CB", "MMC", "VRTX", "ADI", "LRCX", 
    "REGN", "HCA", "ZTS", "MO", "DUK", "SO", "USB", "PNC", "TFC", "FDX", 
    "UPS", "CL", "WM", "EOG", "EW", "MCK"
})


def is_fractional_eligible(symbol: str) -> bool:
    """Return True if the symbol is eligible for fractional share order entry."""
    return (symbol or "").strip().upper() in _FRACTIONAL_ELIGIBLE
