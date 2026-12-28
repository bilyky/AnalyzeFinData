"""
R&D #141 second audit, written 2026-12-15 after the robustness checks (owner: "verify again, what else was
missed?"). Not judged.

  1 extremes        the 15 largest |outcome| events: are they real moves or data errors (a split left in,
                    a gap in the bars)? For each: the closes at entry and exit, sessions spanned, calendar days.
  2 lead, exact     the "beat SPY" record (robustness check 2) recomputed with each stock's OWN session index
                    (the robustness script used the union of trading days), then winsorized 1/99% and as a
                    hit rate: does the +0.16 (t 1.69) lead survive the heavy tail?
  3 same-day dups   events of different signals on the same stock and day (counted twice in a month's mean).

Usage: AETHER_CACHE_DIR=<main>/Data AETHER_DATA_DIR=<main>/Data python scripts/backtesting/recent_record_audit.py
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

import per_stock_patterns_study as pps  # noqa: E402
import position_watch as pw  # noqa: E402
import recent_record_study as rr  # noqa: E402
from aether import instruments, paths  # noqa: E402


def job(args):
    """The study's symbol_job for H = 20, keeping t, the bars around each event and the raw-record label."""
    sym, ohlcv_dir, spy = args
    try:
        with open(os.path.join(ohlcv_dir, f"{sym}_daily.json"), encoding="utf-8") as f:
            b = pw.bars_from_series(json.load(f).get("Time Series (Daily)", {}))
    except (OSError, ValueError):
        return []
    if not b or len(b["days"]) < 600:
        return []
    ev = pps.raw_events(b, spy, [], pps.rsi_series(b))
    ev.update(rr.extra_events(b["c"]))
    h = rr.H
    x = pps.excess_series(b, spy, h)
    rows = rr.event_rows(b["days"], ev, x, rr.trailing_base(x, h), h)
    rr.label_rows(rows, h)
    raw = [{"sig": r["sig"], "t": r["t"], "edge": r["out"]} for r in rows]
    for i, r in enumerate(rows):
        r["lab_raw"] = rr.classify(rr.prior_edges(raw, i, h, rr.LOOKBACK))
        t = r["t"]
        r.update(sym=sym, c0=b["c"][t], c1=b["c"][t + h], day1=b["days"][t + h],
                 cal_days=(datetime.date.fromisoformat(b["days"][t + h]) - datetime.date.fromisoformat(b["days"][t])).days,
                 max_day_move=max(abs(b["c"][k] / b["c"][k - 1] - 1) for k in range(t + 1, t + h + 1)) * 100)
    return rows


def pct(xs, q):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, max(0, int(q * (len(xs) - 1))))]


def main() -> int:
    ohlcv_dir = paths.ohlcv_dir()
    with open(os.path.join(ohlcv_dir, "SPY_daily.json"), encoding="utf-8") as f:
        spy = pw.bars_from_series(json.load(f)["Time Series (Daily)"])
    symbols = sorted(os.path.basename(p)[:-len("_daily.json")] for p in glob.glob(os.path.join(ohlcv_dir, "*_daily.json")))
    symbols = [s for s in symbols if s != "SPY" and not instruments.is_excluded(s)]
    with multiprocessing.Pool(max(1, (os.cpu_count() or 2) - 1)) as pool:
        rows = [r for part in pool.imap_unordered(job, [(s, ohlcv_dir, spy) for s in symbols], chunksize=2) for r in part]
    rep = {"run_at": datetime.datetime.now().isoformat(timespec="seconds"), "as_of": spy["days"][-1], "events": len(rows)}

    top = sorted(rows, key=lambda r: -abs(r["out"]))[:15]
    rep["extremes"] = [{k: (round(r[k], 2) if isinstance(r[k], float) else r[k])
                        for k in ("sym", "sig", "day", "day1", "out", "c0", "c1", "cal_days", "max_day_move", "lab", "lab_raw")}
                       for r in top]
    rep["extremes_with_a_daily_move_over_50pct"] = sum(r["max_day_move"] > 50 for r in rows if abs(r["out"]) > 100)
    rep["events_over_100pct"] = sum(abs(r["out"]) > 100 for r in rows)
    rep["events_spanning_over_45_calendar_days"] = sum(r["cal_days"] > 45 for r in rows)

    lo, hi = pct([r["out"] for r in rows], 0.01), pct([r["out"] for r in rows], 0.99)
    lead = {}
    for name, f in (("mean", lambda v: v), ("winsorized_1_99", lambda v: min(max(v, lo), hi)),
                    ("hit_rate_points", lambda v: 100.0 if v > 0 else 0.0)):
        sub = [{**r, "out": f(r["out"])} for r in rows]
        lead[name] = rr.summarize(rr.monthly_diff(sub, key="lab_raw"))
    lead["rated"] = sum(r["lab_raw"] is not None for r in rows)
    lead["hot"] = sum(r["lab_raw"] == "HOT" for r in rows)
    rep["lead_beat_spy_record_exact_sessions"] = lead

    keys = {}
    for r in rows:
        keys[(r["sym"], r["day"])] = keys.get((r["sym"], r["day"]), 0) + 1
    rep["same_day_duplicates"] = {"stock_days": len(keys), "with_2plus_events": sum(v > 1 for v in keys.values()),
                                  "extra_events": sum(v - 1 for v in keys.values())}

    def rnd(o):
        if isinstance(o, float):
            return round(o, 4)
        if isinstance(o, dict):
            return {k: rnd(v) for k, v in o.items()}
        if isinstance(o, list):
            return [rnd(v) for v in o]
        return o
    rep = rnd(rep)
    sys.stdout.write(json.dumps(rep, indent=1) + "\n")
    out = os.path.join(paths.data_dir(), f"recent_record_audit_{datetime.date.today().isoformat()}.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(rep, f, indent=1)
    sys.stdout.write(f"wrote {out}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
