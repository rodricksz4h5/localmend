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

# (name, pattern on the system prompt, max_tokens cap)
SIDE_CALLS = [
    ("title", re.compile(r"\byou are a title generator\b", re.I), 64),
    ("title", re.compile(r"^\s*generate a (short|brief|concise)[^.\n]{0,40}\btitle\b", re.I), 64),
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
GENERIC_TITLE = re.compile(r"\btitles?\b", re.I)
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


def apply(req: dict) -> str | None:
    """Mutates req for a recognised side call; returns its kind or None."""
    hit = classify(req)
    if not hit:
        return None
    name, cap = hit
    kw = dict(req.get("chat_template_kwargs") or {})
    kw["enable_thinking"] = False
    req["chat_template_kwargs"] = kw
    for k in ("max_tokens", "max_completion_tokens"):
        if k in req:
            req[k] = min(int(req[k] or cap), cap)
    if "max_tokens" not in req and "max_completion_tokens" not in req:
        req["max_tokens"] = cap
    return name
