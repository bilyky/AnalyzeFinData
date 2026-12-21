"""CatalogStore on files: Data/<name>_<day>.json snapshots + the append-only log (catalog and per-stock fit).

This adapter is the only writer of both (one writer per store)."""
from __future__ import annotations

import json
from pathlib import Path

from aether import ledgers

MAX_LOG_LINES = 200_000


class FileCatalogStore:
    def __init__(self, data_dir, log_path=None, name: str = "elliott_catalog", log_attr: str = "ELLIOTT_CATALOG_LOG_FILE"):
        self.data_dir = Path(data_dir)
        self.log_path = log_path
        self.name = name
        self.log_attr = log_attr            # the ledgers constant, read at call time (test redirect applies)

    def save(self, day: str, snapshot: dict) -> str:
        p = self.data_dir / f"{self.name}_{day}.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(p.name + ".tmp")
        tmp.write_text(json.dumps(snapshot, indent=1, default=str), encoding="utf-8")
        tmp.replace(p)
        return str(p)

    def append_log(self, rows: list[dict]) -> None:
        if rows:
            ledgers.append_jsonl(Path(self.log_path or getattr(ledgers, self.log_attr)), rows, MAX_LOG_LINES)
