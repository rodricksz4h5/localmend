"""Command line: `localmend check`, `serve`, `doctor` and `report`."""
from __future__ import annotations

import argparse
import json
import sys

from .sse import summarize


def _version() -> str:
    from importlib.metadata import PackageNotFoundError, version
    try:
        return version("localmend")
    except PackageNotFoundError:
        return "dev"


def port_in_use(host: str, port: int) -> bool:
    """On Windows a second server can bind a busy port without error and never
    receive traffic, so check by connecting first."""
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex((host, port)) == 0


def trace_dir() -> str:
    """Where --observe keeps its traces: a per-user folder, never the project folder.
    A trace holds full prompts, code and answers; in the current folder it could end
    up in a git commit or a shared folder by accident."""
    import os
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Local")
    elif sys.platform == "darwin":
        base = os.path.expanduser("~/Library/Application Support")
    else:
        base = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    return os.path.join(base, "localmend", "traces")


def new_trace_path() -> str:
    """A fresh file per run, in a folder only this user can read (Linux/Mac)."""
    import os
    import time
    d = trace_dir()
    os.makedirs(d, mode=0o700, exist_ok=True)
    return os.path.join(d, time.strftime("trace-%Y%m%d-%H%M%S.jsonl"))


def latest_trace() -> str | None:
    import os
    d = trace_dir()
    try:
        names = [n for n in os.listdir(d) if n.startswith("trace-") and n.endswith(".jsonl")]
    except OSError:
        return None
    return os.path.join(d, max(names)) if names else None


def _trace_arg(a, cmd: str) -> None:
    """`doctor`/`report` with no file: the newest --observe trace."""
    if a.trace:
        return
    a.trace = latest_trace()
    if a.trace is None:
        sys.exit(f"localmend {cmd}: no traces yet in {trace_dir()}. Record one with `localmend serve --observe`, "
                 "use your agent for a few tasks, then stop it with Ctrl+C.")


def serve(a) -> None:
    import uvicorn

    from .server import Settings, build_app

    if port_in_use(a.host, a.port):
        sys.exit(f"localmend: something is already listening on {a.host}:{a.port}; pick another --port")

    if a.observe:
        a.no_prefix = a.no_verify = a.no_sidecalls = a.no_think_flag = True
        a.trace = a.trace or new_trace_path()
    from .upstream import base_url
    s = Settings(upstream=base_url(a.upstream), prefix=not a.no_prefix, learn=not a.no_learn,
                 verify=not a.no_verify, sidecalls=not a.no_sidecalls, think_flag=not a.no_think_flag,
                 sysmerge=not a.no_sysmerge,
                 trace_path=a.trace, log=not a.quiet)
    on = [n for n, v in (("prefix", s.prefix), ("verify", s.verify), ("sidecalls", s.sidecalls),
                                    ("think-flag", s.think_flag), ("sysmerge", s.sysmerge)) if v]
    if not a.quiet:
        from . import banner
        banner.show(_version())
    print(f"localmend: http://{a.host}:{a.port}/v1 -> {s.upstream}  fixes: {', '.join(on) or 'none'}"
          + (f"  trace: {s.trace_path}" if s.trace_path else ""), file=sys.stderr)
    print(f"localmend: OpenAI-style apps: base URL http://{a.host}:{a.port}/v1   "
          f"Claude Code: ANTHROPIC_BASE_URL=http://{a.host}:{a.port}", file=sys.stderr)
    from .server import LOOPBACK_HOSTS
    # On localhost, only accept requests addressed to localhost (blocks DNS rebinding
    # from web pages). With --host 0.0.0.0 the user chose to be reachable by any name.
    hosts = LOOPBACK_HOSTS if a.host in ("127.0.0.1", "localhost", "::1") else None
    try:
        uvicorn.run(build_app(s, allowed_hosts=hosts), host=a.host, port=a.port, log_level="warning")
    except KeyboardInterrupt:       # normally uvicorn handles Ctrl+C itself and returns
        pass
    _report_on_exit(s.trace_path)


def _report_on_exit(trace_path: str | None) -> None:
    """After Ctrl+C: what the recorded session shows, so nobody has to know about `doctor`."""
    import os
    if not trace_path or not os.path.exists(trace_path):
        return
    from .doctor import diagnose, load
    reqs = load(trace_path)
    if not reqs:
        return
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    print(f"\nlocalmend doctor {trace_path}\n")
    for line in diagnose(reqs):
        print(line)


def check(a) -> None:
    from .check import run
    from .upstream import base_url

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    print(f"localmend check: testing {base_url(a.upstream)} the way a coding agent uses it (about a minute)\n")
    problems = run(a.upstream, a.model, say=lambda t: print(t, flush=True))
    sys.exit(1 if problems else 0)


def report(a) -> None:
    from .doctor import _safe
    from .fixes import anthropic

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    _trace_arg(a, "report")
    import os
    if not os.path.exists(a.trace):
        sys.exit(f"localmend report: no trace at {a.trace}. Record one with `localmend serve --trace FILE` "
                 "(or --observe).")
    n = 0
    for line in open(a.trace, encoding="utf-8"):
        try:
            r = json.loads(line)
        except ValueError:          # e.g. the last line of a trace cut off mid-write
            continue
        path = r.get("path", "") if isinstance(r, dict) else ""
        path = path if isinstance(path, str) else ""
        try:
            row = _report_row(r, path, anthropic)
        except (AttributeError, TypeError, ValueError, KeyError):
            continue            # a malformed record
        if row is None:
            continue
        read, cached, calls, text = row
        n += 1
        fixes = ",".join(_safe(f) for f in (r.get("fixes") or []) if isinstance(r.get("fixes"), list))
        print(f"#{n:>3} {float(r.get('total_s') or 0):>7.1f}s  read={_safe(read):>6} cached={_safe(cached):>6}  "
              f"fixes={fixes or '-':<14} calls={calls or '-'}  {text[:70]!r}")
    if not n:
        print("No chat requests in this trace.")


def _report_row(r: dict, path: str, anthropic):
    """(prompt tokens read, reused, tool calls, answer) of one traced request, or None."""
    if "chat/completions" in path:
        s = summarize(r.get("response", ""))
        t = s.timings or {}
        read, cached = t.get("prompt_n", "?"), t.get("cache_n", "?")
        calls, text = [c["name"] for c in s.tool_calls.values()], s.content
    elif "/responses" in path:  # OpenAI Responses API (Codex CLI)
        from . import responses
        s = responses.summarize(r.get("response", ""))
        t = s.timings or {}
        read, cached = t.get("prompt_n", "?"), t.get("cache_n", "?")
        calls, text = [c["name"] for c in s.tool_calls.values()], s.content
    elif "/messages" in path:   # Anthropic Messages API (Claude Code)
        u = anthropic.usage(r.get("response", ""))
        read, cached = u.get("input_tokens", "?"), u.get("cache_read_input_tokens", "?")
        text, calls, _ = anthropic.text_of(r.get("response", ""))
    else:
        return None
    return read, cached, calls, text


def doctor(a) -> None:
    from .doctor import diagnose, load

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    _trace_arg(a, "doctor")
    import os
    if not os.path.exists(a.trace):
        sys.exit(f"localmend doctor: no trace at {a.trace}. Record one with `localmend serve --observe`, "
                 "use your agent for a few tasks, then run doctor on the file it prints.")
    for line in diagnose(load(a.trace)):
        print(line)


def main(argv=None) -> None:
    p = argparse.ArgumentParser(prog="localmend")
    p.add_argument("--version", action="version", version=f"%(prog)s {_version()}")
    sub = p.add_subparsers(dest="cmd")
    cp = sub.add_parser("check", help="test your model server the way a coding agent uses it (about a minute)")
    cp.add_argument("--upstream", default="http://127.0.0.1:8080",
                    help="your model server, e.g. Ollama http://127.0.0.1:11434 (default %(default)s)")
    cp.add_argument("--model", help="model to test (Ollama: default the loaded or first installed one)")
    cp.set_defaults(fn=check)
    sp = sub.add_parser("serve", help="run the proxy")
    sp.add_argument("--upstream", default="http://127.0.0.1:8080",
                    help="your model server: llama.cpp, Ollama (:11434), vLLM, LM Studio... (default %(default)s)")
    sp.add_argument("--host", default="127.0.0.1",
                    help="address to listen on (default %(default)s; 0.0.0.0 opens it to your network without a password)")
    sp.add_argument("--port", type=int, default=4747, help="port to listen on (default %(default)s)")
    sp.add_argument("--trace", help="write a JSONL trace of every exchange to this file")
    sp.add_argument("--quiet", action="store_true", help="don't print a line per request")
    sp.add_argument("--observe", action="store_true",
                    help="all fixes off, just record a trace for `localmend doctor` (saved in your user data folder, "
                         "not the project; --trace FILE to choose)")
    sp.add_argument("--no-prefix", action="store_true", help="disable the prefix stabilizer")
    sp.add_argument("--no-learn", action="store_true", help="only use known patterns, don't learn volatile regions")
    sp.add_argument("--no-verify", action="store_true", help="disable the verify guard")
    sp.add_argument("--no-sidecalls", action="store_true", help="don't turn thinking off for title/side requests")
    sp.add_argument("--no-think-flag", action="store_true",
                    help="don't translate an app's `think: false` into the server's own no-thinking switch")
    sp.add_argument("--no-sysmerge", action="store_true",
                    help="don't fold later system messages into the conversation when the server rejects them")
    sp.set_defaults(fn=serve)
    rp = sub.add_parser("report", help="summarise a trace file")
    rp.add_argument("trace", nargs="?", help="trace file (default: the newest --observe trace)")
    rp.set_defaults(fn=report)
    dp = sub.add_parser("doctor", help="explain where an agent's time went, from a trace")
    dp.add_argument("trace", nargs="?", help="trace file (default: the newest --observe trace)")
    dp.set_defaults(fn=doctor)
    a = p.parse_args(argv)
    if a.cmd is None:               # plain `localmend`: who we are, then what to type
        from . import banner
        banner.show(_version(), sys.stdout)
        p.print_help()
        return
    a.fn(a)


if __name__ == "__main__":
    main()
