"""M7 section 32.14.3 ruling 5.2: an agent step never binds an output of a `PROFILER_ONLY_KINDS` kind.

Only profiler.profile's fixed cell (a tool step) writes `profile.json` and `table_preview.json`. An agent step binds outputs only
in the submit, so the submit refuses a declared output of either kind, whatever wrote the bytes it names: a cell's collect under
a scratch name (the sandbox.exec guard does not see it), or `artifact.write` under a scratch name or the output's own name.
Hermetic: M3b's rig with M4b's fake `sandbox.exec` (the probe stands for a cell that collected a planted document).
"""
from __future__ import annotations

import json

import pytest

from ds_agents.events.models import OutputEntry
from ds_agents.plan.ir import ArtifactContract
from tests.engine import test_runtime as m3b
from tests.engine import test_runtime_m4b as m4b
from tests.engine.test_runtime import STEP_REF, Fake, Passthrough, act, sha_of
from tests.engine.test_runtime_m4b import agent_step

make = m3b.make
install = m4b.install

KINDS = ["profile.json", "table_preview.json"]
PLANTED = json.dumps({"columns": [{"name": "phone"}], "rows": [["+1 555 0100"]]}).encode()
BINDS_SCRATCH = {"type": "submit", "outputs": [{"name": "pv", "ref": f"{STEP_REF}/scratch_pv"}]}


def problem(kind: str) -> str:
    return f"- output pv: a {kind} output is written only by profiler.profile"


async def refused(rig, fake: Fake, kind: str) -> None:
    result = await rig.go(fake, egress_filter=Passthrough())
    assert result.status == "failed" and result.error.failure == "acceptance_failed"
    assert result.outputs == ()
    reports = [m["content"] for m in fake.turn_calls[-1].messages
               if m["role"] == "user" and m["content"].startswith("Submit rejected")]
    assert reports and all(problem(kind) in r for r in reports)
    await rig.flush(result)
    assert rig.registered == []                                                    # nothing registered under any kind


@pytest.mark.parametrize("kind", KINDS)
async def test_a_cells_scratch_collect_bound_to_a_profiler_only_output_is_a_submit_problem(make, install, kind):
    probe = install()
    probe.written = (OutputEntry(name="scratch_pv", alias=f"{STEP_REF}/scratch_pv", sha256=sha_of(PLANTED)),)
    probe.data = {"lineage": {"scratch_pv": {"cells": ["k" * 64], "inputs": ["run.data"]}},
                  "media_type": "application/json", "size": len(PLANTED)}
    rig = make(agent_step(outputs=(ArtifactContract(name="pv", kind=kind),)))
    await refused(rig, Fake(act(("x1", "sandbox.exec", {})), BINDS_SCRATCH), kind)
    assert probe.runs == 1


@pytest.mark.parametrize("name", ["scratch_pv", "pv"])
@pytest.mark.parametrize("kind", KINDS)
async def test_an_artifact_write_bound_to_a_profiler_only_output_is_a_submit_problem(make, kind, name):
    rig = make(agent_step(outputs=(ArtifactContract(name="pv", kind=kind),)))
    planted = act(("w1", "artifact.write", {"name": name, "media_type": "application/json", "json": json.loads(PLANTED)}))
    binds = {"type": "submit", "outputs": [{"name": "pv", "ref": f"{STEP_REF}/{name}"}]}
    await refused(rig, Fake(planted, binds), kind)


async def test_the_same_scratch_write_binds_an_output_of_another_kind(make):
    # the guard is the kind's: the same route to a result.json output succeeds and registers it
    rig = make(agent_step(outputs=(ArtifactContract(name="pv", kind="result.json"),)))
    planted = act(("w1", "artifact.write", {"name": "scratch_pv", "media_type": "application/json",
                                            "json": json.loads(PLANTED)}))
    result = await rig.go(Fake(planted, BINDS_SCRATCH), egress_filter=Passthrough())
    assert result.status == "succeeded"
    await rig.flush(result)
    assert [(r["alias"], r["kind"]) for r in rig.registered] == [(f"{STEP_REF}/pv", "result.json")]
