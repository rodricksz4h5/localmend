import copy

from localagent.fixes.prefix import PrefixStabilizer

TOOLS = [{"type": "function", "function": {"name": "bash", "parameters": {}}}]
BIG_A = "You are a coding agent.\n" + "".join(f"Rule {i}: be careful.\n" for i in range(200))
BIG_B = "".join(f"Tool guidance {i}: use tools well.\n" for i in range(200))


def opencode_req(cwd, task):
    system = (BIG_A + "Here is some useful information about the environment you are running in:\n<env>\n"
              f"  Working directory: {cwd}\n  Today's date: Sat Nov 14 2026\n</env>\n" + BIG_B)
    return {"model": "m", "tools": TOOLS, "messages": [{"role": "system", "content": system},
                                                        {"role": "user", "content": task}]}


def generic_req(volatile, task):
    system = BIG_A + f"Current folder: {volatile}\nGit branch: main\n" + BIG_B
    return {"model": "m", "tools": TOOLS, "messages": [{"role": "system", "content": system},
                                                        {"role": "user", "content": task}]}


def test_known_pattern_makes_system_identical_from_first_session():
    st = PrefixStabilizer()
    a, b = opencode_req("/w/one", "fix bug"), opencode_req("/w/two", "add feature")
    assert st.apply(a) and st.apply(b)
    assert a["messages"][0]["content"] == b["messages"][0]["content"]
    assert "<env>" not in a["messages"][0]["content"]
    assert a["messages"][1]["content"].startswith("Here is some useful information")
    assert "/w/one" in a["messages"][1]["content"] and a["messages"][1]["content"].endswith("fix bug")


def test_learns_unknown_volatile_region_after_one_change():
    st = PrefixStabilizer()
    r1 = generic_req("/a", "t1")
    assert st.apply(r1) == []                    # nothing known yet
    r2 = generic_req("/b", "t2")
    assert st.apply(r2)                          # learned from the diff
    r3 = generic_req("/c/deeper/path", "t3")
    assert st.apply(r3)
    assert r2["messages"][0]["content"] == r3["messages"][0]["content"]
    assert "Current folder: /c/deeper/path" in r3["messages"][1]["content"]
    assert r3["messages"][1]["content"].endswith("t3")


def test_same_session_requests_stay_identical():
    st = PrefixStabilizer()
    for v in ("/a", "/b"):
        st.apply(generic_req(v, "x"))
    turn1 = generic_req("/c", "task")
    turn2 = copy.deepcopy(generic_req("/c", "task"))
    turn2["messages"] += [{"role": "assistant", "content": "ok"}, {"role": "user", "content": "more"}]
    st.apply(turn1)
    st.apply(turn2)
    assert turn1["messages"][:2] == turn2["messages"][:2]
    assert turn2["messages"][3]["content"] == "more"          # later user turns untouched


def test_large_change_is_not_treated_as_volatile():
    st = PrefixStabilizer()
    st.apply(generic_req("/a", "x"))
    other = {"model": "m", "tools": TOOLS, "messages": [{"role": "system", "content": "totally different " * 400},
                                                        {"role": "user", "content": "x"}]}
    assert st.apply(other) == []
    assert st.apply(generic_req("/b", "y")) == []


def test_different_tool_sets_are_tracked_separately():
    st = PrefixStabilizer()
    st.apply(generic_req("/a", "x"))
    other_tools = generic_req("/b", "y")
    other_tools["tools"] = [{"type": "function", "function": {"name": "edit", "parameters": {}}}]
    assert st.apply(other_tools) == []


def test_non_string_system_or_missing_user_left_alone():
    st = PrefixStabilizer()
    req = {"messages": [{"role": "system", "content": [{"type": "text", "text": "hi"}]}, {"role": "user", "content": "x"}]}
    before = copy.deepcopy(req)
    assert st.apply(req) == [] and req == before
    req = opencode_req("/a", "x")
    req["messages"] = req["messages"][:1]
    assert st.apply(req) == []


def test_list_content_user_message_gets_text_part():
    st = PrefixStabilizer()
    req = opencode_req("/a", "x")
    req["messages"][1]["content"] = [{"type": "text", "text": "task"}]
    st.apply(req)
    parts = req["messages"][1]["content"]
    assert parts[0]["type"] == "text" and "<env>" in parts[0]["text"] and parts[1]["text"] == "task"


def hermes_req(root, commit, task):
    system = (BIG_A + "Workspace (snapshot at session start - re-check with `git` before acting on it):\n"
              f"- Root: {root}\n- Branch: master\n- Status: clean\n- Recent commits:\n    {commit} base\n\n"
              + BIG_B + f"\nCurrent working directory: {root}\n" + BIG_A.replace("Rule", "Env note"))
    return {"model": "m", "tools": TOOLS, "messages": [{"role": "system", "content": system},
                                                        {"role": "user", "content": task}]}


def test_hermes_known_patterns_from_first_session():
    st = PrefixStabilizer(learn=False)
    a, b = hermes_req("C:/w/one", "7e35384", "t1"), hermes_req("C:/w/two", "9525509", "t2")
    assert st.apply(a) and st.apply(b)
    assert a["messages"][0]["content"] == b["messages"][0]["content"]
    u = b["messages"][1]["content"]
    assert "Root: C:/w/two" in u and "9525509" in u and "Current working directory: C:/w/two" in u
    assert u.endswith("t2")


def multi_req(cwd, stamp, task):
    system = BIG_A + f"Project: {cwd}\n" + BIG_B + f"Session started: {stamp}\n" + BIG_A.replace("Rule", "More")
    return {"model": "m", "tools": TOOLS, "messages": [{"role": "system", "content": system},
                                                        {"role": "user", "content": task}]}


def test_learns_two_separate_volatile_regions():
    st = PrefixStabilizer()
    st.apply(multi_req("/a", "10:00", "t1"))
    r2 = multi_req("/b", "11:00", "t2")
    r3 = multi_req("/c", "12:30", "t3")
    st.apply(r2)
    st.apply(r3)
    assert r2["messages"][0]["content"] == r3["messages"][0]["content"]
    u = r3["messages"][1]["content"]
    assert "Project: /c" in u and "Session started: 12:30" in u and u.endswith("t3")


def test_tool_less_chat_apps_are_not_learned():
    # In a chat app the changing part is often a real instruction (persona, rules): keep it.
    st = PrefixStabilizer()
    for v in ("/a", "/b", "/c"):
        r = generic_req(v, "t")
        del r["tools"]
        assert st.apply(r) == []


def test_claude_code_prompt_converted_by_a_proxy_is_stabilised_from_the_first_session():
    """Free Claude Code turns Claude Code's request into a chat completions one: the billing
    line and the memory folder arrive inside an OpenAI-style system message."""
    def fcc_req(ver, project, task):
        system = (f"x-anthropic-billing-header: cc_version=2.1.332.{ver}; cc_entrypoint=sdk-cli;\n\n" + BIG_A
                  + f"You have a persistent file-based memory at `C:/u/.claude/projects/{project}/memory/`.\n" + BIG_B)
        return {"model": "m", "tools": TOOLS, "messages": [{"role": "system", "content": system},
                                                            {"role": "user", "content": task}]}
    st = PrefixStabilizer()
    a, b = fcc_req("c55", "p1", "fix bug"), fcc_req("bd3", "p2", "add feature")
    assert st.apply(a) and st.apply(b)
    assert a["messages"][0]["content"] == b["messages"][0]["content"]
    assert "billing" not in a["messages"][0]["content"] and "p1" not in a["messages"][0]["content"]
    assert "Memory directory: `C:/u/.claude/projects/p1/memory/`" in a["messages"][1]["content"]


def test_billing_line_alone_is_dropped():
    """A converted Claude Code prompt without the memory-folder line: only the billing line
    changes per session, and it must still go (review finding)."""
    st = PrefixStabilizer()
    for ver in ("abc", "def"):
        req = {"model": "m", "tools": TOOLS, "messages": [
            {"role": "system", "content": f"\nx-anthropic-billing-header: cc_version=2.1.1.{ver};\n\n" + BIG_A},
            {"role": "user", "content": "hi"}]}
        assert st.apply(req)
        assert req["messages"][0]["content"] == BIG_A and req["messages"][1]["content"] == "hi"


def test_no_learning_from_a_huge_prompt():
    """Security review: the diff is quadratic in lines and runs on the event loop."""
    import time
    st = PrefixStabilizer()
    big = lambda v: "\n".join(f"{'xy'[(i + v) % 2]}{i % 3}" for i in range(9000))
    t = time.time()
    for v in (0, 1, 0):
        st.apply({"model": "m", "tools": TOOLS, "messages": [{"role": "system", "content": big(v)},
                                                             {"role": "user", "content": "t"}]})
    assert time.time() - t < 1.0


def test_env_block_search_is_linear_on_hostile_input():
    """Security re-review: the old lazy regex took 10 s on a 316 KB repeated opener."""
    import time
    from localagent.fixes.prefix import KNOWN_PATTERNS
    opener = "Here is some useful information about the environment you are running in:\n<env>"
    hostile = (opener + "x\n") * 4000
    t = time.time()
    assert KNOWN_PATTERNS[0].search(hostile) is None
    assert time.time() - t < 0.5
    m = KNOWN_PATTERNS[0].search("a\n" + opener + "\n cwd\n</env>\nb")
    assert m.group(0) == "\n" + opener + "\n cwd\n</env>\n" and m.start() == 1
