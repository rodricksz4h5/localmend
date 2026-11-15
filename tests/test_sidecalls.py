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
