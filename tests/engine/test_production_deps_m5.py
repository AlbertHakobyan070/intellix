"""M5-11: `orchestrator.production_deps`, the M5 settings, the `T2Support` build, `serve()`'s replanner and `dsa replay --audit`'s
recorded policy (docs/contracts/M5b.md §4; Revision 10 items 5, 6, 8 and 9).

Hermetic: no network, no real model. `serve()` runs over a throwaway database (`pg`) with `Worker` and `ReconcilerSubstrate`
replaced by recording fakes (tests/engine/test_orchestrator.py patches `Worker` the same way); the replay cases record a T2 intake
attempt on the M3b fake substrate and audit it against the throwaway database's events and revisions."""
from __future__ import annotations

import asyncio
import dataclasses
import functools
import inspect
from argparse import Namespace
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from psycopg.types.json import Jsonb

from ds_agents import cli_replay, llm
from ds_agents.agents import intake, planner
from ds_agents.agents.critic import GroundingPass, ResultsCritic
from ds_agents.agents.intake import STEP_ID, IntakeProgram, T2Support
from ds_agents.agents.planner import PlannerDeps, PlanReplanner, repair
from ds_agents.artifacts.cas import LocalCas
from ds_agents.checks.runner import CheckRunner
from ds_agents.config import paths
from ds_agents.db.pool import make_pool
from ds_agents.engine import orchestrator
from ds_agents.engine.journal import CallRow, Journal
from ds_agents.engine.method_select import select_method
from ds_agents.engine.orchestrator import OrchestratorConfig, OrchestratorConfigError, OrchestratorExit
from ds_agents.engine.program import AttemptRow
from ds_agents.engine.protocol import StepKindUnavailable
from ds_agents.engine.runtime import RuntimeDeps, pinned_text
from ds_agents.engine.substrate_fake import FakeSubstrate
from ds_agents.engines import registry
from ds_agents.plan.canonical import call_key, plan_digest, step_key, substrate_ref
from ds_agents.plan.ir import GatePolicy
from ds_agents.tools.check_tools import SandboxChecks
from tests.agents.test_intake import snap
from tests.agents.test_intake_t1 import (  # noqa: F401  (catalogue and tree are fixtures)
    HYP,
    Recorder,
    catalogue,
    classify_reply,
    stub,
    tree,
)
from tests.agents.test_intake_t1 import Fake as T1Fake
from tests.agents.test_planner import CATALOGUE, DRAFT, ENGINES, FAILED, Roles, parent_case, passing
from tests.engine.fake_step import FakeStepContext
from tests.engine.support import MemoryBlobs
from tests.engine.test_orchestrator import engines, registrations_put_back  # noqa: F401  (fixtures)
from tests.engine.test_runtime import Ledger, make  # noqa: F401  (make is a fixture)
from tests.plan.test_compiler import CONTEXT, IMAGE, SNAPSHOT

KEYS = ("method_choice.timeout_s", "deviation.timeout_s", "check_gate.timeout_s", "gates.auto_approve")


@pytest.fixture
def fresh_tools(monkeypatch):
    from ds_agents.tools import registry as tools
    monkeypatch.setattr(tools, "_IMPLS", dict(tools._IMPLS))


# --- production_deps (no database) --------------------------------------------------------------------------------------------


def test_production_deps_sets_every_runner_with_the_content_root_and_the_charters(fresh_tools):
    cat = SimpleNamespace(cookbooks={}, checks={})
    deps = orchestrator.production_deps(catalogue=cat)
    root = paths().cookbooks.parent
    charters = Path(orchestrator.__file__).resolve().parent.parent / "agents" / "charters"
    assert isinstance(deps.checks, CheckRunner) and deps.checks.catalogue is cat
    assert isinstance(deps.checks.kernel, SandboxChecks) and deps.checks.kernel.content_root == root
    assert isinstance(deps.critic, ResultsCritic) and (deps.critic.content_root, deps.critic.charters_dir) == (root, charters)
    assert isinstance(deps.grounding, GroundingPass) and deps.grounding.charters_dir == charters
    assert isinstance(deps.method_select, functools.partial) and deps.method_select.func is select_method
    assert deps.method_select.keywords == {"timeout_s": 14400}
    assert (deps.content_root, deps.charters_dir) == (None, None)


def test_production_deps_keeps_its_m4b_signature():
    params = inspect.signature(orchestrator.production_deps).parameters
    assert [(p.name, p.kind, p.default) for p in params.values()] == [
        ("catalogue", inspect.Parameter.KEYWORD_ONLY, inspect.Parameter.empty),
        ("acomplete", inspect.Parameter.KEYWORD_ONLY, llm.acomplete),
        ("question_timeout_s", inspect.Parameter.KEYWORD_ONLY, 14400)]


def test_runtime_deps_has_no_gate_policy_and_t2_support_cannot_be_built_without_one():
    assert "gate_policy" not in {f.name for f in dataclasses.fields(RuntimeDeps)}
    with pytest.raises(TypeError):
        T2Support(planner=PlannerDeps(charters_dir=Path("."), select=None, images=dict),   # type: ignore[call-arg]
                  runtime=RuntimeDeps(catalogue=CATALOGUE), policy=None)                    # type: ignore[arg-type]


AUTO = {"max_usd": 3.0, "max_level": "L1", "confirmatory": False, "report_auto_window_s": 0}


@pytest.mark.parametrize("key", sorted(AUTO))
def test_gate_policy_of_names_a_missing_key(key):
    with pytest.raises(OrchestratorConfigError, match=f"has no {key}"):
        orchestrator.gate_policy_of({k: v for k, v in AUTO.items() if k != key})


def test_gate_policy_of_names_an_unknown_key_and_maps_the_four():
    with pytest.raises(OrchestratorConfigError, match="unknown key secret_thing") as err:
        orchestrator.gate_policy_of({**AUTO, "secret_thing": "ZQX-SENTINEL-41"})
    assert "ZQX-SENTINEL-41" not in str(err.value)
    got = orchestrator.gate_policy_of({"max_usd": 1.5, "max_level": "L2", "confirmatory": True, "report_auto_window_s": 60})
    assert got == GatePolicy(auto_approve_max_usd=1.5, auto_approve_max_level="L2", auto_approve_confirmatory=True,
                             report_auto_window_s=60)
    assert got.degrade_banner_after == GatePolicy(auto_approve_max_usd=0).degrade_banner_after
    with pytest.raises(OrchestratorConfigError, match="must be an object"):
        orchestrator.gate_policy_of([1])
    with pytest.raises(ValueError):                                     # GatePolicy's ValidationError: serve's exit 2
        orchestrator.gate_policy_of({**AUTO, "max_level": "L4"})


# --- the settings (pg) --------------------------------------------------------------------------------------------------------


async def sql(dsn, query, params=()):
    from ds_agents.db.pool import connect
    async with await connect(dsn, autocommit=True) as conn:
        cur = await conn.execute(query, params)
        return await cur.fetchall() if cur.description else []


@pytest.mark.parametrize("key", KEYS)
async def test_a_missing_setting_names_its_key(pg_conn, key):
    await pg_conn.execute("DELETE FROM core.settings WHERE key = %s", (key,))
    with pytest.raises(OrchestratorConfigError, match=f"core.settings has no {key}"):
        await orchestrator.m5_settings(pg_conn)


async def test_a_timeout_that_is_not_an_integer_fails(pg_conn):
    await pg_conn.execute("UPDATE core.settings SET value = 'true'::jsonb WHERE key = 'deviation.timeout_s'")
    with pytest.raises(OrchestratorConfigError, match="deviation.timeout_s must be an integer"):
        await orchestrator.m5_settings(pg_conn)


async def test_an_unknown_or_missing_auto_approve_key_fails_naming_it(pg_conn):
    await pg_conn.execute("UPDATE core.settings SET value = value || '{\"extra\": 1}'::jsonb WHERE key = 'gates.auto_approve'")
    with pytest.raises(OrchestratorConfigError, match="unknown key extra"):
        await orchestrator.m5_settings(pg_conn)
    await pg_conn.execute("UPDATE core.settings SET value = (value - 'extra') - 'confirmatory' WHERE key = 'gates.auto_approve'")
    with pytest.raises(OrchestratorConfigError, match="has no confirmatory"):
        await orchestrator.m5_settings(pg_conn)


async def test_the_values_land_in_the_deps_the_planner_and_the_policy(pg_dsn, fresh_tools, monkeypatch):
    monkeypatch.setattr(registry, "current_config", lambda: SimpleNamespace(providers={}))
    monkeypatch.setattr("ds_agents.plan.catalogue.load_catalogue", lambda root: CATALOGUE)
    for key, value in (("method_choice.timeout_s", "111"), ("deviation.timeout_s", "222"), ("check_gate.timeout_s", "333"),
                       ("gates.auto_approve", '{"max_usd": 1.25, "max_level": "L2", "confirmatory": true, '
                                              '"report_auto_window_s": 44}')):
        await sql(pg_dsn, "UPDATE core.settings SET value = %s::jsonb WHERE key = %s", (value, key))
    pool = make_pool(pg_dsn, name="t", max_size=1)
    await pool.open()
    try:
        program = await orchestrator._default_program(pool)
    finally:
        await pool.close()
    deps = program.deps
    assert (deps.check_gate_timeout_s, deps.deviation_timeout_s) == (333, 222)
    assert deps.method_select.func is select_method and deps.method_select.keywords == {"timeout_s": 111}
    t2 = program.intake._t2
    assert t2.runtime is deps and t2.planner.select is deps.method_select and t2.policy is program.intake._t1.policy
    assert t2.planner.gate_policy == GatePolicy(auto_approve_max_usd=1.25, auto_approve_max_level="L2",
                                                auto_approve_confirmatory=True, report_auto_window_s=44)
    assert t2.planner.charters_dir == Path(orchestrator.__file__).resolve().parent.parent / "agents" / "charters"
    assert t2.planner.images is orchestrator._current_images
    assert t2.planner.params_timeout_s == program.intake._t1.params_timeout_s


# --- serve() (pg): one Worker, its replanner ---------------------------------------------------------------------------------


class Stop(Exception):
    pass


@pytest.fixture
def served(monkeypatch, engines, fresh_tools, tmp_path):  # noqa: F811
    built = []

    class FakeWorker:
        def __init__(self, substrate, program, **kw):
            self.program, self.kw = program, kw
            built.append(self)

        async def run(self):
            raise Stop()

        def counters(self):
            return {}

    class FakeSubstrate_:
        def __init__(self, *a, **kw):
            pass

        async def launch(self):
            pass

        async def close(self):
            pass

    monkeypatch.setattr(orchestrator, "Worker", FakeWorker)
    monkeypatch.setattr(orchestrator, "ReconcilerSubstrate", FakeSubstrate_)
    monkeypatch.setattr("ds_agents.plan.catalogue.load_catalogue", lambda root: CATALOGUE)
    monkeypatch.delenv("DSA_TELEGRAM_ALLOWED_USER_ID", raising=False)
    monkeypatch.setenv("DS_AGENTS_HOME", str(tmp_path / "home"))           # never the real home; the publisher task needs
    monkeypatch.setenv("DSA_PATHS_VIEW", "container")                       # the container view for its projects folder
    return built


def config(pg_dsn, tmp_path) -> OrchestratorConfig:
    return OrchestratorConfig(conninfo=pg_dsn, cas_root=tmp_path, tag_key=bytes(32))


async def test_serve_builds_one_worker_whose_replanner_is_a_plan_replanner(pg_dsn, tmp_path, served):
    with pytest.raises(Stop):
        await orchestrator.serve(config(pg_dsn, tmp_path), blobs=LocalCas(tmp_path / "cas"), probes=dict)
    (worker,) = served
    assert isinstance(worker.kw["replanner"], PlanReplanner)
    assert isinstance(worker.program.intake._t2, T2Support)


async def test_an_injected_program_still_gets_the_replanner(pg_dsn, tmp_path, served):
    with pytest.raises(Stop):
        await orchestrator.serve(config(pg_dsn, tmp_path), program=IntakeProgram(), blobs=LocalCas(tmp_path / "cas"),
                                 probes=dict)
    (worker,) = served
    assert isinstance(worker.kw["replanner"], PlanReplanner)


@pytest.mark.parametrize("key", KEYS)
async def test_a_missing_setting_fails_serve_with_exit_2_naming_it(pg_dsn, tmp_path, served, key):
    await sql(pg_dsn, "DELETE FROM core.settings WHERE key = %s", (key,))
    with pytest.raises(OrchestratorExit) as err:
        await orchestrator.serve(config(pg_dsn, tmp_path), blobs=LocalCas(tmp_path / "cas"), probes=dict)
    assert err.value.code == 2 and key in str(err.value) and served == []


# --- T1 replans (item 8): repair returns None over a T1 parent ------------------------------------------------------------------


def test_repair_over_a_t1_parent_is_none_for_a_run_time_choice():
    plan, selection, content = parent_case()
    runtime_choice = plan.model_copy(update={"tier": "T1", "choices": ()})
    assert repair(runtime_choice, (FAILED,), selection=selection.model_copy(update={"tier": "T1"}), engines=SNAPSHOT,
                  catalogue=content, context=CONTEXT) is None


def test_repair_over_a_t1_parent_is_none_for_a_compile_time_choice_with_a_next_alternative():
    plan, selection, content = parent_case()
    (built,) = plan.choices
    assert built.selected["fallback"] != "none"                          # it has a next alternative
    t1 = plan.model_copy(update={"tier": "T1"})
    assert repair(t1, (FAILED,), selection=selection.model_copy(update={"tier": "T1"}), engines=SNAPSHOT, catalogue=content,
                  context=CONTEXT) is None                # the replan record is C007 at T1


# --- the T1 compile pins its prompts (item 5) ---------------------------------------------------------------------------------


async def t1_plan(catalogue, monkeypatch):  # noqa: F811
    async def resolve(cfg, profile):
        return SNAPSHOT
    monkeypatch.setattr(intake.registry, "resolve_snapshot", resolve)
    monkeypatch.setattr(intake.registry, "current_config", lambda: None)
    fake = T1Fake(classify=[classify_reply(HYP, params={HYP: {"rows": 5, "paired": True}})])
    program, ctx = await stub(fake, catalogue)
    result = await program.run_step(ctx)
    recorder = await Recorder(monkeypatch).run(result)
    return recorder.plan


async def test_a_t1_compile_pins_the_analyst_charter_its_desk_and_the_protocol(catalogue, monkeypatch):  # noqa: F811
    plan = await t1_plan(catalogue, monkeypatch)
    charters = Path(intake.__file__).parent / "charters"
    from ds_agents.agents.prompts import prompt_digests
    digests = prompt_digests(charters)
    assert {name for name, _ in plan.pins.prompts} == {"charter:analyst", "desk:analyst.statistics", "protocol"}
    assert all(digests[name] == sha for name, sha in plan.pins.prompts)


async def test_a_t1_run_whose_charter_changed_after_compile_fails_prompt_changed(catalogue, monkeypatch, tmp_path):  # noqa: F811
    plan = await t1_plan(catalogue, monkeypatch)
    changed = tmp_path / "charters"
    changed.mkdir()
    real = Path(intake.__file__).parent / "charters" / "analyst.md"
    (changed / "analyst.md").write_bytes(real.read_bytes() + b"\nOne more line after a deploy.\n")
    assert pinned_text(plan, real.parent, "analyst.md", "charter:analyst") is not None
    with pytest.raises(StepKindUnavailable, match="prompt_changed:charter:analyst"):
        pinned_text(plan, changed, "analyst.md", "charter:analyst")


# --- dsa replay --audit: the recorded policy (pg) -----------------------------------------------------------------------------

RECORDED = GatePolicy(auto_approve_max_usd=3.0)
CLASSIFY_T2 = {"tier": "T2", "confidence": 0.9, "cookbook_candidates": [{"id": "db.select_engine", "score": 0.9}]}


@pytest.fixture
def replay_world(monkeypatch, fresh_tools, tmp_path, make):  # noqa: F811  (make patches the event appends)
    async def resolve(cfg, profile):
        return ENGINES
    monkeypatch.setattr(intake.registry, "resolve_snapshot", resolve)
    monkeypatch.setattr(registry, "current_config", lambda: SimpleNamespace(providers={}))
    monkeypatch.setattr(orchestrator, "_current_images", lambda: {"ds-py": IMAGE})
    monkeypatch.setattr("ds_agents.plan.catalogue.load_catalogue", lambda root: CATALOGUE)
    monkeypatch.setattr(cli_replay, "paths", lambda: SimpleNamespace(cookbooks=tmp_path / "content" / "cookbooks"))
    state = SimpleNamespace(journal=None, cas=tmp_path / "cas", outcomes=[])
    state.cas.mkdir()

    async def load(conn, run_id):
        return state.journal
    monkeypatch.setattr(cli_replay, "load_journal", load)
    real = planner.plan_t2

    async def spy(ctx, **kw):
        state.outcomes.append(await real(ctx, **kw))
        return state.outcomes[-1]
    monkeypatch.setattr(planner, "plan_t2", spy)
    return state


async def record_t2_intake(state, policy: GatePolicy):
    roles = Roles(intake_classify=[CLASSIFY_T2], plan_draft=[DRAFT], plan_review=passing())
    deps = orchestrator.production_deps(catalogue=CATALOGUE, acomplete=roles)
    t1 = orchestrator.t1_support(CATALOGUE)
    program = IntakeProgram(acomplete=roles, t1=t1, t2=orchestrator.t2_support(deps, t1, policy))
    blobs = MemoryBlobs()
    first = snap(request={"text": "which database engine?", "actor": "telegram:42"}, tier="T0")
    boot = await program.bootstrap(first, blobs)
    run = replace(first, engines_snapshot=boot.engines_snapshot, revision=boot.revision)
    plan, sub = run.revision, FakeSubstrate()
    key = step_key(plan=plan, step_id=STEP_ID, inputs={}, image=None)
    ctx = FakeStepContext(sub, run, plan, plan.steps[0], attempt=1, step_key=key, blobs=blobs, ledger=Ledger())
    result = await program.run_step(ctx)
    assert result.status == "succeeded" and state.outcomes[-1].kind == "proposed"
    calls, cas = {}, LocalCas(state.cas)
    for n in (1, 2, 3):
        row = sub.journal[call_key(run_id=run.run_id, step_key=key, attempt=1, call_seq=n)]
        sha = await blobs.put_bytes(row.response)
        seconds = await ctx.call_seconds(n + 1) - await ctx.call_seconds(n)
        calls[(1, STEP_ID, 1, n)] = CallRow(call_key(run_id=run.run_id, step_key=key, attempt=1, call_seq=n), row.status,
                                           row.request_sha256, sha, row.error, seconds)
    for data in blobs.blobs.values():
        await cas.put_bytes(data)
    attempt = AttemptRow(1, STEP_ID, 1, "succeeded", key, "interactive", substrate_ref(run.run_id, 1, STEP_ID, 1), result.outputs,
                         None, None, None)
    state.journal = Journal(run=replace(run, attempts=(attempt,), tier="T2"), plans={1: plan}, calls=calls, gates={}, answers={},
                            outbox=(), exhausted={})
    return run, state.outcomes[-1].plan


async def seed_db(dsn, run, plan2=None):
    await sql(dsn, "INSERT INTO core.projects (id, title) VALUES ('demo', 'Demo') ON CONFLICT (id) DO NOTHING")
    await sql(dsn, "INSERT INTO core.runs (id, project_id, tier, status, title, request, origin, data_policy, engines_profile) "
                   "VALUES (%s, 'demo', 'T2', 'awaiting_gate', 'a run', %s, 'telegram', 'cloud_ok', 'test')",
              (run.run_id, Jsonb(dict(run.request))))
    await sql(dsn, "INSERT INTO core.plan_revisions (run_id, revision, digest, ir, reason, status) VALUES (%s, 1, %s, %s, "
                   "'intake', 'approved')", (run.run_id, plan_digest(run.revision), Jsonb(run.revision.model_dump(mode="json"))))
    if plan2 is not None:
        await sql(dsn, "INSERT INTO core.plan_revisions (run_id, revision, parent_revision, digest, ir, reason, status) "
                       "VALUES (%s, 2, 1, %s, %s, 't2', 'gated')",
                  (run.run_id, plan_digest(plan2), Jsonb(plan2.model_dump(mode="json"))))
        data = {"revision": 2, "digest": plan_digest(plan2), "parent_revision": 1, "reason": "t2"}
        from ds_agents.db.pool import connect
        from ds_agents.events.append import append_event
        async with await connect(dsn) as conn:
            await append_event(conn, run.run_id, "plan.revision_proposed", actor="service:orchestrator", data=data)
            await conn.commit()


async def test_a_replayed_t2_intake_uses_the_recorded_policy_and_a_changed_setting_leaves_the_digest_equal(
        pg_dsn, replay_world, monkeypatch):
    run, recorded = await record_t2_intake(replay_world, RECORDED)
    assert recorded.policy == RECORDED
    await seed_db(pg_dsn, run, recorded)
    await sql(pg_dsn, "UPDATE core.settings SET value = '{\"max_usd\": 9.5, \"max_level\": \"L2\", \"confirmatory\": true, "
                      "\"report_auto_window_s\": 7}'::jsonb WHERE key = 'gates.auto_approve'")
    monkeypatch.setenv("DSA_DB_URL", pg_dsn)
    audit = await cli_replay._audit(run.run_id, None, str(replay_world.cas))
    assert audit.report.ok and audit.provider_calls == 0
    assert cli_replay._counts(audit) == (3, 3, 2, 2)
    replayed = replay_world.outcomes[-1].plan
    assert plan_digest(replayed) == plan_digest(recorded) and replayed.policy == RECORDED
    changed = recorded.model_copy(update={"policy": GatePolicy(auto_approve_max_usd=9.5)})
    assert plan_digest(changed) != plan_digest(recorded)                # the policy is in the digest: the case can fail


async def test_a_recorded_digest_that_disagrees_with_its_revision_is_a_setup_error(pg_dsn, replay_world, monkeypatch):
    run, recorded = await record_t2_intake(replay_world, RECORDED)
    await seed_db(pg_dsn, run, recorded)
    await sql(pg_dsn, "UPDATE core.plan_revisions SET digest = %s WHERE run_id = %s AND revision = 2", ("0" * 64, run.run_id))
    monkeypatch.setenv("DSA_DB_URL", pg_dsn)
    with pytest.raises(cli_replay.AuditSetupError, match="digest"):
        await cli_replay._audit(run.run_id, None, str(replay_world.cas))


async def test_a_t2_attempt_that_proposed_nothing_reads_the_setting_and_a_deleted_key_exits_2_naming_it(
        pg_dsn, replay_world, monkeypatch, capsys):
    run, _ = await record_t2_intake(replay_world, RECORDED)
    await seed_db(pg_dsn, run)                                          # no plan.revision_proposed: none or cancelled
    monkeypatch.setenv("DSA_DB_URL", pg_dsn)
    seen = []
    real = cli_replay._default_program

    def spy(deps, gate_policy=None, **kw):
        seen.append(gate_policy)
        return real(deps, gate_policy, **kw)
    monkeypatch.setattr(cli_replay, "_default_program", spy)
    await sql(pg_dsn, "UPDATE core.settings SET value = '{\"max_usd\": 9.5, \"max_level\": \"L2\", \"confirmatory\": true, "
                      "\"report_auto_window_s\": 7}'::jsonb WHERE key = 'gates.auto_approve'")
    await cli_replay._audit(run.run_id, None, str(replay_world.cas))
    assert seen[-1] == GatePolicy(auto_approve_max_usd=9.5, auto_approve_max_level="L2", auto_approve_confirmatory=True,
                                  report_auto_window_s=7)
    await sql(pg_dsn, "DELETE FROM core.settings WHERE key = 'gates.auto_approve'")
    code = await asyncio.to_thread(cli_replay._replay, Namespace(run=run.run_id, program=None, cas=str(replay_world.cas)))
    err = capsys.readouterr().err
    assert code == 2 and "gates.auto_approve" in err


async def test_a_pre_m511_run_classified_t2_that_failed_tier_unavailable_still_replays_clean(pg_dsn, replay_world, monkeypatch):
    """Recorded before M5-11 (no T2 support): the attempt never took the T2 branch, so the audit must not re-drive it with one."""
    roles = Roles(intake_classify=[CLASSIFY_T2])
    program = IntakeProgram(acomplete=roles, t1=orchestrator.t1_support(CATALOGUE))
    blobs = MemoryBlobs()
    first = snap(request={"text": "which database engine?", "actor": "telegram:42"}, tier="T0")
    boot = await program.bootstrap(first, blobs)
    run = replace(first, engines_snapshot=boot.engines_snapshot, revision=boot.revision)
    plan, sub = run.revision, FakeSubstrate()
    key = step_key(plan=plan, step_id=STEP_ID, inputs={}, image=None)
    ctx = FakeStepContext(sub, run, plan, plan.steps[0], attempt=1, step_key=key, blobs=blobs, ledger=Ledger())
    result = await program.run_step(ctx)
    assert result.status == "failed" and result.error.message.startswith("tier_unavailable:T2")
    ck = call_key(run_id=run.run_id, step_key=key, attempt=1, call_seq=1)
    row = sub.journal[ck]
    sha = await blobs.put_bytes(row.response)
    seconds = await ctx.call_seconds(2) - await ctx.call_seconds(1)
    calls = {(1, STEP_ID, 1, 1): CallRow(ck, row.status, row.request_sha256, sha, row.error, seconds)}
    cas = LocalCas(replay_world.cas)
    for data in blobs.blobs.values():
        await cas.put_bytes(data)
    attempt = AttemptRow(1, STEP_ID, 1, "failed", key, "interactive", substrate_ref(run.run_id, 1, STEP_ID, 1), (),
                         result.error, None, None)
    replay_world.journal = Journal(run=replace(run, attempts=(attempt,), tier="T2"), plans={1: plan}, calls=calls, gates={},
                                   answers={}, outbox=(), exhausted={})
    await seed_db(pg_dsn, run)
    monkeypatch.setenv("DSA_DB_URL", pg_dsn)
    audit = await cli_replay._audit(run.run_id, None, str(replay_world.cas))
    assert audit.report.ok and replay_world.outcomes == []
