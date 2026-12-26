"""
R&D #150 - Buying ratio as a buy gate: does admitting only names with a high buying ratio make the game safer or
better? Pre-registered 2026-12-22, before the first run.

Why: the 2026-12-13 re-check of the 11-17 pattern-discovery email (203 weekly dates, 2023-01..2026-11, price-matched
rows) found buying ratio the strongest separator of 20-day returns: top third +0.57 pts vs the date's average
(t 7.9), bottom third -0.55 (t -8.4). It is not used by Short10 or the buy gates (aether/scoring.py short_score does
not read it). Owner 2026-12-21: "test buying ratio as a buy gate".

HONEST LIMIT: that lead was found on the same 2023-2026 snapshots this replay uses (snapshots start 2022-11), so
this is not an out-of-time test. It asks a different question - does the cross-sectional edge survive slots,
ranking by S10 + L60, ATR stops, the loss cap and costs - and a pass is a reason for a shadow period, not a switch.

GATE (an extra entry filter through portfolio_backtest.simulate's `admit` hook; nothing else changes)
  Buying ratio per (symbol, day) from backtest_ratings.process_symbol, the replay's own panel builder (the same
  call that yields its S10 / L60), on today's aether/scoring.py.
  Cut-offs are per day, across every panel symbol that day, so no absolute number is tuned:
    br_top_half   admit if the name's buying ratio >= that day's median
    br_top_third  admit if it is >= that day's 2/3 quantile
  now             no extra gate (today's replay, as R&D #126 / #133)

REPLAY (as R&D #133, feature_audit_d_study.py)
  portfolio_backtest.simulate with today's rules (risk rules on, the live 1% loss cap, 10 bps); R&D #62's draws:
  50, seed 62, split 2025-01-01, each half from fresh equity. Same symbols, bars, calendar and draws for every arm.

DECISION RULE (risk first; rules_replay_study.compare, each gate vs now)
  BETTER_THAN  drawdown no deeper AND CAGR higher in >= 80% of draws on both halves -> propose the gate as its own
               PR, shadow first (log what it would have blocked), then a live switch on the owner's OK.
  WORSE_THAN   both <= 20% on both halves -> no gate; record it.
  INCONCLUSIVE otherwise -> no gate.
  Two arms: if only one passes, it stands only if the other is not WORSE_THAN (a real edge should not reverse
  between a top-half and a top-third cut).

REPORTED, NOT JUDGED: median CAGR / drawdown / Sharpe / trades per arm and half; the single full path; how many
entries each gate blocked.

NOT MEASURED / BIASES: the live Setup / Short10-floor / R/R gates are not in this simulator (as in #126 / #133), so
this tests buying ratio on top of the replay's score threshold, not on top of every live gate; scale-outs,
pyramids and the 07:00-only stop check are not simulated; digit-sum is 0; one market cycle (2023-2026); R&D #74
snapshot dates (rows whose snapshot price is more than 10% off the OHLCV close are skipped by process_symbol);
today's symbol list.

Usage (from a worktree, reading the real caches):
    AETHER_CACHE_DIR=<main>/Data python scripts/backtesting/buying_ratio_gate_study.py
"""
from __future__ import annotations

import argparse
import datetime
import glob
import hashlib
import json
import os
import sys
import tempfile
from concurrent.futures import ProcessPoolExecutor

BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, BASE_DIR)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import numpy as np  # noqa: E402

import backtest_ratings as _br  # noqa: E402
import portfolio_backtest as pb  # noqa: E402
import rules_replay_study as rr  # noqa: E402
from aether import instruments  # noqa: E402
from aether.config import CFG  # noqa: E402

ARMS = ("now", "br_top_half", "br_top_third")
QUANT = {"br_top_half": 0.5, "br_top_third": 2.0 / 3.0}
OUT_DIR = os.path.join(BASE_DIR, "Data")


def symbol_rows(job):
    """(sym, {day: [s10, l60]}, {day: br}) from the replay's panel builder."""
    sym, min_year = job
    ts = _br.load_ohlcv(sym)
    if not ts:
        return sym, {}, {}
    rows = _br.process_symbol(sym, min_year, ts, sorted(ts), keyed=True)
    return sym, {r[0]: [r[2], r[3]] for r in rows}, {r[0]: r[1] for r in rows}


def day_cutoffs(br: dict, q: float) -> dict:
    """{day: q-quantile of buying ratio across every symbol with a row that day}."""
    by_day: dict = {}
    for _sym, d in br.items():
        for day, v in d.items():
            if v is not None:
                by_day.setdefault(day, []).append(v)
    return {day: float(np.quantile(v, q)) for day, v in by_day.items()}


def make_admit(br: dict, cut: dict):
    """admit(sym, day): True when the name has a buying ratio that day and it is >= the day's cut-off."""
    def admit(sym, day):
        v = br.get(sym, {}).get(day)
        c = cut.get(day)
        return v is not None and c is not None and v >= c
    return admit


def counting(admit):
    """Wrap an admit callable to count calls and blocks (reported only)."""
    stats = {"calls": 0, "blocked": 0}

    def f(sym, day):
        ok = admit(sym, day)
        stats["calls"] += 1
        stats["blocked"] += 0 if ok else 1
        return ok
    return f, stats


def decide(verdicts: dict) -> dict:
    """Final call per arm under the two-arm rule."""
    out = {}
    for arm, v in verdicts.items():
        others = [w for a, w in verdicts.items() if a != arm]
        if v == "BETTER_THAN" and any(w == "WORSE_THAN" for w in others):
            out[arm] = "INCONCLUSIVE (other cut reverses)"
        else:
            out[arm] = v
    return out


def build_panel(symbols, workers, cache_dir):
    key = hashlib.sha256(("|".join(symbols) + "|" + str(rr.MIN_YEAR)).encode()
                         + open(os.path.join(BASE_DIR, "aether", "scoring.py"), "rb").read()).hexdigest()[:16]
    cache = os.path.join(cache_dir, f"buying_ratio_gate_panel_{key}.json")
    if os.path.exists(cache):
        with open(cache, encoding="utf-8") as f:
            d = json.load(f)
        return d["scores"], d["br"]
    scores, br = {}, {}
    with ProcessPoolExecutor(max_workers=workers) as ex:
        for sym, s, b in ex.map(symbol_rows, [(s, rr.MIN_YEAR) for s in symbols], chunksize=4):
            if s:
                scores[sym], br[sym] = s, b
    with open(cache, "w", encoding="utf-8") as f:
        json.dump({"scores": scores, "br": br}, f)
    return scores, br


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.strip().split("\n")[0])
    ap.add_argument("--draws", type=int, default=rr.N_DRAWS)
    ap.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) - 1))
    ap.add_argument("--max-symbols", type=int, default=None, help="smoke test (don't read results)")
    a = ap.parse_args(argv)
    ohlcv = {os.path.basename(p)[:-len("_daily.json")] for p in glob.glob(os.path.join(_br.OHLCV_DIR, "*_daily.json"))}
    cached = {d for d in os.listdir(_br.SYM_DIR) if os.path.isdir(os.path.join(_br.SYM_DIR, d))}
    symbols = sorted(ohlcv & cached)
    if a.max_symbols:
        symbols = sorted(set(symbols[:a.max_symbols]) | {"SPY"})
    cache_dir = OUT_DIR if not a.max_symbols else tempfile.mkdtemp(prefix="br_gate_")
    scores, br = build_panel(symbols, a.workers, cache_dir)
    pb._out(f"  panel: {len(scores)} symbols, {sum(len(v) for v in scores.values())} rows")
    cuts = {arm: day_cutoffs(br, q) for arm, q in QUANT.items()}
    bars = {s: b for s in symbols if (ts := _br.load_ohlcv(s)) and (b := pb.bars_from_series(ts))}
    first = min(min(v) for v in scores.values() if v)
    calendar = [d for d in sorted(bars["SPY"]["idx"]) if d >= first]
    excluded = frozenset(s for s in symbols if instruments.is_excluded(s))
    kw = {"risk_rules": True, "cost_bps": rr.COST_BPS, "excluded": excluded,
          "max_trade_risk_pct": CFG.system_max_trade_risk_pct}
    blocked = {arm: {"calls": 0, "blocked": 0} for arm in QUANT}

    def run(arm, syms, days):
        panel = {s: scores[s] for s in syms if s in scores}
        if arm == "now":
            return pb.metrics(pb.simulate(panel, bars, days, **kw))
        adm, st = counting(make_admit(br, cuts[arm]))
        res = pb.metrics(pb.simulate(panel, bars, days, admit=adm, **kw))
        blocked[arm]["calls"] += st["calls"]
        blocked[arm]["blocked"] += st["blocked"]
        return res

    per_draw = []
    for n, path in enumerate(pb.draw_paths(symbols, calendar, a.draws, split=rr.SPLIT), 1):
        full = [d for d in calendar if d >= path["start"]]
        tr = [d for d in full if d < rr.SPLIT]
        te = [d for d in full if d >= rr.SPLIT]
        per_draw.append({"train": {arm: run(arm, path["symbols"], tr) for arm in ARMS},
                         "test": {arm: run(arm, path["symbols"], te) for arm in ARMS}})
        if n % 10 == 0:
            pb._out(f"  {n}/{a.draws} draws")
    rates = {arm: rr.pair_rates(per_draw, arm, "now") for arm in ARMS if arm != "now"}
    verdicts = {arm: rr.compare(r) for arm, r in rates.items()}
    final = decide(verdicts)
    medians = {h: {arm: {k: (float(np.median(x)) if (x := [d[h][arm][k] for d in per_draw
                                                           if d[h].get(arm) and d[h][arm].get(k) is not None])
                             else None)
                         for k in ("cagr_pct", "max_drawdown_pct", "sharpe", "n_trades")} for arm in ARMS}
               for h in ("train", "test")}
    single = {arm: run(arm, list(scores), calendar) for arm in ARMS}
    rep = {"rnd": 150, "run_at": datetime.datetime.now().isoformat(timespec="seconds"), "symbols": len(scores),
           "calendar": [calendar[0], calendar[-1]], "draws": a.draws, "smoke": bool(a.max_symbols),
           "verdicts": verdicts, "final": final, "rates": rates, "medians": medians, "blocked": blocked,
           "single_path": single}
    pb._out(json.dumps({k: v for k, v in rep.items() if k != "single_path"}, indent=1, default=str))
    pb._out("single path: " + json.dumps({arm: {k: single[arm].get(k) for k in ("cagr_pct", "max_drawdown_pct",
                                                                              "sharpe", "n_trades")}
                                          for arm in ARMS}, default=str))
    if not a.max_symbols:
        out = os.path.join(OUT_DIR, f"buying_ratio_gate_study_{datetime.date.today().isoformat()}.json")
        with open(out, "w", encoding="utf-8") as f:
            json.dump(rep, f, indent=1, default=str)
        pb._out(f"wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
