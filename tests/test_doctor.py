import json

from localagent.doctor import diagnose, first_diff, load

TOOLS = [{"type": "function", "function": {"name": n}} for n in ("bash", "edit")]


def sse(content="", tool=None, timings=None):
    delta = {"content": content} if not tool else {"tool_calls": [{"index": 0, "id": "1", "type": "function",
                                                                    "function": {"name": tool, "arguments": "{}"}}]}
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
                                                     "function": {"name": "edit", "arguments": "{}"}}]},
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
