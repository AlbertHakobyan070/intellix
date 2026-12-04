"""M6's command handlers (docs/contracts/M6.md §3.4, M6-D34; M6-2b implements ``resolve_conflict``).

``ResolveConflict`` is the command's payload model (schema ``resolve_conflict``). The handler (``_resolve_conflict``) runs on the
pump's connection, reading only ``core.step_attempts`` and ``core.events`` (the conflict's items
are those of its latest ``knowledge.conflict`` event). Codes: ``applied`` (one resolved ``knowledge.conflict`` event, actor
``owner:<id>``, ``note: "owner"``; no bundle, no index row), ``already`` (the same winner is already the owner's), ``not_found``
(no such conflict of that bundle in the run), ``invalid_state`` (the bundle is no producer-stamped output of the run, or the
conflict is resolved otherwise) and ``invalid_payload`` (the winner is not an item of the conflict). A refusal appends nothing.
``register`` registers the handler only when missing, so ``knowledge.setup`` twice doubles nothing.
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Annotated

from psycopg.types.json import Jsonb
from pydantic import Field

from ds_agents.engine import commands
from ds_agents.engine.commands import Applied, CommandRow, PumpContext
from ds_agents.engine.lifecycle import event_actor
from ds_agents.events.append import append_event
from ds_agents.payloads import CommandResult
from ds_agents.plan.ir import Frozen, RunIdStr, Sha256Str

if TYPE_CHECKING:
    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool

_PRODUCED = ("SELECT outputs FROM core.step_attempts WHERE run_id = %s AND status IN ('succeeded', 'degraded') "
             "AND outputs @> %s")
_LATEST = ("SELECT actor, data FROM core.events WHERE run_id = %s AND kind = 'knowledge.conflict' "
           "AND data->>'bundle_sha256' = %s AND data->>'conflict_id' = %s ORDER BY seq DESC LIMIT 1")


class ResolveConflict(Frozen):               # resolve_conflict.v1.json
    run_id: RunIdStr
    bundle_sha256: Sha256Str
    conflict_id: Annotated[str, Field(min_length=1, max_length=128)]
    winner: Annotated[str, Field(pattern=r"^(nx|ar|wb|af|cp|ow|mk)[0-9]{3}$")]     # an item of the conflict (the handler checks)


def _refuse(code: str, message: str, run_id: str) -> Applied:
    return Applied(CommandResult(ok=False, code=code, message=message, run_id=run_id))


async def _resolve_conflict(ctx: PumpContext, conn: AsyncConnection, row: CommandRow) -> Applied:
    cmd = ResolveConflict.model_validate(row.payload)
    actor = event_actor(row.actor)
    produced = await (await conn.execute(_PRODUCED, (cmd.run_id, Jsonb([{"sha256": cmd.bundle_sha256}])))).fetchall()
    if not any(o.get("sha256") == cmd.bundle_sha256 and o.get("producer") for (outs,) in produced for o in outs):
        return _refuse("invalid_state", "That bundle is not a producer-stamped output of the run.", cmd.run_id)
    latest = await (await conn.execute(_LATEST, (cmd.run_id, cmd.bundle_sha256, cmd.conflict_id))).fetchone()
    if latest is None:
        return _refuse("not_found", "No such conflict in that bundle.", cmd.run_id)
    held_by, data = latest
    if data["status"] == "resolved":
        if data.get("winner") == cmd.winner and held_by.startswith("owner:"):
            return Applied(CommandResult(ok=True, code="already", message="Already resolved.", run_id=cmd.run_id))
        return _refuse("invalid_state", "That conflict is already resolved.", cmd.run_id)
    if cmd.winner not in data["items"]:
        return _refuse("invalid_payload", "The winner is not an item of that conflict.", cmd.run_id)
    await append_event(conn, cmd.run_id, "knowledge.conflict", actor=actor,
                       data={**data, "status": "resolved", "winner": cmd.winner, "note": "owner"})
    return Applied(CommandResult(ok=True, code="applied", message="Conflict resolved.", run_id=cmd.run_id))


def register(*, pool: AsyncConnectionPool) -> None:
    """Registers the ``resolve_conflict`` handler when missing (M6-2b). It writes on the pump's connection; ``pool`` is unused."""
    if commands.handler_for("resolve_conflict") is None:
        commands.register_handler("resolve_conflict", _resolve_conflict, ResolveConflict)
