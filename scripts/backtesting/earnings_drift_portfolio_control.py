"""R&D #136 post-result control, written and run AFTER the result (disclosed; reported, not judged): the same symbols,
slots and number of trades, with each event's entry date drawn at random from that symbol's sessions (seed 136, 20 draws).
Asks whether the edge over SPY comes from the earnings timing or from today's symbol list (survivorship).

Usage: AETHER_DATA_DIR=<main>/Data AETHER_CACHE_DIR=<main>/Data python scripts/backtesting/earnings_drift_portfolio_control.py
"""
import random, sys, statistics as st
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import earnings_drift_portfolio_study as ep, earnings_drift_study as eds, backtest_ratings as br, portfolio_backtest as pb
from aether import earnings_history
hist = earnings_history.load()
sb = pb.bars_from_series(br.load_ohlcv("SPY")); sd = sorted(sb["idx"], key=sb["idx"].get); spy = dict(zip(sd, sb["c"]))
real, rnd, rng = [], [], random.Random(136)
for s in sorted(hist["symbols"]):
    ts = br.load_ohlcv(s); b = pb.bars_from_series(ts) if ts else None
    if not b: continue
    days = sorted(b["idx"], key=b["idx"].get); vols = [float(ts[d].get("5. volume") or 0) for d in days]
    sess = {e["first_session"] for e in hist["symbols"][s]["events"] if e.get("first_session")}
    ups = [(i, r) for i, g, r, _ in eds.events_for(days, b["c"], vols, spy, sess) if g == "UP"]
    ok = [k for k in range(eds.VOL_WIN, len(days) - 2) if days[k] >= eds.START and days[k] in spy]
    for i, r in ups:
        if (e := ep.make_event(s, days, b["c"], b["atr"], i, r)): real.append(e)
        j = rng.choice(ok)
        if (e := ep.make_event(s, days, b["c"], b["atr"], j, rng.random())): rnd.append(e)
halves = {"2005-2015": [d for d in sd if ep.START <= d < ep.SPLIT], "2016-on": [d for d in sd if d >= ep.SPLIT]}
syms = sorted({e["sym"] for e in real})
for name, evset in (("earnings UP", real), ("random dates", rnd)):
    for v in ("drift60", "drift60_stop"):
        for h, cal in halves.items():
            res = []
            for dr in ep.draws(syms, halves, 20):
                c = [d for d in cal if d >= dr["start"][h]]
                evs = [e for e in evset if e["sym"] in dr["symbols"] and c[0] <= e["entry"] <= c[-1]]
                res.append(ep.stats(ep.simulate(evs, c, spy, use_stop=v.endswith("stop"))))
            cagr = st.median(r["cagr_pct"] for r in res)
            dd = st.median(r["max_drawdown_pct"] for r in res)
            sh = st.median(r["sharpe"] for r in res)
            sys.stdout.write(f"{name:13s} {v:13s} {h}: CAGR {cagr:6.2f}  maxDD {dd:7.2f}  sharpe {sh:.2f}\n")
