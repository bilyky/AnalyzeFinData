"""R&D #119: daily forward record of the confirmed per-stock Elliott fits.

    python scripts/backtesting/elliott_forward.py                       # newest fit run, newest bars
    python scripts/backtesting/elliott_forward.py --registry 2026-12-18 --as-of 2026-12-22

Each run re-finds the confirmed cells' setups on the newest bars, records new ones (set up after the fit run's
day) once, updates outcomes and scores the resolved forward setups against the random-walk expectation.
Writes Data/elliott_forward_<registry day>.json and appends new/resolved setups to Data/elliott_forward_log.jsonl.
"""
from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from aether.bootstrap import research_elliott_fit_store, research_elliott_forward  # noqa: E402


def line(s: dict) -> str:
    p = s["params"]
    return (f"  {s['symbol']:6s} {s['timeline']:6s} {s['pattern']:6s} {s['direction']:4s} set up {s['date']} "
            f"entry {s['entry']:.2f} target {s['target']:.2f} stop {s['stop']:.2f} (chance {s['p']:.0%}) "
            f"swing {p['swing']} x{p['multiple']} {p['basis']} [{','.join(s['stages'])}] {s['kind']}"
            + (f" -> {s['status'].upper()} after {s['bars']} bars" if s["status"] != "open" else ""))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="R&D #119: forward record of the confirmed Elliott fits.")
    ap.add_argument("--registry", help="fit run day (default: the newest Data/elliott_fit_<day>.json)")
    ap.add_argument("--as-of", help="use bars up to this date (YYYY-MM-DD)")
    a = ap.parse_args(argv)
    fits = research_elliott_fit_store()
    day = a.registry or fits.latest_day()
    reg = fits.load(day) if day else None
    w = sys.stdout.write
    if not reg:
        w(f"no fit snapshot found{' for ' + day if day else ''}; run scripts/backtesting/elliott_fit.py first\n")
        return 1
    st = research_elliott_forward().run(reg, as_of=a.as_of)
    sc = st["score_forward"]
    allv = st["setups"].values()
    fwd = [s for s in allv if s["kind"] == "forward"]
    w(f"Elliott forward record (fit run {day}, updated {st['updated']}): {st['cells_watched']} cells watched; "
      f"{len(fwd)} forward setups ({sum(s['status'] == 'open' for s in fwd)} open), "
      f"{sum(s['kind'] == 'carried' for s in allv)} carried from before the run (not scored)\n")
    z = f"{sc['z']:+.2f}" if sc["z"] is not None else "n/a"
    w(f"  forward score: {sc['hits']} hits of {sc['events']} resolved, expected {sc['expected']} by chance, z {z}\n")
    new = [e for e in st["events_today"] if e["event"] == "new"]
    done = [e for e in st["events_today"] if e["event"] == "resolved"]
    w(f"new today: {len(new)}\n")
    for e in new:
        w(line(e) + "\n")
    w(f"resolved today: {len(done)}\n")
    for e in done:
        w(line(e) + "\n")
    w(f"saved: {st['path']}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
