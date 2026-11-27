"""`localagent doctor`: read a trace and explain where an agent's time went.

Works on traces recorded with fixes on or off: it looks at the agent's original
requests and the server's own timings (llama.cpp reports prompt/cache/generation
counts per response).
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
from dataclasses import dataclass, field

from . import checks, responses as resp_api
from .fixes import anthropic, sidecalls, sysmerge, verify
from .fixes.prefix import _diff_regions
from .sse import summarize


@dataclass
class Req:
    total_s: float
    prompt_n: int
    cache_n: int
    prompt_s: float
    gen_n: int
    gen_s: float
    tools_key: str
    system: str
    first_user: str
    side: str | None
    unverified_final: bool
    fixes: list = field(default_factory=list)
    cut: tuple | None = None
    server: str = ""
    thought_anyway: int = 0   # reasoning chars returned although the app sent think: false
    rejected_system: bool = False  # the template refused system messages after the start
    claude_code: bool = False      # sent by Claude Code
    cache_known: bool = False      # the server reported how much it reused (Ollama's OpenAI-style API doesn't)
    sent_sig: str | None = None    # system prompt + tools as the server got them (traces from 0.2 on)
    users: tuple = ()              # the user messages' text, to tell sessions apart
    think_chars: int = 0           # reasoning the model generated
    out_chars: int = 0             # everything it generated: reasoning, answer, tool calls
    gave_up: bool = False          # the answer never finished, after a while: the app (or a proxy) hung up
    responses_api: bool = False    # OpenAI Responses API (Codex CLI): localagent only applies sysmerge there


NO_TOOLS = hashlib.sha1(b"[]").hexdigest()[:8]


def _text(c) -> str:
    if isinstance(c, list):
        return "".join(p["text"] for p in c if isinstance(p, dict) and isinstance(p.get("text"), str))
    return c if isinstance(c, str) else ""


_SAFE = re.compile(r"[^\w:.+ -]")


def _safe(s) -> str:
    """Fields printed as they are (fix names, server kind) can come from a crafted or
    shared trace: no terminal control sequences."""
    return _SAFE.sub("", str(s))[:60]


def load(path: str) -> list[Req]:
    out = []
    for line in open(path, encoding="utf-8"):
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if not isinstance(r, dict):
            continue
        try:
            req = _load_one(r)
        except (AttributeError, TypeError, ValueError, KeyError, IndexError):
            continue        # a malformed record: skip it, read the rest
        if req:
            req.fixes = [_safe(f) for f in req.fixes] if isinstance(req.fixes, list) else []
            req.server = _safe(req.server)
            out.append(req)
    return out


def _load_one(r: dict) -> Req | None:
    q = r.get("request")
    if isinstance(q, dict) and isinstance(q.get("messages"), list):
        q["messages"] = [m for m in q["messages"] if isinstance(m, dict)]
    if "/messages" in r.get("path", "") and isinstance(q, dict):
        return _load_anthropic(r, q)
    if "/responses" in r.get("path", "") and isinstance(q, dict):
        # Codex CLI: read it as the chat completions request it amounts to
        s, q = resp_api.summarize(r.get("response", "")), resp_api.to_chat(q)
        q["_responses_api"] = True
    elif "chat/completions" in r.get("path", "") and isinstance(q, dict):
        s = summarize(r.get("response", ""))
    else:
        return None
    t = s.timings or {}
    msgs = q.get("messages") or []
    system = next((_text(m.get("content")) for m in msgs if m.get("role") == "system"), "")
    first_user = next((_text(m.get("content")) for m in msgs if m.get("role") == "user"), "")
    side = sidecalls.classify(copy.deepcopy(q))
    tools = q.get("tools") or []
    held = r.get("held_answer") is not None
    return Req(
        total_s=float(r.get("total_s") or 0),
        prompt_n=int(t.get("prompt_n") or 0), cache_n=int(t.get("cache_n") or 0),
        prompt_s=float(t.get("prompt_ms") or 0) / 1000,
        gen_n=int(t.get("predicted_n") or 0), gen_s=float(t.get("predicted_ms") or 0) / 1000,
        tools_key=hashlib.sha1(json.dumps([x.get("function", {}).get("name") for x in tools]).encode()).hexdigest()[:8],
        system=system, first_user=first_user, side=side[0] if side else None,
        unverified_final=held or (verify.should_arm(q) and s.is_final_answer),
        fixes=r.get("fixes") or [], cut=checks.truncation(q, s), server=r.get("server") or "",
        cache_known="cache_n" in t, sent_sig=r.get("sent_sig"), users=_users(msgs),
        think_chars=len(s.reasoning or ""),
        out_chars=len(s.reasoning or "") + len(s.content or "")
        + sum(len(c.get("name") or "") + len(c.get("arguments") or "") for c in s.tool_calls.values()),
        thought_anyway=len(s.reasoning) if q.get("think") is False else 0,
        gave_up=_gave_up(r, not s.finish), responses_api=bool(q.get("_responses_api")))


GAVE_UP_AFTER_S = 30


def _gave_up(r: dict, unfinished: bool) -> bool:
    """The answer never finished, after a while, and the server reported no error:
    whoever sent the request stopped waiting (an app's or a proxy's timeout)."""
    # Older traces don't record the status of chat completions: an error body is an error too.
    body = r.get("response")
    head = body.lstrip()[:300] if isinstance(body, str) else ""
    # a JSON error, or a stream whose first event is an error (HTTP 200 with `data: {"error": ...}`)
    first_event = head.split("\n\n")[0]
    error_body = (head.startswith("{") or head.startswith("data:")) and '"error"' in first_event
    status = r.get("status") or 200
    return (unfinished and not error_body and (status < 400 or status == 499)   # 499: hung up before any reply
            and float(r.get("total_s") or 0) >= GAVE_UP_AFTER_S)


def _load_anthropic(r: dict, q: dict) -> Req:
    raw = r.get("response", "")
    u = anthropic.usage(raw)
    text, called, stop = anthropic.text_of(raw)
    system = q.get("system")
    system = system if isinstance(system, str) else "".join(
        b.get("text", "") for b in system or [] if isinstance(b, dict))
    msgs = q.get("messages") or []
    first_user = next((_text(m.get("content")) for m in msgs if m.get("role") == "user"), "")
    tools = q.get("tools") or []
    final = stop == "end_turn" and not called
    held = r.get("held_answer") is not None
    return Req(
        total_s=float(r.get("total_s") or 0),
        prompt_n=int(u.get("input_tokens") or 0), cache_n=int(u.get("cache_read_input_tokens") or 0),
        prompt_s=float(r.get("prefill_s") or 0),
        gen_n=int(u.get("output_tokens") or 0), gen_s=0.0,
        tools_key=hashlib.sha1(json.dumps([t.get("name") for t in tools]).encode()).hexdigest()[:8],
        system=system, first_user=first_user, side=None,
        unverified_final=held or (final and verify.should_arm(q)),
        fixes=r.get("fixes") or [], server=r.get("server") or "",
        claude_code="cc_version=" in system or "Claude Code" in system,
        cache_known="cache_read_input_tokens" in u, sent_sig=r.get("sent_sig"), users=_users(msgs),
        gave_up=_gave_up(r, stop is None),
        rejected_system="sysmerge" in (r.get("fixes") or []) or (
            (r.get("status") or 200) >= 400 and bool(sysmerge.REJECTED.search(raw))))


def _users(msgs: list) -> tuple:
    return tuple(t for t in (_text(m.get("content")).strip() for m in msgs if m.get("role") == "user") if t)


def _same(a: str, b: str) -> bool:
    # Aider sends the task with reminders appended at first, then without them
    return a == b or (min(len(a), len(b)) >= 40 and (a.startswith(b) or b.startswith(a)))


def count_sessions(agent: list[Req]) -> int:
    """A request continues an earlier one if it still contains that request's latest
    user message, plus one of its earlier ones when it had any. (The first user message
    alone is no good: Aider opens every session with the same example exchange. The
    last alone is no good either: Cline ends every session with the same reminder.)"""
    seen: list[tuple] = []
    n = 0
    for r in agent:
        if not r.users:
            continue
        has = lambda q: any(_same(u, q) for u in r.users)
        if not any(has(p[-1]) and (len(p) == 1 or any(has(q) for q in p[:-1])) for p in seen):
            n += 1
        if r.users not in seen:
            seen.append(r.users)
    return n or len({r.first_user for r in agent})


def first_diff(a: str, b: str) -> int:
    n = min(len(a), len(b))
    for i in range(n):
        if a[i] != b[i]:
            return i
    return n if len(a) != len(b) else -1


def changing_parts(pairs: list[tuple[str, str]]) -> dict[str, tuple[int, str]]:
    """Every changed region between consecutive system prompts, by kind:
    {kind: (how many times, first example)}. The first change alone can hide others
    (Claude Code: the billing line hides the memory folder further down)."""
    out: dict[str, tuple[int, str]] = {}
    for old, new in pairs:
        for start, end in _diff_regions(old, new):
            text = new[start:end]
            if "billing-header" in text or "cc_version=" in text:
                kind = "billing line"
            elif anthropic.MEMORY_DIR.search(text):
                kind = "project memory folder"
            else:
                kind = "other"
            n, example = out.get(kind, (0, text.strip()[:100]))
            out[kind] = (n + 1, example)
    return out


def no_cross_session_reuse(agent: list[Req]) -> bool:
    """True if, with the prefix fix on, new sessions that sent the server the same
    prompt start as an earlier one still reused nothing (at least two such sessions,
    big enough prompts). Only counts what the server reported: a missing count is not
    a zero, and a prompt that changed (e.g. a part not moved) is not the server's fault."""
    seen: set[str] = set()
    sent: set[str] = set()
    later = []
    for r in agent:
        if r.first_user in seen:
            continue
        seen.add(r.first_user)
        if r.sent_sig in sent and "prefix" in r.fixes and r.cache_known and r.prompt_n + r.cache_n >= 1024:
            later.append(r)
        if r.sent_sig:
            sent.add(r.sent_sig)
    return len(later) >= 2 and all(r.cache_n == 0 for r in later)


def diagnose(reqs: list[Req]) -> list[str]:
    if not reqs:
        return ["No chat requests in this trace."]
    lines = []
    on = sorted({f.split(":")[0] for r in reqs for f in r.fixes})

    def fix(name: str, what: str, affected: list | None = None) -> str:
        affected = affected if affected else reqs
        if name != "sysmerge" and all(r.responses_api for r in affected):
            return (f"  (localagent's {name} fix doesn't cover the Responses API that Codex CLI uses yet; "
                    f"only sysmerge does.)")
        if name in on or name[:4] in on or name[:5] in on:
            return f"  fix: localagent's {name} fix ({what}) was already on in this trace."
        return f"  do: run your app through `localagent serve` (on by default, off with --observe): its {name} fix {what}."

    total = sum(r.total_s for r in reqs)
    prefill = sum(r.prompt_s for r in reqs)
    agent = [r for r in reqs if not r.side]
    sides = [r for r in reqs if r.side]
    sessions = count_sessions(agent)
    lines.append(f"{len(reqs)} requests, {sessions} sessions, {total / 60:.1f} min of model time "
                 f"(requests can overlap; one local GPU serves them one at a time).")
    if prefill:
        lines.append(f"Re-reading prompts: {prefill / 60:.1f} min ({prefill / max(total, 1e-9):.0%} of model time).")
    # thinking time, estimated from its share of what the model wrote
    think = sum(r.gen_s * r.think_chars / r.out_chars for r in reqs if r.out_chars and r.think_chars)
    if think >= 0.1 * total and think >= 30:
        lines.append(f"Thinking: ~{think / 60:.1f} min ({think / max(total, 1e-9):.0%} of model time) went to the "
                     "model's hidden reasoning before it answered. That is the model's choice, not a fault; a model "
                     "or app setting that thinks less trades answer quality for speed.")

    cuts = [r for r in reqs if r.cut]
    if cuts:
        est, seen = max((r.cut for r in cuts), key=lambda c: c[0] - c[1])
        lines.append(checks.truncation_message(est, seen, cuts[0].server)
                     + f" ({len(cuts)} of {len(reqs)} requests were cut.)")

    rejected = [r for r in reqs if r.rejected_system]
    if rejected:
        lines.append(f"PROBLEM chat template: the model's chat template only accepts a system message at the start, "
                     f"and this app sends more later on ({len(rejected)} request(s)). Without a fix every such "
                     f"request fails.")
        lines.append(fix("sysmerge", "moves later system messages into the conversation"))
        if any(r.claude_code for r in rejected):
            lines.append("  (Claude Code's own way round it: it sends these later system messages only for model "
                         "names it doesn't know, so ANTHROPIC_MODEL=claude-sonnet-4-5 also works. Its system "
                         "prompt is then bigger: ~22k instead of ~13k tokens in our test, so each new session "
                         "reads longer and less of the context is left for the work.)")

    # Cache breaks: same tool set, system prompt differs between consecutive agent requests.
    breaks = []
    broke = []
    pairs = []
    last: dict[str, Req] = {}
    for r in agent:
        p = last.get(r.tools_key)
        if p and p.system != r.system:
            i = first_diff(p.system, r.system)
            breaks.append((i, len(r.system), r.system[max(0, i - 30): i + 50]))
            broke.append(r)
            pairs.append((p.system, r.system))
        last[r.tools_key] = r
    if breaks:
        i, n, ctx = breaks[0]
        lines.append(f"PROBLEM cache: the system prompt changed {len(breaks)} time(s) between requests. "
                     f"First change at char {i:,} of {n:,} ({i / max(n, 1):.0%} in), so everything after it is "
                     f"re-read: ...{ctx!r}...")
        if "cc_version=" in ctx or "billing-header" in ctx:
            lines.append("  (Claude Code's billing line for Anthropic's servers; it changes every session. "
                         "Claude Code's own switch: CLAUDE_CODE_ATTRIBUTION_HEADER=0.)")
        parts = changing_parts(pairs)
        if len(parts) > 1 or "project memory folder" in parts:
            lines.append("  changing parts: " + ", ".join(f"{k} ({n}x)" for k, (n, _) in parts.items()))
            other = parts.get("other")
            if other:
                lines.append(f"  first other change: {other[1]!r}")
        if "project memory folder" in parts:
            lines.append("  (Claude Code names the project's memory folder in the system prompt, so each project "
                         "gets its own prompt and switching projects re-reads it.)")
        lines.append(fix("prefix", "moves the changing part out of the system prompt", broke))
        if any(r.claude_code for r in agent):
            lines.append("  (Claude Code's own switches do the same without localagent: "
                         "CLAUDE_CODE_ATTRIBUTION_HEADER=0 and `claude --exclude-dynamic-system-prompt-sections`, "
                         "which moves the working folder, environment and memory folder into the first message.)")
        if no_cross_session_reuse(agent):
            lines.append("  (but with prefix on, new sessions still re-read the whole prompt: the server can't reuse "
                         "its cache from one session to the next here, as seen with sliding-window models such as "
                         "Gemma 4 on Ollama. Moving gains nothing; localagent now stops moving by itself.)")
    else:
        lines.append("ok cache: system prompt is identical across requests.")

    # Side calls
    if sides:
        s_time = sum(r.total_s for r in sides)
        s_gen = sum(r.gen_n for r in sides)
        kinds = sorted({r.side for r in sides})
        slow = [r for r in sides if r.total_s > 30]
        if slow:
            gen = f"generated {s_gen:,} tokens" if s_gen else "were cut off before finishing"
            lines.append(f"PROBLEM side calls: {len(sides)} {'/'.join(kinds)} request(s) took {s_time / 60:.1f} min and "
                         f"{gen} for a short answer; they share the GPU with the real work.")
            lines.append(fix("sidecalls", "turns thinking off and caps the answer for these short requests", slow))
        else:
            lines.append(f"ok side calls: {len(sides)} {'/'.join(kinds)} request(s), {s_time:.0f} s in total.")

    # The app turned thinking off, the server thought anyway
    ignored = [r for r in reqs if r.thought_anyway]
    asked = [r for r in reqs if r.fixes and "think:off" in r.fixes]
    if ignored:
        lines.append(f"PROBLEM thinking: the app asked for no thinking (`think: false`) but the server thought anyway "
                     f"in {len(ignored)} of {len(reqs)} requests ({sum(r.total_s for r in ignored) / 60:.1f} min). "
                     f"Ollama's OpenAI-style endpoint ignores `think`.")
        lines.append(fix("think-flag", "sends the server's own no-thinking switch", ignored))
    elif asked:
        lines.append(f"ok thinking: `think: false` was passed on to the server in {len(asked)} request(s).")

    # Unverified "done"
    finals = [r for r in agent if r.unverified_final]
    if finals:
        lines.append(f"PROBLEM unverified finish: {len(finals)} time(s) the model edited files and tried to finish "
                     f"without running anything since.")
        lines.append(fix("verify", "asks once to run a check before finishing", finals))
    elif any(r.tools_key != NO_TOOLS for r in agent):
        lines.append("ok verification: the model ran something after its last edit before finishing.")
    else:
        lines.append("ok verification: no tool use in this trace (plain chat), nothing to check.")

    # The app stopped waiting before the answer was complete and sent the same request again
    retried = []
    for i, r in enumerate(reqs):
        if r.gave_up and r.users:
            again = next((n for n in reqs[i + 1:i + 4]
                          if n.users == r.users and n.side == r.side and n.tools_key == r.tools_key), None)
            if again:
                retried.append((r, again))
    if retried:
        waits = sorted(r.total_s for r, _ in retried)
        kept_ids = {id(n) for _, n in retried if n.cache_known and n.cache_n >= n.prompt_n}
        kept = [n for _, n in retried if id(n) in kept_ids]
        lines.append(f"PROBLEM timeout: {len(retried)} time(s) the app (or a proxy in between) stopped waiting after "
                     f"~{waits[len(waits) // 2]:.0f} s, before the answer was complete, and sent the same request "
                     f"again. On a laptop a new session's prompt can take minutes to read.")
        if len(kept) == len(retried):
            lines.append("  (here the server kept what it had already read and the retry carried on from there, so "
                         "little was lost; a server that can't do that starts over every time and may never answer.)")
        elif all(n.cache_known for _, n in retried):
            over = [r for r, n in retried if id(n) not in kept_ids]
            lines.append(f"  The retry started over {len(over)} time(s), throwing away "
                         f"{sum(r.total_s for r in over) / 60:.1f} min of waiting.")
        else:
            lines.append("  (this server doesn't report how much of a prompt it reused, so how much was lost is unknown.)")
        lines.append("  do: raise that timeout. Free Claude Code: HTTP_READ_TIMEOUT=900 in ~/.fcc/.env (default 120 s); "
                     "Claude Code: API_TIMEOUT_MS=3600000; other apps: their request timeout setting.")

    lines.append(f"fixes active in this trace: {', '.join(on) if on else 'none'}")
    return lines
