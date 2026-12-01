"""
Per-stock pattern library (R&D #127, owner 2026-11-24; owner GO 2026-12-01). Pre-registered 2026-12-01.

Every study so far tested one rule on all stocks at once. This asks the stock-by-stock question: does a stock
have a pattern of its own, in EITHER direction? "Invert, always invert" (owner 2026-12-01): a pattern that is
reliably followed by a LOSS for that stock ("where it dies") counts as much as one followed by a gain. A loss
pattern is used to avoid a buy, to time a trim or a harvest, or to rotate out first; a gain pattern is a
candidate buy rule.

WINDOWS (fixed; the owner's 2026-11-17 rule: judge across 2004-2026 and by regime, not one recent window)
  discover  2004-01-01 .. 2019-12-31
  confirm   2020-01-01 .. AS_OF (the last SPY bar)
  Why not the 24 + 12 month split of the roadmap entry / digit_sum_per_stock.py: a month pattern has 2 events
  per stock in 24 months and an earnings pattern 8, so neither could ever reach a minimum sample. The long
  split gives a month pattern ~16 discovery and ~6 confirmation events.
  An event belongs to a window only if its entry AND exit sessions are both inside it (nothing straddles).

THE MENU (fixed before the first run; prices split-adjusted, placeholder bars dropped:
position_watch.bars_from_series). Entry at the close of the event session t; the signal is known by then.
  gap_up / gap_down   open[t] >= prev close x 1.02 / <= x 0.98, prev close >= $5
  rsi_bull / rsi_bear the live scoring.rsi_divergence_score turns > 0 / < 0 at t (it was not, at t-1)
  month_01 .. month_12 t is the last session before month m starts (so H=20 is about the month)
  earn_up / earn_down t = the first session after an 8-K 2.02 release (Data/earnings_history.json, R&D #98),
                      the reaction (close t / close t-1, minus SPY's) >= +3% / <= -3%
  dow_mon .. dow_fri  t is the session before weekday d; judged at H = 1 only (the next session's return)
  Horizons H = 5, 20, 60 sessions for every pattern except dow_* (H = 1).
  Left out: the reaction to a #93 leader. Only 8 filtered edges exist and they were selected on 2020+ data,
  which is this study's confirmation window, so they would not be an independent test.

OUTCOME (per stock, pattern, horizon)
  x = (stock return from close t to close t+H) - (SPY's over the same dates), in %.
  base = the mean x over EVERY session of that stock in the same window (same period: the #72 lesson; this also
  makes a random-entry control average zero by construction, the #136 lesson, so survivorship and a stock's
  own drift do not count as a pattern).
  outcome = x - base. Events are thinned to >= H sessions apart (the first counts), so outcomes do not overlap.
  Mean, Student-t, two-sided p in discovery.

DECISION RULE
  tested     >= MIN_DISCOVER (15) discovery events.
  discovered Benjamini-Hochberg at BH_Q (10%) over the two-sided p of EVERY tested (stock, pattern, H).
  confirmed  discovered, >= MIN_CONFIRM (6) confirmation events, the same sign, and one-sided p < CONFIRM_P
             (0.05) in that direction. An UP pattern must also clear COST_PCT (0.20% round trip) in confirmation.
  Study verdict: NONE (nothing discovered); PATTERNS_FOUND if confirmed >= 3 AND confirmed > 2 x the count
  expected by chance (0.05 x discovered, if every discovery were false); otherwise CHANCE_LEVEL.

REPORTED, NOT JUDGED
  Counts per pattern family and direction; for each confirmed pattern: its eras (2004-2015, 2016-2022,
  2023 on) and SPY above / below its 200-day mean at entry (the owner's regime rule), and the median.

NOT MEASURED / BIASES
  Today's symbol list (survivorship; the same-period base removes the average drift, not the selection);
  price-only bars, so a dividend ex-date is a loss (a high-yield name can show a weekday or month "pattern");
  the $5 floor reads split-adjusted closes, so an old penny stock after reverse splits passes it (#337 review);
  stock minus SPY is not beta-adjusted, so market moves x (beta - 1) are shared by many stocks on the same dates;
  close-to-close entry (a market-on-close order), no slippage beyond COST_PCT; a Student-t p on small samples
  of fat-tailed returns; 59 tests per stock x ~600 stocks, so BH is strict for low-frequency patterns.

Usage (from a worktree, reading the real caches; writes only Data/per_stock_patterns_<date>.json):
    AETHER_CACHE_DIR=<main>/Data AETHER_DATA_DIR=<main>/Data python scripts/backtesting/per_stock_patterns_study.py
"""
import argparse
import datetime
import glob
import json
import math
import multiprocessing
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "monitoring"))

import digit_sum_per_stock as dps  # noqa: E402
import position_watch as pw  # noqa: E402
from aether import instruments, paths, scoring  # noqa: E402

DISCOVER = ("2004-01-01", "2019-12-31")
CONFIRM_START = "2020-01-01"
HORIZONS = (5, 20, 60)
GAP = 0.02
MIN_PRICE = 5.0
EARN_REACTION = 3.0
RSI_BARS = 80                     # rsi_divergence_score reads the last 14 + 60 bars and needs 79
MIN_DISCOVER = 15
MIN_CONFIRM = 6
BH_Q = 0.10
CONFIRM_P = 0.05
COST_PCT = 0.20
ERAS = (("2004-2015", "2004-01-01", "2015-12-31"), ("2016-2022", "2016-01-01", "2022-12-31"),
        ("2023-on", "2023-01-01", "9999-12-31"))
DOW = ("mon", "tue", "wed", "thu", "fri")


# ---------- statistics ----------

def _betacf(a: float, b: float, x: float) -> float:
    """Continued fraction for the regularized incomplete beta (Numerical Recipes)."""
    qab, qap, qam = a + b, a + 1.0, a - 1.0
    c, d = 1.0, 1.0 - qab * x / qap
    d = 1.0 / (d if abs(d) > 1e-30 else 1e-30)
    h = d
    for m in range(1, 300):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        d = 1.0 / (d if abs(d) > 1e-30 else 1e-30)
        c = 1.0 + aa / c if abs(1.0 + aa / c) > 1e-30 else 1e-30
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        d = 1.0 / (d if abs(d) > 1e-30 else 1e-30)
        c = 1.0 + aa / c if abs(1.0 + aa / c) > 1e-30 else 1e-30
        de = d * c
        h *= de
        if abs(de - 1.0) < 3e-12:
            break
    return h


def t_sf(t: float, df: int) -> float:
    """P(T > t) for Student-t with df degrees of freedom."""
    x = df / (df + t * t)
    a, b = df / 2.0, 0.5
    lbeta = math.lgamma(a) + math.lgamma(b) - math.lgamma(a + b)
    front = math.exp(a * math.log(x) + b * math.log(1.0 - x) - lbeta) if 0 < x < 1 else 0.0
    if x <= 0:
        ib = 0.0
    elif x >= 1:
        ib = 1.0
    elif x < (a + 1.0) / (a + b + 2.0):
        ib = front * _betacf(a, b, x) / a
    else:
        ib = 1.0 - front * _betacf(b, a, 1.0 - x) / b
    half = 0.5 * ib                  # P(|T| > |t|) / 2
    return half if t >= 0 else 1.0 - half


def stats(xs: list) -> dict:
    """n, mean, median, Student-t and the two-sided p."""
    n = len(xs)
    if n < 2:
        return {"n": n, "mean": (xs[0] if xs else None), "median": (xs[0] if xs else None), "t": None, "p2": None}
    m = sum(xs) / n
    sd = math.sqrt(sum((x - m) ** 2 for x in xs) / (n - 1))
    srt = sorted(xs)
    med = srt[n // 2] if n % 2 else 0.5 * (srt[n // 2 - 1] + srt[n // 2])
    if sd <= 0:
        return {"n": n, "mean": m, "median": med, "t": None, "p2": None}
    t = m / (sd / math.sqrt(n))
    return {"n": n, "mean": m, "median": med, "t": t, "p2": min(1.0, 2.0 * t_sf(abs(t), n - 1))}


# ---------- events ----------

def pattern_keys() -> list:
    keys = [(p, h) for p in ("gap_up", "gap_down", "rsi_bull", "rsi_bear", "earn_up", "earn_down")
            + tuple(f"month_{m:02d}" for m in range(1, 13)) for h in HORIZONS]
    return keys + [(f"dow_{d}", 1) for d in DOW]


def raw_events(b: dict, spy: dict, earn_days: list, rsi_scores: list | None) -> dict:
    """{pattern: [t, ...]} before thinning. b, spy: bars_from_series dicts; rsi_scores[t] aligned with b."""
    ev = {p: [] for p in {k for k, _h in pattern_keys()}}
    days, o, c = b["days"], b["o"], b["c"]
    for t in range(1, len(days)):
        prev = c[t - 1]
        if prev >= MIN_PRICE and prev > 0:
            g = o[t] / prev - 1
            if g >= GAP:
                ev["gap_up"].append(t)
            elif g <= -GAP:
                ev["gap_down"].append(t)
        if rsi_scores is not None:
            s0, s1 = rsi_scores[t - 1], rsi_scores[t]
            if s1 > 0 >= s0:
                ev["rsi_bull"].append(t)
            elif s1 < 0 <= s0:
                ev["rsi_bear"].append(t)
        if t + 1 < len(days):
            nxt = datetime.date.fromisoformat(days[t + 1])
            if days[t + 1][5:7] != days[t][5:7]:
                ev[f"month_{nxt.month:02d}"].append(t)
            if nxt.weekday() < 5:
                ev[f"dow_{DOW[nxt.weekday()]}"].append(t)
    for d in earn_days:
        t = b["idx"].get(d)
        if t is None or t < 1:
            continue
        si = spy["idx"].get(d)
        if si is None or si < 1 or spy["days"][si - 1] != days[t - 1]:
            continue
        r = (c[t] / c[t - 1] - 1) * 100 - (spy["c"][si] / spy["c"][si - 1] - 1) * 100
        if r >= EARN_REACTION:
            ev["earn_up"].append(t)
        elif r <= -EARN_REACTION:
            ev["earn_down"].append(t)
    for k in ev:
        ev[k].sort()
    return ev


def excess_series(b: dict, spy: dict, h: int) -> list:
    """x[t] = stock minus SPY, close t to close t+h (%), or None."""
    out = [None] * len(b["days"])
    for t in range(len(b["days"]) - h):
        d0, d1 = b["days"][t], b["days"][t + h]
        i0, i1 = spy["idx"].get(d0), spy["idx"].get(d1)
        if i0 is None or i1 is None or b["c"][t] <= 0 or spy["c"][i0] <= 0:
            continue
        out[t] = (b["c"][t + h] / b["c"][t] - 1) * 100 - (spy["c"][i1] / spy["c"][i0] - 1) * 100
    return out


def in_window(b: dict, t: int, h: int, start: str, end: str) -> bool:
    """Entry t and exit t+h both inside [start, end]."""
    return t + h < len(b["days"]) and b["days"][t] >= start and b["days"][t + h] <= end


def thinned(ts: list, h: int) -> list:
    out, last = [], None
    for t in ts:
        if last is None or t - last >= h:
            out.append(t)
            last = t
    return out


def window_outcomes(b, x, events, h, start, end) -> tuple:
    """(outcomes, entry days) for one pattern and window: x - same-window base, thinned."""
    allx = [x[t] for t in range(len(x)) if x[t] is not None and in_window(b, t, h, start, end)]
    if not allx:
        return [], []
    base = sum(allx) / len(allx)
    ts = thinned([t for t in events if x[t] is not None and in_window(b, t, h, start, end)], h)
    return [x[t] - base for t in ts], [b["days"][t] for t in ts]


def rsi_series(b: dict) -> list:
    """The live rsi_divergence_score per bar, on split-adjusted closes (it reads only the last 80 bars)."""
    out = [0.0] * len(b["days"])
    for t in range(RSI_BARS - 1, len(b["days"])):
        ts = {b["days"][i]: {"4. close": b["c"][i]} for i in range(t - RSI_BARS + 1, t + 1)}
        out[t] = scoring.rsi_divergence_score(ts, b["days"][t])
    return out


def symbol_job(job):
    sym, ohlcv_dir, spy, earn_days, as_of = job
    try:
        with open(os.path.join(ohlcv_dir, f"{sym}_daily.json"), encoding="utf-8") as f:
            b = pw.bars_from_series(json.load(f).get("Time Series (Daily)", {}))
    except (OSError, ValueError):
        return sym, None
    if not b or len(b["days"]) < 300:
        return sym, None
    ev = raw_events(b, spy, earn_days, rsi_series(b))
    xs = {h: excess_series(b, spy, h) for h in set(HORIZONS) | {1}}
    out = {}
    for p, h in pattern_keys():
        d_out, d_days = window_outcomes(b, xs[h], ev[p], h, *DISCOVER)
        c_out, c_days = window_outcomes(b, xs[h], ev[p], h, CONFIRM_START, as_of)
        out[f"{p}|{h}"] = {"disc": d_out, "disc_days": d_days, "conf": c_out, "conf_days": c_days}
    return sym, out


# ---------- decision ----------

def decide(table: dict) -> dict:
    """table: {(sym, key): {"disc": stats, "conf": stats}}. BH over every tested two-sided p, then confirm."""
    tested = {k: v["disc"]["p2"] for k, v in table.items() if v["disc"]["n"] >= MIN_DISCOVER}
    found = dps.bh(tested, BH_Q)
    confirmed = []
    for k in sorted(found):
        d, c = table[k]["disc"], table[k]["conf"]
        sign = 1 if d["mean"] > 0 else -1
        if c["n"] < MIN_CONFIRM or c["t"] is None or c["mean"] is None or c["mean"] * sign <= 0:
            continue
        p1 = t_sf(sign * c["t"], c["n"] - 1)
        if p1 >= CONFIRM_P:
            continue
        if sign > 0 and c["mean"] <= COST_PCT:
            continue
        confirmed.append(k)
    return {"tested": len(tested), "discovered": sorted(found), "confirmed": confirmed}


def verdict(n_discovered: int, n_confirmed: int) -> str:
    if n_discovered == 0:
        return "NONE"
    if n_confirmed >= 3 and n_confirmed > 2 * CONFIRM_P * n_discovered:
        return "PATTERNS_FOUND"
    return "CHANCE_LEVEL"


def spy_above_200(spy: dict) -> dict:
    out, c = {}, spy["c"]
    for i in range(199, len(c)):
        out[spy["days"][i]] = c[i] > sum(c[i - 199:i + 1]) / 200
    return out


def context(outs: list, days: list, above: dict) -> dict:
    """Reported, not judged: the outcomes split by era and by SPY vs its 200-day mean at entry."""
    rep = {}
    for name, a, z in ERAS:
        rep[name] = stats([x for x, d in zip(outs, days, strict=True) if a <= d <= z])
    for name, flag in (("spy_above_200d", True), ("spy_below_200d", False)):
        rep[name] = stats([x for x, d in zip(outs, days, strict=True) if above.get(d) is flag])
    return rep


def _r(st: dict) -> dict:
    return {k: (round(v, 4) if isinstance(v, float) else v) for k, v in st.items()}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.strip().split("\n")[0])
    ap.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) - 1))
    ap.add_argument("--max-symbols", type=int, default=None, help="smoke test on a slice (don't read results)")
    a = ap.parse_args(argv)
    ohlcv_dir = paths.ohlcv_dir()
    with open(os.path.join(ohlcv_dir, "SPY_daily.json"), encoding="utf-8") as f:
        spy = pw.bars_from_series(json.load(f)["Time Series (Daily)"])
    as_of = spy["days"][-1]
    try:
        with open(os.path.join(paths.data_dir(), "earnings_history.json"), encoding="utf-8") as f:
            earn = json.load(f).get("symbols", {})
    except (OSError, ValueError):
        earn = {}
    if not earn:
        sys.stderr.write("WARNING: no Data/earnings_history.json: the earn_up / earn_down tests are left out\n")
    symbols = sorted(os.path.basename(p)[:-len("_daily.json")] for p in glob.glob(os.path.join(ohlcv_dir, "*_daily.json")))
    symbols = [s for s in symbols if s != "SPY" and not instruments.is_excluded(s)]
    if a.max_symbols:
        symbols = symbols[:a.max_symbols]
    jobs = [(s, ohlcv_dir, spy, sorted(e["first_session"] for e in (earn.get(s) or {}).get("events", [])
                                       if e.get("first_session")), as_of) for s in symbols]
    with multiprocessing.Pool(a.workers) as pool:
        per_sym = {s: d for s, d in pool.imap_unordered(symbol_job, jobs, chunksize=2) if d}
    table = {(s, k): {"disc": stats(v["disc"]), "conf": stats(v["conf"])} for s, d in per_sym.items() for k, v in d.items()}
    res = decide(table)
    v = verdict(len(res["discovered"]), len(res["confirmed"]))
    above = spy_above_200(spy)

    def show(k):
        s, key = k
        raw = per_sym[s][key]
        d = table[k]["disc"]
        return {"symbol": s, "pattern": key, "direction": "up" if d["mean"] > 0 else "down",
                "discover": _r(d), "confirm": _r(table[k]["conf"]),
                "context_confirm": {n: _r(x) for n, x in context(raw["conf"], raw["conf_days"], above).items()},
                "context_discover": {n: _r(x) for n, x in context(raw["disc"], raw["disc_days"], above).items()}}
    fam = {}
    for k in res["discovered"]:
        p = k[1].split("|")[0].rstrip("0123456789").rstrip("_")
        p = p.split("_")[0] if p.startswith(("month", "dow")) else p
        dirn = "up" if table[k]["disc"]["mean"] > 0 else "down"
        f = fam.setdefault(f"{p}:{dirn}", {"discovered": 0, "confirmed": 0})
        f["discovered"] += 1
        f["confirmed"] += k in res["confirmed"]
    rep = {"run_at": datetime.datetime.now().isoformat(timespec="seconds"), "as_of": as_of,
           "windows": {"discover": DISCOVER, "confirm": [CONFIRM_START, as_of]}, "symbols": len(per_sym), "earnings_symbols": len(earn),
           "smoke_test": bool(a.max_symbols),
           "rule": {"min_discover": MIN_DISCOVER, "bh_q": BH_Q, "min_confirm": MIN_CONFIRM, "confirm_p": CONFIRM_P,
                    "cost_pct": COST_PCT, "horizons": HORIZONS},
           "tests_per_symbol": len(pattern_keys()), "tested": res["tested"],
           "discovered_n": len(res["discovered"]), "confirmed_n": len(res["confirmed"]),
           "expected_false_confirms": round(CONFIRM_P * len(res["discovered"]), 2), "verdict": v,
           "by_family": fam, "confirmed": [show(k) for k in res["confirmed"]],
           "discovered": [{"symbol": k[0], "pattern": k[1], "discover": _r(table[k]["disc"]),
                           "confirm": _r(table[k]["conf"])} for k in res["discovered"]]}
    sys.stdout.write(json.dumps({k: rep[k] for k in ("as_of", "symbols", "tested", "discovered_n", "confirmed_n",
                                                     "expected_false_confirms", "verdict", "by_family")}, indent=1) + "\n")
    for c in rep["confirmed"]:
        sys.stdout.write(f"  {c['symbol']:6s} {c['pattern']:14s} {c['direction']:4s} disc n {c['discover']['n']} "
                         f"mean {c['discover']['mean']:+.2f}%  conf n {c['confirm']['n']} mean {c['confirm']['mean']:+.2f}%\n")
    if a.max_symbols:
        return 0
    out = os.path.join(paths.data_dir(), f"per_stock_patterns_{datetime.date.today().isoformat()}.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(rep, f, indent=1, default=str)
    sys.stdout.write(f"wrote {out}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
