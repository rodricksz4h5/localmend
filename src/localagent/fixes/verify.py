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

from ..upstream import thinking_off

EDIT_RE = re.compile(r"(^|_)(edit|write|patch|multiedit|apply_patch|str_replace|create_file|replace|insert)($|_)", re.I)
RUN_RE = re.compile(r"(^|_)(bash|shell|terminal|exec|execute|run|run_command|command|powershell)($|_)", re.I)

NUDGE = (
    "Before you finish: you changed files but have not run anything since. "
    "Run ONE quick command that exercises the changed code (the relevant test, or a "
    "short one-off script). If it passes, give your final answer right away. "
    "If it fails, fix the code and check once more."
)
WRAPUP = "Stop here and give your final answer now, in a few sentences. Do not call any more tools."
BUDGET = 5      # assistant turns allowed after the nudge before wrap-up ...
MAX_BUDGET = 8  # ... extended up to this while the model is still editing (mid-fix)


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


def nudge_messages(held_answer: str) -> list[dict]:
    return [{"role": "assistant", "content": held_answer}, {"role": "user", "content": NUDGE}]


def nudged(req: dict, held_answer: str) -> dict:
    out = dict(req)
    out["messages"] = list(req.get("messages") or []) + nudge_messages(held_answer)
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


def _last_step_edits(messages: list[dict]) -> bool:
    last = next((m for m in reversed(messages) if m.get("role") == "assistant"), None)
    return bool(last) and any(is_edit((c.get("function") or {}).get("name", "")) for c in last.get("tool_calls") or [])


class Sessions:
    """Remembers where in each conversation the nudge was given.

    The harness never sees our nudge: its next request goes on from the
    model's second answer as if the held answer and nudge never happened. That
    has two costs: the model forgets it was asked to verify, and the server's
    prompt cache no longer matches what it just processed (thousands of tokens
    re-read on a hybrid model). So for the rest of the conversation we put the
    held answer and nudge back at the same spot: every later request is then a
    plain extension of what the model has already seen.

    A conversation is keyed by its first user message; if a later request has
    fewer messages than at nudge time, it's a new conversation with the same
    opening (e.g. a rerun) and starts fresh.
    """

    def __init__(self, size: int = 512):
        self.size = size
        self.at: dict[str, dict] = {}

    def _key(self, req: dict) -> str:
        return _first_user(req.get("messages") or [])

    def _get(self, req: dict) -> dict | None:
        k = self._key(req)
        e = self.at.get(k)
        if e is None:
            return None
        if len(req.get("messages") or []) < e["idx"]:
            del self.at[k]
            return None
        return e

    def nudged_before(self, req: dict) -> bool:
        return self._get(req) is not None

    def mark(self, req: dict, held_answer: str) -> None:
        if len(self.at) >= self.size:
            self.at.pop(next(iter(self.at)))
        msgs = req.get("messages") or []
        self.at[self._key(req)] = {"idx": len(msgs), "turns": _assistant_turns(msgs),
                                   "inject": nudge_messages(held_answer)}

    def restore(self, req: dict) -> bool:
        """Mutates req: re-insert the held answer and nudge where they were."""
        e = self._get(req)
        msgs = list(req.get("messages") or [])
        if e is None or len(msgs) <= e["idx"]:
            return False
        req["messages"] = msgs[:e["idx"]] + e["inject"] + msgs[e["idx"]:]
        return True

    def wrap_up(self, req: dict, server: str = "other") -> bool:
        """Mutates req to ask for a final answer once the budget is spent.

        Tools stay in the request (removing them changes the prompt and throws
        the cache away); tool_choice "none" plus a short note does the job."""
        e = self._get(req)
        if e is None or not req.get("tools"):
            return False
        harness_turns = _assistant_turns(req.get("messages") or []) - sum(m["role"] == "assistant" for m in e["inject"])
        used = harness_turns - e["turns"]
        if used < BUDGET:
            return False
        # Its last step was an edit: it is fixing what the check found. Asking it to
        # stop now leaves a half-applied fix (seen on OpenCode 2.3 + Ollama, t07).
        if used < MAX_BUDGET and _last_step_edits(req.get("messages") or []):
            return False
        req["tool_choice"] = "none"
        # A short summary needs no long reasoning; on Qwen-style templates this only
        # changes the end of the prompt, so the cache still matches.
        thinking_off(req, server)
        req["messages"] = list(req.get("messages") or []) + [{"role": "user", "content": WRAPUP}]
        return True
