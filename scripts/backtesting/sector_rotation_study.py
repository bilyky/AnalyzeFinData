"""
Sector momentum rotation: hold the strongest of the nine original sector funds each month (R&D #157, plan G-B
"rotation", owner 2026-12-28: "we need to find winning strategy"). Pre-registered 2026-12-28, before the first run.

Why sector funds: our only passing stock strategy (#145 momentum top 10) is carried by a few stocks and runs on
today's surviving stocks. The nine original sector SPDRs all traded through the whole period, so this test has no
survivor bias and no single-stock luck.

DATA (closes; synthetic placeholder bars dropped; splits back-adjusted; PRICE ONLY, no dividends)
  XLB XLE XLF XLI XLK XLP XLU XLV XLY and SPY from our OHLCV cache (Symbol_full), 1999-11 on. Price only: every fund
  and SPY lose their dividends (about 1.5-3.5% a year; utilities and staples lose the most), so a rule that holds
  utilities or staples is slightly understated. Days where any fund has no bar are skipped.

RULE (primary)
  At each month's last close, rank the nine funds by 12-1 momentum (close 21 sessions ago / close 252 sessions ago).
  Hold the top 3 in equal parts from the NEXT session's close (no look-ahead) to the next rebalance. Absolute filter:
  a fund whose 12-month return (close today / close 252 sessions ago) is not above 0 is not held; its third stays in
  cash (0% return). Cost 0.10% of the money traded at each rebalance.

CONTROLS
  SPY buy and hold; the nine funds in equal parts, rebalanced monthly (same universe, no selection); and 500 random
  runs (seed 157) that each month pick 3 of the 9 at random and apply the same absolute filter and cost.

DECISION RULE (risk first, then return)
  WINNER  (a) compound annual growth above SPY's in both halves (before / from 2013-01-01), after costs, AND
          (b) worst drawdown no deeper than SPY's, AND
          (c) full-period growth at or above the 95th percentile of the 500 random runs, AND
          (d) full-period growth above the equal-weight nine.
          -> its own shadow PR first (a monthly list recorded live, like #145's), no money until it has a record.
  NOT_ADOPT otherwise.
  Reported, not judged: the same rule with 6- and 3-month momentum and top 2 / top 4, without the absolute filter,
  and each year against SPY, so one lucky setting stands out.

NOT MEASURED / BIASES
  Dividends (see above); taxes (monthly turnover is short-term); one market history (US); XLC and XLRE are left out
  (they start in 2018 and 2015).

Usage:
    AETHER_CACHE_DIR=<main>/Data AETHER_DATA_DIR=<main>/Data python scripts/backtesting/sector_rotation_study.py
"""
import argparse
import datetime
import json
import math
import os
import random
import statistics as st
import sys

BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, BASE_DIR)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from top_signal_study import adjusted_closes
from aether import paths

FUNDS = ("XLB", "XLE", "XLF", "XLI", "XLK", "XLP", "XLU", "XLV", "XLY")
LOOK = 252
SKIP = 21
TOP = 3
COST = 0.001
SPLIT = "2013-01-01"
RANDOM_N = 500
RANDOM_PCT = 0.95
SEED = 157


def common_days(series: dict) -> tuple[list, dict]:
    """Days every series has, and {symbol: [closes on those days]}."""
    days = sorted(set.intersection(*(set(d) for d, _ in series.values())))
    out = {}
    for sym, (d, c) in series.items():
        m = dict(zip(d, c, strict=True))
        out[sym] = [m[x] for x in days]
    return days, out


def month_ends(days: list) -> list:
    """Indexes of each month's last day (the final, possibly partial month included)."""
    return [i for i in range(len(days)) if i == len(days) - 1 or days[i + 1][:7] != days[i][:7]]


def momentum(px: list, i: int, look: int, skip: int) -> float | None:
    return px[i - skip] / px[i - look] - 1 if i - look >= 0 else None


def twelve_month(px: list, i: int) -> float | None:
    return px[i] / px[i - LOOK] - 1 if i - LOOK >= 0 else None


def pick(prices: dict, i: int, look=LOOK, skip=SKIP, top=TOP, abs_filter=True) -> dict:
    """{fund: weight} chosen at close i. Cash is whatever the weights leave out."""
    ranked = sorted(((momentum(p, i, look, skip), s) for s, p in prices.items() if momentum(p, i, look, skip) is not None),
                    key=lambda x: (-x[0], x[1]))
    chosen = [s for _m, s in ranked[:top]]
    if abs_filter:
        chosen = [s for s in chosen if (twelve_month(prices[s], i) or 0) > 0]
    return {s: 1.0 / top for s in chosen}


def run(days: list, prices: dict, chooser, start_i: int) -> list:
    """Daily equity (1.0 at start_i). The chooser(i) -> weights is called at each month end; the new weights take
    effect from the next session's close. Cost is charged on the money traded."""
    ends = set(month_ends(days))
    eq, w, pending = [1.0], {}, None
    for i in range(start_i + 1, len(days)):
        r = sum(wt * (prices[s][i] / prices[s][i - 1] - 1) for s, wt in w.items())
        v = eq[-1] * (1 + r)
        # drift the weights with the day's moves
        if w:
            tot = 1 + r
            w = {s: wt * (prices[s][i] / prices[s][i - 1]) / tot for s, wt in w.items()}
        if pending is not None:
            traded = sum(abs(pending.get(s, 0) - w.get(s, 0)) for s in set(pending) | set(w))
            v *= 1 - COST * traded
            w, pending = pending, None
        if i in ends:
            pending = chooser(i)
        eq.append(v)
    return eq


def cagr(eq: list, n_days: int) -> float:
    years = n_days / 252
    return eq[-1] ** (1 / years) - 1 if years > 0 and eq[-1] > 0 else float("nan")


def max_drawdown(eq: list) -> float:
    peak, worst = eq[0], 0.0
    for v in eq:
        peak = max(peak, v)
        worst = min(worst, v / peak - 1)
    return worst


def halves(eq: list, days: list, start_i: int) -> tuple[float, float]:
    """CAGR before SPLIT and from SPLIT on."""
    span = days[start_i:start_i + len(eq)]
    cut = next((k for k, d in enumerate(span) if d >= SPLIT), len(eq) - 1)
    return cagr(eq[:cut + 1], cut), cagr([v / eq[cut] for v in eq[cut:]], len(eq) - 1 - cut)


def yearly(eq: list, days: list, start_i: int) -> dict:
    span = days[start_i:start_i + len(eq)]
    out, first = {}, 0
    for k in range(1, len(span) + 1):
        if k == len(span) or span[k][:4] != span[k - 1][:4]:
            out[span[k - 1][:4]] = eq[k - 1] / eq[first] - 1
            first = k - 1
    return out


def decide(rule: dict, spy: dict, ew: dict, rand_cagrs: list) -> dict:
    halves_ok = all(a > b for a, b in zip(rule["halves"], spy["halves"], strict=True))
    dd_ok = rule["max_dd"] >= spy["max_dd"]
    share = sum(1 for x in rand_cagrs if rule["cagr"] >= x) / len(rand_cagrs) if rand_cagrs else 0.0
    rand_ok = share >= RANDOM_PCT
    ew_ok = rule["cagr"] > ew["cagr"]
    return {"halves_ok": halves_ok, "dd_ok": dd_ok, "random_share": round(share, 3), "beats_equal_weight": ew_ok,
            "verdict": "WINNER" if halves_ok and dd_ok and rand_ok and ew_ok else "NOT_ADOPT"}


def stats(eq, days, start_i) -> dict:
    return {"cagr": cagr(eq, len(eq) - 1), "max_dd": max_drawdown(eq), "halves": halves(eq, days, start_i)}


def fmt(s: dict) -> dict:
    return {"cagr_pct": round(100 * s["cagr"], 2), "max_dd_pct": round(100 * s["max_dd"], 2),
            "halves_cagr_pct": [round(100 * x, 2) for x in s["halves"]]}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.strip().split("\n")[0])
    ap.parse_args(argv)
    sym_dir = os.path.join(paths.cache_dir(), "Symbol_full")
    series = {}
    for s in (*FUNDS, "SPY"):
        with open(os.path.join(sym_dir, f"{s}_daily.json"), encoding="utf-8") as f:
            series[s] = adjusted_closes(json.load(f).get("Time Series (Daily)") or {})
    days, px = common_days(series)
    prices = {s: px[s] for s in FUNDS}
    start_i = next(i for i in month_ends(days) if i >= LOOK)
    rule_eq = run(days, prices, lambda i: pick(prices, i), start_i)
    spy_eq = [px["SPY"][i] / px["SPY"][start_i] for i in range(start_i, len(days))]
    ew_eq = run(days, prices, lambda i: {s: 1 / len(FUNDS) for s in FUNDS}, start_i)
    rng = random.Random(SEED)

    def rand_chooser(i):
        chosen = rng.sample(FUNDS, TOP)
        return {s: 1.0 / TOP for s in chosen if (twelve_month(prices[s], i) or 0) > 0}

    rand_cagrs = [cagr(run(days, prices, rand_chooser, start_i), len(days) - 1 - start_i) for _ in range(RANDOM_N)]
    rule, spy, ew = stats(rule_eq, days, start_i), stats(spy_eq, days, start_i), stats(ew_eq, days, start_i)
    dec = decide(rule, spy, ew, rand_cagrs)
    grid = {}
    for look in (252, 126, 63):
        for top in (2, 3, 4):
            for af in (True, False):
                eq = run(days, prices, lambda i, lk=look, tp=top, a=af: pick(prices, i, look=lk, skip=SKIP, top=tp, abs_filter=a), start_i)
                grid[f"look{look}_top{top}_{'filter' if af else 'nofilter'}"] = fmt(stats(eq, days, start_i))
    yr_rule, yr_spy = yearly(rule_eq, days, start_i), yearly(spy_eq, days, start_i)
    holds = {days[i]: sorted(pick(prices, i)) for i in month_ends(days) if i >= start_i}
    rep = {"run_at": datetime.datetime.now().isoformat(timespec="seconds"), "range": [days[start_i], days[-1]],
           "rule": fmt(rule), "spy": fmt(spy), "equal_weight": fmt(ew),
           "random": {"median_cagr_pct": round(100 * st.median(rand_cagrs), 2),
                      "p95_cagr_pct": round(100 * sorted(rand_cagrs)[math.ceil(RANDOM_PCT * RANDOM_N) - 1], 2)},
           "decision": dec, "grid": grid,
           "years": {y: [round(100 * yr_rule[y], 1), round(100 * yr_spy[y], 1)] for y in yr_rule},
           "years_beating_spy": sum(1 for y in yr_rule if yr_rule[y] > yr_spy[y]), "years_count": len(yr_rule),
           "latest_holdings": {"date": days[month_ends(days)[-1]], "funds": holds[days[month_ends(days)[-1]]]},
           "holdings": holds}
    sys.stdout.write(json.dumps({k: rep[k] for k in ("range", "rule", "spy", "equal_weight", "random", "decision",
                                                      "years_beating_spy", "latest_holdings")}, indent=1) + "\n")
    for k, v in grid.items():
        sys.stdout.write(f"  {k}: {v}\n")
    out = os.path.join(paths.data_dir(), f"sector_rotation_study_{datetime.date.today().isoformat()}.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(rep, f, indent=1)
    sys.stdout.write(f"wrote {out}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
