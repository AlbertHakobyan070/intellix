"""M4-7b's reviser tests (docs/contracts/M4b.md §3.5): `plan_reviser.revise` over a T1 plan that `agents/intake.py` compiled.

Hermetic: the parent plan, the recorded `selection` and the pinned engines snapshot come from running the intake step over the
stub context of `tests/agents/test_intake_t1.py`; the connection is a stub that answers the one artifact lookup and the
`rows_seen_before_lock` read (M7 section 32.9: an edit recompiles with the fact as it stands before the lock).
"""
from __future__ import annotations

from dataclasses import replace

import pytest

from ds_agents.agents.intake import STEP_ID
from ds_agents.artifacts import rows_viewed
from ds_agents.engine import gates, plan_reviser
from ds_agents.engine.plan_reviser import CataloguePinChanged, NoRecordedSelection, revise, reviser
from ds_agents.plan.canonical import plan_digest
from ds_agents.plan.compiler import Compiled, Invalid
from tests.agents.test_intake_t1 import (  # noqa: F401  (the fixtures are used by name)
    CONTEXT,
    HYP,
    RUN,
    Fake,
    Recorder,
    _snapshot,
    answers,
    catalogue,
    classify_reply,
    engines,
    stub,
    tree,
)


class Cur:
    def __init__(self, row, rows=()) -> None:
        self.row, self.rows = row, list(rows)

    async def fetchone(self):
        return self.row

    async def fetchall(self):
        return self.rows


class Conn:
    """Answers the reviser's lookup of the intake `selection` artifact by alias, and the viewed hashes (`viewed`) among those
    `rows_seen_before_lock` asks for."""

    def __init__(self, sha: str | None, viewed: tuple[str, ...] = ()) -> None:
        self.sha, self.viewed, self.asked = sha, viewed, []

    async def execute(self, sql, params=()):
        self.asked.append((sql, params))
        if sql == rows_viewed._SEEN:
            return Cur(None, [(s,) for s in self.viewed if s in params[0]])
        return Cur(None if self.sha is None else (self.sha,))


@pytest.fixture
def cat(catalogue):  # noqa: F811
    return catalogue


@pytest.fixture
async def parent(cat, monkeypatch):
    """A gated revision 2 compiled by the intake step from the owner's answers (rows 5, paired true), with its blobs and the
    connection that finds its selection."""
    program, ctx = await stub(Fake(classify=[classify_reply(HYP)]), cat, answer=answers(rows=5, paired="true"))
    result = await program.run_step(ctx)
    plan = (await Recorder(monkeypatch).run(result)).plan
    sha = next(o.sha256 for o in result.outputs if o.name == "selection")
    return plan, Conn(sha), ctx.blobs


def edit(plan, conn, blobs, cat, changes):
    return revise(conn, RUN, plan, changes, catalogue=cat, policy=CONTEXT, blobs=blobs)


async def test_an_edit_keeps_the_earlier_answers_and_changes_the_digest(parent, cat):
    plan, conn, blobs = parent
    assert plan.params[HYP]["paired"] is True and plan.params[HYP]["rows"] == 5
    result = await edit(plan, conn, blobs, cat, {"params": {HYP: {"rows": 9}}})
    assert isinstance(result, Compiled)
    new = result.plan
    assert (new.revision, new.parent_revision, new.reason, new.tier) == (3, 2, "edit", "T1")
    assert new.params[HYP]["rows"] == 9 and new.params[HYP]["paired"] is True       # the answer to `paired` survived
    assert plan_digest(new) != plan_digest(plan) and result.digest == plan_digest(new)
    assert conn.asked == [("SELECT sha256 FROM core.artifacts WHERE alias = %s", (f"art://demo/{RUN}/{STEP_ID}/selection",)),
                          (rows_viewed._SEEN, (sorted({i.sha256 for i in plan.inputs}), RUN))]


async def test_an_edit_passes_the_inputs_viewed_before_the_lock_to_the_compiler(parent, cat, monkeypatch):
    plan, conn, blobs = parent
    asked = []
    real = plan_reviser.compile_plan
    monkeypatch.setattr(plan_reviser, "compile_plan", lambda request, *a, **k: asked.append(request) or real(request, *a, **k))
    seen = Conn(conn.sha, viewed=(plan.inputs[0].sha256,))
    assert isinstance(await edit(plan, seen, blobs, cat, {"params": {HYP: {"rows": 9}}}), Compiled)
    await edit(plan, conn, blobs, cat, {"params": {HYP: {"rows": 9}}})
    assert [r.rows_seen_before_lock for r in asked] == [(plan.inputs[0].name,), ()]


async def test_an_edit_of_another_param_keeps_the_edited_one_of_the_parent(parent, cat):
    plan, conn, blobs = parent
    result = await edit(plan, conn, blobs, cat, {"params": {HYP: {"paired": False}}})
    assert isinstance(result, Compiled) and result.plan.params[HYP] == {**plan.params[HYP], "paired": False}


async def test_compiling_twice_gives_one_digest(parent, cat):
    plan, conn, blobs = parent
    changes = {"params": {HYP: {"rows": 9}}}
    first = await edit(plan, conn, blobs, cat, changes)
    second = await edit(plan, conn, blobs, cat, changes)
    assert plan_digest(first.plan) == plan_digest(second.plan)


async def test_the_edit_pins_what_the_parent_pinned(parent, cat):
    plan, conn, blobs = parent
    new = (await edit(plan, conn, blobs, cat, {"params": {HYP: {"rows": 9}}})).plan
    assert (new.pins.engines_snapshot, new.pins.cookbooks, new.pins.skills, new.pins.tables, new.pins.images) == (
        plan.pins.engines_snapshot, plan.pins.cookbooks, plan.pins.skills, plan.pins.tables, plan.pins.images)
    assert (new.inputs, new.goal, new.data_policy, new.success_criteria) == (
        plan.inputs, plan.goal, plan.data_policy, plan.success_criteria)


async def test_a_value_the_compiler_refuses_comes_back_invalid_not_raised(parent, cat):
    plan, conn, blobs = parent
    result = await edit(plan, conn, blobs, cat, {"params": {HYP: {"rows": -3}}})
    assert isinstance(result, Invalid) and result.violations[0].code == "C003"


async def test_a_catalogue_that_changed_since_the_plan_was_pinned_is_refused(parent, cat):
    plan, conn, blobs = parent
    loaded = cat.cookbooks[HYP]
    changed = replace(cat, cookbooks={**cat.cookbooks, HYP: loaded.model_copy(update={"digest": "0" * 64})})
    with pytest.raises(CataloguePinChanged, match=HYP):
        await edit(plan, conn, blobs, changed, {"params": {HYP: {"rows": 9}}})
    gone = replace(cat, cookbooks={k: v for k, v in cat.cookbooks.items() if k != HYP})
    with pytest.raises(CataloguePinChanged):
        await edit(plan, conn, blobs, gone, {"params": {HYP: {"rows": 9}}})


async def test_a_changed_or_removed_skill_pack_or_table_is_refused(parent, cat):
    plan, conn, blobs = parent
    changes = {"params": {HYP: {"rows": 9}}}
    pack, _ = plan.pins.skills[0]
    table, _ = plan.pins.tables[0]
    variants = [
        replace(cat, packs={**cat.packs, pack: cat.packs[pack].model_copy(update={"digest": "0" * 64})}),
        replace(cat, packs={k: v for k, v in cat.packs.items() if k != pack}),
        replace(cat, tables={**cat.tables, table: cat.tables[table].model_copy(update={"digest": "0" * 64})}),
        replace(cat, tables={k: v for k, v in cat.tables.items() if k != table}),
    ]
    for changed in variants:
        with pytest.raises(CataloguePinChanged):
            await edit(plan, conn, blobs, changed, changes)


async def test_a_run_with_no_recorded_selection_is_refused(parent, cat):
    plan, _, blobs = parent
    with pytest.raises(NoRecordedSelection):
        await edit(plan, Conn(None), blobs, cat, {"params": {HYP: {"rows": 9}}})


async def test_reviser_is_what_serve_registers(parent, cat):
    plan, conn, blobs = parent
    registered = reviser(catalogue=cat, policy=CONTEXT, blobs=blobs)
    gates.register_plan_reviser(registered)
    try:
        result = await gates._REVISER(conn, RUN, plan, {"params": {HYP: {"rows": 9}}})
    finally:
        gates.register_plan_reviser(None)
    assert isinstance(result, Compiled) and result.plan.params[HYP]["rows"] == 9
