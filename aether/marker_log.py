"""The markers' live record (validation): one JSON line per marker, fund and bar, fired or not, in
``Data/marker_shadow.jsonl``. This module is that file's only writer; it is the JSON-lines adapter of the
``markers.SignalLog`` port. Storage only: the scoring is domain logic (``markers.score_shadow``).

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

