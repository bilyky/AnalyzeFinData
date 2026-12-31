"""
Top-signal study: can breadth, the #123 sell-everything flag or a VIX spike tell when to sell the held index lots?
(R&D #156, owner 2026-12-24: the index lots are held "until max", sold together at a detected top.)
Pre-registered 2026-12-26, before the first run.

R&D #134 found no exit that beat holding about 126 sessions, and #137 found no edge in the red/green day rule, so
today the held lots have no sell rule but the 8% stop. This tests four signals, each against simply holding.

DATA (all closes; synthetic placeholder bars dropped; splits back-adjusted)
  SPY and RSP from our OHLCV cache (Symbol_full). ^VIX and GLD from #123's cache (Data/sell_everything_cache.json,
  Yahoo, ends 2026-11-20), so every run ends on the last ^VIX day. Missing ^VIX/GLD days carry the last close.
  Breadth uses every cached single stock (funds in FUNDS are left out). The stock set is TODAY's survivors, so
  breadth reads high in old years; the yearly mean and count are reported, not hidden.

SIGNALS (read SPY, fire at a close; "near the high" = SPY at least 97% of its 252-session high close)
  B1 breadth_div   near the high AND the share of stocks above their own 200-day average is under 60% AND at
                   least 10 points lower than 63 sessions earlier (the index holds up on fewer stocks).
  B2 new_lows      near the high AND the 10-session average of (52-week new highs - new lows) / stocks counted
                   is below 0 (more stocks at yearly lows than highs).
  F  flag123       #123's sell-everything flag, gold version (sell_everything_study.classify, unchanged), from
                   2004-11 (GLD start), used here as a sell signal.
  V  vix_spike     SPY at least 95% of its 252-session high AND ^VIX up 30% or more over 5 sessions AND ^VIX was
                   under 20 at some close in the 20 sessions before (a jump from calm).

STRATEGY (one lot, at closes, same rule for every signal and the placebo)
  Start invested. A signal while invested sells at that close. Buy back at the first close at least 5% under the
  sale price (the ride's "5% under the last buy") or 126 sessions after the sale, whichever comes first. A sale
  plus its buy-back costs COST (0.10%). Hold = invested every day. Each signal runs from the first day all of its
  inputs exist; hold is measured over the same days. RSP runs the same SPY signals on RSP prices (from 2003-05).

DECISION RULE (per signal, judged on SPY; risk first)
  TOP_SIGNAL  (a) the worst drawdown is at least 3 points smaller than hold's, AND (b) the return is at least hold's
              in each half (before / from 2013-01-01), AND (c) the total return beats at least 90% of 500 placebo
              runs (seed 156). A placebo run fires on as many random days as the signal fired, drawn from the days
              SPY was at least 95% of its 252-session high, with the same buy-back rule.
              -> the signal goes to the markers shadow log (#139) first; it drives no sale until it has a live record.
  NOT_ADOPT   otherwise. RSP results are reported, not judged.
  Four signals are tested, so one pass by luck is possible; the both-halves and placebo bars are there for that.

NOT MEASURED / BIASES
  Survivor stocks in breadth; one index history (US stocks recovered after every fall in this sample); closes only;
  no taxes (a real sale of the plan lots has tax and wash-sale effects); one lot instead of the ride's steps.

Usage:
    AETHER_CACHE_DIR=<main>/Data AETHER_DATA_DIR=<main>/Data python scripts/backtesting/top_signal_study.py
"""
import argparse
import datetime
import json
import os
import random
import sys

import numpy as np

BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, BASE_DIR)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import sell_everything_study as se
from portfolio_backtest import is_synthetic
from aether import paths
from aether.risk_utils import split_adjust_ohlcv

HIGH_WIN = 252
NEAR_B = 0.97
NEAR_V = 0.95
BREADTH_MAX = 60.0
BREADTH_DROP = 10.0
BREADTH_LAG = 63
NHNL_AVG = 10
VIX_JUMP = 1.30
VIX_CALM = 20.0
VIX_CALM_WIN = 20
REBUY_DROP = 0.05
REBUY_MAX = 126
COST = 0.001
SPLIT = "2013-01-01"
DD_GAIN = 3.0
PLACEBO_N = 500
PLACEBO_PCT = 0.90
SEED = 156
SIGNALS = ("breadth_div", "new_lows", "flag123", "vix_spike")
FUNDS = frozenset("""AIQ ARKK BITI BITO BKX BOIL BOTZ CARZ CIBR COPX DFEN DTCR EEM ETHT EWT EWY FXE FXI FXY GDX GLD
GLDI GUSH HACK HUI IBB IRBO ITA IWM IYE IYR KBE KIE KWEB MAGS OMFL PAVE PHYS QQQ QYLD RCD ROBO RSP RYZ SIL SILJ SMH
SOXX SPCX SPY SQLV SQQQ TLT TQQQ UDOW URA UUP UVXY VXX VYM XES XHB XLE XLF XLK XLP XLU XLV XOP XSW""".split())


# ---------- data ----------

def adjusted_closes(ts: dict) -> tuple[list, list]:
    """(dates, split-adjusted closes) from an Alpha-Vantage-style daily series, placeholder bars dropped."""
    dates = sorted(d for d in ts if not is_synthetic(ts[d]))
    if not dates:
        return [], []
    raw = {k: [float(ts[d][k]) for d in dates] for k in ("1. open", "2. high", "3. low", "4. close")}
    _h, _l, closes = split_adjust_ohlcv(raw["1. open"], raw["2. high"], raw["3. low"], raw["4. close"])
    return dates, [float(c) for c in closes]


def align(days: list, series: dict) -> list:
    """Closes on each of `days` from {date: close}, carrying the last known close; None before the first."""
    out, last = [], None
    for d in days:
        if d in series and series[d]:
            last = float(series[d])
        out.append(last)
    return out


def breadth(days: list, universe: dict) -> dict:
    """Per SPY day: pct of counted stocks above their own 200-day average, (new highs - new lows) / counted, counted.
    universe: {symbol: (dates, closes)}. A stock counts for 'above 200' from its 200th bar and for new highs/lows
    from its 252nd bar."""
    pos = {d: i for i, d in enumerate(days)}
    n = len(days)
    above = np.zeros(n)
    count200 = np.zeros(n)
    nhnl = np.zeros(n)
    count252 = np.zeros(n)
    for dates, closes in universe.values():
        c = np.asarray(closes, dtype=float)
        cs = np.cumsum(np.concatenate([[0.0], c]))
        for k, d in enumerate(dates):
            i = pos.get(d)
            if i is None:
                continue
            if k >= 199:
                count200[i] += 1
                above[i] += c[k] > (cs[k + 1] - cs[k - 199]) / 200
            if k >= HIGH_WIN - 1:
                w = c[k - HIGH_WIN + 1:k + 1]
                count252[i] += 1
                nhnl[i] += int(c[k] >= w.max()) - int(c[k] <= w.min())
    pct = [100 * a / m if m else None for a, m in zip(above, count200, strict=True)]
    net = [h / m if m else None for h, m in zip(nhnl, count252, strict=True)]
    return {"pct_above_200": pct, "nhnl": net, "counted": [int(x) for x in count200]}


# ---------- signals ----------

def high252(spy: list, i: int) -> float | None:
    return max(spy[i - HIGH_WIN + 1:i + 1]) if i >= HIGH_WIN - 1 else None


def sig_breadth_div(spy, pct, i) -> bool | None:
    h = high252(spy, i)
    if h is None or i < BREADTH_LAG or pct[i] is None or pct[i - BREADTH_LAG] is None:
        return None
    return spy[i] >= NEAR_B * h and pct[i] < BREADTH_MAX and pct[i] <= pct[i - BREADTH_LAG] - BREADTH_DROP


def sig_new_lows(spy, nhnl, i) -> bool | None:
    h = high252(spy, i)
    win = nhnl[i - NHNL_AVG + 1:i + 1] if i >= NHNL_AVG - 1 else []
    if h is None or len(win) < NHNL_AVG or any(x is None for x in win):
        return None
    return spy[i] >= NEAR_B * h and sum(win) / NHNL_AVG < 0


def sig_flag123(spy, vix, gold, i) -> bool | None:
    lb = se.LOOKBACK
    if i < lb or any(x is None for x in (vix[i], vix[i - lb], gold[i], gold[i - lb])):
        return None
    return se.classify(spy, vix, gold, None, i) == "flag"


def sig_vix_spike(spy, vix, i) -> bool | None:
    h = high252(spy, i)
    if h is None or i < VIX_CALM_WIN or vix[i] is None or vix[i - 5] is None:
        return None
    before = vix[i - VIX_CALM_WIN:i]
    if any(x is None for x in before):
        return None
    return spy[i] >= NEAR_V * h and vix[i] / vix[i - 5] >= VIX_JUMP and min(before) < VIX_CALM


def fires(name: str, spy, vix, gold, br) -> list:
    """Per day True / False / None (inputs missing) for one signal."""
    out = []
    for i in range(len(spy)):
        if name == "breadth_div":
            out.append(sig_breadth_div(spy, br["pct_above_200"], i))
        elif name == "new_lows":
            out.append(sig_new_lows(spy, br["nhnl"], i))
        elif name == "flag123":
            out.append(sig_flag123(spy, vix, gold, i))
        else:
            out.append(sig_vix_spike(spy, vix, i))
    return out


# ---------- strategy ----------

def simulate(px: list, sell_days: set, start: int, end: int) -> dict:
    """Equity curve (1.0 at `start`) for the sell / buy-back rule over px[start..end], and the trades."""
    eq = [1.0]
    invested, sale_px, sale_i, trades = True, None, None, []
    for i in range(start + 1, end + 1):
        v = eq[-1] * (px[i] / px[i - 1] if invested else 1.0)
        if invested and i in sell_days:
            invested, sale_px, sale_i = False, px[i], i
            v *= 1 - COST / 2
        elif not invested and (px[i] <= sale_px * (1 - REBUY_DROP) or i - sale_i >= REBUY_MAX):
            invested = True
            v *= 1 - COST / 2
            trades.append((sale_i, i))
        eq.append(v)
    if not invested:
        trades.append((sale_i, None))
    return {"eq": eq, "trades": trades}


def max_drawdown(eq: list) -> float:
    peak, worst = eq[0], 0.0
    for v in eq:
        peak = max(peak, v)
        worst = min(worst, v / peak - 1)
    return worst


def half_returns(eq: list, days: list, start: int) -> tuple[float, float]:
    """Return before SPLIT and from SPLIT on, from one equity curve that starts at days[start]."""
    cut = next((k for k, d in enumerate(days[start:start + len(eq)]) if d >= SPLIT), len(eq) - 1)
    return eq[cut] / eq[0] - 1, eq[-1] / eq[cut] - 1


def placebo_returns(px, pool: list, k: int, start: int, end: int, n=PLACEBO_N, seed=SEED) -> list:
    rng = random.Random(seed)
    out = []
    for _ in range(n):
        days_ = set(rng.sample(pool, min(k, len(pool)))) if k else set()
        out.append(simulate(px, days_, start, end)["eq"][-1] - 1)
    return out


def decide(sig: dict, hold: dict, placebo: list) -> dict:
    dd_gain = 100 * (sig["max_dd"] - hold["max_dd"])
    halves_ok = all(s >= h for s, h in zip(sig["halves"], hold["halves"], strict=True))
    beat = sum(1 for p in placebo if sig["total"] > p) / len(placebo) if placebo else 0.0
    ok = dd_gain >= DD_GAIN and halves_ok and beat >= PLACEBO_PCT
    return {"dd_gain_pts": round(dd_gain, 2), "halves_ok": halves_ok, "beats_placebo_share": round(beat, 3),
            "verdict": "TOP_SIGNAL" if ok else "NOT_ADOPT"}


def run_one(name, days, px, spy, fired, start, end, judged) -> dict:
    sell = {i for i in range(start, end + 1) if fired[i]}
    s = simulate(px, sell, start, end)
    h = simulate(px, set(), start, end)

    def stats(r):
        return {"total": r["eq"][-1] - 1, "max_dd": max_drawdown(r["eq"]), "halves": half_returns(r["eq"], days, start)}

    sig, hold = stats(s), stats(h)
    rep = {"range": [days[start], days[end]], "fire_days": len(sell),
           "sales": len(s["trades"]),
           "signal": {k: (round(100 * v, 2) if k != "halves" else [round(100 * x, 2) for x in v]) for k, v in sig.items()},
           "hold": {k: (round(100 * v, 2) if k != "halves" else [round(100 * x, 2) for x in v]) for k, v in hold.items()},
           # [sale day, buy-back day (None = still out), price change from sale to buy-back (or the last day), %]
           "trades": [[days[a], days[b] if b is not None else None,
                       round(100 * ((px[b] if b is not None else px[end]) / px[a] - 1), 2)] for a, b in s["trades"]]}
    if judged:
        pool = [i for i in range(start, end + 1) if high252(spy, i) and spy[i] >= NEAR_V * high252(spy, i)]
        pl = placebo_returns(px, pool, len(sell), start, end)
        rep["placebo_median_total_pct"] = round(100 * float(np.median(pl)), 2) if pl else None
        rep["decision"] = decide(sig, hold, pl)
    return rep


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.strip().split("\n")[0])
    ap.parse_args(argv)
    sym_dir = os.path.join(paths.cache_dir(), "Symbol_full")

    def load(sym):
        with open(os.path.join(sym_dir, f"{sym}_daily.json"), encoding="utf-8") as f:
            return adjusted_closes(json.load(f).get("Time Series (Daily)") or {})

    with open(os.path.join(paths.data_dir(), "sell_everything_cache.json"), encoding="utf-8") as f:
        yc = json.load(f)
    last_vix = max(yc["^VIX"])
    sd, sc = load("SPY")
    keep = [k for k, d in enumerate(sd) if d <= last_vix]
    days = [sd[k] for k in keep]
    spy = [sc[k] for k in keep]
    vix = align(days, yc["^VIX"])
    gold = align(days, yc["GLD"])
    rd, rc = load("RSP")
    rsp = align(days, dict(zip(rd, rc, strict=True)))
    universe = {}
    for fn in sorted(os.listdir(sym_dir)):
        sym = fn.replace("_daily.json", "")
        if not fn.endswith("_daily.json") or sym in FUNDS:
            continue
        try:
            d, c = load(sym)
        except (OSError, ValueError, KeyError):
            continue
        if len(d) >= 200:
            universe[sym] = (d, c)
    br = breadth(days, universe)
    end = len(days) - 1
    rep = {"run_at": datetime.datetime.now().isoformat(timespec="seconds"), "range": [days[0], days[-1]],
           "stocks_in_breadth": len(universe), "signals": {}, "breadth_by_year": {}}
    for y in sorted({d[:4] for d in days}):
        ks = [i for i, d in enumerate(days) if d[:4] == y and br["pct_above_200"][i] is not None]
        if ks:
            rep["breadth_by_year"][y] = {"mean_pct_above_200": round(sum(br["pct_above_200"][i] for i in ks) / len(ks), 1),
                                         "stocks_counted": max(br["counted"][i] for i in ks)}
    rsp_first = next(i for i, v in enumerate(rsp) if v is not None)
    for name in SIGNALS:
        fired = fires(name, spy, vix, gold, br)
        start = next(i for i, v in enumerate(fired) if v is not None)
        r = {"SPY": run_one(name, days, spy, spy, fired, start, end, judged=True)}
        r_start = max(start, rsp_first + 1)
        r["RSP"] = run_one(name, days, rsp, spy, fired, r_start, end, judged=False)
        rep["signals"][name] = r
        d = r["SPY"]["decision"]
        sys.stdout.write(f"{name}: {r['SPY']['range']} fires {r['SPY']['fire_days']} sales {r['SPY']['sales']} | "
                         f"SPY {r['SPY']['signal']} vs hold {r['SPY']['hold']} | placebo median "
                         f"{r['SPY']['placebo_median_total_pct']} | {d}\n"
                         f"   RSP {r['RSP']['signal']} vs hold {r['RSP']['hold']}\n")
    out = os.path.join(paths.data_dir(), f"top_signal_study_{datetime.date.today().isoformat()}.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(rep, f, indent=1)
    sys.stdout.write(f"stocks in breadth {len(universe)}; wrote {out}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
