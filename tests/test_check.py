"""`localagent check` against fake llama.cpp and Ollama servers."""
import json

import httpx

from localagent.check import run


def sse(text="ok", reasoning="", timings=None, usage=None) -> str:
    delta = {"content": text}
    if reasoning:
        delta["reasoning_content"] = reasoning
    out = f"data: {json.dumps({'choices': [{'index': 0, 'delta': delta}]})}\n\n"
    out += f"data: {json.dumps({'choices': [], 'timings': timings, 'usage': usage})}\n\n"
    return out + "data: [DONE]\n\n"


def server(kind, *, ctx=32768, reuse=True, strict_template=False, ignores_think=False, gpu=True, too_long=False):
    seen = []

    def handle(req: httpx.Request) -> httpx.Response:
        p = req.url.path
        if p == "/api/version":
            return httpx.Response(200, json={"version": "0.40.17"}) if kind == "ollama" else httpx.Response(404)
        if p == "/props":
            return (httpx.Response(200, json={"default_generation_settings": {"n_ctx": ctx}})
                    if kind == "llama.cpp" else httpx.Response(404))
        if p == "/api/ps":
            return httpx.Response(200, json={"models": [{"name": "m:4b", "context_length": ctx,
                                                         "size_vram": 1 if gpu else 0}]})
        if p == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "m:4b"}]})
        if p != "/v1/chat/completions":
            return httpx.Response(200, text="ok")
        body = json.loads(req.content)
        seen.append(body)
        msgs = body["messages"]
        if strict_template and any(m["role"] == "system" for m in msgs[1:]):
            return httpx.Response(500, json={"error": {"message": "System message must be at the beginning."}})
        big = len(msgs[0]["content"]) > 2000
        if big and too_long:
            return httpx.Response(400, json={"error": {"message": "the prompt is longer than the context length"}})
        if body.get("think") is False:
            return httpx.Response(200, text=sse("4", reasoning="Let me add 2 and 2..." if ignores_think else ""))
        if not big:
            return httpx.Response(200, text=sse())
        repeat = sum(len(b["messages"][0]["content"]) > 2000 for b in seen) > 1
        reused = 1800 if repeat and reuse else 0
        if kind == "llama.cpp":
            t = {"prompt_n": 2000 - reused, "cache_n": reused, "prompt_ms": (2000 - reused) * 10}
            return httpx.Response(200, text=sse(timings=t))
        t = {"prompt_n": 2000, "prompt_ms": (2000 - reused) * 10}
        u = {"prompt_tokens": 2000, "prompt_tokens_details": {"cached_tokens": reused}}
        return httpx.Response(200, text=sse(timings=t, usage=u))

    return httpx.Client(base_url="http://up", transport=httpx.MockTransport(handle)), seen


def check(client):
    out = []
    problems = run("http://up", client=client, say=out.append)
    return problems, "\n".join(out)


def test_a_good_llamacpp_server_passes():
    problems, out = check(server("llama.cpp")[0])
    assert problems == [], out
    assert "ok server: llama.cpp" in out and "ok context: 32,768" in out
    assert "reads 100 prompt tokens/s" in out and "~140 s to read" in out
    assert "reused 1,800 of 2,000 tokens" in out


def test_llamacpp_problems_each_say_what_to_do():
    problems, out = check(server("llama.cpp", ctx=8192, reuse=False, strict_template=True, ignores_think=True)[0])
    assert [p.split(":")[0] for p in problems] == ["context", "cache", "chat template", "thinking"]
    assert "llama-server -c 32768" in out
    assert "localagent serve" in out and "ANTHROPIC_MODEL=claude-sonnet-4-5" in out
    assert out.count("  do: ") == 4


def test_ollama_reads_its_own_reuse_count_and_settings():
    client, seen = server("ollama", ctx=4096, reuse=False, gpu=False)
    problems, out = check(client)
    assert seen[0]["model"] == "m:4b"                      # picked the loaded model
    assert seen[0]["stream_options"] == {"include_usage": True}
    assert [p.split(":")[0] for p in problems] == ["context", "cache", "gpu"]
    assert "OLLAMA_CONTEXT_LENGTH=32768" in out and "reused 0 of 2,000 tokens" in out


def test_ollama_reuse_is_ok():
    problems, out = check(server("ollama")[0])
    assert problems == [] and "reused 1,800 of 2,000" in out


def test_a_prompt_the_server_refuses_is_reported_not_a_crash():
    problems, out = check(server("ollama", ctx=4096, too_long=True)[0])
    assert "?  speed and cache" in out and "HTTP 400" in out
    assert [p.split(":")[0] for p in problems] == ["context"]


def test_nothing_listening():
    def down(req):
        raise httpx.ConnectError("refused")
    problems, out = check(httpx.Client(base_url="http://up", transport=httpx.MockTransport(down)))
    assert problems == ["server"] and "Start llama-server or Ollama" in out


def test_serve_prints_the_doctor_report_when_stopped(tmp_path, capsys):
    from localagent.cli import _report_on_exit
    _report_on_exit(None)
    _report_on_exit(str(tmp_path / "missing.jsonl"))
    assert capsys.readouterr().out == ""                  # nothing recorded: say nothing
    p = tmp_path / "t.jsonl"
    q = {"model": "m", "messages": [{"role": "system", "content": "S"}, {"role": "user", "content": "u"}]}
    p.write_text(json.dumps({"path": "/v1/chat/completions", "total_s": 3, "request": q, "response": sse()}),
                 encoding="utf-8")
    _report_on_exit(str(p))
    out = capsys.readouterr().out
    assert "localagent doctor" in out and "1 requests, 1 sessions" in out
