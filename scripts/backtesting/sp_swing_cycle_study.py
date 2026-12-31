"""
R&D #149 - Swing cycles on the S&P 500: is there a rhythm, and does it time the end of a dip?
Pre-registered 2026-12-21, before the first run.

Why: owner 2026-12-21: "find swing pattern to detect dip ... some wave pattern detection that works, everything has
cycle in this world". #143 (no reliable bounce after a dip, S&P 1953-2026) and #148 (no confirmation signal beats
buying the dip) closed the price-level routes. Earlier cycle work: #87 Gann time cycles NOT_SUPPORTED (only the year
cycle was testable), #54b Hurst exponent filter FAIL, #119 Elliott counts S2 NO_SIGNAL (PR #365). None looked at the
index's own swing rhythm over 100 years; that data arrived for #143 Part 3.

DATA: Data/external/spx_20261221/gspc_daily.json (^GSPC daily closes 1927-12-30 .. 2026-12-21, Yahoo, fetched and
checked for #143 Part 3). Closes only.

SPLIT (fixed): TRAIN 1928-01-01 .. 1979-12-31, TEST 1980-01-01 .. end. Everything chosen (the period, the swing
length) is chosen on TRAIN only.

T1 - RHYTHM (is there a repeating period?)
  * Series: daily log returns, each divided by the standard deviation of the previous 20 returns (past data only),
    so calm and wild years weigh alike and volatility clustering cannot fake a peak.
  * Periodogram (FFT of the demeaned series). For each candidate period P on a log grid of 60 points from 10 to 260
    trading days: PEAK(P) = mean power at periods in [P/1.1, P*1.1] divided by mean power at periods in
    [P/1.5, P/1.1) and (P*1.1, P*1.5]. A peak is power above its own neighbours, so a smooth slope (momentum,
    mean reversion, stale early prints) does not count as a cycle.
  * TRAIN statistic = max PEAK over the grid, P* = its period. Null: 2,000 shuffles of the TRAIN series (seed 149),
    same max-over-grid statistic. p_train = share of shuffles >= observed.
  * TEST check: PEAK(P*) on the TEST series vs 2,000 shuffles of the TEST series at P* only. p_test likewise.
  * T1 PASS: p_train <= 0.05 and p_test <= 0.05.

T2 - SWING AGE (does a down-swing that has lasted "the usual time" end?)
  * Zigzag on closes, 5% reversal, run in real time: in an up-swing, a swing HIGH is confirmed on the first close
    5% below the running high (the high is the running-high day); in a down-swing, a swing LOW is confirmed on the
    first close 5% above the running low. A swing is known only from its confirmation day.
  * D* = median length in trading days (high day -> low day) of completed down-swings whose high is in TRAIN.
  * Signal (TEST down-swings, high day in TEST): the first day t on or after the high's confirmation day with
    t - high day >= D*, while the down-swing is still running (its low not yet confirmed by day t). A down-swing
    whose low is confirmed before that fires nothing.
  * Outcome: 20-session log return from the signal-day close, in percent. Excess = that minus the mean 20-session
    return over all TEST days (unconditional, the "buy on any day" control).
  * T2 PASS: n >= 30 signals, plain t of the excess >= 2.0 (one signal per swing; overlaps reported), mean excess > 0
    in both TEST halves (1980-2002, 2003-end), and the signal beats buying the same swings on their confirmation
    day (mean paired difference > 0).

VERDICT
  * T1 and T2 pass -> CYCLE_TIMES_DIP: propose a shadow marker ("down-swing at cycle age"), own PR, risk rules apply.
  * T2 only        -> SWING_AGE_ONLY: same proposal; no stable period exists, the swing age alone carries it.
  * T1 only        -> RHYTHM_ONLY: a period exists but does not time dips; report it, no marker.
  * neither        -> NO_CYCLE: close; do not re-open on the same zigzag / band design.
  * fewer than 30 TEST signals -> T2 counts as not passed and is reported INCONCLUSIVE.

REPORTED, NOT JUDGED: top 5 TRAIN periods and their PEAK; the same peaks on TEST; down- and up-swing length
quartiles in TRAIN and TEST; D* at the TRAIN 25th / 75th percentiles; 10- and 40-session horizons; 3% and 8%
zigzags; worst 10% and worst single excess; signals that overlap within 20 sessions.

NOT MEASURED: costs, stops, single stocks, any cycle longer than about one year (260 sessions), calendar cycles
(#87 covered the year cycle). Bias: one index, survivorship of the S&P itself; early prints (1928-1950s) are less
clean (stale closes), which is why the series is a peak-vs-neighbours test and why TEST starts in 1980.
"""
from __future__ import annotations

import datetime
import json
import math
import os
import sys

import numpy as np

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))
from aether import paths  # noqa: E402

DATA_FILE = os.path.join("external", "spx_20261221", "gspc_daily.json")
TRAIN = ("1928-01-01", "1979-12-31")
TEST = ("1980-01-01", "9999-12-31")
HALVES = (("1980-2002", "1980-01-01", "2002-12-31"), ("2003-on", "2003-01-01", "9999-12-31"))
SEED = 149
N_SHUFFLE = 2000
VOL_WIN = 20
P_MIN, P_MAX, N_GRID = 10.0, 260.0, 60
INNER, OUTER = 1.1, 1.5
P_CUT = 0.05
ZZ = 0.05
H = 20
T_BAR = 2.0
MIN_N = 30


def say(msg: str = "") -> None:
    sys.stdout.write(msg + "\n")


# ── T1: spectrum ──────────────────────────────────────────────────────────────

def scaled_returns(c: list) -> np.ndarray:
    """Log returns divided by the sd of the previous VOL_WIN returns (past only). First VOL_WIN+1 days dropped."""
    r = np.diff(np.log(np.asarray(c, dtype=float)))
    out = []
    for t in range(VOL_WIN, len(r)):
        sd = r[t - VOL_WIN:t].std()
        out.append(r[t] / sd if sd > 0 else 0.0)
    return np.asarray(out)


def grid() -> np.ndarray:
    return np.exp(np.linspace(math.log(P_MIN), math.log(P_MAX), N_GRID))


def periodogram(x: np.ndarray):
    x = x - x.mean()
    p = np.abs(np.fft.rfft(x)) ** 2
    f = np.fft.rfftfreq(len(x))
    per = np.full(len(f), np.inf)
    per[1:] = 1.0 / f[1:]
    return per[1:], p[1:]


def peak(per: np.ndarray, pw: np.ndarray, period: float):
    """Mean power within [P/INNER, P*INNER] over mean power in the OUTER ring around it."""
    core = (per >= period / INNER) & (per <= period * INNER)
    ring = ((per >= period / OUTER) & (per < period / INNER)) | ((per > period * INNER) & (per <= period * OUTER))
    if core.sum() == 0 or ring.sum() == 0:
        return None
    return float(pw[core].mean() / pw[ring].mean())


def max_peak(x: np.ndarray, g: np.ndarray):
    per, pw = periodogram(x)
    best = (-1.0, None)
    for p in g:
        v = peak(per, pw, p)
        if v is not None and v > best[0]:
            best = (v, float(p))
    return best


def all_peaks(x: np.ndarray, g: np.ndarray) -> list:
    per, pw = periodogram(x)
    return [(float(p), peak(per, pw, p)) for p in g]


def shuffle_p(x: np.ndarray, observed: float, stat, n=N_SHUFFLE, seed=SEED) -> float:
    rng = np.random.default_rng(seed)
    y = x.copy()
    hits = 0
    for _ in range(n):
        rng.shuffle(y)
        if stat(y) >= observed:
            hits += 1
    return hits / n


# ── T2: zigzag and swing age ──────────────────────────────────────────────────

def zigzag(c: list, pct: float = ZZ) -> list:
    """Real-time zigzag. Returns pivots as dicts {kind: 'H'|'L', idx, confirm}, in order.
    Starts in up mode from bar 0."""
    piv = []
    mode = "up"
    ext_i = 0
    for t in range(1, len(c)):
        if mode == "up":
            if c[t] > c[ext_i]:
                ext_i = t
            elif c[t] <= c[ext_i] * (1 - pct):
                piv.append({"kind": "H", "idx": ext_i, "confirm": t})
                mode, ext_i = "down", t
        else:
            if c[t] < c[ext_i]:
                ext_i = t
            elif c[t] >= c[ext_i] * (1 + pct):
                piv.append({"kind": "L", "idx": ext_i, "confirm": t})
                mode, ext_i = "up", t
    return piv


def down_swings(piv: list) -> list:
    """Each swing high with its following low (or None if still running): {hi, hi_conf, lo, lo_conf}."""
    out = []
    for k, p in enumerate(piv):
        if p["kind"] != "H":
            continue
        nxt = piv[k + 1] if k + 1 < len(piv) else None
        out.append({"hi": p["idx"], "hi_conf": p["confirm"],
                    "lo": nxt["idx"] if nxt else None, "lo_conf": nxt["confirm"] if nxt else None})
    return out


def swing_lengths(piv: list, kind_from: str) -> list:
    """Lengths (trading days) from each pivot of kind_from to the next pivot."""
    return [piv[k + 1]["idx"] - p["idx"] for k, p in enumerate(piv[:-1]) if p["kind"] == kind_from]


def signal_day(sw: dict, d_star: int, n_bars: int):
    """First day t >= hi_conf with t - hi >= d_star while the low is not yet confirmed (t < lo_conf)."""
    t = max(sw["hi_conf"], sw["hi"] + d_star)
    end = sw["lo_conf"] if sw["lo_conf"] is not None else n_bars
    return t if t < end and t < n_bars else None


def fwd(c: list, t: int, h: int):
    return math.log(c[t + h] / c[t]) * 100 if t + h < len(c) else None


def tstat(xs: list):
    n = len(xs)
    if n < 3:
        return None
    m = sum(xs) / n
    sd = math.sqrt(sum((x - m) ** 2 for x in xs) / (n - 1))
    return m / (sd / math.sqrt(n)) if sd > 0 else None


def in_win(day: str, a: str, b: str) -> bool:
    return a <= day <= b


def t2_run(days: list, c: list, piv: list, d_star: int, h: int = H) -> dict:
    """Signals on TEST down-swings; excess vs the unconditional TEST mean of h-day returns."""
    test_idx = [i for i, d in enumerate(days) if in_win(d, *TEST) and i + h < len(c)]
    base = sum(fwd(c, i, h) for i in test_idx) / len(test_idx)
    rows = []
    for sw in down_swings(piv):
        if not in_win(days[sw["hi"]], *TEST):
            continue
        t = signal_day(sw, d_star, len(c))
        if t is None or fwd(c, t, h) is None or fwd(c, sw["hi_conf"], h) is None:
            continue
        r = fwd(c, t, h)
        rows.append({"day": days[t], "high": days[sw["hi"]], "age": t - sw["hi"], "ret": r, "ex": r - base,
                     "vs_confirm": r - fwd(c, sw["hi_conf"], h)})
    ex = [r["ex"] for r in rows]
    halves = {}
    for name, a, b in HALVES:
        hx = [r["ex"] for r in rows if in_win(r["day"], a, b)]
        halves[name] = {"n": len(hx), "mean": sum(hx) / len(hx) if hx else None}
    vc = [r["vs_confirm"] for r in rows]
    srt = sorted(ex)
    overlaps = sum(1 for a, b in zip(rows, rows[1:])
                   if days.index(b["day"]) - days.index(a["day"]) < h) if rows else 0
    return {"n": len(rows), "base": base, "mean_ex": sum(ex) / len(ex) if ex else None, "t": tstat(ex),
            "halves": halves, "vs_confirm": sum(vc) / len(vc) if vc else None,
            "worst10": srt[len(srt) // 10] if srt else None, "worst": srt[0] if srt else None,
            "overlaps": overlaps, "rows": rows}


def t2_pass(res: dict) -> bool:
    return (res["n"] >= MIN_N and res["t"] is not None and res["t"] >= T_BAR
            and all(v["mean"] is not None and v["mean"] > 0 for v in res["halves"].values())
            and res["vs_confirm"] is not None and res["vs_confirm"] > 0)


def t1_pass(p_train: float, p_test: float) -> bool:
    """T1 needs BOTH the TRAIN max-peak and the TEST re-check at p <= P_CUT."""
    return p_train <= P_CUT and p_test <= P_CUT


def train_down_lengths(days: list, piv: list) -> list:
    """Lengths of completed down-swings whose HIGH is in TRAIN (the only data D* may see)."""
    return [sw["lo"] - sw["hi"] for sw in down_swings(piv)
            if sw["lo"] is not None and in_win(days[sw["hi"]], *TRAIN)]


def decide(t1: bool, t2: bool) -> str:
    if t1 and t2:
        return "CYCLE_TIMES_DIP"
    if t2:
        return "SWING_AGE_ONLY"
    if t1:
        return "RHYTHM_ONLY"
    return "NO_CYCLE"


def quartiles(xs: list) -> list:
    if not xs:
        return []
    s = sorted(xs)
    return [s[len(s) // 4], s[len(s) // 2], s[(3 * len(s)) // 4]]


# ── main ──────────────────────────────────────────────────────────────────────

def main() -> int:
    with open(os.path.join(paths.data_dir(), DATA_FILE), encoding="utf-8") as f:
        rows = json.load(f)["rows"]
    days = [r[0] for r in rows]
    c = [float(r[1]) for r in rows]
    say(f"S&P 500 closes {days[0]} .. {days[-1]} ({len(c)} days)")

    # T1
    z = scaled_returns(c)
    zdays = days[VOL_WIN + 1:]
    tr = np.asarray([v for v, d in zip(z, zdays) if in_win(d, *TRAIN)])
    te = np.asarray([v for v, d in zip(z, zdays) if in_win(d, *TEST)])
    g = grid()
    obs, p_star = max_peak(tr, g)
    p_train = shuffle_p(tr, obs, lambda y: max_peak(y, g)[0])
    te_per, te_pw = periodogram(te)
    obs_te = peak(te_per, te_pw, p_star)
    p_test = shuffle_p(te, obs_te, lambda y: peak(*periodogram(y), p_star))
    t1 = t1_pass(p_train, p_test)
    top_tr = sorted(all_peaks(tr, g), key=lambda x: -(x[1] or 0))[:5]
    te_at = {round(p, 1): v for p, v in all_peaks(te, g)}
    say(f"T1 TRAIN max peak {obs:.3f} at P*={p_star:.1f} days, p={p_train:.3f}; TEST peak at P* {obs_te:.3f}, "
        f"p={p_test:.3f} -> {'PASS' if t1 else 'fail'}")
    say("   top TRAIN periods: " + ", ".join(f"{p:.0f}d {v:.2f} (test {te_at[round(p, 1)]:.2f})" for p, v in top_tr))

    # T2
    piv = zigzag(c, ZZ)
    train_dn = train_down_lengths(days, piv)
    d_star = int(sorted(train_dn)[len(train_dn) // 2])
    res = t2_run(days, c, piv, d_star)
    t2 = t2_pass(res)
    say(f"T2 D*={d_star} sessions (median of {len(train_dn)} TRAIN down-swings); TEST signals n={res['n']}, "
        f"mean excess {res['mean_ex']:+.2f} pts (t {res['t']:.2f}), halves "
        + ", ".join(f"{k} {v['mean']:+.2f} (n {v['n']})" for k, v in res["halves"].items() if v["mean"] is not None)
        + f", vs confirm-day {res['vs_confirm']:+.2f}, worst10 {res['worst10']:+.2f}, worst {res['worst']:+.2f}, "
        f"overlaps {res['overlaps']} -> {'PASS' if t2 else ('INCONCLUSIVE' if res['n'] < MIN_N else 'fail')}")

    verdict = decide(t1, t2)
    say(f"VERDICT: {verdict}")

    # reported, not judged
    rep = {}
    q = quartiles(train_dn)
    for name, d in (("D_q25", q[0]), ("D_q75", q[2])):
        r = t2_run(days, c, piv, int(d))
        rep[name] = {"d": int(d), **{k: r[k] for k in ("n", "mean_ex", "t", "vs_confirm")}}
    for h in (10, 40):
        r = t2_run(days, c, piv, d_star, h)
        rep[f"H{h}"] = {k: r[k] for k in ("n", "mean_ex", "t", "vs_confirm")}
    for pct in (0.03, 0.08):
        pv = zigzag(c, pct)
        dn = [sw["lo"] - sw["hi"] for sw in down_swings(pv) if sw["lo"] is not None and in_win(days[sw["hi"]], *TRAIN)]
        ds = int(sorted(dn)[len(dn) // 2])
        r = t2_run(days, c, pv, ds)
        rep[f"zz{int(pct * 100)}"] = {"d": ds, **{k: r[k] for k in ("n", "mean_ex", "t", "vs_confirm")}}
    lens = {}
    for name, a, b in (("TRAIN", *TRAIN), ("TEST", *TEST)):
        sel = [p for p in piv if in_win(days[p["idx"]], a, b)]
        lens[name] = {"down_q": quartiles(swing_lengths(sel, "H")), "up_q": quartiles(swing_lengths(sel, "L"))}
    for k, v in rep.items():
        say(f"   reported {k}: " + json.dumps({kk: (round(vv, 2) if isinstance(vv, float) else vv)
                                               for kk, vv in v.items()}))
    say(f"   swing length quartiles (sessions): {json.dumps(lens)}")

    out = {"rnd": 149, "run_at": datetime.datetime.now().isoformat(timespec="seconds"),
           "data": {"first": days[0], "last": days[-1], "n": len(c)},
           "t1": {"p_star": p_star, "train_peak": obs, "p_train": p_train, "test_peak": obs_te, "p_test": p_test,
                  "pass": t1, "top_train": top_tr},
           "t2": {"d_star": d_star, "n_train_swings": len(train_dn), "pass": t2,
                  **{k: v for k, v in res.items()}},
           "verdict": verdict, "reported": rep, "swing_lengths": lens}
    path = os.path.join(paths.data_dir(), f"sp_swing_cycle_study_{datetime.date.today().isoformat()}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=1)
    say(f"wrote {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
