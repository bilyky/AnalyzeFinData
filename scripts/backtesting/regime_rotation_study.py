"""
SPY in rising markets, sector rotation in falling ones (R&D #158, owner 2026-12-28 "continue" after #157).
Pre-registered 2026-12-28, before the first run. Proposed AFTER #157's result, so it is its own test with its own
rules; nothing here is tuned on #157's numbers (same rotation rule, same costs, same data).

#157 found the sector rotation halves SPY's worst drawdown but trails SPY in strong rises. This asks whether
holding SPY when SPY is above its 200-day average, and the rotation only when it is below, keeps SPY's gains and the
rotation's protection.

DATA  as #157 (sector_rotation_study): the nine original sector SPDRs and SPY, closes, price only, 1999-11 on.

RULE
  At each month's last close: if SPY's close is below its 200-session average, hold #157's rotation (top 3 of the
  nine by 12-1 momentum, each only if its 12-month return is above 0, the rest cash) for the next month; otherwise
  hold SPY. Weights take effect at the next session's close; 0.10% of the money traded.

CONTROLS
  SPY buy and hold; "SPY or cash" by the same 200-day rule (so the rotation must add something over just stepping
  aside); and 500 random runs (seed 158): the same SPY/below-200 switch, with 3 random funds (same filter) in the
  below-200 months.

DECISION RULE
  WINNER  (a) growth above SPY's in both halves (before / from 2013-01-01), after costs, AND
          (b) worst drawdown no deeper than SPY's, AND
          (c) full-period growth at or above the 95th percentile of the 500 random runs, AND
          (d) full-period growth above "SPY or cash".
          -> its own shadow PR first (a live monthly call), no money until it has a record.
  NOT_ADOPT otherwise. Reported, not judged: the share of months in rotation, each year against SPY.

NOT MEASURED / BIASES  as #157 (dividends, taxes, one market history). A monthly check reacts late to fast falls.

Usage:
    AETHER_CACHE_DIR=<main>/Data AETHER_DATA_DIR=<main>/Data python scripts/backtesting/regime_rotation_study.py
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

import sector_rotation_study as R
from top_signal_study import adjusted_closes
from aether import paths

SMA_N = 200
RANDOM_N = 500
RANDOM_PCT = 0.95
SEED = 158


def below_sma(spy: list, i: int, n: int = SMA_N) -> bool | None:
    if i < n - 1:
        return None
    return spy[i] < sum(spy[i - n + 1:i + 1]) / n


def chooser_regime(funds: dict, spy: list, rotation):
    """Month-end weights: SPY when SPY is at or above its 200-day average, else rotation(i)."""
    def choose(i):
        return rotation(i) if below_sma(spy, i) else {"SPY": 1.0}
    return choose


def chooser_cash(spy: list):
    def choose(i):
        return {} if below_sma(spy, i) else {"SPY": 1.0}
    return choose


def decide(rule: dict, spy: dict, cash_rule: dict, rand_cagrs: list) -> dict:
    halves_ok = all(a > b for a, b in zip(rule["halves"], spy["halves"], strict=True))
    dd_ok = rule["max_dd"] >= spy["max_dd"]
    share = sum(1 for x in rand_cagrs if rule["cagr"] >= x) / len(rand_cagrs) if rand_cagrs else 0.0
    cash_ok = rule["cagr"] > cash_rule["cagr"]
    ok = halves_ok and dd_ok and share >= RANDOM_PCT and cash_ok
    return {"halves_ok": halves_ok, "dd_ok": dd_ok, "random_share": round(share, 3), "beats_spy_or_cash": cash_ok,
            "verdict": "WINNER" if ok else "NOT_ADOPT"}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.strip().split("\n")[0])
    ap.parse_args(argv)
    sym_dir = os.path.join(paths.cache_dir(), "Symbol_full")
    series = {}
    for s in (*R.FUNDS, "SPY"):
        with open(os.path.join(sym_dir, f"{s}_daily.json"), encoding="utf-8") as f:
            series[s] = adjusted_closes(json.load(f).get("Time Series (Daily)") or {})
    days, px = R.common_days(series)
    funds = {s: px[s] for s in R.FUNDS}
    spy = px["SPY"]
    allp = {**funds, "SPY": spy}
    start_i = next(i for i in R.month_ends(days) if i >= R.LOOK)
    rule_eq = R.run(days, allp, chooser_regime(funds, spy, lambda i: R.pick(funds, i)), start_i)
    cash_eq = R.run(days, allp, chooser_cash(spy), start_i)
    spy_eq = [spy[i] / spy[start_i] for i in range(start_i, len(days))]
    rng = random.Random(SEED)

    def rand_rot(i):
        chosen = rng.sample(R.FUNDS, R.TOP)
        return {s: 1.0 / R.TOP for s in chosen if (R.twelve_month(funds[s], i) or 0) > 0}

    rand_cagrs = [R.cagr(R.run(days, allp, chooser_regime(funds, spy, rand_rot), start_i), len(days) - 1 - start_i)
                  for _ in range(RANDOM_N)]
    rule, spy_s, cash_s = (R.stats(e, days, start_i) for e in (rule_eq, spy_eq, cash_eq))
    dec = decide(rule, spy_s, cash_s, rand_cagrs)
    ends = [i for i in R.month_ends(days) if i >= start_i]
    rot_months = sum(1 for i in ends if below_sma(spy, i))
    yr_rule, yr_spy = R.yearly(rule_eq, days, start_i), R.yearly(spy_eq, days, start_i)
    last = ends[-1]
    rep = {"run_at": datetime.datetime.now().isoformat(timespec="seconds"), "range": [days[start_i], days[-1]],
           "rule": R.fmt(rule), "spy": R.fmt(spy_s), "spy_or_cash": R.fmt(cash_s),
           "random": {"median_cagr_pct": round(100 * st.median(rand_cagrs), 2),
                      "p95_cagr_pct": round(100 * sorted(rand_cagrs)[math.ceil(RANDOM_PCT * RANDOM_N) - 1], 2)},
           "decision": dec, "months": len(ends), "months_in_rotation": rot_months,
           "years": {y: [round(100 * yr_rule[y], 1), round(100 * yr_spy[y], 1)] for y in yr_rule},
           "years_beating_spy": sum(1 for y in yr_rule if yr_rule[y] > yr_spy[y]), "years_count": len(yr_rule),
           "latest_call": {"date": days[last], "spy_below_200": below_sma(spy, last),
                           "hold": sorted(chooser_regime(funds, spy, lambda i: R.pick(funds, i))(last))}}
    sys.stdout.write(json.dumps({k: v for k, v in rep.items() if k != "years"}, indent=1) + "\n")
    out = os.path.join(paths.data_dir(), f"regime_rotation_study_{datetime.date.today().isoformat()}.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(rep, f, indent=1)
    sys.stdout.write(f"wrote {out}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
