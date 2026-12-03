"""Public interface of the research service (R&D #78 S6). API_VERSION follows semver."""
from aether.services.research.domain.columns import COLUMNS, ResearchRow, header_mismatches
from aether.services.research.domain.sheet import ResearchSheet
from aether.services.research.ports import ResearchSource

API_VERSION = "0.1.0"

__all__ = ["API_VERSION", "COLUMNS", "ResearchRow", "ResearchSheet", "ResearchSource", "header_mismatches"]
