"""
Rubber band on SPY days (R&D #138, owner 2026-12-02: "rubber band effect", "do both parts"). Pre-registered 2026-12-02,
before the first run.

Why: R&D #137 (sell on the 3rd red day) failed, and a look at SPY by era (2026-12-02, descriptive, era cuts chosen by
hand) showed the day after 3 red closes averaged +0.16% to +0.41% against +0.01% to +0.07% for any day, in all four
eras, and day-to-day autocorrelation below zero since 2007 (-0.10, -0.13, -0.07). This tests that snap-back properly,
and one practical use of it. SPY split-adjusted closes from the cache (1999-11 on), price-only.

ERAS (fixed): 1999-2006, 2007-2014, 2015-2022, 2023 on. The two recent ones matter most (algorithmic / AI-era
trading, owner 2026-12-02), so each must pass on its own.

PART 1 - THE TRADE
  Event: the close of the 3rd red close in a row (a red close = below the previous close; a flat close ends the
  streak). Buy at that close, sell at the close H sessions later, H = 1, 2, 5 (each judged; three tests).
  Outcome: the H-session return minus SPY's mean H-session return over every session of the same era (the
  same-period base: a random entry day averages zero by construction). Events thinned to >= H sessions apart within
  an era (the first counts), so outcomes do not overlap. Mean, t (plain; non-overlapping).
  PASS for an H: pooled t >= 2.4 (three H tested: about one-sided 0.05 / 3), the mean is above 0 in ALL four eras,
  and the gross mean return (before the base) is above COST_RT (0.10% round trip) in 2015-2022 AND in 2023 on.
  Verdict: TRADE_WORKS (any H passes; the smallest passing H is named), else NO_TRADE.
  Reported, not judged: SPY above / below its 200-day mean; events in a deep drawdown (close 15%+ under its
  252-session high) vs the rest (the crash concentration: the 10 biggest bounces were all stress days); the worst
  H-session outcomes; the hit rate.

PART 2 - BUY-STEP TIMING (the use for the plan's remaining ride steps)
  A ride of N_STEPS = 10 equal dollar steps, one step due each session. FIXED buys each step at its due close.
  TIMED: if the due session's close is red, buy at that close; if not, wait ONE session and buy at that close
  whatever it is (the money always goes in, at most one session late). Several steps can fall on one day.
  Starts: every session, thinned to >= 20 sessions apart (a ride spans <= 11 sessions, so rides don't overlap).
  Outcome per ride: saving = (shares bought by TIMED / shares bought by FIXED) - 1, in % (same dollars).
  PASS: mean saving > 0 with t >= 2.0 in BOTH halves (1999-2014 / 2015 on), and mean > 0 in 2023 on.
  Verdict: TIMING_HELPS, else NO_HELP.
  Reported, not judged: the same with "red" = the 2nd red in a row, and with a two-session wait; by era.

PART 3 - THE SAME TRADE ON OTHER INDEX FUNDS (owner 2026-12-02, after Part 1's result: "test it on QQQ").
Registered before any Part 3 run (`--part 3`). Part 1's rule, unchanged, at the horizon that passed on SPY (H = 1),
on QQQ: the rule was written on SPY and never looked at QQQ, so this is a second sample (a correlated one: QQQ and
SPY move together, so it is not independent evidence).
  QQQ verdict: CONFIRMED if Part 1's PASS test holds for QQQ at H = 1, else NOT_CONFIRMED.
  Reported, not judged: IWM and RSP (RSP's bars start 2003-04, so its first era is short), at H = 1, 2, 5.

Neither part wires anything. A pass for Part 2 is advice the owner can use by hand for the remaining steps (a buy
moves by at most one session); a pass for Part 1 goes to PROD shadow (alert only) before any money follows it.

NOT MEASURED / BIASES
  One index; close-to-close fills; price-only (no dividends); the era cuts were chosen after looking at the
  descriptive numbers above (that look is disclosed; this run fixes them in advance of the test itself).

Usage (from a worktree, reading the real cache; writes Data/rubber_band_days_study_<date>.json):
    AETHER_CACHE_DIR=<main>/Data AETHER_DATA_DIR=<main>/Data python scripts/backtesting/rubber_band_days_study.py
"""
import argparse
import datetime
import json
import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "monitoring"))

import position_watch as pw  # noqa: E402
from aether import paths  # noqa: E402

RED_N = 3
HS = (1, 2, 5)
T_PASS = 2.4
COST_RT = 0.10
ERAS = (("1999-2006", "1999-01-01", "2006-12-31"), ("2007-2014", "2007-01-01", "2014-12-31"),
        ("2015-2022", "2015-01-01", "2022-12-31"), ("2023-on", "2023-01-01", "9999-12-31"))
RECENT = ("2015-2022", "2023-on")
DEEP = 0.15
LOOKBACK = 252
N_STEPS = 10
RIDE_GAP = 20
HALVES = (("1999-2014", "1999-01-01", "2014-12-31"), ("2015-on", "2015-01-01", "9999-12-31"))
T_STEP = 2.0


def stats(xs: list) -> dict:
    n = len(xs)
    if n < 2:
        return {"n": n, "mean": xs[0] if xs else None, "t": None}
    m = sum(xs) / n
    sd = math.sqrt(sum((x - m) ** 2 for x in xs) / (n - 1))
    return {"n": n, "mean": m, "t": m / (sd / math.sqrt(n)) if sd > 0 else None,
            "hit": sum(x > 0 for x in xs) / n}


def red_streak(c: list) -> list:
    """Length of the red-close streak ending at each bar (0 if the close isn't red)."""
    out = [0] * len(c)
    for i in range(1, len(c)):
        out[i] = out[i - 1] + 1 if c[i] < c[i - 1] else 0
    return out


def events(c: list, idx: list, h: int, n_red: int = RED_N) -> list:
    """Indices (within idx, one era's bar indices) where the red streak reaches exactly n_red, thinned to >= h apart,
    with the exit inside the era."""
    st = red_streak(c)
    out, last = [], None
    lo, hi = idx[0], idx[-1]
    for i in idx:
        if st[i] == n_red and i + h <= hi and i >= lo:
            if last is None or i - last >= h:
                out.append(i)
                last = i
    return out


def part1(days: list, c: list) -> dict:
    above = {i: c[i] > sum(c[i - 199:i + 1]) / 200 for i in range(199, len(c))}
    deep = {i: c[i] <= max(c[max(0, i - LOOKBACK + 1):i + 1]) * (1 - DEEP) for i in range(len(c))}
    res = {}
    for h in HS:
        per_era, pooled, gross_recent = {}, [], {}
        rep = {"above_200d": [], "below_200d": [], "deep_dd": [], "not_deep": []}
        for name, a, z in ERAS:
            idx = [i for i, d in enumerate(days) if a <= d <= z]
            allr = [(c[i + h] / c[i] - 1) * 100 for i in idx if i + h <= idx[-1]]
            base = sum(allr) / len(allr)
            ev = events(c, idx, h)
            gross = [(c[i + h] / c[i] - 1) * 100 for i in ev]
            out = [g - base for g in gross]
            per_era[name] = {**stats(out), "base_pct": base, "gross_mean_pct": sum(gross) / len(gross) if gross else None}
            pooled += out
            gross_recent[name] = per_era[name]["gross_mean_pct"]
            for i, o in zip(ev, out, strict=True):
                if i in above:
                    rep["above_200d" if above[i] else "below_200d"].append(o)
                rep["deep_dd" if deep[i] else "not_deep"].append(o)
        p = stats(pooled)
        passed = (p["t"] is not None and p["t"] >= T_PASS
                  and all(e["mean"] is not None and e["mean"] > 0 for e in per_era.values())
                  and all(gross_recent[r] is not None and gross_recent[r] > COST_RT for r in RECENT))
        res[f"H{h}"] = {"pooled": p, "eras": per_era, "pass": passed, "worst5": sorted(pooled)[:5],
                        "reported": {k: stats(v) for k, v in rep.items()}}
    passing = [h for h in HS if res[f"H{h}"]["pass"]]
    return {"by_h": res, "verdict": f"TRADE_WORKS@H{min(passing)}" if passing else "NO_TRADE"}


def ride(c: list, start: int, red_n: int = 1, wait: int = 1) -> float | None:
    """Saving (%) of TIMED vs FIXED for one ride starting at bar `start` (step k due at start + k)."""
    st = red_streak(c)
    if start + N_STEPS - 1 + wait >= len(c):
        return None
    fixed = sum(1 / c[start + k] for k in range(N_STEPS))
    timed = 0.0
    for k in range(N_STEPS):
        due = start + k
        buy = next((j for j in range(due, due + wait) if st[j] >= red_n), due + wait)
        timed += 1 / c[buy]
    return (timed / fixed - 1) * 100


def part2(days: list, c: list, red_n: int = 1, wait: int = 1) -> dict:
    out = {}
    for name, a, z in HALVES + ERAS:
        idx = [i for i, d in enumerate(days) if a <= d <= z]
        starts, last = [], None
        for i in idx:
            if i + N_STEPS + wait <= idx[-1] and (last is None or i - last >= RIDE_GAP):
                starts.append(i)
                last = i
        out[name] = stats([s for s in (ride(c, i, red_n, wait) for i in starts) if s is not None])
    return out


def decide2(r: dict) -> str:
    ok = all(r[h]["t"] is not None and r[h]["mean"] > 0 and r[h]["t"] >= T_STEP for h, _a, _z in HALVES)
    return "TIMING_HELPS" if ok and r["2023-on"]["mean"] is not None and r["2023-on"]["mean"] > 0 else "NO_HELP"


def _round(x):
    if isinstance(x, float):
        return round(x, 4)
    if isinstance(x, dict):
        return {k: _round(v) for k, v in x.items()}
    if isinstance(x, list):
        return [_round(v) for v in x]
    return x


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.strip().split("\n")[0])
    ap.add_argument("--part", choices=("12", "3"), default="12")
    args = ap.parse_args(argv)
    if args.part == "3":
        return main3()
    with open(os.path.join(paths.ohlcv_dir(), "SPY_daily.json"), encoding="utf-8") as f:
        b = pw.bars_from_series(json.load(f)["Time Series (Daily)"])
    days, c = b["days"], b["c"]
    p1 = part1(days, c)
    p2 = part2(days, c)
    rep = {"run_at": datetime.datetime.now().isoformat(timespec="seconds"), "bars": [days[0], days[-1]],
           "part1": p1, "part2": {"primary": p2, "verdict": decide2(p2),
                                  "reported": {"red2_wait1": part2(days, c, 2, 1), "red1_wait2": part2(days, c, 1, 2)}}}
    rep = _round(rep)
    sys.stdout.write(json.dumps({"bars": rep["bars"], "part1_verdict": p1["verdict"], "part2_verdict": rep["part2"]["verdict"],
                                 "part1": {h: {"pooled": v["pooled"], "eras": v["eras"], "pass": v["pass"]}
                                           for h, v in rep["part1"]["by_h"].items()},
                                 "part2": rep["part2"]}, indent=1) + "\n")
    out = os.path.join(paths.data_dir(), f"rubber_band_days_study_{datetime.date.today().isoformat()}.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(rep, f, indent=1)
    sys.stdout.write(f"wrote {out}\n")
    return 0


PART3_JUDGED = "QQQ"
PART3_REPORTED = ("IWM", "RSP")


def part3(series: dict) -> dict:
    """series: {symbol: (days, closes)}. QQQ judged at H = 1 by Part 1's test; the others reported."""
    out = {}
    for sym, (days, c) in series.items():
        out[sym] = part1(days, c)
    q = out.get(PART3_JUDGED)
    verdict = "CONFIRMED" if q and q["by_h"]["H1"]["pass"] else "NOT_CONFIRMED"
    return {"verdict": verdict, "by_symbol": out}


def main3() -> int:
    series = {}
    for sym in (PART3_JUDGED, *PART3_REPORTED):
        with open(os.path.join(paths.ohlcv_dir(), f"{sym}_daily.json"), encoding="utf-8") as f:
            b = pw.bars_from_series(json.load(f)["Time Series (Daily)"])
        series[sym] = (b["days"], b["c"])
    rep = _round({"run_at": datetime.datetime.now().isoformat(timespec="seconds"), "part": 3,
                  "bars": {k: [v[0][0], v[0][-1]] for k, v in series.items()}, **part3(series)})
    sys.stdout.write(json.dumps({"verdict": rep["verdict"], "bars": rep["bars"],
                                 "by_symbol": {s: {"verdict": r["verdict"],
                                                   **{h: {"pooled": v["pooled"], "eras": v["eras"], "pass": v["pass"]}
                                                      for h, v in r["by_h"].items()}}
                                               for s, r in rep["by_symbol"].items()}}, indent=1) + "\n")
    out = os.path.join(paths.data_dir(), f"rubber_band_days_study_p3_{datetime.date.today().isoformat()}.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(rep, f, indent=1)
    sys.stdout.write(f"wrote {out}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
