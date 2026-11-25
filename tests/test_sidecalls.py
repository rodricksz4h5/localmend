from localagent.fixes import sidecalls

TITLE_SYS = "You are a title generator. You output ONLY a thread title. Nothing else."


def req(system, tools=None, **kw):
    r = {"messages": [{"role": "system", "content": system}, {"role": "user", "content": "x"}], **kw}
    if tools:
        r["tools"] = tools
    return r


def test_title_call_gets_thinking_off_and_cap():
    r = req(TITLE_SYS, max_tokens=4096)
    assert sidecalls.apply(r, "llama.cpp") == "title"
    assert r["chat_template_kwargs"] == {"enable_thinking": False}
    assert r["max_tokens"] == 64


def test_existing_template_kwargs_kept():
    r = req(TITLE_SYS, chat_template_kwargs={"foo": 1})
    sidecalls.apply(r, "llama.cpp")
    assert r["chat_template_kwargs"] == {"foo": 1, "enable_thinking": False}
    assert r["max_tokens"] == 64


def test_agent_turn_with_tools_untouched():
    r = req(TITLE_SYS, tools=[{"type": "function", "function": {"name": "bash"}}], max_tokens=4096)
    assert sidecalls.apply(r, "llama.cpp") is None and r["max_tokens"] == 4096 and "chat_template_kwargs" not in r


def test_ordinary_chat_untouched():
    r = req("You are a helpful assistant.", max_tokens=4096)
    assert sidecalls.apply(r, "llama.cpp") is None and r["max_tokens"] == 4096


def test_list_content_system():
    r = {"messages": [{"role": "system", "content": [{"type": "text", "text": TITLE_SYS}]}]}
    assert sidecalls.apply(r, "llama.cpp") == "title"


OPENCODE2_TITLE = ("You name conversations so the user can find them later in a list of past sessions.\n\n"
                   "You will receive the first message of a conversation, or for an ongoing conversation its "
                   "original request and recent messages. Reply with a title for it and nothing else: one line.")


def test_opencode2_title_wording():
    r = req(OPENCODE2_TITLE)
    assert sidecalls.apply(r, "llama.cpp") == "title" and r["max_tokens"] == 64
    assert r["chat_template_kwargs"]["enable_thinking"] is False


def test_max_completion_tokens_capped_only():
    r = req(OPENCODE2_TITLE, max_completion_tokens=4096)
    sidecalls.apply(r, "llama.cpp")
    assert r["max_completion_tokens"] == 64 and "max_tokens" not in r


def test_long_system_mentioning_title_untouched():
    r = req("You are a writing assistant. Help with the title of the essay. " + "x" * 5000)
    assert sidecalls.apply(r, "llama.cpp") is None


AIDER_COMMIT = ("You are an expert software engineer that generates concise, one-line Git commit messages "
                "based on the provided diffs.\nReview the provided context and diffs which are about to be "
                "committed to a git repo.\nGenerate a one-line commit message for those changes.")


def test_aider_commit_message_is_a_side_call():
    req = {"model": "m", "messages": [{"role": "system", "content": AIDER_COMMIT},
                                      {"role": "user", "content": "diff --git a/x.py b/x.py ..."}]}
    assert sidecalls.apply(req, "llama.cpp") == "commit"
    assert req["max_tokens"] == 100 and req["chat_template_kwargs"] == {"enable_thinking": False}
    agent = {"model": "m", "messages": [{"role": "system", "content": "Act as an expert developer. "
                                         "Write good commit messages when asked."}]}
    assert sidecalls.classify(agent) is None
