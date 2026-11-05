import json
from types import SimpleNamespace

import anthropic
import httpx
import pytest
from anthropic._models import construct_type_unchecked
from anthropic.types import Message
from anthropic.types.beta import BetaMessage

from ds_agents.engines.drivers.anthropic_native import STREAM_ABOVE, AnthropicDriver, _sdk_error
from ds_agents.engines.drivers.base import DriverError
from ds_agents.engines.schema import EngineSpec, ProviderSpec

PROV = ProviderSpec(name="anthropic", kind="anthropic", base_url="https://api.anthropic.com",
                    api_key_env="ANTHROPIC_API_KEY", models_endpoint=False,
                    known_models=["claude-opus-5-5"], supports_temperature=False,
                    extra_body={"cache_control": {"type": "ephemeral"}})
MSGS = [{"role": "system", "content": "stable system"}, {"role": "system", "content": "evidence"},
        {"role": "user", "content": "q"}]


def sdk(cls, blocks, stop="end_turn", **extra):
    """An SDK message built the way the SDK parses a response (``construct_type_unchecked``)."""
    value = {"id": "msg_1", "type": "message", "role": "assistant", "model": "claude-opus-5-5", "content": blocks,
             "stop_reason": stop, "stop_sequence": None, **extra}
    return construct_type_unchecked(value=value, type_=cls)


def usage_json(input=10, output=5, cache_read=7, cache_write=3, thinking=2):
    return {"input_tokens": input, "output_tokens": output, "cache_read_input_tokens": cache_read,
            "cache_creation_input_tokens": cache_write, "output_tokens_details": {"thinking_tokens": thinking}}


def message(text="answer", stop="end_turn", cls=Message, **usage_kw):
    blocks = [{"type": "thinking", "thinking": "", "signature": "sig=="}, {"type": "text", "text": text}]
    return sdk(cls, blocks, stop, usage=usage_json(**usage_kw))


class FakeAPI:
    def __init__(self, msg):
        self.msg, self.created, self.streamed = msg, [], []
        api = self

        class Raw:
            def create(self, **kw):
                api.created.append(kw)
                return SimpleNamespace(headers={"request-id": "req_1", "anthropic-ratelimit-requests-remaining": "9",
                                                "x-other": "dropped"}, parse=lambda: api.msg)
        self.with_raw_response = Raw()

    def stream(self, **kw):
        self.streamed.append(kw)
        api = self

        class Ctx:
            def __enter__(self):
                return SimpleNamespace(get_final_message=lambda: api.msg)

            def __exit__(self, *a):
                return False
        return Ctx()


@pytest.fixture
def driver(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    drv = AnthropicDriver()
    plain, beta = FakeAPI(message()), FakeAPI(message(cls=BetaMessage))
    client = SimpleNamespace(messages=plain, beta=SimpleNamespace(messages=beta))
    monkeypatch.setattr(drv, "_client", lambda provider: client)
    return drv, plain, beta


def test_request_shape_system_effort_cache_and_no_temperature(driver):
    drv, plain, _ = driver
    eng = EngineSpec(provider="anthropic", model="claude-opus-5-5", effort="high")
    resp = drv.complete(eng, PROV, MSGS, temperature=0.7, max_tokens=None, json_mode=True)
    kw = plain.created[0]
    assert kw["system"] == "stable system\n\nevidence"
    assert kw["messages"] == [{"role": "user", "content": "q"}]
    assert kw["output_config"] == {"effort": "high"} and kw["max_tokens"] == 16000
    assert kw["extra_body"] == {"cache_control": {"type": "ephemeral"}}
    assert "temperature" not in kw and "response_format" not in kw
    assert resp.text == "answer" and resp.finish_reason == "stop"
    assert resp.usage == {"prompt_tokens": 10, "completion_tokens": 5, "reasoning_tokens": 2,
                          "cache_read_tokens": 7, "cache_write_tokens": 3}
    assert resp.extra["request_id"] == "req_1" and "x-other" not in resp.headers


def test_betas_route_through_the_beta_namespace(driver):
    drv, plain, beta = driver
    eng = EngineSpec(provider="anthropic", model="claude-opus-5-5",
                     extra_body={"betas": ["server-side-fallback-2026-07-01"], "fallbacks": "default"})
    drv.complete(eng, PROV, MSGS, temperature=None, max_tokens=1000, json_mode=False)
    assert not plain.created
    kw = beta.created[0]
    assert kw["betas"] == ["server-side-fallback-2026-07-01"]
    assert kw["extra_body"] == {"cache_control": {"type": "ephemeral"}, "fallbacks": "default"}


def test_large_budgets_stream(driver):
    drv, plain, _ = driver
    eng = EngineSpec(provider="anthropic", model="claude-opus-5-5")
    resp = drv.complete(eng, PROV, MSGS, temperature=None, max_tokens=STREAM_ABOVE * 2, json_mode=False)
    assert plain.streamed and not plain.created and resp.text == "answer"


def test_stop_reasons_map_and_refusals_raise(driver):
    drv, plain, _ = driver
    eng = EngineSpec(provider="anthropic", model="claude-opus-5-5")
    plain.msg = message(stop="max_tokens")
    assert drv.complete(eng, PROV, MSGS, temperature=None, max_tokens=100, json_mode=False).finish_reason == "length"
    plain.msg = message(stop="refusal")
    with pytest.raises(DriverError) as e:
        drv.complete(eng, PROV, MSGS, temperature=None, max_tokens=100, json_mode=False)
    assert e.value.kind == "refusal" and not e.value.transient


def test_first_message_must_be_from_the_user(driver):
    drv, _, _ = driver
    eng = EngineSpec(provider="anthropic", model="claude-opus-5-5")
    with pytest.raises(DriverError) as e:
        drv.complete(eng, PROV, [{"role": "assistant", "content": "x"}], temperature=None, max_tokens=10,
                     json_mode=False)
    assert e.value.kind == "config"


@pytest.mark.parametrize("status, transient", [(429, True), (529, True), (500, True), (400, False), (401, False)])
def test_sdk_status_errors_map_to_driver_errors(status, transient):
    req = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    resp = httpx.Response(status, request=req, headers={"retry-after": "3"})
    err = anthropic.APIStatusError("boom", response=resp, body=None)
    d = _sdk_error(PROV, err)
    assert d.kind == "status" and d.code == status and d.transient is transient
    assert d.headers.get("retry-after") == "3"


def test_sdk_timeout_and_connection_errors_map_to_their_kinds():
    req = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    assert _sdk_error(PROV, anthropic.APITimeoutError(request=req)).kind == "timeout"
    conn = _sdk_error(PROV, anthropic.APIConnectionError(request=req))
    assert conn.kind == "connection" and conn.transient


# --- M3-8: raw content-block pass-through (contract M3a section 7) ---

THINKING = {"type": "thinking", "thinking": "", "signature": "c2ln"}
REDACTED = {"type": "redacted_thinking", "data": "ZGF0YQ=="}
TEXT = {"type": "text", "text": "hello"}
UNKNOWN = {"type": "brand_new_block", "payload": {"k": [1, 2]}, "flag": True}
ENG = EngineSpec(provider="anthropic", model="claude-opus-5-5")
BETA_ENG = EngineSpec(provider="anthropic", model="claude-opus-5-5", extra_body={"betas": ["b"]})


def run(driver, msg, *, beta=False, tokens=100, messages=MSGS):
    drv, plain, betaapi = driver
    api = betaapi if beta else plain
    api.msg = msg
    resp = drv.complete(BETA_ENG if beta else ENG, PROV, messages, temperature=None, max_tokens=tokens, json_mode=False)
    return resp, api


@pytest.mark.parametrize("cls, beta", [(Message, False), (BetaMessage, True)])
def test_content_is_the_api_json(driver, cls, beta):
    blocks = [THINKING, REDACTED, TEXT, UNKNOWN]
    resp, _ = run(driver, sdk(cls, blocks, usage=usage_json()), beta=beta)
    assert resp.content == blocks
    assert resp.text == "hello"                      # text is still the joined text blocks
    json.dumps(resp.content)                         # JSON-safe


def test_stream_path_also_fills_content(driver):
    resp, api = run(driver, sdk(Message, [THINKING, TEXT], usage=usage_json()), tokens=STREAM_ABOVE * 2)
    assert api.streamed and resp.content == [THINKING, TEXT]


def test_fallback_block_keeps_its_from_key(driver):
    fb = {"type": "fallback", "from": {"model": "claude-opus-5-5"}, "to": {"model": "claude-sonnet-5-5"},
          "trigger": {"category": None}}
    resp, _ = run(driver, sdk(BetaMessage, [fb, TEXT], usage=usage_json()), beta=True)
    assert resp.content == [fb, TEXT]
    assert "from" in resp.content[0] and "from_" not in resp.content[0]
    assert resp.extra["fallback_switches"] == ["claude-opus-5-5->claude-sonnet-5-5"]


@pytest.mark.parametrize("path", ["plain", "stream", "beta"])
def test_content_fed_back_gives_the_same_request_byte_for_byte(driver, path):
    cls = BetaMessage if path == "beta" else Message
    api_blocks = [THINKING, REDACTED, TEXT, UNKNOWN]
    resp, _ = run(driver, sdk(cls, api_blocks, usage=usage_json()), beta=path == "beta")
    history = [{"role": "user", "content": "q"}, {"role": "assistant", "content": resp.content},
               {"role": "user", "content": "next"}]
    expected = [{"role": "user", "content": "q"}, {"role": "assistant", "content": api_blocks},
                {"role": "user", "content": "next"}]
    _, api = run(driver, sdk(cls, [TEXT], usage=usage_json()), beta=path == "beta",
                 tokens=STREAM_ABOVE * 2 if path == "stream" else 100, messages=history)
    sent = (api.streamed if path == "stream" else api.created)[-1]["messages"]
    assert json.dumps(sent, sort_keys=True) == json.dumps(expected, sort_keys=True)
    assert sent[1]["content"] == api_blocks


def srv(i):
    return {"type": "server_tool_use", "id": i, "name": "web_search", "input": {"query": "q"}}


def srv_result(i):
    return {"type": "web_search_tool_result", "tool_use_id": i, "content": []}


def client_tool(i):
    return {"type": "tool_use", "id": i, "name": "f", "input": {}}


FALLBACK = {"type": "fallback", "from": {"model": "claude-opus-5-5"}, "to": {"model": "claude-sonnet-5-5"},
            "trigger": {"category": "cyber"}}
CONNECTOR = {"type": "connector_text", "text": "c"}


def test_echo_rule_drops_the_declined_models_blocks_before_the_last_fallback(driver):
    a, b = {"type": "text", "text": "a"}, {"type": "text", "text": "b"}
    blocks = [THINKING, srv("s1"), srv_result("s1"), srv("s2"), a, REDACTED, CONNECTOR, client_tool("t1"), FALLBACK,
              THINKING, srv("s3"), client_tool("t2"), b, srv_result("s2")]
    resp, _ = run(driver, sdk(BetaMessage, blocks, usage=usage_json()), beta=True)
    assert resp.content == [srv("s1"), srv_result("s1"), a, FALLBACK, THINKING, srv("s3"), client_tool("t2"), b,
                            srv_result("s2")]
    assert resp.text == "ab"                          # the text projection is unchanged by the echo rule


def test_echo_rule_uses_the_last_fallback_and_keeps_earlier_ones(driver):
    first = {**FALLBACK, "trigger": {"category": None}}
    resp, _ = run(driver, sdk(BetaMessage, [THINKING, first, THINKING, TEXT, FALLBACK, REDACTED],
                              usage=usage_json()), beta=True)
    assert resp.content == [first, TEXT, FALLBACK, REDACTED]


def test_without_a_fallback_block_nothing_is_dropped(driver):
    blocks = [THINKING, srv("s1"), client_tool("t1"), CONNECTOR, REDACTED, TEXT]
    resp, _ = run(driver, sdk(BetaMessage, blocks, usage=usage_json()), beta=True)
    assert resp.content == blocks


def test_input_transformations_are_surfaced_in_extra(driver):
    it = [{"type": "thinking_dropped", "path": "messages[1].content[0]", "reason": "signature_invalid"}]
    resp, _ = run(driver, sdk(BetaMessage, [TEXT], usage=usage_json(), input_transformations=it), beta=True)
    assert resp.extra["input_transformations"] == it
    resp, _ = run(driver, sdk(Message, [TEXT], usage=usage_json(), input_transformations=it))    # plain: model extras
    assert resp.extra["input_transformations"] == it
    resp, _ = run(driver, sdk(BetaMessage, [TEXT], usage=usage_json()), beta=True)
    assert "input_transformations" not in resp.extra
