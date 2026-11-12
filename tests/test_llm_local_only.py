"""L-34: `data_policy` is required, and `local_only` is checked before grounding and before any request (M3b section 7)."""
from __future__ import annotations

import pytest

from ds_agents import llm
from ds_agents.engines import grounding
from ds_agents.engines.drivers.base import DriverResponse, usage
from ds_agents.engines.noetrix_client import NoetrixClient, NoetrixError
from ds_agents.engines.schema import GroundingSpec

MSGS = [{"role": "system", "content": "s"}, {"role": "user", "content": "q"}]


class Recorder:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def complete(self, engine, provider, messages, *, temperature, max_tokens, json_mode):
        self.calls.append((provider.name, engine.model))
        return DriverResponse(text="ok", served_model=engine.model, routed_via="", finish_reason="stop", usage=usage(1, 1),
                              headers={}, raw=None)


@pytest.fixture
def drv(monkeypatch):
    rec = Recorder()
    monkeypatch.setitem(llm._DRIVERS, "openai_compatible", rec)
    return rec


def local(cfg, name: str) -> None:
    cfg.providers[name] = cfg.providers[name].model_copy(update={"locality": "local"})


async def test_policy_comes_before_grounding_and_a_cloud_noetrix_is_never_asked(snapshot, drv, monkeypatch):
    monkeypatch.setattr(grounding.NoetrixClient, "search", lambda *a, **k: pytest.fail("Noetrix was asked"))
    with pytest.raises(llm.EngineError):                     # p1 is a cloud engine: no engine remains under local_only
        llm.complete("knowledge.synthesize", MSGS, engines=snapshot, data_policy="local_only")
    assert drv.calls == []


async def test_a_required_grounding_through_a_cloud_provider_raises_under_local_only(snapshot, monkeypatch):
    binding = snapshot.roles["knowledge.synthesize"]
    required = binding.model_copy(update={"grounding": GroundingSpec(provider="nx", required=True)})
    snap = snapshot.model_copy(update={"roles": {**snapshot.roles, "knowledge.synthesize": required}})
    monkeypatch.setattr(grounding.NoetrixClient, "search", lambda *a, **k: pytest.fail("Noetrix was asked"))
    with pytest.raises(grounding.GroundingUnavailable):
        llm.complete("knowledge.synthesize", MSGS, engines=snap, data_policy="local_only")


async def test_an_optional_grounding_through_a_cloud_provider_is_unavailable_under_local_only(snapshot, test_config, drv,
                                                                                              monkeypatch):
    local(test_config, "p1")
    monkeypatch.setattr(grounding.NoetrixClient, "search", lambda *a, **k: pytest.fail("Noetrix was asked"))
    res = llm.complete("knowledge.synthesize", MSGS, engines=snapshot, data_policy="local_only")
    assert res.grounding["status"] == "unavailable" and "local_only" in str(res.grounding)
    assert drv.calls == [("p1", "m1")]


def test_the_noetrix_client_refuses_a_non_local_provider_under_local_only(test_config):
    nx = test_config.providers["nx"]
    with pytest.raises(NoetrixError) as e:
        NoetrixClient.from_provider(nx, data_policy="local_only")
    assert e.value.kind == "config"
    assert NoetrixClient.from_provider(nx, data_policy="cloud_ok").base_url
    assert NoetrixClient.from_provider(nx.model_copy(update={"locality": "local"}), data_policy="local_only").base_url


@pytest.mark.parametrize("model", ["gpt-oss:120b-cloud", "kimi:cloud"])
async def test_a_cloud_suffixed_model_on_a_local_provider_is_refused_under_local_only(snapshot, test_config, drv, model):
    local(test_config, "p1")
    binding = snapshot.roles["chat.answer"]
    primary = binding.primary.model_copy(update={"model": model})
    roles = {**snapshot.roles, "chat.answer": binding.model_copy(update={"primary": primary, "fallbacks": []})}
    snap = snapshot.model_copy(update={"roles": roles})
    with pytest.raises(llm.EngineError):
        llm.complete("chat.answer", MSGS, engines=snap, data_policy="local_only")
    assert drv.calls == []
    assert llm.complete("chat.answer", MSGS, engines=snap, data_policy="cloud_ok").text == "ok"      # the policy is what refuses
