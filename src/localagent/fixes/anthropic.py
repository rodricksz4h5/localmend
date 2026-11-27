"""Fixes for Anthropic Messages API requests (Claude Code).

Claude Code starts its system prompt with a billing line for Anthropic's servers:
    x-anthropic-billing-header: cc_version=2.1.330.b54; cc_entrypoint=sdk-cli;
The part after the version changes with every new session. It is the very first
thing in the prompt, so a local server re-reads the whole prompt (~13k tokens,
~3 min on a laptop iGPU) at the start of every session. A local model has no use
for it. (Claude Code's own switch: CLAUDE_CODE_ATTRIBUTION_HEADER=0.)

Further down, the system prompt names the memory folder of the current project
("You have a persistent file-based memory at `C:/.../projects/<project>/memory/`").
It differs per project, so switching projects re-reads everything after it, tool
definitions included. The folder is moved into the first user message, like other
changing parts the prefix fix finds (see prefix.py), so the system prompt stays the same.
"""
from __future__ import annotations

import json
import re

BILLING = re.compile(r"^\s*x-anthropic-billing-header:", re.I)
MEMORY_DIR = re.compile(r"(persistent file-based memory at )`([^`\n]+)`")
MEMORY_REF = 'the folder given as "Memory directory" in the first user message'


def drop_billing_header(req: dict) -> bool:
    """Mutates req. Returns True if the billing line was removed."""
    system = req.get("system")
    if isinstance(system, list):
        kept = [b for b in system if not (isinstance(b, dict) and BILLING.match(b.get("text") or ""))]
        if len(kept) != len(system):
            req["system"] = kept
            return True
    elif isinstance(system, str) and BILLING.match(system):
        first, _, rest = system.lstrip().partition("\n")
        req["system"] = rest.lstrip("\n")
        return True
    return False


def _move_memory_dir(text: str) -> tuple[str, list[str]]:
    m = MEMORY_DIR.search(text)
    if not m:
        return text, []
    return text[:m.start()] + m.group(1) + MEMORY_REF + text[m.end():], [f"Memory directory: `{m.group(2)}`"]


def _prepend_note(msg: dict, note: str) -> None:
    c = msg.get("content")
    if isinstance(c, list):
        # tool results, if any, must stay first in a user message
        i = 0
        while i < len(c) and isinstance(c[i], dict) and c[i].get("type") == "tool_result":
            i += 1
        msg["content"] = c[:i] + [{"type": "text", "text": note}] + c[i:]
    else:
        msg["content"] = note + ("\n\n" + c if c else "")


def stabilize(req: dict, stabilizer, move: bool = True) -> bool:
    """Mutates req: drops the billing line, and moves the parts of the system prompt
    that change between sessions (memory folder, and whatever `stabilizer` learned)
    into the first user message. With move=False only the billing line goes (the
    server can't reuse its cache across sessions, see prefix.ReuseWatch).
    Returns True if anything changed."""
    changed = drop_billing_header(req)
    msgs = req.get("messages") or []
    if not move or not msgs or msgs[0].get("role") != "user":
        return changed
    system = req.get("system")
    texts = [system] if isinstance(system, str) else [
        b.get("text") if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str) else None
        for b in system or []]
    moved: list[str] = []
    out = []
    for part, t in enumerate(texts):
        if t is None:
            out.append(None)
            continue
        t, m1 = _move_memory_dir(t)
        t, m2 = stabilizer.stabilize(req, t, part)
        out.append(t)
        moved += m1 + m2
    if not moved:
        return changed
    if isinstance(system, str):
        req["system"] = out[0]
    else:
        req["system"] = [dict(b, text=t) if t is not None else b for b, t in zip(system, out)]
    first = dict(msgs[0])
    _prepend_note(first, "<system-reminder>\n" + "\n\n".join(moved) + "\n</system-reminder>")
    req["messages"] = [first] + list(msgs[1:])
    return True


def usage(raw: bytes | str) -> dict:
    """Token counts from an Anthropic response, streamed or not (later events win)."""
    text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw
    out: dict = {}
    for line in text.splitlines() if "data:" in text else [text]:
        payload = line[5:].strip() if line.startswith("data:") else line.strip()
        try:
            j = json.loads(payload)
        except ValueError:
            continue
        if not isinstance(j, dict):
            continue
        u = j.get("usage") or (j.get("message") or {}).get("usage") or {}
        out.update({k: v for k, v in u.items() if isinstance(v, int)})
    return out


def text_of(raw: bytes | str) -> tuple[str, list[str], str | None]:
    """(answer text, tool names called, stop reason) of an Anthropic response."""
    text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw
    out, tools, stop = "", [], None
    for line in text.splitlines() if "data:" in text else [text]:
        payload = line[5:].strip() if line.startswith("data:") else line.strip()
        try:
            j = json.loads(payload)
        except ValueError:
            continue
        if not isinstance(j, dict):
            continue
        if j.get("type") == "content_block_start" and (j.get("content_block") or {}).get("type") == "tool_use":
            tools.append(j["content_block"].get("name", ""))
        d = j.get("delta") or {}
        out += d.get("text") or ""
        stop = d.get("stop_reason") or stop
        for b in j.get("content") or []:            # non-streamed reply
            if b.get("type") == "text":
                out += b.get("text", "")
            elif b.get("type") == "tool_use":
                tools.append(b.get("name", ""))
        stop = j.get("stop_reason") or stop
    return out, tools, stop
