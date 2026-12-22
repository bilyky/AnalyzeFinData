"""Daily forward tracker for the per-stock Elliott fit (R&D #119, owner 2026-12-21).

The fit run confirms cells (stock, timeline, pattern, settings) on past data, about as many as chance gives,
so only NEW data can tell a real fit from a lucky one. Each day this:
  * re-finds every confirmed cell's setups on the newest bars, with the cell's own settings;
  * records each setup dated AFTER the registry's as-of day once ("forward"), and the setups still open on
    that day ("carried": already seen when the cell was confirmed, so they are kept apart and not scored);
  * updates outcomes as later closes reach the target or the stop (or the horizon passes);
  * scores the resolved forward setups: hits vs the random-walk expectation (domain/elliott_fit.score).
State lives in Data/elliott_forward_<registry day>.json (one file per registry, so a new fit run starts a new
record); every new setup and every resolution is appended to the forward log. The store is the only writer.
"""
from __future__ import annotations

from datetime import date, datetime

from aether.services.research.domain import elliott_fit as F
from aether.services.research.elliott_fit_app import _Rows


def cells(registry: dict) -> list:
    """Unique (symbol, timeline, pattern, settings) from a fit snapshot; the stages that chose them are merged."""
    out: dict = {}
    for f in registry.get("fits", []):
        p = f["params"]
        key = (f["symbol"], f["timeline"], f["pattern"], p["swing"], p["multiple"], p["basis"])
        if key not in out:
            out[key] = {"symbol": f["symbol"], "timeline": f["timeline"], "pattern": f["pattern"], "params": p,
                        "stages": []}
        out[key]["stages"].append(f["stage"])
    return list(out.values())


def setup_key(cell: dict, row: dict) -> str:
    p = cell["params"]
    return (f"{cell['symbol']}|{cell['timeline']}|{cell['pattern']}|{p['swing']}|{p['multiple']}|{p['basis']}|"
            f"{row['date']}|{row['direction']}")


def kind_of(row: dict, reg_day: str) -> str | None:
    """forward: set up after the registry day. carried: set up on or before it and still open then. None: done."""
    if row["date"] > reg_day:
        return "forward"
    if (row["end"] is None and row["open"]) or (row["end"] is not None and row["end"] > reg_day):
        return "carried"
    return None


def status_of(row: dict) -> str:
    """hit / stopped (a close reached the target / the stop first), expired (neither within the horizon), open."""
    if row["hit"] is not None:
        return "hit" if row["hit"] else "stopped"
    return "open" if row["open"] else "expired"


class ElliottForward:
    def __init__(self, bars, store, log=None):
        self.bars, self.store, self.log = bars, store, log

    def run(self, registry: dict, as_of: str | None = None, day: str | None = None) -> dict:
        reg_day = registry["as_of"]
        day = day or as_of or date.today().isoformat()
        state = self.store.load(reg_day) or {"registry_as_of": reg_day, "setups": {}}
        setups = state["setups"]
        events, watched = [], cells(registry)
        run_at = datetime.now().isoformat(timespec="seconds")
        by_sym: dict = {}
        for c in watched:
            by_sym.setdefault(c["symbol"], []).append(c)
        for sym, cs in sorted(by_sym.items()):
            d, h, lo, cl = self.bars.ohlc(sym, as_of)
            if not cl:
                continue
            for c in cs:
                td, th, tlo, tc = F.series_for(d, h, lo, cl, c["timeline"])
                p = c["params"]
                rows = _Rows(td, th, tlo, tc, F.HORIZON[F.TIMELINES[c["timeline"]][0]]).get(
                    p["swing"], p["multiple"], p["basis"], c["pattern"])
                for r in rows:
                    kind = kind_of(r, reg_day)
                    if kind is None:
                        continue
                    key = setup_key(c, r)
                    rec = setups.get(key)
                    if rec is None:
                        rec = {"key": key, "symbol": sym, "timeline": c["timeline"], "pattern": c["pattern"],
                               "params": p, "stages": c["stages"], "kind": kind, "date": r["date"],
                               "direction": r["direction"], "entry": r["entry"], "target": r["target"],
                               "stop": r["stop"], "p": r["p"], "status": "open", "hit": None, "bars": None,
                               "end": None, "first_seen": day, "resolved_on": None}
                        setups[key] = rec
                        events.append({"event": "new", "day": day, "run_at": run_at, **rec})
                    st = status_of(r)
                    if rec["status"] == "open" and st != "open":
                        rec.update(status=st, hit=r["hit"], bars=r["bars"], end=r["end"], resolved_on=day)
                        events.append({"event": "resolved", "day": day, "run_at": run_at, **rec})
        fwd = [s for s in setups.values() if s["kind"] == "forward"]
        state.update({"updated": day, "as_of": as_of, "cells_watched": len(watched),
                      "score_forward": F.score(fwd),
                      "open": sorted([k for k, s in setups.items() if s["status"] == "open"])})
        state["path"] = self.store.save(reg_day, state)
        self.store.append_log(events)
        state["events_today"] = events
        return state
