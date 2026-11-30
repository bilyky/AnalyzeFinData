"""
Pre-report rule in the portfolio: skip, or half-size, buys made shortly before an earnings report?
(R&D #132, owner 2026-11-29: "all of them in your order".) Pre-registered 2026-11-29.

R&D #98 step 2 (TRADE_OFF): across stocks, holding through a report roughly doubled the chance of a 15% drop within
10 sessions (7.8% vs 3.8%) and also earned a bit more on average. The owner's bar is risk first. Does a rule that
avoids or halves those buys cut big losses in the GAME's own replay, and at what cost?

REPLAY (as R&D #117, drop_risk_portfolio_study.py)
  portfolio_backtest.simulate on the rule_walkforward panel: today's live entry gates (wf.admit_mask CURRENT) through
  `admit`, the live profile with the breadth downgrade (prod_review_rules_study.live_profiles), the live 1% per-trade
  loss cap, 10 bps a side.
  Pre-report flag for an admitted (symbol, day): the stock's next report first session (Data/earnings_history.json)
  falls in the next PRE_N = 10 sessions after the day.
  Variants: current; skip_pre (flagged rows not admitted); half_pre (flagged buys at half the per-name cap, via
  size_fn).
  R&D #62's draws: N_DRAWS = 50, seed 62, 80% of the symbols, start 0-60 sessions late, split 2025-01-01, each half
  from fresh equity.

DECISION RULE (each variant vs current, per half: share of draws)
  dd_ok     the variant's max drawdown is no deeper than current's
  loss_ok   the variant's share of trades closing 10% or more down is no higher than current's
  cagr_low  the variant's CAGR is below current's
  RISK_HELPS            dd_ok >= 0.8 and loss_ok >= 0.8 in both halves, and cagr_low < 0.8 in at least one half
                        -> propose the rule (its own PR: live calendar coverage first, then the game, shadow first).
  RISK_HELPS_AT_A_COST  the risk conditions hold but cagr_low >= 0.8 in both halves -> report; the owner decides.
  RISK_HURTS            dd_ok <= 0.2 in both halves -> drop the idea.
  INCONCLUSIVE          otherwise -> no change.

REPORTED, NOT JUDGED
  Medians of CAGR, max drawdown, Sharpe, trades and big-loss share per variant and half; how many admitted rows are
  flagged; the full-universe single path.

NOT MEASURED / BIASES
  Assumes the report date is known 10 sessions ahead (the live calendar has a date for few stocks today: a pass also
  needs better coverage before any live use); scores 2023-2026 only (one cycle); today's symbol list; R&D #74
  snapshot dates; no scale-outs, pyramid adds or the 07:00-only stop check.

Usage:
    python scripts/backtesting/pre_report_portfolio_study.py --data-dir <main>/Data --panel <tmp>/wf_panel.pkl
"""
import argparse
import bisect
import datetime
import json
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
sys.path.insert(0, os.path.dirname(os.path.dirname(_HERE)))

import numpy as np

import entry_gates_portfolio as egp
import instruments
import portfolio_backtest as pb
import prod_review_rules_study as prr
import rule_walkforward as wf
import setup_s10_gate_study as sg
from aether.config import CFG

PRE_N = 10
HALF = 0.5
BIG_LOSS_PCT = -10.0
SPLIT = "2025-01-01"
N_DRAWS = 50
PASS = 0.8
FAIL = 0.2
VARIANTS = ("current", "skip_pre", "half_pre")


def pre_report_flags(syms, days, calendar, sessions_by_sym) -> np.ndarray:
    """True where the symbol's next report first session is within PRE_N sessions after the day."""
    pos = {d: i for i, d in enumerate(calendar)}
    idx_by_sym = {s: sorted(pos[x] for x in ses if x in pos) for s, ses in sessions_by_sym.items()}
    out = np.zeros(len(syms), dtype=bool)
    for k, (s, d) in enumerate(zip(syms, days, strict=True)):
        i = pos.get(d)
        lst = idx_by_sym.get(s)
        if i is None or not lst:
            continue
        j = bisect.bisect_right(lst, i)
        out[k] = j < len(lst) and lst[j] - i <= PRE_N
    return out


def half_size_fn(flagged: frozenset):
    return lambda sym, day: HALF if (sym, day) in flagged else 1.0


def big_loss_share(trades: list) -> float | None:
    return (sum(t["ret_pct"] <= BIG_LOSS_PCT for t in trades) / len(trades)) if trades else None


def summarize(res: dict) -> dict:
    m = pb.metrics(res)
    if m:
        m["big_loss_share"] = big_loss_share(res["trades"])
    return m


def rates(per_draw: list, v: str) -> dict:
    out = {}
    for half in ("train", "test"):
        rows = [d[half] for d in per_draw if d[half].get(v) and d[half].get("current")]
        n = len(rows)

        def share(fn, rows=rows, n=n):
            return round(sum(1 for r in rows if fn(r)) / n, 3) if n else None
        out[half] = {
            "n": n,
            "dd_ok": share(lambda r: r[v]["max_drawdown_pct"] >= r["current"]["max_drawdown_pct"]),
            "loss_ok": share(lambda r: (r[v]["big_loss_share"] or 0) <= (r["current"]["big_loss_share"] or 0)),
            "cagr_low": share(lambda r: r[v]["cagr_pct"] < r["current"]["cagr_pct"]),
        }
    return out


def verdict(r: dict) -> str:
    h = [r["train"], r["test"]]
    if any(x[k] is None for x in h for k in ("dd_ok", "loss_ok", "cagr_low")):
        return "INCONCLUSIVE"
    if all(x["dd_ok"] <= FAIL for x in h):
        return "RISK_HURTS"
    if all(x["dd_ok"] >= PASS and x["loss_ok"] >= PASS for x in h):
        return "RISK_HELPS_AT_A_COST" if all(x["cagr_low"] >= PASS for x in h) else "RISK_HELPS"
    return "INCONCLUSIVE"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.strip().split("\n")[0])
    ap.add_argument("--data-dir", required=True)
    ap.add_argument("--panel", required=True, help="pickle cache of the rule_walkforward panel (outside Data/)")
    ap.add_argument("--draws", type=int, default=N_DRAWS)
    ap.add_argument("--max-symbols", type=int, default=None, help="smoke test (don't read results)")
    a_ = ap.parse_args(argv)
    rows = wf.build_panel(a_.data_dir, a_.panel)
    if a_.max_symbols:
        keep = set(sorted({r[1] for r in rows})[:a_.max_symbols]) | {"SPY"}
        rows = [r for r in rows if r[1] in keep]
    a = wf.to_arrays(rows)
    panel = {}
    for r in rows:
        panel.setdefault(r[1], {})[r[0]] = [r[2], r[4]]
    symbols = sorted(set(panel) | {"SPY"})
    ohlcv_dir = os.path.join(a_.data_dir, "Symbol_full")
    raw = {s: sg._load(ohlcv_dir, s) for s in set(symbols) | {"RSP"}}
    bars = {s: b for s in symbols if raw.get(s) and (b := pb.bars_from_series(raw[s]))}
    first, last = min(a["day"]), max(a["day"])
    calendar = [d for d in sorted(bars["SPY"]["idx"]) if first <= d <= last]
    excluded = frozenset(s for s in symbols if instruments.is_excluded(s))
    profiles = prr.live_profiles(calendar, panel.get("SPY", {}), raw["SPY"], raw["RSP"])
    with open(os.path.join(a_.data_dir, "earnings_history.json"), encoding="utf-8") as f:
        hist = json.load(f)
    sessions = {s: [e["first_session"] for e in v["events"] if e.get("first_session")] for s, v in hist["symbols"].items()}
    admitted = wf.admit_mask(a, wf.CURRENT)
    pre = pre_report_flags(a["sym"], a["day"], calendar, sessions)
    adm_set = prr.as_set(a, admitted)
    pre_set = prr.as_set(a, admitted & pre)
    admits = {"current": egp.in_set(adm_set), "skip_pre": egp.in_set(adm_set - pre_set), "half_pre": egp.in_set(adm_set)}
    sizes = {"half_pre": half_size_fn(pre_set)}
    kw = {"risk_rules": True, "cost_bps": 10.0, "excluded": excluded, "max_trade_risk_pct": CFG.system_max_trade_risk_pct,
          "profile_fn": profiles.get}

    def table(syms, days):
        sub = {s: panel[s] for s in syms if s in panel}
        return {v: summarize(pb.simulate(sub, bars, days, admit=admits[v], size_fn=sizes.get(v), **kw)) for v in VARIANTS}

    per_draw = []
    for n, path in enumerate(pb.draw_paths(symbols, calendar, a_.draws, split=SPLIT), 1):
        full = [d for d in calendar if d >= path["start"]]
        per_draw.append({"train": table(path["symbols"], [d for d in full if d < SPLIT]),
                         "test": table(path["symbols"], [d for d in full if d >= SPLIT])})
        if n % 10 == 0:
            sg._out(f"  {n}/{a_.draws} draws")
    out_rates = {v: rates(per_draw, v) for v in VARIANTS if v != "current"}
    verdicts = {v: verdict(r) for v, r in out_rates.items()}
    medians = {h: {v: {k: (float(np.median(x)) if (x := [d[h][v][k] for d in per_draw if d[h].get(v) and d[h][v].get(k) is not None]) else None)
                       for k in ("cagr_pct", "max_drawdown_pct", "sharpe", "n_trades", "big_loss_share")}
                   for v in VARIANTS} for h in ("train", "test")}
    single = {v: summarize(pb.simulate(panel, bars, calendar, admit=admits[v], size_fn=sizes.get(v), **kw)) for v in VARIANTS}
    rep = {"run_at": datetime.datetime.now().isoformat(timespec="seconds"), "calendar": [calendar[0], calendar[-1]],
           "symbols": len(symbols), "draws": a_.draws, "smoke": bool(a_.max_symbols),
           "admitted_rows": int(admitted.sum()), "admitted_pre_report": int((admitted & pre).sum()),
           "verdicts": verdicts, "rates": out_rates, "medians": medians, "single_path": single}
    sg._out(json.dumps({k: v for k, v in rep.items() if k != "single_path"}, indent=1, default=str))
    if not a_.max_symbols:
        out = os.path.join(a_.data_dir, f"pre_report_portfolio_study_{datetime.date.today().isoformat()}.json")
        with open(out, "w", encoding="utf-8") as f:
            json.dump(rep, f, indent=1, default=str)
        sg._out(f"wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
