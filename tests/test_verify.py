from localagent.fixes import verify

OPENCODE_TOOLS = [{"type": "function", "function": {"name": n}} for n in
                  ("bash", "edit", "write", "read", "glob", "grep", "todowrite", "task")]
HERMES_TOOLS = [{"type": "function", "function": {"name": n}} for n in
                ("terminal", "patch", "write_file", "read_file", "execute_code")]


def call(name):
    return {"role": "assistant", "tool_calls": [{"function": {"name": name, "arguments": "{\"path\": \"app.py\"}"}}]}


def tool(): return {"role": "tool", "content": "ok"}


def test_tool_name_classification():
    assert verify.is_edit("edit") and verify.is_edit("write") and verify.is_edit("write_file")
    assert verify.is_edit("apply_patch") and verify.is_edit("str_replace_editor")
    assert not verify.is_edit("todowrite") and not verify.is_edit("read") and not verify.is_edit("read_file")
    assert verify.is_run("bash") and verify.is_run("terminal") and verify.is_run("execute_code")
    assert not verify.is_run("grep") and not verify.is_run("task")


def test_arms_after_edit_without_run():
    msgs = [{"role": "user", "content": "x"}, call("read"), tool(), call("edit"), tool()]
    assert verify.should_arm({"tools": OPENCODE_TOOLS, "messages": msgs})


def test_not_armed_when_run_follows_edit():
    msgs = [{"role": "user", "content": "x"}, call("edit"), tool(), call("bash"), tool()]
    assert not verify.should_arm({"tools": OPENCODE_TOOLS, "messages": msgs})


def test_rearms_when_edit_follows_run():
    msgs = [call("edit"), tool(), call("bash"), tool(), call("edit"), tool()]
    assert verify.should_arm({"tools": OPENCODE_TOOLS, "messages": msgs})


def test_not_armed_without_edits_or_without_run_tool():
    assert not verify.should_arm({"tools": OPENCODE_TOOLS, "messages": [call("read"), tool()]})
    no_run = [t for t in OPENCODE_TOOLS if t["function"]["name"] != "bash"]
    assert not verify.should_arm({"tools": no_run, "messages": [call("edit"), tool()]})


def test_hermes_names():
    assert verify.should_arm({"tools": HERMES_TOOLS, "messages": [call("patch"), tool()]})
    assert not verify.should_arm({"tools": HERMES_TOOLS, "messages": [call("patch"), tool(), call("terminal"), tool()]})


def test_nudged_appends_answer_and_nudge_without_mutating():
    req = {"messages": [{"role": "user", "content": "x"}]}
    out = verify.nudged(req, "Done.")
    assert len(req["messages"]) == 1
    assert out["messages"][-2] == {"role": "assistant", "content": "Done."}
    assert out["messages"][-1]["role"] == "user" and "ONE quick command" in out["messages"][-1]["content"]


import pytest

# Tool names used by real harnesses: Hermes, OpenCode, Codex, Gemini CLI, editor tools.
@pytest.mark.parametrize("name,edit,run", [
    ("terminal", False, True), ("execute_code", False, True), ("patch", True, False),
    ("write_file", True, False), ("read_file", False, False), ("search_files", False, False),
    ("bash", False, True), ("edit", True, False), ("write", True, False), ("todowrite", False, False),
    ("shell", False, True), ("exec_command", False, True), ("apply_patch", True, False),
    ("run_shell_command", False, True), ("replace", True, False),
    ("str_replace_based_edit_tool", True, False), ("create_file", True, False),
])
def test_harness_tool_names(name, edit, run):
    assert verify.is_edit(name) is edit and verify.is_run(name) is run


def test_document_edits_do_not_arm():
    # a writing app with a shell tool: editing an essay is not "changed code"
    msgs = [{"role": "user", "content": "improve my essay"},
            {"role": "assistant", "tool_calls": [{"function": {"name": "edit_document",
                                                               "arguments": '{"document_id": "d1", "text": "New intro."}'}}]},
            {"role": "tool", "content": "ok"}]
    assert not verify.unverified_edit(msgs)
    msgs[1]["tool_calls"][0]["function"]["arguments"] = '{"path": "notes/essay.md", "content": "x"}'
    assert not verify.unverified_edit(msgs)


def test_patch_without_path_field_still_counts():
    patch = '{"patch": "*** Begin Patch\n*** Update File: src/pager.py\n@@\n-a\n+b\n*** End Patch"}'
    msgs = [{"role": "user", "content": "fix"},
            {"role": "assistant", "tool_calls": [{"function": {"name": "apply_patch", "arguments": patch}}]}]
    assert verify.unverified_edit(msgs)


def test_code_file_check_is_fast_on_hostile_input():
    """Security review: the old pattern took 11 s on 40k crafted characters."""
    import time
    from localagent.fixes.verify import CODE_FILE
    t = time.time()
    for s in ("a" * 40000, "a." * 20000, "x/" * 20000):
        assert not CODE_FILE.search(s)
    assert time.time() - t < 0.5
    assert CODE_FILE.search("src/app.py") and CODE_FILE.search("Makefile") and not CODE_FILE.search("notes.md")
