"""``append_event``: the Python entry point of ``core.append_event`` (docs/contracts/M1.md §8.2; M1-D13, M1-D24).

Contract:
- It runs in the caller's transaction, the one holding the state change the event reports; nothing here commits. The SQL function
  numbers the event (the run's gapless ``seq``, returned) and sends ``NOTIFY run_events`` at the caller's commit.
- Every refusal comes before any SQL, because a failed statement would abort the caller's transaction: an unknown kind
  (``UnknownEventKind``), an actor that is not ``system``, ``owner:<id>``, ``agent:<id>`` or ``service:<name>`` and a level
  outside debug, info, warn and error (``EventError``), a summary of more than 140 characters (``EventSummaryTooLong``, never
  truncated silently), data or a cost with no canonical JSON form (``CanonicalizationError``: NaN, infinity, an integer beyond
  2**53 - 1, a lone surrogate, a non-str key or a non-JSON type), and a NUL character (below).
- ``data`` whose RFC 8785 form is longer than 8192 bytes is written to ``blobs`` and the row holds the stub
  ``{"$blob": "sha256:<hex>", "bytes": n, "keys": [sorted top-level keys]}`` instead; without ``blobs`` the call raises
  ``EventTooLarge``. (The table's 64 KB CHECK is only the backstop.) The blob is the canonical form of the whole ``data``.
- ``data`` that holds a NUL character (``\\u0000`` in a string or a key) is offloaded the same way, because RFC 8785 accepts
  U+0000 and PostgreSQL's jsonb refuses it (22P05) from inside the caller's transaction; without ``blobs`` the call raises
  ``EventError``. A NUL in a top-level key (the stub would carry it) or in ``cost`` (a column of its own, so nothing to offload
  to) raises ``EventError`` in any case.
- The data of a kind is checked by the consumer against ``events.models``, not here.
"""
from __future__ import annotations

import functools
import re
from collections.abc import Mapping
from typing import TYPE_CHECKING, Literal

from psycopg.types.json import Jsonb

from ds_agents.events.kinds import load_event_kinds
from ds_agents.plan.canonical import jcs

if TYPE_CHECKING:
    from psycopg import AsyncConnection

    from ds_agents.artifacts.cas import BlobStore
    from ds_agents.plan.ir import Json

__all__ = ["EventError", "EventSummaryTooLong", "EventTooLarge", "UnknownEventKind", "append_event"]

INLINE_LIMIT = 8192          # bytes of jcs(data) that stay in the row
SUMMARY_LIMIT = 140          # core.events.summary CHECK, in characters
_LEVELS = ("debug", "info", "warn", "error")
_ACTOR = re.compile(r"system|(?:owner|agent|service):\S+")
# an escaped U+0000 in canonical JSON: a backslash that starts an escape (an even number of backslashes before it) then u0000;
# the text "\u0000" is written `\\u0000`, which holds the same bytes behind an escaped backslash and is no NUL
_NUL = re.compile(rb"(?<!\\)(?:\\\\)*\\u0000")
_APPEND = ("SELECT core.append_event(p_run => %s, p_kind => %s, p_actor => %s, p_data => %s, p_step => %s, p_attempt => %s, "
           "p_call_seq => %s, p_level => %s, p_summary => %s, p_cost => %s)")


class EventError(ValueError):
    """An event that cannot be appended as asked."""


class UnknownEventKind(EventError):
    """The kind is in no ``kinds.d`` file."""


class EventSummaryTooLong(EventError):
    """A summary of more than 140 characters."""


class EventTooLarge(EventError):
    """Data over 8192 canonical bytes, with no blob store to offload it to."""


@functools.cache
def _known_kinds() -> Mapping[str, str]:
    return load_event_kinds()


async def append_event(conn: AsyncConnection, run_id: str, kind: str, *, actor: str, data: Mapping[str, Json] | None = None,
                       step_id: str | None = None, attempt: int | None = None, call_seq: int | None = None,
                       level: Literal["debug", "info", "warn", "error"] = "info", summary: str = "",
                       cost: Mapping[str, Json] | None = None, blobs: BlobStore | None = None) -> int:
    """Append one event of ``run_id`` in the caller's transaction and return its ``seq``; see the module docstring."""
    if kind not in _known_kinds():
        raise UnknownEventKind(f"unknown event kind {kind!r}: a piece adds kinds with its own events/kinds.d file and migration")
    if _ACTOR.fullmatch(actor) is None:
        raise EventError(f"actor {actor!r} is not system, owner:<id>, agent:<id> or service:<name>")
    if level not in _LEVELS:
        raise EventError(f"level {level!r} is not one of {', '.join(_LEVELS)}")
    if len(summary) > SUMMARY_LIMIT:
        raise EventSummaryTooLong(
            f"summary of {kind} is {len(summary)} characters; at most {SUMMARY_LIMIT}, and it is never truncated")
    costs = dict(cost) if cost is not None else None
    if costs is not None and _NUL.search(jcs(costs)):          # jcs first: it refuses NaN and the rest, as the database would
        raise EventError(f"cost of {kind} holds a NUL character, which PostgreSQL's jsonb refuses")
    payload = dict(data) if data is not None else {}
    body = jcs(payload)
    holds_nul = _NUL.search(body) is not None
    if holds_nul or len(body) > INLINE_LIMIT:
        if blobs is None:
            if holds_nul:
                raise EventError(f"data of {kind} holds a NUL character, which PostgreSQL's jsonb refuses; "
                                 "give a blob store to offload it to")
            raise EventTooLarge(
                f"data of {kind} is {len(body)} bytes; at most {INLINE_LIMIT} without a blob store to offload it to")
        keys = sorted(payload)
        if any("\x00" in key for key in keys):
            raise EventError(f"data of {kind} has a top-level key with a NUL character, which the stub would carry into the row")
        payload = {"$blob": f"sha256:{await blobs.put_bytes(body)}", "bytes": len(body), "keys": keys}
    cur = await conn.execute(_APPEND, (run_id, kind, actor, Jsonb(payload), step_id, attempt, call_seq, level, summary,
                                       Jsonb(costs) if costs is not None else None))
    return (await cur.fetchone())[0]
