"""
Ride the recovery: enter when QQQ snaps back from a sharp drop, exit near the top (R&D #131, owner 2026-11-29).
Pre-registered 2026-11-29.

The owner's goal for the new money, in their words: "I brought extra money for a short term to ride recovery",
"sold when a top is detected" (11-20). The plan built so far has no exit that follows the price up (only a stop
under the average cost) and no top detector. This study tests the whole ride: an entry signal, three exits, and the
instrument (1x index funds vs 3x TQQQ), so the winning exit can become the plan's exit for the ride lots.

SIGNAL (at day t's close, from bars up to t only)
  QQQ, split-adjusted, through the live detector aether.patterns.rubber_band_reversal_score: score > 0 (a confirmed
  no-gap rubber-band recovery; the gap cohort scores 0 and is not a signal, as in the live code), AND QQQ's close at
  t above its high at t-1 ("QQQ rising").

TRADE
  Entry at day t's close (a market-on-close order; the synthetic 3x series has closes only). One trade at a time per
  instrument and exit: signals during an open trade are skipped. Exits are checked at each close after entry:
    E1 fixed     exit at the close of t+5, or at the first close 10% or more under the entry.
    E2 top       exit at the first close where QQQ closes below its 10-session average, or 10% under the entry, or
                 after 60 sessions.
    E3 trailing  exit at the first close 8% or more under the highest close since entry, or after 60 sessions.
  Instruments: QQQ, SPY, RSP (from 2003-05), TQQQ (actual from 2010-02-11; before that a synthetic 3x QQQ: 3 x the
  daily return minus 0.95%/252 a day for fees, no financing cost).

BASELINE AND TEST (per instrument and exit)
  Baseline: the same exit applied to an entry on every day the instrument trades (no signal); its mean trade return
  per half. Test: each signal trade's return minus its half's baseline mean; mean and one-sample t over trades, in
  1999-2012 and 2013-on separately.
  EDGE           mean > 0 with t >= 2 in both halves.
  NO_EDGE        otherwise.
  12 tests (4 instruments x 3 exits): about 1 passes by chance at |t| >= 2 in one half, much less in both, so a lone
  EDGE is checked again before use.

WHAT EACH RESULT DOES
  An exit with EDGE on SPY or RSP -> proposed as the plan's exit for the ride lots (its own PR, shadow first).
  TQQQ with EDGE -> a paper-game trial in the owner's adventure sleeve (funded from realized profit); it stays on
  instruments.is_excluded for the main game and the plan. No EDGE anywhere -> keep the current stops, and the
  top detector stays open.

REPORTED, NOT JUDGED
  Per instrument and exit: trades, mean, median, win rate, best, worst, average hold, the compounded trade sequence
  and its maximum drawdown, time invested; signals with the gap cohort included; the 2025, spring-2026 and
  November-2026 signals by date.

NOT MEASURED / BIASES
  Close-to-close fills (no slippage, no costs beyond the 3x fee); the synthetic 3x has no financing cost or tracking
  error; QQQ's own history (one index, survivorship in time: the Nasdaq-100 recovered after 2002); no taxes.

Usage (reading the real caches from a worktree):
    AETHER_CACHE_DIR=<main>/Data python scripts/backtesting/ride_recovery_study.py
"""
import argparse
import datetime
import json
import math
import os
import statistics as st
import sys

BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, BASE_DIR)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import backtest_ratings as _br
import portfolio_backtest as pb
from aether import patterns, paths

SPLIT = "2013-01-01"
FIXED_H = 5
MAX_H = 60
STOP = -0.10
TRAIL = 0.08
SMA_N = 10
FEE_3X = 0.0095 / 252
T_BAR = 2.0
EXITS = ("E1_fixed", "E2_top", "E3_trailing")


def adjusted_ts(bars: dict, raw: dict) -> dict:
    """An Alpha-Vantage-style series from split-adjusted bars (for the live detector)."""
    out = {}
    for d, i in bars["idx"].items():
        out[d] = {"1. open": bars["o"][i], "2. high": bars["h"][i], "3. low": bars["l"][i], "4. close": bars["c"][i],
                  "5. volume": float((raw.get(d) or {}).get("5. volume") or 0)}
    return out


def signals(qqq_ts: dict, days: list, closes: list, highs: list, score=None, include_gap=False) -> list:
    """Indexes t where the detector fires on QQQ and QQQ closes above the previous high."""
    score = score or patterns.rubber_band_reversal_score
    out = []
    for t in range(1, len(days)):
        if closes[t] <= highs[t - 1]:
            continue
        s, names = score(qqq_ts, days[t])
        if s > 0 or (include_gap and names):
            out.append(t)
    return out


def synthetic_3x(qqq_closes: list) -> list:
    """3x daily QQQ minus fees, as a price series starting at 100."""
    out = [100.0]
    for a, b in zip(qqq_closes, qqq_closes[1:]):
        out.append(out[-1] * (1 + 3 * (b / a - 1) - FEE_3X))
    return out


def run_exit(exit_name: str, px: list, qqq: list, t: int) -> tuple | None:
    """(return, exit index) of one trade entered at the close of t, or None if the data ends first."""
    entry = px[t]
    peak = entry
    last = len(px) - 1
    for k in range(t + 1, last + 1):
        p = px[k]
        peak = max(peak, p)
        held = k - t
        if exit_name == "E1_fixed":
            if p / entry - 1 <= STOP or held >= FIXED_H:
                return p / entry - 1, k
        elif exit_name == "E2_top":
            sma = sum(qqq[k - SMA_N + 1:k + 1]) / SMA_N if k >= SMA_N - 1 else None
            if p / entry - 1 <= STOP or (sma is not None and qqq[k] < sma) or held >= MAX_H:
                return p / entry - 1, k
        elif exit_name == "E3_trailing":
            if p <= peak * (1 - TRAIL) or held >= MAX_H:
                return p / entry - 1, k
    return None


def trades(exit_name: str, px: list, qqq: list, entries: list) -> list:
    """Non-overlapping trades: [(entry index, return, exit index)]."""
    out, free_from = [], 0
    for t in entries:
        if t < free_from:
            continue
        r = run_exit(exit_name, px, qqq, t)
        if r is None:
            continue
        out.append((t, r[0], r[1]))
        free_from = r[1] + 1
    return out


def t_stat(xs):
    if len(xs) < 3:
        return None
    sd = st.stdev(xs)
    return (sum(xs) / len(xs)) / (sd / math.sqrt(len(xs))) if sd > 0 else None


def half_test(tr: list, days: list, base: dict) -> dict:
    out = {}
    for half, lo, hi in (("1999-2012", "0000", SPLIT), ("2013-on", SPLIT, "9999")):
        xs = [r - base[half] for t, r, _k in tr if lo <= days[t] < hi]
        out[half] = {"trades": len(xs), "excess_mean_pct": round(100 * sum(xs) / len(xs), 3) if xs else None,
                     "t": (round(t, 2) if (t := t_stat(xs)) is not None else None)}
    return out


def edge(test: dict) -> bool:
    return all(h["t"] is not None and h["excess_mean_pct"] > 0 and h["t"] >= T_BAR for h in test.values())


def baseline(exit_name: str, px: list, qqq: list, days: list, first: int) -> dict:
    """Mean trade return of the exit entered on every day, per half."""
    acc = {"1999-2012": [], "2013-on": []}
    for t in range(max(first, SMA_N), len(px) - 1):
        r = run_exit(exit_name, px, qqq, t)
        if r is not None:
            acc["1999-2012" if days[t] < SPLIT else "2013-on"].append(r[0])
    return {h: (sum(v) / len(v) if v else 0.0) for h, v in acc.items()}


def describe(tr: list, days: list) -> dict:
    if not tr:
        return {"trades": 0}
    rs = [r for _t, r, _k in tr]
    eq, peak, mdd = 1.0, 1.0, 0.0
    for r in rs:
        eq *= 1 + r
        peak = max(peak, eq)
        mdd = min(mdd, eq / peak - 1)
    return {"trades": len(rs), "mean_pct": round(100 * sum(rs) / len(rs), 3), "median_pct": round(100 * st.median(rs), 3),
            "win_rate": round(sum(r > 0 for r in rs) / len(rs), 3), "best_pct": round(100 * max(rs), 2),
            "worst_pct": round(100 * min(rs), 2), "avg_hold": round(sum(k - t for t, _r, k in tr) / len(tr), 1),
            "compounded_x": round(eq, 3), "max_drawdown_pct": round(100 * mdd, 2),
            "recent": [(days[t], round(100 * r, 2)) for t, r, _k in tr if days[t] >= "2025-01-01"]}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.strip().split("\n")[0])
    ap.add_argument("--smoke", action="store_true", help="last 1,500 sessions only, no file (checks it runs)")
    a = ap.parse_args(argv)
    raw_q = _br.load_ohlcv("QQQ")
    qb = pb.bars_from_series(raw_q)
    days = sorted(qb["idx"], key=qb["idx"].get)
    if a.smoke:
        days = days[-1500:]
    qi = [qb["idx"][d] for d in days]
    qc, qh = [qb["c"][i] for i in qi], [qb["h"][i] for i in qi]
    qts = adjusted_ts(qb, raw_q)
    sig = signals(qts, days, qc, qh)
    sig_gap = signals(qts, days, qc, qh, include_gap=True)
    series = {"QQQ": qc}
    for s in ("SPY", "RSP"):
        b = pb.bars_from_series(_br.load_ohlcv(s))
        series[s] = [b["c"][b["idx"][d]] if d in b["idx"] else None for d in days]
    tb = pb.bars_from_series(_br.load_ohlcv("TQQQ"))
    syn = synthetic_3x(qc)
    first_real = next((k for k, d in enumerate(days) if d in tb["idx"]), None)
    tq = list(syn)
    if first_real is not None:                       # actual TQQQ from its first day, chained onto the synthetic level
        scale = syn[first_real] / tb["c"][tb["idx"][days[first_real]]]
        for k in range(first_real, len(days)):
            if days[k] in tb["idx"]:
                tq[k] = tb["c"][tb["idx"][days[k]]] * scale
    series["TQQQ"] = tq
    res = {}
    for inst, px_full in series.items():
        first = next(k for k, p in enumerate(px_full) if p is not None)
        px = [p if p is not None else px_full[first] for p in px_full]
        entries = [t for t in sig if t >= first]
        res[inst] = {}
        for ex in EXITS:
            tr = trades(ex, px, qc, entries)
            base = baseline(ex, px, qc, days, first)
            test = half_test(tr, days, base)
            res[inst][ex] = {"edge": edge(test), "test": test, "baseline_mean_pct": {h: round(100 * v, 3) for h, v in base.items()},
                             "describe": describe(tr, days)}
    rep = {"run_at": datetime.datetime.now().isoformat(timespec="seconds"), "range": [days[0], days[-1]],
           "smoke": a.smoke, "signals": len(sig), "signals_with_gap_cohort": len(sig_gap),
           "signal_dates_recent": [days[t] for t in sig if days[t] >= "2025-01-01"],
           "verdicts": {f"{i}/{e}": ("EDGE" if res[i][e]["edge"] else "NO_EDGE") for i in res for e in EXITS},
           "results": res}
    sys.stdout.write(json.dumps({k: v for k, v in rep.items() if k != "results"}, indent=1) + "\n")
    for i in res:
        for e in EXITS:
            d, tst = res[i][e]["describe"], res[i][e]["test"]
            sys.stdout.write(f"{i:5} {e:12} trades {d.get('trades')} mean {d.get('mean_pct')}% worst {d.get('worst_pct')}% "
                             f"mdd {d.get('max_drawdown_pct')}% | excess t {tst['1999-2012']['t']} / {tst['2013-on']['t']}\n")
    if not a.smoke:
        out = os.path.join(paths.data_dir(), f"ride_recovery_study_{datetime.date.today().isoformat()}.json")
        with open(out, "w", encoding="utf-8") as f:
            json.dump(rep, f, indent=1, default=str)
        sys.stdout.write(f"wrote {out}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
