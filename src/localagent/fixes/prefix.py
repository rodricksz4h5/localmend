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

import difflib
import hashlib
import json
import re
import sys
import threading
from dataclasses import dataclass, field

@dataclass
class _Found:
    s: str
    a: int
    b: int

    def start(self) -> int:
        return self.a

    def end(self) -> int:
        return self.b

    def group(self, _: int = 0) -> str:
        return self.s[self.a:self.b]


class _EnvBlock:
    """OpenCode 1.x's <env> block, found with str.find. A regex with a lazy `.*?` up to
    </env> scans to the end once per repeated opening line when </env> never comes:
    quadratic (security review: 10 s for a 316 KB request)."""
    OPEN = "Here is some useful information about the environment you are running in:\n<env>"

    def search(self, s: str) -> _Found | None:
        i = s.find(self.OPEN)
        if i == -1:
            return None
        j = s.find("</env>", i)
        if j == -1:
            return None
        a = i - 1 if i and s[i - 1] == "\n" else i
        b = j + len("</env>")
        return _Found(s, a, b + 1 if s[b:b + 1] == "\n" else b)


KNOWN_PATTERNS = [
    # OpenCode 1.x
    _EnvBlock(),
    # Hermes Agent: workspace snapshot (root, branch, status, recent commits) ...
    re.compile(r"\nWorkspace \(snapshot at session start[^\n]*\n(?:(?:- |    )[^\n]*\n)*"),
    # ... and the cwd line in its runtime-environment section
    re.compile(r"\nCurrent working directory: [^\n]*\n"),
]

ANCHOR = 120          # chars of surrounding text used to locate a learned region
MAX_REGION_FRAC = 0.2  # a "volatile region" must be a small part of the prompt
MAX_REGIONS = 4
MAX_LEARN_CHARS = 200_000   # learning skipped above these (cost, see _maybe_learn)
MAX_LEARN_LINES = 2_000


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


def _diff_regions(old: str, new: str) -> list[tuple[int, int]]:
    """Changed line spans of `new` (char offsets). Hunks closer than ANCHOR chars
    are merged, so no region's anchor text contains another volatile part."""
    a, b = old.splitlines(keepends=True), new.splitlines(keepends=True)
    offs = [0]
    for line in b:
        offs.append(offs[-1] + len(line))
    spans: list[list[int]] = []
    for tag, _, _, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag == "equal":
            continue
        start, end = offs[j1], offs[j2]
        if spans and start - spans[-1][1] < ANCHOR:
            spans[-1][1] = max(spans[-1][1], end)
        else:
            spans.append([start, end])
    return [(s, e) for s, e in spans if e > s]


class ReuseWatch:
    """Moving parts out of the system prompt only pays if the server can reuse its
    cache from one session to the next. Sometimes it can't: models with
    sliding-window attention (Gemma 3/4, gpt-oss) keep only the last few hundred
    tokens of those layers, so llama.cpp (also inside Ollama) can only go back to a
    few saved checkpoints. Whether one falls inside the shared part depends on the
    app's prompt: Gemma 4 E4B on Ollama reused it under OpenCode, but under Claude
    Code every new session re-read all ~12k tokens, moved or not. There the moved
    note is just one more block in front of the task, and Gemma sometimes answered
    the note instead of doing the task.

    So watch new sessions: if MISSES of them in a row sent a system prompt we had
    already sent before and the server still reused nothing, stop moving."""
    MISSES = 2
    MIN_TOKENS = 1024     # tiny prompts say nothing about the cache

    def __init__(self) -> None:
        self.off = False
        self._sent: set[str] = set()
        self._misses = 0
        self._moved: dict[str, None] = {}   # sessions started with moving (ordered, capped)

    @staticmethod
    def session_key(req: dict, strip=lambda o: o) -> str:
        """The session's first message as the app sent it (stays the same all session)."""
        msgs = req.get("messages") or []
        blob = json.dumps(strip(msgs[0]) if msgs else None, sort_keys=True, default=str)
        return hashlib.sha1(blob.encode()).hexdigest()

    def move(self, key: str, new_session: bool) -> bool:
        """Whether to move parts for this request. A session keeps the layout it
        started with, so turning off never changes a running session's prompt
        (that would cost a full re-read and lose verify's place in it)."""
        if new_session:
            if self.off:
                return False
            self._moved[key] = None
            if len(self._moved) > 256:
                self._moved.pop(next(iter(self._moved)))
            return True
        return not self.off or key in self._moved

    @staticmethod
    def signature(req: dict, strip=lambda o: o) -> str:
        blob = json.dumps([req.get("model"), strip(req.get("system")), strip(req.get("tools"))], sort_keys=True)
        return hashlib.sha1(blob.encode()).hexdigest()

    def seen(self, sig: str, read: int, reused: int | None) -> bool:
        """Record one new session's first answer. True when this turns moving off."""
        if self.off or reused is None:
            return False
        repeat = sig in self._sent
        self._sent.add(sig)
        if not repeat or read + reused < self.MIN_TOKENS:
            return False
        if reused > 0:
            self._misses = 0
            return False
        self._misses += 1
        self.off = self._misses >= self.MISSES
        return self.off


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
        from . import anthropic   # Claude Code's prompt, converted by a proxy such as Free Claude Code
        moved = []
        if anthropic.BILLING.match(system):     # changes every session; a local model has no use for it
            system = system.lstrip().partition("\n")[2].lstrip("\n")
        system, mem = anthropic._move_memory_dir(system)
        moved += mem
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
        # The diff grows with the square of the line count and runs on the event loop: real
        # agent prompts are a few hundred lines, so don't learn from a huge or crafted one.
        if max(len(raw), len(k.last)) > MAX_LEARN_CHARS or max(raw.count("\n"), k.last.count("\n")) > MAX_LEARN_LINES:
            return
        spans = _diff_regions(k.last, raw)
        if not spans or sum(e - s for s, e in spans) > MAX_REGION_FRAC * len(raw):
            return
        for start, end in spans:
            if len(k.regions) >= MAX_REGIONS:
                return
            if start < ANCHOR or len(raw) - end < ANCHOR:
                continue
            before, after = raw[start - ANCHOR:start], raw[end:end + ANCHOR]
            # anchors must be unique, or we could cut the wrong place later
            if raw.count(before) != 1 or raw.count(after) != 1:
                continue
            if any(r.before == before for r in k.regions):
                continue
            k.regions.append(Region(before, after))
            # Say once what will be moved, so nobody's prompt is rewritten silently.
            shown = raw[start:end].strip().replace("\n", " | ")[:100]
            print(f"localagent: prefix learned a changing part of the system prompt; it is moved to the "
                  f"first user message from now on: {shown!r}", file=sys.stderr, flush=True)

    def stabilize(self, req: dict, system: str, part: int = 0) -> tuple[str, list[str]]:
        """The system text with its volatile regions cut out, and the cut-out chunks.
        `part` tells apart several system texts of one request (Anthropic system blocks);
        each is learned on its own."""
        with self._lock:
            k = self._keys.setdefault(self._key(req) + f":{part}", _Key())
            new_sys, moved = self._extract_known(system)
            # Learn only for agents (requests with tools). In a tool-less chat app the
            # part of the system prompt that changes is often a real instruction (a
            # persona, a rule section picked per message) that must stay a system prompt.
            if self.learn and req.get("tools"):
                # learn on the prompt as it looks after known patterns are removed
                self._maybe_learn(k, new_sys)
                k.last = new_sys
                new_sys, more = self._extract_learned(new_sys, k.regions)
                moved += more
        return new_sys, moved

    def apply(self, req: dict) -> list[str]:
        """Mutate `req` in place. Returns the moved text chunks (empty if nothing changed;
        a placeholder if a line was only dropped, e.g. Claude Code's billing line)."""
        msgs = req.get("messages") or []
        if not msgs or msgs[0].get("role") != "system":
            return []
        system = _text(msgs[0].get("content"))
        if system is None:
            return []
        first_user = next((m for m in msgs[1:] if m.get("role") == "user"), None)
        if first_user is None:
            return []
        new_sys, moved = self.stabilize(req, system)
        if not moved:
            if new_sys == system:
                return []
            msgs[0]["content"] = new_sys       # something was only dropped, nothing to move
            return ["(billing line dropped)"]
        msgs[0]["content"] = new_sys
        note = "\n\n".join(moved)
        c = first_user.get("content")
        if isinstance(c, str):
            first_user["content"] = note + "\n\n" + c
        elif isinstance(c, list):
            first_user["content"] = [{"type": "text", "text": note}] + c
        return moved
