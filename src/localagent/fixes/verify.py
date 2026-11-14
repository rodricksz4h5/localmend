"""Verify guard.

Small models edit a file and immediately claim "Done/Fixed", without running
anything. When that happens, the proxy holds the final answer and asks the model
once to actually run a check. The harness only sees the second answer.

The decision is made from the request's own message history:
"the last file-editing tool call has no command-running tool call after it".

Kept light on purpose (measured on OpenCode 2.3: a vague "verify your work"
turned 3-step tasks into 7-18 steps of test writing). So: the nudge asks for
one quick check, it fires at most once per session, and a few turns after it
the model is asked to wrap up, with tools removed so it must answer in text.
"""
from __future__ import annotations

import re

EDIT_RE = re.compile(r"(^|_)(edit|write|patch|multiedit|apply_patch|str_replace|create_file|replace|insert)($|_)", re.I)
RUN_RE = re.compile(r"(^|_)(bash|shell|terminal|exec|execute|run|run_command|command|powershell)($|_)", re.I)

NUDGE = (
    "Before you finish: you changed files but have not run anything since. "
    "Run ONE quick command that exercises the changed code (the relevant test, or a "
    "short one-off script). If it passes, give your final answer right away. "
    "If it fails, fix the code and check once more."
)
WRAPUP = "Stop here and give your final answer now, in a few sentences. Do not call any more tools."
BUDGET = 5  # assistant turns allowed after the nudge before wrap-up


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


def _first_user(messages: list[dict]) -> str:
    for m in messages:
        if m.get("role") == "user":
            c = m.get("content")
            if isinstance(c, list):
                c = "".join(p.get("text", "") for p in c if isinstance(p, dict))
            return c or ""
    return ""


def _assistant_turns(messages: list[dict]) -> int:
    return sum(1 for m in messages if m.get("role") == "assistant")


class Sessions:
    """Remembers where in each conversation the nudge was given.

    The harness never sees our nudge, so the history alone can't tell us it
    happened. A conversation is keyed by its first user message; if a later
    request has fewer assistant turns than at nudge time, it's a new
    conversation with the same opening (e.g. a rerun) and starts fresh.
    """

    def __init__(self, size: int = 512):
        self.size = size
        self.at: dict[str, int] = {}

    def _key(self, req: dict) -> str:
        return _first_user(req.get("messages") or [])

    def _turns_since(self, req: dict) -> int | None:
        k = self._key(req)
        if k not in self.at:
            return None
        n = _assistant_turns(req.get("messages") or [])
        if n < self.at[k]:
            del self.at[k]
            return None
        return n - self.at[k]

    def nudged_before(self, req: dict) -> bool:
        return self._turns_since(req) is not None

    def mark(self, req: dict) -> None:
        if len(self.at) >= self.size:
            self.at.pop(next(iter(self.at)))
        self.at[self._key(req)] = _assistant_turns(req.get("messages") or [])

    def wrap_up(self, req: dict) -> bool:
        """Mutates req to force a final answer once the budget is spent."""
        n = self._turns_since(req)
        if n is None or n < BUDGET or not req.get("tools"):
            return False
        req.pop("tools", None)
        req.pop("tool_choice", None)
        req.pop("parallel_tool_calls", None)
        req["messages"] = list(req.get("messages") or []) + [{"role": "user", "content": WRAPUP}]
        return True
