"""
Learned price forecaster, walk-forward (R&D #140; owner 2026-12-13: "hard doesn't mean impossible", "add any
library that could help us to win"). Pre-registered 2026-12-21, pushed before the first run.

WHY
  A newsletter (TradeSmith, 2026-12-13) sells a model trained on price history that forecasts each stock's
  next ~21 sessions. Our inputs are weak one at a time (#60, #85) and a per-stock recent record adds nothing
  beyond momentum (#141, #144), but no learned model that COMBINES inputs has been tested (#69 is backlog).
  This is that test, price data only, so it needs neither Chaikin snapshots (#74) nor new data.

SAMPLES
  Every cached symbol (delisted names kept, which lowers survivorship bias; SPY, instruments.is_excluded and
  the stale copies of renamed tickers MGPI, IAC, EVTV left out), at its last session of each calendar month.
  Prices split-adjusted, placeholder bars dropped (position_watch.bars_from_series).

FEATURES (all known at the decision close t)
  ret_5 / 20 / 60 / 120 / 252  stock minus SPY over the last k sessions, %
  mom_12_1                     stock minus SPY from t-252 to t-21 (the classic momentum signal), %
  vol_20 / vol_60              std of daily % returns
  sma_20 / 50 / 200            close / simple average - 1, %
  hi_52                        close / highest close of 252 sessions - 1, %
  volu_20_120                  mean volume 20 / mean volume 120 (missing when volume is 0)
  rsi_14                       Wilder-free simple RSI of the last 14 sessions
  spy_ret_20, spy_sma_200      the market's 20-session return and its distance from the 200-day average
TARGET
  y = stock minus SPY from close t to close t+20 (per_stock_patterns_study.excess_series), %.

WALK-FORWARD (no look-ahead)
  Test months 2012-01 .. the last month with complete outcomes. For test month m, the model is fit on every
  sample whose OUTCOME ended before the earliest decision day of m (exit day < cutoff), with at least
  MIN_TRAIN_YEARS (5) of samples. Training targets winsorized at their own 1/99% (training data only).
  Model (fixed): lightgbm.LGBMRegressor(n_estimators 300, learning_rate 0.03, num_leaves 31,
  min_child_samples 200, subsample 0.8 every round, colsample_bytree 0.8, random_state 140). Refit monthly.

PORTFOLIOS PER TEST MONTH (equal weight, held 20 sessions; all numbers are vs SPY)
  top10 = the 10 highest predictions; top1; universe = all samples that month (the random-pick control: its
  mean is what random picks earn on average); mom10 = the 10 highest mom_12_1 (a simple, known factor).

PRIMARY (fixed before the first run)
  p_m = mean y(top10) - mean y(universe). Statistic: mean p_m, Newey-West t with lag 1.
DECISION RULE
  FORECASTER_WORKS  months >= 120, t >= 1.96, mean p_m > 0 in both halves (test months before 2019-01 and
                    from 2019-01), mean of top10 - mom10 > 0 (it must beat plain momentum), mean p_m after
                    costs > 0 (COST_RT 0.20% round trip x the share of top10 names replaced that month), and
                    the winsorized (1/99% of all test y) mean p_m > 0 (not carried by a few outliers).
                    -> propose it as a candidate ranking, its own PR, through the portfolio backtest first.
  INCONCLUSIVE      anything else; nothing is wired.

REPORTED, NOT JUDGED
  top1 - universe; top10 - mom10 with its t; monthly rank IC (Spearman of prediction vs y) with its t;
  calibration: test predictions split into deciles within each month, mean y per decile and the Spearman of
  decile vs mean y; top10 vs SPY (its plain mean); turnover; feature importance (gain), averaged over refits.

CHANGES FROM THE BACKLOG PLAN (roadmap #140), decided before the first run
  vs today's S10+L60 ranking -> vs mom10: S10 is a Chaikin snapshot score, and ~20% of snapshots are wrong-date
  backfills (#74), so it can't be replayed honestly; mom10 is the price-only stand-in for L60 momentum.
  The '20-session gap' is enforced exactly: a training sample's outcome must END before the test decision day.
  The sector-relative input is dropped: the cache has no sector history.

NOT MEASURED / BIASES
  The symbol list is the cache's (today's universe plus names that left it; names never cached are missing);
  close-to-close at month ends, no slippage beyond COST_RT; no sector data (the market features stand in);
  one model and one parameter set, fixed in advance (no tuning, so no tuning bias, but maybe not the best
  model); 20-session holds at month ends overlap little (hence lag 1).

Usage: AETHER_CACHE_DIR=<main>/Data AETHER_DATA_DIR=<main>/Data python scripts/backtesting/forecaster_study.py
"""
import argparse
import datetime
import glob
import json
import math
import multiprocessing
import os
import random
import sys

import lightgbm as lgb
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "monitoring"))

import insider_buy_study as ibs  # noqa: E402
import per_stock_patterns_study as pps  # noqa: E402
import position_watch as pw  # noqa: E402
from aether import instruments, paths  # noqa: E402

H = 20
TEST_START = "2012-01"
SPLIT = "2019-01"
MIN_TRAIN_YEARS = 5
MIN_MONTHS = 120
TOP = 10
COST_RT = 0.20
NW_LAG = 1
T_CRIT = 1.96
SEED = 140
STALE_ALIASES = ("MGPI", "IAC", "EVTV")
FEATURES = ("ret_5", "ret_20", "ret_60", "ret_120", "ret_252", "mom_12_1", "vol_20", "vol_60",
            "sma_20", "sma_50", "sma_200", "hi_52", "volu_20_120", "rsi_14", "spy_ret_20", "spy_sma_200")
MODEL = {"n_estimators": 300, "learning_rate": 0.03, "num_leaves": 31, "min_child_samples": 200,
         "subsample": 0.8, "subsample_freq": 1, "colsample_bytree": 0.8, "random_state": SEED, "verbose": -1}


# ---------- features ----------

def _ret(c, a, b):
    return (c[b] / c[a] - 1) * 100 if a >= 0 and c[a] > 0 else None


def month_end_indices(days: list) -> list:
    """Index of the last session of each calendar month (the last month counts only if complete)."""
    out = [i for i in range(len(days) - 1) if days[i + 1][:7] != days[i][:7]]
    return out


def features_at(b: dict, spy: dict, t: int) -> dict | None:
    """Features known at the close of session t, or None without 252 sessions of history or a SPY bar."""
    c, v, d = b["c"], b["v"], b["days"][t]
    st = spy["idx"].get(d)
    if t < 252 or st is None or st < 252:
        return None
    sc = spy["c"]

    def rel(k, lag=0):
        a, z = t - k, t - lag
        r, sr = _ret(c, a, z), _ret(sc, st - k, st - lag)
        return r - sr if r is not None and sr is not None else None

    rets = [(c[i] / c[i - 1] - 1) * 100 for i in range(t - 59, t + 1)]
    gains = [max(0.0, c[i] - c[i - 1]) for i in range(t - 13, t + 1)]
    losses = [max(0.0, c[i - 1] - c[i]) for i in range(t - 13, t + 1)]
    v20, v120 = sum(v[t - 19:t + 1]) / 20, sum(v[t - 119:t + 1]) / 120
    f = {"ret_5": rel(5), "ret_20": rel(20), "ret_60": rel(60), "ret_120": rel(120), "ret_252": rel(252),
         "mom_12_1": rel(252, 21),
         "vol_20": float(np.std(rets[-20:])), "vol_60": float(np.std(rets)),
         "sma_20": (c[t] / (sum(c[t - 19:t + 1]) / 20) - 1) * 100,
         "sma_50": (c[t] / (sum(c[t - 49:t + 1]) / 50) - 1) * 100,
         "sma_200": (c[t] / (sum(c[t - 199:t + 1]) / 200) - 1) * 100,
         "hi_52": (c[t] / max(c[t - 251:t + 1]) - 1) * 100,
         "volu_20_120": v20 / v120 if v120 > 0 and v20 > 0 else None,
         "rsi_14": 100 * sum(gains) / (sum(gains) + sum(losses)) if sum(gains) + sum(losses) > 0 else 50.0,
         "spy_ret_20": _ret(sc, st - 20, st),
         "spy_sma_200": (sc[st] / (sum(sc[st - 199:st + 1]) / 200) - 1) * 100}
    return f


def build_rows(sym: str, b: dict, spy: dict) -> list:
    """One row per month end with features, the target and the day the outcome is complete."""
    x = pps.excess_series(b, spy, H)
    rows = []
    for t in month_end_indices(b["days"]):
        if t + H >= len(b["days"]) or x[t] is None:
            continue
        f = features_at(b, spy, t)
        if f is None:
            continue
        rows.append({"sym": sym, "day": b["days"][t], "exit": b["days"][t + H], "y": x[t], **f})
    return rows


# ---------- walk-forward ----------

def train_set(rows: list, cutoff: str) -> list:
    """Samples whose outcome is complete before the cutoff day (exit < cutoff)."""
    return [r for r in rows if r["exit"] < cutoff]


def winsor_bounds(ys: list, lo=0.01, hi=0.99) -> tuple:
    s = sorted(ys)
    return s[int(lo * (len(s) - 1))], s[int(hi * (len(s) - 1))]


def matrix(rows: list) -> np.ndarray:
    return np.array([[np.nan if r[f] is None else r[f] for f in FEATURES] for r in rows], dtype=float)


def fit_predict(train: list, test: list):
    lo, hi = winsor_bounds([r["y"] for r in train])
    y = np.clip(np.array([r["y"] for r in train]), lo, hi)
    m = lgb.LGBMRegressor(**MODEL)
    m.fit(matrix(train), y)
    return m.predict(matrix(test)), m.booster_.feature_importance(importance_type="gain")


def spearman(a: list, b: list) -> float | None:
    if len(a) < 3:
        return None
    ra, rb = np.argsort(np.argsort(a)), np.argsort(np.argsort(b))
    if np.std(ra) == 0 or np.std(rb) == 0:
        return None
    return float(np.corrcoef(ra, rb)[0, 1])


def month_result(test: list, pred) -> dict:
    """Portfolio outcomes for one test month (all vs SPY, %)."""
    order = sorted(range(len(test)), key=lambda i: -pred[i])
    top = [test[i] for i in order[:TOP]]
    mom = sorted([r for r in test if r["mom_12_1"] is not None], key=lambda r: -r["mom_12_1"])[:TOP]
    ys = [r["y"] for r in test]
    deciles = {}
    n = len(test)
    for rank, i in enumerate(order):
        deciles.setdefault(9 - min(9, rank * 10 // n), []).append(test[i]["y"])
    return {"top10": sum(r["y"] for r in top) / len(top), "top1": test[order[0]]["y"],
            "universe": sum(ys) / len(ys), "mom10": sum(r["y"] for r in mom) / len(mom) if mom else None,
            "ic": spearman(list(pred), ys), "top_syms": [r["sym"] for r in top],
            "deciles": {k: sum(v) / len(v) for k, v in deciles.items()}, "n": n}


def turnover(prev: list | None, cur: list) -> float:
    return 1.0 if prev is None else len(set(cur) - set(prev)) / len(cur)


def summarize(series: dict, split: str = SPLIT) -> dict:
    ks = sorted(series)
    xs = [series[k] for k in ks]
    first = [series[k] for k in ks if k < split]
    second = [series[k] for k in ks if k >= split]
    mean = (lambda v: sum(v) / len(v) if v else None)
    return {"months": len(xs), "mean": mean(xs), "t": ibs.nw_t(xs, NW_LAG) if len(xs) >= 3 else None,
            "mean_first": mean(first), "mean_second": mean(second)}


def verdict(p: dict, vs_mom_mean: float | None, after_cost_mean: float | None, winsor_mean: float | None) -> str:
    ok = (p["months"] >= MIN_MONTHS and p["t"] is not None and p["mean_first"] is not None
          and p["mean_second"] is not None and vs_mom_mean is not None and after_cost_mean is not None
          and winsor_mean is not None and p["t"] >= T_CRIT and p["mean"] > 0 and p["mean_first"] > 0
          and p["mean_second"] > 0 and vs_mom_mean > 0 and after_cost_mean > 0 and winsor_mean > 0)
    return "FORECASTER_WORKS" if ok else "INCONCLUSIVE"


def walk_forward(rows: list, test_start: str = TEST_START, min_train_years: int = MIN_TRAIN_YEARS,
                 fit=fit_predict) -> dict:
    """{month: month_result + turnover}, refitting each test month on samples complete before it."""
    by_m: dict = {}
    for r in rows:
        by_m.setdefault(r["day"][:7], []).append(r)
    first_day = min(r["day"] for r in rows)
    out, prev, imp = {}, None, None
    for mo in sorted(by_m):
        if mo < test_start:
            continue
        test = by_m[mo]
        cutoff = min(r["day"] for r in test)
        if (datetime.date.fromisoformat(cutoff) - datetime.date.fromisoformat(first_day)).days < 365 * min_train_years:
            continue
        train = train_set(rows, cutoff)
        if len(train) < 1000 or len(test) < 2 * TOP:
            continue
        pred, gain = fit(train, test)
        res = month_result(test, pred)
        res["turnover"] = turnover(prev, res["top_syms"])
        prev = res["top_syms"]
        imp = gain if imp is None else imp + gain
        out[mo] = res
    return {"months": out, "importance": dict(zip(FEATURES, (imp / max(1, len(out))).tolist())) if imp is not None else {}}


# ---------- runner ----------

def symbol_job(job):
    sym, ohlcv_dir, spy = job
    try:
        with open(os.path.join(ohlcv_dir, f"{sym}_daily.json"), encoding="utf-8") as f:
            b = pw.bars_from_series(json.load(f).get("Time Series (Daily)", {}))
    except (OSError, ValueError):
        return []
    if not b or len(b["days"]) < 300:
        return []
    return build_rows(sym, b, spy)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.strip().split("\n")[0])
    ap.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) - 1))
    ap.add_argument("--max-symbols", type=int, default=None, help="smoke test on a slice (don't read results)")
    a = ap.parse_args(argv)
    random.seed(SEED)
    ohlcv_dir = paths.ohlcv_dir()
    with open(os.path.join(ohlcv_dir, "SPY_daily.json"), encoding="utf-8") as f:
        spy = pw.bars_from_series(json.load(f)["Time Series (Daily)"])
    symbols = sorted(os.path.basename(p)[:-len("_daily.json")] for p in glob.glob(os.path.join(ohlcv_dir, "*_daily.json")))
    symbols = [s for s in symbols if s != "SPY" and s not in STALE_ALIASES and not instruments.is_excluded(s)]
    if a.max_symbols:
        symbols = symbols[:a.max_symbols]
    with multiprocessing.Pool(a.workers) as pool:
        rows = [r for part in pool.imap_unordered(symbol_job, [(s, ohlcv_dir, spy) for s in symbols], chunksize=2)
                for r in part]
    wf = walk_forward(rows)
    ms = wf["months"]
    p = {m: v["top10"] - v["universe"] for m, v in ms.items()}
    vs_mom = {m: v["top10"] - v["mom10"] for m, v in ms.items() if v["mom10"] is not None}
    after_cost = {m: p[m] - COST_RT * v["turnover"] for m, v in ms.items()}
    lo, hi = winsor_bounds([r["y"] for r in rows if r["day"][:7] in ms]) if ms else (0, 0)
    # winsorized check: recompute each month's top10 and universe with clipped outcomes, same picks
    wins = {}
    for m, v in ms.items():
        test = [r for r in rows if r["day"][:7] == m]
        clip = {r["sym"]: min(max(r["y"], lo), hi) for r in test}
        wins[m] = sum(clip[s] for s in v["top_syms"]) / len(v["top_syms"]) - sum(clip.values()) / len(clip)
    ps, vm, ac, wn = summarize(p), summarize(vs_mom), summarize(after_cost), summarize(wins)
    v = verdict(ps, vm["mean"], ac["mean"], wn["mean"])
    dec = {}
    for r in ms.values():
        for k, val in r["deciles"].items():
            dec.setdefault(k, []).append(val)
    dec_mean = {k: sum(x) / len(x) for k, x in sorted(dec.items())}

    def rnd(o):
        if isinstance(o, float):
            return round(o, 4) if math.isfinite(o) else None
        if isinstance(o, dict):
            return {k: rnd(x) for k, x in o.items()}
        return o
    rep = rnd({
        "run_at": datetime.datetime.now().isoformat(timespec="seconds"), "as_of": spy["days"][-1],
        "samples": len(rows), "symbols": len({r["sym"] for r in rows}), "smoke_test": bool(a.max_symbols),
        "rule": {"H": H, "test_start": TEST_START, "split": SPLIT, "min_train_years": MIN_TRAIN_YEARS,
                 "min_months": MIN_MONTHS, "top": TOP, "cost_rt": COST_RT, "nw_lag": NW_LAG, "model": MODEL,
                 "features": FEATURES, "stale_aliases_dropped": STALE_ALIASES},
        "primary_top10_minus_universe": ps, "verdict": v,
        "gates": {"top10_minus_mom10": vm, "after_cost": ac, "winsorized": wn},
        "reported": {
            "top1_minus_universe": summarize({m: x["top1"] - x["universe"] for m, x in ms.items()}),
            "top10_vs_spy": summarize({m: x["top10"] for m, x in ms.items()}),
            "mom10_minus_universe": summarize({m: x["mom10"] - x["universe"] for m, x in ms.items() if x["mom10"] is not None}),
            "rank_ic": summarize({m: x["ic"] for m, x in ms.items() if x["ic"] is not None}),
            "deciles_mean_y": dec_mean,
            "decile_spearman": spearman(list(dec_mean), list(dec_mean.values())) if len(dec_mean) > 2 else None,
            "turnover_mean": sum(x["turnover"] for x in ms.values()) / len(ms) if ms else None,
            "importance_gain": wf["importance"],
        },
    })
    sys.stdout.write(json.dumps({k: rep[k] for k in ("as_of", "samples", "symbols", "primary_top10_minus_universe",
                                                     "gates", "verdict")}, indent=1) + "\n")
    if a.max_symbols:
        return 0
    out = os.path.join(paths.data_dir(), f"forecaster_study_{datetime.date.today().isoformat()}.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(rep, f, indent=1, default=str)
    sys.stdout.write(f"wrote {out}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
