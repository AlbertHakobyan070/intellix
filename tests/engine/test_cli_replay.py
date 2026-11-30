"""`dsa replay --program/--cas` (docs/contracts/M3b.md §11.3, amended for B-47 / L-71): `cli_replay.py`.

A journal is lifted from the runtime test rig over a one-call fixture program (`fixture_program`), the way a program other than
the production `PlanProgram` makes a run. The command is driven through `_replay` with the connection and the journal reader
replaced, except in the one `pg` test, which reads a real throwaway database.
"""
from __future__ import annotations

import hashlib
from argparse import Namespace
from dataclasses import replace
from types import SimpleNamespace

import pytest

from ds_agents import cli_replay, llm
from ds_agents.artifacts.cas import LocalCas
from ds_agents.config import Paths
from ds_agents.engine.journal import CallRow, Journal
from ds_agents.engine.program import AttemptRow, StepResult
from ds_agents.engine.substrate import CallSpec
from ds_agents.plan.canonical import call_key, jcs, substrate_ref
from ds_agents.redact import scrub
from ds_agents.tools import registry as tools
from tests.engine.test_runtime import KEY, RUN, SID, make  # noqa: F401

PROGRAM = "tests.engine.test_cli_replay"
REF = substrate_ref(RUN, 1, SID, 1)


class OneCall:
    """The fixture program: one durable call whose request comes from the step, nothing else."""

    def __init__(self, deps, *, ask_provider: bool = False) -> None:
        self.deps, self.ask_provider = deps, ask_provider

    async def run_step(self, ctx) -> StepResult:
        if self.ask_provider:
            try:
                await self.deps.acomplete("specialist.reason", [], engines=None, data_policy="cloud_ok")
            except RuntimeError:
                pass                                        # swallowed, so only the count can fail the audit
        spec = CallSpec(run_id=ctx.run.run_id, revision=ctx.plan.revision, step_id=ctx.step.id, attempt=ctx.attempt, call_seq=1,
                        step_key=ctx.step_key, kind="tool", name="fixture.call", side_effect="L0",
                        request=request_of(ctx.step.id))

        async def thunk():
            raise AssertionError("a replay never runs a thunk")
        await ctx.durable_call(spec, thunk)
        return StepResult("succeeded")


class NoCall:
    async def run_step(self, ctx) -> StepResult:
        return StepResult("succeeded")


def request_of(step_id: str) -> dict:
    return {"step": step_id}


def fixture_program(deps):
    return OneCall(deps)


def provider_asking_program(deps):
    return OneCall(deps, ask_provider=True)


def no_call_program(deps):
    return NoCall()


class OwnClient(OneCall):
    """Reaches a provider through the facade, not through the deps it was given."""

    async def run_step(self, ctx):
        try:
            await llm.acomplete("specialist.reason", [], data_policy="cloud_ok")
        except RuntimeError:
            pass
        return await super().run_step(ctx)


def own_client_program(deps):
    return OwnClient(deps)


def not_a_program(deps):
    return "a string"


def raising_factory(deps):
    raise ValueError("no such fixture")


NOT_CALLABLE = 3


async def lifted(rig, cas_dir):
    """The journal a `OneCall` run leaves: one `ok` tool call whose body is in the CAS at `cas_dir`."""
    sha = await LocalCas(cas_dir).put_bytes(b'{"step": "done"}')
    request = hashlib.sha256(jcs(scrub(request_of(SID)))).hexdigest()
    row = CallRow(call_key(run_id=RUN, step_key=KEY, attempt=1, call_seq=1), "ok", request, sha, None, 0.0)
    attempt = AttemptRow(1, SID, 1, "succeeded", KEY, "interactive", REF, (), None, None, None)
    return Journal(run=replace(rig.run, attempts=(attempt,)), plans={1: rig.plan}, calls={(1, SID, 1, 1): row}, gates={},
                   answers={}, outbox=(), exhausted={})


@pytest.fixture
def wired(monkeypatch, tmp_path):
    """The command's collaborators replaced; `wired.journal` is what `load_journal` returns."""
    state = SimpleNamespace(journal=None)
    from ds_agents.knowledge import argus_client, evidence, noetrix, router
    from ds_agents.services import librarian
    from ds_agents.tools import data_tools
    knowledge_tools = [n for m in (noetrix, data_tools, argus_client, evidence, router, librarian) for n in m.TOOLS]
    for name in ("report.render", *knowledge_tools):             # recorded, then removed: the undo drops what production_deps and
        monkeypatch.setitem(tools._IMPLS, name, None)            # knowledge.setup register, in the table a test installed too
        tools._IMPLS.pop(name)

    class Conn:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

    async def connect(_):
        return Conn()

    async def load(conn, run_id):
        return state.journal

    monkeypatch.setattr(cli_replay, "connect", connect)
    monkeypatch.setattr(cli_replay, "conninfo_from_env", lambda name: "dsn")
    monkeypatch.setattr(cli_replay, "load_journal", load)
    monkeypatch.setattr(cli_replay, "paths", lambda: Paths(tmp_path / "home"))               # the host view
    monkeypatch.setattr("ds_agents.plan.catalogue.load_catalogue", lambda root: SimpleNamespace(root=root))
    state.cas = tmp_path / "cas"
    state.cas.mkdir()
    return state


def run(program=None, cas=None):
    return cli_replay._replay(Namespace(run="run_x", program=program, cas=str(cas) if cas else None))


# --- program selection --------------------------------------------------------------------------------------------------------


async def test_a_fixture_program_run_replays_with_its_program_and_passes_with_counts(make, wired, capsys):  # noqa: F811
    import asyncio

    wired.journal = await lifted(make(), wired.cas)
    assert await asyncio.to_thread(run, f"{PROGRAM}:fixture_program", wired.cas) == 0
    out = capsys.readouterr().out
    assert out.splitlines()[0].startswith("ok") and f"program {PROGRAM}:fixture_program;" in out
    assert out.splitlines()[-1].endswith("calls compared 1, request sha256 equal 1, artifacts compared 0, "
                                         "artifact sha256 equal 0, provider calls 0")


async def test_the_default_program_on_a_fixture_run_fails_as_before(make, wired, capsys):  # noqa: F811
    import asyncio

    wired.journal = await lifted(make(), wired.cas)
    assert await asyncio.to_thread(run, None, wired.cas) == 1
    out = capsys.readouterr().out
    assert out.startswith("DIFF") and "PlanProgram (default)" in out


@pytest.mark.parametrize("module", ["boom", "syntax"])
def test_a_program_module_that_fails_at_import_is_exit_2(wired, capsys, tmp_path, monkeypatch, module):
    (tmp_path / "b47_boom.py").write_text("raise ValueError('no')\n")
    (tmp_path / "b47_syntax.py").write_text("def f(:\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    assert run(f"b47_{module}:f", wired.cas) == 2
    err = capsys.readouterr().err
    assert err.startswith("replay: --program") and "Traceback" not in err


@pytest.mark.parametrize("spec", [
    "nocolon", ":f", f"{PROGRAM}:", "no_such_module_xyz:f", f"{PROGRAM}:missing", f"{PROGRAM}:NOT_CALLABLE",
    f"{PROGRAM}:not_a_program", f"{PROGRAM}:raising_factory", f"{PROGRAM}:a:b",
])
def test_a_bad_program_value_is_exit_2_with_a_message_and_no_traceback(wired, capsys, spec):
    assert run(spec, wired.cas) == 2
    err = capsys.readouterr().err
    assert err.startswith("replay: --program") and "Traceback" not in err


# --- the CAS ------------------------------------------------------------------------------------------------------------------


def test_on_the_host_without_cas_the_message_names_the_container_and_the_flag(wired, capsys):
    assert run() == 2
    err = capsys.readouterr().err
    assert "orchestrator" in err and "docker compose -p" in err and "--cas" in err and "Traceback" not in err


def test_a_cas_that_is_not_a_directory_is_exit_2(wired, capsys, tmp_path):
    assert run(None, tmp_path / "nowhere") == 2
    assert "--cas" in capsys.readouterr().err


# --- what counts as compared --------------------------------------------------------------------------------------------------


async def test_an_audit_that_compared_nothing_exits_1_saying_so(make, wired, capsys):  # noqa: F811
    import asyncio

    journal = await lifted(make(), wired.cas)
    wired.journal = replace(journal, calls={})
    assert await asyncio.to_thread(run, f"{PROGRAM}:no_call_program", wired.cas) == 1
    assert "nothing compared" in capsys.readouterr().err


async def test_a_provider_call_fails_the_audit_even_when_the_program_swallows_it(make, wired, capsys):  # noqa: F811
    import asyncio

    wired.journal = await lifted(make(), wired.cas)
    assert await asyncio.to_thread(run, f"{PROGRAM}:provider_asking_program", wired.cas) == 1
    captured = capsys.readouterr()
    assert "provider calls 1" in captured.out and "provider call" in captured.err


async def test_a_program_that_uses_the_llm_facade_directly_fails_the_audit(make, wired, monkeypatch, capsys):  # noqa: F811
    import asyncio

    async def real(*a, **k):
        raise AssertionError("the real facade was reached")
    monkeypatch.setattr(llm, "acomplete", real)
    wired.journal = await lifted(make(), wired.cas)
    assert await asyncio.to_thread(run, f"{PROGRAM}:own_client_program", wired.cas) == 1
    assert "provider calls 1" in capsys.readouterr().out
    assert llm.acomplete is real                                    # the patch is undone


async def test_a_cas_without_the_recorded_blobs_is_exit_2_not_a_divergence(make, wired, tmp_path, capsys):  # noqa: F811
    import asyncio

    wired.journal = await lifted(make(), wired.cas)
    empty = tmp_path / "empty_cas"
    empty.mkdir()
    assert await asyncio.to_thread(run, f"{PROGRAM}:fixture_program", empty) == 2
    err = capsys.readouterr().err
    assert "--cas" in err and "Traceback" not in err


async def test_artifacts_are_counted_when_a_succeeded_attempt_has_outputs(make, wired, capsys):  # noqa: F811
    journal = await lifted(make(), wired.cas)
    sha =await LocalCas(wired.cas).put_bytes(b"artifact")
    out = SimpleNamespace(name="o", sha256=sha)
    attempt = replace(journal.run.attempts[0], outputs=(out,))
    audit = cli_replay.Audit(
        SimpleNamespace(attempts=(SimpleNamespace(revision=1, step_id=SID, attempt=1, ok=True, replayed=True),)),
        replace(journal, run=replace(journal.run, attempts=(attempt,))), "p", 0)
    assert cli_replay._counts(audit) == (1, 1, 1, 1)
    bad = SimpleNamespace(attempts=(SimpleNamespace(revision=1, step_id=SID, attempt=1, ok=False, replayed=True),))
    assert cli_replay._counts(replace_audit(audit, bad)) == (0, 0, 0, 0)         # a diverged attempt states no comparison


def replace_audit(audit, report):
    return cli_replay.Audit(report, audit.journal, audit.program, audit.provider_calls)


# --- a real database ----------------------------------------------------------------------------------------------------------


async def test_pg_the_command_reads_a_real_journal_and_replays_it_with_the_named_program(env, monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(tools, "_IMPLS", dict(tools._IMPLS))
    import asyncio

    from tests.engine.substrate_child import seven_plan

    cas = tmp_path / "cas"
    cas.mkdir()
    sha = await LocalCas(cas).put_bytes(b'{"step": "done"}')
    run_id, plan = await env.plan_run(1, seven_plan)
    step = plan.steps[0].id
    await env.sql("INSERT INTO core.step_attempts (run_id, revision, step_id, attempt, step_key, status, substrate_ref, "
                  "resource) VALUES (%s, 1, %s, 1, %s, 'succeeded', %s, 'interactive')",
                  (run_id, step, "a" * 64, substrate_ref(run_id, 1, step, 1)))
    await env.sql("INSERT INTO core.journal (call_key, run_id, revision, step_id, attempt, call_seq, kind, name, side_effect, "
                  "request_sha256, response_sha256, status, epoch, finished_at) "
                  "VALUES (%s, %s, 1, %s, 1, 1, 'tool', 'fixture.call', "
                  "'L0', %s, %s, 'ok', 1, now())",
                  (call_key(run_id=run_id, step_key="a" * 64, attempt=1, call_seq=1), run_id, step,
                   hashlib.sha256(jcs(scrub(request_of(step)))).hexdigest(), sha))
    monkeypatch.setenv("DSA_DB_URL", env.dsn)
    monkeypatch.setattr(cli_replay, "paths", lambda: Paths(tmp_path / "home"))
    monkeypatch.setattr("ds_agents.plan.catalogue.load_catalogue", lambda root: SimpleNamespace(root=root))
    code = await asyncio.to_thread(cli_replay._replay, Namespace(run=run_id, program=f"{PROGRAM}:fixture_program", cas=str(cas)))
    assert code == 0, capsys.readouterr()
    assert "calls compared 1, request sha256 equal 1" in capsys.readouterr().out


def test_the_l6_leg_1_factory_builds_l3s_program_from_the_deps_it_is_given():
    """M3b §13 L6 leg 1 names `tests.engine.substrate_child:seven_program`: it must use the counted deps, not its own."""
    from ds_agents.engine.runtime import RuntimeDeps
    from tests.engine.substrate_child import LIVE_SCALE, NO_CONTENT, FixtureProgram

    deps = RuntimeDeps(catalogue=NO_CONTENT)
    program = cli_replay._load_program("tests.engine.substrate_child:seven_program", deps)
    assert isinstance(program, FixtureProgram)
    assert program.deps is deps and program.scale == LIVE_SCALE
    plan = program.plan_of("run_00000000000000000000000001")
    assert plan.policy.auto_approve_max_usd == 0.0 and len(plan.steps) == 7
