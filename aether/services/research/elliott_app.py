"""Elliott catalog (R&D #119 S1): count every symbol on every timeline, keep the easy matches.

"Easy match" is fixed here before any result is read (roadmap #119, S1):
  * a textbook count (all hard rules pass): in_wave3, in_wave5 or complete5. Ending diagonals are
    listed under `diagonals`, never as easy matches;
  * clean score >= EASY_MIN_CLEAN;
  * the count's newest pivot is recent: within RECENT_BARS bars of the last bar on that timeline.
S1 describes; it predicts nothing. The log keeps every easy match per run for S2/S3 to check later.
"""
from __future__ import annotations

from datetime import date

from aether.services.research.domain import elliott
from aether.services.research.ports import BarSource, CatalogStore

EASY_MIN_CLEAN = 0.60
RECENT_BARS = {"short": 30, "medium": 90, "long": 52}
EASY_STAGES = ("in_wave3", "in_wave5", "complete5")
MIN_BARS = 260                      # about a year of daily bars before a symbol is counted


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
        easy, diagonals, counted, skipped = [], [], 0, 0
        for sym in symbols or self.bars.symbols():
            dates, closes = self.bars.closes(sym, as_of)
            if len(closes) < MIN_BARS:
                skipped += 1
                continue
            counted += 1
            for tl in timelines or elliott.TIMELINES:
                st = elliott.count(dates, closes, tl)
                if not st.stage:
                    continue
                since = bars_since_last_pivot(st, dates)
                row = {"symbol": sym, "bars_since_last_pivot": since, **st.as_dict()}
                if is_easy(st, since):
                    easy.append(row)
                elif st.stage == "diagonal5" and since is not None and since <= RECENT_BARS[tl]:
                    diagonals.append(row)
        easy.sort(key=lambda r: (-r["clean"], r["symbol"], r["timeline"]))
        return {"as_of": as_of, "symbols_counted": counted, "symbols_skipped": skipped,
                "rules": {"easy_min_clean": EASY_MIN_CLEAN, "recent_bars": RECENT_BARS,
                          "timelines": elliott.TIMELINES, "stages": EASY_STAGES},
                "easy": easy, "diagonals": diagonals}

    def run(self, symbols=None, as_of: str | None = None, day: str | None = None) -> dict:
        snap = self.scan(symbols, as_of)
        day = day or as_of or date.today().isoformat()
        snap["path"] = self.store.save(day, snap)
        self.store.append_log([{"run_day": day, "as_of": as_of, "symbol": r["symbol"], "timeline": r["timeline"],
                                "stage": r["stage"], "direction": r["direction"], "clean": r["clean"],
                                "progress": r["progress"], "target": r["target"], "last_price": r["last_price"],
                                "last_date": r["last_date"],
                                "pivots": [[p["date"], round(p["price"], 4)] for p in r["pivots"]]}
                               for r in snap["easy"]])
        return snap
