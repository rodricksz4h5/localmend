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

from . import checks, responses as resp_api, upstream
from .fixes import anthropic, sidecalls, sysmerge, verify
from .fixes.prefix import PrefixStabilizer, ReuseWatch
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
    sysmerge: bool = True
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


def _well_formed(req: dict, key: str) -> bool:
    """The fixes read `key` (messages / input) as a list of objects and `tools` as a list:
    anything else goes to the server untouched instead of crashing a fix."""
    items, tools = req.get(key), req.get("tools")
    ok_items = items is None or isinstance(items, str) or (
        isinstance(items, list) and all(isinstance(m, dict) for m in items))
    return ok_items and (tools is None or (isinstance(tools, list) and all(isinstance(x, dict) for x in tools)))


def _n(v) -> str:
    """A token count from the server, for the log line: never raises, prints no control codes."""
    return f"{v:,}" if isinstance(v, (int, float)) and not isinstance(v, bool) else "?"


# Programs the user installed, not web sites: browser extensions (e.g. Page Assist), VS Code
# webviews, Tauri desktop apps. "null" stays refused: any site can send it from a sandboxed frame.
LOCAL_APP_SCHEMES = ("chrome-extension", "moz-extension", "safari-web-extension", "vscode-webview", "tauri")


def local_origin(origin: str, lan: bool = False) -> bool:
    """True for a page served from this machine (http(s)://localhost, *.localhost, 127.0.0.1
    or [::1], any port) or an installed app/extension. "null" and everything else is not.
    lan=True (the proxy is bound to the network): pages served from a private address
    (192.168.x.x, 10.x.x.x, ...) too, since no web site on the internet has such an origin."""
    from urllib.parse import urlsplit
    try:
        u = urlsplit(origin.strip())
        host = (u.hostname or "").lower()
        u.port                      # raises on a malformed port
    except ValueError:
        return False
    if u.scheme in LOCAL_APP_SCHEMES:
        return True
    if u.scheme not in ("http", "https"):
        return False
    if host in ("localhost", "127.0.0.1", "::1") or host.endswith(".localhost"):
        return True
    if lan:
        import ipaddress
        try:
            return ipaddress.ip_address(host).is_private
        except ValueError:
            return False
    return False


class LocalOriginOnly:
    """ASGI middleware: refuse browser requests from other sites before any work is done."""

    def __init__(self, app, lan: bool = False):
        self.app = app
        self.lan = lan

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            origin = next((v.decode("latin-1") for k, v in scope.get("headers") or [] if k == b"origin"), None)
            if origin is not None and not local_origin(origin, self.lan):
                await Response(json.dumps({"error": {"message": "localagent: requests from web pages are refused"}}),
                               status_code=403, media_type="application/json")(scope, receive, send)
                return
        await self.app(scope, receive, send)


MAX_BODY = 64 * 1024 * 1024    # an agent's request with images is a few MB


class BodyLimit:
    """ASGI middleware: refuse request bodies over MAX_BODY (the handlers read bodies whole),
    by the declared length up front and by counting for chunked uploads."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        too_big = Response(json.dumps({"error": {"message": "localagent: request body too large"}}),
                           status_code=413, media_type="application/json")
        length = next((v for k, v in scope.get("headers") or [] if k == b"content-length"), b"0")
        if not length.isdigit() or int(length) > MAX_BODY:
            return await too_big(scope, receive, send)
        seen = 0

        async def counted():
            nonlocal seen
            m = await receive()
            if m["type"] == "http.request":
                seen += len(m.get("body") or b"")
                if seen > MAX_BODY:
                    raise ValueError("request body too large")
            return m
        try:
            await self.app(scope, counted, send)
        except ValueError as e:
            if str(e) != "request body too large":
                raise
            await too_big(scope, receive, send)


def build_app(settings: Settings, transport: httpx.AsyncBaseTransport | None = None,
              allowed_hosts: list[str] | None = None) -> Starlette:
    client = httpx.AsyncClient(base_url=upstream.base_url(settings.upstream), timeout=settings.timeout,
                               transport=transport)
    stabilizer = PrefixStabilizer(learn=settings.learn)
    reuse = ReuseWatch()
    trace = Trace(settings.trace_path)
    sessions = verify.Sessions()
    server_kind: list[str] = []  # detected lazily on the first chat request
    warned: set[str] = set()
    stats = {"chats": 0, "gpu_checked": False}
    merge_models: set[str] = set()   # models whose chat template rejects later system messages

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

    async def send_upstream(body: dict, path: str, headers: dict, params, stream: bool,
                            fixes: list[str]) -> httpx.Response:
        """POST to the server. If its chat template rejects system messages after the
        start (Qwen3.x: "System message must be at the beginning"), fold them into the
        conversation, retry once, and do so for this model from now on."""
        r = await client.send(client.build_request("POST", path, json=body, headers=headers, params=params),
                              stream=stream)
        sm = resp_api if path.endswith("/responses") else sysmerge
        if settings.sysmerge and r.status_code >= 400 and sm.mid_system(body):
            await r.aread()
            if sysmerge.REJECTED.search(r.text):
                await r.aclose()
                merge_models.add(str(body.get("model")))
                if "sysmerge" not in warned:
                    warn("sysmerge", "the model's chat template only accepts a system message at the start, "
                         "and this app sends more later on. Moving them into the conversation (sysmerge).")
                sm.merge(body)
                fixes.append("sysmerge")
                r = await client.send(client.build_request("POST", path, json=body, headers=headers,
                                                           params=params), stream=stream)
        return r

    async def unless_gone(request: Request, coro):
        """Await the server's reply, but stop if the app hangs up first. A server answering
        a non-streamed request sends nothing until the whole answer is done; if the app
        gives up meanwhile (a timeout, the user pressed Esc), closing our connection stops
        the model instead of letting it run on and hold up the next request.
        Returns None if the app went away."""
        task = asyncio.ensure_future(coro)
        while True:
            done, _ = await asyncio.wait({task}, timeout=0.5)
            if done:
                return task.result()
            if await request.is_disconnected():
                task.cancel()
                try:
                    r = await task
                    await r.aclose()      # the reply arrived just as we cancelled
                except BaseException:
                    pass
                return None

    def gone() -> Response:
        return Response(status_code=499)  # nginx's "client closed request"; nobody reads it

    async def chunks(r: httpx.Response):
        if hasattr(r, "_content"):       # already read (an error we looked at)
            yield r.content
            return
        async for c in r.aiter_raw():
            yield c

    def presend_merge(req: dict, fixes: list[str], sm=sysmerge) -> None:
        if settings.sysmerge and str(req.get("model")) in merge_models and sm.merge(req):
            fixes.append("sysmerge")

    async def passthrough(request: Request) -> Response:
        body = await request.body()
        up = client.build_request(request.method, request.url.path, params=request.query_params,
                                  content=body or None, headers=_fwd_headers(request.headers))
        try:
            r = await unless_gone(request, client.send(up, stream=True))
        except httpx.TransportError as e:
            return unreachable(e)
        if r is None:
            return gone()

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
        if not isinstance(req, dict) or not _well_formed(req, "messages"):
            return await passthrough(request)     # no fixes; the server answers with its own error
        original = copy.deepcopy(req) if trace.enabled else None
        kind_now = await server_type()     # once per request: detection can take seconds
        fixes: list[str] = []
        if settings.prefix and stabilizer.apply(req):
            fixes.append("prefix")
        if settings.sidecalls and (kind := sidecalls.apply(req, kind_now)):
            fixes.append(f"side:{kind}")
        elif settings.think_flag and sidecalls.honour_think_flag(req, kind_now):
            fixes.append("think:off")
        presend_merge(req, fixes)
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
                    warn("gpu", checks.gpu_message())
        stats["chats"] += 1
        num = stats["chats"]

        def log_line(s) -> None:
            t = s.timings or {}
            parts = [f"#{num}", f"{time.time() - t0:6.1f}s"]
            if t.get("prompt_n") is not None:
                parts.append(f"prompt read {_n(t['prompt_n'])}" +
                             (f", reused {_n(t['cache_n'])}" if t.get("cache_n") is not None else ""))
            elif (s.usage or {}).get("prompt_tokens") is not None:
                parts.append(f"prompt {_n(s.usage['prompt_tokens'])}")
            if s.reasoning:
                parts.append(f"thinking {len(s.reasoning):,} chars")
            parts.append("fixes: " + (", ".join(fixes) or "-"))
            print("localagent: " + "  ".join(parts), file=sys.stderr, flush=True)

        def record(resp_bytes: bytes, status: int, extra: dict | None = None):
            s = summarize(resp_bytes)
            if settings.log:
                log_line(s)
            cut = checks.truncation(sent, s)
            if cut and "context" not in warned:
                warn("context", checks.truncation_message(*cut, kind_now))
            if trace.enabled:
                trace.write({"t": t0, "path": path, "fixes": fixes, "armed": armed, "server": kind_now,
                             "status": status, "total_s": round(time.time() - t0, 2), "request": original,
                             "response": resp_bytes.decode("utf-8", "replace"), **(extra or {})})

        if not armed:
            try:
                r = await unless_gone(request, send_upstream(req, path, headers, request.query_params, True,
                                                             fixes))
            except httpx.TransportError as e:
                return unreachable(e)
            if r is None:
                record(b"", 499)    # the app hung up before the first byte: doctor counts these
                return gone()
            buf: list[bytes] = []

            async def gen():
                try:
                    async for chunk in chunks(r):
                        buf.append(chunk)
                        yield chunk
                finally:
                    await r.aclose()
                    record(b"".join(buf), r.status_code)

            return StreamingResponse(gen(), status_code=r.status_code, media_type=r.headers.get("content-type"))

        # Armed: we must see the whole answer before deciding whether to pass it on.
        # Nothing is streamed meanwhile, so watch the app: if it gives up (the user
        # pressed Esc), stop the model too instead of letting it run on and block the
        # next request on a single-slot server.
        try:
            first = await unless_gone(request, send_upstream(req, path, headers, request.query_params, False,
                                                             fixes))
        except httpx.TransportError as e:
            return unreachable(e)
        if first is None:
            record(b"", 499)    # the app hung up before the first byte: doctor counts these
            return gone()
        s = summarize(first.content)
        if first.status_code != 200 or not s.is_final_answer:
            record(first.content, first.status_code)
            return Response(first.content, status_code=first.status_code, media_type=first.headers.get("content-type"))
        second_req = verify.nudged(req, s.content)
        up = client.build_request("POST", path, json=second_req, headers=headers, params=request.query_params)
        try:
            r = await client.send(up, stream=True)
        except httpx.TransportError:
            # The nudge couldn't be sent: hand the model's own answer back unchanged,
            # and don't remember a nudge the model never saw.
            record(first.content, first.status_code)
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
                record(b"".join(buf2), r.status_code, {"held_answer": s.content})

        media = r.headers.get("content-type") or ("text/event-stream" if stream else "application/json")
        return StreamingResponse(gen2(), status_code=r.status_code, media_type=media)

    async def messages(request: Request) -> Response:
        """Anthropic Messages API (Claude Code): prefix fix (billing line, memory folder,
        learned changing parts), system-message guard and verify guard. Side-call and
        thinking fixes are for OpenAI-style apps only."""
        t0 = time.time()
        raw = await request.body()
        try:
            req = json.loads(raw)
        except ValueError:
            return await passthrough(request)
        if not isinstance(req, dict) or not _well_formed(req, "messages"):
            return await passthrough(request)
        original = copy.deepcopy(req) if trace.enabled else None
        fixes: list[str] = []
        new_session = not any(isinstance(m, dict) and m.get("role") == "assistant" for m in req.get("messages") or [])
        moving = settings.prefix and reuse.move(ReuseWatch.session_key(req, verify._no_cache_marks), new_session)
        if settings.prefix and anthropic.stabilize(req, stabilizer, move=moving):
            fixes.append("prefix")
        presend_merge(req, fixes)
        # A new session's first request tells whether the server reuses its cache across sessions.
        sent_sig = ReuseWatch.signature(req, verify._no_cache_marks)   # the prompt start as the server sees it
        start_sig = sent_sig if moving and new_session and req.get("tools") else None
        kind_now = await server_type() if settings.verify else upstream.OTHER
        nudged_before = settings.verify and sessions.nudged_before(req)
        armed = settings.verify and not nudged_before and verify.should_arm(req)
        if nudged_before and sessions.restore(req):
            fixes.append("verify:keep")
            if sessions.wrap_up(req, kind_now, anthropic=True):
                fixes.append("verify:wrapup")
        headers = _fwd_headers(request.headers)
        path = "/v1/messages"
        if request.url.path != path and "base_v1" not in warned:
            warn("base_v1", "Claude Code's ANTHROPIC_BASE_URL ends in /v1; it should be just the address, "
                 "e.g. http://127.0.0.1:4747 (handled anyway).")
        stats["chats"] += 1
        num = stats["chats"]
        first_out: list[float] = []      # when the first answer token arrived ~ end of prompt reading

        def record(status: int, body: bytes, extra: dict | None = None) -> None:
            u = anthropic.usage(body)
            if settings.log:
                read = (f"prompt read {_n(u.get('input_tokens', 0))}, reused {_n(u.get('cache_read_input_tokens', 0))}  "
                        if u else "")
                print(f"localagent: #{num}  {time.time() - t0:6.1f}s  {read}fixes: {', '.join(fixes) or '-'}",
                      file=sys.stderr, flush=True)
            if start_sig and status == 200 and u and reuse.seen(
                    start_sig, u.get("input_tokens", 0), u.get("cache_read_input_tokens")):
                warn("reuse", "new sessions re-read the whole prompt although it starts the same as before: "
                     "the server can't reuse its cache from one session to the next here (seen with "
                     "sliding-window models such as Gemma 4 on Ollama). Moving parts of the system prompt "
                     "gains nothing, so they stay where Claude Code put them from now on.")
            if trace.enabled:
                trace.write({"t": t0, "path": path, "fixes": fixes, "armed": armed, "server": kind_now,
                             "total_s": round(time.time() - t0, 2),
                             "prefill_s": round(first_out[0], 2) if first_out else None,
                             "status": status, "request": original, "sent_sig": sent_sig[:12],
                             "response": body.decode("utf-8", "replace"), **(extra or {})})

        def stream_back(r: httpx.Response, extra: dict | None = None) -> StreamingResponse:
            buf: list[bytes] = []

            async def gen():
                try:
                    async for chunk in chunks(r):
                        # (after a held answer the time to first token includes that answer: not recorded)
                        if not first_out and extra is None and b"content_block_delta" in chunk:
                            first_out.append(time.time() - t0)
                        buf.append(chunk)
                        yield chunk
                finally:
                    await r.aclose()
                    record(r.status_code, b"".join(buf), extra)

            return StreamingResponse(gen(), status_code=r.status_code, headers=_resp_headers(r.headers),
                                     media_type=r.headers.get("content-type"))

        if not armed:
            try:
                r = await unless_gone(request, send_upstream(req, path, headers, request.query_params, True, fixes))
            except httpx.TransportError as e:
                return unreachable(e)
            if r is None:
                record(499, b"")    # the app hung up before the first byte: doctor counts these
                return gone()
            return stream_back(r)

        # Armed: read the whole answer before deciding whether to pass it on (see chat()).
        try:
            first = await unless_gone(request, send_upstream(req, path, headers, request.query_params, False, fixes))
        except httpx.TransportError as e:
            return unreachable(e)
        if first is None:
            record(499, b"")    # the app hung up before the first byte: doctor counts these
            return gone()

        def hand_back() -> Response:
            record(first.status_code, first.content)
            return Response(first.content, status_code=first.status_code, headers=_resp_headers(first.headers),
                            media_type=first.headers.get("content-type"))

        text, called, stop = anthropic.text_of(first.content)
        if first.status_code != 200 or called or stop != "end_turn" or not text.strip():
            return hand_back()
        try:
            r = await client.send(client.build_request("POST", path, json=verify.nudged(req, text), headers=headers,
                                                       params=request.query_params), stream=True)
        except httpx.TransportError:
            return hand_back()        # the model never saw the nudge: don't remember one
        if r.status_code != 200:
            await r.aclose()
            return hand_back()
        fixes.append("verify")
        sessions.mark(req, text)
        return stream_back(r, {"held_answer": text})

    async def responses(request: Request) -> Response:
        """Responses API (Codex CLI). Only sysmerge applies here (Codex's developer message
        breaks strict templates); otherwise passed through unchanged, and logged and traced
        so `doctor` can read it."""
        t0 = time.time()
        raw = await request.body()
        try:
            req = json.loads(raw)
        except ValueError:
            req = None
        if not isinstance(req, dict) or not _well_formed(req, "input"):
            return await passthrough(request)
        original = copy.deepcopy(req) if trace.enabled else None
        fixes: list[str] = []
        presend_merge(req, fixes, resp_api)
        path = request.url.path
        kind_now = await server_type()      # before sending: detection can take seconds
        try:
            r = await unless_gone(request, send_upstream(req, path, _fwd_headers(request.headers),
                                                         request.query_params, True, fixes))
        except httpx.TransportError as e:
            return unreachable(e)
        stats["chats"] += 1
        num = stats["chats"]
        buf: list[bytes] = []

        def record(status: int) -> None:
            body = b"".join(buf)
            s = resp_api.summarize(body)
            if settings.log:
                t = s.timings or {}
                parts = [f"#{num}", f"{time.time() - t0:6.1f}s"]
                if t.get("prompt_n") is not None:
                    parts.append(f"prompt read {_n(t['prompt_n'])}" +
                                 (f", reused {_n(t['cache_n'])}" if t.get("cache_n") is not None else ""))
                if s.reasoning:
                    parts.append(f"thinking {len(s.reasoning):,} chars")
                parts.append("fixes: " + (", ".join(fixes) or "-"))
                print("localagent: " + "  ".join(parts), file=sys.stderr, flush=True)
            if trace.enabled:
                trace.write({"t": t0, "path": path, "fixes": fixes, "armed": False, "server": kind_now,
                             "status": status, "total_s": round(time.time() - t0, 2),
                             "request": original, "response": body.decode("utf-8", "replace")})

        if r is None:
            record(499)     # the app hung up before the first byte: doctor counts these
            return gone()

        async def gen():
            try:
                async for chunk in chunks(r):
                    buf.append(chunk)
                    yield chunk
            finally:
                await r.aclose()
                record(r.status_code)

        return StreamingResponse(gen(), status_code=r.status_code, headers=_resp_headers(r.headers),
                                 media_type=r.headers.get("content-type"))

    routes = [
        Route("/v1/messages", messages, methods=["POST"]),
        # ANTHROPIC_BASE_URL=http://127.0.0.1:4747/v1 (with /v1) makes Claude Code call this
        Route("/v1/v1/messages", messages, methods=["POST"]),
        Route("/v1/chat/completions", chat, methods=["POST"]),
        Route("/chat/completions", chat, methods=["POST"]),
        Route("/v1/responses", responses, methods=["POST"]),
        Route("/responses", responses, methods=["POST"]),
        Route("/{path:path}", passthrough, methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]),
    ]
    middleware = [Middleware(BodyLimit)]
    if allowed_hosts:
        # A web page can point its own domain at 127.0.0.1 (DNS rebinding) and then
        # talk to the proxy from the browser; only accept requests addressed to us.
        middleware.append(Middleware(TrustedHostMiddleware, allowed_hosts=allowed_hosts))
    # Any web page can also send "simple" requests to 127.0.0.1 without asking (text/plain
    # POSTs need no CORS preflight), also when the proxy is bound to 0.0.0.0, which answers
    # on 127.0.0.1 too. Agents never send an Origin header, browsers always do: refuse
    # pages that aren't served from this machine (or, bound to the network, a private address).
    middleware.append(Middleware(LocalOriginOnly, lan=not allowed_hosts))
    app = Starlette(routes=routes, middleware=middleware)
    app.state.stabilizer = stabilizer
    return app
