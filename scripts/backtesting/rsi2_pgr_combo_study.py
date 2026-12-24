"""
rsi2_pgr_combo_study.py - R&D #155: does the Power Gauge rating, or the SPY golden cross, make
per-stock Connors RSI(2) trades better?

Raised 2026-12-22. #152 found Connors RSI(2) works on its own terms on the S&P 500 index. The owner
asked to combine signals with Power Gauge ratings. Rules fixed here before the full run.

Trades (Connors' rule, unchanged, from signals_own_terms_study.connors_trades): on each stock, buy
at the close when the close is above its 200-day mean and Wilder RSI(2) < 5; sell at the first
close above the 5-day mean. One trade at a time per stock. Stocks only: no ETF label in the
snapshot (stretch_regime_study.is_etf) and not instruments.is_excluded. Split-adjusted real bars
(position_watch.bars_from_series).
Window: entries from the first day of the daily PGR history (Data/Symbol_chart, 2021-11) to its
last day; exits may come later.

Inputs known before the entry close:
    pgr  = Chaikin dailyPgr (1-7) on the last chart row strictly BEFORE the entry day, within 5
           calendar days (else unknown, trade dropped from the PGR tests). Scale per R&D #91:
           6-7 = bullish.
    gc   = SPY 50-day mean > SPY 200-day mean, from SPY closes up to the entry day.
Outcome per trade: ex = stock return minus SPY return over the same entry close -> exit close (pp),
winsorized at the pooled 1st/99th percentiles.

Three tests, each a difference of mean ex between two groups of trades:
    T1 PGR   : pgr >= 6            vs  pgr 1-5
    T2 GC    : gc on               vs  gc off
    T3 COMBO : pgr >= 6 AND gc on  vs  every other trade with a known pgr
Statistic: t = difference / SD of the difference over 2,000 bootstrap resamples of calendar months
(trades in the same month share market moves, so months are the unit). Halves: entries before /
from 2024-05-01.
Decision rule per test (fixed before the run):
    INSUFFICIENT   < 100 trades or < 12 distinct entry months in either group.
    HELPS          t >= 1.96 AND the difference is positive in both halves.
    HURTS          t <= -1.96.
    INCONCLUSIVE   otherwise.
Three tests: about a 1-in-7 chance that one passes by luck, so a lone pass is a lead to re-test,
not a rule. A pass is a reason to propose a live change in its own PR, never to wire it here.

Also reported, not judged: per-stock RSI(2) vs random entries on the same stocks with the same
hold lengths (does #152 carry over to stocks?), mean ex by PGR tier, chart CMF > 0 vs < 0, entry
at the next open instead of the signal close, 20 bps round-trip cost, hit rates, the result
without the 5 symbols that contribute most.
Not measured: stops, sizing, taxes, overlapping capital. Biases: today's universe (survivors);
Chaikin's history may be recomputed after the fact (look-ahead risk, as in #91, not fixable here);
the history covers ~5 years of mostly rising markets.

Usage (from a worktree, reading the real caches):
    AETHER_CACHE_DIR=<main>/Data python scripts/backtesting/rsi2_pgr_combo_study.py
"""
import argparse
import bisect
import datetime
import glob
import json
import os
import random
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import signals_own_terms_study as ot  # noqa: E402
import stretch_regime_study as rs  # noqa: E402

from aether import instruments, paths  # noqa: E402

SEED = 155
N_BOOT = 2000
SPLIT = "2024-05-01"
MIN_TRADES = 100
MIN_MONTHS = 12
BAR = 1.96
PGR_GOOD = 6
PGR_MAX_GAP_DAYS = 5
COST_PP = 0.20
TOP_DROP = 5


def say(msg: str = "") -> None:
    sys.stdout.write(msg + "\n")
    sys.stdout.flush()


def sma_list(c: list, n: int) -> list:
    out, s = [], 0.0
    for i, x in enumerate(c):
        s += x
        if i >= n:
            s -= c[i - n]
        out.append(s / n if i >= n - 1 else None)
    return out


def row_before(rows: dict, rdays: list, day: str):
    """The chart row strictly before `day`, within PGR_MAX_GAP_DAYS calendar days; else None."""
    i = bisect.bisect_left(rdays, day)
    if i == 0:
        return None
    prev = rdays[i - 1]
    if (datetime.date.fromisoformat(day) - datetime.date.fromisoformat(prev)).days > PGR_MAX_GAP_DAYS:
        return None
    return rows[prev]


def pgr_before(rows: dict, rdays: list, day: str):
    r = row_before(rows, rdays, day)
    v = r.get("dailyPgr") if r else None
    return int(v) if isinstance(v, (int, float)) and 1 <= v <= 7 else None


def cmf_before(rows: dict, rdays: list, day: str):
    r = row_before(rows, rdays, day)
    v = r.get("cmf") if r else None
    return float(v) if isinstance(v, (int, float)) else None


def golden_map(spy: dict) -> dict:
    c = spy["c"]
    m50, m200 = sma_list(c, 50), sma_list(c, 200)
    return {d: m50[i] > m200[i] for i, d in enumerate(spy["days"]) if m200[i] is not None}


def winsorize(xs: list, lo_q: float = 0.01, hi_q: float = 0.99) -> tuple:
    s = sorted(xs)
    lo = s[int(lo_q * (len(s) - 1))]
    hi = s[int(hi_q * (len(s) - 1))]
    return lo, hi


def diff_mean(good: list, bad: list) -> float:
    return sum(good) / len(good) - sum(bad) / len(bad)


def month_boot_t(trades: list, is_good, is_bad, n: int = N_BOOT, seed: int = SEED):
    """(difference, t) with months resampled; None t if either side is empty in the data."""
    by_m = {}
    for tr in trades:
        g, b = is_good(tr), is_bad(tr)
        if g or b:
            by_m.setdefault(tr["month"], ([], []))
            by_m[tr["month"]][0 if g else 1].append(tr["ex"])
    good = [x for gs, _ in by_m.values() for x in gs]
    bad = [x for _, bs in by_m.values() for x in bs]
    if not good or not bad:
        return None, None
    d = diff_mean(good, bad)
    months = list(by_m)
    rng = random.Random(seed)
    ds = []
    for _ in range(n):
        gs, bs = [], []
        for m in (rng.choice(months) for _ in months):
            gs += by_m[m][0]
            bs += by_m[m][1]
        if gs and bs:
            ds.append(diff_mean(gs, bs))
    mu = sum(ds) / len(ds)
    sd = (sum((x - mu) ** 2 for x in ds) / (len(ds) - 1)) ** 0.5
    return d, (d / sd if sd > 0 else None)


def group_counts(trades: list, pred) -> tuple:
    sel = [tr for tr in trades if pred(tr)]
    return len(sel), len({tr["month"] for tr in sel})


def verdict(n_g: int, m_g: int, n_b: int, m_b: int, t, halves: tuple) -> str:
    if min(n_g, n_b) < MIN_TRADES or min(m_g, m_b) < MIN_MONTHS or t is None:
        return "INSUFFICIENT"
    if t >= BAR and all(h is not None and h > 0 for h in halves):
        return "HELPS"
    if t <= -BAR:
        return "HURTS"
    return "INCONCLUSIVE"


def run_test(trades: list, is_good, is_bad) -> dict:
    d, t = month_boot_t(trades, is_good, is_bad)
    halves = []
    for first in (True, False):
        part = [tr for tr in trades if (tr["entry"] < SPLIT) == first]
        g = [tr["ex"] for tr in part if is_good(tr)]
        b = [tr["ex"] for tr in part if is_bad(tr)]
        halves.append(diff_mean(g, b) if g and b else None)
    n_g, m_g = group_counts(trades, is_good)
    n_b, m_b = group_counts(trades, is_bad)
    return {"diff": d, "t": t, "halves": halves, "n_good": n_g, "months_good": m_g, "n_bad": n_b,
            "months_bad": m_b, "verdict": verdict(n_g, m_g, n_b, m_b, t, tuple(halves))}


def symbol_trades(sym: str, b: dict, spy: dict, gc: dict, rows: dict, start: str, end: str) -> tuple:
    """(trades, random-control inputs) for one stock."""
    c = b["c"]
    rsi = ot.wilder_rsi(c, 2)
    m200, m5 = sma_list(c, 200), sma_list(c, 5)
    rdays = sorted(rows)
    out = []
    for e, x in ot.connors_trades(c, rsi, m200, m5):
        day = b["days"][e]
        if not (start <= day <= end):
            continue
        xd = b["days"][x]
        if day not in spy["idx"] or xd not in spy["idx"]:
            continue
        r = (c[x] / c[e] - 1) * 100
        sr = (spy["c"][spy["idx"][xd]] / spy["c"][spy["idx"][day]] - 1) * 100
        r_open = (c[x] / b["o"][e + 1] - 1) * 100 if e + 1 <= x and b["o"][e + 1] > 0 else None
        out.append({"sym": sym, "entry": day, "exit": xd, "month": day[:7], "hold": x - e, "ret": r,
                    "spy": sr, "ex_raw": r - sr, "ret_open": r_open, "pgr": pgr_before(rows, rdays, day),
                    "cmf": cmf_before(rows, rdays, day), "gc": gc.get(day)})
    eligible = [i for i, d in enumerate(b["days"]) if start <= d <= end and m200[i] is not None and c[i] > m200[i]]
    return out, eligible


def random_excess(bars: dict, spy: dict, elig: dict, trades: list, n: int = 200, seed: int = SEED) -> list:
    """Mean ex of random same-stock entries (above the 200-day mean) with the trades' hold lengths."""
    rng = random.Random(seed)
    per_sym = {}
    for tr in trades:
        per_sym.setdefault(tr["sym"], []).append(tr["hold"])
    means = []
    for _ in range(n):
        xs = []
        for sym, holds in per_sym.items():
            b, el = bars[sym], elig[sym]
            if not el:
                continue
            for h in holds:
                e = rng.choice(el)
                if e + h >= len(b["c"]):
                    continue
                d0, d1 = b["days"][e], b["days"][e + h]
                if d0 in spy["idx"] and d1 in spy["idx"]:
                    xs.append((b["c"][e + h] / b["c"][e] - 1) * 100
                              - (spy["c"][spy["idx"][d1]] / spy["c"][spy["idx"][d0]] - 1) * 100)
        means.append(sum(xs) / len(xs))
    return means


def mean(xs):
    return sum(xs) / len(xs) if xs else None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="R&D #155 RSI(2) x PGR x golden cross")
    ap.add_argument("--max-symbols", type=int, default=None, help="smoke test on a slice (don't read results)")
    a = ap.parse_args(argv)
    spy = rs.load_bars("SPY")
    gc = golden_map(spy)
    chart_dir = os.path.join(paths.cache_dir(), "Symbol_chart")
    syms = sorted(os.path.basename(p)[:-len("_chart.json")] for p in glob.glob(os.path.join(chart_dir, "*_chart.json")))
    if a.max_symbols:
        syms = syms[:a.max_symbols]
    trades, bars, elig, skipped, start, end = [], {}, {}, {"etf": 0, "excluded": 0, "no_bars": 0}, None, None
    charts = {}
    for s in syms:
        try:
            with open(os.path.join(chart_dir, f"{s}_chart.json"), encoding="utf-8") as f:
                charts[s] = json.load(f).get("rows") or {}
        except (OSError, ValueError):
            charts[s] = {}
    all_days = sorted({d for r in charts.values() for d in r})
    start, end = all_days[0], all_days[-1]
    for s in syms:
        if instruments.is_excluded(s):
            skipped["excluded"] += 1
            continue
        if rs.is_etf(s):
            skipped["etf"] += 1
            continue
        b = rs.load_bars(s)
        if not b or len(b["c"]) < 260 or not charts[s]:
            skipped["no_bars"] += 1
            continue
        tr, el = symbol_trades(s, b, spy, gc, charts[s], start, end)
        trades += tr
        bars[s], elig[s] = b, el
    say(f"window {start}..{end}  symbols {len(bars)}  skipped {skipped}  trades {len(trades)}")
    lo, hi = winsorize([t["ex_raw"] for t in trades])
    for t in trades:
        t["ex"] = min(max(t["ex_raw"], lo), hi)
    known = [t for t in trades if t["pgr"] is not None]
    tests = {
        "T1_pgr": run_test(known, lambda t: t["pgr"] >= PGR_GOOD, lambda t: t["pgr"] < PGR_GOOD),
        "T2_gc": run_test([t for t in trades if t["gc"] is not None], lambda t: t["gc"], lambda t: not t["gc"]),
        "T3_combo": run_test([t for t in known if t["gc"] is not None], lambda t: t["pgr"] >= PGR_GOOD and t["gc"],
                             lambda t: not (t["pgr"] >= PGR_GOOD and t["gc"])),
    }
    for k, v in tests.items():
        say(f"{k}: diff {v['diff']:+.3f} pp  t {v['t'] if v['t'] is None else round(v['t'], 2)}  halves "
            f"{[None if h is None else round(h, 3) for h in v['halves']]}  n {v['n_good']}/{v['n_bad']}  "
            f"months {v['months_good']}/{v['months_bad']}  -> {v['verdict']}")
    rnd = random_excess(bars, spy, elig, trades)
    all_ex = mean([t["ex"] for t in trades])
    p_rand = sum(1 for m in rnd if m >= all_ex) / len(rnd)
    tiers = {}
    for lab, ok in (("1-2", lambda p: p <= 2), ("3-4", lambda p: 3 <= p <= 4), ("5", lambda p: p == 5), ("6-7", lambda p: p >= 6)):
        xs = [t["ex"] for t in known if ok(t["pgr"])]
        tiers[lab] = {"n": len(xs), "mean_ex": mean(xs), "hit": mean([1.0 if x > 0 else 0.0 for x in xs])}
    cmf_pos = [t["ex"] for t in trades if t["cmf"] is not None and t["cmf"] > 0]
    cmf_neg = [t["ex"] for t in trades if t["cmf"] is not None and t["cmf"] <= 0]
    contrib = {}
    for t in trades:
        contrib[t["sym"]] = contrib.get(t["sym"], 0.0) + t["ex"]
    top = sorted(contrib, key=contrib.get, reverse=True)[:TOP_DROP]
    rest = [t["ex"] for t in trades if t["sym"] not in top]
    reported = {
        "all_trades": {"n": len(trades), "mean_ex": all_ex, "mean_ret": mean([t["ret"] for t in trades]),
                       "hit_ret": mean([1.0 if t["ret"] > 0 else 0.0 for t in trades]),
                       "mean_hold": mean([t["hold"] for t in trades]),
                       "mean_ex_after_cost": all_ex - COST_PP},
        "random_same_stocks": {"mean_of_means": mean(rnd), "p_random_ge_rsi2": p_rand, "draws": len(rnd)},
        "pgr_tiers": tiers,
        "cmf_pos_vs_neg": {"n_pos": len(cmf_pos), "mean_pos": mean(cmf_pos), "n_neg": len(cmf_neg), "mean_neg": mean(cmf_neg)},
        "next_open_entry_mean_ret": mean([t["ret_open"] for t in trades if t["ret_open"] is not None]),
        "without_top5_symbols": {"dropped": top, "mean_ex": mean(rest)},
        "pgr_unknown": len(trades) - len(known),
    }
    say(json.dumps(reported, indent=1, default=str))
    out = os.path.join(paths.data_dir(), f"rsi2_pgr_combo_study_{datetime.date.today().isoformat()}.json")
    if not a.max_symbols:
        with open(out, "w", encoding="utf-8", newline="\n") as f:
            json.dump({"study": "R&D #155", "window": [start, end], "winsor": [lo, hi], "tests": tests,
                       "reported": reported, "skipped": skipped}, f, indent=1, default=str)
        say(f"wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
