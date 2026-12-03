"""
Feature audit, step D: do the score's "anti-strength" weights hurt? (owner 2026-11-24 / 11-29; task "feature audit").
Pre-registered 2026-11-29.

Today's Short10 / Long60 penalise strength and reward weakness in two groups of inputs:
  TREND    industry_strength and lt_trend: Short10 Weak +2.0 / +1.5, Strong -2.0 / -1.5 (0 in a Bull regime or with a
           setup); Long60 lt_trend Weak +4.0, industry Weak +2.0.
  PATTERN  candlestick, chart and momentum scores taken contrarian: Short10 x -0.30 (momentum +0.15 when positive in
           a breakout regime), Long60 x -0.15.
The pattern-discovery emails of 2026-10-22 and 2026-11-03 showed missed winners penalised for "Strong" trend or
industry and false positives carrying "Weak" ones; R&D #85 found no input with a confirmed signal. This replay
neutralises each group and compares the game's results with today's formula.

VARIANTS (made from today's aether/scoring.py text, every other line unchanged)
  now              today's formula
  trend_neutral    every TREND weight set to 0.0 (6 lines)
  pattern_neutral  every PATTERN coefficient set to 0.0 (8 lines)
  both             both groups set to 0.0

REPLAY (as R&D #126, rules_replay_study.py)
  Each variant's short_score / long_score swapped into backtest_ratings' panel build (2023+, symbols with OHLCV and a
  Chaikin cache); portfolio_backtest.simulate with today's rules (risk rules on, the live 1% cap, 10 bps), identical
  for every variant; R&D #62's draws: 50, seed 62, split 2025-01-01, each half from fresh equity.

DECISION RULE (risk first; rules_replay_study.compare, each variant vs now)
  BETTER_THAN  drawdown no deeper AND CAGR higher in >= 80% of draws on both halves -> propose that weight change
               (its own PR, a live scoring change, shadow first).
  WORSE_THAN   both <= 20% on both halves -> today's weights stay, with the evidence recorded.
  INCONCLUSIVE otherwise -> no change.
  Three variants: a lone pass is checked again before any change.

NOT MEASURED / BIASES
  Gates, exits and profile logic are today's; the simulator lacks scale-outs, pyramid adds and the 07:00-only stop
  check; digit-sum is 0 (as in every replay); one cycle (2023-2026); R&D #74 snapshot dates; today's symbol list.

Usage (reading the real caches from a worktree):
    AETHER_CACHE_DIR=<main>/Data python scripts/backtesting/feature_audit_d_study.py
"""
import argparse
import datetime
import glob
import json
import os
import re
import sys
import tempfile

BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, BASE_DIR)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import numpy as np

import backtest_ratings as _br
import portfolio_backtest as pb
import rules_replay_study as rr
from aether import instruments
from aether.config import CFG

SCORING = os.path.join(BASE_DIR, "aether", "scoring.py")
TREND_LINES = 6
PATTERN_LINES = 8
VARIANTS = ("now", "trend_neutral", "pattern_neutral", "both")
OUT_DIR = os.path.join(BASE_DIR, "Data")

_TREND = re.compile(r"\.get\(pg_fields\.get\('(industry_strength|lt_trend)'")
_PATTERN = re.compile(r"(candlestick_score|chart_score|momentum_score|mom_val)")
_NUM_IN_DICT = re.compile(r"('(?:Weak|Strong|Neutral)':\s*)-?\d+(?:\.\d+)?")
_COEF = re.compile(r"\*\s*-?0\.(?:30|15)\b")


def neutral_trend(src: str) -> tuple[str, int]:
    """Every number in the industry_strength / lt_trend weight dicts set to 0.0; returns (source, lines changed)."""
    out, n = [], 0
    for line in src.split("\n"):
        if _TREND.search(line) and "score +=" in line:
            new = _NUM_IN_DICT.sub(lambda m: m.group(1) + "0.0", line)
            n += new != line
            line = new
        out.append(line)
    return "\n".join(out), n


def neutral_pattern(src: str) -> tuple[str, int]:
    """Every candlestick / chart / momentum coefficient (x -0.30, x -0.15, x 0.15) set to x 0.0."""
    out, n = [], 0
    for line in src.split("\n"):
        if _PATTERN.search(line) and "score +=" in line:
            new = _COEF.sub("* 0.0", line)
            n += new != line
            line = new
        out.append(line)
    return "\n".join(out), n


def variant_sources(src: str) -> dict:
    t, nt = neutral_trend(src)
    p, np_ = neutral_pattern(src)
    b, _ = neutral_pattern(t)
    if nt != TREND_LINES or np_ != PATTERN_LINES:
        raise SystemExit(f"scoring.py changed: {nt} trend lines (want {TREND_LINES}), {np_} pattern lines (want {PATTERN_LINES})")
    return {"now": src, "trend_neutral": t, "pattern_neutral": p, "both": b}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.strip().split("\n")[0])
    ap.add_argument("--draws", type=int, default=rr.N_DRAWS)
    ap.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) - 1))
    ap.add_argument("--max-symbols", type=int, default=None, help="smoke test (don't read results)")
    a = ap.parse_args(argv)
    with open(SCORING, encoding="utf-8") as f:
        sources = variant_sources(f.read())
    ohlcv = {os.path.basename(p)[:-len("_daily.json")] for p in glob.glob(os.path.join(_br.OHLCV_DIR, "*_daily.json"))}
    cached = {d for d in os.listdir(_br.SYM_DIR) if os.path.isdir(os.path.join(_br.SYM_DIR, d))}
    symbols = sorted(ohlcv & cached)
    if a.max_symbols:
        symbols = sorted(set(symbols[:a.max_symbols]) | {"SPY"})
    tmp = tempfile.mkdtemp(prefix="feature_audit_")
    cache_dir = tmp if a.max_symbols else OUT_DIR
    panels = {}
    for v in VARIANTS:
        path = os.path.join(tmp, f"scoring_{v}.py")
        with open(path, "w", encoding="utf-8") as f:
            f.write(sources[v])
        panels[v] = rr.build_version_panel(f"fa_{v}", path, symbols, a.workers, cache_dir)
        pb._out(f"  panel {v}: {len(panels[v])} symbols")
    bars = {s: b for s in symbols if (ts := _br.load_ohlcv(s)) and (b := pb.bars_from_series(ts))}
    first = min(min(v) for v in panels["now"].values() if v)
    calendar = [d for d in sorted(bars["SPY"]["idx"]) if d >= first]
    excluded = frozenset(s for s in symbols if instruments.is_excluded(s))
    kw = {"risk_rules": True, "cost_bps": rr.COST_BPS, "excluded": excluded,
          "max_trade_risk_pct": CFG.system_max_trade_risk_pct}

    def table(syms, days):
        return {v: pb.metrics(pb.simulate({s: panels[v][s] for s in syms if s in panels[v]}, bars, days, **kw))
                for v in VARIANTS}

    per_draw = []
    for n, path in enumerate(pb.draw_paths(symbols, calendar, a.draws, split=rr.SPLIT), 1):
        full = [d for d in calendar if d >= path["start"]]
        per_draw.append({"train": table(path["symbols"], [d for d in full if d < rr.SPLIT]),
                         "test": table(path["symbols"], [d for d in full if d >= rr.SPLIT])})
        if n % 10 == 0:
            pb._out(f"  {n}/{a.draws} draws")
    rates = {v: rr.pair_rates(per_draw, v, "now") for v in VARIANTS if v != "now"}
    verdicts = {v: rr.compare(r) for v, r in rates.items()}
    medians = {h: {v: {k: (float(np.median(x)) if (x := [d[h][v][k] for d in per_draw if d[h].get(v) and d[h][v].get(k) is not None]) else None)
                       for k in ("cagr_pct", "max_drawdown_pct", "sharpe", "n_trades")} for v in VARIANTS}
               for h in ("train", "test")}
    single = {v: pb.metrics(pb.simulate(panels[v], bars, calendar, **kw)) for v in VARIANTS}
    rep = {"run_at": datetime.datetime.now().isoformat(timespec="seconds"), "symbols": len(symbols),
           "calendar": [calendar[0], calendar[-1]], "draws": a.draws, "smoke": bool(a.max_symbols),
           "verdicts": verdicts, "rates": rates, "medians": medians, "single_path": single}
    pb._out(json.dumps({k: v for k, v in rep.items() if k != "single_path"}, indent=1, default=str))
    if not a.max_symbols:
        out = os.path.join(OUT_DIR, f"feature_audit_d_study_{datetime.date.today().isoformat()}.json")
        with open(out, "w", encoding="utf-8") as f:
            json.dump(rep, f, indent=1, default=str)
        pb._out(f"wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
