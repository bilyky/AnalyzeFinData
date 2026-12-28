"""Momentum top 10 in shadow (R&D #145; owner 2026-12-21: "yes" to a shadow of the momentum list).

R&D #145 ran a monthly momentum top 10 through the live portfolio rules from 2012 on and it passed its pre-registered
rule (CAGR 25.4% vs SPY 12.4%, above every volatility-matched random list), but most of the gain came from a few
stocks. So it is not wired: each month the list is recorded here and later scored against what followed. It places no
order and adds no score.

Pure: bars come in as ``{symbol: (dates, closes)}`` (split-adjusted, oldest first); nothing is read here.

The rule, as in ``scripts/backtesting/momentum_stops_study.py``:
  as_of  = the last trading day of the last COMPLETE month (a later bar in a newer month exists), so the list is the
           one the study would have formed at that close;
  mom    = close[as_of - 21 sessions] / close[as_of - 252 sessions] - 1 (12-month return skipping the last month);
  vol60  = std of the last 60 daily % returns (reported: the study's picks were high-volatility names);
  list   = the TOP highest mom among symbols with a bar on as_of and at least LOOKBACK + 1 bars.
Scoring: each pick's return over HORIZON sessions after as_of minus SPY's, from today's bars (so a later split is
already adjusted); descriptive only.

REVIEW RULE (owner 2026-12-21 "yes"; fixed before the first live list). One list a month swings widely (backtest
single-list 5th-95th percentile -10.2 to +20.8 points), and confirming the edge from live lists alone would take about
36 months, so the shadow's job is to catch a break, not to prove the backtest. The bands are the backtest's own
distribution of this score (178 monthly lists 2012-01..2026-10, the same years the study used, so somewhat flattering):
  WAIT   fewer than 6 scored lists;
  RED    the mean of the last 12 lists is below RED_12 (the backtest's 5th percentile of 12-list means): the edge
         looks broken -> flag it on the roadmap and stop considering it for money;
  AMBER  the mean of the last 6 lists is below AMBER_6 (the 5th percentile of 6-list means): watch;
  GREEN  otherwise.
  Going live is never automatic: ``eligible_for_owner_review`` is True only with at least 12 scored lists and a
  12-list mean at or above GO_12 (the backtest's 10th percentile); then the owner decides, and any money goes in small
  and under the study's stops.
"""
from __future__ import annotations

from dataclasses import dataclass

RULE = "R&D #145"
TOP = 10
LOOKBACK = 252
SKIP = 21
VOL_WIN = 60
HORIZON = 20
AMBER_6 = -1.40       # backtest 5th percentile of 6-list means (points vs SPY per 20 sessions)
RED_12 = -0.06        # backtest 5th percentile of 12-list means
GO_12 = 0.60          # backtest 10th percentile of 12-list means
MIN_LISTS = 6
GO_MIN_LISTS = 12


@dataclass(frozen=True)
class Pick:
    symbol: str
    mom: float
    vol60: float
    close: float


@dataclass(frozen=True)
class MomentumList:
    as_of: str
    recorded_on: str
    universe: int
    picks: tuple
    rule: str = RULE

    def to_dict(self) -> dict:
        return {"as_of": self.as_of, "recorded_on": self.recorded_on, "rule": self.rule, "universe": self.universe,
                "picks": [{"symbol": p.symbol, "mom": round(p.mom, 6), "vol60": round(p.vol60, 4),
                           "close": p.close} for p in self.picks]}

    @classmethod
    def from_dict(cls, d: dict) -> MomentumList:
        return cls(as_of=d["as_of"], recorded_on=d.get("recorded_on", ""), universe=int(d.get("universe", 0)),
                   rule=d.get("rule", RULE),
                   picks=tuple(Pick(p["symbol"], float(p["mom"]), float(p["vol60"]), float(p["close"]))
                               for p in d.get("picks", [])))


def signal(closes: list) -> tuple | None:
    """(mom, vol60) on the last close, or None when the history is too short or has a non-positive price."""
    i = len(closes) - 1
    if i < LOOKBACK:
        return None
    if closes[i - LOOKBACK] <= 0 or closes[i - SKIP] <= 0:
        return None
    mom = closes[i - SKIP] / closes[i - LOOKBACK] - 1
    r = [closes[k] / closes[k - 1] - 1 for k in range(i - VOL_WIN + 1, i + 1) if closes[k - 1] > 0]
    if len(r) < VOL_WIN // 2:
        return None
    m = sum(r) / len(r)
    vol = (sum((x - m) ** 2 for x in r) / (len(r) - 1)) ** 0.5 * 100
    return mom, vol


def last_complete_month_end(dates: list) -> str | None:
    """The last date of the newest month that is followed by a bar in a later month (sorted ISO dates)."""
    for k in range(len(dates) - 1, 0, -1):
        if dates[k][:7] != dates[k - 1][:7]:
            return dates[k - 1]
    return None


def build_list(as_of: str, bars: dict, recorded_on: str) -> MomentumList:
    """The momentum list at ``as_of``, from bars up to and including that day only."""
    rows = []
    universe = 0
    for sym, (dates, closes) in bars.items():
        n = _upto(dates, as_of)
        if n == 0 or dates[n - 1] != as_of:
            continue
        sv = signal(closes[:n])
        if sv is None:
            continue
        universe += 1
        rows.append(Pick(sym, sv[0], sv[1], float(closes[n - 1])))
    rows.sort(key=lambda p: (-p.mom, p.symbol))
    return MomentumList(as_of=as_of, recorded_on=recorded_on, universe=universe, picks=tuple(rows[:TOP]))


def _upto(dates: list, day: str) -> int:
    """How many dates are <= day (dates sorted)."""
    lo, hi = 0, len(dates)
    while lo < hi:
        mid = (lo + hi) // 2
        if dates[mid] <= day:
            lo = mid + 1
        else:
            hi = mid
    return lo


def score(lists: list, bars: dict, spy: tuple, h: int = HORIZON) -> dict:
    """Each list's mean excess return over SPY for the h sessions after as_of (%), once SPY has those sessions.

    ``bars`` / ``spy`` are today's (dates, closes). A pick with no bar on as_of or on the exit day is left out of its
    list's mean. Returns {"lists": [...], "scored": n, "mean_excess": %, "share_beating_spy": 0..1}."""
    sd, sc = spy
    sidx = {d: i for i, d in enumerate(sd)}
    out = []
    for lst in lists:
        i = sidx.get(lst.as_of)
        if i is None or i + h >= len(sd):
            out.append({"as_of": lst.as_of, "status": "pending"})
            continue
        exit_day = sd[i + h]
        spy_ret = sc[i + h] / sc[i] - 1
        ex = []
        for p in lst.picks:
            d, c = bars.get(p.symbol, ([], []))
            idx = {x: k for k, x in enumerate(d)}
            a, b = idx.get(lst.as_of), idx.get(exit_day)
            if a is None or b is None or c[a] <= 0:
                continue
            ex.append((c[b] / c[a] - 1 - spy_ret) * 100)
        out.append({"as_of": lst.as_of, "status": "scored" if ex else "no_prices", "exit": exit_day,
                    "n": len(ex), "mean_excess": round(sum(ex) / len(ex), 3) if ex else None})
    done = [r["mean_excess"] for r in out if r.get("mean_excess") is not None]
    return {"lists": out, "scored": len(done), "mean_excess": round(sum(done) / len(done), 3) if done else None,
            "share_beating_spy": round(sum(1 for x in done if x > 0) / len(done), 3) if done else None}


def review(card: dict) -> dict:
    """The review status of a scorecard (see REVIEW RULE): WAIT / GREEN / AMBER / RED, the 6- and 12-list means, and
    whether the record is ready for the owner to consider money (never a decision by itself)."""
    xs = [r["mean_excess"] for r in card.get("lists", []) if r.get("mean_excess") is not None]
    m6 = round(sum(xs[-6:]) / 6, 3) if len(xs) >= 6 else None
    m12 = round(sum(xs[-12:]) / 12, 3) if len(xs) >= 12 else None
    if len(xs) < MIN_LISTS:
        status = "WAIT"
    elif m12 is not None and m12 < RED_12:
        status = "RED"
    elif m6 < AMBER_6:
        status = "AMBER"
    else:
        status = "GREEN"
    return {"status": status, "scored": len(xs), "mean_last_6": m6, "mean_last_12": m12,
            "bands": {"amber_6": AMBER_6, "red_12": RED_12, "go_12": GO_12},
            "eligible_for_owner_review": len(xs) >= GO_MIN_LISTS and m12 is not None and m12 >= GO_12}
