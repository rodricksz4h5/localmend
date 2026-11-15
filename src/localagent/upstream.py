"""Which kind of server is upstream, and how to turn thinking off on it.

Thinking models (Qwen3.x, DeepSeek-R1 style, gpt-oss) are switched off
differently per server, and an ignored switch is worse than none for side calls:
the output cap is spent on reasoning and the answer comes back empty.

Measured (Qwen3.5-4B, title request):
  llama.cpp: chat_template_kwargs.enable_thinking=false  OK; reasoning_effort="none"  OK
  Ollama:    chat_template_kwargs                     ignored; reasoning_effort="none"  OK
vLLM/SGLang read chat_template_kwargs; some vLLM versions reject reasoning_effort
"none", so it is only sent to servers known to accept it.
"""
from __future__ import annotations

import httpx

LLAMACPP, OLLAMA, OTHER = "llama.cpp", "ollama", "other"


async def detect(client: httpx.AsyncClient) -> str:
    try:
        r = await client.get("/api/version", timeout=5)
        if r.status_code == 200 and "version" in r.json():
            return OLLAMA
    except (httpx.HTTPError, ValueError):
        pass
    try:
        r = await client.get("/props", timeout=5)
        if r.status_code == 200 and "default_generation_settings" in r.json():
            return LLAMACPP
    except (httpx.HTTPError, ValueError):
        pass
    return OTHER


def thinking_off(req: dict, kind: str) -> None:
    req["chat_template_kwargs"] = {**(req.get("chat_template_kwargs") or {}), "enable_thinking": False}
    if kind in (LLAMACPP, OLLAMA):
        req["reasoning_effort"] = "none"


async def ollama_cpu_only(client: httpx.AsyncClient) -> bool:
    """True if Ollama has a model loaded with nothing on the GPU (`ollama ps`: 100% CPU)."""
    try:
        r = await client.get("/api/ps", timeout=5)
        models = r.json().get("models") or []
    except (httpx.HTTPError, ValueError):
        return False
    return bool(models) and all(not m.get("size_vram") for m in models)
