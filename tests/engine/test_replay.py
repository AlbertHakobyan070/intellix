"""Replay from the journal (docs/contracts/M3b.md §11.3; M3b-D34): `engine/journal.py`, `engine/replay.py`.

A step is recorded over `FakeStepContext` (the runtime's own fixtures, `test_runtime.py`), its journal is lifted into a `Journal`,
and `replay_attempt` runs the same program again over a `ReplayContext`. A replay serves everything from rows: the fake provider
counts 0 calls. One `pg` test reads a real database through `load_journal`.
"""
from __future__ import annotations

import asyncio
import random
import time
from argparse import Namespace
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from ds_agents.artifacts.cas import BlobNotFound
from ds_agents.engine.gates import GatePayload, L4Body, payload_sha256
from ds_agents.engine.journal import CallRow, GateRow, Journal, OutboxRow, load_journal
from ds_agents.engine.plan_program import PlanProgram
from ds_agents.engine.program import (
    AttemptRow,
    ExternalWrite,
    GateRequest,
    QuestionAnswer,
    QuestionBatch,
    QuestionItem,
    StepResult,
)
from ds_agents.engine.replay import AttemptReport, ReplayContext, ReplayDivergence, ReplayReport, replay_attempt, replay_run
from ds_agents.engine.substrate_reconciler import OutboxUnknown
from ds_agents.engines.ledger import BudgetExceeded
from ds_agents.events.models import AttemptError
from ds_agents.plan.canonical import call_key, substrate_ref
from ds_agents.plan.ir import GateDecision
from tests.engine.substrate_child import seven_plan
from tests.engine.test_runtime import KEY, RUN, SID, Fake, Turn, act, ident, make, submit, with_budget, write  # noqa: F401

REF = substrate_ref(RUN, 1, SID, 1)


async def recorded(rig, fake, *, ctx=None, **kw):
    """Run the step on the fake substrate; return its `StepResult` and the `Journal` of what it recorded."""
    ctx = ctx or rig.ctx()
    result = await rig.go(fake, ctx=ctx, **kw)
    await rig.flush(result)
    calls, n = {}, 1
    while (key := call_key(run_id=RUN, step_key=KEY, attempt=1, call_seq=n)) in rig.sub.journal:
        row = rig.sub.journal[key]
        sha = await rig.blobs.put_bytes(row.response) if row.response is not None else None
        seconds = await ctx.call_seconds(n + 1) - await ctx.call_seconds(n)
        calls[(1, SID, 1, n)] = CallRow(key, row.status, row.request_sha256, sha, row.error, seconds)
        n += 1
    failed = result.status != "succeeded"
    attempt = AttemptRow(1, SID, 1, "failed" if failed else "succeeded", KEY, "interactive", REF, result.outputs, result.error,
                         None, None)
    stops = rig.kinds("budget.exhausted")
    exhausted = {(1, SID, 1): (stops[0]["kind"], stops[0]["used"], stops[0]["cap"])} if stops else {}
    journal = Journal(run=replace(rig.run, attempts=(attempt,)), plans={1: rig.plan}, calls=calls, gates={}, answers={},
                      outbox=(), exhausted=exhausted)
    return result, journal, attempt


def replayer(rig):
    fake = Fake()                                   # scripted with nothing: a provider call would raise
    return fake, PlanProgram(rig.deps(fake))


# --- the acceptance table ----------------------------------------------------------------------------------------------------


async def test_a_recorded_run_replays_to_identical_artifact_digests_with_no_provider_call(make):  # noqa: F811
    rig = make()
    result, journal, attempt = await recorded(rig, Fake(write(), submit()))
    assert result.status == "succeeded" and result.outputs
    fake, program = replayer(rig)
    report = await replay_run(program, journal, rig.blobs)
    assert report.ok and [(a.step_id, a.attempt) for a in report.attempts] == [(SID, 1)], report
    assert fake.calls == []                                                  # 0 provider calls
    again = await program.run_step(ReplayContext(journal, attempt, rig.blobs))
    assert [o.sha256 for o in again.outputs] == [o.sha256 for o in result.outputs]


async def test_a_tampered_recorded_output_is_reported_as_differing_digests(make):  # noqa: F811
    rig = make()
    _, journal, attempt = await recorded(rig, Fake(write(), submit()))
    bad = replace(attempt, outputs=(attempt.outputs[0].model_copy(update={"sha256": "0" * 64}),))
    report = await replay_attempt(replayer(rig)[1], journal, bad, rig.blobs)
    assert not report.ok and "output digests differ" in report.reason


async def test_a_changed_prompt_is_a_divergence_naming_the_step_and_the_call(make):  # noqa: F811
    rig = make()
    _, journal, attempt = await recorded(rig, Fake(write(), submit()))
    (rig.tmp / "charters" / "analyst.md").write_text("You are a different analyst.", encoding="utf-8")
    fake, program = replayer(rig)
    report = await replay_attempt(program, journal, attempt, rig.blobs)
    assert not report.ok and SID in report.reason and "call 1" in report.reason and "recorded request" in report.reason
    assert fake.calls == []


async def test_a_token_budget_stop_replays_to_the_same_stop_and_issues_no_call(make):  # noqa: F811
    rig = make(with_budget(tokens=100_000))
    result, journal, attempt = await recorded(rig, Fake(Turn(write(), completion=150_000), submit()))
    assert result.error.failure == "budget" and len(journal.calls) == 1
    fake, program = replayer(rig)
    report = await replay_attempt(program, journal, attempt, rig.blobs)
    assert report.ok, report
    assert fake.calls == []


async def test_a_wall_budget_stop_replays_from_the_recorded_call_seconds(make):  # noqa: F811
    rig = make(with_budget(wall_s=10))
    ctx = rig.ctx()
    ctx.set_call_seconds(1, 99.0)
    result, journal, attempt = await recorded(rig, Fake(write(), submit()), ctx=ctx)
    assert result.error.failure == "budget"
    fake, program = replayer(rig)
    assert (await replay_attempt(program, journal, attempt, rig.blobs)).ok and fake.calls == []
    assert await ReplayContext(journal, attempt, rig.blobs).call_seconds(2) == pytest.approx(99.0)


async def test_a_ledger_refusal_leaves_no_row_and_replays_to_the_same_stop_from_its_event(make):  # noqa: F811
    from ds_agents.engines.ledger import BudgetExceeded

    rig = make(with_budget())
    rig.ledger.refuse = BudgetExceeded("llm_usd", 1.0, 0.9, 0.5)
    result, journal, attempt = await recorded(rig, Fake(write()))
    assert result.error.failure == "budget" and journal.calls == {}
    fake, program = replayer(rig)
    assert (await replay_attempt(program, journal, attempt, rig.blobs)).ok and fake.calls == []


async def test_a_call_missing_from_a_journal_whose_attempt_did_not_stop_on_a_budget_is_a_divergence(make):  # noqa: F811
    rig = make()
    _, journal, attempt = await recorded(rig, Fake(write(), submit()))
    short = replace(journal, calls={k: v for k, v in journal.calls.items() if k[3] == 1})
    fake, program = replayer(rig)
    report = await replay_attempt(program, short, attempt, rig.blobs)
    assert not report.ok and "call 2" in report.reason and fake.calls == []


# --- request hashes ----------------------------------------------------------------------------------------------------------


async def test_request_hashes_do_not_depend_on_the_clock_the_snapshot_time_the_rng_or_the_process(make, monkeypatch):  # noqa: F811
    async def one(start: int, stride: int) -> dict[int, str]:
        rig = make()
        rig.run = replace(rig.run, now=datetime.fromtimestamp(start, UTC))
        monkeypatch.setattr(time, "time", lambda: float(start))
        monkeypatch.setattr(time, "monotonic", lambda: float(start))
        random.seed(start)
        await rig.go(Fake(write(), submit()), ctx=rig.ctx(clock=iter(range(start, start + 10_000, stride)).__next__))
        return {i: v.request_sha256 for i, v in enumerate(rig.sub.journal.values())}

    first = await one(0, 7)
    assert first and first == await one(1_000_003, 11)


# --- the context serves rows, never opens or waits --------------------------------------------------------------------------


def hand_journal(rig, **fields) -> tuple[Journal, ReplayContext]:
    attempt = AttemptRow(1, SID, 1, "succeeded", KEY, "interactive", REF, (), None, None, None)
    base = dict(run=rig.run, plans={1: rig.plan}, calls={}, gates={}, answers={}, outbox=(), exhausted={})
    journal = Journal(**{**base, **fields})
    return journal, ReplayContext(journal, attempt, rig.blobs)


def l4_request(rig, suffix: str = "a") -> GateRequest:
    payload = GatePayload(kind="confirm_l4", title="Confirm", prompt="p", run_id=RUN, revision=1, step_id=SID,
                          body=L4Body(objects=(suffix,)))
    return GateRequest("gate_" + "0" * 25 + "1", "confirm_l4", payload, "reject", 60)


async def test_gate_and_questions_return_the_recorded_rows_and_never_open_or_wait(make):  # noqa: F811
    rig = make()
    request = l4_request(rig)
    decision = GateDecision(gate_id=request.gate_id, action="approve", decided_by="owner:1",
                            payload_sha256=payload_sha256(request.payload))
    item = QuestionItem("q_" + "0" * 25 + "1", "which?", ("a", "b"), "a")
    answer = QuestionAnswer(item.question_id, "answered", "b")
    _, ctx = hand_journal(rig, gates={request.gate_id: GateRow(payload_sha256(request.payload), decision)},
                          answers={item.question_id: answer})
    async with asyncio.timeout(0.5):                                              # a wait would time out
        assert await ctx.gate(request) == decision
        assert await ctx.questions(QuestionBatch("b_1", (item,), 60)) == (answer,)


async def test_a_gate_with_no_decision_or_another_payload_and_an_unanswered_question_diverge(make):  # noqa: F811
    rig = make()
    request = l4_request(rig)
    decision = GateDecision(gate_id=request.gate_id, action="approve", decided_by="owner:1",
                            payload_sha256=payload_sha256(request.payload))
    item = QuestionItem("q_" + "0" * 25 + "1", "which?", ("a",), "a")
    _, none = hand_journal(rig, gates={request.gate_id: GateRow(payload_sha256(request.payload), None)})
    with pytest.raises(ReplayDivergence, match=SID):
        await none.gate(request)
    _, other = hand_journal(rig, gates={request.gate_id: GateRow("f" * 64, decision)})
    with pytest.raises(ReplayDivergence, match="another payload"):
        await other.gate(request)
    with pytest.raises(ReplayDivergence, match="no recorded answer"):
        await none.questions(QuestionBatch("b_1", (item,), 60))


def outbox_row(key: str, status: str, occurrence: int, result=None) -> OutboxRow:
    identity = {"write": {"rows": 3}, "step_key": KEY, "occurrence": occurrence}
    return OutboxRow(key, "publish", "L3", status, result, identity)


def a_write(n: int) -> ExternalWrite:
    return ExternalWrite(call_key(run_id=RUN, step_key=KEY, attempt=1, call_seq=n), "publish", "L3", "gate_x",
                         {"rows": 3, "call_id": f"c{n}"})


async def test_external_write_returns_each_slots_own_row_and_an_unknown_first_row_raises_outbox_unknown(make):  # noqa: F811
    rig = make()
    first, second = a_write(1), a_write(2)
    _, done = hand_journal(rig, outbox=(outbox_row(first.call_key, "done", 0, {"n": 1}),
                                        outbox_row(second.call_key, "done", 1, {"n": 2})))
    assert await done.external_write(first) == {"n": 1} and await done.external_write(second) == {"n": 2}
    # the first row ended `unknown`: the second slot has no row, and is found through the write's identity
    _, unknown = hand_journal(rig, outbox=(outbox_row(first.call_key, "unknown", 0),))
    with pytest.raises(OutboxUnknown) as caught:
        await unknown.external_write(first)
    assert caught.value.call_key == first.call_key
    _, later = hand_journal(rig, outbox=(outbox_row(first.call_key, "unknown", 0),))          # the second slot has no row
    with pytest.raises(OutboxUnknown) as found:
        await later.external_write(second)
    assert found.value.call_key == first.call_key                                 # found through the identity, not by key
    _, none = hand_journal(rig)
    with pytest.raises(ReplayDivergence, match="no recorded outcome"):
        await none.external_write(first)


async def test_a_replay_never_pauses_resumes_or_waits(make):  # noqa: F811
    rig = make()
    _, journal, attempt = await recorded(rig, Fake(write(), submit()))
    ctx = ReplayContext(journal, attempt, rig.blobs)
    for name in ("pause_quota", "resume_quota"):
        with pytest.raises(ReplayDivergence, match="never"):
            await getattr(ctx, name)(*(["why"] if name == "pause_quota" else []))
    with pytest.raises(ReplayDivergence, match="never waits"):
        await ctx.wait_run(1.0)


# --- the reader --------------------------------------------------------------------------------------------------------------


async def test_load_journal_reads_a_runs_rows_in_one_read_only_transaction(env):
    from psycopg.types.json import Jsonb

    from ds_agents.db.pool import connect

    run, plan = await env.plan_run(1, seven_plan)
    step = plan.steps[0].id
    key = call_key(run_id=run, step_key="a" * 64, attempt=1, call_seq=1)
    await env.sql("INSERT INTO core.step_attempts (run_id, revision, step_id, attempt, step_key, status, substrate_ref, "
                  "resource) VALUES (%s, 1, %s, 1, %s, 'failed', %s, 'interactive')",
                  (run, step, "a" * 64, substrate_ref(run, 1, step, 1)))
    await env.sql("INSERT INTO core.journal (call_key, run_id, revision, step_id, attempt, call_seq, kind, name, side_effect, "
                  "request_sha256, status, epoch, error, finished_at) VALUES (%s, %s, 1, %s, 1, 1, 'llm', 'r', 'L0', %s, "
                  "'error', 1, %s, now())", (key, run, step, "b" * 64, Jsonb({"type": "EngineError", "message": "m"})))
    async with await connect(env.dsn) as conn:
        journal = await load_journal(conn, run)
        with pytest.raises(LookupError):
            await load_journal(conn, "run_" + "9" * 26)
    row = journal.calls[(1, step, 1, 1)]
    assert (row.call_key, row.status, row.request_sha256, row.error["type"]) == (key, "error", "b" * 64, "EngineError")
    assert row.seconds is not None and row.seconds >= 0
    assert [(a.step_id, a.status) for a in journal.run.attempts] == [(step, "failed")]
    assert journal.run.revision == plan and journal.plans == {1: plan}
    assert journal.gates == {} and journal.answers == {} and journal.outbox == () and journal.exhausted == {}


# --- review findings ---------------------------------------------------------------------------------------------------------


class Gone:
    """The rig's blobs with some bodies removed: `get_bytes` raises `BlobNotFound` as the CAS does."""

    def __init__(self, blobs, *gone: str) -> None:
        self.blobs, self.gone = blobs, set(gone)

    async def get_bytes(self, sha256: str) -> bytes:
        if sha256 in self.gone:
            raise BlobNotFound(sha256)
        return await self.blobs.get_bytes(sha256)

    async def put_bytes(self, data: bytes) -> str:
        return await self.blobs.put_bytes(data)

    async def has(self, sha256: str) -> bool:
        return sha256 not in self.gone and sha256 in self.blobs.blobs


class Stub:
    """A program whose step ends as scripted: an `Exception` is raised, a callable is awaited, anything else is returned."""

    def __init__(self, outcome) -> None:
        self.outcome = outcome

    async def run_step(self, ctx):
        if isinstance(self.outcome, Exception):
            raise self.outcome
        if callable(self.outcome):
            return await self.outcome(ctx)
        return self.outcome


def failed_row(failure: str, status: str = "failed") -> AttemptRow:
    return AttemptRow(1, SID, 1, status, KEY, "interactive", REF, (), AttemptError(failure=failure, message="m"), None, None)


async def test_f1_an_audit_that_compared_nothing_is_not_ok_and_counts_what_it_skipped(make):  # noqa: F811
    assert not ReplayReport(()).ok
    rig = make()
    _, journal, attempt = await recorded(rig, Fake(write(), submit()))
    states = ("running", "waiting_gate", "cancelled", "skipped")
    live = tuple(replace(attempt, attempt=i, status=st) for i, st in enumerate(states, 2))
    report = await replay_run(replayer(rig)[1], replace(journal, run=replace(journal.run, attempts=live)), rig.blobs)
    assert report.attempts == () and report.skipped == 4 and not report.ok


async def test_f2_a_tool_body_missing_from_the_cas_names_that_call_and_a_missing_llm_body_is_a_divergence(make):  # noqa: F811
    rig = make(with_budget(wall_s=10))
    ctx = rig.ctx()
    ctx.set_call_seconds(2, 99.0)                       # a wall stop right after the tool call (rows 1 and 2)
    _, journal, attempt = await recorded(rig, Fake(write(), submit()), ctx=ctx)
    assert attempt.error.failure == "budget" and len(journal.calls) == 2
    for seq, name in ((2, "call 2"), (1, "call 1")):
        gone = Gone(rig.blobs, journal.calls[(1, SID, 1, seq)].response_sha256)
        report = await replay_attempt(replayer(rig)[1], journal, attempt, gone)
        assert not report.ok and name in report.reason and SID in report.reason, report


async def test_f3_an_output_whose_bytes_are_gone_from_the_cas_is_a_diff_naming_it(make):  # noqa: F811
    rig = make()
    result, journal, attempt = await recorded(rig, Fake(write(), submit()))
    sha = result.outputs[0].sha256
    report = await replay_attempt(replayer(rig)[1], journal, attempt, Gone(rig.blobs, sha))
    assert not report.ok and sha in report.reason and result.outputs[0].name in report.reason


async def test_f4_a_wall_stop_never_falls_back_to_the_budget_event_for_a_missing_row(make):  # noqa: F811
    rig = make(with_budget(wall_s=10))
    ctx = rig.ctx()
    ctx.set_call_seconds(2, 99.0)
    _, journal, attempt = await recorded(rig, Fake(write(), submit()), ctx=ctx)
    for gone in ({(1, SID, 1, 2)}, {(1, SID, 1, 1), (1, SID, 1, 2)}):
        short = replace(journal, calls={k: v for k, v in journal.calls.items() if k not in gone})
        report = await replay_attempt(replayer(rig)[1], short, attempt, rig.blobs)
        assert not report.ok and "no row" in report.reason, report
    (rig.tmp / "charters" / "analyst.md").write_text("You are a different analyst.", encoding="utf-8")
    assert not (await replay_attempt(replayer(rig)[1], replace(journal, calls={}), attempt, rig.blobs)).ok


async def test_f5_a_replay_that_fails_earlier_for_another_reason_with_rows_unserved_is_a_diff(make):  # noqa: F811
    rig = make()
    result, journal, attempt = await recorded(rig, Fake(write(), "not json"))
    assert result.error.failure == "error" and len(journal.calls) >= 2
    assert (await replay_attempt(replayer(rig)[1], journal, attempt, rig.blobs)).ok
    (rig.tmp / "charters" / "analyst.md").unlink()
    report = await replay_attempt(replayer(rig)[1], journal, attempt, rig.blobs)
    assert not report.ok and "never served" in report.reason


async def test_f6_a_rejection_is_replayed_and_compared(make):  # noqa: F811
    rig = make()
    journal = hand_journal(rig)[0]
    rejected = failed_row("rejected", status="cancelled")
    owner = replace(failed_row("cancelled", status="cancelled"), attempt=2)
    both = replace(journal, run=replace(journal.run, attempts=(rejected, owner)))
    program = Stub(StepResult("cancelled", error=AttemptError(failure="rejected", message="m")))
    report = await replay_run(program, both, rig.blobs)
    assert [(a.attempt, a.ok) for a in report.attempts] == [(1, True)] and report.skipped == 1 and report.ok
    other = Stub(StepResult("cancelled", error=AttemptError(failure="drained", message="m")))
    diff = await replay_attempt(other, both, rejected, rig.blobs)
    assert not diff.ok and "recorded cancelled (rejected)" in diff.reason


async def test_f7_an_attempt_the_driver_only_marked_is_listed_not_replayed_and_its_outputs_are_checked(make):  # noqa: F811
    rig = make()
    result, journal, attempt = await recorded(rig, Fake(write(), submit()))
    now = datetime(2026, 1, 1, tzinfo=UTC)
    marked = replace(attempt, attempt=2, status="succeeded", started_at=now, finished_at=now)
    degraded = replace(marked, attempt=3, status="degraded", outputs=())
    both = replace(journal, run=replace(journal.run, attempts=(attempt, marked, degraded)))
    report = await replay_run(replayer(rig)[1], both, rig.blobs)
    assert [(a.attempt, a.ok, a.replayed) for a in report.attempts] == [(1, True, True), (2, True, False), (3, True, False)]
    assert "marked, not replayed" in report.attempts[1].reason and report.ok
    gone = await replay_run(replayer(rig)[1], both, Gone(rig.blobs, result.outputs[0].sha256))
    assert not gone.ok and not gone.attempts[1].ok


async def test_f8_a_replayed_attempt_sees_only_the_attempts_that_ended_before_it_started(make):  # noqa: F811
    rig = make()
    t = datetime(2026, 1, 1, tzinfo=UTC)
    a1 = replace(failed_row("error", status="succeeded"), step_id="s.a", started_at=t, finished_at=t + timedelta(seconds=1))
    a2 = replace(a1, revision=2, started_at=t + timedelta(seconds=5), finished_at=t + timedelta(seconds=9))
    live = replace(a1, attempt=7, finished_at=None)
    b = AttemptRow(1, SID, 1, "succeeded", KEY, "interactive", REF, (), None, t + timedelta(seconds=2), t + timedelta(seconds=3))
    journal = Journal(run=replace(rig.run, attempts=(a1, a2, live, b)), plans={1: rig.plan}, calls={}, gates={}, answers={},
                      outbox=(), exhausted={})
    assert ReplayContext(journal, b, rig.blobs).run.attempts == (a1,)


async def test_f9_a_ledger_refusal_on_a_reissue_is_the_same_budget_stop_not_a_retryable_diff(make):  # noqa: F811
    rig = make(with_budget())
    _, journal, _ = await recorded(rig, Fake(write(), submit()))
    row = replace(journal.calls[(1, SID, 1, 1)], status="retryable", response_sha256=None)
    held = replace(journal, calls={(1, SID, 1, 1): row}, exhausted={(1, SID, 1): ("llm_usd", 0.9, 1.0)})
    fake, program = replayer(rig)
    assert (await replay_attempt(program, held, failed_row("budget"), rig.blobs)).ok and fake.calls == []
    other = await replay_attempt(program, replace(held, exhausted={}), failed_row("budget"), rig.blobs)
    assert not other.ok and "not final" in other.reason


async def test_f10_what_run_step_lets_escape_is_a_failed_attempt_as_in_the_driver(make):  # noqa: F811
    from ds_agents.engine.substrate import RecordedCallError

    rig = make()
    journal = hand_journal(rig)[0]
    escaped = Stub(RecordedCallError("k", {"type": "EngineError", "message": "m"}))
    assert (await replay_attempt(escaped, journal, failed_row("error"), rig.blobs)).ok
    over = Stub(BudgetExceeded("llm_usd", 1.0, 0.9, 0.5))
    assert (await replay_attempt(over, journal, failed_row("budget"), rig.blobs)).ok
    diff = await replay_attempt(over, journal, failed_row("error"), rig.blobs)
    assert not diff.ok and "(budget)" in diff.reason
    t0 = replace(journal, plans={1: rig.plan.model_copy(update={"reason": "intake"})})
    assert isinstance(ReplayContext(t0, failed_row("budget"), rig.blobs)._budget_stop(), BudgetExceeded)
    assert ReplayContext(journal, failed_row("budget"), rig.blobs)._budget_stop() is None       # not T0, and no event


async def test_a_replay_ending_on_an_unknown_write_matches_only_a_failed_error_attempt(make):  # noqa: F811
    rig = make()
    first = a_write(1)
    journal, _ = hand_journal(rig, outbox=(outbox_row(first.call_key, "unknown", 0),))

    async def writes(ctx):
        await ctx.external_write(first)
    program = Stub(writes)
    assert (await replay_attempt(program, journal, failed_row("error"), rig.blobs)).ok
    assert not (await replay_attempt(program, journal, failed_row("budget"), rig.blobs)).ok
    succeeded = replace(failed_row("error"), status="succeeded", error=None)
    assert not (await replay_attempt(program, journal, succeeded, rig.blobs)).ok


def test_the_command_exits_nonzero_when_nothing_was_compared_and_2_when_the_database_is_lost(monkeypatch, capsys):
    from types import SimpleNamespace

    import psycopg

    from ds_agents import cli_replay

    seen = SimpleNamespace(calls={(1, SID, 1, 1): None}, run=SimpleNamespace(attempts=()))

    def audit_gives(outcome):
        async def audit(run_id, program=None, cas=None):
            if isinstance(outcome, Exception):
                raise outcome
            return cli_replay.Audit(outcome, seen, "p", 0)
        monkeypatch.setattr(cli_replay, "_audit", audit)
        return cli_replay._replay(Namespace(run="run_x", program=None, cas=None))

    assert audit_gives(ReplayReport((AttemptReport(1, SID, 1, True),))) == 0
    assert audit_gives(ReplayReport((AttemptReport(1, SID, 1, False, "x"),))) == 1
    capsys.readouterr()
    assert audit_gives(ReplayReport((), skipped=3)) == 1                          # nothing compared (B-47)
    assert "3 attempt" in capsys.readouterr().err
    assert audit_gives(psycopg.OperationalError("down")) == 2


def test_the_command_runs_on_the_selector_loop_on_windows(monkeypatch):
    import sys
    from types import SimpleNamespace

    from ds_agents import cli_replay

    seen = {}

    def run(coro, **kw):
        seen.update(kw)
        coro.close()
        return cli_replay.Audit(ReplayReport((AttemptReport(1, SID, 1, True),)),
                                SimpleNamespace(calls={(1, SID, 1, 1): None}, run=SimpleNamespace(attempts=())), "p", 0)
    monkeypatch.setattr(cli_replay.asyncio, "run", run)
    assert cli_replay._replay(Namespace(run="run_x", program=None, cas=None)) == 0
    assert seen["loop_factory"] is (asyncio.SelectorEventLoop if sys.platform == "win32" else None)
