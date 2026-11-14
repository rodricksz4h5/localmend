"""Verify guard.

Small models edit a file and immediately claim "Done/Fixed", without running
anything. When that happens, the proxy holds the final answer and asks the model
once to actually run a check. The harness only sees the second answer.

The decision is made from the request's own message history (stateless):
"the last file-editing tool call has no command-running tool call after it".
"""
from __future__ import annotations

import re

EDIT_RE = re.compile(r"(^|_)(edit|write|patch|multiedit|apply_patch|str_replace|create_file|replace|insert)($|_)", re.I)
RUN_RE = re.compile(r"(^|_)(bash|shell|terminal|exec|execute|run|run_command|command|powershell)($|_)", re.I)

NUDGE = (
    "Before you finish: you changed files but have not run anything since. "
    "Verify the change now by actually running it with your command tool "
    "(run the relevant tests, or a short script that exercises the changed code). "
    "If the check fails, fix the code. Only then give your final answer."
)


def is_edit(name: str) -> bool:
    return bool(EDIT_RE.search(name or ""))


def is_run(name: str) -> bool:
    return bool(RUN_RE.search(name or ""))


def unverified_edit(messages: list[dict]) -> bool:
    state = None
    for m in messages:
        if m.get("role") != "assistant":
            continue
        for c in m.get("tool_calls") or []:
            name = (c.get("function") or {}).get("name", "")
            if is_edit(name):
                state = "edited"
            elif is_run(name) and state == "edited":
                state = "verified"
    return state == "edited"


def has_run_tool(tools: list[dict] | None) -> bool:
    return any(is_run((t.get("function") or {}).get("name", "")) for t in tools or [])


def should_arm(req: dict) -> bool:
    """Arm the guard for this request: the harness offers a run tool, and the
    history shows an edit with no run after it."""
    return bool(req.get("tools")) and has_run_tool(req.get("tools")) and unverified_edit(req.get("messages") or [])


def nudged(req: dict, held_answer: str) -> dict:
    out = dict(req)
    out["messages"] = list(req.get("messages") or []) + [
        {"role": "assistant", "content": held_answer},
        {"role": "user", "content": NUDGE},
    ]
    return out
