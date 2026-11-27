"""Append-only JSONL trace of every exchange (opt-in)."""
from __future__ import annotations

import json
import os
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
        with self._lock:
            # A new trace is readable by its owner only (full prompts, code, answers).
            # On Windows the mode is ignored; the file gets the folder's access rights.
            fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
            with open(fd, "a", encoding="utf-8") as f:
                f.write(line + "\n")
