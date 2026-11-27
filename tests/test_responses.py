"""Responses API (Codex CLI): read for doctor, and sysmerge for strict templates."""
import json

import httpx
from starlette.testclient import TestClient

from localagent import responses as R
from localagent.doctor import diagnose, load
from localagent.server import Settings, build_app


def codex_request(*extra):
    """Shaped like Codex CLI 0.144: instructions, then a developer message, then the user's."""
    return {"model": "qwen", "stream": True, "instructions": "You are Codex.",
            "input": [{"type": "message", "role": "developer", "content": [{"type": "input_text", "text": "<permissions>"}]},
                      {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "fix the bug"}]},
                      *extra],
            "tools": [{"type": "function", "name": "shell_command"}, {"type": "web_search"}]}


def sse(*events):
    return "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events)


def completed(output, timings=None):
    e = {"type": "response.completed", "response": {"status": "completed", "output": output,
                                                    "usage": {"input_tokens": 10}}}
    if timings:
        e["timings"] = timings
    return e


def test_to_chat():
    edit = {"type": "function_call", "name": "apply_patch", "call_id": "c1", "arguments": '{"path": "app.py"}'}
    out = {"type": "function_call_output", "call_id": "c1", "output": "ok"}
    chat = R.to_chat(codex_request(edit, out))
    assert [m["role"] for m in chat["messages"]] == ["system", "system", "user", "assistant", "tool"]
    assert chat["messages"][3]["tool_calls"][0]["function"]["name"] == "apply_patch"
    assert [t["function"]["name"] for t in chat["tools"]] == ["shell_command", "web_search"]
    assert R.to_chat({"input": "hi"})["messages"] == [{"role": "user", "content": "hi"}]


def test_summarize_stream_and_json():
    msg = {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "Done."}]}
    think = {"type": "reasoning", "content": [{"type": "reasoning_text", "text": "hmm"}]}
    call = {"type": "function_call", "name": "shell_command", "arguments": '{"command": "pytest"}'}
    s = R.summarize(sse({"type": "response.output_text.delta", "delta": "Do"},
                        completed([think, msg], {"prompt_n": 5, "cache_n": 100})))
    assert (s.content, s.reasoning, s.finish, s.timings["cache_n"]) == ("Done.", "hmm", "stop", 100)
    assert s.is_final_answer
    s = R.summarize(json.dumps({"status": "completed", "output": [call]}))
    assert s.finish == "tool_calls" and s.tool_calls[0]["name"] == "shell_command"


def test_merge_moves_developer_message_into_instructions():
    req = codex_request()
    assert R.mid_system(req) == [0]
    assert R.merge(req)
    assert req["instructions"] == "You are Codex.\n\n<permissions>"
    assert [it["role"] for it in req["input"]] == ["user"]
    assert not R.mid_system(req) and not R.merge(req)


def test_merge_later_developer_message_becomes_a_note_in_place():
    req = codex_request({"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "a"}]},
                        {"type": "message", "role": "developer", "content": "late note"},
                        {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "next"}]})
    R.merge(req)
    assert [it["role"] for it in req["input"]] == ["user", "assistant", "user"]
    first = req["input"][2]["content"][0]["text"]
    assert first.startswith("<system-reminder>\nlate note") and req["input"][2]["content"][1]["text"] == "next"


def test_without_instructions_one_leading_developer_message_is_fine():
    req = {"input": [{"type": "message", "role": "developer", "content": "d"},
                     {"type": "message", "role": "user", "content": "u"}]}
    assert R.mid_system(req) == []


class StrictResponses:
    """llama-server /v1/responses with a Qwen3.x template: 500 when a developer message
    follows the instructions."""

    def __init__(self):
        self.seen = []

    def __call__(self, request):
        if request.url.path in ("/api/version", "/props", "/api/v0/models"):
            return httpx.Response(404)
        body = json.loads(request.content)
        self.seen.append(body)
        if body.get("instructions") and any(it.get("role") in ("system", "developer") for it in body["input"]):
            return httpx.Response(500, json={"error": {"message": "System message must be at the beginning."}})
        msg = {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "ok"}]}
        return httpx.Response(200, text=sse(completed([msg], {"prompt_n": 3, "cache_n": 50})),
                              headers={"content-type": "text/event-stream"})


def test_codex_request_fixed_after_one_rejection_then_up_front(tmp_path):
    up = StrictResponses()
    trace = tmp_path / "t.jsonl"
    c = TestClient(build_app(Settings(upstream="http://up", trace_path=str(trace)), transport=httpx.MockTransport(up)))
    r = c.post("/v1/responses", json=codex_request())
    assert r.status_code == 200 and "response.completed" in r.text
    assert len(up.seen) == 2                       # rejected once, retried fixed
    assert c.post("/v1/responses", json=codex_request()).status_code == 200
    assert len(up.seen) == 3                       # remembered: fixed before sending
    rec = json.loads(trace.read_text(encoding="utf-8").splitlines()[0])
    assert rec["fixes"] == ["sysmerge"] and rec["request"]["input"][0]["role"] == "developer"   # trace keeps the original
    out = "\n".join(diagnose(load(str(trace))))
    assert "2 requests" in out and "fixes active in this trace: sysmerge" in out


def test_sysmerge_off_passes_the_error_back():
    up = StrictResponses()
    c = TestClient(build_app(Settings(upstream="http://up", sysmerge=False), transport=httpx.MockTransport(up)))
    assert c.post("/v1/responses", json=codex_request()).status_code == 500 and len(up.seen) == 1


def test_doctor_flags_unverified_finish_in_codex_trace(tmp_path):
    edit = {"type": "function_call", "name": "apply_patch", "call_id": "c1",
            "arguments": json.dumps({"input": "*** Update File: app.py"})}
    out = {"type": "function_call_output", "call_id": "c1", "output": "ok"}
    msg = {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "Done."}]}
    rec = {"path": "/v1/responses", "total_s": 5, "fixes": [], "request": codex_request(edit, out),
           "response": sse(completed([msg]))}
    p = tmp_path / "t.jsonl"
    p.write_text(json.dumps(rec), encoding="utf-8")
    out = "\n".join(diagnose(load(str(p))))
    assert "PROBLEM unverified finish: 1" in out
    assert "verify fix doesn't cover the Responses API" in out and "do: run your app" not in out   # review finding


def test_report_lists_codex_requests(tmp_path, capsys):
    from types import SimpleNamespace
    from localagent.cli import report
    call = {"type": "function_call", "name": "shell_command", "arguments": "{}"}
    rec = {"path": "/v1/responses", "total_s": 2.5, "fixes": ["sysmerge"], "request": codex_request(),
           "response": sse(completed([call], {"prompt_n": 7, "cache_n": 90}))}
    p = tmp_path / "t.jsonl"
    p.write_text(json.dumps(rec), encoding="utf-8")
    report(SimpleNamespace(trace=str(p)))
    out = capsys.readouterr().out
    assert "read=     7 cached=    90" in out and "sysmerge" in out and "shell_command" in out


def test_summarize_survives_odd_json():
    """Review finding: non-object JSON crashed doctor and lost the trace record."""
    for raw in ['data: null\n\n', 'data: 1\n\n', json.dumps({"output": ["x"]}), json.dumps([1, 2]),
                'data: ' + json.dumps({"type": "response.completed", "response": "x"}) + "\n\n",
                'data: ' + json.dumps({"type": "response.output_text.delta", "delta": 5}) + "\n\n",
                json.dumps({"output": [{"type": "message", "content": 7}], "usage": "x", "timings": 3})]:
        R.summarize(raw)
    assert R.to_chat({"input": [1, {"type": "message", "role": "user", "content": 3}], "tools": ["x"]})["messages"][0]["content"] == ""
