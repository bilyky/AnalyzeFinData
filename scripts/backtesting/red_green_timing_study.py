"""
Red / green day timing on SPY: sell on the 3rd red day, buy on the 2nd green day after a deep drop
(R&D #137, owner 2026-12-02: "3 red days mark a top and 2 green days show recovery after a deep [drop]",
"sell on 3rd red and buy on second green after deep"). Pre-registered 2026-12-02, before the first run.

THE RULE (as the owner stated it; SPY daily closes, split-adjusted, from the cache, 1999-11 on)
  red / green   close below / above the previous close (an unchanged close resets both streaks)
  invested      start invested. SELL at the close of the 3rd red close in a row.
  in cash       BUY at the close of the 2nd green close in a row, but only if that close is at least DEEP below
                the highest close of the last 252 sessions (DEEP = 10%, the primary; 7% and 15% reported).
                A new streak counts only after the switch (the day we sell can't also be a buy day).
  costs         5 bps per switch. Cash earns 0 (conservative; T-bill yield is not in the cache).
  VARIANT any_green (reported, not judged): buy on any 2nd green close, no depth needed. Without it the primary
  rule can sit in cash through a whole bull market if no 10% drop comes; this shows how much that costs.

JUDGED ON TWO HALVES, each started invested from fresh equity: 1999-11-01 .. 2015-12-31 and 2016-01-01 on.

PLACEBO (the control; built before the run)
  For each half, 200 random schedules (seed 137) with the same in-market and out-of-market spells as the rule,
  shuffled into a random order (each list shuffled on its own, alternating, starting invested): the same time in
  the market and the same number of switches and costs, at random dates. A real signal must beat most of them.

DECISION RULE (risk first, then return; per DEEP = 10%)
  TIMING_WORKS  in BOTH halves: Sharpe above SPY held, AND Sharpe above the 95th percentile of the placebo.
  DEFENSIVE     not TIMING_WORKS, but in BOTH halves max drawdown shallower than SPY held AND shallower than the
                placebo median (it cuts losses better than random exits of the same size).
  NO_EDGE       otherwise.
  Nothing is wired from any verdict: a pass becomes a candidate for an alert in its own PR.

REPORTED, NOT JUDGED
  CAGR, max drawdown, Sharpe, time invested, switches, each sale's next-20-session SPY return (was it a top?),
  each buy's entry vs the drawdown low (how late), next-open fills instead of closes, DEEP 7% and 15%, any_green,
  SPY above / below its 200-day mean at each signal, and the three eras of the owner's 2026-11-17 rule.

NOT MEASURED / BIASES
  One index, one market (the US recovered from every drawdown in this sample); no taxes (each sale realizes a gain
  or loss; outside an IRA that cost is real); no dividends in either leg (the cache is price-only, so holding SPY is
  understated by ~1.5-2%/yr and so is any time in the market); cash at 0.

Usage (from a worktree, reading the real cache; writes Data/red_green_timing_study_<date>.json):
    AETHER_CACHE_DIR=<main>/Data AETHER_DATA_DIR=<main>/Data python scripts/backtesting/red_green_timing_study.py
"""
import argparse
import datetime
import json
import math
import os
import random
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "monitoring"))

import position_watch as pw  # noqa: E402
from aether import paths  # noqa: E402

RED_N = 3
GREEN_N = 2
DEEP = 0.10
DEEP_REPORTED = (0.07, 0.15)
LOOKBACK = 252
COST = 0.0005
HALVES = (("1999-2015", "1999-11-01", "2015-12-31"), ("2016-on", "2016-01-01", "9999-12-31"))
ERAS = (("2004-2015", "2004-01-01", "2015-12-31"), ("2016-2022", "2016-01-01", "2022-12-31"),
        ("2023-on", "2023-01-01", "9999-12-31"))
N_PLACEBO = 200
SEED = 137
PCTL = 0.95


def signals(c: list, deep: float | None) -> list:
    """Position (1 invested / 0 cash) held at the END of each day i, from closes c. deep=None: any_green.
    Starts invested. The switch happens at the close of the signal day."""
    pos, red, green, out = 1, 0, 0, []
    for i in range(len(c)):
        if i > 0:
            if c[i] < c[i - 1]:
                red, green = red + 1, 0
            elif c[i] > c[i - 1]:
                red, green = 0, green + 1
            else:
                red, green = 0, 0
        if pos == 1 and red >= RED_N:
            pos, red, green = 0, 0, 0
        elif pos == 0 and green >= GREEN_N:
            hi = max(c[max(0, i - LOOKBACK + 1):i + 1])
            if deep is None or c[i] <= hi * (1 - deep):
                pos, red, green = 1, 0, 0
        out.append(pos)
    return out


def equity(c: list, pos: list, cost: float = COST, fills: list | None = None) -> list:
    """Equity curve: day i's return is earned if invested at the end of day i-1. A switch costs `cost`.
    fills (optional, next-open): the trade price for a switch made at the end of day i is fills[i + 1]."""
    eq = [1.0]
    for i in range(1, len(c)):
        e = eq[-1]
        if fills is None:                         # trade at the signal day's close
            if pos[i - 1]:
                e *= c[i] / c[i - 1]
            if pos[i] != pos[i - 1]:
                e *= 1 - cost
        else:                                     # trade at the next open: overnight on the old position
            old = pos[i - 2] if i >= 2 else 1     # held overnight into day i
            new = pos[i - 1]                      # held from day i's open
            if old:
                e *= fills[i] / c[i - 1]
            if new:
                e *= c[i] / fills[i]
            if new != old:
                e *= 1 - cost
        eq.append(e)
    return eq


def metrics(eq: list, days: list) -> dict:
    years = max((datetime.date.fromisoformat(days[-1]) - datetime.date.fromisoformat(days[0])).days / 365.25, 1e-9)
    rets = [eq[i] / eq[i - 1] - 1 for i in range(1, len(eq))]
    m = sum(rets) / len(rets)
    sd = math.sqrt(sum((r - m) ** 2 for r in rets) / (len(rets) - 1))
    peak, dd = eq[0], 0.0
    for e in eq:
        peak = max(peak, e)
        dd = min(dd, e / peak - 1)
    return {"cagr_pct": round(((eq[-1] / eq[0]) ** (1 / years) - 1) * 100, 3), "max_dd_pct": round(dd * 100, 3),
            "sharpe": round(m / sd * math.sqrt(252), 3) if sd > 0 else None}


def spells(pos: list) -> tuple:
    """(in-market spell lengths, cash spell lengths), in order; the series starts invested."""
    ins, outs, cur, n = [], [], pos[0], 0
    for p in pos:
        if p == cur:
            n += 1
        else:
            (ins if cur else outs).append(n)
            cur, n = p, 1
    (ins if cur else outs).append(n)
    return ins, outs


def placebo(pos: list, rng: random.Random) -> list:
    """The same spells, each list shuffled on its own, alternating from invested."""
    ins, outs = spells(pos)
    ins, outs = ins[:], outs[:]
    rng.shuffle(ins)
    rng.shuffle(outs)
    out = []
    for k in range(max(len(ins), len(outs))):
        if k < len(ins):
            out += [1] * ins[k]
        if k < len(outs):
            out += [0] * outs[k]
    return out[:len(pos)]


def decide(halves: dict) -> str:
    """halves: {name: {"rule": m, "hold": m, "placebo_sharpe_p95": x, "placebo_dd_median": y}}."""
    def ok(h, key):
        return h["rule"][key] is not None and h["hold"][key] is not None
    if all(ok(h, "sharpe") and h["rule"]["sharpe"] > h["hold"]["sharpe"] and h["rule"]["sharpe"] > h["placebo_sharpe_p95"]
           for h in halves.values()):
        return "TIMING_WORKS"
    if all(h["rule"]["max_dd_pct"] > h["hold"]["max_dd_pct"] and h["rule"]["max_dd_pct"] > h["placebo_dd_median"]
           for h in halves.values()):
        return "DEFENSIVE"
    return "NO_EDGE"


def _q(xs: list, q: float) -> float:
    s = sorted(xs)
    return s[min(len(s) - 1, int(q * len(s)))]


def switch_log(days, c, pos, above200) -> list:
    """Each switch: day, kind, SPY's next-20-session return, SPY above its 200-day mean."""
    out = []
    for i in range(1, len(pos)):
        if pos[i] != pos[i - 1]:
            j = min(i + 20, len(c) - 1)
            out.append({"day": days[i], "kind": "buy" if pos[i] else "sell",
                        "spy_next20_pct": round((c[j] / c[i] - 1) * 100, 2) if j > i else None,
                        "spy_above_200d": above200.get(days[i])})
    return out


def run_half(days, c, o, deep, rng, above200):
    pos = signals(c, deep)
    rule = metrics(equity(c, pos), days)
    hold = metrics(equity(c, [1] * len(c), cost=0.0), days)
    pl = [metrics(equity(c, placebo(pos, rng)), days) for _ in range(N_PLACEBO)]
    sh = [p["sharpe"] for p in pl if p["sharpe"] is not None]
    log = switch_log(days, c, pos, above200)
    return {"rule": rule, "hold": hold, "placebo_sharpe_p95": round(_q(sh, PCTL), 3),
            "placebo_sharpe_median": round(_q(sh, 0.5), 3), "placebo_dd_median": round(_q([p["max_dd_pct"] for p in pl], 0.5), 3),
            "invested_pct": round(100 * sum(pos) / len(pos), 1), "switches": len(log),
            "next_open": metrics(equity(c, pos, fills=o), days),
            "sells_next20_mean_pct": _mean([x["spy_next20_pct"] for x in log if x["kind"] == "sell"]),
            "buys_next20_mean_pct": _mean([x["spy_next20_pct"] for x in log if x["kind"] == "buy"]),
            "switch_log": log}


def _mean(xs):
    xs = [x for x in xs if x is not None]
    return round(sum(xs) / len(xs), 3) if xs else None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.strip().split("\n")[0])
    ap.parse_args(argv)
    with open(os.path.join(paths.ohlcv_dir(), "SPY_daily.json"), encoding="utf-8") as f:
        b = pw.bars_from_series(json.load(f)["Time Series (Daily)"])
    days, c, o = b["days"], b["c"], b["o"]
    above200 = {days[i]: c[i] > sum(c[i - 199:i + 1]) / 200 for i in range(199, len(c))}
    rep = {"run_at": datetime.datetime.now().isoformat(timespec="seconds"), "bars": [days[0], days[-1]],
           "rule": {"red_n": RED_N, "green_n": GREEN_N, "deep": DEEP, "lookback": LOOKBACK, "cost": COST,
                    "placebo": N_PLACEBO, "seed": SEED}, "halves": {}, "reported": {}}
    for name, a, z in HALVES:
        idx = [i for i, d in enumerate(days) if a <= d <= z]
        d, cc, oo = [days[i] for i in idx], [c[i] for i in idx], [o[i] for i in idx]
        rep["halves"][name] = run_half(d, cc, oo, DEEP, random.Random(SEED), above200)
        for label, dp in [(f"deep_{int(x * 100)}", x) for x in DEEP_REPORTED] + [("any_green", None)]:
            r = run_half(d, cc, oo, dp, random.Random(SEED), above200)
            rep["reported"].setdefault(label, {})[name] = {k: v for k, v in r.items() if k != "switch_log"}
    rep["verdict"] = decide(rep["halves"])
    for name, a, z in ERAS:
        idx = [i for i, d in enumerate(days) if a <= d <= z]
        d, cc = [days[i] for i in idx], [c[i] for i in idx]
        pos = signals(cc, DEEP)
        rep["reported"].setdefault("eras", {})[name] = {"rule": metrics(equity(cc, pos), d),
                                                        "hold": metrics(equity(cc, [1] * len(cc), cost=0.0), d),
                                                        "invested_pct": round(100 * sum(pos) / len(pos), 1)}
    short = {k: {kk: vv for kk, vv in v.items() if kk != "switch_log"} for k, v in rep["halves"].items()}
    sys.stdout.write(json.dumps({"bars": rep["bars"], "verdict": rep["verdict"], "halves": short,
                                 "reported": rep["reported"]}, indent=1) + "\n")
    out = os.path.join(paths.data_dir(), f"red_green_timing_study_{datetime.date.today().isoformat()}.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(rep, f, indent=1)
    sys.stdout.write(f"wrote {out}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
