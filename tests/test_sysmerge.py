import json

import httpx
from starlette.testclient import TestClient

from localagent.fixes.sysmerge import merge, mid_system
from localagent.server import Settings, build_app


def test_claude_code_shape_folds_into_the_user_message_before_it():
    req = {"system": [{"type": "text", "text": "You are an agent."}], "messages": [
        {"role": "user", "content": [{"type": "text", "text": "fix the tests"}]},
        {"role": "system", "content": [{"type": "text", "text": "# Environment\ncwd: /w"}]}]}
    assert mid_system(req) == [1]
    assert merge(req)
    assert [m["role"] for m in req["messages"]] == ["user"]
    texts = [b["text"] for b in req["messages"][0]["content"]]
    assert texts[0] == "fix the tests" and "cwd: /w" in texts[1] and texts[1].startswith("<system-reminder>")


def test_openai_shape_keeps_first_system_and_positions():
    req = {"messages": [{"role": "system", "content": "S"}, {"role": "user", "content": "u1"},
                        {"role": "assistant", "content": "a1"}, {"role": "developer", "content": "note"},
                        {"role": "user", "content": "u2"}]}
    assert merge(req)
    assert [m["role"] for m in req["messages"]] == ["system", "user", "assistant", "user"]
    assert req["messages"][0]["content"] == "S"
    assert req["messages"][3]["content"].startswith("<system-reminder>\nnote") and req["messages"][3]["content"].endswith("u2")


def test_leading_system_messages_join_and_trailing_one_becomes_user():
    req = {"messages": [{"role": "system", "content": "A"}, {"role": "system", "content": "B"},
                        {"role": "user", "content": "u"}, {"role": "assistant", "content": "x"},
                        {"role": "system", "content": "late"}]}
    assert merge(req)
    assert [m["role"] for m in req["messages"]] == ["system", "user", "assistant", "user"]
    assert req["messages"][0]["content"] == "A\n\nB" and "late" in req["messages"][-1]["content"]


def test_nothing_to_do():
    req = {"messages": [{"role": "system", "content": "S"}, {"role": "user", "content": "u"}]}
    assert mid_system(req) == [] and not merge(req)


class StrictTemplate:
    """Like llama-server with a Qwen3.x template: 500 on any system message after the first."""

    def __init__(self):
        self.seen = []

    def __call__(self, request):
        if request.url.path in ("/api/version", "/props", "/api/v0/models"):
            return httpx.Response(404)
        body = json.loads(request.content)
        self.seen.append(body)
        msgs = body["messages"]
        if any(m["role"] in ("system", "developer") for m in msgs[1:]) or (msgs and msgs[0]["role"] == "system" and "system" in body):
            return httpx.Response(500, json={"error": {"message": "System message must be at the beginning."}})
        return httpx.Response(200, stream=httpx.ByteStream(b"data: {}\n\ndata: [DONE]\n\n"),
                              headers={"content-type": "text/event-stream"})


def cc_request():
    return {"model": "qwen", "stream": True, "system": [{"type": "text", "text": "You are an agent."}],
            "messages": [{"role": "user", "content": [{"type": "text", "text": "fix it"}]},
                         {"role": "system", "content": [{"type": "text", "text": "# Environment"}]}]}


def test_claude_code_request_is_fixed_after_one_rejection_then_up_front():
    up = StrictTemplate()
    c = TestClient(build_app(Settings(upstream="http://up"), transport=httpx.MockTransport(up)))
    assert c.post("/v1/messages", json=cc_request()).status_code == 200
    assert len(up.seen) == 2                       # rejected once, retried fixed
    assert c.post("/v1/messages", json=cc_request()).status_code == 200
    assert len(up.seen) == 3                       # remembered: fixed before sending


def test_chat_completions_too():
    up = StrictTemplate()
    c = TestClient(build_app(Settings(upstream="http://up"), transport=httpx.MockTransport(up)))
    r = c.post("/v1/chat/completions", json={"model": "q", "stream": True, "messages": [
        {"role": "system", "content": "S"}, {"role": "user", "content": "u"}, {"role": "system", "content": "late"}]})
    assert r.status_code == 200 and len(up.seen) == 2


def test_other_errors_are_passed_back_unchanged():
    def fail(request):
        if request.url.path in ("/api/version", "/props", "/api/v0/models"):
            return httpx.Response(404)
        return httpx.Response(400, json={"error": {"message": "context too long"}})
    c = TestClient(build_app(Settings(upstream="http://up"), transport=httpx.MockTransport(fail)))
    r = c.post("/v1/messages", json=cc_request())
    assert r.status_code == 400 and "context too long" in r.text


def test_switched_off():
    up = StrictTemplate()
    c = TestClient(build_app(Settings(upstream="http://up", sysmerge=False), transport=httpx.MockTransport(up)))
    assert c.post("/v1/messages", json=cc_request()).status_code == 500 and len(up.seen) == 1


def test_billing_header_dropped_so_new_sessions_share_the_prefix():
    from localagent.fixes.anthropic import drop_billing_header
    a = {"system": [{"type": "text", "text": "x-anthropic-billing-header: cc_version=2.1.330.b54; cc_entrypoint=sdk-cli;"},
                    {"type": "text", "text": "You are an agent."}]}
    b = {"system": [{"type": "text", "text": "x-anthropic-billing-header: cc_version=2.1.330.f62; cc_entrypoint=sdk-cli;"},
                    {"type": "text", "text": "You are an agent."}]}
    assert drop_billing_header(a) and drop_billing_header(b)
    assert a == b == {"system": [{"type": "text", "text": "You are an agent."}]}
    s = {"system": "x-anthropic-billing-header: cc_version=1.f62;\nYou are an agent."}
    assert drop_billing_header(s) and s["system"] == "You are an agent."
    assert not drop_billing_header({"system": "You are an agent."})


def test_billing_header_dropped_through_the_proxy():
    up = StrictTemplate()
    c = TestClient(build_app(Settings(upstream="http://up"), transport=httpx.MockTransport(up)))
    req = cc_request()
    req["system"].insert(0, {"type": "text", "text": "x-anthropic-billing-header: cc_version=2.1.330.b54;"})
    c.post("/v1/messages", json=req)
    assert all("billing" not in b["text"] for b in up.seen[-1]["system"])
