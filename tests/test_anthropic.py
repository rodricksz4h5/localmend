"""Claude Code (/v1/messages): the system prompt must stay the same across sessions
and projects, so a local server can reuse its prompt cache."""
import copy
import json

import httpx
from starlette.testclient import TestClient

from localagent.fixes import anthropic
from localagent.fixes.prefix import PrefixStabilizer
from localagent.server import Settings, build_app

TOOLS = [{"name": "Bash", "input_schema": {"type": "object"}}]


def cc(project: str, billing: str = "b54", prompt: str = "fix it") -> dict:
    """A Claude Code 2.1.330 request, trimmed: billing line, two system blocks, the
    project's memory folder inside the last one."""
    rules = "You are a coding agent.\n" * 20
    mem = (f"# Memory\n\nYou have a persistent file-based memory at `C:\\Users\\u\\.claude\\projects\\{project}\\memory\\`. "
           f"This directory already exists - write to it directly.\n")
    return {"model": "qwen", "stream": True, "tools": copy.deepcopy(TOOLS), "system": [
        {"type": "text", "text": f"x-anthropic-billing-header: cc_version=2.1.330.{billing}; cc_entrypoint=sdk-cli;"},
        {"type": "text", "text": "You are a Claude agent.", "cache_control": {"type": "ephemeral"}},
        {"type": "text", "text": rules + mem + rules, "cache_control": {"type": "ephemeral"}}],
        "messages": [{"role": "user", "content": [{"type": "text", "text": prompt}]}]}


def test_two_projects_get_the_same_system_prompt():
    st = PrefixStabilizer()
    a, b = cc("C--work-shop", "b54", "fix the discount"), cc("C--work-todo", "f62", "add a due date")
    assert anthropic.stabilize(a, st) and anthropic.stabilize(b, st)
    assert a["system"] == b["system"] and a["tools"] == b["tools"]
    text = a["system"][-1]["text"]
    assert "C--work" not in text and anthropic.MEMORY_REF in text
    assert a["system"][-1]["cache_control"] == {"type": "ephemeral"}       # block kept as it was
    first = a["messages"][0]["content"]
    assert first[0]["text"].startswith("<system-reminder>\nMemory directory: `C:\\Users\\u\\.claude\\projects\\C--work-shop\\memory\\`")
    assert first[1]["text"] == "fix the discount"


def test_same_session_stays_byte_identical_request_after_request():
    st = PrefixStabilizer()
    r1 = cc("C--work-shop")
    r2 = cc("C--work-shop")
    r2["messages"] += [{"role": "assistant", "content": [{"type": "text", "text": "ok"}]},
                       {"role": "user", "content": [{"type": "text", "text": "go on"}]}]
    anthropic.stabilize(r1, st)
    anthropic.stabilize(r2, st)
    assert r1["system"] == r2["system"] and r1["messages"][0] == r2["messages"][0]


def test_string_system_and_string_first_message():
    st = PrefixStabilizer()
    req = {"system": "Rules.\nYou have a persistent file-based memory at `/home/u/p/memory/`. Use it.",
           "messages": [{"role": "user", "content": "hi"}]}
    assert anthropic.stabilize(req, st)
    assert req["system"] == f"Rules.\nYou have a persistent file-based memory at {anthropic.MEMORY_REF}. Use it."
    assert req["messages"][0]["content"] == "<system-reminder>\nMemory directory: `/home/u/p/memory/`\n</system-reminder>\n\nhi"


def test_nothing_to_move_leaves_the_request_alone():
    st = PrefixStabilizer()
    req = {"system": [{"type": "text", "text": "You are an agent."}],
           "messages": [{"role": "user", "content": [{"type": "text", "text": "hi"}]}]}
    before = copy.deepcopy(req)
    assert not anthropic.stabilize(req, st) and req == before


def test_tool_results_stay_first_in_the_user_message():
    msg = {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "x"},
                                       {"type": "text", "text": "and"}]}
    anthropic._prepend_note(msg, "NOTE")
    assert [b.get("type") for b in msg["content"]] == ["tool_result", "text", "text"]
    assert msg["content"][1]["text"] == "NOTE"


def test_the_callers_request_object_is_not_mutated_in_its_messages():
    st = PrefixStabilizer()
    req = cc("C--work-shop")
    first = req["messages"][0]
    anthropic.stabilize(req, st)
    assert first["content"] == [{"type": "text", "text": "fix it"}]     # copied, not changed in place


def test_learns_other_changing_parts_too():
    """A part Claude Code may add later (here a date line) is learned like for other apps."""
    st = PrefixStabilizer()
    head = "".join(f"Rule {i}: be careful.\n" for i in range(30))
    tail = "".join(f"Note {i}: keep going.\n" for i in range(30))
    reqs = [{"tools": TOOLS, "system": [{"type": "text", "text": head + f"Today is 2026-11-{d}.\n" + tail}],
             "messages": [{"role": "user", "content": "hi"}]} for d in (20, 21, 22)]
    anthropic.stabilize(reqs[0], st)
    anthropic.stabilize(reqs[1], st)       # learns the date line here
    anthropic.stabilize(reqs[2], st)
    assert reqs[1]["system"] == reqs[2]["system"] and "Today" not in reqs[2]["system"][0]["text"]
    assert "Today is 2026-11-22." in reqs[2]["messages"][0]["content"]


def upstream(seen):
    def handle(request):
        if request.url.path in ("/api/version", "/props", "/api/v0/models"):
            return httpx.Response(404)
        seen.append(json.loads(request.content))
        return httpx.Response(200, stream=httpx.ByteStream(b"data: {}\n\n"), headers={"content-type": "text/event-stream"})
    return handle


def test_through_the_proxy_and_switched_off_with_no_prefix():
    seen = []
    c = TestClient(build_app(Settings(upstream="http://up"), transport=httpx.MockTransport(upstream(seen))))
    c.post("/v1/messages", json=cc("C--a"))
    c.post("/v1/messages", json=cc("C--b", "f62"))
    assert seen[0]["system"] == seen[1]["system"] and len(seen[0]["system"]) == 2

    seen = []
    c = TestClient(build_app(Settings(upstream="http://up", prefix=False), transport=httpx.MockTransport(upstream(seen))))
    c.post("/v1/messages", json=cc("C--a"))
    assert seen[0] == cc("C--a")


# ---- verify guard on /v1/messages ----

from localagent.fixes import verify  # noqa: E402

CC_TOOLS = [{"name": n, "input_schema": {"type": "object"}} for n in ("Bash", "Read", "Edit", "Write")]


def sse_answer(text=None, tool=None):
    """A streamed Anthropic reply: a final text answer, or a tool call."""
    ev = [("message_start", {"type": "message_start", "message": {"usage": {"input_tokens": 10}}})]
    if tool:
        ev += [("content_block_start", {"type": "content_block_start", "index": 0,
                                        "content_block": {"type": "tool_use", "id": "t9", "name": tool, "input": {}}}),
               ("message_delta", {"type": "message_delta", "delta": {"stop_reason": "tool_use"}})]
    else:
        ev += [("content_block_start", {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}}),
               ("content_block_delta", {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": text}}),
               ("message_delta", {"type": "message_delta", "delta": {"stop_reason": "end_turn"}})]
    body = "".join(f"event: {e}\ndata: {json.dumps(d)}\n\n" for e, d in ev)
    return httpx.Response(200, content=body.encode(), headers={"content-type": "text/event-stream"})


class Upstream:
    def __init__(self, *answers):
        self.answers = list(answers)
        self.seen = []

    def __call__(self, request):
        if request.url.path in ("/api/version", "/props", "/api/v0/models"):
            return httpx.Response(404)
        self.seen.append(json.loads(request.content))
        a = self.answers.pop(0)
        return a() if callable(a) else a


def call(i, name, inp):
    return {"role": "assistant", "content": [{"type": "tool_use", "id": f"c{i}", "name": name, "input": inp}]}


def result(i):
    return {"role": "user", "content": [{"type": "tool_result", "tool_use_id": f"c{i}", "content": "ok"}]}


def edited(path="shop/discount.py"):
    return [{"role": "user", "content": [{"type": "text", "text": "fix the discount bug"}]},
            call(1, "Read", {"file_path": path}), result(1),
            call(2, "Edit", {"file_path": path, "old_string": "a", "new_string": "b"}), result(2)]


def cc_req(messages):
    return {"model": "qwen", "stream": True, "max_tokens": 1000, "tools": copy.deepcopy(CC_TOOLS),
            "system": [{"type": "text", "text": "You are an agent."}], "messages": messages}


def proxy(up, **kw):
    return TestClient(build_app(Settings(upstream="http://up", **kw), transport=httpx.MockTransport(up)))


def test_verify_reads_anthropic_history():
    assert verify.should_arm(cc_req(edited()))
    assert not verify.should_arm(cc_req(edited() + [call(3, "Bash", {"command": "pytest"}), result(3)]))
    assert not verify.should_arm(cc_req(edited("NOTES.md")))           # not code
    no_shell = cc_req(edited())
    no_shell["tools"] = [t for t in CC_TOOLS if t["name"] != "Bash"]
    assert not verify.should_arm(no_shell)


def test_done_without_running_is_held_and_nudged_once():
    up = Upstream(sse_answer("Done, fixed."), sse_answer("Ran it, all good."))
    r = proxy(up).post("/v1/messages", json=cc_req(edited()))
    assert r.status_code == 200 and "Ran it, all good." in r.text and "Done, fixed." not in r.text
    second = up.seen[1]["messages"]
    assert second[-2] == {"role": "assistant", "content": "Done, fixed."}
    assert second[-1] == {"role": "user", "content": verify.NUDGE}
    assert up.seen[1]["messages"][:-2] == up.seen[0]["messages"]


def test_tool_calls_and_verified_work_pass_straight_through():
    up = Upstream(sse_answer(tool="Bash"))
    r = proxy(up).post("/v1/messages", json=cc_req(edited()))
    assert r.status_code == 200 and '"tool_use"' in r.text and len(up.seen) == 1
    up = Upstream(sse_answer("Done."))
    proxy(up).post("/v1/messages", json=cc_req(edited() + [call(3, "Bash", {"command": "pytest"}), result(3)]))
    assert len(up.seen) == 1


def test_switched_off():
    up = Upstream(sse_answer("Done, fixed."))
    r = proxy(up, verify=False).post("/v1/messages", json=cc_req(edited()))
    assert "Done, fixed." in r.text and len(up.seen) == 1


def test_later_requests_keep_the_nudge_then_wrap_up_without_a_second_user_turn():
    up = Upstream(sse_answer("Done, fixed."), sse_answer(tool="Bash"), *[sse_answer(tool="Bash")] * 10)
    c = proxy(up)
    c.post("/v1/messages", json=cc_req(edited()))
    hist = edited()
    n = len(hist)
    # The harness goes on from the second answer; the nudge is put back at the same spot.
    for i in range(10, 10 + verify.BUDGET):
        hist = hist + [call(i, "Bash", {"command": "pytest"}), result(i)]
        c.post("/v1/messages", json=cc_req(hist))
        sent = up.seen[-1]
        assert sent["messages"][n:n + 2] == [{"role": "assistant", "content": "Done, fixed."},
                                             {"role": "user", "content": verify.NUDGE}]
    assert sent["tool_choice"] == {"type": "none"}
    last = sent["messages"][-1]
    assert last["role"] == "user" and last["content"][0]["type"] == "tool_result"
    assert last["content"][-1] == {"type": "text", "text": verify.WRAPUP}
    assert "tool_choice" not in up.seen[-2]


def test_no_wrap_up_once_the_user_gives_a_new_task():
    up = Upstream(sse_answer("Done, fixed."), *[sse_answer(tool="Bash")] * 10)
    c = proxy(up)
    c.post("/v1/messages", json=cc_req(edited()))
    hist = edited() + [{"role": "assistant", "content": [{"type": "text", "text": "Ran it."}]},
                       {"role": "user", "content": [{"type": "text", "text": "now add a --verbose flag"}]}]
    for i in range(10, 10 + verify.BUDGET + 1):
        hist = hist + [call(i, "Bash", {"command": "ls"}), result(i)]
        c.post("/v1/messages", json=cc_req(hist))
    assert all("tool_choice" not in s for s in up.seen)


def test_failed_nudge_hands_back_the_first_answer_and_is_not_remembered():
    up = Upstream(sse_answer("Done, fixed."), httpx.Response(500, json={"error": "boom"}),
                  sse_answer("Done, fixed."), sse_answer("checked"))
    c = proxy(up)
    r = c.post("/v1/messages", json=cc_req(edited()))
    assert r.status_code == 200 and "Done, fixed." in r.text
    r = c.post("/v1/messages", json=cc_req(edited()))       # retried: armed again, nudged this time
    assert "checked" in r.text and len(up.seen) == 4


def test_held_answer_counts_in_doctor(tmp_path):
    from localagent import doctor
    up = Upstream(sse_answer("Done, fixed."), sse_answer("Ran it."))
    p = tmp_path / "t.jsonl"
    c = TestClient(build_app(Settings(upstream="http://up", trace_path=str(p)), transport=httpx.MockTransport(up)))
    c.post("/v1/messages", json=cc_req(edited()))
    reqs = doctor.load(str(p))
    assert len(reqs) == 1 and reqs[0].unverified_final and "verify" in reqs[0].fixes


def marked(messages):
    """Like Claude Code: a cache mark on the last block of the newest message only."""
    out = copy.deepcopy(messages)
    last = out[-1]["content"]
    last[-1] = dict(last[-1], cache_control={"type": "ephemeral"})
    return out


def test_moving_cache_marks_do_not_lose_the_session():
    # held answer + nudged answer, then one answer per later request
    up = Upstream(sse_answer("Done, fixed."), sse_answer(tool="Bash"), sse_answer(tool="Bash"),
                  sse_answer(tool="Bash"), sse_answer("Looks fine."))
    c = proxy(up)
    hist = edited()
    c.post("/v1/messages", json=cc_req(marked(hist)))
    n = len(hist)
    hist = hist + [call(10, "Bash", {"command": "pytest"}), result(10)]
    c.post("/v1/messages", json=cc_req(marked(hist)))
    assert up.seen[-1]["messages"][n:n + 2] == [{"role": "assistant", "content": "Done, fixed."},
                                                {"role": "user", "content": verify.NUDGE}]
    # an answer without a run later in the same session is not nudged a second time
    hist = hist + [call(11, "Edit", {"file_path": "shop/discount.py"}), result(11)]
    c.post("/v1/messages", json=cc_req(marked(hist)))
    r = c.post("/v1/messages", json=cc_req(marked(hist)))
    assert "Looks fine." in r.text and len(up.seen) == 5
    assert up.seen[-1]["messages"][n:n + 2][1] == {"role": "user", "content": verify.NUDGE}


def test_wrap_up_tool_choice_in_the_form_each_server_honours():
    from localagent import upstream
    for server, want in ((upstream.LLAMACPP, "none"), (upstream.OLLAMA, {"type": "none"}),
                         (upstream.OTHER, {"type": "none"})):
        st = verify.Sessions()
        hist = edited()
        st.mark(cc_req(hist), "Done.")
        for i in range(verify.BUDGET):
            hist = hist + [call(10 + i, "Bash", {"command": "ls"}), result(10 + i)]
        req = cc_req(hist)
        assert st.restore(req) and st.wrap_up(req, server, anthropic=True)
        assert req["tool_choice"] == want


def test_base_url_with_v1_still_works(capsys):
    up = Upstream(sse_answer("hi"))
    c = proxy(up, log=True)
    r = c.post("/v1/v1/messages", json={"model": "q", "stream": True, "messages": [{"role": "user", "content": "hi"}]})
    assert r.status_code == 200 and "hi" in r.text and len(up.seen) == 1
    assert "should be just the address" in capsys.readouterr().err


# ---- servers that can't reuse their cache across sessions (sliding-window models) ----

from localagent.fixes.prefix import ReuseWatch  # noqa: E402


def usage_answer(read, reused):
    ev = [("message_start", {"type": "message_start", "message": {"usage": {
               "input_tokens": read, "cache_read_input_tokens": reused}}}),
          ("message_delta", {"type": "message_delta", "delta": {"stop_reason": "tool_use"}})]
    body = "".join(f"event: {e}\ndata: {json.dumps(d)}\n\n" for e, d in ev)
    return httpx.Response(200, content=body.encode(), headers={"content-type": "text/event-stream"})


def sessions(up, n):
    c = proxy(up)
    for i in range(n):
        c.post("/v1/messages", json=cc(f"C--p{i}", f"b{i}", f"task {i}"))


def test_no_reuse_across_sessions_stops_moving(capsys):
    """Gemma 4 on Ollama: every new session re-read ~12k tokens, moved or not."""
    up = Upstream(*[usage_answer(12000, 0) for _ in range(4)])
    sessions(up, 4)
    moved = [s["messages"][0]["content"][0]["text"].startswith("<system-reminder>\nMemory directory") for s in up.seen]
    assert moved == [True, True, True, False]        # 1st sets the baseline, 2nd and 3rd miss, then off
    last = up.seen[3]
    assert "C--p3" in last["system"][-1]["text"]                 # left where Claude Code put it
    assert not any("cc_version" in b["text"] for b in last["system"])   # billing line still dropped
    assert last["messages"][0]["content"] == [{"type": "text", "text": "task 3"}]
    assert capsys.readouterr().err.count("can't reuse its cache") == 1


def test_a_server_that_reuses_keeps_moving():
    """Qwen3.5 on llama.cpp: new sessions reused 10,590 tokens."""
    up = Upstream(usage_answer(13000, 0), *[usage_answer(2500, 10590) for _ in range(4)])
    sessions(up, 5)
    assert all(s["messages"][0]["content"][0]["text"].startswith("<system-reminder>\nMemory directory") for s in up.seen)


def test_reuse_watch_rules():
    w = ReuseWatch()
    assert not w.seen("a", 12000, 0)           # first time this prompt: says nothing
    assert not w.seen("b", 12000, 0)           # a different prompt (e.g. a side call): not a repeat
    assert not w.seen("a", 12000, None)        # server doesn't report reuse: unknown
    assert not w.seen("a", 300, 0)             # too small to tell
    assert not w.seen("a", 12000, 0)           # 1st miss
    assert not w.seen("a", 2000, 10000)        # reused: misses start over
    assert not w.seen("a", 12000, 0)
    assert w.seen("a", 12000, 0) and w.off     # 2 in a row
    assert not w.seen("a", 12000, 0)           # says it once


def test_doctor_says_moving_gains_nothing(tmp_path):
    from localagent.doctor import diagnose, load

    def rec(i, reused, sig="s1"):
        q = cc(f"C--p{i}", f"b{i}", f"task {i}")
        u = '"input_tokens":12000' + ("" if reused is None else f',"cache_read_input_tokens":{reused}')
        resp = f'event: message_start\ndata: {{"type":"message_start","message":{{"usage":{{{u}}}}}}}\n\n'
        return {"path": "/v1/messages", "total_s": 150, "fixes": ["prefix"], "request": q, "response": resp,
                **({"sent_sig": sig} if sig else {})}

    def says(recs):
        p = tmp_path / "t.jsonl"
        p.write_text("\n".join(json.dumps(r) for r in recs), encoding="utf-8")
        return "can't reuse its cache from one session to the next" in "\n".join(diagnose(load(str(p))))

    assert says([rec(i, 0) for i in range(3)])
    assert not says([rec(i, 0 if i == 0 else 10590) for i in range(3)])   # it did reuse
    assert not says([rec(i, None) for i in range(3)])                     # count not reported
    assert not says([rec(i, 0, sig=f"s{i}") for i in range(3)])           # prompt start changed
    assert not says([rec(i, 0, sig=None) for i in range(3)])              # old trace: can't tell


def test_doctor_ignores_an_unreported_cache_count(tmp_path):
    """Ollama's OpenAI-style API reports no reused-token count; that is not a zero."""
    from localagent.doctor import load
    resp = 'data: {"choices":[],"timings":{"prompt_n":12000,"prompt_ms":90000,"predicted_n":5,"predicted_ms":400}}\n\n'
    q = {"model": "m", "messages": [{"role": "system", "content": "S"}, {"role": "user", "content": "u"}]}
    p = tmp_path / "t.jsonl"
    p.write_text(json.dumps({"path": "/v1/chat/completions", "total_s": 90, "request": q, "response": resp}),
                 encoding="utf-8")
    assert not load(str(p))[0].cache_known


def test_trace_records_the_prompt_start_the_server_got(tmp_path):
    """Two projects: different memory folders as Claude Code sent them, the same prompt start after moving."""
    p = tmp_path / "t.jsonl"
    up = Upstream(*[usage_answer(12000, 0) for _ in range(2)])
    c = TestClient(build_app(Settings(upstream="http://up", trace_path=str(p)), transport=httpx.MockTransport(up)))
    c.post("/v1/messages", json=cc("C--p0", "b0", "task 0"))
    c.post("/v1/messages", json=cc("C--p1", "b1", "task 1"))
    recs = [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines()]
    assert recs[0]["request"]["system"] != recs[1]["request"]["system"]
    assert recs[0]["sent_sig"] == recs[1]["sent_sig"]


def test_turning_off_never_changes_a_running_session():
    """Off is decided after a session's first answer; the rest of that session keeps
    its layout (else one more full re-read, and verify loses its place)."""
    up = Upstream(*[usage_answer(12000, 0) for _ in range(6)])
    c = proxy(up)
    for i in range(3):
        c.post("/v1/messages", json=cc(f"C--p{i}", f"b{i}", f"task {i}"))
    # the 3rd session just turned moving off; its next turn keeps the moved layout
    later = cc("C--p2", "b2", "task 2")
    later["messages"] += [{"role": "assistant", "content": [{"type": "text", "text": "ok"}]},
                          {"role": "user", "content": [{"type": "text", "text": "go on"}]}]
    c.post("/v1/messages", json=later)
    assert up.seen[3]["system"] == up.seen[2]["system"]
    assert up.seen[3]["messages"][0] == up.seen[2]["messages"][0]
    # an older session too
    first = cc("C--p0", "b0", "task 0")
    first["messages"] += later["messages"][1:]
    c.post("/v1/messages", json=first)
    assert up.seen[4]["system"] == up.seen[0]["system"]
    # a new session starts without moving
    c.post("/v1/messages", json=cc("C--p9", "b9", "task 9"))
    assert "C--p9" in up.seen[5]["system"][-1]["text"]
    assert up.seen[5]["messages"][0]["content"] == [{"type": "text", "text": "task 9"}]


def test_session_key_ignores_moving_cache_marks():
    a = cc("C--p", "b", "t")
    b = copy.deepcopy(a)
    b["messages"][0]["content"][0]["cache_control"] = {"type": "ephemeral"}
    assert ReuseWatch.session_key(a, verify._no_cache_marks) == ReuseWatch.session_key(b, verify._no_cache_marks)
