"""Helpers of the substrate tests (docs/contracts/M1.md §9.5): call specs, counting thunks, recording hooks, an in-memory blob
store (M1-3 writes the real one in the same wave), and one harness per implementation that seeds runs and reads the journal, the
events, the attempts and the stored bodies the same way, so each contract case is written once.

The reconciler harness reaches PostgreSQL only through the `pg_dsn` of the §3.3 fixtures (a database cloned from the migrated
template for each test). `Env` adds real `Worker`s, `created` runs, runs of a given plan and an owner's decisions and answers
through the pump's handlers (docs/contracts/M3b.md §8.4, §9.2)."""
from __future__ import annotations

import asyncio
import hashlib
import time
from contextlib import suppress
from typing import Any

from psycopg.types.json import Jsonb

from ds_agents.budget.pg_ledger import PgLedger
from ds_agents.db.pool import connect
from ds_agents.engine import gates, questions
from ds_agents.engine.commands import CommandRow, PumpContext
from ds_agents.engine.substrate import CallSpec
from ds_agents.engine.substrate_fake import FakeSubstrate
from ds_agents.engine.substrate_reconciler import ReconcilerSubstrate, Worker
from ds_agents.payloads import AnswerCommand, CommandResult, GateDecisionCommand
from ds_agents.plan.canonical import plan_digest, substrate_ref
from ds_agents.plan.ir import PlanRevision

STEP = "stats.ab_test.profile"
STEP_KEY = "5" * 64
GATE = "gate_01JC000000000000000000000G"
PAYLOAD = "7" * 64
JOURNAL_COLUMNS = ("status", "issue_count", "epoch", "request_sha256", "response_sha256", "error")


def run_id(n: int = 1) -> str:
    """A run id of the right shape (`run_` + 26 Crockford characters; digits are in the alphabet)."""
    return f"run_{n:026d}"


def ref(run: str, attempt: int = 1) -> str:
    return substrate_ref(run, 1, STEP, attempt)


def spec(run: str, *, call_seq: int = 1, request: Any = None, retryable: tuple = (), side_effect: str = "L0",
         kind: str = "llm") -> CallSpec:
    return CallSpec(run_id=run, revision=1, step_id=STEP, attempt=1, call_seq=call_seq, step_key=STEP_KEY, kind=kind,
                    name="chat.answer", side_effect=side_effect, request={"prompt": "hello"} if request is None else request,
                    retryable=retryable)


class Thunk:
    """An async thunk that counts its runs and returns `result` or raises `error`. With `hold`, it sets `started` and waits for
    `release` first, so a test can act while the call is in flight."""

    def __init__(self, result: Any = None, *, error: Exception | None = None, hold: bool = False) -> None:
        self.result, self.error, self.n = result, error, 0
        self.started, self.release = asyncio.Event(), asyncio.Event()
        if not hold:
            self.release.set()

    async def __call__(self) -> Any:
        self.n += 1
        self.started.set()
        await self.release.wait()
        if self.error is not None:
            raise self.error
        return self.result


class Transient(Exception):
    """A failure the call marks retryable."""


class HookFailed(Exception):
    """Raised by Recorder in the hook it is told to fail."""


class Recorder:
    """CallHooks that record each call as (hook, call_seq, details...) and the connection it got, write one `step.progress` event
    on that connection when there is one (so a test sees the hook's write commit or roll back with its phase), and raise
    HookFailed in the hook named `fail`."""

    def __init__(self, fail: str | None = None) -> None:
        self.fail = fail
        self.calls: list[tuple] = []
        self.conns: list[Any] = []

    async def _hook(self, conn: Any, spec: CallSpec, name: str, *details: Any) -> None:
        self.calls.append((name, spec.call_seq, *details))
        self.conns.append(conn)
        if conn is not None:
            await conn.execute("SELECT core.append_event(%s, 'step.progress', 'system', %s)",
                               (spec.run_id, Jsonb({"hook": name})))
        if name == self.fail:
            raise HookFailed(name)

    async def on_issue(self, conn, spec, issue):
        await self._hook(conn, spec, "issue", issue)

    async def on_reissue(self, conn, spec, prior_issue, uncommitted):
        await self._hook(conn, spec, "reissue", prior_issue, uncommitted)

    async def on_commit(self, conn, spec, issue, result):
        await self._hook(conn, spec, "commit", issue, result)

    async def on_error(self, conn, spec, issue, exc):
        await self._hook(conn, spec, "error", issue, type(exc).__name__)


class MemoryBlobs:
    """The BlobStore methods (docs/contracts/M1.md §6.2) the substrate uses, in memory."""

    def __init__(self) -> None:
        self.blobs: dict[str, bytes] = {}

    async def put_bytes(self, data: bytes) -> str:
        sha = hashlib.sha256(data).hexdigest()
        self.blobs.setdefault(sha, data)
        return sha

    async def get_bytes(self, sha256: str) -> bytes:
        return self.blobs[sha256]


class Harness:
    """What the contract cases need from either implementation; `sub` is the substrate under test."""

    kind: str

    async def started_run(self, n: int = 1) -> str:
        """A new run whose attempt 1 of STEP is started."""
        run = await self.new_run(n)
        await self.sub.start_step(run, 1, STEP, 1, "batch", STEP_KEY)
        return run

    async def kinds(self, run: str, kind: str) -> list[dict]:
        """The data of the run's events of one kind, in order."""
        return [data for k, data in await self.events(run) if k == kind]


class FakeHarness(Harness):
    kind = "fake"

    def __init__(self) -> None:
        self.slept: list[float] = []
        self._clock = asyncio.Event()                   # set: the injected sleep returns, so a gate's timeout passes
        self.sub = FakeSubstrate(sleep=self._sleep)

    async def _sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        await self._clock.wait()

    def pass_time(self) -> None:
        self._clock.set()

    async def new_run(self, n: int = 1) -> str:
        return run_id(n)                                # a run never set is running without a drain

    async def set_run(self, run: str, status: str, drain: bool = False) -> None:
        self.sub.set_run(run, status=status, drain_requested=drain)

    async def journal(self, key: str) -> dict | None:
        row = self.sub.journal.get(key)
        if row is None:
            return None
        response = None if row.response is None else hashlib.sha256(row.response).hexdigest()
        return dict(zip(JOURNAL_COLUMNS, (row.status, row.issue_count, row.epoch, row.request_sha256, response, row.error),
                        strict=True))

    async def journal_count(self) -> int:
        return len(self.sub.journal)

    async def events(self, run: str) -> list[tuple[str, dict]]:
        return self.sub.events                          # the fake keeps one event list for every run

    async def attempts(self, run: str) -> list[str]:
        return [r for r in self.sub.started if r.startswith(run + ":")]

    def bodies(self) -> list[bytes]:
        rows = list(self.sub.journal.values())
        return [row.request for row in rows] + [row.response for row in rows if row.response is not None]

    async def open_gate(self, run: str, **kw: Any) -> None:
        self.sub.open_gate(GATE, **kw)

    async def lose(self, task: asyncio.Task, run: str) -> None:
        """The driver dies while the call is in flight: crash() drops its task."""
        self.sub.crash()
        await asyncio.wait([task])
        assert task.cancelled()

    async def close(self) -> None:
        pass


class ReconcilerHarness(Harness):
    kind = "reconciler"

    def __init__(self, dsn: str) -> None:
        self.dsn = dsn
        self.blobs = MemoryBlobs()
        self.instances: list[ReconcilerSubstrate] = []

    async def start(self) -> None:
        self.sub = await self.instance("worker-a")

    async def instance(self, worker: str) -> ReconcilerSubstrate:
        """A launched substrate over the test database, sharing the harness's blob store; closed at teardown."""
        sub = ReconcilerSubstrate(self.dsn, blobs=self.blobs, worker=worker)
        self.instances.append(sub)
        await sub.launch()
        return sub

    async def sql(self, query: str, params: tuple = ()) -> list[tuple]:
        async with await connect(self.dsn, autocommit=True) as conn:
            cur = await conn.execute(query, params)
            return await cur.fetchall() if cur.description else []

    async def new_run(self, n: int = 1, *, claim: bool = True) -> str:
        """The project `demo`, a running run with its approved first revision; claimed by `sub` unless `claim` is false."""
        run = run_id(n)
        await self.sql("INSERT INTO core.projects (id, title) VALUES ('demo', 'Demo') ON CONFLICT (id) DO NOTHING")
        await self.sql("INSERT INTO core.runs (id, project_id, tier, status, request, origin, data_policy, engines_profile) "
                       "VALUES (%s, 'demo', 'T2', 'running', '{}', 'cli', 'cloud_ok', 'free-proxy')", (run,))
        await self.sql("INSERT INTO core.plan_revisions (run_id, revision, digest, ir, reason, status) "
                       "VALUES (%s, 1, %s, '{}', 'initial', 'approved')", (run, "a" * 64))
        if claim:
            await self.sub.claim(run)
        return run

    async def set_run(self, run: str, status: str, drain: bool = False) -> None:
        await self.sql("UPDATE core.runs SET status = %s, drain_requested = %s WHERE id = %s", (status, drain, run))

    async def journal(self, key: str) -> dict | None:
        rows = await self.sql(f"SELECT {', '.join(JOURNAL_COLUMNS)} FROM core.journal WHERE call_key = %s", (key,))
        return dict(zip(JOURNAL_COLUMNS, rows[0], strict=True)) if rows else None

    async def journal_count(self) -> int:
        return (await self.sql("SELECT count(*) FROM core.journal"))[0][0]

    async def events(self, run: str) -> list[tuple[str, dict]]:
        return [(kind, data) for kind, data in await self.sql(
            "SELECT kind, data FROM core.events WHERE run_id = %s ORDER BY seq", (run,))]

    async def attempts(self, run: str) -> list[str]:
        return [r for (r,) in await self.sql(
            "SELECT substrate_ref FROM core.step_attempts WHERE run_id = %s ORDER BY attempt", (run,))]

    def bodies(self) -> list[bytes]:
        return list(self.blobs.blobs.values())

    async def open_gate(self, run: str, *, kind: str, default_action: str, payload_sha256: str,
                        default_option: str | None = None) -> None:
        """The gate row of contract case 10, its sha as given: a one-hour deadline, which `pass_deadline` moves into the past."""
        body: dict[str, Any] = {"kind": kind}
        if kind == "approve_l2":
            body |= {"target": "t", "purpose": "p", "usd": 0.0}
        elif kind == "method_choice":
            body |= {"options": [{"id": "holm", "label": "holm"}, {"id": "bh", "label": "bh"}], "default_option": default_option}
        payload = {"kind": kind, "title": "t", "prompt": "p", "run_id": run, "revision": 1, "step_id": STEP, "body": body}
        await self.sql("INSERT INTO core.gates (id, run_id, revision, step_id, kind, payload, payload_sha256, default_action, "
                       "deadline_at) VALUES (%s, %s, 1, %s, %s, %s, %s, %s, now() + interval '1 hour')",
                       (GATE, run, STEP, kind, Jsonb(payload), payload_sha256, default_action))

    def pass_time(self) -> None:
        pass                                            # see pass_deadline: the reconciler's clock is the database's

    async def pass_deadline(self) -> None:
        await self.sql("UPDATE core.gates SET deadline_at = now() - interval '1 second' WHERE id = %s", (GATE,))

    async def terminate_leases(self) -> None:
        """End every session that holds a run lease in this database (pg_terminate_backend waits up to 10 s for each to exit,
        so the server has released the lock when this returns)."""
        await self.sql("SELECT pg_terminate_backend(pid, 10000) FROM pg_locks WHERE locktype = 'advisory' "
                       "AND database = (SELECT oid FROM pg_database WHERE datname = current_database())")

    async def lose(self, task: asyncio.Task, run: str) -> None:
        """The driver dies while the call is in flight: its task is cancelled in the thunk and its lease session ends; a new
        instance claims the run and becomes `sub`."""
        task.cancel()
        await asyncio.wait([task])
        assert task.cancelled()
        await self.terminate_leases()
        self.sub = await self.instance("worker-b")
        await self.sub.claim(run)

    async def close(self) -> None:
        for sub in self.instances:
            await sub.close()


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
                     retry_s: float = 0.1, start: bool = True, **more: Any) -> W:
        sub = await self.instance(name)
        died: list[int] = []
        dead = asyncio.Event()

        def die(code: int):
            died.append(code)
            dead.set()
            raise Died(code)

        worker = Worker(sub, program, ledger=PgLedger(), claim_poll_s=claim_poll_s, drive_poll_s=drive_poll_s, probe_s=probe_s,
                        retry_s=retry_s, die=die, **more)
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

    async def until(self, query: str, params: tuple, want, timeout: float = 20, what: str = "", *,
                    poll_s: float = 0.05) -> list[tuple]:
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
                await asyncio.sleep(poll_s)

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

    async def plan_run(self, n: int, plan_of, *, request: dict | None = None, notify: bool = True) -> tuple[str, PlanRevision]:
        """A `running` run with `plan_of(run_id)` approved as revision 1, as a compiled plan gets there."""
        run = await self.run(n, "running", request=request, notify=False)
        plan = plan_of(run)
        await self.sql("INSERT INTO core.plan_revisions (run_id, revision, digest, ir, reason, status, approved_by) "
                       "VALUES (%s, 1, %s, %s, %s, 'approved', 'owner:1')",
                       (run, plan_digest(plan), Jsonb(plan.model_dump(mode="json")), plan.reason))
        await self.sql("UPDATE core.runs SET current_revision = 1 WHERE id = %s", (run,))
        if notify:
            await self.sql("SELECT pg_notify('run_events', %s)", (run + ":1",))
        return run, plan

    async def decide(self, gate_id: str, action: str = "approve", *, option: str | None = None, feedback: str | None = None,
                     actor: str = "telegram:1") -> CommandResult:
        """The owner's decision, through the pump's handler in a transaction of its own (M3b-D21)."""
        ((sha,),) = await self.sql("SELECT payload_sha256 FROM core.gates WHERE id = %s", (gate_id,))
        cmd = GateDecisionCommand(gate_id=gate_id, action=action, payload_sha256=sha, option=option, feedback=feedback)
        row = CommandRow(0, "gate_decision", None, cmd.model_dump(mode="json"), actor, None, 0)
        async with await connect(self.dsn) as conn, conn.transaction():
            applied = await gates.handle_gate_decision(PumpContext(self.dsn, None, str), conn, row)
        return applied.result

    async def answer(self, batch: str, *, question_id: str | None = None, option: str | None = None, values: dict | None = None,
                     use_defaults: bool = False) -> CommandResult:
        cmd = AnswerCommand(batch_id=batch, question_id=question_id, option=option, values=values, use_defaults=use_defaults)
        row = CommandRow(0, "answer", None, cmd.model_dump(mode="json"), "telegram:1", None, 0)
        async with await connect(self.dsn) as conn, conn.transaction():
            applied = await questions.handle_answer(PumpContext(self.dsn, None, str), conn, row)
        return applied.result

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
