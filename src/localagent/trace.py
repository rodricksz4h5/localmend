"""Append-only JSONL trace of every exchange (opt-in)."""
from __future__ import annotations

import json
import threading


class Trace:
    def __init__(self, path: str | None):
        self.path = path
        self._lock = threading.Lock()

    @property
    def enabled(self) -> bool:
        return bool(self.path)

    def write(self, rec: dict) -> None:
        if not self.path:
            return
        line = json.dumps(rec, ensure_ascii=False)
        with self._lock, open(self.path, "a", encoding="utf-8") as f:
            f.write(line + "\n")
