"""The named degradations (docs/contracts/M3b.md section 6.9)."""
from __future__ import annotations

import pytest

from ds_agents.engine import degradations
from ds_agents.engine.degradations import UnknownDegradation, degradation, register_degradation
from ds_agents.plan.canonical import jcs
from ds_agents.plan.ir import ArtifactContract, Budget, GatePolicy, Pins, PlanRevision, Step
from tests.engine.support import MemoryBlobs, run_id

RUN = run_id(1)


def plan_with(step: Step) -> PlanRevision:
    return PlanRevision(
        run_id=RUN, project="demo", revision=1, parent_revision=None, reason="r", tier="T2", goal="g", success_criteria=(),
        data_policy="cloud_ok", pins=Pins(engines_snapshot="e" * 64, cookbooks=(), skills=(), tables=(), images=(), seed_root=1),
        params={}, inputs=(), budgets=Budget(usd=1, tokens=1, wall_s=1), policy=GatePolicy(auto_approve_max_usd=0),
        preregistration=None, steps=(step,))


STEP = Step(id="demo.report", title="Report", kind="agent_task", budget=Budget(usd=1, tokens=1, wall_s=1),
            outputs=(ArtifactContract(name="report", kind="report.md"), ArtifactContract(name="extra", kind="report.md",
                optional=True),
                     ArtifactContract(name="appendix", kind="report.md")))


@pytest.mark.parametrize("name", ["ungrounded_report", "baselines_only", "use_best_baseline"])
async def test_a_shipped_degradation_writes_the_marker_body_per_non_optional_output(name):
    blobs = MemoryBlobs()
    entries = await degradation(name)(plan_with(STEP), STEP, blobs)
    assert [e.name for e in entries] == ["report", "appendix"]                       # the optional output is left out
    for entry in entries:
        assert entry.alias == f"art://demo/{RUN}/demo.report/{entry.name}"
        body = jcs({"degradation": name, "step_id": "demo.report", "output": entry.name})
        assert blobs.blobs[entry.sha256] == body


async def test_a_degradation_is_deterministic():
    a = await degradation("ungrounded_report")(plan_with(STEP), STEP, MemoryBlobs())
    b = await degradation("ungrounded_report")(plan_with(STEP), STEP, MemoryBlobs())
    assert a == b


def test_unknown_raises_and_a_name_registers_once(monkeypatch):
    monkeypatch.setattr(degradations, "_REGISTRY", dict(degradations._REGISTRY))

    async def noop(plan, step, blobs):
        return ()
    with pytest.raises(UnknownDegradation):
        degradation("no_such_degradation")
    register_degradation("custom_one", noop)
    assert degradation("custom_one") is noop
    with pytest.raises(ValueError):
        register_degradation("custom_one", noop)
    with pytest.raises(ValueError):
        register_degradation("ungrounded_report", noop)
