"""Claude Code (/v1/messages): the system prompt must stay the same across sessions
and projects, so a local server can reuse its prompt cache."""
import copy
import json

import httpx
from starlette.testclient import TestClient

from localagent.fixes import anthropic
from localagent.fixes.prefix import PrefixStabilizer
from localagent.server import Settings, build_app

TOOLS = [{"name": "Bash", "input_schema": {"type": "object"}}]


def cc(project: str, billing: str = "b54", prompt: str = "fix it") -> dict:
    """A Claude Code 2.1.330 request, trimmed: billing line, two system blocks, the
    project's memory folder inside the last one."""
    rules = "You are a coding agent.\n" * 20
    mem = (f"# Memory\n\nYou have a persistent file-based memory at `C:\\Users\\u\\.claude\\projects\\{project}\\memory\\`. "
           f"This directory already exists - write to it directly.\n")
    return {"model": "qwen", "stream": True, "tools": copy.deepcopy(TOOLS), "system": [
        {"type": "text", "text": f"x-anthropic-billing-header: cc_version=2.1.330.{billing}; cc_entrypoint=sdk-cli;"},
        {"type": "text", "text": "You are a Claude agent.", "cache_control": {"type": "ephemeral"}},
        {"type": "text", "text": rules + mem + rules, "cache_control": {"type": "ephemeral"}}],
        "messages": [{"role": "user", "content": [{"type": "text", "text": prompt}]}]}


def test_two_projects_get_the_same_system_prompt():
    st = PrefixStabilizer()
    a, b = cc("C--work-shop", "b54", "fix the discount"), cc("C--work-todo", "f62", "add a due date")
    assert anthropic.stabilize(a, st) and anthropic.stabilize(b, st)
    assert a["system"] == b["system"] and a["tools"] == b["tools"]
    text = a["system"][-1]["text"]
    assert "C--work" not in text and anthropic.MEMORY_REF in text
    assert a["system"][-1]["cache_control"] == {"type": "ephemeral"}       # block kept as it was
    first = a["messages"][0]["content"]
    assert first[0]["text"].startswith("<system-reminder>\nMemory directory: `C:\\Users\\u\\.claude\\projects\\C--work-shop\\memory\\`")
    assert first[1]["text"] == "fix the discount"


def test_same_session_stays_byte_identical_request_after_request():
    st = PrefixStabilizer()
    r1 = cc("C--work-shop")
    r2 = cc("C--work-shop")
    r2["messages"] += [{"role": "assistant", "content": [{"type": "text", "text": "ok"}]},
                       {"role": "user", "content": [{"type": "text", "text": "go on"}]}]
    anthropic.stabilize(r1, st)
    anthropic.stabilize(r2, st)
    assert r1["system"] == r2["system"] and r1["messages"][0] == r2["messages"][0]


def test_string_system_and_string_first_message():
    st = PrefixStabilizer()
    req = {"system": "Rules.\nYou have a persistent file-based memory at `/home/u/p/memory/`. Use it.",
           "messages": [{"role": "user", "content": "hi"}]}
    assert anthropic.stabilize(req, st)
    assert req["system"] == f"Rules.\nYou have a persistent file-based memory at {anthropic.MEMORY_REF}. Use it."
    assert req["messages"][0]["content"] == "<system-reminder>\nMemory directory: `/home/u/p/memory/`\n</system-reminder>\n\nhi"


def test_nothing_to_move_leaves_the_request_alone():
    st = PrefixStabilizer()
    req = {"system": [{"type": "text", "text": "You are an agent."}],
           "messages": [{"role": "user", "content": [{"type": "text", "text": "hi"}]}]}
    before = copy.deepcopy(req)
    assert not anthropic.stabilize(req, st) and req == before


def test_tool_results_stay_first_in_the_user_message():
    msg = {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "x"},
                                       {"type": "text", "text": "and"}]}
    anthropic._prepend_note(msg, "NOTE")
    assert [b.get("type") for b in msg["content"]] == ["tool_result", "text", "text"]
    assert msg["content"][1]["text"] == "NOTE"


def test_the_callers_request_object_is_not_mutated_in_its_messages():
    st = PrefixStabilizer()
    req = cc("C--work-shop")
    first = req["messages"][0]
    anthropic.stabilize(req, st)
    assert first["content"] == [{"type": "text", "text": "fix it"}]     # copied, not changed in place


def test_learns_other_changing_parts_too():
    """A part Claude Code may add later (here a date line) is learned like for other apps."""
    st = PrefixStabilizer()
    head = "".join(f"Rule {i}: be careful.\n" for i in range(30))
    tail = "".join(f"Note {i}: keep going.\n" for i in range(30))
    reqs = [{"tools": TOOLS, "system": [{"type": "text", "text": head + f"Today is 2026-11-{d}.\n" + tail}],
             "messages": [{"role": "user", "content": "hi"}]} for d in (20, 21, 22)]
    anthropic.stabilize(reqs[0], st)
    anthropic.stabilize(reqs[1], st)       # learns the date line here
    anthropic.stabilize(reqs[2], st)
    assert reqs[1]["system"] == reqs[2]["system"] and "Today" not in reqs[2]["system"][0]["text"]
    assert "Today is 2026-11-22." in reqs[2]["messages"][0]["content"]


def upstream(seen):
    def handle(request):
        if request.url.path in ("/api/version", "/props"):
            return httpx.Response(404)
        seen.append(json.loads(request.content))
        return httpx.Response(200, stream=httpx.ByteStream(b"data: {}\n\n"), headers={"content-type": "text/event-stream"})
    return handle


def test_through_the_proxy_and_switched_off_with_no_prefix():
    seen = []
    c = TestClient(build_app(Settings(upstream="http://up"), transport=httpx.MockTransport(upstream(seen))))
    c.post("/v1/messages", json=cc("C--a"))
    c.post("/v1/messages", json=cc("C--b", "f62"))
    assert seen[0]["system"] == seen[1]["system"] and len(seen[0]["system"]) == 2

    seen = []
    c = TestClient(build_app(Settings(upstream="http://up", prefix=False), transport=httpx.MockTransport(upstream(seen))))
    c.post("/v1/messages", json=cc("C--a"))
    assert seen[0] == cc("C--a")
