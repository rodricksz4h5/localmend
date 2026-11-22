"""The proxy: OpenAI-compatible endpoint in front of any OpenAI-compatible local server."""
from __future__ import annotations

import asyncio
import copy
import json
import sys
import time
from dataclasses import dataclass

import httpx
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.requests import Request
from starlette.responses import Response, StreamingResponse
from starlette.routing import Route

from . import checks, upstream
from .fixes import sidecalls, verify
from .fixes.prefix import PrefixStabilizer
from .sse import summarize
from .trace import Trace

HOP_HEADERS = {"host", "content-length", "transfer-encoding", "connection", "accept-encoding"}


@dataclass
class Settings:
    upstream: str
    prefix: bool = True
    learn: bool = True
    verify: bool = True
    sidecalls: bool = True
    think_flag: bool = True
    trace_path: str | None = None
    timeout: float = 3600.0
    log: bool = False          # one line per request on stderr (the CLI turns it on)


def _fwd_headers(h) -> dict:
    return {k: v for k, v in h.items() if k.lower() not in HOP_HEADERS}


def _resp_headers(h) -> dict:
    # content-type is set separately; content-encoding would be wrong after httpx decoding
    skip = HOP_HEADERS | {"content-type", "content-encoding", "date", "server"}
    return {k: v for k, v in h.items() if k.lower() not in skip}


LOOPBACK_HOSTS = ["localhost", "127.0.0.1", "[::1]"]


def build_app(settings: Settings, transport: httpx.AsyncBaseTransport | None = None,
              allowed_hosts: list[str] | None = None) -> Starlette:
    client = httpx.AsyncClient(base_url=upstream.base_url(settings.upstream), timeout=settings.timeout,
                               transport=transport)
    stabilizer = PrefixStabilizer(learn=settings.learn)
    trace = Trace(settings.trace_path)
    sessions = verify.Sessions()
    server_kind: list[str] = []  # detected lazily on the first chat request
    warned: set[str] = set()
    stats = {"chats": 0, "gpu_checked": False}

    def warn(key: str, msg: str) -> None:
        warned.add(key)
        print(f"localagent: {msg}", file=sys.stderr, flush=True)

    async def server_type() -> str:
        if not server_kind:
            kind = await upstream.detect(client)
            if kind is None:          # server not reachable yet: don't remember a guess
                return upstream.OTHER
            server_kind.append(kind)
        return server_kind[0]

    def unreachable(e: Exception) -> Response:
        msg = (f"localagent: can't reach the model server at {upstream.base_url(settings.upstream)} "
               f"({type(e).__name__}). Is it running? Check --upstream.")
        print(msg, file=sys.stderr, flush=True)
        return Response(json.dumps({"error": {"message": msg, "type": "upstream_unreachable"}}),
                        status_code=502, media_type="application/json")

    async def passthrough(request: Request) -> Response:
        body = await request.body()
        up = client.build_request(request.method, request.url.path, params=request.query_params,
                                  content=body or None, headers=_fwd_headers(request.headers))
        try:
            r = await client.send(up, stream=True)
        except httpx.TransportError as e:
            return unreachable(e)

        async def gen():
            try:
                async for chunk in r.aiter_raw():
                    yield chunk
            finally:
                await r.aclose()

        return StreamingResponse(gen(), status_code=r.status_code, headers=_resp_headers(r.headers),
                                 media_type=r.headers.get("content-type"))

    async def chat(request: Request) -> Response:
        t0 = time.time()
        raw = await request.body()
        try:
            req = json.loads(raw)
        except ValueError:
            return await passthrough(request)
        if not isinstance(req, dict):
            return await passthrough(request)
        original = copy.deepcopy(req) if trace.enabled else None
        kind_now = await server_type()     # once per request: detection can take seconds
        fixes: list[str] = []
        if settings.prefix and stabilizer.apply(req):
            fixes.append("prefix")
        if settings.sidecalls and (kind := sidecalls.apply(req, kind_now)):
            fixes.append(f"side:{kind}")
        elif settings.think_flag and sidecalls.honour_think_flag(req, kind_now):
            fixes.append("think:off")
        headers = _fwd_headers(request.headers)
        path = request.url.path
        stream = bool(req.get("stream"))
        nudged_before = settings.verify and sessions.nudged_before(req)
        armed = settings.verify and not nudged_before and verify.should_arm(req)
        if nudged_before and sessions.restore(req):
            fixes.append("verify:keep")
            if sessions.wrap_up(req, kind_now):
                fixes.append("verify:wrapup")

        sent = req
        if kind_now == upstream.OLLAMA and not stats["gpu_checked"] and stats["chats"] >= 1:
            cpu = await upstream.ollama_cpu_only(client)
            if cpu is not None:       # a model is loaded: one answer is enough
                stats["gpu_checked"] = True
                if cpu:
                    warn("gpu", checks.IGPU_MESSAGE)
        stats["chats"] += 1
        num = stats["chats"]

        def log_line(s) -> None:
            t = s.timings or {}
            parts = [f"#{num}", f"{time.time() - t0:6.1f}s"]
            if t.get("prompt_n") is not None:
                parts.append(f"prompt read {t['prompt_n']:,}" +
                             (f", reused {t['cache_n']:,}" if t.get("cache_n") is not None else ""))
            elif (s.usage or {}).get("prompt_tokens") is not None:
                parts.append(f"prompt {s.usage['prompt_tokens']:,}")
            if s.reasoning:
                parts.append(f"thinking {len(s.reasoning):,} chars")
            parts.append("fixes: " + (", ".join(fixes) or "-"))
            print("localagent: " + "  ".join(parts), file=sys.stderr, flush=True)

        def record(resp_bytes: bytes, extra: dict | None = None):
            s = summarize(resp_bytes)
            if settings.log:
                log_line(s)
            cut = checks.truncation(sent, s)
            if cut and "context" not in warned:
                warn("context", checks.truncation_message(*cut, kind_now))
            if trace.enabled:
                trace.write({"t": t0, "path": path, "fixes": fixes, "armed": armed, "server": kind_now,
                             "total_s": round(time.time() - t0, 2), "request": original,
                             "response": resp_bytes.decode("utf-8", "replace"), **(extra or {})})

        if not armed:
            up = client.build_request("POST", path, json=req, headers=headers, params=request.query_params)
            try:
                r = await client.send(up, stream=True)
            except httpx.TransportError as e:
                return unreachable(e)
            buf: list[bytes] = []

            async def gen():
                try:
                    async for chunk in r.aiter_raw():
                        buf.append(chunk)
                        yield chunk
                finally:
                    await r.aclose()
                    record(b"".join(buf))

            return StreamingResponse(gen(), status_code=r.status_code, media_type=r.headers.get("content-type"))

        # Armed: we must see the whole answer before deciding whether to pass it on.
        # Nothing is streamed meanwhile, so watch the app: if it gives up (the user
        # pressed Esc), stop the model too instead of letting it run on and block the
        # next request on a single-slot server.
        task = asyncio.ensure_future(client.post(path, json=req, headers=headers, params=request.query_params))
        while True:
            done, _ = await asyncio.wait({task}, timeout=0.5)
            if done:
                break
            if await request.is_disconnected():
                task.cancel()
                return Response(status_code=499)
        try:
            first = task.result()
        except httpx.TransportError as e:
            return unreachable(e)
        s = summarize(first.content)
        if first.status_code != 200 or not s.is_final_answer:
            record(first.content)
            return Response(first.content, status_code=first.status_code, media_type=first.headers.get("content-type"))
        second_req = verify.nudged(req, s.content)
        up = client.build_request("POST", path, json=second_req, headers=headers, params=request.query_params)
        try:
            r = await client.send(up, stream=True)
        except httpx.TransportError:
            # The nudge couldn't be sent: hand the model's own answer back unchanged,
            # and don't remember a nudge the model never saw.
            record(first.content)
            return Response(first.content, status_code=first.status_code, media_type=first.headers.get("content-type"))
        fixes.append("verify")
        sessions.mark(req, s.content)
        buf2: list[bytes] = []

        async def gen2():
            try:
                async for chunk in r.aiter_raw():
                    buf2.append(chunk)
                    yield chunk
            finally:
                await r.aclose()
                record(b"".join(buf2), {"held_answer": s.content})

        media = r.headers.get("content-type") or ("text/event-stream" if stream else "application/json")
        return StreamingResponse(gen2(), status_code=r.status_code, media_type=media)

    routes = [
        Route("/v1/chat/completions", chat, methods=["POST"]),
        Route("/chat/completions", chat, methods=["POST"]),
        Route("/{path:path}", passthrough, methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]),
    ]
    middleware = []
    if allowed_hosts:
        # A web page can point its own domain at 127.0.0.1 (DNS rebinding) and then
        # talk to the proxy from the browser; only accept requests addressed to us.
        middleware.append(Middleware(TrustedHostMiddleware, allowed_hosts=allowed_hosts))
    app = Starlette(routes=routes, middleware=middleware)
    app.state.stabilizer = stabilizer
    return app
