"""The command pump: applies ``core.commands`` rows one transaction at a time (docs/contracts/M2a.md §4; M2a-D10, D11, D13, D15).

Contract:
- One pump at a time: its dedicated connection holds the advisory lock ``dsa:command-pump``, and **every command transaction runs
  on that connection**, so a pump whose lock session ended can commit nothing. ``PumpLockUnavailable`` if another pump holds it,
  ``PumpLockLost`` if the idle probe (``SELECT 1`` every ``probe_s``, twice more 1 s apart) fails.
- A command is applied in one transaction: lock the next ``new`` row of a registered kind, validate its payload
  (``invalid_payload`` names the failing field paths, never values, cut to 400 characters), run the handler inside a savepoint,
  settle the row ``done`` (``ok``) or ``rejected`` with its ``CommandResult``, enqueue the owner notice of §4.5, commit. A crash
  before the commit leaves the row ``new`` with none of its effects. ``psycopg.OperationalError`` propagates; any other exception
  raised while validating, handling or building the result rolls the savepoint back and settles the command ``rejected`` with
  ``internal_error``, so a poison row can never block the commands behind it.
- Nudges (``Applied.nudges``) are awaited after the commit, each under 30 s; one that fails is logged, the command stays settled.
- The cancel sweep re-issues ``cancel_step`` for the live attempts of every ``draining`` run whose latest ``run.draining`` says
  ``mode = now`` (a lost nudge, or a pump that started after the command).
- A later piece registers its kind with ``register_handler`` (optionally with its payload model) from its own module.
- ``start_run`` (docs/contracts/M5b.md §4, Revisions 5 and 6) copies ``StartRun.files`` into ``RunRequest.files``; a file whose
  ``ref`` names another project than the run's resolved one is refused ``invalid_payload`` naming the field path
  (``files.<i>.ref``), never the value, and no run is created. A ``StartRun`` without files gives the request it gave before.
  It copies the owner's pin (``cookbook``, ``params``; docs/contracts/M7.md §32.6) the same way: without one, the same request.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

import psycopg
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ValidationError

from ds_agents.db.pool import connect
from ds_agents.engine import lifecycle
from ds_agents.engine.lifecycle import CANCELLABLE, RESUMABLE, CancelOutcome, ResumeOutcome, UnknownProject, event_actor
from ds_agents.ids import run_id_for_command
from ds_agents.outbox import enqueue_tg
from ds_agents.payloads import (
    RUN_LABEL,
    Cancel,
    CommandResult,
    Continue,
    RunRequest,
    StartRun,
    TgRef,
    TgSend,
    cut_chars,
    short_ref,
)
from ds_agents.redact import scrub_text

if TYPE_CHECKING:
    from psycopg import AsyncConnection

    from ds_agents.engine.lifecycle import RunStatus
    from ds_agents.engine.substrate import RunSubstrate
    from ds_agents.plan.ir import Json

__all__ = ["KINDS", "Applied", "CommandPump", "CommandRow", "Handler", "PumpContext", "PumpLockLost", "PumpLockUnavailable",
           "Resolution", "cancel_result", "handler_for", "normalise_ref", "notice_text", "origin_of", "reconcile_nudge",
           "register_handler", "resolve_run", "resume_result", "title_of"]

log = logging.getLogger("ds_agents.engine")

KINDS = frozenset({"start_run", "gate_decision", "answer", "cancel", "continue", "fork", "retry_step", "replan", "ingest",
                   "set_engines", "set_setting", "set_project", "send_artifact",           # 0070
                   "resolve_conflict", "pin_memory"})   # the core.commands.kind CHECK (0062; M6-D34, M6-D40)
NUDGE_TIMEOUT_S = 30.0
_LOCK = "SELECT pg_try_advisory_lock(hashtextextended('dsa:command-pump', 0))"
_NEXT = ("SELECT id, kind, run_id, payload, actor, dedupe_key, floor(extract(epoch FROM created_at) * 1000)::bigint "
         "FROM core.commands WHERE status = 'new' AND kind = ANY(%s) ORDER BY id LIMIT 1 FOR UPDATE SKIP LOCKED")
_SETTLE = "UPDATE core.commands SET status = %s, result = %s, done_at = now() WHERE id = %s"
_DRAINING_NOW = ("SELECT r.id FROM core.runs r WHERE r.status = 'draining' AND (SELECT e.data ->> 'mode' FROM core.events e "
                 "WHERE e.run_id = r.id AND e.kind = 'run.draining' ORDER BY e.seq DESC LIMIT 1) = 'now' ORDER BY r.id")
_REF = re.compile(r"[0-9A-Z]{6,26}")


class PumpLockUnavailable(RuntimeError):
    """Another pump holds the advisory lock ``dsa:command-pump``."""


class PumpLockLost(RuntimeError):
    """The lock connection failed its probe."""


@dataclass(frozen=True)
class CommandRow:
    id: int
    kind: str
    run_id: str | None
    payload: dict[str, Json]
    actor: str
    dedupe_key: str | None
    created_ms: int                 # floor(extract(epoch FROM created_at) * 1000)::bigint, computed in SQL


@dataclass(frozen=True)
class Applied:                      # what a handler returns; not persisted
    result: CommandResult
    nudges: tuple[Callable[[RunSubstrate], Awaitable[None]], ...] = ()    # awaited after the commit


@dataclass(frozen=True)
class PumpContext:
    conninfo: str
    substrate: RunSubstrate
    engines_profile: Callable[[], str]      # the active engines profile name (the orchestrator wires the registry)


Handler = Callable[[PumpContext, "AsyncConnection", CommandRow], Awaitable[Applied]]      # writes only on that connection


@dataclass(frozen=True)
class Resolution:
    """`code` found (`run_id`), not_found, or ambiguous (`matches`: `(run_id, title)` of up to 5 runs, newest first)."""
    code: Literal["found", "not_found", "ambiguous"]
    run_id: str | None = None
    matches: tuple[tuple[str, str], ...] = ()


# --- run references (§4.3) --------------------------------------------------------------------------------------------


def normalise_ref(ref: str) -> str | None:
    """The upper-case ULID suffix a reference names, or None when it cannot name a run. Surrounding whitespace, one leading ``…``
    or ``...`` and a ``run_`` prefix are dropped, so the short form the bot shows can be typed back."""
    ref = ref.strip()
    for lead in ("…", "..."):
        if ref.startswith(lead):
            ref = ref[len(lead):].strip()
            break
    if ref[:4].lower() == "run_":
        ref = ref[4:]
    ref = ref.upper() if ref.isascii() else ref
    return ref if _REF.fullmatch(ref) else None


async def resolve_run(conn: AsyncConnection, ref: str | None, *, candidates: set[RunStatus] | frozenset[RunStatus]) -> Resolution:
    """§4.3: the run ``ref`` names (any status), or, without a ref, the single run whose status is in ``candidates``."""
    if ref is None:
        cur = await conn.execute("SELECT id, title FROM core.runs WHERE status = ANY(%s) "
                                 "ORDER BY created_at DESC, id DESC LIMIT 6", (sorted(candidates),))
    else:
        suffix = normalise_ref(ref)
        if suffix is None:
            return Resolution("not_found")
        cur = await conn.execute(
            "SELECT id, title FROM core.runs WHERE right(id, %s) = %s ORDER BY created_at DESC, id DESC LIMIT 6",
            (len(suffix), suffix))
    rows = await cur.fetchall()
    if not rows:
        return Resolution("not_found")
    if len(rows) == 1:
        return Resolution("found", rows[0][0])
    return Resolution("ambiguous", matches=tuple((run_id, title) for run_id, title in rows[:5]))


def _unresolved(found: Resolution, ref: str | None, verb: str) -> CommandResult:
    if found.code == "ambiguous":
        lines = "".join(f"\n{short_ref(run_id)} {cut_chars(title, 40)}" for run_id, title in found.matches)
        return CommandResult(ok=False, code="ambiguous", message="Several runs match; name one:" + lines,
                             candidates=tuple(run_id for run_id, _ in found.matches))
    message = f'No run matches "{cut_chars(ref, 60)}".' if ref is not None else f"No run to {verb}."
    return CommandResult(ok=False, code="not_found", message=message)


# --- results and notices (§4.5) ---------------------------------------------------------------------------------------


def _name(run: lifecycle.RunRow) -> tuple[str, str]:
    return cut_chars(run.title, 40), short_ref(run.id)


def cancel_result(out: CancelOutcome) -> CommandResult:
    """The result of a ``cancel`` and its notice text (``message``), per the table of §4.5."""
    t, r = _name(out.run)
    if out.code == "invalid_state":
        message = f"{t} ({r}) is {RUN_LABEL[out.run.status]}; it cannot be cancelled."
        return CommandResult(ok=False, code="invalid_state", message=message, run_id=out.run.id)
    if out.code == "already":
        if out.run.status == "draining":
            message = f"⏹ {t} ({r}) is already cancelling. /cancel {r} now stops it at the next call."
        else:
            message = f"⏹ {t} ({r}) is already cancelled."
    elif out.mode == "now":
        message = f"⏹ Stopping {t} ({r}) now: the call in flight finishes and is kept. /continue {r} resumes it."
    elif out.run.status == "cancelled":
        message = f"⏹ Cancelled {t} ({r}). State is kept; /continue {r} resumes it."
    else:
        message = f"⏹ Cancelling {t} ({r}): the running steps finish, then it stops. State is kept; /continue {r} resumes it."
    return CommandResult(ok=True, code=out.code, message=message, run_id=out.run.id)


def resume_result(out: ResumeOutcome) -> CommandResult:
    """The result of a ``continue`` and its notice text (``message``)."""
    t, r = _name(out.run)
    if out.code == "invalid_state":
        message = f"{t} ({r}) is {RUN_LABEL[out.run.status]}; it cannot be resumed."
        return CommandResult(ok=False, code="invalid_state", message=message, run_id=out.run.id)
    message = f"▶ Resuming {t} ({r})." if out.code == "applied" else f"▶ {t} ({r}) is already running."
    return CommandResult(ok=True, code=out.code, message=message, run_id=out.run.id)


def notice_text(row: CommandRow, result: CommandResult) -> str:
    """The text of the owner notice for a settled command: the handler's text, "⚠️ " + message for a rejection."""
    if result.ok:
        return result.message
    if result.code == "internal_error":
        return f"⚠️ Something went wrong applying this command (command {row.id}); it is logged."
    return "⚠️ " + result.message


# --- handlers (§5) ----------------------------------------------------------------------------------------------------


def title_of(text: str) -> str:
    """The first line of the request, whitespace collapsed, cut to 80 characters (§5.2)."""
    lines = text.strip().splitlines()
    return cut_chars(" ".join(lines[0].split()), 80) if lines else ""


def origin_of(actor: str) -> str:
    """The run origin of a command actor; an actor with no origin raises."""
    kind = actor.split(":", 1)[0]
    if kind not in ("telegram", "console", "cli"):
        raise ValueError(f"actor {actor!r} has no run origin")
    return kind


def _reason(actor: str) -> str:
    return "owner" if event_actor(actor).startswith("owner:") else "system"


def _reconcile_nudge(run_id: str) -> Callable[[RunSubstrate], Awaitable[None]]:
    async def nudge(substrate: RunSubstrate) -> None:
        await substrate.reconcile(run_id)
    return nudge


reconcile_nudge = _reconcile_nudge


def _cancel_nudge(ref: str, reason: str) -> Callable[[RunSubstrate], Awaitable[None]]:
    async def nudge(substrate: RunSubstrate) -> None:
        await substrate.cancel_step(ref, reason)
    return nudge


async def _start_run(ctx: PumpContext, conn: AsyncConnection, row: CommandRow) -> Applied:
    payload = StartRun.model_validate(row.payload)
    project_id = payload.project_id
    if project_id is None:
        cur = await conn.execute("SELECT value FROM core.settings WHERE key = 'projects.default'")
        setting = await cur.fetchone()
        if setting is None or not isinstance(setting[0], str):
            raise lifecycle.LifecycleError("the setting projects.default is not set to a project id")
        project_id = setting[0]
    for i, file in enumerate(payload.files):            # M5b Revision 6: a run reads its own project's files only
        if file.ref.split("/")[2] != project_id:
            return Applied(CommandResult(ok=False, code="invalid_payload", message=f"files.{i}.ref names another project"))
    run_id = run_id_for_command(row.id, row.created_ms)
    request = RunRequest(text=payload.text, attachments=payload.attachments, files=payload.files, tier_forced=payload.tier,
                         reply_to=payload.reply_to, actor=row.actor, command_id=row.id,
                         cookbook=payload.cookbook, params=payload.params)          # M7 §32.6: the owner's pin
    try:
        run, inserted = await lifecycle.create_run(
            conn, run_id=run_id, project_id=project_id, request=request, origin=origin_of(row.actor),
            engines_profile=ctx.engines_profile(), title=title_of(payload.text), tier=payload.tier or "T0")
    except UnknownProject as exc:
        return Applied(CommandResult(ok=False, code="not_found", message=f'No project "{exc.project_id}".'))
    code = "applied" if inserted else "already"
    message = f"Created {short_ref(run.id)}." if inserted else f"{short_ref(run.id)} was already created."
    return Applied(CommandResult(ok=True, code=code, message=message, run_id=run.id), (_reconcile_nudge(run.id),))


async def _cancel(ctx: PumpContext, conn: AsyncConnection, row: CommandRow) -> Applied:
    payload = Cancel.model_validate(row.payload)
    candidates = CANCELLABLE | {"draining"} if payload.mode == "now" else CANCELLABLE
    found = await resolve_run(conn, payload.run_ref, candidates=candidates)
    if found.code != "found":
        return Applied(_unresolved(found, payload.run_ref, "cancel"))
    reason = _reason(row.actor)
    out = await lifecycle.cancel(conn, found.run_id, mode=payload.mode, actor=event_actor(row.actor), reason=reason)
    nudges = tuple(_cancel_nudge(ref, reason) for ref in out.refs) if out.code == "applied" else ()
    return Applied(cancel_result(out), nudges)


async def _continue(ctx: PumpContext, conn: AsyncConnection, row: CommandRow) -> Applied:
    payload = Continue.model_validate(row.payload)
    found = await resolve_run(conn, payload.run_ref, candidates=RESUMABLE)
    if found.code != "found":
        return Applied(_unresolved(found, payload.run_ref, "resume"))
    out = await lifecycle.resume(conn, found.run_id, actor=event_actor(row.actor), reason=_reason(row.actor))
    nudges = (_reconcile_nudge(out.run.id),) if out.code != "invalid_state" else ()
    return Applied(resume_result(out), nudges)


_HANDLERS: dict[str, tuple[Handler, type[BaseModel] | None]] = {
    "start_run": (_start_run, StartRun), "cancel": (_cancel, Cancel), "continue": (_continue, Continue)}


def register_handler(kind: str, handler: Handler, payload_model: type[BaseModel] | None = None) -> None:
    """Register the handler of a command kind (once); with ``payload_model`` the pump validates the payload before it runs."""
    if kind not in KINDS:
        raise ValueError(f"{kind!r} is not a command kind: {', '.join(sorted(KINDS))}")
    if kind in _HANDLERS:
        raise ValueError(f"a handler for {kind!r} is already registered")
    _HANDLERS[kind] = (handler, payload_model)


def handler_for(kind: str) -> Handler | None:
    """The handler registered for a command kind, or None."""
    held = _HANDLERS.get(kind)
    return None if held is None else held[0]


# --- the pump (§4.4) --------------------------------------------------------------------------------------------------


def _paths(err: ValidationError) -> str:
    return ", ".join(sorted({".".join(str(part) for part in e["loc"]) or "payload" for e in err.errors()}))


class CommandPump:
    def __init__(self, ctx: PumpContext, *, poll_s: float = 5.0, probe_s: float = 5.0) -> None:
        self._ctx, self._poll_s, self._probe_s = ctx, poll_s, probe_s
        self._conn: AsyncConnection | None = None
        self._listener: AsyncConnection | None = None

    async def run(self) -> None:
        """Apply commands until cancelled; raises ``PumpLockUnavailable`` or ``PumpLockLost``, and ``OperationalError``."""
        await self._open()
        try:
            await self._listen()
            while True:
                await self.run_once()
                await self._wait()
        finally:
            await self.close()

    async def run_once(self) -> int:
        """Apply every due command, then run the cancel sweep; the number applied."""
        await self._open()
        applied = 0
        while await self._apply_next():
            applied += 1
        await self._sweep()
        return applied

    async def close(self) -> None:
        conn, listener, self._conn, self._listener = self._conn, self._listener, None, None
        for each in (listener, conn):
            if each is not None:
                await each.close()

    async def _open(self) -> None:
        if self._conn is not None:
            return
        conn = await connect(self._ctx.conninfo, autocommit=True, application_name="dsa-command-pump")
        try:
            got = (await (await conn.execute(_LOCK)).fetchone())[0]
        except BaseException:
            await conn.close()
            raise
        if not got:
            await conn.close()
            raise PumpLockUnavailable("another command pump holds the lock dsa:command-pump")
        self._conn = conn

    async def _listen(self) -> None:
        self._listener = await connect(self._ctx.conninfo, autocommit=True, application_name="dsa-command-pump-listen")
        await self._listener.execute("LISTEN commands")

    async def _wait(self) -> None:
        """Sleep until a notification or ``poll_s``, probing the lock connection every ``probe_s``."""
        deadline = time.monotonic() + self._poll_s
        while (left := deadline - time.monotonic()) > 0:
            async for _ in self._listener.notifies(timeout=min(left, self._probe_s), stop_after=1):
                return
            await self._probe()

    async def _probe(self) -> None:
        for attempt in range(3):
            try:
                await self._conn.execute("SELECT 1")
                return
            except psycopg.OperationalError as exc:
                if attempt == 2:
                    raise PumpLockLost("the command pump's lock connection failed its probe") from exc
                await asyncio.sleep(1.0)

    async def _apply_next(self) -> bool:
        conn = self._conn
        async with conn.transaction():
            cur = await conn.execute(_NEXT, (list(_HANDLERS),))
            values = await cur.fetchone()
            if values is None:
                return False
            row = CommandRow(*values)
            applied = await self._handle(conn, row)
            result = applied.result
            await conn.execute(_SETTLE, ("done" if result.ok else "rejected", Jsonb(result.model_dump(mode="json")), row.id))
            await self._notify(conn, row, result)
        await self._nudge(row, applied)
        return True

    async def _handle(self, conn: AsyncConnection, row: CommandRow) -> Applied:
        handler, model = _HANDLERS[row.kind]
        try:                                                    # nothing but OperationalError escapes: a poison row never blocks
            if model is not None:
                try:
                    model.model_validate(row.payload)
                except ValidationError as err:
                    return Applied(CommandResult(ok=False, code="invalid_payload",
                                                 message=f"The request was malformed ({cut_chars(_paths(err), 400)})."))
            async with conn.transaction():                      # a savepoint: the handler's writes roll back as one
                return await handler(self._ctx, conn, row)
        except psycopg.OperationalError:
            raise
        except Exception as exc:  # noqa: BLE001 - settled as internal_error and logged with its traceback
            log.exception("command %d (%s) failed", row.id, row.kind)
            message = f"{type(exc).__name__}: {scrub_text(str(exc))[:300]}"[:500]
            return Applied(CommandResult(ok=False, code="internal_error", message=message))

    async def _notify(self, conn: AsyncConnection, row: CommandRow, result: CommandResult) -> None:
        if result.ok and (row.kind == "start_run" or (row.kind == "ingest" and result.run_id is not None)):
            return                                              # the progress card is the answer
        try:
            reply_to = TgRef.model_validate(row.payload.get("reply_to")) if isinstance(row.payload, dict) else None
        except ValidationError:
            reply_to = None
        if reply_to is not None:
            await enqueue_tg(conn, TgSend(chat_id=reply_to.chat_id, text=notice_text(row, result)), dedupe_key=f"cmd:{row.id}",
                             run_id=result.run_id)

    async def _nudge(self, row: CommandRow, applied: Applied) -> None:
        for nudge in applied.nudges:
            try:
                await asyncio.wait_for(nudge(self._ctx.substrate), NUDGE_TIMEOUT_S)
            except Exception:  # noqa: BLE001 - the command stays settled; the rows are the truth (M2a-D13)
                log.exception("a nudge of command %d failed", row.id)

    async def _sweep(self) -> None:
        conn = self._conn
        for (run_id,) in await (await conn.execute(_DRAINING_NOW)).fetchall():
            for ref in await lifecycle.live_attempts(conn, run_id):
                try:
                    await asyncio.wait_for(self._ctx.substrate.cancel_step(ref, "owner"), NUDGE_TIMEOUT_S)
                except Exception:  # noqa: BLE001 - retried at the next tick
                    log.exception("the sweep could not cancel %s of run %s", ref, run_id)
