"""R&D #138 in shadow: the pure rule (and its parity with the study), the signal entries and their scorer, and the
Oracle email section (log every run, a note only on the days it fires, never raises)."""
import os
import random
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts", "backtesting"))
import aether_oracle as oracle  # noqa: E402
import rubber_band_days_study as study  # noqa: E402
from aether import ledgers, marker_log, markers, patterns, rule_shadow  # noqa: E402


class TestRule(unittest.TestCase):
    def test_streak(self):
        self.assertEqual(patterns.red_close_streak([10, 11, 10, 9, 8]), 3)
        self.assertEqual(patterns.red_close_streak([10, 9, 9]), 0)        # a flat close ends it
        self.assertEqual(patterns.red_close_streak([10]), 0)
        self.assertTrue(patterns.rubber_band_day([10, 11, 10, 9, 8]))
        self.assertFalse(patterns.rubber_band_day([10, 9, 8, 7, 6]))      # 4 in a row: exactly 3 is the event

    def test_parity_with_the_study(self):
        rng = random.Random(138)
        c = [100.0]
        for _ in range(2000):
            c.append(round(c[-1] * (1 + rng.choice([-0.01, 0.0, 0.01, 0.005, -0.005])), 4))
        st = study.red_streak(c)
        for i in range(1, len(c)):
            self.assertEqual(patterns.rubber_band_day(c[:i + 1]), st[i] == study.RED_N, i)
            self.assertEqual(patterns.red_close_streak(c[:i + 1]), st[i], i)


class TestSignalEntries(unittest.TestCase):
    def test_record(self):
        e = marker_log.record("SPY", "2030-01-02", 500.0, 3, True, rule="R&D #138")
        self.assertEqual((e["rule"], e["fired"], e["red_streak"]), ("R&D #138", True, 3))

    def test_score_dedupes_and_waits_for_the_next_bar(self):
        series = {"SPY": {"2030-01-02": 100.0, "2030-01-03": 102.0, "2030-01-06": 101.0, "2030-01-07": 99.99}}
        entries = [marker_log.record("SPY", "2030-01-02", 100.0, 2, False, "R&D #138"),
                   marker_log.record("SPY", "2030-01-02", 100.0, 3, True, "R&D #138"),      # same day, logged again: last wins
                   marker_log.record("SPY", "2030-01-03", 102.0, 0, False, "R&D #138"),
                   marker_log.record("SPY", "2030-01-07", 99.99, 3, True, "R&D #138"),      # no next bar yet: skipped
                   marker_log.record("SPY", "2030-01-03", 102.0, 3, True, "R&D #999")]  # another marker: not counted
        s = markers.score_shadow(entries, series, rule="R&D #138")["SPY"]
        self.assertEqual(s["fired"]["n"], 1)
        self.assertAlmostEqual(s["fired"]["mean"], 0.02)
        self.assertEqual(s["other"]["n"], 1)
        self.assertAlmostEqual(s["other"]["mean"], 101.0 / 102.0 - 1)

    def test_log_read_roundtrip(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "m.jsonl"
            marker_log.log([marker_log.record("QQQ", "2030-01-02", 1.0, 3, True, "R&D #138")], p)
            self.assertEqual(marker_log.read(p)[0]["symbol"], "QQQ")


class TestOracleSection(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        for name, f in (("MARKER_SHADOW_FILE", "markers.jsonl"), ("RULE_SHADOW_FILE", "buy_rules.jsonl")):
            p = mock.patch.object(ledgers, name, Path(self._tmp.name) / f)
            p.start()
            self.addCleanup(p.stop)

    def bars(self, closes):
        dates = [f"2030-01-{d:02d}" for d in range(1, len(closes) + 1)]
        return dates, closes, closes, closes

    def test_logs_both_funds_and_notes_only_the_one_that_fired(self):
        data = {"SPY": self.bars([10.0, 11.0, 10.0, 9.0, 8.0]), "QQQ": self.bars([10.0, 9.0, 10.0, 11.0, 12.0])}
        with mock.patch.object(oracle.risk_utils, "_load_ohlcv_bars", side_effect=lambda s: data[s]):
            out = oracle.rubber_band_section()
        self.assertIn("SPY", out)
        self.assertNotIn("QQQ</b>", out)
        self.assertIn("no action", out)
        logged = marker_log.read()
        rb = [e for e in logged if e["rule"] == "R&D #138"]
        self.assertEqual(sorted((e["symbol"], e["fired"]) for e in rb), [("QQQ", False), ("SPY", True)])
        # the R&D #152 markers log SPY too (too few bars here, so not fired) and add no note
        self.assertEqual(sorted(e["rule"] for e in logged if e["rule"] != "R&D #138"),
                         ["R&D #152 RSI(2)", "R&D #152 golden cross", "owner 2026-12-28 double_bottom_w",
                          "owner 2026-12-28 reclaim_200"])
        self.assertNotIn("RSI(2)", out)
        self.assertEqual(rule_shadow.read(), [])         # its own store: nothing in the buy-rule shadow log

    def test_quiet_day_logs_and_shows_nothing(self):
        data = {s: self.bars([10.0, 11.0, 12.0, 13.0]) for s in ("SPY", "QQQ")}
        with mock.patch.object(oracle.risk_utils, "_load_ohlcv_bars", side_effect=lambda s: data[s]):
            self.assertEqual(oracle.rubber_band_section(), "")
        # rubber band on SPY and QQQ; RSI(2), golden cross, back above 200-day and double bottom on SPY
        self.assertEqual(len(marker_log.read()), 6)

    def test_missing_bars_and_errors_never_raise(self):
        with mock.patch.object(oracle.risk_utils, "_load_ohlcv_bars", return_value=([], [], [], [])):
            self.assertEqual(oracle.rubber_band_section(), "")
        with mock.patch.object(oracle.risk_utils, "_load_ohlcv_bars", side_effect=OSError("disk")):
            self.assertEqual(oracle.rubber_band_section(), "")

    def test_advisory_appends_the_section_on_every_path(self):
        with mock.patch.object(oracle, "rubber_band_section", return_value="<rb/>"):
            with mock.patch.object(oracle, "_read_accounts", return_value=None):
                self.assertTrue(oracle.run_oracle_advisory().endswith("<rb/>"))          # broker read failed
            with mock.patch.object(oracle, "_read_accounts", return_value={}), \
                    mock.patch.object(oracle, "get_oracle_account", return_value=None), \
                    mock.patch.object(oracle, "margin_section", return_value="<m/>"):
                self.assertTrue(oracle.run_oracle_advisory().endswith("<m/><rb/>"))      # no Oracle account
            with mock.patch.object(oracle, "_read_accounts", return_value={}), \
                    mock.patch.object(oracle, "get_oracle_account", return_value={"id": "x"}), \
                    mock.patch.object(oracle, "audit_oracle_portfolio", return_value=([], [])), \
                    mock.patch.object(oracle, "get_oracle_buy_candidates", return_value=[]), \
                    mock.patch.object(oracle.pick_eval, "log_picks"), \
                    mock.patch.object(oracle, "generate_oracle_html", return_value="<o/>"), \
                    mock.patch.object(oracle, "margin_section", return_value="<m/>"):
                self.assertEqual(oracle.run_oracle_advisory(), "<o/><m/><rb/>")          # the full advisory


if __name__ == "__main__":
    unittest.main()
