"""
Recent record per stock: is a signal working for THIS stock RIGHT NOW? (R&D #141, owner 2026-12-13.)
Pre-registered 2026-12-15, pushed before the first run.

WHY
  Every earlier study asked whether a pattern holds for all stocks (#60, #82, #85) or for one stock in every
  era (#127: discover 2004-2019, confirm 2020 on). A signal that works for one stock for a few months is
  invisible to both. The owner (2026-12-13): "it could be one stock specific at specific time". A newsletter
  (TradeSmith, 2026-12-13) ranks stocks by how often its forecasts for THAT stock hit lately.
  So this tests one PROCEDURE, not thousands of patterns: "take a signal on a stock only when it has worked
  for that stock recently". One rule, walk-forward, so the many-tests problem of #127 does not apply.

SIGNALS (price only, split-adjusted, placeholder bars dropped: position_watch.bars_from_series)
  gap_up / gap_down / rsi_bull / rsi_bear   per_stock_patterns_study.raw_events (#127, unchanged)
  red3     the close fell 3 sessions in a row (close t < t-1 < t-2 < t-3), first session of such a run
  high52   close t is the highest close of the last 252 sessions, and no high52 event in the previous 20
  Entry at the close of session t (the signal is known by then). Events of one (stock, signal) are thinned
  to >= H sessions apart (per_stock_patterns_study.thinned), so one stock's outcomes do not overlap.

OUTCOME of an event (no look-ahead anywhere)
  x_H(t)  = stock return close t -> close t+H minus SPY's, in % (per_stock_patterns_study.excess_series).
  base(t) = the mean x_H(u) over the BASE_WIN (252) sessions u in [t-H-251, t-H]: all known at t. Needs
            >= BASE_WIN / 2 values. This is the stock's own recent normal, so plain stock momentum does not
            count as a signal edge.
  edge(t) = x_H(t) - base(t).

RECORD of an event at t (what a trader knows at t)
  prior = the same stock's same-signal events i with t_i >= t - LOOKBACK (252 sessions) and t_i + H <= t
          (the outcome is complete by t). n = len(prior), hit = share of prior edges > 0.
  RATED = n >= MIN_PRIOR (3).  HOT = rated and hit >= 0.60.  COLD = rated and hit <= 0.40.

PRIMARY (fixed before the first run): H = 20.
  Month m = the calendar month of the entry day. d_m = mean edge of HOT events - mean edge of all RATED events
  in m (the same signals with the filter off), for months with >= MIN_HOT_MONTH (5) HOT events.
  Statistic: mean of d_m, Newey-West t with lag 1 (a 20-session outcome entered late in m overlaps m+1).
  Placebo: shuffle the HOT labels among the RATED events of the same (month, signal), keeping the count,
  PLACEBO_N (200) times with seed 141; p = share of placebo means at least as far from 0 in the observed
  direction.

DECISION RULE (one verdict, decided only on the primary)
  RECORD_PREDICTS  months >= MIN_MONTHS (60), t >= 1.96, d_m mean > 0 in BOTH halves (entry < 2016-01-01
                   and >= 2016-01-01), placebo p < 0.05. -> propose a "recent record" filter (its own PR,
                   run through the portfolio backtest and the risk rules first).
  RECORD_REVERSES  the same with t <= -1.96 and both halves < 0: a recent hot streak is followed by a worse
                   edge (mean reversion) -> propose the inverse (avoid / trim), again as its own PR.
  INCONCLUSIVE     anything else -> nothing is wired.

CORRECTION 2026-12-15, AFTER THE FIRST RUN (disclosed; the rule above is otherwise unchanged)
  First run (pushed 788f900, as registered): RECORD_REVERSES, HOT - rated -0.72 points, t -8.63, both halves
  negative, placebo p 0.00. It was an artifact of the outcome. base(t) averages x_H over [t-H-251, t-H], the
  same sessions that hold the earlier events whose good outcomes made the record HOT, so a HOT record lifts
  the base and lowers edge(t) even when the next 20 sessions are noise.
  recent_record_diagnostic.py (written after the run) kept the events and labels and changed only the
  evaluated outcome: raw x_H(t) gave -0.002 points (t -0.02); the base alone differed by +0.72 (t +22.7).
  Fix for every run from now on: the RECORD still uses edge (that is what "it worked for this stock" means),
  but the EVALUATED outcome is raw x_H(t) = stock minus SPY over (t, t+H], which shares nothing with the
  record. Months still compare HOT with all rated events of the same month, so the market move cancels.

REPORTED, NOT JUDGED
  HOT - COLD ("invert, always invert", owner 2026-12-01); each signal on its own; H = 5 with the primary rule;
  variants at H = 20: LOOKBACK 126 and 504, a mean rule (rated and mean prior edge > 0), and an adaptive
  window (river.drift.ADWIN fed the prior edges in the order their outcomes became known; HOT = window
  width >= 3 and window mean > 0). Hansen's SPA test (arch) over the H = 20 variants against the filter-off
  benchmark says whether the best variant is better than luck. The variants can't change the verdict.

NOT MEASURED / BIASES
  Today's symbol list (survivorship; the trailing base removes the stock's drift, not the selection);
  close-to-close entry, no costs (the filter changes WHICH trades, so costs mostly cancel, but HOT stocks may
  trade more); stock minus SPY is not beta-adjusted; price-only bars (an ex-dividend day is a loss); events of
  different stocks on the same day share the market move (hence the monthly t). Earnings, month and weekday
  patterns are left out: too few events per stock in a 12-month look-back.

Usage (from a worktree, reading the real caches; writes only Data/recent_record_<date>.json):
    AETHER_CACHE_DIR=<main>/Data AETHER_DATA_DIR=<main>/Data python scripts/backtesting/recent_record_study.py
"""
import argparse
import datetime
import glob
import json
import multiprocessing
import os
import random
import sys

import numpy as np
from arch.bootstrap import SPA
from river import drift

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "monitoring"))

import insider_buy_study as ibs  # noqa: E402
import per_stock_patterns_study as pps  # noqa: E402
import position_watch as pw  # noqa: E402
from aether import instruments, paths  # noqa: E402

SIGNALS = ("gap_up", "gap_down", "rsi_bull", "rsi_bear", "red3", "high52")
H = 20
H_ALT = 5
LOOKBACK = 252
LOOKBACK_ALT = (126, 504)
BASE_WIN = 252
MIN_PRIOR = 3
HOT_HIT = 0.60
COLD_HIT = 0.40
HIGH52_GAP = 20
MIN_HOT_MONTH = 5
MIN_MONTHS = 60
NW_LAG = 1
T_CRIT = 1.96
SPLIT = "2016-01-01"
START = "2005-01-01"
PLACEBO_N = 200
PLACEBO_P = 0.05
SEED = 141
OUT = "out"                 # the evaluated outcome: raw x_H(t) (see CORRECTION in the docstring)


# ---------- events ----------

def extra_events(c: list) -> dict:
    """red3 and high52 entry indices from closes."""
    red3, high52 = [], []
    last_high = -10**9
    for t in range(3, len(c)):
        down = c[t] < c[t - 1] < c[t - 2] < c[t - 3]
        if down and not (t >= 4 and c[t - 1] < c[t - 2] < c[t - 3] < c[t - 4]):
            red3.append(t)
        if t >= 251 and c[t] >= max(c[t - 251:t + 1]) and t - last_high > HIGH52_GAP:
            high52.append(t)
        if t >= 251 and c[t] >= max(c[t - 251:t + 1]):
            last_high = t
    return {"red3": red3, "high52": high52}


def trailing_base(x: list, h: int, win: int = BASE_WIN) -> list:
    """base[t] = mean of x[u], u in [t-h-win+1, t-h], over non-None values; None if fewer than win/2."""
    n = len(x)
    vals = np.array([v if v is not None else 0.0 for v in x], dtype=float)
    ok = np.array([v is not None for v in x], dtype=float)
    cs, cn = np.concatenate([[0.0], np.cumsum(vals)]), np.concatenate([[0.0], np.cumsum(ok)])
    out = [None] * n
    for t in range(n):
        hi = t - h
        lo = hi - win + 1
        if lo < 0:
            continue
        cnt = cn[hi + 1] - cn[lo]
        if cnt >= win / 2:
            out[t] = float((cs[hi + 1] - cs[lo]) / cnt)
    return out


def event_rows(days: list, events: dict, x: list, base: list, h: int, start: str = START) -> list:
    """One row per thinned event with a complete outcome and a base: {sig, t, day, edge}."""
    rows = []
    for sig in SIGNALS:
        for t in pps.thinned(events.get(sig, []), h):
            if t + h >= len(days) or x[t] is None or base[t] is None:
                continue
            if days[t] < start:
                continue
            rows.append({"sig": sig, "t": t, "day": days[t], "edge": x[t] - base[t], OUT: x[t]})
    return rows


# ---------- records (what is known at t) ----------

def prior_edges(rows: list, i: int, h: int, lookback: int) -> list:
    """Edges of earlier rows of the same signal whose outcome is complete at rows[i]['t'] and that started
    within the look-back. rows: one stock, sorted by t."""
    t, sig = rows[i]["t"], rows[i]["sig"]
    return [r["edge"] for r in rows[:i] if r["sig"] == sig and r["t"] + h <= t and r["t"] >= t - lookback]


def classify(prior: list, rule: str = "hit") -> str | None:
    """HOT / COLD / MID for a rated record, None when unrated (fewer than MIN_PRIOR prior edges)."""
    if len(prior) < MIN_PRIOR:
        return None
    if rule == "mean":
        return "HOT" if sum(prior) / len(prior) > 0 else "COLD"
    hit = sum(e > 0 for e in prior) / len(prior)
    if hit >= HOT_HIT:
        return "HOT"
    if hit <= COLD_HIT:
        return "COLD"
    return "MID"


def adwin_labels(rows: list, h: int) -> list:
    """ADWIN variant: per signal, feed each prior edge once its outcome is complete; label at each event."""
    out = [None] * len(rows)
    by_sig: dict = {}
    for i, r in enumerate(rows):
        by_sig.setdefault(r["sig"], []).append(i)
    for idx in by_sig.values():
        det, fed = drift.ADWIN(), 0
        for k, i in enumerate(idx):
            t = rows[i]["t"]
            while fed < k and rows[idx[fed]]["t"] + h <= t:
                det.update(rows[idx[fed]]["edge"])
                fed += 1
            if det.width >= MIN_PRIOR:
                out[i] = "HOT" if det.estimation > 0 else "COLD"
    return out


def label_rows(rows: list, h: int) -> None:
    """Adds the primary label and the variant labels to each row (in place; rows of one stock, sorted)."""
    ad = adwin_labels(rows, h)
    for i, r in enumerate(rows):
        r["lab"] = classify(prior_edges(rows, i, h, LOOKBACK))
        r["lab_mean"] = classify(prior_edges(rows, i, h, LOOKBACK), "mean")
        for lb in LOOKBACK_ALT:
            r[f"lab_{lb}"] = classify(prior_edges(rows, i, h, lb))
        r["lab_adwin"] = ad[i]


# ---------- statistics and the verdict ----------

def monthly_diff(rows: list, key: str = "lab", group: str = "HOT", base_group: str = "RATED") -> dict:
    """{month: d_m} with d_m = mean edge of `group` - mean edge of `base_group` (RATED = any label, or COLD),
    for months with >= MIN_HOT_MONTH events in `group`."""
    by_m: dict = {}
    for r in rows:
        lab = r.get(key)
        if lab is None:
            continue
        m = by_m.setdefault(r["day"][:7], {"g": [], "b": []})
        if lab == group:
            m["g"].append(r[OUT])
        if base_group == "RATED" or lab == base_group:
            m["b"].append(r[OUT])
    out = {}
    for mo, v in sorted(by_m.items()):
        if len(v["g"]) >= MIN_HOT_MONTH and v["b"]:
            out[mo] = sum(v["g"]) / len(v["g"]) - sum(v["b"]) / len(v["b"])
    return out


def summarize(diffs: dict) -> dict:
    xs = [diffs[m] for m in sorted(diffs)]
    first = [diffs[m] for m in sorted(diffs) if m < SPLIT[:7]]
    second = [diffs[m] for m in sorted(diffs) if m >= SPLIT[:7]]
    mean = (lambda v: sum(v) / len(v) if v else None)
    return {"months": len(xs), "mean": mean(xs), "t": ibs.nw_t(xs, NW_LAG) if len(xs) >= 3 else None,
            "mean_first": mean(first), "mean_second": mean(second),
            "months_first": len(first), "months_second": len(second)}


def placebo_p(rows: list, observed: float, n: int = PLACEBO_N, seed: int = SEED, key: str = "lab") -> float:
    """Shuffle the HOT labels among rated events of the same (month, signal); share of placebo means at least
    as far from 0 as the observed one, in its direction."""
    rng = random.Random(seed)
    months: dict = {}
    for r in rows:
        if r.get(key) is not None:
            cell = months.setdefault(r["day"][:7], {}).setdefault(r["sig"], {"e": [], "k": 0})
            cell["e"].append(r[OUT])
            cell["k"] += r[key] == "HOT"
    # the HOT count per month is fixed by the shuffle, so the same months qualify as in monthly_diff
    plan = []
    for _mo, cells in sorted(months.items()):
        k_tot = sum(c["k"] for c in cells.values())
        if k_tot >= MIN_HOT_MONTH:
            all_e = [e for c in cells.values() for e in c["e"]]
            plan.append((sum(all_e) / len(all_e), k_tot, [(c["e"], c["k"]) for c in cells.values() if c["k"]]))
    if not plan:
        return 1.0
    hits = 0
    for _ in range(n):
        ds = [sum(sum(rng.sample(e, k)) for e, k in cells) / k_tot - base for base, k_tot, cells in plan]
        m = sum(ds) / len(ds)
        if (observed >= 0 and m >= observed) or (observed < 0 and m <= observed):
            hits += 1
    return hits / n


def verdict(s: dict, p: float | None) -> str:
    """The pre-registered rule, on the primary summary s and its placebo p."""
    if s["months"] < MIN_MONTHS or s["t"] is None or s["mean_first"] is None or s["mean_second"] is None or p is None:
        return "INCONCLUSIVE"
    if s["t"] >= T_CRIT and s["mean"] > 0 and s["mean_first"] > 0 and s["mean_second"] > 0 and p < PLACEBO_P:
        return "RECORD_PREDICTS"
    if s["t"] <= -T_CRIT and s["mean"] < 0 and s["mean_first"] < 0 and s["mean_second"] < 0 and p < PLACEBO_P:
        return "RECORD_REVERSES"
    return "INCONCLUSIVE"


def spa_pvalues(rows: list, keys: list) -> dict:
    """Hansen SPA: each variant's monthly HOT mean edge vs the filter-off (rated) monthly mean edge."""
    by_m: dict = {}
    for r in rows:
        by_m.setdefault(r["day"][:7], []).append(r)
    rated = {mo: [r[OUT] for r in rs if r.get("lab") is not None] for mo, rs in by_m.items()}
    months = sorted(mo for mo in by_m if rated[mo])
    bench = [sum(rated[mo]) / len(rated[mo]) for mo in months]
    models = []
    for k in keys:
        col = []
        for mo, b in zip(months, bench, strict=True):
            hot = [r[OUT] for r in by_m[mo] if r.get(k) == "HOT"]
            col.append(sum(hot) / len(hot) if len(hot) >= MIN_HOT_MONTH else b)
        models.append(col)
    spa = SPA(-np.array(bench), -np.array(models).T, reps=1000, seed=SEED)
    spa.compute()
    return {k: round(float(v), 4) for k, v in spa.pvalues.items()}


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
    ev.update(extra_events(b["c"]))
    out = {}
    for h in (H, H_ALT):
        x = pps.excess_series(b, spy, h)
        rows = event_rows(b["days"], ev, x, trailing_base(x, h), h)
        label_rows(rows, h)
        out[h] = [{"sym": sym, **{k: v for k, v in r.items() if k != "t"}} for r in rows]
    return sym, out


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
    symbols = [s for s in symbols if s != "SPY" and not instruments.is_excluded(s)]
    if a.max_symbols:
        symbols = symbols[:a.max_symbols]
    with multiprocessing.Pool(a.workers) as pool:
        per_sym = {s: d for s, d in pool.imap_unordered(symbol_job, [(s, ohlcv_dir, spy) for s in symbols], chunksize=2) if d}
    rows = {h: [r for d in per_sym.values() for r in d[h]] for h in (H, H_ALT)}
    prim = rows[H]
    s = summarize(monthly_diff(prim))
    p = placebo_p(prim, s["mean"]) if s["mean"] is not None else None
    v = verdict(s, p)
    var_keys = ["lab", "lab_mean", *(f"lab_{lb}" for lb in LOOKBACK_ALT), "lab_adwin"]
    rep = {
        "run_at": datetime.datetime.now().isoformat(timespec="seconds"), "as_of": spy["days"][-1],
        "symbols": len(per_sym), "smoke_test": bool(a.max_symbols),
        "rule": {"H": H, "lookback": LOOKBACK, "base_win": BASE_WIN, "min_prior": MIN_PRIOR, "hot_hit": HOT_HIT,
                 "cold_hit": COLD_HIT, "min_hot_month": MIN_HOT_MONTH, "min_months": MIN_MONTHS, "nw_lag": NW_LAG,
                 "split": SPLIT, "start": START, "placebo_n": PLACEBO_N, "seed": SEED},
        "events": {"all": len(prim), "rated": sum(r["lab"] is not None for r in prim),
                   "hot": sum(r["lab"] == "HOT" for r in prim), "cold": sum(r["lab"] == "COLD" for r in prim)},
        "primary": _r(s), "placebo_p": p, "verdict": v,
        "reported": {
            "hot_minus_cold": _r(summarize(monthly_diff(prim, base_group="COLD"))),
            "by_signal": {sig: _r(summarize(monthly_diff([r for r in prim if r["sig"] == sig]))) for sig in SIGNALS},
            "h5_primary_rule": _r(summarize(monthly_diff(rows[H_ALT]))),
            "variants_h20": {k: _r(summarize(monthly_diff(prim, key=k))) for k in var_keys},
            "spa_h20": spa_pvalues(prim, var_keys) if prim else None,
        },
    }
    sys.stdout.write(json.dumps({k: rep[k] for k in ("as_of", "symbols", "events", "primary", "placebo_p", "verdict")},
                                indent=1, default=str) + "\n")
    if a.max_symbols:
        return 0
    out = os.path.join(paths.data_dir(), f"recent_record_{datetime.date.today().isoformat()}.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(rep, f, indent=1, default=str)
    sys.stdout.write(f"wrote {out}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
