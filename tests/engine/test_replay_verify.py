"""Independent verification of M3-5 (L-67): the audit's core claim, and the fixes whose reverts left test_replay.py green.

Each test below went red on a revert of exactly one line of `engine/replay.py`, `engine/journal.py` or `cli_replay.py` (named in
its docstring) and green on the shipped code.
"""
from __future__ import annotations

import asyncio
from argparse import Namespace
from dataclasses import replace
from types import SimpleNamespace

import pytest

from ds_agents import cli_replay
from ds_agents.engine import journal as journal_mod
from ds_agents.engine.journal import OutboxRow
from ds_agents.engine.program import AttemptRow, StepResult
from ds_agents.engine.replay import replay_attempt, replay_run
from ds_agents.events.models import AttemptError
from ds_agents.plan.canonical import call_key, substrate_ref
from tests.engine.test_replay import (  # noqa: F401
    KEY,
    REF,
    SID,
    Stub,
    hand_journal,
    recorded,
    replayer,
)
from tests.engine.test_runtime import Fake, make, submit, write  # noqa: F401


class Counting(Fake):
    """A replay-side provider that WOULD answer (scripted), so a call that slips through shows in `calls` and in the verdict."""


def scripted():
    return Counting(write(), submit())


# --- the audit's core claim ---------------------------------------------------------------------------------------------------


async def test_probe_one_byte_of_difference_in_a_request_fails_the_audit_and_issues_no_call(make):  # noqa: F811
    rig = make()
    _, journal, _ = await recorded(rig, Fake(write(), submit()))
    charter = rig.tmp / "charters" / "analyst.md"
    assert charter.read_text(encoding="utf-8") == "You are the analyst."
    charter.write_text("You are the analyst!", encoding="utf-8")                      # one byte: "." -> "!"
    fake = scripted()
    from ds_agents.engine.plan_program import PlanProgram

    report = await replay_run(PlanProgram(rig.deps(fake)), journal, rig.blobs)
    assert not report.ok
    (only,) = report.attempts
    assert not only.ok and SID in only.reason and "call 1" in only.reason and "recorded request" in only.reason
    assert fake.calls == []                                                           # the scripted provider was never reached


async def test_probe_one_flipped_hex_digit_in_the_journaled_request_hash_fails_the_audit(make):  # noqa: F811
    rig = make()
    _, journal, _ = await recorded(rig, Fake(write(), submit()))
    row = journal.calls[(1, SID, 1, 2)]
    flipped = ("0" if row.request_sha256[0] != "0" else "1") + row.request_sha256[1:]
    bad = replace(journal, calls={**journal.calls, (1, SID, 1, 2): replace(row, request_sha256=flipped)})
    fake = scripted()
    from ds_agents.engine.plan_program import PlanProgram

    report = await replay_run(PlanProgram(rig.deps(fake)), bad, rig.blobs)
    assert not report.ok and "call 2" in report.attempts[0].reason and fake.calls == []


async def test_probe_the_command_exits_1_naming_step_and_call_for_a_one_byte_difference(make, monkeypatch, capsys):  # noqa: F811
    rig = make()
    _, journal, _ = await recorded(rig, Fake(write(), submit()))
    (rig.tmp / "charters" / "analyst.md").write_text("You are the analyst!", encoding="utf-8")
    from ds_agents.engine.plan_program import PlanProgram

    async def audit(run_id, program=None, cas=None):
        report = await replay_run(PlanProgram(rig.deps(scripted())), journal, rig.blobs)
        return cli_replay.Audit(report, journal, "p", 0)

    monkeypatch.setattr(cli_replay, "_audit", audit)
    assert await asyncio.to_thread(cli_replay._replay, Namespace(run="run_x", program=None, cas=None)) == 1
    out = capsys.readouterr().out
    assert out.startswith("DIFF") and SID in out and "call 1" in out


async def test_probe_a_missing_row_never_reaches_a_provider_that_would_answer(make):  # noqa: F811
    rig = make()
    _, journal, attempt = await recorded(rig, Fake(write(), submit()))
    from ds_agents.engine.plan_program import PlanProgram

    for gone in ((1, SID, 1, 1), (1, SID, 1, 2)):
        fake = scripted()
        short = replace(journal, calls={k: v for k, v in journal.calls.items() if k != gone})
        report = await replay_attempt(PlanProgram(rig.deps(fake)), short, attempt, rig.blobs)
        assert not report.ok and f"call {gone[3]}" in report.reason and fake.calls == []


# --- unguarded in test_replay.py ------------------------------------------------------------------------------------------------


async def test_a_hole_inside_the_journal_is_a_divergence_even_when_a_ledger_stop_is_recorded(make):  # noqa: F811
    """Revert: `self._budget_stop() if spec.call_seq > self._last_seq else None` -> `self._budget_stop()`.

    A refused call leaves no row, and that is only the end of the attempt; a row missing BEFORE the last journaled call is damage,
    and must not be read as the recorded budget stop (the old tests used a wall stop, which the stop-rule filter already hid)."""
    rig = make()
    _, journal, attempt = await recorded(rig, Fake(write(), submit()))
    stopped = replace(attempt, status="failed", error=AttemptError(failure="budget", message="m"))
    holed = replace(journal, calls={(1, SID, 1, 2): journal.calls[(1, SID, 1, 2)]},
                    exhausted={(1, SID, 1): ("llm_usd", 0.9, 1.0)})
    report = await replay_attempt(replayer(rig)[1], holed, stopped, rig.blobs)
    assert not report.ok and "call 1" in report.reason and "no row" in report.reason, report


async def test_a_request_holding_a_secret_shaped_string_replays_because_the_hash_is_over_the_scrubbed_request(make):  # noqa: F811
    """Revert: `jcs(scrub(spec.request))` -> `jcs(spec.request)` in `ReplayContext.durable_call`.

    The substrate journals the hash of the scrubbed request (substrate.py: `request`), so a replay that hashes the raw request
    would call every such run diverged."""
    rig = make()
    key = "sk-" + "a1B2c3D4" * 5
    (rig.tmp / "charters" / "analyst.md").write_text(f"You are the analyst. Key {key}", encoding="utf-8")   # in call 1's request
    result, journal, attempt = await recorded(rig, Fake(write(), submit()))
    assert result.status == "succeeded"
    fake, program = replayer(rig)
    assert (await replay_attempt(program, journal, attempt, rig.blobs)).ok and fake.calls == []


async def test_the_commands_program_has_no_provider_and_a_provider_call_fails_the_audit(make, monkeypatch, tmp_path):  # noqa: F811
    """Revert: `_no_provider` raising -> returning. `_audit` (the real wiring) was never run by a test."""
    from ds_agents.tools import registry as tools
    monkeypatch.setattr(tools, "_IMPLS", dict(tools._IMPLS))     # knowledge.setup(pool=None) registers tools: keep the table's own
    seen = {}

    class Conn:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

    async def connect(_):
        return Conn()

    async def load(conn, run_id):
        return SimpleNamespace(calls={}, run=SimpleNamespace(attempts=(), tier="T0"))

    async def replay(program, journal, blobs):
        seen.update(program=program, journal=journal, blobs=blobs)
        return "report"

    monkeypatch.setattr(cli_replay, "connect", connect)
    monkeypatch.setattr(cli_replay, "conninfo_from_env", lambda name: "dsn")
    monkeypatch.setattr(cli_replay, "load_journal", load)
    monkeypatch.setattr(cli_replay, "replay_run", replay)
    where = SimpleNamespace(cookbooks=tmp_path / "docs" / "cookbooks", cas=tmp_path / "cas")
    monkeypatch.setattr(cli_replay, "paths", lambda: where)
    monkeypatch.setattr("ds_agents.plan.catalogue.load_catalogue", lambda root: SimpleNamespace(root=root))
    assert (await cli_replay._audit("run_x")).report == "report" and seen["journal"].calls == {}
    acomplete = seen["program"].deps.acomplete
    assert seen["program"].intake._acomplete is acomplete
    with pytest.raises(RuntimeError, match="no provider call"):
        await acomplete("specialist.reason", [], engines=None, data_policy="cloud_ok")

    # and the audit turns that into a diff: a step that reaches the provider is `failed/error`, the record says `succeeded`
    rig = make()
    journal, _ = hand_journal(rig)
    done = AttemptRow(1, SID, 1, "succeeded", KEY, "interactive", REF, (), None, None, None)

    async def calls_provider(ctx):
        await acomplete("specialist.reason", [], engines=None, data_policy="cloud_ok")
        return StepResult("succeeded")

    report = await replay_attempt(Stub(calls_provider), journal, done, rig.blobs)
    assert not report.ok and "recorded succeeded, replayed failed" in report.reason


def test_outbox_identity_needs_the_same_kind():
    """Revert: drop `r.kind == kind` in `Journal.outbox_by_identity`."""
    ident_ = {"write": {"rows": 3}, "step_key": "k", "occurrence": 0}
    rows = (OutboxRow("a", "publish", "L3", "done", {"n": 1}, ident_), OutboxRow("b", "sql.write", "L3", "unknown", None, ident_))
    journal = SimpleNamespace(outbox=rows)
    got = journal_mod.Journal.outbox_by_identity(journal, "publish", "L3", ident_)
    assert [r.dedupe_key for r in got] == ["a"]


# --- the reader against a real database (pg) ----------------------------------------------------------------------------------


async def _seed(env):
    """A run with a finished, 7-second call; answered, open and cancelled questions; gateway and orchestrator outbox rows."""
    from psycopg.types.json import Jsonb

    from tests.engine.substrate_child import seven_plan

    run, plan = await env.plan_run(1, seven_plan)
    step = plan.steps[0].id
    key = call_key(run_id=run, step_key="a" * 64, attempt=1, call_seq=1)
    await env.sql("INSERT INTO core.step_attempts (run_id, revision, step_id, attempt, step_key, status, substrate_ref, "
                  "resource) VALUES (%s, 1, %s, 1, %s, 'failed', %s, 'interactive')",
                  (run, step, "a" * 64, substrate_ref(run, 1, step, 1)))
    await env.sql("INSERT INTO core.journal (call_key, run_id, revision, step_id, attempt, call_seq, kind, name, side_effect, "
                  "request_sha256, response_sha256, status, epoch, started_at, finished_at) "
                  "VALUES (%s, %s, 1, %s, 1, 1, 'llm', 'r', 'L0', %s, %s, 'ok', 1, now() - interval '7 seconds', now())",
                  (key, run, step, "b" * 64, "c" * 64))
    questions = ((1, "answered", {"option": "a"}), (2, "open", None), (3, "cancelled", None), (4, "defaulted", {"option": "b"}))
    for n, status, answer in questions:
        await env.sql("INSERT INTO core.questions (id, batch_id, run_id, question, status, answer) "
                      "VALUES (%s, 'b_1', %s, 'q?', %s, %s)",
                      (f"q_{'0' * 25}{n}", run, status, None if answer is None else Jsonb(answer)))
    for n, consumer in ((1, "gateway"), (2, "orchestrator")):
        await env.sql("INSERT INTO core.outbox (dedupe_key, kind, side_effect, consumer, run_id, payload, status) "
                      "VALUES (%s, 'tg.send', 'L1', %s, %s, %s, 'done')", (f"k{n}", consumer, run, Jsonb({"n": n})))
    return run, step


async def test_load_journal_filters_questions_and_outbox_and_measures_call_seconds(env):
    """Reverts: J3 (call seconds), J4 (question status filter), J5 (orchestrator-only outbox)."""
    from ds_agents.db.pool import connect

    run, step = await _seed(env)
    async with await connect(env.dsn) as conn:
        journal = await journal_mod.load_journal(conn, run)
    assert 6.5 < journal.calls[(1, step, 1, 1)].seconds < 30
    assert sorted(journal.answers) == [f"q_{'0' * 25}1", f"q_{'0' * 25}4"]
    assert [r.dedupe_key for r in journal.outbox] == ["k2"]


async def test_load_journal_runs_read_only_so_a_write_in_its_transaction_is_refused(env, monkeypatch):
    """Revert: `SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY` -> a writable level (J1). "Reading never writes"."""
    import psycopg

    from ds_agents.db.pool import connect

    run, _ = await _seed(env)
    monkeypatch.setattr(journal_mod, "_EXHAUSTED", "WITH u AS (UPDATE core.runs SET title = title WHERE id = %s RETURNING 1) "
                                                  "SELECT 'x', '{}'::jsonb FROM u")
    async with await connect(env.dsn) as conn:
        with pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
            await journal_mod.load_journal(conn, run)


async def test_load_journal_of_a_missing_run_raises_the_lookup_error_the_command_reports(env):
    """Revert: drop the explicit LookupError (an IndexError, itself a LookupError, would still pass `raises(LookupError)`)."""
    from ds_agents.db.pool import connect

    async with await connect(env.dsn) as conn:
        with pytest.raises(LookupError, match="does not exist"):
            await journal_mod.load_journal(conn, "run_" + "9" * 26)

