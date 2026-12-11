"""Earnings drift: the report reaction that R&D #328 / #136 / #107 study, and the shadow log's detection (pure).

An UP event is a report's first session d where the stock beat SPY by 5% or more, close to close, on at least 2x
its 20-session mean volume (#328). The studies enter at the close of d+1. ``classify`` and ``events_for`` moved
here from ``scripts/backtesting/earnings_drift_study.py`` unchanged, so the studies and the live shadow log use one
definition.
"""
from __future__ import annotations

REACTION = 0.05
VOL_MULT = 2.0
VOL_WIN = 20
LOOKBACK = 3          # the shadow log looks at report sessions among the last 3 bars (a missed morning is caught)


def classify(reaction: float, vol_ratio: float | None) -> str | None:
    if vol_ratio is None or vol_ratio < VOL_MULT:
        return None
    if reaction >= REACTION:
        return "UP"
    if reaction <= -REACTION:
        return "DOWN"
    return None


def events_for(days, closes, volumes, spy, sessions, start="2005-01-03") -> list:
    """(index, group, reaction, vol_ratio) for each report first session with a classified reaction."""
    idx = {d: i for i, d in enumerate(days)}
    out = []
    for s in sorted(sessions):
        i = idx.get(s)
        if i is None or i < VOL_WIN or s < start or days[i - 1] not in spy or s not in spy:
            continue
        if closes[i - 1] <= 0:
            continue
        reaction = (closes[i] / closes[i - 1] - 1) - (spy[s] / spy[days[i - 1]] - 1)
        base = [v for v in volumes[i - VOL_WIN:i] if v and v > 0]
        vol_ratio = volumes[i] / (sum(base) / len(base)) if base and volumes[i] else None
        g = classify(reaction, vol_ratio)
        if g:
            out.append((i, g, reaction, vol_ratio))
    return out


def recent_up_signals(symbol: str, days: list, closes: list, volumes: list, spy: dict, sessions,
                      lookback: int = LOOKBACK) -> list:
    """UP events whose report session is among the last ``lookback`` bars, as shadow-log signals.

    ``entry`` is the session after the report (the studies' entry close) when it is already in the bars, else None
    (the entry close is still ahead). Nothing here reads a later bar than the report session's own."""
    if len(days) < 2:
        return []
    recent = set(days[-lookback:])
    out = []
    for i, g, reaction, vol_ratio in events_for(days, closes, volumes, spy, {s for s in sessions if s in recent},
                                                start=days[0]):
        if g != "UP":
            continue
        out.append({"symbol": symbol, "report_session": days[i],
                    "entry_session": days[i + 1] if i + 1 < len(days) else None,
                    "reaction": round(reaction, 4), "vol_ratio": round(vol_ratio, 2),
                    "report_close": closes[i]})
    return out


def key(signal: dict) -> tuple:
    return signal["symbol"], signal["report_session"]


def new_signals(signals: list, logged: list, today: str) -> list:
    """Signals not logged before, stamped with the day they were seen. ``late`` = the entry close had already
    passed when it was first seen (the studies' entry was not reachable in real time)."""
    seen = {key(r) for r in logged if "symbol" in r and "report_session" in r}
    out = []
    for s in signals:
        if key(s) in seen:
            continue
        seen.add(key(s))
        out.append({**s, "seen_on": today, "late": s["entry_session"] is not None and s["entry_session"] < today})
    return out
