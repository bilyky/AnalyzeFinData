"""R&D #119 S1: the Elliott wave catalog. Counts every cached symbol on three timelines and records the
easy matches (textbook count, clean score >= 0.60, recent pivots) with their details.

    python scripts/backtesting/elliott_catalog.py                    # as of the newest bars
    python scripts/backtesting/elliott_catalog.py --as-of 2026-11-17 # point in time
    python scripts/backtesting/elliott_catalog.py --symbols NFLX,INTC

Writes Data/elliott_catalog_<day>.json (the full snapshot) and appends each easy match to
Data/elliott_catalog_log.jsonl. Descriptive only: it says where counts are clean, not that they predict.
"""
from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from aether.bootstrap import research_elliott  # noqa: E402

STAGE_TEXT = {"in_wave3": "in wave 3", "in_wave5": "in wave 5", "complete5": "5 waves done"}


def _line(r: dict) -> str:
    pos = f", {r['progress'] * 100:.0f}% of the way to {r['target']:.2f}" if r.get("progress") is not None else ""
    start = r["pivots"][0]
    return (f"{r['tier']:6s} {r['symbol']:6s} {r['timeline']:6s} {r['direction']:4s} {STAGE_TEXT[r['stage']]:12s} "
            f"clean {r['clean']:.2f} | last {r['last_price']:.2f} ({r['last_date']}){pos} | "
            f"from {start['price']:.2f} on {start['date']}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="R&D #119 S1: Elliott wave catalog of easy matches.")
    ap.add_argument("--as-of", help="count with bars up to this date (YYYY-MM-DD)")
    ap.add_argument("--symbols", help="comma-separated symbols (default: every cached symbol)")
    ap.add_argument("--top", type=int, default=30, help="easy matches to print (all are saved)")
    a = ap.parse_args(argv)
    syms = [s.strip().upper() for s in a.symbols.split(",")] if a.symbols else None
    snap = research_elliott().run(symbols=syms, as_of=a.as_of)
    easy = snap["easy"]
    w = sys.stdout.write
    w(f"Elliott catalog (R&D #119 S1): {snap['symbols_counted']} symbols counted, {snap['symbols_skipped']} "
      f"skipped (under a year of bars), {snap['symbols_stale']} stale; {len(easy)} easy matches ({sum(r['tier'] == 'strong' for r in easy)} strong), {len(snap['diagonals'])} recent diagonals\n")
    by_tl = {}
    for r in easy:
        by_tl[r["timeline"]] = by_tl.get(r["timeline"], 0) + 1
    w(f"by timeline: {by_tl}\n")
    for r in easy[: a.top]:
        w(_line(r) + "\n")
    w(f"saved: {snap['path']}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
