"""Index signals that passed R&D #152 on their creators' own terms, as pure rules for the shadow markers.

Owner 2026-12-26: "build both shadow markers". Each rule reads only closes (oldest first) up to the bar it judges, so
the same call works on the live last bar and inside a history loop. Nothing is read or written here; the markers
registry (aether/markers.py) wires them in, and they place no order and add no score.

  * Connors RSI(2) entry: close above its 200-day mean AND Wilder RSI(2) below 5. Connors sells at the first close
    above the 5-day mean; #152 on the S&P 500 since 2009: 82 trades, 80% winners, +0.62% per trade vs +0.13% for
    random trades of the same length (p 0.001).
  * Below the golden cross: SPY's 50-day mean below its 200-day mean. #152, 1950 on: staying in cash while this holds
    cut the worst drawdown from -56.8% to -33.9% for a lower CAGR (7.5% vs 8.2%).

RSI uses the last RSI_SEED closes only, so a window of LOOKBACK closes gives exactly the same answer as the whole
series. With n = 2 the Wilder average forgets its seed within a few bars, so this matches the study's full-series RSI
to well under 1e-9 (tested).
"""
from __future__ import annotations

RSI_N = 2
RSI_CUT = 5.0
TREND_N = 200
RSI_SEED = 100
FAST_N = 50
SLOW_N = 200
RSI2_LOOKBACK = max(TREND_N, RSI_SEED) + 1
CROSS_LOOKBACK = SLOW_N


def _mean_last(closes, n: int):
    return sum(closes[-n:]) / n if len(closes) >= n else None


def wilder_rsi_last(closes, n: int = RSI_N):
    """Wilder RSI(n) of the last close, from the last RSI_SEED closes; None when there are too few."""
    c = list(closes[-RSI_SEED:])
    if len(c) <= n:
        return None
    gains = [max(c[i] - c[i - 1], 0.0) for i in range(1, len(c))]
    losses = [max(c[i - 1] - c[i], 0.0) for i in range(1, len(c))]
    ag, al = sum(gains[:n]) / n, sum(losses[:n]) / n
    for i in range(n, len(gains)):
        ag = (ag * (n - 1) + gains[i]) / n
        al = (al * (n - 1) + losses[i]) / n
    return 100.0 if al == 0 else 100 - 100 / (1 + ag / al)


def connors_rsi2_entry(closes) -> bool:
    """R&D #152: the last close is above its 200-day mean and Wilder RSI(2) is below 5."""
    m200 = _mean_last(closes, TREND_N)
    if m200 is None or len(closes) < RSI2_LOOKBACK:
        return False
    r = wilder_rsi_last(closes)
    return r is not None and closes[-1] > m200 and r < RSI_CUT


def below_golden_cross(closes) -> bool:
    """R&D #152: the 50-day mean is below the 200-day mean on the last close (the risk-off side of the golden cross)."""
    fast, slow = _mean_last(closes, FAST_N), _mean_last(closes, SLOW_N)
    return fast is not None and slow is not None and fast < slow


# --- Owner signals, 2026-12-28 ("above 200 and double drops or W pattern"), recorded as shadow markers ---------------
# Chaikin's Power Gauge Report of 2026-12-28 called SPY's 12-24 close back above its 200-day mean, after a double
# bottom (11-20 and 12-15), a buy signal. These two rules record both signals so their live record builds; they place
# no order. SPY 2000-2026 (descriptive, not a judged study): reclaim_200 fired 29 times, next 60 sessions median
# +4.08% (19 of 28 up) vs +2.99% on any day, next 20 sessions +0.37%; double_bottom_w fired 3 times (2016-02,
# 2022-10, 2026-12), too few to judge.

RECLAIM_BELOW_N = 10            # sessions below the 200-day mean before the close back above it
RECLAIM_LOOKBACK = TREND_N + RECLAIM_BELOW_N + 1
W_RECENT = 40                   # the second low: the lowest close of the last 40 sessions (today excluded)
W_GAP = 10                      # at least 10 sessions between the two lows
W_FAR = 120                     # the first low: the lowest close from 120 sessions back to 10 before the second
W_MATCH = 0.02                  # the lows within 2% of each other
W_PEAK = 0.04                   # the peak between them at least 4% above the higher low
W_DROP = 0.07                   # the first low at least 7% under the highest close of the 60 sessions before it
W_PRIOR = 60
W_LOOKBACK = W_FAR + W_PRIOR + 1


def reclaim_200(closes) -> bool:
    """The last close is above its 200-day mean after RECLAIM_BELOW_N closes in a row at or below theirs."""
    c = list(closes)
    if len(c) < RECLAIM_LOOKBACK:
        return False
    t = len(c) - 1

    def sma(k):
        return sum(c[k - TREND_N + 1:k + 1]) / TREND_N

    return c[t] > sma(t) and all(c[k] <= sma(k) for k in range(t - RECLAIM_BELOW_N, t))


def double_bottom_w(closes) -> bool:
    """A 'W': two matching lows after a fall, and the last close is the first one above the peak between them."""
    c = list(closes)
    if len(c) < W_LOOKBACK:
        return False
    t = len(c) - 1
    j = min(range(t - W_RECENT, t), key=lambda k: (c[k], -k))         # second low (the latest if tied)
    first_from = t - W_FAR
    if j - W_GAP <= first_from:
        return False
    i = min(range(first_from, j - W_GAP + 1), key=lambda k: (c[k], k))  # first low (the earliest if tied)
    if abs(c[j] / c[i] - 1) > W_MATCH:
        return False
    peak = max(c[i + 1:j])
    if peak < (1 + W_PEAK) * max(c[i], c[j]):
        return False
    if max(c[max(0, i - W_PRIOR):i]) < (1 + W_DROP) * c[i]:
        return False
    return c[t] > peak and max(c[j:t]) <= peak
