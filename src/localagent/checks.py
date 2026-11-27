"""Setup problems we can see from the traffic, with the exact fix.

These are not fixed by the proxy (they live in the server's configuration),
so they are reported: once on the console while serving, and by `doctor`.
"""
from __future__ import annotations

import json

from .sse import Summary

CHARS_PER_TOKEN = 4  # rough; real text/code is 3-5, and we only flag a 2x gap


def estimate_tokens(req: dict) -> int:
    chars = len(json.dumps(req.get("messages") or [], ensure_ascii=False))
    chars += len(json.dumps(req.get("tools") or [], ensure_ascii=False))
    return chars // CHARS_PER_TOKEN


def tokens_seen(s: Summary) -> int | None:
    def num(v) -> int:          # the server's numbers; a buggy or hostile one may send anything
        return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else 0
    t = s.timings if isinstance(s.timings, dict) else {}
    u = s.usage if isinstance(s.usage, dict) else {}
    if "prompt_n" in t:
        return num(t.get("prompt_n")) + num(t.get("cache_n"))
    if num(u.get("prompt_tokens")):
        return num(u["prompt_tokens"])
    return None


def truncation(req: dict, s: Summary) -> tuple[int, int] | None:
    """(estimated, seen) if the server evidently dropped most of the prompt."""
    seen = tokens_seen(s)
    est = estimate_tokens(req)
    if seen is None or est < 2000 or seen >= est / 2:
        return None
    return est, seen


def truncation_message(est: int, seen: int, server: str) -> str:
    fix = ("Ollama's default context is 4096 tokens. Set OLLAMA_CONTEXT_LENGTH=32768 (or more) "
           "in the environment and restart Ollama." if server == "ollama" else
           "Raise the server's context size (e.g. llama-server -c 32768).")
    return (f"PROBLEM context: the agent sent ~{est:,} tokens but the model saw only {seen:,}. "
            f"The server is cutting the prompt, so the model loses the agent's instructions and tools. {fix}")


IGPU_ADVICE = ("On Intel/AMD integrated GPUs Ollama skips the GPU unless you set OLLAMA_IGPU_ENABLE=1 and "
               "restart it (check with `ollama ps`: PROCESSOR should not say 100% CPU).")
MAC_ADVICE = ("On Apple Silicon Ollama uses the GPU by itself, so this usually means the model plus its context "
              "doesn't fit in the memory macOS gives the GPU: try a smaller model, quantization or context. On "
              "Intel Macs Ollama runs on the CPU only.")
IGPU_MESSAGE = "PROBLEM gpu: Ollama is running this model on the CPU only. " + IGPU_ADVICE
MAC_GPU_MESSAGE = "PROBLEM gpu: Ollama is running this model on the CPU only (check with `ollama ps`). " + MAC_ADVICE


def gpu_advice(platform: str | None = None) -> str:
    """What to do about Ollama running on the CPU only, for the machine localagent runs on."""
    import sys
    return MAC_ADVICE if (platform or sys.platform) == "darwin" else IGPU_ADVICE


def gpu_message(platform: str | None = None) -> str:
    """The CPU-only warning, with advice for the machine localagent runs on
    (normally the same machine as Ollama)."""
    import sys
    return MAC_GPU_MESSAGE if (platform or sys.platform) == "darwin" else IGPU_MESSAGE
