"""Intake's pinned path (docs/contracts/M7.md §32.6; ADR-0018 3.2; UX-7).

A `RunRequest.cookbook` skips classification (no rules, no model call) and compiles
`PlannerSelection(tier="T1", cookbooks=(CookbookSelection(id=cookbook, params=params),), rationale="owner_pinned")` on the T1 path
as it runs today: a required param left empty becomes the usual question card, and the proposed plan records
`selection: owner_pinned` inside its digest. A pinned compile that is `Invalid` with a C005 ends the step failed
`cookbook_unbindable: <the C005 message>`; any other `Invalid` fails with its first violation; neither ever falls back to
classification or to the `t1_none` card.

Hermetic, over `test_intake_t1`'s content tree, stub context and finish recorder."""
from __future__ import annotations

import json
from dataclasses import replace

import pytest

from ds_agents.agents.intake import STEP_ID, IntakeProgram
from ds_agents.plan.canonical import plan_digest
from ds_agents.plan.selection import Classification, PlannerSelection
from tests.agents import test_intake_t1
from tests.agents.test_intake import Fake, StubCtx, snap
from tests.agents.test_intake_t1 import AB, FILE, HYP, RUN, Recorder, answers, classify_reply, stored, stub
from tests.engine.support import MemoryBlobs

tree, catalogue = test_intake_t1.tree, test_intake_t1.catalogue          # the fixtures, by their names
_snapshot = test_intake_t1._snapshot                                     # autouse: the engines snapshot

HYP_PARAMS = {"rows": 5, "paired": True}


def pin(cookbook: str, params: dict | None = None, **more) -> dict:
    return {"text": "compare the two groups", "files": [FILE], "cookbook": cookbook,
            **({"params": params} if params else {}), **more}


async def test_a_pinned_request_makes_no_model_call_and_records_owner_pinned(catalogue, monkeypatch):
    fake = Fake()
    program, ctx = await stub(fake, catalogue, request=pin(HYP, HYP_PARAMS), tier="T0")
    result = await program.run_step(ctx)
    assert result.status == "succeeded" and [o.name for o in result.outputs] == ["classification", "selection"]
    assert fake.roles == []                                                            # no classify, no answer
    selection = PlannerSelection.model_validate(stored(ctx, result, "selection"))
    assert (selection.tier, selection.rationale) == ("T1", "owner_pinned")
    assert [(c.id, c.params) for c in selection.cookbooks] == [(HYP, HYP_PARAMS)]
    cls = Classification.model_validate(stored(ctx, result, "classification"))
    assert (cls.tier, cls.forced, [c.id for c in cls.cookbook_candidates], cls.params) == ("T1", True, [HYP], {})
    assert ctx.batches == []
    rec = await Recorder(monkeypatch).run(result)
    assert rec.plan.selection == "owner_pinned"
    assert [p for s, p in rec.conn.sql if "SET tier" in s] == [("T1", RUN)]              # the run becomes T1
    classified = [c for c in rec.calls if c[:2] == ("event", "run.classified")]
    assert len(classified) == 1 and classified[0][2]["signals"] == {"selection": "owner_pinned"}


async def test_the_pinned_digest_is_stable_and_differs_from_the_classified_plan_of_the_same_choice(catalogue, monkeypatch):
    digests = []
    for _ in range(2):
        program, ctx = await stub(Fake(), catalogue, request=pin(HYP, HYP_PARAMS))
        digests.append(plan_digest((await Recorder(monkeypatch).run(await program.run_step(ctx))).plan))
    program, ctx = await stub(Fake(classify=[classify_reply(HYP, params={HYP: HYP_PARAMS})]), catalogue)
    classified = (await Recorder(monkeypatch).run(await program.run_step(ctx))).plan
    assert classified.selection == "classified"
    assert digests[0] == digests[1] != plan_digest(classified)


async def test_a_required_param_left_empty_becomes_the_usual_question_card(catalogue, monkeypatch):
    program, ctx = await stub(Fake(), catalogue, request=pin(HYP, {"rows": 5}), answer=answers(paired="true"))
    result = await program.run_step(ctx)
    (batch,) = ctx.batches
    assert [item.text.split(":", 1)[0] for item in batch.items] == [f"{HYP}.paired"]
    assert batch.batch_id.startswith("b_")
    assert result.status == "succeeded"
    selection = PlannerSelection.model_validate(stored(ctx, result, "selection"))
    assert selection.cookbooks[0].params == {"rows": 5, "paired": True} and selection.rationale == "owner_pinned"
    assert (await Recorder(monkeypatch).run(result)).plan.params[HYP] == {"rows": 5, "paired": True, "latency": "low"}


async def test_a_pin_that_cannot_bind_its_files_fails_cookbook_unbindable_and_never_falls_back(catalogue):
    """`stats.ab_test` (made T1 in the tree) requires an input and the request has no file: C005."""
    fake = Fake(classify=[classify_reply(HYP, params={HYP: HYP_PARAMS})])           # a classification would find HYP
    program, ctx = await stub(fake, catalogue, request={"text": "compare", "cookbook": AB,
                                                        "params": {"mode": "analyze", "metric": "converted",
                                                                   "control_arm": "control"}})
    result = await program.run_step(ctx)
    assert result.status == "failed" and result.error.failure == "error"
    assert result.error.message.startswith(f"cookbook_unbindable: {AB}: requires ")
    assert "unbound" in result.error.message
    assert fake.roles == [] and ctx.batches == []                                      # no classification, no t1_none card
    assert result.finish is not None                                                   # run.classified and the tier


async def test_any_other_invalid_pin_fails_with_its_violation_and_no_fallback(catalogue):
    fake = Fake(classify=[classify_reply(HYP, params={HYP: HYP_PARAMS})])
    program, ctx = await stub(fake, catalogue, request=pin(HYP, HYP_PARAMS | {"bogus": 1}))
    result = await program.run_step(ctx)
    assert result.status == "failed" and result.error.message == f"C003: {HYP}: unknown param 'bogus'"
    assert fake.roles == [] and ctx.batches == []


async def test_a_pinned_column_param_stays_out_of_run_classified(catalogue, monkeypatch):
    """§32.4: under `redacted` a param may hold a flagged column's real name (mapped back by the api), and the events api does
    not withhold `run.classified`, so the pinned `Classification` carries no params (the success path: the first test)."""
    params = {"mode": "analyze", "metric": "customer_email", "control_arm": "control"}
    program, ctx = await stub(Fake(), catalogue, request=pin(AB, params))
    result = await program.run_step(ctx)
    assert result.status == "failed"                                     # AB is C005 in the tree: the event still goes
    rec = await Recorder(monkeypatch).run(result)
    (data,) = [c[2] for c in rec.calls if c[:2] == ("event", "run.classified")]
    assert "customer_email" not in json.dumps(data) and data["params"] == {}


@pytest.mark.parametrize("change", [{"status": "deprecated"}, {"status": "draft"}, {"tier_min": "T2"}])
async def test_a_pin_that_is_not_a_stable_t1_cookbook_fails_cookbook_unbindable_with_no_fallback(catalogue, change):
    """§32.12 ruling 3, held at intake too: the api's check may run against another catalogue than the orchestrator's."""
    loaded = catalogue.cookbooks[HYP]
    cat = replace(catalogue, cookbooks={**catalogue.cookbooks,
                                        HYP: loaded.model_copy(update={"spec": loaded.spec.model_copy(update=change)})})
    fake = Fake(classify=[classify_reply(HYP, params={HYP: HYP_PARAMS})])
    program, ctx = await stub(fake, cat, request=pin(HYP, HYP_PARAMS))
    result = await program.run_step(ctx)
    assert result.status == "failed" and result.error.failure == "error"
    assert result.error.message == f"cookbook_unbindable: {HYP} is not a stable T1 cookbook"
    assert fake.roles == [] and ctx.batches == [] and result.finish is not None


async def test_without_t1_support_a_pin_fails_tier_unavailable():
    fake = Fake()
    program = IntakeProgram(acomplete=fake)
    blobs = MemoryBlobs()
    first = snap(request={"text": "x", "cookbook": HYP})
    boot = await program.bootstrap(first, blobs)
    result = await program.run_step(StubCtx(replace(first, engines_snapshot=boot.engines_snapshot, revision=boot.revision),
                                            blobs))
    assert fake.roles == []
    assert result.status == "failed" and result.error.message.startswith("tier_unavailable:T1:")


async def test_an_unpinned_request_still_classifies(catalogue):
    fake = Fake(classify=[classify_reply(HYP, params={HYP: HYP_PARAMS})])
    program, ctx = await stub(fake, catalogue)
    result = await program.run_step(ctx)
    assert fake.roles == ["intake.classify"] and result.status == "succeeded"
    assert PlannerSelection.model_validate(stored(ctx, result, "selection")).rationale == f"t1:{HYP}"
    assert STEP_ID == "intake.t0"
