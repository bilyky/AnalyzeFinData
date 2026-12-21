"""Elliott catalog (R&D #119 S1): count every symbol on every timeline, keep the easy matches.

"Easy match" is fixed here before any result is read (roadmap #119, S1):
  * a textbook count (all hard rules pass): in_wave3, in_wave5 or complete5. Ending diagonals are
    listed under `diagonals`, never as easy matches;
  * clean score >= EASY_MIN_CLEAN;
  * the count's newest pivot is recent: within RECENT_BARS bars of the last bar on that timeline.
S1 describes; it predicts nothing. The log keeps every easy match per run for S2/S3 to check later.

Amendments after the first run (2026-12-21, disclosed in roadmap #119; the first snapshot is kept):
  * a symbol whose last bar is more than MAX_STALE_DAYS (market data's limit) before the as-of date is
    skipped: 16 of the first 130 easy matches were dead or stale files;
  * each easy match carries a `tier`: "strong" for wave 5 / 5-waves-done counts scored on >= 3 ratios,
    else "easy" (115 of the first 130 were wave-3 counts scored on one ratio). The easy rule is unchanged.
"""
from __future__ import annotations

from datetime import date, timedelta

from aether.services.market_data.api import MAX_STALE_DAYS
from aether.services.research.domain import elliott
from aether.services.research.ports import BarSource, CatalogStore

EASY_MIN_CLEAN = 0.60
RECENT_BARS = {"short": 30, "medium": 90, "long": 52}
EASY_STAGES = ("in_wave3", "in_wave5", "complete5")
MIN_BARS = 260                      # about a year of daily bars before a symbol is counted
STRONG_STAGES = ("in_wave5", "complete5")
STRONG_MIN_RATIOS = 3


def tier(state: elliott.WaveState) -> str:
    return "strong" if state.stage in STRONG_STAGES and len(state.ratios) >= STRONG_MIN_RATIOS else "easy"


def is_fresh(last_date: str | None, ref_day: str) -> bool:
    """The series' last bar is within MAX_STALE_DAYS calendar days of the as-of day."""
    if not last_date:
        return False
    return date.fromisoformat(last_date) >= date.fromisoformat(ref_day) - timedelta(days=MAX_STALE_DAYS)


def bars_since_last_pivot(state: elliott.WaveState, dates: list) -> int | None:
    """Bars on the state's own timeline between the count's newest pivot and the last bar."""
    if not state.pivots:
        return None
    bars, _ = elliott.TIMELINES[state.timeline]
    d = elliott.weekly(dates, [0.0] * len(dates))[0] if bars == "weekly" else dates
    return len(d) - 1 - state.pivots[-1].i


def is_easy(state: elliott.WaveState, since: int | None) -> bool:
    return (state.stage in EASY_STAGES and state.clean >= EASY_MIN_CLEAN and since is not None
            and since <= RECENT_BARS[state.timeline])


class ElliottCatalog:
    def __init__(self, bars: BarSource, store: CatalogStore, log=None):
        self.bars, self.store, self.log = bars, store, log

    def scan(self, symbols=None, as_of: str | None = None, timelines=None) -> dict:
        easy, diagonals, counted, skipped, stale = [], [], 0, 0, 0
        ref = as_of or date.today().isoformat()
        for sym in symbols or self.bars.symbols():
            dates, closes = self.bars.closes(sym, as_of)
            if len(closes) < MIN_BARS:
                skipped += 1
                continue
            if not is_fresh(dates[-1], ref):
                stale += 1
                continue
            counted += 1
            for tl in timelines or elliott.TIMELINES:
                st = elliott.count(dates, closes, tl)
                if not st.stage:
                    continue
                since = bars_since_last_pivot(st, dates)
                row = {"symbol": sym, "bars_since_last_pivot": since, "tier": tier(st), **st.as_dict()}
                if is_easy(st, since):
                    easy.append(row)
                elif st.stage == "diagonal5" and since is not None and since <= RECENT_BARS[tl]:
                    diagonals.append(row)
        easy.sort(key=lambda r: (r["tier"] != "strong", -r["clean"], r["symbol"], r["timeline"]))
        return {"as_of": as_of, "symbols_counted": counted, "symbols_skipped": skipped, "symbols_stale": stale,
                "rules": {"easy_min_clean": EASY_MIN_CLEAN, "recent_bars": RECENT_BARS,
                          "timelines": elliott.TIMELINES, "stages": EASY_STAGES,
                          "max_stale_days": MAX_STALE_DAYS, "strong": {"stages": STRONG_STAGES, "min_ratios": STRONG_MIN_RATIOS}},
                "easy": easy, "diagonals": diagonals}

    def run(self, symbols=None, as_of: str | None = None, day: str | None = None) -> dict:
        snap = self.scan(symbols, as_of)
        day = day or as_of or date.today().isoformat()
        snap["path"] = self.store.save(day, snap)
        self.store.append_log([{"run_day": day, "as_of": as_of, "symbol": r["symbol"], "timeline": r["timeline"],
                                "stage": r["stage"], "tier": r["tier"], "direction": r["direction"], "clean": r["clean"],
                                "progress": r["progress"], "target": r["target"], "last_price": r["last_price"],
                                "last_date": r["last_date"],
                                "pivots": [[p["date"], round(p["price"], 4)] for p in r["pivots"]]}
                               for r in snap["easy"]])
        return snap
