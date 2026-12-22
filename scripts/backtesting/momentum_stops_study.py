"""
Momentum top 10 run through the live portfolio rules, vs random picks of equally volatile stocks (R&D #145;
owner 2026-12-21 "yes" to the momentum follow-up of #140). Pre-registered 2026-12-21, pushed before the first run.

WHY
  In #140 a plain momentum top 10 beat both the learned forecaster and the whole universe (+3.14 points per 20
  sessions vs the universe, t 4.04). That was reported, not judged, and two things could explain it without any
  edge: (1) both lists were high-volatility names (87th-90th percentile), which earn more in rising markets and
  are the names most likely to be missing from the cache after a crash (survivorship); (2) it ignored our risk
  rules (ATR stops, loss cap, cash buffer). This study runs the list through the live rules and compares it with
  random picks drawn from the SAME high-volatility pool, so volatility and survivorship hit both sides.

SIGNAL (known at the decision close; price data only)
  At each month's last SPY trading day d, for every cached symbol with >= 253 bars up to d (SPY, instruments.
  is_excluded and the stale copies of renamed tickers MGPI, IAC, EVTV left out):
    mom   = close[d-21] / close[d-252] - 1          (12-month return skipping the last month; #140's mom_12_1
                                                     minus SPY, which ranks the same within a day)
    vol60 = std of the last 60 daily % returns
  The list = the 10 highest mom. Bars: portfolio_backtest.bars_from_series (split-adjusted, placeholders dropped).

SIMULATOR (portfolio_backtest.simulate, the live rules, unchanged)
  Orders from day d fill at d+1's open; 2.5x ATR stop in BALANCED, 1.5x in DEFENSIVE, filled at min(open, stop);
  per-trade loss cap CFG.system_max_trade_risk_pct; profile cash buffer and slot limits (BALANCED 5 slots + slot
  expansion, 15% per name, 20% cash; DEFENSIVE 3 slots, 10%, 50% cash); 10 bps per side.
  Score panel fed to it: on each month-end d, a listed symbol gets [20, 0] (passes every entry threshold), every
  other eligible symbol [-1, 0] (the live soft exit fires unless winner protection holds a profitable name above
  its 50-day average). Entries are ranked by mom. Panel entries exist only on month ends, so the book changes
  monthly plus stop-outs (a freed slot refills at the next month end).
  Regime stand-in: the live regime reads SPY's Chaikin L60, which the cache doesn't have before 2023. Here
  DEFENSIVE when SPY's close is below its 200-day average, else BALANCED (AGGRESSIVE never used).

CONTROLS (N_DRAWS = 100 each, seed 145; the same panel shape, simulator and rules; only the list changes)
  hivol_random  each month end, 10 names drawn at random from the top VOL_POOL (20%) of eligible names by vol60
                (the momentum picks sat at the 87th volatility percentile in #140). PRIMARY control.
  any_random    10 names drawn at random from all eligible names.
  spy_buy_hold  SPY bought at the first open and held (portfolio_backtest.buy_and_hold).

PERIODS
  full = first trading day of 2012 .. the last cached SPY day; halves (fresh cash each): 2012 .. 2018 and 2019 ..
  end. Momentum needs 253 bars, so the panel starts filling from each symbol's 253rd bar.

DECISION RULE (fixed before the first run)
  MOMENTUM_WORKS  all of:
    1. full period: strategy CAGR >= the 95th percentile of hivol_random CAGRs (primary);
    2. full period: strategy CAGR >= the 95th percentile of any_random CAGRs;
    3. each half: strategy CAGR > the median hivol_random CAGR of that half;
    4. full period: strategy CAGR > spy_buy_hold CAGR;
    5. full period: strategy max drawdown no deeper than spy_buy_hold's (Rule of Loss Minimization).
    -> propose a momentum ranking as its own PR, wired in shadow first. Nothing is wired by this study.
  INCONCLUSIVE    anything else.

REPORTED, NOT JUDGED
  Metrics (CAGR, max drawdown, Sharpe, exposure, trades, win rate, stop exits) for the strategy, both controls'
  medians and 5th/95th percentiles, SPY; the strategy's percentile in each control and period; the strategy with
  no stops and with the regime off (always BALANCED); stop-out tail (portfolio_backtest.stop_tail); trades in
  names whose data ends before the last month (delisting or stale file: the simulator marks such a held name at
  its last close until the end, which may flatter or hurt).

NOT MEASURED / BIASES
  The cache's symbol list (today's universe plus names that left it; names never cached are missing, so crashed
  high-volatility names are under-counted on BOTH sides); no dividends; fractional shares; the regime stand-in is
  not the live rule; live-only rules (rotation, scale-outs, breadth downgrade, AI overrides) are not simulated.

Usage: AETHER_CACHE_DIR=<main>/Data AETHER_DATA_DIR=<main>/Data python scripts/backtesting/momentum_stops_study.py
"""
import argparse
import datetime
import glob
import json
import math
import os
import random
import sys
from concurrent.futures import ProcessPoolExecutor

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))

import backtest_ratings as br  # noqa: E402
import instruments  # noqa: E402
import portfolio_backtest as pb  # noqa: E402

from aether.config import CFG  # noqa: E402

TOP = 10
LOOKBACK = 252
SKIP = 21
VOL_WIN = 60
VOL_POOL = 0.20
N_DRAWS = 100
SEED = 145
COST_BPS = 10.0
START = "2012-01-01"
SPLIT = "2019-01-01"
PCTL = 95.0
IN_SCORE = [20.0, 0.0]
OUT_SCORE = [-1.0, 0.0]
STALE_ALIASES = ("MGPI", "IAC", "EVTV")


# ---------- signal ----------

def month_ends(days: list) -> list:
    """The last day of each calendar month in a sorted day list."""
    return [d for i, d in enumerate(days) if i + 1 == len(days) or days[i + 1][:7] != d[:7]]


def signal_at(b: dict, day: str) -> tuple | None:
    """(mom, vol60) from bars up to and including `day`, or None when history is short."""
    i = b["idx"].get(day)
    if i is None or i < LOOKBACK:
        return None
    c = b["c"]
    if c[i - LOOKBACK] <= 0 or c[i - SKIP] <= 0:
        return None
    mom = c[i - SKIP] / c[i - LOOKBACK] - 1
    r = [c[k] / c[k - 1] - 1 for k in range(i - VOL_WIN + 1, i + 1) if c[k - 1] > 0]
    if len(r) < VOL_WIN // 2:
        return None
    return mom, float(np.std(r, ddof=1)) * 100


def signals(bars: dict, symbols: list, ends: list) -> dict:
    """{month_end: {sym: (mom, vol60)}} for the eligible symbols."""
    out = {}
    for d in ends:
        row = {}
        for s in symbols:
            b = bars.get(s)
            if b is None:
                continue
            sv = signal_at(b, d)
            if sv is not None:
                row[s] = sv
        out[d] = row
    return out


def momentum_lists(sig: dict) -> dict:
    """{month_end: [the TOP symbols by mom, best first]}."""
    return {d: [s for s, _ in sorted(row.items(), key=lambda kv: (-kv[1][0], kv[0]))[:TOP]] for d, row in sig.items()}


def random_lists(sig: dict, rng: random.Random, pool: str) -> dict:
    """{month_end: TOP random symbols}; pool 'hivol' = the top VOL_POOL by vol60, 'any' = all eligible."""
    out = {}
    for d, row in sig.items():
        names = sorted(row)
        if pool == "hivol":
            names = sorted(names, key=lambda s: (-row[s][1], s))[:max(TOP, int(math.ceil(len(names) * VOL_POOL)))]
        out[d] = rng.sample(names, min(TOP, len(names)))
    return out


def panel_from_lists(sig: dict, lists: dict) -> dict:
    """The simulator's score panel: listed -> IN_SCORE, other eligible names -> OUT_SCORE, month ends only."""
    panel: dict = {}
    for d, row in sig.items():
        listed = set(lists.get(d, ()))
        for s in row:
            panel.setdefault(s, {})[d] = list(IN_SCORE if s in listed else OUT_SCORE)
    return panel


def rank_from_lists(lists: dict):
    """Entry ranking: earlier in the month's list = higher."""
    pos = {(d, s): -k for d, names in lists.items() for k, s in enumerate(names)}
    return lambda sym, day, _sc: pos.get((day, sym), -10_000)


def regime_fn(spy: dict):
    """DEFENSIVE when SPY's close is below its 200-day average (known at that close), else BALANCED."""
    c = spy["c"]
    cs = np.cumsum([0.0, *c])
    defensive = {}
    for d, i in spy["idx"].items():
        defensive[d] = i >= 199 and c[i] < (cs[i + 1] - cs[i - 199]) / 200
    return lambda day: "DEFENSIVE" if defensive.get(day) else "BALANCED"


# ---------- runs ----------

def run_one(panel, bars, calendar, lists, profile, excluded, disable=frozenset()) -> dict:
    return pb.simulate(panel, bars, calendar, risk_rules=True, cost_bps=COST_BPS, excluded=excluded,
                       max_trade_risk_pct=CFG.system_max_trade_risk_pct, disable=disable,
                       rank=rank_from_lists(lists), profile_fn=profile)


def percentile_of(x: float, draws: list) -> float:
    """Share of draws strictly below x, in percent (ties count half)."""
    if not draws:
        return float("nan")
    below = sum(1 for v in draws if v < x) + 0.5 * sum(1 for v in draws if v == x)
    return 100.0 * below / len(draws)


def q(vals: list, p: float) -> float | None:
    return float(np.percentile(vals, p)) if vals else None


def verdict(full: dict, halves: dict) -> tuple:
    """full / halves[h]: {"strategy": metrics, "hivol": [cagr], "any": [cagr], "spy": metrics}."""
    s = full["strategy"]
    checks = {
        "1_beats_hivol_p95": s["cagr_pct"] >= q(full["hivol"], PCTL),
        "2_beats_any_p95": s["cagr_pct"] >= q(full["any"], PCTL),
        "3_halves_beat_hivol_median": all(h["strategy"]["cagr_pct"] > q(h["hivol"], 50) for h in halves.values()),
        "4_beats_spy": s["cagr_pct"] > full["spy"]["cagr_pct"],
        "5_drawdown_not_deeper_than_spy": s["max_drawdown_pct"] >= full["spy"]["max_drawdown_pct"],
    }
    checks = {k: bool(v) for k, v in checks.items()}
    return ("MOMENTUM_WORKS" if all(checks.values()) else "INCONCLUSIVE"), checks


# Worker state (Windows spawn: each worker loads the bars once).
_W: dict = {}


def _init_worker(symbols, start):
    _W.update(load(symbols, start))


def _draw_job(job):
    pool, seed, name, lo, hi = job
    rng = random.Random(seed)
    lists = random_lists(_W["sig"], rng, pool)
    cal = [d for d in _W["calendar"] if lo <= d < hi]
    panel = panel_from_lists(_W["sig"], lists)
    return pool, name, pb.metrics(run_one(panel, _W["bars"], cal, lists, _W["profile"], _W["excluded"]))["cagr_pct"]


def load(symbols, start) -> dict:
    bars = {}
    for s in [*symbols, "SPY"]:
        ts = br.load_ohlcv(s)
        b = pb.bars_from_series(ts) if ts else None
        if b:
            bars[s] = b
    spy = bars["SPY"]
    calendar = [d for d in sorted(spy["idx"]) if d >= start]
    elig = [s for s in symbols if s in bars]
    ends = [d for d in month_ends(sorted(spy["idx"])) if d >= start]
    sig = signals(bars, elig, ends)
    return {"bars": bars, "calendar": calendar, "sig": sig, "profile": regime_fn(spy),
            "excluded": frozenset({"SPY"})}


def cached_symbols() -> list:
    syms = sorted(os.path.basename(p)[:-len("_daily.json")] for p in glob.glob(os.path.join(br.OHLCV_DIR, "*_daily.json")))
    return [s for s in syms if s != "SPY" and s not in STALE_ALIASES and not instruments.is_excluded(s)]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.strip().split("\n")[0])
    ap.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) - 1))
    ap.add_argument("--max-symbols", type=int, default=None, help="smoke test on a slice (don't read results)")
    ap.add_argument("--draws", type=int, default=N_DRAWS)
    a = ap.parse_args(argv)
    symbols = cached_symbols()
    if a.max_symbols:
        symbols = symbols[:a.max_symbols]
    W = load(symbols, START)
    bars, cal, sig, prof, exc = W["bars"], W["calendar"], W["sig"], W["profile"], W["excluded"]
    lists = momentum_lists(sig)
    panel = panel_from_lists(sig, lists)
    end = "9999-12-31"
    periods = {"full": (START, end), "first": (START, SPLIT), "second": (SPLIT, end)}

    def per(lo, hi):
        return [d for d in cal if lo <= d < hi]

    strat, spy_m, res_raw = {}, {}, {}
    for name, (lo, hi) in periods.items():
        r = run_one(panel, bars, per(lo, hi), lists, prof, exc)
        res_raw[name] = r
        strat[name] = pb.metrics(r)
        spy_m[name] = pb.metrics(pb.buy_and_hold(bars, per(lo, hi), ["SPY"], COST_BPS))
    variants = {"no_stop": run_one(panel, bars, per(START, end), lists, prof, exc, disable={"stop"}),
                "always_balanced": run_one(panel, bars, per(START, end), lists, prof, exc, disable={"regime"})}

    jobs = [(pool, SEED * 100_000 + k * 10 + (0 if pool == "hivol" else 1), name, lo, hi)
            for pool in ("hivol", "any") for k in range(a.draws) for name, (lo, hi) in periods.items()]
    draws = {(pool, name): [] for pool in ("hivol", "any") for name in periods}
    with ProcessPoolExecutor(a.workers, initializer=_init_worker, initargs=(symbols, START)) as ex:
        for pool, name, cagr in ex.map(_draw_job, jobs, chunksize=4):
            draws[(pool, name)].append(cagr)

    def block(name):
        return {"strategy": strat[name], "hivol": draws[("hivol", name)], "any": draws[("any", name)], "spy": spy_m[name]}

    full = block("full")
    halves = {"first": block("first"), "second": block("second")}
    v, checks = verdict(full, halves)
    last_month = cal[-1][:7]
    ended = {s for s, b in bars.items() if max(b["idx"])[:7] < last_month}
    tr = res_raw["full"]["trades"]
    summ = {}
    for name in periods:
        b = block(name)
        summ[name] = {
            "strategy": strat[name], "spy": spy_m[name],
            **{f"{pool}_cagr": {"p5": q(b[pool], 5), "median": q(b[pool], 50), "p95": q(b[pool], 95),
                                "strategy_percentile": percentile_of(strat[name]["cagr_pct"], b[pool]),
                                "n": len(b[pool])} for pool in ("hivol", "any")}}

    def rnd(o):
        if isinstance(o, float):
            return round(o, 4) if math.isfinite(o) else None
        if isinstance(o, dict):
            return {k: rnd(x) for k, x in o.items()}
        if isinstance(o, (list, tuple)):
            return [rnd(x) for x in o]
        return o
    rep = rnd({
        "run_at": datetime.datetime.now().isoformat(timespec="seconds"), "as_of": cal[-1],
        "symbols": len([s for s in bars if s != "SPY"]), "smoke_test": bool(a.max_symbols), "draws": a.draws,
        "rule": {"top": TOP, "lookback": LOOKBACK, "skip": SKIP, "vol_pool": VOL_POOL, "start": START, "split": SPLIT,
                 "cost_bps": COST_BPS, "pctl": PCTL, "loss_cap": CFG.system_max_trade_risk_pct,
                 "stale_aliases_dropped": STALE_ALIASES},
        "verdict": v, "checks": checks, "periods": summ,
        "reported": {
            "variants_full": {k: pb.metrics(r) for k, r in variants.items()},
            "stop_tail_full": pb.stop_tail(tr, CFG.system_max_trade_risk_pct),
            "trades_in_names_whose_data_ends_early": sum(1 for t in tr if t["symbol"] in ended),
            "open_at_end_in_names_whose_data_ends_early": sorted(set(res_raw["full"]["open_positions"]) & ended),
            "months_with_a_list": sum(1 for x in lists.values() if x),
        },
    })
    sys.stdout.write(json.dumps({k: rep[k] for k in ("as_of", "symbols", "verdict", "checks")}, indent=1) + "\n")
    if not a.max_symbols:
        path = os.path.join(os.environ.get("AETHER_DATA_DIR") or pb.DATA_DIR, f"momentum_stops_study_{datetime.date.today()}.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(rep, f, indent=1)
        sys.stdout.write(f"wrote {path}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
