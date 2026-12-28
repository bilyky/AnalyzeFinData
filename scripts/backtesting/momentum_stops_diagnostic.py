"""Post-result check for R&D #145 (written AFTER the verdict; reported only, not judged).

Concentration of the momentum book's P&L by stock, the result with the top 5 / 10 contributors removed from the
universe (strategy and 100 volatility-matched random lists rerun), year-by-year returns vs SPY, and a point-in-time
liquid universe (the top half by 60-day median dollar volume at each month end).
Usage: python momentum_stops_diagnostic.py <repo root>
"""
import os
import random
import sys
from concurrent.futures import ProcessPoolExecutor

WT = sys.argv[1]
sys.path[:0] = [os.path.join(WT, "scripts", "backtesting"), WT]
import backtest_ratings as br  # noqa: E402
import momentum_stops_study as ms  # noqa: E402
import numpy as np  # noqa: E402
import portfolio_backtest as pb  # noqa: E402


def out(*a):
    sys.stdout.write(" ".join(str(x) for x in a) + "\n")

_W = {}

def dollar_vol(symbols, ends):
    """{end: {sym: median close*volume over the last 60 sessions}} from raw (unadjusted) bars: the product is split-proof."""
    out = {d: {} for d in ends}
    for s in symbols:
        ts = br.load_ohlcv(s)
        if not ts:
            continue
        days = sorted(ts)
        dv = [float(ts[d]["4. close"]) * float(ts[d].get("5. volume", 0) or 0) for d in days]
        idx = {d: i for i, d in enumerate(days)}
        for e in ends:
            i = idx.get(e)
            if i is not None and i >= 60:
                out[e][s] = float(np.median(dv[i - 59:i + 1]))
    return out

def filt(sig, keep):
    return {d: {s: v for s, v in row.items() if keep(d, s)} for d, row in sig.items()}

def init(symbols, mode, arg):
    W = ms.load(symbols, ms.START)
    if mode == "liquid":
        dv = dollar_vol(symbols, list(W["sig"]))
        top = {}
        for d, row in W["sig"].items():
            ranked = sorted((s for s in row if dv[d].get(s, 0) > 0), key=lambda s: -dv[d][s])
            top[d] = set(ranked[:len(ranked) // 2])
        W["sig"] = filt(W["sig"], lambda d, s: s in top[d])
    elif mode == "drop":
        W["sig"] = filt(W["sig"], lambda d, s: s not in arg)
    _W.update(W)

def draw(seed):
    lists = ms.random_lists(_W["sig"], random.Random(seed), "hivol")
    r = ms.run_one(ms.panel_from_lists(_W["sig"], lists), _W["bars"], _W["calendar"], lists, _W["profile"], _W["excluded"])
    return pb.metrics(r)["cagr_pct"]

def strat():
    lists = ms.momentum_lists(_W["sig"])
    return ms.run_one(ms.panel_from_lists(_W["sig"], lists), _W["bars"], _W["calendar"], lists, _W["profile"], _W["excluded"])

def scenario(symbols, mode, arg, n=100):
    init(symbols, mode, arg)
    r = strat(); m = pb.metrics(r)
    with ProcessPoolExecutor(6, initializer=init, initargs=(symbols, mode, arg)) as ex:
        d = list(ex.map(draw, [ms.SEED * 100_000 + k * 10 for k in range(n)], chunksize=4))
    return r, {"cagr": m["cagr_pct"], "dd": m["max_drawdown_pct"], "sharpe": m["sharpe"], "trades": m["n_trades"],
               "hivol_p50": round(float(np.percentile(d, 50)), 2), "hivol_p95": round(float(np.percentile(d, 95)), 2),
               "pctile": ms.percentile_of(m["cagr_pct"], d)}

def yearly(curve):
    by = {}
    for d, e, _ in curve:
        by.setdefault(d[:4], []).append(e)
    ys = sorted(by); out = {}; prev = None
    for y in ys:
        start = prev if prev is not None else by[y][0]
        out[y] = round((by[y][-1] / start - 1) * 100, 1); prev = by[y][-1]
    return out

def main():
    symbols = ms.cached_symbols()
    r, base = scenario(symbols, "all", None)
    contrib = {}
    for t in r["trades"]:
        contrib[t["symbol"]] = contrib.get(t["symbol"], 0) + t["pnl_pct_equity"]
    top = sorted(contrib.items(), key=lambda kv: -kv[1])
    total = sum(contrib.values())
    out("BASE", base)
    out("sum of trade P&L (% of equity at entry):", round(total, 1), "top 10:", [(s, round(v, 1)) for s, v in top[:10]])
    out("top5 share", round(sum(v for _, v in top[:5]) / total, 3), "top10 share", round(sum(v for _, v in top[:10]) / total, 3))
    spy = pb.buy_and_hold(_W["bars"], _W["calendar"], ["SPY"], ms.COST_BPS)
    ys, yp = yearly(r["curve"]), yearly(spy["curve"])
    out("YEAR strat/spy:", {y: (ys[y], yp[y]) for y in ys})
    out("years beating SPY:", sum(ys[y] > yp[y] for y in ys), "of", len(ys))
    for k in (5, 10):
        drop = frozenset(s for s, _ in top[:k])
        _r, res = scenario(symbols, "drop", drop)
        out(f"DROP top{k} contributors", res)
    _r, liq = scenario(symbols, "liquid", None)
    out("LIQUID half (by 60-day dollar volume at each month end)", liq)
    yl = yearly(_r["curve"]); out("LIQUID years beating SPY:", sum(yl[y] > yp[y] for y in yl), "of", len(yl))

if __name__ == "__main__":
    main()
