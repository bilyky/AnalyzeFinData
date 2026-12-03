"""The Research sheet from ``state_of_the_day.xlsx`` (``ResearchSource`` adapter, R&D #78 S6).

Opens the workbook read-only, reads every row of the ``Research`` sheet once, closes it, and
returns a snapshot. Inside a daily run (``aether.core.run.run_scope``) the snapshot is kept for
the rest of the run while the file's signature (size and modification time) is unchanged, so
the run reads the sheet once. Outside a run every load reads the file, as before.
``openpyxl`` is looked up at call time, so a patched loader in a test applies.
"""
import os

import openpyxl

from aether.core.run import run_cache
from aether.services.research.domain.sheet import ResearchSheet

SHEET = "Research"


def _signature(path):
    """(size, mtime) of the file, or None if it can't be read (then nothing is kept)."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (st.st_size, st.st_mtime_ns)


class OpenpyxlResearchSource:
    def __init__(self, path, log=None):
        self.path = path  # as given (a str, a Path, or a test's stand-in)
        self._log = log

    def load(self) -> ResearchSheet:
        """The Research sheet. A missing file or sheet raises, as openpyxl did before."""
        run = run_cache()
        key = ("research.sheet", str(self.path))
        sig = _signature(self.path) if run is not None else None
        if run is not None and sig is not None and key in run and run[key][0] == sig:
            return run[key][1]
        wb = openpyxl.load_workbook(self.path, read_only=True, data_only=True)
        try:
            rows = list(wb[SHEET].iter_rows(min_row=1, values_only=True))
        finally:
            wb.close()
        sheet = ResearchSheet(rows, source=str(self.path))
        bad = sheet.header_mismatches()
        if bad and self._log is not None:
            listed = ", ".join(f"col {i}: expected {exp!r}, found {got!r}" for i, exp, got in bad)
            self._log.error(f"[Research] Header row doesn't match the column map ({listed}). "
                            "Columns read by position may be wrong; check the workbook layout.")
        if run is not None and sig is not None:
            run[key] = (sig, sheet)
        return sheet
