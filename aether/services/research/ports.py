"""Ports the research service depends on (ADR 0002: ``typing.Protocol``)."""
from typing import Protocol

from aether.services.research.domain.sheet import ResearchSheet


class ResearchSource(Protocol):
    """Where the screener's Research sheet comes from (today the workbook)."""

    def load(self) -> ResearchSheet: ...
