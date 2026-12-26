"""Per-stock Elliott fit (R&D #119, owner 2026-12-21): from the general pattern to each stock's own version,
on three timelines, recording every stock where it predicts.

Stages, generic to specific (each picks its settings on the FIT years only, then is judged on HOLDOUT):
  G0  textbook settings for every stock: the timeline's default swing, closes, textbook target multiple;
  G1  the swing size chosen per stock from the timeline's choices;
  G2  swing size, target multiple and price basis (closes, or bar highs/lows) chosen per stock.

A (stock, timeline, pattern) is CONFIRMED when, at its chosen settings: the fit years have >= MIN_EVENTS resolved
setups with z >= FIT_Z, the holdout has >= MIN_EVENTS, and the holdout excess hit rate beats 40 shuffles of the
stock's own returns at p <= 0.05 (amendments 1 and 2, 2026-12-21). Each fit is recorded with its settings, both scores, every holdout
setup, any setup open now, a note and the bars it saw. The same run on each stock's shuffled returns
(placebo) counts how many fits appear with no wave structure at all.
"""
from __future__ import annotations

import zlib
from datetime import date, datetime

from aether.services.research.domain import elliott
from aether.services.research.domain import elliott_fit as F
from aether.services.research.elliott_app import bars_seen, is_fresh
from aether.services.research.ports import CatalogStore

START, SPLIT = "2004-01-01", "2016-01-01"
MIN_EVENTS = 8
FIT_Z = 1.0
MIN_BARS = 1000
SHUFFLES = 40          # per-stock test: shuffles of the stock's own returns (amendment 2026-12-21)
SHUFFLE_P = 0.05


def _split(rows: list) -> tuple:
    """Fit: set up AND resolved before SPLIT (so no fit score sees a bar from the holdout years).
    Holdout: set up on or after SPLIT."""
    fit = [r for r in rows if START <= r["date"] < SPLIT and r["end"] is not None and r["end"] < SPLIT]
    hold = [r for r in rows if r["date"] >= SPLIT]
    return fit, hold


def _grid(stage: str, timeline: str, pattern: str) -> list:
    _, default, choices = F.TIMELINES[timeline]
    if stage == "G0":
        return [(default, F.TEXTBOOK[pattern], "close")]
    if stage == "G1":
        return [(t, F.TEXTBOOK[pattern], "close") for t in choices]
    return [(t, m, b) for t in choices for m in F.MULTIPLES[pattern] for b in F.BASES]


def choose(cands: list) -> tuple:
    """Pick the settings with the best FIT score (enough fit setups first, then the highest z). The holdout
    plays no part in the choice. Returns (params, rows, fit score, holdout score, holdout rows)."""
    best = None
    for params, rows in cands:
        fit, hold = _split(rows)
        fs = F.score(fit)
        rank = (fs["events"] >= MIN_EVENTS, fs["z"] if fs["z"] is not None else -99)
        if best is None or rank > best[0]:
            best = (rank, params, rows, fs, F.score(hold), hold)
    return best[1:]


class _Rows:
    """Setups with outcomes for one timeline's bars. Zigzags and setups are cached per (swing, basis, pattern)
    and reused across target multiples."""

    def __init__(self, d, h, lo, c, horizon: int):
        self.d, self.h, self.lo, self.c, self.horizon = d, h, lo, c, horizon
        self.cache: dict = {}

    def get(self, thr: float, mult: float, basis: str, pattern: str) -> list:
        key = (thr, basis, pattern)
        if key not in self.cache:
            hl = basis == "hl"
            piv = elliott.zigzag(self.d, self.c, thr, self.h if hl else None, self.lo if hl else None)
            self.cache[key] = F.setups(self.d, self.c, piv, pattern)
        rows = []
        for s in self.cache[key]:
            tgt, stp = F.levels(pattern, s["pts"], s["up"], mult)
            o = F.outcome(self.c, s["e"], tgt, stp, self.horizon)
            if o is not None:
                rows.append({"date": s["date"], "direction": "up" if s["up"] else "down",
                             "open": o["hit"] is None and len(self.c) - 1 - s["e"] < self.horizon,
                             "end": self.d[s["e"] + o["bars"]] if o["bars"] else None,
                             "pivots": [[pd, round(pp, 4)] for pd, pp in zip(s["p_dates"], s["pts"])], **o})
        return rows


def fit_series(d, h, lo, c, stages=("G0", "G1", "G2")) -> list:
    """Every (stage, timeline, pattern) on one stock's bars: chosen settings, fit and holdout scores, rows.
    Zigzags and setups are computed once per (timeline, swing, basis) and reused across target multiples."""
    out = []
    for tl in F.TIMELINES:
        td, th, tlo, tc = F.series_for(d, h, lo, c, tl)
        rows_for = _Rows(td, th, tlo, tc, F.HORIZON[F.TIMELINES[tl][0]])

        for pattern in F.PATTERNS:
            for stage in stages:
                cands = [((thr, mult, basis), rows_for.get(thr, mult, basis, pattern)) for thr, mult, basis in _grid(stage, tl, pattern)]
                (thr, mult, basis), rows, fs, hs, hold = choose(cands)
                out.append({"stage": stage, "timeline": tl, "pattern": pattern,
                            "params": {"swing": thr, "multiple": mult, "basis": basis, "bars": F.TIMELINES[tl][0]},
                            "fit": fs, "holdout": hs, "rows": rows, "hold_rows": hold})
    return out


def eligible(result: dict) -> bool:
    """Fit years pass (enough setups, z >= FIT_Z at the chosen settings) and the holdout has enough setups.
    The holdout is then judged ONLY by the own-shuffle test (amendment 2 2026-12-21): filtering on the holdout
    score first and then comparing with unfiltered shuffles made random series pass (run 2 placebo: 96 of 302)."""
    f, h = result["fit"], result["holdout"]
    return (f["events"] >= MIN_EVENTS and f["z"] is not None and f["z"] >= FIT_Z and h["events"] >= MIN_EVENTS)


def note(sym: str, r: dict) -> str:
    p, f, h = r["params"], r["fit"], r["holdout"]
    txt = (f"{sym} {r['timeline']} {r['pattern']} ({r['stage']}: {p['swing']:.0%} swings on {p['bars']} "
           f"{'closes' if p['basis'] == 'close' else 'highs/lows'}, target {p['multiple']}x): fit 2004-2015 "
           f"{f['hits']}/{f['events']} hits vs {f['expected']} expected (z {f['z']:.1f}); holdout 2016+ "
           f"{h['hits']}/{h['events']} vs {h['expected']} (z {h['z']:.1f}).")
    sh = r.get("shuffle")
    if sh:
        txt += (f" Own-shuffle test: p {sh['p']} over {sh['draws']} shuffles -> "
                f"{'CONFIRMED' if sh['pass'] else 'not confirmed'}.")
    live = r.get("open")
    if live:
        txt += (f" Open now: {live['direction']} setup from {live['date']}, entry {live['entry']:.2f}, "
                f"target {live['target']:.2f}, stop {live['stop']:.2f}.")
    return txt


def cut_index(dates: list) -> int:
    return next((i for i, d in enumerate(dates) if d >= SPLIT), len(dates))


def p_value(real: float | None, vals: list) -> float:
    """Share of shuffles at or above the real value, counting the real one (no real value -> 1.0)."""
    if real is None:
        return 1.0
    return (1 + sum(1 for v in vals if v >= real)) / (1 + len(vals))


def passes(real: float | None, pv: float) -> bool:
    """Confirmed: a positive real excess hit rate that beats the shuffles at p <= SHUFFLE_P."""
    return real is not None and real > 0 and pv <= SHUFFLE_P


def shuffle_test(sym: str, d, h, lo, c, r: dict, draws: int = SHUFFLES) -> dict:
    """Judge one fit against the stock's OWN randomness: replay its chosen settings on `draws` shuffles of its
    returns (shuffled within the fit and holdout years separately, so drift is kept) and rank the real holdout
    excess hit rate among them. p = (1 + shuffles at or above the real value) / (1 + shuffles scored)."""
    p = r["params"]
    real = F.excess_rate(r["holdout"])
    cut = cut_index(d)
    vals = []
    for k in range(draws):
        sh, sl, sc = F.shuffled(h, lo, c, zlib.crc32(f"{sym}:{k}".encode()), cut=cut)
        td, th, tlo, tc = F.series_for(d, sh, sl, sc, r["timeline"])
        rows = _Rows(td, th, tlo, tc, F.HORIZON[F.TIMELINES[r["timeline"]][0]]).get(p["swing"], p["multiple"], p["basis"], r["pattern"])
        v = F.excess_rate(F.score(_split(rows)[1]))
        if v is not None:
            vals.append(v)
    pv = p_value(real, vals)
    vals.sort()
    return {"draws": len(vals), "real_excess": real, "p95": vals[int(0.95 * len(vals)) - 1] if vals else None,
            "p": round(pv, 4), "pass": passes(real, pv)}


class ElliottFit:
    def __init__(self, bars, store: CatalogStore, log=None):
        self.bars, self.store, self.log = bars, store, log

    def scan_symbol(self, sym: str, as_of: str | None = None, placebo: bool = False) -> list:
        d, h, lo, c = self.bars.ohlc(sym, as_of)
        if len(c) < MIN_BARS or not d or d[0] >= SPLIT:
            return []
        if placebo:
            h, lo, c = F.shuffled(h, lo, c, zlib.crc32(sym.encode()), cut=cut_index(d))
        out = []
        for r in fit_series(d, h, lo, c):
            if not eligible(r):
                continue
            r["shuffle"] = shuffle_test(sym, d, h, lo, c, r)
            last = r["rows"][-1] if r["rows"] else None
            r["open"] = last if last and last["open"] else None
            rec = {"symbol": sym, "stage": r["stage"], "timeline": r["timeline"], "pattern": r["pattern"],
                   "params": r["params"], "fit": r["fit"], "holdout": r["holdout"], "holdout_setups": r["hold_rows"],
                   "open": r["open"], "shuffle": r["shuffle"], "confirmed": r["shuffle"]["pass"]}
            if not placebo:
                rec["note"] = note(sym, r)
                rec["repro"] = {**bars_seen(d, c), "highs_lows_sha256": bars_seen(d, [a + b for a, b in zip(h, lo)])["closes_sha256"]}
            out.append(rec)
        return out

    def run(self, symbols=None, as_of: str | None = None, day: str | None = None, placebo: bool = True,
            command: str | None = None, code_version: str | None = None) -> dict:
        ref = as_of or date.today().isoformat()
        found, counts, scanned, skipped = [], {}, 0, 0
        pl_counts: dict = {}
        conf: dict = {}
        pl_conf: dict = {}
        for sym in symbols or self.bars.symbols():
            d, _, _, c = self.bars.ohlc(sym, as_of)
            if len(c) < MIN_BARS or not is_fresh(d[-1] if d else None, ref) or d[0] >= SPLIT:
                skipped += 1
                continue
            scanned += 1
            for rec in self.scan_symbol(sym, as_of):
                k = f"{rec['stage']}/{rec['timeline']}/{rec['pattern']}"
                counts[k] = counts.get(k, 0) + 1
                if rec["confirmed"]:
                    conf[k] = conf.get(k, 0) + 1
                    found.append(rec)
            if placebo:
                for rec in self.scan_symbol(sym, as_of, placebo=True):
                    k = f"{rec['stage']}/{rec['timeline']}/{rec['pattern']}"
                    pl_counts[k] = pl_counts.get(k, 0) + 1
                    if rec["confirmed"]:
                        pl_conf[k] = pl_conf.get(k, 0) + 1
        found.sort(key=lambda r: (r["stage"], r["shuffle"]["p"], -(r["holdout"]["z"] or 0)))
        day = day or as_of or date.today().isoformat()
        snap = {"as_of": as_of, "symbols_scanned": scanned, "symbols_skipped": skipped,
                "rules": {"start": START, "split": SPLIT, "min_events": MIN_EVENTS, "fit_z": FIT_Z,
                          "timelines": F.TIMELINES, "multiples": F.MULTIPLES, "textbook": F.TEXTBOOK,
                          "bases": F.BASES, "horizon": F.HORIZON, "min_bars": MIN_BARS,
                          "shuffles": SHUFFLES, "shuffle_p": SHUFFLE_P, "holdout_judged_by": "own-shuffle test only"},
                "eligible_by_cell": counts, "placebo_eligible_by_cell": pl_counts if placebo else None,
                "confirmed_by_cell": conf, "placebo_confirmed_by_cell": pl_conf if placebo else None,
                "fits": found,
                "repro": {"command": command, "code_version": code_version, "as_of": as_of,
                          "placebo_seed": "crc32(symbol)"}}
        snap["path"] = self.store.save(day, snap)
        run_at = datetime.now().isoformat(timespec="seconds")      # tells same-day reruns apart in the log
        self.store.append_log([{"run_day": day, "run_at": run_at, "as_of": as_of, "code_version": code_version,
                                **{k: r[k] for k in
                                ("symbol", "stage", "timeline", "pattern", "params", "fit", "holdout", "shuffle", "confirmed", "open", "note", "repro")}}
                               for r in found])
        return snap
