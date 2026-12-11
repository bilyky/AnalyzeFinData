"""
Core plus satellite, random-entry control: does the #107 satellite's edge come from the earnings timing, or from
holding today's list of stocks? (R&D #107 study 2; asked by the #349 review, 2026-12-11.) Pre-registered
2026-12-11, before the first run. The bar for any next step (PROD shadow log, #350) is set here.

WHY
  #107 study 1 (core_satellite_study.py) found SPY + a drift60_stop satellite BEATS_SPY at 10/20/40%. #136's
  post-result control had already shown random entry dates on the same symbols doing as well as the earnings
  events (2016-on CAGR 24.0% vs 18.2%). If that holds for the satellite too, the pass is about the symbol list
  (survivorship, equal weight), not the signal, and a shadow log of the signal scores the wrong thing.

CONTROL (one per draw, paired)
  Same symbols and the same number of events per symbol as the real UP events. Each control event's report session
  is drawn at random (seed 107000 + draw number) from that symbol's sessions that could hold an event (index
  >= VOL_WIN, a day SPY traded, on or after 2005-01-03, at least 2 sessions before the data's end, and an entry
  session inside the same half and draw start as the real events); its
  "reaction" (the slot priority) is a random number. Entry, exit, stop, slots, costs and the SPY filler are #136's
  (earnings_drift_portfolio_study.make_event / simulate), the core and monthly rebalance are study 1's
  (core_satellite_study.combine). Real and control use the same draw (symbols, start) and the same weight.

DECISION RULE (judged on the study-1 proposal: drift60_stop at w = 0.40)
  TIMING_EDGE    real CAGR > control CAGR in >= 80% of draws, in BOTH halves
                 -> the signal adds return beyond the list; the shadow log (#350) may go ahead.
  LIST_EFFECT    real CAGR > control CAGR in <= 50% of draws, in BOTH halves
                 -> the satellite's edge is the list, not the timing; #350 is not deployed as validation; #107's
                    study-1 pass is recorded as explained by the control.
  INCONCLUSIVE   otherwise -> #350 stays undeployed; nothing changes.
  Reported, not judged: the same comparison at w = 0.10 / 0.20 and for drift60 (no stop); the control satellites'
  own result under study 1's rule (do random-date satellites also "beat SPY"?); median CAGR, drawdown and Sharpe;
  the share of draws where the real drawdown is no deeper than the control's.

NOT MEASURED / BIASES
  The control shares the survivorship of today's list; that is the point (it isolates the timing). One control set
  per draw: the 50 draws carry the randomness. Close-to-close fills, no taxes, as #136.

Usage (reading the real caches from a worktree):
    AETHER_DATA_DIR=<main>/Data AETHER_CACHE_DIR=<main>/Data python scripts/backtesting/core_satellite_control_study.py
"""
import argparse
import datetime
import json
import os
import random
import sys

BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, BASE_DIR)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import numpy as np

import backtest_ratings as _br
import core_satellite_study as cs
import earnings_drift_portfolio_study as edp
import earnings_drift_study as eds
import portfolio_backtest as pb
from aether import earnings_history, paths

JUDGED = ("drift60_stop", 0.40)
SEED_BASE = 107000
PASS = 0.80
LIST = 0.50


def eligible(days: list, spy: dict) -> list:
    """Indices that could be a report session: enough volume history, a SPY day, in range, 2+ sessions to the end."""
    return [k for k in range(eds.VOL_WIN, len(days) - 2) if days[k] >= eds.START and days[k] in spy]


def control_events(per_symbol: dict, counts: dict, rng: random.Random, lo: str, hi: str) -> list:
    """One random-date event set: per symbol, counts[sym] report sessions drawn from its eligible indices whose entry
    (the next session) falls in [lo, hi], so the control has the real set's trade count inside the same half."""
    out = []
    for sym in sorted(counts):
        days, closes, atr, ok = per_symbol[sym]
        pool = [k for k in ok if lo <= days[k + 1] <= hi]
        if not pool:
            continue
        for _ in range(counts[sym]):
            if ev := edp.make_event(sym, days, closes, atr, rng.choice(pool), rng.random()):
                out.append(ev)
    return out


def decide(shares: dict) -> str:
    """shares = {half: share of draws with real CAGR > control CAGR}."""
    if all(s >= PASS for s in shares.values()):
        return "TIMING_EDGE"
    if all(s <= LIST for s in shares.values()):
        return "LIST_EFFECT"
    return "INCONCLUSIVE"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.strip().split("\n")[0])
    ap.add_argument("--max-symbols", type=int, default=None, help="smoke test on a slice (don't read results)")
    ap.add_argument("--draws", type=int, default=edp.N_DRAWS)
    a = ap.parse_args(argv)
    hist = earnings_history.load()
    if not earnings_history.status(hist).get("complete"):
        raise SystemExit("earnings history is not complete")
    spy_b = pb.bars_from_series(_br.load_ohlcv("SPY"))
    spy_days = sorted(spy_b["idx"], key=spy_b["idx"].get)
    spy = dict(zip(spy_days, spy_b["c"], strict=True))
    syms = sorted(hist["symbols"])[:a.max_symbols] if a.max_symbols else sorted(hist["symbols"])
    events, per_symbol = [], {}
    for s in syms:
        ts = _br.load_ohlcv(s)
        b = pb.bars_from_series(ts) if ts else None
        if not b:
            continue
        days = sorted(b["idx"], key=b["idx"].get)
        vols = [float(ts[d].get("5. volume") or 0) for d in days]
        sessions = {e["first_session"] for e in hist["symbols"][s]["events"] if e.get("first_session")}
        for i, g, reaction, _vr in eds.events_for(days, b["c"], vols, spy, sessions):
            if g == "UP" and (ev := edp.make_event(s, days, b["c"], b["atr"], i, reaction)):
                events.append(ev)
        per_symbol[s] = (days, b["c"], b["atr"], eligible(days, spy))
    halves = {"2005-2015": [d for d in spy_days if edp.START <= d < edp.SPLIT],
              "2016-on": [d for d in spy_days if d >= edp.SPLIT]}
    with_events = sorted({e["sym"] for e in events})
    keys = [(v, w) for v in edp.VARIANTS for w in cs.WEIGHTS]
    rows = []
    for n, dr in enumerate(edp.draws(with_events, halves, a.draws), 1):
        rng = random.Random(SEED_BASE + n)
        row = {}
        for h, cal in halves.items():
            c = [d for d in cal if d >= dr["start"][h]]
            real = [e for e in events if e["sym"] in dr["symbols"] and c[0] <= e["entry"] <= c[-1]]
            counts = {}
            for e in real:
                counts[e["sym"]] = counts.get(e["sym"], 0) + 1
            ctrl = control_events(per_symbol, counts, rng, c[0], c[-1])
            row[h] = {"spy": edp.stats(edp.spy_curve(c, spy)), "n_real": len(real), "n_ctrl": len(ctrl)}
            for v in edp.VARIANTS:
                stop = v.endswith("stop")
                sat_r, sat_c = edp.simulate(real, c, spy, use_stop=stop), edp.simulate(ctrl, c, spy, use_stop=stop)
                for w in cs.WEIGHTS:
                    row[h][f"{v}@{w:.2f}"] = {"real": edp.stats(cs.combine(sat_r, spy, w)),
                                             "ctrl": edp.stats(cs.combine(sat_c, spy, w))}
        rows.append(row)
        if n % 10 == 0:
            sys.stdout.write(f"  {n}/{a.draws} draws\n")
    res = {}
    for v, w in keys:
        k = f"{v}@{w:.2f}"
        shares, dd_shares, ctrl_vs_spy, med = {}, {}, {}, {}
        for h in halves:
            pr = [(r[h][k]["real"], r[h][k]["ctrl"], r[h]["spy"]) for r in rows]
            shares[h] = round(sum(x["cagr_pct"] > y["cagr_pct"] for x, y, _ in pr) / len(pr), 3)
            dd_shares[h] = round(sum(x["max_drawdown_pct"] >= y["max_drawdown_pct"] for x, y, _ in pr) / len(pr), 3)
            ctrl_vs_spy[h] = {"cagr": round(sum(y["cagr_pct"] > s["cagr_pct"] for _, y, s in pr) / len(pr), 3),
                              "both": round(sum(y["cagr_pct"] > s["cagr_pct"] and y["max_drawdown_pct"] >= s["max_drawdown_pct"]
                                                for _, y, s in pr) / len(pr), 3)}
            med[h] = {side: {m: round(float(np.median([r[h][k][side][m] for r in rows])), 3)
                             for m in ("cagr_pct", "max_drawdown_pct", "sharpe")} for side in ("real", "ctrl")}
        res[k] = {"real_beats_control_cagr": shares, "real_dd_no_deeper_than_control": dd_shares,
                  "control_vs_spy": ctrl_vs_spy, "control_vs_spy_verdict": edp.decide(ctrl_vs_spy),
                  "verdict_if_judged": decide(shares), "medians": med}
    judged = f"{JUDGED[0]}@{JUDGED[1]:.2f}"
    rep = {"run_at": datetime.datetime.now().isoformat(timespec="seconds"), "smoke_test": bool(a.max_symbols),
           "symbols_with_events": len(with_events), "events": len(events), "draws": a.draws,
           "data_through": spy_days[-1], "judged": judged, "verdict": res[judged]["verdict_if_judged"],
           "spy_medians": {h: {m: round(float(np.median([r[h]["spy"][m] for r in rows])), 3)
                               for m in ("cagr_pct", "max_drawdown_pct", "sharpe")} for h in halves},
           "events_per_half": {h: {"real": int(np.median([r[h]["n_real"] for r in rows])),
                                   "ctrl": int(np.median([r[h]["n_ctrl"] for r in rows]))} for h in halves},
           "results": res}
    sys.stdout.write(json.dumps(rep, indent=1) + "\n")
    if not a.max_symbols:
        path = os.path.join(paths.data_dir(), f"core_satellite_control_study_{datetime.date.today().isoformat()}.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(rep, f, indent=1)
        sys.stdout.write(f"wrote {path}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
