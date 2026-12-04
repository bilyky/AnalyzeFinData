# ruff: noqa: E401, E702, E741
"""Post-result diagnostic for R&D #127 (not judged): p-value excess and sign agreement disc -> confirm."""
import glob, json, multiprocessing, os, sys
sys.path.insert(0, "scripts/backtesting"); sys.path.insert(0, "scripts/monitoring"); sys.path.insert(0, ".")
import per_stock_patterns_study as ps
import position_watch as pw
from aether import instruments, paths
if __name__ == "__main__":
    od = paths.ohlcv_dir()
    spy = pw.bars_from_series(json.load(open(os.path.join(od, "SPY_daily.json")))["Time Series (Daily)"])
    earn = json.load(open(os.path.join(paths.data_dir(), "earnings_history.json"))).get("symbols", {})
    syms = sorted(os.path.basename(p)[:-11] for p in glob.glob(os.path.join(od, "*_daily.json")))
    syms = [s for s in syms if s != "SPY" and not instruments.is_excluded(s)]
    jobs = [(s, od, spy, sorted(e["first_session"] for e in (earn.get(s) or {}).get("events", []) if e.get("first_session")), spy["days"][-1]) for s in syms]
    with multiprocessing.Pool(max(1, os.cpu_count() - 1)) as pool:
        per = {s: d for s, d in pool.imap_unordered(ps.symbol_job, jobs, chunksize=2) if d}
    fam = {}
    for s, d in per.items():
        for k, v in d.items():
            ds, cs = ps.stats(v["disc"]), ps.stats(v["conf"])
            if ds["n"] < ps.MIN_DISCOVER or ds["p2"] is None:
                continue
            f = k.split("|")[0]; f = f.split("_")[0] if f.startswith(("month", "dow")) else f
            r = fam.setdefault(f, {"tested": 0, "p<0.01": 0, "p<0.05": 0, "agree": 0, "agree_n": 0, "agree_p05": 0, "agree_p05_n": 0})
            r["tested"] += 1; r["p<0.01"] += ds["p2"] < 0.01; r["p<0.05"] += ds["p2"] < 0.05
            if cs["n"] >= ps.MIN_CONFIRM and cs["mean"] is not None and ds["mean"]:
                a = (cs["mean"] > 0) == (ds["mean"] > 0)
                r["agree"] += a; r["agree_n"] += 1
                if ds["p2"] < 0.05:
                    r["agree_p05"] += a; r["agree_p05_n"] += 1
    tot = {k: sum(r[k] for r in fam.values()) for k in next(iter(fam.values()))}
    for name, r in list(fam.items()) + [("ALL", tot)]:
        sys.stdout.write(f"{name:9s} tested {r['tested']:6d}  p<.01 {100*r['p<0.01']/r['tested']:5.2f}% (1.00 by chance)  p<.05 {100*r['p<0.05']/r['tested']:5.2f}% (5.00)  "
              f"same sign 2020+: all {100*r['agree']/max(1,r['agree_n']):5.1f}% (n {r['agree_n']}), disc p<.05 {100*r['agree_p05']/max(1,r['agree_p05_n']):5.1f}% (n {r['agree_p05_n']})\n")
