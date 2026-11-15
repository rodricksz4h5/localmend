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


def base_url(url: str) -> str:
    """Accept the server address with or without a trailing /v1: apps are usually
    configured with ".../v1", and the proxy adds the /v1 path itself."""
    url = url.strip().rstrip("/")
    return url[:-3] if url.endswith("/v1") else url


async def detect(client: httpx.AsyncClient) -> str | None:
    """Server kind, or None if the server could not be reached (try again later)."""
    reached = False
    try:
        r = await client.get("/api/version", timeout=5)
        reached = True
        if r.status_code == 200 and "version" in r.json():
            return OLLAMA
    except httpx.TransportError:
        pass
    except (httpx.HTTPError, ValueError):
        reached = True
    try:
        r = await client.get("/props", timeout=5)
        reached = True
        if r.status_code == 200 and "default_generation_settings" in r.json():
            return LLAMACPP
    except httpx.TransportError:
        pass
    except (httpx.HTTPError, ValueError):
        reached = True
    return OTHER if reached else None


def thinking_off(req: dict, kind: str) -> None:
    req["chat_template_kwargs"] = {**(req.get("chat_template_kwargs") or {}), "enable_thinking": False}
    if kind in (LLAMACPP, OLLAMA):
        req["reasoning_effort"] = "none"


async def ollama_cpu_only(client: httpx.AsyncClient) -> bool | None:
    """True if Ollama's loaded models have nothing on the GPU (`ollama ps`: 100% CPU),
    False if they use the GPU, None if nothing is loaded yet (ask again later)."""
    try:
        r = await client.get("/api/ps", timeout=5)
        models = r.json().get("models") or []
    except (httpx.HTTPError, ValueError, AttributeError):
        return None
    if not models:
        return None
    return all(not m.get("size_vram") for m in models)
