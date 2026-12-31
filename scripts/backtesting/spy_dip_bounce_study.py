"""
SPY after a 3% two-week dip (R&D #143, owner 2026-12-15: "yes" to testing the SPY part before a "Dip 3%" marker).
Pre-registered 2026-12-15, before the first run of this script.

Why: R&D #142 (dip beta) passed its rule, but its audit showed about 80% of the high-beta tilt was beta times SPY's
own move, and SPY's next 10 sessions after a dip averaged +0.84% vs +0.34% on its control dates. That SPY figure was
seen before this test was written (disclosed), so SPY is not a blind sample here; QQQ (never looked at for this
question) is the confirmation, as in R&D #138 Part 3. Price-only, split-adjusted closes from the cache (1999-11 on).

ERAS (fixed, R&D #138's): 1999-2006, 2007-2014, 2015-2022, 2023 on.

PART 1 - SPY
  Event: a close t where close(t) / close(t-10) - 1 <= -3% (the R&D #142 event); the next event only 10 sessions
  later (events don't overlap). Buy at that close, sell at the close 10 sessions later (H = 10; the marker records at
  the signal close, as the Rubber band marker does).
  Outcome: the 10-session return minus SPY's mean 10-session return over every session of the same era (the
  same-period base). Mean, t (plain; the outcomes don't overlap).
  PASS: pooled t >= 2.4 (R&D #138's bar), the mean above 0 in ALL four eras, and the gross mean (before the base)
  above COST_RT (0.10% round trip) in 2015-2022 AND in 2023 on. Verdict: BOUNCE, else NO_BOUNCE.

PART 2 - QQQ (the confirmation): Part 1's rule unchanged, on QQQ's own closes (QQQ's own 3% dip; correlated with SPY,
  so a second sample, not independent evidence). CONFIRMED if it passes Part 1's test, else NOT_CONFIRMED.
  Reported, not judged: IWM, RSP (RSP's bars start 2003-04).

Decision: the "Dip 3%" marker goes into the markers registry in shadow (record only, no orders, no score) only if
Part 1 is BOUNCE and Part 2 is CONFIRMED; with BOUNCE alone it waits; NO_BOUNCE drops it.

Reported, not judged (SPY): drops of -2% and -5%; holds of 5 and 20 sessions; SPY above / below its 200-day mean;
events in a deep drawdown (close 15%+ under its 252-session high) vs the rest; the share of events where the 10-session
return was below 0; the worst outcomes; the max adverse move (the lowest close in the 10 sessions vs the entry close),
median and 90th percentile, for sizing a stop.

NOT MEASURED / BIASES: close-to-close fills; price-only (no dividends); one index family; the -3% / 10-session event
came out of the R&D #142 exploration on 2023-26 data (disclosed).

Usage (from a worktree, reading the real cache; writes Data/spy_dip_bounce_study_<date>.json):
    AETHER_CACHE_DIR=<main>/Data AETHER_DATA_DIR=<main>/Data python scripts/backtesting/spy_dip_bounce_study.py
"""
import datetime
import json
import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "monitoring"))

import position_watch as pw  # noqa: E402
from aether import paths  # noqa: E402

DROP = -0.03
LOOKBACK = 10
H = 10
T_PASS = 2.4
COST_RT = 0.10
ERAS = (("1999-2006", "1999-01-01", "2006-12-31"), ("2007-2014", "2007-01-01", "2014-12-31"),
        ("2015-2022", "2015-01-01", "2022-12-31"), ("2023-on", "2023-01-01", "9999-12-31"))
RECENT = ("2015-2022", "2023-on")
DEEP = 0.15
HIGH_WIN = 252
JUDGED = ("SPY", "QQQ")
REPORTED = ("IWM", "RSP")


def stats(xs: list) -> dict:
    n = len(xs)
    if n < 2:
        return {"n": n, "mean": xs[0] if xs else None, "t": None, "hit": None}
    m = sum(xs) / n
    sd = math.sqrt(sum((x - m) ** 2 for x in xs) / (n - 1))
    return {"n": n, "mean": m, "t": m / (sd / math.sqrt(n)) if sd > 0 else None, "hit": sum(x > 0 for x in xs) / n}


def quantile(xs: list, q: float):
    s = sorted(xs)
    return s[min(int(q * len(s)), len(s) - 1)] if s else None


def find_events(c: list, drop: float = DROP, lookback: int = LOOKBACK, h: int = H) -> list:
    """Bars t with c[t]/c[t-lookback]-1 <= drop, the next one only h bars later, the exit inside the data."""
    out, nxt = [], 0
    for t in range(lookback, len(c) - h):
        if t >= nxt and c[t - lookback] > 0 and c[t] / c[t - lookback] - 1 <= drop:
            out.append(t)
            nxt = t + h
    return out


def ret(c: list, t: int, h: int) -> float:
    return (c[t + h] / c[t] - 1) * 100


def era_of(day: str):
    for name, a, z in ERAS:
        if a <= day <= z:
            return name
    return None


def era_base(days: list, c: list, h: int) -> dict:
    """Mean h-session return over every session of each era (the exit may fall in the next era)."""
    acc = {}
    for t in range(len(c) - h):
        e = era_of(days[t])
        if e:
            acc.setdefault(e, []).append(ret(c, t, h))
    return {e: sum(v) / len(v) for e, v in acc.items()}


def run(days: list, c: list, drop: float = DROP, h: int = H) -> dict:
    base = era_base(days, c, h)
    rows = []
    for t in find_events(c, drop, LOOKBACK, h):
        e = era_of(days[t])
        if e is None:
            continue
        r = ret(c, t, h)
        hi = max(c[max(0, t - HIGH_WIN + 1):t + 1])
        sma200 = sum(c[t - 199:t + 1]) / 200 if t >= 199 else None
        rows.append({"day": days[t], "era": e, "ret": r, "excess": r - base[e],
                     "mae": (min(c[t + 1:t + h + 1]) / c[t] - 1) * 100,
                     "deep": c[t] <= hi * (1 - DEEP), "above200": None if sma200 is None else c[t] > sma200})
    ex = [r["excess"] for r in rows]
    eras = {name: stats([r["excess"] for r in rows if r["era"] == name]) for name, _, _ in ERAS}
    gross = {name: stats([r["ret"] for r in rows if r["era"] == name]) for name, _, _ in ERAS}
    return {"pooled": stats(ex), "eras": eras, "gross": gross, "base": base, "rows": rows}


def passes(res: dict) -> bool:
    p = res["pooled"]
    if p["t"] is None or p["t"] < T_PASS:
        return False
    if any(res["eras"][name]["mean"] is None or res["eras"][name]["mean"] <= 0 for name, _, _ in ERAS):
        return False
    return all(res["gross"][e]["mean"] is not None and res["gross"][e]["mean"] > COST_RT for e in RECENT)


def decide(spy: dict, qqq: dict) -> dict:
    p1 = "BOUNCE" if passes(spy) else "NO_BOUNCE"
    p2 = "CONFIRMED" if passes(qqq) else "NOT_CONFIRMED"
    marker = "ADD_IN_SHADOW" if (p1, p2) == ("BOUNCE", "CONFIRMED") else ("WAIT" if p1 == "BOUNCE" else "DROP")
    return {"spy": p1, "qqq": p2, "marker": marker}


def described(res: dict) -> dict:
    rows = res["rows"]
    mae = [r["mae"] for r in rows]
    worst = sorted(rows, key=lambda r: r["ret"])[:5]
    return {"share_below_0": None if not rows else sum(r["ret"] < 0 for r in rows) / len(rows),
            "worst": [(r["day"], r["ret"]) for r in worst],
            "mae_median": quantile(mae, 0.5), "mae_p10": quantile(mae, 0.1),
            "deep": stats([r["excess"] for r in rows if r["deep"]]),
            "not_deep": stats([r["excess"] for r in rows if not r["deep"]]),
            "above200": stats([r["excess"] for r in rows if r["above200"] is True]),
            "below200": stats([r["excess"] for r in rows if r["above200"] is False])}


def _round(x):
    if isinstance(x, float):
        return round(x, 3)
    if isinstance(x, dict):
        return {k: _round(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [_round(v) for v in x]
    return x


def load(sym: str):
    with open(os.path.join(paths.ohlcv_dir(), f"{sym}_daily.json"), encoding="utf-8") as f:
        b = pw.bars_from_series(json.load(f)["Time Series (Daily)"])
    return b["days"], b["c"]


def slim(res: dict) -> dict:
    return {k: v for k, v in res.items() if k != "rows"}


def main() -> int:
    series = {s: load(s) for s in (*JUDGED, *REPORTED)}
    res = {s: run(*series[s]) for s in series}
    d, c = series["SPY"]
    rep = _round({
        "rnd": 143, "run_at": datetime.datetime.now().isoformat(timespec="seconds"),
        "bars": {s: [v[0][0], v[0][-1]] for s, v in series.items()},
        "verdict": decide(res["SPY"], res["QQQ"]),
        "by_symbol": {s: {**slim(r), "pass": passes(r)} for s, r in res.items()},
        "spy_described": described(res["SPY"]),
        "spy_events": [{k: r[k] for k in ("day", "ret", "excess", "mae")} for r in res["SPY"]["rows"]],
        "spy_reported": {"drop_-2%": slim(run(d, c, drop=-0.02)), "drop_-5%": slim(run(d, c, drop=-0.05)),
                         "h5": slim(run(d, c, h=5)), "h20": slim(run(d, c, h=20))},
    })
    sys.stdout.write(json.dumps({k: rep[k] for k in ("verdict", "bars", "by_symbol", "spy_described", "spy_reported")},
                                indent=1) + "\n")
    out = os.path.join(paths.data_dir(), f"spy_dip_bounce_study_{datetime.date.today().isoformat()}.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(rep, f, indent=1)
    sys.stdout.write(f"wrote {out}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
