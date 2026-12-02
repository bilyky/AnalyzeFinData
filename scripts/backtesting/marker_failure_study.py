"""
Marker failures: is there a condition the losing rubber-band days share? (R&D #139 step 1, owner 2026-12-02: "maybe we
can improve pattern by finding similarity when it didn't work", "run the failure study as part of #139").
Pre-registered 2026-12-02, before the first run.

THE MARKER (R&D #138, unchanged): the close that makes it exactly 3 red closes in a row (patterns.rubber_band_day),
on SPY and on QQQ; outcome = the next-day return minus the fund's mean next-day return over every session of the
same era (the four eras of #138). Prices split-adjusted from the cache.

CANDIDATE CONDITIONS (fixed now; each known at the event close, no look-ahead)
  below_200d   the close is under its 200-session mean
  deep_dd      the close is 15%+ under its 252-session high
  big_drop     the 3-day fall (close / close 3 sessions earlier - 1) is -3% or worse
  high_vol     20-session realized volatility (stdev of daily returns x sqrt 252) is 25% or more
  gap_day3     the 3rd red day opened 0.5%+ under the previous close
  friday       the 3rd red day is a Friday (the next session is after a weekend)
  earnings     the 3rd red day falls in an earnings season (Jan 15 - Feb 15, Apr 15 - May 15, Jul 15 - Aug 15,
               Oct 15 - Nov 15)
  Left out: FOMC weeks (no meeting calendar in the cache). Two conditions (below_200d, deep_dd) were seen in #138's
  report on the same data before this registration; that is disclosed, and step 3 below is what protects against it.

THE RULE
  1. Discover (1999-2015), per fund: for each condition, the "bad" side is the one with the lower mean outcome;
     d = mean(good side) - mean(bad side), Welch t, two-sided p. Holm correction over the 7 conditions per fund.
     SELECTED = Holm-adjusted p < 0.10 in at least one fund, with the bad side the same in both funds.
  2. Confirm (2016 on), per fund, for each SELECTED condition, the filter = skip the bad side:
       the good side's mean outcome is above all events' mean, AND Welch t (good vs bad) >= 1.28 (one-sided 10%),
       in BOTH funds; AND the filter keeps >= 40% of the events in each fund.
  3. Verdict: FILTER_FOUND (the confirmed conditions) or NONE. A found filter becomes a candidate rubber band v2
     that runs in shadow NEXT TO v1 (a new marker version with its own live record); v1 is not replaced by a backtest.

REPORTED, NOT JUDGED: every condition's split in both halves and both funds (n, means, t); the share of events kept.

NOT MEASURED / BIASES: one-day outcomes on two correlated funds (a condition's split is not independent across SPY and
QQQ); the earnings season is a calendar proxy, not real report dates; thresholds are round numbers fixed now.

Usage: AETHER_CACHE_DIR=<main>/Data AETHER_DATA_DIR=<main>/Data python scripts/backtesting/marker_failure_study.py
"""
import argparse
import datetime
import json
import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "monitoring"))

import position_watch as pw  # noqa: E402
import rubber_band_days_study as rb  # noqa: E402
from aether import paths, patterns  # noqa: E402

FUNDS = ("SPY", "QQQ")
DISCOVER = ("1999-01-01", "2015-12-31")
CONFIRM = ("2016-01-01", "9999-12-31")
HOLM_Q = 0.10
T_CONFIRM = 1.28
MIN_KEEP = 0.40
CONDITIONS = ("below_200d", "deep_dd", "big_drop", "high_vol", "gap_day3", "friday", "earnings")
EARN_WINDOWS = ((1, 15, 2, 15), (4, 15, 5, 15), (7, 15, 8, 15), (10, 15, 11, 15))


def _norm_sf(z: float) -> float:
    return 0.5 * math.erfc(z / math.sqrt(2))


def welch(a: list, b: list) -> dict:
    """mean(a) - mean(b), Welch t, two-sided p (normal approximation; n is in the hundreds)."""
    if len(a) < 2 or len(b) < 2:
        return {"d": None, "t": None, "p": None, "n_a": len(a), "n_b": len(b)}
    ma, mb = sum(a) / len(a), sum(b) / len(b)
    va = sum((x - ma) ** 2 for x in a) / (len(a) - 1)
    vb = sum((x - mb) ** 2 for x in b) / (len(b) - 1)
    se = math.sqrt(va / len(a) + vb / len(b))
    t = (ma - mb) / se if se > 0 else None
    return {"d": ma - mb, "t": t, "p": 2 * _norm_sf(abs(t)) if t is not None else None, "n_a": len(a), "n_b": len(b),
            "mean_a": ma, "mean_b": mb}


def holm(pvals: dict) -> dict:
    """Holm-adjusted p for each key."""
    items = sorted((p, k) for k, p in pvals.items() if p is not None)
    m, out, run = len(items), {}, 0.0
    for i, (p, k) in enumerate(items):
        run = max(run, min(1.0, (m - i) * p))
        out[k] = run
    return out


def in_earnings_season(day: str) -> bool:
    d = datetime.date.fromisoformat(day)
    for m1, d1, m2, d2 in EARN_WINDOWS:
        if datetime.date(d.year, m1, d1) <= d <= datetime.date(d.year, m2, d2):
            return True
    return False


def conditions_at(b: dict, i: int) -> dict:
    """Every candidate condition at bar i (uses bars up to i only)."""
    c, o, days = b["c"], b["o"], b["days"]
    sma = sum(c[i - 199:i + 1]) / 200 if i >= 199 else None
    hi = max(c[max(0, i - 251):i + 1])
    rets = [c[k] / c[k - 1] - 1 for k in range(max(1, i - 19), i + 1)]
    m = sum(rets) / len(rets)
    vol = math.sqrt(sum((r - m) ** 2 for r in rets) / (len(rets) - 1)) * math.sqrt(252) if len(rets) > 1 else None
    return {"below_200d": sma is not None and c[i] < sma,
            "deep_dd": c[i] <= hi * 0.85,
            "big_drop": i >= 3 and c[i] / c[i - 3] - 1 <= -0.03,
            "high_vol": vol is not None and vol >= 0.25,
            "gap_day3": o[i] <= c[i - 1] * 0.995,
            "friday": datetime.date.fromisoformat(days[i]).weekday() == 4,
            "earnings": in_earnings_season(days[i])}


def events(b: dict) -> list:
    """[(day, outcome, conditions)] for every rubber-band day with a next session, outcome vs the era's mean day."""
    c, days = b["c"], b["days"]
    base = {}
    for name, a, z in rb.ERAS:
        idx = [i for i, d in enumerate(days) if a <= d <= z and i + 1 < len(c)]
        if idx:
            base[name] = sum(c[i + 1] / c[i] - 1 for i in idx) / len(idx) * 100
    out = []
    for i in range(4, len(c) - 1):
        if patterns.rubber_band_day(c[max(0, i - 4):i + 1]):
            era = next(n for n, a, z in rb.ERAS if a <= days[i] <= z)
            out.append((days[i], (c[i + 1] / c[i] - 1) * 100 - base[era], conditions_at(b, i)))
    return out


def split(evs: list, cond: str) -> tuple:
    yes = [o for _d, o, cs in evs if cs[cond]]
    no = [o for _d, o, cs in evs if not cs[cond]]
    return yes, no


def decide(per_fund: dict) -> dict:
    """per_fund: {fund: {"discover": [events], "confirm": [events]}}. Returns selected, confirmed, verdict, details."""
    disc = {}
    for f, v in per_fund.items():
        rows = {}
        for cnd in CONDITIONS:
            yes, no = split(v["discover"], cnd)
            w = welch(yes, no)
            w["bad"] = None if w["d"] is None else ("yes" if w["d"] < 0 else "no")
            rows[cnd] = w
        adj = holm({k: r["p"] for k, r in rows.items()})
        for k in rows:
            rows[k]["p_holm"] = adj.get(k)
        disc[f] = rows
    selected = [c for c in CONDITIONS
                if any(disc[f][c]["p_holm"] is not None and disc[f][c]["p_holm"] < HOLM_Q for f in per_fund)
                and len({disc[f][c]["bad"] for f in per_fund}) == 1 and disc[next(iter(per_fund))][c]["bad"]]
    conf, confirmed = {}, []
    for c in CONDITIONS:
        conf[c] = {}
        for f, v in per_fund.items():
            yes, no = split(v["confirm"], c)
            bad = disc[f][c]["bad"]
            good, badl = (no, yes) if bad == "yes" else (yes, no)
            allm = [o for _d, o, _c in v["confirm"]]
            w = welch(good, badl)
            conf[c][f] = {**w, "good_mean": (sum(good) / len(good)) if good else None,
                          "all_mean": (sum(allm) / len(allm)) if allm else None,
                          "kept": len(good) / len(allm) if allm else 0.0}
        if c in selected and all(
                r["good_mean"] is not None and r["all_mean"] is not None and r["good_mean"] > r["all_mean"]
                and r["t"] is not None and r["t"] >= T_CONFIRM and r["kept"] >= MIN_KEEP for r in conf[c].values()):
            confirmed.append(c)
    return {"selected": selected, "confirmed": confirmed, "verdict": "FILTER_FOUND" if confirmed else "NONE",
            "discover": disc, "confirm": conf}


def _r(x):
    if isinstance(x, float):
        return round(x, 4)
    if isinstance(x, dict):
        return {k: _r(v) for k, v in x.items()}
    if isinstance(x, list):
        return [_r(v) for v in x]
    return x


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.strip().split("\n")[0])
    ap.parse_args(argv)
    per_fund = {}
    for f in FUNDS:
        with open(os.path.join(paths.ohlcv_dir(), f"{f}_daily.json"), encoding="utf-8") as fh:
            b = pw.bars_from_series(json.load(fh)["Time Series (Daily)"])
        evs = events(b)
        per_fund[f] = {"discover": [e for e in evs if DISCOVER[0] <= e[0] <= DISCOVER[1]],
                       "confirm": [e for e in evs if CONFIRM[0] <= e[0] <= CONFIRM[1]]}
    res = _r(decide(per_fund))
    res.update({"run_at": datetime.datetime.now().isoformat(timespec="seconds"),
                "events": {f: {k: len(v) for k, v in d.items()} for f, d in per_fund.items()}})
    sys.stdout.write(json.dumps({k: res[k] for k in ("verdict", "selected", "confirmed", "events")}, indent=1) + "\n")
    for c in CONDITIONS:
        d = " | ".join(f"{f}: bad={res['discover'][f][c]['bad']} d {res['discover'][f][c]['d']} t {res['discover'][f][c]['t']} "
                       f"pHolm {res['discover'][f][c]['p_holm']}" for f in FUNDS)
        k = " | ".join(f"{f}: t {res['confirm'][c][f]['t']} good {res['confirm'][c][f]['good_mean']} all "
                       f"{res['confirm'][c][f]['all_mean']} kept {res['confirm'][c][f]['kept']}" for f in FUNDS)
        sys.stdout.write(f"{c:11s} DISC {d}\n{'':11s} CONF {k}\n")
    out = os.path.join(paths.data_dir(), f"marker_failure_study_{datetime.date.today().isoformat()}.json")
    with open(out, "w", encoding="utf-8") as fh:
        json.dump(res, fh, indent=1)
    sys.stdout.write(f"wrote {out}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
