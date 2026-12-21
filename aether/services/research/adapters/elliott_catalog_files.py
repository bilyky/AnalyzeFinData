"""CatalogStore on files: Data/elliott_catalog_<day>.json snapshots + the append-only log.

This adapter is the only writer of both (one writer per store)."""
from __future__ import annotations

import json
from pathlib import Path

from aether import ledgers

MAX_LOG_LINES = 200_000


class FileCatalogStore:
    def __init__(self, data_dir, log_path=None):
        self.data_dir = Path(data_dir)
        self.log_path = log_path

    def save(self, day: str, snapshot: dict) -> str:
        p = self.data_dir / f"elliott_catalog_{day}.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(p.name + ".tmp")
        tmp.write_text(json.dumps(snapshot, indent=1, default=str), encoding="utf-8")
        tmp.replace(p)
        return str(p)

    def append_log(self, rows: list[dict]) -> None:
        if rows:
            ledgers.append_jsonl(Path(self.log_path or ledgers.ELLIOTT_CATALOG_LOG_FILE), rows, MAX_LOG_LINES)
