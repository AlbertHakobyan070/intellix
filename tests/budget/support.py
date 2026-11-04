"""Helpers of the budget tests (M1-4): seeded runs, ledger rows written directly, and the rows and events of a run.

Time-dependent tests write their history with the SQL expressions below, so a window's edge is exact whatever the date.
"""
from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Coroutine
from typing import Any

from psycopg.rows import namedtuple_row
from psycopg.types.json import Jsonb

DAY_START = "date_trunc('day', now(), 'UTC')"
MONTH_START = "date_trunc('month', now(), 'UTC')"


def run_id(n: int = 1) -> str:
    """A run id of the right shape (`run_` + 26 Crockford characters; digits are in the alphabet)."""
    return f"run_{n:026d}"


def call_key(label: str) -> str:
    return hashlib.sha256(label.encode()).hexdigest()


def run_async[T](coro: Coroutine[Any, Any, T]) -> T:
    """Run a coroutine on a selector loop (async psycopg cannot use the Windows Proactor loop, docs/contracts/M1.md §3.2)."""
    return asyncio.run(coro, loop_factory=asyncio.SelectorEventLoop)


async def seed_run(conn, n: int = 1, *, tier: str = "T2", budget: dict | None = None) -> str:
    """The project `demo` and a running run of `tier` with `budget` as `core.runs.budget`; committed."""
    await conn.execute("INSERT INTO core.projects (id, title) VALUES ('demo', 'Demo') ON CONFLICT (id) DO NOTHING")
    await conn.execute(
        "INSERT INTO core.runs (id, project_id, tier, status, request, origin, data_policy, engines_profile, budget) "
        "VALUES (%s, 'demo', %s, 'running', '{}', 'cli', 'cloud_ok', 'free-proxy', %s)", (run_id(n), tier, Jsonb(budget or {})))
    await conn.commit()
    return run_id(n)


async def set_account_caps(conn, *, daily=None, monthly=None) -> None:
    for key, value in (("budget.daily_usd", daily), ("budget.monthly_usd", monthly)):
        if value is not None:
            await conn.execute("UPDATE core.settings SET value = %s WHERE key = %s", (Jsonb(value), key))
    await conn.commit()


async def put_row(conn, run: str, kind: str, phase: str, qty, *, key: str, issue: int = 1, step: str | None = None,
                  ts: str = "now()") -> None:
    """One ledger row written directly. `ts` is an SQL expression (a constant of this module or `now()`), never user input."""
    await conn.execute(
        "INSERT INTO core.ledger (ts, run_id, step_id, call_key, issue, kind, phase, qty) "
        f"VALUES ({ts}, %s, %s, %s, %s, %s, %s, %s)", (run, step, key, issue, kind, phase, qty))


async def ledger_rows(conn, key: str | None = None) -> list:
    """The ledger rows in insertion order (all, or one call key's), as named tuples."""
    cur = conn.cursor(row_factory=namedtuple_row)
    await cur.execute("SELECT run_id, step_id, call_key, issue, kind, phase, qty, estimated, provider, model, role, usage, "
                      "price_ref FROM core.ledger WHERE %s::text IS NULL OR call_key = %s ORDER BY id", (key, key))
    return await cur.fetchall()


async def open_reservations(conn) -> list:
    cur = conn.cursor(row_factory=namedtuple_row)
    await cur.execute("SELECT call_key, issue, kind, qty FROM core.ledger_open ORDER BY id")
    return await cur.fetchall()


async def event_rows(conn, run: str, kind: str | None = None) -> list:
    """The run's events in `seq` order, as named tuples (seq, kind, level, actor, step_id, data)."""
    cur = conn.cursor(row_factory=namedtuple_row)
    await cur.execute("SELECT seq, kind, level, actor, step_id, data FROM core.events "
                      "WHERE run_id = %s AND (%s::text IS NULL OR kind = %s) ORDER BY seq", (run, kind, kind))
    return await cur.fetchall()
