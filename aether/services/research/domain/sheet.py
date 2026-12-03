"""A read-once snapshot of the Research sheet (R&D #78 S6). Pure: no I/O.

``iter_rows(min_row=..., max_row=..., values_only=True)`` behaves like openpyxl's read-only
worksheet, so the scenario stages, which still index ``row[N]``, read the snapshot unchanged.
That bridge is transitional: from S8 the stages take ``ResearchRow`` objects.
"""
from aether.services.research.domain.columns import ResearchRow, header_mismatches


class ResearchSheet:
    def __init__(self, rows, source: str = ""):
        self._rows = [tuple(r) for r in rows]  # row 1 is the header, as in the workbook
        self.source = source

    @property
    def header(self) -> tuple:
        return self._rows[0] if self._rows else ()

    def iter_rows(self, min_row=1, max_row=None, values_only=True):
        """Rows ``min_row``..``max_row`` (1-based, inclusive), as value tuples."""
        if not values_only:
            raise NotImplementedError("the Research snapshot holds values only")
        start = max(min_row, 1) - 1
        stop = len(self._rows) if max_row is None else min(max_row, len(self._rows))
        return iter(self._rows[start:stop])

    def research_rows(self) -> tuple:
        """Every data row (row 2 on) as a ``ResearchRow``."""
        return tuple(ResearchRow.from_values(r) for r in self._rows[1:])

    def row_for(self, symbol):
        """The first data row for ``symbol``, or None."""
        return next((r for r in self.research_rows() if r.symbol == symbol), None)

    def header_mismatches(self) -> list:
        return header_mismatches(self.header)

    def close(self) -> None:
        """Nothing to close: the workbook was closed when the snapshot was read."""
