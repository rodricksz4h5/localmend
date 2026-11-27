"""OpenAI Responses API (`/v1/responses`, used by Codex CLI): read requests and answers
in the same shapes as chat completions, so `doctor` and the log line work on them.
Requests are passed through unchanged; nothing here edits them."""
from __future__ import annotations

import json

from .sse import Summary


def _text(content) -> str:
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    return "".join(p["text"] for p in content if isinstance(p, dict) and isinstance(p.get("text"), str))


def to_chat(req: dict) -> dict:
    """A Responses request as a chat completions request: `instructions` becomes the system
    message, input items become messages, function and custom tool calls become tool_calls."""
    msgs: list[dict] = []
    if req.get("instructions"):
        msgs.append({"role": "system", "content": req["instructions"]})
    items = req.get("input")
    if isinstance(items, str):
        items = [{"type": "message", "role": "user", "content": items}]
    for it in items or []:
        if not isinstance(it, dict):
            continue
        kind = it.get("type") or ("message" if "role" in it else "")
        if kind == "message":
            role = it.get("role") or "user"
            msgs.append({"role": "system" if role == "developer" else role, "content": _text(it.get("content"))})
        elif kind in ("function_call", "custom_tool_call", "local_shell_call"):
            name = it.get("name") or ("shell" if kind == "local_shell_call" else "")
            args = it.get("arguments") if kind == "function_call" else it.get("input") or it.get("action")
            if not isinstance(args, str):
                args = json.dumps(args or {})
            call = {"id": it.get("call_id") or "", "type": "function", "function": {"name": name, "arguments": args}}
            if msgs and msgs[-1]["role"] == "assistant" and msgs[-1].get("tool_calls") is not None:
                msgs[-1]["tool_calls"].append(call)
            else:
                msgs.append({"role": "assistant", "content": "", "tool_calls": [call]})
        elif kind.endswith("_call_output"):
            out = it.get("output")
            msgs.append({"role": "tool", "tool_call_id": it.get("call_id") or "",
                         "content": out if isinstance(out, str) else json.dumps(out)})
    tools = [{"type": "function", "function": {"name": t.get("name") or t.get("type") or ""}}
             for t in req.get("tools") or [] if isinstance(t, dict)]
    out = {"messages": msgs}
    if tools:
        out["tools"] = tools
    return out


def _from_response(resp, s: Summary) -> None:
    if not isinstance(resp, dict):
        return
    output = resp.get("output")
    for item in output if isinstance(output, list) else []:
        if not isinstance(item, dict):
            continue
        kind = item.get("type")
        if kind == "message":
            s.content += _text(item.get("content"))
        elif kind == "reasoning":
            s.reasoning += _text(item.get("content")) or _text(item.get("summary"))
        elif kind in ("function_call", "custom_tool_call", "local_shell_call"):
            args = item.get("arguments") if kind == "function_call" else item.get("input") or item.get("action")
            s.tool_calls[len(s.tool_calls)] = {
                "name": item.get("name") or ("shell" if kind == "local_shell_call" else ""),
                "arguments": args if isinstance(args, str) else json.dumps(args or {})}
    s.usage = resp.get("usage") if isinstance(resp.get("usage"), dict) else s.usage
    if resp.get("status") == "completed":
        s.finish = "tool_calls" if s.tool_calls else "stop"
    elif resp.get("status"):
        s.finish = resp["status"]


def summarize(raw: bytes | str) -> Summary:
    """The answer from a streamed (SSE) or plain JSON Responses reply."""
    text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw
    s = Summary()
    if text.lstrip().startswith("{"):
        try:
            j = json.loads(text)
        except ValueError:
            return s
        _from_response(j, s)
        s.timings = j.get("timings") if isinstance(j, dict) and isinstance(j.get("timings"), dict) else None
        return s
    done = False
    for line in text.splitlines():
        if not line.startswith("data:"):
            continue
        try:
            j = json.loads(line[5:].strip())
        except ValueError:
            continue
        if not isinstance(j, dict):
            continue
        kind = j.get("type", "")
        if kind in ("response.completed", "response.incomplete", "response.failed"):
            s.content, s.reasoning, s.tool_calls = "", "", {}
            _from_response(j.get("response") or {}, s)
            resp = j.get("response") if isinstance(j.get("response"), dict) else {}
            t = j.get("timings") or resp.get("timings")
            s.timings = t if isinstance(t, dict) else s.timings
            done = True
        elif not done and kind == "response.output_text.delta":
            s.content += j["delta"] if isinstance(j.get("delta"), str) else ""
        elif not done and kind in ("response.reasoning_text.delta", "response.reasoning_summary_text.delta"):
            s.reasoning += j["delta"] if isinstance(j.get("delta"), str) else ""
    return s


# --- sysmerge for Responses requests -------------------------------------------------
# Codex sends `instructions` (the system prompt) and then a "developer" message as the first
# input item, so a strict chat template (Qwen3.x) sees two system messages and refuses every
# request. Same fix as fixes/sysmerge.py, in this request shape.

SYSTEM_ROLES = ("system", "developer")


def _is_sys(it) -> bool:
    return isinstance(it, dict) and (it.get("type") in (None, "message")) and it.get("role") in SYSTEM_ROLES


def mid_system(req: dict) -> list[int]:
    """Indexes of input items that the server would render as a second (or later) system message."""
    items = req.get("input")
    if not isinstance(items, list):
        return []
    lead = 0 if req.get("instructions") else 1   # without instructions, one leading item may stay
    idx = [j for j, it in enumerate(items) if _is_sys(it)]
    if lead and idx and idx[0] == 0:
        idx = idx[1:]
    return idx


def _note(it: dict) -> str:
    return "<system-reminder>\n" + _text(it.get("content")).strip("\n") + "\n</system-reminder>"


def _add_text(it: dict, text: str, before: bool = False) -> dict:
    it = dict(it)
    c = it.get("content")
    part = {"type": "input_text", "text": text}
    if isinstance(c, list):
        it["content"] = [part, *c] if before else [*c, part]
    else:
        c = c or ""
        it["content"] = (text + "\n\n" + c) if before else (c + "\n\n" + text if c else text)
    return it


def merge(req: dict) -> bool:
    """Mutates req: leading system/developer items join the instructions (still the prefix);
    later ones become notes in the neighbouring user message, keeping their place."""
    if not mid_system(req):
        return False
    items = list(req["input"])
    lead: list[str] = []
    while items and _is_sys(items[0]):
        lead.append(_text(items.pop(0).get("content")))
    if lead:
        req["instructions"] = "\n\n".join(t for t in [req.get("instructions") or "", *lead] if t)
    out: list = []
    pending: list[str] = []
    for it in items:
        if _is_sys(it):
            if out and isinstance(out[-1], dict) and out[-1].get("role") == "user":
                out[-1] = _add_text(out[-1], _note(it))
            else:
                pending.append(_note(it))
            continue
        if pending and isinstance(it, dict) and it.get("role") == "user":
            it = _add_text(it, "\n\n".join(pending), before=True)
            pending = []
        out.append(it)
    if pending:
        out.append({"type": "message", "role": "user",
                    "content": [{"type": "input_text", "text": "\n\n".join(pending)}]})
    req["input"] = out
    return True
