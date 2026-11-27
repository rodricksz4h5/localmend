"""End-to-end through the proxy with a fake upstream server."""
import json
import sys

import httpx
from starlette.testclient import TestClient

from localagent.server import Settings, build_app

TOOLS = [{"type": "function", "function": {"name": n}} for n in ("bash", "edit", "read")]


def sse(*deltas, finish="stop"):
    out = ""
    for d in deltas:
        out += "data: " + json.dumps({"choices": [{"index": 0, "delta": d, "finish_reason": None}]}) + "\n\n"
    out += "data: " + json.dumps({"choices": [{"index": 0, "delta": {}, "finish_reason": finish}]}) + "\n\n"
    return out + "data: [DONE]\n\n"


class FakeUpstream:
    """Returns scripted responses in order and records what it was sent."""

    def __init__(self, *bodies, kind="other", vram=0):
        self.kind, self.vram = kind, vram
        self.bodies = list(bodies)
        self.seen = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.seen.append((request.url.path, json.loads(request.content) if request.content else None))
        if request.url.path == "/api/ps":
            self.seen.pop()
            return httpx.Response(200, json={"models": [{"name": "m", "size_vram": self.vram}]})
        if request.url.path in ("/api/version", "/props", "/api/v0/models"):
            self.seen.pop()
            if self.kind == "ollama" and request.url.path == "/api/version":
                return httpx.Response(200, json={"version": "0.40.16"})
            if self.kind == "llama.cpp" and request.url.path == "/props":
                return httpx.Response(200, json={"default_generation_settings": {}})
            return httpx.Response(404)
        if request.url.path.endswith("/models"):
            return httpx.Response(200, stream=httpx.ByteStream(json.dumps({"data": [{"id": "m"}]}).encode()), headers={"content-type": "application/json"})
        return httpx.Response(200, stream=httpx.ByteStream(self.bodies.pop(0).encode()), headers={"content-type": "text/event-stream"})


def client(fake, **kw):
    app = build_app(Settings(upstream="http://up", **kw), transport=httpx.MockTransport(fake))
    return TestClient(app)


def chat(c, messages):
    return c.post("/v1/chat/completions", json={"model": "m", "stream": True, "tools": TOOLS, "messages": messages})


def edited_history():
    return [{"role": "system", "content": "sys"}, {"role": "user", "content": "fix it"},
            {"role": "assistant", "tool_calls": [{"id": "1", "type": "function", "function": {"name": "edit", "arguments": "{\"filePath\": \"src/app.py\"}"}}]},
            {"role": "tool", "tool_call_id": "1", "content": "edited"}]


def test_passthrough_streams_unchanged():
    body = sse({"content": "hello"})
    fake = FakeUpstream(body)
    r = chat(client(fake), [{"role": "user", "content": "hi"}])
    assert r.status_code == 200 and r.text == body
    assert len(fake.seen) == 1


def test_get_models_passthrough():
    fake = FakeUpstream()
    r = client(fake).get("/v1/models")
    assert r.json()["data"][0]["id"] == "m"


def test_verify_guard_holds_done_and_returns_second_answer():
    held = sse({"content": "Done."})
    second = sse({"tool_calls": [{"index": 0, "id": "2", "type": "function",
                                  "function": {"name": "bash", "arguments": "{\"command\": \"pytest\"}"}}]}, finish="tool_calls")
    fake = FakeUpstream(held, second)
    r = chat(client(fake), edited_history())
    assert r.text == second
    assert len(fake.seen) == 2
    sent2 = fake.seen[1][1]["messages"]
    assert sent2[-2] == {"role": "assistant", "content": "Done."}
    assert "ONE quick command" in sent2[-1]["content"]


def test_verify_guard_passes_tool_calls_through():
    body = sse({"tool_calls": [{"index": 0, "id": "2", "type": "function",
                                "function": {"name": "bash", "arguments": "{}"}}]}, finish="tool_calls")
    fake = FakeUpstream(body)
    r = chat(client(fake), edited_history())
    assert r.text == body and len(fake.seen) == 1


def test_verify_guard_off():
    body = sse({"content": "Done."})
    fake = FakeUpstream(body)
    r = chat(client(fake, verify=False), edited_history())
    assert r.text == body and len(fake.seen) == 1


def test_trace_written(tmp_path):
    p = tmp_path / "t.jsonl"
    fake = FakeUpstream(sse({"content": "x"}))
    chat(client(fake, trace_path=str(p)), [{"role": "user", "content": "hi"}])
    rec = json.loads(p.read_text().splitlines()[0])
    assert rec["request"]["messages"][0]["content"] == "hi" and "data:" in rec["response"]


def test_title_side_call_rewritten():
    fake = FakeUpstream(sse({"content": "Fix clamp"}))
    c = client(fake)
    c.post("/v1/chat/completions", json={"model": "m", "stream": True, "max_tokens": 4096, "messages": [
        {"role": "system", "content": "You are a title generator. Output only a title."},
        {"role": "user", "content": "fix clamp"}]})
    sent = fake.seen[0][1]
    assert sent["chat_template_kwargs"]["enable_thinking"] is False
    assert "reasoning_effort" not in sent          # unknown server: only the widely accepted switch
    assert sent["max_tokens"] == 4096              # ... and no cap, in case the switch is ignored


import pytest


@pytest.mark.parametrize("kind", ["ollama", "llama.cpp"])
def test_title_side_call_uses_reasoning_effort_on_known_servers(kind):
    fake = FakeUpstream(sse({"content": "Fix clamp"}), kind=kind)
    c = client(fake)
    c.post("/v1/chat/completions", json={"model": "m", "stream": True, "messages": [
        {"role": "system", "content": "You are a title generator. Output only a title."},
        {"role": "user", "content": "fix clamp"}]})
    sent = fake.seen[0][1]
    assert sent["reasoning_effort"] == "none" and sent["chat_template_kwargs"]["enable_thinking"] is False
    assert sent["max_tokens"] == 64


def _turn(i, name):
    return [{"role": "assistant", "tool_calls": [{"id": str(i), "type": "function", "function": {"name": name, "arguments": "{\"path\": \"app.py\"}"}}]},
            {"role": "tool", "tool_call_id": str(i), "content": "ok"}]


def test_verify_nudges_once_then_wraps_up():
    done = sse({"content": "Done."})
    run = sse({"tool_calls": [{"index": 0, "id": "9", "type": "function",
                               "function": {"name": "bash", "arguments": "{}"}}]}, finish="tool_calls")
    fake = FakeUpstream(done, run, done, done)
    c = client(fake)
    h = edited_history()
    chat(c, h)                                   # nudged: 2 upstream calls
    assert len(fake.seen) == 2
    h = h + _turn(2, "bash") + _turn(3, "edit")  # model ran, then edited again
    r = chat(c, h)                               # unverified again, but already nudged once: passed through
    assert r.text == done and len(fake.seen) == 3
    for i in range(4, 8):
        h = h + _turn(i, "bash")                 # 5 assistant turns since the nudge
    chat(c, h)
    sent = fake.seen[-1][1]
    assert sent["tools"] == TOOLS and sent["tool_choice"] == "none"
    assert sent["chat_template_kwargs"]["enable_thinking"] is False
    assert "final answer" in sent["messages"][-1]["content"]


def test_verify_keeps_nudge_in_later_requests():
    done = sse({"content": "Done."})
    run = sse({"tool_calls": [{"index": 0, "id": "9", "type": "function",
                               "function": {"name": "bash", "arguments": "{}"}}]}, finish="tool_calls")
    fake = FakeUpstream(done, run, done)
    c = client(fake)
    h = edited_history()
    chat(c, h)
    nudge_req = fake.seen[1][1]["messages"]
    h2 = h + _turn(2, "bash")                    # harness continues from the second answer
    chat(c, h2)
    later = fake.seen[2][1]["messages"]
    # later request = exactly what the model saw at the nudge, then the new turn
    assert later[:len(nudge_req)] == nudge_req
    assert later[len(nudge_req):] == _turn(2, "bash")


def test_verify_new_session_with_same_prompt_starts_fresh():
    done = sse({"content": "Done."})
    run = sse({"tool_calls": [{"index": 0, "id": "9", "type": "function",
                               "function": {"name": "bash", "arguments": "{}"}}]}, finish="tool_calls")
    fake = FakeUpstream(done, run, done, run)
    c = client(fake)
    h = edited_history() + _turn(2, "read") + _turn(3, "edit")
    chat(c, h)
    assert len(fake.seen) == 2
    chat(c, edited_history())                    # rerun: fewer turns than at nudge time
    assert len(fake.seen) == 4


def sse_usage(content, prompt_tokens):
    out = sse({"content": content})
    usage = "data: " + json.dumps({"choices": [], "usage": {"prompt_tokens": prompt_tokens}}) + "\n\n"
    return out.replace("data: [DONE]", usage + "data: [DONE]")


def test_warns_once_when_server_cuts_the_prompt(capsys):
    fake = FakeUpstream(sse_usage("a", 2050), sse_usage("b", 2050), kind="ollama", vram=1)
    c = client(fake)
    long = [{"role": "system", "content": "Rule: be careful. " * 2500}, {"role": "user", "content": "hi"}]
    chat(c, long)
    chat(c, long)
    err = capsys.readouterr().err
    assert err.count("PROBLEM context") == 1 and "OLLAMA_CONTEXT_LENGTH" in err
    assert "PROBLEM gpu" not in err


def test_no_warning_when_prompt_fits(capsys):
    fake = FakeUpstream(sse_usage("a", 12000))
    chat(client(fake), [{"role": "system", "content": "Rule: be careful. " * 2500}, {"role": "user", "content": "hi"}])
    assert "PROBLEM" not in capsys.readouterr().err


def test_warns_when_ollama_runs_on_cpu(capsys, monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")      # the advice differs on macOS
    fake = FakeUpstream(sse({"content": "a"}), sse({"content": "b"}), kind="ollama", vram=0)
    c = client(fake)
    chat(c, [{"role": "user", "content": "hi"}])
    chat(c, [{"role": "user", "content": "hi"}])
    assert "OLLAMA_IGPU_ENABLE=1" in capsys.readouterr().err


def test_verify_wrap_up_waits_while_model_is_fixing():
    done = sse({"content": "Done."})
    run = sse({"tool_calls": [{"index": 0, "id": "9", "type": "function",
                               "function": {"name": "bash", "arguments": "{}"}}]}, finish="tool_calls")
    fake = FakeUpstream(done, run, done, done, done)
    c = client(fake)
    h = edited_history()
    chat(c, h)
    for i in range(2, 6):
        h = h + _turn(i, "bash")
    h = h + _turn(6, "edit")                     # 5 turns used, but the last one is a fix in progress
    chat(c, h)
    assert "tool_choice" not in fake.seen[-1][1]
    h = h + _turn(7, "bash") + _turn(8, "edit") + _turn(9, "edit")   # 8 turns: hard limit
    chat(c, h)
    assert fake.seen[-1][1]["tool_choice"] == "none"


def test_memory_extraction_gets_thinking_off_but_keeps_its_length():
    fake = FakeUpstream(sse({"content": "[]"}), kind="ollama")
    c = client(fake)
    c.post("/v1/chat/completions", json={"model": "m", "stream": True, "max_tokens": 4096, "messages": [
        {"role": "system", "content": "You are a memory extraction assistant. Good examples: name, job title, city."},
        {"role": "user", "content": "Conversation to analyze: ..."}]})
    sent = fake.seen[0][1]
    assert sent["reasoning_effort"] == "none" and sent["max_tokens"] == 4096


def test_mentioning_job_title_is_not_a_title_request():
    from localagent.fixes import sidecalls
    req = {"messages": [{"role": "system", "content": "Extract facts such as name and job title."},
                        {"role": "user", "content": "x"}]}
    assert sidecalls.classify(req) is None


def test_app_think_false_is_translated_for_the_server():
    fake = FakeUpstream(sse({"content": "hi"}), kind="ollama")
    chat_req = {"model": "m", "stream": True, "think": False, "messages": [{"role": "user", "content": "hi"}]}
    client(fake).post("/v1/chat/completions", json=chat_req)
    assert fake.seen[0][1]["reasoning_effort"] == "none"


def test_think_true_or_missing_is_left_alone():
    for extra in ({"think": True}, {}):
        fake = FakeUpstream(sse({"content": "hi"}), kind="ollama")
        client(fake).post("/v1/chat/completions", json={"model": "m", "stream": True, **extra,
                                                       "messages": [{"role": "user", "content": "hi"}]})
        assert "reasoning_effort" not in fake.seen[0][1]


def test_observe_turns_think_flag_off_too():
    fake = FakeUpstream(sse({"content": "hi"}), kind="ollama")
    client(fake, prefix=False, verify=False, sidecalls=False, think_flag=False).post(
        "/v1/chat/completions", json={"model": "m", "stream": True, "think": False,
                                      "messages": [{"role": "user", "content": "hi"}]})
    assert "reasoning_effort" not in fake.seen[0][1]


def test_upstream_given_with_v1_suffix():
    from localagent.upstream import base_url
    assert base_url("http://127.0.0.1:11434/v1") == "http://127.0.0.1:11434"
    assert base_url("http://127.0.0.1:11434/v1/") == "http://127.0.0.1:11434"
    assert base_url("http://h:8080") == "http://h:8080"
    fake = FakeUpstream(sse({"content": "x"}))
    app = build_app(Settings(upstream="http://up/v1"), transport=httpx.MockTransport(fake))
    chat(TestClient(app), [{"role": "user", "content": "hi"}])
    assert fake.seen[0][0] == "/v1/chat/completions"


class FlakyUpstream(FakeUpstream):
    """Refuses connections until `up` is set, like a model server that isn't started yet."""
    up = False

    def __call__(self, request):
        if not self.up:
            raise httpx.ConnectError("refused", request=request)
        return super().__call__(request)


def test_unreachable_upstream_gives_clear_502_and_is_redetected_later():
    fake = FlakyUpstream(sse({"content": "t"}), kind="ollama")
    c = client(fake)
    title = {"model": "m", "stream": True, "messages": [
        {"role": "system", "content": "You are a title generator. Output only a title."},
        {"role": "user", "content": "x"}]}
    r = c.post("/v1/chat/completions", json=title)
    assert r.status_code == 502 and "can't reach the model server" in r.json()["error"]["message"]
    fake.up = True                                   # Ollama starts later
    c.post("/v1/chat/completions", json=title)
    assert fake.seen[-1][1]["reasoning_effort"] == "none"   # detected as Ollama, not stuck on "unknown"


def test_gpu_checked_until_a_model_is_loaded_then_never_again():
    calls = []

    class Counting(FakeUpstream):
        def __call__(self, request):
            if request.url.path == "/api/ps":
                calls.append(1)
            return super().__call__(request)

    fake = Counting(*[sse({"content": "a"})] * 4, kind="ollama", vram=5)
    c = client(fake)
    for _ in range(4):
        chat(c, [{"role": "user", "content": "hi"}])
    assert len(calls) == 1


def test_two_sessions_with_the_same_opening_never_share_a_nudge():
    done = sse({"content": "Done."})
    run = sse({"tool_calls": [{"index": 0, "id": "9", "type": "function",
                               "function": {"name": "bash", "arguments": "{}"}}]}, finish="tool_calls")
    fake = FakeUpstream(done, run, run)
    c = client(fake)
    a = edited_history()
    chat(c, a)                                        # session A nudged
    b = edited_history()
    b[2] = {"role": "assistant", "tool_calls": [{"id": "1", "type": "function",
             "function": {"name": "read", "arguments": "{\"path\": \"x.py\"}"}}]}   # B did something else
    b = b + _turn(5, "bash")
    chat(c, b)
    sent = fake.seen[-1][1]["messages"]
    assert not any(m.get("content", "").startswith("Before you finish") for m in sent if m["role"] == "user")


def test_wrap_up_stops_when_the_user_gives_a_new_task():
    done = sse({"content": "Done."})
    run = sse({"tool_calls": [{"index": 0, "id": "9", "type": "function",
                               "function": {"name": "bash", "arguments": "{}"}}]}, finish="tool_calls")
    fake = FakeUpstream(done, run, done, done)
    c = client(fake)
    h = edited_history()
    chat(c, h)                                   # nudged
    for i in range(2, 8):
        h = h + _turn(i, "bash")                 # budget spent
    chat(c, h)
    assert fake.seen[-1][1].get("tool_choice") == "none"
    h = h + [{"role": "assistant", "content": "Done."}, {"role": "user", "content": "now add a --verbose flag"}]
    chat(c, h)                                   # new instruction in the same chat
    sent = fake.seen[-1][1]
    assert "tool_choice" not in sent and "final answer" not in str(sent["messages"][-1]["content"])


def test_failed_nudge_is_not_remembered():
    done = sse({"content": "Done."})

    class DropsSecond(FakeUpstream):
        n = 0

        def __call__(self, request):
            if request.url.path.endswith("/chat/completions"):
                self.n += 1
                if self.n == 2:
                    raise httpx.ConnectError("gone", request=request)
            return super().__call__(request)

    fake = DropsSecond(done, done, done)
    c = client(fake)
    r = chat(c, edited_history())
    assert r.text == done                        # the model's own answer, unchanged
    h = edited_history() + [{"role": "assistant", "content": "Done."}, {"role": "user", "content": "thanks"}]
    chat(c, h)
    msgs = fake.seen[1][1]["messages"]           # the app's next request, as sent on
    assert sum(m.get("content") == "Done." for m in msgs) == 1   # no re-inserted copy


def test_llama_server_still_loading_is_detected_once_ready():
    class Loading(FakeUpstream):
        ready = False

        def __call__(self, request):
            if request.url.path in ("/api/version", "/props", "/api/v0/models") and not self.ready:
                return httpx.Response(503, json={"error": {"message": "Loading model"}})
            return super().__call__(request)

    fake = Loading(sse({"content": "t"}), sse({"content": "t"}), kind="llama.cpp")
    c = client(fake)
    title = {"model": "m", "stream": True, "messages": [
        {"role": "system", "content": "You are a title generator. Output only a title."},
        {"role": "user", "content": "x"}]}
    c.post("/v1/chat/completions", json=title)
    fake.ready = True
    c.post("/v1/chat/completions", json=title)
    assert fake.seen[-1][1]["reasoning_effort"] == "none"   # not stuck on "unknown server"


def test_plain_json_answer_containing_data_colon():
    from localagent.sse import summarize
    body = json.dumps({"choices": [{"message": {"content": "env:\n  data: /var/lib"}, "finish_reason": "stop"}]})
    s = summarize(body)
    assert s.finish == "stop" and s.is_final_answer and "data:" in s.content


def test_requests_for_other_host_names_are_refused():
    fake = FakeUpstream(sse({"content": "x"}))
    from localagent.server import LOOPBACK_HOSTS
    app = build_app(Settings(upstream="http://up"), transport=httpx.MockTransport(fake), allowed_hosts=LOOPBACK_HOSTS)
    ok = TestClient(app, base_url="http://127.0.0.1:4747")
    assert chat(ok, [{"role": "user", "content": "hi"}]).status_code == 200
    evil = TestClient(app, base_url="http://attacker.example:4747")
    assert chat(evil, [{"role": "user", "content": "hi"}]).status_code == 400
    assert len(fake.seen) == 1


def test_odd_max_tokens_on_a_title_does_not_crash():
    fake = FakeUpstream(sse({"content": "t"}), kind="llama.cpp")
    r = client(fake).post("/v1/chat/completions", json={"model": "m", "stream": True, "max_tokens": "lots", "messages": [
        {"role": "system", "content": "You are a title generator. Output only a title."},
        {"role": "user", "content": "x"}]})
    assert r.status_code == 200 and fake.seen[-1][1]["max_tokens"] == 64


def test_one_line_per_request_when_logging(capsys):
    fake = FakeUpstream(sse({"content": "x"}))
    app = build_app(Settings(upstream="http://up", log=True), transport=httpx.MockTransport(fake))
    chat(TestClient(app), [{"role": "user", "content": "hi"}])
    err = capsys.readouterr().err
    assert "#1" in err and "fixes: -" in err


def test_gpu_advice_fits_the_platform():
    from localagent import checks
    assert "OLLAMA_IGPU_ENABLE" in checks.gpu_message("win32") and "OLLAMA_IGPU_ENABLE" in checks.gpu_message("linux")
    mac = checks.gpu_message("darwin")
    assert "Apple Silicon" in mac and "OLLAMA_IGPU_ENABLE" not in mac


def test_version_flag(capsys):
    import pytest
    from localagent.cli import main
    with pytest.raises(SystemExit):
        main(["--version"])
    assert capsys.readouterr().out.startswith("localagent ")


def test_chat_trace_records_the_status(tmp_path):
    """doctor tells an error from a hang-up by the status (review finding: it was missing)."""
    import json as _json
    trace = tmp_path / "t.jsonl"

    def up(request):
        if request.url.path in ("/api/version", "/props", "/api/v0/models"):
            return httpx.Response(404)
        return httpx.Response(500, json={"error": {"message": "model failed to load"}})
    c = TestClient(build_app(Settings(upstream="http://up", trace_path=str(trace)), transport=httpx.MockTransport(up)))
    r = c.post("/v1/chat/completions", json={"model": "m", "stream": True, "messages": [{"role": "user", "content": "hi"}]})
    assert r.status_code == 500
    assert _json.loads(trace.read_text(encoding="utf-8").splitlines()[0])["status"] == 500


def test_requests_from_other_web_pages_are_refused_before_any_work(tmp_path):
    """Security review: a page can POST text/plain JSON to 127.0.0.1 without a CORS preflight."""
    seen = []

    def up(request):
        seen.append(request.url.path)
        return httpx.Response(404, stream=httpx.ByteStream(b"{}"))
    trace = tmp_path / "t.jsonl"
    from localagent.server import LOOPBACK_HOSTS
    c = TestClient(build_app(Settings(upstream="http://up", trace_path=str(trace)), transport=httpx.MockTransport(up),
                             allowed_hosts=LOOPBACK_HOSTS), base_url="http://127.0.0.1:4747")
    body = '{"model": "m", "messages": [{"role": "user", "content": "INJECTED"}]}'
    for origin in ("https://evil.example", "null", "http://127.0.0.1.evil.example", "http://localhost:evil"):
        r = c.post("/v1/chat/completions", content=body, headers={"content-type": "text/plain", "origin": origin})
        assert r.status_code == 403, origin
    assert not seen and not trace.exists()
    from localagent.server import local_origin
    assert local_origin("http://localhost:3000") and local_origin("http://127.0.0.1:8080") and local_origin("http://[::1]:5173")
    assert c.get("/v1/models", headers={"origin": "http://localhost:3000"}).status_code == 404   # a local web app gets through
    assert seen == ["/v1/models"]


def test_odd_values_from_server_or_app_break_nothing(tmp_path):
    """Security review: a string token count or non-object timings from the server must not
    lose the trace record; non-object messages from the app must not give a 500."""
    trace = tmp_path / "t.jsonl"
    odd = ('data: {"choices":[{"index":0,"delta":{"content":"ok"},"finish_reason":"stop"}],'
           '"timings":{"prompt_n":"\u001b[2J","cache_n":[1]}}\n\ndata: {"timings":"x","choices":[]}\n\ndata: [DONE]\n\n')

    def up(request):
        if request.url.path in ("/api/version", "/props", "/api/v0/models"):
            return httpx.Response(404)
        return httpx.Response(200, stream=httpx.ByteStream(odd.encode()), headers={"content-type": "text/event-stream"})
    c = TestClient(build_app(Settings(upstream="http://up", trace_path=str(trace)), transport=httpx.MockTransport(up)))
    tools = [{"type": "function", "function": {"name": "bash"}}]
    for msgs in ([{"role": "user", "content": "hi"}], [1, {"role": "user", "content": "hi"}], ["x"], []):
        r = c.post("/v1/chat/completions", json={"model": "m", "stream": True, "tools": tools, "messages": msgs})
        assert r.status_code == 200, msgs
    # the two well-formed ones are traced despite the odd numbers; the malformed ones went through untouched
    assert len(trace.read_text(encoding="utf-8").splitlines()) == 2


def test_app_hanging_up_before_the_first_byte_is_traced(tmp_path):
    """Review finding: such requests weren't traced, so doctor's timeout check missed them."""
    import asyncio as _a
    from localagent.server import build_app as _b
    trace = tmp_path / "t.jsonl"

    async def slow(request):
        if request.url.path in ("/api/version", "/props", "/api/v0/models"):
            return httpx.Response(404)
        await _a.sleep(30)
        return httpx.Response(200, json={})

    app = _b(Settings(upstream="http://up", trace_path=str(trace)), transport=httpx.MockTransport(slow))
    body = json.dumps({"model": "m", "stream": True, "messages": [{"role": "user", "content": "hi"}]}).encode()
    sent = []

    async def run():
        msgs = [{"type": "http.request", "body": body, "more_body": False}, {"type": "http.disconnect"}]

        async def receive():
            if msgs:
                return msgs.pop(0)
            await _a.sleep(3600)

        async def send(m):
            sent.append(m)
        scope = {"type": "http", "method": "POST", "path": "/v1/chat/completions", "raw_path": b"/v1/chat/completions",
                 "query_string": b"", "headers": [(b"host", b"127.0.0.1:4747"), (b"content-type", b"application/json")],
                 "scheme": "http", "server": ("127.0.0.1", 4747), "client": ("127.0.0.1", 1), "root_path": "",
                 "http_version": "1.1"}
        await _a.wait_for(app(scope, receive, send), 10)
    _a.run(run())
    rec = json.loads(trace.read_text(encoding="utf-8").splitlines()[0])
    assert rec["status"] == 499 and rec["response"] == ""


def test_huge_request_bodies_are_refused(monkeypatch):
    import localagent.server as srv
    monkeypatch.setattr(srv, "MAX_BODY", 1000)
    seen = []
    c = TestClient(build_app(Settings(upstream="http://up"), transport=httpx.MockTransport(
        lambda r: seen.append(r.url.path) or httpx.Response(404))))
    r = c.post("/v1/chat/completions", content=b"x" * 2000, headers={"content-type": "application/json"})
    assert r.status_code == 413 and not seen

    def chunks():
        for _ in range(5):
            yield b"y" * 400
    r = c.post("/v1/chat/completions", content=chunks(), headers={"content-type": "application/json"})
    assert r.status_code == 413 and not seen


def test_origin_check_also_on_when_bound_to_the_network():
    """Security re-review: with --host 0.0.0.0 the proxy also answers on 127.0.0.1."""
    seen = []
    c = TestClient(build_app(Settings(upstream="http://up"), transport=httpx.MockTransport(
        lambda r: seen.append(r.url.path) or httpx.Response(404, stream=httpx.ByteStream(b"{}")))))   # allowed_hosts=None
    assert c.post("/api/pull", content=b"{}", headers={"origin": "https://evil.example"}).status_code == 403
    assert c.get("/api/tags", headers={"origin": "http://192.168.1.5:3000"}).status_code == 404   # a LAN web UI
    assert seen == ["/api/tags"]
    from localagent.server import local_origin
    assert not local_origin("http://192.168.1.5:3000") and local_origin("http://192.168.1.5:3000", lan=True)


def test_malformed_tools_and_string_counts_break_nothing(tmp_path):
    trace = tmp_path / "t.jsonl"
    odd = 'data: {"choices":[{"index":0,"delta":{"content":"ok"},"finish_reason":"stop"}],"timings":{"prompt_n":"abc"},"usage":{"prompt_tokens":"x"}}\n\ndata: [DONE]\n\n'

    def up(request):
        if request.url.path in ("/api/version", "/props", "/api/v0/models"):
            return httpx.Response(404)
        return httpx.Response(200, stream=httpx.ByteStream(odd.encode()), headers={"content-type": "text/event-stream"})
    c = TestClient(build_app(Settings(upstream="http://up", trace_path=str(trace)), transport=httpx.MockTransport(up)))
    bash = [{"type": "function", "function": {"name": "bash"}}]
    for body in ({"tools": [1], "messages": [{"role": "user", "content": "hi"}]},
                 {"tools": bash, "messages": [{"role": "assistant", "tool_calls": [1]}, {"role": "user", "content": "hi"}]},
                 {"tools": bash, "messages": [{"role": "assistant", "tool_calls": [{"function": "x"}]}, {"role": "user", "content": "hi"}]},
                 {"tools": bash, "messages": [{"role": "assistant", "content": [{"type": "tool_use", "name": 1, "input": "zz"}]},
                                              {"role": "user", "content": "hi"}]},
                 {"tools": bash, "messages": [{"role": "user", "content": "hi"}]}):
        assert c.post("/v1/chat/completions", json={"model": "m", "stream": True, **body}).status_code == 200, body
        assert c.post("/v1/messages", json={"model": "m", "stream": True, "max_tokens": 5, **body}).status_code == 200, body
    assert len(trace.read_text(encoding="utf-8").splitlines()) >= 3     # string counts no longer lose the record
