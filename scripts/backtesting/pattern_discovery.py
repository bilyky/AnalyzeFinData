"""
AETHER Pattern Discovery — Historical Replay + Missed Winners Analysis.

Usage:
    python scripts/backtesting/pattern_discovery.py --date 2026-03-01
    python scripts/backtesting/pattern_discovery.py --date 2026-03-01 --top 15
    python scripts/backtesting/pattern_discovery.py --date 2026-03-01 --validate --date-range 2025-06-01:2026-02-28

What it does:
    1. Reconstructs every symbol's AETHER scores as they were on --date
       (reads from the Chaikin per-symbol cache — no live API needed)
    2. Computes actual 10-day AND 60-day forward returns from OHLCV
    3. Identifies the top N actual winners and classifies each as:
       "bought" (system would have selected it), "missed" (was in universe but
       score/filter rejected it), or "not_in_universe" (no Chaikin cache that day)
    4. For each missed winner: records which factor(s) caused the rejection
       and how anomalous those factors were vs the universe median
    5. Extracts candidate new patterns (factor combos that predicted wins
       but are currently absent or penalized in the scoring formula)
    6. Optionally validates candidate patterns across a date range
    7. Writes Data/pattern_discovery_{DATE}.json for the agent skill to reason over

Run weekly on Saturday. A date ~3-4 weeks back settles the 10-day window only; the 60-day window
needs a date ~13 weeks back (rd_pattern_discovery.py runs both: today - 25 and today - 95 days).
"""

import argparse
import datetime
import json
import math
import os
import subprocess
import sys
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import notify
from aether_logger import get_logger as _get_logger
import powergauge
import instruments
from aether import ledgers, risk_utils
import rule_walkforward as wf
from aether.scoring import short_score as _short_score, long_score as _long_score

_log = _get_logger("pattern_discovery")

BASE_DIR  = Path(__file__).resolve().parent.parent.parent
CACHE_DIR = BASE_DIR / "Data" / "Symbol"
OHLCV_DIR = BASE_DIR / "Data" / "Symbol_full"
OUT_DIR   = BASE_DIR / "Data"

# Screener thresholds mirroring ai_portfolio_game.py BALANCED profile
SCORE_THRESHOLD_S10 = 10.0   # min S10+L60 for a BUY in BALANCED
SCORE_THRESHOLD_DEF =  9.5   # min S10+L60 for DEFENSIVE
PGR_REQUIRED        = {4, 5}  # Bu / Bu+  (pgr_corrected_value)
# "Would the game have bought it" uses today's live entry gates, as modelled by rule_walkforward
# (the replay R&D #57/#75 use): S10 floor, combined minimum, Setup, R:R >= 2 and target gain >= 5%
# unless an elite breakout (R&D #32), and the live TOXIC_BEARISH_PGR rule, waived for an elite
# breakout (R&D #13). Until 2026-11-19 it was S10+L60 >= 9.5 (the DEFENSIVE profile) + PGR Bu/Bu+,
# so "missed" counted names the live game would have bought.
# This is a THIRD copy of the entry gates (with steps.screen_buys and rule_walkforward), and
# LIVE_MIN_GAIN repeats admit_mask's 5% literal. Planned exit: plan F11 (#303) folds it into the one
# buy-spec set (aether/buy_specs.py), so the "missed" verdict and the live gates cannot drift apart.
LIVE_S10_FLOOR, _LIVE_SETUP, LIVE_MIN_RR = wf.CURRENT[0], wf.CURRENT[1], wf.CURRENT[2]
LIVE_MIN_GAIN = 5.0
HORIZONS            = {"s10": 10, "l60": 60}


# ── helpers ──────────────────────────────────────────────────────────────────

def _load_ohlcv(sym: str) -> tuple[dict, list[str]]:
    path = OHLCV_DIR / f"{sym}_daily.json"
    if not path.exists():
        return {}, []
    with open(path) as f:
        ts = json.load(f).get("Time Series (Daily)", {})
    return ts, sorted(ts.keys())


def _fwd_return(ts: dict, dates: list[str], replay_date: str, horizon: int) -> float | None:
    try:
        idx = dates.index(replay_date)
    except ValueError:
        # replay_date not a trading day — find the next available
        candidates = [d for d in dates if d >= replay_date]
        if not candidates:
            return None
        idx = dates.index(candidates[0])
    future_idx = idx + horizon
    if future_idx >= len(dates):
        return None
    entry_close = float(ts[dates[idx]].get("4. close", 0))
    fwd_close   = float(ts[dates[future_idx]].get("4. close", 0))
    if entry_close <= 0 or fwd_close <= 0:
        return None
    return round((fwd_close - entry_close) / entry_close * 100, 3)


def _get_cached_dates(sym: str) -> list[str]:
    sym_dir = CACHE_DIR / sym
    if not sym_dir.exists():
        return []
    return sorted(
        f.stem.replace(f"{sym}_", "")
        for f in sym_dir.glob(f"{sym}_*.json")
    )


def _median(vals: list[float]) -> float:
    if not vals:
        return 0.0
    s = sorted(v for v in vals if v is not None)
    n = len(s)
    return s[n // 2] if n else 0.0


def _z(value: float, median: float, stdev: float) -> float:
    if stdev < 1e-9:
        return 0.0
    return (value - median) / stdev


def _stdev(vals: list[float]) -> float:
    if len(vals) < 2:
        return 0.0
    m = sum(vals) / len(vals)
    return math.sqrt(sum((v - m) ** 2 for v in vals) / len(vals))


# ── Phase 1: reconstruct scores ───────────────────────────────────────────────

PROGRESS_EVERY = 100   # symbols between Phase 1 progress lines
SLOW_SYMBOL_S = 10.0   # a symbol slower than this is named in the log

def reconstruct_scores(replay_date: str, symbols: list[str] | None = None) -> list[dict]:
    """Reconstruct every symbol's AETHER scores as of replay_date."""
    if symbols is None:
        symbols = [d.name for d in CACHE_DIR.iterdir() if d.is_dir()]

    powergauge._build_cache_index()

    def _process_one(sym: str) -> dict | None:
        if instruments.is_excluded(sym):
            return None
        cached = _get_cached_dates(sym)
        if not cached:
            return None
        available = [d for d in cached if d <= replay_date]
        if not available:
            return None
        use_date = available[-1]
        replay_dt = date.fromisoformat(replay_date)
        use_dt    = date.fromisoformat(use_date)
        if (replay_dt - use_dt).days > 7:
            return None
        try:
            # check_schema=False: these are old snapshots, checked when they were fetched. A replay
            # inside the 09-01..10-30 factor gap logged ~1,000 SCHEMA WARNING lines (PROD 11-17).
            pg = powergauge.get_symbol_data(sym, date.fromisoformat(use_date),
                                             prefer_cache=True, session_id={}, check_schema=False)
            if not pg or pg.price <= 0:
                return None
            ts, _ = _load_ohlcv(sym)
            f = powergauge._compute_pgr_fields(pg, ohlcv_ts=ts)
        except Exception:
            return None
        s10 = f.get("short_score", 0.0)
        l60 = f.get("long_score",  0.0)
        rr = gain = None
        try:
            dates = sorted(d for d in ts if d <= use_date)
            if dates:
                rr, gain = wf._risk(pg.price, len(dates) - 1, dates, ts)
        except Exception:
            pass
        return {
            "symbol":            sym,
            "cache_date":        use_date,
            "price":             pg.price,
            "pgr":               f.get("pgr", "N"),
            "pgr_val":           pg.pgr_corrected_value,
            "s10":               round(s10, 2),
            "l60":               round(l60, 2),
            "combined":          round(s10 + l60, 2),
            "buying_ratio":      round(f.get("buying_ratio", 0.0), 2),
            "money_flow":        pg.money_flow        or "Neutral",
            "ob_os":             pg.over_bt_sl        or "Neutral",
            "lt_trend":          pg.lt_trend          or "Neutral",
            "industry":          pg.industry_name     or "",
            "industry_strength": pg.industry_strength or "Neutral",
            "rel_vol":           f.get("rel_vol"),
            "fibonacci":         round(f.get("fibonacci", 0.0), 3),
            "rsi_divergence":    round(f.get("rsi_divergence", 0.0), 3),
            "candlestick":       round(f.get("candlestick_score", 0.0), 2),
            "chart_score":       round(f.get("chart_score", 0.0), 2),
            "momentum_score":    round(f.get("momentum_score", 0.0), 2),
            "pattern_text":      f.get("pattern_text", ""),
            "digit_sum":         round(f.get("digit_sum", 0.0), 2),
            "setup_ok":          f.get("setup_ok"),
            "rr":                None if rr is None else round(rr, 2),
            "gain":              None if gain is None else round(gain, 2),
        }

    def _timed(sym: str):
        t0 = time.perf_counter()
        row = _process_one(sym)
        return row, time.perf_counter() - t0

    # Progress and slow symbols are logged: PROD 2026-11-21 sat in this phase past the task's
    # 900 s limit with no line after "Cache index built", so the slow step was unknown.
    results = []
    start = time.perf_counter()
    with ThreadPoolExecutor(max_workers=10) as pool:
        futures = {pool.submit(_timed, sym): sym for sym in symbols}
        for done, fut in enumerate(as_completed(futures), 1):
            row, took = fut.result()
            if took >= SLOW_SYMBOL_S:
                _log.warning(f"Phase 1: {futures[fut]} took {took:.0f}s")
            if row:
                results.append(row)
            if done % PROGRESS_EVERY == 0 or done == len(futures):
                _log.info(f"Phase 1: {done}/{len(futures)} symbols, {len(results)} scored, "
                          f"{time.perf_counter() - start:.0f}s")

    _log.info(f"Reconstructed {len(results)} symbols with Chaikin cache on {replay_date}")
    return results


# ── Phase 2: forward returns ──────────────────────────────────────────────────

def compute_forward_returns(replay_date: str, symbols: list[str]) -> dict[str, dict]:
    """Compute 10d and 60d forward returns from OHLCV for each symbol."""
    returns = {}
    for sym in symbols:
        ts, dates = _load_ohlcv(sym)
        if not dates:
            continue
        r10 = _fwd_return(ts, dates, replay_date, HORIZONS["s10"])
        r60 = _fwd_return(ts, dates, replay_date, HORIZONS["l60"])
        if r10 is not None or r60 is not None:
            returns[sym] = {"r10": r10, "r60": r60}
    _log.info(f"Forward returns: {sum(1 for v in returns.values() if v['r10'] is not None)} symbols with 10d, "
          f"{sum(1 for v in returns.values() if v['r60'] is not None)} with 60d")
    return returns


# ── Phase 3: missed winners ───────────────────────────────────────────────────

def _gate_failures(row: dict) -> list[str]:
    """The live entry gates this row fails (empty: the game would have bought it)."""
    s10, comb = row["s10"], row["combined"]
    elite = risk_utils.is_elite_breakout_candidate(comb, s10)
    out = []
    if s10 < LIVE_S10_FLOOR:
        out.append(f"s10={s10:.1f} < {LIVE_S10_FLOOR}")
    if comb < wf.MIN_COMBINED:
        out.append(f"combined={comb:.1f} < {wf.MIN_COMBINED}")
    if row.get("setup_ok") is False:
        out.append("setup=False")
    rr, gain = row.get("rr"), row.get("gain")
    if not elite and not (rr is not None and gain is not None and rr >= LIVE_MIN_RR and gain >= LIVE_MIN_GAIN):
        out.append(f"R:R {'?' if rr is None else f'{rr:.2f}'} / gain {'?' if gain is None else f'{gain:.1f}'}% "
                   f"below {LIVE_MIN_RR} / {LIVE_MIN_GAIN}% (not elite)")
    if str(row.get("pgr") or "").startswith("Be") and not elite:
        out.append(f"pgr={row['pgr']} Bearish (not elite)")
    return out


def _would_have_bought(row: dict) -> bool:
    return not _gate_failures(row)


def _rejection_reasons(row: dict) -> list[str]:
    return _gate_failures(row) or ["passed_all_filters"]


def find_missed_winners(scores: list[dict], returns: dict[str, dict],
                        top_n: int = 10, horizon: str = "s10") -> dict:
    """Classify top-N actual winners as bought/missed/not_in_universe."""
    r_key = "r10" if horizon == "s10" else "r60"

    score_map = {r["symbol"]: r for r in scores}

    # Rank all symbols with return data
    ranked = sorted(
        [(sym, v[r_key]) for sym, v in returns.items() if v.get(r_key) is not None],
        key=lambda x: x[1], reverse=True
    )

    universe_returns = [v[r_key] for v in returns.values() if v.get(r_key) is not None]
    universe_avg = sum(universe_returns) / len(universe_returns) if universe_returns else 0.0

    winners = []
    for sym, ret in ranked[:top_n]:
        row = score_map.get(sym)
        if row is None:
            status = "not_in_universe"
            reasons = ["no_chaikin_cache"]
            entry = {}
        elif _would_have_bought(row):
            status = "bought"
            reasons = ["passed_all_filters"]
            entry = row
        else:
            status = "missed"
            reasons = _rejection_reasons(row)
            entry = row

        winners.append({
            "symbol":   sym,
            f"fwd_{r_key}": round(ret, 2),
            "lift_vs_universe": round(ret - universe_avg, 2),
            "status":   status,
            "reasons":  reasons,
            "score":    row.get("combined") if row else None,
            "pgr":      row.get("pgr")      if row else None,
            "factors":  entry,
        })

    missed = [w for w in winners if w["status"] == "missed"]
    bought = [w for w in winners if w["status"] == "bought"]

    _log.info(f"[{horizon.upper()}] top-{top_n} winners: {len(bought)} would-have-bought, "
          f"{len(missed)} missed, "
          f"{len(winners)-len(bought)-len(missed)} not in universe")
    _log.info(f"Universe avg {r_key}: {universe_avg:+.2f}%")

    # False positives: symbols the system would have bought that lost money
    false_positives = []
    for row in scores:
        sym = row["symbol"]
        ret = returns.get(sym, {}).get(r_key)
        if ret is None:
            continue
        if _would_have_bought(row) and ret < 0:
            false_positives.append({
                "symbol":  sym,
                f"fwd_{r_key}": round(ret, 2),
                "score":   row.get("combined"),
                "pgr":     row.get("pgr"),
                "factors": row,
            })
    false_positives.sort(key=lambda x: x.get(f"fwd_{r_key}", 0))

    if false_positives:
        _log.info(f"[{horizon.upper()}] false positives (bought but lost): {len(false_positives)} "
              f"(worst: {false_positives[0]['symbol']} {false_positives[0].get(f'fwd_{r_key}', 0):+.1f}%)")

    return {
        "horizon":         horizon,
        "r_key":           r_key,
        "universe_avg":    round(universe_avg, 3),
        "winners":         winners,
        "missed":          missed,
        "bought":          bought,
        "false_positives": false_positives[:10],
    }


def extract_false_positive_patterns(false_positives: list[dict], all_scores: list[dict],
                                    returns: dict[str, dict], r_key: str) -> list[dict]:
    """Find factor signatures common to false positives — candidate new guard signals."""
    if not false_positives:
        return []

    candidates = []
    # Common factor values across false positives
    factor_counts: dict[str, dict] = defaultdict(lambda: defaultdict(int))
    for fp in false_positives:
        f = fp.get("factors", {})
        for k in ["money_flow", "ob_os", "lt_trend", "industry_strength", "rel_vol"]:
            v = f.get(k)
            if v:
                factor_counts[k][v] += 1

    n_fp = len(false_positives)
    for factor, counts in factor_counts.items():
        for level, cnt in counts.items():
            if cnt / n_fp >= 0.4 and cnt >= 2:
                # This level appeared in >= 40% of false positives
                # Check if the same level in the broader universe has poor returns
                universe_with_level = [
                    returns.get(r["symbol"], {}).get(r_key)
                    for r in all_scores
                    if r.get(factor) == level and returns.get(r["symbol"], {}).get(r_key) is not None
                ]
                if len(universe_with_level) >= 5:
                    avg_ret = sum(universe_with_level) / len(universe_with_level)
                    candidates.append({
                        "type":       "false_positive_guard",
                        "factor":     factor,
                        "value":      level,
                        "fp_count":   cnt,
                        "fp_rate":    round(cnt / n_fp, 2),
                        "universe_avg_with_signal": round(avg_ret, 2),
                        "hypothesis": (
                            f"{factor}={level} appeared in {cnt}/{n_fp} false positives "
                            f"and universe avg return with this signal is {avg_ret:+.1f}% — "
                            f"consider adding as a soft rejection filter"
                        ),
                    })

    return sorted(candidates, key=lambda x: -x["fp_rate"])


# ── Phase 4: candidate patterns ───────────────────────────────────────────────

# Factors currently penalized as contrarian (value=high -> system scores it lower)
CONTRARIAN_FACTORS = {
    "lt_trend":        {"Strong": -1.5, "Weak": +1.5},
    "industry_strength": {"Strong": -2.0, "Weak": +2.0},
    "candlestick":     "negative_weight",
    "chart_score":     "negative_weight",
    "momentum_score":  "negative_weight",
}

# Factors with known directional signal
DIRECTIONAL_FACTORS = {
    "money_flow":      {"Strong": +3.0},
    "ob_os":           {"Optimal": +3.0, "Wait": -2.0},
    "rel_vol":         {"High": +2.5, "Very High": +0.5, "Low": -2.0},
    "fibonacci":       "positive",
    "rsi_divergence":  "positive",
    "digit_sum":       "positive",
}


def extract_candidate_patterns(missed: list[dict], all_scores: list[dict],
                                returns: dict[str, dict], r_key: str) -> list[dict]:
    """Find factor combinations that predicted wins but are absent/penalized."""
    if not missed:
        return []

    # Universe medians for anomaly detection
    factor_vals: dict[str, list] = defaultdict(list)
    for row in all_scores:
        for k in ["s10", "l60", "combined", "buying_ratio", "fibonacci",
                  "rsi_divergence", "candlestick", "chart_score", "momentum_score", "digit_sum"]:
            v = row.get(k)
            if v is not None:
                factor_vals[k].append(v)

    medians = {k: _median(v) for k, v in factor_vals.items()}
    stdevs  = {k: _stdev(v)  for k, v in factor_vals.items()}

    candidates = []

    # — Pattern 1: contrarian factor was actually bullish ———————————————————
    for w in missed:
        f = w.get("factors", {})
        if not f:
            continue
        ret = w.get(f"fwd_{r_key}", 0.0)
        for factor, cfg in CONTRARIAN_FACTORS.items():
            val = f.get(factor)
            if val is None:
                continue
            if isinstance(cfg, dict):
                # categorical: check if the winner had the "penalized" value
                for level, weight in cfg.items():
                    if val == level and weight < 0:
                        candidates.append({
                            "type":         "contrarian_reversal",
                            "factor":       factor,
                            "value":        level,
                            "current_weight": weight,
                            "winner":       w["symbol"],
                            "return":       ret,
                            "hypothesis":   f"{factor}={level} is penalized ({weight:+.1f}) but this winner had it — may be sector/regime conditional",
                        })
            elif cfg == "negative_weight":
                z = _z(float(val), medians.get(factor, 0), stdevs.get(factor, 1))
                if z > 1.0 and ret > 5.0:
                    candidates.append({
                        "type":       "high_contrarian_factor",
                        "factor":     factor,
                        "value":      round(float(val), 2),
                        "z_vs_universe": round(z, 2),
                        "winner":     w["symbol"],
                        "return":     ret,
                        "hypothesis": f"High {factor} (z={z:.1f}) currently penalized but winner had strong return — may need sector-conditional weighting",
                    })

    # — Pattern 2: combination of moderate signals that together predict ——————
    # Test: money_flow=Strong + chart_score>0 (currently both penalized indirectly)
    combo_hits = []
    for row in all_scores:
        sym = row["symbol"]
        if row.get("money_flow") == "Strong" and row.get("chart_score", 0) > 0:
            ret = returns.get(sym, {}).get(r_key)
            if ret is not None:
                combo_hits.append((sym, ret, row.get("combined", 0)))
    universe = [v.get(r_key) for v in returns.values() if v.get(r_key) is not None]
    universe_avg = sum(universe) / len(universe) if universe else 0.0
    avg_ret = sum(r for _, r, _ in combo_hits) / len(combo_hits) if combo_hits else 0.0
    # A candidate is a pattern that did BETTER than the universe. 10-22: n=19, -5.27% vs -3.48%
    # universe, and it was still listed as a missed-winner pattern.
    if len(combo_hits) >= 5 and avg_ret > universe_avg:
        candidates.append({
            "type":           "combo_signal",
            "name":           "StrongMF+PositiveChart",
            "condition":      {"money_flow": "Strong", "chart_score": ">0"},
            "n":              len(combo_hits),
            "avg_return":     round(avg_ret, 2),
            "universe_avg":   round(universe_avg, 2),
            "hypothesis":     "Strong money flow combined with positive chart pattern score — the contrarian chart weight may be too aggressive when MF confirms",
        })

    # — Pattern 3: high buying_ratio but low combined score (momentum override) —
    br_hits = []
    for row in all_scores:
        sym = row["symbol"]
        if row.get("buying_ratio", 0) >= 6.0 and row.get("combined", 0) < SCORE_THRESHOLD_DEF:
            ret = returns.get(sym, {}).get(r_key)
            if ret is not None:
                br_hits.append((sym, ret, row.get("combined", 0), row.get("buying_ratio", 0)))
    if len(br_hits) >= 5:
        avg_ret = sum(r for _, r, _, _ in br_hits) / len(br_hits)
        candidates.append({
            "type":       "br_override",
            "name":       "HighBR_LowScore",
            "condition":  {"buying_ratio": ">=6.0", "combined": f"<{SCORE_THRESHOLD_DEF}"},
            "n":          len(br_hits),
            "avg_return": round(avg_ret, 2),
            "hypothesis": "High buying ratio but composite score below threshold — BR alone may have predictive power; consider a BR-override gate",
        })

    # — Pattern 4: digit_sum signal firing for missed winners ——————————————
    ds_hits = []
    for w in missed:
        f = w.get("factors", {})
        ds = f.get("digit_sum", 0.0)
        if abs(ds) >= 0.3:
            ds_hits.append((w["symbol"], w.get(f"fwd_{r_key}", 0.0), ds))
    if ds_hits:
        avg_ret = sum(r for _, r, _ in ds_hits) / len(ds_hits)
        candidates.append({
            "type":       "digit_sum_miss",
            "name":       "DigitSumSignalOnMissedWinner",
            "n":          len(ds_hits),
            "avg_return": round(avg_ret, 2),
            "symbols":    [s for s, _, _ in ds_hits[:5]],
            "hypothesis": "Digit-sum signal was firing on missed winners — may be underweighted at ±1.0 in S10",
        })

    return candidates


# ── Phase 5: validate patterns across date range ──────────────────────────────

def validate_patterns(candidates: list[dict], date_range: tuple[str, str],
                      all_symbols: list[str], horizon: str = "s10") -> list[dict]:
    """Roll candidate patterns across multiple historical dates."""
    r_key = "r10" if horizon == "s10" else "r60"
    start, end = date_range
    # Sample ~15 dates evenly across range
    start_d = date.fromisoformat(start)
    end_d   = date.fromisoformat(end)
    total_days = (end_d - start_d).days
    step = max(total_days // 15, 7)
    sample_dates = []
    cur = start_d
    while cur <= end_d:
        sample_dates.append(cur.isoformat())
        cur += timedelta(days=step)

    # Deduplicate candidates by (type, factor/name, value) before expensive validation
    seen_keys: set = set()
    unique_candidates = []
    for cand in candidates:
        key = (cand.get("type"), cand.get("name") or cand.get("factor"), cand.get("value"))
        if key not in seen_keys:
            seen_keys.add(key)
            unique_candidates.append(cand)
    _log.info(f"Deduped {len(candidates)} candidates to {len(unique_candidates)} unique patterns")
    candidates = unique_candidates

    validated = []
    for cand in candidates:
        name = cand.get("name", cand.get("factor", "unknown"))
        _log.info(f"Validating '{name}' across {len(sample_dates)} dates...")
        hits_ret = []
        baseline_ret = []

        for d_str in sample_dates:
            # Use only OHLCV-covered dates
            horizon_days = HORIZONS[horizon]
            replay_dt = date.fromisoformat(d_str)
            if (date(2026, 4, 24) - replay_dt).days < horizon_days:
                continue
            scores = reconstruct_scores(d_str, all_symbols)
            fwd    = compute_forward_returns(d_str, [r["symbol"] for r in scores])

            for row in scores:
                sym = row["symbol"]
                ret = fwd.get(sym, {}).get(r_key)
                if ret is None:
                    continue
                baseline_ret.append(ret)
                triggered = False
                t = cand.get("type", "")
                if t == "contrarian_reversal":
                    triggered = row.get(cand["factor"]) == cand["value"]
                elif t == "high_contrarian_factor":
                    v = row.get(cand["factor"], 0.0)
                    try:
                        triggered = float(v) > medians_global.get(cand["factor"], 0)
                    except (TypeError, ValueError):
                        pass
                elif t == "combo_signal" and cand.get("name") == "StrongMF+PositiveChart":
                    triggered = row.get("money_flow") == "Strong" and row.get("chart_score", 0) > 0
                elif t == "br_override":
                    triggered = row.get("buying_ratio", 0) >= 6.0 and row.get("combined", 0) < SCORE_THRESHOLD_DEF
                elif t == "digit_sum_miss":
                    triggered = abs(row.get("digit_sum", 0.0)) >= 0.3
                if triggered:
                    hits_ret.append(ret)

        if not hits_ret or not baseline_ret:
            continue

        n          = len(hits_ret)
        avg_hit    = sum(hits_ret) / n
        avg_base   = sum(baseline_ret) / len(baseline_ret)
        lift       = avg_hit - avg_base
        stdev_base = _stdev(baseline_ret) or 1.0
        z          = lift / (stdev_base / math.sqrt(n)) if n > 0 else 0.0

        validated.append({
            **cand,
            "validation": {
                "n":          n,
                "avg_return": round(avg_hit, 2),
                "baseline":   round(avg_base, 2),
                "lift":       round(lift, 2),
                "z":          round(z, 2),
                "confident":  abs(z) >= 1.96 and n >= 20,
            }
        })
        _log.info(f"  -> n={n}, avg={avg_hit:+.2f}%, lift={lift:+.2f}%, z={z:+.2f}")

    return sorted(validated, key=lambda x: abs(x.get("validation", {}).get("z", 0)), reverse=True)

medians_global: dict = {}


def validation_row(v: dict) -> dict:
    """One row of the email's Statistical Validation table.

    The name falls back like validate_patterns does (name, then factor): combo patterns
    (StrongMF+PositiveChart, HighBR_LowScore, ...) have a name and no factor, so the table
    printed them as None. The average is ``validation["avg_return"]``; the table read a key
    that is never written (``avg_fwd``), so every row showed +0.00%.
    """
    val = v.get("validation", {}) or {}
    name = v.get("name") or v.get("factor") or "unknown"
    if v.get("value") is not None and not v.get("name"):
        name = f"{name}={v['value']}"
    return {"name": name, "n": val.get("n", 0), "avg_return": val.get("avg_return", 0.0),
            "lift": val.get("lift", 0.0), "z": val.get("z", 0.0), "confident": bool(val.get("confident"))}


# ── Phase 6: report ───────────────────────────────────────────────────────────

def generate_report(replay_date: str, s10_result: dict, l60_result: dict,
                    candidates_s10: list, candidates_l60: list,
                    fp_guards_s10: list, fp_guards_l60: list,
                    validated: list, universe_size: int, run_retro: bool = True) -> dict:
    report = {
        "replay_date":        replay_date,
        "universe_size":      universe_size,
        "s10_analysis":       s10_result,
        "l60_analysis":       l60_result,
        "candidates_s10":     candidates_s10,
        "candidates_l60":     candidates_l60,
        "fp_guards_s10":      fp_guards_s10,
        "fp_guards_l60":      fp_guards_l60,
        "validated_patterns": validated,
    }
    out_path = OUT_DIR / f"pattern_discovery_{replay_date}.json"
    with open(out_path, "w") as f:
        json.dump(report, f, indent=2)
    _log.info(f"\nReport saved to {out_path}")

    # Human summary
    _log.info("\n" + "="*60)
    _log.info(f"PATTERN DISCOVERY REPORT — {replay_date}")
    _log.info("="*60)
    for horizon, result in [("S10 (10-day)", s10_result), ("L60 (60-day)", l60_result)]:
        winners = result.get("winners", [])
        missed  = result.get("missed", [])
        bought  = result.get("bought", [])
        u_avg   = result.get("universe_avg", 0)
        _log.info(f"\n{horizon} — universe avg: {u_avg:+.2f}%")
        _log.info(f"Top-{len(winners)} winners: {len(bought)} bought, {len(missed)} missed")
        for w in winners[:5]:
            r_key = result.get("r_key", "r10")
            _log.info(f"{w['symbol']:8s} {w.get(f'fwd_{r_key}', 0):+6.1f}%  [{w['status']:20s}]  {', '.join(w['reasons'][:2])}")

    all_candidates = candidates_s10 + candidates_l60
    if all_candidates:
        _log.info(f"\nMissed winner patterns: {len(all_candidates)}")
        for c in all_candidates[:5]:
            name = c.get("name", c.get("factor", "?"))
            _log.info(f"+ {name}: {c.get('hypothesis','')[:80]}")

    all_guards = fp_guards_s10 + fp_guards_l60
    if all_guards:
        _log.info(f"\nFalse positive guard signals: {len(all_guards)}")
        for g in all_guards[:5]:
            _log.info(f"- {g['factor']}={g['value']} (fp_rate={g['fp_rate']:.0%}): {g['hypothesis'][:70]}")

    if validated:
        _log.info(f"\nValidated patterns (|z|>=1.96): {sum(1 for v in validated if v.get('validation',{}).get('confident'))}")

    # 1. Auto-save newly discovered candidates to a structured R&D backlog JSON
    try:
        backlog_path = OUT_DIR / "rd_backlog_patterns.json"
        backlog = []
        if backlog_path.exists():
            try:
                with open(backlog_path, "r", encoding="utf-8") as f:
                    backlog = json.load(f)
            except Exception:
                pass
        
        new_items = []
        for c in (candidates_s10 + candidates_l60):
            new_items.append({
                "date_added": str(datetime.date.today()),
                "replay_date": replay_date,
                "type": "pattern",
                "name": c.get("name", c.get("factor")),
                "description": c.get("hypothesis", ""),
                "factor": c.get("factor"),
                "value": c.get("value"),
                "status": "pending_validation"
            })
        for g in (fp_guards_s10 + fp_guards_l60):
            new_items.append({
                "date_added": str(datetime.date.today()),
                "replay_date": replay_date,
                "type": "guard",
                "name": f"Guard_{g.get('factor')}",
                "description": g.get("hypothesis", ""),
                "factor": g.get("factor"),
                "value": g.get("value"),
                "status": "pending_validation"
            })
            
        # Append non-duplicates by name
        existing_names = {x.get("name") for x in backlog}
        added_count = 0
        for item in new_items:
            if item["name"] not in existing_names:
                backlog.append(item)
                added_count += 1
        
        with open(backlog_path, "w", encoding="utf-8") as f:
            json.dump(backlog, f, indent=2)
        _log.info(f"Auto-logged {added_count} new candidate patterns/guards to R&D Backlog JSON -> {backlog_path}")
    except Exception as e:
        _log.warning(f"Failed to auto-log to R&D Backlog JSON: {e}")

    # 2. Auto-execute Failure DNA Retrospective Analyzer (Failure DNA Integration)
    # Run this BEFORE compiling the email so we can read its output on disk!
    retro_report_text = ""
    try:
        retro_path = os.path.join(BASE_DIR, "retrospective_analyzer.py")
        if not run_retro:
            _log.info("Phase 7 skipped (--no-retro: the caller already ran the analyzer).")
        elif os.path.exists(retro_path):
            _log.info("\nPhase 7: Running Failure DNA Retrospective Analyzer (report only)...")
            # Report only: the live rules change which buys the game rejects, so a scheduled run
            # proposes them (Data/failure_dna_rules_proposed.json) and a person sets them.
            subprocess.run([sys.executable, retro_path, "--report-only"], check=True, capture_output=True,
                           encoding="utf-8", errors="replace")
            _log.info("Failure DNA rules proposed -> Data/failure_dna_rules_proposed.json (live rules unchanged).")
            
            # Read the newly generated report
            report_path = ledgers.RETRO_REPORT_FILE
            if os.path.exists(report_path):
                with open(report_path, "r", encoding="utf-8") as rf:
                    retro_report_text = rf.read()
        else:
            _log.warning(f"retrospective_analyzer.py not found at {retro_path}")
    except Exception as e:
        _log.warning(f"Failed to execute Failure DNA Retrospective Analyzer: {e}")

    # 3. Auto-send R&D summary HTML email (Including Validation and Failure DNA!)
    try:
        no_email = "--no-email" in sys.argv[1:]
        if not no_email:
            # Build gorgeous structured HTML R&D statement
            html = f"""
            <html>
            <body style="font-family: 'Segoe UI', Tahoma, sans-serif; color: #333; line-height: 1.6; max-width: 800px; margin: auto;">
                <div style="background: #8e44ad; color: white; padding: 20px; border-radius: 8px 8px 0 0;">
                    <h1 style="margin: 0; font-size: 24px;">AETHER R&D Scientist Retrospective</h1>
                    <p style="margin: 5px 0 0 0; opacity: 0.9;">Weekly Pattern Discovery Loop | Replay Date: {replay_date}</p>
                </div>
                <div style="padding: 20px; border: 1px solid #eee; border-top: none;">
                    <h3>S10 Missed Winners (10-day horizon)</h3>
                    <ul style="padding-left: 20px; font-size: 13px;">
            """
            for w in s10_result.get("winners", [])[:5]:
                html += f"<li style='margin-bottom:8px;'><b>{w['symbol']}</b>: {w.get('fwd_r10', 0):+.2f}% change [{w['status']}] - {', '.join(w['reasons'][:2])}</li>"
            html += """
                    </ul>
                    <h3>Discovered Setup Patterns</h3>
                    <ul style="padding-left: 20px; font-size: 13px;">
            """
            for c in (candidates_s10 + candidates_l60)[:5]:
                html += f"<li style='margin-bottom:8px;'><b>{c.get('name', c.get('factor'))}</b>: {c.get('hypothesis')}</li>"
            html += """
                    </ul>
                    <h3>Discovered Guard Signals</h3>
                    <ul style="padding-left: 20px; font-size: 13px;">
            """
            for g in (fp_guards_s10 + fp_guards_l60)[:5]:
                html += f"<li style='margin-bottom:8px;'><b>{g.get('factor')}={g.get('value')}</b>: {g.get('hypothesis')}</li>"
            html += """
                    </ul>
            """

            # Append Statistical Validation Results if populated
            if validated:
                html += """
                    <h3 style="margin-top:25px; border-top:1px solid #eee; pt-15px;">Statistical Validation Results (9-Month Backtests)</h3>
                    <table style="width:100%; font-size:12px; border-collapse:collapse; margin-top:10px;">
                        <tr style="background:#f4f6f7;">
                            <th style="padding:8px; border:1px solid #ddd; text-align:left;">Pattern / Factor</th>
                            <th style="padding:8px; border:1px solid #ddd; text-align:left;">Samples (N)</th>
                            <th style="padding:8px; border:1px solid #ddd; text-align:left;">Avg Return</th>
                            <th style="padding:8px; border:1px solid #ddd; text-align:left;">Lift</th>
                            <th style="padding:8px; border:1px solid #ddd; text-align:left;">Z-Score</th>
                            <th style="padding:8px; border:1px solid #ddd; text-align:left;">Status</th>
                        </tr>
                """
                for v in validated:
                    row = validation_row(v)
                    status = "<span style='color:green; font-weight:bold;'>VALIDATED</span>" if row["confident"] else "<span style='color:#7f8c8d;'>Pending</span>"
                    html += f"""
                        <tr>
                            <td style="padding:8px; border:1px solid #ddd;"><b>{row['name']}</b></td>
                            <td style="padding:8px; border:1px solid #ddd;">{row['n']}</td>
                            <td style="padding:8px; border:1px solid #ddd;">{row['avg_return']:+.2f}%</td>
                            <td style="padding:8px; border:1px solid #ddd;">{row['lift']:+.2f}%</td>
                            <td style="padding:8px; border:1px solid #ddd;">{row['z']:+.2f}</td>
                            <td style="padding:8px; border:1px solid #ddd;">{status}</td>
                        </tr>
                    """
                html += "</table>"

            # Append Failure DNA Retrospective Report if loaded
            if retro_report_text:
                html += f"""
                    <h3 style="margin-top:25px; border-top:1px solid #eee; pt-15px;">Failure DNA Retrospective Report (Realized Losses)</h3>
                    <pre style="background:#f9f9f9; padding:15px; border:1px solid #ddd; font-family:monospace; font-size:11px; white-space:pre-wrap; line-height:1.4;">{retro_report_text}</pre>
                """

            html += f"""
                    <p style="font-size:11px; color:#95a5a6; border-top:1px solid #eee; pt-10px; margin-top:20px;">
                        Report saved to Data/pattern_discovery_{replay_date}.json and logged to R&D backlog.
                    </p>
                </div>
            </body>
            </html>
            """
            notify.send_email(f"AETHER R&D Scientist Report: Replay {replay_date}", html, is_html=True)
            _log.info("Sent R&D summary email.")
        else:
            _log.info("R&D email dispatch disabled via --no-email.")
    except Exception as e:
        _log.warning(f"Failed to send R&D summary email: {e}")

    return report


# ── main ──────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="AETHER Pattern Discovery — Historical Replay")
    parser.add_argument("--date",       required=True, help="Replay date YYYY-MM-DD")
    parser.add_argument("--top",        type=int, default=10, help="Top-N winners to analyze")
    parser.add_argument("--no-email",   action="store_true", help="don't send the R&D email (the caller reports)")
    parser.add_argument("--no-retro",   action="store_true", help="skip Phase 7, the failure-DNA analyzer (the caller ran it)")
    parser.add_argument("--symbols",    help="Comma-separated symbol list (default: all cached)")
    parser.add_argument("--validate",   action="store_true", help="Validate candidates across date range")
    parser.add_argument("--date-range", default="2025-06-01:2026-02-28",
                        help="Validation range YYYY-MM-DD:YYYY-MM-DD")
    args = parser.parse_args()

    replay_date = args.date
    symbols = args.symbols.split(",") if args.symbols else None
    dr = tuple(args.date_range.split(":"))

    _log.info(f"\n{'='*60}")
    _log.info(f"AETHER Pattern Discovery — Replay Date: {replay_date}")
    _log.info(f"{'='*60}\n")

    _log.info("Phase 1: Reconstructing scores...")
    scores = reconstruct_scores(replay_date, symbols)
    if not scores:
        _log.error("ERROR: No scores reconstructed. Check Chaikin cache for this date.")
        sys.exit(1)

    # Build global medians for validation
    global medians_global
    fv = defaultdict(list)
    for row in scores:
        for k in ["buying_ratio", "fibonacci", "rsi_divergence",
                  "candlestick", "chart_score", "momentum_score", "digit_sum"]:
            v = row.get(k)
            if v is not None:
                fv[k].append(float(v))
    medians_global = {k: _median(v) for k, v in fv.items()}

    _log.info("\nPhase 2: Computing forward returns...")
    all_syms = [r["symbol"] for r in scores]
    returns  = compute_forward_returns(replay_date, all_syms)

    _log.info("\nPhase 3a: Missed winners (S10 / 10-day)...")
    s10_result = find_missed_winners(scores, returns, top_n=args.top, horizon="s10")

    _log.info("\nPhase 3b: Missed winners (L60 / 60-day)...")
    l60_result = find_missed_winners(scores, returns, top_n=args.top, horizon="l60")

    _log.info("\nPhase 4a: Extracting missed-winner patterns...")
    cands_s10 = extract_candidate_patterns(s10_result["missed"], scores, returns, "r10")
    cands_l60 = extract_candidate_patterns(l60_result["missed"], scores, returns, "r60")
    _log.info(f"Found {len(cands_s10)} S10 missed-winner patterns, {len(cands_l60)} L60")

    _log.info("\nPhase 4b: Extracting false-positive guard signals...")
    fp_guards_s10 = extract_false_positive_patterns(s10_result["false_positives"], scores, returns, "r10")
    fp_guards_l60 = extract_false_positive_patterns(l60_result["false_positives"], scores, returns, "r60")
    _log.info(f"Found {len(fp_guards_s10)} S10 guard signals, {len(fp_guards_l60)} L60")

    validated = []
    if args.validate and (cands_s10 or cands_l60):
        _log.info(f"\nPhase 5: Validating patterns across {dr[0]} -> {dr[1]}...")
        validated = validate_patterns(cands_s10 + cands_l60, dr, all_syms, horizon="s10")

    _log.info("\nPhase 6: Generating report...")
    generate_report(replay_date, s10_result, l60_result, cands_s10, cands_l60,
                    fp_guards_s10, fp_guards_l60, validated, len(scores), run_retro=not args.no_retro)


if __name__ == "__main__":
    main()
