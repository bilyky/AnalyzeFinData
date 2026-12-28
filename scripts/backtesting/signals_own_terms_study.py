"""
R&D #152 - Known signals on their creators' own terms. Pre-registered 2026-12-22, before the first run.

Why: R&D #151 judged 29 signals by one yardstick (S&P up after 20 sessions vs any day). Owner 2026-12-22: "looks
like you are saying that all who created those signals missed the point" - fair: several signals were built for
another horizon or as part of a full trading rule. This study tests each one on the claim its author made, as that
claim is commonly published (written from general knowledge, not re-read from the original books - a limit).

DATA: ^GSPC daily 1927-2026 (price only, no dividends; high / low / open real from 1962); breadth from our cache
(2001 on, survivor bias) via bottom_battery_study (R&D #151). Index = S&P 500 throughout.

THE CLAIMS AND THEIR TESTS (each judged after the method was published where the date is known, so the test is
out of sample for the author)
  TOM   Turn of month (Ariel 1987; Lakonishok & Smidt 1988): the last session of a month plus the first three of
        the next beat other days. Trade: close of the 2nd-last session -> close of the 3rd session of the new month
        (4 sessions). Statistic: mean window return minus the mean of all 4-session returns; t over months.
        Judged 1988-2026; 1950-1987 reported.
  RSI2  Connors & Alvarez (2008): close above its 200-day mean and Wilder RSI(2) < 5 -> buy at the close, sell at
        the first close above the 5-day mean; one trade at a time. Statistic: mean trade return vs 2,000 random
        trades (seed 152) that enter on days above the 200-day mean and hold for the same lengths; p = share of
        random means >= actual. Judged 2009-2026.
  TD9   DeMark (1994): a perfected buy setup - 9 closes in a row each below the close 4 sessions earlier, and the
        low of bar 8 or 9 at or under the lows of bars 6 and 7 - marks exhaustion; the bounce comes within ~4 bars.
        Statistic: share up after 4 sessions vs any day (binomial z). Judged 1995-2026.
  HAMMER Nison (1991): a hammer after a decline, confirmed by a higher close the next session. Decline: close below
        the close 10 sessions earlier. Hammer: lower shadow >= 2x the body, upper shadow <= 10% of the range.
        Entry at the confirming close. Statistic: share up after 10 sessions vs any day. Judged 1992-2026.
  ZWEIG Zweig (1986): breadth thrust (10-day EMA of advancers / (advancers + decliners) from < 0.40 to > 0.615 within
        10 sessions) precedes strong 6- and 12-month gains. Statistic: 12-month (252-session) return minus the
        mean of all 12-month returns; signals at least 252 sessions apart; t. 2001-2026 (our breadth); 6 months
        reported.
  COPPOCK Coppock (1962): the monthly curve (WMA10 of ROC14 + ROC11) turning up below 0 is a long-term buy.
        Statistic: 12-month return minus the base mean; signals at least 12 months apart; t. Judged 1963-2026.
  MIDTERM Stock Trader's Almanac (Hirsch, from 1968): the midterm-year October low is the cycle's best buy.
        Statistic: 12-month return from the first October session of each midterm year minus the base mean; t.
        Judged 1970-2022 entries.
  GOLDEN Golden / death cross as a trend filter: hold the index while its 50-day mean is above its 200-day mean
        (decided at the close, applied from the next session), else cash at 0%. Claim: smaller losses. Judged
        1950-2026 vs buy-and-hold.

DECISION RULE
  The seven tests with a p-value (TOM, RSI2, TD9, HAMMER, ZWEIG, COPPOCK, MIDTERM) use a one-sided p and
  Benjamini-Hochberg at q = 0.05 across the seven. WORKS = passes BH with the effect in the claimed direction and
  enough events (n >= 30 for TOM / RSI2 / TD9 / HAMMER; n >= 10 for the 12-month signals); TOO_FEW below that;
  NOT_SHOWN otherwise. GOLDEN WORKS if its worst drawdown is at least 10 points shallower than buy-and-hold AND its
  Sharpe (daily, cash at 0%) is not lower; else NOT_SHOWN.
  Action: a WORKS signal is a candidate input for a later combination study (owner 2026-12-22: "combination of
  signals and some of PG ratings"); nothing is wired from this study.

REPORTED, NOT JUDGED: each test's two halves of its judged window; TOM before 1988; RSI2 with RSI(2) < 10 and before
2009; Zweig and Coppock 6-month numbers; golden cross CAGR / drawdown / Sharpe by era.

NOT MEASURED: dividends, costs, slippage, T-bill interest on cash (understates GOLDEN), single stocks; the claims
are paraphrased from general knowledge, not quoted from the sources.
"""
from __future__ import annotations

import datetime
import json
import math
import os
import random
import sys

import numpy as np

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))
sys.path.insert(0, os.path.abspath(os.path.dirname(__file__)))
import bottom_battery_study as bb  # noqa: E402
from aether import paths  # noqa: E402

SEED = 152
N_RANDOM = 2000
Q = 0.05
MIN_N_SHORT = 30
MIN_N_LONG = 10
YEAR = 252


def say(msg: str = "") -> None:
    sys.stdout.write(msg + "\n")


def ret(c, a, b):
    return c[b] / c[a] - 1 if 0 <= a < b < len(c) else None


def tstat(xs):
    n = len(xs)
    if n < 3:
        return None
    m = sum(xs) / n
    sd = math.sqrt(sum((x - m) ** 2 for x in xs) / (n - 1))
    return m / (sd / math.sqrt(n)) if sd > 0 else None


def p_from_z(z):
    return None if z is None else 0.5 * math.erfc(z / math.sqrt(2))


def wilder_rsi(c: list, n: int = 2) -> list:
    out = [None] * len(c)
    if len(c) <= n:
        return out
    g = [max(c[i] - c[i - 1], 0.0) for i in range(1, len(c))]
    lo = [max(c[i - 1] - c[i], 0.0) for i in range(1, len(c))]
    ag, al = sum(g[:n]) / n, sum(lo[:n]) / n
    for i in range(n, len(c)):
        if i > n:
            ag = (ag * (n - 1) + g[i - 1]) / n
            al = (al * (n - 1) + lo[i - 1]) / n
        out[i] = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
    return out


def in_win(d, a, b):
    return a <= d <= b


# ── TOM ───────────────────────────────────────────────────────────────────────

def tom_windows(days: list) -> list:
    """(entry, exit) index pairs: close of the 2nd-last session of a month -> close of the 3rd session of the next."""
    ends = [t for t in range(len(days) - 1) if days[t + 1][:7] != days[t][:7]]
    out = []
    for e in ends:
        if e - 1 >= 0 and e + 3 < len(days) and days[e + 3][:7] == days[e + 1][:7]:
            out.append((e - 1, e + 3))
    return out


def test_tom(days, c, a, b):
    wins = [(x, y) for x, y in tom_windows(days) if in_win(days[x], a, b)]
    span = [t for t in range(len(c) - 4) if in_win(days[t], a, b)]
    base = sum(ret(c, t, t + 4) for t in span) / len(span)
    ex = [ret(c, x, y) - base for x, y in wins]
    t = tstat(ex)
    return {"n": len(ex), "mean_ex_pct": sum(ex) / len(ex) * 100, "t": t, "p": p_from_z(t)}


# ── RSI2 (Connors) ────────────────────────────────────────────────────────────

def connors_trades(c: list, rsi: list, m200: list, m5: list, cut: float = 5.0) -> list:
    """(entry, exit) pairs: enter at close when c > 200-day mean and RSI(2) < cut; exit at first close > 5-day mean."""
    out, t = [], 0
    n = len(c)
    while t < n:
        if rsi[t] is not None and m200[t] is not None and c[t] > m200[t] and rsi[t] < cut:
            x = next((k for k in range(t + 1, n) if m5[k] is not None and c[k] > m5[k]), None)
            if x is None:
                break
            out.append((t, x))
            t = x + 1
        else:
            t += 1
    return out


def random_control(c, eligible: list, holds: list, n: int = N_RANDOM, seed: int = SEED) -> list:
    """Mean return of len(holds) random trades per draw; entries from `eligible`, hold lengths from `holds`."""
    rng = random.Random(seed)
    means = []
    for _ in range(n):
        rs = []
        for h in holds:
            e = rng.choice(eligible)
            r = ret(c, e, e + h)
            if r is not None:
                rs.append(r)
        means.append(sum(rs) / len(rs))
    return means


def test_rsi2(days, c, a, b, cut=5.0):
    rsi = wilder_rsi(c, 2)
    m200, m5 = bb.rolling_mean(c, 200), bb.rolling_mean(c, 5)
    tr = [(x, y) for x, y in connors_trades(c, rsi, m200, m5, cut) if in_win(days[x], a, b)]
    rs = [ret(c, x, y) for x, y in tr]
    holds = [y - x for x, y in tr]
    elig = [t for t in range(len(c) - 60) if in_win(days[t], a, b) and m200[t] is not None and c[t] > m200[t]]
    ctrl = random_control(c, elig, holds)
    actual = sum(rs) / len(rs)
    p = sum(1 for m in ctrl if m >= actual) / len(ctrl)
    return {"n": len(rs), "mean_trade_pct": actual * 100, "win": sum(r > 0 for r in rs) / len(rs),
            "mean_hold": sum(holds) / len(holds), "ctrl_mean_pct": sum(ctrl) / len(ctrl) * 100, "p": p}


# ── binomial hit-rate tests (TD9, HAMMER) ─────────────────────────────────────

def hit_test(fires, days, c, a, b, h):
    fs = [t for t in fires if in_win(days[t], a, b) and t + h < len(c)]
    span = [t for t in range(len(c) - h) if in_win(days[t], a, b)]
    p0 = sum(1 for t in span if c[t + h] > c[t]) / len(span)
    k = sum(1 for t in fs if c[t + h] > c[t])
    n = len(fs)
    z = (k - n * p0) / math.sqrt(n * p0 * (1 - p0)) if n and 0 < p0 < 1 else None
    return {"n": n, "hit": k / n if n else None, "base": p0, "z": z, "p": p_from_z(z)}


def td9_perfected(c, lo) -> list:
    out = [False] * len(c)
    cnt = 0
    for t in range(len(c)):
        cnt = cnt + 1 if t >= 4 and c[t] < c[t - 4] else 0
        if cnt == 9 and None not in lo[t - 3:t + 1]:
            # bars 6,7,8,9 = t-3, t-2, t-1, t
            out[t] = min(lo[t - 1], lo[t]) <= min(lo[t - 3], lo[t - 2])
    return out


def hammer_confirmed(o, h, lo, c) -> list:
    """True on the confirming session (t), for a hammer at t-1 after a decline."""
    out = [False] * len(c)
    for t in range(11, len(c)):
        k = t - 1
        if None in (o[k], h[k], lo[k]):
            continue
        rng = h[k] - lo[k]
        if rng <= 0:
            continue
        body = abs(c[k] - o[k])
        lower = min(o[k], c[k]) - lo[k]
        upper = h[k] - max(o[k], c[k])
        out[t] = c[k] < c[k - 10] and lower >= 2 * body and upper <= 0.1 * rng and c[t] > c[k]
    return out


# ── long-horizon event tests (ZWEIG, COPPOCK, MIDTERM) ────────────────────────

def long_test(fires, days, c, a, b, h=YEAR, gap=YEAR):
    fset = set(fires)
    fs = [t for t in bb.first_fires([t in fset for t in range(len(c))], gap)
          if in_win(days[t], a, b) and t + h < len(c)]
    span = [t for t in range(len(c) - h) if in_win(days[t], a, b)]
    base = sum(ret(c, t, t + h) for t in span) / len(span)
    ex = [ret(c, t, t + h) - base for t in fs]
    ts = tstat(ex)
    return {"n": len(ex), "mean_ex_pct": (sum(ex) / len(ex) * 100) if ex else None, "t": ts, "p": p_from_z(ts),
            "dates": [days[t] for t in fs]}


def midterm_entries(days) -> list:
    return [t for t in range(1, len(days)) if days[t][5:7] == "10" and int(days[t][:4]) % 4 == 2
            and days[t - 1][:7] != days[t][:7]]


# ── GOLDEN ────────────────────────────────────────────────────────────────────

def golden_curve(c: list, a_idx: int, b_idx: int):
    """Daily returns of: hold when 50-day > 200-day at the prior close, else 0; and buy-and-hold."""
    m50, m200 = bb.rolling_mean(c, 50), bb.rolling_mean(c, 200)
    strat, bh = [], []
    for t in range(max(a_idx, 201), b_idx + 1):
        r = c[t] / c[t - 1] - 1
        on = m50[t - 1] is not None and m200[t - 1] is not None and m50[t - 1] > m200[t - 1]
        strat.append(r if on else 0.0)
        bh.append(r)
    return strat, bh


def curve_stats(rs: list) -> dict:
    eq, peak, mdd = 1.0, 1.0, 0.0
    for r in rs:
        eq *= 1 + r
        peak = max(peak, eq)
        mdd = min(mdd, eq / peak - 1)
    yrs = len(rs) / YEAR
    sd = float(np.std(rs))
    return {"cagr_pct": (eq ** (1 / yrs) - 1) * 100, "max_dd_pct": mdd * 100,
            "sharpe": (float(np.mean(rs)) / sd * math.sqrt(YEAR)) if sd > 0 else None}


def golden_verdict(s: dict, b: dict) -> str:
    ok = s["max_dd_pct"] >= b["max_dd_pct"] + 10 and s["sharpe"] is not None and b["sharpe"] is not None \
        and s["sharpe"] >= b["sharpe"]
    return "WORKS" if ok else "NOT_SHOWN"


# ── verdict ───────────────────────────────────────────────────────────────────

def verdicts(res: dict, kinds: dict) -> dict:
    ps = {k: r["p"] for k, r in res.items() if r.get("p") is not None and r["n"] >= kinds[k]}
    ok = bb.bh_pass(ps, Q)
    out = {}
    for k, r in res.items():
        eff = r.get("mean_ex_pct", r.get("mean_trade_pct"))
        if k == "TD9" or k == "HAMMER":
            eff = None if r["hit"] is None else r["hit"] - r["base"]
        if r["n"] < kinds[k]:
            out[k] = "TOO_FEW"
        elif k in ok and eff is not None and eff > 0:
            out[k] = "WORKS"
        else:
            out[k] = "NOT_SHOWN"
    return out


def main() -> int:
    dd = paths.data_dir()
    g = bb.load_yahoo(os.path.join(dd, bb.GSPC_FILE))
    days = sorted(g)
    c = [g[d]["c"] for d in days]
    hl = [d >= "1962-01-01" for d in days]
    o = [g[d]["o"] if ok else None for d, ok in zip(days, hl, strict=True)]
    h = [g[d]["h"] if ok else None for d, ok in zip(days, hl, strict=True)]
    lo = [g[d]["l"] if ok else None for d, ok in zip(days, hl, strict=True)]
    END = "9999-12-31"
    res = {
        "TOM": test_tom(days, c, "1988-01-01", END),
        "RSI2": test_rsi2(days, c, "2009-01-01", END),
        "TD9": hit_test([t for t, x in enumerate(td9_perfected(c, lo)) if x], days, c, "1995-01-01", END, 4),
        "HAMMER": hit_test([t for t, x in enumerate(hammer_confirmed(o, h, lo, c)) if x], days, c,
                           "1992-01-01", END, 10),
    }
    zw = bb.breadth_signals(bb.build_breadth(days))["zweig_thrust"]
    res["ZWEIG"] = long_test([t for t, x in enumerate(zw) if x], days, c, "2001-01-01", END)
    res["COPPOCK"] = long_test([t for t, x in enumerate(bb.coppock_signal(days, c)) if x], days, c,
                               "1963-01-01", END)
    res["MIDTERM"] = long_test(midterm_entries(days), days, c, "1970-01-01", "2022-12-31")
    kinds = {"TOM": MIN_N_SHORT, "RSI2": MIN_N_SHORT, "TD9": MIN_N_SHORT, "HAMMER": MIN_N_SHORT,
             "ZWEIG": MIN_N_LONG, "COPPOCK": MIN_N_LONG, "MIDTERM": MIN_N_LONG}
    v = verdicts(res, kinds)
    t0 = next(t for t, d in enumerate(days) if d >= "1950-01-01")
    s_rs, b_rs = golden_curve(c, t0, len(c) - 1)
    gs, gb = curve_stats(s_rs), curve_stats(b_rs)
    v["GOLDEN"] = golden_verdict(gs, gb)
    res["GOLDEN"] = {"strategy": gs, "buy_hold": gb}

    rep = {"TOM_1950_1987": test_tom(days, c, "1950-01-01", "1987-12-31"),
           "TOM_halves": [test_tom(days, c, "1988-01-01", "2006-12-31"), test_tom(days, c, "2007-01-01", END)],
           "RSI2_lt10": test_rsi2(days, c, "2009-01-01", END, 10.0),
           "RSI2_before_2009": test_rsi2(days, c, "1950-01-01", "2008-12-31"),
           "TD9_halves": [hit_test([t for t, x in enumerate(td9_perfected(c, lo)) if x], days, c, a, b, 4)
                          for a, b in (("1995-01-01", "2010-12-31"), ("2011-01-01", END))],
           "HAMMER_halves": [hit_test([t for t, x in enumerate(hammer_confirmed(o, h, lo, c)) if x], days, c, a, b,
                                      10) for a, b in (("1992-01-01", "2008-12-31"), ("2009-01-01", END))],
           "ZWEIG_6m": long_test([t for t, x in enumerate(zw) if x], days, c, "2001-01-01", END, h=126, gap=YEAR),
           "COPPOCK_6m": long_test([t for t, x in enumerate(bb.coppock_signal(days, c)) if x], days, c,
                                   "1963-01-01", END, h=126, gap=YEAR)}
    for a, b in (("1950-01-01", "1979-12-31"), ("1980-01-01", "1999-12-31"), ("2000-01-01", END)):
        ia = next(t for t, d in enumerate(days) if d >= a)
        ib = max(t for t, d in enumerate(days) if d <= b)
        s2, b2 = golden_curve(c, ia, ib)
        rep[f"GOLDEN_{a[:4]}"] = {"strategy": curve_stats(s2), "buy_hold": curve_stats(b2)}

    for k, r in res.items():
        if k == "GOLDEN":
            say(f"GOLDEN  strategy {gs}  buy-hold {gb}  -> {v[k]}")
        else:
            say(f"{k:8s} " + " ".join(f"{kk}={(round(vv, 3) if isinstance(vv, float) else vv)}"
                                      for kk, vv in r.items() if kk != "dates") + f"  -> {v[k]}")
    for k, r in rep.items():
        say(f"   reported {k}: {r}")
    out = {"rnd": 152, "run_at": datetime.datetime.now().isoformat(timespec="seconds"), "results": res,
           "verdicts": v, "reported": rep}
    path = os.path.join(dd, f"signals_own_terms_study_{datetime.date.today().isoformat()}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=1, default=str)
    say(f"wrote {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
