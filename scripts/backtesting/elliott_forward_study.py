"""R&D #119 stage S2: do finished Elliott wave counts predict the next move? (pre-registered in plans/roadmap.md)

Point in time over 2004-2026. A finished count (5-wave impulse or ending diagonal, from
`elliott.finished_events`) is known at the close of the bar whose reversal confirmed its 6th pivot.
Entry is the NEXT trading day's close. Elliott says a finished impulse is followed by a correction,
so the predicted sign is -1 after an up-impulse and +1 after a down-impulse.

Measure: signed excess = sign x (stock return - SPY return) - 0.10% cost, over 20 sessions (primary)
and 60 sessions (secondary). Events are averaged per calendar month; t is over months.

PASS for a cell (timeline x kind, 20 sessions) needs all of:
  1. mean > 0 with t >= 2.0 in BOTH halves (2004-2015 and 2016-2026);
  2. full-sample mean above the 95th percentile of a time-shifted placebo
     (same stocks and signs, entry moved 60-250 bars, 200 draws);
  3. full-sample mean > 0 for BOTH directions (up and down impulses).
Verdict: SIGNAL if any of the 6 cells passes, else NO_SIGNAL. Reported, not judged: 60 sessions,
clean >= 0.6 subset, SPY regime (above/below its 200-day), and how often price reaches the wave-4 pivot.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import random
import sys
from collections import defaultdict
from datetime import datetime

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

from aether import paths  # noqa: E402
from aether.bootstrap import research_elliott  # noqa: E402
from aether.services.research.domain import elliott  # noqa: E402

START, SPLIT, END = "2004-01-01", "2016-01-01", "2026-12-31"
HORIZONS = (20, 60)
PRIMARY = 20
COST = 0.001
T_MIN = 2.0
PLACEBO_DRAWS = 200
PLACEBO_SHIFT = (60, 250)
SEED = 119
CLEAN_MIN = 0.6
REACH_BARS = 60
KINDS = ("complete5", "diagonal5")
EXCLUDE = {"SPY"}


def sign_of(direction: str) -> int:
    return -1 if direction == "up" else 1


def signed_excess(c: list, e: int, h: int, spy: dict, dates: list, sign: int) -> float | None:
    """sign x (stock - SPY) return from entry bar e over h bars, minus COST; None when out of range."""
    if e < 0 or e + h >= len(c) or c[e] <= 0:
        return None
    s0, s1 = spy.get(dates[e]), spy.get(dates[e + h])
    if not s0 or not s1:
        return None
    return sign * ((c[e + h] / c[e] - 1) - (s1 / s0 - 1)) - COST


def thin(events: list, gap: int) -> list:
    """Keep an event only if its entry is at least `gap` bars after the last kept one (per symbol, timeline, kind)."""
    last: dict = {}
    out = []
    for ev in sorted(events, key=lambda x: (x["symbol"], x["timeline"], x["kind"], x["e"])):
        key = (ev["symbol"], ev["timeline"], ev["kind"])
        if key in last and ev["e"] - last[key] < gap:
            continue
        last[key] = ev["e"]
        out.append(ev)
    return out


def month_stats(rows: list) -> dict:
    """rows: (date, value). Mean of monthly means, t over months, event count, hit rate."""
    by = defaultdict(list)
    for d, v in rows:
        by[d[:7]].append(v)
    means = [sum(v) / len(v) for v in by.values()]
    n = len(means)
    out = {"events": len(rows), "months": n, "mean": None, "t": None,
           "hit": (sum(1 for _, v in rows if v > 0) / len(rows)) if rows else None}
    if n:
        m = sum(means) / n
        out["mean"] = m
        if n > 2:
            sd = math.sqrt(sum((x - m) ** 2 for x in means) / (n - 1))
            out["t"] = m / (sd / math.sqrt(n)) if sd > 0 else None
    return out


def judge(h1: dict, h2: dict, full_mean: float | None, placebo_p95: float | None, dir_means: dict) -> dict:
    ok_half = all(h["mean"] is not None and h["mean"] > 0 and h["t"] is not None and h["t"] >= T_MIN for h in (h1, h2))
    ok_placebo = full_mean is not None and placebo_p95 is not None and full_mean > placebo_p95
    ok_dirs = all(dir_means.get(k) is not None and dir_means[k] > 0 for k in ("up", "down"))
    return {"halves": ok_half, "placebo": ok_placebo, "both_directions": ok_dirs,
            "pass": ok_half and ok_placebo and ok_dirs}


def collect(bars, symbols: list, spy: dict) -> tuple:
    """All events with entry index and forward results, plus per-symbol series for the placebo."""
    events, series = [], {}
    for sym in symbols:
        dates, c = bars.closes(sym)
        if len(c) < 300:
            continue
        series[sym] = (dates, c)
        pos = {d: i for i, d in enumerate(dates)}
        for tl in elliott.TIMELINES:
            for ev in elliott.finished_events(dates, c, tl):
                k = pos.get(ev["date"])
                if k is None or not (START <= ev["date"] <= END):
                    continue
                e = k + 1
                sign = sign_of(ev["direction"])
                row = dict(ev, symbol=sym, e=e, sign=sign, entry_date=dates[e] if e < len(dates) else None)
                for h in HORIZONS:
                    row[f"x{h}"] = signed_excess(c, e, h, spy, dates, sign)
                row["reach"] = reach(c, e, ev["p4"], sign)
                events.append(row)
    return events, series


def reach(c: list, e: int, p4: float, sign: int) -> bool | None:
    """Did price touch the wave-4 pivot within REACH_BARS after entry (the usual correction target)?"""
    if e + REACH_BARS >= len(c):
        return None
    win = c[e + 1:e + REACH_BARS + 1]
    return (min(win) <= p4) if sign < 0 else (max(win) >= p4)


def reach_shifted(c: list, e: int, e0: int, p4: float, sign: int) -> bool | None:
    """Placebo for `reach`: from shifted entry e, does price travel the same fractional distance toward
    the predicted side as wave 4 sat from the real entry e0?"""
    if e < 0 or e + REACH_BARS >= len(c) or c[e] <= 0 or c[e0] <= 0:
        return None
    return reach(c, e, c[e] * (p4 / c[e0]), sign)


def placebo(events: list, series: dict, spy: dict, h: int, rng: random.Random) -> list:
    """Per draw, the full-sample mean of monthly means with every entry shifted by +-60..250 bars."""
    out = []
    for _ in range(PLACEBO_DRAWS):
        rows = []
        for ev in events:
            dates, c = series[ev["symbol"]]
            off = rng.randint(*PLACEBO_SHIFT) * rng.choice((-1, 1))
            e = ev["e"] + off
            if e < 260:
                continue
            v = signed_excess(c, e, h, spy, dates, ev["sign"])
            if v is not None:
                rows.append((dates[e], v))
        m = month_stats(rows)["mean"]
        if m is not None:
            out.append(m)
    return sorted(out)


def pct(sorted_vals: list, q: float) -> float | None:
    if not sorted_vals:
        return None
    return sorted_vals[min(len(sorted_vals) - 1, int(q * len(sorted_vals)))]


def spy_regime(spy_dates: list, spy_c: list) -> dict:
    """date -> 'above'/'below' SPY's 200-day average (needs 200 prior bars)."""
    out, run = {}, 0.0
    for i, (d, c) in enumerate(zip(spy_dates, spy_c)):
        run += c
        if i >= 200:
            run -= spy_c[i - 200]
        if i >= 199:
            out[d] = "above" if c >= run / 200 else "below"
    return out


def analyse(events: list, series: dict, spy: dict, regime: dict) -> dict:
    rng = random.Random(SEED)
    cells = {}
    for tl in elliott.TIMELINES:
        for kind in KINDS:
            ev = thin([x for x in events if x["timeline"] == tl and x["kind"] == kind], PRIMARY)
            cell = {"events": len(ev)}
            for h in HORIZONS:
                key = f"x{h}"
                rows = [(x["date"], x[key]) for x in ev if x[key] is not None]
                full = month_stats(rows)
                h1 = month_stats([r for r in rows if r[0] < SPLIT])
                h2 = month_stats([r for r in rows if r[0] >= SPLIT])
                dirs = {d: month_stats([(x["date"], x[key]) for x in ev if x["direction"] == d and x[key] is not None])
                        for d in ("up", "down")}
                clean = month_stats([(x["date"], x[key]) for x in ev if x["clean"] >= CLEAN_MIN and x[key] is not None])
                reg = {r: month_stats([(x["date"], x[key]) for x in ev
                                       if regime.get(x["date"]) == r and x[key] is not None]) for r in ("above", "below")}
                res = {"full": full, "h1": h1, "h2": h2, "directions": dirs, "clean": clean, "regime": reg}
                if h == PRIMARY:
                    pl = placebo([x for x in ev if x[key] is not None], series, spy, h, rng)
                    res["placebo"] = {"draws": len(pl), "p50": pct(pl, 0.5), "p95": pct(pl, 0.95)}
                    res["verdict"] = judge(h1, h2, full["mean"], res["placebo"]["p95"],
                                           {d: dirs[d]["mean"] for d in dirs})
                cell[f"h{h}"] = res
            rr = [x["reach"] for x in ev if x["reach"] is not None]
            cell["reach_wave4_60d"] = (sum(rr) / len(rr)) if rr else None
            base = []
            for x in ev:
                c = series[x["symbol"]][1]
                e = x["e"] + rng.randint(*PLACEBO_SHIFT) * rng.choice((-1, 1))
                if e >= 260 and x["e"] < len(c):
                    v = reach_shifted(c, e, x["e"], x["p4"], x["sign"])
                    if v is not None:
                        base.append(v)
            cell["reach_wave4_60d_placebo"] = (sum(base) / len(base)) if base else None
            cells[f"{tl}/{kind}"] = cell
    passed = [k for k, v in cells.items() if v["h20"].get("verdict", {}).get("pass")]
    return {"cells": cells, "passed": passed, "verdict": "SIGNAL" if passed else "NO_SIGNAL"}


def _fmt(x, p=3):
    return "-" if x is None else f"{x:+.{p}f}"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--symbols", nargs="*")
    args = ap.parse_args(argv)
    bars = research_elliott().bars
    spy_dates, spy_c = bars.closes("SPY")
    spy = dict(zip(spy_dates, spy_c))
    regime = spy_regime(spy_dates, spy_c)
    symbols = [s for s in (args.symbols or bars.symbols()) if s not in EXCLUDE]
    events, series = collect(bars, symbols, spy)
    rep = analyse(events, series, spy, regime)
    rep.update({"study": "R&D #119 S2", "run_at": datetime.now().isoformat(timespec="seconds"),
                "symbols": len(series), "events_raw": len(events), "spy_last": spy_dates[-1] if spy_dates else None})
    out = os.path.join(paths.data_dir(), f"elliott_forward_study_{datetime.now():%Y-%m-%d}.json")
    tmp = out + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(rep, f, indent=1, default=str)
    os.replace(tmp, out)
    w = sys.stdout.write
    w(f"R&D #119 S2  symbols {len(series)}  raw events {len(events)}  verdict {rep['verdict']}  {out}\n")
    for k, cell in rep["cells"].items():
        a, b = cell["h20"], cell["h60"]
        v = a.get("verdict", {})
        w(f"{k:18s} n {cell['events']:5d} | 20d full {_fmt(a['full']['mean'], 4)} t {_fmt(a['full']['t'], 1)} "
          f"H1 {_fmt(a['h1']['mean'], 4)} (t {_fmt(a['h1']['t'], 1)}) H2 {_fmt(a['h2']['mean'], 4)} (t {_fmt(a['h2']['t'], 1)}) "
          f"placebo p95 {_fmt(a['placebo']['p95'], 4)} up {_fmt(a['directions']['up']['mean'], 4)} "
          f"down {_fmt(a['directions']['down']['mean'], 4)} -> {'PASS' if v.get('pass') else 'fail'} | "
          f"60d {_fmt(b['full']['mean'], 4)} (t {_fmt(b['full']['t'], 1)}) | reach w4 {_fmt(cell['reach_wave4_60d'], 2)} "
          f"vs placebo {_fmt(cell['reach_wave4_60d_placebo'], 2)}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
