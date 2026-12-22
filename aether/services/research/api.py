"""Public interface of the research service (R&D #78 S6). API_VERSION follows semver."""
from aether.services.research.domain.columns import COLUMNS, ResearchRow, header_mismatches
from aether.services.research.domain.earnings import (DEFAULT_MAX, PROMPT_VERSION, EarningsEvent, FetchResult,
                                                      LabelAnswer, LabelRecord, ReleaseLabel, exit_code)
from aether.services.research.domain.momentum import RULE as MOMENTUM_RULE
from aether.services.research.domain.momentum import MomentumList, Pick
from aether.services.research.domain.sheet import ResearchSheet
from aether.services.research.earnings_app import LabelReleases
from aether.services.research.momentum_app import MomentumShadow
from aether.services.research.ports import (BarsSource, EarningsCalendar, FilingSource, LabelStore, Labeller, MomentumLog,
                                            ResearchSource)

API_VERSION = "0.3.0"  # 0.3: momentum shadow (R&D #145)

__all__ = ["API_VERSION", "BarsSource", "COLUMNS", "DEFAULT_MAX", "EarningsCalendar", "EarningsEvent", "FetchResult", "FilingSource",
           "LabelAnswer", "LabelRecord", "LabelReleases", "LabelStore", "Labeller", "MOMENTUM_RULE", "MomentumList",
           "MomentumLog", "MomentumShadow", "PROMPT_VERSION", "Pick", "ReleaseLabel",
           "ResearchRow", "ResearchSheet", "ResearchSource", "exit_code", "header_mismatches"]
