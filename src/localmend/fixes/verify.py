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

Reads both request shapes: OpenAI chat completions (assistant `tool_calls`, tool
results as role "tool") and Anthropic messages (assistant `tool_use` blocks, tool
results as `tool_result` blocks in a user message).
"""
from __future__ import annotations

import hashlib
import json
import re

from ..upstream import LLAMACPP, thinking_off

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
    return isinstance(name, str) and bool(EDIT_RE.search(name))


def is_run(name: str) -> bool:
    return isinstance(name, str) and bool(RUN_RE.search(name))


# Only edits of code/config files count: an app that edits documents (notes, essays)
# and also has a shell tool must not be told to "run the changed code".
#
# Linear time on any input. The old single pattern [\w./\\-]+\.(ext)\b backtracks
# polynomially (its repeated class contains "."), and a web page or a model can send
# 40k such characters (security review: 11 s with the event loop blocked). So: split
# into path-like words (one class, no backtracking), then look for an extension in each.
_PATHISH = re.compile(r"[\w./\\-]+")
_CODE_EXT = re.compile(
    r".\.(py|pyi|ipynb|js|jsx|ts|tsx|mjs|cjs|go|rs|java|kt|kts|c|h|cc|cpp|cxx|hpp|cs|rb|php|swift|"
    r"scala|sh|bash|zsh|ps1|lua|r|jl|dart|ex|exs|erl|clj|hs|ml|sql|vue|svelte|m|mm|pl|zig|nim|toml|yaml|yml|"
    r"json|ini|cfg|gradle|cmake|mk)\b", re.I)
_NAMED = re.compile(r"\bMakefile\b|\bDockerfile\b")


class _CodeFile:
    @staticmethod
    def search(text: str) -> bool:
        return bool(_NAMED.search(text)) or any(_CODE_EXT.search(m.group()) for m in _PATHISH.finditer(text))


CODE_FILE = _CodeFile()


def edits_code(function: dict) -> bool:
    """Does this edit call touch a code file? Looks at path-like arguments first,
    then (for patch-style tools without one) at the whole argument text."""
    args = function.get("arguments") or ""
    if not isinstance(args, str):
        args = json.dumps(args)
    try:
        parsed = json.loads(args)
    except ValueError:
        parsed = None
    if isinstance(parsed, dict):
        paths = [v for k, v in parsed.items() if isinstance(v, str) and re.search(r"path|file|target", k, re.I)]
        if paths:
            return any(CODE_FILE.search(p) for p in paths)
    return bool(CODE_FILE.search(args))


def calls(m: dict) -> list[dict]:
    """The tool calls of an assistant message as {"name", "arguments"}, either shape."""
    tc = m.get("tool_calls")
    out = [c["function"] for c in (tc if isinstance(tc, list) else [])
           if isinstance(c, dict) and isinstance(c.get("function"), dict)]
    c = m.get("content")
    if isinstance(c, list):
        out += [{"name": b.get("name", ""), "arguments": b.get("input") or {}}
                for b in c if isinstance(b, dict) and b.get("type") == "tool_use"]
    return out


def is_new_task(m: dict) -> bool:
    """A user message typed by the user, not one that only carries tool results."""
    if m.get("role") != "user":
        return False
    c = m.get("content")
    return not (isinstance(c, list) and any(isinstance(b, dict) and b.get("type") == "tool_result" for b in c))


def unverified_edit(messages: list[dict]) -> bool:
    state = None
    for m in messages:
        if m.get("role") != "assistant":
            continue
        for function in calls(m):
            name = function.get("name", "")
            if is_edit(name) and edits_code(function):
                state = "edited"
            elif is_run(name) and state == "edited":
                state = "verified"
    return state == "edited"


def has_run_tool(tools: list[dict] | None) -> bool:
    return any(is_run(_tool_name(t)) for t in tools or [] if isinstance(t, dict))


def _tool_name(t: dict) -> str:
    f = t.get("function")
    name = (f.get("name") if isinstance(f, dict) else None) or t.get("name")
    return name if isinstance(name, str) else ""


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
    return bool(last) and any(is_edit(f.get("name", "")) for f in calls(last))


def _no_cache_marks(o):
    """Claude Code moves its `cache_control` marks to the newest messages each turn;
    they say nothing about the conversation itself, so they don't count when matching."""
    if isinstance(o, dict):
        return {k: _no_cache_marks(v) for k, v in o.items() if k != "cache_control"}
    if isinstance(o, list):
        return [_no_cache_marks(v) for v in o]
    return o


class Sessions:
    """Remembers where in each conversation the nudge was given.

    The harness never sees our nudge: its next request goes on from the
    model's second answer as if the held answer and nudge never happened. That
    has two costs: the model forgets it was asked to verify, and the server's
    prompt cache no longer matches what it just processed (thousands of tokens
    re-read on a hybrid model). So for the rest of the conversation we put the
    held answer and nudge back at the same spot: every later request is then a
    plain extension of what the model has already seen.

    A request belongs to a nudged conversation only if its history up to the
    nudge point is exactly the history the nudge was given in. Two conversations
    that open with the same message (e.g. "fix the tests" twice in one project)
    are told apart by what happened after it, so one never gets the other's nudge.
    """

    def __init__(self, size: int = 512):
        self.size = size
        self.at: dict[str, list[dict]] = {}   # first user message -> nudged conversations
        self.count = 0

    @staticmethod
    def _key(req: dict) -> str:
        return _first_user(req.get("messages") or [])

    @staticmethod
    def _sig(messages: list[dict]) -> str:
        return hashlib.sha1(json.dumps(_no_cache_marks(messages), sort_keys=True, default=str).encode()).hexdigest()

    def _get(self, req: dict) -> dict | None:
        msgs = req.get("messages") or []
        for e in self.at.get(self._key(req), []):
            if len(msgs) >= e["idx"] and self._sig(msgs[:e["idx"]]) == e["sig"]:
                return e
        return None

    def nudged_before(self, req: dict) -> bool:
        return self._get(req) is not None

    def mark(self, req: dict, held_answer: str) -> None:
        if self.count >= self.size:                       # forget the oldest conversation
            oldest = next(iter(self.at))
            self.at[oldest].pop(0)
            if not self.at[oldest]:
                del self.at[oldest]
            self.count -= 1
        msgs = req.get("messages") or []
        self.at.setdefault(self._key(req), []).append(
            {"idx": len(msgs), "turns": _assistant_turns(msgs), "sig": self._sig(msgs),
             "inject": nudge_messages(held_answer)})
        self.count += 1

    def restore(self, req: dict) -> bool:
        """Mutates req: re-insert the held answer and nudge where they were."""
        e = self._get(req)
        msgs = list(req.get("messages") or [])
        if e is None or len(msgs) <= e["idx"]:
            return False
        req["messages"] = msgs[:e["idx"]] + e["inject"] + msgs[e["idx"]:]
        return True

    def wrap_up(self, req: dict, server: str = "other", anthropic: bool = False) -> bool:
        """Mutates req to ask for a final answer once the budget is spent.

        Tools stay in the request (removing them changes the prompt and throws
        the cache away); tool_choice "none" plus a short note does the job."""
        e = self._get(req)
        if e is None or not req.get("tools"):
            return False
        # The user has typed something since the nudge: a new task in the same chat
        # (e.g. "now add a --verbose flag"). The budget was for the old one.
        after = (req.get("messages") or [])[e["idx"] + len(e["inject"]):]
        if any(is_new_task(m) for m in after):
            return False
        harness_turns = _assistant_turns(req.get("messages") or []) - sum(m["role"] == "assistant" for m in e["inject"])
        used = harness_turns - e["turns"]
        if used < BUDGET:
            return False
        # Its last step was an edit: it is fixing what the check found. Asking it to
        # stop now leaves a half-applied fix (seen on OpenCode 2.3 + Ollama, t07).
        if used < MAX_BUDGET and _last_step_edits(req.get("messages") or []):
            return False
        msgs = list(req.get("messages") or [])
        if anthropic:
            # llama-server's /v1/messages honours only the string "none" (it ignores the
            # Anthropic form); Ollama accepts only the Anthropic form (400 on the string).
            req["tool_choice"] = "none" if server == LLAMACPP else {"type": "none"}
            # Anthropic turns alternate: the note joins the last user message (its tool results).
            last = msgs[-1] if msgs else None
            if last is not None and last.get("role") == "user":
                last = dict(last)
                c = last.get("content")
                head = c if isinstance(c, list) else ([{"type": "text", "text": c}] if c else [])
                last["content"] = head + [{"type": "text", "text": WRAPUP}]
                req["messages"] = msgs[:-1] + [last]
            else:
                req["messages"] = msgs + [{"role": "user", "content": WRAPUP}]
            return True
        req["tool_choice"] = "none"
        # A short summary needs no long reasoning; on Qwen-style templates this only
        # changes the end of the prompt, so the cache still matches.
        thinking_off(req, server)
        req["messages"] = msgs + [{"role": "user", "content": WRAPUP}]
        return True
