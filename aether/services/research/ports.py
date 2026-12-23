"""Ports the research service depends on (ADR 0002: ``typing.Protocol``)."""
from typing import Protocol

from aether.services.research.domain.earnings import FetchResult, LabelAnswer, LabelRecord
from aether.services.research.domain.momentum import MomentumList
from aether.services.research.domain.sheet import ResearchSheet


class ResearchSource(Protocol):
    """Where the screener's Research sheet comes from (today the workbook)."""

    def load(self) -> ResearchSheet: ...


class FilingSource(Protocol):
    """SEC EDGAR filings. Each call returns the data together with how the request ended
    (``FETCH_*`` in domain/earnings.py), so no caller reads a status from anywhere else."""

    def blocked(self) -> bool: ...

    def index(self, cik: int, accession: str) -> FetchResult: ...

    def document(self, cik: int, accession: str, name: str) -> FetchResult: ...


class EarningsCalendar(Protocol):
    """The earnings report dates (SEC 8-K item 2.02), as ``aether.earnings_history`` keeps them."""

    def refresh(self) -> None: ...

    def load(self) -> dict: ...

    def status(self, history: dict) -> dict: ...


class LabelStore(Protocol):
    """The press-release labels, oldest first. The adapter is the file's only writer."""

    def read(self) -> list[LabelRecord]: ...

    def append(self, record: LabelRecord) -> None: ...


class Labeller(Protocol):
    """An AI model that answers ``system`` about ``text``; never raises for an outage (it skips)."""

    def label(self, system: str, text: str) -> LabelAnswer: ...


class BarsSource(Protocol):
    """Split-adjusted daily closes for the momentum shadow's universe (today the OHLCV cache)."""

    def symbols(self) -> list[str]: ...

    def bars(self, symbol: str) -> tuple[list, list]: ...


class MomentumLog(Protocol):
    """The momentum shadow's monthly lists, oldest first. The adapter is the file's only writer."""

    def read(self) -> list[MomentumList]: ...

    def append(self, entry: MomentumList) -> None: ...
