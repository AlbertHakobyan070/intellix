"""Helpers of the substrate tests (docs/contracts/M1.md §9.5): call specs, counting thunks, recording hooks, an in-memory blob
store (M1-3 writes the real one in the same wave), and one harness per implementation that seeds runs and reads the journal, the
events, the attempts and the stored bodies the same way, so each contract case is written once.

The reconciler harness reaches PostgreSQL only through the `pg_dsn` of the §3.3 fixtures (a database cloned from the migrated
template for each test)."""
from __future__ import annotations

import asyncio
import hashlib
from typing import Any

from psycopg.types.json import Jsonb

from ds_agents.db.pool import connect
from ds_agents.engine.substrate import CallSpec
from ds_agents.engine.substrate_fake import FakeSubstrate
from ds_agents.engine.substrate_reconciler import ReconcilerSubstrate
from ds_agents.plan.canonical import substrate_ref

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

    def open_gate(self, **kw: Any) -> None:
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

    def open_gate(self, **kw: Any) -> None:
        pass                                            # gates on the substrate are M3-7's: wait_gate and signal_gate raise

    def pass_time(self) -> None:
        pass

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
