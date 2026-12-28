"""
R&D #141 robustness checks, written 2026-12-15 AFTER the corrected result (INCONCLUSIVE). Not judged; they
test the test. The owner asked "are you sure in your test?".

  1 distribution   raw 20-session outcome: mean, median, 1% / 99%, extremes (run-study: check it first).
                   HOT minus rated again with outcomes winsorized at 1 / 99%, and as a hit rate (share > 0).
  2 raw record     the record judged the TradeSmith way: a prior event "worked" if it beat SPY (raw x > 0),
                   not if it beat the stock's own trailing normal.
  3 power          the primary's standard error, and the smallest effect it would call (|t| >= 1.96).
  4 positive ctrl  add +delta points to the raw outcome of HOT events only, then the study's own
                   summarize + placebo + verdict. It must say RECORD_PREDICTS at a realistic delta.
  5 serial = parallel  the first 25 symbols, in a pool and one by one: identical rows.
  The raw record counts sessions on the union of all trading days (symbol_job drops the per-stock index);
  a stock trades on market days, so this matches its own sessions except around dropped placeholder bars.

Usage: AETHER_CACHE_DIR=<main>/Data AETHER_DATA_DIR=<main>/Data python scripts/backtesting/recent_record_robustness.py
"""
import datetime
import glob
import json
import multiprocessing
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "monitoring"))

import position_watch as pw  # noqa: E402
import recent_record_study as rr  # noqa: E402
from aether import instruments, paths  # noqa: E402

DELTAS = (0.10, 0.25, 0.50)


def raw_record_labels(rows: list) -> None:
    """Primary-rule labels from a record of raw outcomes (beat SPY), per stock and signal, in place."""
    by_sym: dict = {}
    for r in rows:
        by_sym.setdefault(r["sym"], []).append(r)
    for rs in by_sym.values():
        rs.sort(key=lambda r: r["t"])
        tmp = [{"sig": r["sig"], "t": r["t"], "edge": r["out"]} for r in rs]
        for i, r in enumerate(rs):
            r["lab_raw"] = rr.classify(rr.prior_edges(tmp, i, rr.H, rr.LOOKBACK))


def job(args):
    sym, ohlcv_dir, spy = args
    s, out = rr.symbol_job((sym, ohlcv_dir, spy))
    return s, out


def pct(xs: list, q: float) -> float:
    xs = sorted(xs)
    return xs[min(len(xs) - 1, max(0, int(q * (len(xs) - 1))))]


def main() -> int:
    ohlcv_dir = paths.ohlcv_dir()
    with open(os.path.join(ohlcv_dir, "SPY_daily.json"), encoding="utf-8") as f:
        spy = pw.bars_from_series(json.load(f)["Time Series (Daily)"])
    symbols = sorted(os.path.basename(p)[:-len("_daily.json")] for p in glob.glob(os.path.join(ohlcv_dir, "*_daily.json")))
    symbols = [s for s in symbols if s != "SPY" and not instruments.is_excluded(s)]
    rep = {"run_at": datetime.datetime.now().isoformat(timespec="seconds"), "as_of": spy["days"][-1]}

    # 5 serial = parallel
    head = symbols[:25]
    with multiprocessing.Pool(max(1, (os.cpu_count() or 2) - 1)) as pool:
        par = dict(pool.imap_unordered(job, [(s, ohlcv_dir, spy) for s in head], chunksize=2))
    ser = dict(job((s, ohlcv_dir, spy)) for s in head)
    rep["serial_equals_parallel"] = {"symbols": len(head), "equal": par == ser}

    with multiprocessing.Pool(max(1, (os.cpu_count() or 2) - 1)) as pool:
        per = {s: d for s, d in pool.imap_unordered(job, [(s, ohlcv_dir, spy) for s in symbols], chunksize=2) if d}
    rows = []
    for s, d in per.items():
        # symbol_job drops t; rebuild a per-stock order key from the day (sessions are unique per stock)
        for r in d[rr.H]:
            rows.append(dict(r))
    days = sorted({r["day"] for r in rows})
    dix = {d: i for i, d in enumerate(days)}
    for r in rows:
        r["t"] = dix[r["day"]]        # a global session index: same order per stock; gaps don't matter at H
    rated = [r for r in rows if r["lab"] is not None]

    # 1 distribution
    xs = [r["out"] for r in rows]
    lo, hi = pct(xs, 0.01), pct(xs, 0.99)
    rep["distribution"] = {"n": len(xs), "mean": sum(xs) / len(xs), "median": pct(xs, 0.5), "p01": lo, "p99": hi,
                           "min": min(xs), "max": max(xs), "abs_over_100": sum(abs(x) > 100 for x in xs)}
    wins = [{**r, "out": min(max(r["out"], lo), hi)} for r in rows]
    rep["winsorized_1_99"] = rr.summarize(rr.monthly_diff(wins))
    hits = [{**r, "out": 100.0 if r["out"] > 0 else 0.0} for r in rows]
    rep["hit_rate_points"] = rr.summarize(rr.monthly_diff(hits))
    rep["hit_rate_overall"] = {"hot": sum(r["out"] > 0 for r in rated if r["lab"] == "HOT") / max(1, sum(r["lab"] == "HOT" for r in rated)),
                               "rated": sum(r["out"] > 0 for r in rated) / max(1, len(rated))}

    # 2 raw record
    raw_record_labels(rows)
    s2 = rr.summarize(rr.monthly_diff(rows, key="lab_raw"))
    rep["raw_record"] = {**s2, "rated": sum(r["lab_raw"] is not None for r in rows),
                         "hot": sum(r["lab_raw"] == "HOT" for r in rows)}

    # 3 power
    s = rr.summarize(rr.monthly_diff(rows))
    se = abs(s["mean"] / s["t"]) if s["t"] else None
    rep["power"] = {"mean": s["mean"], "t": s["t"], "se": se, "detectable_at_t196": 1.96 * se if se else None}

    # 4 positive control
    pc = {}
    for dlt in DELTAS:
        planted = [{**r, "out": r["out"] + (dlt if r["lab"] == "HOT" else 0.0)} for r in rows]
        sp = rr.summarize(rr.monthly_diff(planted))
        p = rr.placebo_p(planted, sp["mean"], n=100)
        pc[str(dlt)] = {"mean": sp["mean"], "t": sp["t"], "placebo_p": p, "verdict": rr.verdict(sp, p)}
    rep["positive_control"] = pc

    def rnd(o):
        if isinstance(o, float):
            return round(o, 4)
        if isinstance(o, dict):
            return {k: rnd(v) for k, v in o.items()}
        return o
    rep = rnd(rep)
    sys.stdout.write(json.dumps(rep, indent=1) + "\n")
    out = os.path.join(paths.data_dir(), f"recent_record_robustness_{datetime.date.today().isoformat()}.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(rep, f, indent=1)
    sys.stdout.write(f"wrote {out}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
