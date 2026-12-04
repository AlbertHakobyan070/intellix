"""The data card run's cookbook and intake (docs/contracts/M4b.md Revision 30 item 1; M7 §32.11 UX-6; ADR-0018 2.1).

`eda.data_card` is a stable T1 cookbook with every `match` list empty and no param; its one step is the tool
`profiler.profile`, which declares the profile and the table preview: no agent step, so no model call and no AI spend. The
ingest pins it (§32.6, UX-7's path), so intake classifies nothing and asks nothing; the plan passes the real T1 gate rule
(`gates.auto_ok`) with no gate, and intake sends no accepted card for it (the data card is the publisher's result card).

Hermetic: the shipped content tree, intake's stub context and the finish recorder of tests/agents/test_intake_t1.py."""
from __future__ import annotations

import hashlib
from dataclasses import replace
from pathlib import Path

import pytest

from ds_agents import cli_cookbook
from ds_agents.agents import intake
from ds_agents.agents.intake import IntakeProgram, T1Support, match_candidates, t1_candidates, t1_catalogue_block
from ds_agents.agents.planner import t2_catalogue_block
from ds_agents.engine import gates
from ds_agents.plan.canonical import plan_digest
from ds_agents.plan.catalogue import load_catalogue
from ds_agents.plan.cookbooks import Match
from ds_agents.plan.selection import Classification, CookbookCandidate, PlannerSelection
from tests.agents.test_intake import Fake, snap
from tests.agents.test_intake_t1 import Recorder, T1Ctx, stored
from tests.engine.support import MemoryBlobs

ROOT = Path(__file__).resolve().parents[2]
DATA_CARD = "eda.data_card"
CSV = (ROOT / "cookbooks" / "eda" / "goldens" / "data" / "known_customers.csv").read_bytes()
SHA = hashlib.sha256(CSV).hexdigest()
FILE = {"ref": f"art://demo/sha256/{SHA}", "file_name": "sales.csv", "media_type": "text/csv", "size_bytes": len(CSV)}
REPLY = {"chat_id": 77, "message_id": 5}


@pytest.fixture(scope="module")
def catalogue():
    return load_catalogue(ROOT)


@pytest.fixture(scope="module")
def context():
    return cli_cookbook._context()


@pytest.fixture(autouse=True)
def _snapshot(monkeypatch, context):
    snapshot = cli_cookbook._snapshot(context)

    async def resolve(cfg, profile):
        return snapshot
    monkeypatch.setattr(intake.registry, "resolve_snapshot", resolve)
    monkeypatch.setattr(intake.registry, "current_config", lambda: None)


async def stub(fake, catalogue, context, cookbook=DATA_CARD):
    program = IntakeProgram(acomplete=fake, t1=T1Support(catalogue=catalogue, policy=context,
                                                         images=lambda: {"ds-py": cli_cookbook.IMAGE}))
    blobs = MemoryBlobs()
    request = {"text": "Data card", "files": [FILE], "cookbook": cookbook, "tier_forced": "T1", "reply_to": REPLY,
               "actor": "telegram:42", "command_id": 7}
    first = snap(request=request, tier="T1", title="Data card: sales.csv")
    boot = await program.bootstrap(first, blobs)
    return program, T1Ctx(replace(first, engines_snapshot=boot.engines_snapshot, revision=boot.revision), blobs)


# --- the cookbook ---------------------------------------------------------------------------------------------------------


def test_the_cookbook_is_a_stable_t1_profile_only_card_with_no_param_and_no_match(catalogue):
    loaded = catalogue.cookbooks[DATA_CARD]
    spec = loaded.spec
    assert [i for i in catalogue.issues if i.path == loaded.path] == []
    assert loaded.path == "cookbooks/eda/data_card.md"
    assert (spec.status, spec.tier_min, spec.params, spec.preregistration, spec.skills) == ("stable", "T1", {}, None, ())
    assert spec.match == Match() and spec.explain is not None                   # classification never picks it
    assert [(r.name, r.kind, r.contract) for r in spec.requires] == [("data", "dataset.tabular", "tabular.v1")]
    (step,) = spec.steps
    assert (step.id, step.kind, step.tool) == ("profile", "tool", "profiler.profile")
    assert step.args == {"dataset": "$inputs.data", "outcome_blind": True}
    assert [(o.name, o.kind) for o in step.outputs] == [("profile", "profile.json"), ("table_preview", "table_preview.json")]
    assert (step.budget.wall_s, step.budget.sandbox_cpu_s) == (90, 90)
    assert [(p.name, p.kind) for p in spec.produces if p.deliverable] == [("profile", "profile.json")]
    assert (spec.budgets["T1"].usd, spec.budgets["T1"].wall_s) == (0, 120) and set(spec.budgets) == {"T1"}


@pytest.mark.parametrize("text", ["data card", "profile this table", "eda of my data", "data card: sales.csv"])
def test_the_degraded_classify_never_offers_the_data_card(catalogue, text):
    assert DATA_CARD not in [c.id for c in match_candidates(text, catalogue)]


def test_a_classification_naming_the_data_card_yields_no_t1_candidate(catalogue):
    cls = Classification(tier="T1", confidence=0.9, cookbook_candidates=(
        CookbookCandidate(id=DATA_CARD, score=0.9), CookbookCandidate(id="eda.profile", score=0.5)))
    assert t1_candidates(cls, catalogue) == ("eda.profile",)


def test_neither_the_classify_nor_the_t2_prompt_lists_the_data_card(catalogue):
    assert f'"{DATA_CARD}"' not in t1_catalogue_block(catalogue) and '"eda.profile"' in t1_catalogue_block(catalogue)
    assert f'"{DATA_CARD}"' not in t2_catalogue_block(catalogue)


def test_every_golden_of_the_data_card_passes_the_pure_half():
    pytest.importorskip("pandas")
    reports = cli_cookbook.run_pure(ROOT, DATA_CARD, checkout=ROOT)
    assert len(reports) == 1
    assert {r.golden: r.status for r in reports} == {r.golden: "pass" for r in reports}


# --- intake: pinned, no model, no question, no gate, no accepted card ----------------------------------------------------


async def test_the_pinned_data_card_compiles_with_no_model_call_no_question_and_no_gate(catalogue, context, monkeypatch):
    fake = Fake()
    program, ctx = await stub(fake, catalogue, context)
    result = await program.run_step(ctx)
    assert result.status == "succeeded", result.error
    assert fake.roles == [] and ctx.batches == []                                  # no classification, no model call, no ask
    selection = PlannerSelection.model_validate(stored(ctx, result, "selection"))
    assert [(c.id, c.params) for c in selection.cookbooks] == [(DATA_CARD, {})] and selection.rationale == "owner_pinned"
    rec = await Recorder(monkeypatch, gate="auto").run(result)
    plan = rec.plan
    assert (plan.tier, plan.selection) == ("T1", "owner_pinned")
    mine = [s for s in plan.steps if s.origin is not None]
    assert [(s.id, s.kind, s.tool) for s in mine] == [("eda.data_card.profile", "tool", "profiler.profile")]
    assert not any(s.kind in ("agent_task", "free") for s in plan.steps) and plan.budgets.usd == 0
    assert [o.kind for o in mine[0].outputs] == ["profile.json", "table_preview.json"]
    assert [(i.name, i.kind, i.sha256) for i in plan.inputs] == [("sales", "dataset.tabular", SHA)]
    assert gates.auto_ok(plan, "T1")                                               # the real gate rule: no gate
    assert rec.of("card") == []                                                    # the data card is the publisher's


async def test_the_data_card_plan_digest_is_the_same_twice(catalogue, context, monkeypatch):
    digests = []
    for _ in range(2):
        program, ctx = await stub(Fake(), catalogue, context)
        digests.append(plan_digest((await Recorder(monkeypatch).run(await program.run_step(ctx))).plan))
    assert digests[0] == digests[1]


async def test_another_auto_approved_pin_still_gets_its_accepted_card(catalogue, context, monkeypatch):
    program, ctx = await stub(Fake(), catalogue, context, cookbook="eda.profile")
    result = await program.run_step(ctx)
    assert result.status == "succeeded", result.error
    ((_, card, kw),) = (await Recorder(monkeypatch, gate="auto").run(result)).of("card")
    assert "Quick task: eda.profile" in card.text and card.track.kind == "notice"
