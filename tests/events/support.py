"""Helpers of the event tests (M1-5): an in-memory blob store, a connection that refuses to be used, seeded runs, call records, a
scripted LLM driver and the rows a test looks at."""
from __future__ import annotations

import hashlib
from typing import Any

from psycopg.rows import namedtuple_row
from psycopg.types.json import Jsonb

from ds_agents.db.pool import connect
from ds_agents.engine.substrate import CallSpec
from ds_agents.engine.substrate_reconciler import ReconcilerSubstrate
from ds_agents.engines.drivers.base import DriverResponse, usage
from ds_agents.llm import CallRecord

STEP = "stats.ab_test.profile"
STEP_KEY = "5" * 64


def run_id(n: int = 1) -> str:
    """A run id of the right shape (`run_` + 26 Crockford characters; digits are in the alphabet)."""
    return f"run_{n:026d}"


def sha(label: str) -> str:
    return hashlib.sha256(label.encode()).hexdigest()


class MemoryBlobs:
    """The BlobStore methods (docs/contracts/M1.md §6.2) in memory; `puts` counts the writes."""

    def __init__(self) -> None:
        self.blobs: dict[str, bytes] = {}
        self.puts = 0

    async def put_bytes(self, data: bytes) -> str:
        digest = hashlib.sha256(data).hexdigest()
        self.puts += 1
        self.blobs.setdefault(digest, data)
        return digest

    async def put_file(self, src: Any) -> tuple[str, int]:
        raise NotImplementedError

    async def get_bytes(self, sha256: str) -> bytes:
        return self.blobs[sha256]

    async def has(self, sha256: str) -> bool:
        return sha256 in self.blobs


class NoSql:
    """A connection that fails the test when anything is sent through it: a refused call must come before any SQL, so that it
    cannot abort the caller's transaction."""

    def __init__(self) -> None:
        self.sent: list[Any] = []

    async def execute(self, *args: Any, **kwargs: Any) -> Any:
        self.sent.append(args)
        raise AssertionError(f"SQL was sent: {args[:1]}")

    def cursor(self, *args: Any, **kwargs: Any) -> Any:
        self.sent.append(args)
        raise AssertionError("a cursor was opened")


async def seed_run(conn: Any, n: int = 1, *, tier: str = "T2", budget: dict | None = None) -> str:
    """The project `demo` and a running run of `tier` (with `budget` as its own caps); committed."""
    await conn.execute("INSERT INTO core.projects (id, title) VALUES ('demo', 'Demo') ON CONFLICT (id) DO NOTHING")
    await conn.execute(
        "INSERT INTO core.runs (id, project_id, tier, status, request, origin, data_policy, engines_profile, budget) "
        "VALUES (%s, 'demo', %s, 'running', '{}', 'cli', 'cloud_ok', 'free-proxy', %s)", (run_id(n), tier, Jsonb(budget or {})))
    await conn.commit()
    return run_id(n)


async def event_rows(conn: Any, run: str, kind: str | None = None) -> list:
    """The run's events in `seq` order, as named tuples."""
    cur = conn.cursor(row_factory=namedtuple_row)
    await cur.execute("SELECT seq, kind, level, actor, step_id, attempt, call_seq, summary, data, cost FROM core.events "
                      "WHERE run_id = %s AND (%s::text IS NULL OR kind = %s) ORDER BY seq", (run, kind, kind))
    return await cur.fetchall()


async def ledger_rows(conn: Any, key: str | None = None) -> list:
    """The ledger rows in insertion order (all, or one call key's), as named tuples."""
    cur = conn.cursor(row_factory=namedtuple_row)
    await cur.execute("SELECT call_key, issue, kind, phase, qty, estimated, provider, model, role, usage FROM core.ledger "
                      "WHERE %s::text IS NULL OR call_key = %s ORDER BY id", (key, key))
    return await cur.fetchall()


async def open_reservations(conn: Any) -> list:
    cur = conn.cursor(row_factory=namedtuple_row)
    await cur.execute("SELECT call_key, issue, kind, qty FROM core.ledger_open ORDER BY id")
    return await cur.fetchall()


def spec(run: str, *, call_seq: int = 1, kind: str = "llm", request: Any = None, retryable: tuple = ()) -> CallSpec:
    return CallSpec(run_id=run, revision=1, step_id=STEP, attempt=1, call_seq=call_seq, step_key=STEP_KEY, kind=kind,
                    name="chat.answer", side_effect="L0", request={"prompt": "hello"} if request is None else request,
                    retryable=retryable)


def record(**fields: Any) -> CallRecord:
    """A successful attempt of p1/m1 (priced in the tests' engines file) unless `fields` say otherwise."""
    base = {"role": "chat.answer", "tier": "cheap", "profile": "test", "provider": "p1", "requested_model": "m1",
            "served_model": "m1", "routed_via": "", "prompt_tokens": 1000, "completion_tokens": 100, "usd": 0.003,
            "finish_reason": "stop", "started_at": "2026-11-04T10:00:00.000+00:00"}
    return CallRecord(**{**base, **fields})


class ScriptedDriver:
    """`ds_agents.llm`'s driver interface, answering each (provider, model) from a script: a str (a reply of 1000 prompt and 100
    completion tokens), a DriverResponse, or an exception to raise. The last item of a script repeats."""

    def __init__(self, script: dict[tuple[str, str], list]) -> None:
        self.script = {key: list(items) for key, items in script.items()}
        self.calls: list[tuple[str, str]] = []

    def complete(self, engine: Any, provider: Any, messages: Any, *, temperature: Any, max_tokens: Any, json_mode: Any) -> Any:
        self.calls.append((provider.name, engine.model))
        queue = self.script[(provider.name, engine.model)]
        item = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(item, Exception):
            raise item
        if isinstance(item, DriverResponse):
            return item
        return DriverResponse(text=item, served_model=engine.model, routed_via="", finish_reason="stop",
                              usage=usage(prompt=1000, completion=100), headers={}, raw=None)


class Cluster:
    """`ReconcilerSubstrate` instances over one test database (the `pg_dsn` of the §3.3 fixtures), sharing one blob store;
    closed at teardown. `instance` is a launched substrate, `new_run` a running run with its approved first revision."""

    def __init__(self, dsn: str, blobs: Any) -> None:
        self.dsn, self.blobs = dsn, blobs
        self.instances: list[ReconcilerSubstrate] = []

    async def instance(self, worker: str) -> ReconcilerSubstrate:
        sub = ReconcilerSubstrate(self.dsn, blobs=self.blobs, worker=worker)
        self.instances.append(sub)
        await sub.launch()
        return sub

    async def sql(self, query: str, params: tuple = ()) -> list[tuple]:
        async with await connect(self.dsn, autocommit=True) as conn:
            cur = await conn.execute(query, params)
            return await cur.fetchall() if cur.description else []

    async def new_run(self, n: int = 1, *, budget: dict | None = None) -> str:
        run = run_id(n)
        await self.sql("INSERT INTO core.projects (id, title) VALUES ('demo', 'Demo') ON CONFLICT (id) DO NOTHING")
        await self.sql("INSERT INTO core.runs (id, project_id, tier, status, request, origin, data_policy, engines_profile, "
                       "budget) VALUES (%s, 'demo', 'T2', 'running', '{}', 'cli', 'cloud_ok', 'free-proxy', %s)",
                       (run, Jsonb(budget or {})))
        await self.sql("INSERT INTO core.plan_revisions (run_id, revision, digest, ir, reason, status) "
                       "VALUES (%s, 1, %s, '{}', 'initial', 'approved')", (run, "a" * 64))
        return run

    async def started_run(
            self, worker: str = "worker-a", *, n: int = 1, budget: dict | None = None) -> tuple[str, ReconcilerSubstrate]:
        """A new run claimed by a new instance, with attempt 1 of STEP started."""
        run = await self.new_run(n, budget=budget)
        sub = await self.instance(worker)
        await sub.claim(run)
        await sub.start_step(run, 1, STEP, 1, "batch", STEP_KEY)
        return run, sub

    async def events(self, run: str, kind: str | None = None) -> list[tuple[str, str, dict]]:
        """`(kind, level, data)` of the run's events in `seq` order; without `kind`, not M2b's `run.claimed` (M2b B-7)."""
        return await self.sql("SELECT kind, level, data FROM core.events WHERE run_id = %s AND (%s::text IS NULL OR kind = %s) "
                              "AND (%s::text IS NOT NULL OR kind <> 'run.claimed') ORDER BY seq", (run, kind, kind, kind))

    async def terminate_leases(self) -> None:
        """End every session of this database that holds a run lease (pg_terminate_backend waits up to 10 s for each to exit, so
        the server has released the lock when this returns)."""
        await self.sql("SELECT pg_terminate_backend(pid, 10000) FROM pg_locks WHERE locktype = 'advisory' "
                       "AND database = (SELECT oid FROM pg_database WHERE datname = current_database())")

    async def close(self) -> None:
        for sub in self.instances:
            await sub.close()
