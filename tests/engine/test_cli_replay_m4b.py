"""M4-7r (docs/contracts/M4b.md section 11): `dsa replay --audit` builds the production deps (the real egress filter, the tools
registered) for both the default program and a `--program` factory.

A step whose agent calls `sandbox.exec` (a `data_derived` tool whose `prepare` makes a `sandbox.kernel` call) is recorded over
`FakeStepContext` with the production egress filter, then audited through `cli_replay._replay` with the collaborators replaced as
in test_cli_replay.py. Without the filter in the audit deps the tool result is
`[withheld: egress_filter_missing]` in the history, the request differs and the audit diverges. Hermetic: no database, no network.
"""
from __future__ import annotations

import asyncio
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from ds_agents import cli_replay
from ds_agents.agents import intake
from ds_agents.agents.intake import STEP_ID, IntakeProgram
from ds_agents.artifacts.cas import LocalCas
from ds_agents.engine import orchestrator
from ds_agents.engine.journal import CallRow, Journal
from ds_agents.engine.plan_program import PlanProgram
from ds_agents.engine.program import AttemptRow
from ds_agents.engine.runtime import WITHHELD
from ds_agents.engine.substrate_fake import FakeSubstrate
from ds_agents.engines import registry
from ds_agents.plan.canonical import call_key, step_key, substrate_ref
from ds_agents.plan.catalogue import load_catalogue
from ds_agents.policy.data_policy import DataPolicyFilter
from ds_agents.tools import registry as tools
from tests.agents.test_intake import Fake as IntakeFake
from tests.agents.test_intake import snap
from tests.agents.test_intake_t1 import build_tree
from tests.engine.fake_step import FakeStepContext
from tests.engine.support import MemoryBlobs
from tests.engine.test_cli_replay import run, wired  # noqa: F401
from tests.engine.test_replay import recorded
from tests.engine.test_runtime import Fake, Ledger, act, submit, write
from tests.engine.test_runtime_m4b import SB, agent_step, install, make  # noqa: F401
from tests.plan.test_compiler import SNAPSHOT

PROGRAM = "tests.engine.test_cli_replay_m4b"
ROWS = "a,b\n1,2\n"


def plan_program(deps):
    return PlanProgram(deps)


async def record_exec_run(make, install, wired, egress_filter="production"):  # noqa: F811
    """A T1-shaped run: `sandbox.kernel` (the prepare call) then `sandbox.exec` whose result carries rows; its journal and CAS.
    With ``egress_filter=None`` (deps built without the filter) it returns the recorded requests instead of a journal."""
    egress_filter = DataPolicyFilter() if egress_filter == "production" else egress_filter
    async def prepare(call, prep):
        async def thunk():
            return {"state": "ready"}
        await prep.call("sandbox.kernel", {"image": "ds-py"}, thunk, None)
        return {}
    install(prepare=prepare)
    rig = make(agent_step())
    shipped = Path(cli_replay.__file__).parent / "agents" / "charters" / "analyst.md"      # the audit reads the shipped charters
    (rig.tmp / "charters" / "analyst.md").write_text(shipped.read_text(encoding="utf-8"), encoding="utf-8")
    result, journal, _ = await recorded(rig, Fake(act(("c1", SB, {})), write(), submit()), egress_filter=egress_filter)
    assert result.status == "succeeded"
    rows = [r.request.decode() for r in rig.sub.journal.values()]
    if egress_filter is None:
        return rows
    assert '{"image":"ds-py"}' in rows       # the kernel call
    assert not any(WITHHELD in r for r in rows)
    for data in rig.blobs.blobs.values():
        assert WITHHELD not in data.decode("utf-8", "replace")        # nor in any recorded response or artifact
    cas = LocalCas(wired.cas)
    for data in rig.blobs.blobs.values():
        await cas.put_bytes(data)
    wired.journal = journal
    return journal


@pytest.mark.parametrize("program", [None, f"{PROGRAM}:plan_program"], ids=["default", "--program"])
async def test_a_recorded_exec_run_replays_ok_with_zero_provider_calls(make, install, wired, capsys, program):  # noqa: F811
    await record_exec_run(make, install, wired)
    code = await asyncio.to_thread(run, program, wired.cas)
    out = capsys.readouterr()
    assert code == 0, out
    assert out.out.splitlines()[-1].endswith("provider calls 0")
    assert "calls compared 6, request sha256 equal 6" in out.out     # three model turns, the kernel, exec, write
    assert "egress_filter_missing" not in out.out + out.err


def test_the_audit_deps_carry_the_production_filter_and_the_counted_provider(wired, monkeypatch):  # noqa: F811
    monkeypatch.setattr(tools, "_IMPLS", dict(tools._IMPLS))          # production_deps registers tools: keep the table's own
    seen = []

    def factory(deps):
        seen.append(deps)
        return PlanProgram(deps)

    monkeypatch.setattr(cli_replay, "_default_program", factory)
    wired.journal = None

    async def go():
        with pytest.raises(AttributeError):          # the journal is None: the audit stops after building the program
            await cli_replay._audit("run_x", None, str(wired.cas))
    asyncio.run(go())
    (deps,) = seen
    assert isinstance(deps.egress_filter, DataPolicyFilter) and deps.acomplete.__name__ == "counted"


async def record_intake_t0_run(make, wired, monkeypatch, tmp_path):  # noqa: F811
    """What production records: `intake.t0` run by a T1-aware `IntakeProgram` (its classify request has the catalogue block)."""
    catalogue = load_catalogue(build_tree(tmp_path / "content"))

    async def resolve(cfg, profile):
        return SNAPSHOT
    monkeypatch.setattr(intake.registry, "resolve_snapshot", resolve)
    monkeypatch.setattr(registry, "current_config", lambda: SimpleNamespace(providers={}))
    monkeypatch.setattr("ds_agents.plan.catalogue.load_catalogue", lambda root: catalogue)      # the audit loads the same content
    program, blobs = IntakeProgram(acomplete=IntakeFake(), t1=orchestrator.t1_support(catalogue)), MemoryBlobs()
    first = snap()
    boot = await program.bootstrap(first, blobs)
    run = replace(first, engines_snapshot=boot.engines_snapshot, revision=boot.revision)
    plan, sub = run.revision, FakeSubstrate()
    key = step_key(plan=plan, step_id=STEP_ID, inputs={}, image=None)
    ctx = FakeStepContext(sub, run, plan, plan.steps[0], attempt=1, step_key=key, blobs=blobs, ledger=Ledger())
    result = await program.run_step(ctx)
    assert result.status == "succeeded"
    calls, cas = {}, LocalCas(wired.cas)
    for n in (1, 2):
        row = sub.journal[call_key(run_id=run.run_id, step_key=key, attempt=1, call_seq=n)]
        sha = await blobs.put_bytes(row.response)
        seconds = await ctx.call_seconds(n + 1) - await ctx.call_seconds(n)
        calls[(1, STEP_ID, 1, n)] = CallRow(call_key(run_id=run.run_id, step_key=key, attempt=1, call_seq=n), row.status,
                                           row.request_sha256, sha, row.error, seconds)
    for data in blobs.blobs.values():
        await cas.put_bytes(data)
    attempt = AttemptRow(1, STEP_ID, 1, "succeeded", key, "interactive", substrate_ref(run.run_id, 1, STEP_ID, 1), result.outputs,
                         None, None, None)
    wired.journal = Journal(run=replace(run, attempts=(attempt,)), plans={1: plan}, calls=calls, gates={}, answers={}, outbox=(),
                            exhausted={})


async def test_a_recorded_t1_aware_intake_t0_run_replays_ok_through_the_default_program(make, wired, capsys, monkeypatch,  # noqa: F811
                                                                                         tmp_path):
    await record_intake_t0_run(make, wired, monkeypatch, tmp_path)
    code = await asyncio.to_thread(run, None, wired.cas)
    out = capsys.readouterr()
    assert code == 0, out
    assert "calls compared 2, request sha256 equal 2, artifacts compared 2, artifact sha256 equal 2, provider calls 0" in out.out


async def test_without_the_egress_filter_a_request_holds_the_withheld_marker(make, install, wired):  # noqa: F811
    """So the `not any(WITHHELD ...)` assertion in `record_exec_run` is able to fail."""
    rows = await record_exec_run(make, install, wired, egress_filter=None)
    assert any("[withheld: egress_filter_missing]" in r for r in rows)


def test_t1_support_leaves_defaults_for_none_and_sets_both_timeouts(tmp_path, monkeypatch):
    monkeypatch.setattr(registry, "current_config", lambda: SimpleNamespace(providers={}))
    catalogue = load_catalogue(build_tree(tmp_path / "content"))
    default = orchestrator.t1_support(catalogue)
    assert (default.params_timeout_s, default.none_timeout_s) == (14400, 3600)
    assert default.catalogue is catalogue and default.images is orchestrator._current_images
    given = orchestrator.t1_support(catalogue, params_timeout_s=7, none_timeout_s=9)
    assert (given.params_timeout_s, given.none_timeout_s) == (7, 9)
    assert "t1_support" in orchestrator.__all__


async def test_the_workers_support_passes_its_two_settings_through(tmp_path, monkeypatch):
    monkeypatch.setattr(registry, "current_config", lambda: SimpleNamespace(providers={}))
    catalogue = load_catalogue(build_tree(tmp_path / "content"))

    async def setting(pool, key):
        return settings[key]
    monkeypatch.setattr(orchestrator, "_setting_int", setting)
    settings = {"questions.timeout_s": 11, "t1.none_timeout_s": 13}
    got = await orchestrator._t1_support(None, catalogue)
    assert (got.params_timeout_s, got.none_timeout_s) == (11, 13)
    settings = {"questions.timeout_s": None, "t1.none_timeout_s": 13}       # a missing setting leaves the default
    got = await orchestrator._t1_support(None, catalogue)
    assert (got.params_timeout_s, got.none_timeout_s) == (14400, 13)


def test_an_unloadable_engines_config_is_an_audit_setup_error(monkeypatch):
    def boom(*args, **kwargs):
        raise registry.EngineConfigError("x")
    monkeypatch.setattr(registry, "current_config", boom)
    monkeypatch.setattr(registry, "load_config_sync", boom)
    with pytest.raises(cli_replay.AuditSetupError, match="engines config cannot be loaded"):
        cli_replay._t1_support(SimpleNamespace(catalogue=None))
