"""Fixes for Anthropic Messages API requests (Claude Code).

Claude Code starts its system prompt with a billing line for Anthropic's servers:
    x-anthropic-billing-header: cc_version=2.1.330.b54; cc_entrypoint=sdk-cli;
The part after the version changes with every new session. It is the very first
thing in the prompt, so a local server re-reads the whole prompt (~13k tokens,
~3 min on a laptop iGPU) at the start of every session. A local model has no use
for it. (Claude Code's own switch: CLAUDE_CODE_ATTRIBUTION_HEADER=0.)
"""
from __future__ import annotations

import json
import re

BILLING = re.compile(r"^\s*x-anthropic-billing-header:", re.I)


def drop_billing_header(req: dict) -> bool:
    """Mutates req. Returns True if the billing line was removed."""
    system = req.get("system")
    if isinstance(system, list):
        kept = [b for b in system if not (isinstance(b, dict) and BILLING.match(b.get("text") or ""))]
        if len(kept) != len(system):
            req["system"] = kept
            return True
    elif isinstance(system, str) and BILLING.match(system):
        first, _, rest = system.partition("\n")
        req["system"] = rest.lstrip("\n")
        return True
    return False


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
