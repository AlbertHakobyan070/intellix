from types import SimpleNamespace

import anthropic
import httpx
import pytest

from ds_agents.engines.drivers.anthropic_native import STREAM_ABOVE, AnthropicDriver, _sdk_error
from ds_agents.engines.drivers.base import DriverError
from ds_agents.engines.schema import EngineSpec, ProviderSpec

PROV = ProviderSpec(name="anthropic", kind="anthropic", base_url="https://api.anthropic.com",
                    api_key_env="ANTHROPIC_API_KEY", models_endpoint=False,
                    known_models=["claude-opus-5-5"], supports_temperature=False,
                    extra_body={"cache_control": {"type": "ephemeral"}})
MSGS = [{"role": "system", "content": "stable system"}, {"role": "system", "content": "evidence"},
        {"role": "user", "content": "q"}]


def message(text="answer", stop="end_turn", **usage_kw):
    u = SimpleNamespace(input_tokens=usage_kw.get("input", 10), output_tokens=usage_kw.get("output", 5),
                        cache_read_input_tokens=usage_kw.get("cache_read", 7),
                        cache_creation_input_tokens=usage_kw.get("cache_write", 3),
                        output_tokens_details=SimpleNamespace(thinking_tokens=usage_kw.get("thinking", 2)))
    blocks = [SimpleNamespace(type="thinking", thinking=""), SimpleNamespace(type="text", text=text)]
    return SimpleNamespace(model="claude-opus-5-5", stop_reason=stop, stop_details=None, content=blocks, usage=u)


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
    plain, beta = FakeAPI(message()), FakeAPI(message())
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
