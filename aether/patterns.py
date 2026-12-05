"""
Pattern recognition: candlestick, chart, and momentum patterns.
Returns float scores in [-2, +2] for integration into scoring pipeline.

Candlestick per-pattern weights are backtest-calibrated and loaded from
Data/candlestick_pattern_study.json (see CANDLESTICK_WEIGHTS below); chart/momentum
weights remain hand-set pending their own per-pattern studies.
"""

import json
import os

import numpy as np

from aether import signals as sig
from bar_provenance import real_dates


# ── OHLCV adapter ────────────────────────────────────────────────────────────

def ohlcv_to_array(ohlcv_ts: dict, date_str: str, lookback: int = 250):
    """Convert OHLCV dict to numpy array shape (N, 5): [open, high, low, close, volume].

    Returns None if fewer than 10 bars are available up to date_str.
    """
    if not ohlcv_ts:
        return None
    # Drop every provisional bar (Chaikin close-only placeholder), not only trailing ones:
    # a stranded interior placeholder is a flat zero-volume bar whose fake open/high/low
    # would shrink ATR and mis-fire volume (MFI) and candlestick logic.
    past = [d for d in real_dates(ohlcv_ts) if d <= date_str]
    if len(past) < 10:
        return None
    window = past[-lookback:]
    arr = np.zeros((len(window), 5), dtype=float)
    for i, d in enumerate(window):
        row = ohlcv_ts[d]
        arr[i, 0] = float(row.get('1. open',  0) or 0)
        arr[i, 1] = float(row.get('2. high',  0) or 0)
        arr[i, 2] = float(row.get('3. low',   0) or 0)
        arr[i, 3] = float(row.get('4. close', 0) or 0)
        arr[i, 4] = float(row.get('5. volume', 0) or 0)
    return arr


# ── Private helpers ──────────────────────────────────────────────────────────

def _wilder_atr(arr: np.ndarray, period: int = 14) -> np.ndarray:
    """Wilder ATR aligned to arr rows (no row deletion). Returns 1D array."""
    n = len(arr)
    tr = np.zeros(n)
    for i in range(1, n):
        hl = arr[i, 1] - arr[i, 2]
        hc = abs(arr[i, 1] - arr[i - 1, 3])
        lc = abs(arr[i, 2] - arr[i - 1, 3])
        tr[i] = max(hl, hc, lc)
    atr = np.zeros(n)
    if n > period:
        atr[period] = float(np.mean(tr[1:period + 1]))
        for i in range(period + 1, n):
            atr[i] = (atr[i - 1] * (period - 1) + tr[i]) / period
    return atr


def _ema(values: list, period: int) -> list:
    """Simple EMA. Returns list same length as values, 0.0 before warm-up."""
    result = [0.0] * len(values)
    if len(values) < period:
        return result
    seed = sum(values[:period]) / period
    result[period - 1] = seed
    k = 2.0 / (period + 1)
    for i in range(period, len(values)):
        result[i] = values[i] * k + result[i - 1] * (1.0 - k)
    return result


def _find_peaks_troughs(closes: np.ndarray, n: int = 3):
    """Local maxima/minima requiring n neighbors on each side.

    Returns (peaks, troughs) as lists of (index, price) tuples.
    """
    peaks, troughs = [], []
    for k in range(n, len(closes) - n):
        c = closes[k]
        if all(c >= closes[k - j] and c >= closes[k + j] for j in range(1, n + 1)):
            peaks.append((k, float(c)))
        if all(c <= closes[k - j] and c <= closes[k + j] for j in range(1, n + 1)):
            troughs.append((k, float(c)))
    return peaks, troughs


# ── Candlestick score ─────────────────────────────────────────────────────────

# Per-pattern *magnitude* weights — how strongly each pattern's fire moves the raw
# bull/bear tally — are BACKTEST-CALIBRATED, loaded at import from
# Data/candlestick_pattern_study.json (produced by
# scripts/backtesting/candlestick_pattern_study.py over ~2M symbol-days).
#
# Derivation (see that script): a pattern significant at |t|>=1.96 with N>=100 in the
# aggregate-aligned direction is weighted by its forward-return effect size, clamped to
# [0.5, 2.0]; a significant-but-wrong-direction pattern is demoted to 0.5; everything
# else defaults to UNIT weight 1.0 (R&D #25). REVALIDATE MONTHLY by re-running the
# study — the JSON is the single source of truth; do NOT hand-edit weights here.
#
# The saturation divisor (raw tally that maps to full [-2,+2] scale) is calibrated the
# same way (95th percentile of |raw|) and loaded alongside the weights.
#
# NOTE: these magnitudes are direction-AGNOSTIC — a pattern's bull and bear fire share
# the same weight, and candlestick_score() returns the RAW tally (positive = bullish),
# the same convention as chart_score / momentum_score. The factor's directional sign
# lives ONLY in scoring.short_score/long_score (candlestick_score * -0.30 / -0.15,
# contrarian). The study's aggregate_sign is loaded as CANDLESTICK_STUDY_SIGN purely so
# tests can assert the hard-coded coefficient still agrees with the latest study — it is
# NOT applied here (applying it here AND negating in scoring would double-negate).
_PATTERN_NAMES = (
    "engulfing", "harami", "harami_strict", "doji", "piercing", "star", "tasuki",
    "bottle", "neck", "h", "slingshot", "hikkake", "three_methods", "stick_sandwich",
    "tweezers", "quintuplets", "double_trouble",
)
_STUDY_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "Data", "candlestick_pattern_study.json")
_DEFAULT_SATURATION_DIVISOR = 5.0  # hand-set fallback when the study JSON is absent


def _load_candlestick_calibration(path: str = _STUDY_PATH) -> tuple[dict, float, int]:
    """Load per-pattern weights, saturation divisor, and aggregate_sign from the study JSON.

    Returns (weights, divisor, sign). `weights` always carries all 17 pattern keys; any
    pattern missing from the JSON — or the whole file missing/malformed — falls back to
    unit weight 1.0, and the divisor falls back to _DEFAULT_SATURATION_DIVISOR. So an
    unsynced Data/ degrades gracefully to the pre-calibration unweighted behavior rather
    than raising at import. `sign` is the study's aggregate_sign verdict (+1/-1), or None
    when there is no study verdict; it is reported, never applied to the score.
    """
    weights = {name: 1.0 for name in _PATTERN_NAMES}
    divisor = _DEFAULT_SATURATION_DIVISOR
    sign = None
    try:
        with open(path, "r", encoding="utf-8") as f:
            study = json.load(f)
        jw = study.get("weights", {})
        for name in _PATTERN_NAMES:
            weights[name] = float(jw.get(name, 1.0))
        d = study.get("saturation_divisor")
        if d is not None and float(d) > 0:
            divisor = float(d)
        s = study.get("aggregate_sign")
        if s is not None:
            sign = int(s)
    except Exception:
        pass  # missing/malformed study -> unit weights + hand-set divisor
    return weights, divisor, sign


CANDLESTICK_WEIGHTS, _SATURATION_DIVISOR, CANDLESTICK_STUDY_SIGN = _load_candlestick_calibration()

def candlestick_fires(ohlcv_ts: dict, date_str: str, lookback: int = 5) -> dict:
    """Return {pattern_name: (bull_fired, bear_fired)} over the last `lookback` bars.

    The single source of truth for *which* candlestick patterns fire on a bar,
    independent of any weighting. Consumed by candlestick_score() (which weights and
    normalizes these fires) and by scripts/backtesting/candlestick_pattern_study.py
    (which measures each pattern's forward-return spread to calibrate its weight).

    Returns {} if OHLCV is unavailable or there are <10 bars.
    """
    arr = ohlcv_to_array(ohlcv_ts, date_str, lookback=30)
    if arr is None or len(arr) < 10:
        return {}

    body = float(np.mean(arr[-lookback:, 3])) * 0.01  # 1% of avg close
    atr_vals = _wilder_atr(arr)

    fires = {}

    def _fire(result, b_col, s_col, pattern_name):
        window = result[-lookback:]
        fires[pattern_name] = (bool(np.any(window[:, b_col] > 0)),
                               bool(np.any(window[:, s_col] < 0)))

    # Each call needs a fresh copy: signals.py calls pf.add_column() expanding shape
    _fire(sig.engulfing_signal(arr.copy(),       0, 3, 5, 6),       5, 6, "engulfing")
    _fire(sig.harami_signal(arr.copy(),          0, 1, 2, 3, 5, 6), 5, 6, "harami")
    _fire(sig.harami_strict_signal(arr.copy(),   0, 1, 2, 3, 5, 6), 5, 6, "harami_strict")
    _fire(sig.doji_signal(arr.copy(),            0, 3, 5, 6),       5, 6, "doji")
    _fire(sig.piersing_signal(arr.copy(),        0, 3, 5, 6),       5, 6, "piercing")
    _fire(sig.star_signal(arr.copy(),            0, 1, 2, 3, 5, 6), 5, 6, "star")
    _fire(sig.tasuki_signal(arr.copy(),          0, 3, 5, 6),       5, 6, "tasuki")
    _fire(sig.bottle_signal(arr.copy(),          0, 1, 2, 3, 5, 6), 5, 6, "bottle")
    _fire(sig.neck_signal(arr.copy(),            0, 1, 2, 3, 5, 6), 5, 6, "neck")
    _fire(sig.h_signal(arr.copy(),               0, 1, 2, 3, 5, 6), 5, 6, "h")
    _fire(sig.slingshot_signal(arr.copy(),       0, 1, 2, 3, 5, 6), 5, 6, "slingshot")
    _fire(sig.hikkake_signal(arr.copy(),         0, 1, 2, 3, 5, 6), 5, 6, "hikkake")
    _fire(sig.three_methods_signal(arr.copy(),   0, 1, 2, 3, 5, 6), 5, 6, "three_methods")
    _fire(sig.stick_sandwich_signal(arr.copy(),  0, 1, 2, 3, 5, 6), 5, 6, "stick_sandwich")
    _fire(sig.tweezers_signal(arr.copy(),        0, 1, 2, 3, 5, 6, body), 5, 6, "tweezers")
    _fire(sig.quintuplets_signal(arr.copy(),     0, 3, 5, 6, body), 5, 6, "quintuplets")

    # double_trouble needs ATR pre-computed as column 5
    arr_atr = np.column_stack([arr, atr_vals])
    _fire(sig.double_trouble_signal(arr_atr.copy(), 0, 1, 2, 3, 5, 6, 7), 6, 7, "double_trouble")

    return fires


def candlestick_score(ohlcv_ts: dict, date_str: str, lookback: int = 5) -> float:
    """Weight the per-pattern fires from candlestick_fires() into a [-2, +2] factor.

    RAW direction: positive = net-bullish tally. The contrarian sign is applied by
    scoring.short_score/long_score, not here. Returns 0.0 if OHLCV unavailable or <10 bars.
    """
    fires = candlestick_fires(ohlcv_ts, date_str, lookback=lookback)
    if not fires:
        return 0.0

    bull = sum(CANDLESTICK_WEIGHTS.get(name, 1.0) for name, (b, _s) in fires.items() if b)
    bear = sum(CANDLESTICK_WEIGHTS.get(name, 1.0) for name, (_b, s) in fires.items() if s)

    raw = bull - bear
    # Normalize to [-2, +2]. The saturation point (raw >= _SATURATION_DIVISOR -> full
    # scale) is BACKTEST-CALIBRATED alongside CANDLESTICK_WEIGHTS from the study JSON
    # (95th percentile of |raw|), falling back to the hand-set _DEFAULT_SATURATION_DIVISOR
    # when the study is absent. It caps a burst of concurrent fires at the rail so no
    # single bar dominates.
    score = max(-2.0, min(2.0, raw / _SATURATION_DIVISOR * 2.0))
    return round(score, 2)


# ── Chart pattern score ───────────────────────────────────────────────────────

def chart_pattern_score(ohlcv_ts: dict, date_str: str, lookback: int = 250):
    """Detect structural chart patterns.

    Returns (score, names_list). Score in [-2, +2].
    Needs >= 50 bars; returns (0.0, []) otherwise.
    """
    if not ohlcv_ts:
        return 0.0, []
    dates = sorted(ohlcv_ts.keys())
    past = [d for d in dates if d <= date_str]
    if len(past) < 50:
        return 0.0, []

    window = past[-lookback:]
    closes = np.array([float(ohlcv_ts[d].get('4. close', 0) or 0) for d in window])
    highs  = np.array([float(ohlcv_ts[d].get('2. high',  0) or 0) for d in window])
    lows   = np.array([float(ohlcv_ts[d].get('3. low',   0) or 0) for d in window])

    score = 0.0
    names = []

    # ── Head & Shoulders (bearish) ──
    if len(closes) >= 80:
        c80 = closes[-80:]
        peaks, troughs = _find_peaks_troughs(c80)
        if len(peaks) >= 3:
            p3 = peaks[-1]
            p2 = peaks[-2]
            p1 = peaks[-3]
            if (p2[1] > p1[1] and p2[1] > p3[1]
                    and abs(p1[1] - p3[1]) / p2[1] < 0.05):
                # neckline: troughs between shoulders
                t_left  = [t for t in troughs if p1[0] < t[0] < p2[0]]
                t_right = [t for t in troughs if p2[0] < t[0] < p3[0]]
                if t_left and t_right:
                    neckline = (t_left[-1][1] + t_right[0][1]) / 2.0
                    if closes[-1] < neckline * 0.99:
                        score -= 1.5
                        names.append('H&S↓')

    # ── Inverse Head & Shoulders (bullish) ──
    if len(closes) >= 80 and 'H&S↓' not in names:
        c80 = closes[-80:]
        peaks, troughs = _find_peaks_troughs(c80)
        if len(troughs) >= 3:
            t3 = troughs[-1]
            t2 = troughs[-2]
            t1 = troughs[-3]
            if (t2[1] < t1[1] and t2[1] < t3[1]
                    and abs(t1[1] - t3[1]) / max(t2[1], 1e-6) < 0.05):
                p_mid = [p for p in peaks if t1[0] < p[0] < t3[0]]
                if p_mid:
                    neckline = p_mid[len(p_mid) // 2][1]
                    if closes[-1] > neckline * 1.01:
                        score += 1.5
                        names.append('InvH&S↑')

    # ── Trader Vic 1-2-3 Reversal (bullish bottom) ──
    # 1. Break of trendline (price closes above intermediate peak)
    # 2. Test of low: Higher Low (Trough 2 > Trough 1)
    # 3. Breakout above intermediate Peak
    if len(closes) >= 80:
        c80 = closes[-80:]
        l80 = lows[-80:]
        h80 = highs[-80:]
        
        # Local peaks and troughs (3 neighbors)
        peaks_vic, _ = _find_peaks_troughs(h80, n=3)
        _, troughs_vic = _find_peaks_troughs(l80, n=3)
        
        if len(troughs_vic) >= 2 and len(peaks_vic) >= 1:
            # Look back to find a valid Trough1 < Peak < Trough2 sequence
            # where Trough2 > Trough1 (Higher Low) and current close breaks above Peak
            for i in range(len(troughs_vic) - 1, 0, -1):
                t2_idx, t2_val = troughs_vic[i]
                t1_idx, t1_val = troughs_vic[i - 1]
                
                if t2_val > t1_val:  # Higher Low (Test of Low)
                    # Find highest peak between t1 and t2
                    c_peaks = [p for p in peaks_vic if t1_idx < p[0] < t2_idx]
                    if c_peaks:
                        p_idx, p_val = max(c_peaks, key=lambda x: x[1])
                        # Breakout: current close is above Peak high, and Trough2 occurred after Peak
                        if t2_idx > p_idx and closes[-1] > p_val:
                            # Peak shouldn't be too stale (within last 30 bars)
                            if (len(c80) - 1 - p_idx) <= 30:
                                score += 2.0
                                names.append('Vic123↑')
                                break

    # ── Trader Vic 2B Reversal (bullish bear-trap) ──
    # 1. Price breaks below previous support trough (Trough 1)
    # 2. Immediate reversal closing back above Trough 1 (Bear Trap / Liquidity Reclaim)
    if len(closes) >= 80:
        c80 = closes[-80:]
        l80 = lows[-80:]
        
        # Locate significant troughs (5 neighbors on each side)
        _, troughs_vic2b = _find_peaks_troughs(l80, n=5)
        
        if troughs_vic2b:
            for t_idx, prev_low in troughs_vic2b:
                if t_idx < len(l80) - 5:  # Trough must be at least 5 bars old
                    # Check if price broke below this trough recently (in the last 6 bars)
                    break_idx = None
                    for j in range(t_idx + 3, len(l80)):
                        if l80[j] < prev_low:
                            break_idx = j
                            break
                    
                    if break_idx is not None and break_idx >= len(l80) - 6:
                        # Price broke support. Has it closed back above today?
                        if closes[-1] > prev_low and any(c80[k] < prev_low for k in range(break_idx, len(c80))):
                            score += 2.0
                            names.append('Vic2B↑')
                            break

    # ── Double Top (bearish) ──
    if len(closes) >= 40:
        peaks, _ = _find_peaks_troughs(closes)
        if len(peaks) >= 2:
            p2 = peaks[-1]
            p1 = peaks[-2]
            gap = p2[0] - p1[0]
            if gap >= 15 and abs(p1[1] - p2[1]) / max(p1[1], 1e-6) < 0.03:
                valley = float(np.min(closes[p1[0]:p2[0] + 1]))
                if closes[-1] < valley * 0.99:
                    score -= 1.0
                    names.append('DblTop↓')

    # ── Double Bottom (bullish) ──
    if len(closes) >= 40:
        _, troughs = _find_peaks_troughs(closes)
        if len(troughs) >= 2:
            t2 = troughs[-1]
            t1 = troughs[-2]
            gap = t2[0] - t1[0]
            if gap >= 15 and abs(t1[1] - t2[1]) / max(t1[1], 1e-6) < 0.03:
                peak = float(np.max(closes[t1[0]:t2[0] + 1]))
                if closes[-1] > peak * 1.01:
                    score += 1.0
                    names.append('DblBot↑')

    # ── Cup & Handle (bullish) ──
    if len(closes) >= 80:
        c80 = closes[-80:]
        cup_left_idx  = int(np.argmax(c80[-80:-50])) if len(c80) >= 80 else 0
        cup_left_price = float(c80[cup_left_idx])
        search_start = cup_left_idx
        search_end   = len(c80) - 10
        if search_end > search_start:
            cup_bottom_price = float(np.min(c80[search_start:search_end]))
            cup_depth = cup_left_price - cup_bottom_price
            cup_right_price  = float(np.max(c80[-15:]))
            handle_low = float(np.min(c80[-10:]))
            handle_range = float(np.max(c80[-10:])) - handle_low
            if (cup_depth >= cup_left_price * 0.10
                    and cup_right_price >= cup_left_price * 0.95
                    and handle_range < cup_depth * 0.5
                    and closes[-1] >= cup_left_price * 0.97):
                score += 1.5
                names.append('Cup&H↑')

    # ── Bull Flag ──
    if len(closes) >= 30:
        pole_gain = (float(np.max(closes[-25:-5])) - closes[-25]) / max(closes[-25], 1e-6)
        flag_range = (float(np.max(closes[-5:])) - float(np.min(closes[-5:]))) / max(closes[-5], 1e-6)
        if pole_gain >= 0.05 and flag_range <= 0.03:
            score += 0.75
            names.append('Flag↑')

    # ── Bear Flag ──
    if len(closes) >= 30 and 'Flag↑' not in names:
        pole_drop = (closes[-25] - float(np.min(closes[-25:-5]))) / max(closes[-25], 1e-6)
        flag_range = (float(np.max(closes[-5:])) - float(np.min(closes[-5:]))) / max(closes[-5], 1e-6)
        if pole_drop >= 0.05 and flag_range <= 0.03:
            score -= 0.75
            names.append('Flag↓')

    return round(max(-2.0, min(2.0, score)), 2), names


# ── Rubber-Band Reversal (RBR) — AI-age overreaction pullback + fast recovery ──
# Constants and conviction tiers are anchored on the discovery study
# scripts/backtesting/pullback_recovery_study.py (recalibrated MONTHLY). The
# validated reliable pocket (2026-07-31): depth <= -15%, speed <= 5 bars,
# reversal close in the upper half of its range, and NO overnight gap
# (n=2171, +1.26% 10d spread, t=3.70, confirmed win 0.552 > knife 0.544).
# The INTC-style earnings-GAP cohort has a much fatter mean (~+12% 10d) but a
# LOWER win-rate (~0.52) — higher variance — and did NOT clear the Phase-1 gate on
# its own, so it is WATCH-ONLY (detected + tagged, zero buy weight) until it does.
RBR_LOOKBACK      = 10     # bars back to find the pre-drop swing high
RBR_DEPTH_MIN     = -0.10  # minimum drawdown to be an "overreaction" at all
RBR_DEPTH_STRONG  = -0.15  # the validated reliable-pocket depth
RBR_SPEED_MAX     = 8      # trough must arrive within this many bars
RBR_SPEED_STRONG  = 5      # ... reliable-pocket speed
RBR_GAP_PCT       = 0.03   # overnight gap-down >= 3% flags a catalyst bar
RBR_VOL_WIN       = 20     # trailing window for the average-volume baseline
RBR_RANGE_MIN     = 0.50   # reversal close must sit in the upper half of its range
RBR_WARMUP        = RBR_VOL_WIN + RBR_LOOKBACK + 2   # 32 bars


def rbr_leg1(o, h, low, c, i):
    """Leg-1 overreaction-drawdown geometry at bar ``i``, using only bars <= i.

    Returns a dict(h_idx, pre_high, t_idx, trough_low, drop_pct, speed, had_gap), or
    None when no qualifying (deep-enough + fast-enough) drawdown is in force at bar i.
    The trough may be TODAY (t_idx == i, a still-falling knife); callers that require
    the trough to already be in — a confirmed recovery bar — must themselves check
    ``t_idx < i``. Shared by rubber_band_reversal_score (the scoring detector) and
    rbr_watch._leg1_state (the live monitor) so both agree on what a setup is.
    """
    lo = max(0, i - RBR_LOOKBACK)
    h_idx = max(range(lo, i + 1), key=lambda j: c[j])
    pre_high = c[h_idx]
    if pre_high <= 0 or h_idx == i:
        return None
    t_idx = min(range(h_idx, i + 1), key=lambda j: low[j])
    trough_low = low[t_idx]
    drop_pct = (trough_low - pre_high) / pre_high
    speed = t_idx - h_idx
    if drop_pct > RBR_DEPTH_MIN or speed < 1 or speed > RBR_SPEED_MAX:
        return None
    had_gap = any(o[j] < c[j - 1] * (1 - RBR_GAP_PCT) for j in range(h_idx + 1, i + 1))
    return {"h_idx": h_idx, "pre_high": pre_high, "t_idx": t_idx,
            "trough_low": trough_low, "drop_pct": drop_pct,
            "speed": speed, "had_gap": had_gap}


def rubber_band_reversal_score(ohlcv_ts: dict, date_str: str):
    """Detect a confirmed "Rubber-Band Reversal": a big, fast overreaction drawdown
    followed by a higher-low green reversal bar. BULLISH and positively-signed —
    unlike chart_pattern_score's contrarian factors, so it is consumed with a
    POSITIVE weight (never routed through the negated pattern_summary).

    Returns (score, names_list). Score in [0, +2] (0.0 when nothing scores):
      +2.00  validated reliable pocket (deep, fast, strong close, no gap)
      +1.25  near-fast NO-gap recovery (just outside the pocket)
      +1.00  milder confirmed overreaction recovery
      +0.00  GAP cohort — detected and tagged 'RBR↑(gap,watch)' for the monitor, but
             WATCH-ONLY (zero buy weight) until it clears its own gate. The earnings-
             gap pocket (INTC) has win ~0.52 — at or below the knife on some footprints
             — so it is treated as paid-for information, not a scored signal. Only the
             no-gap pocket cleared the Phase-1 gate (see plans/roadmap.md #19).
    Pure price/volume, NO look-ahead: the trough must already be in (t_idx < i) and
    every input uses only bars up to date_str. Needs >= RBR_WARMUP bars.
    """
    arr = ohlcv_to_array(ohlcv_ts, date_str, lookback=RBR_LOOKBACK + RBR_VOL_WIN + 10)
    if arr is None or len(arr) < RBR_WARMUP:
        return 0.0, []
    # volume is intentionally unused: the validated pocket (vol>=0.0 in the sweep)
    # carried no marginal edge, so the detector stays price-only.
    o, h, low, c = (arr[:, 0], arr[:, 1], arr[:, 2], arr[:, 3])
    i = len(arr) - 1

    # ── Leg 1: overreaction drawdown (shared geometry) ──
    leg1 = rbr_leg1(o, h, low, c, i)
    if leg1 is None or leg1["t_idx"] >= i:   # need the trough already in — today is the recovery bar
        return 0.0, []
    trough_low, drop_pct, speed, had_gap = (
        leg1["trough_low"], leg1["drop_pct"], leg1["speed"], leg1["had_gap"])

    # ── Leg 2: recovery confirmation on today's bar ──
    if not (low[i] > trough_low and c[i] > c[i - 1]):   # higher low + green close
        return 0.0, []
    rng = h[i] - low[i]
    range_pos = (c[i] - low[i]) / rng if rng > 0 else 0.0
    if range_pos < RBR_RANGE_MIN:                     # weak close = not a real reversal
        return 0.0, []

    # ── Grade. The gap cohort is watch-only: detected + tagged, but 0.0 buy weight. ──
    if had_gap:
        return 0.0, ['RBR↑(gap,watch)']
    deep = drop_pct <= RBR_DEPTH_STRONG
    fast = speed <= RBR_SPEED_STRONG
    if deep and fast:
        return 2.0, ['RBR↑']                          # the validated reliable pocket
    if deep and speed <= RBR_SPEED_STRONG + 1:
        return 1.25, ['RBR↑']                         # near-fast no-gap, just outside
    return 1.0, ['RBR↑']                              # milder confirmed recovery


# ── Momentum pattern score ────────────────────────────────────────────────────

def momentum_pattern_score(ohlcv_ts: dict, date_str: str):
    """Detect MA crossovers and MACD signals.

    Returns (score, names_list). Score in [-2, +2].
    Needs >= 52 bars; returns (0.0, []) otherwise.
    """
    if not ohlcv_ts:
        return 0.0, []
    dates = sorted(ohlcv_ts.keys())
    past = [d for d in dates if d <= date_str]
    if len(past) < 52:
        return 0.0, []

    closes = [float(ohlcv_ts[d].get('4. close', 0) or 0) for d in past[-60:]]

    score = 0.0
    names = []

    # ── SMA20 vs SMA50 alignment + crossover ──
    if len(closes) >= 50:
        sma20 = sum(closes[-20:]) / 20.0
        sma50 = sum(closes[-50:]) / 50.0

        # Current alignment
        if sma20 > sma50:
            score += 0.5
        else:
            score -= 0.5

        # Recent crossover (last 6 bars)
        cross_name = None
        for k in range(1, 7):
            if len(closes) < 50 + k:
                break
            prev_s20 = sum(closes[-(20 + k):-k]) / 20.0
            prev_s50 = sum(closes[-(50 + k):-k]) / 50.0
            if prev_s20 <= prev_s50 and sma20 > sma50:
                score += 1.5
                cross_name = 'GoldX↑'
                break
            elif prev_s20 >= prev_s50 and sma20 < sma50:
                score -= 1.5
                cross_name = 'DeathX↓'
                break
        if cross_name:
            names.append(cross_name)

    # ── MACD crossover ──
    if len(closes) >= 40:
        ema12 = _ema(closes, 12)
        ema26 = _ema(closes, 26)
        macd  = [e12 - e26 for e12, e26 in zip(ema12, ema26, strict=False)]
        # Skip warmup (first 25 values of macd are unreliable)
        valid_macd = macd[25:]
        if len(valid_macd) >= 10:
            signal_line = _ema(valid_macd, 9)
            m1 = valid_macd[-1]
            m0 = valid_macd[-2]
            s1 = signal_line[-1]
            s0 = signal_line[-2]
            if s0 != 0 and s1 != 0:
                if m0 <= s0 and m1 > s1:
                    score += 1.0
                    names.append('MACD↑')
                elif m0 >= s0 and m1 < s1:
                    score -= 1.0
                    names.append('MACD↓')
                elif m1 > s1:
                    score += 0.3
                    names.append('MACD+')
                else:
                    score -= 0.3
                    names.append('MACD-')

    return round(max(-2.0, min(2.0, score)), 2), names


# ── Combined summary ──────────────────────────────────────────────────────────

def pattern_summary(ohlcv_ts: dict, date_str: str):
    """Combine all three pattern types into a single score and text label.

    Returns (pattern_score: float, pattern_text: str).
    Score uses PLACEHOLDER weights pending backtest calibration.

    Backtest integration: add candlestick_score / chart_score / momentum_score
    as separate fields in backtest_ratings.py compute_br() to measure spreads,
    then replace weights below with empirically derived values.
    """
    if not ohlcv_ts:
        return 0.0, ''

    cs           = candlestick_score(ohlcv_ts, date_str, lookback=5)
    cps, cp_names = chart_pattern_score(ohlcv_ts, date_str)
    ms,  mo_names = momentum_pattern_score(ohlcv_ts, date_str)

    # Weights calibrated from backtest (292k obs, 522 symbols, 2023-2025).
    # All three factors are contrarian: high score = lower fwd returns.
    # Spreads: candlestick 3.49%, chart 11.83%, momentum 5.76%.
    # Combined score is negated so positive = bullish input to short/long scores.
    pattern_score = -1.0 * (cs * 0.25 + cps * 0.45 + ms * 0.30)
    pattern_score = round(max(-2.0, min(2.0, pattern_score)), 2)

    text_parts = []
    if cs >= 1.0:
        text_parts.append('CS↑')
    elif cs <= -1.0:
        text_parts.append('CS↓')
    text_parts.extend(cp_names)
    text_parts.extend(mo_names)

    return pattern_score, ' '.join(text_parts)


# --- R&D #138: the 1-day rubber band on index funds (shadow only) ------------------------------
RUBBER_BAND_RED_N = 3       # the study's event: the close that makes it exactly 3 red closes in a row


def red_close_streak(closes) -> int:
    """How many closes in a row, ending at the last one, closed below the close before (a flat close ends it)."""
    n = 0
    for i in range(len(closes) - 1, 0, -1):
        if closes[i] < closes[i - 1]:
            n += 1
        else:
            break
    return n


def rubber_band_day(closes) -> bool:
    """R&D #138: the last close is the 3rd red close in a row (exactly 3, as the study counted events).
    The study found the next day beat a normal day on SPY and QQQ. It runs in shadow and places nothing; the owner's
    paused ride (scripts/monitoring/invest_plan.py) uses it as one of three manual buy triggers (owner 2026-12-03)."""
    return red_close_streak(closes) == RUBBER_BAND_RED_N
