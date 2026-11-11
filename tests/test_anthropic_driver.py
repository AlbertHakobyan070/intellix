import json
from types import SimpleNamespace

import anthropic
import httpx
import pytest
from anthropic import not_given
from anthropic._models import construct_type_unchecked
from anthropic.lib.streaming import MessageStream
from anthropic.lib.streaming._beta_messages import BetaMessageStream
from anthropic.lib.streaming._beta_messages import accumulate_event as beta_accumulate
from anthropic.lib.streaming._messages import accumulate_event as plain_accumulate
from anthropic.types import Message, RawMessageStreamEvent
from anthropic.types.beta import BetaMessage, BetaRawMessageStreamEvent

from ds_agents.engines.drivers.anthropic_native import (
    _MERGED_BETA,
    _MERGED_PLAIN,
    STREAM_ABOVE,
    AnthropicDriver,
    _sdk_error,
)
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
        self.events, self.stream_cls, self.event_type = None, MessageStream, RawMessageStreamEvent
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
                if api.events is not None:      # the SDK's real stream machinery over synthetic events
                    return api.stream_cls(RawEvents(api.events, api.event_type), not_given)
                return EmptyStream(api.msg)

            def __exit__(self, *a):
                return False
        return Ctx()


class EmptyStream:
    """A stream that yields no events; its final message is the fake's message."""

    def __init__(self, msg):
        self.msg = msg

    def __iter__(self):
        return iter(())

    def get_final_message(self):
        return self.msg


class RawEvents:
    """A stand-in for the SDK's raw SSE stream: typed events, then done."""

    def __init__(self, events, event_type):
        self.events = [construct_type_unchecked(value=e, type_=event_type) for e in events]
        self.response = SimpleNamespace(request=SimpleNamespace(headers={}))      # the beta stream reads it

    def __iter__(self):
        return iter(self.events)

    def close(self):
        pass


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


# A mid-output fallback turn, every block kept in its API position (M3a-D50).
MID_FALLBACK = [THINKING, srv("s1"), srv_result("s1"), srv("s2"), {"type": "text", "text": "a"}, REDACTED, CONNECTOR,
                client_tool("t1"), FALLBACK, THINKING, srv("s3"), client_tool("t2"), {"type": "text", "text": "b"},
                srv_result("s2"), {**FALLBACK, "trigger": {"category": None}}, REDACTED]


@pytest.mark.parametrize("path", ["beta", "beta-stream"])
def test_a_fallback_turn_is_kept_verbatim(driver, path):
    streams = path == "beta-stream"
    resp, api = run(driver, sdk(BetaMessage, MID_FALLBACK, usage=usage_json()), beta=True,
                    tokens=STREAM_ABOVE * 2 if streams else 100)
    assert api.streamed if streams else api.created
    assert resp.content == MID_FALLBACK
    assert resp.text == "ab"
    assert resp.extra["fallback_switches"] == ["claude-opus-5-5->claude-sonnet-5-5"] * 2


@pytest.mark.parametrize("bad", ["a string", None, ["nested"]])
def test_a_content_entry_that_is_not_an_sdk_model_is_a_driver_error(driver, bad):
    msg = sdk(Message, [TEXT], usage=usage_json())
    msg.content = [msg.content[0], bad]
    with pytest.raises(DriverError, match="no content list"):
        run(driver, msg)


def test_input_transformations_are_surfaced_in_extra(driver):
    it = [{"type": "thinking_dropped", "path": "messages[1].content[0]", "reason": "signature_invalid"}]
    resp, _ = run(driver, sdk(BetaMessage, [TEXT], usage=usage_json(), input_transformations=it), beta=True)
    assert resp.extra["input_transformations"] == it
    resp, _ = run(driver, sdk(Message, [TEXT], usage=usage_json(), input_transformations=it))    # plain: model extras
    assert resp.extra["input_transformations"] == it
    resp, _ = run(driver, sdk(BetaMessage, [TEXT], usage=usage_json()), beta=True)
    assert "input_transformations" not in resp.extra


# --- stream fidelity (M3a-D51) -------------------------------------------------------------------------------

START = {"type": "message_start", "message": {"id": "m", "type": "message", "role": "assistant", "model": "x",
                                              "content": [], "stop_reason": None, "stop_sequence": None,
                                              "usage": {"input_tokens": 1, "output_tokens": 1}}}
STOP = [{"type": "message_delta", "delta": {"stop_reason": "end_turn", "stop_sequence": None},
         "usage": {"output_tokens": 1}}, {"type": "message_stop"}]
SECRET = "project data that must never reach extra"


def block_events(i, start, deltas):
    return [{"type": "content_block_start", "index": i, "content_block": start},
            *({"type": "content_block_delta", "index": i, "delta": d} for d in deltas),
            {"type": "content_block_stop", "index": i}]


def streamed(driver, events, *, beta):
    drv, plain, betaapi = driver
    api = betaapi if beta else plain
    api.events = [START, *events, *STOP]
    api.stream_cls = BetaMessageStream if beta else MessageStream
    api.event_type = BetaRawMessageStreamEvent if beta else RawMessageStreamEvent
    return drv.complete(BETA_ENG if beta else ENG, PROV, MSGS, temperature=None, max_tokens=STREAM_ABOVE * 2,
                        json_mode=False)


@pytest.mark.parametrize("beta", [False, True])
def test_unmerged_stream_deltas_are_named_without_their_text(driver, beta):
    events = [
        *block_events(0, {"type": "text", "text": ""}, [{"type": "text_delta", "text": "ok"}]),
        *block_events(1, {"type": "connector_text", "text": ""},
                      [{"type": "text_delta", "text": SECRET}, {"type": "signature_delta", "signature": SECRET}]),
        *block_events(2, {"type": "brand_new_block", "body": ""}, [{"type": "brand_new_delta", "body": SECRET}]),
    ]
    resp = streamed(driver, events, beta=beta)
    assert resp.extra["stream_unmerged"] == [{"index": 1, "type": "connector_text"},
                                             {"index": 2, "type": "brand_new_block"}]
    assert SECRET not in json.dumps(resp.extra)


@pytest.mark.parametrize("beta", [False, True])
def test_fully_merged_stream_has_no_stream_unmerged(driver, beta):
    events = [
        *block_events(0, {"type": "thinking", "thinking": "", "signature": ""},
                      [{"type": "thinking_delta", "thinking": "t"}, {"type": "signature_delta", "signature": "c2ln"}]),
        *block_events(1, {"type": "text", "text": ""}, [{"type": "text_delta", "text": "hi"}]),
        *block_events(2, {"type": "redacted_thinking", "data": "ZGF0YQ=="}, []),
    ]
    resp = streamed(driver, events, beta=beta)
    assert resp.text == "hi" and "stream_unmerged" not in resp.extra


def test_non_stream_path_never_sets_stream_unmerged(driver):
    resp, _ = run(driver, sdk(Message, [CONNECTOR], usage=usage_json()))
    assert "stream_unmerged" not in resp.extra


BLOCK_STARTS = {
    "text": {"type": "text", "text": ""},
    "tool_use": {"type": "tool_use", "id": "t", "name": "f", "input": {}},
    "server_tool_use": {"type": "server_tool_use", "id": "s", "name": "web_search", "input": {}},
    "mcp_tool_use": {"type": "mcp_tool_use", "id": "m", "name": "f", "server_name": "srv", "input": {}},
    "thinking": {"type": "thinking", "thinking": "", "signature": ""},
    "compaction": {"type": "compaction", "content": None, "encrypted_content": None},
}
DELTAS = {
    "text_delta": {"text": "x"},
    "input_json_delta": {"partial_json": '{"a": 1}'},
    "citations_delta": {"citation": {"type": "char_location", "cited_text": "c", "document_index": 0,
                                     "document_title": None, "start_char_index": 0, "end_char_index": 1,
                                     "file_id": None}},
    "thinking_delta": {"thinking": "x"},
    "signature_delta": {"signature": "c2ln"},
    "compaction_delta": {"content": "c", "encrypted_content": "e"},
}


@pytest.mark.parametrize("beta, merged", [(False, _MERGED_PLAIN), (True, _MERGED_BETA)])
def test_the_merged_table_matches_the_sdk_accumulator(beta, merged):
    """For every (block type, delta type): the SDK changes the block exactly when the pair is in the table."""
    acc, kw = (beta_accumulate, {"request_headers": None}) if beta else (plain_accumulate, {})
    event_type = BetaRawMessageStreamEvent if beta else RawMessageStreamEvent

    def feed(snap, bufs, ev):
        return acc(event=construct_type_unchecked(value=ev, type_=event_type), current_snapshot=snap,
                   json_bufs=bufs, **kw)

    for btype, start in BLOCK_STARTS.items():
        for dtype, delta in DELTAS.items():
            bufs: dict = {}
            snap = feed(None, bufs, START)
            snap = feed(snap, bufs, block_events(0, start, [])[0])
            before = snap.content[0].to_dict(mode="json", warnings=False)
            snap = feed(snap, bufs, {"type": "content_block_delta", "index": 0, "delta": {"type": dtype, **delta}})
            changed = snap.content[0].to_dict(mode="json", warnings=False) != before
            assert changed == ((btype, dtype) in merged), (beta, btype, dtype)


# --- ADR-0014: native tools --------------------------------------------------------------------------------------------------

FIXTURES = __import__("pathlib").Path(__file__).parent / "fixtures" / "anthropic"
TOOLS = [{"name": "sandbox-exec", "description": "d", "input_schema": {"type": "object", "properties": {}}}]


def fixture_message(name, cls=Message):
    return construct_type_unchecked(value=json.loads((FIXTURES / name).read_text(encoding="utf-8")), type_=cls)


@pytest.mark.parametrize("beta", [False, True])
def test_tools_go_in_kwargs_only_when_given_and_never_tool_choice_thinking_or_strict(driver, beta):
    drv, plain, betaapi = driver
    eng = BETA_ENG if beta else ENG
    api = betaapi if beta else plain
    drv.complete(eng, PROV, MSGS, temperature=None, max_tokens=100, json_mode=False)
    assert "tools" not in api.created[0]
    drv.complete(eng, PROV, MSGS, temperature=None, max_tokens=100, json_mode=False, tools=TOOLS)
    kw = api.created[1]
    assert kw["tools"] == TOOLS
    assert not {"tool_choice", "thinking", "strict"} & kw.keys()
    assert all("strict" not in t for t in kw["tools"])


def test_the_p3_fixture_comes_back_as_tool_use_content(driver):
    drv, plain, _ = driver
    plain.msg = fixture_message("p3_tool_use.json")
    resp = drv.complete(ENG, PROV, MSGS, temperature=None, max_tokens=100, json_mode=False, tools=TOOLS)
    assert resp.finish_reason == "tool_use" and resp.text == ""
    assert [b["type"] for b in resp.content] == ["thinking", "tool_use"]
    assert resp.content[1]["name"] == "sandbox_exec" and resp.usage["reasoning_tokens"] == 42
