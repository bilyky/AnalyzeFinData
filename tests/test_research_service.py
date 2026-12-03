"""Research service: the column map, ResearchRow, the read-once snapshot, the openpyxl source (R&D #78 S6)."""
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import openpyxl

import ai_portfolio_game as game
from aether.core.run import run_scope
from aether.services.research.adapters.openpyxl_source import OpenpyxlResearchSource
from aether.services.research.api import COLUMNS, ResearchRow, ResearchSheet, header_mismatches
from aether.workbook_write import RESEARCH_HEADERS


def _header():
    h = [None] * 27
    for name, (idx, label) in COLUMNS.items():
        h[idx] = label
    h[1] = 99
    return h


def _book(path, rows, header=None, sheet="Research"):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = sheet
    ws.append(header if header is not None else _header())
    for r in rows:
        ws.append(r)
    wb.save(path)


def _row(sym, s10, l60):
    r = [None] * 27
    r[3], r[24], r[25], r[8] = sym, s10, l60, None
    return r


class TestColumnMap(unittest.TestCase):
    def test_labels_match_the_workbook_writer(self):
        # One map: the labelled columns are exactly what workbook_write puts in row 1.
        labelled = {idx: label for _n, (idx, label) in COLUMNS.items() if label is not None}
        self.assertEqual(labelled, {idx: label for idx, (label, _memo) in RESEARCH_HEADERS.items()})

    def test_unlabelled_columns(self):
        self.assertEqual(COLUMNS["symbol"], (3, None))
        self.assertEqual(COLUMNS["sell_prev_close"], (8, None))

    def test_header_mismatches(self):
        self.assertEqual(header_mismatches(_header()), [])
        h = _header()
        h[24] = "Long60"
        self.assertEqual(header_mismatches(h), [(24, "Short10", "Long60")])
        short = h[:20]  # a 20-column sheet: every label from column 20 on is missing
        self.assertEqual([i for i, _e, _g in header_mismatches(short) if i >= 20], [20, 21, 22, 23, 24, 25, 26])

    def test_research_row(self):
        r = ResearchRow.from_values(_row("AAA", 1.5, -2))
        self.assertEqual((r.symbol, r.s10, r.l60, r.sell_prev_close), ("AAA", 1.5, -2, None))
        self.assertIsNone(ResearchRow.from_values(("x",) * 5).l60)  # short rows read as None


class TestSnapshot(unittest.TestCase):
    def setUp(self):
        self.rows = [tuple(_header()), tuple(_row("AAA", 1, 2)), tuple(_row("SPY", 3, 4)), tuple(_row("BBB", 5, 6))]
        self.sheet = ResearchSheet(self.rows)

    def test_iter_rows_like_openpyxl(self):
        self.assertEqual(list(self.sheet.iter_rows(min_row=2, values_only=True)), self.rows[1:])
        self.assertEqual(list(self.sheet.iter_rows(min_row=3, values_only=True)), self.rows[2:])
        self.assertEqual(list(self.sheet.iter_rows(min_row=1, max_row=1, values_only=True)), self.rows[:1])
        self.assertEqual(list(self.sheet.iter_rows(min_row=2, max_row=3, values_only=True)), self.rows[1:3])
        self.assertEqual(list(self.sheet.iter_rows(min_row=9, values_only=True)), [])
        with self.assertRaises(NotImplementedError):
            self.sheet.iter_rows(values_only=False)

    def test_rows_by_name(self):
        self.assertEqual([r.symbol for r in self.sheet.research_rows()], ["AAA", "SPY", "BBB"])
        self.assertEqual(self.sheet.row_for("SPY").l60, 4)
        self.assertIsNone(self.sheet.row_for("ZZZ"))
        self.sheet.close()  # a no-op


class TestOpenpyxlSource(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / "sotd.xlsx"
        _book(self.path, [_row("AAA", 1, 2)])
        self.log = mock.Mock()

    def test_reads_read_only_cached_values_from_the_research_sheet(self):
        # The three workbook-gate mutants that moved here from steps.py (R&D #78 S6).
        real = openpyxl.load_workbook
        with mock.patch.object(openpyxl, "load_workbook", side_effect=real) as load:
            sheet = OpenpyxlResearchSource(self.path, log=self.log).load()
        load.assert_called_once_with(self.path, read_only=True, data_only=True)
        self.assertEqual(sheet.row_for("AAA").l60, 2)
        _book(self.path, [_row("BBB", 1, 2)], sheet="Other")
        with self.assertRaises(KeyError):  # no "Research" sheet
            OpenpyxlResearchSource(self.path).load()

    def test_once_per_run_and_again_when_the_file_changes(self):
        real = openpyxl.load_workbook
        with mock.patch.object(openpyxl, "load_workbook", side_effect=real) as load:
            src = OpenpyxlResearchSource(self.path)
            with run_scope():
                a, b = src.load(), src.load()
                self.assertIs(a, b)
                self.assertEqual(load.call_count, 1)
                time.sleep(0.01)
                _book(self.path, [_row("NEW", 1, 2)])
                os.utime(self.path, None)
                self.assertEqual(src.load().row_for("NEW").symbol, "NEW")  # re-read on a new signature
                self.assertEqual(load.call_count, 2)
            src.load()
            src.load()
            self.assertEqual(load.call_count, 4)  # outside a run, every load reads the file

    def test_a_header_that_does_not_match_is_logged_as_an_error(self):
        h = _header()[:20]
        _book(self.path, [_row("AAA", 1, 2)[:20]], header=h)
        OpenpyxlResearchSource(self.path, log=self.log).load()
        self.assertIn("Header row doesn't match the column map", self.log.error.call_args[0][0])
        self.assertIn("col 24: expected 'Short10', found None", self.log.error.call_args[0][0])
        _book(self.path, [_row("AAA", 1, 2)])
        self.log.reset_mock()
        OpenpyxlResearchSource(self.path, log=self.log).load()
        self.log.error.assert_not_called()


class TestGameReadsOncePerRun(unittest.TestCase):
    def test_a_run_opens_the_workbook_once(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "sotd.xlsx"
            spy = _row("SPY", 0, 5)
            _book(path, [_row("AAA", 1, 2), spy])
            real = openpyxl.load_workbook
            with mock.patch.object(game, "XLSX_FILE", path), \
                    mock.patch.object(game.openpyxl, "load_workbook", side_effect=real) as load, \
                    mock.patch.object(game, "calculate_ticker_trend_score", return_value=None), \
                    mock.patch.object(game, "_log"):
                with run_scope():
                    sheet = game.research_sheet()
                    game.get_market_regime()
                    game.get_market_regime()
                    self.assertIs(game.research_sheet(), sheet)
                self.assertEqual(load.call_count, 1)


if __name__ == "__main__":
    unittest.main()
