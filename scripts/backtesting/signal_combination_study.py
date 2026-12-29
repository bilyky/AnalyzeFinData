"""
Signal combination: equal-weight mix of momentum, nearness to the 52-week high and low volatility, run through the
live portfolio rules, vs momentum alone, random lists and SPY (R&D #110; owner 2026-12-29 "go ahead with #110
combination study"; "combine small pieces"). Pre-registered 2026-12-29, pushed before the first run.

WHY
  Single signals mostly fail (0 of 14 earlier single-signal studies beat SPY; #156-#158 0 of 3). The one list
  that passed, momentum top 10 (#145), is carried by a few stocks: top 5 contributors = 70% of trade P&L, and it
  trailed SPY in 2012-2018. #110's idea: combine several weak, documented pieces with fixed equal weights (no
  fitting), hoping the mix is steadier than any one piece. The cards are the price factors from #64 (12-1
  momentum, Jegadeesh & Titman 1993; nearness to the 52-week high, George & Hwang 2004; low volatility, Ang et al.
  2006). #64 alone FAILED on a point-in-time universe; momentum alone passed #145. The regime switch (#89, #158:
  defensive when SPY is under its 200-day average) is already inside the simulator's profile, as in #145.

SIGNAL (known at the decision close; price data only; same universe, bars and month ends as #145)
  At each month's last SPY trading day d, for every eligible symbol (momentum_stops_study.signal_at's history
  rule: >= 253 bars up to d; SPY, instruments.is_excluded and stale aliases left out):
    mom    = close[d-21] / close[d-252] - 1                (#145's momentum)
    near52 = close[d] / max(close[d-251 .. d])             (1.0 = at the 52-week closing high)
    lowvol = -vol60, vol60 = std of the last 60 daily % returns
  Each card becomes a cross-sectional percentile rank within that month (0..1, ties averaged).
    combo3 = mean of the three ranks   (PRIMARY, judged)
    combo2 = mean of mom and near52     (reported, not judged)
  The list = the 10 highest scores (ties by symbol). Entry ranking = list order.

SIMULATOR
  Exactly #145's: portfolio_backtest.simulate with the live rules (next-open fills, 2.5x / 1.5x ATR stops, loss cap
  CFG.system_max_trade_risk_pct, profile cash buffers and slots, 10 bps per side), the same [20,0] / [-1,0] panel
  on month ends only, the same regime stand-in (DEFENSIVE when SPY closes under its 200-day average).

CONTROLS (N_DRAWS = 100 each, seed 110)
  any_random    10 names at random from all eligible names each month end. PRIMARY control (the low-volatility
                card pulls the list away from #145's high-volatility pool).
  hivol_random  #145's pool (top 20% by vol60). Reported.
  momentum      #145's list through the same simulator. The bar the mix must clear on risk-adjusted return.
  spy_buy_hold  SPY bought at the first open and held.

PERIODS
  full = first trading day of 2012 .. the last cached SPY day; halves with fresh cash: 2012 .. 2018, 2019 .. end.

DECISION RULE (fixed before the first run)
  COMBO_WORKS  all of, for combo3:
    1. full period: CAGR >= the 95th percentile of any_random CAGRs;
    2. full period: CAGR > spy_buy_hold's, and max drawdown no deeper than spy_buy_hold's;
    3. each half: CAGR > spy_buy_hold's CAGR in that half (momentum failed this in 2012-2018);
    4. full period: Sharpe >= momentum's Sharpe;
    5. concentration: the 5 symbols with the largest summed trade P&L (pnl_pct_equity) hold < 50% of the summed
       trade P&L of all trades (momentum: 70%); a summed P&L <= 0 fails.
    -> propose a combined ranking in shadow, its own PR. Nothing is wired by this study.
  INCONCLUSIVE  anything else.

REPORTED, NOT JUDGED
  combo2 and momentum with the same checks; metrics (CAGR, drawdown, Sharpe, exposure, trades, win rate, stops);
  percentiles in both random pools per period; yearly returns; top-10 contributors; average overlap between the
  combo3 and momentum lists.

NOT MEASURED / BIASES
  As #145: today's cached symbol list (survivorship; crashed names under-counted on all sides), no dividends,
  fractional shares, the regime stand-in is not the live L60 rule, live-only rules not simulated. The weights are
  fixed (equal); no weight or card was chosen on these results.

Usage: AETHER_CACHE_DIR=<main>/Data AETHER_DATA_DIR=<main>/Data python scripts/backtesting/signal_combination_study.py
"""
import argparse
import datetime
import json
import math
import os
import random
import sys
from concurrent.futures import ProcessPoolExecutor

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))

import momentum_stops_study as ms  # noqa: E402
import portfolio_backtest as pb  # noqa: E402

from aether.config import CFG  # noqa: E402

TOP = ms.TOP
HIGH_WIN = 252
N_DRAWS = 100
SEED = 110
START = ms.START
SPLIT = ms.SPLIT
PCTL = 95.0
MAX_TOP5_SHARE = 0.50


# ---------- signal ----------

def cards_at(b: dict, day: str) -> tuple | None:
    """(mom, near52, lowvol) from bars up to and including `day`, or None when #145's history rule fails."""
    sv = ms.signal_at(b, day)
    if sv is None:
        return None
    i = b["idx"][day]
    hi = max(b["c"][i - HIGH_WIN + 1:i + 1])
    if hi <= 0:
        return None
    return sv[0], b["c"][i] / hi, -sv[1]


def cards(bars: dict, symbols: list, ends: list) -> dict:
    """{month_end: {sym: (mom, near52, lowvol)}}."""
    out = {}
    for d in ends:
        row = {}
        for s in symbols:
            b = bars.get(s)
            if b is None:
                continue
            cv = cards_at(b, d)
            if cv is not None:
                row[s] = cv
        out[d] = row
    return out


def pct_ranks(values: dict) -> dict:
    """{key: percentile rank in 0..1}, ties get the average rank; a single name gets 0.5."""
    keys = sorted(values, key=lambda k: values[k])
    n = len(keys)
    out, i = {}, 0
    while i < n:
        j = i
        while j + 1 < n and values[keys[j + 1]] == values[keys[i]]:
            j += 1
        r = ((i + j) / 2) / (n - 1) if n > 1 else 0.5
        for k in keys[i:j + 1]:
            out[k] = r
        i = j + 1
    return out


def combo_scores(row: dict, use: tuple) -> dict:
    """Equal-weight mean of the percentile ranks of the cards at positions `use`."""
    ranks = [pct_ranks({s: v[k] for s, v in row.items()}) for k in use]
    return {s: sum(r[s] for r in ranks) / len(ranks) for s in row}


def combo_lists(cd: dict, use: tuple) -> dict:
    """{month_end: the TOP symbols by the combined score, best first (ties by symbol)}."""
    out = {}
    for d, row in cd.items():
        sc = combo_scores(row, use)
        out[d] = [s for s, _ in sorted(sc.items(), key=lambda kv: (-kv[1], kv[0]))[:TOP]]
    return out


def sig_from_cards(cd: dict) -> dict:
    """#145's {month_end: {sym: (mom, vol60)}} view, for its momentum and random lists."""
    return {d: {s: (v[0], -v[2]) for s, v in row.items()} for d, row in cd.items()}


# ---------- judging ----------

def top5_share(trades: list) -> float | None:
    """Share of the summed trade P&L (pnl_pct_equity) held by the 5 best symbols; None when the sum is <= 0."""
    contrib: dict = {}
    for t in trades:
        contrib[t["symbol"]] = contrib.get(t["symbol"], 0.0) + t["pnl_pct_equity"]
    total = sum(contrib.values())
    if total <= 0:
        return None
    return sum(sorted(contrib.values(), reverse=True)[:5]) / total


def checks_for(full: dict, halves: dict, mom_sharpe: float | None, share: float | None) -> dict:
    """full / halves[h]: {"strategy": metrics, "any": [cagr], "spy": metrics}."""
    s, spy = full["strategy"], full["spy"]
    c = {
        "1_beats_any_p95": s["cagr_pct"] >= ms.q(full["any"], PCTL),
        "2_beats_spy_without_deeper_drawdown": s["cagr_pct"] > spy["cagr_pct"]
        and s["max_drawdown_pct"] >= spy["max_drawdown_pct"],
        "3_each_half_beats_spy": all(h["strategy"]["cagr_pct"] > h["spy"]["cagr_pct"] for h in halves.values()),
        "4_sharpe_at_least_momentum": s.get("sharpe") is not None and mom_sharpe is not None
        and s["sharpe"] >= mom_sharpe,
        "5_top5_share_under_half": share is not None and share < MAX_TOP5_SHARE,
    }
    return {k: bool(v) for k, v in c.items()}


def verdict(checks: dict) -> str:
    return "COMBO_WORKS" if all(checks.values()) else "INCONCLUSIVE"


def yearly(result: dict) -> dict:
    """{year: return %} from the equity curve."""
    out, first = {}, {}
    for d, e, _i in result["curve"]:
        y = d[:4]
        first.setdefault(y, None)
        if first[y] is None:
            first[y] = e
        out[y] = e
    years = sorted(out)
    res, prev = {}, None
    for y in years:
        base = prev if prev is not None else first[y]
        res[y] = round((out[y] / base - 1) * 100, 2) if base else None
        prev = out[y]
    return res


def overlap(a: dict, b: dict) -> float | None:
    """Average share of names two monthly lists have in common."""
    xs = [len(set(a[d]) & set(b.get(d, ()))) / len(a[d]) for d in a if a[d]]
    return float(np.mean(xs)) if xs else None


# ---------- runs ----------

_W: dict = {}


def load(symbols, start) -> dict:
    W = ms.load(symbols, start)
    elig = [s for s in symbols if s in W["bars"]]
    ends = sorted(W["sig"])
    W["cards"] = cards(W["bars"], elig, ends)
    W["sig"] = sig_from_cards(W["cards"])
    return W


def _init_worker(symbols, start):
    _W.update(load(symbols, start))


def _draw_job(job):
    pool, seed, name, lo, hi = job
    lists = ms.random_lists(_W["sig"], random.Random(seed), pool)
    cal = [d for d in _W["calendar"] if lo <= d < hi]
    panel = ms.panel_from_lists(_W["sig"], lists)
    return pool, name, pb.metrics(ms.run_one(panel, _W["bars"], cal, lists, _W["profile"], _W["excluded"]))["cagr_pct"]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.strip().split("\n")[0])
    ap.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) - 1))
    ap.add_argument("--max-symbols", type=int, default=None, help="smoke test on a slice (don't read results)")
    ap.add_argument("--draws", type=int, default=N_DRAWS)
    a = ap.parse_args(argv)
    symbols = ms.cached_symbols()
    if a.max_symbols:
        symbols = symbols[:a.max_symbols]
    W = load(symbols, START)
    bars, cal, sig, prof, exc = W["bars"], W["calendar"], W["sig"], W["profile"], W["excluded"]
    lists = {"combo3": combo_lists(W["cards"], (0, 1, 2)), "combo2": combo_lists(W["cards"], (0, 1)),
             "momentum": ms.momentum_lists(sig)}
    end = "9999-12-31"
    periods = {"full": (START, end), "first": (START, SPLIT), "second": (SPLIT, end)}

    def per(lo, hi):
        return [d for d in cal if lo <= d < hi]

    met, raw = {}, {}
    for strat, ls in lists.items():
        panel = ms.panel_from_lists(sig, ls)
        for name, (lo, hi) in periods.items():
            r = ms.run_one(panel, bars, per(lo, hi), ls, prof, exc)
            raw[(strat, name)] = r
            met[(strat, name)] = pb.metrics(r)
    spy_m = {name: pb.metrics(pb.buy_and_hold(bars, per(lo, hi), ["SPY"], ms.COST_BPS))
             for name, (lo, hi) in periods.items()}

    jobs = [(pool, SEED * 100_000 + k * 10 + (0 if pool == "any" else 1), name, lo, hi)
            for pool in ("any", "hivol") for k in range(a.draws) for name, (lo, hi) in periods.items()]
    draws = {(pool, name): [] for pool in ("any", "hivol") for name in periods}
    with ProcessPoolExecutor(a.workers, initializer=_init_worker, initargs=(symbols, START)) as ex:
        for pool, name, cagr in ex.map(_draw_job, jobs, chunksize=4):
            draws[(pool, name)].append(cagr)

    mom_sharpe = met[("momentum", "full")].get("sharpe")
    out = {}
    for strat in lists:
        def block(name, strat=strat):
            return {"strategy": met[(strat, name)], "any": draws[("any", name)], "spy": spy_m[name]}
        share = top5_share(raw[(strat, "full")]["trades"])
        ch = checks_for(block("full"), {"first": block("first"), "second": block("second")}, mom_sharpe, share)
        contrib: dict = {}
        for t in raw[(strat, "full")]["trades"]:
            contrib[t["symbol"]] = contrib.get(t["symbol"], 0.0) + t["pnl_pct_equity"]
        out[strat] = {
            "checks": ch, "verdict_if_judged": verdict(ch), "top5_share": share,
            "top10_contributors": [(s, round(v, 2)) for s, v in sorted(contrib.items(), key=lambda kv: -kv[1])[:10]],
            "yearly_pct": yearly(raw[(strat, "full")]),
            "periods": {name: {"metrics": met[(strat, name)], "spy": spy_m[name],
                               **{f"{pool}_cagr": {"p5": ms.q(draws[(pool, name)], 5),
                                                   "median": ms.q(draws[(pool, name)], 50),
                                                   "p95": ms.q(draws[(pool, name)], 95),
                                                   "percentile": ms.percentile_of(met[(strat, name)]["cagr_pct"],
                                                                                  draws[(pool, name)])}
                                  for pool in ("any", "hivol")}} for name in periods},
        }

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
        "rule": {"top": TOP, "high_win": HIGH_WIN, "start": START, "split": SPLIT, "pctl": PCTL,
                 "max_top5_share": MAX_TOP5_SHARE, "cost_bps": ms.COST_BPS, "loss_cap": CFG.system_max_trade_risk_pct},
        "verdict": verdict(out["combo3"]["checks"]), "checks": out["combo3"]["checks"], "strategies": out,
        "overlap_combo3_vs_momentum": overlap(lists["combo3"], lists["momentum"]),
        "latest_lists": {k: v[max(v)] for k, v in lists.items() if v},
    })
    sys.stdout.write(json.dumps({k: rep[k] for k in ("as_of", "symbols", "verdict", "checks")}, indent=1) + "\n")
    if not a.max_symbols:
        path = os.path.join(os.environ.get("AETHER_DATA_DIR") or pb.DATA_DIR,
                            f"signal_combination_study_{datetime.date.today()}.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(rep, f, indent=1)
        sys.stdout.write(f"wrote {path}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
