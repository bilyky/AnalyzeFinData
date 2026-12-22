"""
R&D #141 post-result diagnostic (written 2026-12-15 AFTER the first run; not judged, the verdict stays as run).

The run gave RECORD_REVERSES (HOT minus rated -0.72 points per 20 sessions, t -8.6). Suspected artifact: an
event's edge is x_H(t) minus the stock's mean x_H over sessions [t-H-251, t-H] (the base), and the same 252
sessions hold the earlier events whose good outcomes made the record HOT. A HOT record lifts the base, which
lowers the edge, even when x_H(t) is noise.

Same events and the same labels (the study's own symbol_job), evaluated on:
  edge         the study's outcome (x - base over [t-H-251, t-H])
  raw          x_H(t): stock minus SPY over (t, t+H], nothing shared with the record
  older_base   x_H(t) minus the mean x_H over [t-H-503, t-H-252], which ends before the record window
  base_only    the base itself: how much higher is a HOT stock's base?
Each: monthly HOT minus all-rated mean, Newey-West t lag 1, by half, as in the study.

Usage: AETHER_CACHE_DIR=<main>/Data AETHER_DATA_DIR=<main>/Data python scripts/backtesting/recent_record_diagnostic.py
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

OUTCOMES = ("edge", "raw", "older_base", "base_only")


def job(args):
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
    base = rr.trailing_base(x, h)
    older = rr.trailing_base(x, h + rr.BASE_WIN)          # window [t-H-503, t-H-252]
    rows = rr.event_rows(b["days"], ev, x, base, h)
    rr.label_rows(rows, h)
    out = []
    for r in rows:
        t = r["t"]
        out.append({"sig": r["sig"], "day": r["day"], "lab": r["lab"], "edge": r["edge"], "raw": x[t],
                    "older_base": x[t] - older[t] if older[t] is not None else None, "base_only": base[t]})
    return out


def main() -> int:
    ohlcv_dir = paths.ohlcv_dir()
    with open(os.path.join(ohlcv_dir, "SPY_daily.json"), encoding="utf-8") as f:
        spy = pw.bars_from_series(json.load(f)["Time Series (Daily)"])
    symbols = sorted(os.path.basename(p)[:-len("_daily.json")] for p in glob.glob(os.path.join(ohlcv_dir, "*_daily.json")))
    symbols = [s for s in symbols if s != "SPY" and not instruments.is_excluded(s)]
    with multiprocessing.Pool(max(1, (os.cpu_count() or 2) - 1)) as pool:
        rows = [r for part in pool.imap_unordered(job, [(s, ohlcv_dir, spy) for s in symbols], chunksize=2) for r in part]
    rep = {"run_at": datetime.datetime.now().isoformat(timespec="seconds"), "as_of": spy["days"][-1], "events": len(rows)}
    for k in OUTCOMES:
        sub = [{**r, "edge": r[k]} for r in rows if r[k] is not None]
        s = rr.summarize(rr.monthly_diff(sub))
        rep[k] = {kk: (round(v, 4) if isinstance(v, float) else v) for kk, v in s.items()}
        rep[k]["events"] = len(sub)
    sys.stdout.write(json.dumps(rep, indent=1) + "\n")
    out = os.path.join(paths.data_dir(), f"recent_record_diagnostic_{datetime.date.today().isoformat()}.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(rep, f, indent=1)
    sys.stdout.write(f"wrote {out}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
