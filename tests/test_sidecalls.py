from localagent.fixes import sidecalls

TITLE_SYS = "You are a title generator. You output ONLY a thread title. Nothing else."


def req(system, tools=None, **kw):
    r = {"messages": [{"role": "system", "content": system}, {"role": "user", "content": "x"}], **kw}
    if tools:
        r["tools"] = tools
    return r


def test_title_call_gets_thinking_off_and_cap():
    r = req(TITLE_SYS, max_tokens=4096)
    assert sidecalls.apply(r) == "title"
    assert r["chat_template_kwargs"] == {"enable_thinking": False}
    assert r["max_tokens"] == 64


def test_existing_template_kwargs_kept():
    r = req(TITLE_SYS, chat_template_kwargs={"foo": 1})
    sidecalls.apply(r)
    assert r["chat_template_kwargs"] == {"foo": 1, "enable_thinking": False}
    assert r["max_tokens"] == 64


def test_agent_turn_with_tools_untouched():
    r = req(TITLE_SYS, tools=[{"type": "function", "function": {"name": "bash"}}], max_tokens=4096)
    assert sidecalls.apply(r) is None and r["max_tokens"] == 4096 and "chat_template_kwargs" not in r


def test_ordinary_chat_untouched():
    r = req("You are a helpful assistant.", max_tokens=4096)
    assert sidecalls.apply(r) is None and r["max_tokens"] == 4096


def test_list_content_system():
    r = {"messages": [{"role": "system", "content": [{"type": "text", "text": TITLE_SYS}]}]}
    assert sidecalls.apply(r) == "title"
