"""Post-result check for R&D #140 (written AFTER the verdict; reported only, not judged).

Volatility rank and market sensitivity of the model top 10 and the momentum top 10, both winsorized, and the
share of picks whose price data ends early. Usage: python forecaster_diagnostic.py <repo root>
"""
import glob
import json
import multiprocessing
import os
import sys

import numpy as np
WT = sys.argv[1]
sys.path[:0] = [os.path.join(WT, "scripts", "backtesting"), WT, os.path.join(WT, "scripts", "monitoring")]
import forecaster_study as fs  # noqa: E402

def main():
    d = fs.paths.ohlcv_dir()
    spy = fs.pw.bars_from_series(json.load(open(os.path.join(d, "SPY_daily.json"), encoding="utf-8"))["Time Series (Daily)"])
    syms = sorted(os.path.basename(p)[:-11] for p in glob.glob(os.path.join(d, "*_daily.json")))
    syms = [s for s in syms if s != "SPY" and s not in fs.STALE_ALIASES and not fs.instruments.is_excluded(s)]
    with multiprocessing.Pool(6) as pool:
        rows = [r for part in pool.imap_unordered(fs.symbol_job, [(s, d, spy) for s in syms], chunksize=2) for r in part]
    wf = fs.walk_forward(rows); ms = wf["months"]
    by_m = {}
    for r in rows:
        by_m.setdefault(r["day"][:7], []).append(r)
    ys = [r["y"] for r in rows if r["day"][:7] in ms]; lo, hi = fs.winsor_bounds(ys)
    si = {day: i for i, day in enumerate(spy["days"])}
    out = {"vol60_pct_top10": [], "vol60_pct_mom10": [], "mom10_w": {}, "top10_w": {}, "spy_fwd": {}, "top10": {}, "mom10": {}, "last_bar": {}}
    end = max(r["exit"] for r in rows)
    lastday = {}
    for r in rows:
        lastday[r["sym"]] = max(lastday.get(r["sym"], ""), r["exit"])
    for m, v in ms.items():
        t = by_m[m]; vols = sorted(r["vol_60"] for r in t if r["vol_60"] is not None)
        pct = lambda x, vols=vols: sum(1 for z in vols if z < x) / len(vols)
        top = [r for r in t if r["sym"] in v["top_syms"]]
        mom = sorted([r for r in t if r["mom_12_1"] is not None], key=lambda r: -r["mom_12_1"])[:fs.TOP]
        out["vol60_pct_top10"].append(sum(pct(r["vol_60"]) for r in top) / len(top))
        out["vol60_pct_mom10"].append(sum(pct(r["vol_60"]) for r in mom) / len(mom))
        cl = lambda y: min(max(y, lo), hi); uw = sum(cl(r["y"]) for r in t) / len(t)
        out["mom10_w"][m] = sum(cl(r["y"]) for r in mom) / len(mom) - uw
        out["top10_w"][m] = sum(cl(r["y"]) for r in top) / len(top) - uw
        dd = t[0]["day"]; i = si.get(dd)
        out["spy_fwd"][m] = (spy["c"][i + 20] / spy["c"][i] - 1) * 100 if i is not None and i + 20 < len(spy["days"]) else None
        out["top10"][m] = v["top10"]; out["mom10"][m] = v["mom10"]
        out["last_bar"][m] = sum(1 for r in top if lastday[r["sym"]] < "2026-10") / len(top)
    res = {"months": len(ms),
           "top10_vol60_percentile": round(float(np.mean(out["vol60_pct_top10"])), 3),
           "mom10_vol60_percentile": round(float(np.mean(out["vol60_pct_mom10"])), 3),
           "mom10_minus_universe_winsorized": fs.summarize(out["mom10_w"]),
           "top10_minus_universe_winsorized": fs.summarize(out["top10_w"]),
           "top10_minus_mom10_winsorized": fs.summarize({m: out["top10_w"][m] - out["mom10_w"][m] for m in ms}),
           "share_of_top10_picks_whose_data_ended_before_2026_10": round(float(np.mean(list(out["last_bar"].values()))), 3)}
    for k in ("top10", "mom10"):
        ms2 = [m for m in ms if out["spy_fwd"][m] is not None and out[k][m] is not None]
        x = np.array([out["spy_fwd"][m] for m in ms2]); y = np.array([out[k][m] for m in ms2])
        res[f"{k}_excess_slope_on_spy_fwd"] = round(float(np.polyfit(x, y, 1)[0]), 3)
        up = [out[k][m] for m in ms2 if out["spy_fwd"][m] > 0]; dn = [out[k][m] for m in ms2 if out["spy_fwd"][m] <= 0]
        res[f"{k}_vs_spy_in_up_months"] = round(float(np.mean(up)), 2); res[f"{k}_vs_spy_in_down_months"] = round(float(np.mean(dn)), 2)
        res[f"{k}_worst_month_vs_spy"] = round(float(y.min()), 2)
    sys.stdout.write(json.dumps(res, indent=1) + "\n")

if __name__ == "__main__":
    main()
