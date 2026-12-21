"""R&D #119 S1: the Elliott wave catalog. Counts every cached symbol on three timelines and records EVERY
detected case with a plain-text note and repro details; the easy matches (textbook count, clean >= 0.60,
recent pivots) are tagged.

    python scripts/backtesting/elliott_catalog.py                    # as of the newest bars
    python scripts/backtesting/elliott_catalog.py --as-of 2026-11-17 # point in time
    python scripts/backtesting/elliott_catalog.py --symbols NFLX,INTC
    python scripts/backtesting/elliott_catalog.py --check Data/elliott_catalog_2026-12-18.json  # reproduce

Writes Data/elliott_catalog_<day>.json (the full snapshot) and appends each detection to
Data/elliott_catalog_log.jsonl. Descriptive only: it says where counts are clean, not that they predict.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from aether.bootstrap import research_elliott  # noqa: E402

STAGE_TEXT = {"in_wave3": "in wave 3", "in_wave5": "in wave 5", "complete5": "5 waves done",
              "diagonal5": "diagonal done"}
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def code_version() -> str | None:
    """The checkout's commit, with '+dirty' when tracked files are changed."""
    try:
        sha = subprocess.run(["git", "-C", ROOT, "rev-parse", "--short", "HEAD"], capture_output=True, text=True,
                             timeout=20).stdout.strip()
        dirty = subprocess.run(["git", "-C", ROOT, "status", "--porcelain", "--untracked-files=no"],
                               capture_output=True, text=True, timeout=20).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    return (sha + ("+dirty" if dirty else "")) or None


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
    ap.add_argument("--check", metavar="SNAPSHOT", help="re-count a saved snapshot and report any difference")
    a = ap.parse_args(argv)
    w = sys.stdout.write
    app = research_elliott()
    if a.check:
        with open(a.check, encoding="utf-8") as f:
            snap = json.load(f)
        problems = app.verify(snap)
        w(f"checked {len(snap.get('detected', []))} detections: {len(problems)} differ\n")
        for p in problems[:50]:
            w(p + "\n")
        return 1 if problems else 0
    syms = [s.strip().upper() for s in a.symbols.split(",")] if a.symbols else None
    cmd = "python scripts/backtesting/elliott_catalog.py " + " ".join(argv if argv is not None else sys.argv[1:])
    snap = app.run(symbols=syms, as_of=a.as_of, command=cmd.strip(), code_version=code_version())
    easy = snap["easy"]
    det = snap["detected"]
    by_stage = {}
    for r in det:
        by_stage[r["stage"]] = by_stage.get(r["stage"], 0) + 1
    w(f"Elliott catalog (R&D #119 S1): {snap['symbols_counted']} symbols counted, {snap['symbols_skipped']} "
      f"skipped (under a year of bars), {snap['symbols_stale']} stale; {len(det)} detections in "
      f"{len({r['symbol'] for r in det})} symbols {by_stage}; {len(easy)} easy matches "
      f"({sum(r['tier'] == 'strong' for r in easy)} strong), {len(snap['diagonals'])} recent diagonals\n")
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
