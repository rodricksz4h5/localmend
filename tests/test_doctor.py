import json

import pytest

from localagent.doctor import diagnose, first_diff, load

TOOLS = [{"type": "function", "function": {"name": n}} for n in ("bash", "edit")]


def sse(content="", tool=None, timings=None):
    delta = {"content": content} if not tool else {"tool_calls": [{"index": 0, "id": "1", "type": "function",
                                                                    "function": {"name": tool, "arguments": "{\"path\": \"app.py\"}"}}]}
    out = "data: " + json.dumps({"choices": [{"index": 0, "delta": delta, "finish_reason": None}]}) + "\n\n"
    fin = {"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls" if tool else "stop"}]}
    if timings:
        fin["timings"] = timings
    return out + "data: " + json.dumps(fin) + "\n\ndata: [DONE]\n\n"


def rec(system, user, resp, tools=TOOLS, extra_msgs=(), total=10.0):
    msgs = [{"role": "system", "content": system}, {"role": "user", "content": user}, *extra_msgs]
    return {"path": "/v1/chat/completions", "total_s": total, "fixes": [],
            "request": {"messages": msgs, **({"tools": tools} if tools else {})}, "response": resp}


def write(tmp_path, recs):
    p = tmp_path / "t.jsonl"
    p.write_text("\n".join(json.dumps(r) for r in recs), encoding="utf-8")
    return str(p)


def test_first_diff():
    assert first_diff("abcX", "abcY") == 3 and first_diff("same", "same") == -1 and first_diff("ab", "abc") == 2


def test_detects_cache_break_side_call_and_unverified(tmp_path):
    edited = ({"role": "assistant", "tool_calls": [{"id": "1", "type": "function",
                                                     "function": {"name": "edit", "arguments": "{\"path\": \"app.py\"}"}}]},
              {"role": "tool", "tool_call_id": "1", "content": "ok"})
    recs = [
        rec("You are an agent. cwd=/a. Rules...", "task one", sse(tool="bash", timings={"prompt_n": 900, "prompt_ms": 60000})),
        rec("You are an agent. cwd=/b. Rules...", "task two", sse("Done."), extra_msgs=edited),
        rec("You are a title generator.", "name it", sse("A title", timings={"predicted_n": 3000}), tools=None, total=300),
    ]
    out = "\n".join(diagnose(load(write(tmp_path, recs))))
    assert "PROBLEM cache" in out and "char 23" in out
    assert "PROBLEM side calls" in out and "3,000 tokens" in out
    assert "PROBLEM unverified finish: 1" in out


def test_clean_trace(tmp_path):
    recs = [rec("Stable prompt.", "task", sse(tool="bash")), rec("Stable prompt.", "task", sse("Done."))]
    out = "\n".join(diagnose(load(write(tmp_path, recs))))
    assert "ok cache" in out and "ok verification" in out and "PROBLEM" not in out


def test_cli_observe_turns_all_fixes_off(monkeypatch):
    import localagent.cli as cli
    seen = {}
    monkeypatch.setattr(cli, "port_in_use", lambda h, p: False)
    import uvicorn
    monkeypatch.setattr(uvicorn, "run", lambda app, **kw: seen.setdefault("app", app))
    import localagent.server as server
    real = server.build_app
    monkeypatch.setattr(server, "build_app", lambda s, **kw: seen.setdefault("s", s) and real(s, **kw))
    cli.main(["serve", "--observe", "--trace", "x.jsonl"])
    s = seen["s"]
    assert not (s.prefix or s.verify or s.sidecalls) and s.trace_path == "x.jsonl"


def test_claude_code_trace(tmp_path):
    import json as _j

    from localagent.doctor import diagnose, load

    def rec(ver, first, status=200, fixes=()):
        q = {"model": "q", "system": [{"type": "text", "text": f"x-anthropic-billing-header: cc_version=2.1.330.{ver};"},
                                      {"type": "text", "text": "You are an agent." * 50}],
             "tools": [{"name": "Bash"}, {"name": "Edit"}],
             "messages": [{"role": "user", "content": [{"type": "text", "text": first}]},
                          {"role": "system", "content": [{"type": "text", "text": "# Environment"}]}]}
        resp = 'event: message_start\ndata: {"type":"message_start","message":{"usage":{"input_tokens":13000,"cache_read_input_tokens":0}}}\n\n' \
               'event: message_delta\ndata: {"type":"message_delta","delta":{"stop_reason":"end_turn"},"usage":{"output_tokens":5}}\n\n'
        return {"path": "/v1/messages", "total_s": 200, "prefill_s": 190, "status": status, "fixes": list(fixes),
                "request": q, "response": resp}

    p = tmp_path / "t.jsonl"
    p.write_text("\n".join(_j.dumps(r) for r in (rec("b54", "task one", fixes=["sysmerge"]), rec("f62", "task two", fixes=["sysmerge"]))))
    out = "\n".join(diagnose(load(str(p))))
    assert "2 sessions" in out and "PROBLEM chat template" in out and "PROBLEM cache" in out
    assert "CLAUDE_CODE_ATTRIBUTION_HEADER" in out and "Re-reading prompts" in out
    # Claude Code's own free route is named too, so nobody needs localagent where it isn't needed
    assert "ANTHROPIC_MODEL=claude-sonnet-4-5" in out and "--exclude-dynamic-system-prompt-sections" in out


def test_claude_code_names_every_changing_part(tmp_path):
    """The billing line is the first change; the memory folder further down must not hide behind it."""
    def rec(ver, project, first):
        rules = "".join(f"Rule {i}.\n" for i in range(40))
        q = {"model": "q", "tools": [{"name": "Bash"}, {"name": "Edit"}],
             "system": [{"type": "text", "text": f"x-anthropic-billing-header: cc_version=2.1.330.{ver};"},
                        {"type": "text", "text": rules + f"You have a persistent file-based memory at `/Users/u/.claude/projects/{project}/memory/`. Use it.\n" + rules}],
             "messages": [{"role": "user", "content": [{"type": "text", "text": first}]}]}
        resp = 'event: message_delta\ndata: {"type":"message_delta","delta":{"stop_reason":"tool_use"}}\n\n'
        return {"path": "/v1/messages", "total_s": 100, "request": q, "response": resp}

    recs = [rec("b54", "shop", "task one"), rec("f62", "todo", "task two"), rec("a11", "todo", "task three")]
    out = "\n".join(diagnose(load(write(tmp_path, recs))))
    assert "changing parts: billing line (2x), project memory folder (1x)" in out
    assert "memory folder in the system prompt" in out


def test_one_kind_of_change_keeps_the_short_report(tmp_path):
    recs = [rec("You are an agent. cwd=/a. Rules...", "t1", sse(tool="bash")),
            rec("You are an agent. cwd=/b. Rules...", "t2", sse(tool="bash"))]
    out = "\n".join(diagnose(load(write(tmp_path, recs))))
    assert "PROBLEM cache" in out and "changing parts" not in out
    assert "exclude-dynamic" not in out          # Claude Code advice only for Claude Code


def test_report_reads_both_apis_and_skips_a_broken_line(tmp_path, capsys):
    import types

    from localagent.cli import report
    cc = 'event: message_start\ndata: {"type":"message_start","message":{"usage":{"input_tokens":64,"cache_read_input_tokens":12977}}}\n\n' \
         'event: content_block_delta\ndata: {"type":"content_block_delta","delta":{"type":"text_delta","text":"Fixed it."}}\n\n'
    p = tmp_path / "t.jsonl"
    p.write_text("\n".join([json.dumps(rec("S", "u", sse("Done."))),
                            json.dumps({"path": "/v1/messages", "total_s": 32.6, "fixes": ["prefix"], "response": cc}),
                            '{"path": "/v1/messages", "respo']), encoding="utf-8")
    report(types.SimpleNamespace(trace=str(p)))
    out = capsys.readouterr().out.splitlines()
    assert len(out) == 2 and "'Done.'" in out[0]
    assert "read=    64 cached= 12977" in out[1] and "'Fixed it.'" in out[1]


def test_report_missing_file_says_how_to_record(tmp_path):
    import types

    import pytest
    from localagent.cli import report
    with pytest.raises(SystemExit) as e:
        report(types.SimpleNamespace(trace=str(tmp_path / "nope.jsonl")))
    assert "--trace" in str(e.value)


def test_sessions_that_open_with_the_same_example_are_told_apart(tmp_path):
    """Aider opens every session with the same example exchange, and sends the task with
    reminders appended at first and without them later."""
    example = ({"role": "assistant", "content": "Ok, I will..."},)
    task_a = "Fix the failing test in shop/discount.py, do not change the tests."
    task_b = "Implement parse() in config.py as described in its docstring, please."
    def aider(*later):
        return rec("Act as an expert developer.", "Change the greeting", sse("ok"), tools=None,
                   extra_msgs=example + tuple({"role": "user", "content": t} for t in later))
    recs = [aider(task_a + "\n\nReminder: use SEARCH/REPLACE blocks."),
            aider(task_a, "I added these files to the chat: shop/discount.py"),
            aider(task_b + "\n\nReminder: use SEARCH/REPLACE blocks.")]
    out = "\n".join(diagnose(load(write(tmp_path, recs))))
    assert "3 requests, 2 sessions" in out


def test_sessions_that_end_with_the_same_reminder_are_told_apart(tmp_path):
    """Cline ends every session's messages with the same fixed reminder."""
    remind = {"role": "user", "content": "[SYSTEM] This run is not complete until you call a finishing tool."}
    def cline(task, n):
        steps = tuple(m for i in range(n) for m in ({"role": "assistant", "content": f"step {i}"},
                                                    {"role": "user", "content": f"result {i}"}))
        return rec("You are Cline.", task, sse("ok"), extra_msgs=steps + (remind,))
    recs = [cline("Fix the failing test in shop/discount.py, do not change the tests.", 0),
            cline("Fix the failing test in shop/discount.py, do not change the tests.", 1),
            cline("Implement parse() in config.py as described in its docstring, please.", 0),
            cline("Implement parse() in config.py as described in its docstring, please.", 1)]
    out = "\n".join(diagnose(load(write(tmp_path, recs))))
    assert "4 requests, 2 sessions" in out


def test_reports_time_spent_thinking(tmp_path):
    def thinking(n):
        delta = {"reasoning_content": "x" * 300 * n, "content": "x" * 100}
        fin = {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
               "timings": {"predicted_n": 400, "predicted_ms": 60000}}
        return ("data: " + json.dumps({"choices": [{"index": 0, "delta": delta}]}) + "\n\n"
                + "data: " + json.dumps(fin) + "\n\ndata: [DONE]\n\n")
    out = "\n".join(diagnose(load(write(tmp_path, [rec("S", "task", thinking(1), total=70)]))))
    assert "Thinking: ~0.8 min (64% of model time)" in out
    out = "\n".join(diagnose(load(write(tmp_path, [rec("S", "task", sse("Done."), total=70)]))))
    assert "Thinking" not in out


def test_app_timeout_and_resend_is_reported(tmp_path):
    """Free Claude Code waits 120 s for the first event, then hangs up and sends the request
    again: the cut-off request has no finish, only llama.cpp's keep-alive comments."""
    cut = rec("Stable prompt.", "task", ":\n\n:\n\n", total=120.1)
    recs = [cut, rec("Stable prompt.", "task", sse(tool="bash"), total=60), rec("Stable prompt.", "task", sse("Done."))]
    out = "\n".join(diagnose(load(write(tmp_path, recs))))
    assert "PROBLEM timeout: 1 time(s)" in out and "~120 s" in out and "HTTP_READ_TIMEOUT" in out


def test_no_timeout_reported_for_short_or_not_resent_or_failed_requests(tmp_path):
    short = rec("Stable prompt.", "task", ":\n\n", total=5)                 # user pressed Esc quickly
    lone = rec("Stable prompt.", "other task", ":\n\n", total=200)          # never sent again
    failed = rec("Stable prompt.", "task", '{"error": {"code": 500, "message": "model failed to load"}}', total=45)
    recs = [short, rec("Stable prompt.", "task", sse("Done.")), failed, rec("Stable prompt.", "task", sse("Done.")), lone]
    assert "PROBLEM timeout" not in "\n".join(diagnose(load(write(tmp_path, recs))))


def test_timeout_with_a_server_that_kept_the_half_read_prompt_says_little_was_lost(tmp_path):
    cut = rec("Stable prompt.", "task", ":\n\n:\n\n", total=120.1)
    again = rec("Stable prompt.", "task", sse(tool="bash", timings={"prompt_n": 2600, "cache_n": 10800}), total=60)
    out = "\n".join(diagnose(load(write(tmp_path, [cut, again, rec("Stable prompt.", "task", sse("Done."))]))))
    assert "PROBLEM timeout: 1" in out and "little was lost" in out and "min of waiting" not in out


def test_crafted_trace_neither_crashes_nor_reaches_the_terminal_raw(tmp_path, capsys):
    """Security review: control sequences in `fixes`, and non-object lines, from a shared trace."""
    from types import SimpleNamespace
    from localagent.cli import report
    evil = {**rec("Stable prompt.", "task", sse("Done.")), "fixes": ["\x1b]0;PWNED\x07\x1b[2J", 3], "server": "\x1b[31m"}
    p = tmp_path / "t.jsonl"
    p.write_text("\n".join(["null", "1", '"x"', "[]", json.dumps({"path": 5}), json.dumps({**evil, "request": {"messages": [1, "x"]}}),
                            json.dumps(evil)]), encoding="utf-8")
    out = "\n".join(diagnose(load(str(p))))
    report(SimpleNamespace(trace=str(p)))
    printed = out + capsys.readouterr().out
    assert "\x1b" not in printed and "\x07" not in printed and "#  1" in printed


def test_timeout_check_ignores_streamed_errors_and_other_kinds_of_request(tmp_path):
    """Re-review findings: an error event on HTTP 200 is an error, and a cut-off title request
    followed by the agent request with the same user text is not a resend."""
    err = rec("Stable prompt.", "task", 'data: {"error": {"message": "boom"}}\n\n', total=40)
    title = rec("You are a title generator.", "task", ":\n\n", tools=None, total=40)
    recs = [err, rec("Stable prompt.", "task", sse("Done.")), title, rec("Stable prompt.", "task", sse("Done."))]
    assert "PROBLEM timeout" not in "\n".join(diagnose(load(write(tmp_path, recs))))


def test_local_apps_and_extensions_pass_the_origin_check():
    from localagent.server import local_origin
    for ok in ("chrome-extension://abc", "moz-extension://x", "vscode-webview://y", "tauri://localhost",
               "http://tauri.localhost", "http://app.localhost:3000"):
        assert local_origin(ok), ok
    for bad in ("null", "https://evil.example", "http://localhost.evil.example", "file://", "http://127.0.0.1.nip.io"):
        assert not local_origin(bad), bad


def test_observe_trace_goes_to_user_folder_not_cwd(monkeypatch, tmp_path):
    import localagent.cli as cli
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setattr(cli.os.path, "expanduser", lambda p: p.replace("~", str(tmp_path / "home")), raising=False) \
        if hasattr(cli, "os") else None
    monkeypatch.chdir(tmp_path)
    seen = {}
    monkeypatch.setattr(cli, "port_in_use", lambda h, p: False)
    import uvicorn
    monkeypatch.setattr(uvicorn, "run", lambda app, **kw: None)
    import localagent.server as server
    real = server.build_app
    monkeypatch.setattr(server, "build_app", lambda s, **kw: seen.setdefault("s", s) and real(s, **kw))
    cli.main(["serve", "--observe"])
    path = seen["s"].trace_path
    assert path.startswith(cli.trace_dir()) and not path.startswith(str(tmp_path / "trace-"))
    assert not list(tmp_path.glob("*.jsonl"))          # nothing written in the project folder


def test_doctor_without_file_reads_newest_trace(monkeypatch, tmp_path, capsys):
    import localagent.cli as cli
    d = tmp_path / "traces"
    monkeypatch.setattr(cli, "trace_dir", lambda: str(d))
    with pytest.raises(SystemExit) as e:          # none recorded yet: says how to record one
        cli.main(["doctor"])
    assert "--observe" in str(e.value)
    d.mkdir()
    (d / "trace-20260101-000000.jsonl").write_text("", encoding="utf-8")
    (d / "trace-20261127-120000.jsonl").write_text("", encoding="utf-8")
    seen = {}
    import localagent.doctor as doc
    monkeypatch.setattr(doc, "load", lambda p: seen.setdefault("p", p) and [])
    monkeypatch.setattr(doc, "diagnose", lambda reqs: [])
    cli.main(["doctor"])
    assert seen["p"].endswith("trace-20261127-120000.jsonl")
