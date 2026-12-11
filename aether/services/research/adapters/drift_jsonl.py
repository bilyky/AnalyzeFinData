"""``DriftLog`` over ``Data/drift_shadow.jsonl`` (``ledgers.DRIFT_SHADOW_FILE``): one JSON row per earnings-drift
signal the shadow log saw (R&D #107). This adapter is the file's only writer; rows are appended, never rewritten."""
import json
from pathlib import Path

from aether import ledgers

MAX_LINES = 20000


class JsonlDriftLog:
    def __init__(self, path=None):
        self._path = path

    @property
    def path(self) -> Path:
        return Path(self._path or ledgers.DRIFT_SHADOW_FILE)    # read at call time, so a test redirect reaches it

    def read(self) -> list[dict]:
        """Every row, oldest first; [] when the file is missing. A bad line is skipped."""
        if not self.path.exists():
            return []
        out = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            try:
                out.append(json.loads(line))
            except ValueError:
                continue
        return out

    def append(self, rows: list[dict]) -> None:
        if rows:
            ledgers.append_jsonl(self.path, rows, MAX_LINES)
