"""``PaperLog`` over ``Data/momentum_paper.jsonl`` (``ledgers.MOMENTUM_PAPER_FILE``), one JSON row per bar day.
This adapter is the file's only writer; rows are appended, never rewritten."""
import json
from pathlib import Path

from aether import ledgers


class JsonlPaperLog:
    def __init__(self, path):
        self.path = Path(path)

    def read(self) -> list[dict]:
        """Every row, oldest first; [] when the file is missing or unreadable."""
        try:
            with open(self.path, encoding="utf-8") as f:
                return [json.loads(x) for x in f if x.strip()]
        except (OSError, ValueError):
            return []

    def append(self, rows: list[dict]) -> None:
        if rows:
            ledgers.append_jsonl(self.path, rows)
