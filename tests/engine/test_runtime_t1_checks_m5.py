"""M5-11, B-78 (docs/contracts/M5b.md Revision 10 item 7): at T1 the step loop does not run `report.numbers_traced`; it warns
`check not available until M5-2` once per attempt, so the published report names `checks_not_run:report.numbers_traced`. The
same step at T2 runs it, and every other check runs at T1 (a failing `stat.srm` opens the in-step review gate, CONSENSUS D8).

Hermetic: the M3b rig (tests/engine/test_runtime.py) with the M5 helpers of tests/engine/test_runtime_m5.py."""
from __future__ import annotations

import asyncio

from ds_agents.artifacts.publisher import degradations
from ds_agents.checks.runner import CheckRunner
from ds_agents.engine.runtime import run_step
from ds_agents.plan.catalogue import Catalogue
from ds_agents.plan.ir import CheckSpec
from ds_agents.policy.data_policy import DataPolicyFilter
from tests.engine import test_runtime as m3b
from tests.engine.test_runtime import Fake, act, mk_step, plan_of
from tests.engine.test_runtime_m5 import MEMO, WRITE_JSON, Checks, decide, fix_round, found, gate_of, submitting, t2

make = m3b.make

NOT_AVAILABLE = "check not available until M5-2"
TRACED = CheckSpec(id="report.numbers_traced")
EMPTY = Catalogue(cookbooks={}, packs={}, tables={}, checks={}, schema_ids=frozenset(), issues=())
MEMO_WRITE = act(("w2", "artifact.write", {"name": "memo", "media_type": "text/markdown",
                                           "text": "# Memo\nThe mean was 2.0, from the analysis step's result.json."}))


class Spy(CheckRunner):
    """The real `CheckRunner`, recording each check it runs and its status."""

    def __init__(self) -> None:
        super().__init__(EMPTY)
        self.seen: list[tuple[str, str]] = []

    async def run(self, spec, **kw):
        report = await super().run(spec, **kw)
        self.seen.append((spec.id, report.status))
        return report


def t1_rig(make, *specs):
    step = mk_step(outputs=(m3b.RESULT, MEMO), checks=specs)               # T1: the compiler declares no claims and no checks
    return make(step, plan=plan_of(step).model_copy(update={"tier": "T1"}))


async def test_a_t1_memo_gets_no_fix_round_from_numbers_traced_and_one_warn_per_attempt(make):
    spy = Spy()
    for attempt in (1, 2):                                                   # a fresh substrate each; the events are shared
        rig = t1_rig(make, TRACED)
        fake = Fake(WRITE_JSON, MEMO_WRITE, submitting("result", "memo"))
        result = await run_step(rig.ctx(attempt=attempt), rig.deps(fake, checks=spy, egress_filter=DataPolicyFilter()))
        assert result.status == "succeeded" and len(fake.turn_calls) == 3          # no fix round
        await rig.flush(result)
    assert spy.seen == []
    assert [(d["check_id"], d["detail"], d["attempt"]) for d in rig.kinds("check.warn")] == [
        ("report.numbers_traced", NOT_AVAILABLE, 1), ("report.numbers_traced", NOT_AVAILABLE, 2)]
    reasons = degradations(events=[(k, d) for k, d, *_ in rig.events], choices=(), tables={}, reports=(), profiled=False)
    assert "checks_not_run:report.numbers_traced" in reasons


async def test_the_same_step_at_t2_runs_numbers_traced_which_fails(make):
    rig = make(t2(TRACED))
    spy = Spy()
    fake = Fake(WRITE_JSON, MEMO_WRITE, submitting("result", "memo"), submitting("result", "memo"))
    result = await run_step(rig.ctx(), rig.deps(fake, checks=spy, egress_filter=DataPolicyFilter()))
    assert spy.seen[0] == ("report.numbers_traced", "fail")
    assert "report.numbers_traced (fail)" in fix_round(fake, 4)
    assert result.status in ("succeeded", "failed")
    assert not [d for d in rig.kinds("check.warn") if d["check_id"] == "report.numbers_traced"]


async def test_a_failing_srm_at_t1_opens_the_in_step_review_gate(make):
    rig = t1_rig(make, CheckSpec(id="stat.srm", on_fail="gate"))
    checks = Checks({"stat.srm": [found("stat.srm", "fail", "chi2 p=0.0004 on 3000/7000")]})
    ctx = rig.ctx()
    fake = Fake(WRITE_JSON, MEMO_WRITE, submitting("result", "memo"))
    task = asyncio.create_task(run_step(ctx, rig.deps(fake, checks=checks, egress_filter=DataPolicyFilter())))
    gid = await gate_of(ctx)
    request = ctx.gates[gid]
    assert request.gate_kind == "review" and request.payload.body.findings[0].startswith("stat.srm (fail)")
    decide(ctx, gid)
    result = await asyncio.wait_for(task, 30)
    assert result.status == "succeeded"
