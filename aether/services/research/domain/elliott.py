"""A deterministic Elliott wave counter (R&D #119, stage S1). Pure: lists in, dataclasses out.

Elliott counts are subjective when done by eye. Here every choice is fixed in code:

* **Swings:** a zigzag on closes. A pivot is confirmed once price reverses by `threshold` (a fraction)
  from the running extreme. The newest extreme is kept as a *provisional* pivot.
* **Timelines:** the same counter on three scales (`TIMELINES`): short (daily bars, 6% swings),
  medium (daily, 12%, the NFLX example in #119) and long (weekly bars, 25%).
* **Rules** (hard, from the textbook impulse; up-impulse shown, a down-impulse is the mirror):
  wave 2 never retraces all of wave 1 (p2 > p0); wave 3 is never the shortest of 1, 3, 5;
  wave 4 never enters wave 1's territory (p4 > p1). An overlap with the rest intact is an
  *ending diagonal* (waves shrink: 5 < 3 < 1), reported as its own kind.
* **Clean score** in [0, 1] (guidelines, not rules): how close the wave ratios sit to the usual
  Fibonacci targets: w2/w1 to 0.5 or 0.618, w3/w1 to 1.618, w4/w3 to 0.382, w5/w1 to 0.618 or 1.0.

S1 only describes counts. Whether a count predicts anything is S2/S3, pre-registered separately.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date as _date

# timeline -> (bar size, zigzag threshold). Fixed before any run (roadmap #119, S1).
TIMELINES = {"short": ("daily", 0.06), "medium": ("daily", 0.12), "long": ("weekly", 0.25)}
# ratio -> targets; the closest target counts. Width: a 25% miss on the log scale scores 1/e.
RATIO_TARGETS = {"w2/w1": (0.5, 0.618), "w3/w1": (1.618,), "w4/w3": (0.382,), "w5/w1": (0.618, 1.0)}
RATIO_WIDTH = 0.25
W3_PROJECTION = 1.618     # wave 3 = 1.618 x wave 1 (the usual target)
W5_PROJECTION = 1.0       # wave 5 = wave 1 (the usual target)


@dataclass(frozen=True)
class Pivot:
    i: int            # bar index
    date: str
    price: float
    kind: str         # "H" or "L"
    confirmed: bool = True
    confirm_i: int = -1   # bar index at which the reversal confirmed it (-1: provisional). S2 point in time.


@dataclass
class WaveState:
    """Where a series stands in an impulse on one timeline (or `stage=None`: no count)."""
    timeline: str
    direction: str | None = None       # "up" or "down"
    stage: str | None = None           # "in_wave3", "in_wave5", "complete5", "diagonal5"
    pivots: list = field(default_factory=list)     # the count's pivots, p0 first
    ratios: dict = field(default_factory=dict)
    rules: dict = field(default_factory=dict)
    clean: float = 0.0
    progress: float | None = None      # share of the projected current wave already travelled
    target: float | None = None        # projected end of the current wave
    last_price: float | None = None
    last_date: str | None = None

    def as_dict(self) -> dict:
        d = dict(self.__dict__)
        d["pivots"] = [p.__dict__ for p in self.pivots]
        return d


def weekly(dates: list, closes: list) -> tuple:
    """Last close of each ISO week, keyed by that week's last trading date."""
    out_d, out_c, key = [], [], None
    for d, c in zip(dates, closes):
        y, w, _ = _date.fromisoformat(d).isocalendar()
        if (y, w) != key:
            out_d.append(d)
            out_c.append(c)
            key = (y, w)
        else:
            out_d[-1], out_c[-1] = d, c
    return out_d, out_c


def weekly_ohlc(dates: list, highs: list, lows: list, closes: list) -> tuple:
    """Weekly bars: each ISO week's last date and close, its highest high and lowest low."""
    od, oh, ol, oc, key = [], [], [], [], None
    for d, h, lo, c in zip(dates, highs, lows, closes):
        y, w, _ = _date.fromisoformat(d).isocalendar()
        if (y, w) != key:
            od.append(d)
            oh.append(h)
            ol.append(lo)
            oc.append(c)
            key = (y, w)
        else:
            od[-1], oc[-1] = d, c
            oh[-1], ol[-1] = max(oh[-1], h), min(ol[-1], lo)
    return od, oh, ol, oc


def zigzag(dates: list, closes: list, threshold: float, highs: list | None = None, lows: list | None = None) -> list:
    """Alternating H/L pivots. The last one is provisional (not yet reversed by `threshold`).

    With `highs`/`lows` (stage B) a high pivot sits at a bar's high and a low pivot at a bar's low, and a
    reversal is measured from the running extreme to the opposite side of a bar. Without them both are the
    closes, which is the original close-only counter."""
    n = len(closes)
    if n < 2 or threshold <= 0:
        return []
    hi = highs if highs is not None else closes
    lo = lows if lows is not None else closes
    piv: list = []
    hi_i = lo_i = ext_i = 0
    trend = 0                      # +1 rising (tracking a high), -1 falling (tracking a low), 0 unknown
    for i in range(1, n):
        if trend == 0:
            if hi[i] > hi[hi_i]:
                hi_i = i
            if lo[i] < lo[lo_i]:
                lo_i = i
            if hi_i > lo_i and hi[hi_i] >= lo[lo_i] * (1 + threshold):
                piv.append(Pivot(lo_i, dates[lo_i], lo[lo_i], "L", confirm_i=i))
                trend, ext_i = 1, hi_i
            elif lo_i > hi_i and lo[lo_i] <= hi[hi_i] * (1 - threshold):
                piv.append(Pivot(hi_i, dates[hi_i], hi[hi_i], "H", confirm_i=i))
                trend, ext_i = -1, lo_i
        elif trend == 1:
            if hi[i] > hi[ext_i]:
                ext_i = i
            elif lo[i] <= hi[ext_i] * (1 - threshold):
                piv.append(Pivot(ext_i, dates[ext_i], hi[ext_i], "H", confirm_i=i))
                trend, ext_i = -1, i
        else:
            if lo[i] < lo[ext_i]:
                ext_i = i
            elif hi[i] >= lo[ext_i] * (1 + threshold):
                piv.append(Pivot(ext_i, dates[ext_i], lo[ext_i], "L", confirm_i=i))
                trend, ext_i = 1, i
    if trend:
        price = hi[ext_i] if trend == 1 else lo[ext_i]
        piv.append(Pivot(ext_i, dates[ext_i], price, "H" if trend == 1 else "L", confirmed=False))
    return piv


def _closeness(ratio: float, targets: tuple) -> float:
    if ratio <= 0:
        return 0.0
    return max(math.exp(-abs(math.log(ratio / t)) / RATIO_WIDTH) for t in targets)


def wave_lengths(prices: list, up: bool) -> list:
    """Lengths of waves 1..n from pivot prices p0..pn (positive for the impulse direction)."""
    s = 1 if up else -1
    return [s * (prices[k + 1] - prices[k]) * (1 if k % 2 == 0 else -1) for k in range(len(prices) - 1)]


def check_rules(prices: list, up: bool) -> dict:
    """Hard rules on p0..p5 (fewer pivots check what they can). Mirror for a down-impulse."""
    p = prices if up else [-x for x in prices]
    w = wave_lengths(prices, up)
    out = {}
    if len(p) >= 3:
        out["w2_inside_w1"] = p[2] > p[0]
    if len(p) >= 4:
        out["w3_beyond_w1"] = p[3] > p[1]
    if len(p) >= 5:
        out["w4_no_overlap"] = p[4] > p[1]
        out["w4_above_w2"] = p[4] > p[2]
    if len(p) >= 6:
        out["w3_not_shortest"] = w[2] >= min(w[0], w[4])
        out["w5_beyond_w3"] = p[5] > p[3]
    return out


def ratios_and_clean(prices: list, up: bool) -> tuple:
    w = wave_lengths(prices, up)
    r = {}
    if len(w) >= 2 and w[0] > 0:
        r["w2/w1"] = w[1] / w[0]
    if len(w) >= 3 and w[0] > 0:
        r["w3/w1"] = w[2] / w[0]
    if len(w) >= 4 and w[2] > 0:
        r["w4/w3"] = w[3] / w[2]
    if len(w) >= 5 and w[0] > 0:
        r["w5/w1"] = w[4] / w[0]
    scores = [_closeness(v, RATIO_TARGETS[k]) for k, v in r.items()]
    return {k: round(v, 3) for k, v in r.items()}, (round(sum(scores) / len(scores), 3) if scores else 0.0)


def _diagonal(prices: list, up: bool) -> bool:
    w = wave_lengths(prices, up)
    rules = check_rules(prices, up)
    return (not rules.get("w4_no_overlap", True) and rules.get("w4_above_w2", False)
            and rules.get("w2_inside_w1", False) and rules.get("w5_beyond_w3", False)
            and w[4] < w[2] < w[0])


def project(base: float, start: float, end: float, ratio: float) -> float:
    """Extend from `base` by `ratio` x the move start->end, in log terms (a percentage move), so a target
    never crosses zero. Amendment 2026-12-21 after the first S1 run: the linear form gave NOW a negative target."""
    if base <= 0 or start <= 0 or end <= 0:
        return base
    return base * math.exp(ratio * math.log(end / start))


def count(dates: list, closes: list, timeline: str) -> WaveState:
    """The current wave state on one timeline, from the newest pivots backwards."""
    bars, thr = TIMELINES[timeline]
    d, c = weekly(dates, closes) if bars == "weekly" else (list(dates), list(closes))
    st = WaveState(timeline=timeline, last_price=(c[-1] if c else None), last_date=(d[-1] if d else None))
    piv = zigzag(d, c, thr)
    conf = [p for p in piv if p.confirmed]
    last = c[-1] if c else None
    # 1) a finished 5-wave impulse or diagonal ending at the newest confirmed pivot
    if len(conf) >= 6:
        six = conf[-6:]
        up = six[0].kind == "L"
        pr = [p.price for p in six]
        rules = check_rules(pr, up)
        if all(rules.values()):
            st.stage = "complete5"
        elif _diagonal(pr, up):
            st.stage = "diagonal5"
        if st.stage:
            st.direction, st.pivots, st.rules = ("up" if up else "down"), six, rules
            st.ratios, st.clean = ratios_and_clean(pr, up)
            return st
    # 2) waves 1-4 done, now in wave 5 (price beyond the wave-4 pivot, in the impulse direction)
    if len(conf) >= 5 and last is not None:
        five = conf[-5:]
        up = five[0].kind == "L"
        pr = [p.price for p in five]
        rules = check_rules(pr, up)
        moving = last > pr[4] if up else last < pr[4]
        if all(rules.values()) and moving:
            w = wave_lengths(pr, up)
            tgt = project(pr[4], pr[0], pr[1], W5_PROJECTION)
            st.stage, st.direction, st.pivots, st.rules = "in_wave5", ("up" if up else "down"), five, rules
            st.ratios, st.clean = ratios_and_clean(pr, up)
            st.target = round(tgt, 4)
            st.progress = round(abs(last - pr[4]) / abs(tgt - pr[4]), 3) if tgt != pr[4] else None
            return st
    # 3) waves 1-2 done, now in wave 3 (price beyond the wave-1 pivot)
    if len(conf) >= 3 and last is not None:
        three = conf[-3:]
        up = three[0].kind == "L"
        pr = [p.price for p in three]
        rules = check_rules(pr, up)
        beyond = last > pr[1] if up else last < pr[1]
        if all(rules.values()) and beyond:
            w = wave_lengths(pr, up)
            tgt = project(pr[2], pr[0], pr[1], W3_PROJECTION)
            st.stage, st.direction, st.pivots, st.rules = "in_wave3", ("up" if up else "down"), three, rules
            st.ratios, st.clean = ratios_and_clean(pr, up)
            st.target = round(tgt, 4)
            st.progress = round(abs(last - pr[2]) / abs(tgt - pr[2]), 3) if tgt != pr[2] else None
            return st
    return st


def finished_events(dates: list, closes: list, timeline: str) -> list:
    """Every finished 5-wave impulse or ending diagonal, dated when it became known (R&D #119 S2).

    The zigzag is a streaming rule, so the pivots confirmed by bar t are the same whether it sees the whole
    series or only bars 0..t. A count finishes when its 6th pivot confirms: at that bar `count()` on the
    prefix would first report it (step 1). One dict per finish, oldest first. `i`/`date` index the bars the
    timeline counts on (weekly bars for "long"); `date` is that bar's last trading day."""
    bars, thr = TIMELINES[timeline]
    d, c = weekly(dates, closes) if bars == "weekly" else (list(dates), list(closes))
    conf = [p for p in zigzag(d, c, thr) if p.confirmed]
    out = []
    for k in range(5, len(conf)):
        six = conf[k - 5:k + 1]
        up = six[0].kind == "L"
        pr = [p.price for p in six]
        rules = check_rules(pr, up)
        kind = "complete5" if all(rules.values()) else ("diagonal5" if _diagonal(pr, up) else None)
        if kind is None:
            continue
        ratios, clean = ratios_and_clean(pr, up)
        i = six[-1].confirm_i
        out.append({"kind": kind, "direction": "up" if up else "down", "i": i, "date": d[i],
                    "prices": pr, "p4": pr[4], "clean": clean, "timeline": timeline})
    return out


STAGE_TEXT = {"in_wave3": "waves 1-2 done, wave 3 under way", "in_wave5": "waves 1-4 done, wave 5 under way",
              "complete5": "5 waves done", "diagonal5": "5 waves done as an ending diagonal (wave 4 overlaps wave 1)"}


def describe(st: WaveState) -> str:
    """One plain-text line a person can check on a chart: scale, direction, stage, each pivot, ratios."""
    if not st.stage:
        return ""
    bars, thr = TIMELINES[st.timeline]
    pts = " -> ".join(f"{p.kind} {p.price:.2f} ({p.date})" for p in st.pivots)
    txt = (f"{st.timeline} ({bars} closes, {thr:.0%} swings): {st.direction} impulse, {STAGE_TEXT[st.stage]}. "
           f"Pivots p0..p{len(st.pivots) - 1}: {pts}. Last {st.last_price:.2f} ({st.last_date}).")
    if st.target is not None:
        prog = f", {st.progress:.0%} of the way" if st.progress is not None else ""
        txt += f" Projected end of the current wave {st.target:.2f}{prog}."
    if st.ratios:
        txt += " Ratios " + ", ".join(f"{k} {v:.3f}" for k, v in st.ratios.items()) + f" (clean {st.clean:.2f})."
    failed = [k for k, v in st.rules.items() if not v]
    txt += " Rules: " + ("all pass." if not failed else "failed " + ", ".join(failed) + ".")
    return txt
