"""The gateway's database access (docs/contracts/M2a.md §3.4, §4.1, §9.4, §10.3).

Contract:
- Every statement runs as `dsa_gateway` (SELECT on `runs`, `events`, `heartbeats`, ...; INSERT on `commands` plus SELECT on its
  `dedupe_key` column; the view `core.run_spend`; the function `core.outbox_dead_count`). `tests/gateway/test_gateway_sql.py` runs
  each under `SET ROLE dsa_gateway`.
- `insert_command` is `INSERT ... ON CONFLICT (dedupe_key) DO NOTHING` and reads the row count, never `RETURNING`: the gateway may
  not read the payload back. It returns False for a redelivered update (the key exists), and the handler then replies nothing.
- Timestamps and ages come from the database clock (`now()`), never from Python.
- `GatewayStore` is what the handlers need, so their tests run on an in-memory fake; `PgGatewayStore` implements it over a pool.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING, Protocol

from psycopg.types.json import Jsonb

from ds_agents.gateway import gate_cards

if TYPE_CHECKING:
    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool

    from ds_agents.gateway.gate_cards import GateCardRow, QuestionCardRow, TrackedCard
    from ds_agents.plan.ir import Json

__all__ = ["GatewayStore", "PgGatewayStore", "RunLine", "outbox_dead_count"]


@dataclass(frozen=True)
class RunLine:
    """One row of `/runs`."""
    id: str
    tier: str
    status: str
    title: str
    spend_usd: Decimal | None


class GatewayStore(Protocol):
    async def insert_command(self, kind: str, payload: dict[str, Json], *, actor: str, run_id: str | None,
                             dedupe_key: str) -> bool: ...
    async def recent_runs(self, limit: int = 10) -> list[RunLine]: ...
    async def heartbeat_age(self, service: str) -> float | None: ...
    async def tracked_card(self, chat_id: int, message_id: int) -> TrackedCard | None: ...
    async def gate_row(self, gate_id: str) -> GateCardRow | None: ...
    async def question_row(self, question_id: str) -> QuestionCardRow | None: ...


async def outbox_dead_count(conn: AsyncConnection) -> int:
    """The dead chat messages of the last 24 hours (`core.outbox_dead_count('gateway')`, M2a-D28)."""
    cur = await conn.execute("SELECT core.outbox_dead_count('gateway')")
    row = await cur.fetchone()
    return int(row[0])


class PgGatewayStore:
    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def insert_command(self, kind: str, payload: dict[str, Json], *, actor: str, run_id: str | None,
                             dedupe_key: str) -> bool:
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                "INSERT INTO core.commands (kind, run_id, payload, actor, dedupe_key) VALUES (%s, %s, %s, %s, %s) "
                "ON CONFLICT (dedupe_key) DO NOTHING", (kind, run_id, Jsonb(payload), actor, dedupe_key))
            return cur.rowcount == 1

    async def recent_runs(self, limit: int = 10) -> list[RunLine]:
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                "SELECT r.id, r.tier, r.status, r.title, s.usd FROM core.runs r LEFT JOIN core.run_spend s ON s.run_id = r.id "
                "ORDER BY r.created_at DESC, r.id DESC LIMIT %s", (limit,))
            return [RunLine(id=i, tier=t, status=s, title=title, spend_usd=usd) for i, t, s, title, usd in await cur.fetchall()]

    async def heartbeat_age(self, service: str) -> float | None:
        """Seconds since the freshest instance of `service` beat (database clock); None when it never has."""
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                "SELECT extract(epoch FROM now() - max(beat_at)) FROM core.heartbeats WHERE service = %s", (service,))
            age = (await cur.fetchone())[0]
            return None if age is None else float(age)

    async def freshest_heartbeat(self, service: str) -> tuple[float, dict[str, Json]] | None:
        """(age in seconds by the database clock, detail) of the freshest instance of `service`; None when it never beat."""
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                "SELECT extract(epoch FROM now() - beat_at), detail FROM core.heartbeats WHERE service = %s "
                "ORDER BY beat_at DESC LIMIT 1", (service,))
            row = await cur.fetchone()
            return None if row is None else (float(row[0]), row[1])

    async def outbox_dead_count(self) -> int:
        async with self._pool.connection() as conn:
            return await outbox_dead_count(conn)

    async def tracked_card(self, chat_id: int, message_id: int) -> TrackedCard | None:
        async with self._pool.connection() as conn:
            return await gate_cards.read_tracked_card(conn, chat_id, message_id)

    async def gate_row(self, gate_id: str) -> GateCardRow | None:
        async with self._pool.connection() as conn:
            return await gate_cards.read_gate_row(conn, gate_id)

    async def question_row(self, question_id: str) -> QuestionCardRow | None:
        async with self._pool.connection() as conn:
            return await gate_cards.read_question_row(conn, question_id)
