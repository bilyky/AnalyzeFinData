"""``MomentumLog`` over ``Data/momentum_shadow.jsonl`` (``ledgers.MOMENTUM_SHADOW_FILE``), one JSON row per month.
This adapter is the file's only writer; rows are appended, never rewritten."""
import json
from pathlib import Path

from aether import ledgers
from aether.services.research.domain.momentum import MomentumList


class JsonlMomentumLog:
    def __init__(self, path):
        self.path = Path(path)

    def read(self) -> list[MomentumList]:
        """Every row, oldest first; [] when the file is missing or unreadable."""
        try:
            with open(self.path, encoding="utf-8") as f:
                return [MomentumList.from_dict(json.loads(x)) for x in f if x.strip()]
        except (OSError, ValueError, KeyError):
            return []

    def append(self, entry: MomentumList) -> None:
        ledgers.append_jsonl(self.path, [entry.to_dict()])
