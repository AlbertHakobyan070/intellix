"""Run lifecycle: status transitions, ``start_run``, ``cancel``, ``continue`` (docs/contracts/M2a.md §5; M2a-D12, D26, D27, D31).

Contract:
- Everything runs in the caller's transaction (the pump's, one per command); nothing here commits. ``ALLOWED`` is the only
  transition table. ``set_status`` enforces it under the run row's lock (``FOR NO KEY UPDATE``, M1 §5.6), so it serialises with
  every fenced transaction of the run, and appends the event that reports the change in the same transaction.
- Every end of a run goes through ``set_status``, so it settles the run's open gates and questions there (L-154, L-155): a
  ``cancelled`` with ``resumable`` keeps them open for ``/continue`` (M3a-D29) and only closes their cards
  (``gates.close_kept``, keyed by the ``run.cancelled`` event), ``cancelled → created`` gives those cards back
  (``gates.reopen_kept``), and any other terminal status cancels them (``gates.cancel_all``, a no-op where the driver already
  did, M3a §6.5).
- Events carry an event actor (``event_actor``): ``telegram:<id>`` and ``console:<id>`` become ``owner:<id>``, ``cli`` becomes
  ``owner:cli``, ``system`` stays ``system``; anything else raises ``ValueError``. The functions here take the event actor,
  except ``create_run``, which maps ``request.actor`` itself.
- ``cancel`` and ``resume`` never call the substrate: they return what to nudge (the refs to cancel, the run to reconcile) and the
  pump awaits it after the commit (M2a-D13).
- Every timestamp comes from the database clock.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Literal

from psycopg.types.json import Jsonb

from ds_agents.events.append import append_event
from ds_agents.payloads import RunCreatedData, RunRequest, RunStatusData

if TYPE_CHECKING:
    from datetime import datetime

    from psycopg import AsyncConnection

    from ds_agents.plan.ir import Json

__all__ = ["ALLOWED", "CANCELLABLE", "LIVE_ATTEMPT", "RESUMABLE", "TERMINAL", "CancelOutcome", "InvalidTransition",
           "LifecycleError", "ResumeOutcome", "RunNotFound", "RunRow", "RunStatus", "UnknownProject", "cancel", "create_run",
           "event_actor", "live_attempts", "resume", "set_status", "settle_drain"]

RunStatus = Literal["created", "planning", "awaiting_gate", "running", "draining", "paused", "paused_quota", "completed",
                    "failed", "cancelled"]

ALLOWED: dict[str, frozenset[str]] = {
    "created": frozenset({"planning", "running", "awaiting_gate", "draining", "completed", "failed", "cancelled"}),
    "planning": frozenset({"awaiting_gate", "running", "draining", "paused_quota", "failed", "cancelled"}),
    "awaiting_gate": frozenset({"planning", "running", "draining", "failed", "cancelled"}),
    "running": frozenset({"draining", "paused", "paused_quota", "completed", "failed", "cancelled"}),
    "draining": frozenset({"cancelled", "completed", "failed"}),
    "paused": frozenset({"running", "draining", "cancelled"}),
    "paused_quota": frozenset({"running", "draining", "cancelled"}),
    "cancelled": frozenset({"created"}),                      # continue only (§5.4; M2a-D26)
    "completed": frozenset(),
    "failed": frozenset(),
}
TERMINAL = frozenset({"completed", "failed", "cancelled"})
CANCELLABLE = frozenset({"created", "planning", "awaiting_gate", "running", "paused", "paused_quota"})
RESUMABLE = frozenset({"cancelled", "paused", "paused_quota"})         # cancelled only with resumable = true (§5.4)
LIVE_ATTEMPT = ("running", "waiting_gate")                             # core.step_attempts statuses (step_one_live)

_OWNER_ACTOR = re.compile(r"(?:telegram|console):([0-9]+)")
_COLUMNS = "id, project_id, tier, status, title, origin, request, drain_requested, created_at, finished_at, last_seq"


class LifecycleError(RuntimeError):
    """Base of the lifecycle's errors."""


class RunNotFound(LifecycleError):
    """`run_id`: no such run."""

    def __init__(self, run_id: str) -> None:
        super().__init__(f"no run {run_id}")
        self.run_id = run_id


class UnknownProject(LifecycleError):
    """`project_id`: no such project."""

    def __init__(self, project_id: str) -> None:
        super().__init__(f"no project {project_id!r}")
        self.project_id = project_id


class InvalidTransition(LifecycleError):
    """`run_id`, `current`, `to`: `to` is not in ``ALLOWED[current]``."""

    def __init__(self, run_id: str, current: str, to: str) -> None:
        super().__init__(f"run {run_id} is {current}; it cannot become {to}")
        self.run_id, self.current, self.to = run_id, current, to


@dataclass(frozen=True)
class RunRow:
    id: str
    project_id: str
    tier: str
    status: str
    title: str
    origin: str
    request: dict[str, Json]
    drain_requested: bool
    created_at: datetime
    finished_at: datetime | None
    last_seq: int


@dataclass(frozen=True)
class CancelOutcome:
    """`code`: applied, already or invalid_state. `run`: the row after the call. `refs`: the live attempts' substrate refs when
    the call applied (the pump cancels each, §5.3); `mode` is the one asked."""
    code: Literal["applied", "already", "invalid_state"]
    run: RunRow
    refs: tuple[str, ...]
    mode: Literal["drain", "now"]


@dataclass(frozen=True)
class ResumeOutcome:
    """`code`: applied, already or invalid_state. `run`: the row after the call (the pump reconciles it unless invalid_state)."""
    code: Literal["applied", "already", "invalid_state"]
    run: RunRow


def event_actor(actor: str) -> str:
    """The event actor of a command actor (M2a-D27)."""
    if actor == "cli":
        return "owner:cli"
    if actor == "system":
        return "system"
    owner = _OWNER_ACTOR.fullmatch(actor)
    if owner is None:
        raise ValueError(f"actor {actor!r} is not telegram:<id>, console:<id>, cli or system")
    return f"owner:{owner.group(1)}"


def _row(values: tuple) -> RunRow:
    return RunRow(*values)


async def _lock(conn: AsyncConnection, run_id: str) -> RunRow:
    cur = await conn.execute(f"SELECT {_COLUMNS} FROM core.runs WHERE id = %s FOR NO KEY UPDATE", (run_id,))
    values = await cur.fetchone()
    if values is None:
        raise RunNotFound(run_id)
    return _row(values)


async def _latest_event(conn: AsyncConnection, run_id: str, kind: str) -> dict[str, Json] | None:
    cur = await conn.execute(
        "SELECT data FROM core.events WHERE run_id = %s AND kind = %s ORDER BY seq DESC LIMIT 1", (run_id, kind))
    values = await cur.fetchone()
    return None if values is None else values[0]


def _data(model: RunStatusData | RunCreatedData) -> dict[str, Json]:
    return model.model_dump(mode="json", exclude_none=True)


async def live_attempts(conn: AsyncConnection, run_id: str) -> list[str]:
    """The substrate refs of the run's live attempts (running or waiting at a gate), ordered by revision, step and attempt."""
    cur = await conn.execute("SELECT substrate_ref FROM core.step_attempts WHERE run_id = %s AND status = ANY(%s) "
                             "ORDER BY revision, step_id, attempt", (run_id, list(LIVE_ATTEMPT)))
    return [values[0] for values in await cur.fetchall()]


async def set_status(conn: AsyncConnection, run_id: str, to: RunStatus, *, kind: str, actor: str, data: RunStatusData) -> RunRow:
    """Move the run to ``to`` and append the event ``kind`` with ``data``, in the caller's transaction (§5.1)."""
    current = await _lock(conn, run_id)
    if to not in ALLOWED[current.status]:
        raise InvalidTransition(run_id, current.status, to)
    cur = await conn.execute(
        f"UPDATE core.runs SET status = %s, updated_at = now(), finished_at = CASE WHEN %s THEN now() ELSE NULL END "
        f"WHERE id = %s RETURNING {_COLUMNS}", (to, to in TERMINAL, run_id))
    row = _row(await cur.fetchone())
    seq = await append_event(conn, run_id, kind, actor=actor, data=_data(data))
    from ds_agents.engine import gates  # gates imports this module
    if to == "cancelled" and data.resumable:                   # kept open for /continue (M3a-D29): only their cards close
        await gates.close_kept(conn, run_id, seq)
    elif to in TERMINAL:
        await gates.cancel_all(conn, run_id, data.reason or to)
    elif current.status == "cancelled":                        # /continue: back to created
        await gates.reopen_kept(conn, run_id, seq)
    return replace(row, last_seq=seq)


async def create_run(conn: AsyncConnection, *, run_id: str, project_id: str, request: RunRequest, origin: str,
                     engines_profile: str, title: str, tier: str) -> tuple[RunRow, bool]:
    """Insert the run ``created`` and append ``run.created``; ``(row, inserted)``; an existing run is returned as it is (§5.2)."""
    cur = await conn.execute("SELECT data_policy FROM core.projects WHERE id = %s", (project_id,))
    project = await cur.fetchone()
    if project is None:
        raise UnknownProject(project_id)
    cur = await conn.execute(
        f"INSERT INTO core.runs (id, project_id, tier, status, title, request, origin, data_policy, engines_profile) "
        f"VALUES (%s, %s, %s, 'created', %s, %s, %s, %s, %s) ON CONFLICT (id) DO NOTHING RETURNING {_COLUMNS}",
        (run_id, project_id, tier, title, Jsonb(request.model_dump(mode="json", exclude_none=True)), origin, project[0],
         engines_profile))
    values = await cur.fetchone()
    if values is None:
        cur = await conn.execute(f"SELECT {_COLUMNS} FROM core.runs WHERE id = %s", (run_id,))
        return _row(await cur.fetchone()), False
    seq = await append_event(conn, run_id, "run.created", actor=event_actor(request.actor),
                             data=_data(RunCreatedData(tier=tier, origin=origin, project_id=project_id, title=title,
                                                       actor=request.actor)))
    return replace(_row(values), last_seq=seq), True


async def cancel(conn: AsyncConnection, run_id: str, *, mode: Literal["drain", "now"], actor: str, reason: str) -> CancelOutcome:
    """§5.3: ``drain`` lets running steps finish, ``now`` also has the pump cancel them; nothing running cancels at once."""
    run = await _lock(conn, run_id)
    if run.status == "cancelled":
        return CancelOutcome("already", run, (), mode)
    if run.status in TERMINAL:
        return CancelOutcome("invalid_state", run, (), mode)
    if run.status == "draining":
        if mode == "drain":
            return CancelOutcome("already", run, (), mode)
        latest = await _latest_event(conn, run_id, "run.draining")
        if latest is None or latest.get("mode") != "now":
            await append_event(conn, run_id, "run.draining", actor=actor,
                               data=_data(RunStatusData(status="draining", reason=reason, mode="now")))
        return CancelOutcome("applied", run, tuple(await live_attempts(conn, run_id)), mode)
    await conn.execute("UPDATE core.runs SET drain_requested = true, updated_at = now() WHERE id = %s", (run_id,))
    run = await set_status(conn, run_id, "draining", kind="run.draining", actor=actor,
                           data=RunStatusData(status="draining", reason=reason, mode=mode))
    refs = await live_attempts(conn, run_id)
    if not refs:
        run = await set_status(conn, run_id, "cancelled", kind="run.cancelled", actor=actor,
                               data=RunStatusData(status="cancelled", reason=reason, resumable=True))
    return CancelOutcome("applied", run, tuple(refs) if mode == "now" else (), mode)


async def settle_drain(conn: AsyncConnection, run_id: str, *, actor: str) -> bool:
    """``draining`` → ``cancelled`` once no attempt is live; True if it moved. The driver calls it after an attempt ends."""
    run = await _lock(conn, run_id)
    if run.status != "draining" or await live_attempts(conn, run_id):
        return False
    await set_status(conn, run_id, "cancelled", kind="run.cancelled", actor=actor,
                     data=RunStatusData(status="cancelled", reason="drained", resumable=True))
    return True


async def resume(conn: AsyncConnection, run_id: str, *, actor: str, reason: str) -> ResumeOutcome:
    """§5.4: a cancelled run that is resumable goes back to ``created``, a paused one to ``running``."""
    run = await _lock(conn, run_id)
    if run.status in ("created", "planning", "awaiting_gate", "running"):
        return ResumeOutcome("already", run)
    if run.status == "cancelled":
        latest = await _latest_event(conn, run_id, "run.cancelled")
        if latest is None or latest.get("resumable") is not True:
            return ResumeOutcome("invalid_state", run)
        to = "created"
    elif run.status in ("paused", "paused_quota"):
        to = "running"
    else:                                                      # draining, completed, failed
        return ResumeOutcome("invalid_state", run)
    await conn.execute("UPDATE core.runs SET drain_requested = false, updated_at = now() WHERE id = %s", (run_id,))
    run = await set_status(conn, run_id, to, kind="run.resumed", actor=actor, data=RunStatusData(status=to, reason=reason))
    return ResumeOutcome("applied", run)
