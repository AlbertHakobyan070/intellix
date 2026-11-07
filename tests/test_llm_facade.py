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
    res = llm.complete("chat.answer", MSGS, engines=snapshot, observer=seen.append, run_id="r1", step_id="s1")
    assert res.text == "hello" and res.record.ok
    assert res.record.prompt_tokens == 1000 and res.record.usd == pytest.approx((1000 * 2 + 100 * 10) / 1e6)
    assert seen == [res.record] and res.record.run_id == "r1" and res.record.step_id == "s1"


async def test_transient_errors_retry_then_succeed(snapshot, fake, sleeps):
    fake({("p1", "m1"): [DriverError("busy", kind="status", code=503), "ok"]})
    res = llm.complete("chat.answer", MSGS, engines=snapshot)
    assert res.text == "ok" and [r.ok for r in res.records] == [False, True]
    assert res.record.retry_reason == "transient" and sleeps == [1.0]


async def test_a_refusal_fails_the_engine_and_walks_to_the_fallback(snapshot, fake):
    fake({("p1", "m1"): [DriverError("declined", kind="refusal")], ("p2", "m2"): ["from fallback"]})
    res = llm.complete("chat.answer", MSGS, engines=snapshot)
    assert res.text == "from fallback" and res.record.fallback_rank == 1
    assert len(res.records) == 2


async def test_429_everywhere_is_quota_exhausted_and_latches(snapshot, fake):
    fake({("p1", "m1"): [DriverError("slow down", kind="status", code=429)],
          ("p2", "m2"): [DriverError("slow down", kind="status", code=429)]})
    with pytest.raises(llm.QuotaExhausted):
        llm.complete("chat.answer", MSGS, engines=snapshot)
    assert "p1" in llm._quota_out and "p2" in llm._quota_out


@pytest.mark.parametrize("role, exc", [("util.extract", llm.EngineSkipped), ("plan.draft", llm.EngineError),
                                       ("util.title", llm.EngineDegraded)])
async def test_policies_map_to_exceptions(snapshot, fake, role, exc):
    fake({("p1", "m1"): [DriverError("bad request", kind="status", code=400)],
          ("p1", "m1b"): [DriverError("bad request", kind="status", code=400)],
          ("p2", "m2"): [DriverError("bad request", kind="status", code=400)]})
    with pytest.raises(exc) as e:
        llm.complete(role, MSGS, engines=snapshot)
    assert type(e.value) is exc
    if exc is llm.EngineDegraded:
        assert e.value.degradation == "timestamp_title"


async def test_json_role_nudges_once_then_validates(snapshot, fake):
    drv = fake({("p1", "m1"): ["not json at all", '{"tier": "T1"}']})
    res = llm.complete("intake.classify", MSGS, engines=snapshot, validate=json.loads)
    assert res.parsed == {"tier": "T1"} and res.record.retry_reason == "unparseable"
    assert drv.calls[-1]["messages"][-1]["content"] == "Reply with only the JSON object."
    assert drv.calls[0]["json_mode"] is True        # p1 supports JSON mode and the role is a JSON role


async def test_a_json_roles_whole_fence_is_unwrapped_without_a_second_call(snapshot, fake):
    drv = fake({("p1", "m1"): ['```json\n{"tier": "T1"}\n```']})
    res = llm.complete("intake.classify", MSGS, engines=snapshot, validate=json.loads)
    assert res.parsed == {"tier": "T1"} and res.text == '{"tier": "T1"}' and len(drv.calls) == 1


def test_strip_fence_leaves_everything_else_alone():
    for text in ('{"a": 1}', 'Here it is:\n```json\n{"a": 1}\n```', "plain", ""):
        assert llm.strip_fence(text) == text
    assert llm.strip_fence('```{"a": 1}```') == '{"a": 1}'


async def test_json_truncation_retries_with_a_doubled_budget(snapshot, fake):
    cut = DriverResponse(text='{"a": ', served_model="m1", routed_via="", finish_reason="length",
                         usage=usage(), headers={}, raw=None)
    drv = fake({("p1", "m1"): [cut, '{"a": 1}']})
    res = llm.complete("util.extract", MSGS, engines=snapshot, max_tokens=1000, validate=json.loads)
    assert res.parsed == {"a": 1} and drv.calls[1]["max_tokens"] == 2000


async def test_reasoning_is_stripped_and_traces_are_rejected(snapshot, fake):
    fake({("p1", "m1"): ["<think>plan</think>Final answer."]})
    assert llm.complete("chat.answer", MSGS, engines=snapshot).text == "Final answer."
    fake({("p1", "m1"): ["Okay, let's think about what the user wants."], ("p2", "m2"): ["Clean answer."]})
    assert llm.complete("chat.answer", MSGS, engines=snapshot).text == "Clean answer."


async def test_unknown_role_and_bad_messages_raise_value_error(snapshot):
    with pytest.raises(ValueError):
        llm.complete("no.such.role", MSGS, engines=snapshot)
    with pytest.raises(ValueError):
        llm.complete("chat.answer", [{"role": "tool", "content": "x"}], engines=snapshot)


async def test_langchain_style_messages_are_accepted(snapshot, fake):
    class Msg:
        def __init__(self, type_, content):
            self.type, self.content = type_, content
    drv = fake({("p1", "m1"): ["ok"]})
    llm.complete("chat.answer", [Msg("system", "s"), Msg("human", "u")], engines=snapshot)
    assert drv.calls[0]["messages"] == [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}]


async def test_a_key_in_an_error_is_never_recorded(snapshot, fake):
    fake({("p1", "m1"): [DriverError("auth failed for sk-test-p1-secret", kind="status", code=401)],
          ("p2", "m2"): ["ok"]})
    res = llm.complete("chat.answer", MSGS, engines=snapshot)
    assert "sk-test-p1-secret" not in res.records[0].error and "***" in res.records[0].error


async def test_grounding_unavailable_runs_ungrounded_and_says_so(snapshot, fake, monkeypatch):
    from ds_agents.engines import grounding
    from ds_agents.engines.noetrix_client import NoetrixError

    def down(*a, **k):
        raise NoetrixError("cannot connect", kind="connection")
    monkeypatch.setattr(grounding.NoetrixClient, "search", down)
    fake({("p1", "m1"): ["answer"]})
    res = llm.complete("knowledge.synthesize", MSGS, engines=snapshot)
    assert res.grounding["status"] == "unavailable"
    assert res.record.extra["grounding"]["status"] == "unavailable"


async def test_acomplete_runs_in_a_thread(snapshot, fake):
    fake({("p1", "m1"): ["async ok"]})
    res = await llm.acomplete("chat.answer", MSGS, engines=snapshot)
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
