"""Side-call guard: keep a harness's housekeeping requests cheap.

Harnesses send small side requests next to the real work, e.g. OpenCode asks
the model for a thread title on every session. A thinking model (Qwen3.x)
reasons for thousands of tokens before writing five words, and on one local
GPU that request competes with the agent's real request. Measured on a laptop
iGPU: 100-800 s per title with thinking, 14 s without.

For recognised side calls (no tools + known system prompt) we turn thinking
off and cap the output length. Real agent turns are never touched.
"""
from __future__ import annotations

import re

from ..upstream import LLAMACPP, OLLAMA, thinking_off

# (name, pattern on the system prompt, max_tokens cap; None = keep the app's own limit)
SIDE_CALLS = [
    ("title", re.compile(r"\byou are a title generator\b", re.I), 64),
    ("title", re.compile(r"^\s*generate a (short|brief|concise)[^.\n]{0,40}\btitle\b", re.I), 64),
    # Odysseus: extracts facts about the user after each exchange. Its answer is a
    # JSON list that can be long, so only thinking is turned off.
    ("memory", re.compile(r"\byou are a memory extraction assistant\b", re.I), None),
    # Aider (on by default): a commit message after every edit. With thinking on, a small
    # model can think for many minutes about one line; Aider then times out and retries.
    ("commit", re.compile(r"\bgenerates? concise,? one-line git commit messages?\b"
                          r"|^\s*generate a (short|brief|concise|one-line)[^.\n]{0,40}\bcommit message\b", re.I), 100),
]


def _system_text(req: dict) -> str:
    for m in req.get("messages") or []:
        if m.get("role") == "system":
            c = m.get("content")
            if isinstance(c, list):
                c = "".join(p.get("text", "") for p in c if isinstance(p, dict))
            return c or ""
    return ""


# Generic title request: harnesses reword these between versions (OpenCode 1.x
# "You are a title generator", 2.x "You name conversations ... Reply with a title"),
# so also match any short tool-less system prompt that talks about a title early on.
# "title" must be what the model is asked to produce, not any mention of the word
# (Odysseus' memory prompt lists "job title" as an example of a fact).
GENERIC_TITLE = re.compile(
    r"\b(generate|create|write|reply with|respond with|output|return|give|suggest|provide|produce)\b"
    r"[^.\n]{0,40}\btitles?\b|\btitles? (for|of) (this|the|a) (conversation|chat|thread|session)\b", re.I)
GENERIC_MAX_SYSTEM = 4000
GENERIC_HEAD = 600


def classify(req: dict) -> tuple[str, int] | None:
    if req.get("tools"):
        return None
    sys_text = _system_text(req)
    for name, pat, cap in SIDE_CALLS:
        if pat.search(sys_text):
            return name, cap
    if 0 < len(sys_text) <= GENERIC_MAX_SYSTEM and GENERIC_TITLE.search(sys_text[:GENERIC_HEAD]):
        return "title", 64
    return None


def apply(req: dict, server: str = "other") -> str | None:
    """Mutates req for a recognised side call; returns its kind or None."""
    hit = classify(req)
    if not hit:
        return None
    name, cap = hit
    thinking_off(req, server)
    # Cap the length only where we know the no-thinking switch works: if a server
    # ignores it, the whole cap goes to reasoning and the title comes back empty.
    if cap is None or server not in (LLAMACPP, OLLAMA):
        return name
    for k in ("max_tokens", "max_completion_tokens"):
        if k in req:
            try:
                req[k] = min(int(req[k] or cap), cap)
            except (TypeError, ValueError):   # the app sent something odd: use the cap
                req[k] = cap
    if "max_tokens" not in req and "max_completion_tokens" not in req:
        req["max_tokens"] = cap
    return name


def honour_think_flag(req: dict, server: str = "other") -> bool:
    """The app asked for no thinking with Ollama's native `think: false`, which
    Ollama's OpenAI-style endpoint ignores (and llama.cpp doesn't know). Send the
    switch the server does understand. Only acts on an explicit false."""
    if req.get("think") is not False:
        return False
    thinking_off(req, server)
    return True
