"""
Top detector v2: after buying the index in a correction, which exit sells closest to the top of the recovery?
(R&D #134, owner 2026-11-29: the new money is "a short term to ride recovery", "sold when a top is detected".)
Pre-registered 2026-11-29.

R&D #131 found that timing the entry on a rubber-band snap-back fails, so this study keeps the plan's entry (buy
during a correction) and tests only the exit, the missing piece: today the ride lots have only a stop under the cost.

EPISODES (SPY closes, 1999 on; RSP from 2003-05)
  A correction entry: the first close at least 5% under the 252-session high close, after at least H (126) sessions
  without such a close, so episodes do not overlap. Entry at that close (one lot; the plan's equal steps are
  approximated by one entry, disclosed). The same days are used for RSP.

EXITS (checked at closes; every exit also ends at H = 126 sessions, about six months)
  hold        hold to H (the baseline)
  stop8       the plan's floor: exit at the first close 8% or more under the entry, else hold to H
  trail8      exit at the first close 8% or more under the highest close since entry
  top50       before SPY has made a new 252-session high close: the 8% stop under the entry; after it has
              ("recovery complete"): exit at the first close under the 50-session average ("top detected")
  The top signal always reads SPY (also for the RSP lots).

DECISION RULE (per exit vs hold, per instrument; risk first)
  ADOPT     (a) the worst episode is at least 3 points better than hold's worst, AND (b) the mean episode return is
            no more than 1 point below hold's mean in each half (episodes before / from 2013-01-01)
            -> propose it as the exit for the ride lots (its own PR to the plan check).
  NOT_ADOPT otherwise -> keep today's stop; the top detector stays open.
  Few episodes (about 15-20): every episode is listed, and the verdict is a decision rule, not a significance test.

NOT MEASURED / BIASES
  One index (survivorship in time: US stocks recovered after every correction in this sample); close-to-close; no
  taxes or costs; one entry per episode instead of ten steps.

Usage:
    AETHER_CACHE_DIR=<main>/Data python scripts/backtesting/top_detector_study.py
"""
import argparse
import datetime
import json
import os
import statistics as st
import sys

BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, BASE_DIR)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import backtest_ratings as _br
import portfolio_backtest as pb
from aether import paths

H = 126
HIGH_WIN = 252
DRAW = -0.05
STOP = -0.08
TRAIL = 0.08
SMA_N = 50
SPLIT = "2013-01-01"
WORST_GAIN = 3.0
MEAN_SLACK = 1.0
EXITS = ("hold", "stop8", "trail8", "top50")


def episodes(spy: list) -> list:
    """Entry indexes: first close >= 5% under the 252-session high close after >= H sessions without one."""
    out, quiet = [], H
    for i in range(HIGH_WIN, len(spy)):
        high = max(spy[i - HIGH_WIN + 1:i + 1])
        if spy[i] / high - 1 <= DRAW:
            if quiet >= H:
                out.append(i)
            quiet = 0
        else:
            quiet += 1
    return out


def run_exit(name: str, px: list, spy: list, e: int) -> tuple | None:
    """(return, exit index) for one lot bought at the close of e, or None if H sessions are not available."""
    if e + H >= len(px):
        return None
    entry, peak, recovered = px[e], px[e], False
    for k in range(e + 1, e + H + 1):
        p = px[k]
        peak = max(peak, p)
        if k >= HIGH_WIN and spy[k] >= max(spy[k - HIGH_WIN + 1:k + 1]):
            recovered = True
        r = p / entry - 1
        if name == "stop8" and r <= STOP:
            return r, k
        if name == "trail8" and p <= peak * (1 - TRAIL):
            return r, k
        if name == "top50":
            if not recovered and r <= STOP:
                return r, k
            if recovered and spy[k] < sum(spy[k - SMA_N + 1:k + 1]) / SMA_N:
                return r, k
    return px[e + H] / entry - 1, e + H


def decide(rows: dict, days_e: list) -> dict:
    """rows: {exit: [returns per episode, in episode order]}. ADOPT / NOT_ADOPT per exit vs hold."""
    out = {}
    hold = rows["hold"]
    for name in EXITS[1:]:
        xs = rows[name]
        worst_gain = 100 * (min(xs) - min(hold))
        ok_halves = True
        for lo, hi in (("0000", SPLIT), (SPLIT, "9999")):
            a = [x for x, d in zip(xs, days_e, strict=True) if lo <= d < hi]
            b = [x for x, d in zip(hold, days_e, strict=True) if lo <= d < hi]
            if not a or 100 * (st.mean(a) - st.mean(b)) < -MEAN_SLACK:
                ok_halves = False
        out[name] = {"worst_gain_pts": round(worst_gain, 2), "means_ok_both_halves": ok_halves,
                     "verdict": "ADOPT" if worst_gain >= WORST_GAIN and ok_halves else "NOT_ADOPT"}
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.strip().split("\n")[0])
    ap.parse_args(argv)
    sb = pb.bars_from_series(_br.load_ohlcv("SPY"))
    days = sorted(sb["idx"], key=sb["idx"].get)
    spy = [sb["c"][sb["idx"][d]] for d in days]
    rb = pb.bars_from_series(_br.load_ohlcv("RSP"))
    eps = episodes(spy)
    rep = {"run_at": datetime.datetime.now().isoformat(timespec="seconds"), "range": [days[0], days[-1]],
           "episodes": [days[e] for e in eps], "instruments": {}}
    for inst in ("SPY", "RSP"):
        if inst == "SPY":
            px = spy
        else:
            first = next(k for k, d in enumerate(days) if d in rb["idx"])
            px = [rb["c"][rb["idx"][d]] if d in rb["idx"] else rb["c"][rb["idx"][days[first]]] for d in days]
        use = [e for e in eps if (inst == "SPY" or days[e] in rb["idx"]) and e + H < len(days)]
        rows = {x: [] for x in EXITS}
        table = []
        for e in use:
            line = {"entry": days[e]}
            for x in EXITS:
                r, k = run_exit(x, px, spy, e)
                rows[x].append(r)
                line[x] = (round(100 * r, 2), k - e)
            table.append(line)
        days_e = [days[e] for e in use]
        rep["instruments"][inst] = {
            "n": len(use), "decision": decide(rows, days_e) if use else {},
            "mean_pct": {x: round(100 * st.mean(v), 2) for x, v in rows.items() if v},
            "worst_pct": {x: round(100 * min(v), 2) for x, v in rows.items() if v},
            "episodes": table}
    sys.stdout.write(json.dumps({k: v for k, v in rep.items() if k != "instruments"}, indent=1) + "\n")
    for inst, r in rep["instruments"].items():
        sys.stdout.write(f"{inst}: n {r['n']} mean {r['mean_pct']} worst {r['worst_pct']}\n  {r['decision']}\n")
    out = os.path.join(paths.data_dir(), f"top_detector_study_{datetime.date.today().isoformat()}.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(rep, f, indent=1)
    sys.stdout.write(f"wrote {out}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
