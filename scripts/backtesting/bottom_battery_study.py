"""
R&D #151 - Bottom-detector battery: which known market-bottom signals catch a turn in the S&P 500 with HIGH
PROBABILITY? Pre-registered 2026-12-22, before the first run.

Why: owner 2026-12-22: "it will be ok to have some high probability detection as well, I know that prediction is
harder to find specific cycling pattern" and "look for all known methods or ideas". #143 / #148 / #149 asked about
the average return; this asks about the hit rate - after the signal, how often is the S&P 500 higher 20 sessions
later, compared with any day? A 2026-12-22 map of the roadmap found these signals never tested (or tested only on
single stocks, not the index). Already tested and NOT repeated here: dip bounce (#143), confirmation signals
incl. follow-through day and RSI divergence (#148), swing cycles (#149), Elliott (#119), Gann (#87), Hurst (#54b),
red-day snap-back (#138), drawdown + 2nd green day (#137).

DATA (all daily, fetched into Data/external/; no fitting except the HMM's train window)
  ^GSPC close / volume 1927-2026 (spx_20261221/yahoo_gspc.json; high / low / open are real only from 1962).
  ^VIX 1990-2026, ^VIX3M 2006-2026 (bottom_battery_20261222/).
  Breadth from our OHLCV cache (Data/Symbol_full, split-adjusted via position_watch.bars_from_series), every symbol
  not instruments.is_excluded, days with >= 200 symbols, 2001 on. BIAS: today's survivors (delistings mostly
  missing), so breadth looks healthier than it was; ordinary ETFs are included.
  NOT TESTABLE here (no data): put/call ratio, AAII / sentiment surveys, credit spreads and the yield curve (FRED
  did not answer through the proxy), Benner cycle (no trusted year list), pre-holiday days.

SIGNALS (textbook parameters, fixed here; a signal fires at most once per 20 sessions - the first day it is true)
  Index price (judged 1950 on; * = needs high/low/open, judged 1962 on)
    rsi2_lt5        RSI(2) < 5 (Connors); position_watch.rsi (simple-average RSI, as production)
    rsi14_lt30      RSI(14) < 30
    boll_lower      close below the 20-day mean minus 2 sd
    below200_10     close at least 10% below the 200-day mean
    dd10_cross      close falls through -10% from the 252-session high close
    dd20_cross      the same at -20%
    down5           5 lower closes in a row
    td9             DeMark TD buy setup: 9 closes in a row each below the close 4 sessions earlier (fires on the 9th)
    cap_volume      down 2% or more on volume >= 2x its 50-day mean (capitulation)
    key_reversal*   low below the prior 20 sessions' lows, close above the prior close
    hammer*         20-session low, lower shadow >= 2x body, close in the top third of the range
    coppock_turn    monthly Coppock curve (WMA10 of ROC14 + ROC11) turns up while below 0 (fires month-end)
    golden_cross    50-day mean crosses above the 200-day mean
    back_above200   close back above the 200-day mean after 20+ sessions below it
  Volatility (VIX judged 1990 on; term structure 2006 on)
    vix_ge30        VIX closes at or above 30
    vix_spike       VIX >= 1.5x its prior 50-day mean
    vix_back_below30 VIX closes below 30 the day after a close at or above 30
    term_inversion  VIX / VIX3M above 1 (fear front-loaded)
    inversion_end   VIX / VIX3M back below 1 after 3+ days above
  Breadth (2001 on)
    pct50_lt15      under 15% of stocks above their 50-day mean
    pct200_lt25     under 25% above their 200-day mean
    newlows_ge20    20% or more at a 252-session closing low
    zweig_thrust    10-day EMA of advancers / (advancers + decliners) goes from below 0.40 to above 0.615 within 10
                    sessions (Zweig breadth thrust)
    mcclellan_lt_m100 ratio-adjusted McClellan oscillator (EMA 0.10 minus EMA 0.05 of 1000 x (A-D)/(A+D)) < -100
    trin10_ge13     10-day mean Arms index ((A/D) / (up volume / down volume)) >= 1.3
    lowry90         down volume >= 90% of up + down volume (Lowry 90% down day)
  Regime
    hmm_calm_return 2-state Markov switching-variance model of daily returns (statsmodels MarkovRegression), fit on
                    1950-1989; filtered (not smoothed) probability of the high-volatility state falls below 0.5
                    after 5 days above 0.8. Judged 1990 on.
  Calendar
    midterm_oct     first session of October in US midterm years (the "midterm low")
    turn_of_month   last session of each month

OUTCOME: S&P 500 close-to-close over the next 20 sessions (H). Base = all days in the signal's judged window.
  hit = 20-session return > 0. lift = hit rate after the signal minus the base hit rate.
  z = (hits - n p) / sqrt(n p (1 - p)), p = base hit rate (signals are 20+ sessions apart); one-sided p-value.

PASS = HIGH_PROB, all of:
  n >= 30 signals; lift >= +10 points; one-sided p passes Benjamini-Hochberg at q = 0.05 across every signal with
  n >= 30; lift > 0 in every era of the signal with >= 8 signals (index 1950-79 / 1980-99 / 2000-on, or 1962-79
  for *; VIX 1990-2007 / 2008-on; term structure 2006-15 / 2016-on; breadth 2001-12 / 2013-on; HMM 1990-2007 /
  2008-on); and mean 20-session return above the base mean (a high hit rate with a fat left tail does not pass).
  n < 30 -> INSUFFICIENT. Otherwise NO.
  Action: HIGH_PROB signals become candidates for a shadow "bottom watch" marker (own PR, risk rules apply; a
  signal is never a buy order on its own). If none pass, the bottom-detection line closes with this record.

REPORTED, NOT JUDGED: 5 / 40 / 60-session hit rates; share of signals with no close more than 3% below the signal
close in the next 20 sessions ("near the low") vs base; median and worst 20-session return; per-era numbers.

NOT MEASURED: costs, stops, position sizing; single stocks. Biases above (survivor breadth; today's ETF set).
"""
from __future__ import annotations

import datetime
import glob
import json
import math
import os
import sys

import numpy as np

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "monitoring")))
import position_watch as pw  # noqa: E402
from aether import instruments, paths  # noqa: E402

GSPC_FILE = os.path.join("external", "spx_20261221", "yahoo_gspc.json")
VIX_FILE = os.path.join("external", "bottom_battery_20261222", "yahoo_VIX.json")
VIX3M_FILE = os.path.join("external", "bottom_battery_20261222", "yahoo_VIX3M.json")
H = 20
GAP = 20
MIN_N = 30
MIN_LIFT = 0.10
Q = 0.05
ERA_MIN = 8
NEAR = 0.03
MIN_BREADTH = 200
HMM_FIT = ("1950-01-01", "1989-12-31")

IDX = ("1950-01-01", (("1950-79", "1950-01-01", "1979-12-31"), ("1980-99", "1980-01-01", "1999-12-31"),
                      ("2000-on", "2000-01-01", "9999-12-31")))
IDX_HL = ("1962-01-01", (("1962-79", "1962-01-01", "1979-12-31"), ("1980-99", "1980-01-01", "1999-12-31"),
                         ("2000-on", "2000-01-01", "9999-12-31")))
VIX_W = ("1990-01-01", (("1990-07", "1990-01-01", "2007-12-31"), ("2008-on", "2008-01-01", "9999-12-31")))
TERM_W = ("2006-08-01", (("2006-15", "2006-08-01", "2015-12-31"), ("2016-on", "2016-01-01", "9999-12-31")))
BR_W = ("2001-01-01", (("2001-12", "2001-01-01", "2012-12-31"), ("2013-on", "2013-01-01", "9999-12-31")))
HMM_W = ("1990-01-01", (("1990-07", "1990-01-01", "2007-12-31"), ("2008-on", "2008-01-01", "9999-12-31")))


def say(msg: str = "") -> None:
    sys.stdout.write(msg + "\n")


# ── loaders ───────────────────────────────────────────────────────────────────

def load_yahoo(path: str) -> dict:
    """{date: {o,h,l,c,v}} from a Yahoo chart JSON; rows with no close dropped. Dates in US/Eastern (UTC-5)."""
    with open(path, encoding="utf-8") as f:
        r = json.load(f)["chart"]["result"][0]
    q = r["indicators"]["quote"][0]
    out = {}
    for k, ts in enumerate(r["timestamp"]):
        c = q["close"][k]
        if c is None:
            continue
        d = (datetime.datetime(1970, 1, 1) + datetime.timedelta(seconds=ts - 5 * 3600)).date().isoformat()
        out[d] = {"o": q["open"][k], "h": q["high"][k], "l": q["low"][k], "c": c, "v": q["volume"][k] or 0}
    return out


# ── helpers ───────────────────────────────────────────────────────────────────

def sma(x, t, n):
    return sum(x[t - n + 1:t + 1]) / n if t + 1 >= n else None


def sd(x, t, n):
    if t + 1 < n:
        return None
    w = x[t - n + 1:t + 1]
    m = sum(w) / n
    return math.sqrt(sum((v - m) ** 2 for v in w) / n)


def rolling_mean(x, n):
    """[mean of x[t-n+1..t]] or None before n values; same as sma() for every t."""
    a = np.asarray(x, dtype=float)
    cs = np.concatenate(([0.0], np.cumsum(a)))
    return [None if t + 1 < n else float((cs[t + 1] - cs[t + 1 - n]) / n) for t in range(len(a))]


def ema(xs, alpha):
    """EMA over a list that may hold None (None resets nothing; it is skipped and yields None)."""
    out, e = [], None
    for x in xs:
        if x is None:
            out.append(None)
            continue
        e = x if e is None else e + alpha * (x - e)
        out.append(e)
    return out


def first_fires(cond: list, gap: int = GAP) -> list:
    """Indices where cond is True and no earlier fire is within `gap` sessions."""
    out, last = [], -10 ** 9
    for t, v in enumerate(cond):
        if v and t - last >= gap:
            out.append(t)
            last = t
    return out


# ── signals on index arrays ───────────────────────────────────────────────────

def index_signals(o, h, lo, c, v) -> dict:
    n = len(c)
    s = {k: [False] * n for k in ("rsi2_lt5", "rsi14_lt30", "boll_lower", "below200_10", "dd10_cross", "dd20_cross",
                                  "down5", "td9", "cap_volume", "key_reversal", "hammer", "golden_cross",
                                  "back_above200")}
    td = 0
    m200s = rolling_mean(c, 200)
    for t in range(n):
        if t >= 2:
            r2 = pw.rsi(c, t, 2)
            s["rsi2_lt5"][t] = r2 is not None and r2 < 5
        if t >= 14:
            r14 = pw.rsi(c, t, 14)
            s["rsi14_lt30"][t] = r14 is not None and r14 < 30
        m20, d20 = sma(c, t, 20), sd(c, t, 20)
        s["boll_lower"][t] = m20 is not None and c[t] < m20 - 2 * d20
        m200 = sma(c, t, 200)
        s["below200_10"][t] = m200 is not None and c[t] <= 0.9 * m200
        if t >= 252:
            hi_t = max(c[t - 251:t + 1])
            hi_p = max(c[t - 252:t])
            dd_t, dd_p = c[t] / hi_t - 1, c[t - 1] / hi_p - 1
            s["dd10_cross"][t] = dd_t <= -0.10 < dd_p
            s["dd20_cross"][t] = dd_t <= -0.20 < dd_p
        s["down5"][t] = t >= 5 and all(c[k] < c[k - 1] for k in range(t - 4, t + 1))
        td = td + 1 if t >= 4 and c[t] < c[t - 4] else 0
        s["td9"][t] = td == 9
        if t >= 50:
            mv = sum(v[t - 50:t]) / 50
            s["cap_volume"][t] = mv > 0 and c[t] / c[t - 1] - 1 <= -0.02 and v[t] >= 2 * mv
        if t >= 20 and lo[t] is not None and all(x is not None for x in lo[t - 20:t]):
            s["key_reversal"][t] = lo[t] < min(lo[t - 20:t]) and c[t] > c[t - 1]
        if t >= 19 and None not in (o[t], h[t], lo[t]) and all(x is not None for x in lo[t - 19:t + 1]):
            rng = h[t] - lo[t]
            body = abs(c[t] - o[t])
            s["hammer"][t] = (rng > 0 and lo[t] <= min(lo[t - 19:t + 1]) and min(o[t], c[t]) - lo[t] >= 2 * body
                              and (c[t] - lo[t]) / rng >= 2 / 3)
        if t >= 200:
            a50, a200, p50, p200 = sma(c, t, 50), m200, sma(c, t - 1, 50), sma(c, t - 1, 200)
            s["golden_cross"][t] = a50 > a200 and p50 <= p200
            s["back_above200"][t] = c[t] > m200 and t >= 220 and all(c[k] < m200s[k] for k in range(t - 20, t))
    return s


def coppock_signal(days: list, c: list) -> list:
    """Month-end fires: Coppock (WMA10 of ROC14 + ROC11, monthly) turns up while below 0."""
    n = len(c)
    ends = [t for t in range(n) if t == n - 1 or days[t + 1][:7] != days[t][:7]]
    mc = [c[t] for t in ends]
    roc = [None if m < 14 else (mc[m] / mc[m - 14] - 1 + mc[m] / mc[m - 11] - 1) * 100 for m in range(len(mc))]
    w = list(range(1, 11))
    cop = [None] * len(mc)
    for m in range(len(mc)):
        if m >= 23 and all(roc[k] is not None for k in range(m - 9, m + 1)):
            cop[m] = sum(wi * roc[m - 9 + i] for i, wi in enumerate(w)) / sum(w)
    out = [False] * n
    for m in range(2, len(mc)):
        if None not in (cop[m], cop[m - 1], cop[m - 2]) and cop[m] < 0 and cop[m] > cop[m - 1] <= cop[m - 2]:
            out[ends[m]] = True
    return out


def vix_signals(vix: list, vix3m: list) -> dict:
    n = len(vix)
    s = {k: [False] * n for k in ("vix_ge30", "vix_spike", "vix_back_below30", "term_inversion", "inversion_end")}
    for t in range(n):
        x = vix[t]
        if x is None:
            continue
        s["vix_ge30"][t] = x >= 30
        prev = [y for y in vix[max(0, t - 50):t] if y is not None]
        s["vix_spike"][t] = len(prev) == 50 and x >= 1.5 * sum(prev) / 50
        s["vix_back_below30"][t] = t >= 1 and vix[t - 1] is not None and x < 30 <= vix[t - 1]
        r = [None if vix[k] is None or vix3m[k] is None or vix3m[k] <= 0 else vix[k] / vix3m[k]
             for k in range(max(0, t - 3), t + 1)]
        if r[-1] is not None:
            s["term_inversion"][t] = r[-1] > 1 and (len(r) < 2 or r[-2] is None or r[-2] <= 1)
            s["inversion_end"][t] = (len(r) == 4 and r[-1] < 1 and all(y is not None and y > 1 for y in r[:3]))
    return s


def breadth_signals(rows: list) -> dict:
    """rows: per GSPC day a dict {n, a50, a200, nl, adv, dec, uv, dv} or None."""
    n = len(rows)
    s = {k: [False] * n for k in ("pct50_lt15", "pct200_lt25", "newlows_ge20", "zweig_thrust", "mcclellan_lt_m100",
                                  "trin10_ge13", "lowry90")}
    ratio = [None if r is None or r["adv"] + r["dec"] == 0 else r["adv"] / (r["adv"] + r["dec"]) for r in rows]
    ra = [None if r is None or r["adv"] + r["dec"] == 0 else 1000 * (r["adv"] - r["dec"]) / (r["adv"] + r["dec"])
          for r in rows]
    z10 = ema(ratio, 2 / 11)
    osc = [None if a is None or b is None else a - b for a, b in zip(ema(ra, 0.10), ema(ra, 0.05), strict=True)]
    trin = []
    for r in rows:
        if r is None or r["dec"] == 0 or r["dv"] == 0 or r["uv"] == 0:
            trin.append(None)
        else:
            trin.append((r["adv"] / r["dec"]) / (r["uv"] / r["dv"]))
    for t, r in enumerate(rows):
        if r is None:
            continue
        s["pct50_lt15"][t] = r["n50"] > 0 and r["a50"] / r["n50"] < 0.15
        s["pct200_lt25"][t] = r["n200"] > 0 and r["a200"] / r["n200"] < 0.25
        s["newlows_ge20"][t] = r["n252"] > 0 and r["nl"] / r["n252"] >= 0.20
        w = [x for x in z10[max(0, t - 10):t + 1] if x is not None]
        s["zweig_thrust"][t] = z10[t] is not None and z10[t] > 0.615 and len(w) >= 2 and min(w) < 0.40
        s["mcclellan_lt_m100"][t] = osc[t] is not None and osc[t] < -100
        tw = trin[max(0, t - 9):t + 1]
        s["trin10_ge13"][t] = len(tw) == 10 and None not in tw and sum(tw) / 10 >= 1.3
        tot = r["uv"] + r["dv"]
        s["lowry90"][t] = tot > 0 and r["dv"] / tot >= 0.90
    return s


def calendar_signals(days: list) -> dict:
    n = len(days)
    mid = [False] * n
    tom = [False] * n
    for t in range(n):
        y, m = int(days[t][:4]), days[t][5:7]
        if m == "10" and y % 4 == 2 and (t == 0 or days[t - 1][:7] != days[t][:7]):
            mid[t] = True
        tom[t] = t == n - 1 or days[t + 1][:7] != days[t][:7]
    return {"midterm_oct": mid, "turn_of_month": tom}


def hmm_signal(days: list, c: list) -> list:
    """Filtered high-vol probability (params fit on HMM_FIT only) falls below 0.5 after 5 days above 0.8."""
    from statsmodels.tsa.regime_switching.markov_regression import MarkovRegression
    t0 = next(t for t, d in enumerate(days) if d >= HMM_FIT[0])
    r = np.diff(np.log(np.asarray(c[t0:], dtype=float))) * 100
    rd = days[t0 + 1:]
    fit_n = sum(1 for d in rd if d <= HMM_FIT[1])
    m_fit = MarkovRegression(r[:fit_n], k_regimes=2, switching_variance=True)
    res_fit = m_fit.fit(disp=False)
    params = res_fit.params
    names = list(m_fit.param_names)
    sig = [params[names.index(f"sigma2[{k}]")] for k in range(2)]
    hi = int(np.argmax(sig))
    res = MarkovRegression(r, k_regimes=2, switching_variance=True).filter(params)
    p = np.asarray(res.filtered_marginal_probabilities)[:, hi]
    out = [False] * len(c)
    for k in range(5, len(p)):
        if p[k] < 0.5 and all(p[j] > 0.8 for j in range(k - 5, k)):
            out[t0 + 1 + k] = True
    return out


# ── evaluation ────────────────────────────────────────────────────────────────

def fwd(c, t, h):
    return c[t + h] / c[t] - 1 if t + h < len(c) else None


def near_low(c, t, h=H, near=NEAR):
    if t + h >= len(c):
        return None
    return min(c[t + 1:t + h + 1]) >= c[t] * (1 - near)


def stats_for(idxs: list, c: list, h: int = H) -> dict:
    rs = [fwd(c, t, h) for t in idxs]
    rs = [x for x in rs if x is not None]
    if not rs:
        return {"n": 0}
    return {"n": len(rs), "hit": sum(x > 0 for x in rs) / len(rs), "mean": sum(rs) / len(rs) * 100,
            "median": float(np.median(rs)) * 100, "worst": min(rs) * 100}


def evaluate(fires: list, days: list, c: list, window: tuple) -> dict:
    start, eras = window
    span = [t for t in range(len(c)) if days[t] >= start and t + H < len(c)]
    fs = [t for t in fires if days[t] >= start and t + H < len(c)]
    base = stats_for(span, c)
    sig = stats_for(fs, c)
    out = {"n": sig["n"], "base_hit": base["hit"], "base_mean": base["mean"]}
    if sig["n"] == 0:
        return {**out, "lift": None, "z": None, "p": None, "eras": {}}
    p0 = base["hit"]
    if not 0 < p0 < 1:
        return {**out, "lift": None, "z": None, "p": None, "eras": {}}
    k = round(sig["hit"] * sig["n"])
    z = (k - sig["n"] * p0) / math.sqrt(sig["n"] * p0 * (1 - p0))
    out.update({"hit": sig["hit"], "lift": sig["hit"] - p0, "z": z, "p": 0.5 * math.erfc(z / math.sqrt(2)),
                "mean": sig["mean"], "median": sig["median"], "worst": sig["worst"]})
    eras_out = {}
    for name, a, b in eras:
        es = [t for t in fs if a <= days[t] <= b]
        eb = stats_for([t for t in span if a <= days[t] <= b], c)
        ss = stats_for(es, c)
        eras_out[name] = {"n": ss["n"], "lift": (ss["hit"] - eb["hit"]) if ss["n"] else None}
    out["eras"] = eras_out
    for hh in (5, 40, 60):
        s2, b2 = stats_for(fs, c, hh), stats_for(span, c, hh)
        out[f"hit{hh}"] = s2.get("hit")
        out[f"base_hit{hh}"] = b2.get("hit")
    nl = [near_low(c, t) for t in fs]
    nb = [near_low(c, t) for t in span]
    out["near_low"] = sum(1 for x in nl if x) / len(nl)
    out["base_near_low"] = sum(1 for x in nb if x) / len(nb)
    return out


def bh_pass(pvals: dict, q: float = Q) -> set:
    """Benjamini-Hochberg: names whose p-value is at or under the largest k/m*q cut that holds."""
    items = sorted((p, name) for name, p in pvals.items() if p is not None)
    m = len(items)
    cut = 0
    for k, (p, _name) in enumerate(items, 1):
        if p <= k / m * q:
            cut = k
    return {name for _p, name in items[:cut]}


def verdict(res: dict, bh_ok: bool) -> str:
    if res["n"] < MIN_N:
        return "INSUFFICIENT"
    eras_ok = all(e["lift"] > 0 for e in res["eras"].values() if e["n"] >= ERA_MIN and e["lift"] is not None)
    if (res["lift"] is not None and res["lift"] >= MIN_LIFT and bh_ok and eras_ok
            and res["mean"] > res["base_mean"]):
        return "HIGH_PROB"
    return "NO"


# ── breadth from the cache ────────────────────────────────────────────────────

def build_breadth(days: list) -> list:
    pos = {d: t for t, d in enumerate(days)}
    acc = [None] * len(days)
    files = glob.glob(os.path.join(paths.ohlcv_dir(), "*_daily.json"))
    used = 0
    for fpath in files:
        sym = os.path.basename(fpath)[:-len("_daily.json")]
        if instruments.is_excluded(sym):
            continue
        b = pw.load_bars(sym)
        if not b:
            continue
        used += 1
        c, v, bd = b["c"], b["v"], b["days"]
        m50, m200 = rolling_mean(c, 50), rolling_mean(c, 200)
        ca = np.asarray(c, dtype=float)
        low252 = [None] * len(c)
        if len(c) > 252:
            win = np.lib.stride_tricks.sliding_window_view(ca[:-1], 252).min(axis=1)   # min of c[i-252..i-1]
            for i in range(252, len(c)):
                low252[i] = win[i - 252]
        for i in range(1, len(bd)):
            t = pos.get(bd[i])
            if t is None or bd[i] < BR_W[0]:
                continue
            r = acc[t]
            if r is None:
                r = acc[t] = {"n": 0, "n50": 0, "a50": 0, "n200": 0, "a200": 0, "n252": 0, "nl": 0,
                              "adv": 0, "dec": 0, "uv": 0.0, "dv": 0.0}
            r["n"] += 1
            if c[i] > c[i - 1]:
                r["adv"] += 1
                r["uv"] += v[i]
            elif c[i] < c[i - 1]:
                r["dec"] += 1
                r["dv"] += v[i]
            if m50[i] is not None:
                r["n50"] += 1
                r["a50"] += c[i] > m50[i]
            if m200[i] is not None:
                r["n200"] += 1
                r["a200"] += c[i] > m200[i]
            if low252[i] is not None:
                r["n252"] += 1
                r["nl"] += c[i] <= low252[i]
    say(f"breadth: {used} symbols")
    return [r if r is not None and r["n"] >= MIN_BREADTH else None for r in acc]


# ── main ──────────────────────────────────────────────────────────────────────

GROUPS = {
    **{k: IDX for k in ("rsi2_lt5", "rsi14_lt30", "boll_lower", "below200_10", "dd10_cross", "dd20_cross", "down5",
                        "td9", "cap_volume", "coppock_turn", "golden_cross", "back_above200", "midterm_oct",
                        "turn_of_month")},
    **{k: IDX_HL for k in ("key_reversal", "hammer")},
    **{k: VIX_W for k in ("vix_ge30", "vix_spike", "vix_back_below30")},
    **{k: TERM_W for k in ("term_inversion", "inversion_end")},
    **{k: BR_W for k in ("pct50_lt15", "pct200_lt25", "newlows_ge20", "zweig_thrust", "mcclellan_lt_m100",
                         "trin10_ge13", "lowry90")},
    "hmm_calm_return": HMM_W,
}


def main() -> int:
    dd = paths.data_dir()
    g = load_yahoo(os.path.join(dd, GSPC_FILE))
    days = sorted(g)
    c = [g[d]["c"] for d in days]
    v = [g[d]["v"] for d in days]
    hl_ok = [d >= IDX_HL[0] for d in days]
    o = [g[d]["o"] if ok else None for d, ok in zip(days, hl_ok, strict=True)]
    h = [g[d]["h"] if ok else None for d, ok in zip(days, hl_ok, strict=True)]
    lo = [g[d]["l"] if ok else None for d, ok in zip(days, hl_ok, strict=True)]
    say(f"S&P 500 {days[0]} .. {days[-1]} ({len(c)} days)")
    sig = index_signals(o, h, lo, c, v)
    sig["coppock_turn"] = coppock_signal(days, c)
    vx = load_yahoo(os.path.join(dd, VIX_FILE))
    v3 = load_yahoo(os.path.join(dd, VIX3M_FILE))
    sig.update(vix_signals([vx[d]["c"] if d in vx else None for d in days],
                           [v3[d]["c"] if d in v3 else None for d in days]))
    sig.update(breadth_signals(build_breadth(days)))
    sig.update(calendar_signals(days))
    sig["hmm_calm_return"] = hmm_signal(days, c)
    assert set(sig) == set(GROUPS), set(sig) ^ set(GROUPS)

    res = {k: evaluate(first_fires(sig[k]), days, c, GROUPS[k]) for k in GROUPS}
    ok = bh_pass({k: r["p"] for k, r in res.items() if r["n"] >= MIN_N})
    for k, r in res.items():
        r["bh"] = k in ok
        r["verdict"] = verdict(r, k in ok)
    say(f"{'signal':20s} {'n':>4s} {'hit':>6s} {'base':>6s} {'lift':>6s} {'z':>6s} {'mean':>6s} {'bmean':>6s} "
        f"{'near':>5s} {'bnear':>5s}  eras / verdict")
    for k in sorted(res, key=lambda k: -(res[k]["lift"] or -9)):
        r = res[k]
        if not r["n"]:
            say(f"{k:20s} {0:4d}  (no signals)  {r['verdict']}")
            continue
        eras = " ".join(f"{n}:{e['n']}/{e['lift'] * 100:+.0f}" for n, e in r["eras"].items() if e["lift"] is not None)
        say(f"{k:20s} {r['n']:4d} {r['hit'] * 100:6.1f} {r['base_hit'] * 100:6.1f} {r['lift'] * 100:+6.1f} "
            f"{r['z']:6.2f} {r['mean']:6.2f} {r['base_mean']:6.2f} {r['near_low'] * 100:5.0f} "
            f"{r['base_near_low'] * 100:5.0f}  {eras}  {r['verdict']}")
    passed = [k for k, r in res.items() if r["verdict"] == "HIGH_PROB"]
    say(f"HIGH_PROB: {passed or 'none'}")
    out = {"rnd": 151, "run_at": datetime.datetime.now().isoformat(timespec="seconds"),
           "data": {"gspc": [days[0], days[-1]]}, "h": H, "gap": GAP, "results": res, "high_prob": passed}
    path = os.path.join(dd, f"bottom_battery_study_{datetime.date.today().isoformat()}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=1, default=str)
    say(f"wrote {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
