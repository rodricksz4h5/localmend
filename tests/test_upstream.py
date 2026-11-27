"""Telling servers apart, and their no-thinking switch."""
import asyncio

import httpx

from localagent import upstream


def lm_studio(request):
    """LM Studio 0.4.29: an error object for Ollama's and llama.cpp's paths, its own model list."""
    if request.url.path == "/api/v0/models":
        return httpx.Response(200, json={"data": [{"id": "qwen", "type": "llm", "state": "loaded",
                                                   "loaded_context_length": 24576}]})
    return httpx.Response(200, json={"error": f"Unexpected endpoint or method. (GET {request.url.path})"})


def detect(handler):
    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://up") as c:
            return await upstream.detect(c)
    return asyncio.run(go())


def test_lm_studio_is_detected_not_mistaken_for_ollama():
    assert detect(lm_studio) == upstream.LMSTUDIO


def test_unknown_server_is_other():
    assert detect(lambda r: httpx.Response(404)) == upstream.OTHER


def test_lm_studio_gets_reasoning_effort_none():
    """LM Studio ignores chat_template_kwargs; only reasoning_effort "none" turns thinking off."""
    req = {}
    upstream.thinking_off(req, upstream.LMSTUDIO)
    assert req["reasoning_effort"] == "none"
    other = {}
    upstream.thinking_off(other, upstream.OTHER)
    assert "reasoning_effort" not in other      # some vLLM versions reject it


def test_check_reads_lm_studio_context():
    from localagent import check
    s = check.Server("http://up", "qwen", httpx.Client(transport=httpx.MockTransport(lm_studio), base_url="http://up"))
    s.kind = check._detect(s)
    assert s.kind == upstream.LMSTUDIO and check._context(s) == 24576
