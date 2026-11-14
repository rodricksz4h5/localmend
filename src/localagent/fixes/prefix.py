"""Prefix stabilizer.

Local servers (llama.cpp, Ollama) can only skip re-reading the part of a prompt
that is byte-identical to what they already processed. Agent harnesses put a few
volatile lines (working directory, date, git status) in the middle of a large,
otherwise constant system prompt, so every new session re-reads ~10k+ tokens.
On hybrid/recurrent models even the identical part before the change is lost.

This fix moves volatile regions out of the system prompt into the first user
message, so system prompt + tool definitions stay identical across sessions.

Volatile regions are found two ways:
  * known patterns for popular harnesses (works from the first session), and
  * automatic learning: when a new system prompt differs from the previous one
    (same tool set) in one small region, that region is remembered by its
    surrounding text and moved from then on.
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
from dataclasses import dataclass, field

KNOWN_PATTERNS = [
    # OpenCode
    re.compile(r"\n?Here is some useful information about the environment you are running in:\n<env>.*?</env>\n?", re.S),
]

ANCHOR = 120          # chars of surrounding text used to locate a learned region
MAX_REGION_FRAC = 0.2  # a "volatile region" must be a small part of the prompt
MAX_REGIONS = 4


@dataclass
class Region:
    before: str  # text right before the region
    after: str   # text right after the region


@dataclass
class _Key:
    last: str | None = None
    regions: list[Region] = field(default_factory=list)


def _text(content) -> str | None:
    return content if isinstance(content, str) else None


def _line_bounds(s: str, start: int, end: int) -> tuple[int, int]:
    start = s.rfind("\n", 0, start) + 1
    nl = s.find("\n", end)
    end = len(s) if nl == -1 else nl + 1
    return start, end


def _diff_region(old: str, new: str) -> tuple[int, int] | None:
    """Smallest line-aligned span of `new` outside the common prefix/suffix."""
    n = min(len(old), len(new))
    p = 0
    while p < n and old[p] == new[p]:
        p += 1
    s = 0
    while s < n - p and old[-1 - s] == new[-1 - s]:
        s += 1
    start, end = _line_bounds(new, p, len(new) - s)
    if end <= start:
        return None
    return start, end


class PrefixStabilizer:
    def __init__(self, learn: bool = True):
        self.learn = learn
        self._keys: dict[str, _Key] = {}
        self._lock = threading.Lock()

    @staticmethod
    def _key(req: dict) -> str:
        blob = json.dumps([req.get("model"), req.get("tools")], sort_keys=True)
        return hashlib.sha1(blob.encode()).hexdigest()

    def _extract_known(self, system: str) -> tuple[str, list[str]]:
        moved = []
        for pat in KNOWN_PATTERNS:
            m = pat.search(system)
            if m:
                moved.append(m.group(0).strip("\n"))
                system = system[: m.start()] + "\n" + system[m.end():]
        return system, moved

    def _extract_learned(self, system: str, regions: list[Region]) -> tuple[str, list[str]]:
        moved = []
        for r in regions:
            i = system.find(r.before)
            if i == -1:
                continue
            start = i + len(r.before)
            j = system.find(r.after, start)
            if j == -1 or (j - start) > MAX_REGION_FRAC * len(system):
                continue
            chunk = system[start:j]
            if chunk.strip():
                moved.append(chunk.strip("\n"))
            system = system[:start] + system[j:]
        return system, moved

    def _maybe_learn(self, k: _Key, raw: str) -> None:
        if k.last is None or k.last == raw or len(k.regions) >= MAX_REGIONS:
            return
        span = _diff_region(k.last, raw)
        if not span:
            return
        start, end = span
        if (end - start) > MAX_REGION_FRAC * len(raw) or start < ANCHOR or len(raw) - end < ANCHOR:
            return
        before, after = raw[start - ANCHOR:start], raw[end:end + ANCHOR]
        # anchors must be unique, or we could cut the wrong place later
        if raw.count(before) != 1 or raw.count(after) != 1:
            return
        k.regions.append(Region(before, after))

    def apply(self, req: dict) -> list[str]:
        """Mutate `req` in place. Returns the moved text chunks (empty if nothing moved)."""
        msgs = req.get("messages") or []
        if not msgs or msgs[0].get("role") != "system":
            return []
        system = _text(msgs[0].get("content"))
        if system is None:
            return []
        first_user = next((m for m in msgs[1:] if m.get("role") == "user"), None)
        if first_user is None:
            return []
        with self._lock:
            k = self._keys.setdefault(self._key(req), _Key())
            new_sys, moved = self._extract_known(system)
            if self.learn:
                # learn on the prompt as it looks after known patterns are removed
                self._maybe_learn(k, new_sys)
                k.last = new_sys
                new_sys, more = self._extract_learned(new_sys, k.regions)
                moved += more
        if not moved:
            return []
        msgs[0]["content"] = new_sys
        note = "\n\n".join(moved)
        c = first_user.get("content")
        if isinstance(c, str):
            first_user["content"] = note + "\n\n" + c
        elif isinstance(c, list):
            first_user["content"] = [{"type": "text", "text": note}] + c
        return moved
