"""Public interface of the research service (R&D #78 S6). API_VERSION follows semver."""
from aether.services.research.domain.columns import COLUMNS, ResearchRow, header_mismatches
from aether.services.research.domain.earnings import (DEFAULT_MAX, PROMPT_VERSION, EarningsEvent, FetchResult,
                                                      LabelAnswer, LabelRecord, ReleaseLabel, exit_code)
from aether.services.research.domain.intel_filter import (DEFAULT_ALLOW_SENDERS, decode_subject, intel_verdict,
                                                          message_text)
from aether.services.research.domain.momentum import RULE as MOMENTUM_RULE
from aether.services.research.domain.momentum import MomentumList, Pick
from aether.services.research.domain.sheet import ResearchSheet
from aether.services.research.earnings_app import LabelReleases
from aether.services.research.momentum_app import MomentumShadow
from aether.services.research.momentum_paper_app import MomentumPaper
from aether.services.research.ports import (BarsSource, EarningsCalendar, FilingSource, LabelStore, Labeller, MomentumLog,
                                            PaperLog, PaperReplay, ResearchSource)

API_VERSION = "0.5.0"  # 0.3: momentum shadow (R&D #145); 0.4: intel email filter; 0.5: momentum paper portfolio

__all__ = ["API_VERSION", "BarsSource", "COLUMNS", "DEFAULT_ALLOW_SENDERS", "DEFAULT_MAX", "EarningsCalendar",
           "EarningsEvent", "FetchResult", "FilingSource", "LabelAnswer", "LabelRecord", "LabelReleases",
           "LabelStore", "Labeller", "MOMENTUM_RULE", "MomentumList", "MomentumLog", "MomentumPaper", "MomentumShadow",
           "PROMPT_VERSION", "PaperLog", "PaperReplay", "Pick", "ReleaseLabel", "ResearchRow", "ResearchSheet", "ResearchSource",
           "decode_subject", "exit_code", "header_mismatches", "intel_verdict", "message_text"]
