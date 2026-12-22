"""R&D #119: fit the Elliott pattern to each stock (generic G0 -> specific G2, three timelines) and record every
stock where it predicts, with notes and repro details.

    python scripts/backtesting/elliott_fit.py                     # every cached symbol, newest bars
    python scripts/backtesting/elliott_fit.py --as-of 2026-12-18  # point in time
    python scripts/backtesting/elliott_fit.py --symbols NFLX,INTC --no-placebo

Writes Data/elliott_fit_<day>.json and appends each fit to Data/elliott_fit_log.jsonl.
"""
from __future__ import annotations

import argparse
import os
import sys
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from aether.bootstrap import research_elliott_fit  # noqa: E402
from scripts.backtesting.elliott_catalog import code_version  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="R&D #119: per-stock Elliott fit.")
    ap.add_argument("--as-of", help="use bars up to this date (YYYY-MM-DD)")
    ap.add_argument("--symbols", help="comma-separated symbols (default: every cached symbol)")
    ap.add_argument("--no-placebo", action="store_true", help="skip the shuffled-returns placebo run")
    ap.add_argument("--top", type=int, default=25, help="fits to print (all are saved)")
    a = ap.parse_args(argv)
    syms = [s.strip().upper() for s in a.symbols.split(",")] if a.symbols else None
    cmd = "python scripts/backtesting/elliott_fit.py " + " ".join(argv if argv is not None else sys.argv[1:])
    snap = research_elliott_fit().run(symbols=syms, as_of=a.as_of, placebo=not a.no_placebo,
                                      command=cmd.strip(), code_version=code_version())
    w = sys.stdout.write
    fits = snap["fits"]
    w(f"Elliott per-stock fit: {snap['symbols_scanned']} symbols scanned, {snap['symbols_skipped']} skipped; "
      f"{len(fits)} fits in {len({f['symbol'] for f in fits})} symbols\n")
    pl = snap["placebo_fits_by_cell"] or {}
    by_stage = Counter(f["stage"] for f in fits)
    pl_stage = Counter()
    for k, v in pl.items():
        pl_stage[k.split("/")[0]] += v
    for st in ("G0", "G1", "G2"):
        w(f"  {st}: {by_stage.get(st, 0)} fits" + (f" (placebo {pl_stage.get(st, 0)})" if snap["placebo_fits_by_cell"] is not None else "") + "\n")
    conf, plc = snap["confirmed_by_cell"], snap["placebo_confirmed_by_cell"] or {}
    w(f"confirmed by the own-shuffle test: {sum(conf.values())} (placebo {sum(plc.values())})\n")
    for k in sorted(set(snap["fits_by_cell"]) | set(pl)):
        w(f"    {k:26s} fits {snap['fits_by_cell'].get(k, 0):4d} (placebo {pl.get(k, 0):4d})  "
          f"confirmed {conf.get(k, 0):3d} (placebo {plc.get(k, 0):3d})\n")
    for f in fits[: a.top]:
        w(f["note"] + "\n")
    w(f"saved: {snap['path']}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
