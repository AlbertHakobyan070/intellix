"""M6-3: the Noetrix wrapper (docs/contracts/M6.md section 5): the gate, the three tools and the query guard. Hermetic: a scripted
fake server over httpx.MockTransport, a fake clock, the M3b rig for the tool level."""
from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import json
from datetime import datetime
from types import SimpleNamespace

import httpx
import pytest
from pydantic import ValidationError

from ds_agents import knowledge
from ds_agents.engine import runtime
from ds_agents.engine.program import StepResult
from ds_agents.engines import grounding
from ds_agents.engines.noetrix_client import NoetrixClient
from ds_agents.knowledge import evidence, noetrix
from ds_agents.knowledge.noetrix import ChunkArgs, NoetrixCallError, NoetrixGate, PackArgs, SearchArgs
from ds_agents.knowledge.query_guard import query_guard
from ds_agents.redact import scrub_text
from ds_agents.tools import registry as tools
from ds_agents.tools.registry import Refusal
from tests.engine.test_runtime import Fake
from tests.knowledge.fake_noetrix import VAULT, Clock, FakeNoetrix, FakePool, hit, pack_ok, provider, search_ok
from tests.knowledge.test_seam import Runner, kstep, make  # noqa: F401  (`make` is the rig fixture)

SETTINGS = {"provider": "noetrix", "vault": VAULT}
KW = {"run_id": "r1", "provider": "noetrix", "vault": VAULT, "data_policy": "cloud_ok"}
CONNECT = httpx.ConnectError("refused")
TIMEOUT = httpx.ReadTimeout("slow")
TOKEN = "tok-sekret-0123456789"


def gate_for(fake, clock=None, **over) -> NoetrixGate:
    return NoetrixGate(transport=fake.transport, providers=lambda name: provider(**over), monotonic=clock or Clock())


async def srch(gate, q="what is a mixed model?", **kw):
    return await gate.search(**{**KW, "q": q, **kw})


async def pack(gate, q="what is a mixed model?", **kw):
    return await gate.evidence_pack(**{**KW, "q": q, "sub_questions": ["a one", "a two"], **kw})


async def raises(coro, code):
    with pytest.raises(NoetrixCallError) as e:
        await coro
    assert e.value.code == code and str(e.value).startswith(f"{code}: ")
    return e.value


def kinds(events, kind):
    return [e for e in events if e[0] == kind]


# --- 5.4 responses --------------------------------------------------------------------------------------------------------


async def test_a_200_with_error_is_noetrix_error_with_its_message_one_request_not_cached_and_never_opens_the_breaker():
    fake = FakeNoetrix(search={"error": "bad knob: rerank failed"})
    gate = gate_for(fake)
    for n in (1, 2, 3):
        e = await raises(srch(gate), "noetrix_error")
        assert "bad knob: rerank failed" in str(e) and fake.count("/search") == n
    assert gate.breakers["noetrix"].open_until is None


async def test_a_503_while_health_says_loading_is_noetrix_loading_and_does_not_count():
    fake = FakeNoetrix(search=(503, {"detail": "starting"}), health={"status": "loading"})
    gate = gate_for(fake)
    await raises(srch(gate), "noetrix_loading")
    assert fake.count("/health") == 2                        # the run's probe, then one after the 503
    for _ in range(2):
        await raises(srch(gate), "noetrix_loading")
    assert gate.breakers["noetrix"].open_until is None


@pytest.mark.parametrize("failure", [(503, {"detail": "down"}), CONNECT])
async def test_three_counted_failures_open_the_breaker_with_one_degraded_event_and_the_fourth_sends_nothing(failure):
    fake = FakeNoetrix(search=failure, health={"status": "failed"})
    gate = gate_for(fake)
    seen = []
    for _ in range(3):
        seen.append(await raises(srch(gate), "noetrix_unavailable"))
    assert [len(e.events) for e in seen] == [0, 0, 1]
    assert seen[2].events == (("service.degraded", {"service": "noetrix", "reason": "noetrix_unavailable"}, "warn"),)
    before = len(fake.requests)
    await raises(srch(gate), "noetrix_unavailable")
    assert len(fake.requests) == before


async def test_a_timeout_is_noetrix_timeout_one_request_and_never_counts_and_each_endpoint_has_its_timeout():
    fake = FakeNoetrix(search=TIMEOUT)
    gate = gate_for(fake)
    for n in (1, 2, 3):
        await raises(srch(gate, q=f"q{n}"), "noetrix_timeout")
    assert fake.count("/search") == 3 and gate.breakers["noetrix"].open_until is None
    ok = FakeNoetrix(chunks={"c1": {"id": "c1", "text": "t", "provenance": "authored"}})
    g = gate_for(ok)
    await srch(g)
    await pack(g)
    await g.chunk(**KW, chunk_id="c1")
    assert (ok.read_timeout("/search"), ok.read_timeout("/evidence_pack"), ok.read_timeout("/chunks/")) == (60, 60, 15)
    assert (ok.read_timeout("/schema"), ok.read_timeout("/health")) == (5, 5)


async def test_a_409_is_noetrix_conflict_with_one_request():
    fake = FakeNoetrix(search=(409, {"detail": "route mode unavailable"}))
    await raises(srch(gate_for(fake)), "noetrix_conflict")
    assert fake.count("/search") == 1


async def test_a_400_host_refusal_names_the_adr_and_the_setting():
    fake = FakeNoetrix(search=(400, {"detail": "Host not allowed"}))
    e = await raises(srch(gate_for(fake)), "noetrix_host_refused")
    assert "security.allowed_hosts" in str(e) and "ADR-0004" in str(e)


async def test_any_other_status_is_noetrix_error():
    await raises(srch(gate_for(FakeNoetrix(search=(400, {"detail": "bad q"})))), "noetrix_error")
    await raises(srch(gate_for(FakeNoetrix(search=(500, {"detail": "boom"})))), "noetrix_error")


async def test_only_generated_hits_on_every_rung_give_no_items_rung_2_and_three_requests():
    fake = FakeNoetrix(search=search_ok(hit("g1", provenance="generated"), hit("g2", provenance="generated")))
    reply = await srch(gate_for(fake))
    assert reply.data["items"] == [] and reply.data["dropped_generated"] == 2 and reply.data["rung"] == 2 and reply.sent == 3


# --- 5.1 concurrency ------------------------------------------------------------------------------------------------------


async def test_five_gathered_searches_hold_at_most_four_requests_in_flight():
    fake = FakeNoetrix(delay_s=0.05)
    gate = gate_for(fake)
    await asyncio.gather(*(srch(gate, q=f"q{i}") for i in range(5)))
    assert fake.max_in_flight <= 4 and fake.count("/search") == 5 and fake.count("/schema") == 1


async def test_role_grounding_shares_the_semaphore_with_the_tools(monkeypatch):
    fake = FakeNoetrix(delay_s=0.05)

    class Injected(NoetrixClient):
        @classmethod
        def from_provider(cls, prov, *, data_policy, **kw):
            return NoetrixClient.from_provider(prov, data_policy=data_policy, transport=fake.transport, **kw)
    monkeypatch.setattr(grounding.registry, "provider", lambda name: provider())
    monkeypatch.setattr(grounding, "NoetrixClient", Injected)
    gate = gate_for(fake)
    spec = grounding.GroundingSpec()
    outs = await asyncio.gather(*(gate.ground(spec=spec, query=f"q{i}", data_policy="cloud_ok") for i in range(5)), srch(gate))
    assert fake.max_in_flight <= 4 and outs[0]["status"] == "ok" and set(outs[0]) == {"status", "text", "info"}


async def test_an_open_breaker_makes_ground_unavailable_without_a_request():
    fake = FakeNoetrix(search=CONNECT)
    gate = gate_for(fake)
    for i in range(3):
        await raises(srch(gate, q=f"q{i}"), "noetrix_unavailable")
    before = len(fake.requests)
    out = await gate.ground(spec=grounding.GroundingSpec(), query="q", data_policy="cloud_ok")
    assert out == {"status": "unavailable", "text": "", "info": {
        "provider": "noetrix", "status": "unavailable", "error": "noetrix_unavailable: breaker open"}}
    assert len(fake.requests) == before


async def test_required_grounding_raises_under_an_open_breaker():
    gate = gate_for(FakeNoetrix(search=CONNECT))
    for i in range(3):
        await raises(srch(gate, q=f"q{i}"), "noetrix_unavailable")
    with pytest.raises(grounding.GroundingUnavailable):
        await gate.ground(spec=grounding.GroundingSpec(required=True), query="q", data_policy="cloud_ok")


async def test_cancelled_searches_keep_their_permits_until_the_threads_end():
    fake = FakeNoetrix(delay_s=0.3)
    gate = gate_for(fake)
    tasks = [asyncio.create_task(srch(gate, q=f"q{i}")) for i in range(4)]
    await asyncio.sleep(0.1)
    for t in tasks:
        t.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    await asyncio.gather(*(srch(gate, q=f"n{i}") for i in range(4)))
    assert fake.max_in_flight <= 4


async def test_a_json_list_body_is_noetrix_error_and_not_an_attribute_error():
    await raises(srch(gate_for(FakeNoetrix(search=[[]]))), "noetrix_error")


# --- 5.2 cache ------------------------------------------------------------------------------------------------------------


async def test_a_second_identical_search_is_a_hit_with_no_request_and_the_same_data():
    fake = FakeNoetrix()
    gate = gate_for(fake)
    first = await srch(gate)
    n = len(fake.requests)
    second = await srch(gate)
    assert second.data["cache"] == "hit" and second.sent == 0 and len(fake.requests) == n
    assert {**second.data, "cache": "miss"} == first.data and first.data["retrieved_at"] == second.data["retrieved_at"]


async def test_the_profile_is_part_of_the_key_and_a_run_has_its_own_cache_and_an_error_is_not_cached():
    fake = FakeNoetrix()
    gate = gate_for(fake)
    await srch(gate)
    assert (await srch(gate, profile="fast")).data["cache"] == "miss"
    assert fake.bodies("/search")[-1]["profile"] == "fast"
    assert (await srch(gate, run_id="r2")).data["cache"] == "miss"
    fake.set(search=[{"error": "x"}, search_ok(hit())])
    await raises(srch(gate, q="other"), "noetrix_error")
    assert (await srch(gate, q="other")).data["cache"] == "miss"


async def test_the_cache_holds_at_most_noetrix_cache_entries_least_recently_used_out(monkeypatch):
    monkeypatch.setattr(noetrix, "NOETRIX_CACHE_ENTRIES", 2)
    fake = FakeNoetrix()
    gate = gate_for(fake)
    for q in ("q1", "q2", "q1", "q3"):
        await srch(gate, q=q)
    assert (await srch(gate, q="q1")).data["cache"] == "hit"
    n = fake.count("/search")
    assert (await srch(gate, q="q2")).data["cache"] == "miss" and fake.count("/search") == n + 1


async def test_a_chunk_is_read_once_per_id_per_run():
    fake = FakeNoetrix(chunks={"c1": {"id": "c1", "text": "t", "provenance": "authored"}})
    gate = gate_for(fake)
    a = await gate.chunk(**KW, chunk_id="c1")
    b = await gate.chunk(**KW, chunk_id="c1")
    assert fake.count("/chunks/") == 1 and b.sent == 0 and b.data == a.data
    await gate.chunk(**{**KW, "run_id": "r2"}, chunk_id="c1")
    assert fake.count("/chunks/") == 2


# --- 5.3 breaker timing ---------------------------------------------------------------------------------------------------


async def _open(gate):
    events = []
    for i in range(3):
        events += (await raises(srch(gate, q=f"o{i}"), "noetrix_unavailable")).events
    return events


async def test_the_breaker_half_opens_after_sixty_seconds_with_one_health_probe_and_recovers_once():
    fake, clock = FakeNoetrix(search=CONNECT), Clock()
    gate = gate_for(fake, clock)
    events = await _open(gate)
    fake.set(search=search_ok(hit()))
    clock.t += 59
    n = len(fake.requests)
    await raises(srch(gate, q="x"), "noetrix_unavailable")
    assert len(fake.requests) == n
    clock.t += 1
    h = fake.count("/health")
    reply = await srch(gate, q="x")
    assert fake.count("/health") == h + 1
    events += list(reply.events)
    assert len(kinds(events, "service.degraded")) == 1 and kinds(events, "service.recovered") == [
        ("service.recovered", {"service": "noetrix", "reason": "noetrix_unavailable"}, "info")]


async def test_a_probe_that_says_loading_keeps_it_open_another_sixty_seconds_with_no_new_degraded_event():
    fake, clock = FakeNoetrix(search=CONNECT), Clock()
    gate = gate_for(fake, clock)
    events = await _open(gate)
    fake.set(search=search_ok(hit()), health={"status": "loading"})
    clock.t += 60
    n = fake.count("/search")
    e = await raises(srch(gate, q="x"), "noetrix_unavailable")
    assert fake.count("/search") == n and e.events == ()
    clock.t += 59
    total = len(fake.requests)
    await raises(srch(gate, q="x"), "noetrix_unavailable")
    assert len(fake.requests) == total
    clock.t += 1
    fake.set(health={"status": "ok"})
    events += list((await srch(gate, q="x")).events)
    assert len(kinds(events, "service.degraded")) == 1 and len(kinds(events, "service.recovered")) == 1


async def test_a_success_between_failures_resets_the_count():
    fake = FakeNoetrix(search=[CONNECT, CONNECT, search_ok(hit()), CONNECT, CONNECT])
    gate = gate_for(fake)
    for i in range(5):
        try:
            await srch(gate, q=f"q{i}")
        except NoetrixCallError:
            pass
    assert gate.breakers["noetrix"].open_until is None


# --- 5.1 ladder and bodies ------------------------------------------------------------------------------------------------


async def test_all_rungs_empty_send_three_requests_with_the_wider_pools_and_parent_context_and_no_min_score():
    fake = FakeNoetrix(search=search_ok())
    reply = await srch(gate_for(fake), scope_words="stats course")
    b = fake.bodies("/search")
    assert len(b) == 3 and reply.sent == 3 and reply.data["rung"] == 2
    assert "rerank_pool" not in b[0] and b[1]["rerank_pool"] == 0 and b[2]["rerank_pool"] == 0 and b[2]["parent_context"] is True
    assert not any("min_score" in x for x in b)
    assert [x["q"] for x in b] == ["what is a mixed model?"] + ["stats course what is a mixed model?"] * 2


async def test_a_usable_first_rung_is_one_request_rung_0():
    fake = FakeNoetrix()
    reply = await srch(gate_for(fake))
    assert fake.count("/search") == 1 and reply.data["rung"] == 0 and reply.sent == 1


async def test_request_bodies_hold_only_the_wire_keys_and_nothing_of_the_run_the_vault_or_the_token(monkeypatch):
    monkeypatch.setenv("DSA_TEST_NOETRIX_TOKEN", TOKEN)
    fake = FakeNoetrix(search=search_ok())
    gate = gate_for(fake, api_key_env="DSA_TEST_NOETRIX_TOKEN")
    await srch(gate, preset="code", profile="fast", scope_words="sw")
    await pack(gate)
    search_keys = {"q", "preset", "profile", "top_k", "include_text", "max_sources", "dense_top_k", "sparse_top_k", "rerank_pool",
                   "parent_context"}
    assert all(set(b) <= search_keys for b in fake.bodies("/search"))
    assert all(set(b) <= {"q", "sub_questions", "top_k", "include_text"} for b in fake.bodies("/evidence_pack"))
    wire = json.dumps([b for _, _, b, *_ in fake.requests if b])
    assert not any(s in wire for s in ("r1", VAULT, "tok-sekret"))
    assert {h["authorization"] for _, _, _, h, _ in fake.requests} == {f"Bearer {TOKEN}"}


async def test_no_request_ever_goes_to_query_and_strict_is_not_an_argument():
    fake = FakeNoetrix()
    gate = gate_for(fake)
    await srch(gate)
    await pack(gate)
    assert not any(p.startswith("/query") for _, p, *_ in fake.requests)
    with pytest.raises(ValidationError):
        SearchArgs(q="x", profile="strict")
    with pytest.raises(ValidationError):
        PackArgs(q="x", sub_questions=["a", "b"], profile="fast")


# --- 5.5 verification and chunk ids ---------------------------------------------------------------------------------------


def test_chunk_verified_short_circuits_in_order_and_needs_a_real_quote(monkeypatch):
    def boom(*a):
        raise AssertionError("quote_verified must not be called")
    monkeypatch.setattr(evidence, "quote_verified", boom)
    good = {"text": "the cat sat", "provenance": "authored"}
    assert noetrix.chunk_verified({"lookup_available": False}, "cat", good) is False
    assert noetrix.chunk_verified({"lookup_available": True}, "cat", None) is False
    for provenance in ("generated", None):
        assert noetrix.chunk_verified({"lookup_available": True}, "cat", {**good, "provenance": provenance}) is False
    monkeypatch.setattr(evidence, "QuoteIndex", lambda text: text)
    monkeypatch.setattr(evidence, "quote_verified", lambda quote, idx: quote in idx)
    assert noetrix.chunk_verified({"lookup_available": True}, "dog", good) is False
    assert noetrix.chunk_verified({"lookup_available": True}, "cat", good) is True
    assert noetrix.chunk_verified({"lookup_available": True}, "cat", {**good, "provenance": "source"}) is True


def test_the_real_chunk_verified_refuses_a_quote_that_drops_a_negation():
    chunk = {"text": "In this release the scheduler does not retry failed jobs after a timeout.", "provenance": "authored"}
    assert noetrix.chunk_verified({"lookup_available": True}, "retry failed jobs after a timeout.", chunk) is False


async def test_a_chunk_result_carries_the_sha_of_its_text_its_provenance_and_retrieved_at():
    text = "full text é"
    fake = FakeNoetrix(chunks={"c1": {"id": "c1", "text": text, "source_file": "a.md", "pages": [2], "heading": "H",
                                      "provenance": "source", "lookup_available": True}})
    d = (await gate_for(fake).chunk(**KW, chunk_id="c1")).data
    assert d["content_sha256"] == hashlib.sha256(text.encode()).hexdigest() and d["provenance"] == "source"
    assert d["retrieved_at"] == "2026-11-22T10:00:00+00:00" and d["tool"] == "noetrix.chunk" and d["vault"] == VAULT
    assert set(d) == {"tool", "vault", "id", "text", "source_file", "pages", "heading", "provenance", "lookup_available",
                      "content_sha256", "retrieved_at", "warnings"}


@pytest.mark.parametrize("bad", ["../stats", "a/../../outline", "x?y=1", "x/y", "..", "a..b", "", "a" * 129])
def test_chunk_args_refuse_path_like_ids(bad):
    with pytest.raises(ValidationError):
        ChunkArgs(id=bad)


@pytest.mark.parametrize("good", ["c1:2", "plain-id_1.x"])
def test_chunk_args_accept_plain_ids(good):
    assert ChunkArgs(id=good).id == good


async def test_the_gate_refuses_a_bad_chunk_id_before_any_request():
    fake = FakeNoetrix()
    await raises(gate_for(fake).chunk(**KW, chunk_id="../stats"), "bad_args")
    assert fake.requests == []


# --- 5.6 probe and the vault ----------------------------------------------------------------------------------------------


async def test_schema_and_health_are_read_once_per_run_and_count_zero():
    fake = FakeNoetrix()
    gate = gate_for(fake)
    r = await srch(gate, q="a")
    await srch(gate, q="b")
    assert (fake.count("/schema"), fake.count("/health"), r.sent) == (1, 1, 1)
    await srch(gate, q="a", run_id="r2")
    assert (fake.count("/schema"), fake.count("/health")) == (2, 2)


async def test_a_schema_without_profiles_sends_no_profile_and_warns():
    fake = FakeNoetrix(schema={"version": "0.32"})
    reply = await srch(gate_for(fake), profile="fast")
    assert "profile" not in fake.bodies("/search")[0] and reply.data["warnings"] == ["noetrix_pre_033"]
    assert (await srch(gate_for(FakeNoetrix()), profile="fast")).data["warnings"] == []


async def test_a_server_that_names_another_vault_fails_every_call_of_the_run_with_one_event():
    fake = FakeNoetrix(schema={"profiles": [], "vault": "Other"})
    gate = gate_for(fake)
    e = await raises(srch(gate), "noetrix_unavailable")
    assert "wrong_vault: server names Other, settings say DS_AUA_Toolkit" in str(e)
    assert e.events == (("service.degraded", {"service": "noetrix", "reason": "wrong_vault"}, "warn"),)
    n = len(fake.requests)
    again = await raises(srch(gate, q="other"), "noetrix_unavailable")
    assert again.events == () and len(fake.requests) == n
    for schema in ({"profiles": [], "collection": VAULT}, {"profiles": []}):
        assert (await srch(gate_for(FakeNoetrix(schema=schema)))).sent == 1


# --- 10 data policy -------------------------------------------------------------------------------------------------------


async def test_the_policy_is_checked_before_the_cache_on_every_call():
    fake = FakeNoetrix()
    gate = gate_for(fake)
    await srch(gate)
    n = len(fake.requests)
    for run in ("r1", "r2"):
        await raises(srch(gate, run_id=run, data_policy="local_only"), "noetrix_refused_policy")
    assert len(fake.requests) == n


async def test_a_local_retrieval_locality_serves_local_only_and_a_training_provider_is_refused_under_redacted():
    gate = gate_for(FakeNoetrix(), retrieval_locality="local")
    assert (await srch(gate, data_policy="local_only")).sent == 1
    fake = FakeNoetrix()
    await raises(srch(gate_for(fake, trains_on_prompts=True), data_policy="redacted"), "noetrix_refused_policy")
    assert fake.requests == []


# --- the tools over the M3b rig -------------------------------------------------------------------------------------------

ALL = (("noetrix.search", "L0"), ("noetrix.evidence_pack", "L0"), ("noetrix.chunk", "L0"))
S = {"q": "what is a mixed model?"}
PACK = {**S, "sub_questions": ["a one", "a two"]}


@pytest.fixture
def env(make, monkeypatch):  # noqa: F811
    def build(fake, *, data_policy="cloud_ok", clock=None, **prov):
        monkeypatch.setattr(tools, "_IMPLS", dict(tools._IMPLS))
        gate = NoetrixGate(transport=fake.transport, providers=lambda name: provider(**prov), monotonic=clock or Clock())
        noetrix.register(gate=gate, pool=FakePool(SETTINGS))
        events = []

        async def record(conn, run, kind, *, actor, data=None, step_id=None, attempt=None, call_seq=None, level="info", **kw):
            assert actor == "system" and step_id is not None and attempt == 1 and call_seq is not None
            events.append((kind, dict(data or {}), level))
        monkeypatch.setattr(noetrix, "append_event", record)
        rig = make(kstep(*ALL), data_policy=data_policy)
        return SimpleNamespace(rig=rig, gate=gate, events=events, fake=fake)
    return build


async def drive(e, *script):
    out = []

    async def body(ctx, calls):
        for tool, args in script:
            out.append(await calls.tool(tool, args))
        return StepResult("succeeded", outputs=())
    await e.rig.go(Fake(), knowledge=Runner(body))
    return out


def ledger(e, what):
    field = "estimate" if what == "reserve" else "actual"
    return [kw[field] for kw in e.rig.ledger.kinds(what) if "noetrix_queries" in kw[field]]


async def test_a_search_reserves_three_commits_the_rungs_sent_and_returns_the_frozen_shape(env):
    e = env(FakeNoetrix(search=search_ok()))
    (r,) = await drive(e, ("noetrix.search", S))
    assert r["status"] == "ok" and ledger(e, "reserve") == [{"noetrix_queries": 3}]
    assert ledger(e, "commit") == [{"noetrix_queries": 3}]
    d = r["data"]
    assert set(d) == {"tool", "vault", "rung", "cache", "retrieved_at", "items", "dropped_generated", "warnings"}
    assert d["retrieved_at"] == "2026-11-22T10:00:00+00:00" and d["vault"] == VAULT and d["tool"] == "noetrix.search"
    assert r["text"] == "no results"


async def test_a_hit_has_exactly_the_noetrix_hit_keys_and_the_text_is_numbered_evidence_blocks(env):
    e2 = env(FakeNoetrix())
    (r2,) = await drive(e2, ("noetrix.search", S))
    assert set(r2["data"]["items"][0]) == {"id", "origin_id", "label", "source_file", "pages", "heading", "provenance",
                                           "lookup_available", "score", "text"}
    assert r2["text"].startswith("[E1] Doc c1") and ledger(e2, "commit") == [{"noetrix_queries": 1}]


async def test_a_cache_hit_commits_no_noetrix_queries(env):
    e = env(FakeNoetrix())
    await drive(e, ("noetrix.search", S), ("noetrix.search", S))
    assert ledger(e, "commit") == [{"noetrix_queries": 1}] and e.fake.count("/search") == 1


async def test_evidence_pack_reserves_one_and_returns_coverage_gaps_and_generated_only(env):
    e = env(FakeNoetrix(pack=pack_ok(hit(), hit("g", provenance="generated"), generated_only=["g"], gaps=["x"])))
    (r,) = await drive(e, ("noetrix.evidence_pack", PACK))
    assert r["status"] == "ok" and ledger(e, "reserve") == [{"noetrix_queries": 1}]
    d = r["data"]
    assert set(d) == {"tool", "vault", "cache", "retrieved_at", "items", "coverage", "gaps", "generated_only",
                      "dropped_generated", "warnings"}
    assert d["gaps"] == ["x"] and d["generated_only"] == ["g"] and d["dropped_generated"] == 1 and len(d["items"]) == 1


async def test_evidence_pack_with_a_profile_is_bad_args_and_sends_nothing(env):
    e = env(FakeNoetrix())
    (r,) = await drive(e, ("noetrix.evidence_pack", {**PACK, "profile": "fast"}))
    assert r["status"] == "refused" and r["code"] == "bad_args" and e.fake.requests == []


async def test_a_chunk_reserves_no_noetrix_queries_and_only_a_returned_id_may_be_read(env):
    fake = FakeNoetrix(chunks={"c1": {"id": "c1", "text": "body", "provenance": "authored"}})
    e = env(fake)
    stray, _, ok, other = await drive(e, ("noetrix.chunk", {"id": "c1"}), ("noetrix.search", S), ("noetrix.chunk", {"id": "c1"}),
                                      ("noetrix.chunk", {"id": "zz"}))
    assert stray["status"] == "error" and stray["text"].startswith("bad_args") and "came from no noetrix.search" in stray["text"]
    assert ok["status"] == "ok" and ok["text"] == "body" and fake.count("/chunks/") == 1
    assert other["status"] == "error" and other["text"].startswith("bad_args")
    assert ledger(e, "reserve") == [{"noetrix_queries": 3}] and ledger(e, "commit") == [{"noetrix_queries": 1}]


async def test_the_third_connection_failure_through_the_tool_is_an_error_with_one_degraded_event_and_a_committed_query(env):
    e = env(FakeNoetrix(search=CONNECT))
    out = await drive(e, *[("noetrix.search", {"q": f"q{i}"}) for i in range(3)])
    assert all(r["status"] == "error" and r["text"].startswith("noetrix_unavailable") for r in out)
    assert ledger(e, "commit") == [{"noetrix_queries": 1}] * 3
    assert e.events == [("service.degraded", {"service": "noetrix", "reason": "noetrix_unavailable"}, "warn")]


async def test_a_redrive_serves_the_recorded_body_without_a_request(env):
    e = env(FakeNoetrix())
    seen = []

    async def body(ctx, calls):
        seen.append(await calls.tool("noetrix.search", S))
        return StepResult("succeeded", outputs=())
    ctx = e.rig.ctx()
    await runtime.run_step(ctx, e.rig.deps(Fake(), knowledge=Runner(body)))
    n = len(e.fake.requests)
    await runtime.run_step(ctx.redrive(), e.rig.deps(Fake(), knowledge=Runner(body)))
    assert seen[1] == seen[0] and len(e.fake.requests) == n


async def test_without_a_date_header_retrieved_at_is_an_aware_iso_datetime(env):
    e = env(FakeNoetrix(date=None))
    (r,) = await drive(e, ("noetrix.search", S))
    assert datetime.fromisoformat(r["data"]["retrieved_at"]).tzinfo is not None


async def test_a_query_holding_a_secret_is_blocked_before_any_request(env):
    q = "how to use Bearer abcdefghijklmnopqrstuv here"
    assert scrub_text(q) != q
    e = env(FakeNoetrix())
    (r,) = await drive(e, ("noetrix.search", {"q": q}))
    assert r["status"] == "error" and r["text"].startswith("query_blocked") and e.fake.requests == []


async def test_a_redacted_run_passes_a_clean_query(env):
    e = env(FakeNoetrix(), data_policy="redacted")
    (r,) = await drive(e, ("noetrix.search", S))
    assert r["status"] == "ok"


async def test_the_token_reaches_only_the_authorization_header(env, monkeypatch):
    monkeypatch.setenv("DSA_TEST_NOETRIX_TOKEN", TOKEN)
    e = env(FakeNoetrix(), api_key_env="DSA_TEST_NOETRIX_TOKEN")
    out = await drive(e, ("noetrix.search", S), ("noetrix.evidence_pack", PACK))
    assert TOKEN not in json.dumps(out) + json.dumps(e.events) + json.dumps([b for _, _, b, _, _ in e.fake.requests])
    assert {h["authorization"] for _, _, _, h, _ in e.fake.requests} == {f"Bearer {TOKEN}"}


async def test_under_local_only_each_tool_is_refused_before_any_request(env):
    e = env(FakeNoetrix(), data_policy="local_only")
    out = await drive(e, ("noetrix.search", S), ("noetrix.evidence_pack", PACK), ("noetrix.chunk", {"id": "c1"}))
    assert [(r["status"], r["code"]) for r in out] == [("refused", "local_only")] * 3 and e.fake.requests == []


def test_register_adds_only_the_missing_names_and_setup_binds_the_gates_ground(monkeypatch):
    table = dict(tools._IMPLS)
    monkeypatch.setattr(tools, "_IMPLS", table)
    mine = tools.ToolImpl("noetrix.chunk", ChunkArgs, None)  # type: ignore[arg-type]
    table["noetrix.chunk"] = mine
    noetrix.register(gate=NoetrixGate(), pool=None)
    assert table["noetrix.chunk"] is mine and table["noetrix.search"].hooks is not None and "noetrix.evidence_pack" in table
    for name in noetrix.TOOLS:
        table.pop(name)

    @dataclasses.dataclass(frozen=True)
    class Deps:
        ground: object = None
        knowledge: object = None
        question_timeout_s: int = 14400
    out = knowledge.setup(Deps(), pool=None)
    assert isinstance(out.ground.__self__, NoetrixGate) and set(noetrix.TOOLS) <= set(table)


async def test_settings_come_from_core_settings_and_a_missing_row_is_a_lookup_error():
    pool = FakePool(SETTINGS)
    assert await noetrix.noetrix_settings(pool) == ("noetrix", VAULT) and "knowledge.noetrix" in str(pool.sql)
    with pytest.raises(LookupError, match="not seeded"):
        await noetrix.noetrix_settings(FakePool(None))


# --- the query guard (section 10.3) ---------------------------------------------------------------------------------------


def test_the_guard_limits_length_refuses_secrets_everywhere_and_flagged_names_only_when_redacted():
    ok = "a" * 400
    assert query_guard(ok, data_policy="cloud_ok", flagged=()) == ok
    r = query_guard(ok + "a", data_policy="cloud_ok", flagged=())
    assert isinstance(r, Refusal) and r.code == "query_blocked"
    url = "https://x.example/" + "a" * 2030
    assert query_guard(url, data_policy="cloud_ok", flagged=(), limit=2048) == url
    secret = "Bearer abcdefghijklmnopqrstuv"
    for policy in ("cloud_ok", "redacted", "local_only"):
        assert isinstance(query_guard(secret, data_policy=policy, flagged=()), Refusal)
    assert isinstance(query_guard("Median TENURE?", data_policy="redacted", flagged={"tenure"}), Refusal)
    assert query_guard("Median TENURE?", data_policy="cloud_ok", flagged={"tenure"}) == "Median TENURE?"


# --- Noetrix 0.34 chunk shape: metadata nested, no provenance (the hit carries it) ----------------------------------------

_TEXT = "The two-sample t test compares the means of two independent groups."
_REAL_034_CHUNK = {"id": "c1", "kind": "chunk", "text": _TEXT,
                   "metadata": {"chapter": "Two-sample t test", "heading": "Two-sample t test", "file_type": "pdf",
                                "source_file": "Stats.pdf", "page_start": 115, "page_end": 116, "vault_path": "V"}}


async def _shaped(chunk):
    return (await gate_for(FakeNoetrix(chunks={"c1": chunk})).chunk(**KW, chunk_id="c1")).data


async def test_a_034_chunk_reply_maps_its_metadata_source_file_heading_and_pages():
    d = await _shaped(_REAL_034_CHUNK)
    assert (d["source_file"], d["heading"], d["pages"], d["provenance"]) == ("Stats.pdf", "Two-sample t test", [115, 116], None)
    one = await _shaped({**_REAL_034_CHUNK, "metadata": {"page_start": 7, "page_end": 7}})
    assert one["pages"] == [7] and one["source_file"] is None


@pytest.mark.parametrize("hit_provenance, verified", [("source", True), ("authored", True), ("generated", False), (None, False)])
async def test_a_034_chunk_without_provenance_is_verified_by_the_hits_provenance(hit_provenance, verified):
    chunk = await _shaped(_REAL_034_CHUNK)
    hit = {"lookup_available": True, "provenance": hit_provenance}
    assert noetrix.chunk_verified(hit, "compares the means of two independent groups.", chunk) is verified


async def test_the_chunks_own_provenance_wins_over_the_hits():
    chunk = await _shaped({**_REAL_034_CHUNK, "provenance": "authored"})
    assert noetrix.chunk_verified({"lookup_available": True, "provenance": "generated"}, "compares the means", chunk) is True
    chunk = await _shaped({**_REAL_034_CHUNK, "provenance": "generated"})
    assert noetrix.chunk_verified({"lookup_available": True, "provenance": "source"}, "compares the means", chunk) is False


def test_a_hit_cut_inside_a_word_still_verifies_against_its_chunk():
    """L-168, live demo (d): Noetrix cut the Dalgaard hit at 700 chars inside "calculate"; the partial word failed the check."""
    full = ("There are two ways of calculating the SEDM. An alternative procedure due to Welch is to calculate the SEMs "
            "from the separate group standard deviations.")
    cut = full[:full.index("calculate the SEMs") + 2] + "\u2026"          # "... due to Welch is to ca\u2026"
    chunk = {"text": full, "provenance": "source"}
    assert noetrix.chunk_verified({"lookup_available": True}, cut, chunk) is False     # what the item held before
    assert noetrix.hit_quote(cut).endswith("Welch is to \u2026")
    assert noetrix.chunk_verified({"lookup_available": True}, noetrix.hit_quote(cut), chunk) is True
    assert noetrix.hit_quote(full) == full and noetrix.hit_quote("") is None
