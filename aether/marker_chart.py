"""Draw a marker's firings on a fund's price bars (like aether.primal_funcs.signal_chart for patterns), as a PNG.

Each bar is the day's high-low range with its close; an arrow under the low marks a day the marker fired, coloured
by what followed: green if the next `horizon` sessions rose, red if they fell, grey while the outcome isn't known yet.
For studies and reviews; the web UI draws the same data with Chart.js (Research -> Markers).

    python -m aether.marker_chart rubber_band QQQ --days 250 --out qqq_rubber_band.png
"""
from __future__ import annotations

import argparse
import sys

import matplotlib

matplotlib.use("Agg")                      # headless: never opens a window
import matplotlib.pyplot as plt  # noqa: E402

from aether import markers, risk_utils  # noqa: E402

UP, DOWN, OPEN = "#16a34a", "#dc2626", "#9ca3af"


def outcome_colour(next_pct) -> str:
    if next_pct is None:
        return OPEN
    return UP if next_pct > 0 else DOWN


def draw(marker_id: str, symbol: str, out_path: str, days: int = markers.CHART_DAYS, load_bars=None) -> dict:
    """Write the PNG; returns {"path", "bars", "firings", "up", "down", "open"}. load_bars(symbol) -> (dates, highs,
    lows, closes); defaults to the OHLCV cache."""
    m = markers.MARKERS[marker_id]
    dates, highs, lows, closes = (load_bars or risk_utils._load_ohlcv_bars)(symbol)
    if len(closes) < 2:
        raise ValueError(f"no bars for {symbol}")
    series = markers.chart_series(m, dates, closes, days)
    start = len(closes) - len(series["closes"])
    hi, lo = highs[start:], lows[start:]
    idx = {d: i for i, d in enumerate(series["dates"])}
    fig, ax = plt.subplots(figsize=(12, 5))
    try:
        for i, (h, low) in enumerate(zip(hi, lo, strict=True)):
            ax.vlines(i, low, h, color="#475569", linewidth=1)
        ax.plot(range(len(series["closes"])), series["closes"], color="#1e293b", linewidth=0.8)
        span = (max(hi) - min(lo)) or 1.0
        counts = {UP: 0, DOWN: 0, OPEN: 0}
        for e in series["events"]:
            i = idx[e["date"]]
            col = outcome_colour(e["next_pct"])
            counts[col] += 1
            ax.annotate("", xy=(i, lo[i]), xytext=(i, lo[i] - 0.06 * span),
                        arrowprops={"facecolor": col, "edgecolor": col, "width": 3, "headwidth": 8, "headlength": 7})
        ax.set_title(f"{symbol}: {m.name} ({m.rule}), {len(series['events'])} firings in {len(series['closes'])} sessions "
                     f"- green: next {m.horizon} day(s) up, red: down, grey: not known yet")
        step = max(1, len(series["dates"]) // 8)
        ax.set_xticks(range(0, len(series["dates"]), step))
        ax.set_xticklabels(series["dates"][::step], rotation=0, fontsize=8)
        ax.grid(alpha=0.3)
        fig.tight_layout()
        fig.savefig(out_path, dpi=110)
    finally:
        plt.close(fig)
    return {"path": out_path, "bars": len(series["closes"]), "firings": len(series["events"]),
            "up": counts[UP], "down": counts[DOWN], "open": counts[OPEN]}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.strip().split("\n")[0])
    ap.add_argument("marker", choices=sorted(markers.MARKERS))
    ap.add_argument("symbol")
    ap.add_argument("--days", type=int, default=markers.CHART_DAYS)
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    r = draw(a.marker, a.symbol.upper(), a.out, a.days)
    sys.stdout.write(f"wrote {r['path']}: {r['firings']} firings in {r['bars']} sessions "
                     f"(next day up {r['up']}, down {r['down']}, not known yet {r['open']})\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
