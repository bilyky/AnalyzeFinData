"""Elliott catalog (R&D #119 S1): count every symbol on every timeline, keep the easy matches.

"Easy match" is fixed here before any result is read (roadmap #119, S1):
  * a textbook count (all hard rules pass): in_wave3, in_wave5 or complete5. Ending diagonals are
    listed under `diagonals`, never as easy matches;
  * clean score >= EASY_MIN_CLEAN;
  * the count's newest pivot is recent: within RECENT_BARS bars of the last bar on that timeline.
S1 describes; it predicts nothing. The log keeps every easy match per run for S2/S3 to check later.

Owner 2026-12-21: record EVERY detected case, not only the easy ones, with notes to reproduce it. Each
detection in `detected` carries `note` (plain text: scale, stage, pivots, ratios, rules), `easy`/`tier`/`recent`
tags, and `repro` (the bars it saw: count, first/last date, a fingerprint of the closes). The snapshot's
`repro` has the command and code version; `verify()` re-counts a snapshot and reports any row that differs.

Amendments after the first run (2026-12-21, disclosed in roadmap #119; the first snapshot is kept):
  * a symbol whose last bar is more than MAX_STALE_DAYS (market data's limit) before the as-of date is
    skipped: 16 of the first 130 easy matches were dead or stale files;
  * each easy match carries a `tier`: "strong" for wave 5 / 5-waves-done counts scored on >= 3 ratios,
    else "easy" (115 of the first 130 were wave-3 counts scored on one ratio). The easy rule is unchanged.
"""
from __future__ import annotations

import hashlib
from datetime import date, datetime, timedelta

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
        detected, counted, skipped, stale = [], 0, 0, 0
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
            seen = bars_seen(dates, closes)
            for tl in timelines or elliott.TIMELINES:
                st = elliott.count(dates, closes, tl)
                if not st.stage:
                    continue
                since = bars_since_last_pivot(st, dates)
                detected.append({"symbol": sym, "bars_since_last_pivot": since, "tier": tier(st),
                                 "easy": is_easy(st, since),
                                 "recent": since is not None and since <= RECENT_BARS[tl],
                                 **st.as_dict(), "note": elliott.describe(st), "repro": seen})
        detected.sort(key=lambda r: (not r["easy"], r["tier"] != "strong", -r["clean"], r["symbol"], r["timeline"]))
        easy = [r for r in detected if r["easy"]]
        diagonals = [r for r in detected if r["stage"] == "diagonal5" and r["recent"]]
        return {"as_of": as_of, "symbols_counted": counted, "symbols_skipped": skipped, "symbols_stale": stale,
                "rules": {"easy_min_clean": EASY_MIN_CLEAN, "recent_bars": RECENT_BARS,
                          "timelines": elliott.TIMELINES, "stages": EASY_STAGES,
                          "max_stale_days": MAX_STALE_DAYS, "strong": {"stages": STRONG_STAGES, "min_ratios": STRONG_MIN_RATIOS},
                          "min_bars": MIN_BARS},
                "detected": detected, "easy": easy, "diagonals": diagonals}

    def run(self, symbols=None, as_of: str | None = None, day: str | None = None,
            command: str | None = None, code_version: str | None = None) -> dict:
        snap = self.scan(symbols, as_of)
        day = day or as_of or date.today().isoformat()
        snap["repro"] = {"command": command, "code_version": code_version, "as_of": as_of, "symbols": symbols,
                         "how": "re-run the command at this code version on the same bars; verify() checks it"}
        snap["path"] = self.store.save(day, snap)
        run_at = datetime.now().isoformat(timespec="seconds")      # tells same-day reruns apart in the log
        self.store.append_log([{"run_day": day, "run_at": run_at, "as_of": as_of, "code_version": code_version,
                                "symbol": r["symbol"], "timeline": r["timeline"], "stage": r["stage"],
                                "direction": r["direction"], "easy": r["easy"], "tier": r["tier"],
                                "clean": r["clean"], "progress": r["progress"], "target": r["target"],
                                "last_price": r["last_price"], "last_date": r["last_date"],
                                "pivots": [[p["date"], round(p["price"], 4)] for p in r["pivots"]],
                                "note": r["note"], "repro": r["repro"]}
                               for r in snap["detected"]])
        return snap

    def verify(self, snap: dict) -> list:
        """Re-count every detection in a saved snapshot. Returns one problem line per row that differs."""
        problems = []
        as_of = snap.get("as_of") or (snap.get("repro") or {}).get("as_of")
        cache: dict = {}
        for r in snap.get("detected", []):
            sym = r["symbol"]
            if sym not in cache:
                cache[sym] = self.bars.closes(sym, as_of or r["last_date"])
            dates, closes = cache[sym]
            seen = bars_seen(dates, closes)
            if seen != r.get("repro"):
                problems.append(f"{sym}: bars differ ({r.get('repro')} vs now {seen})")
                continue
            st = elliott.count(dates, closes, r["timeline"])
            now = [(p.date, round(p.price, 4)) for p in st.pivots]
            was = [(p["date"], round(p["price"], 4)) for p in r["pivots"]]
            if (st.stage, st.direction, now) != (r["stage"], r["direction"], was):
                problems.append(f"{sym} {r['timeline']}: count differs ({r['stage']} -> {st.stage})")
        return problems


def bars_seen(dates: list, closes: list) -> dict:
    """What a count saw, so a re-run can prove it used the same bars."""
    blob = ",".join(f"{d}:{c:.6f}" for d, c in zip(dates, closes)).encode()
    return {"bars": len(closes), "first": dates[0] if dates else None, "last": dates[-1] if dates else None,
            "closes_sha256": hashlib.sha256(blob).hexdigest()[:16]}
