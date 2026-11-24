import json

import httpx
import pytest

from ds_agents import llm
from ds_agents.engines import registry
from ds_agents.engines.drivers.base import DriverError
from ds_agents.engines.drivers.noetrix import NoetrixDriver
from ds_agents.engines.grounding import GroundingUnavailable, ground
from ds_agents.engines.ledger import BudgetExceeded, RunLedger
from ds_agents.engines.noetrix_client import NoetrixClient, NoetrixError
from ds_agents.engines.schema import EngineSpec, GroundingSpec, ProviderSpec

NX = ProviderSpec(name="nx", kind="noetrix", base_url="http://noetrix.invalid", api_key_env="RAG_API_TOKEN",
                  api_key_optional=True, models_endpoint=False, known_models=["default"])


def transport(handler):
    return httpx.MockTransport(handler)


def src(i, provenance="source", score=0.9):
    return {"id": f"c{i}", "origin_id": f"c{i}", "lookup_available": True, "n": i, "label": f"Book {i}",
            "cited": False, "score": score, "text": f"text {i}", "provenance": provenance, "found_via": []}


def test_search_parses_results_and_sends_the_bearer_token():
    seen = {}

    def handler(request):
        seen["auth"] = request.headers.get("authorization")
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"results": [src(1), src(2, "generated")], "retrieval": {"preset": "concept"}})
    client = NoetrixClient("http://noetrix.invalid", token="tok", transport=transport(handler))
    res = client.search("what is a p-value", preset="concept", top_k=4)
    assert seen["auth"] == "Bearer tok" and seen["body"]["preset"] == "concept" and seen["body"]["top_k"] == 4
    assert [e.id for e in res.evidence] == ["c1", "c2"] and not res.evidence[1].is_evidence


@pytest.mark.parametrize("status, payload, kind, transient", [
    (200, {"error": "unknown preset", "results": [], "retrieval": {}}, "body", False),
    (503, {"detail": "loading"}, "status", True),
    (409, {"detail": {"error": "route unavailable"}}, "status", False),
])
def test_search_failures_are_noetrix_errors(status, payload, kind, transient):
    client = NoetrixClient("http://noetrix.invalid", transport=transport(lambda r: httpx.Response(status, json=payload)))
    with pytest.raises(NoetrixError) as e:
        client.search("q")
    assert e.value.kind == kind and e.value.transient is transient


def test_connection_failures_are_transient():
    def handler(request):
        raise httpx.ConnectError("refused", request=request)
    client = NoetrixClient("http://noetrix.invalid", transport=transport(handler))
    with pytest.raises(NoetrixError) as e:
        client.health()
    assert e.value.kind == "connection" and e.value.transient


def test_ladder_search_climbs_until_evidence_is_strong_enough():
    bodies = []

    def handler(request):
        body = json.loads(request.content)
        bodies.append(body)
        score = 0.2 if len(bodies) < 3 else 0.8
        return httpx.Response(200, json={"results": [src(len(bodies), score=score)], "retrieval": {}})
    client = NoetrixClient("http://noetrix.invalid", transport=transport(handler))
    res = client.ladder_search("anova assumptions", preset="concept", scope_words="Applied Statistics",
                               min_score=0.5)
    assert res.rung == 2 and len(bodies) == 3
    assert bodies[1]["q"].startswith("Applied Statistics") and bodies[1]["dense_top_k"] == 40
    assert bodies[2]["parent_context"] is True
    # Noetrix 0.33 caps how many fused candidates reach the reranker, and the widened tail is what the cap cuts first:
    # the widened rungs lift the cap, and rung 0 leaves the server's setting alone.
    assert "rerank_pool" not in bodies[0] and bodies[1]["rerank_pool"] == 0 and bodies[2]["rerank_pool"] == 0


def test_grounding_inserts_evidence_after_the_stable_system_prompt():
    client = NoetrixClient("http://noetrix.invalid", transport=transport(
        lambda r: httpx.Response(200, json={"results": [src(1), src(2, "generated")], "retrieval": {}})))
    msgs = [{"role": "system", "content": "role prompt"}, {"role": "user", "content": "explain CLT"}]
    out, info = ground(msgs, GroundingSpec(provider="nx"), data_policy="cloud_ok", client=client)
    assert [m["role"] for m in out] == ["system", "system", "user"] and out[0]["content"] == "role prompt"
    assert "[E1] Book 1" in out[1]["content"] and "Book 2" not in out[1]["content"]   # generated is never evidence
    assert info["status"] == "ok" and info["ids"] == ["c1"]


def test_required_grounding_raises_and_optional_degrades():
    def handler(request):
        raise httpx.ConnectError("refused", request=request)
    client = NoetrixClient("http://noetrix.invalid", transport=transport(handler))
    msgs = [{"role": "user", "content": "q"}]
    out, info = ground(msgs, GroundingSpec(provider="nx"), data_policy="cloud_ok", client=client)
    assert out == msgs and info["status"] == "unavailable"
    with pytest.raises(GroundingUnavailable):
        ground(msgs, GroundingSpec(provider="nx", required=True), data_policy="cloud_ok", client=client)


def test_an_unconfigured_grounding_provider_degrades_when_optional_and_raises_when_required(monkeypatch):
    from ds_agents.engines import registry

    def missing(name):
        raise registry.EngineConfigError(f"provider {name!r} is not configured")
    monkeypatch.setattr(registry, "provider", missing)
    msgs = [{"role": "user", "content": "q"}]
    out, info = ground(msgs, GroundingSpec(provider="ghost"), data_policy="cloud_ok")
    assert out == msgs and info["status"] == "unavailable" and "ghost" in info["error"]
    with pytest.raises(GroundingUnavailable):
        ground(msgs, GroundingSpec(provider="ghost", required=True), data_policy="cloud_ok")


def test_noetrix_driver_maps_query_answers_and_errors():
    answer = {"answer": "The CLT says … [1]", "confidence": "HIGH", "citations": [{"n": 1, "label": "Book 1"}],
              "sources": [src(1)], "retrieval": {"preset": "concept"},
              "generation": {"backend": "freellmapi", "model": "gpt-oss-120b",
                             "usage": {"input_tokens": 900, "output_tokens": 120}}}
    seen = {}

    def handler(request):
        seen.update(json.loads(request.content))
        return httpx.Response(200, json=answer)
    drv = NoetrixDriver(transport=transport(handler))
    eng = EngineSpec(provider="nx", model="freellmapi/gpt-oss-120b", extra_body={"preset": "concept"})
    resp = drv.complete(eng, NX, [{"role": "system", "content": "ignored"}, {"role": "user", "content": "CLT?"}],
                        temperature=None, max_tokens=20000, json_mode=False)
    assert seen == {"q": "CLT?", "provider": "freellmapi", "model": "gpt-oss-120b", "max_tokens": 8192,
                    "preset": "concept"}
    assert resp.text.startswith("The CLT") and resp.served_model == "gpt-oss-120b"
    assert resp.usage["prompt_tokens"] == 900 and resp.extra["sources"][0]["id"] == "c1"
    assert resp.extra["audit"] is None                                   # no audit ran; the facade drops None values
    flagged = NoetrixDriver(transport=transport(lambda r: httpx.Response(200, json={**answer, "audit": {"flagged": True}})))
    assert flagged.complete(eng, NX, [{"role": "user", "content": "CLT?"}], temperature=None, max_tokens=None,
                            json_mode=False).extra["audit"] == {"flagged": True}
    drv_err = NoetrixDriver(transport=transport(lambda r: httpx.Response(200, json={**answer, "confidence": "ERROR"})))
    with pytest.raises(DriverError):
        drv_err.complete(EngineSpec(provider="nx", model="default"), NX, [{"role": "user", "content": "q"}],
                         temperature=None, max_tokens=None, json_mode=False)


async def test_the_audit_reaches_the_call_record_and_a_null_audit_is_dropped(tmp_path, monkeypatch):
    e = {"provider": "p1", "model": "m1"}
    cfg = {"version": 1, "active_profile": "t",
           "providers": {"p1": {"name": "p1", "base_url": "http://p1.invalid/v1", "models_endpoint": False,
                                "known_models": ["m1"]},
                         "nx": {"name": "nx", "kind": "noetrix", "base_url": "http://noetrix.invalid",
                                "models_endpoint": False, "known_models": ["default"]}},
           "profiles": {"t": {"name": "t", "tiers": {k: e for k in ("cheap", "strong", "frontier", "judge")},
                              "roles": {"chat.answer": {"primary": {"provider": "nx", "model": "default"}}}}}}
    path = tmp_path / "engines.json"
    path.write_text(json.dumps(cfg), encoding="utf-8")
    snap = await registry.resolve_snapshot(registry.load_config_sync([path, tmp_path / "missing.json"]), "t")
    answer = {"answer": "a [1]", "confidence": "HIGH", "citations": [{"n": 1}], "sources": [src(1)], "retrieval": {},
              "generation": {}}
    for audit in ({"flagged": True}, None):
        monkeypatch.setitem(llm._DRIVERS, "noetrix", NoetrixDriver(transport=transport(
            lambda r, a=audit: httpx.Response(200, json={**answer, "audit": a}))))
        rec = llm.complete("chat.answer", [{"role": "user", "content": "CLT?"}], engines=snap,
                           data_policy="cloud_ok").record
        assert rec.extra.get("audit") == audit and ("audit" in rec.extra) is (audit is not None)
        assert rec.extra["confidence"] == "HIGH"


def test_query_keeps_the_033_citation_audit_and_reads_null_as_none():
    base = {"answer": "a [1]", "confidence": "HIGH", "citations": [{"n": 1}], "sources": [src(1)], "retrieval": {},
            "generation": {}}
    audit = {"escalated": False, "overall": None, "flagged": True, "reasons": ["low_coverage"]}

    def client(payload):
        return NoetrixClient("http://noetrix.invalid", transport=transport(lambda r: httpx.Response(200, json=payload)))
    assert client({**base, "audit": audit}).query("q").audit == audit
    assert client({**base, "audit": None}).query("q").audit is None      # no audit ran: JSON null
    assert client(base).query("q").audit is None                         # a server before 0.33 sends no audit


def test_ledger_caps_counts_usd_and_round_trips():
    led = RunLedger({"web_searches": 2, "llm_usd": 0.05})
    assert led.take("web_searches") and led.take("web_searches") and not led.take("web_searches")
    with pytest.raises(BudgetExceeded):
        led.require("web_searches")
    led.count("llm_calls", 3)
    led.add_usd(0.06)
    assert led.usd_exhausted() and led.remaining("llm_usd") == 0.0 and led.remaining("llm_calls") is None
    snap = led.snapshot()
    again = RunLedger.restore(snap["caps"], snap)
    assert again.spent("web_searches") == 2 and again.spent("llm_calls") == 3 and again.usd == pytest.approx(0.06)
    with pytest.raises(ValueError):
        led.take("llm_calls")             # uncapped kinds are counted, never taken
