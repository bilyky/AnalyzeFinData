"""
Core plus satellite: does an SPY core with a small earnings-drift satellite beat 100% SPY, without a deeper
drawdown? (R&D #107, winner-hunt plan line G-A, owner 2026-12-10: "continue with development to find winner in
this market".) Pre-registered 2026-12-10, before the first run.

WHY THIS SATELLITE
  R&D #136 ran the #328 earnings-drift events as a 10-slot portfolio: CAGR above SPY in 100% of draws in both
  halves for both variants, but a deeper drawdown than SPY in most draws -> INCONCLUSIVE on the risk rule. #107 asks
  whether a 10-40% satellite of the best-evidenced piece raises the whole portfolio's return without its risk. The
  drift portfolio is the strongest return piece we have, so it is the satellite tested here. The other #107 cards
  (#64 tilt, #92 timer, #89 regime) are not in this study.

SATELLITE (unchanged from #136, its own functions)
  earnings_drift_portfolio_study.make_event / simulate on the same UP events: drift60 (hold 60 sessions) and
  drift60_stop (or a 2.5 x ATR stop). 10 slots, 10 bps a side, idle satellite money in SPY.

PORTFOLIO
  weight w of the total in the satellite, 1 - w in SPY. Rebalanced back to w at the first session of each calendar
  month; the moved amount pays 10 bps. Between rebalances each part follows its own daily return.
  w in (0.10, 0.20, 0.40). Six candidates: 2 variants x 3 weights.

DRAWS AND HALVES (as #136 / #62)
  50 draws, seed 62: 80% of the symbols and a start 0..60 sessions into each half; halves 2005-01-03..2015-12-31
  and 2016-01-01 on, each from fresh equity. Benchmark: SPY bought and held over the same days.

DECISION RULE (risk first; per candidate)
  BEATS_SPY     CAGR higher than SPY's AND max drawdown no deeper than SPY's, in >= 80% of draws, in BOTH halves.
  LOSES         CAGR higher in <= 20% of draws in both halves.
  INCONCLUSIVE  otherwise.
  The proposal (its own PR, PROD shadow first) is the largest w of a variant whose BEATS_SPY holds at that w AND at
  every smaller w of the same variant. A pass that skips a smaller weight is not proposed (a lone pass among six
  correlated looks is luck until shown otherwise). No pass -> nothing changes; recorded.
  Reported, not judged: median CAGR, drawdown and Sharpe per candidate; the share of draws with higher CAGR alone;
  the candidate's mean daily return minus SPY's, annualized, on days SPY closed above vs below its 200-day mean
  (the roadmap's regime rule), pooled over draws.

NOT MEASURED / BIASES
  Today's symbol list (survivorship flatters the stock satellite, so a pass is an upper bound); close-to-close
  fills; no taxes; the SPY core and filler trade free; earnings dates are SEC acceptance dates (#325). The six
  candidates share data and are highly correlated; they are not independent tests.

Usage (reading the real caches from a worktree):
    AETHER_DATA_DIR=<main>/Data AETHER_CACHE_DIR=<main>/Data python scripts/backtesting/core_satellite_study.py
"""
import argparse
import datetime
import json
import os
import sys

BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, BASE_DIR)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import numpy as np

import backtest_ratings as _br
import earnings_drift_portfolio_study as edp
import earnings_drift_study as eds
import portfolio_backtest as pb
from aether import earnings_history, paths

WEIGHTS = (0.10, 0.20, 0.40)
VARIANTS = edp.VARIANTS
COST = edp.COST
PASS = edp.PASS
FAIL = edp.FAIL
MA_DAYS = 200


def combine(sat: list, spy: dict, w: float) -> list:
    """Core + satellite equity curve [(day, equity)], 1.0 at the start, rebalanced to w at each new month."""
    days = [d for d, _e in sat]
    core, part = 1.0 - w, w
    curve = [(days[0], 1.0)]
    for k in range(1, len(days)):
        d, prev = days[k], days[k - 1]
        if d in spy and prev in spy:
            core *= spy[d] / spy[prev]
        part *= sat[k][1] / sat[k - 1][1]
        if d[:7] != prev[:7]:                       # first session of a new month: rebalance after today's move
            total = core + part
            moved = abs(part - w * total)
            total -= moved * COST
            core, part = (1 - w) * total, w * total
        curve.append((d, core + part))
    return curve


def regime_excess(curve: list, spy: dict, above: dict) -> dict:
    """Mean daily return of curve minus SPY's, split by SPY above/below its 200-day mean that day."""
    out = {"above": [], "below": []}
    for k in range(1, len(curve)):
        d, prev = curve[k][0], curve[k - 1][0]
        if d not in above or d not in spy or prev not in spy:
            continue
        r = curve[k][1] / curve[k - 1][1] - spy[d] / spy[prev]
        out["above" if above[d] else "below"].append(r)
    return out


def spy_above_ma(spy_days: list, spy: dict) -> dict:
    """{day: SPY close > its 200-day mean} from the 200th session on (the mean includes that day's close)."""
    closes = [spy[d] for d in spy_days]
    out = {}
    for i in range(MA_DAYS - 1, len(spy_days)):
        out[spy_days[i]] = closes[i] > sum(closes[i - MA_DAYS + 1:i + 1]) / MA_DAYS
    return out


def decide(rates: dict) -> str:
    """Same rule as #136: rates = {half: {"both": share, "cagr": share}}."""
    return edp.decide(rates)


def proposal(verdicts: dict) -> dict | None:
    """The largest weight per variant whose BEATS_SPY also holds at every smaller weight; best variant by weight."""
    best = None
    for v in VARIANTS:
        top = None
        for w in WEIGHTS:
            if verdicts[f"{v}@{w:.2f}"]["verdict"] != "BEATS_SPY":
                break
            top = w
        if top is not None and (best is None or top > best["weight"]):
            best = {"variant": v, "weight": top}
    return best


def rates_for(per_draw: list, key: str, halves) -> dict:
    rates = {}
    for h in halves:
        pairs = [(r[h][key], r[h]["spy"]) for r in per_draw if r[h].get(key) and r[h]["spy"]]
        rates[h] = {"cagr": round(sum(x["cagr_pct"] > s["cagr_pct"] for x, s in pairs) / len(pairs), 3),
                    "both": round(sum(x["cagr_pct"] > s["cagr_pct"] and x["max_drawdown_pct"] >= s["max_drawdown_pct"]
                                      for x, s in pairs) / len(pairs), 3)}
    return rates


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
    above = spy_above_ma(spy_days, spy)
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
            if g == "UP" and (ev := edp.make_event(s, days, b["c"], b["atr"], i, reaction)):
                events.append(ev)
    halves = {"2005-2015": [d for d in spy_days if edp.START <= d < edp.SPLIT],
              "2016-on": [d for d in spy_days if d >= edp.SPLIT]}
    keys = [f"{v}@{w:.2f}" for v in VARIANTS for w in WEIGHTS]
    with_events = sorted({e["sym"] for e in events})
    per_draw, reg = [], {k: {"above": [], "below": []} for k in keys}
    for n, dr in enumerate(edp.draws(with_events, halves, a.draws), 1):
        row = {}
        for h, cal in halves.items():
            c = [d for d in cal if d >= dr["start"][h]]
            evs = [e for e in events if e["sym"] in dr["symbols"] and c[0] <= e["entry"] <= c[-1]]
            row[h] = {"spy": edp.stats(edp.spy_curve(c, spy))}
            for v in VARIANTS:
                sat = edp.simulate(evs, c, spy, use_stop=v.endswith("stop"))
                row[h][v] = edp.stats(sat)
                for w in WEIGHTS:
                    k = f"{v}@{w:.2f}"
                    curve = combine(sat, spy, w)
                    row[h][k] = edp.stats(curve)
                    for side, xs in regime_excess(curve, spy, above).items():
                        reg[k][side].extend(xs)
        per_draw.append(row)
        if n % 10 == 0:
            sys.stdout.write(f"  {n}/{a.draws} draws\n")
    verdicts = {}
    for k in keys:
        rates = rates_for(per_draw, k, halves)
        verdicts[k] = {"verdict": decide(rates), "rates": rates}
    med = {h: {k: {m: round(float(np.median([r[h][k][m] for r in per_draw if r[h][k].get(m) is not None])), 3)
                   for m in ("cagr_pct", "max_drawdown_pct", "sharpe")}
               for k in ("spy", *VARIANTS, *keys)} for h in halves}
    regime = {k: {side: {"n_days": len(xs), "excess_ann_pct": round(float(np.mean(xs)) * 252 * 100, 3) if xs else None}
                  for side, xs in reg[k].items()} for k in keys}
    rep = {"run_at": datetime.datetime.now().isoformat(timespec="seconds"), "smoke_test": bool(a.max_symbols),
           "symbols_with_events": len(with_events), "events": len(events), "draws": a.draws,
           "data_through": spy_days[-1], "verdicts": verdicts, "proposal": proposal(verdicts),
           "medians": med, "regime_excess_vs_spy": regime}
    sys.stdout.write(json.dumps(rep, indent=1) + "\n")
    if not a.max_symbols:
        path = os.path.join(paths.data_dir(), f"core_satellite_study_{datetime.date.today().isoformat()}.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(rep, f, indent=1)
        sys.stdout.write(f"wrote {path}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
