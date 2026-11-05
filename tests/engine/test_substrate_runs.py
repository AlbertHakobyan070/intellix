"""M2-4's acceptance tests, in process (docs/contracts/M2b.md §12, M2-4 row): the lease, the probe, the slots, `cancel_step`,
`reconcile`, the driver and stopping, on throwaway PostgreSQL databases (`pg_dsn`). The test program is `TestProgram` of
`substrate_child.py`; a few subclasses below plant one behaviour each. Crash and lease-kill tests are in test_substrate_crash.py.

Several tests reach into `_Driver._slot` and `Worker._recover` internals on purpose: a slot round and a recovery are not
observable from outside in a deterministic way (no step has more than one attempt on `TestProgram`)."""
from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import Counter
from contextlib import suppress

import psycopg
import pytest
from psycopg.types.json import Jsonb

from ds_agents.budget.pg_ledger import PgLedger
from ds_agents.db.pool import connect
from ds_agents.engine import lifecycle
from ds_agents.engine.actions import CancelAttempt, CompleteRun, StartStep
from ds_agents.engine.program import StepResult
from ds_agents.engine.substrate import CallSpec, Fenced, StepCancelled
from ds_agents.engine.substrate_reconciler import (
    CANCEL_FAILURE,
    SLOT_CAPACITY,
    LeaseLost,
    ReconcilerSubstrate,
    Worker,
    WorkerStopping,
    _Driver,
)
from ds_agents.outbox import enqueue_tg
from ds_agents.payloads import TgSend
from ds_agents.plan.canonical import plan_digest, substrate_ref
from ds_agents.plan.ir import PlanRevision
from tests.engine.substrate_child import STEP_ID, TestProgram
from tests.engine.support import STEP, STEP_KEY, MemoryBlobs, ReconcilerHarness, Thunk, ref, run_id, spec

# --- helpers ------------------------------------------------------------------------------------------------------------------

class Died(Exception):
    def __init__(self, code: int) -> None:
        super().__init__(f"die({code})")
        self.code = code


class W:
    """A started worker: its substrate, the Worker, the task running it and the exit codes `die` saw (`dead` is set by `die`,
    so a test waits on it rather than on a deadline tuned to this PC)."""

    def __init__(self, sub: ReconcilerSubstrate, worker: Worker, died: list[int], dead: asyncio.Event) -> None:
        self.sub, self.worker, self.died, self.dead = sub, worker, died, dead
        self.task: asyncio.Task | None = None


class Env(ReconcilerHarness):
    """A harness that also runs Workers and creates `created` runs; everything is stopped and closed at teardown."""

    def __init__(self, dsn: str) -> None:
        super().__init__(dsn)
        self.workers: list[W] = []

    async def worker(self, name: str, program, *, probe_s: float = 3600, claim_poll_s: float = 0.1, drive_poll_s: float = 0.5,
                     retry_s: float = 0.1, start: bool = True) -> W:
        sub = await self.instance(name)
        died: list[int] = []
        dead = asyncio.Event()

        def die(code: int):
            died.append(code)
            dead.set()
            raise Died(code)

        worker = Worker(sub, program, ledger=PgLedger(), claim_poll_s=claim_poll_s, drive_poll_s=drive_poll_s, probe_s=probe_s,
                        retry_s=retry_s, die=die)
        w = W(sub, worker, died, dead)
        self.workers.append(w)
        if start:
            await self.begin(w)
        return w

    @staticmethod
    async def begin(w: W) -> None:
        w.task = asyncio.create_task(w.worker.run(), name=f"worker {w.sub.worker}")
        await asyncio.wait_for(w.worker.listening.wait(), 10)

    async def run(self, n: int, status: str = "created", *, request: dict | None = None, drain: bool = False,
                  notify: bool = True) -> str:
        run = run_id(n)
        await self.sql("INSERT INTO core.projects (id, title) VALUES ('demo', 'Demo') ON CONFLICT (id) DO NOTHING")
        await self.sql("INSERT INTO core.runs (id, project_id, tier, status, title, request, origin, data_policy, "
                       "engines_profile, drain_requested) VALUES (%s, 'demo', 'T2', %s, 'a run', %s, 'cli', 'cloud_ok', "
                       "'test', %s)",
                       (run, status, Jsonb(request or {}), drain))
        if notify:
            await self.sql("SELECT pg_notify('run_events', %s)", (run + ":1",))
        return run

    async def until(self, query: str, params: tuple, want, timeout: float = 20, what: str = "") -> list[tuple]:
        """Poll `query` until its rows satisfy `want(rows)`; AssertionError after `timeout`. One connection for the whole wait: a
        new one per poll exhausts Windows' client ports under a full suite (WSAEADDRINUSE)."""
        deadline = time.monotonic() + timeout
        async with await connect(self.dsn, autocommit=True) as conn:
            while True:
                cur = await conn.execute(query, params)
                rows = await cur.fetchall() if cur.description else []
                if want(rows):
                    return rows
                if time.monotonic() > deadline:
                    raise AssertionError(f"timed out after {timeout}s waiting for {what or query}; last rows {rows}")
                await asyncio.sleep(0.05)

    async def status_is(self, run: str, status: str, timeout: float = 20) -> None:
        await self.until("SELECT status FROM core.runs WHERE id = %s", (run,), lambda r: r[0][0] == status, timeout,
                         f"{run} to be {status}")

    async def event_kinds(self, run: str) -> list[str]:
        return [k for k, _ in await self.events(run)]

    async def count(self, run: str, kind: str) -> int:
        return (await self.sql("SELECT count(*) FROM core.events WHERE run_id = %s AND kind = %s", (run, kind)))[0][0]

    async def advisory(self) -> list[tuple]:
        """(objsubid, classid, objid) of every granted advisory lock in this database."""
        return await self.sql("SELECT objsubid, classid::bigint, objid::bigint FROM pg_locks "
                              "WHERE locktype = 'advisory' AND granted AND database = "
                              "(SELECT oid FROM pg_database WHERE datname = current_database())")

    async def terminate(self, application_name: str, pid: int | None = None) -> int:
        rows = await self.sql("SELECT pg_terminate_backend(pid, 10000) FROM pg_stat_activity WHERE application_name = %s "
                              "AND (%s::int IS NULL OR pid = %s)", (application_name, pid, pid))
        return len(rows)

    async def close(self) -> None:
        for w in self.workers:
            with suppress(Exception):
                await w.worker.stop(1.0)
            if w.task is not None:
                with suppress(Exception, asyncio.CancelledError):
                    await asyncio.wait_for(w.task, 10)
        await super().close()


async def no_locks(env: Env, timeout: float = 5) -> bool:
    """True once no advisory lock is held: a closed session's locks go when its backend has exited, a moment later."""
    deadline = time.monotonic() + timeout
    while await env.advisory():
        if time.monotonic() > deadline:
            return False
        await asyncio.sleep(0.05)
    return True


@pytest.fixture
async def env(pg_dsn):
    e = Env(pg_dsn)
    try:
        yield e
    finally:
        await e.close()


@pytest.fixture
async def rh(pg_dsn):
    """The conftest's `rh`, as an Env (a reconciler harness with `sub` = worker-a, plus the lock and session helpers)."""
    e = Env(pg_dsn)
    await e.start()
    try:
        yield e
    finally:
        await e.close()


class LedgerHooks:
    """CallHooks that reserve one tool_call at issue, commit it at commit and release it on error."""

    def __init__(self, ledger: PgLedger | None = None) -> None:
        self.ledger = ledger or PgLedger()

    async def on_issue(self, conn, spec, issue):
        await self.ledger.reserve(conn, run_id=spec.run_id, step_id=spec.step_id, call_key=spec.call_key, issue=issue,
                                  estimate={"tool_calls": 1})

    async def on_reissue(self, conn, spec, prior_issue, uncommitted):
        await self.ledger.release(conn, call_key=spec.call_key, issue=prior_issue)

    async def on_commit(self, conn, spec, issue, result):
        await self.ledger.commit(conn, run_id=spec.run_id, step_id=spec.step_id, call_key=spec.call_key, issue=issue,
                                 actual={"tool_calls": 1})

    async def on_error(self, conn, spec, issue, exc):
        await self.ledger.release(conn, call_key=spec.call_key, issue=issue)


class SlowProgram(TestProgram):
    """TestProgram whose calls reserve and commit a tool_call (so the tests can see a charge)."""

    async def run_step(self, ctx):
        hooks = LedgerHooks(ctx.ledger)
        for i in range(1, self.calls + 1):
            s = CallSpec(run_id=ctx.run.run_id, revision=ctx.plan.revision, step_id=STEP_ID, attempt=ctx.attempt, call_seq=i,
                         step_key=ctx.step_key, kind="tool", name="test.sleep", side_effect="L0", request={"i": i})

            async def thunk(i=i):
                if self.on_call is not None:
                    await self.on_call(i)
                await asyncio.sleep(self.call_s)
                return {"i": i}

            await ctx.durable_call(s, thunk, hooks=hooks)
        run = ctx.run.run_id

        async def finish(conn, seq):
            await enqueue_tg(conn, TgSend(chat_id=1, text=f"effect of {run}"), dedupe_key=f"{run}:effect", run_id=run)

        return StepResult("succeeded", finish=finish)


def plan_for(run: str) -> PlanRevision:
    class Snap:                                         # TestProgram.plan reads only these three
        run_id, project_id, data_policy = run, "demo", "cloud_ok"

    return TestProgram().plan(Snap)


def start_action(*, attempt: int = 1, resume: bool = False) -> StartStep:
    return StartStep(step_id=STEP_ID, revision=1, attempt=attempt, resource="batch", step_key=STEP_KEY, inputs=(), image=None,
                     resume=resume)


async def driver_for(rh: ReconcilerHarness, n: int = 1, *, drain: bool = False) -> tuple[_Driver, str, StartStep]:
    """A claimed run of `rh.sub` with attempt 1 of `test.work` started, and a driver object (not running) to call `_slot` on."""
    run = await rh.new_run(n)
    action = start_action()
    ref_ = await rh.sub.start_step(run, 1, STEP_ID, 1, "batch", action.step_key)
    if drain:  # a drain after the start
        await rh.set_run(run, "running", drain=True)
    worker = Worker(rh.sub, TestProgram(), ledger=PgLedger())
    return _Driver(worker, run, rh.sub._epochs[run]), ref_, action


async def fill_batch(rh: ReconcilerHarness, b: ReconcilerSubstrate, first: int = 10) -> list[str]:
    """`b` holds all three batch slots, one per run."""
    runs = []
    for k in range(SLOT_CAPACITY["batch"]):
        run = await rh.new_run(first + k, claim=False)
        await b.claim(run)
        assert await b.try_slot(run, "batch") is not None
        runs.append(run)
    return runs


# --- Lease --------------------------------------------------------------------------------------------------------------------

async def test_listen_is_up_before_the_first_claim_scan(env, monkeypatch):
    seen: list[bool] = []
    original = Worker._claim_scan

    async def scan(self):
        seen.append(self.listening.is_set())
        await original(self)

    monkeypatch.setattr(Worker, "_claim_scan", scan)
    await env.run(1)
    w = await env.worker("w-a", TestProgram(calls=1))
    await env.status_is(run_id(1), "completed")
    assert seen and all(seen)
    assert w.worker.listening.is_set()


async def test_a_run_created_after_start_is_claimed_by_notify_not_by_the_poll(env):
    await env.worker("w-a", TestProgram(calls=1), claim_poll_s=60, drive_poll_s=60)      # polls would take a minute
    await asyncio.sleep(0.3)                                                            # the first (empty) scan is done
    run = await env.run(1)                                                              # inserts the row and NOTIFYs
    await env.status_is(run, "completed", timeout=10)


async def test_claim_writes_run_claimed_with_epoch_worker_and_previous_epoch(rh):
    run = await rh.new_run(1, claim=False)
    assert await rh.sub.claim(run) == 1
    assert await rh.kinds(run, "run.claimed") == [{"epoch": 1, "worker": "worker-a", "previous_epoch": 0}]
    await rh.sub.release(run)
    b = await rh.instance("worker-b")
    assert await b.claim(run) == 2
    assert (await rh.kinds(run, "run.claimed"))[1] == {"epoch": 2, "worker": "worker-b", "previous_epoch": 1}
    assert await rh.sql("SELECT driver_epoch FROM core.runs WHERE id = %s", (run,)) == [(2,)]
    assert [a for (a,) in await rh.sql("SELECT actor FROM core.events WHERE run_id = %s AND kind = 'run.claimed' ORDER BY seq",
                                       (run,))] == ["system", "system"]


@pytest.mark.parametrize(("status", "live", "claimable"), [
    ("created", False, True), ("planning", False, True), ("running", False, True), ("draining", False, True),
    ("paused", False, False), ("paused_quota", False, False), ("awaiting_gate", False, False),
    ("paused", True, True), ("paused_quota", True, True), ("awaiting_gate", True, True),
    ("completed", False, False), ("failed", False, False), ("cancelled", False, False)])
async def test_require_claimable_follows_the_status_rule_and_holds_nothing_when_refused(rh, status, live, claimable):
    run = await rh.new_run(1, claim=False)
    if live:                                                        # a live attempt needs a claim: take it, start, give it up
        await rh.sub.claim(run)
        await rh.sub.start_step(run, 1, STEP_ID, 1, "batch", STEP_KEY)
        await rh.sub.release(run)
    await rh.set_run(run, status)
    before = await rh.events(run)
    epoch = await rh.sub.claim(run, require_claimable=True)
    if claimable:
        assert epoch is not None and run in rh.sub._leases
    else:
        assert epoch is None
        assert run not in rh.sub._leases and run not in rh.sub._epochs
        assert await rh.events(run) == before                       # nothing written
        assert await rh.advisory() == []                            # the lock went with the refusal


async def test_require_claimable_false_claims_whatever_the_status(rh):
    run = await rh.new_run(1, claim=False)
    await rh.set_run(run, "completed")
    assert await rh.sub.claim(run) == 1


async def test_the_lease_session_has_its_name_timeout_and_keepalives(rh):
    run = await rh.new_run(1)
    lease = rh.sub._leases[run]
    settings = {}
    for name in ("statement_timeout", "tcp_keepalives_idle", "tcp_keepalives_interval", "tcp_keepalives_count"):
        settings[name] = (await (await lease.execute(f"SHOW {name}")).fetchone())[0]
    assert settings == {"statement_timeout": "5s", "tcp_keepalives_idle": "10", "tcp_keepalives_interval": "5",
                        "tcp_keepalives_count": "3"}
    assert await rh.sql("SELECT application_name FROM pg_stat_activity WHERE pid = %s", (lease.info.backend_pid,)) == [
        ("dsa-lease:worker-a",)]


async def test_a_claim_behind_a_fenced_transaction_is_cancelled_after_5s_and_a_later_claim_succeeds(rh):
    run = await rh.new_run(1, claim=False)
    holder = await connect(rh.dsn, autocommit=True)
    try:
        async with holder.transaction():
            await holder.execute("SELECT 1 FROM core.runs WHERE id = %s FOR UPDATE", (run,))
            started = time.monotonic()
            with pytest.raises(psycopg.errors.QueryCanceled, match="statement timeout"):      # the cause, not a time window
                await asyncio.wait_for(rh.sub.claim(run), 60)                                # a missing timeout fails, not hangs
            assert time.monotonic() - started > 4.5                                          # the server's 5 s, not sooner
            assert run not in rh.sub._leases and run not in rh.sub._epochs
            for _ in range(60):                                                  # the backend exits a moment after the close
                if not await rh.advisory():
                    break
                await asyncio.sleep(0.05)
            assert await rh.advisory() == []                                    # the session ended, and its lock with it
            assert await rh.sql("SELECT count(*) FROM pg_stat_activity WHERE application_name = 'dsa-lease:worker-a'") == [(0,)]
    finally:
        await holder.close()
    assert await rh.sub.claim(run) == 1                                        # the failed claim bumped nothing
    assert await rh.kinds(run, "run.claimed") == [{"epoch": 1, "worker": "worker-a", "previous_epoch": 0}]


async def test_the_worker_retries_a_claim_cancelled_behind_a_fenced_transaction(env, caplog):
    caplog.set_level(logging.WARNING, logger="ds_agents.engine")
    run = await env.run(1)
    holder = await connect(env.dsn, autocommit=True)
    try:
        async with holder.transaction():
            await holder.execute("SELECT 1 FROM core.runs WHERE id = %s FOR UPDATE", (run,))
            w = await env.worker("w-a", TestProgram(calls=1), claim_poll_s=0.3)
            deadline = time.monotonic() + 60                                    # wait for the cancel itself, not 5.6 s
            while not any("timed out behind a fenced transaction" in r.getMessage() for r in caplog.records):
                assert time.monotonic() < deadline, "no claim was cancelled behind the fenced transaction in 60 s"
                await asyncio.sleep(0.05)
            assert w.worker.held == frozenset()
            assert await env.count(run, "run.claimed") == 0
            assert any("timed out behind a fenced transaction" in r.getMessage() for r in caplog.records)
    finally:
        await holder.close()
    await env.status_is(run, "completed", timeout=15)
    assert await env.count(run, "run.claimed") == 1


async def test_a_substrate_takes_one_worker(rh):
    Worker(rh.sub, TestProgram(), ledger=PgLedger())
    with pytest.raises(ValueError, match="already attached"):
        Worker(rh.sub, TestProgram(), ledger=PgLedger())


# --- Probe --------------------------------------------------------------------------------------------------------------------

async def test_a_dead_lease_cancels_every_held_runs_tasks_retries_twice_a_retry_s_apart_and_dies_70(env):
    started, cancelled = [], []

    async def on_call(i):
        started.append(i)
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            cancelled.append(i)
            raise

    runs = [await env.run(1), await env.run(2)]
    w = await env.worker("w-a", TestProgram(calls=1, on_call=on_call), probe_s=0.3, retry_s=0.4)
    failures: list[tuple[float, str | None]] = []
    original = w.sub.probe

    async def probe(run_id_):
        try:
            await original(run_id_)
        except LeaseLost:
            failures.append((time.monotonic(), run_id_))
            raise

    w.sub.probe = probe
    deadline = time.monotonic() + 15
    while len(started) < 2 and time.monotonic() < deadline:
        await asyncio.sleep(0.05)
    assert len(started) == 2                                                    # both runs are held, both calls in the air
    assert w.worker.held == set(runs)
    pid = w.sub._leases[runs[0]].info.backend_pid
    assert await env.terminate("dsa-lease:w-a", pid) == 1
    deadline = time.monotonic() + 15
    while not w.died and time.monotonic() < deadline:
        await asyncio.sleep(0.05)
    assert w.died == [70]
    assert sorted(cancelled) == [1, 1]                                          # the dead lease's run and the healthy one
    assert len(failures) == 3                                                   # the probe loop's, then two retries
    assert {r for _, r in failures} == {runs[0]}
    gaps = [b[0] - a[0] for a, b in zip(failures, failures[1:], strict=False)]
    assert all(0.35 <= g < 3 for g in gaps), gaps
    assert w.worker._drivers == {}
    # the writes stopped: no completed attempt, no fenced event
    assert await env.sql("SELECT count(*) FROM core.events "
                         "WHERE kind IN ('step.completed', 'run.fenced', 'run.completed')") == [(0,)]


async def test_a_probe_that_recovers_reclaims_under_a_new_epoch_and_redrives_the_attempt(env):
    run = await env.run(1)
    w = await env.worker("w-a", TestProgram(calls=3, call_s=0.8), probe_s=0.2, retry_s=0.1)
    plant = {"on": False}
    original = w.sub.probe

    async def probe(run_id_):
        if plant["on"] and run_id_ is not None:
            plant["on"] = False
            raise LeaseLost(run_id_, "planted")
        await original(run_id_)

    w.sub.probe = probe
    await env.until("SELECT status FROM core.journal WHERE run_id = %s AND call_seq = 1", (run,), lambda r: r == [("issued",)],
                    what="call 1 in the air")
    plant["on"] = True
    await env.status_is(run, "completed", timeout=30)
    assert w.died == []
    claims = await env.kinds(run, "run.claimed")
    assert [c["epoch"] for c in claims] == [1, 2]
    assert claims[1] == {"epoch": 2, "worker": "w-a", "previous_epoch": 1}
    reissued = await env.kinds(run, "call.reissued_uncommitted")
    assert [(r["prior_epoch"], r["prior_issue"], r["issue"]) for r in reissued] == [(1, 1, 2)]
    assert await env.sql("SELECT status, issue_count FROM core.journal WHERE run_id = %s ORDER BY call_seq", (run,)) == [
        ("ok", 2), ("ok", 1), ("ok", 1)]
    assert (await env.sql("SELECT count(*) FROM core.outbox WHERE dedupe_key = %s", (run + ":effect",)))[0][0] == 1
    await env.until("SELECT 1", (), lambda _: w.worker.held == frozenset(), 5, "the run to be released")


async def test_a_lost_listener_dies_70(env):
    w = await env.worker("w-a", TestProgram(calls=1), claim_poll_s=0.2)
    assert await env.terminate("dsa-listen:w-a") == 1
    await asyncio.wait_for(w.dead.wait(), 60)                                   # B-14: wait on die itself, with a wide bound
    assert w.died == [70]


# --- Slots --------------------------------------------------------------------------------------------------------------------

async def test_four_batch_attempts_run_at_most_three_bodies_at_once(env):
    active = {"now": 0, "max": 0}

    async def on_call(i):
        active["now"] += 1
        active["max"] = max(active["max"], active["now"])
        try:
            await asyncio.sleep(0.8)
        finally:
            active["now"] -= 1

    runs = [await env.run(n) for n in range(1, 5)]
    w = await env.worker("w-a", TestProgram(calls=1, on_call=on_call))
    for run in runs:
        await env.status_is(run, "completed", timeout=30)
    assert active["max"] == 3
    queued = [d for run in runs for d in await env.kinds(run, "step.queued")]
    acquired = [d for run in runs for d in await env.kinds(run, "step.slot_acquired")]
    assert len(queued) == 1 and queued[0]["reason"] == "global_slot"                # one wait, one event (not one per poll round)
    assert len(acquired) == 1
    for run in runs:
        if await env.count(run, "step.queued"):
            kinds = await env.event_kinds(run)
            assert kinds.index("step.queued") < kinds.index("step.slot_acquired") < kinds.index("step.completed")
    assert await no_locks(env)
    assert w.sub.slots_held() == 0


async def test_two_attempts_of_one_run_never_share_a_slot_number_and_capacity_is_global(rh):
    one, two = await rh.new_run(1), await rh.new_run(2)
    assert [await rh.sub.try_slot(one, "batch") for _ in range(4)] == [0, 1, 2, None]
    assert await rh.sub.try_slot(two, "batch") is None                           # three taken by run one: global, not per run
    await rh.sub.release_slot(one, "batch", 1)
    assert await rh.sub.try_slot(two, "batch") == 1
    assert await rh.sub.try_slot(one, "batch") is None                            # run two has slot 1 now
    assert rh.sub.slots_held() == 3
    assert [await rh.sub.try_slot(one, "interactive") for _ in range(2)] == [0, None]      # capacity 1, a class of its own
    assert [await rh.sub.try_slot(one, "gpu") for _ in range(2)] == [0, None]
    assert [await rh.sub.try_slot(one, "argus") for _ in range(2)] == [0, None]


async def test_slot_and_run_lock_key_spaces_do_not_collide_and_the_four_class_keys_are_distinct(rh):
    run = await rh.new_run(1)
    for resource in SLOT_CAPACITY:
        assert await rh.sub.try_slot(run, resource) == 0
    locks = await rh.advisory()
    assert Counter(sub for sub, _, _ in locks) == {1: 1, 2: 4}  # one bigint key (run), four int4 pairs (slots)
    slot_classes = [classid for sub, classid, _ in locks if sub == 2]
    assert len(set(slot_classes)) == 4
    assert {objid for sub, _, objid in locks if sub == 2} == {0}
    assert (await rh.sql("SELECT count(DISTINCT hashtext('dsa:slot:' || c)) FROM unnest(%s::text[]) c", (list(SLOT_CAPACITY),))
            )[0][0] == 4
    # the slot keys are global: another session sees the first session's slots as taken
    b = await rh.instance("worker-b")
    other = await rh.new_run(2, claim=False)
    await b.claim(other)
    assert await b.try_slot(other, "batch") == 1                                    # batch 0 is `run`'s, in another session
    assert await b.try_slot(other, "interactive") is None                           # capacity 1, held by `run`


@pytest.mark.parametrize("seeded", [False, True])
async def test_slot_acquired_is_written_only_after_a_wait_including_a_redriven_attempt(rh, seeded):
    driver, ref_, action = await driver_for(rh)
    if seeded:                                                                      # a crash after step.queued, before a slot
        await rh.sql("SELECT core.append_event(p_run => %s, p_kind => 'step.queued', p_actor => 'system', p_data => %s, "
                     "p_step => %s, p_attempt => 1)",
                     (driver.run_id, Jsonb({"revision": 1, "attempt": 1, "resource": "batch", "reason": "global_slot"}), STEP_ID))
    assert await driver._slot(action, ref_, fresh=False) == 0
    assert rh.sub.slots_held() == 1
    assert await rh.sql("SELECT count(*) FROM core.events WHERE run_id = %s AND kind = 'step.slot_acquired'",
                        (driver.run_id,)) == [(1 if seeded else 0,)]


async def test_a_blocked_attempt_logs_one_step_queued_per_wait_even_across_a_crash_and_acquires_when_a_slot_frees(rh):
    driver, ref_, action = await driver_for(rh)
    b = await rh.instance("worker-b")
    held = await fill_batch(rh, b)
    first = asyncio.create_task(driver._slot(action, ref_, fresh=False))
    await asyncio.sleep(1.3)                                                        # more than two SLOT_POLL_S rounds
    assert not first.done()
    assert rh.sub.slots_held() == 0                                                 # b holds the three
    assert await rh.kinds(driver.run_id, "step.queued") == [
        {"revision": 1, "attempt": 1, "resource": "batch", "reason": "global_slot"}]
    first.cancel()                                                                  # the driver dies mid-wait
    await asyncio.wait([first])
    second = asyncio.create_task(driver._slot(action, ref_, fresh=False))         # its successor waits for the same slot
    await asyncio.sleep(1.3)
    assert not second.done()
    assert len(await rh.kinds(driver.run_id, "step.queued")) == 1
    await b.release_slot(held[0], "batch", 0)
    assert await asyncio.wait_for(second, 5) == 0
    assert len(await rh.kinds(driver.run_id, "step.queued")) == 1
    assert await rh.kinds(driver.run_id, "step.slot_acquired") == [
        {"revision": 1, "attempt": 1, "resource": "batch"}]
    kinds = [k for k, _ in await rh.events(driver.run_id)]
    assert kinds.index("step.queued") < kinds.index("step.slot_acquired")


async def test_a_fenced_taker_unlocks_the_slot_it_got(rh):
    driver, ref_, action = await driver_for(rh)
    await rh.sql("UPDATE core.runs SET driver_epoch = driver_epoch + 5 WHERE id = %s", (driver.run_id,))     # someone else drives
    with pytest.raises(Fenced):
        await driver._slot(action, ref_, fresh=True)
    assert rh.sub.slots_held() == 0
    assert [1 for sub, _, _ in await rh.advisory() if sub == 2] == []  # the session lock did not outlive the rollback
    assert [d["at"] for d in await rh.kinds(driver.run_id, "run.fenced")] == ["slot"]


async def test_drain_ends_a_new_starts_wait_drained_while_a_redrive_waits_on(rh):
    driver, ref_, action = await driver_for(rh, drain=True)
    b = await rh.instance("worker-b")
    await fill_batch(rh, b)
    with pytest.raises(StepCancelled):
        await driver._slot(action, ref_, fresh=True)
    row = (await rh.sql("SELECT status, error FROM core.step_attempts WHERE run_id = %s", (driver.run_id,)))[0]
    assert row[0] == "cancelled"
    assert (row[1]["failure"], row[1]["message"]) == ("drained", "cancelled: drained")
    assert len(await rh.kinds(driver.run_id, "step.cancelled")) == 1
    assert len(await rh.kinds(driver.run_id, "step.queued")) == 1                    # the wait that was ended was announced

    # a re-driven attempt of another run under the same drain keeps waiting
    run2 = await rh.new_run(2)
    ref2 = await rh.sub.start_step(run2, 1, STEP_ID, 1, "batch", STEP_KEY)
    await rh.set_run(run2, "running", drain=True)
    redriven = _Driver(driver.worker, run2, rh.sub._epochs[run2])
    task = asyncio.create_task(redriven._slot(start_action(resume=True), ref2, fresh=False))
    await asyncio.sleep(1.3)
    assert not task.done()
    assert (await rh.sql("SELECT status FROM core.step_attempts WHERE run_id = %s", (run2,))) == [("running",)]
    task.cancel()
    await asyncio.wait([task])


# --- cancel_step --------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize(("reason", "failure"), list(CANCEL_FAILURE.items()))
async def test_the_holder_ends_the_attempt_with_the_reasons_failure_and_a_repeat_writes_nothing(rh, reason, failure):
    run = await rh.started_run()
    await rh.sub.cancel_step(ref(run), reason)
    status, error, finished = (await rh.sql("SELECT status, error, finished_at IS NOT NULL FROM core.step_attempts "
                                            "WHERE run_id = %s", (run,)))[0]
    assert (status, finished) == ("cancelled", True)
    assert (error["failure"], error["message"]) == (failure, f"cancelled: {reason}")
    (event,) = await rh.kinds(run, "step.cancelled")
    assert event["error"]["failure"] == failure and event["resource"] == "batch" and event["attempt"] == 1
    assert (await rh.sql("SELECT step_id, attempt FROM core.events WHERE run_id = %s AND kind = 'step.cancelled'", (run,))
            ) == [(STEP, 1)]
    before = await rh.events(run)
    await rh.sub.cancel_step(ref(run), reason)                                      # idempotent
    assert await rh.events(run) == before


async def test_cancel_step_releases_reservations_settles_a_drain_and_a_call_in_flight_stays_recorded_and_charged(rh):
    run = await rh.started_run()
    await rh.set_run(run, "draining", drain=True)
    s, thunk = spec(run), Thunk({"v": 1}, hold=True)
    call = asyncio.create_task(rh.sub.durable_call(s, thunk, hooks=LedgerHooks()))
    await asyncio.wait_for(thunk.started.wait(), 5)
    assert await rh.sql("SELECT count(*) FROM core.ledger_open WHERE call_key = %s", (s.call_key,)) == [(1,)]
    await rh.sub.cancel_step(ref(run), "owner")
    assert await rh.sql("SELECT count(*) FROM core.ledger_open WHERE call_key = %s", (s.call_key,)) == [(0,)]     # released
    assert await rh.sql("SELECT phase FROM core.ledger WHERE call_key = %s ORDER BY id", (s.call_key,)) == [
        ("reserve",), ("release",)]
    assert await rh.sql("SELECT status FROM core.runs WHERE id = %s", (run,)) == [("cancelled",)]               # settle_drain
    assert await rh.kinds(run, "run.cancelled") == [{"status": "cancelled", "reason": "drained", "resumable": True}]
    thunk.release.set()
    with pytest.raises(StepCancelled):
        await call
    assert (await rh.journal(s.call_key))["status"] == "ok"                          # recorded
    assert await rh.sql("SELECT phase, qty FROM core.ledger WHERE call_key = %s AND phase = 'commit'", (s.call_key,))   # charged
    with pytest.raises(StepCancelled):                                              # the next call is refused at (a)
        await rh.sub.durable_call(spec(run, call_seq=2), Thunk({"v": 2}))
    assert await rh.journal(spec(run, call_seq=2).call_key) is None


async def test_an_unmapped_reason_or_a_malformed_ref_is_a_value_error_before_any_io():
    sub = ReconcilerSubstrate("dbname=never_opened", blobs=MemoryBlobs())  # its pool was never opened: any I/O would fail
    for reason in ("owner cancelled", "", "cancel", "OWNER"):
        with pytest.raises(ValueError, match="cancel reason"):
            await sub.cancel_step(substrate_ref(run_id(1), 1, "stats.step", 1), reason)
    with pytest.raises(ValueError, match="substrate ref"):
        await sub.cancel_step("not-a-ref", "owner")
    await sub._pool.close()


async def test_a_non_holder_on_a_run_draining_now_only_kicks_and_writes_nothing(rh):
    run = await rh.started_run()
    b = await rh.instance("worker-b")
    worker_b = Worker(b, TestProgram(), ledger=PgLedger())
    async with await connect(rh.dsn, autocommit=True) as conn, conn.transaction():          # what the pump's handler does
        out = await lifecycle.cancel(conn, run, mode="now", actor="owner:5", reason="owner")
    assert out.refs == (ref(run),)
    before = await rh.events(run)
    for reason in ("owner", "system"):
        await b.cancel_step(ref(run), reason)
    assert worker_b.kicks == [(run, None)] * 2
    assert await rh.events(run) == before                                           # no write, not even run.fenced
    assert await rh.sql("SELECT status FROM core.step_attempts WHERE run_id = %s", (run,)) == [("running",)]


async def test_every_other_non_holder_case_is_fenced(rh):
    run = await rh.started_run()
    b = await rh.instance("worker-b")
    worker_b = Worker(b, TestProgram(), ledger=PgLedger())
    with pytest.raises(Fenced) as err:                                              # running, not draining
        await b.cancel_step(ref(run), "owner")
    assert (err.value.epoch, err.value.current) == (None, 1)
    async with await connect(rh.dsn, autocommit=True) as conn, conn.transaction():
        await lifecycle.cancel(conn, run, mode="drain", actor="owner:5", reason="owner")
    with pytest.raises(Fenced):                                                     # draining, but mode drain
        await b.cancel_step(ref(run), "owner")
    async with await connect(rh.dsn, autocommit=True) as conn, conn.transaction():
        await lifecycle.cancel(conn, run, mode="now", actor="owner:5", reason="owner")       # draining, now
    before = await rh.events(run)
    for reason in ("superseded", "drained", "rejected", "run_failed"):                # not the pump's reasons
        with pytest.raises(Fenced):
            await b.cancel_step(ref(run), reason)
    with pytest.raises(Fenced) as gone:                                             # a run with no row
        await b.cancel_step(substrate_ref(run_id(99), 1, "stats.step", 1), "owner")
    assert gone.value.current is None
    assert worker_b.kicks == []
    assert await rh.events(run) == before                                           # no run.fenced, no cancel
    assert await rh.sql("SELECT status FROM core.step_attempts WHERE run_id = %s", (run,)) == [("running",)]


async def test_across_processes_cancel_now_stops_the_run_within_1s_of_the_commit_and_the_call_in_flight_ends_ok_and_charged(env):
    started = asyncio.Event()

    async def on_call(i):
        started.set()

    run = await env.run(1)
    await env.worker("w-b", SlowProgram(calls=3, call_s=2.0, on_call=on_call), drive_poll_s=5, claim_poll_s=30)
    pump = await env.instance("w-a")  # another process's substrate: it holds nothing
    try:
        await asyncio.wait_for(started.wait(), 10)
    except TimeoutError:
        raise AssertionError(f'no call started; events {await env.events(run)}') from None
    async with await connect(env.dsn, autocommit=True) as conn:
        async with conn.transaction():
            out = await lifecycle.cancel(conn, run, mode="now", actor="owner:5", reason="owner")
        committed = time.monotonic()
    assert len(out.refs) == 1
    try:                                                                            # the pump's nudge: a wake, never a write
        await pump.cancel_step(out.refs[0], "owner")
    except Fenced as raced:                                                         # B had already cancelled and settled the run
        assert raced.current == 1
    await env.until("SELECT status FROM core.step_attempts WHERE run_id = %s", (run,), lambda r: r == [("cancelled",)], 5,
                    "the attempt to be cancelled")
    assert time.monotonic() - committed < 1.0
    await env.status_is(run, "cancelled", timeout=5)
    await env.until("SELECT call_seq, status FROM core.journal WHERE run_id = %s", (run,), lambda r: r == [(1, "ok")], 6,
                    "the call in flight to end ok")
    assert await env.sql("SELECT l.phase FROM core.ledger l JOIN core.journal j USING (call_key) "
                         "WHERE j.run_id = %s AND l.phase = 'commit'", (run,)) == [("commit",)]            # charged
    await asyncio.sleep(0.3)
    assert await env.sql("SELECT call_seq, status FROM core.journal WHERE run_id = %s", (run,)) == [(1, "ok")]
    assert await env.count(run, "step.cancelled") == 1
    assert await env.sql("SELECT count(*) FROM core.outbox WHERE dedupe_key = %s", (run + ":effect",)) == [(0,)]


# --- reconcile ----------------------------------------------------------------------------------------------------------------

async def test_reconcile_is_a_kick_and_no_write(rh):
    run = await rh.started_run()
    worker = Worker(rh.sub, TestProgram(), ledger=PgLedger())
    before = await rh.events(run)
    journal = await rh.journal_count()
    assert await rh.sub.reconcile(run) is None
    assert worker.kicks == [(run, None)]
    assert await rh.events(run) == before and await rh.journal_count() == journal
    with pytest.raises(ValueError, match="run_<ULID>"):
        await rh.sub.reconcile("not-a-run")
    assert worker.kicks == [(run, None)]
    lone = ReconcilerSubstrate("dbname=never_opened", blobs=MemoryBlobs())             # no worker attached: nothing, no I/O
    assert await lone.reconcile(run) is None
    await lone._pool.close()


# --- Driver -------------------------------------------------------------------------------------------------------------------

async def test_the_bootstrap_inserts_the_intake_revision_and_the_run_goes_created_planned_started_completed(env):
    run = await env.run(1)
    await env.worker("w-a", TestProgram(calls=3))
    await env.status_is(run, "completed")
    kinds = [k for k in await env.event_kinds(run) if k != "run.created"]
    assert kinds == ["run.claimed", "run.planned", "run.started", "step.started", "step.completed", "run.completed"]
    planned = (await env.kinds(run, "run.planned"))[0]
    (ir, digest, status, approved_by, reason) = (await env.sql(
        "SELECT ir, digest, status, approved_by, reason FROM core.plan_revisions WHERE run_id = %s AND revision = 1", (run,)))[0]
    assert (status, approved_by, reason) == ("approved", "auto:intake", "intake")
    assert planned == {"revision": 1, "digest": digest, "reason": "intake"}
    assert digest == plan_digest(PlanRevision.model_validate(ir))
    assert (await env.sql("SELECT current_revision, engines_snapshot IS NOT NULL FROM core.runs WHERE id = %s", (run,))
            ) == [(1, True)]
    assert (await env.kinds(run, "run.started"))[0]["reason"] == "intake"
    assert (await env.kinds(run, "run.completed"))[0]["reason"] == "answered"
    assert await env.sql("SELECT dedupe_key FROM core.outbox") == [(run + ":effect",)]


async def test_a_created_run_that_already_has_an_approved_revision_goes_to_running_with_reason_resumed(env):
    class Counting(TestProgram):
        boots = 0

        async def bootstrap(self, run, blobs):
            type(self).boots += 1
            return await super().bootstrap(run, blobs)

    run = await env.run(1)
    plan = plan_for(run)
    await env.sql("INSERT INTO core.plan_revisions (run_id, revision, digest, ir, reason, status) VALUES (%s, 1, %s, %s, %s, "
                  "'approved')", (run, plan_digest(plan), Jsonb(plan.model_dump(mode="json")), plan.reason))
    await env.sql("UPDATE core.runs SET current_revision = 1 WHERE id = %s", (run,))
    await env.worker("w-a", Counting(calls=1))
    await env.status_is(run, "completed")
    assert Counting.boots == 0
    assert (await env.kinds(run, "run.started"))[0]["reason"] == "resumed"
    assert await env.count(run, "run.planned") == 0


async def test_run_not_startable_drops_the_action_and_the_drive_goes_on(env):
    flips = []

    class Flip(TestProgram):
        def schedule(self, run):
            acts = super().schedule(run)
            if acts and not flips:                                                   # the owner drains between load and start
                flips.append(1)
                with psycopg.connect(env.dsn, autocommit=True) as conn:
                    conn.execute("UPDATE core.runs SET drain_requested = true WHERE id = %s", (run.run_id,))
            return acts

    run = await env.run(1)
    w = await env.worker("w-a", Flip(calls=1))
    await env.until("SELECT count(*) FROM core.events WHERE run_id = %s AND kind = 'run.started'", (run,), lambda r: r[0][0] == 1)
    await asyncio.sleep(1.0)
    assert flips == [1]
    assert await env.sql("SELECT count(*) FROM core.step_attempts WHERE run_id = %s", (run,)) == [(0,)]
    assert await env.sql("SELECT status FROM core.runs WHERE id = %s", (run,)) == [("running",)]
    assert w.worker.held == {run} and w.died == []
    assert await env.count(run, "run.failed") == 0


async def test_complete_run_is_conditional_on_the_current_revision(env):
    class Stale(TestProgram):
        def schedule(self, run):
            return (CompleteRun(revision=2, status="completed", reason="stale"),) if run.revision is not None else ()

    run = await env.run(1)
    await env.worker("w-a", Stale())
    await env.until("SELECT status FROM core.runs WHERE id = %s", (run,), lambda r: r == [("running",)])
    await asyncio.sleep(1.0)
    assert await env.sql("SELECT status FROM core.runs WHERE id = %s", (run,)) == [("running",)]
    assert await env.count(run, "run.completed") == 0


class Boom(TestProgram):
    async def run_step(self, ctx):
        raise RuntimeError("boom Bearer abcdefghijklmnopqrstuvwxyz0123456789")


@pytest.mark.parametrize("reply", [True, False])
async def test_fail_run_carries_the_scrubbed_attempt_message_and_a_problem_card_only_with_reply_to(env, reply):
    request = {"reply_to": {"chat_id": 5, "message_id": 9}} if reply else {}
    run = await env.run(1, request=request)
    await env.worker("w-a", Boom())
    await env.status_is(run, "failed")
    error = (await env.sql("SELECT status, error FROM core.step_attempts WHERE run_id = %s", (run,)))[0]
    assert error[0] == "failed" and error[1]["failure"] == "error"
    assert error[1]["message"] == "boom Bearer [redacted]"
    (failed,) = await env.kinds(run, "run.failed")
    assert failed["reason"] == "abort:test.work:error: boom Bearer [redacted]"
    assert "abcdefghijklmnopqrstuvwxyz" not in json.dumps(await env.events(run))
    seq = (await env.sql("SELECT seq FROM core.events WHERE run_id = %s AND kind = 'run.failed'", (run,)))[0][0]
    cards = await env.sql("SELECT dedupe_key, payload FROM core.outbox WHERE run_id = %s", (run,))
    if reply:
        assert [c[0] for c in cards] == [f"{run}:problem:{seq}"]
        assert cards[0][1]["chat_id"] == 5 and "boom Bearer [redacted]" in cards[0][1]["text"]
    else:
        assert cards == []


async def test_a_draining_run_with_no_live_attempt_is_settled_to_cancelled(env):
    run = await env.run(1, "draining", drain=True)
    await env.worker("w-a", TestProgram())
    await env.status_is(run, "cancelled")
    assert await env.kinds(run, "run.cancelled") == [{"status": "cancelled", "reason": "drained", "resumable": True}]


_RUN_ATTEMPT_OK = ("SELECT r.status, a.status, (SELECT count(*) FROM core.journal j WHERE j.run_id = r.id AND j.status = 'ok') "
                   "FROM core.runs r JOIN core.step_attempts a ON a.run_id = r.id WHERE r.id = %s")


async def test_a_drain_after_a_restart_reattaches_the_live_attempt_which_finishes_and_the_run_settles_cancelled(env):
    """Lead review finding 1 (M2b-D26): a draining run (mode drain) whose live attempt has no task is re-attached by the next
    driver, so the attempt finishes and the drain settles; it used to stay draining forever."""
    hold = asyncio.Event()

    async def block(i):
        await hold.wait()                                                   # never set: the restart cuts the call

    run = await env.run(1)
    a = await env.worker("w-a", TestProgram(calls=2, on_call=block))
    await env.until("SELECT status FROM core.journal WHERE run_id = %s", (run,), lambda r: r == [("issued",)], 30,
                    "call 1 issued")
    async with await connect(env.dsn, autocommit=True) as conn, conn.transaction():
        await lifecycle.cancel(conn, run, mode="drain", actor="owner:5", reason="owner")
    await a.worker.stop(0.2)                                                # an orchestrator restart: the task is cut
    await asyncio.wait_for(a.task, 30)
    assert await env.sql(_RUN_ATTEMPT_OK, (run,)) == [("draining", "running", 0)]
    b = await env.worker("w-b", TestProgram(calls=2))
    await env.until(_RUN_ATTEMPT_OK, (run,), lambda r: r == [("cancelled", "succeeded", 2)], 30, "the drain to settle")
    assert await env.count(run, "call.reissued_uncommitted") == 1                # only call 1, which the restart cut
    assert await env.kinds(run, "run.cancelled") == [{"status": "cancelled", "reason": "drained", "resumable": True}]
    assert await env.sql("SELECT count(*) FROM core.outbox WHERE dedupe_key = %s", (run + ":effect",)) == [(1,)]
    await env.until("SELECT 1", (), lambda _: b.worker.held == frozenset(), 10, "the settled run to be released")
    assert a.died == [] and b.died == []


async def test_an_exception_from_an_attempts_finish_fails_the_run_once_with_internal_error_logged_critical(env, caplog):
    """Lead review finding 2: an attempt task's exception other than Fenced or LeaseLost goes to D16 (critical log, the run
    fails); it used to be dropped unlogged and the step re-driven in a hot loop."""
    caplog.set_level(logging.CRITICAL, logger="ds_agents.engine")

    class BadFinish(TestProgram):
        steps = 0

        async def run_step(self, ctx):
            type(self).steps += 1

            async def finish(conn, seq):
                raise RuntimeError("finish broke Bearer abcdefghijklmnopqrstuvwxyz0123456789")

            return StepResult("succeeded", finish=finish)

    run = await env.run(1)
    w = await env.worker("w-a", BadFinish())
    await env.status_is(run, "failed", timeout=30)
    (failed,) = await env.kinds(run, "run.failed")
    assert failed["reason"] == "internal_error:RuntimeError: finish broke Bearer [redacted]"
    assert "abcdefghijklmnopqrstuvwxyz" not in json.dumps(await env.events(run))
    await env.until("SELECT 1", (), lambda _: w.worker.held == frozenset(), 10, "the failed run to be released")
    assert BadFinish.steps == 1 and await env.count(run, "step.started") == 1      # run once, never re-driven
    assert await env.count(run, "step.completed") == 0                             # the finish rolled back
    assert any(r.levelno == logging.CRITICAL and run in r.getMessage() and "RuntimeError" in r.getMessage()
               for r in caplog.records)
    assert w.died == []


class Reserving(LedgerHooks):
    """Reserves at issue and never settles: the attempt's end must release it (M1-D29)."""

    async def on_commit(self, conn, spec, issue, result):
        pass


async def test_a_finish_that_raises_leaves_no_running_attempt_and_no_held_reservation(env):
    """M2b-D27 (B-17): D16's transaction ends the attempt whose task raised `failed` (failure `error`, the message carries
    `internal_error`), appends `step.failed` and releases the attempt's reservations."""
    class BadFinish(TestProgram):
        async def run_step(self, ctx):
            s = CallSpec(run_id=ctx.run.run_id, revision=ctx.plan.revision, step_id=STEP_ID, attempt=ctx.attempt, call_seq=1,
                         step_key=ctx.step_key, kind="tool", name="test.sleep", side_effect="L0", request={"i": 1})

            async def thunk():
                return {"i": 1}

            await ctx.durable_call(s, thunk, hooks=Reserving(ctx.ledger))

            async def finish(conn, seq):
                raise RuntimeError("finish broke Bearer abcdefghijklmnopqrstuvwxyz0123456789")

            return StepResult("succeeded", finish=finish)

    run = await env.run(1)
    w = await env.worker("w-a", BadFinish())
    await env.status_is(run, "failed", timeout=30)
    assert await env.sql("SELECT count(*) FROM core.ledger WHERE run_id = %s AND phase = 'reserve'", (run,)) == [(1,)]
    assert await env.sql("SELECT count(*) FROM core.ledger_open WHERE run_id = %s", (run,)) == [(0,)]   # released
    (status, error), = await env.sql("SELECT status, error FROM core.step_attempts WHERE run_id = %s", (run,))
    assert (status, error) == ("failed", {"failure": "error",
                                          "message": "internal_error:RuntimeError: finish broke Bearer [redacted]"})
    (ended,) = await env.kinds(run, "step.failed")
    assert ended["error"] == error and ended["attempt"] == 1
    kinds = await env.event_kinds(run)
    assert kinds.index("step.failed") < kinds.index("run.failed")                    # one transaction, the attempt first
    await env.until("SELECT 1", (), lambda _: w.worker.held == frozenset(), 10, "the failed run to be released")
    assert w.died == []


async def test_d16_cancels_the_runs_other_live_attempts_with_reason_run_failed(env):
    """M2b-D27: a D16 failure that no attempt raised (here an action the driver does not know, while the attempt is busy)
    cancels every live attempt with reason `run_failed`, releasing its reservations; the busy task then stops."""
    busy = asyncio.Event()

    async def hold(i):
        busy.set()
        await asyncio.sleep(3)                                              # in the air while the next tick fails the run

    class OddLater(TestProgram):
        def schedule(self, run):
            if busy.is_set() and run.revision is not None:
                return (CancelAttempt(step_id=STEP_ID, revision=1, attempt=1, reason="drained"),)
            return super().schedule(run)

    run = await env.run(1)
    w = await env.worker("w-a", OddLater(calls=1, on_call=hold))
    await env.status_is(run, "failed", timeout=30)
    (failed,) = await env.kinds(run, "run.failed")
    assert failed["reason"].startswith("internal_error:NotImplementedError")
    assert await env.sql("SELECT status, error FROM core.step_attempts WHERE run_id = %s", (run,)) == [
        ("cancelled", {"failure": "cancelled", "message": "cancelled: run_failed"})]
    assert await env.count(run, "step.cancelled") == 1
    assert await env.sql("SELECT count(*) FROM core.ledger_open WHERE run_id = %s", (run,)) == [(0,)]
    await env.until("SELECT 1", (), lambda _: w.worker.held == frozenset(), 30, "the failed run to be released")
    assert w.died == []


async def test_a_paused_run_with_a_live_attempt_and_no_task_is_held_not_reclaimed_and_released_once_it_is_not_live(env):
    """Lead review finding 3 (D8, M2b-D26): a paused run whose live attempt gets no task is claimable, so its driver holds it
    instead of releasing it into a re-claim loop; once no attempt is live it is released and not claimed again."""
    class Idle(TestProgram):
        def schedule(self, run):
            return ()                                                       # re-attaches nothing: the attempt gets no task

    run = await env.run(1, "running", notify=False)
    plan = plan_for(run)
    await env.sql("INSERT INTO core.plan_revisions (run_id, revision, digest, ir, reason, status) VALUES (%s, 1, %s, %s, %s, "
                  "'approved')", (run, plan_digest(plan), Jsonb(plan.model_dump(mode="json")), plan.reason))
    await env.sql("UPDATE core.runs SET current_revision = 1 WHERE id = %s", (run,))
    seed = await env.instance("w-seed")                                     # a live attempt, its claim given up
    await seed.claim(run)
    await seed.start_step(run, 1, STEP_ID, 1, "batch", STEP_KEY)
    await seed.release(run)
    await env.set_run(run, "paused")
    w = await env.worker("w-a", Idle(), claim_poll_s=0.05, drive_poll_s=0.1, start=False)
    scans = {"n": 0}
    original = w.worker._claim_scan

    async def counted():
        scans["n"] += 1
        await original()

    w.worker._claim_scan = counted

    async def scans_pass(n: int) -> None:                                   # counted scans, not seconds: load-proof
        target = scans["n"] + n
        await env.until("SELECT 1", (), lambda _: scans["n"] >= target, 60, f"{n} more claim scans")

    await env.begin(w)
    await env.until("SELECT 1", (), lambda _: w.worker.held == {run}, 30, "the claim")
    await scans_pass(20)
    assert [c["epoch"] for c in await env.kinds(run, "run.claimed")] == [1, 2]     # the seed's, then one claim by w-a
    assert w.worker.held == {run}
    await env.sql("UPDATE core.step_attempts SET status = 'cancelled', finished_at = now() WHERE run_id = %s", (run,))
    await env.until("SELECT 1", (), lambda _: w.worker.held == frozenset(), 30, "the release once nothing is live")
    await scans_pass(10)
    assert [c["epoch"] for c in await env.kinds(run, "run.claimed")] == [1, 2]     # paused, nothing live: not claimable
    assert w.died == []


async def test_an_action_kind_the_driver_does_not_know_fails_the_run_with_internal_error(env):
    class Odd(TestProgram):
        def schedule(self, run):
            return (CancelAttempt(step_id=STEP_ID, revision=1, attempt=1, reason="drained"),) if run.revision else ()

    run = await env.run(1)
    w = await env.worker("w-a", Odd())
    await env.status_is(run, "failed")
    (failed,) = await env.kinds(run, "run.failed")
    assert failed["reason"].startswith("internal_error:NotImplementedError")
    assert "M3-7: cancel_attempt" in failed["reason"]
    await env.until("SELECT 1", (), lambda r: w.worker.held == frozenset(), 5, "the failed run to be released")


async def test_with_notifications_dropped_a_claim_comes_within_claim_poll_s_and_a_re_read_within_drive_poll_s(env, monkeypatch):
    monkeypatch.setattr(Worker, "kick", lambda self, run_id, seq=None: None)           # no NOTIFY reaches anything
    started = asyncio.Event()

    async def on_call(i):
        started.set()

    w = await env.worker("w-a", TestProgram(calls=1, call_s=30, on_call=on_call), claim_poll_s=1.0, drive_poll_s=1.0)
    await asyncio.sleep(0.2)
    created = time.monotonic()
    run = await env.run(1)
    await asyncio.wait_for(started.wait(), 5)
    assert time.monotonic() - created < 3.5                                             # claim_poll_s 1.0 + its own steps
    async with await connect(env.dsn, autocommit=True) as conn, conn.transaction():
        await lifecycle.cancel(conn, run, mode="now", actor="owner:5", reason="owner")
    cut = time.monotonic()
    await env.until("SELECT status FROM core.step_attempts WHERE run_id = %s", (run,), lambda r: r == [("cancelled",)], 5)
    assert time.monotonic() - cut < 3.0                                                 # drive_poll_s 1.0 plus the tick
    assert w.worker.kicks == []                                                         # and nothing was kicked


async def test_a_deposed_driver_with_a_call_in_flight_is_fenced_at_commit_the_row_stays_issued_and_it_dies_70(env):
    run = await env.run(1)
    w = await env.worker("w-a", TestProgram(calls=2, call_s=2.0), probe_s=3600)
    await env.until("SELECT status FROM core.journal WHERE run_id = %s", (run,), lambda r: r == [("issued",)], 10,
                    "call 1 issued")
    assert await env.terminate("dsa-lease:w-a") == 1                                    # the lease is cut; the lock goes with it
    thief = await env.instance("w-b")
    assert await thief.claim(run) == 2                                                   # run.claimed wakes A's driver (NOTIFY)
    deadline = time.monotonic() + 15
    while not w.died and time.monotonic() < deadline:
        await asyncio.sleep(0.05)
    assert w.died == [70]                                                               # its release failed on the dead session
    fenced = await env.kinds(run, "run.fenced")
    assert [d["at"] for d in fenced] == ["load", "commit"]
    assert all(d["epoch"] == 1 and d["current_epoch"] == 2 and d["worker"] == "w-a" for d in fenced)
    assert fenced[1]["call_key"] == (await env.sql("SELECT call_key FROM core.journal WHERE run_id = %s", (run,)))[0][0]
    assert await env.sql("SELECT status, epoch FROM core.journal WHERE run_id = %s", (run,)) == [("issued", 1)]  # no ok
    assert await env.count(run, "step.completed") == 0


# --- Stop ---------------------------------------------------------------------------------------------------------------------

async def test_durable_call_phase_a_raises_worker_stopping_before_any_write(rh):
    run = await rh.started_run()
    rh.sub.stopping = True
    before, thunk = await rh.events(run), Thunk({"v": 1})
    with pytest.raises(WorkerStopping):
        await rh.sub.durable_call(spec(run), thunk)
    assert thunk.n == 0 and await rh.journal_count() == 0 and await rh.events(run) == before


async def test_stop_lets_the_call_in_flight_commit_refuses_the_next_and_another_worker_redrives_without_a_reissue(env):
    started = asyncio.Event()

    async def on_call(i):
        started.set()

    run = await env.run(1)
    a = await env.worker("w-a", TestProgram(calls=3, call_s=1.0, on_call=on_call))
    await asyncio.wait_for(started.wait(), 10)
    began = time.monotonic()
    await a.worker.stop(10.0)                                                           # call 1 is in the air
    assert time.monotonic() - began < 5
    await asyncio.wait_for(a.task, 5)
    rows = await env.sql("SELECT call_seq, status FROM core.journal WHERE run_id = %s ORDER BY call_seq", (run,))
    assert rows == [(1, "ok")]  # call 1 committed; no row at all for call 2
    assert await env.sql("SELECT status FROM core.step_attempts WHERE run_id = %s", (run,)) == [("running",)]
    assert await env.sql("SELECT status FROM core.runs WHERE id = %s", (run,)) == [("running",)]
    assert a.sub._leases == {} and await no_locks(env)                                    # every lease released
    assert await env.count(run, "step.completed") == 0
    b = await env.worker("w-b", TestProgram(calls=3, call_s=0.0))
    await env.status_is(run, "completed")
    assert await env.count(run, "call.reissued_uncommitted") == 0
    assert await env.sql("SELECT call_seq, status, issue_count FROM core.journal WHERE run_id = %s ORDER BY call_seq",
                         (run,)) == [(1, "ok", 1), (2, "ok", 1), (3, "ok", 1)]
    assert [c["epoch"] for c in await env.kinds(run, "run.claimed")] == [1, 2]
    assert (await env.sql("SELECT count(*) FROM core.outbox WHERE dedupe_key = %s", (run + ":effect",))) == [(1,)]
    assert b.died == []


async def test_a_new_start_waiting_for_a_slot_gets_worker_stopping_on_stop(env):
    blocker = asyncio.Event()

    async def hold(i):
        await blocker.wait()

    for n in range(1, 5):
        await env.run(n)
    w = await env.worker("w-a", TestProgram(calls=1, on_call=hold))
    await env.until("SELECT count(*) FROM core.events WHERE kind = 'step.queued'", (), lambda r: r[0][0] == 1, 10,
                    "a queued attempt")
    await w.worker.stop(0.3)                                                            # 3 bodies never end: cut after the grace
    await asyncio.wait_for(w.task, 5)
    assert w.sub.slots_held() == 0 and await no_locks(env)
    assert await env.sql("SELECT count(*) FROM core.step_attempts WHERE status = 'running'") == [(4,)]  # rows stay
    assert await env.sql("SELECT count(*) FROM core.events WHERE kind = 'step.slot_acquired'") == [(0,)]


async def test_a_lease_lost_during_stops_grace_dies_70(env):
    """Lead review finding 4 (§6.2): stop() waits up to its grace for the step tasks, and a lease lost meanwhile still calls
    die(70); it used to wait out the grace and exit 0."""
    started, hold = asyncio.Event(), asyncio.Event()

    async def block(i):
        started.set()
        await hold.wait()

    run = await env.run(1)
    w = await env.worker("w-a", TestProgram(calls=1, on_call=block), probe_s=0.2)
    await asyncio.wait_for(started.wait(), 30)
    stopper = asyncio.create_task(w.worker.stop(120.0))                         # the grace outlasts the test
    while not w.worker.stopping:
        await asyncio.sleep(0)
    assert await env.terminate("dsa-lease:w-a") == 1
    await asyncio.wait_for(w.dead.wait(), 60)
    assert w.died == [70]
    assert not stopper.done()                                                   # it was the lost lease, not the grace's end
    hold.set()                                                                  # let the call end so stop() can finish
    await asyncio.wait_for(stopper, 60)
    assert await env.count(run, "run.completed") == 0
