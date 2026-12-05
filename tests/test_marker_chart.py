"""Marker charts: the chart window and its firings (markers.chart_series) and the PNG (aether.marker_chart)."""
import os
import tempfile
import unittest

from aether import marker_chart, markers

DATES = [f"2030-01-{d:02d}" for d in range(1, 12)]
CLOSES = [10.0, 11.0, 10.0, 9.0, 8.0, 8.8, 9.0, 8.0, 7.0, 6.0, 5.0]   # fires at 4 (next up) and 9 (next down)


class TestChartSeries(unittest.TestCase):
    def test_window_and_events(self):
        s = markers.chart_series(markers.MARKERS["rubber_band"], DATES, CLOSES, days=8)
        self.assertEqual(s["dates"], DATES[3:])
        self.assertEqual(s["closes"], CLOSES[3:])
        self.assertEqual([e["date"] for e in s["events"]], ["2030-01-05", "2030-01-10"])

    def test_a_firing_before_the_window_is_left_out(self):
        s = markers.chart_series(markers.MARKERS["rubber_band"], DATES, CLOSES, days=5)
        self.assertEqual([e["date"] for e in s["events"]], ["2030-01-10"])


class TestPng(unittest.TestCase):
    def test_colours(self):
        self.assertEqual(marker_chart.outcome_colour(0.5), marker_chart.UP)
        self.assertEqual(marker_chart.outcome_colour(-0.1), marker_chart.DOWN)
        self.assertEqual(marker_chart.outcome_colour(None), marker_chart.OPEN)

    def test_draw_writes_a_png_and_counts_outcomes(self):
        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, "c.png")
            r = marker_chart.draw("rubber_band", "XYZ", out, days=250,
                                  load_bars=lambda s: (DATES, [c * 1.01 for c in CLOSES], [c * 0.99 for c in CLOSES], CLOSES))
            with open(out, "rb") as f:
                self.assertEqual(f.read(8), b"\x89PNG\r\n\x1a\n")
        self.assertEqual((r["firings"], r["up"], r["down"], r["open"]), (2, 1, 1, 0))

    def test_no_bars_raises(self):
        with self.assertRaises(ValueError):
            marker_chart.draw("rubber_band", "XYZ", "unused.png", load_bars=lambda s: ([], [], [], []))


if __name__ == "__main__":
    unittest.main()
