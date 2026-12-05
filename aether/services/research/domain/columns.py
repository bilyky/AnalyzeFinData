"""The Research sheet's column map (R&D #78 S6, plan P9). Pure: no I/O.

One home for "which column holds what". The labelled columns match the header row that
``aether.workbook_write.RESEARCH_HEADERS`` writes (a test keeps the two in step). Two columns
the screener fills have no header label: the symbol (column 3) and the sell-side previous
close (column 8, usually empty, so the exit code falls back to cost).
"""
from dataclasses import dataclass
from typing import Any

# name -> (0-based column index, header label, or None for a column with no label)
COLUMNS = {
    "symbol":           (3, None),
    "industry":         (4, "Industry"),
    "prev_pgr":         (5, "Prev PGR"),
    "pgr":              (6, "PGR"),
    "ind_strength":     (7, "Ind Strength"),
    "sell_prev_close":  (8, None),
    "stop":             (9, "Stop"),
    "price":            (10, "Price"),
    "target":           (11, "Target"),
    "rr":               (12, "R/R"),
    "prev_move_pct":    (13, "Prev Move%"),
    "prev_pct":         (14, "Prev %"),
    "change_pct":       (15, "Change%"),
    "lt_trend":         (17, "LT Trend"),
    "money_flow":       (18, "Money Flow"),
    "obos":             (19, "OB/OS"),
    "setup":            (20, "Setup"),
    "br_score":         (21, "BR Score"),
    "seasonal":         (22, "Seasonal"),
    "win10":            (23, "Win% 10d"),
    "s10":              (24, "Short10"),
    "l60":              (25, "Long60"),
    "patterns":         (26, "Patterns"),
}


def header_mismatches(header) -> list:
    """Labelled columns whose header cell doesn't say what the map expects, as
    ``(index, expected, found)``. An empty list means the layout is the one the code reads."""
    header = tuple(header or ())
    bad = []
    for _name, (idx, label) in COLUMNS.items():
        if label is None:
            continue
        found = header[idx] if idx < len(header) else None
        if str(found or "").strip() != label:
            bad.append((idx, label, found))
    return bad


@dataclass(frozen=True)
class ResearchRow:
    """One screened symbol, by name instead of position. Values are as stored (not converted)."""
    symbol: Any = None
    industry: Any = None
    prev_pgr: Any = None
    pgr: Any = None
    ind_strength: Any = None
    sell_prev_close: Any = None
    stop: Any = None
    price: Any = None
    target: Any = None
    rr: Any = None
    prev_move_pct: Any = None
    prev_pct: Any = None
    change_pct: Any = None
    lt_trend: Any = None
    money_flow: Any = None
    obos: Any = None
    setup: Any = None
    br_score: Any = None
    seasonal: Any = None
    win10: Any = None
    s10: Any = None
    l60: Any = None
    patterns: Any = None
    raw: tuple = ()

    @classmethod
    def from_values(cls, row) -> "ResearchRow":
        row = tuple(row)
        values = {name: (row[idx] if idx < len(row) else None) for name, (idx, _label) in COLUMNS.items()}
        return cls(**values, raw=row)
