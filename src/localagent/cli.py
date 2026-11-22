"""Command line: `localagent serve`, `localagent doctor` and `localagent report`."""
from __future__ import annotations

import argparse
import json
import sys

from .sse import summarize


def port_in_use(host: str, port: int) -> bool:
    """On Windows a second server can bind a busy port without error and never
    receive traffic, so check by connecting first."""
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex((host, port)) == 0


def serve(a) -> None:
    import uvicorn

    from .server import Settings, build_app

    if port_in_use(a.host, a.port):
        sys.exit(f"localagent: something is already listening on {a.host}:{a.port}; pick another --port")

    if a.observe:
        a.no_prefix = a.no_verify = a.no_sidecalls = a.no_think_flag = True
        a.trace = a.trace or "localagent-trace.jsonl"
    from .upstream import base_url
    s = Settings(upstream=base_url(a.upstream), prefix=not a.no_prefix, learn=not a.no_learn,
                 verify=not a.no_verify, sidecalls=not a.no_sidecalls, think_flag=not a.no_think_flag,
                 sysmerge=not a.no_sysmerge,
                 trace_path=a.trace, log=not a.quiet)
    on = [n for n, v in (("prefix", s.prefix), ("verify", s.verify), ("sidecalls", s.sidecalls),
                                    ("think-flag", s.think_flag), ("sysmerge", s.sysmerge)) if v]
    print(f"localagent: http://{a.host}:{a.port}/v1 -> {s.upstream}  fixes: {', '.join(on) or 'none'}"
          + (f"  trace: {s.trace_path}" if s.trace_path else ""), file=sys.stderr)
    from .server import LOOPBACK_HOSTS
    # On localhost, only accept requests addressed to localhost (blocks DNS rebinding
    # from web pages). With --host 0.0.0.0 the user chose to be reachable by any name.
    hosts = LOOPBACK_HOSTS if a.host in ("127.0.0.1", "localhost", "::1") else None
    uvicorn.run(build_app(s, allowed_hosts=hosts), host=a.host, port=a.port, log_level="warning")


def report(a) -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    n = 0
    for line in open(a.trace, encoding="utf-8"):
        r = json.loads(line)
        if "chat/completions" not in r.get("path", ""):
            continue
        n += 1
        s = summarize(r.get("response", ""))
        t = s.timings or {}
        calls = [c["name"] for c in s.tool_calls.values()]
        print(f"#{n:>3} {r.get('total_s', 0):>7.1f}s  read={t.get('prompt_n', '?'):>6} cached={t.get('cache_n', '?'):>6}  "
              f"fixes={','.join(r.get('fixes') or []) or '-':<14} calls={calls or '-'}  {s.content[:70]!r}")


def doctor(a) -> None:
    from .doctor import diagnose, load

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    import os
    if not os.path.exists(a.trace):
        sys.exit(f"localagent doctor: no trace at {a.trace}. Record one with `localagent serve --observe`, "
                 "use your agent for a few tasks, then run doctor on the file it prints.")
    for line in diagnose(load(a.trace)):
        print(line)


def main(argv=None) -> None:
    p = argparse.ArgumentParser(prog="localagent")
    sub = p.add_subparsers(dest="cmd", required=True)
    sp = sub.add_parser("serve", help="run the proxy")
    sp.add_argument("--upstream", default="http://127.0.0.1:8080", help="OpenAI-compatible server (llama.cpp, Ollama, vLLM)")
    sp.add_argument("--host", default="127.0.0.1")
    sp.add_argument("--port", type=int, default=4747)
    sp.add_argument("--trace", help="write a JSONL trace of every exchange to this file")
    sp.add_argument("--quiet", action="store_true", help="don't print a line per request")
    sp.add_argument("--observe", action="store_true",
                    help="all fixes off, just record a trace (default localagent-trace.jsonl) for `localagent doctor`")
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
    rp.add_argument("trace")
    rp.set_defaults(fn=report)
    dp = sub.add_parser("doctor", help="explain where an agent's time went, from a trace")
    dp.add_argument("trace")
    dp.set_defaults(fn=doctor)
    a = p.parse_args(argv)
    a.fn(a)


if __name__ == "__main__":
    main()
