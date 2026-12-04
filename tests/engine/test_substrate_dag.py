"""The bake-off as the permanent suite (docs/contracts/M3b.md §12, §13; ADR-0001 Consequences), on the fixture 7-step plan and
small plans, over a real `Worker` with `schedule()` over `RunState`: c1-c6, then c7 and c11 in ADR-0001's substrate-neutral form,
an in-step gate on one branch while another holds every slot, slot accounting, B-19, the outbox, and every `Action` kind.

c3, c6, c7 and c11 kill real child processes (`substrate_child.py`); the rest run in process. `DSA_C7_TIMEOUT_S` sets c7's real
leg (§11.4): unset, the leg runs hermetically on a short timeout; 86400 is the 24 h leg, which the lead starts in a quiet window.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from psycopg.types.json import Jsonb
from pydantic import BaseModel

from ds_agents import llm
from ds_agents.budget.pg_ledger import PgLedger
from ds_agents.db.pool import connect
from ds_agents.engine import effects, lifecycle
from ds_agents.engine.actions import (
    AskOwner,
    CancelAttempt,
    CompleteRun,
    ExpireGate,
    FailRun,
    LockPreregistration,
    MarkDegraded,
    MarkSkipped,
    MarkSucceeded,
    OpenGate,
    ReadyStep,
    ReplanFailure,
    RequestReplan,
    StartStep,
)
from ds_agents.engine.gates import GatePayload, L2Body
from ds_agents.engine.plan_program import PlanProgram, StepKeyMismatch
from ds_agents.engine.program import GateRequest, StepResult
from ds_agents.engine.runtime import RuntimeDeps
from ds_agents.engine.state import OutputRef, gate_id, question_id, skip_key
from ds_agents.engine.substrate_reconciler import Worker, _Context, _Driver
from ds_agents.events.models import EVENT_MODELS
from ds_agents.plan.canonical import plan_digest, step_key, substrate_ref
from ds_agents.plan.ir import ArtifactContract, Budget, Capacity, GateSpec, Preregistration, RetryPolicy, Step, ToolGrant
from ds_agents.tools import registry as tools
from tests.engine.substrate_child import NO_CONTENT, FixtureProgram, fixture_plan, gate_step, seven_plan, task
from tests.engine.support import no_locks
from tests.engine.test_runtime import ENGINES, Counting, Fake, Passthrough, act, submit
from tests.engine.test_runtime import write as artifact_write

ROOT = Path(__file__).resolve().parents[2]
FAST = 0.002  # s2's 900 s in 1.8 s, s1's 60 s in 0.12 s
S = {f"s{i}": f"fixture.s{i}" for i in range(1, 8)}
TERMINAL = ("completed", "failed", "cancelled")


# --- helpers ----------------------------------------------------------------------------------------------------------------


def ask_id(run: str, attempt: int = 1) -> str:
    return gate_id(run, f"{S['s4']}:{attempt}:ask")


async def events_of(env, run: str, kind: str, step: str) -> list[tuple]:
    return await env.sql(
        "SELECT seq, data, ts FROM core.events WHERE run_id = %s AND kind = %s AND step_id = %s ORDER BY seq", (run, kind, step)
    )


async def has(env, run: str, kind: str, step: str) -> bool:
    return bool(await events_of(env, run, kind, step))


async def until_event(env, run: str, kind: str, step: str, timeout: float = 30) -> None:
    await env.until(
        "SELECT count(*) FROM core.events WHERE run_id = %s AND kind = %s AND step_id = %s",
        (run, kind, step),
        lambda r: r[0][0] >= 1,
        timeout,
        f"{kind} of {step}",
    )


async def until_gate(env, gid: str, timeout: float = 30) -> None:
    await env.until("SELECT count(*) FROM core.gates WHERE id = %s", (gid,), lambda r: r[0][0] == 1, timeout, f"gate {gid}")


async def publish_gate(env, run: str, timeout: float = 30) -> str:
    rows = await env.until(
        "SELECT id FROM core.gates WHERE run_id = %s AND step_id = %s AND kind = 'approve_l3'",
        (run, S["s7"]),
        lambda r: len(r) == 1,
        timeout,
        "s7's before-gate",
    )
    return rows[0][0]


async def run_status(env, run: str) -> str:
    return (await env.sql("SELECT status FROM core.runs WHERE id = %s", (run,)))[0][0]


async def ended(env, run: str, want: str = "completed", timeout: float = 60, poll_s: float = 0.05) -> None:
    await env.until(
        "SELECT status FROM core.runs WHERE id = %s",
        (run,),
        lambda r: r[0][0] in TERMINAL,
        timeout,
        f"{run} to end",
        poll_s=poll_s,
    )
    if (status := await run_status(env, run)) != want:
        raise AssertionError(f"{run} is {status}, not {want}: {await env.events(run)}")


async def run_all_the_way(env, run: str) -> None:
    await until_gate(env, ask_id(run))
    assert (await env.decide(ask_id(run))).ok
    assert (await env.decide(await publish_gate(env, run))).ok
    await ended(env, run)


class Effects:
    """An effect that counts what really ran."""

    def __init__(self) -> None:
        self.calls: list = []

    async def __call__(self, write):
        self.calls.append(write)
        return {"written": True, "kind": write.kind}


async def double_charges(env, run: str) -> int:
    return (
        await env.sql(
            "SELECT count(*) FROM (SELECT 1 FROM core.ledger WHERE run_id = %s AND phase = 'commit' "
            "GROUP BY call_key, kind HAVING count(*) > 1) d",
            (run,),
        )
    )[0][0]


async def assert_events_fit_their_models(env, run: str) -> None:
    for kind, data in await env.events(run):
        if kind in EVENT_MODELS and "$blob" not in data:
            EVENT_MODELS[kind].model_validate(data)


# --- c1, c2: as soon as the inputs exist; a gate blocks only its branch --------------------------------------------------------


async def test_c1_a_dependent_starts_at_once_while_an_independent_sibling_is_still_running(env):
    run, _ = await env.plan_run(1, seven_plan)
    await env.worker("w-a", FixtureProgram(seven_plan, scale=FAST), effect=Effects())
    await until_event(env, run, "step.started", S["s3"])
    ((_, _, s1_done),) = await events_of(env, run, "step.completed", S["s1"])
    ((_, _, s3_started),) = await events_of(env, run, "step.started", S["s3"])
    assert (s3_started - s1_done).total_seconds() <= 5.0
    assert not await has(env, run, "step.completed", S["s2"])  # no superstep: s2 is still in the air
    await run_all_the_way(env, run)
    await assert_events_fit_their_models(env, run)


async def test_c2_a_waiting_gate_does_not_hold_the_other_branch_and_starts_nothing_after_it(env):
    run, _ = await env.plan_run(1, seven_plan)
    await env.worker("w-a", FixtureProgram(seven_plan, scale=FAST), effect=Effects())
    await until_gate(env, ask_id(run))
    await until_event(env, run, "step.completed", S["s5"])  # s5, on the other branch, finishes while the gate waits
    await asyncio.sleep(0.6)
    assert not await has(env, run, "step.started", S["s6"])  # s6 needs the gate
    assert await run_status(env, run) == "running"  # M3a-D47: a gate sets no run status
    assert await env.sql("SELECT status FROM core.step_attempts WHERE run_id = %s AND step_id = %s", (run, S["s4"])) == [
        ("waiting_gate",)
    ]
    await run_all_the_way(env, run)
    for step in (S["s1"], S["s3"], S["s5"]):
        assert len(await events_of(env, run, "step.started", step)) == 1


# --- c4, c5 ---------------------------------------------------------------------------------------------------------------------


def shrunk_plan(run: str) -> object:
    """Revision 2: s5 keeps its first 2 calls, s6 its first; a change of step definition changes their keys."""
    old = seven_plan(run)
    new = []
    for step in old.steps:
        if step.id in (S["s5"], S["s6"]):
            args = {**step.args, "calls": step.args["calls"][: 2 if step.id == S["s5"] else 1]}
            step = step.model_copy(update={"args": args})
        new.append(step)
    return fixture_plan(run, new, revision=2, parent=1, reason="replan")


async def apply_revision(env, plan) -> None:
    """What an approved revision does to the rows (gates._approve_revision), in one transaction."""
    async with await connect(env.dsn) as conn, conn.transaction():
        await conn.execute("SELECT 1 FROM core.runs WHERE id = %s FOR NO KEY UPDATE", (plan.run_id,))
        await conn.execute(
            "UPDATE core.plan_revisions SET status = 'superseded' WHERE run_id = %s AND status = 'approved'", (plan.run_id,)
        )
        await conn.execute(
            "INSERT INTO core.plan_revisions (run_id, revision, parent_revision, digest, ir, reason, status, "
            "approved_by) VALUES (%s, %s, %s, %s, %s, %s, 'approved', 'owner:1')",
            (
                plan.run_id,
                plan.revision,
                plan.parent_revision,
                plan_digest(plan),
                Jsonb(plan.model_dump(mode="json")),
                plan.reason,
            ),
        )
        await conn.execute("UPDATE core.runs SET current_revision = %s WHERE id = %s", (plan.revision, plan.run_id))
        await conn.execute(
            "SELECT core.append_event(p_run => %s, p_kind => 'plan.revision_applied', p_actor => 'system', p_data => %s)",
            (
                plan.run_id,
                Jsonb(
                    {
                        "revision": plan.revision,
                        "digest": plan_digest(plan),
                        "parent_revision": plan.parent_revision,
                        "reason": plan.reason,
                    }
                ),
            ),
        )


async def test_c4_a_replan_during_a_step_leaves_no_stale_write_and_carries_what_did_not_change(env):
    held = asyncio.Event()

    async def on_call(step, seq, attempt):
        if step == S["s5"] and attempt == 1 and seq == 1:
            held.set()
            await asyncio.sleep(0.3)  # in the air while the revision lands

    run, _ = await env.plan_run(1, seven_plan)
    await env.worker("w-a", FixtureProgram(seven_plan, scale=FAST, on_call=on_call), effect=Effects())
    await asyncio.wait_for(held.wait(), 30)
    await apply_revision(env, shrunk_plan(run))
    await until_gate(env, ask_id(run))
    await env.decide(ask_id(run))
    await env.decide(await publish_gate(env, run))
    await ended(env, run)
    attempts = await env.sql(
        "SELECT attempt, revision, status, error->>'failure' FROM core.step_attempts "
        "WHERE run_id = %s AND step_id = %s ORDER BY attempt",
        (run, S["s5"]),
    )
    assert attempts[0][:3] == (1, 1, "cancelled") and attempts[0][3] == "superseded"
    assert attempts[-1][1:3] == (2, "succeeded")
    # nothing of revision 1 was completed for a changed step, and s5's latest binding is revision 2's
    assert await env.sql(
        "SELECT count(*) FROM core.events WHERE run_id = %s AND kind = 'step.completed' AND step_id = %s "
        "AND (data->>'revision')::int = 1",
        (run, S["s5"]),
    ) == [(0,)]
    assert await env.sql("SELECT revision FROM core.artifacts WHERE run_id = %s AND alias LIKE %s", (run, f"%{S['s5']}/out")) == [
        (2,)
    ]
    # s1 and s3 did not change: revision 2 carries them through the memo, with no call of their own
    for step in (S["s1"], S["s3"]):
        carried = await env.sql(
            "SELECT revision, status FROM core.step_attempts WHERE run_id = %s AND step_id = %s ORDER BY attempt", (run, step)
        )
        assert carried == [(1, "succeeded"), (2, "succeeded")], carried
        assert (
            len(await env.sql("SELECT DISTINCT attempt FROM core.journal WHERE run_id = %s AND step_id = %s", (run, step))) == 1
        )
    calls = await env.sql("SELECT count(*) FROM core.journal WHERE run_id = %s AND step_id = %s AND revision = 2", (run, S["s5"]))
    assert calls == [(2,)]
    await assert_events_fit_their_models(env, run)


class ReplayCtx:
    """Just enough of a context to re-run a step from what is recorded: a call that is not `ok` in the journal fails the test."""

    def __init__(self, env, run, plan, step, attempt, key, blobs):
        self.env, self.plan, self.step, self.attempt, self.step_key, self.blobs = env, plan, step, attempt, key, blobs
        self.ledger = None
        self.run = type("Snap", (), {"run_id": run})()

    async def durable_call(self, spec, thunk, *, hooks=None):
        ((status, sha),) = await self.env.sql(
            "SELECT status, response_sha256 FROM core.journal WHERE call_key = %s", (spec.call_key,)
        )
        assert status == "ok"
        return json.loads(await self.blobs.get_bytes(sha))

    async def external_write(self, write):
        ((result,),) = await self.env.sql(
            "SELECT result FROM core.outbox WHERE dedupe_key = %s AND status = 'done'", (write.call_key,)
        )
        return result


async def test_c5_every_artifact_is_rebuilt_from_the_journal_with_no_call_made(env):
    async def no_thunk(*_):
        raise AssertionError("a replay issued a call")

    run, _ = await env.plan_run(1, seven_plan)
    program = FixtureProgram(seven_plan, scale=FAST)
    await env.worker("w-a", program, effect=Effects())
    await run_all_the_way(env, run)
    plan = seven_plan(run)
    program.on_call = no_thunk
    rows = await env.sql(
        "SELECT step_id, attempt, step_key, outputs FROM core.step_attempts WHERE run_id = %s AND status = 'succeeded' "
        "AND step_id <> %s",
        (run, S["s4"]),
    )
    assert len(rows) == 6
    for step_id, attempt, key, outputs in rows:
        step = next(s for s in plan.steps if s.id == step_id)
        replayed = await program.script(ReplayCtx(env, run, plan, step, attempt, key, env.blobs))
        assert [o.sha256 for o in replayed.outputs] == [o["sha256"] for o in outputs], step_id


# --- child processes: c3, c6, c7, c11 -------------------------------------------------------------------------------------------


class Child:
    def __init__(self, dsn: str, worker: str, tmp: Path, *args: str) -> None:
        self.worker = worker
        tmp_log = tmp / f"{worker}-{time.monotonic_ns()}.err"
        self.log = tmp_log.open("w", encoding="utf-8")
        self.proc = subprocess.Popen(
            [
                sys.executable,
                "-X",
                "utf8",
                "-m",
                "tests.engine.substrate_child",
                dsn,
                worker,
                "--program",
                "seven",
                "--blobs",
                str(tmp / "blobs"),
                "--effects",
                str(tmp / "effects.jsonl"),
                *args,
            ],
            cwd=ROOT,
            stdout=subprocess.PIPE,
            stderr=self.log,
            text=True,
        )
        self.lines: queue.Queue[str | None] = queue.Queue()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        for line in self.proc.stdout:
            self.lines.put(line.strip())
        self.lines.put(None)

    def stderr(self) -> str:
        self.log.flush()
        return Path(self.log.name).read_text(encoding="utf-8", errors="replace")[-3000:]

    def ready(self, timeout: float = 90) -> Child:
        line = self.lines.get(timeout=timeout)
        assert line == "ready", f"{self.worker}: {line}: {self.stderr()}"
        return self

    def stop(self) -> None:
        if self.proc.poll() is None:
            self.proc.kill()
        self.proc.wait()
        self.log.close()


class Children:
    def __init__(self, dsn: str, tmp: Path) -> None:
        self.dsn, self.tmp = dsn, tmp
        (tmp / "blobs").mkdir()
        self.all: list[Child] = []

    def spawn(self, worker: str, *args: str) -> Child:
        child = Child(self.dsn, worker, self.tmp, *args)
        self.all.append(child)
        return child

    def effects(self) -> list[dict]:
        path = self.tmp / "effects.jsonl"
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


@pytest.fixture
def children(pg_dsn, tmp_path):
    kids = Children(pg_dsn, tmp_path)
    try:
        yield kids
    finally:
        for child in kids.all:
            child.stop()


async def seven_run(env, n: int = 1, request: dict | None = None) -> str:
    return await env.run(n, request=request)


async def wait_for_exit(child: Child, timeout: float = 60) -> int:
    return await asyncio.wait_for(asyncio.to_thread(child.proc.wait), timeout)


async def locks_gone(env, timeout: float = 20) -> None:
    await env.until(
        "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND database = "
        "(SELECT oid FROM pg_database WHERE datname = current_database())",
        (),
        lambda r: r[0][0] == 0,
        timeout,
        "the dead worker's locks to go",
    )


async def test_c3_kill_after_call_3_of_s5_then_a_restart_reissues_none_of_s5_and_charges_nothing_twice(env, children):
    first = children.spawn("w-a", "--scale", "0.01", "--kill-at", f"{S['s5']}:3").ready()
    run = await seven_run(env)
    assert await wait_for_exit(first) == 137, first.stderr()
    assert await env.sql(
        "SELECT call_seq, status FROM core.journal WHERE run_id = %s AND step_id = %s ORDER BY call_seq", (run, S["s5"])
    ) == [(1, "ok"), (2, "ok"), (3, "ok")]
    await locks_gone(env)
    children.spawn("w-a", "--scale", "0.01").ready()
    await run_all_the_way(env, run)
    assert await env.sql(
        "SELECT call_seq, status, issue_count FROM core.journal WHERE run_id = %s AND step_id = %s ORDER BY call_seq",
        (run, S["s5"]),
    ) == [(i, "ok", 1) for i in range(1, 6)]
    assert await double_charges(env, run) == 0
    assert await env.sql("SELECT count(*) FROM core.ledger_open WHERE run_id = %s", (run,)) == [(0,)]
    # only a call in the air at the kill (s2's) may be re-issued, always with the event
    reissued = [r["call_key"] for r in await env.kinds(run, "call.reissued_uncommitted")]
    keys = await env.sql("SELECT call_key FROM core.journal WHERE run_id = %s AND issue_count > 1", (run,))
    assert sorted(reissued) == sorted(k for (k,) in keys)
    assert await env.sql("SELECT DISTINCT step_id FROM core.journal WHERE run_id = %s AND issue_count > 1", (run,)) in (
        [],
        [(S["s2"],)],
    )
    assert len(children.effects()) == 1


async def test_c6_two_workers_one_run_one_driver_and_one_effect(env, children):
    a, b = children.spawn("w-a", "--scale", "0.002"), children.spawn("w-b", "--scale", "0.002")
    a.ready()
    b.ready()
    run = await seven_run(env)
    await run_all_the_way(env, run)
    assert [(c["epoch"], c["previous_epoch"]) for c in await env.kinds(run, "run.claimed")] == [(1, 0)]
    assert await env.kinds(run, "run.fenced") == []
    assert await env.sql("SELECT count(*) FROM core.journal WHERE run_id = %s AND (issue_count <> 1 OR epoch <> 1)", (run,)) == [
        (0,)
    ]
    assert len(children.effects()) == 1
    assert await env.sql("SELECT status, attempts FROM core.outbox WHERE run_id = %s AND consumer = 'orchestrator'", (run,)) == [
        ("done", 1)
    ]


async def test_c11_recovery_by_another_worker_finishes_with_no_double_charge(env, children):
    first = children.spawn("w-a", "--scale", "0.01", "--kill-at", f"{S['s1']}:1").ready()
    run = await seven_run(env)
    assert await wait_for_exit(first) == 137, first.stderr()
    await locks_gone(env)
    children.spawn("w-b", "--scale", "0.01").ready()
    await run_all_the_way(env, run)
    assert [c["worker"] for c in await env.kinds(run, "run.claimed")] == ["w-a", "w-b"]
    assert await double_charges(env, run) == 0
    assert await env.sql(
        "SELECT count(*) FROM core.journal WHERE run_id = %s AND step_id = %s AND issue_count <> 1", (run, S["s1"])
    ) == [(0,)]
    flagged = sorted(r["call_key"] for r in await env.kinds(run, "call.reissued_uncommitted"))
    assert flagged == sorted(
        k for (k,) in await env.sql("SELECT call_key FROM core.journal WHERE run_id = %s AND issue_count > 1", (run,))
    )
    assert len(children.effects()) == 1


REAL_TIMEOUT_S = int(os.environ.get("DSA_C7_TIMEOUT_S", "0"))


async def gate_leg(env, children, *, timeout_s: int, approve: bool, n: int = 1, dead_s: float = 1.0) -> str:
    """ADR-0001's c7: kill -9 while the gate waits, nobody alive for `dead_s`, recovery by a worker with another id."""
    args = ("--scale", "0.002", "--gate-timeout-s", str(timeout_s))
    first = children.spawn("w-a", *args).ready()
    run = await seven_run(env, n, request={"reply_to": {"chat_id": 7, "message_id": 8}})
    await until_gate(env, ask_id(run), 120)
    first.proc.kill()  # TerminateProcess on Windows, SIGKILL elsewhere: no cleanup runs
    await wait_for_exit(first)
    assert await env.sql("SELECT status FROM core.step_attempts WHERE run_id = %s AND step_id = %s", (run, S["s4"])) == [
        ("waiting_gate",)
    ]
    await locks_gone(env)
    await asyncio.sleep(dead_s)
    children.spawn("w-b", *args).ready()
    await env.until(
        "SELECT count(*) FROM core.events WHERE run_id = %s AND kind = 'run.claimed'",
        (run,),
        lambda r: r[0][0] == 2,
        30,
        "the takeover",
    )
    if approve:
        assert (await env.decide(ask_id(run))).ok
        assert (await env.decide(await publish_gate(env, run, 60))).ok
        await ended(env, run)
        assert len(children.effects()) == 1
    else:
        await ended(env, run, "cancelled", timeout=timeout_s + 60, poll_s=5.0 if timeout_s > 600 else 0.05)
    # no second gate, no second card, no second event for one decision
    assert len([k for k in await env.kinds(run, "gate.opened") if k["gate_id"] == ask_id(run)]) == 1
    cards = await env.sql(
        "SELECT count(*) FROM core.outbox WHERE run_id = %s AND gate_id = %s AND kind = 'tg.send'", (run, ask_id(run))
    )
    assert cards == [(1,)]
    return run


async def test_c7_a_gate_survives_kill_9_and_an_approval_after_the_takeover_goes_on(env, children):
    await gate_leg(env, children, timeout_s=3600, approve=True)


async def assert_timed_out(env, run: str, timeout_s: int, late_s: float = 10) -> None:
    ((opened,),) = await env.sql(
        "SELECT ts FROM core.events WHERE run_id = %s AND kind = 'gate.opened' AND data->>'gate_id' = %s", (run, ask_id(run))
    )
    ((expired, action),) = await env.sql(
        "SELECT ts, data->>'action' FROM core.events WHERE run_id = %s AND kind = 'gate.expired' AND data->>'gate_id' = %s",
        (run, ask_id(run)),
    )
    elapsed = (expired - opened).total_seconds()
    assert 0.9 * timeout_s <= elapsed <= timeout_s + late_s, elapsed
    assert action == "reject"
    assert await env.sql("SELECT status, decided_by FROM core.gates WHERE id = %s", (ask_id(run),)) == [("expired", "timeout")]
    assert await env.sql(
        "SELECT status, error->>'failure' FROM core.step_attempts WHERE run_id = %s AND step_id = %s", (run, S["s4"])
    ) == [("cancelled", "rejected")]
    assert not await has(env, run, "step.started", S["s6"])
    ((data,),) = await env.sql("SELECT data FROM core.events WHERE run_id = %s AND kind = 'run.cancelled'", (run,))
    assert data["reason"] == f"rejected:{S['s4']}" and data["resumable"] is False


@pytest.mark.skipif(REAL_TIMEOUT_S > 0, reason="the real leg replaces the short one")
async def test_c7_the_deadline_is_the_rows_so_the_default_applies_after_a_kill_at_its_original_time(env, children):
    run = await gate_leg(env, children, timeout_s=12, approve=False, dead_s=3.0)
    await assert_timed_out(env, run, 12, late_s=90)  # a loaded PC may start w-b late; the real leg keeps ADR-0001's 10 s


@pytest.mark.skipif(REAL_TIMEOUT_S == 0, reason="M3b section 11.4: set DSA_C7_TIMEOUT_S=86400 for the real leg")
async def test_c7_real_leg(env, children):
    """The 24 h leg. Quiet window; a detached container; never a report gate (L-36)."""
    run = await gate_leg(env, children, timeout_s=REAL_TIMEOUT_S, approve=False, dead_s=10.0)
    await assert_timed_out(env, run, REAL_TIMEOUT_S)
    print(json.dumps({"criterion": 7, "timeout_s": REAL_TIMEOUT_S, "run": run, "status": await run_status(env, run)}), flush=True)


# --- an in-step gate, slots and counts (ADR-0001 item 9, as amended; M3a-D31) ---------------------------------------------------


def branches(run: str):
    """`a.gated` waits on an in-step gate; b1, b2, b3 are batch work of another branch."""
    return fixture_plan(
        run,
        (
            task("a.gated", gate_in=True, calls=(("tool", 0.0),)),
            task("b.one", calls=(("tool", 0.0),)),
            task("b.two", calls=(("tool", 0.0),)),
            task("b.three", calls=(("tool", 0.0),)),
        ),
    )


def in_step_gate(run: str, step: str = "a.gated", attempt: int = 1) -> str:
    return gate_id(run, f"{step}:{attempt}:1:approve_l2")


async def test_an_in_step_gate_while_another_branch_holds_every_batch_slot_delays_nothing_and_the_return_queues(env):
    """ADR-0001's first two: the other branch takes all three slots at once and finishes; the decision comes while they hold them,
    so the returning attempt queues, then continues."""
    release = asyncio.Event()

    async def on_call(step, seq, attempt):
        if step.startswith("b."):
            await release.wait()

    run, _ = await env.plan_run(1, branches)
    w = await env.worker("w-a", FixtureProgram(branches, on_call=on_call))
    await until_gate(env, in_step_gate(run))
    await env.until(
        "SELECT count(*) FROM core.step_attempts WHERE run_id = %s AND status = 'running'",
        (run,),
        lambda r: r[0][0] == 3,
        15,
        "b.one, b.two and b.three all running",
    )
    assert await env.sql("SELECT status FROM core.step_attempts WHERE run_id = %s AND step_id = 'a.gated'", (run,)) == [
        ("waiting_gate",)
    ]
    assert w.sub.slots_held() == 3
    assert (await env.decide(in_step_gate(run))).ok
    await until_event(env, run, "step.queued", "a.gated")
    (queued,) = await env.kinds(run, "step.queued")
    assert queued["reason"] == "per_class"  # the run's own count comes first (M3a-D31)
    assert not await has(env, run, "step.completed", "a.gated")
    release.set()
    await ended(env, run)
    assert len(await env.kinds(run, "step.slot_acquired")) == 1
    ((_, _, b_done),) = await events_of(env, run, "step.completed", "b.one")
    ((_, _, a_done),) = await events_of(env, run, "step.completed", "a.gated")
    assert b_done < a_done
    await env.until("SELECT 1", (), lambda _: w.worker.held == frozenset(), 10, "the run's release")
    assert await no_locks(env)


async def test_a_lease_kill_during_the_wait_redrives_with_no_leaked_slot_and_no_second_gate(env):
    def one(run):
        return fixture_plan(run, (task("a.gated", gate_in=True, calls=(("tool", 0.01),)),))

    run, _ = await env.plan_run(1, one, request={"reply_to": {"chat_id": 7, "message_id": 8}})
    a = await env.worker("w-a", FixtureProgram(one), probe_s=0.3, retry_s=0.1)
    await until_gate(env, in_step_gate(run))
    await env.until(
        "SELECT status FROM core.step_attempts WHERE run_id = %s", (run,), lambda r: r == [("waiting_gate",)], 10, "parked"
    )
    await env.terminate("dsa-lease:w-a")
    await asyncio.wait_for(a.dead.wait(), 30)
    b = await env.worker("w-b", FixtureProgram(one))
    await env.until("SELECT 1", (), lambda _: b.worker.held == {run}, 20, "the takeover")
    await asyncio.sleep(0.5)
    assert b.sub.slots_held() == 0  # still waiting: no slot anywhere
    assert await env.sql(
        "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND objsubid = 2 AND database = "
        "(SELECT oid FROM pg_database WHERE datname = current_database())"
    ) == [(0,)]
    assert len(await env.kinds(run, "gate.opened")) == 1
    assert (await env.sql("SELECT count(*) FROM core.outbox WHERE run_id = %s AND kind = 'tg.send'", (run,))) == [(1,)]
    assert (await env.decide(in_step_gate(run))).ok
    await ended(env, run)
    await env.until("SELECT 1", (), lambda _: b.sub.slots_held() == 0, 10, "the slot's release")


async def test_after_a_takeover_with_four_running_rows_at_most_three_execute(env):
    active = {"now": 0, "max": 0}
    three = asyncio.Event()

    async def on_call(step, seq, attempt):
        active["now"] += 1
        active["max"] = max(active["max"], active["now"])
        if active["now"] == 3:
            three.set()
        await asyncio.wait_for(three.wait(), 30)  # each holds its slot until three are in the air
        await asyncio.sleep(0.2)  # room for a fourth to show itself
        active["now"] -= 1

    def four(run):
        return fixture_plan(run, tuple(task(f"b.n{i}", calls=(("tool", 0.0),)) for i in range(4)))

    run, plan = await env.plan_run(1, four, notify=False)
    seed = await env.instance("w-seed")
    await seed.claim(run)
    for step in plan.steps:  # the dead worker's rows: all four running
        await seed.start_step(run, 1, step.id, 1, "batch", step_key(plan=plan, step_id=step.id, inputs={}, image=None))
    await seed.release(run)
    await env.worker("w-a", FixtureProgram(four, on_call=on_call))
    await ended(env, run)
    assert active["max"] == 3
    assert [q["reason"] for q in await env.kinds(run, "step.queued")] == ["per_class"]


async def test_per_run_counts_queue_by_their_own_reason_and_free_on_release(rh):
    run, plan = await rh.plan_run(
        1, lambda r: fixture_plan(r, (task("b.one"), task("b.two"), task("c.one", resource="interactive"))), notify=False
    )
    await rh.sub.claim(run)
    capacity = Capacity(per_class={"interactive": 1, "batch": 1, "gpu": 1, "argus": 1}, max_parallel_steps=1)
    worker = Worker(rh.sub, FixtureProgram(lambda r: plan, capacity=capacity), ledger=PgLedger())
    driver = _Driver(worker, run, rh.sub._epochs[run])

    def action(step, resource="batch"):
        return StartStep(step_id=step, revision=1, attempt=1, resource=resource, step_key="5" * 64, inputs=(), image=None)

    for step, resource in (("b.one", "batch"), ("b.two", "batch"), ("c.one", "interactive")):
        await rh.sub.start_step(run, 1, step, 1, resource, "5" * 64)
    held = await driver._slot(action("b.one"), "ref", fresh=False)
    assert driver.holders["batch"] == 1
    second = asyncio.create_task(driver._slot(action("b.two"), "ref", fresh=False))
    other = asyncio.create_task(driver._slot(action("c.one", "interactive"), "ref", fresh=False))
    await rh.until(
        "SELECT count(*) FROM core.events WHERE run_id = %s AND kind = 'step.queued'",
        (run,),
        lambda r: r[0][0] == 2,
        what="both to queue",
    )
    reasons = {
        step: data["reason"]
        for step, data in await rh.sql("SELECT step_id, data FROM core.events WHERE run_id = %s AND kind = 'step.queued'", (run,))
    }
    assert reasons == {"b.two": "per_class", "c.one": "max_parallel_steps"}
    await driver._free("batch", held)
    assert driver.holders["batch"] == 0
    done, pending = await asyncio.wait({second, other}, return_when=asyncio.FIRST_COMPLETED, timeout=10)
    assert len(done) == 1 and len(pending) == 1  # max_parallel_steps 1: one of the two, not both
    await asyncio.sleep(0.6)
    assert not next(iter(pending)).done()
    next(iter(pending)).cancel()
    await asyncio.gather(*pending, return_exceptions=True)
    assert driver.holders.total() == 1


# --- B-19 (M3b section 11.2) ----------------------------------------------------------------------------------------------------


async def test_b19_continue_during_a_call_never_overlaps(env):
    from ds_agents.engine import lifecycle

    release = asyncio.Event()

    async def on_call(step, seq, attempt):
        if attempt == 1:
            await release.wait()  # a provider call in a thread cannot be interrupted

    def one(run):
        return fixture_plan(run, (task("b.work", calls=(("llm", 0.0),)),))

    run, _ = await env.plan_run(1, one)
    await env.worker("w-a", FixtureProgram(one, on_call=on_call))
    await env.until(
        "SELECT status FROM core.journal WHERE run_id = %s", (run,), lambda r: r == [("issued",)], 20, "the call in the air"
    )
    async with await connect(env.dsn) as conn, conn.transaction():  # /cancel now, then the pump's sweep
        await lifecycle.cancel(conn, run, mode="now", actor="owner:1", reason="owner")
    await env.status_is(run, "cancelled", timeout=20)
    assert await env.sql("SELECT status FROM core.journal WHERE run_id = %s", (run,)) == [("issued",)]  # it runs on
    async with await connect(env.dsn) as conn, conn.transaction():  # /continue, while the call is still in the air
        await lifecycle.resume(conn, run, actor="owner:1", reason="continue")
    await until_event(env, run, "step.queued", "b.work")
    await asyncio.sleep(0.5)
    assert await env.sql("SELECT count(*) FROM core.step_attempts WHERE run_id = %s AND attempt = 2", (run,)) == [(0,)]
    release.set()
    await ended(env, run)
    (first, second) = await env.sql(
        "SELECT attempt, started_at, finished_at FROM core.journal WHERE run_id = %s ORDER BY attempt", (run,)
    )
    assert first[0] == 1 and second[0] == 2
    assert first[2] <= second[1]  # the database clock: the second call began after the first ended
    queued = await env.kinds(run, "step.queued")
    assert [q["reason"] for q in queued] == ["prior_task"]
    assert await env.sql("SELECT status FROM core.step_attempts WHERE run_id = %s ORDER BY attempt", (run,)) == [
        ("cancelled",),
        ("succeeded",),
    ]


# --- the outbox: at most once per write, and an interrupted row always ends named ----------------------------------------------


L3 = GateSpec(when="before", kind="approve_l3", prompt="Publish?", default="reject", timeout_s=3600)
OUTBOX = "SELECT status, attempts FROM core.outbox WHERE run_id = %s AND consumer = 'orchestrator' ORDER BY id"
OUTBOX_LEASE = "ds_agents.engine.substrate_reconciler.OUTBOX_LEASE_S"


def l3_gate(run: str, plan, sid: str = "s.pub") -> str:
    return gate_id(run, f"{sid}:{step_key(plan=plan, step_id=sid, inputs={}, image=None)}:before:approve_l3")


def one_write(run: str):
    return fixture_plan(run, (task("s.pub", calls=(), publish="publish", gate=L3),))


class Hold(Effects):
    """An effect that does not return: the crash between the claim and the mark, when its task is cancelled."""

    def __init__(self) -> None:
        super().__init__()
        self.started = asyncio.Event()

    async def __call__(self, write):
        self.calls.append(write)
        self.started.set()
        await asyncio.Event().wait()


async def outbox_events(env, run: str) -> list[dict]:
    return [d for d in await env.kinds(run, "service.degraded") if d["service"] == "outbox"]


async def interrupted_write(env) -> tuple[str, Hold]:
    """Attempt 1 of s.pub claimed its write, and the worker stopped during the effect."""
    run, plan = await env.plan_run(1, one_write)
    hold = Hold()
    a = await env.worker("w-a", FixtureProgram(one_write), effect=hold)
    await until_gate(env, l3_gate(run, plan))
    assert (await env.decide(l3_gate(run, plan))).ok
    await asyncio.wait_for(hold.started.wait(), 20)
    await a.worker.stop(0.1)
    assert await env.sql(OUTBOX, (run,)) == [("in_flight", 1)]
    return run, hold


async def test_a_retry_after_the_write_returns_its_result_and_writes_once(env):
    def plan(run):
        return fixture_plan(run, (task("s.pub", calls=(), publish="publish", fail_first="transient", retry=_retries(), gate=L3),))

    run, p = await env.plan_run(1, plan)
    effects = Effects()
    await env.worker("w-a", FixtureProgram(plan), effect=effects)
    await until_gate(env, l3_gate(run, p))
    assert (await env.decide(l3_gate(run, p))).ok
    await ended(env, run)
    assert len(effects.calls) == 1
    assert await env.sql(OUTBOX, (run,)) == [("done", 1), ("done", 0)]  # the second row is attempt 2's slot, for a replay


async def test_two_steps_writing_the_same_args_are_two_writes(env):
    def plan(run):
        return fixture_plan(
            run,
            (
                task("s.pub", calls=(), publish="publish", gate=L3),
                task("t.pub", calls=(), publish="publish", gate=L3),
            ),
        )

    run, p = await env.plan_run(1, plan)
    effects = Effects()
    await env.worker("w-a", FixtureProgram(plan), effect=effects)
    for gid in (l3_gate(run, p), l3_gate(run, p, "t.pub")):
        await until_gate(env, gid)
        assert (await env.decide(gid)).ok
    await ended(env, run)
    assert len(effects.calls) == 2


async def test_an_interrupted_write_whose_attempt_is_cancelled_still_ends_unknown_and_named(env, monkeypatch):
    monkeypatch.setattr(OUTBOX_LEASE, 3.0)  # alive when the next worker cancels: the run is over before its lease passes
    run, hold = await interrupted_write(env)
    async with await connect(env.dsn) as conn, conn.transaction():
        await lifecycle.cancel(conn, run, mode="now", actor="owner:1", reason="owner")
    effects = Effects()
    await env.worker("w-b", FixtureProgram(one_write), effect=effects)
    await env.status_is(run, "cancelled", timeout=20)
    await env.until(OUTBOX, (run,), lambda r: r == [("unknown", 1)], 20, "the row to end unknown")
    (degraded,) = await outbox_events(env, run)
    assert degraded["reason"].startswith("outbox_unknown:")
    ((step,),) = await env.sql(
        "SELECT step_id FROM core.events WHERE run_id = %s AND kind = 'service.degraded' AND data->>'service' = 'outbox'", (run,)
    )
    assert step == "s.pub"
    claims = await env.count(run, "run.claimed")
    await asyncio.sleep(0.6)  # six claim scans at 0.1 s
    assert await env.count(run, "run.claimed") == claims  # swept once: a finished run is not claimed again
    async with await connect(env.dsn) as conn, conn.transaction():
        await lifecycle.resume(conn, run, actor="owner:1", reason="continue")
    await ended(env, run, "failed")  # never written again under attempt 2's key
    assert await env.sql(OUTBOX, (run,)) == [("unknown", 1)]
    assert len(hold.calls) == 1 and effects.calls == [] and len(await outbox_events(env, run)) == 1


async def test_an_interrupted_write_redriven_is_unknown_with_one_event_and_no_second_effect(env, monkeypatch):
    monkeypatch.setattr(OUTBOX_LEASE, 1.0)
    run, hold = await interrupted_write(env)
    effects = Effects()
    await env.worker("w-b", FixtureProgram(one_write), effect=effects, drive_poll_s=0.1)
    await ended(env, run, "failed")
    assert await env.sql(OUTBOX, (run,)) == [("unknown", 1)]
    assert len(hold.calls) == 1 and effects.calls == [] and len(await outbox_events(env, run)) == 1


async def test_a_write_this_drive_is_running_is_not_swept_when_it_outlives_its_lease(env, monkeypatch):
    monkeypatch.setattr(OUTBOX_LEASE, 0.2)
    release, started = asyncio.Event(), asyncio.Event()

    async def slow(write):
        started.set()
        await release.wait()
        return {"written": True}

    run, p = await env.plan_run(1, one_write)
    await env.worker("w-a", FixtureProgram(one_write), effect=slow, drive_poll_s=0.05)
    await until_gate(env, l3_gate(run, p))
    assert (await env.decide(l3_gate(run, p))).ok
    await asyncio.wait_for(started.wait(), 20)
    await asyncio.sleep(0.6)
    assert await env.sql(OUTBOX, (run,)) == [("in_flight", 1)] and await outbox_events(env, run) == []
    release.set()
    await ended(env, run)
    assert await env.sql(OUTBOX, (run,)) == [("done", 1)]


class BadLoad(FixtureProgram):
    """A driver that cannot build its snapshot: an unreadable CAS, as `plan_program._facts` reads blobs there."""

    async def load_state(self, conn, run, ledger, blobs):
        raise OSError("the CAS is not mounted")


async def test_an_overdue_write_under_a_failing_load_ends_unknown_and_the_run_is_not_claimed_again(env, monkeypatch):
    monkeypatch.setattr(OUTBOX_LEASE, 0.2)
    run, _ = await interrupted_write(env)
    await asyncio.sleep(0.5)  # past the lease
    claims = await env.count(run, "run.claimed")
    await env.worker("w-b", BadLoad(one_write), effect=Effects())
    await env.status_is(run, "failed")
    await asyncio.sleep(1.0)  # ten claim scans at 0.1 s; the release also kicks one at once
    assert await env.count(run, "run.claimed") == claims + 1
    assert await env.sql(OUTBOX, (run,)) == [("unknown", 1)] and len(await outbox_events(env, run)) == 1


async def test_a_failing_sweep_after_a_failed_drive_is_logged_and_the_lease_is_still_released(env, monkeypatch, caplog):
    async def broken(self):
        raise RuntimeError("planted")

    monkeypatch.setattr(_Driver, "_sweep_outbox", broken)
    run, _ = await env.plan_run(1, one_write)
    with caplog.at_level(logging.CRITICAL, logger="ds_agents.engine"):
        w = await env.worker("w-a", BadLoad(one_write), effect=Effects())
        await env.status_is(run, "failed")
        await env.until("SELECT 1", (), lambda _: run not in w.sub._leases, 10, "the lease to be released")
    assert any("sweep" in r.getMessage() and r.exc_info for r in caplog.records)


# --- the write's identity through the real runtime (an L3 tool, a model that names its calls itself) ----------------------------


class SqlWrite(BaseModel):
    statement: str


SQL_WRITE = {"statement": "append one row"}
AGENT_TOOLS = (ToolGrant(name="artifact.write", level="L1"), ToolGrant(name="data.sql_write", level="L3"))


def planted() -> llm.EngineError:
    return llm.EngineError("planted", role="specialist.reason", attempts=[])


def agent_write(**args) -> Step:
    return Step(id="s.pub", title="w", kind="agent_task", agent="analyst", tools=AGENT_TOOLS, side_effect_max="L3", gate=L3,
                args=args, outputs=(ArtifactContract(name="result", kind="result.json"),),
                # usd covers the first reservation at real prices too: an earlier test may have loaded the shipped engines file
                budget=Budget(usd=1.0, tokens=1_000_000, wall_s=600, tool_calls=10),
                retry=RetryPolicy(max_attempts=3), on_exhausted="abort")


async def _noop_effect(write):
    return {"written": True}


async def runtime_write(env, tmp_path, monkeypatch, fake: Fake, plan_of) -> tuple[str, object, PlanProgram]:
    """A running run whose agent_task has `data.sql_write` granted, and the real `PlanProgram` over `fake`."""
    table = dict(tools._IMPLS)
    monkeypatch.setattr(tools, "_IMPLS", table)
    table["data.sql_write"] = tools.ToolImpl("data.sql_write", SqlWrite, Counting().run)
    monkeypatch.setattr(effects, "_EFFECTS", {"data.sql_write": _noop_effect})  # M4b-D13
    (tmp_path / "charters").mkdir()
    (tmp_path / "charters" / "analyst.md").write_text("You are the analyst.", encoding="utf-8")
    run, plan = await env.plan_run(1, plan_of, notify=False)
    data = json.dumps(ENGINES.model_dump(mode="json", exclude={"resolved_at"})).encode()
    sha = hashlib.sha256(data).hexdigest()
    env.blobs.blobs[sha] = data
    await env.sql("UPDATE core.runs SET engines_snapshot = %s WHERE id = %s", (f"art://demo/sha256/{sha}", run))
    deps = RuntimeDeps(catalogue=NO_CONTENT, acomplete=fake, content_root=tmp_path, charters_dir=tmp_path / "charters",
                       egress_filter=Passthrough())
    return run, plan, PlanProgram(deps)


async def write_run(env, tmp_path, monkeypatch, *turns) -> Effects:
    """One agent_task through to `completed` over the scripted turns; what really ran."""
    def plan_of(run):
        return fixture_plan(run, (agent_write(),))

    run, plan, program = await runtime_write(env, tmp_path, monkeypatch, Fake(*turns), plan_of)
    effects = Effects()
    await env.worker("w-a", program, effect=effects)
    await until_gate(env, l3_gate(run, plan))
    assert (await env.decide(l3_gate(run, plan))).ok
    await ended(env, run)
    return effects


async def test_a_retry_whose_model_picks_another_call_id_runs_the_effect_once(env, tmp_path, monkeypatch):
    effects = await write_run(env, tmp_path, monkeypatch, act(("c1", "data.sql_write", SQL_WRITE)), planted(),
                              act(("c2", "data.sql_write", SQL_WRITE)), artifact_write(), submit())
    assert len(effects.calls) == 1


@pytest.mark.parametrize("second_id", ["c1", "c2"])
async def test_two_identical_writes_in_one_attempt_run_twice_whichever_id_the_model_picks(env, tmp_path, monkeypatch, second_id):
    effects = await write_run(env, tmp_path, monkeypatch, act(("c1", "data.sql_write", SQL_WRITE)),
                              act((second_id, "data.sql_write", SQL_WRITE)), artifact_write(), submit())
    assert len(effects.calls) == 2


async def test_a_retry_of_two_identical_writes_runs_two_effects_not_four_or_one(env, tmp_path, monkeypatch):
    tool = "data.sql_write"
    effects = await write_run(env, tmp_path, monkeypatch, act(("c1", tool, SQL_WRITE), ("c2", tool, SQL_WRITE)), planted(),
                              act(("c3", tool, SQL_WRITE), ("c4", tool, SQL_WRITE)), artifact_write(), submit())
    assert len(effects.calls) == 2


async def test_a_later_revision_with_a_new_key_and_a_new_approval_writes_the_same_args_again(env, tmp_path, monkeypatch):
    def rev(run: str, *, version: int | None = None, **where):
        args = {} if version is None else {"v": version}
        return fixture_plan(run, (agent_write(**args), gate_step("h.hold")), **where)

    turns = (act(("c1", "data.sql_write", SQL_WRITE)), artifact_write(), submit())
    run, plan1, program = await runtime_write(env, tmp_path, monkeypatch, Fake(*turns, *turns), rev)
    effects = Effects()
    await env.worker("w-a", program, effect=effects, drive_poll_s=0.1)
    await until_gate(env, l3_gate(run, plan1))
    assert (await env.decide(l3_gate(run, plan1))).ok
    await until_event(env, run, "step.completed", "s.pub")
    plan2 = rev(run, version=2, revision=2, parent=1, reason="replan")
    await apply_revision(env, plan2)
    assert l3_gate(run, plan2) != l3_gate(run, plan1)
    await until_gate(env, l3_gate(run, plan2))
    assert (await env.decide(l3_gate(run, plan2))).ok
    completed = "SELECT count(*) FROM core.events WHERE run_id = %s AND kind = 'step.completed' AND step_id = 's.pub'"
    await env.until(completed, (run,), lambda r: r[0][0] == 2, 30, "attempt 2 of s.pub")
    assert len(effects.calls) == 2
    assert await outbox_events(env, run) == []


# --- every Action kind, applied by hand to a claimed run ------------------------------------------------------------------------


class Applied:
    """A claimed run of a two-step plan, a driver that is not running, and the snapshot it applies from."""

    def __init__(self, env, run, plan, worker, driver):
        self.env, self.run, self.plan, self.worker, self.driver = env, run, plan, worker, driver

    async def apply(self, action) -> None:
        await self.driver._apply(await self.driver.load(), action)

    async def rows(self, step: str = "s.two") -> list[tuple]:
        return await self.env.sql(
            "SELECT attempt, status, step_key, degradation, outputs FROM core.step_attempts "
            "WHERE run_id = %s AND step_id = %s ORDER BY attempt",
            (self.run, step),
        )


def two(run: str):
    return fixture_plan(run, (task("s.one"), task("s.two", needs=("s.one",), on_exhausted="degrade:baselines_only")))


async def applied(env, plan_of=two, *, request=None, replanner=None, capacity=None) -> Applied:
    run, plan = await env.plan_run(1, plan_of, request=request, notify=False)
    await env.sub.claim(run)
    kw = {} if capacity is None else {"capacity": capacity}
    worker = Worker(env.sub, FixtureProgram(plan_of, **kw), ledger=PgLedger(), drive_poll_s=0.05, replanner=replanner)
    driver = _Driver(worker, run, env.sub._epochs[run])
    worker._drivers[run] = driver
    return Applied(env, run, plan, worker, driver)


async def test_mark_skipped_adds_a_row_and_its_event_once(rh):
    a = await applied(rh)
    key = skip_key(a.run, 1, "s.two")
    action = MarkSkipped(step_id="s.two", revision=1, attempt=1, resource="batch", step_key=key, reason="when_false")
    await a.apply(action)
    await a.apply(action)
    assert [r[:3] for r in await a.rows()] == [(1, "skipped", key)]
    assert await rh.kinds(a.run, "step.skipped") == [{"revision": 1, "attempt": 1, "reason": "when_false"}]


async def artifact_of(env, a: Applied, step: str, sha: str, attempt: int = 1) -> None:
    await env.sql(
        "INSERT INTO core.artifacts (alias, sha256, project_id, run_id, revision, attempt, kind, media_type, size_bytes, "
        "storage, location) VALUES (%s, %s, 'demo', %s, 1, %s, 'spec.json', 'application/json', 2, 'cas', %s)",
        (f"art://demo/{a.run}/{step}/out", sha, a.run, attempt, f"sha256/{sha[:2]}/{sha[2:4]}/{sha}"),
    )


async def test_mark_succeeded_is_the_memos_outputs_with_their_aliases_registered(rh):
    a = await applied(rh)
    sha = "a" * 64
    await artifact_of(rh, a, "s.one", sha)
    ref = substrate_ref(a.run, 1, "s.one", 1)
    action = MarkSucceeded(
        step_id="s.two",
        revision=1,
        attempt=1,
        resource="batch",
        step_key="b" * 64,
        source_ref=ref,
        outputs=(OutputRef(name="out", sha256=sha),),
    )
    await a.apply(action)
    await a.apply(action)
    (row,) = await a.rows()
    assert row[:3] == (1, "succeeded", "b" * 64)
    assert row[4] == [{"name": "out", "alias": f"art://demo/{a.run}/s.two/out", "sha256": sha}]
    (completed,) = await rh.kinds(a.run, "step.completed")
    EVENT_MODELS["step.completed"].model_validate(completed)
    assert completed["outputs"] == row[4] and completed["attempt"] == 1
    assert await rh.sql("SELECT sha256, kind FROM core.artifacts WHERE alias = %s", (f"art://demo/{a.run}/s.two/out",)) == [
        (sha, "spec.json")
    ]
    assert len([e for k, e in await rh.events(a.run) if k == "artifact.registered"]) == 1


async def test_mark_degraded_runs_the_named_degradation_and_writes_a_degraded_row(rh):
    a = await applied(rh)
    action = MarkDegraded(
        step_id="s.two",
        revision=1,
        attempt=2,
        resource="batch",
        step_key="c" * 64,
        failed_attempt=1,
        degradation="baselines_only",
    )
    await a.apply(action)
    await a.apply(action)
    ((attempt, status, _, degradation, outputs),) = await a.rows()
    assert (attempt, status, degradation) == (2, "degraded", "baselines_only")
    body = json.dumps(
        {"degradation": "baselines_only", "output": "out", "step_id": "s.two"}, separators=(",", ":"), sort_keys=True
    ).encode()
    assert outputs[0]["sha256"] == hashlib.sha256(body).hexdigest()
    (data,) = await rh.kinds(a.run, "step.degraded")
    EVENT_MODELS["step.degraded"].model_validate(data)
    assert await run_status(rh, a.run) == "running"


async def test_an_unknown_degradation_is_the_named_run_failure(rh):
    a = await applied(rh)
    await rh.sub.start_step(a.run, 1, "s.one", 1, "batch", "5" * 64)
    await a.apply(
        MarkDegraded(
            step_id="s.two",
            revision=1,
            attempt=2,
            resource="batch",
            step_key="c" * 64,
            failed_attempt=1,
            degradation="no_such_thing",
        )
    )
    assert await run_status(rh, a.run) == "failed"
    (failed,) = await rh.kinds(a.run, "run.failed")
    assert failed["reason"] == "degradation_unavailable:no_such_thing"
    assert await a.rows() == []
    assert await rh.sql("SELECT status, error->>'failure' FROM core.step_attempts WHERE run_id = %s", (a.run,)) == [
        ("cancelled", "cancelled")
    ]


async def test_ask_owner_opens_one_batch_with_the_settings_timeout(rh):
    a = await applied(rh, request={"reply_to": {"chat_id": 7, "message_id": 8}})
    await rh.sql("UPDATE core.settings SET value = '120' WHERE key = 'questions.timeout_s'")
    qid = question_id(a.run, "1:s.two:1:ask_owner")
    action = AskOwner(question_id=qid, step_id="s.two", step_title="s.two", revision=1, attempt=1, failure="error",
                      prompt="Retry, skip or abort?")
    await a.apply(action)
    await a.apply(action)
    ((batch, left),) = await rh.sql(
        "SELECT batch_id, extract(epoch FROM deadline_at - created_at) FROM core.questions WHERE id = %s", (qid,)
    )
    assert batch == "b_" + qid.removeprefix("q_") and float(left) == pytest.approx(120, abs=1)
    assert len(await rh.kinds(a.run, "question.asked")) == 1
    assert await rh.sql("SELECT count(*) FROM core.outbox WHERE run_id = %s AND kind = 'tg.send'", (a.run,)) == [(1,)]


def open_gate_action(run: str, kind: str = "approve_l2", timeout_s: int | None = 3600) -> OpenGate:
    return OpenGate(
        gate_id=gate_id(run, f"s.two:{'9' * 64}:before:{kind}"),
        gate_kind=kind,
        step_id="s.two",
        revision=1,
        attempt=None,
        when="before",
        default_action="reject",
        timeout_s=timeout_s,
        prompt="Go on?",
    )


async def test_open_gate_writes_the_scheduler_payload_once_with_no_owner_attempt(rh):
    a = await applied(rh)
    action = open_gate_action(a.run)
    await a.apply(action)
    await a.apply(action)
    assert await rh.sql(
        "SELECT status, owner_attempt, kind, payload->>'prompt' FROM core.gates WHERE id = %s", (action.gate_id,)
    ) == [("open", None, "approve_l2", "Go on?")]
    assert len(await rh.kinds(a.run, "gate.opened")) == 1


async def test_expire_gate_applies_the_default_once_the_deadline_passed_and_not_before(rh):
    a = await applied(rh)
    action = open_gate_action(a.run)
    await a.apply(action)
    await a.apply(ExpireGate(gate_id=action.gate_id, action="reject"))
    assert await rh.kinds(a.run, "gate.expired") == []  # not due
    await rh.sql("UPDATE core.gates SET deadline_at = now() - interval '1 second' WHERE id = %s", (action.gate_id,))
    await a.apply(ExpireGate(gate_id=action.gate_id, action="reject"))
    await a.apply(ExpireGate(gate_id=action.gate_id, action="reject"))
    assert len(await rh.kinds(a.run, "gate.expired")) == 1
    assert await rh.sql("SELECT status, decided_by FROM core.gates WHERE id = %s", (action.gate_id,)) == [("expired", "timeout")]


async def test_cancel_attempt_ends_it_and_its_own_gate_and_questions_in_one_transaction_and_leaves_scheduler_gates(rh):
    a = await applied(rh)
    scheduler = open_gate_action(a.run)
    await a.apply(scheduler)
    key = step_key(plan=a.plan, step_id="s.two", inputs={}, image=None)
    ref = await rh.sub.start_step(a.run, 1, "s.two", 1, "batch", key)
    own = gate_id(a.run, "s.two:1:1:approve_l2")
    payload = GatePayload(
        kind="approve_l2",
        title="t",
        prompt="p",
        run_id=a.run,
        revision=1,
        step_id="s.two",
        body=L2Body(target="t", purpose="p", usd=0.0),
    )
    ctx = _Context(
        a.driver,
        await a.driver.load(),
        a.plan,
        StartStep(step_id="s.two", revision=1, attempt=1, resource="batch", step_key=key, inputs=(), image=None),
        ref,
    )
    await ctx.take_slot(fresh=True)
    waiting = asyncio.create_task(ctx.gate(GateRequest(own, "approve_l2", payload, "reject", None)))
    await rh.until(
        "SELECT status FROM core.step_attempts WHERE run_id = %s", (a.run,), lambda r: r == [("waiting_gate",)], 10, "parked"
    )
    await a.apply(CancelAttempt(step_id="s.two", revision=1, attempt=1, reason="superseded"))
    assert await rh.sql("SELECT status, error->>'failure' FROM core.step_attempts WHERE run_id = %s", (a.run,)) == [
        ("cancelled", "superseded")
    ]
    assert await rh.sql("SELECT id, status FROM core.gates WHERE run_id = %s AND status <> 'open'", (a.run,)) == [
        (own, "cancelled")
    ]
    assert await rh.sql("SELECT status FROM core.gates WHERE id = %s", (scheduler.gate_id,)) == [("open",)]
    await asyncio.gather(waiting, return_exceptions=True)
    await ctx.free_slot()


def locking(run: str):
    prereg = Preregistration(primary_metric="m", holdout_fingerprint="$steps.s.one.out.fingerprint")
    plan = fixture_plan(run, (task("s.one"), task("s.two", needs=("s.one",), requires_lock=True, confirmatory=True)))
    return plan.model_copy(update={"preregistration": prereg})


async def test_lock_preregistration_applies_the_next_revision_locked_with_no_gate(rh):
    a = await applied(rh, locking)
    body = json.dumps({"fingerprint": "f" * 64}).encode()
    sha = await rh.blobs.put_bytes(body)
    await rh.sub.start_step(a.run, 1, "s.one", 1, "batch", step_key(plan=a.plan, step_id="s.one", inputs={}, image=None))
    await rh.sql(
        "UPDATE core.step_attempts SET status = 'succeeded', finished_at = now(), outputs = %s WHERE run_id = %s",
        (Jsonb([{"name": "out", "alias": f"art://demo/{a.run}/s.one/out", "sha256": sha}]), a.run),
    )
    await a.apply(LockPreregistration(revision=1, step_id="s.two"))
    await a.apply(LockPreregistration(revision=1, step_id="s.two"))
    assert await rh.sql(
        "SELECT revision, status, locked_at IS NOT NULL FROM core.plan_revisions WHERE run_id = %s ORDER BY revision", (a.run,)
    ) == [(1, "superseded", False), (2, "approved", True)]
    assert await rh.sql(
        "SELECT ir->'preregistration'->>'holdout_fingerprint' FROM core.plan_revisions WHERE run_id = %s AND revision = 2",
        (a.run,),
    ) == [("f" * 64,)]
    assert len(await rh.kinds(a.run, "plan.locked")) == 1 and await rh.sql("SELECT count(*) FROM core.gates") == [(0,)]


async def test_ready_step_appends_its_event_once(rh):
    a = await applied(rh)
    action = ReadyStep(step_id="s.two", revision=1, attempt=1)
    await a.apply(action)
    await a.apply(action)
    a.driver.readied.clear()  # a re-drive: another driver, the same rows
    await a.apply(action)
    assert await rh.kinds(a.run, "step.ready") == [{"revision": 1, "attempt": 1}]


def replan_action() -> RequestReplan:
    return RequestReplan(revision=1, failures=(ReplanFailure(step_id="s.two", attempt=1, failure="error"),))


async def test_request_replan_with_no_replanner_is_the_named_run_failure_after_ending_the_live_attempts(rh):
    a = await applied(rh)
    scheduler = open_gate_action(a.run)
    await a.apply(scheduler)
    await rh.sub.start_step(a.run, 1, "s.one", 1, "batch", "5" * 64)
    await a.apply(replan_action())
    assert await run_status(rh, a.run) == "failed"
    (failed,) = await rh.kinds(a.run, "run.failed")
    assert failed["reason"] == "replan_failed:s.two"
    assert await rh.sql("SELECT status, error->>'failure' FROM core.step_attempts WHERE run_id = %s", (a.run,)) == [
        ("cancelled", "cancelled")
    ]
    assert await rh.sql("SELECT status FROM core.gates WHERE id = %s", (scheduler.gate_id,)) == [("cancelled",)]


async def test_request_replan_with_a_replanner_gates_its_proposal_once_and_a_rejection_ends_the_run_cancelled(rh):
    calls = []

    async def replanner(run, request):
        calls.append(request)
        return fixture_plan(run.run_id, two(run.run_id).steps, revision=2, parent=1, reason="replan")

    a = await applied(rh, replanner=replanner, request={})
    await a.apply(replan_action())  # starts it: a tick never waits for a replanner
    assert await rh.kinds(a.run, "plan.revision_proposed") == []
    await asyncio.wait_for(asyncio.shield(a.driver.replanning[1]), 10)
    await a.apply(replan_action())  # the tick after it ended applies it
    assert await rh.sql(
        "SELECT revision, status, parent_revision FROM core.plan_revisions WHERE run_id = %s AND revision = 2", (a.run,)
    ) == [(2, "gated", 1)] or await rh.sql(
        "SELECT status FROM core.plan_revisions WHERE run_id = %s AND revision = 2", (a.run,)
    ) == [("approved",)]
    (proposed,) = await rh.kinds(a.run, "plan.revision_proposed")
    assert proposed["revision"] == 2 and proposed["parent_revision"] == 1
    assert (await a.driver.load()).state.replan_pending or await rh.sql(
        "SELECT status FROM core.plan_revisions WHERE run_id = %s AND revision = 2", (a.run,)
    ) == [("approved",)]
    assert len(calls) == 1


def replanning(run: str):
    return fixture_plan(
        run,
        (
            task("a.bad", calls=(), fail_first="error", on_exhausted="replan"),
            task("b.one", calls=(("tool", 0.0),)),
            task("c.next", needs=("b.one",), calls=(("tool", 0.0),)),
        ),
    )


async def test_a_slow_replanner_holds_up_no_other_branch_and_is_called_once(env):
    hang, go, calls = asyncio.Event(), asyncio.Event(), []

    async def replanner(run, request):
        calls.append(request)
        hang.set()
        await go.wait()
        return None

    run, _ = await env.plan_run(1, replanning)
    await env.worker("w-a", FixtureProgram(replanning), replanner=replanner, drive_poll_s=0.1)
    await asyncio.wait_for(hang.wait(), 20)
    await until_event(env, run, "step.completed", "c.next", timeout=10)  # as soon as its inputs exist
    assert await run_status(env, run) == "running"
    go.set()
    await ended(env, run, "failed")
    (failed,) = await env.kinds(run, "run.failed")
    assert failed["reason"].startswith("replan_failed:a.bad") and len(calls) == 1


async def test_a_replanner_that_raises_fails_the_run_by_name(env):
    async def replanner(run, request):
        raise ValueError("the repair broke")

    run, _ = await env.plan_run(1, replanning)
    await env.worker("w-a", FixtureProgram(replanning), replanner=replanner, drive_poll_s=0.1)
    await ended(env, run, "failed")
    (failed,) = await env.kinds(run, "run.failed")
    assert failed["reason"].startswith("internal_error:ValueError")


async def test_a_stop_cancels_a_running_replanner(env):
    hang, ends = asyncio.Event(), []

    async def replanner(run, request):
        hang.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            ends.append("cancelled")
            raise

    await env.plan_run(1, replanning)
    w = await env.worker("w-a", FixtureProgram(replanning), replanner=replanner, drive_poll_s=0.1)
    await asyncio.wait_for(hang.wait(), 20)
    await w.worker.stop(0.1)
    assert ends == ["cancelled"]


async def test_a_rejected_proposal_cancels_the_live_attempts_and_ends_the_run_with_replan_rejected(rh):
    a = await applied(rh)
    plan = fixture_plan(a.run, two(a.run).steps, revision=2, parent=1, reason="replan")
    await rh.sql(
        "INSERT INTO core.plan_revisions (run_id, revision, parent_revision, digest, ir, reason, status) "
        "VALUES (%s, 2, 1, %s, %s, 'replan', 'rejected')",
        (a.run, plan_digest(plan), Jsonb(plan.model_dump(mode="json"))),
    )
    await rh.sub.start_step(a.run, 1, "s.one", 1, "batch", "5" * 64)
    await a.apply(replan_action())
    assert await run_status(rh, a.run) == "cancelled"
    (cancelled,) = await rh.kinds(a.run, "run.cancelled")
    assert cancelled["reason"] == "replan_rejected:s.two" and cancelled["resumable"] is False
    assert await rh.sql("SELECT status FROM core.step_attempts WHERE run_id = %s", (a.run,)) == [("cancelled",)]


async def test_complete_run_cancels_the_open_gates_except_a_resumable_cancel(rh):
    a = await applied(rh)
    gate = open_gate_action(a.run)
    await a.apply(gate)
    await a.apply(CompleteRun(revision=1, status="cancelled", resumable=True, reason="drained"))
    assert await rh.kinds(a.run, "run.cancelled") == [{"status": "cancelled", "reason": "drained", "resumable": True}]
    assert await rh.sql("SELECT status FROM core.gates WHERE id = %s", (gate.gate_id,)) == [("open",)]


@pytest.mark.parametrize(
    ("status", "reason", "resumable"), [("completed", "done", False), ("cancelled", "rejected:s.two", False)]
)
async def test_complete_run_ends_the_run_conditionally_and_cancels_its_gates(rh, status, reason, resumable):
    a = await applied(rh)
    gate = open_gate_action(a.run)
    await a.apply(gate)
    await a.apply(CompleteRun(revision=2, status=status, reason=reason, resumable=resumable))
    assert await run_status(rh, a.run) == "running"  # another revision: nothing
    await a.apply(CompleteRun(revision=1, status=status, reason=reason, resumable=resumable))
    assert await run_status(rh, a.run) == status
    assert await rh.sql("SELECT status FROM core.gates WHERE id = %s", (gate.gate_id,)) == [("cancelled",)]


async def test_fail_run_cancels_the_open_gates_and_questions_with_the_run(rh):
    a = await applied(rh)
    gate = open_gate_action(a.run)
    await a.apply(gate)
    await a.apply(FailRun(revision=1, reason="abort:s.two:error", step_id="s.two"))
    assert await run_status(rh, a.run) == "failed"
    assert await rh.sql("SELECT status FROM core.gates WHERE id = %s", (gate.gate_id,)) == [("cancelled",)]


# --- schedule() over RunState, whole runs ---------------------------------------------------------------------------------------


async def test_a_retry_appends_step_retry_and_starts_a_new_attempt(env):
    def one(run):
        return fixture_plan(run, (task("b.work", calls=(), fail_first="transient", retry=_retries()),))

    run, _ = await env.plan_run(1, one)
    await env.worker("w-a", FixtureProgram(one))
    await ended(env, run)
    assert await env.sql("SELECT attempt, status FROM core.step_attempts WHERE run_id = %s ORDER BY attempt", (run,)) == [
        (1, "failed"),
        (2, "succeeded"),
    ]
    assert await env.kinds(run, "step.retry") == [{"revision": 1, "attempt": 2, "previous_attempt": 1, "failure": "transient"}]


def _retries():
    from ds_agents.plan.ir import RetryPolicy

    return RetryPolicy(max_attempts=2)


async def test_a_before_gate_opens_once_blocks_only_its_step_and_a_rejection_ends_the_run_rejected(env):
    def plan(run):
        return fixture_plan(
            run,
            (
                task("a.gated", gate=GateSpec(when="before", kind="approve_l2", prompt="Go?")),
                task("b.free", calls=(("tool", 0.01),)),
            ),
        )

    run, p = await env.plan_run(1, plan)
    await env.worker("w-a", FixtureProgram(plan))
    gid = gate_id(run, f"a.gated:{step_key(plan=p, step_id='a.gated', inputs={}, image=None)}:before:approve_l2")
    await until_gate(env, gid)
    await until_event(env, run, "step.completed", "b.free")
    assert not await has(env, run, "step.started", "a.gated")
    assert (await env.decide(gid, "reject")).ok
    await ended(env, run, "cancelled")
    (cancelled,) = await env.kinds(run, "run.cancelled")
    assert cancelled["reason"] == "rejected:a.gated" and cancelled["resumable"] is False


async def test_an_expired_scheduler_gate_takes_its_default_through_expire_gate(env):
    def plan(run):
        return fixture_plan(
            run, (task("a.gated", gate=GateSpec(when="after", kind="review", prompt="Ok?", default="approve", timeout_s=1)),)
        )

    run, _ = await env.plan_run(1, plan)
    await env.worker("w-a", FixtureProgram(plan))
    await ended(env, run)
    (expired,) = await env.kinds(run, "gate.expired")
    assert expired["action"] == "approve"


async def test_a_run_of_a_failed_step_with_ask_owner_is_answered_by_its_question_and_defaults_on_a_tick(env):
    def plan(run):
        return fixture_plan(run, (task("a.ask", calls=(), fail_first="error", on_exhausted="ask_owner", retry=_retries()),))

    await env.sql("UPDATE core.settings SET value = '1' WHERE key = 'questions.timeout_s'")
    run, _ = await env.plan_run(1, plan)
    await env.worker("w-a", FixtureProgram(plan))
    await ended(env, run, "failed")  # nobody answered: abort, the default, after 1 s
    assert [e["option"] for e in await env.kinds(run, "question.defaulted")] == ["abort"]
    (failed,) = await env.kinds(run, "run.failed")
    assert failed["reason"].startswith("owner_abort:a.ask")


async def test_a_drain_cancels_a_waiting_attempt_and_settles_the_run_resumable_with_its_gate_cancelled(env):
    from ds_agents.engine import lifecycle

    def plan(run):
        return fixture_plan(run, (task("a.gated", gate_in=True, calls=()),))

    run, _ = await env.plan_run(1, plan)
    await env.worker("w-a", FixtureProgram(plan))
    await until_gate(env, in_step_gate(run))
    await env.until(
        "SELECT status FROM core.step_attempts WHERE run_id = %s", (run,), lambda r: r == [("waiting_gate",)], 10, "parked"
    )
    async with await connect(env.dsn) as conn, conn.transaction():
        await lifecycle.cancel(conn, run, mode="drain", actor="owner:1", reason="owner")
    await env.status_is(run, "cancelled", timeout=20)
    assert await env.sql("SELECT status, error->>'failure' FROM core.step_attempts WHERE run_id = %s", (run,)) == [
        ("cancelled", "drained")
    ]
    assert await env.sql("SELECT status FROM core.gates WHERE id = %s", (in_step_gate(run),)) == [("cancelled",)]


async def test_an_in_step_question_on_one_branch_lets_another_finish(env):
    def plan(run):
        return fixture_plan(run, (task("a.asks", ask_in=["first"], calls=()), task("b.free", calls=(("tool", 0.01),))))

    run, _ = await env.plan_run(1, plan)
    await env.worker("w-a", FixtureProgram(plan))
    await until_event(env, run, "step.completed", "b.free")
    assert await run_status(env, run) == "running"
    ((batch,),) = await env.until(
        "SELECT batch_id FROM core.questions WHERE run_id = %s", (run,), lambda r: bool(r), 10, "the question"
    )
    assert (await env.answer(batch, values={"first": "yes"})).ok
    await ended(env, run)


async def test_a_resume_of_another_revisions_attempt_runs_on_its_own_plan_and_checks_its_key(env):
    """M3a section 6.5: a kept live attempt of revision 1 is re-driven under revision 2 from its own plan row."""

    def one(run):
        return fixture_plan(run, (task("b.keep", calls=(("tool", 0.0),)), task("b.other", calls=(("tool", 0.0),))))

    run, plan = await env.plan_run(1, one, notify=False)
    seed = await env.instance("w-seed")
    await seed.claim(run)
    key = step_key(plan=plan, step_id="b.keep", inputs={}, image=None)
    await seed.start_step(run, 1, "b.keep", 1, "batch", key)
    await seed.release(run)
    await apply_revision(env, fixture_plan(run, plan.steps, revision=2, parent=1, reason="replan"))
    await env.worker("w-a", FixtureProgram(one))
    await ended(env, run)
    assert await env.sql(
        "SELECT revision, attempt, status FROM core.step_attempts WHERE run_id = %s AND step_id = 'b.keep' ORDER BY attempt",
        (run,),
    ) == [(1, 1, "succeeded"), (2, 2, "succeeded")]


async def test_a_resume_whose_key_no_longer_matches_fails_the_run_by_name(env):
    def one(run):
        return fixture_plan(run, (task("b.keep", calls=(("tool", 0.0),)),))

    run, _ = await env.plan_run(1, one, notify=False)
    seed = await env.instance("w-seed")
    await seed.claim(run)
    await seed.start_step(run, 1, "b.keep", 1, "batch", "5" * 64)
    await seed.release(run)
    await env.worker("w-a", FixtureProgram(one))
    await ended(env, run, "failed")
    (failed,) = await env.kinds(run, "run.failed")
    assert failed["reason"].startswith(f"internal_error:{StepKeyMismatch.__name__}")


async def test_stop_during_a_gate_wait_leaves_the_row_and_another_worker_takes_it_with_no_second_event(env):
    def one(run):
        return fixture_plan(run, (task("a.gated", gate_in=True, calls=(("tool", 0.0),)),))

    run, _ = await env.plan_run(1, one, request={"reply_to": {"chat_id": 7, "message_id": 8}})
    a = await env.worker("w-a", FixtureProgram(one), drive_poll_s=60)
    await until_gate(env, in_step_gate(run))
    await env.until(
        "SELECT status FROM core.step_attempts WHERE run_id = %s", (run,), lambda r: r == [("waiting_gate",)], 10, "parked"
    )
    started = time.monotonic()
    await a.worker.stop(30)
    assert time.monotonic() - started < 10  # a gate wait never delays a stop by its poll
    assert await env.sql("SELECT status FROM core.step_attempts WHERE run_id = %s", (run,)) == [("waiting_gate",)]
    before = len(await env.kinds(run, "gate.opened"))
    b = await env.worker("w-b", FixtureProgram(one))
    await env.until("SELECT 1", (), lambda _: b.worker.held == {run}, 20, "the takeover")
    assert (await env.decide(in_step_gate(run))).ok
    await ended(env, run)
    assert len(await env.kinds(run, "gate.opened")) == before == 1
    assert await env.sql("SELECT count(*) FROM core.outbox WHERE run_id = %s AND kind = 'tg.send'", (run,)) == [(1,)]


async def test_a_new_revision_hides_the_open_gates_it_no_longer_derives_and_keeps_their_rows(env):
    def gated(**more):
        return task("a.gated", gate=GateSpec(when="before", kind="approve_l2", prompt="Go?"), **more)

    def before_gate(run, p):
        return gate_id(run, f"a.gated:{step_key(plan=p, step_id='a.gated', inputs={}, image=None)}:before:approve_l2")

    def plan(run):
        return fixture_plan(run, (gated(),))

    run, p = await env.plan_run(1, plan, request={"reply_to": {"chat_id": 7, "message_id": 8}})
    await env.worker("w-a", FixtureProgram(plan))
    gid = before_gate(run, p)
    await until_gate(env, gid)
    second = fixture_plan(run, (gated(calls=(("tool", 0.5),)),), revision=2, parent=1, reason="replan")  # other args, another key
    await apply_revision(env, second)
    await env.until(
        "SELECT count(*) FROM core.outbox WHERE dedupe_key = %s",
        (f"{run}:hide:{gid}:2",),
        lambda r: r[0][0] == 1,
        15,
        "the hide card",
    )
    assert await env.sql("SELECT status FROM core.gates WHERE id = %s", (gid,)) == [("open",)]
    new_id = before_gate(run, second)
    await until_gate(env, new_id)
    assert (await env.decide(new_id, "reject")).ok
    await ended(env, run, "cancelled")
    assert await env.sql("SELECT status FROM core.gates WHERE id = %s", (gid,)) == [("cancelled",)]  # the run's end cancels it


async def test_a_report_gate_opens_after_critic_grounding_with_no_deadline_and_an_approval_completes(env):
    def plan(run):
        return fixture_plan(run, (task("critic.grounding", calls=()),))

    run, _ = await env.plan_run(1, plan, request={"reply_to": {"chat_id": 7, "message_id": 8}})
    await env.worker("w-a", FixtureProgram(plan))
    gid = gate_id(run, "1:_run:report")
    await until_gate(env, gid)
    assert await env.sql("SELECT kind, deadline_at, step_id, owner_attempt FROM core.gates WHERE id = %s", (gid,)) == [
        ("report", None, None, None)
    ]
    assert await run_status(env, run) == "running"
    assert (await env.decide(gid)).ok
    await ended(env, run)


async def test_a_forks_memo_takes_its_parents_results_except_at_step_and_its_descendants(env):
    """M3a section 6.1: a fork re-runs from `at_step`; what is before it comes through the memo, with no call of its own."""

    def plan(run):
        return fixture_plan(run, (task("s.up", calls=(("tool", 0.0),)), task("s.down", reads=("s.up",), calls=(("tool", 0.0),))))

    parent, _ = await env.plan_run(1, plan)
    w = await env.worker("w-a", FixtureProgram(plan))
    await ended(env, parent)
    await env.until("SELECT 1", (), lambda _: w.worker.held == frozenset(), 10, "the parent's release")
    run, _ = await env.plan_run(2, plan, notify=False)
    await env.sql(
        "UPDATE core.runs SET fork_of = %s WHERE id = %s", (Jsonb({"run": parent, "revision": 1, "at_step": "s.down"}), run)
    )
    await env.sql("SELECT pg_notify('run_events', %s)", (run + ":1",))
    await ended(env, run)
    assert await env.sql("SELECT DISTINCT step_id FROM core.journal WHERE run_id = %s", (run,)) == [("s.down",)]
    assert await env.sql("SELECT status FROM core.step_attempts WHERE run_id = %s AND step_id = 's.up'", (run,)) == [
        ("succeeded",)
    ]


# --- the wiring (engine/orchestrator.py) ----------------------------------------------------------------------------------------


async def test_the_wiring_reads_questions_timeout_s_into_the_deps(rh, monkeypatch, test_config):
    from ds_agents.db.pool import make_pool
    from ds_agents.engine import orchestrator
    from ds_agents.tools import registry as tools

    monkeypatch.setattr(tools, "_IMPLS", dict(tools._IMPLS))   # production_deps registers two tools: not into later tests
    monkeypatch.setattr("ds_agents.plan.catalogue.load_catalogue", lambda root: NO_CONTENT)
    await rh.sql("UPDATE core.settings SET value = '7200' WHERE key = 'questions.timeout_s'")
    pool = make_pool(rh.dsn, name="t", max_size=1)
    await pool.open()
    try:
        program = await orchestrator._default_program(pool)
        assert isinstance(program, PlanProgram)
        assert program.deps.question_timeout_s == 7200
        assert program.deps.catalogue is NO_CONTENT
        await rh.sql("DELETE FROM core.settings WHERE key = 'questions.timeout_s'")
        assert (await orchestrator._default_program(pool)).deps.question_timeout_s == 14400
    finally:
        await pool.close()


async def test_a_t0_revision_stays_with_the_intake_program_and_a_compiled_plan_goes_to_schedule(env):
    class Intake:
        seen: list = []

        async def bootstrap(self, run, blobs):
            self.seen.append("bootstrap")
            return await FixtureProgram(lambda r: fixture_plan(r, (task("t.zero", calls=()),), reason="intake")).bootstrap(
                run, blobs
            )

        def schedule(self, run):
            self.seen.append("schedule")
            rev = run.revision
            mine = [a for a in run.attempts if a.step_id == "t.zero"]
            if not mine:
                key = step_key(plan=rev, step_id="t.zero", inputs={}, image=None)
                return (
                    StartStep(step_id="t.zero", revision=1, attempt=1, resource="batch", step_key=key, inputs=(), image=None),
                )
            if mine[-1].status == "succeeded":
                return (CompleteRun(revision=1, status="completed", reason="answered"),)
            return ()

        async def run_step(self, ctx):
            self.seen.append("run_step")
            return StepResult("succeeded")

    intake = Intake()
    run = await env.run(1)
    await env.worker("w-a", PlanProgram(RuntimeDeps(catalogue=NO_CONTENT), intake=intake))
    await ended(env, run)
    assert {"bootstrap", "schedule", "run_step"} <= set(intake.seen)
    assert (await env.kinds(run, "run.completed"))[0]["reason"] == "answered"


async def test_plan_program_with_no_source_of_plans_refuses_by_name(env):
    run = await env.run(1)
    await env.worker("w-a", PlanProgram(RuntimeDeps(catalogue=NO_CONTENT)))
    await ended(env, run, "failed")
    (failed,) = await env.kinds(run, "run.failed")
    assert failed["reason"].startswith("internal_error:")


async def test_a_plan_program_run_reaches_the_real_runtime_for_a_gate_kind_step(env):
    def plan(run):
        return fixture_plan(run, (gate_step("a.ask"),))

    run, _ = await env.plan_run(1, plan)
    await env.worker("w-a", PlanProgram(RuntimeDeps(catalogue=NO_CONTENT)))
    gid = gate_id(run, "a.ask:1:ask")
    await until_gate(env, gid)
    assert await env.sql("SELECT status, owner_attempt FROM core.gates WHERE id = %s", (gid,)) == [("open", 1)]
    assert (await env.decide(gid)).ok
    await ended(env, run)
    assert await env.sql("SELECT status FROM core.step_attempts WHERE run_id = %s", (run,)) == [("succeeded",)]
