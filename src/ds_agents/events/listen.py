"""Listening to a run's events (docs/contracts/M1.md §8.4; TRD "Events", NOTIFY channels).

Contract:
- ``follow(conninfo, run_id, after_seq=0, poll_s=5.0)`` yields the run's events in ``seq`` order with no gaps. It opens a
  dedicated autocommit connection, ``LISTEN``s on ``run_events`` and treats a payload only as a hint: after every
  notification, and at least every ``poll_s`` seconds without one, it re-reads
  ``core.events WHERE run_id = $1 AND seq > $last``. A lost NOTIFY therefore delays an event by at most ``poll_s``. It never
  ends by itself: the consumer stops it (``aclosing``, ``break`` plus ``aclose``, or a cancelled task), which closes the
  connection.
- The stream has no gaps because ``core.append_event`` numbers events under the run row's lock: seq N + 1 cannot be assigned
  before the transaction holding N commits or rolls back (a rollback gives N out again). Whatever is visible is a prefix of
  the sequence.
- ``EventRow`` is a frozen model of the ``core.events`` columns; ``read_events`` is the one query that ``follow`` and the JSONL
  mirror both read the table with. Its JSON Schema is ``contracts/schemas/event_row.v1.json`` (ADR-0007: the row is what leaves
  the process; ``tests/events/test_models.py`` regenerates it and compares bytes).
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal

from psycopg import sql
from psycopg.rows import dict_row
from pydantic import AwareDatetime, BaseModel, ConfigDict

from ds_agents.db.pool import connect

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from psycopg import AsyncConnection

__all__ = ["EventRow", "follow", "read_events"]

CHANNEL = "run_events"                       # the channel core.append_event notifies
APPLICATION_NAME = "dsa-events-follow"
BATCH = 500                                  # rows per read, so a long backlog is not loaded at once
_COLUMNS = "id, run_id, seq, ts, kind, step_id, attempt, call_seq, actor, level, summary, data, cost, trace_id, span_id, schema_v"
_READ = f"SELECT {_COLUMNS} FROM core.events WHERE run_id = %s AND seq > %s ORDER BY seq LIMIT %s"


class EventRow(BaseModel):
    """One row of ``core.events``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: int
    run_id: str
    seq: int
    ts: AwareDatetime
    kind: str
    step_id: str | None
    attempt: int | None
    call_seq: int | None
    actor: str
    level: Literal["debug", "info", "warn", "error"]
    summary: str
    data: dict[str, Any]
    cost: dict[str, Any] | None
    trace_id: str | None
    span_id: str | None
    schema_v: int


async def read_events(conn: AsyncConnection, run_id: str, *, after_seq: int = 0, limit: int | None = None) -> list[EventRow]:
    """The run's events with ``seq > after_seq`` in ``seq`` order (at most ``limit``; all when None), as one statement."""
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(_READ, (run_id, after_seq, limit))
        return [EventRow.model_validate(row) for row in await cur.fetchall()]


async def follow(conninfo: str, run_id: str, *, after_seq: int = 0, poll_s: float = 5.0) -> AsyncIterator[EventRow]:
    """The events of ``run_id`` after ``after_seq``, then every later one as it is committed; see the module docstring."""
    last = after_seq
    conn = await connect(conninfo, autocommit=True, application_name=APPLICATION_NAME)
    try:
        # LISTEN before the first read: nothing can fall between the two
        await conn.execute(sql.SQL("LISTEN {}").format(sql.Identifier(CHANNEL)))
        while True:
            while rows := await read_events(conn, run_id, after_seq=last, limit=BATCH):
                for row in rows:
                    yield row
                last = rows[-1].seq
                if len(rows) < BATCH:
                    break
            # not `break`: the notifies generator must end, or it keeps the connection locked
            async for _ in conn.notifies(timeout=poll_s, stop_after=1):
                pass
    finally:
        await conn.close()
