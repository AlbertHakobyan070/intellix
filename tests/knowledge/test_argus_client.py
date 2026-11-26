"""M6-5 part 1: the ARGUS client, relay mode and the importer (docs/contracts/M6.md section 7, M6-D18 to D22, 19.5, 19.9).

Hermetic: the fake ARGUS console API over httpx.MockTransport (tests/knowledge/fake_argus.py), a fake clock, the M3b rig for the
tool level, and golden evidence.json fixtures built with ARGUS 44f7076's own ``Evidence`` model. Not here (part 2): the relayed
``argus_plan`` gate. Not here (M6-1): the knowledge program's fallback chain and its step status.
"""
from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import json
import logging
import os
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from ds_agents.budget.reservation import quantity
from ds_agents.engine.program import StepResult
from ds_agents.knowledge import argus_client, evidence
from ds_agents.knowledge.argus_client import (
    ArgusCallError,
    ArgusLink,
    ImportContext,
    ResearchArgs,
    argus_judged,
    external_ref,
    import_evidence,
    imported,
    relay_import,
)
from ds_agents.plan.canonical import digest
from ds_agents.plan.ir import Budget
from ds_agents.tools import registry as tools
from tests.engine.test_runtime import Fake, mk_step
from tests.knowledge.fake_argus import DONE, SETTINGS, TOKEN, URL, FakeArgus, FakePool
from tests.knowledge.test_seam import EVIDENCE, KEY, RUN, SID, Runner, make  # noqa: F401  (`make` is the rig fixture)

FIXTURES = Path(__file__).parent / "fixtures"
AT = "2026-11-20T10:00:00+00:00"
CTX = ImportContext(run_id=RUN, step_id=SID, sub_question="argus_q", topic="mixed models for grouped data")
TOPIC = {"topic": "mixed models for grouped data"}
CONNECT = httpx.ConnectError("refused")
ENGINE_FIELDS = {"engines_profile", "overrides", "active_profile", "tiers", "roles", "transcriber", "origin"}
ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def _skills_root(monkeypatch):
    """The credibility table is read from this checkout's skills (as test_credibility.py does), never the host's."""
    from ds_agents.knowledge import credibility
    monkeypatch.setenv("DSA_PATHS_VIEW", "container")
    monkeypatch.setenv("DS_AGENTS_HOME", str(ROOT))
    credibility._authority_table.cache_clear()
    yield
    credibility._authority_table.cache_clear()


def fixture(name: str) -> dict:
    return json.loads((FIXTURES / f"argus_evidence_{name}.json").read_text(encoding="utf-8"))


def by_id(bundle):
    return {i.id: i for i in bundle.items}


# --- 7.6: argus_judged and the import -----------------------------------------------------------------------------------------


@pytest.mark.parametrize("panel, n, judged", [
    ({"judge_verdicts": {"grounding": "pass"}, "judged": 3, "total": 3}, 3, True),
    ({"judge_verdicts": {"grounding": "revise"}, "judged": 1, "total": 1}, 1, True),
    ({"judge_verdicts": {"grounding": "off"}, "judged": 0, "total": 0}, 1, False),
    ({"judge_verdicts": {"grounding": "unjudged"}, "judged": 0, "total": 2}, 2, False),
    ({"judge_verdicts": {"grounding": "pass"}, "judged": 1, "total": 2}, 2, False),
    ({"judge_verdicts": {"grounding": "pass"}, "judged": 0, "total": 0}, 1, False),
    ({"judge_verdicts": {"grounding": "pass"}, "judged": 2, "total": 2}, 0, False),
    ({}, 1, False),
])
def test_argus_judged_lifts_the_cap_only_on_positive_evidence_that_every_finding_was_judged(panel, n, judged):
    assert argus_judged(panel, n) is judged


def test_the_import_maps_a_kept_a_cut_a_flagged_and_an_unlocated_finding():
    out = imported(fixture("mapping"), retrieved_at=AT, context=CTX)
    b = out.bundle
    assert [(i.id, i.locator["source_id"], i.quote) for i in b.items] == [
        ("ar001", 1, "the median is robust to outliers"),          # note claims of source 1, in claim order; the unverified
        ("ar002", 1, "a dataset may have several modes"),          # claim between them is not imported
        ("ar003", 5, "random intercepts are usually enough")]
    # source 2 only a cut finding cites, 3 only a flagged one, 4 only an unlocated one: no item; 6 is javascript:; 7 unverified
    assert {i.locator["source_id"] for i in b.items} == {1, 5}
    i1, _, i3 = b.items
    assert i1.model_dump(mode="json")["locator"] == {"argus_run_id": "a1b2c3d4", "finding_ids": ["f0"], "source_id": 1,
                          "url": "https://docs.python.org/3/library/statistics.html",
                          "canonical_url": "https://docs.python.org/3/library/statistics.html", "title": "statistics",
                          "published": "2025-03-01"}
    assert list(i3.locator["finding_ids"]) == ["f0", "f4"] and i3.locator["published"] is None
    assert all(i.source_kind == "argus_finding" and i.provenance == "web" and i.quote_verified and evidence.citable(i)
               for i in b.items)
    assert i1.content_sha256 == digest(["Median is robust.", "the median is robust to outliers"])
    assert all(i.retrieved_at.isoformat() == AT for i in b.items)
    assert out.dropped == {"argus_degraded": 2, "findings_without_quote": 1, "source_url_refused": 1}
    assert b.warnings == ("argus_degraded", "coverage_unjudged", "source_url_refused")
    assert (b.route, b.coverage, b.confidence, b.kind) == ("argus", "partial", "medium", "literature")
    assert b.cost == {"argus_runs": 1.0, "argus_usd": 0.042} and b.id == evidence.bundle_id(RUN, SID, "argus_q")
    assert [(d.sub_question, d.route, d.attempt_index) for d in b.routes_tried] == [("argus_q", "argus", 0)]


def test_credibility_uses_the_source_score_corroboration_across_domains_and_the_host_class():
    b = import_evidence(fixture("mapping"), retrieved_at=AT, context=CTX)
    i1, _, i3 = b.items
    assert (i1.credibility.base, i1.credibility.corroboration, i1.credibility.cap) == (pytest.approx(0.72), 1.1, None)
    assert i1.credibility.score == pytest.approx(0.792) and i1.flags == ()
    assert i3.authority == "forum"                               # forum.posit.co: the host label, not the domain (L1)
    assert i3.credibility.base == pytest.approx(0.4)


def test_a_current_fact_import_ages_its_items_and_flags_an_undated_source():
    b = import_evidence(fixture("mapping"), retrieved_at=AT, context=dataclasses.replace(CTX, kind="current_fact"))
    i1, _, i3 = b.items
    assert (i1.credibility.freshness, i1.flags) == (0.8, ("stale",))
    assert (i3.credibility.freshness, i3.flags) == (0.6, ("undated",))


def test_golden_the_panel_off_caps_every_item_at_half_flags_it_unjudged_and_names_argus_unjudged():
    b = import_evidence(fixture("panel_off"), retrieved_at=AT, context=CTX)
    (item,) = b.items
    assert (item.credibility.base, item.credibility.cap, item.credibility.score) == (pytest.approx(0.72), 0.5, 0.5)
    assert item.flags == ("unjudged",) and "argus_unjudged" in b.warnings
    assert b.confidence == "low" and b.cost == {"argus_runs": 1.0}          # a null exa_usd: no argus_usd in the bundle's cost


def test_golden_a_finding_whose_claim_differs_from_its_sources_verified_note_claim_gives_one_citable_item_with_the_notes_quote():
    doc = fixture("claim_differs")
    assert doc["findings"][0]["claim"] != doc["notes"][0]["claims"][0]["text"]
    (item,) = import_evidence(doc, retrieved_at=AT, context=CTX).items
    assert item.quote == "partial pooling shrinks the group estimates toward the grand mean"
    assert evidence.citable(item)


def test_a_document_that_is_not_schema_1_fails_with_argus_evidence_schema():
    for bad in ({**fixture("panel_off"), "schema": 2}, {k: v for k, v in fixture("panel_off").items() if k != "schema"},
                {"schema": 1}, []):
        with pytest.raises(ArgusCallError) as e:
            import_evidence(bad, retrieved_at=AT, context=CTX)
        assert e.value.code == "argus_evidence_schema"


def test_more_than_max_items_keeps_the_first_in_source_order_and_names_items_truncated():
    doc = fixture("claim_differs")
    claim = doc["notes"][0]["claims"][0]
    doc["notes"][0]["claims"] = [{**claim, "quote": f"{claim['quote']} {n}"} for n in range(evidence.MAX_ITEMS + 3)]
    out = imported(doc, retrieved_at=AT, context=CTX)
    assert len(out.bundle.items) == evidence.MAX_ITEMS and out.bundle.items[-1].id == "ar020"
    assert "items_truncated" in out.bundle.warnings and out.dropped["items_truncated"] == 3


def test_external_ref_has_no_attempt_so_attempts_share_it_and_two_steps_differ():
    args = ResearchArgs(**TOPIC).model_dump(mode="json")
    ref = external_ref(RUN, KEY, args)
    assert ref == digest([RUN, KEY, "argus.research", args]) and len(ref) == 64
    assert external_ref(RUN, "6" * 64, args) != ref and external_ref(RUN, KEY, {**args, "recency": "y"}) != ref


@pytest.mark.parametrize("extra", [{"length": "long"}, {"depth": "deep"}, {"overrides": {}}, {"engines_profile": "x"}])
def test_the_tool_arguments_refuse_length_depth_overrides_and_engine_fields(extra):
    with pytest.raises(ValueError):
        ResearchArgs(**TOPIC, **extra)


# --- relay mode (7.8) ---------------------------------------------------------------------------------------------------------


def put(path: Path, doc: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc), encoding="utf-8")
    return path


def test_relay_import_finds_the_file_by_run_id_two_levels_deep_and_marks_the_bundle(tmp_path):
    root = tmp_path / "reports"
    put(root / "other" / "evidence.json", fixture("mapping"))
    put(root / "2026" / "e5f6" / "evidence.json", fixture("panel_off"))
    put(root / "junk" / "evidence.json", {"not": "argus"})
    b = relay_import("e5f6a7b8", retrieved_at=AT, context=CTX, root=root)
    assert b is not None and "argus_relay_mode" in b.warnings and b.cost == {}
    assert b.items[0].locator["argus_run_id"] == "e5f6a7b8"
    assert relay_import("nope", retrieved_at=AT, context=CTX, root=root) is None


def test_relay_import_never_reads_above_the_root_nor_deeper_than_two_levels(tmp_path):
    root = tmp_path / "reports"
    root.mkdir()
    put(tmp_path / "evidence.json", fixture("panel_off"))                       # above the root
    put(root / "a" / "b" / "c" / "evidence.json", fixture("panel_off"))         # three levels deep
    assert relay_import("e5f6a7b8", retrieved_at=AT, context=CTX, root=root) is None


def test_relay_import_does_not_follow_a_link_out_of_the_root(tmp_path):
    outside = put(tmp_path / "outside" / "x" / "evidence.json", fixture("panel_off")).parent.parent
    root = tmp_path / "reports"
    root.mkdir()
    try:
        os.symlink(outside, root / "link", target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("this platform account cannot create a directory symlink")
    assert relay_import("e5f6a7b8", retrieved_at=AT, context=CTX, root=root) is None


def test_two_files_with_the_run_id_are_ambiguous_and_an_unset_root_is_argus_off(tmp_path, monkeypatch):
    root = tmp_path / "reports"
    put(root / "a" / "evidence.json", fixture("panel_off"))
    put(root / "b" / "evidence.json", fixture("panel_off"))
    with pytest.raises(ArgusCallError) as e:
        relay_import("e5f6a7b8", retrieved_at=AT, context=CTX, root=root)
    assert e.value.code == "argus_relay_ambiguous"
    monkeypatch.delenv("ARGUS_REPORTS_ROOT", raising=False)
    with pytest.raises(ArgusCallError) as e:
        relay_import("e5f6a7b8", retrieved_at=AT, context=CTX)
    assert e.value.code == "argus_off"


# --- the tool over the rig ----------------------------------------------------------------------------------------------------


class Clock:
    def __init__(self) -> None:
        self.t, self.slept, self.cancel_at = 1000.0, [], None

    def __call__(self) -> float:
        return self.t

    async def sleep(self, s: float) -> None:
        self.slept.append(s)
        if self.cancel_at is not None and len(self.slept) >= self.cancel_at:
            raise asyncio.CancelledError
        self.t += s
        await asyncio.sleep(0)


GRANT = (("argus.research", "L2"),)


@pytest.fixture
def env(make, monkeypatch, tmp_path):  # noqa: F811
    def build(fake, *, data_policy="cloud_ok", settings=SETTINGS, decided_by="owner:42", eta_s=None, token=TOKEN, root=False,
              wall_s=600):
        monkeypatch.setattr(tools, "_IMPLS", {k: v for k, v in tools._IMPLS.items() if k != "argus.research"})
        clock = Clock()
        link = ArgusLink(transport=fake.transport, sleep=clock.sleep, monotonic=clock)
        pool = FakePool(settings, decided_by=decided_by, eta_s=eta_s)
        argus_client.register(pool=pool, link=link)
        events = []

        async def record(conn, run, kind, *, actor, data=None, step_id=None, attempt=None, call_seq=None, level="info", **kw):
            assert actor == "system" and run == RUN and step_id == SID and call_seq is not None
            events.append((kind, dict(data or {}), level, attempt))
        monkeypatch.setattr(argus_client, "append_event", record)
        monkeypatch.setenv("ARGUS_API_URL", URL)
        if token:
            monkeypatch.setenv("ARGUS_LINK_TOKEN", token)
        else:
            monkeypatch.delenv("ARGUS_LINK_TOKEN", raising=False)
        if root:
            monkeypatch.setenv("ARGUS_REPORTS_ROOT", str(tmp_path))
        else:
            monkeypatch.delenv("ARGUS_REPORTS_ROOT", raising=False)
        step = mk_step(id=SID, kind="knowledge", agent="researcher", outputs=(EVIDENCE,),
                       tools=tuple(tools_grant(n, lv) for n, lv in GRANT),
                       budget=Budget(usd=5.0, tokens=1_000_000, wall_s=wall_s, tool_calls=10))
        rig = make(step, data_policy=data_policy)

        def journal():                     # core.journal's ok rows, their bodies in the CAS as the substrate stores them
            ok = [row.response for row in rig.sub.journal.values() if row.status == "ok"]
            return [(hashlib.sha256(body).hexdigest(),) for body in ok if rig.blobs.blobs.setdefault(
                hashlib.sha256(body).hexdigest(), body)]
        pool.journal = journal
        pool.attempt_status = lambda ref: rig.sub._attempts[ref].status
        reserved_at = []
        original = rig.ledger.reserve

        async def spy(conn, **kw):
            if "argus_runs" in kw["estimate"]:
                reserved_at.append(len(fake.requests))
            return await original(conn, **kw)
        rig.ledger.reserve = spy
        return SimpleNamespace(rig=rig, link=link, events=events, fake=fake, clock=clock, pool=pool, reserved_at=reserved_at)
    return build


def tools_grant(name, level):
    from ds_agents.plan.ir import ToolGrant
    return ToolGrant(name=name, level=level)


async def drive(e, *script, attempt=1):
    out = []

    async def body(ctx, calls):
        for args in script:
            out.append(await calls.tool("argus.research", args))
        return StepResult("succeeded", outputs=())
    ctx = e.rig.ctx(attempt=attempt)
    result = await e.rig.go(Fake(), ctx=ctx, knowledge=Runner(body))
    await e.rig.sub.cancel_step(ctx.substrate_ref, "ended")      # the attempt's end, so a later attempt may start
    return result, out


def ledger(e, what):
    """The argus kinds' rows (the runtime's own tool_calls rows aside); for ``release``, the releases of argus reservations."""
    log = e.rig.ledger.kinds
    keys = {(kw["call_key"], kw["issue"]) for kw in log("reserve") if "argus_runs" in kw["estimate"]}
    if what == "release":
        return [kw for kw in log("release") if (kw["call_key"], kw["issue"]) in keys]
    field = "estimate" if what == "reserve" else "actual"
    return [kw[field] for kw in log(what) if "argus_runs" in kw[field]]


def kinds(e, kind):
    return [data for k, data, *_ in e.events if k == kind]


async def test_start_follow_and_import_store_both_files_and_return_the_frozen_shape(env):
    e = env(FakeArgus(evidence=fixture("mapping")))
    result, (r,) = await drive(e, TOPIC)
    assert result.status == "succeeded" and r["status"] == "ok"
    d = r["data"]
    assert set(d) == {"tool", "mode", "argus_run_id", "status", "bundle_sha256", "report_sha256", "evidence_sha256", "exa_usd",
                      "degraded", "warnings", "retrieved_at", "source_urls"}
    assert (d["tool"], d["mode"], d["status"], d["argus_run_id"]) == ("argus.research", "service", "done", "a1b2c3d4")
    assert (d["exa_usd"], d["degraded"], d["retrieved_at"]) == (0.042, True, AT)
    blobs = e.rig.blobs.blobs
    bundle = evidence.EvidenceBundle.model_validate_json(blobs[d["bundle_sha256"]])
    assert evidence.bundle_sha256(bundle) == d["bundle_sha256"] and [i.id for i in bundle.items] == ["ar001", "ar002", "ar003"]
    assert json.loads(blobs[d["evidence_sha256"]]) == fixture("mapping") and blobs[d["report_sha256"]].startswith(b"<html>")
    assert d["warnings"] == list(bundle.warnings)
    assert d["source_urls"] == ["https://docs.python.org/3/library/statistics.html", "https://forum.posit.co/t/mixed-models/123"]
    assert e.fake.paths() == ["/api/runs", "/api/runs/a1b2c3d4", "/api/runs/a1b2c3d4/events?after=0", "/api/runs/a1b2c3d4",
                              "/api/runs/a1b2c3d4/events?after=1", "/api/runs/a1b2c3d4/evidence",
                              "/api/runs/a1b2c3d4/report?format=html"]
    (added,) = kinds(e, "knowledge.evidence_added")
    assert added == {"bundle_id": bundle.id, "bundle_sha256": d["bundle_sha256"],
                     "sub_question": bundle.routes_tried[0].sub_question, "route": "argus", "coverage": "partial",
                     "confidence": "medium", "items": 3, "citable": 3, "warnings": list(bundle.warnings),
                     "dropped": {"argus_degraded": 2, "findings_without_quote": 1, "source_url_refused": 1}}
    assert [(p["stage"], p["status"]) for p in kinds(e, "knowledge.argus_progress")] == [("research", "running"),
                                                                                       ("report_builder", "done")]


async def test_argus_usd_is_reserved_before_the_start_and_committed_from_exa_usd(env):
    e = env(FakeArgus(evidence=fixture("mapping")))
    await drive(e, TOPIC)
    assert e.reserved_at == [0] and ledger(e, "reserve") == [{"argus_runs": 1, "argus_usd": 1.0}]
    assert ledger(e, "commit") == [{"argus_runs": 1, "argus_usd": 0.042}]
    e2 = env(FakeArgus(evidence=fixture("panel_off"), states=[{"status": "done", "stage": "report_builder"}]))
    _, (r,) = await drive(e2, TOPIC)
    assert r["data"]["exa_usd"] is None and ledger(e2, "commit") == [{"argus_runs": 1, "argus_usd": 1.0}]


async def test_the_start_body_holds_the_settings_knobs_and_flags_and_no_engines_field(env, monkeypatch):
    e = env(FakeArgus(evidence=fixture("mapping")))
    await drive(e, TOPIC, {**TOPIC, "recency": "y"})
    first, second = e.fake.starts()
    assert first == {"topic": TOPIC["topic"], "length": "medium", "depth": "standard", "notify_chat": False,
                     "external_ref": external_ref(RUN, KEY, ResearchArgs(**TOPIC).model_dump(mode="json")),
                     "auto_approve_plan": True, "auto_send_report": True}
    assert second["recency"] == "y" and second["external_ref"] != first["external_ref"]
    assert all(not (set(b) & ENGINE_FIELDS) for b in e.fake.starts())


async def test_a_t2_run_never_asks_above_standard_depth_and_a_t3_run_may(env):
    deep = {**SETTINGS, "by_tier": {"T2": {"length": "long", "depth": "deep"}, "T3": {"length": "long", "depth": "deep"}}}
    e = env(FakeArgus(evidence=fixture("mapping")), settings=deep)
    await drive(e, TOPIC)
    assert (e.fake.starts()[0]["length"], e.fake.starts()[0]["depth"]) == ("long", "standard")
    e3 = env(FakeArgus(evidence=fixture("mapping")), settings=deep)
    e3.rig.run = dataclasses.replace(e3.rig.run, tier="T3")
    await drive(e3, TOPIC)
    assert e3.fake.starts()[0]["depth"] == "deep"


@pytest.mark.parametrize("decided_by, auto", [("owner:42", True), ("auto:policy", False), ("timeout", False), (None, False)])
async def test_auto_approve_plan_is_true_only_under_an_owner_decided_plan_gate(env, decided_by, auto):
    e = env(FakeArgus(evidence=fixture("mapping")), decided_by=decided_by)
    await drive(e, TOPIC)
    assert e.fake.starts()[0]["auto_approve_plan"] is auto


async def test_a_run_resting_at_its_plan_gate_is_cancelled_and_named_until_the_relayed_gate_exists(env):
    e = env(FakeArgus(evidence=fixture("mapping"), states=[{"status": "awaiting_plan", "stage": "plan", "awaiting": "plan"}]),
            decided_by="auto:policy")
    _, (r,) = await drive(e, TOPIC)
    assert r["status"] == "error" and r["text"].startswith("argus_failed") and "argus_plan" in r["text"]
    assert e.fake.cancelled == ["a1b2c3d4"]


async def test_the_tool_arguments_refuse_length_depth_and_overrides_before_any_request(env):
    e = env(FakeArgus(evidence=fixture("mapping")))
    _, out = await drive(e, {**TOPIC, "length": "long"}, {**TOPIC, "depth": "deep"}, {**TOPIC, "overrides": {"x": 1}})
    assert [(r["status"], r["code"]) for r in out] == [("refused", "bad_args")] * 3 and e.fake.requests == []


async def test_a_topic_holding_a_secret_is_query_blocked_before_any_request(env):
    e = env(FakeArgus(evidence=fixture("mapping")))
    _, (r,) = await drive(e, {"topic": "compare Bearer abcdefghijklmnopqrstuv tokens"})
    assert r["status"] == "error" and r["text"].startswith("query_blocked") and e.fake.requests == []
    assert ledger(e, "commit") == []


async def test_after_a_transient_follow_error_attempt_2_attaches_to_the_same_run_and_imports_it(env):
    e = env(FakeArgus(evidence=fixture("mapping"), fail={"run": [CONNECT]}))
    first, out = await drive(e, TOPIC)
    assert first.status == "failed" and first.error.failure == "transient" and "argus_follow_lost" in first.error.message
    assert out == []                                                              # the attempt ended inside the call
    assert ledger(e, "commit") == []                                              # attempt 1 charges nothing
    second, (r2,) = await drive(e, TOPIC, attempt=2)
    assert second.status == "succeeded" and r2["data"]["status"] == "done" and r2["data"]["argus_run_id"] == "a1b2c3d4"
    s1, s2 = e.fake.starts()
    assert s1["external_ref"] == s2["external_ref"] and e.fake.started == 1
    assert ledger(e, "commit") == [{"argus_runs": 1, "argus_usd": 0.042}]


async def test_busy_waits_with_queued_progress_every_30_s_and_times_out_into_the_fallback(env):
    e = env(FakeArgus(evidence=fixture("mapping"), busy=-1), settings={**SETTINGS, "wait_busy_s": 60}, eta_s=420.0)
    _, (r,) = await drive(e, TOPIC)
    assert r["status"] == "error" and r["text"].startswith("argus_busy_timeout")
    assert len(e.fake.starts()) == 3 and e.clock.slept == [30.0, 30.0] and e.fake.cancelled == []
    queued = kinds(e, "knowledge.argus_progress")
    assert [(q["stage"], q["eta_s"], q["argus_run_id"]) for q in queued] == [("queued", 420.0, None)] * 2
    assert ledger(e, "commit") == []


async def test_busy_with_no_completed_call_has_a_null_eta(env):
    e = env(FakeArgus(evidence=fixture("mapping"), busy=1))
    _, (r,) = await drive(e, TOPIC)
    assert r["data"]["status"] == "done" and [q["eta_s"] for q in kinds(e, "knowledge.argus_progress")][0] is None


async def test_connection_refused_opens_the_breaker_once_and_a_second_call_sends_nothing_until_it_half_opens(env):
    fake = FakeArgus(evidence=fixture("mapping"), fail={"start": [CONNECT]})
    e = env(fake)
    _, (r1, r2) = await drive(e, TOPIC, {"topic": "another topic here"})
    assert r1["text"].startswith("argus_down") and r2["text"].startswith("argus_down") and len(fake.starts()) == 1
    assert kinds(e, "service.degraded") == [{"service": "argus", "reason": "argus_down"}]
    assert ledger(e, "commit") == []
    e.clock.t += 61
    _, (r3,) = await drive(e, {"topic": "a third topic"}, attempt=2)
    assert r3["data"]["status"] == "done" and kinds(e, "service.recovered") == [{"service": "argus", "reason": "argus_down"}]


async def test_a_bus_that_restarts_its_seq_appends_events_reset_and_the_run_record_still_finishes(env):
    states = [{"status": "running", "stage": "research"}] * 3 + [{"status": "done", "stage": "report_builder", "exa_usd": 0.042}]
    e = env(FakeArgus(evidence=fixture("mapping"), states=states, restart_after=2))
    _, (r,) = await drive(e, TOPIC)
    assert r["data"]["status"] == "done"
    stages = [p["stage"] for p in kinds(e, "knowledge.argus_progress")]
    assert stages.count("events_reset") == 1 and stages[-1] == "report_builder"


async def test_events_are_best_effort_and_a_failed_events_read_does_not_fail_the_call(env):
    e = env(FakeArgus(evidence=fixture("mapping"), fail={"events": [CONNECT, CONNECT]}))
    _, (r,) = await drive(e, TOPIC)
    assert r["data"]["status"] == "done"


async def test_paused_quota_waits_up_to_the_wall_budget_then_cancels_the_argus_run(env):
    e = env(FakeArgus(evidence=fixture("mapping"), states=[{"status": "paused", "stage": "compose"}]), wall_s=9)
    _, (r,) = await drive(e, TOPIC)
    assert r["text"].startswith("argus_quota") and e.fake.cancelled == ["a1b2c3d4"] and e.clock.slept == [3.0] * 3
    assert ledger(e, "commit") == [{"argus_runs": 1, "argus_usd": 1.0}]          # the run started: no exa_usd, the reservation


@pytest.mark.parametrize("status", ["error", "cancelled"])
async def test_a_run_that_ends_failed_or_cancelled_in_argus_is_argus_failed(env, status):
    e = env(FakeArgus(evidence=fixture("mapping"), states=[{"status": status, "stage": "research", "exa_usd": 0.01}]))
    _, (r,) = await drive(e, TOPIC)
    assert r["text"].startswith("argus_failed") and ledger(e, "commit") == [{"argus_runs": 1, "argus_usd": 0.01}]


async def test_an_evidence_file_that_is_not_schema_1_fails_the_call_and_the_spent_run_is_charged(env):
    e = env(FakeArgus(evidence={**fixture("mapping"), "schema": 2}))
    _, (r,) = await drive(e, TOPIC)
    assert r["text"].startswith("argus_evidence_schema") and ledger(e, "commit") == [{"argus_runs": 1, "argus_usd": 0.042}]


async def test_a_ds_cancel_while_following_posts_the_argus_cancel():
    fake = FakeArgus(evidence=fixture("mapping"), states=[{"status": "running", "stage": "research"}])
    clock = Clock()
    clock.cancel_at = 3
    link = ArgusLink(transport=fake.transport, sleep=clock.sleep, monotonic=clock, env={"ARGUS_LINK_TOKEN": TOKEN,
                                                                                      "ARGUS_API_URL": URL})

    async def emit(data):
        pass

    async def eta():
        return None
    async def ds_cancel():
        return True
    with pytest.raises(asyncio.CancelledError):
        await link.research(body={"topic": "t"}, wait_busy_s=60, wall_s=600, emit=emit, eta=eta, cancelled=ds_cancel)
    assert fake.cancelled == ["a1b2c3d4"]


@pytest.mark.parametrize("token, root", [(TOKEN, False), (None, False), (None, True), (TOKEN, True)])
async def test_under_redacted_the_fake_receives_no_request_in_any_mode(env, token, root):
    e = env(FakeArgus(evidence=fixture("mapping"), token=TOKEN if token else ""), data_policy="redacted", token=token, root=root)
    _, (r,) = await drive(e, TOPIC)
    assert r["status"] == "error" and r["text"].startswith("argus_refused_policy") and e.fake.requests == []
    assert ledger(e, "reserve") == []


async def test_local_only_sends_nothing(env):
    e = env(FakeArgus(evidence=fixture("mapping")), data_policy="local_only")
    _, (r,) = await drive(e, TOPIC)
    assert r["status"] == "refused" and e.fake.requests == [] and ledger(e, "reserve") == []


async def test_a_401_with_the_reports_root_set_selects_relay_mode(env):
    e = env(FakeArgus(evidence=fixture("mapping"), token=""), root=True)              # A1 not landed: every Bearer is 401
    _, (r,) = await drive(e, TOPIC)
    d = r["data"]
    assert (d["mode"], d["status"], d["bundle_sha256"], d["warnings"]) == ("relay", "relay", None, ["argus_relay_mode"])
    assert [p["stage"] for p in kinds(e, "knowledge.argus_progress")] == ["relay"]
    assert len(e.fake.starts()) == 1 and ledger(e, "commit") == []


async def test_without_a_token_relay_needs_the_root_and_sends_no_request(env):
    e = env(FakeArgus(evidence=fixture("mapping")), token=None, root=True)
    _, (r,) = await drive(e, TOPIC)
    assert r["data"]["mode"] == "relay" and e.fake.requests == []
    e2 = env(FakeArgus(evidence=fixture("mapping")), token=None)
    _, (r2,) = await drive(e2, TOPIC)
    assert r2["text"].startswith("argus_off") and e2.fake.requests == []


async def test_a_401_without_the_reports_root_is_argus_off(env):
    e = env(FakeArgus(evidence=fixture("mapping"), token="another-token"))
    _, (r,) = await drive(e, TOPIC)
    assert r["text"].startswith("argus_off") and len(e.fake.starts()) == 1


async def test_the_off_setting_sends_nothing_and_reserves_nothing(env):
    e = env(FakeArgus(evidence=fixture("mapping")), settings={**SETTINGS, "mode": "off"})
    _, (r,) = await drive(e, TOPIC)
    assert r["text"].startswith("argus_off") and e.fake.requests == [] and ledger(e, "reserve") == []


async def test_the_token_is_only_in_the_authorization_header_never_in_a_body_an_event_the_journal_or_a_log(env, caplog):
    caplog.set_level(logging.DEBUG)
    e = env(FakeArgus(evidence=fixture("mapping"), fail={"start": [None], "run": [CONNECT]}))
    await drive(e, TOPIC)
    await drive(e, TOPIC, attempt=2)
    seen = json.dumps([b for _, _, b, _ in e.fake.requests]) + json.dumps(e.events) + caplog.text
    seen += json.dumps([dataclasses.asdict(row) for row in e.rig.sub.journal.values()], default=str)
    seen += json.dumps(e.rig.events, default=str) + repr(list(e.rig.blobs.blobs.values()))
    assert TOKEN not in seen
    assert {h["authorization"] for _, _, _, h in e.fake.requests} == {f"Bearer {TOKEN}"}


def test_register_adds_the_tool_once(monkeypatch):
    monkeypatch.setattr(tools, "_IMPLS", dict(tools._IMPLS))
    argus_client.register(pool=FakePool(SETTINGS))
    impl = tools.implementation("argus.research")
    argus_client.register(pool=FakePool(SETTINGS))
    assert impl is not None and tools.implementation("argus.research") is impl


# --- the w33 review and security findings -------------------------------------------------------------------------------------

LINK_ENV = {"ARGUS_LINK_TOKEN": TOKEN, "ARGUS_API_URL": URL}


async def _emit(data):
    pass


async def _eta():
    return None


def strict_ledger(e):
    """The rig ledger refuses what pg_ledger.commit refuses first (budget/reservation.py ``quantity``)."""
    original = e.rig.ledger.commit

    async def commit(conn, **kw):
        for v in kw["actual"].values():
            quantity(v)
        return await original(conn, **kw)
    e.rig.ledger.commit = commit


@pytest.mark.parametrize("exa", [-50, "abc", True, 1e20])
async def test_a_malformed_exa_usd_in_the_run_record_is_argus_failed_and_the_started_run_is_charged_its_reservation(env, exa):
    e = env(FakeArgus(evidence=fixture("mapping"), states=[{"status": "error", "stage": "research", "exa_usd": exa}]))
    strict_ledger(e)
    _, (r,) = await drive(e, TOPIC)
    assert r["text"].startswith("argus_failed") and ledger(e, "commit") == [{"argus_runs": 1, "argus_usd": 1.0}]


async def test_a_malformed_exa_usd_in_evidence_json_is_argus_evidence_schema_charged_from_the_run_record(env):
    doc = fixture("mapping")
    e = env(FakeArgus(evidence={**doc, "engines": {**doc["engines"], "exa_usd": -1}}))
    strict_ledger(e)
    _, (r,) = await drive(e, TOPIC)
    assert r["text"].startswith("argus_evidence_schema") and ledger(e, "commit") == [{"argus_runs": 1, "argus_usd": 0.042}]


class BadEvents(FakeArgus):
    def handler(self, request):
        answer = super().handler(request)
        if request.url.path.endswith("/events") and answer.status_code == 200:
            return httpx.Response(200, json={"events": [{"seq": "x"}], "last_seq": "abc"})
        return answer


async def test_a_malformed_events_body_only_leaves_the_cursor(env):
    e = env(BadEvents(evidence=fixture("mapping")))
    _, (r,) = await drive(e, TOPIC)
    assert r["data"]["status"] == "done" and e.fake.cancelled == []


class BadRun(FakeArgus):
    def __init__(self, raw: bytes, **kw) -> None:
        super().__init__(**kw)
        self.raw = raw

    def handler(self, request):
        answer = super().handler(request)
        if request.method == "GET" and request.url.path == "/api/runs/a1b2c3d4":
            return httpx.Response(200, content=self.raw, headers={"Content-Type": "application/json"})
        return answer


@pytest.mark.parametrize("raw", [b'{"run": ["x"]}', b'{"run": {"stage": "research"}}',
                                 b'{"run": {"status": "running", "awaiting": 3}}',
                                 b'{"run": {"status": "done", "exa_usd": NaN}}'])
async def test_a_malformed_run_record_cancels_the_argus_run_and_is_argus_failed_started(raw):
    fake = BadRun(raw, evidence=fixture("mapping"))
    link = ArgusLink(transport=fake.transport, sleep=Clock().sleep, monotonic=Clock(), env=LINK_ENV)
    with pytest.raises(ArgusCallError) as err:
        await link.research(body={"topic": "t"}, wait_busy_s=60, wall_s=600, emit=_emit, eta=_eta)
    assert (err.value.code, err.value.started, err.value.exa_usd) == ("argus_failed", True, None)
    assert fake.cancelled == ["a1b2c3d4"]


@pytest.mark.parametrize("rid", ["../../admin", "x/report?", "a?b", "x" * 65, ""])
async def test_a_start_answering_a_run_id_that_is_not_an_argus_id_sends_no_further_request(rid):
    seen = []

    def handler(request):
        seen.append(request.url.raw_path.decode())
        if request.url.raw_path == b"/api/runs":
            return httpx.Response(200, json={"outcome": "started", "run_id": rid})
        return httpx.Response(200, json={"run": {"status": "error"}})
    link = ArgusLink(transport=httpx.MockTransport(handler), sleep=Clock().sleep, monotonic=Clock(), env=LINK_ENV)
    with pytest.raises(ArgusCallError) as err:
        await link.research(body={"topic": "t"}, wait_busy_s=60, wall_s=600, emit=_emit, eta=_eta)
    assert (err.value.code, err.value.started) == ("argus_failed", True) and seen == ["/api/runs"]


@pytest.mark.parametrize("rid", ["x" * 65, "../a", ""])
def test_an_evidence_run_id_that_is_not_an_argus_id_is_argus_evidence_schema(rid):
    doc = fixture("panel_off")
    with pytest.raises(ArgusCallError) as e:
        import_evidence({**doc, "run": {**doc["run"], "run_id": rid}}, retrieved_at=AT, context=CTX)
    assert e.value.code == "argus_evidence_schema"


@pytest.mark.parametrize("v", ["true", 1, "yes", "on"])
def test_only_a_json_true_quote_verified_makes_an_item(v):
    doc = fixture("claim_differs")
    doc["notes"][0]["claims"][0]["quote_verified"] = v
    assert import_evidence(doc, retrieved_at=AT, context=CTX).items == ()


def test_a_blank_quote_is_never_an_item():
    doc = fixture("claim_differs")
    doc["notes"][0]["claims"][0]["quote"] = "   "
    assert import_evidence(doc, retrieved_at=AT, context=CTX).items == ()


class CancellingArgus(FakeArgus):
    """As ARGUS: a cancelled run reads ``cancelled`` afterwards, and its external_ref keeps answering ``existing``."""

    def handler(self, request):
        answer = super().handler(request)
        if request.url.path.endswith("/cancel"):
            self.states = [{"status": "cancelled", "stage": "research"}]
            for run in self.runs.values():
                run["i"] = 0
        return answer


async def test_a_worker_stop_leaves_the_argus_run_so_the_reissue_attaches_and_finishes_it():
    fake = CancellingArgus(evidence=fixture("mapping"), states=[{"status": "running", "stage": "research"}] * 3 + DONE[1:])
    clock = Clock()
    clock.cancel_at = 2
    body = {"topic": "t", "external_ref": "a" * 64}

    async def stopping():
        return False
    link = ArgusLink(transport=fake.transport, sleep=clock.sleep, monotonic=clock, env=LINK_ENV)
    with pytest.raises(asyncio.CancelledError):
        await link.research(body=body, wait_busy_s=60, wall_s=600, emit=_emit, eta=_eta, cancelled=stopping)
    assert fake.cancelled == []
    again = ArgusLink(transport=fake.transport, sleep=Clock().sleep, monotonic=Clock(), env=LINK_ENV)
    out = await again.research(body=body, wait_busy_s=60, wall_s=600, emit=_emit, eta=_eta, cancelled=stopping)
    assert (out.status, out.argus_run_id, fake.started) == ("done", "a1b2c3d4", 1)


async def test_an_attempt_read_that_fails_during_a_cancel_cancels_the_argus_run():
    fake = FakeArgus(evidence=fixture("mapping"), states=[{"status": "running", "stage": "research"}])
    clock = Clock()
    clock.cancel_at = 2

    async def broken():
        raise OSError("the database is gone")
    link = ArgusLink(transport=fake.transport, sleep=clock.sleep, monotonic=clock, env=LINK_ENV)
    with pytest.raises(asyncio.CancelledError):
        await link.research(body={"topic": "t"}, wait_busy_s=60, wall_s=600, emit=_emit, eta=_eta, cancelled=broken)
    assert fake.cancelled == ["a1b2c3d4"]


@pytest.mark.parametrize("ds_cancel, cancelled", [(True, ["a1b2c3d4"]), (False, [])])
async def test_the_tool_cancels_the_argus_run_only_when_its_attempt_row_is_cancelled(env, ds_cancel, cancelled):
    e = env(FakeArgus(evidence=fixture("mapping"), states=[{"status": "running", "stage": "research"}]))
    ctx = e.rig.ctx()

    async def sleep(s):                    # a DS cancel ends the attempt in the database first; a worker stop does not
        if ds_cancel:
            await e.rig.sub.cancel_step(ctx.substrate_ref, "owner")
        raise asyncio.CancelledError
    e.link.sleep = sleep

    async def body(c, calls):
        await calls.tool("argus.research", TOPIC)
        return StepResult("succeeded", outputs=())
    with pytest.raises(asyncio.CancelledError):
        await e.rig.go(Fake(), ctx=ctx, knowledge=Runner(body))
    assert e.fake.cancelled == cancelled
    assert [p for sql, p in e.pool.sql if "core.step_attempts" in sql] == [(ctx.substrate_ref,)]


async def test_an_owner_approved_run_seen_at_its_plan_gate_is_followed_on_not_cancelled(env):
    states = [{"status": "awaiting_plan", "stage": "plan", "awaiting": "plan"}, {"status": "running", "stage": "research"},
              DONE[1]]
    e = env(FakeArgus(evidence=fixture("mapping"), states=states), decided_by="owner:42")
    _, (r,) = await drive(e, TOPIC)
    assert e.fake.starts()[0]["auto_approve_plan"] is True
    assert r["data"]["status"] == "done" and e.fake.cancelled == []


async def test_one_argus_run_is_charged_once_across_the_calls_and_attempts_that_attach_to_it(env):
    e = env(FakeArgus(evidence=fixture("mapping")))
    _, (r1, r2) = await drive(e, TOPIC, TOPIC)
    _, (r3,) = await drive(e, TOPIC, attempt=2)
    assert e.fake.started == 1 and {r["data"]["argus_run_id"] for r in (r1, r2, r3)} == {"a1b2c3d4"}
    assert ledger(e, "commit") == [{"argus_runs": 1, "argus_usd": 0.042}] + [{"argus_runs": 0, "argus_usd": 0.0}] * 2


async def test_a_run_that_stays_running_is_cancelled_at_the_steps_wall_budget():
    fake = FakeArgus(evidence=fixture("mapping"), states=[{"status": "running", "stage": "research"}])
    clock = Clock()
    link = ArgusLink(transport=fake.transport, sleep=clock.sleep, monotonic=clock, env=LINK_ENV)
    with pytest.raises(ArgusCallError) as err:
        await link.research(body={"topic": "t"}, wait_busy_s=60, wall_s=9, emit=_emit, eta=_eta)
    assert (err.value.code, err.value.started) == ("argus_failed", True) and "wall budget" in str(err.value)
    assert clock.slept == [3.0] * 3 and fake.cancelled == ["a1b2c3d4"]


async def test_a_start_whose_answer_is_lost_ends_the_attempt_transient_and_attempt_2_attaches_and_is_charged_once(env):
    e = env(FakeArgus(evidence=fixture("mapping"), drop_start=1))
    first, out = await drive(e, TOPIC)
    assert first.status == "failed" and first.error.failure == "transient" and out == []
    assert kinds(e, "service.degraded") == [] and ledger(e, "commit") == []
    _, (r,) = await drive(e, TOPIC, attempt=2)
    assert r["data"]["status"] == "done" and e.fake.started == 1
    assert ledger(e, "commit") == [{"argus_runs": 1, "argus_usd": 0.042}]


async def test_a_connect_timeout_on_start_is_still_argus_down(env):
    e = env(FakeArgus(evidence=fixture("mapping"), fail={"start": [httpx.ConnectTimeout("no connection in time")]}))
    _, (r,) = await drive(e, TOPIC)
    assert r["text"].startswith("argus_down") and kinds(e, "service.degraded") == [{"service": "argus", "reason": "argus_down"}]
