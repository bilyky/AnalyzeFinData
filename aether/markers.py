"""Markers: named market patterns kept for study and validation (owner 2026-12-02: "call them signals or markers and
save them for study, and validation; also show them on the web UI").

A marker is a pure rule on a fund's closes that a study found worth watching. It places no order and adds no score;
the owner's paused ride (scripts/monitoring/invest_plan.py) may name one as a manual buy trigger (2026-12-03).
Each marker is defined once here, with the study behind it, and is used in three places:

  * the live record (validation): each Oracle run logs, per fund, whether the marker fired on the last bar, through
    ``aether/marker_log.py`` (the only writer of ``Data/marker_shadow.jsonl``); :func:`score_shadow` reads it back;
  * the history (study): :func:`history` recomputes every past firing from the bars, with the next-day return, so
    the record can be checked without waiting;
  * the web UI (Research -> Markers) and the Oracle email, through :func:`view` and :func:`record_today`.

Markers are pure: bars come in (``load_bars(symbol) -> (dates, highs, lows, closes)``) and the live record goes
through the ``SignalLog`` port (``aether/marker_log.py`` is its JSON-lines adapter); nothing is read inside.
Planned home (plans/aether-services-progress.json): the research service's domain, when S6 (PR #334) lands.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

from aether import patterns
from aether.services.research.domain import index_signals

HISTORY_DAYS = 504          # the table's recent window: about two years of sessions
CHART_DAYS = 250            # the chart's window: about one year of sessions


class SignalLog(Protocol):
    """Port for the markers' live record (adapter: aether.marker_log)."""
    def record(self, symbol: str, date: str, close: float, red_streak: int, fired: bool, rule: str) -> dict: ...
    def log(self, entries: list) -> None: ...
    def read(self) -> list: ...


@dataclass(frozen=True)
class Marker:
    id: str
    name: str
    rule: str                    # the R&D item (also the shadow log's "rule" key)
    funds: tuple
    horizon: int                 # sessions the study held after the marker
    detect: object               # closes -> bool, on the last close
    lookback: int                # closes `detect` needs (history passes only these)
    describe: str
    study: dict = field(default_factory=dict)   # {fund: the study's result, plain text}
    status: str = "shadow"
    kind: str = "event"          # "event": a one-bar trigger; "state": holds for many bars (alerts only on the first)


MARKERS = {
    "rubber_band": Marker(
        id="rubber_band", name="Rubber band", rule="R&D #138", funds=("SPY", "QQQ"), horizon=1,
        detect=patterns.rubber_band_day, lookback=patterns.RUBBER_BAND_RED_N + 2,
        describe="The 3rd red close in a row. In 1999-2026 the next day beat a normal day; holding 2 or 5 days did not.",
        study={"SPY": "+0.17% next day vs a normal day (t 2.6, n 361; fragile: 2015-2022 +0.06%)",
               "QQQ": "+0.38% next day vs a normal day (t 3.2, n 348; positive in all four eras)"}),
    "rsi2": Marker(
        id="rsi2", name="RSI(2) dip", rule="R&D #152 RSI(2)", funds=("SPY",), horizon=3,
        detect=index_signals.connors_rsi2_entry, lookback=index_signals.RSI2_LOOKBACK,
        describe="Connors' entry: the close is above its 200-day mean and RSI(2) is below 5. Connors sells at the first "
                 "close above the 5-day mean (about 3 sessions on average); the record scores the next 3 sessions.",
        study={"SPY": "S&P 500 since 2009: 82 trades, 80% winners, +0.62% per trade (mean hold 3.2 sessions) vs +0.13% "
                      "for random trades of the same length (p 0.001); before 2009 weaker (+0.26% vs +0.18%)"}),
    "below_golden_cross": Marker(
        id="below_golden_cross", name="Below golden cross", rule="R&D #152 golden cross", funds=("SPY",), horizon=20,
        detect=index_signals.below_golden_cross, lookback=index_signals.CROSS_LOOKBACK, kind="state",
        describe="SPY's 50-day mean is below its 200-day mean (risk-off). The study stayed in cash while this held; "
                 "the record compares the next 20 sessions on these days with the other days.",
        study={"SPY": "S&P 500 1950 on: in cash while this held, worst drawdown -33.9% vs -56.8% buy-and-hold, Sharpe "
                      "0.67 vs 0.58, CAGR 7.5% vs 8.2% (cash at 0%)"}),
    "reclaim_200": Marker(
        id="reclaim_200", name="Back above 200-day", rule="owner 2026-12-28 reclaim_200", funds=("SPY",), horizon=60,
        detect=index_signals.reclaim_200, lookback=index_signals.RECLAIM_LOOKBACK,
        describe="SPY closes above its 200-day mean after 10 or more closes at or below it (owner 2026-12-28, from "
                 "Chaikin's 12-28 'all-clear buy signal'). The record scores the next 60 sessions.",
        study={"SPY": "SPY 2000-2026, descriptive (not judged): 29 firings; next 60 sessions median +4.08% (19 of 28 up) "
                      "vs +2.99% on any day; next 20 sessions median +0.37% (15 of 28 up)"}),
    "double_bottom_w": Marker(
        id="double_bottom_w", name="Double bottom (W)", rule="owner 2026-12-28 double_bottom_w", funds=("SPY",),
        horizon=60, detect=index_signals.double_bottom_w, lookback=index_signals.W_LOOKBACK,
        describe="Two lows within 2% of each other at least 10 sessions apart, after a fall of 7% or more, and SPY's "
                 "first close above the peak between them (owner 2026-12-28). The record scores the next 60 sessions.",
        study={"SPY": "SPY 2000-2026, descriptive: 3 firings (2016-02-22, 2022-10-24, 2026-12-24); too few to judge"}),
}


def history(marker: Marker, dates: list, closes: list) -> list:
    """Every bar where the marker fired, oldest first: date, close, and the return over the next `horizon` sessions
    (None for the latest bars, whose window hasn't passed)."""
    out = []
    h = marker.horizon
    for i in range(1, len(closes)):
        if marker.detect(closes[max(0, i - marker.lookback + 1):i + 1]):
            nxt = (closes[i + h] / closes[i] - 1) * 100 if i + h < len(closes) else None
            out.append({"date": dates[i], "close": closes[i], "next_pct": nxt})
    return out


def _mean(xs):
    xs = [x for x in xs if x is not None]
    return {"n": len(xs), "mean_pct": (sum(xs) / len(xs)) if xs else None}


def fund_view(marker: Marker, dates: list, closes: list, shadow_score: dict | None = None) -> dict:
    """One marker on one fund: today, the recent record (fired days vs all days, same window) and the shadow log."""
    if len(closes) < 2:
        return {"fund": None, "error": "no bars"}
    h = marker.horizon
    start = max(0, len(closes) - HISTORY_DAYS)
    fired = [e for e in history(marker, dates, closes) if e["date"] >= dates[start]]
    all_days = [(closes[i + h] / closes[i] - 1) * 100 for i in range(start, len(closes) - h)]
    return {"last_bar": dates[-1], "last_close": closes[-1], "fired_today": bool(marker.detect(closes)),
            "red_streak": patterns.red_close_streak(closes),
            "recent": {"from": dates[start], "fired": _mean([e["next_pct"] for e in fired]), "all_days": _mean(all_days)},
            "recent_events": list(reversed(fired))[:12],
            "chart": chart_series(marker, dates, closes),
            "shadow": shadow_score or {}}


def chart_series(marker: Marker, dates: list, closes: list, days: int = CHART_DAYS) -> dict:
    """The last `days` closes and every firing in that window, with its outcome (for the web chart and the PNG)."""
    start = max(0, len(closes) - days)
    events = [e for e in history(marker, dates, closes) if e["date"] >= dates[start]] if closes else []
    return {"dates": dates[start:], "closes": closes[start:], "events": events}


def view(load_bars, signal_log: SignalLog) -> dict:
    """Every marker on every fund, for the web UI. load_bars(symbol) -> (dates, highs, lows, closes)."""
    shadow_entries = signal_log.read()
    out = []
    for m in MARKERS.values():
        funds, series = [], {}
        for sym in m.funds:
            dates, _h, _l, closes = load_bars(sym)
            series[sym] = (dates, closes)
        scores = score_shadow(shadow_entries, {s: dict(zip(d, c, strict=True)) for s, (d, c) in series.items()},
                              rule=m.rule, h=m.horizon)
        for sym, (dates, closes) in series.items():
            v = fund_view(m, dates, closes, scores.get(sym))
            v["fund"] = sym
            v["study"] = m.study.get(sym)
            funds.append(v)
        out.append({"id": m.id, "name": m.name, "rule": m.rule, "horizon": m.horizon, "status": m.status,
                    "describe": m.describe, "funds": funds})
    return {"markers": out}


def score_shadow(entries: list, closes_by_symbol: dict, rule: str, h: int = 1) -> dict:
    """Per symbol: the mean h-session return after the logged bars where the marker fired vs after the other logged
    bars. One entry per (symbol, date) counts (the last one logged); bars whose h sessions haven't passed are
    skipped. Pure; descriptive only, with n."""
    last = {}
    for e in entries:
        if e.get("rule") == rule and "fired" in e:
            last[(e["symbol"], e["date"])] = e
    out = {}
    for (sym, date), e in sorted(last.items()):
        series = closes_by_symbol.get(sym) or {}
        days = sorted(d for d in series if d >= date)
        if len(days) <= h or days[0] != date:
            continue
        r = series[days[h]] / series[days[0]] - 1
        g = out.setdefault(sym, {"fired": [], "other": []})
        g["fired" if e["fired"] else "other"].append(r)
    return {s: {k: {"n": len(v), "mean": (sum(v) / len(v)) if v else None} for k, v in g.items()} for s, g in out.items()}


def record_today(load_bars, signal_log: SignalLog) -> tuple:
    """(shadow entries for every marker and fund on its last bar, [(marker, fund, date) to alert on]).
    Every bar is logged; a "state" marker alerts only on the bar it turns on, not on every bar it holds."""
    entries, fired = [], []
    for m in MARKERS.values():
        for sym in m.funds:
            dates, _h, _l, closes = load_bars(sym)
            if len(closes) < 4:
                continue
            hit = bool(m.detect(closes))
            entries.append(signal_log.record(sym, dates[-1], closes[-1], patterns.red_close_streak(closes), hit, rule=m.rule))
            if hit and (m.kind != "state" or not m.detect(closes[:-1])):
                fired.append((m, sym, dates[-1]))
    return entries, fired
