"""Per-stock Elliott fit (R&D #119, owner 2026-12-21): adapt the general pattern to each stock, generic to
specific, on several timelines, and keep the stocks where it predicts. Pure: lists in, dicts out.

Each Elliott setup makes a checkable prediction: a target and an invalidation level ("stop"). The setup is
known at a bar's close (pivots confirm only after the reversal), the entry is that close, and the outcome is
whichever level a later close reaches first.

  wave3   waves 1-2 done (p2 inside p0); entry on the first close beyond p1; target p2 + m x wave 1; stop p2.
  wave5   waves 1-4 pass the impulse rules; entry when p4 confirms; target p4 + m x wave 1; stop p4.
  after5  5 waves pass the rules; entry when p5 confirms; target m x the way back to p4; stop p5.
  waveC   A and B done (B inside A's start); entry when B confirms; target B + m x A; stop B.

All moves are in log terms (`elliott.project`). For a driftless random walk the chance of reaching the target
before the stop is S / (S + T), with S and T the log distances from the entry to the stop and the target. A stock
"fits" when its hits beat the sum of those chances: z = (hits - expected) / sqrt(sum p(1-p)).
"""
from __future__ import annotations

import math
import random

from aether.services.research.domain import elliott

PATTERNS = ("wave3", "wave5", "after5", "waveC")
TEXTBOOK = {"wave3": 1.618, "wave5": 1.0, "after5": 1.0, "waveC": 1.0}
MULTIPLES = {"wave3": (1.0, 1.272, 1.618, 2.0, 2.618), "wave5": (0.618, 1.0, 1.618),
             "after5": (0.5, 0.618, 1.0), "waveC": (0.618, 1.0, 1.272, 1.618)}
# timeline -> (bars, default swing, the per-stock swing choices)
TIMELINES = {"short": ("daily", 0.06, (0.04, 0.05, 0.06, 0.08)),
             "medium": ("daily", 0.12, (0.10, 0.12, 0.15, 0.18)),
             "long": ("weekly", 0.25, (0.20, 0.25, 0.30))}
BASES = ("close", "hl")
HORIZON = {"daily": 250, "weekly": 104}


def _beyond(x: float, level: float, up: bool) -> bool:
    return x > level if up else x < level


def setups(dates: list, closes: list, pivots: list, pattern: str) -> list:
    """Setups of one pattern from confirmed pivots (each with `confirm_i`). Each: entry bar, pivots, direction."""
    conf = [p for p in pivots if p.confirmed]
    out = []
    n = len(closes)
    if pattern in ("wave3", "waveC"):
        for k in range(2, len(conf)):
            p0, p1, p2 = conf[k - 2:k + 1]
            up = p0.kind == "L"
            if not _beyond(p2.price, p0.price, up):        # p2 must stay inside p0 (wave 2 / B rule)
                continue
            if pattern == "waveC":
                out.append({"e": p2.confirm_i, "up": up, "pts": [p0.price, p1.price, p2.price], "p_dates": [p0.date, p1.date, p2.date]})
                continue
            end = conf[k + 1].confirm_i if k + 1 < len(conf) else n
            for t in range(p2.confirm_i, end):
                if _beyond(closes[t], p1.price, up):
                    out.append({"e": t, "up": up, "pts": [p0.price, p1.price, p2.price], "p_dates": [p0.date, p1.date, p2.date]})
                    break
    elif pattern == "wave5":
        for k in range(4, len(conf)):
            five = conf[k - 4:k + 1]
            up = five[0].kind == "L"
            pr = [p.price for p in five]
            if all(elliott.check_rules(pr, up).values()):
                out.append({"e": five[-1].confirm_i, "up": up, "pts": pr, "p_dates": [p.date for p in five]})
    elif pattern == "after5":
        for k in range(5, len(conf)):
            six = conf[k - 5:k + 1]
            up = six[0].kind == "L"
            pr = [p.price for p in six]
            if all(elliott.check_rules(pr, up).values()):
                out.append({"e": six[-1].confirm_i, "up": up, "pts": pr, "p_dates": [p.date for p in six]})
    for s in out:
        s["date"] = dates[s["e"]]
    return out


def levels(pattern: str, pts: list, up: bool, multiple: float) -> tuple:
    """(target, stop) for one setup. `up` is the direction of the setup's first wave."""
    if pattern == "wave3":
        return elliott.project(pts[2], pts[0], pts[1], multiple), pts[2]
    if pattern == "waveC":
        return elliott.project(pts[2], pts[0], pts[1], multiple), pts[2]
    if pattern == "wave5":
        return elliott.project(pts[4], pts[0], pts[1], multiple), pts[4]
    return elliott.project(pts[5], pts[5], pts[4], multiple), pts[5]     # after5: back toward p4


def outcome(closes: list, e: int, target: float, stop: float, horizon: int) -> dict | None:
    """Which level a close reaches first after entry bar e. None when the setup is unusable (entry already
    past either level, or bad prices). `hit` is None when neither level is reached within `horizon` bars."""
    entry = closes[e]
    if entry <= 0 or target <= 0 or stop <= 0:
        return None
    s_dist, t_dist = abs(math.log(entry / stop)), abs(math.log(target / entry))
    toward_target = (target > entry) == (entry > stop)       # entry between stop and target
    if not toward_target or s_dist == 0 or t_dist == 0:
        return None
    up = target > entry
    hit, bars = None, None
    for t in range(e + 1, min(len(closes), e + 1 + horizon)):
        c = closes[t]
        if (c >= target) if up else (c <= target):
            hit, bars = True, t - e
            break
        if (c <= stop) if up else (c >= stop):
            hit, bars = False, t - e
            break
    return {"entry": entry, "target": target, "stop": stop, "p": s_dist / (s_dist + t_dist), "hit": hit, "bars": bars}


def score(rows: list) -> dict:
    """Hits vs the random-walk expectation over resolved setups."""
    done = [r for r in rows if r["hit"] is not None]
    n = len(done)
    hits = sum(1 for r in done if r["hit"])
    exp = sum(r["p"] for r in done)
    var = sum(r["p"] * (1 - r["p"]) for r in done)
    return {"events": n, "hits": hits, "expected": round(exp, 2),
            "hit_rate": (hits / n) if n else None, "z": ((hits - exp) / math.sqrt(var)) if var > 0 else None}


def series_for(dates, highs, lows, closes, timeline: str) -> tuple:
    """The bars a timeline counts on (weekly bars for "long")."""
    bars = TIMELINES[timeline][0]
    if bars == "weekly":
        return elliott.weekly_ohlc(dates, highs, lows, closes)
    return list(dates), list(highs), list(lows), list(closes)


def evaluate(d, h, lo, c, timeline: str, pattern: str, threshold: float, multiple: float, basis: str) -> list:
    """Every setup of one parameter set on one series, with its outcome."""
    piv = elliott.zigzag(d, c, threshold, h if basis == "hl" else None, lo if basis == "hl" else None)
    horizon = HORIZON[TIMELINES[timeline][0]]
    rows = []
    for s in setups(d, c, piv, pattern):
        tgt, stp = levels(pattern, s["pts"], s["up"], multiple)
        o = outcome(c, s["e"], tgt, stp, horizon)
        if o is not None:
            rows.append({"date": s["date"], "direction": "up" if s["up"] else "down", "pivots": list(zip(s["p_dates"], s["pts"])), **o})
    return rows


def shuffled(highs: list, lows: list, closes: list, seed: int, cut: int | None = None) -> tuple:
    """A placebo series: the stock's own daily returns in a random order, each bar keeping its high/low shape.
    Same volatility, no order, so no real wave structure. With `cut` (the first holdout bar) the returns are
    shuffled separately before and from the cut, so each period keeps its own drift. Same length as the input."""
    n = len(closes)
    if n < 2:
        return list(highs), list(lows), list(closes)
    rets = [math.log(closes[i] / closes[i - 1]) if closes[i - 1] > 0 and closes[i] > 0 else 0.0 for i in range(1, n)]
    shape = [(highs[i] / closes[i], lows[i] / closes[i]) if closes[i] > 0 else (1.0, 1.0) for i in range(1, n)]
    rng = random.Random(seed)
    k = len(rets) if cut is None else max(0, min(len(rets), cut - 1))
    first, second = list(range(k)), list(range(k, len(rets)))
    rng.shuffle(first)
    rng.shuffle(second)
    order = first + second
    c = [closes[0]]
    for j in order:
        c.append(c[-1] * math.exp(rets[j]))
    h = [highs[0] if highs[0] > 0 else closes[0]] + [c[i + 1] * max(1.0, shape[j][0]) for i, j in enumerate(order)]
    lo = [lows[0] if lows[0] > 0 else closes[0]] + [c[i + 1] * min(1.0, shape[j][1]) for i, j in enumerate(order)]
    return h, lo, c


def excess_rate(score_: dict) -> float | None:
    """(hits - expected) per resolved setup."""
    return (score_["hits"] - score_["expected"]) / score_["events"] if score_["events"] else None
