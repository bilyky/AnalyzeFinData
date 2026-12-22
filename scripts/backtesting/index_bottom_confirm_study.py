"""
R&D #148 (first numbered #145; renumbered 2026-12-21 after the run because PR #361 already used #145) - Detect the bounce, don't predict it: does waiting for a confirmation after an S&P 500 dip beat buying the
dip? (owner 2026-12-21: "but it bounces at some point, how to detect that point?", "go"). Pre-registered 2026-12-21,
before the first run of this script.

Why: R&D #143 found no lasting bounce right after a 3% two-week dip (S&P 500 1953-2026, t 1.13) and that a dip mostly
predicts higher risk (next-10 volatility 1.35x normal; 43% of dips lower 10 sessions later). R&D #131 found buying the
index snap-back fails and left open "confirm the recovery after it forms". R&D #92 found, on single stocks, that
waiting for a bullish RSI divergence beat buying the stretch day (+1.88 pp, t 6.7). This asks the same of the index.

DATA: ^GSPC daily from the Yahoo chart API (Data/external/spx_20261221/yahoo_gspc.json, fetched 2026-12-21: closes
from 1927, volume from 1950; no Saturday bars before 1952). Price index, close-to-close, no costs.
JUDGED WINDOW 1953-01-02 .. latest; ERAS 1953-1969, 1970-1989, 1990-2006, 2007-on. Reported: 1928-1952 (no volume,
so S3 cannot fire there).

EPISODES: a dip day d = R&D #143's event (close(d)/close(d-10) - 1 <= -3%). After d, signals are watched on days
d+1 .. d+WAIT (WAIT = 40 sessions). Episodes don't overlap: the next dip day may come only GAP = WAIT + H = 80
sessions after d, so every outcome window ends before the next episode starts.

SIGNALS (fixed list; each on data up to that close only):
  S1 RSI divergence: aether.scoring.rsi_divergence_score(ts, day) > 0 (the production detector, as in R&D #92).
  S2 Higher low + 50-day: close > its 50-session mean, and the lowest close of the last 10 sessions is above the lowest
     close from d up to 10 sessions ago (needs k - 10 >= d).
  S3 Follow-through day: k is the 4th session or later after the lowest close since d (no lower close since), the
     close is up >= 1.25% on the day, and volume is above the day before's.
  S4 Channel break: close above the highest close of the 20 sessions before it.
  S5 Risk back to normal: the stdev of the last 10 daily returns is below the stdev of the 60 daily returns that ended
     10 sessions before d (the calm before the dip).
For each signal, entry = the close of the first day it fires in d+1 .. d+WAIT; if it never fires, the waiter stays in
cash (return 0) for that episode.

OUTCOMES (H = 40 sessions, a short recovery ride):
  DIP  = return from close(d) to close(d+H) (buying the dip).
  WAIT = return from the entry close to the close H sessions later, or 0 if no signal.
  D    = WAIT - DIP, per episode (paired). Mean, t (plain; episodes don't overlap).
  X    = for episodes where the signal fired: its return minus the era's mean H-session return over every session
         (does the confirmed entry beat a random day?).
PASS for a signal: (a) D mean > 0 with t >= 2.6 (five signals: two-sided 0.05/5); (b) D mean > 0 in at least 3 of the
4 eras; (c) X mean > 0. Verdicts: CONFIRMS (a, b, c), BEATS_DIP_ONLY (a, b, not c), NO.
Action: CONFIRMS -> propose a "Recovery confirmed" marker in shadow (record only; its own change, owner OK). Nothing
is wired from this study.

REPORTED, not judged: H = 20 and 60 (same episodes); the share of episodes each signal fires and the median wait; the
price paid vs close(d) (how much of the move waiting gives up); false starts (a close below the episode's low inside
20 sessions after the entry); the lowest close inside H after entry (median, 10th percentile); D in the hard years
(1929-32, 1973-74, 2000-02, 2007-09, 2022); what buying the dip did in the episodes where the signal never fired.

NOT MEASURED / BIASES: one index; close fills at the signal close (a live run would act near the close, as the
markers do); no costs, no stops; signal parameters are the common textbook ones, set here before any run.

Usage (from a worktree):  AETHER_DATA_DIR=<main>/Data python scripts/backtesting/index_bottom_confirm_study.py
"""
import datetime
import json
import math
import os
import statistics
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))

from aether import paths, scoring  # noqa: E402

RAW = os.path.join("external", "spx_20261221", "yahoo_gspc.json")
DROP, LOOKBACK = -0.03, 10
WAIT, H = 40, 40
GAP = WAIT + H
T_PASS = 2.6
ERAS = (("1953-1969", "1953-01-01", "1969-12-31"), ("1970-1989", "1970-01-01", "1989-12-31"),
        ("1990-2006", "1990-01-01", "2006-12-31"), ("2007-on", "2007-01-01", "9999-12-31"))
EARLY = (("1928-1952", "1927-12-30", "1952-12-31"),)
HARD = (("1929", "1932"), ("1973", "1974"), ("2000", "2002"), ("2007", "2009"), ("2022", "2022"))
SIGNALS = ("S1_rsi_div", "S2_higher_low_50d", "S3_follow_through", "S4_channel_break", "S5_risk_normal")
RSI_BARS = 14 + 60 + 5


def load_raw(path):
    j = json.load(open(path, encoding="utf-8"))["chart"]["result"][0]
    q = j["indicators"]["quote"][0]
    out = {}
    for t, c, v in zip(j["timestamp"], q["close"], q["volume"]):
        if c is None or c <= 0:
            continue
        d = (datetime.datetime(1970, 1, 1) + datetime.timedelta(seconds=t - 5 * 3600)).date().isoformat()
        out[d] = (float(c), float(v or 0))
    days = sorted(out)
    return days, [out[d][0] for d in days], [out[d][1] for d in days]


def stats(xs):
    n = len(xs)
    if n < 2:
        return {"n": n, "mean": xs[0] if xs else None, "t": None}
    m = sum(xs) / n
    sd = math.sqrt(sum((x - m) ** 2 for x in xs) / (n - 1))
    return {"n": n, "mean": m, "t": m / (sd / math.sqrt(n)) if sd > 0 else None,
            "median": statistics.median(xs), "share_pos": sum(x > 0 for x in xs) / n}


def quantile(xs, q):
    s = sorted(xs)
    return s[min(int(q * len(s)), len(s) - 1)] if s else None


def era_of(day, eras):
    for name, a, z in eras:
        if a <= day <= z:
            return name
    return None


def episodes(c, gap=GAP, drop=DROP, lookback=LOOKBACK, need=WAIT + H):
    """Dip days d (R&D #143's event) at least `gap` sessions apart, with room for the wait and the outcome."""
    out, nxt = [], 0
    for t in range(max(lookback, 80), len(c) - need):
        if t >= nxt and c[t - lookback] > 0 and c[t] / c[t - lookback] - 1 <= drop:
            out.append(t)
            nxt = t + gap
    return out


def _sd(r):
    return statistics.pstdev(r) if len(r) > 1 else 0.0


def s2(c, d, k):
    if k - 10 < d or k < 50:
        return False
    return c[k] > sum(c[k - 49:k + 1]) / 50 and min(c[k - 9:k + 1]) > min(c[d:k - 9])


def s3(c, v, d, k):
    low = min(range(d, k + 1), key=lambda i: (c[i], -i))      # the latest lowest close since d
    if k - low < 4 or c[k - 1] <= 0 or v[k] <= 0 or v[k - 1] <= 0:
        return False
    return c[k] / c[k - 1] - 1 >= 0.0125 and v[k] > v[k - 1]


def s4(c, k):
    return k >= 20 and c[k] > max(c[k - 20:k])


def s5(c, d, k):
    end = d - 10
    if end - 60 < 0:
        return False
    calm = _sd([c[i] / c[i - 1] - 1 for i in range(end - 59, end + 1)])
    now = _sd([c[i] / c[i - 1] - 1 for i in range(k - 9, k + 1)])
    return calm > 0 and now < calm


def s1(days, c, k):
    lo = max(0, k - RSI_BARS + 1)
    ts = {days[i]: {"4. close": c[i]} for i in range(lo, k + 1)}
    return scoring.rsi_divergence_score(ts, days[k]) > 0


def first_fire(days, c, v, d, sig):
    for k in range(d + 1, d + WAIT + 1):
        if (sig == "S1_rsi_div" and s1(days, c, k)) or (sig == "S2_higher_low_50d" and s2(c, d, k)) or \
           (sig == "S3_follow_through" and s3(c, v, d, k)) or (sig == "S4_channel_break" and s4(c, k)) or \
           (sig == "S5_risk_normal" and s5(c, d, k)):
            return k
    return None


def ret(c, a, h):
    return (c[a + h] / c[a] - 1) * 100


def era_base(days, c, eras, h):
    acc = {}
    for t in range(len(c) - h):
        e = era_of(days[t], eras)
        if e:
            acc.setdefault(e, []).append(ret(c, t, h))
    return {e: sum(x) / len(x) for e, x in acc.items()}


def evaluate(days, c, v, eps, sig, eras, h=H):
    base = era_base(days, c, eras, h)
    rows = []
    for d in eps:
        e = era_of(days[d], eras)
        if e is None:
            continue
        k = first_fire(days, c, v, d, sig)
        dip = ret(c, d, h)
        row = {"day": days[d], "era": e, "dip": dip, "fired": k is not None}
        if k is not None:
            w = ret(c, k, h)
            ep_low = min(c[d:k + 1])
            row.update({"entry": days[k], "wait_days": k - d, "paid_vs_dip": (c[k] / c[d] - 1) * 100, "wait": w,
                        "x": w - base[e], "false_start": min(c[k + 1:k + 21]) < ep_low,
                        "mae": (min(c[k + 1:k + h + 1]) / c[k] - 1) * 100})
        else:
            row["wait"] = 0.0
        row["D"] = row["wait"] - dip
        rows.append(row)
    return rows


def judge(rows, eras=ERAS):
    d = stats([r["D"] for r in rows])
    per_era = {n: stats([r["D"] for r in rows if r["era"] == n]) for n, _, _ in eras}
    x = stats([r["x"] for r in rows if r["fired"]])
    a = d["t"] is not None and d["mean"] > 0 and d["t"] >= T_PASS
    b = sum(1 for s in per_era.values() if s["mean"] is not None and s["mean"] > 0) >= 3
    cc = x["mean"] is not None and x["mean"] > 0
    verdict = "CONFIRMS" if a and b and cc else ("BEATS_DIP_ONLY" if a and b else "NO")
    return {"verdict": verdict, "a": a, "b": b, "c": cc, "D": d, "D_eras": per_era, "X": x}


def describe(rows):
    f = [r for r in rows if r["fired"]]
    nf = [r for r in rows if not r["fired"]]
    hard = [r for r in rows if any(a <= r["day"][:4] <= z for a, z in HARD)]
    return {"fire_share": len(f) / len(rows) if rows else None,
            "wait_days_median": statistics.median([r["wait_days"] for r in f]) if f else None,
            "paid_vs_dip": stats([r["paid_vs_dip"] for r in f]),
            "false_start_share": sum(r["false_start"] for r in f) / len(f) if f else None,
            "mae_median": quantile([r["mae"] for r in f], 0.5), "mae_p10": quantile([r["mae"] for r in f], 0.1),
            "dip_when_not_fired": stats([r["dip"] for r in nf]),
            "dip_when_fired": stats([r["dip"] for r in f]),
            "D_hard_years": stats([r["D"] for r in hard])}


def _round(x):
    if isinstance(x, float):
        return round(x, 3)
    if isinstance(x, dict):
        return {k: _round(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [_round(v) for v in x]
    return x


def main() -> int:
    days, c, v = load_raw(os.path.join(paths.data_dir(), RAW))
    eps = episodes(c)
    out = {"rnd": 148, "run_at": datetime.datetime.now().isoformat(timespec="seconds"),
           "data": {"first": days[0], "last": days[-1], "bars": len(c), "episodes_all": len(eps)},
           "dip_alone": {}, "signals": {}}
    for name, eras in (("judged", ERAS), ("early", EARLY)):
        dips = [ret(c, d, H) for d in eps if era_of(days[d], eras)]
        base = era_base(days, c, eras, H)
        out["dip_alone"][name] = {"dip": stats(dips),
                                  "dip_minus_base": stats([ret(c, d, H) - base[era_of(days[d], eras)]
                                                           for d in eps if era_of(days[d], eras)])}
    for sig in SIGNALS:
        rows = evaluate(days, c, v, eps, sig, ERAS)
        out["signals"][sig] = {**judge(rows), "described": describe(rows),
                               "h20": judge(evaluate(days, c, v, eps, sig, ERAS, h=20))["D"],
                               "h60": judge(evaluate(days, c, v, eps, sig, ERAS, h=60))["D"],
                               "early_1928_1952": stats([r["D"] for r in evaluate(days, c, v, eps, sig, EARLY)]),
                               "episodes": [{k: r.get(k) for k in ("day", "entry", "dip", "wait", "D")} for r in rows]}
    out = _round(out)
    show = {"data": out["data"], "dip_alone": out["dip_alone"],
            "signals": {s: {k: x for k, x in r.items() if k != "episodes"} for s, r in out["signals"].items()}}
    sys.stdout.write(json.dumps(show, indent=1) + "\n")
    path = os.path.join(paths.data_dir(), f"index_bottom_confirm_study_{datetime.date.today().isoformat()}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=1)
    sys.stdout.write(f"wrote {path}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
