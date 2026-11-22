"""System-message guard: make apps that send system messages mid-conversation work
with strict chat templates.

Agents add system (or "developer") messages after the conversation has started:
Claude Code puts its environment block after the first user message, Codex and
others inject notes later on. Many chat templates (Qwen3.x and others) allow one
system message, first, and fail every such request ("System message must be at
the beginning"), so the app does not work at all.

The fix is applied only after the server has rejected a request for this reason
(then remembered per model): each later system message becomes a note inside the
user message before it (or after it, if there is none), so its position in the
conversation, and with it the server's prompt cache, stays the same.
Works on OpenAI chat completions and Anthropic messages requests.
"""
from __future__ import annotations

import re

REJECTED = re.compile(r"system message must be at the beginning|system message.{0,40}(only|must).{0,40}first", re.I)
SYSTEM_ROLES = ("system", "developer")


def _text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(p.get("text", "") for p in content if isinstance(p, dict) and p.get("type") in ("text", None))
    return ""


def _note(content) -> str:
    return "<system-reminder>\n" + _text(content).strip("\n") + "\n</system-reminder>"


def _append(msg: dict, text: str, before: bool = False) -> None:
    c = msg.get("content")
    if isinstance(c, list):
        # Always after: Anthropic-style user messages must start with their tool results.
        msg["content"] = c + [{"type": "text", "text": text}]
    else:
        c = c or ""
        msg["content"] = (text + "\n\n" + c) if before else (c + "\n\n" + text if c else text)


def mid_system(req: dict) -> list[int]:
    """Indexes of system messages that come after the leading system block."""
    msgs = req.get("messages") or []
    i = 0
    while i < len(msgs) and msgs[i].get("role") in SYSTEM_ROLES:
        i += 1
    lead = 1 if i else 0   # one leading system message is fine; more are merged too
    return [j for j, m in enumerate(msgs) if m.get("role") in SYSTEM_ROLES and j >= lead]


def merge(req: dict) -> bool:
    """Mutates req. Returns True if anything changed."""
    msgs = list(req.get("messages") or [])
    idx = mid_system(req)
    if not idx:
        return False
    # Extra system messages at the very start join the first one (still the prefix).
    while len(msgs) > 1 and msgs[1].get("role") in SYSTEM_ROLES and msgs[0].get("role") in SYSTEM_ROLES:
        first = dict(msgs[0])
        first["content"] = _text(first.get("content")) + "\n\n" + _text(msgs[1].get("content"))
        msgs[0:2] = [first]
    out: list[dict] = []
    pending: list[str] = []          # notes waiting for the next user message
    for j, m in enumerate(msgs):
        if j > 0 and m.get("role") in SYSTEM_ROLES:
            prev = out[-1] if out else None
            if prev is not None and prev.get("role") == "user":
                prev = dict(prev)
                _append(prev, _note(m.get("content")))
                out[-1] = prev
            else:
                pending.append(_note(m.get("content")))
            continue
        if pending and m.get("role") == "user":
            m = dict(m)
            _append(m, "\n\n".join(pending), before=True)
            pending = []
        out.append(m)
    if pending:                       # nothing after it: a user turn of its own
        out.append({"role": "user", "content": "\n\n".join(pending)})
    req["messages"] = out
    return True
