"""Momentum top 10 as a paper portfolio (R&D #145; owner 2026-12-31: "yes, set up momentum top 10 as a second paper
portfolio"). It runs next to the AI game so the two can be compared on the same days. It places no order and changes
no score; nothing here reads or writes the game's file.

The rules are R&D #145's, unchanged (``scripts/backtesting/momentum_stops_study.py``, which passed its pre-registered
rule on 2012-2026): each month's last trading day, the 10 names with the highest 12-month return skipping the last
month; orders fill at the next open; 2.5x ATR stop (1.5x when SPY closes below its 200-day average, which also cuts the
book to 3 slots, 10% per name and a 50% cash floor; otherwise 5 slots plus slot expansion, 15% per name, 20% cash);
each buy trimmed so a stop-out loses at most the live per-trade cap of equity; 10 bps per side; the book changes at
month ends plus stop-outs. The replay itself is the study's simulator (``portfolio_backtest.simulate``), reached only
through the ``PaperReplay`` port.

START / INITIAL match the game's first day and starting capital, so the curves start together. Every day the replay
runs again from START over today's bars. The log keeps one row per bar day and is append-only, so a row written on its
own day stays as it was (the live record). Rows for days before the first recording are written once, flagged
``backfill``: they are the same rules replayed with hindsight of the data, not a live record.

Pure: everything comes in as arguments.
"""
from __future__ import annotations

RULE = "R&D #145"
START = "2026-06-17"   # the AI game's first day (ai_portfolio_game.json start_date)
INITIAL = 10_000.0     # the game's starting capital (aether.bootstrap.STARTING_CAPITAL)


def snapshot_rows(replay: dict, logged_days: set, recorded_on: str, first_record: bool,
                  game_equity: float | None = None) -> list[dict]:
    """New log rows from one replay: a row for each curve day not yet logged.

    replay: {"curve": [(day, equity, invested)], "trades": [...], "positions": {sym: {...}}, "spy": (dates, opens,
    closes)}, as the replay port returns. On the first recording every missing day before the last is a backfill row;
    after that, a missing earlier day (a day the task did not run) is also a backfill row. Only the last day carries
    the open book and, when given, the game's equity read that day (a reading for the comparison chart; the game keeps
    no daily equity history of its own). ``spy`` on each row is SPY as $INITIAL bought at the first day's open."""
    curve = replay.get("curve") or []
    if not curve:
        return []
    last = curve[-1][0]
    spy_value = _spy_values(replay.get("spy"), curve[0][0])
    exits = {}
    for t in replay.get("trades") or []:
        exits.setdefault(t["exit_date"], []).append(t)
    rows = []
    for day, equity, invested in curve:
        if day in logged_days:
            continue
        row = {"day": day, "rule": RULE, "start": START, "initial": INITIAL,
               "equity": round(equity, 2), "invested": round(invested, 2), "cash": round(equity - invested, 2),
               "recorded_on": recorded_on, "backfill": first_record or day != last,
               "exits": [{"symbol": t["symbol"], "reason": t["reason"], "ret_pct": t["ret_pct"]}
                         for t in exits.get(day, [])]}
        if day in spy_value:
            row["spy"] = spy_value[day]
        if day == last and game_equity is not None:
            row["game_equity"] = round(float(game_equity), 2)
        if day == last:
            row["positions"] = [{"symbol": s, "qty": round(p["qty"], 4), "entry": round(p["entry"], 4),
                                 "entry_date": p["entry_date"], "stop": round(p["stop"], 4) if p["stop"] else None,
                                 "last": round(p["last"], 4)}
                                for s, p in sorted((replay.get("positions") or {}).items())]
        rows.append(row)
    return rows


def summary(replay: dict, spy: tuple, game_equity: float | None = None) -> dict:
    """The paper portfolio today vs SPY (from the first day's open to the last close) and vs the game's equity when
    given. spy: (dates, opens, closes), split-adjusted. Returns are in %."""
    curve = replay.get("curve") or []
    if not curve:
        return {"status": "no_data"}
    day0, last_day, equity = curve[0][0], curve[-1][0], curve[-1][1]
    trades = replay.get("trades") or []
    out = {"status": "ok", "start": day0, "as_of": last_day, "initial": INITIAL, "equity": round(equity, 2),
           "return_pct": round((equity / INITIAL - 1) * 100, 2),
           "cash": round(equity - curve[-1][2], 2), "invested": round(curve[-1][2], 2),
           "max_drawdown_pct": round(max_drawdown(curve) * 100, 2),
           "trades_closed": len(trades), "stop_exits": sum(1 for t in trades if t["reason"] == "stop"),
           "winners": sum(1 for t in trades if t["ret_pct"] > 0),
           "open": sorted((replay.get("positions") or {}).keys())}
    dates, opens, closes = spy
    idx = {d: i for i, d in enumerate(dates)}
    if day0 in idx and last_day in idx and opens[idx[day0]] > 0:
        out["spy_return_pct"] = round((closes[idx[last_day]] / opens[idx[day0]] - 1) * 100, 2)
    if game_equity is not None:
        out["game_equity"] = round(float(game_equity), 2)
        out["game_return_pct"] = round((float(game_equity) / INITIAL - 1) * 100, 2)
    return out


def _spy_values(spy, day0: str) -> dict:
    """{day: SPY as INITIAL dollars bought at day0's open}, {} when SPY has no usable open that day."""
    if not spy:
        return {}
    dates, opens, closes = spy
    idx = {d: i for i, d in enumerate(dates)}
    i0 = idx.get(day0)
    if i0 is None or opens[i0] <= 0:
        return {}
    return {d: round(INITIAL * closes[i] / opens[i0], 2) for d, i in idx.items() if d >= day0}


def view(rows: list[dict], game_now: float | None = None, game_as_of: str | None = None) -> dict:
    """The comparison view from the log alone (no replay): one point per logged day (paper equity, SPY as dollars,
    the game's equity where a row recorded it), the latest book and exits, and a summary of the three. ``game_now``
    is the game's equity right now, shown when the log has no reading yet."""
    rows = sorted((r for r in rows if r.get("day")), key=lambda r: r["day"])
    if not rows:
        return {"status": "no_data", "start": START, "initial": INITIAL, "points": [], "game_now": game_now}
    last = rows[-1]
    points = [{"day": r["day"], "paper": r.get("equity"), "spy": r.get("spy"), "game": r.get("game_equity"),
               "backfill": bool(r.get("backfill"))} for r in rows]
    read_on = {r["day"]: r.get("recorded_on") or r["day"] for r in rows if r.get("game_equity") is not None}
    exits = [dict(e, day=r["day"]) for r in rows for e in r.get("exits") or []]
    game_pts = [p for p in points if p["game"] is not None]
    game_latest = game_pts[-1]["game"] if game_pts else game_now
    game_day = read_on[game_pts[-1]["day"]] if game_pts else game_as_of   # the day the reading was taken
    peak, dd = 0.0, 0.0
    for p in points:
        if p["paper"] is not None:
            peak = max(peak, p["paper"])
            dd = min(dd, p["paper"] / peak - 1) if peak > 0 else dd

    def ret(v):
        return round((v / INITIAL - 1) * 100, 2) if v is not None else None

    return {"status": "ok", "start": rows[0]["day"], "as_of": last["day"], "initial": INITIAL, "rule": RULE,
            "points": points, "positions": last.get("positions") or [],
            "exits": exits[-20:],
            "summary": {"paper": {"value": last.get("equity"), "return_pct": ret(last.get("equity")),
                                  "max_drawdown_pct": round(dd * 100, 2), "cash": last.get("cash"),
                                  "closed_trades": len(exits),
                                  "stop_exits": sum(1 for e in exits if e.get("reason") == "stop")},
                        "spy": {"value": last.get("spy"), "return_pct": ret(last.get("spy"))},
                        "game": {"value": game_latest, "return_pct": ret(game_latest), "as_of": game_day}},
            "rows": {"total": len(rows), "live": sum(1 for r in rows if not r.get("backfill")),
                     "first_live": next((r["day"] for r in rows if not r.get("backfill")), None)}}


def max_drawdown(curve: list) -> float:
    """Deepest fall from a running peak of equity, as a negative fraction (0.0 when it never fell)."""
    peak, worst = 0.0, 0.0
    for _day, equity, _inv in curve:
        peak = max(peak, equity)
        if peak > 0:
            worst = min(worst, equity / peak - 1)
    return worst
