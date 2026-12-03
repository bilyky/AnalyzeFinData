"""The markers' live record (validation): one JSON line per marker, fund and bar, fired or not, in
``Data/marker_shadow.jsonl``. This module is that file's only writer; it is the JSON-lines adapter of the
``markers.SignalLog`` port.

Planned home (named in plans/aether-services-progress.json): with ``aether/markers.py``, it moves into the research
service when that service lands (S6, PR #334): markers -> ``domain/markers.py``, this file -> ``adapters/``.
Kept apart from the buy-rule shadow log (``rule_shadow``): a module keeps its own data.
"""
from __future__ import annotations

import json
from pathlib import Path

from aether import ledgers
from aether.logger import get_logger

_log = get_logger("marker_log")
MAX_LINES = 20000


def record(symbol: str, date: str, close: float, red_streak: int, fired: bool, rule: str) -> dict:
    """One entry: the fund's last bar and whether the marker (by its R&D rule) fired on it."""
    return {"date": date, "symbol": symbol, "price": close, "rule": rule, "fired": bool(fired),
            "red_streak": int(red_streak)}


def log(entries: list, path=None) -> None:
    """Append entries (best-effort: a write failure is a warning, never a failed run)."""
    if not entries:
        return
    try:
        ledgers.append_jsonl(Path(path or ledgers.MARKER_SHADOW_FILE), entries, MAX_LINES)
    except Exception as e:
        _log.warning(f"[marker_log] write failed: {e}")


def read(path=None) -> list:
    p = Path(path or ledgers.MARKER_SHADOW_FILE)
    if not p.exists():
        return []
    out = []
    for line in p.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def score(entries: list, closes_by_symbol: dict, rule: str, h: int = 1) -> dict:
    """Per symbol: the mean h-session return after the bars where the marker fired vs after the other logged bars.
    One entry per (symbol, date) counts (the last one logged); bars whose h sessions haven't passed are skipped.
    Descriptive only, with n."""
    last = {}
    for e in entries:
        if e.get("rule") == rule and "fired" in e:
            last[(e["symbol"], e["date"])] = e
    out = {}
    for (sym, date), e in sorted(last.items()):
        series = closes_by_symbol.get(sym) or {}
        days = sorted(d for d in series if d >= date)
        if len(days) <= h or days[0] != date:
            continue
        r = series[days[h]] / series[days[0]] - 1
        g = out.setdefault(sym, {"fired": [], "other": []})
        g["fired" if e["fired"] else "other"].append(r)
    return {s: {k: {"n": len(v), "mean": (sum(v) / len(v)) if v else None} for k, v in g.items()} for s, g in out.items()}
