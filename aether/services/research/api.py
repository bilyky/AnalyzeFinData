"""Public interface of the research service (R&D #78 S6). API_VERSION follows semver."""
from aether.services.research.domain.columns import COLUMNS, ResearchRow, header_mismatches
from aether.services.research.domain.earnings import (DEFAULT_MAX, PROMPT_VERSION, EarningsEvent, FetchResult,
                                                      LabelAnswer, LabelRecord, ReleaseLabel, exit_code)
from aether.services.research.domain.sheet import ResearchSheet
from aether.services.research.drift_app import RecordDriftSignals
from aether.services.research.earnings_app import LabelReleases
from aether.services.research.ports import DriftLog, EarningsCalendar, FilingSource, LabelStore, Labeller, ResearchSource

API_VERSION = "0.3.0"  # 0.3: RecordDriftSignals + DriftLog (earnings-drift shadow log)

__all__ = ["API_VERSION", "COLUMNS", "DEFAULT_MAX", "DriftLog", "EarningsCalendar", "EarningsEvent", "FetchResult", "FilingSource",
           "LabelAnswer", "LabelRecord", "LabelReleases", "LabelStore", "Labeller", "PROMPT_VERSION", "RecordDriftSignals", "ReleaseLabel",
           "ResearchRow", "ResearchSheet", "ResearchSource", "exit_code", "header_mismatches"]
