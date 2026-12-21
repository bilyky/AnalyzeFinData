"""R&D #142 - Dip Beta: after SPY falls 3% in 10 sessions, do high-beta stocks lead the next 10?

Lead (exploratory, 2026-12-15, not a test): on 13 weekly dates in 2023-26 where SPY was down >= 3% over
10 sessions, the top third of stocks by 60-day beta beat the universe by +2.0 points over the next 10
sessions (positive on 11 of 13 dates); AETHER's score has no beta or volatility input. One market cycle,
every dip recovered, so this study re-tests it on 2000-2026 bars, including dips that kept falling.

RULES (fixed before the first run; any later edit is disclosed with the result)

Data: split-adjusted daily bars (position_watch.bars_from_series, paths.ohlcv_dir), all symbols with a
<SYM>_daily.json, minus instruments.is_excluded (leveraged / inverse / crypto only: ordinary ETFs stay in;
[corrected 2026-12-21 after the run: this line first said ETFs were excluded; without the 55 funds E1 is +0.52, t 2.48]). SPY is the market and calendar.
Event: a SPY session t with close(t) / close(t-10) - 1 <= -3%. After an event, the next one may start
only 10 sessions later (events do not overlap, so they are counted as independent).
Eligible stock on t: >= 252 bars up to t, close(t) >= $5, bars on every SPY session t+1..t+10,
and >= 50 of the 60 daily returns ending at t paired with SPY's.
Beta: OLS slope of the stock's daily returns on SPY's over the 60 sessions ending at t.
Groups per event: HB = top third by beta, LB = bottom third, U = all eligible (>= 30 stocks needed).
Trade: buy at the open of t+1, sell at the close of t+10. Returns beyond +/-100% are dropped as data errors
(count reported).

Per event:  E1 = mean(HB) - mean(U)            (the beta tilt, within the date)
            E2 = mean(HB) - SPY(same window) - 0.20 points   (vs just buying SPY; 20 bps costs)
Control:    the same E1 on non-event dates (a 10-session grid of SPY sessions that are not within 10
            sessions after an event's t). The dip effect = mean E1(events) - mean E1(control); its p-value
            is the share of 2,000 random sets of control dates (same size as the event set, fixed seed)
            whose mean E1 is >= the events' mean E1.
Eras: 2000-2007, 2008-2012, 2013-2019, 2020-2026.

Verdict:
  EDGE        all of: (a) E1 pooled mean > 0 with t >= 2.0 (HAC, lag 1);
                      (b) E1 mean > 0 in >= 3 of 4 eras and no era below -1.0 point;
                      (c) E2 pooled mean > 0;
                      (d) dip effect > 0 with permutation p <= 0.05.
  BETA_ONLY   (a) and (b) pass but (d) fails: high beta leads in any window, not specially after dips.
  NO_EDGE     E1 pooled mean <= 0, or t <= -2.0.
  INCONCLUSIVE otherwise.
Each verdict carries a risk flag: RISKY when the HB trade sequence (one trade per event, compounded) has a
maximum drawdown worse than 1.5x the SPY sequence on the same events.
Action: EDGE -> propose a recommend-only shadow alert (its own PR, risk rules first); never wired from this
study. BETA_ONLY / NO_EDGE / INCONCLUSIVE -> nothing changes.

Reported, not judged: thresholds -2% / -5%; horizons 5 and 20 sessions; the top beta fifth; 20-day
volatility in place of beta; events where SPY kept falling (SPY's own window return < 0) vs recovered;
the 2023-2026 slice (the window the lead came from: in-sample); E1 without the 5 symbols that add the most
to the HB mean (single-name dependence); median as well as mean.

Biases: today's universe (stocks that went bankrupt or were delisted are missing; this flatters high beta
most in 2000-2002 and 2008); adjusted closes for the $5 floor; no intraday stops, no sizing.

    AETHER_CACHE_DIR=<main>/Data python scripts/backtesting/dip_beta_study.py [--smoke]
"""
import argparse
import datetime
import glob
import json
import math
import os
import random
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "monitoring"))

import position_watch as pw  # noqa: E402
import setup_s10_gate_study as sg  # noqa: E402
from aether import instruments, paths  # noqa: E402

DROP = -0.03
LOOKBACK = 10
HORIZON = 10
BETA_WIN = 60
BETA_MIN_PAIRS = 50
MIN_HISTORY = 252
MIN_PRICE = 5.0
MIN_STOCKS = 30
MAX_ABS_RET = 100.0
COST_PTS = 0.20
N_PERM = 2000
SEED = 142
ERAS = [("2000", "2007"), ("2008", "2012"), ("2013", "2019"), ("2020", "2026")]
T_PASS = 2.0
ERA_FLOOR = -1.0
PERM_P = 0.05
RISK_DD_MULT = 1.5


def mean(xs):
    return sum(xs) / len(xs) if xs else None


def median(xs):
    s = sorted(xs)
    n = len(s)
    return None if not n else (s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2)


def find_events(spy_c: list, drop: float = DROP, lookback: int = LOOKBACK, spacing: int = HORIZON) -> list:
    """Indices t where SPY's lookback-session return <= drop; the next event only `spacing` sessions later."""
    out, nxt = [], 0
    for t in range(lookback, len(spy_c)):
        if t >= nxt and spy_c[t - lookback] > 0 and spy_c[t] / spy_c[t - lookback] - 1 <= drop:
            out.append(t)
            nxt = t + spacing
    return out


def control_dates(n_spy: int, events: list, start: int, horizon: int = HORIZON) -> list:
    """A horizon-spaced grid of SPY indices that are not in [t, t+horizon] of any event."""
    blocked = set()
    for t in events:
        blocked.update(range(t, t + horizon + 1))
    return [i for i in range(start, n_spy - horizon, horizon) if i not in blocked]


def beta(stock_r: list, mkt_r: list):
    """OLS slope of stock on market returns; None when the market has no variance."""
    n = len(stock_r)
    if n < 2:
        return None
    ms, mm = sum(stock_r) / n, sum(mkt_r) / n
    var = sum((m - mm) ** 2 for m in mkt_r)
    if var <= 0:
        return None
    return sum((s - ms) * (m - mm) for s, m in zip(stock_r, mkt_r, strict=True)) / var


def stock_row(b: dict, spy_days: list, spy_c: list, t: int, horizon: int = HORIZON):
    """(beta, vol20, trade return %) for one stock on SPY index t, or None if not eligible."""
    d = spy_days[t]
    i = b["idx"].get(d)
    if i is None or i < MIN_HISTORY or b["c"][i] < MIN_PRICE:
        return None
    if t + horizon >= len(spy_days):
        return None
    j1, jh = b["idx"].get(spy_days[t + 1]), b["idx"].get(spy_days[t + horizon])
    if j1 is None or jh is None or any(spy_days[t + k] not in b["idx"] for k in range(1, horizon + 1)):
        return None
    sr, mr = [], []
    for k in range(t - BETA_WIN + 1, t + 1):
        if k < 1:
            continue
        a, z = b["idx"].get(spy_days[k - 1]), b["idx"].get(spy_days[k])
        if a is None or z is None or b["c"][a] <= 0 or spy_c[k - 1] <= 0:
            continue
        sr.append(b["c"][z] / b["c"][a] - 1)
        mr.append(spy_c[k] / spy_c[k - 1] - 1)
    if len(sr) < BETA_MIN_PAIRS:
        return None
    bt = beta(sr, mr)
    if bt is None or b["o"][j1] <= 0:
        return None
    ret = (b["c"][jh] / b["o"][j1] - 1) * 100
    if abs(ret) > MAX_ABS_RET:
        return ("bad",)
    v20 = sr[-20:]
    m20 = sum(v20) / len(v20)
    vol = math.sqrt(sum((x - m20) ** 2 for x in v20) / len(v20)) * 100
    return bt, vol, ret


def date_stats(rows: list, key: int = 0, frac: float = 1 / 3, drop_syms=()):
    """E1 pieces for one date: (mean top group, mean all, mean bottom group, top symbols) on rows
    [(sym, beta, vol, ret)], ranked by column `key` (0 = beta, 1 = vol)."""
    rows = [r for r in rows if r[0] not in drop_syms]
    if len(rows) < MIN_STOCKS:
        return None
    s = sorted(rows, key=lambda r: r[1 + key])
    k = max(int(len(s) * frac), 1)
    top, bot = s[-k:], s[:k]
    return (mean([r[3] for r in top]), mean([r[3] for r in rows]), mean([r[3] for r in bot]),
            [(r[0], r[3]) for r in top])


def max_drawdown(rets_pct: list) -> float:
    eq, peak, dd = 1.0, 1.0, 0.0
    for r in rets_pct:
        eq *= 1 + r / 100
        peak = max(peak, eq)
        dd = min(dd, eq / peak - 1)
    return dd * 100


def summarize(xs: list) -> dict:
    t = sg._t_hac(xs, 1) if len(xs) >= 4 else None
    return {"n": len(xs), "mean": None if not xs else round(mean(xs), 3),
            "median": None if not xs else round(median(xs), 3),
            "t_hac1": None if t is None else round(t, 2),
            "share_pos": None if not xs else round(sum(x > 0 for x in xs) / len(xs), 3)}


def permutation_p(event_mean: float, control: list, n_events: int, n_perm: int = N_PERM, seed: int = SEED):
    if not control or n_events == 0 or n_events > len(control):
        return None
    rng = random.Random(seed)
    hits = sum(mean(rng.sample(control, n_events)) >= event_mean for _ in range(n_perm))
    return hits / n_perm


def verdict(e1: dict, eras: dict, e2_mean, dip_effect, perm_p) -> str:
    m, t = e1.get("mean"), e1.get("t_hac1")
    if m is None:
        return "INCONCLUSIVE"
    if m <= 0 or (t is not None and t <= -T_PASS):
        return "NO_EDGE"
    era_means = [v.get("mean") for v in eras.values() if v.get("mean") is not None]
    a = t is not None and t >= T_PASS
    b = (len(era_means) == len(ERAS) and sum(x > 0 for x in era_means) >= 3
         and min(era_means) >= ERA_FLOOR)
    c = e2_mean is not None and e2_mean > 0
    d = dip_effect is not None and dip_effect > 0 and perm_p is not None and perm_p <= PERM_P
    if a and b and c and d:
        return "EDGE"
    if a and b and not d:
        return "BETA_ONLY"
    return "INCONCLUSIVE"


def risk_flag(hb_dd: float, spy_dd: float) -> str:
    return "RISKY" if hb_dd < RISK_DD_MULT * spy_dd else "OK"


def era_of(day: str):
    for a, z in ERAS:
        if a <= day[:4] <= z:
            return f"{a}-{z}"
    return None


class Universe:
    def __init__(self, bars: dict, spy: dict):
        self.bars, self.spy = bars, spy
        self.days, self.c = spy["days"], spy["c"]
        self._cache = {}

    def rows(self, t: int, horizon: int = HORIZON):
        key = (t, horizon)
        if key not in self._cache:
            out, bad = [], 0
            for s, b in self.bars.items():
                r = stock_row(b, self.days, self.c, t, horizon)
                if r is None:
                    continue
                if r == ("bad",):
                    bad += 1
                    continue
                out.append((s, *r))
            self._cache[key] = (out, bad)
        return self._cache[key]

    def spy_ret(self, t: int, horizon: int = HORIZON):
        o = self.spy["o"][t + 1]
        return (self.c[t + horizon] / o - 1) * 100 if o > 0 else None


def analyse(u: Universe, drop=DROP, horizon=HORIZON, key=0, frac=1 / 3, with_control=True, drop_syms=()):
    start = MIN_HISTORY + 1
    ev = [t for t in find_events(u.c, drop, LOOKBACK, horizon) if start <= t < len(u.days) - horizon]
    per, bad = [], 0
    for t in ev:
        rows, nb = u.rows(t, horizon)
        bad += nb
        ds = date_stats(rows, key, frac, drop_syms)
        sp = u.spy_ret(t, horizon)
        if ds is None or sp is None:
            continue
        hb, al, lb, top = ds
        per.append({"day": u.days[t], "n": len(rows), "hb": hb, "u": al, "lb": lb, "spy": sp,
                    "e1": hb - al, "e2": hb - sp - COST_PTS, "top": top})
    e1 = [p["e1"] for p in per]
    res = {"events": len(per), "dropped_returns": bad, "E1": summarize(e1),
           "E2": summarize([p["e2"] for p in per]),
           "LB_minus_U": summarize([p["lb"] - p["u"] for p in per]),
           "eras": {f"{a}-{z}": summarize([p["e1"] for p in per if era_of(p["day"]) == f"{a}-{z}"])
                    for a, z in ERAS},
           "eras_E2": {f"{a}-{z}": summarize([p["e2"] for p in per if era_of(p["day"]) == f"{a}-{z}"])
                       for a, z in ERAS},
           "spy_kept_falling": summarize([p["e2"] for p in per if p["spy"] < 0]),
           "spy_recovered": summarize([p["e2"] for p in per if p["spy"] >= 0]),
           "hb_maxdd": round(max_drawdown([p["hb"] - COST_PTS for p in per]), 1),
           "spy_maxdd": round(max_drawdown([p["spy"] for p in per]), 1),
           "per_event": per}
    if with_control:
        ctrl = []
        for t in control_dates(len(u.days), ev, start, horizon):
            ds = date_stats(u.rows(t, horizon)[0], key, frac, drop_syms)
            if ds is not None:
                ctrl.append(ds[0] - ds[1])
        res["control_E1"] = summarize(ctrl)
        em = mean(e1)
        res["dip_effect"] = None if em is None or not ctrl else round(em - mean(ctrl), 3)
        res["perm_p"] = None if em is None else permutation_p(em, ctrl, len(e1))
    return res


def top_contributors(per: list, k: int = 5) -> list:
    tot = {}
    for p in per:
        n = len(p["top"])
        for s, r in p["top"]:
            tot[s] = tot.get(s, 0.0) + r / n
    return [s for s, _ in sorted(tot.items(), key=lambda x: -x[1])[:k]]


def load_universe(limit=None):
    with open(os.path.join(paths.ohlcv_dir(), "SPY_daily.json"), encoding="utf-8") as f:
        spy = pw.bars_from_series(json.load(f)["Time Series (Daily)"])
    bars = {}
    files = sorted(glob.glob(os.path.join(paths.ohlcv_dir(), "*_daily.json")))
    for p in files[:limit] if limit else files:
        s = os.path.basename(p)[:-len("_daily.json")]
        if s == "SPY" or instruments.is_excluded(s):
            continue
        try:
            with open(p, encoding="utf-8") as f:
                b = pw.bars_from_series(json.load(f).get("Time Series (Daily)", {}))
        except (OSError, ValueError, KeyError):
            continue
        if b and len(b["days"]) > MIN_HISTORY:
            bars[s] = b
    return Universe(bars, spy)


def strip(res: dict) -> dict:
    return {k: v for k, v in res.items() if k != "per_event"}


def say(msg: str) -> None:
    sys.stdout.write(msg + "\n")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--smoke", action="store_true", help="40 symbols, no result file (pipeline check only)")
    args = ap.parse_args(argv)
    u = load_universe(40 if args.smoke else None)
    say(f"symbols {len(u.bars)}, SPY {u.days[0]}..{u.days[-1]}")
    main_res = analyse(u)
    if args.smoke:
        say(f"smoke OK: events {main_res['events']}, control n {main_res['control_E1']['n']}")
        return 0
    e1, eras = main_res["E1"], main_res["eras"]
    v = verdict(e1, eras, main_res["E2"]["mean"], main_res["dip_effect"], main_res["perm_p"])
    rf = risk_flag(main_res["hb_maxdd"], main_res["spy_maxdd"])
    top5 = top_contributors(main_res["per_event"])
    report = {
        "rnd": 142, "run": datetime.datetime.now().isoformat(timespec="seconds"),
        "symbols": len(u.bars), "spy_range": [u.days[0], u.days[-1]],
        "verdict": v, "risk": rf, "primary": strip(main_res),
        "per_event": [{k: (round(x, 3) if isinstance(x, float) else x) for k, x in p.items() if k != "top"}
                      for p in main_res["per_event"]],
        "secondary": {
            "drop_-2%": strip(analyse(u, drop=-0.02, with_control=False)),
            "drop_-5%": strip(analyse(u, drop=-0.05, with_control=False)),
            "horizon_5": strip(analyse(u, horizon=5, with_control=False)),
            "horizon_20": strip(analyse(u, horizon=20, with_control=False)),
            "top_fifth": strip(analyse(u, frac=0.2, with_control=False)),
            "vol20_instead_of_beta": strip(analyse(u, key=1, with_control=False)),
            "without_top5_symbols": {"symbols": top5, **strip(analyse(u, drop_syms=set(top5), with_control=False))},
            "slice_2023_2026_in_sample": summarize([p["e1"] for p in main_res["per_event"] if p["day"] >= "2023"]),
        },
    }
    out = os.path.join(paths.data_dir(), f"dip_beta_study_{datetime.date.today():%Y-%m-%d}.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=1)
    say(json.dumps({k: report[k] for k in ("verdict", "risk", "symbols", "spy_range")}))
    say(json.dumps(report["primary"], indent=1))
    say(json.dumps(report["secondary"], indent=1))
    say(f"-> {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
