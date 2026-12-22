"""
Beat-SPY record per stock, net of momentum (R&D #144, owner 2026-12-15: "yes"). Pre-registered 2026-12-15,
pushed before the first run. First numbered #143; renumbered 2026-12-21 because PR #356 took #143 first.
The placebo seed stays 143: it is part of the registered rule.

WHY
  R&D #141 found nothing when a signal "worked" meant beating the stock's own trailing normal. Its
  post-result audits found a lead when "worked" means beating SPY (TradeSmith's sense): HOT minus rated
  +0.19 points per 20 sessions winsorized (t 2.26, both halves positive), hit rate +1.5 points (t 4.23).
  The obvious confound: a stock whose recent signals beat SPY is mostly a stock that beat SPY lately, i.e.
  momentum. This asks: among events with the SAME recent momentum, does the signal's own record still
  predict the next 20 sessions?

EVENTS (as R&D #141: recent_record_study.event_rows, H = 20, entries from 2005)
  Signals gap_up, gap_down, rsi_bull, rsi_bear, red3, high52. Duplicate tickers left out (the #141 audit:
  identical bars under two names): CASK, PPLI, EVTV.

RECORD (known at t)
  raw x_i = stock minus SPY over (t_i, t_i + 20] for the same stock's same-signal events with
  t_i >= t - 252 and t_i + 20 <= t. RATED: 3+ of them. HOT: rated and 60%+ of them > 0 (classify()).

MOMENTUM (known at t)
  mom(t) = stock minus SPY over (t - 252, t] (excess_series with h = 252, read at t - 252). Within each
  month, rated events are split into quintiles of mom (ranks; ties by order). Events without a full
  252-session history are dropped.

OUTCOME
  raw x_H(t), winsorized at the 1st / 99th percentile of all events (fixed in advance: the #141 audit found
  a heavy right tail, max +510%).

PRIMARY (fixed before the first run)
  Per month m: for each momentum quintile q with >= 1 HOT and >= 1 other rated event,
  diff_q = mean HOT outcome - mean rated outcome in q; d_m = the HOT-count-weighted mean of diff_q, for months
  with >= 5 HOT events. Statistic: mean d_m, Newey-West t, lag 1.
  Placebo: shuffle the HOT labels among rated events of the same (month, signal, quintile), 200 times,
  seed 143; p = share at least as far from 0 in the observed direction.

DECISION RULE
  SIGNAL_RECORD_PREDICTS  months >= 60, t >= 1.96, d_m mean > 0 in both halves (before / from 2016),
                          placebo p < 0.05 -> propose a filter as its own PR, through the portfolio
                          backtest and the risk rules.
  MOMENTUM_ONLY           the primary fails, but the same statistic WITHOUT matching (all rated events in
                          one bucket) passes the PREDICTS test: the #141 lead was momentum, not the signal.
  INCONCLUSIVE            anything else. Nothing is wired either way.

REPORTED, NOT JUDGED
  The unmatched statistic; the hit rate (share > 0) matched; momentum alone (top minus bottom quintile of
  rated events per month); each signal matched.

NOT MEASURED / BIASES
  As #141: today's symbol list, close-to-close, no costs, not beta-adjusted, price-only bars, outliers not
  checked one by one. Quintiles inside a month are coarse: momentum left inside a quintile can still leak.

Usage: AETHER_CACHE_DIR=<main>/Data AETHER_DATA_DIR=<main>/Data python scripts/backtesting/recent_record_momentum_study.py
"""
import argparse
import datetime
import glob
import json
import multiprocessing
import os
import random
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "monitoring"))

import per_stock_patterns_study as pps  # noqa: E402
import position_watch as pw  # noqa: E402
import recent_record_study as rr  # noqa: E402
from aether import instruments, paths  # noqa: E402

H = 20
MOM_WIN = 252
QUINTILES = 5
DUPLICATES = ("CASK", "PPLI", "EVTV")
MIN_HOT_MONTH = 5
MIN_MONTHS = 60
T_CRIT = 1.96
PLACEBO_N = 200
PLACEBO_P = 0.05
SEED = 143
WINSOR = (0.01, 0.99)


# ---------- per stock ----------

def momentum(x252: list, t: int) -> float | None:
    """Stock minus SPY over (t - 252, t]: excess_series(h=252) read at t - 252. Known at t."""
    i = t - MOM_WIN
    return x252[i] if i >= 0 else None


def record_rows(days: list, events: dict, x: list, x252: list) -> list:
    """Events with the raw beat-SPY record label and momentum. Rows: {sig, t, day, out, lab, mom}."""
    zero = [0.0] * len(x)                      # event_rows needs a base; the record here is raw
    rows = rr.event_rows(days, events, x, zero, H)
    raw = [{"sig": r["sig"], "t": r["t"], "edge": r["out"]} for r in rows]
    out = []
    for i, r in enumerate(rows):
        m = momentum(x252, r["t"])
        if m is None:
            continue
        out.append({"sig": r["sig"], "t": r["t"], "day": r["day"], "out": r["out"], "mom": m,
                    "lab": rr.classify(rr.prior_edges(raw, i, H, rr.LOOKBACK))})
    return out


# ---------- matching and statistics ----------

def assign_quintiles(rows: list) -> None:
    """Per month, rated rows get q = 0..QUINTILES-1 by momentum rank (in place)."""
    by_m: dict = {}
    for r in rows:
        if r["lab"] is not None:
            by_m.setdefault(r["day"][:7], []).append(r)
    for rs in by_m.values():
        rs.sort(key=lambda r: r["mom"])
        n = len(rs)
        for k, r in enumerate(rs):
            r["q"] = min(QUINTILES - 1, k * QUINTILES // n)


def matched_monthly(rows: list, matched: bool = True, field: str = "out") -> dict:
    """{month: d_m}: HOT minus rated within momentum quintiles (or one bucket when not matched),
    weighted by HOT count, for months with >= MIN_HOT_MONTH HOT events."""
    cells: dict = {}
    for r in rows:
        if r["lab"] is None:
            continue
        q = r["q"] if matched else 0
        c = cells.setdefault(r["day"][:7], {}).setdefault(q, {"hot": [], "all": []})
        c["all"].append(r[field])
        if r["lab"] == "HOT":
            c["hot"].append(r[field])
    out = {}
    for mo, qs in sorted(cells.items()):
        num = den = 0.0
        for c in qs.values():
            if c["hot"] and len(c["all"]) > len(c["hot"]):
                num += len(c["hot"]) * (sum(c["hot"]) / len(c["hot"]) - sum(c["all"]) / len(c["all"]))
                den += len(c["hot"])
        if den >= MIN_HOT_MONTH:
            out[mo] = num / den
    return out


def placebo_p(rows: list, observed: float, n: int = PLACEBO_N, seed: int = SEED) -> float:
    """Shuffle HOT labels among rated rows of the same (month, signal, quintile); share of placebo means at
    least as far from 0 as observed, in its direction."""
    rng = random.Random(seed)
    cells: dict = {}
    for r in rows:
        if r["lab"] is not None:
            cells.setdefault((r["day"][:7], r["sig"], r["q"]), []).append(r)
    hits = 0
    for _ in range(n):
        fake = []
        for cell in cells.values():
            k = sum(r["lab"] == "HOT" for r in cell)
            pick = set(rng.sample(range(len(cell)), k))
            fake.extend({"day": r["day"], "q": r["q"], "out": r["out"], "lab": "HOT" if j in pick else "MID"}
                        for j, r in enumerate(cell))
        s = rr.summarize(matched_monthly(fake))
        if s["mean"] is not None and ((observed >= 0 and s["mean"] >= observed) or (observed < 0 and s["mean"] <= observed)):
            hits += 1
    return hits / n


def passes(s: dict, p: float | None) -> bool:
    return (s["months"] >= MIN_MONTHS and s["t"] is not None and s["mean_first"] is not None
            and s["mean_second"] is not None and p is not None and s["t"] >= T_CRIT and s["mean"] > 0
            and s["mean_first"] > 0 and s["mean_second"] > 0 and p < PLACEBO_P)


def verdict(matched_s: dict, matched_p: float | None, unmatched_s: dict, unmatched_p: float | None) -> str:
    if passes(matched_s, matched_p):
        return "SIGNAL_RECORD_PREDICTS"
    if passes(unmatched_s, unmatched_p):
        return "MOMENTUM_ONLY"
    return "INCONCLUSIVE"


def winsorize(rows: list, lo_q: float = WINSOR[0], hi_q: float = WINSOR[1]) -> list:
    xs = sorted(r["out"] for r in rows)
    lo, hi = xs[int(lo_q * (len(xs) - 1))], xs[int(hi_q * (len(xs) - 1))]
    return [{**r, "out": min(max(r["out"], lo), hi)} for r in rows]


# ---------- runner ----------

def symbol_job(job):
    sym, ohlcv_dir, spy = job
    try:
        with open(os.path.join(ohlcv_dir, f"{sym}_daily.json"), encoding="utf-8") as f:
            b = pw.bars_from_series(json.load(f).get("Time Series (Daily)", {}))
    except (OSError, ValueError):
        return sym, None
    if not b or len(b["days"]) < 600:
        return sym, None
    ev = pps.raw_events(b, spy, [], pps.rsi_series(b))
    ev.update(rr.extra_events(b["c"]))
    rows = record_rows(b["days"], ev, pps.excess_series(b, spy, H), pps.excess_series(b, spy, MOM_WIN))
    return sym, [{"sym": sym, **{k: v for k, v in r.items() if k != "t"}} for r in rows]


def _r(s: dict) -> dict:
    return {k: (round(v, 4) if isinstance(v, float) else v) for k, v in s.items()}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.strip().split("\n")[0])
    ap.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) - 1))
    ap.add_argument("--max-symbols", type=int, default=None, help="smoke test on a slice (don't read results)")
    a = ap.parse_args(argv)
    ohlcv_dir = paths.ohlcv_dir()
    with open(os.path.join(ohlcv_dir, "SPY_daily.json"), encoding="utf-8") as f:
        spy = pw.bars_from_series(json.load(f)["Time Series (Daily)"])
    symbols = sorted(os.path.basename(p)[:-len("_daily.json")] for p in glob.glob(os.path.join(ohlcv_dir, "*_daily.json")))
    symbols = [s for s in symbols if s != "SPY" and s not in DUPLICATES and not instruments.is_excluded(s)]
    if a.max_symbols:
        symbols = symbols[:a.max_symbols]
    with multiprocessing.Pool(a.workers) as pool:
        per = {s: d for s, d in pool.imap_unordered(symbol_job, [(s, ohlcv_dir, spy) for s in symbols], chunksize=2) if d}
    rows = winsorize([r for d in per.values() for r in d])
    assign_quintiles(rows)
    ms = rr.summarize(matched_monthly(rows))
    mp = placebo_p(rows, ms["mean"]) if ms["mean"] is not None else None
    us = rr.summarize(matched_monthly(rows, matched=False))
    up = placebo_p([{**r, "q": 0} for r in rows], us["mean"]) if us["mean"] is not None else None
    v = verdict(ms, mp, us, up)
    hits = [{**r, "out": 100.0 if r["out"] > 0 else 0.0} for r in rows]
    mom_alone = {}
    for r in rows:
        if r["lab"] is not None and r["q"] in (0, QUINTILES - 1):
            mom_alone.setdefault(r["day"][:7], {0: [], QUINTILES - 1: []})[r["q"]].append(r["out"])
    mom_d = {m: sum(v[QUINTILES - 1]) / len(v[QUINTILES - 1]) - sum(v[0]) / len(v[0])
             for m, v in mom_alone.items() if v[0] and v[QUINTILES - 1]}
    rep = {
        "run_at": datetime.datetime.now().isoformat(timespec="seconds"), "as_of": spy["days"][-1],
        "symbols": len(per), "smoke_test": bool(a.max_symbols),
        "rule": {"H": H, "mom_win": MOM_WIN, "quintiles": QUINTILES, "min_hot_month": MIN_HOT_MONTH,
                 "min_months": MIN_MONTHS, "placebo_n": PLACEBO_N, "seed": SEED, "winsor": WINSOR,
                 "duplicates_dropped": DUPLICATES},
        "events": {"all": len(rows), "rated": sum(r["lab"] is not None for r in rows),
                   "hot": sum(r["lab"] == "HOT" for r in rows)},
        "matched": _r(ms), "matched_placebo_p": mp, "unmatched": _r(us), "unmatched_placebo_p": up, "verdict": v,
        "reported": {
            "hit_rate_matched": _r(rr.summarize(matched_monthly(hits))),
            "momentum_alone_top_minus_bottom": _r(rr.summarize(mom_d)),
            "by_signal_matched": {sig: _r(rr.summarize(matched_monthly([r for r in rows if r["sig"] == sig])))
                                  for sig in rr.SIGNALS},
        },
    }
    sys.stdout.write(json.dumps({k: rep[k] for k in ("as_of", "symbols", "events", "matched", "matched_placebo_p",
                                                     "unmatched", "unmatched_placebo_p", "verdict")}, indent=1) + "\n")
    if a.max_symbols:
        return 0
    out = os.path.join(paths.data_dir(), f"recent_record_momentum_{datetime.date.today().isoformat()}.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(rep, f, indent=1, default=str)
    sys.stdout.write(f"wrote {out}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
