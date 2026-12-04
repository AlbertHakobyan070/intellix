import json

import pytest

from ds_agents import llm
from ds_agents.engines.drivers.base import DriverError, DriverResponse, usage


class FakeDriver:
    """Scripted answers per (provider, model): a str, a DriverResponse, or a DriverError to raise."""

    def __init__(self, script):
        self.script = {k: list(v) for k, v in script.items()}
        self.calls = []

    def complete(self, engine, provider, messages, *, temperature, max_tokens, json_mode):
        self.calls.append({"provider": provider.name, "model": engine.model, "messages": messages,
                           "max_tokens": max_tokens, "json_mode": json_mode, "temperature": temperature})
        queue = self.script[(provider.name, engine.model)]
        item = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(item, Exception):
            raise item
        if isinstance(item, DriverResponse):
            return item
        return DriverResponse(text=item, served_model=engine.model, routed_via="", finish_reason="stop",
                              usage=usage(prompt=1000, completion=100), headers={}, raw=None)


@pytest.fixture
def fake(monkeypatch):
    def install(script):
        drv = FakeDriver(script)
        monkeypatch.setitem(llm._DRIVERS, "openai_compatible", drv)
        return drv
    return install


MSGS = [{"role": "system", "content": "You are terse."}, {"role": "user", "content": "hi"}]


async def test_success_records_usage_and_priced_usd(snapshot, fake):
    fake({("p1", "m1"): ["hello"]})
    seen = []
    res = llm.complete("chat.answer", MSGS, engines=snapshot, data_policy="cloud_ok", observer=seen.append,
                       run_id="r1", step_id="s1")
    assert res.text == "hello" and res.record.ok
    assert res.record.prompt_tokens == 1000 and res.record.usd == pytest.approx((1000 * 2 + 100 * 10) / 1e6)
    assert seen == [res.record] and res.record.run_id == "r1" and res.record.step_id == "s1"


async def test_transient_errors_retry_then_succeed(snapshot, fake, sleeps):
    fake({("p1", "m1"): [DriverError("busy", kind="status", code=503), "ok"]})
    res = llm.complete("chat.answer", MSGS, engines=snapshot, data_policy="cloud_ok")
    assert res.text == "ok" and [r.ok for r in res.records] == [False, True]
    assert res.record.retry_reason == "transient" and sleeps == [1.0]


async def test_a_refusal_fails_the_engine_and_walks_to_the_fallback(snapshot, fake):
    fake({("p1", "m1"): [DriverError("declined", kind="refusal")], ("p2", "m2"): ["from fallback"]})
    res = llm.complete("chat.answer", MSGS, engines=snapshot, data_policy="cloud_ok")
    assert res.text == "from fallback" and res.record.fallback_rank == 1
    assert len(res.records) == 2


async def test_429_everywhere_is_quota_exhausted_and_latches(snapshot, fake):
    fake({("p1", "m1"): [DriverError("slow down", kind="status", code=429)],
          ("p2", "m2"): [DriverError("slow down", kind="status", code=429)]})
    with pytest.raises(llm.QuotaExhausted):
        llm.complete("chat.answer", MSGS, engines=snapshot, data_policy="cloud_ok")
    assert "p1" in llm._quota_out and "p2" in llm._quota_out


@pytest.mark.parametrize("role, exc", [("util.extract", llm.EngineSkipped), ("plan.draft", llm.EngineError),
                                       ("util.title", llm.EngineDegraded)])
async def test_policies_map_to_exceptions(snapshot, fake, role, exc):
    fake({("p1", "m1"): [DriverError("bad request", kind="status", code=400)],
          ("p1", "m1b"): [DriverError("bad request", kind="status", code=400)],
          ("p2", "m2"): [DriverError("bad request", kind="status", code=400)]})
    with pytest.raises(exc) as e:
        llm.complete(role, MSGS, engines=snapshot, data_policy="cloud_ok")
    assert type(e.value) is exc
    if exc is llm.EngineDegraded:
        assert e.value.degradation == "timestamp_title"


async def test_json_role_nudges_once_then_validates(snapshot, fake):
    drv = fake({("p1", "m1"): ["not json at all", '{"tier": "T1"}']})
    res = llm.complete("intake.classify", MSGS, engines=snapshot, data_policy="cloud_ok", validate=json.loads)
    assert res.parsed == {"tier": "T1"} and res.record.retry_reason == "unparseable"
    assert drv.calls[-1]["messages"][-1]["content"] == "Reply with only the JSON object." == res.nudge
    assert drv.calls[0]["json_mode"] is True        # p1 supports JSON mode and the role is a JSON role


async def test_a_json_roles_whole_fence_is_unwrapped_without_a_second_call(snapshot, fake):
    drv = fake({("p1", "m1"): ['```json\n{"tier": "T1"}\n```']})
    res = llm.complete("intake.classify", MSGS, engines=snapshot, data_policy="cloud_ok", validate=json.loads)
    assert res.parsed == {"tier": "T1"} and res.text == '{"tier": "T1"}' and len(drv.calls) == 1


def test_strip_fence_leaves_everything_else_alone():
    for text in ('{"a": 1}', 'Here it is:\n```json\n{"a": 1}\n```', "plain", ""):
        assert llm.strip_fence(text) == text
    assert llm.strip_fence('```{"a": 1}```') == '{"a": 1}'


async def test_json_truncation_retries_with_a_doubled_budget(snapshot, fake):
    cut = DriverResponse(text='{"a": ', served_model="m1", routed_via="", finish_reason="length",
                         usage=usage(), headers={}, raw=None)
    drv = fake({("p1", "m1"): [cut, '{"a": 1}']})
    res = llm.complete("util.extract", MSGS, engines=snapshot, data_policy="cloud_ok", max_tokens=1000, validate=json.loads)
    assert res.parsed == {"a": 1} and drv.calls[1]["max_tokens"] == 2000


async def test_reasoning_is_stripped_and_traces_are_rejected(snapshot, fake):
    fake({("p1", "m1"): ["<think>plan</think>Final answer."]})
    assert llm.complete("chat.answer", MSGS, engines=snapshot, data_policy="cloud_ok").text == "Final answer."
    fake({("p1", "m1"): ["Okay, let's think about what the user wants."], ("p2", "m2"): ["Clean answer."]})
    assert llm.complete("chat.answer", MSGS, engines=snapshot, data_policy="cloud_ok").text == "Clean answer."


async def test_unknown_role_and_bad_messages_raise_value_error(snapshot):
    with pytest.raises(ValueError):
        llm.complete("no.such.role", MSGS, engines=snapshot, data_policy="cloud_ok")
    with pytest.raises(ValueError):
        llm.complete("chat.answer", [{"role": "tool", "content": "x"}], engines=snapshot, data_policy="cloud_ok")


async def test_langchain_style_messages_are_accepted(snapshot, fake):
    class Msg:
        def __init__(self, type_, content):
            self.type, self.content = type_, content
    drv = fake({("p1", "m1"): ["ok"]})
    llm.complete("chat.answer", [Msg("system", "s"), Msg("human", "u")], engines=snapshot, data_policy="cloud_ok")
    assert drv.calls[0]["messages"] == [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}]


async def test_a_key_in_an_error_is_never_recorded(snapshot, fake):
    fake({("p1", "m1"): [DriverError("auth failed for sk-test-p1-secret", kind="status", code=401)],
          ("p2", "m2"): ["ok"]})
    res = llm.complete("chat.answer", MSGS, engines=snapshot, data_policy="cloud_ok")
    assert "sk-test-p1-secret" not in res.records[0].error and "***" in res.records[0].error


async def test_grounding_unavailable_runs_ungrounded_and_says_so(snapshot, fake, monkeypatch):
    from ds_agents.engines import grounding
    from ds_agents.engines.noetrix_client import NoetrixError

    def down(*a, **k):
        raise NoetrixError("cannot connect", kind="connection")
    monkeypatch.setattr(grounding.NoetrixClient, "search", down)
    fake({("p1", "m1"): ["answer"]})
    res = llm.complete("knowledge.synthesize", MSGS, engines=snapshot, data_policy="cloud_ok")
    assert res.grounding["status"] == "unavailable"
    assert res.record.extra["grounding"]["status"] == "unavailable"


async def test_acomplete_runs_in_a_thread(snapshot, fake):
    fake({("p1", "m1"): ["async ok"]})
    res = await llm.acomplete("chat.answer", MSGS, engines=snapshot, data_policy="cloud_ok")
    assert res.text == "async ok"


async def test_local_only_refuses_cloud_engines_before_any_request(snapshot, fake, test_config):
    test_config.providers["p2"] = test_config.providers["p2"].model_copy(update={"locality": "local"})
    drv = fake({("p1", "m1"): ["cloud answer"], ("p2", "m2"): ["local answer"]})
    res = llm.complete("chat.answer", MSGS, engines=snapshot, data_policy="local_only")
    assert res.text == "local answer"
    assert "refused by data policy local_only" in res.records[0].error
    assert [c["provider"] for c in drv.calls] == ["p2"]          # p1 (cloud) never received the prompt


async def test_local_only_with_no_local_engine_fails_by_policy(snapshot, fake):
    drv = fake({("p1", "m1"): ["cloud answer"], ("p1", "m1b"): ["x"], ("p2", "m2"): ["x"]})
    with pytest.raises(llm.EngineError):
        llm.complete("plan.draft", MSGS, engines=snapshot, data_policy="local_only")
    assert drv.calls == []
    with pytest.raises(ValueError):
        llm.complete("chat.answer", MSGS, engines=snapshot, data_policy="public")


# --- M3b: replayed turns, the policy argument, skip_grounding ----------------------------------------------------------------

BLOCKS = [{"type": "thinking", "thinking": "hm", "signature": "sig"}, {"type": "text", "text": "A"}, {"type": "text",
    "text": "B"}]
REPLAY = [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}, {"role": "assistant", "content": BLOCKS},
          {"role": "user", "content": "next"}]


def test_a_list_content_is_accepted_for_the_assistant_only_and_comes_back_unchanged():
    from ds_agents.engines.drivers.base import normalize_messages
    out = normalize_messages(REPLAY)
    assert out[2] == {"role": "assistant", "content": BLOCKS} and out[2]["content"] is BLOCKS
    with pytest.raises(ValueError):
        normalize_messages([{"role": "user", "content": BLOCKS}])
    with pytest.raises(ValueError):
        normalize_messages([{"role": "system", "content": BLOCKS}])
    with pytest.raises(ValueError):
        normalize_messages([{"role": "assistant", "content": [1, 2]}])


async def test_a_non_anthropic_engine_gets_the_text_projection_of_the_blocks(snapshot, fake):
    drv = fake({("p1", "m1"): ["ok"]})
    llm.complete("chat.answer", REPLAY, engines=snapshot, data_policy="cloud_ok")
    assert drv.calls[0]["messages"][2] == {"role": "assistant", "content": "AB"}


async def test_an_anthropic_engine_gets_the_blocks_verbatim_and_the_result_carries_them(snapshot, test_config, monkeypatch):
    test_config.providers["p1"] = test_config.providers["p1"].model_copy(update={"kind": "anthropic"})
    seen = []

    class Claude:
        def complete(self, engine, provider, messages, *, temperature, max_tokens, json_mode):
            seen.append(messages)
            return DriverResponse(text="AB", served_model="m1", routed_via="", finish_reason="stop", usage=usage(10, 5),
                headers={},
                                  raw=None, extra={"stream_unmerged": True}, content=BLOCKS)
    monkeypatch.setitem(llm._DRIVERS, "anthropic", Claude())
    res = llm.complete("chat.answer", REPLAY, engines=snapshot, data_policy="cloud_ok")
    assert seen[0][2] == {"role": "assistant", "content": BLOCKS}
    assert res.content == BLOCKS and res.stream_unmerged is True


async def test_content_is_none_and_stream_unmerged_false_when_the_driver_has_no_blocks(snapshot, fake):
    fake({("p1", "m1"): ["plain"]})
    res = llm.complete("chat.answer", MSGS, engines=snapshot, data_policy="cloud_ok")
    assert res.content is None and res.stream_unmerged is False


async def test_data_policy_has_no_default_in_all_four_functions(snapshot):
    from ds_agents.engines import grounding
    from ds_agents.engines.noetrix_client import NoetrixClient
    with pytest.raises(TypeError):
        llm.complete("chat.answer", MSGS, engines=snapshot)
    with pytest.raises(TypeError):
        await llm.acomplete("chat.answer", MSGS, engines=snapshot)
    with pytest.raises(TypeError):
        grounding.ground(MSGS, snapshot.roles["knowledge.synthesize"].grounding)
    with pytest.raises(TypeError):
        NoetrixClient.from_provider(object())


async def test_skip_grounding_makes_no_noetrix_request_and_records_no_grounding(snapshot, fake, monkeypatch):
    from ds_agents.engines import grounding
    monkeypatch.setattr(grounding.NoetrixClient, "search", lambda *a, **k: pytest.fail("Noetrix was asked"))
    drv = fake({("p1", "m1"): ["answer"]})
    res = llm.complete("knowledge.synthesize", MSGS, engines=snapshot, data_policy="cloud_ok", skip_grounding=True)
    assert res.grounding is None and len(drv.calls[0]["messages"]) == len(MSGS)


# --- ADR-0014: native tool carriage through the real facade and the real Anthropic driver ------------------------------------

def _claude(monkeypatch, test_config, msg):
    """p1 becomes an anthropic provider served by the real AnthropicDriver over the SDK FakeAPI seam."""
    from types import SimpleNamespace

    from ds_agents.engines.drivers import AnthropicDriver
    from tests.test_anthropic_driver import FakeAPI
    test_config.providers["p1"] = test_config.providers["p1"].model_copy(update={"kind": "anthropic"})
    drv = AnthropicDriver()
    api = FakeAPI(msg)
    monkeypatch.setattr(drv, "_client", lambda provider: SimpleNamespace(messages=api, beta=SimpleNamespace(messages=api)))
    monkeypatch.setitem(llm._DRIVERS, "anthropic", drv)
    return api


def _fixture(name):
    from tests.test_anthropic_driver import fixture_message
    return fixture_message(name)


TOOLS = [{"name": "sandbox-exec", "description": "d", "input_schema": {"type": "object"}}]
P3_CODE = ("import os,glob\nfor r,d,f in os.walk('.'):\n    if r.count('/')<3: print(r,f[:10])\n"
           "print([k for k in globals() if k.startswith('DSA')])")


async def test_a_tool_use_reply_gives_the_canonical_text_and_skips_the_strip_helpers(snapshot, test_config, monkeypatch):
    api = _claude(monkeypatch, test_config, _fixture("p3_tool_use.json"))
    monkeypatch.setattr(llm, "strip_reasoning", lambda t: pytest.fail("strip_reasoning ran on a tool_use reply"))
    monkeypatch.setattr(llm, "strip_fence", lambda t: pytest.fail("strip_fence ran on a tool_use reply"))
    seen = []
    res = llm.complete("code.write", MSGS, engines=snapshot, data_policy="cloud_ok", tools=TOOLS, validate=seen.append)
    expected = json.dumps({"tool_calls": [{"name": "sandbox_exec", "input": {"code": P3_CODE}}]}, sort_keys=True,
                          ensure_ascii=False)
    assert res.text == expected and seen == [expected] and res.record.finish_reason == "tool_use"
    assert [b["type"] for b in res.content] == ["thinking", "tool_use"]
    assert api.created[0]["tools"] == TOOLS and "tool_choice" not in api.created[0]


async def test_a_text_reply_under_tools_takes_the_text_path(snapshot, test_config, monkeypatch):
    from tests.test_anthropic_driver import message
    _claude(monkeypatch, test_config, message('```json\n{"type": "submit"}\n```'))
    res = llm.complete("code.write", MSGS, engines=snapshot, data_policy="cloud_ok", tools=TOOLS, expect_json=True,
                       validate=json.loads)
    assert res.parsed == {"type": "submit"} and res.nudge is None


async def test_the_b9_invoke_text_fails_after_the_tool_nudge_into_engine_error(snapshot, test_config, monkeypatch):
    api = _claude(monkeypatch, test_config, _fixture("b9_invoke_text.json"))
    with pytest.raises(llm.EngineError) as e:
        llm.complete("code.write", MSGS, engines=snapshot, data_policy="cloud_ok", tools=TOOLS, expect_json=True,
                     validate=json.loads)
    assert len(api.created) == 2
    assert api.created[1]["messages"][-1] == {"role": "user", "content": llm._TOOL_NUDGE}
    assert llm._TOOL_NUDGE == "Reply by calling the declared tools; to finish, call submit."
    assert api.created[1]["messages"][:-1] == api.created[0]["messages"]       # the rejected reply is not appended
    assert [r.retry_reason for r in e.value.attempts] == ["", "unparseable"]


async def test_tools_on_a_non_anthropic_engine_are_a_recorded_refusal_with_no_request(snapshot, fake):
    drv = fake({("p1", "m1"): ["x"], ("p2", "m2"): ["x"]})
    seen = []
    with pytest.raises(llm.EngineError) as e:
        llm.complete("chat.answer", MSGS, engines=snapshot, data_policy="cloud_ok", tools=TOOLS, observer=seen.append)
    assert drv.calls == []
    assert [r.error for r in seen] == [
        "refused: native tool carriage needs an anthropic provider: provider p1",
        "refused: native tool carriage needs an anthropic provider: provider p2"]
    assert not any(r.ok for r in e.value.attempts)


async def test_a_truncated_tool_use_gets_the_8192_retry(snapshot, test_config, monkeypatch):
    from anthropic.types import Message

    from tests.test_anthropic_driver import sdk, usage_json
    cut = sdk(Message, [{"type": "tool_use", "id": "t", "name": "submit", "input": {}, "caller": {"type": "direct"}}],
              "max_tokens", usage=usage_json())
    api = _claude(monkeypatch, test_config, cut)
    replies = [_fixture("p3_tool_use.json")]
    orig = api.with_raw_response.create

    def create(**kw):
        if api.created:                 # the second request is answered by the next reply (parse() reads api.msg lazily)
            api.msg = replies.pop(0)
        return orig(**kw)
    api.with_raw_response.create = create
    res = llm.complete("code.write", MSGS, engines=snapshot, data_policy="cloud_ok", tools=TOOLS, max_tokens=4096,
                       expect_json=True, validate=json.loads)
    assert [c["max_tokens"] for c in api.created] == [4096, 8192]
    assert json.loads(res.text)["tool_calls"][0]["name"] == "sandbox_exec"


async def test_a_tool_use_still_cut_off_after_the_retry_is_never_an_act(snapshot, test_config, monkeypatch):
    from anthropic.types import Message

    from ds_agents.engine.protocol import parse_action
    from tests.test_anthropic_driver import sdk, usage_json
    cut = sdk(Message, [{"type": "tool_use", "id": "t", "name": "artifact-write", "input": {"text": "The p-value is 0.0"},
                         "caller": {"type": "direct"}}], "max_tokens", usage=usage_json())
    api = _claude(monkeypatch, test_config, cut)
    seen = []
    with pytest.raises(llm.EngineError) as e:
        llm.complete("code.write", MSGS, engines=snapshot, data_policy="cloud_ok", tools=TOOLS, max_tokens=4096,
                     expect_json=True, validate=lambda t: seen.append(parse_action(t)))
    assert seen == [] and [c["max_tokens"] for c in api.created] == [4096, 8192, 8192]
    assert api.created[2]["messages"][-1] == {"role": "user", "content": llm._TOOL_NUDGE}
    assert [r.error for r in e.value.attempts][1:] == ["unparseable: ValueError: truncated tool_use (finish_reason=length)"] * 2


async def test_the_p3_reply_with_its_dash_name_parses_to_an_act_with_sandbox_exec(snapshot, test_config, monkeypatch):
    from ds_agents.engine.protocol import Act, parse_action
    msg = _fixture("p3_tool_use.json")
    msg.content[1].name = "sandbox-exec"         # P3 was measured with '_' names; ADR-0014 section 3 sends '-' (wire_name)
    _claude(monkeypatch, test_config, msg)
    res = llm.complete("code.write", MSGS, engines=snapshot, data_policy="cloud_ok", tools=TOOLS, expect_json=True,
                       validate=parse_action)
    assert isinstance(res.parsed, Act) and [(c.id, c.tool, c.args) for c in res.parsed.calls] == [
        ("c1", "sandbox.exec", {"code": P3_CODE})]


def test_user_tool_result_lists_are_accepted_and_other_user_lists_rejected():
    from ds_agents.engines.drivers.base import normalize_messages
    result = {"type": "tool_result", "tool_use_id": "toolu_1", "content": "<result>ok</result>"}
    err = {"type": "tool_result", "tool_use_id": "toolu_2", "content": "bad", "is_error": True}
    text = {"type": "text", "text": "note"}
    for good in ([result], [result, err], [result, err, text]):
        assert normalize_messages([{"role": "user", "content": good}])[0]["content"] is good
    for bad in ([], [text], [text, result], [{"type": "thinking", "thinking": ""}], [result, {"type": "image"}],
                [{"type": "tool_result", "tool_use_id": 1, "content": "x"}], [{"type": "tool_result", "tool_use_id": "t"}],
                [{**result, "is_error": "yes"}], [1]):
        with pytest.raises(ValueError):
            normalize_messages([{"role": "user", "content": bad}])
    with pytest.raises(ValueError):
        normalize_messages([{"role": "system", "content": [result]}])
