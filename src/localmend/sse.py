"""Minimal helpers for OpenAI-style chat completion responses (streamed or not)."""
from __future__ import annotations

import json
from dataclasses import dataclass, field


@dataclass
class Summary:
    content: str = ""
    reasoning: str = ""
    tool_calls: dict[int, dict] = field(default_factory=dict)
    finish: str | None = None
    usage: dict | None = None
    timings: dict | None = None

    @property
    def is_final_answer(self) -> bool:
        return self.finish == "stop" and not self.tool_calls


def summarize(raw: bytes | str) -> Summary:
    text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw
    s = Summary()
    # A plain JSON reply starts with "{"; its content may itself contain "data:" (YAML, docs).
    if text.lstrip().startswith("{") or "data:" not in text:
        try:
            j = json.loads(text)
        except ValueError:
            return s
        ch = (j.get("choices") or [{}])[0]
        m = ch.get("message") or {}
        s.content = m.get("content") or ""
        s.reasoning = m.get("reasoning_content") or m.get("reasoning") or ""
        for i, c in enumerate(m.get("tool_calls") or []):
            f = c.get("function") or {}
            s.tool_calls[i] = {"name": f.get("name", ""), "arguments": f.get("arguments", "")}
        s.finish, s.usage, s.timings = ch.get("finish_reason"), j.get("usage"), j.get("timings")
        return s
    for line in text.splitlines():
        if not line.startswith("data:"):
            continue
        payload = line[5:].strip()
        if payload == "[DONE]":
            continue
        try:
            j = json.loads(payload)
        except ValueError:
            continue
        s.usage = j.get("usage") or s.usage
        s.timings = j.get("timings") or s.timings
        for ch in j.get("choices") or []:
            d = ch.get("delta") or {}
            s.content += d.get("content") or ""
            s.reasoning += d.get("reasoning_content") or d.get("reasoning") or ""
            for c in d.get("tool_calls") or []:
                slot = s.tool_calls.setdefault(c.get("index", 0), {"name": "", "arguments": ""})
                f = c.get("function") or {}
                slot["name"] += f.get("name") or ""
                slot["arguments"] += f.get("arguments") or ""
            s.finish = ch.get("finish_reason") or s.finish
    return s
