"""Intake's and the T2 planner's compiles carry M7 section 32.9's fact; the planner hands the critic its alias set (§32.15 B.3).

Hermetic, over the stub worlds of test_intake_t1.py and test_planner.py. `T1Support.rows_seen` and `PlannerDeps.rows_seen` are
read immediately before each `compile_plan` call, with the run id and the bound inputs, so a view recorded while a params
question waited (up to `params_timeout_s`) is in the fact the next compile locks. With no seam (`dsa replay --audit`) the
requests carry `()`. Under `redacted` the plan review's data part shows a hidden value as its alias."""
from __future__ import annotations

from ds_agents.agents import intake, planner
from ds_agents.policy.data_policy import column_alias
from tests.agents.test_intake_t1 import (  # noqa: F401  (the fixtures are used by name)
    HYP,
    Fake,
    _snapshot,
    answers,
    catalogue,
    classify_reply,
    stub,
    tree,
)
from tests.agents.test_planner import DRAFT, Roles, csv, go, passing, run_request, world
from tests.engine.test_runtime import make  # noqa: F401  (the rig's fixture)


def spy(monkeypatch, module, log: list) -> list:
    asked: list = []
    real = module.compile_plan

    def compile_plan(request, *a, **k):
        log.append("compile")
        asked.append(request)
        return real(request, *a, **k)
    monkeypatch.setattr(module, "compile_plan", compile_plan)
    return asked


def reader(log: list, answers_in_turn: list[tuple[str, ...]]):
    """A `rows_seen` seam answering from `answers_in_turn` (the last repeats), logging each read."""
    reads: list = []

    async def rows_seen(run_id, inputs):
        log.append("read")
        reads.append((run_id, tuple(i.name for i in inputs)))
        return answers_in_turn[min(len(reads), len(answers_in_turn)) - 1]
    return rows_seen, reads


async def test_intake_t1_reads_the_fact_before_each_compile_so_a_view_during_a_question_round_counts(catalogue, monkeypatch):  # noqa: F811
    log: list = []
    requests = spy(monkeypatch, intake, log)
    rows_seen, reads = reader(log, [(), ("data",)])         # nothing seen at the first compile; a view while the owner answered
    program, ctx = await stub(Fake(classify=[classify_reply(HYP)]), catalogue, answer=answers(rows=5, paired="true"),
                              rows_seen=rows_seen)
    await program.run_step(ctx)
    assert len(requests) >= 2 and log == ["read", "compile"] * len(requests)
    assert {r for r, _ in reads} == {ctx.run.run_id} and all(names for _, names in reads)
    assert requests[0].rows_seen_before_lock == () and requests[-1].rows_seen_before_lock == ("data",)


async def test_intake_t1_without_a_seam_records_no_fact(catalogue, monkeypatch):  # noqa: F811
    requests = spy(monkeypatch, intake, [])
    program, ctx = await stub(Fake(classify=[classify_reply(HYP)]), catalogue, answer=answers(rows=5, paired="true"))
    await program.run_step(ctx)
    assert requests and {r.rows_seen_before_lock for r in requests} == {()}


async def test_the_t2_planner_reads_the_fact_before_each_compile(make, monkeypatch):  # noqa: F811
    log: list = []
    requests = spy(monkeypatch, planner, log)
    rows_seen, reads = reader(log, [("events",)])
    w = world(make, roles=Roles(plan_draft=[DRAFT], plan_review=passing()), rows_seen=rows_seen)
    await go(w, request=run_request(files=(csv(),)))
    assert requests and log == ["read", "compile"] * len(requests)
    assert set(reads) == {(w.ctx.run.run_id, ("events",))}
    assert {r.rows_seen_before_lock for r in requests} == {("events",)}


async def test_under_redacted_the_plan_review_gets_the_hidden_set_and_its_prompt_shows_the_alias(make, monkeypatch):  # noqa: F811
    given: list = []
    real = planner.review_plan

    async def review(plan, **kw):
        given.append(kw.get("hidden"))
        return await real(plan, **kw)
    monkeypatch.setattr(planner, "review_plan", review)
    monkeypatch.setattr(planner, "hidden_columns", lambda plan, _catalogue: frozenset({"database"}))    # a word of the goal
    roles = Roles(plan_draft=[DRAFT], plan_review=passing())
    w = world(make, policy="redacted", roles=roles)
    await go(w)
    assert given == [frozenset({"database"})]
    sent = roles.user("plan.review")
    assert column_alias("database") in sent and "which database engine" not in sent
