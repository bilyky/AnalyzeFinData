"""``LabelStore`` over ``Data/earnings_8k_labels.jsonl`` (``ledgers.EARNINGS_8K_LABELS_FILE``), one JSON
row per report. This adapter is the file's only writer; rows are appended, never rewritten."""
import json
from pathlib import Path

from aether import ledgers
from aether.services.research.domain.earnings import LabelRecord


class JsonlLabelStore:
    def __init__(self, path):
        self.path = Path(path)

    def read(self) -> list[LabelRecord]:
        """Every row, oldest first; [] when the file is missing or unreadable (as #329 read it)."""
        try:
            with open(self.path, encoding="utf-8") as f:
                return [LabelRecord.from_dict(json.loads(x)) for x in f if x.strip()]
        except (OSError, ValueError):
            return []

    def append(self, record: LabelRecord) -> None:
        ledgers.append_jsonl(self.path, [record.to_dict()])
