"""
Earnings-drift portfolio: does buying after a strong, heavy-volume earnings reaction beat simply holding SPY?
(R&D #136, owner GO 2026-11-30: "we should explore any possibilities".) Pre-registered 2026-11-30.

R&D #98 step 3 Part A (#328) found DRIFT_UP: after an UP reaction, stocks kept beating SPY for weeks (H 20:
+5.6 / +3.6 bps a day, t 3.49 / 2.11; H 60: +5.0 / +3.9, t 4.2 / 2.9). That is a calendar-time average over every
event. This study asks the owner's question: run as a real portfolio with limited slots, costs and a stop, does it
beat SPY after costs, without a deeper drawdown?

EVENTS (the #328 definition, its own functions)
  UP events from earnings_drift_study.events_for: a report's first session d with a reaction (stock minus SPY,
  close to close) of +5% or more on at least 2x the 20-session mean volume. 2005-01-03 on, today's list with OHLCV.
  Entry at the close of d+1 (one session after the reaction: known in time, conservative; #328 measured from d's
  close). Exit at the close H = 60 sessions after entry, or earlier by the stop.

PORTFOLIO (one fixed design; every parameter here is fixed before the run)
  N = 10 slots. A new position takes 1/N of the current total equity. When more events than free slots enter on
  one day, the largest reactions go first; events with no free slot are skipped. 10 bps per side on stock trades.
  Idle money: in SPY (the primary design: the owner's money is always invested), or in cash (reported).
  Variants:  drift60       hold 60 sessions
             drift60_stop  hold 60 sessions, or exit at the first close at or under entry - 2.5 x ATR(14) at entry
                           (the game's BALANCED trailing multiple, used here as a fixed stop)
  Prices are split-adjusted closes; a held stock with no bar on a day keeps its value that day.

DRAWS AND HALVES (as R&D #62, on this event set)
  50 draws, seed 62: a random 80% of the symbols and a start 0..60 sessions into each half. Halves 2005-01-03 to
  2015-12-31 and 2016-01-01 on (the #328 split), each from fresh equity. Benchmark: SPY bought and held over the same
  days.

DECISION RULE (risk first; per variant, SPY-filler design)
  BEATS_SPY  CAGR higher than SPY's AND max drawdown no deeper than SPY's, in >= 80% of draws, in BOTH halves
             -> propose it as a candidate for PROD shadow (its own PR; the 8-K labels of #329 may filter it later).
  LOSES      CAGR higher in <= 20% of draws in both halves -> the drift is not tradeable this way; recorded.
  INCONCLUSIVE otherwise -> nothing changes.
  Two variants are judged: a lone pass is re-checked before any proposal.
  Reported, not judged: the cash-idle design; median CAGR, drawdown and Sharpe; events taken vs skipped; the share
  of draws where CAGR alone is higher.

NOT MEASURED / BIASES
  Today's symbol list (survivorship: names that later failed are missing, which flatters a stock portfolio);
  close-to-close fills; no taxes; the SPY filler trades at no cost; the earnings dates are SEC acceptance dates
  (#325), and a release accepted late is dated a session late (#328's caveat).

Usage (reading the real caches from a worktree):
    AETHER_DATA_DIR=<main>/Data AETHER_CACHE_DIR=<main>/Data python scripts/backtesting/earnings_drift_portfolio_study.py
"""
import argparse
import datetime
import json
import math
import os
import random
import sys

BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, BASE_DIR)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import numpy as np

import backtest_ratings as _br
import earnings_drift_study as eds
import portfolio_backtest as pb
from aether import earnings_history, paths

H = 60
N_SLOTS = 10
COST = 0.001
STOP_ATR = 2.5
START = eds.START
SPLIT = eds.SPLIT
N_DRAWS = 50
SEED = 62
FRAC = 0.80
MAX_OFFSET = 60
PASS = 0.80
FAIL = 0.20
VARIANTS = ("drift60", "drift60_stop")


def make_event(sym: str, days: list, closes: list, atr: list, i: int, reaction: float) -> dict | None:
    """One tradeable event: entry at the close of i+1, exit at the close of i+1+H (or the data's end)."""
    e = i + 1
    if e >= len(days) - 1:
        return None
    x = min(e + H, len(days) - 1)
    return {"sym": sym, "entry": days[e], "exit": days[x], "reaction": reaction,
            "stop": closes[e] - STOP_ATR * atr[e] if atr[e] else None,
            "px": {days[k]: closes[k] for k in range(e, x + 1)}}


def simulate(events: list, calendar: list, spy: dict, use_stop: bool, spy_filler: bool = True) -> list:
    """Daily equity curve [(day, equity)] starting at 1.0 on calendar[0]."""
    by_entry = {}
    for ev in events:
        by_entry.setdefault(ev["entry"], []).append(ev)
    filler, held, curve, prev = 1.0, [], [], None
    for d in calendar:
        if prev is not None and spy_filler and d in spy and prev in spy:
            filler *= spy[d] / spy[prev]
        keep = []
        for p in held:
            px = p["ev"]["px"].get(d)
            if px is not None:
                p["value"] *= px / p["last"]
                p["last"] = px
            out = d >= p["ev"]["exit"] or (use_stop and p["ev"]["stop"] is not None and px is not None
                                            and px <= p["ev"]["stop"])
            if out:
                filler += p["value"] * (1 - COST)
            else:
                keep.append(p)
        held = keep
        free = N_SLOTS - len(held)
        for ev in sorted(by_entry.get(d, []), key=lambda x: -x["reaction"])[:max(0, free)]:
            total = filler + sum(p["value"] for p in held)
            size = total / N_SLOTS
            if size > filler + 1e-12:
                break
            filler -= size
            held.append({"ev": ev, "value": size * (1 - COST), "last": ev["px"][d]})
        curve.append((d, filler + sum(p["value"] for p in held)))
        prev = d
    return curve


def stats(curve: list) -> dict:
    eq = np.array([e for _d, e in curve])
    if len(eq) < 2:
        return {}
    years = max((datetime.date.fromisoformat(curve[-1][0]) - datetime.date.fromisoformat(curve[0][0])).days / 365.25, 1e-9)
    rets = eq[1:] / eq[:-1] - 1
    sd = float(np.std(rets, ddof=1))
    return {"cagr_pct": round(((eq[-1] / eq[0]) ** (1 / years) - 1) * 100, 3),
            "max_drawdown_pct": round(float(np.min(eq / np.maximum.accumulate(eq) - 1)) * 100, 3),
            "sharpe": round(float(np.mean(rets)) / sd * math.sqrt(252), 3) if sd > 0 else None}


def spy_curve(calendar: list, spy: dict) -> list:
    base = spy[calendar[0]]
    return [(d, spy[d] / base) for d in calendar]


def decide(rates: dict) -> str:
    """rates: {half: {"both": share of draws with higher CAGR and no deeper drawdown, "cagr": share with higher CAGR}}."""
    if all(r["both"] >= PASS for r in rates.values()):
        return "BEATS_SPY"
    if all(r["cagr"] <= FAIL for r in rates.values()):
        return "LOSES"
    return "INCONCLUSIVE"


def draws(symbols: list, halves: dict, n: int = N_DRAWS) -> list:
    rng = random.Random(SEED)
    k = round(len(symbols) * FRAC)
    return [{"symbols": frozenset(rng.sample(symbols, k)),
             "start": {h: cal[rng.randint(0, min(MAX_OFFSET, len(cal) - 2))] for h, cal in halves.items()}}
            for _ in range(n)]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.strip().split("\n")[0])
    ap.add_argument("--max-symbols", type=int, default=None, help="smoke test on a slice (don't read results)")
    ap.add_argument("--draws", type=int, default=N_DRAWS)
    a = ap.parse_args(argv)
    hist = earnings_history.load()
    if not earnings_history.status(hist).get("complete"):
        raise SystemExit("earnings history is not complete")
    spy_b = pb.bars_from_series(_br.load_ohlcv("SPY"))
    spy_days = sorted(spy_b["idx"], key=spy_b["idx"].get)
    spy = dict(zip(spy_days, spy_b["c"], strict=True))
    syms = sorted(hist["symbols"])[:a.max_symbols] if a.max_symbols else sorted(hist["symbols"])
    events = []
    for s in syms:
        ts = _br.load_ohlcv(s)
        b = pb.bars_from_series(ts) if ts else None
        if not b:
            continue
        days = sorted(b["idx"], key=b["idx"].get)
        vols = [float(ts[d].get("5. volume") or 0) for d in days]
        sessions = {e["first_session"] for e in hist["symbols"][s]["events"] if e.get("first_session")}
        for i, g, reaction, _vr in eds.events_for(days, b["c"], vols, spy, sessions):
            if g == "UP" and (ev := make_event(s, days, b["c"], b["atr"], i, reaction)):
                events.append(ev)
    halves = {"2005-2015": [d for d in spy_days if START <= d < SPLIT], "2016-on": [d for d in spy_days if d >= SPLIT]}
    with_events = sorted({e["sym"] for e in events})
    per_draw = []
    for n, dr in enumerate(draws(with_events, halves, a.draws), 1):
        row = {}
        for h, cal in halves.items():
            c = [d for d in cal if d >= dr["start"][h]]
            evs = [e for e in events if e["sym"] in dr["symbols"] and c[0] <= e["entry"] <= c[-1]]
            row[h] = {"spy": stats(spy_curve(c, spy))}
            for v in VARIANTS:
                row[h][v] = stats(simulate(evs, c, spy, use_stop=v.endswith("stop")))
                row[h][v + "_cash"] = stats(simulate(evs, c, spy, use_stop=v.endswith("stop"), spy_filler=False))
        per_draw.append(row)
        if n % 10 == 0:
            sys.stdout.write(f"  {n}/{a.draws} draws\n")
    out = {}
    for v in VARIANTS:
        rates = {}
        for h in halves:
            pairs = [(r[h][v], r[h]["spy"]) for r in per_draw if r[h][v] and r[h]["spy"]]
            rates[h] = {"cagr": round(sum(x["cagr_pct"] > s["cagr_pct"] for x, s in pairs) / len(pairs), 3),
                        "both": round(sum(x["cagr_pct"] > s["cagr_pct"] and x["max_drawdown_pct"] >= s["max_drawdown_pct"]
                                          for x, s in pairs) / len(pairs), 3)}
        out[v] = {"verdict": decide(rates), "rates": rates}
    med = {h: {k: {m: round(float(np.median([r[h][k][m] for r in per_draw if r[h][k].get(m) is not None])), 3)
                   for m in ("cagr_pct", "max_drawdown_pct", "sharpe")}
               for k in ("spy", *VARIANTS, *(v + "_cash" for v in VARIANTS))} for h in halves}
    rep = {"run_at": datetime.datetime.now().isoformat(timespec="seconds"), "smoke_test": bool(a.max_symbols),
           "symbols_with_events": len(with_events), "events": len(events),
           "events_by_half": {h: sum(cal[0] <= e["entry"] <= cal[-1] for e in events) for h, cal in halves.items()},
           "draws": a.draws, "verdicts": out, "medians": med}
    sys.stdout.write(json.dumps(rep, indent=1) + "\n")
    if not a.max_symbols:
        path = os.path.join(paths.data_dir(), f"earnings_drift_portfolio_study_{datetime.date.today().isoformat()}.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(rep, f, indent=1)
        sys.stdout.write(f"wrote {path}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
