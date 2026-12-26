"""
R&D #143 Part 3 - the S&P 500 after a dip, on index history the 1999-2026 test never saw (owner 2026-12-21: "let's
do", "think out of the box"). Pre-registered 2026-12-21, before the first run of this script.

Why: Part 1 (SPY 1999-2026) found +0.56 points over a normal 10 sessions after a 3% two-week dip, t 1.4; at that size
and spread t 2.0 needs about 330 dips and 1999-2026 has 168, so the test could not decide. The S&P 500 price index
(^GSPC) has daily closes from 1927; 1953-1999 is a sample no one here has looked at for this question.

DATA: Yahoo Finance chart API, ^GSPC daily, fetched 2026-12-21 into Data/external/spx_20261221/ (gspc_daily.json:
[[date, close], ...]). Price only (no dividends; the era base cancels the drift). Yahoo has no Saturday sessions, which
the NYSE held until 1952, so the judged window starts in 1953. Checked before writing this: no zero or missing closes;
daily-return correlation with the cached SPY 2000-2026 is 0.987; every daily move over 9% is a known one; one long gap
(the 1933 bank holiday).

JUDGED (three tests, all on the out-of-sample window 1953-01-02 .. 1999-10-29; eras 1953-1969, 1970-1989, 1990-1999):
  Outcome for an event at close t: the close-to-close return to t+H minus the index's mean H-session return over every
  session of the same era (the same-period base). Events thinned so outcomes don't overlap (the next one only H
  sessions later). Mean, t (plain).
  T1 PRIMARY - the Part 1 rule unchanged: close(t)/close(t-10) - 1 <= -3%, H = 10.
     PASS: t >= 2.0 (one rule on new data) and the mean above 0 in all three eras.
  T2 VOLATILITY-SCALED DIP: the 10-session return divided by (the stdev of the 60 daily returns ending 10 sessions
     before t, times sqrt(10)) <= -2.0 (a 2-sigma two-week fall against the calm before it), H = 10.
     PASS: t >= 2.4 (a second judged rule) and the mean above 0 in all three eras.
  T3 POOLED - the T1 rule on ^GSPC 1953-01-02 .. latest (one series, 74 years). PASS: t >= 2.4.
Verdicts and actions:
  T1 and T3 pass -> CONFIRMED: propose the "Dip 3%" marker in shadow (record only; its own change, owner OK).
  T2 passes and T1 does not -> propose a "Dip 2-sigma" marker in shadow instead.
  T1 passes, T3 does not -> OOS_ONLY: no marker; note it.
  otherwise NOT_CONFIRMED: the dip-bounce idea is closed (Part 1 and 3 both fail).

REPORTED, not judged: 1928-1952 (Depression era, no Saturday bars); T1 at H = 20 and 60 (the ride holds weeks); fast
dips (the 3% fall inside the last 3 sessions) vs slow; dips above vs below the 200-day mean; the share of dips lower H
sessions later; the risk after a dip: the stdev of the next 10 daily returns vs its era's normal 10-session stdev
(ratio), and the lowest close in the next 10 sessions (median, 10th percentile), for stops and sizing.

NOT MEASURED / BIASES: price index, not a fund (no costs, no tracking error); close-to-close; one index; the -3% / 10
rule came from the 2023-26 exploration (R&D #142) and Part 1 (disclosed); T2's -2.0 and 60-session window are picked
here before any look at them.

Usage (from a worktree):  AETHER_DATA_DIR=<main>/Data python scripts/backtesting/spy_dip_long_history_study.py
"""
import datetime
import json
import math
import os
import statistics
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))

import spy_dip_bounce_study as p1  # noqa: E402
from aether import paths  # noqa: E402

DATA_FILE = os.path.join("external", "spx_20261221", "gspc_daily.json")
OOS = ("1953-01-02", "1999-10-29")
ERAS = (("1953-1969", "1953-01-01", "1969-12-31"), ("1970-1989", "1970-01-01", "1989-12-31"),
        ("1990-1999", "1990-01-01", "1999-10-29"))
EARLY = (("1928-1952", "1927-12-30", "1952-12-31"),)
POOLED = (("1953-on", "1953-01-01", "9999-12-31"),)
H = 10
T1_T, T2_T, T3_T = 2.0, 2.4, 2.4
Z_CUT = -2.0
VOL_WIN = 60


def era_of(day, eras):
    for name, a, z in eras:
        if a <= day <= z:
            return name
    return None


def vol_z(c, t, lookback=10, win=VOL_WIN):
    """10-session return over (stdev of the `win` daily returns ending `lookback` sessions before t) * sqrt(lookback)."""
    end = t - lookback
    if end - win < 0 or c[t - lookback] <= 0:
        return None
    r = [c[k] / c[k - 1] - 1 for k in range(end - win + 1, end + 1)]
    sd = statistics.pstdev(r)
    return None if sd <= 0 else (c[t] / c[t - lookback] - 1) / (sd * math.sqrt(lookback))


def events_by(cond, c, h=H):
    out, nxt = [], 0
    for t in range(VOL_WIN + 11, len(c) - h):
        if t >= nxt and cond(t):
            out.append(t)
            nxt = t + h
    return out


def drop_cond(c, drop=p1.DROP, lookback=p1.LOOKBACK):
    return lambda t: c[t - lookback] > 0 and c[t] / c[t - lookback] - 1 <= drop


def z_cond(c, cut=Z_CUT):
    def f(t):
        z = vol_z(c, t)
        return z is not None and z <= cut
    return f


def run(days, c, cond, eras, h=H):
    base = {}
    for t in range(len(c) - h):
        e = era_of(days[t], eras)
        if e:
            base.setdefault(e, []).append(p1.ret(c, t, h))
    base = {e: sum(v) / len(v) for e, v in base.items()}
    rows = []
    for t in events_by(cond, c, h):
        e = era_of(days[t], eras)
        if e is None:
            continue
        r = p1.ret(c, t, h)
        rows.append({"day": days[t], "era": e, "ret": r, "excess": r - base[e], "t": t})
    return {"pooled": p1.stats([r["excess"] for r in rows]),
            "eras": {n: p1.stats([r["excess"] for r in rows if r["era"] == n]) for n, _, _ in eras},
            "base": base, "rows": rows}


def passes(res, t_bar, eras=ERAS):
    p = res["pooled"]
    if p["t"] is None or p["t"] < t_bar:
        return False
    return all(res["eras"][n]["mean"] is not None and res["eras"][n]["mean"] > 0 for n, _, _ in eras)


def decide(t1: bool, t2: bool, t3: bool) -> dict:
    if t1 and t3:
        v, m = "CONFIRMED", "PROPOSE_DIP_3PCT_MARKER"
    elif t2 and not t1:
        v, m = "VOL_SCALED_ONLY", "PROPOSE_DIP_2SIGMA_MARKER"
    elif t1:
        v, m = "OOS_ONLY", "NONE"
    else:
        v, m = "NOT_CONFIRMED", "CLOSE_THE_IDEA"
    return {"verdict": v, "marker": m, "T1": t1, "T2": t2, "T3": t3}


def risk(days, c, rows, eras, h=H):
    """Next-h daily-return stdev after events vs every session of the same era, and the worst close inside h."""
    def sd_next(t):
        return statistics.pstdev([c[k] / c[k - 1] - 1 for k in range(t + 1, t + h + 1)]) * 100
    normal = {}
    for t in range(1, len(c) - h):
        e = era_of(days[t], eras)
        if e:
            normal.setdefault(e, []).append(sd_next(t))
    normal = {e: sum(v) / len(v) for e, v in normal.items()}
    ratios = [sd_next(r["t"]) / normal[r["era"]] for r in rows if normal.get(r["era"])]
    mae = [(min(c[r["t"] + 1:r["t"] + h + 1]) / c[r["t"]] - 1) * 100 for r in rows]
    return {"vol_ratio_mean": statistics.mean(ratios) if ratios else None,
            "vol_ratio_median": statistics.median(ratios) if ratios else None,
            "mae_median": p1.quantile(mae, 0.5), "mae_p10": p1.quantile(mae, 0.1),
            "share_lower": sum(r["ret"] < 0 for r in rows) / len(rows) if rows else None}


def slim(res):
    return {"pooled": res["pooled"], "eras": res["eras"], "base": res["base"]}


def main() -> int:
    with open(os.path.join(paths.data_dir(), DATA_FILE), encoding="utf-8") as f:
        rows = json.load(f)["rows"]
    days, c = [r[0] for r in rows], [r[1] for r in rows]
    t1 = run(days, c, drop_cond(c), ERAS)
    t2 = run(days, c, z_cond(c), ERAS)
    t3 = run(days, c, drop_cond(c), POOLED)
    sma = {}
    for t in range(199, len(c)):
        sma[t] = sum(c[t - 199:t + 1]) / 200
    fast = [r for r in t1["rows"] if c[r["t"]] / c[r["t"] - 3] - 1 <= p1.DROP]
    slow = [r for r in t1["rows"] if r not in fast]
    rep = p1._round({
        "rnd": "143 part 3", "run_at": datetime.datetime.now().isoformat(timespec="seconds"),
        "data": {"file": DATA_FILE, "first": days[0], "last": days[-1], "bars": len(c)},
        "decision": decide(passes(t1, T1_T), passes(t2, T2_T), passes(t3, T3_T, POOLED)),
        "T1_oos_3pct": slim(t1), "T2_oos_2sigma": slim(t2), "T3_pooled_1953_on": slim(t3),
        "reported": {
            "early_1928_1952": slim(run(days, c, drop_cond(c), EARLY)),
            "T1_h20": slim(run(days, c, drop_cond(c), ERAS, h=20)),
            "T1_h60": slim(run(days, c, drop_cond(c), ERAS, h=60)),
            "T1_fast": p1.stats([r["excess"] for r in fast]), "T1_slow": p1.stats([r["excess"] for r in slow]),
            "T1_above200": p1.stats([r["excess"] for r in t1["rows"] if r["t"] in sma and c[r["t"]] > sma[r["t"]]]),
            "T1_below200": p1.stats([r["excess"] for r in t1["rows"] if r["t"] in sma and c[r["t"]] <= sma[r["t"]]]),
            "T1_risk": risk(days, c, t1["rows"], ERAS), "T2_risk": risk(days, c, t2["rows"], ERAS),
            "T3_risk": risk(days, c, t3["rows"], POOLED),
        },
        "T1_events": [{k: r[k] for k in ("day", "ret", "excess")} for r in t1["rows"]],
    })
    sys.stdout.write(json.dumps({k: v for k, v in rep.items() if k != "T1_events"}, indent=1) + "\n")
    out = os.path.join(paths.data_dir(), f"spy_dip_long_history_study_{datetime.date.today().isoformat()}.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(rep, f, indent=1)
    sys.stdout.write(f"wrote {out}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
