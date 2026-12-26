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
    el, pel = snap["eligible_by_cell"], snap["placebo_eligible_by_cell"] or {}
    conf, plc = snap["confirmed_by_cell"], snap["placebo_confirmed_by_cell"] or {}
    w(f"Elliott per-stock fit: {snap['symbols_scanned']} symbols scanned, {snap['symbols_skipped']} skipped; "
      f"{sum(el.values())} eligible (placebo {sum(pel.values())}), {len(fits)} CONFIRMED in "
      f"{len({f['symbol'] for f in fits})} symbols (placebo {sum(plc.values())})\n")
    for st in ("G0", "G1", "G2"):
        n = sum(v for k, v in conf.items() if k.startswith(st))
        pn = sum(v for k, v in plc.items() if k.startswith(st))
        e_ = sum(v for k, v in el.items() if k.startswith(st))
        pe = sum(v for k, v in pel.items() if k.startswith(st))
        w(f"  {st}: confirmed {n} of {e_} eligible (placebo {pn} of {pe})\n")
    for k in sorted(set(el) | set(pel)):
        w(f"    {k:26s} confirmed {conf.get(k, 0):3d}/{el.get(k, 0):4d}  placebo {plc.get(k, 0):3d}/{pel.get(k, 0):4d}\n")
    for f in fits[: a.top]:
        w(f["note"] + "\n")
    w(f"saved: {snap['path']}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
