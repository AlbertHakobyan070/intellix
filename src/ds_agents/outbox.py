"""Chat rows of ``core.outbox`` (docs/contracts/M2a.md §6.1).

Contract:
- ``enqueue_tg`` runs in the caller's transaction, the one holding the state change the message reports; nothing here commits.
  It takes a ``TgSend``, a ``TgEdit`` or (M4b) a ``TgDocument``, kinds ``tg.send``, ``tg.edit`` and ``tg.document``.
  A chat row is side effect ``L1`` for the consumer ``gateway`` (at-least-once delivery, M2a-D4).
- The unique ``dedupe_key`` makes it idempotent: a key that exists inserts nothing and returns ``None``.
"""
from __future__ import annotations

from typing import TYPE_CHECKING

from psycopg.types.json import Jsonb

from ds_agents.payloads import TgDocument, TgEdit, TgSend

if TYPE_CHECKING:
    from psycopg import AsyncConnection

__all__ = ["enqueue_tg"]

_KIND = {TgSend: "tg.send", TgEdit: "tg.edit", TgDocument: "tg.document"}
_INSERT = ("INSERT INTO core.outbox (dedupe_key, kind, side_effect, consumer, run_id, gate_id, payload) "
           "VALUES (%s, %s, 'L1', 'gateway', %s, %s, %s) ON CONFLICT (dedupe_key) DO NOTHING RETURNING id")


async def enqueue_tg(conn: AsyncConnection, message: TgSend | TgEdit | TgDocument, *, dedupe_key: str, run_id: str | None = None,
                     gate_id: str | None = None) -> int | None:
    """Insert one ``tg.send``, ``tg.edit`` or ``tg.document`` row; its id, or ``None`` when ``dedupe_key`` already exists."""
    kind = _KIND.get(type(message))
    if kind is None:
        raise TypeError(f"enqueue_tg takes a TgSend or a TgEdit or a TgDocument, not {type(message).__name__}")
    payload = Jsonb(message.model_dump(mode="json", exclude_none=True))
    cur = await conn.execute(_INSERT, (dedupe_key, kind, run_id, gate_id, payload))
    row = await cur.fetchone()
    return None if row is None else row[0]
