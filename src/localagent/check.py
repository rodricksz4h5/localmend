"""`localagent check`: test the model server the way a coding agent will use it.

About a minute, no agent needed. Each finding says what it costs and what to do,
cheapest cure first (a server or app setting), a localagent fix second.
"""
from __future__ import annotations

import random
import time

import httpx

from . import checks, upstream
from .fixes import sysmerge
from .sse import summarize

AGENT_PROMPT = 14_000     # tokens an agent sends per request (Claude Code ~13-22k, OpenCode ~10-14k)
MIN_CTX = 32_768
SHARED = 160              # lines of shared prompt start in the reuse test (~2k tokens: fits a 4k context)


def _shared_text(seed: int) -> str:
    rnd = random.Random(seed)
    words = ("server model prompt cache token agent file test python value check list"
             " write read error session system tool answer result time line").split()
    return "\n".join(f"Note {i}: " + " ".join(rnd.choice(words) for _ in range(5)) for i in range(SHARED))


class Server:
    def __init__(self, url: str, model: str | None, client: httpx.Client | None = None):
        self.c = client or httpx.Client(base_url=upstream.base_url(url), timeout=600)
        self.model = model
        self.kind = upstream.OTHER

    def get(self, path: str, timeout: float = 5):
        try:
            r = self.c.get(path, timeout=timeout)
            return r.json() if r.status_code == 200 else None
        except (httpx.HTTPError, ValueError):
            return None

    def chat(self, messages: list, max_tokens: int = 1, **extra) -> tuple[int, str, float]:
        """(status, raw body, seconds). Streamed, like an agent does."""
        body = {"model": self.model or "local", "messages": messages, "max_tokens": max_tokens,
                "stream": True, "stream_options": {"include_usage": True}, "temperature": 0, **extra}
        t0 = time.time()
        with self.c.stream("POST", "/v1/chat/completions", json=body) as r:
            raw = r.read().decode("utf-8", "replace")
        return r.status_code, raw, time.time() - t0


def _detect(s: Server) -> str:
    v = s.get("/api/version")
    if isinstance(v, dict) and "version" in v:       # LM Studio answers this path with an error object
        return upstream.OLLAMA
    props = s.get("/props")
    if isinstance(props, dict) and "default_generation_settings" in props:
        return upstream.LLAMACPP
    models = s.get("/api/v0/models")
    if isinstance(models, dict) and isinstance(models.get("data"), list):
        return upstream.LMSTUDIO
    return upstream.OTHER


def _ollama_model(s: Server) -> str | None:
    for path in ("/api/ps", "/api/tags"):
        j = s.get(path)
        models = j.get("models") or [] if isinstance(j, dict) else []
        if models:
            return models[0].get("name") or models[0].get("model")
    return None


def _context(s: Server) -> int | None:
    if s.kind == upstream.LLAMACPP:
        p = s.get("/props", timeout=30) or {}     # can be slow while the server finishes a request
        n = (p.get("default_generation_settings") or {}).get("n_ctx")
        return int(n) if n else None
    if s.kind == upstream.OLLAMA:
        for m in (s.get("/api/ps") or {}).get("models") or []:
            if m.get("context_length"):
                return int(m["context_length"])
    if s.kind == upstream.LMSTUDIO:
        loaded = [m for m in (s.get("/api/v0/models") or {}).get("data") or []
                  if isinstance(m, dict) and m.get("state") == "loaded" and m.get("loaded_context_length")]
        m = next((m for m in loaded if m.get("id") == s.model), None if s.model else (loaded[0] if loaded else None))
        return int(m["loaded_context_length"]) if m else None
    return None


def _read(raw: str, wall: float) -> tuple[float, int | None, int | None]:
    """(seconds spent reading the prompt, prompt tokens in all, tokens reused from the cache)
    from the server's own numbers. llama.cpp's prompt_n counts only what it read and cache_n
    the rest; Ollama's prompt_n is the whole prompt and the reused part is in usage."""
    s = summarize(raw)
    t, u = s.timings or {}, s.usage or {}
    secs = float(t["prompt_ms"]) / 1000 if "prompt_ms" in t else wall
    cached = (u.get("prompt_tokens_details") or {}).get("cached_tokens")
    if "cache_n" in t:
        n, reused = int(t.get("prompt_n") or 0), int(t["cache_n"])
        return secs, n + reused, reused
    total = t.get("prompt_n") or u.get("prompt_tokens")
    return secs, int(total) if total else None, int(cached) if cached is not None else None


def run(url: str, model: str | None = None, client: httpx.Client | None = None, say=print) -> list[str]:
    """Run every check, printing as it goes. Returns the PROBLEM lines (empty = all ok)."""
    s = Server(url, model, client)
    problems: list[str] = []

    def problem(text: str, do: str) -> None:
        problems.append(text)
        say("PROBLEM " + text)
        say("  do: " + do)

    # 1. reachable, which server, which model
    try:
        s.c.get("/", timeout=5)
    except httpx.HTTPError:
        say(f"PROBLEM server: nothing answers at {url}. Start llama-server or Ollama first, "
            "or pass its address with --upstream.")
        return ["server"]
    s.kind = _detect(s)
    if s.kind == upstream.OLLAMA and not s.model:
        s.model = _ollama_model(s)
        if not s.model:
            say("PROBLEM model: Ollama has no models. Pull one first, e.g. `ollama pull qwen3.5:4b`.")
            return ["model"]
    say(f"ok server: {s.kind} at {url}" + (f", model {s.model}" if s.model else ""))

    st, raw, _ = s.chat([{"role": "user", "content": "Say ok."}])   # loads the model, so timings below are fair
    if st != 200:
        say(f"PROBLEM server: a plain chat request failed with HTTP {st}: {raw[:200]}")
        return problems + ["chat"]

    # 2. context size (now that Ollama has the model loaded)
    ctx = _context(s)
    if ctx and ctx < MIN_CTX:
        fix = ("set OLLAMA_CONTEXT_LENGTH=32768 and restart Ollama (or raise it in the app's Settings)"
               if s.kind == upstream.OLLAMA else
               "load the model with a bigger context: in LM Studio's load settings, or `lms load <model> -c 32768`"
               if s.kind == upstream.LMSTUDIO else "start the server with a bigger context, e.g. llama-server -c 32768")
        problem(f"context: {ctx:,} tokens. Coding agents send 10-22k tokens per request before any work, so "
                "the prompt gets cut or the agent runs out of room.", fix)
    elif ctx:
        say(f"ok context: {ctx:,} tokens.")
    else:
        say("?  context: the server doesn't say. Agents need 32k or more.")

    # 3. prompt reading speed + reuse of a shared prompt start (what a new session needs)
    shared = _shared_text(random.randrange(1 << 30))   # fresh text, so nothing is cached from before
    first = [{"role": "system", "content": "You are a coding agent.\n" + shared},
             {"role": "user", "content": "Task A: say ok."}]
    second = [first[0], {"role": "user", "content": "Task B: say yes."}]
    st1, raw, wall = s.chat(first)
    st2, raw2, wall2 = s.chat(second)
    if st1 != 200 or st2 != 200:
        say(f"?  speed and cache: a ~2k-token prompt failed with HTTP {st1 if st1 != 200 else st2}, so these "
            f"weren't tested: {(raw if st1 != 200 else raw2)[:160]}")
    else:
        t1, total1, reused1 = _read(raw, wall)
        t2, _, reused2 = _read(raw2, wall2)
        if total1 and t1:
            rate = (total1 - (reused1 or 0)) / t1
            say(f"ok speed: reads {rate:,.0f} prompt tokens/s, so an agent's ~{AGENT_PROMPT // 1000}k-token "
                f"prompt takes ~{AGENT_PROMPT / rate:.0f} s to read whenever the cache misses.")
        # the server's own count if it gives one, else the time tells
        full = reused2 < 0.5 * total1 if reused2 is not None and total1 else t2 > 0.5 * t1
        how = (f"reused {reused2:,} of {total1:,} tokens, " if reused2 is not None and total1 else "") + \
            f"{t1:.1f} s, then {t2:.1f} s"
        if full:
            problem(f"cache: a second prompt with the same start was read again almost in full ({how}). "
                    "Every new session pays the full read, and moving changing parts out of the system prompt "
                    "(localagent's prefix fix) can't help here.",
                    "nothing a proxy can fix. Models with hybrid or sliding-window layers (Qwen3.5, Gemma 4) "
                    "can only go back to a few saved points in a prompt; a newer server version or llama.cpp "
                    "may place them better.")
        else:
            say(f"ok cache: a second prompt with the same start skipped the shared part ({how}). This was a "
                "short prompt: models with hybrid or sliding-window layers (Qwen3.5, Gemma 4) can still miss "
                "on a long agent prompt, which the recorded session (below) shows.")

    if s.kind == upstream.OLLAMA:
        j = s.get("/api/ps")
        models = j.get("models") or [] if isinstance(j, dict) else []
        if models and all(not m.get("size_vram") for m in models):
            problem("gpu: Ollama runs this model on the CPU only, which is several times slower.",
                    checks.gpu_advice())

    # 4. a system message after the start (Claude Code and others send one)
    st, raw, _ = s.chat([{"role": "system", "content": "You are a coding agent."},
                         {"role": "user", "content": "Say ok."},
                         {"role": "assistant", "content": "ok"},
                         {"role": "system", "content": "Note: the working directory changed."},
                         {"role": "user", "content": "Say ok again."}])
    if st >= 400 and sysmerge.REJECTED.search(raw):
        problem("chat template: the model only accepts a system message at the start, and apps such as "
                "Claude Code and Codex CLI send more later on. Every such request fails (HTTP %d)." % st,
                "run your app through `localagent serve` (it moves later system messages into the "
                "conversation), or use a patched chat template. Claude Code alone: a Claude model name, "
                "e.g. ANTHROPIC_MODEL=claude-sonnet-4-5, also avoids it.")
    elif st >= 400:
        say(f"?  chat template: a later system message got HTTP {st}: {raw[:150]}")
    else:
        say("ok chat template: accepts a system message after the start.")

    # 5. `think: false` (Odysseus and others send it to turn thinking off)
    st, raw, wall = s.chat([{"role": "user", "content": "What is 2+2? Answer with one number."}],
                           max_tokens=200, think=False)
    if st == 200 and summarize(raw).reasoning:
        problem("thinking: the app's `think: false` is ignored, so the model thinks anyway "
                f"({wall:.0f} s for a one-number answer). Thinking eats minutes on short side requests.",
                "run your app through `localagent serve`, which sends the server's own no-thinking switch.")
    elif st == 200:
        say("ok thinking: `think: false` is honoured (or this model doesn't think).")

    say("")
    say("Next: see what your agent actually does with this server. Run `localagent serve --observe`, point "
        "your agent at it, do a task or two, then stop it with Ctrl+C for a report.")
    return problems
