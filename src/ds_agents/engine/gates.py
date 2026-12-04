"""Gates: payloads, the SQL lifecycle, deciding, the plan gate, gate-kind steps and hiding (docs/contracts/M3b.md §8; M3b-D18 to
D24, D27, D28, D31; M3a-D27, D36, D47, D48; L-36, L-37).

Contract:
- `GatePayload` is exactly what the owner is shown and is immutable once inserted (`payload_sha256 = digest(payload)`): a gate
  opened again with another payload raises `GateDiverged`; a decision carries the full sha, and a stale one is a `conflict`.
- Every function takes the caller's connection and commits nothing. `open_gate`, `expire`, `cancel_owned`, `cancel_all`,
  `open_plan_gate`, `apply_lock_revision` and `hide_underived` run in the driver's fenced transaction; `handle_gate_decision`
  (the pump's `gate_decision` command, registered at import) in the pump's, after the run-row lock (M3b-D21, no epoch compare).
- Ids are slot hashes (`state.gate_id`): `INSERT ... ON CONFLICT (id) DO NOTHING`, and the event and the card follow only a row
  that was inserted, so a re-drive after a crash opens nothing twice (L-37). Event actors: `service:orchestrator` for opening and
  cancelling, `system` for expiry, `owner:<id>` for a decision. The card's dedupe key is `<run_id>:gate:<seq>`, an edit's
  `<run_id>:notice:<seq>`. A run with no `reply_to` gets no card and a `service.degraded` (`gateway_cards`, `gate_card_no_chat`).
- A card's buttons carry `gate_cards.chat_tag(chat_key(), payload_sha256)` (docs/contracts/M7.md §16 item 31; C10-1): `chat_key()`
  is k_chat, `tag_key.derive(tag_key.read_tag_key(), tag_key.CHAT)`, read from the process environment on first use (never at
  import) and cached for the process life once a read succeeds; an unset or malformed `DSA_TAG_KEY` raises `TagKeyError` on every
  call (no default, no plain prefix, no card without buttons), which rolls the caller's transaction back. Only `open_gate`,
  `hide_underived` and `reopen_kept` read it, where they build a card with buttons; a run with no chat, `schedule()` and
  `derived_ids` never do. The cached value is in no log, repr, event or row; only the tests forget it.
  A cancelled gate's card shows `questions.shown_reason` (the reason under `cloud_ok` only: the lead's security fix of 2026-11-17,
  round 5, ruling 1), cut to 100 characters; the `gate.cancelled` event keeps `reason[:140]`.
- `ArgusPlanBody` (M6 §7.5) is the body of an `argus_plan` gate: ARGUS's plan relayed for the owner, at most 12 sub-questions and
  20 sources, each url an `HTTP_URL` (the builder drops and counts a source that fails it); `knobs` are shown, never sent back.
- `PlanBody.notes` (M4b Revision 31 F1, L-164 R1) are platform-written lines, one per card line; an empty `notes` is left out
  of the serialised payload, so a payload without notes, and its sha, is byte-equal to one built before the field existed.
  `open_plan_gate(..., manual=True)` (R2) opens the gate for the owner where auto-approval would apply; the review stays.
- Only the owner decides (`telegram:<id>` or `console:<id>`; `cli` and `system` are `invalid_payload`). A `confirm_l4` gate
  reaches `approved` only through that handler with `decided_by = owner:<id>`: `expire` always rejects, auto-approval skips the
  kind, and the CHECKs of migration 0001 back all three.
- "Before the first approval" is when no revision of the run has `approved_by` set. Approving then starts the run (`run.started`);
  rejecting then cancels it (`plan_rejected`); an edit then moves the pending approval to the new revision.
- Blocking is branch-local: no gate sets the run's status once a revision is approved (M3a-D47).
- Kept cards (M3a-D29; L-154, L-155): a resumable cancel keeps the run's open gates and questions for `/continue`, so
  `lifecycle.set_status` calls `close_kept` when a run becomes `cancelled` with `resumable` and `reopen_kept` when it goes back
  to `created`; every other end calls `cancel_all`. `close_kept` edits each open gate whose card was sent, and each batch with
  an open question, to a closed form with `KEPT_NOTE` and no buttons, keyed `<run_id>:hide:<id>:cancelled:<seq>` (`seq` is the
  `run.cancelled` event's; `<id>` a gate id or the batch's first question id, as `hide_underived` keys them): at most once per
  cancel, and a card that is already hidden is left as it is. `reopen_kept` gives back the buttons of exactly the cards whose
  last hide or unhide edit is such a key, keyed `<run_id>:unhide:<id>:resumed:<seq>` (`run.resumed`'s). Neither changes a row.
"""
from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Annotated, Literal, Protocol

from psycopg.types.json import Jsonb
from pydantic import Field, SerializerFunctionWrapHandler, ValidationError, model_serializer, model_validator

from ds_agents import tag_key
from ds_agents.artifacts import registry as artifacts
from ds_agents.checks.models import CriticVerdict
from ds_agents.engine import lifecycle, questions
from ds_agents.engine.actions import AskOwner, OpenGate
from ds_agents.engine.commands import Applied, CommandRow, PumpContext, register_handler
from ds_agents.engine.lifecycle import event_actor
from ds_agents.engine.program import GateRequest, QuestionBatch, QuestionItem, StepResult
from ds_agents.engine.protocol import StepKindUnavailable
from ds_agents.engine.schedule import schedule
from ds_agents.engine.state import LOCK_REASON, Fact, RunState, _steps_refs, gate_id, lock_revision, question_id
from ds_agents.engine.substrate import SubstrateError
from ds_agents.events.append import append_event
from ds_agents.events.models import AttemptError, OutputEntry, PlanDeviationEvent
from ds_agents.gateway import gate_cards
from ds_agents.knowledge.evidence import HTTP_URL, TITLE_MAX
from ds_agents.outbox import enqueue_tg
from ds_agents.payloads import CommandResult, GateDecisionCommand, RunStatusData, cut_chars
from ds_agents.plan.canonical import digest, jcs, nfc, plan_digest
from ds_agents.plan.compiler import Compiled, CompileResult, NeedsChoice
from ds_agents.plan.ir import (
    DEFAULT_CAPACITY,
    Capacity,
    Frozen,
    GateDecision,
    GateKind,
    Json,
    MethodChoice,
    NonNegFloat,
    NonNegInt,
    PlanRevision,
    PosInt,
    Preregistration,
    RunIdStr,
    SideEffect,
    StepIdStr,
)
from ds_agents.plan.tables import resolved

if TYPE_CHECKING:
    from psycopg import AsyncConnection

    from ds_agents.engine.program import StepContext

__all__ = [
    "ArgusPlanBody", "ArgusSource", "GateDiverged", "GatePayload", "GateRow", "PlanReviser", "PlanReviserError",
    "REPLAN_AUTO_GROWTH", "apply_lock_revision",
    "KEPT_NOTE", "auto_ok", "cancel_all",
    "cancel_owned", "chat_key", "close_kept", "decision_of", "derived_ids", "expire", "handle_gate_decision", "hide_underived",
    "open_gate", "open_plan_gate", "plan_diff", "plan_gate_payload", "register_plan_reviser", "reopen_kept", "run_gate_step",
    "scheduler_payload"]

ORCHESTRATOR = "service:orchestrator"
AUTO_APPROVER = "auto:gates.auto_approve"
_LEVELS = {"L0": 0, "L1": 1, "L2": 2, "L3": 3, "L4": 4}
REPLAN_AUTO_GROWTH = Decimal("1.5")      # M5a §10.5: a replan within this growth of its parent's budget may auto-approve

# --- payloads (§8.2) ---------------------------------------------------------------------------------------------------------


class PlanStepLine(Frozen):
    id: StepIdStr
    title: str
    level: SideEffect
    usd: NonNegFloat
    eta_s: NonNegFloat | None = None


class PlanBody(Frozen):
    kind: Literal["plan"] = "plan"
    steps: tuple[PlanStepLine, ...]
    side_effects: tuple[str, ...]                   # the L2 list (M3a-D14)
    budget_usd: NonNegFloat
    eta_s: NonNegFloat | None = None
    eta_p80_s: NonNegFloat | None = None            # M4b §2: the sum of the steps' p80 priors; "rough estimate" (§3.2)
    eta_source: Literal["prior", "history"] = "prior"
    critic_notes: tuple[str, ...] = ()
    diff: tuple[str, ...] = ()                      # plan_diff(parent, plan); () for revision 1
    preregistration: Json = None
    cookbooks: tuple[str, ...] = ()                 # the cookbooks an edit may change (added to §8.2)
    critic_status: Literal["pass", "revise", "fail", "unreviewed"] | None = None   # M5a §10.2: the plan pass's status
    notes: tuple[str, ...] = ()                     # M4b Rev 31 F1 (L-164 R1): platform lines on the card; left out when empty

    @model_serializer(mode="wrap")
    def _no_empty_notes(self, handler: SerializerFunctionWrapHandler) -> dict:
        data = handler(self)
        if not self.notes:
            data.pop("notes", None)                 # every payload without notes (and its sha) is byte-equal to before
        return data


class L2Body(Frozen):
    kind: Literal["approve_l2"] = "approve_l2"
    target: str
    purpose: str
    usd: NonNegFloat


class WriteLine(Frozen):
    target: str
    rows: NonNegInt | None = None
    files: NonNegInt | None = None


class L3Body(Frozen):
    kind: Literal["approve_l3"] = "approve_l3"
    writes: tuple[WriteLine, ...]


class L4Body(Frozen):
    kind: Literal["confirm_l4"] = "confirm_l4"
    objects: Annotated[tuple[str, ...], Field(min_length=1)]       # echoed verbatim on the card


class DeviationBody(Frozen):
    kind: Literal["deviation"] = "deviation"
    locked: Json
    proposed: Json
    reason: str
    field: str = "*"                                # the pre-registration path ("*": a scheduler gate); M5a §7.5
    proposed_withheld: bool = False                 # local_only: the card prints a notice in place of the value
    locked_withheld: bool = False                   # (the payload keeps the scrubbed value, B-89; the card reads the flags)


class ChoiceOption(Frozen):
    id: str
    label: str
    why_not: str = ""


class ChoiceBody(Frozen):
    kind: Literal["method_choice"] = "method_choice"
    options: Annotated[tuple[ChoiceOption, ...], Field(min_length=1)]
    default_option: str | None = None

    @model_validator(mode="after")
    def _default_is_an_option(self) -> ChoiceBody:
        if self.default_option is not None and self.default_option not in {o.id for o in self.options}:
            raise ValueError("default_option is one of the options")
        return self


class ReportBody(Frozen):
    kind: Literal["report"] = "report"
    preview: str = ""
    cut_numbers: tuple[str, ...] = ()
    conflicts: tuple[str, ...] = ()


class ReviewBody(Frozen):
    kind: Literal["review"] = "review"
    outputs: tuple[OutputEntry, ...] = ()
    findings: tuple[Annotated[str, Field(max_length=300)], ...] = ()   # the failed checks' lines (M5a §7.3)


class PhaseBody(Frozen):
    kind: Literal["phase"] = "phase"
    summary: str
    next_phase: str


class ArgusSource(Frozen):
    title: Annotated[str, Field(max_length=TITLE_MAX)]
    url: Annotated[str, Field(pattern=HTTP_URL)]


class ArgusPlanBody(Frozen):                         # M6 §7.5: built from ARGUS's GET /api/runs/{id} snapshot.plan
    kind: Literal["argus_plan"] = "argus_plan"
    argus_run_id: Annotated[str, Field(max_length=64)]
    topic: Annotated[str, Field(max_length=TITLE_MAX)]
    sub_questions: Annotated[tuple[Annotated[str, Field(max_length=TITLE_MAX)], ...], Field(max_length=12)]
    sources: Annotated[tuple[ArgusSource, ...], Field(max_length=20)]
    knobs: dict[str, Json]                          # length, depth, recency


Body = Annotated[PlanBody | L2Body | L3Body | L4Body | DeviationBody | ChoiceBody | ReportBody | ReviewBody | PhaseBody
                 | ArgusPlanBody, Field(discriminator="kind")]


class GatePayload(Frozen):                           # gate_payload.v1.json; core.gates.payload
    kind: GateKind
    title: Annotated[str, Field(max_length=200)]
    prompt: str
    run_id: RunIdStr
    revision: PosInt
    step_id: StepIdStr | None
    body: Body

    @model_validator(mode="after")
    def _body_is_of_the_kind(self) -> GatePayload:
        if self.body.kind != self.kind:
            raise ValueError(f"a {self.kind} gate has a {self.kind} body, not {self.body.kind}")
        return self


def payload_sha256(payload: GatePayload) -> str:
    return digest(payload.model_dump(mode="json"))


# --- rows --------------------------------------------------------------------------------------------------------------------


class GateDiverged(SubstrateError):
    """`gate_id`, `recorded`, `requested`: the gate exists with another payload (the sha256 of each)."""

    def __init__(self, gate_id: str, recorded: str, requested: str) -> None:
        super().__init__(f"gate {gate_id} was opened with another payload ({recorded[:12]} vs {requested[:12]})")
        self.gate_id, self.recorded, self.requested = gate_id, recorded, requested


class RevisionTaken(SubstrateError):
    """`run_id`, `revision`: the revision is stored with another plan (digest) than the one being applied."""

    def __init__(self, run_id: str, revision: int) -> None:
        super().__init__(f"revision {revision} of {run_id} is already stored with another plan")
        self.run_id, self.revision = run_id, revision


@dataclass(frozen=True)
class GateRow:
    gate_id: str
    run_id: str
    revision: int
    step_id: str | None
    kind: str
    status: str
    payload: GatePayload
    payload_sha256: str
    default_action: str
    decision: GateDecision | None
    decided_by: str | None
    deadline_at: datetime | None
    owner_attempt: int | None
    inserted: bool = False


_NEVER_AUTOMATIC = frozenset({"phase"})      # M5a §10.4: a report gate expires when it was opened with a deadline
_COLUMNS = ("id, run_id, revision, step_id, kind, status, payload, payload_sha256, default_action, decision, decided_by, "
            "deadline_at, owner_attempt")
_BY_ID = f"SELECT {_COLUMNS} FROM core.gates WHERE id = %s"


def _row(values: tuple, *, inserted: bool = False) -> GateRow:
    (gid, run_id, revision, step_id, kind, status, payload, sha, default_action, decision, decided_by, deadline_at,
     owner_attempt) = values
    return GateRow(gid, run_id, revision, step_id, kind, status, GatePayload.model_validate(payload), sha, default_action,
                   None if decision is None else GateDecision.model_validate(decision), decided_by, deadline_at, owner_attempt,
                   inserted)


def _decision_json(decision: GateDecision) -> Jsonb:
    return Jsonb(decision.model_dump(mode="json", exclude_none=True))


def _decided_event(row: GateRow, decision: GateDecision) -> dict[str, Json]:
    return {"gate_id": row.gate_id, "gate_kind": row.kind, "action": decision.action, "decided_by": decision.decided_by,
            "payload_sha256": row.payload_sha256, "option": decision.option, "feedback": decision.feedback}


_K_CHAT: bytes | None = None


def chat_key() -> bytes:
    """k_chat (M7 §16 item 31, C10-1): read from the process environment on first use, then this process's cached value. Only a
    successful read is cached; an unset or malformed `DSA_TAG_KEY` raises `TagKeyError`, naming it, on every call."""
    global _K_CHAT
    if _K_CHAT is None:
        _K_CHAT = tag_key.derive(tag_key.read_tag_key(), tag_key.CHAT)
    return _K_CHAT


def reset_chat_key() -> None:
    """Tests only: forget the cached k_chat, so the next `chat_key()` reads the environment again."""
    global _K_CHAT
    _K_CHAT = None


async def _settled_card(conn: AsyncConnection, row: GateRow, status: str, decided_by: str, seq: int, *, note: str = "") -> None:
    """Edit the gate's card to its outcome; none when the run has no chat (no card was sent)."""
    if await questions.chat_of(conn, row.run_id) is None:
        return
    if row.kind == "report":                                        # §10.4: a timeout-0 report gate never had a card to edit
        cur = await conn.execute("SELECT 1 FROM core.outbox WHERE gate_id = %s AND kind = 'tg.send' LIMIT 1", (row.gate_id,))
        if await cur.fetchone() is None:
            return
    edit = gate_cards.gate_settled_edit(row.gate_id, row.payload, status, decided_by, note=note,
                                        console=gate_cards.console_configured())
    await enqueue_tg(conn, edit, dedupe_key=f"{row.run_id}:notice:{seq}", run_id=row.run_id, gate_id=row.gate_id)


# --- opening, expiring, cancelling (§8.3) --------------------------------------------------------------------------------------


async def open_gate(conn: AsyncConnection, *, run_id: str, gate_id: str, gate_kind: GateKind, step_id: str | None, revision: int,
                    owner_attempt: int | None, payload: GatePayload, default_action: str, timeout_s: int | None) -> GateRow:
    """Insert the gate once (§8.1). Inserted: `gate.opened` and the card. Not inserted: the row as it is, and `GateDiverged` when
    its payload differs from `payload`."""
    if payload.kind != gate_kind or payload.run_id != run_id:
        raise ValueError(f"the payload is of a {payload.kind} gate of {payload.run_id}, not a {gate_kind} gate of {run_id}")
    if gate_kind == "confirm_l4" and default_action != "reject":
        raise ValueError("a confirm_l4 gate defaults to reject")
    if default_action == "choose_default" and getattr(payload.body, "default_option", None) is None:
        raise ValueError("choose_default needs a default_option in the payload")
    if gate_kind in ("approve_l2", "approve_l3", "deviation") or (gate_kind == "method_choice"
                                                                  and default_action != "choose_default"):
        default_action = "reject"                                   # 8.3: `expire` rejects these; the card must say so
    if gate_kind in _NEVER_AUTOMATIC:
        timeout_s = None                                            # §8.3: a phase gate waits for the owner
    sha = payload_sha256(payload)
    cur = await conn.execute(
        f"INSERT INTO core.gates (id, run_id, revision, step_id, kind, payload, payload_sha256, default_action, deadline_at, "
        f"owner_attempt) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, now() + make_interval(secs => %s::float8), %s) "
        f"ON CONFLICT (id) DO NOTHING RETURNING {_COLUMNS}",
        (gate_id, run_id, revision, step_id, gate_kind, Jsonb(payload.model_dump(mode="json")), sha, default_action, timeout_s,
         owner_attempt))
    values = await cur.fetchone()
    if values is None:
        existing = _row(await (await conn.execute(_BY_ID, (gate_id,))).fetchone())
        if existing.payload_sha256 != sha:
            raise GateDiverged(gate_id, existing.payload_sha256, sha)
        return existing
    row = _row(values, inserted=True)
    seq = await append_event(
        conn, run_id, "gate.opened", actor=ORCHESTRATOR, step_id=step_id, attempt=owner_attempt,
        data={"gate_id": gate_id, "gate_kind": gate_kind, "revision": revision, "owner_attempt": owner_attempt,
              "payload_sha256": sha, "default_action": default_action,
              "deadline_at": None if row.deadline_at is None else row.deadline_at.isoformat()})
    if gate_kind == "report" and timeout_s == 0:
        return row                                                  # §10.4: it expires on the next tick; the result card says so
    chat = await questions.chat_of(conn, run_id)
    if chat is None:
        await append_event(conn, run_id, "service.degraded", actor=ORCHESTRATOR, level="warn",
                           data={"service": "gateway_cards", "reason": "gate_card_no_chat"})
    else:
        shown = gate_cards.chat_payload(payload, await questions._policy(conn, run_id))       # M7 §32.15 B.3
        card = gate_cards.gate_card(chat.chat_id, gate_id, shown, sha, chat_key=chat_key(), default_action=default_action,
                                    deadline_at=row.deadline_at, reply_to_message_id=chat.message_id,
                                    console=gate_cards.console_configured())
        await enqueue_tg(conn, card, dedupe_key=f"{run_id}:gate:{seq}", run_id=run_id, gate_id=gate_id)
    return row


async def expire(conn: AsyncConnection, gate_id: str) -> GateDecision | None:
    """Apply the default of an open gate whose deadline passed: `gate.expired` + `gate.decided` (decided_by "timeout"), the card
    edited. None when the gate is not open or not due. A `confirm_l4` gate always rejects."""
    cur = await conn.execute("SELECT run_id FROM core.gates WHERE id = %s", (gate_id,))
    found = await cur.fetchone()
    if found is None:
        return None
    await questions.lock_run(conn, found[0])                        # the pump's lock order: run row, then gate row
    row = _row(await (await conn.execute(_BY_ID + " FOR UPDATE", (gate_id,))).fetchone())
    cur = await conn.execute("SELECT deadline_at <= now() FROM core.gates WHERE id = %s", (gate_id,))
    if row.status != "open" or row.deadline_at is None or not (await cur.fetchone())[0]:
        return None
    if row.kind in _NEVER_AUTOMATIC or row.kind == "plan":
        return None
    action, option = "reject", None
    if row.kind in ("review", "report") and row.default_action == "approve":    # §8.3: only the spec's own default can approve
        action = "approve"
    elif row.kind == "method_choice" and row.default_action == "choose_default":
        option = getattr(row.payload.body, "default_option", None)
        action = "reject" if option is None else "choose"
    decision = GateDecision(gate_id=gate_id, action=action, decided_by="timeout", payload_sha256=row.payload_sha256,
                            option=option)
    await conn.execute("UPDATE core.gates SET status = 'expired', decision = %s, decided_by = 'timeout', decided_at = now() "
                       "WHERE id = %s", (_decision_json(decision), gate_id))
    await append_event(conn, row.run_id, "gate.expired", actor="system", level="warn", step_id=row.step_id,
                       data={"gate_id": gate_id, "gate_kind": row.kind, "action": action})
    seq = await append_event(conn, row.run_id, "gate.decided", actor="system", level="warn", step_id=row.step_id,
                             data=_decided_event(row, decision))
    await _settled_card(conn, row, "expired", "timeout", seq)
    return decision


async def _cancel(conn: AsyncConnection, run_id: str, reason: str, where: str, params: tuple) -> int:
    await questions.lock_run(conn, run_id)
    cur = await conn.execute(f"SELECT {_COLUMNS} FROM core.gates WHERE run_id = %s AND status = 'open' {where} ORDER BY id "
                             f"FOR UPDATE", (run_id, *params))
    found = await cur.fetchall()
    # the card shows the reason only under cloud_ok (round 5, ruling 1; `questions.shown_reason`); the event keeps it
    shown = await questions.shown_reason(conn, run_id, reason) if found else ""
    count = 0
    for values in found:
        row = _row(values)
        await conn.execute("UPDATE core.gates SET status = 'cancelled', decided_at = now() WHERE id = %s", (row.gate_id,))
        seq = await append_event(conn, run_id, "gate.cancelled", actor=ORCHESTRATOR, step_id=row.step_id,
                                 data={"gate_id": row.gate_id, "gate_kind": row.kind, "reason": reason[:140]})
        await _settled_card(conn, row, "cancelled", "", seq, note=shown[:100])
        count += 1
    return count


async def cancel_owned(conn: AsyncConnection, run_id: str, step_id: str, attempt: int, reason: str) -> int:
    """Cancel the open gates and questions that attempt `attempt` of `step_id` owns (it ended); the number cancelled."""
    gates = await _cancel(conn, run_id, reason, "AND step_id = %s AND owner_attempt = %s", (step_id, attempt))
    return gates + await questions.cancel_where(conn, run_id, reason, step_id=step_id, attempt=attempt)


async def cancel_all(conn: AsyncConnection, run_id: str, reason: str) -> int:
    """Cancel every open gate and question of the run (its end, M3a §6.5); the number cancelled."""
    return await _cancel(conn, run_id, reason, "", ()) + await questions.cancel_where(conn, run_id, reason)


async def decision_of(conn: AsyncConnection, gate_id: str) -> GateDecision | None:
    """What `ctx.gate` returns once the gate is decided (or expired); None while it is open or after a cancel."""
    cur = await conn.execute("SELECT decision FROM core.gates WHERE id = %s", (gate_id,))
    row = await cur.fetchone()
    return None if row is None or row[0] is None else GateDecision.model_validate(row[0])


# --- scheduler payloads (§8.3) ---------------------------------------------------------------------------------------------


def scheduler_payload(action: OpenGate, plan: PlanRevision) -> GatePayload:
    """The payload of a gate `schedule()` opens: pure, so the same action and plan give the same sha."""
    step = next((s for s in plan.steps if s.id == action.step_id), None)
    kind = action.gate_kind
    title = "Report" if step is None else step.title
    grants = [] if step is None else step.tools
    if kind == "approve_l2":
        body: Body = L2Body(target=title, purpose=action.prompt, usd=0.0 if step is None else step.budget.usd)
    elif kind == "approve_l3":
        writes = tuple(WriteLine(target=g.name, rows=g.args.get("rows") if isinstance(g.args.get("rows"), int) else None,
                                 files=g.args.get("files") if isinstance(g.args.get("files"), int) else None)
                       for g in grants if g.level == "L3")
        body = L3Body(writes=writes or (WriteLine(target=title),))
    elif kind == "confirm_l4":
        body = L4Body(objects=tuple(g.name for g in grants if g.level == "L4") or (title,))
    elif kind == "review":
        body = ReviewBody()
    elif kind == "phase":
        body = PhaseBody(summary=action.prompt, next_phase=title)
    elif kind == "deviation":
        # the prompt carries the diff; the pre-registration (free text under local_only) never enters the payload (M5a §10.3);
        # the title is a fixed text (§7.5, Revision 11): the card's head line names the step
        title = "Deviation from the locked pre-registration"
        body = DeviationBody(locked=None, proposed=None, reason=action.prompt[:500])
    elif kind == "report":
        body = ReportBody(preview=action.prompt)
    else:
        raise ValueError(f"the scheduler opens no {kind} gate")
    return GatePayload(kind=kind, title=cut_chars(title, 200), prompt=action.prompt, run_id=plan.run_id, revision=action.revision,
                       step_id=action.step_id, body=body)


# --- the plan gate (§8.5, §8.6) ----------------------------------------------------------------------------------------------


def _max_level(plan: PlanRevision) -> int:
    levels = [_LEVELS[s.side_effect_max] for s in plan.steps] + [_LEVELS[g.level] for s in plan.steps for g in s.tools]
    return max(levels, default=0)


def auto_ok(plan: PlanRevision, tier: str) -> bool:
    """Whether the plan needs no gate (pure): L3 or L4 anywhere never; T1 at most L1; else within the policy's level, its budget
    (`plan.budgets.usd`, the figure on the card and what the run may spend) within the USD ceiling, and with no `free` step."""
    level = _max_level(plan)
    if level >= _LEVELS["L3"] or any(s.gate is not None and s.gate.kind in ("approve_l3", "confirm_l4") for s in plan.steps):
        return False
    if tier == "T1" and level <= _LEVELS["L1"]:
        return True
    return (level <= _LEVELS[plan.policy.auto_approve_max_level] and plan.budgets.usd <= plan.policy.auto_approve_max_usd
            and not any(s.kind == "free" for s in plan.steps))


def _jcs_of(prereg: Preregistration | None) -> bytes:
    return jcs(nfc(None if prereg is None else prereg.model_dump(mode="json")))


def _reviewed(plan: PlanRevision, tier: str, review: CriticVerdict | None, baseline: PlanRevision | None) -> bool:
    """M5a §10.2: whether the plan was reviewed enough to skip the owner. T1: always. T2, T3: a replan is reviewed exactly when
    its pre-registration equals the baseline's (§10.5 runs no plan pass, the reconciler passes no review); otherwise a passing
    review, and for a confirmatory plan the policy's `auto_approve_confirmatory`. `baseline` is the revision a replan's
    pre-registration is compared with: the parent, or the pre-lock revision when the parent is the lock revision (M5a Revision 19
    ruling 2)."""
    if tier == "T1":
        return True
    if plan.reason.startswith("replan"):
        return baseline is not None and _jcs_of(plan.preregistration) == _jcs_of(baseline.preregistration)
    if review is None or review.status != "pass":
        return False
    confirmatory = plan.preregistration is not None and any(s.confirmatory for s in plan.steps)
    return not confirmatory or plan.policy.auto_approve_confirmatory


def _l3_tools(plan: PlanRevision) -> set[str]:
    return {g.name for s in plan.steps for g in s.tools if _LEVELS[g.level] >= _LEVELS["L3"]}


def _replan_within(plan: PlanRevision, parent: PlanRevision | None) -> bool:
    """M5a §10.2, SPEC §5: a replan's budget is at most `REPLAN_AUTO_GROWTH` times its parent's and it adds no L3+ tool; true for
    a plan that is no replan. A replan with no parent to compare with is not within."""
    if not plan.reason.startswith("replan"):
        return True
    if parent is None:
        return False
    return (Decimal(str(plan.budgets.usd)) <= REPLAN_AUTO_GROWTH * Decimal(str(parent.budgets.usd))
            and _l3_tools(plan) <= _l3_tools(parent))


def plan_diff(parent: PlanRevision | None, plan: PlanRevision) -> tuple[str, ...]:
    """The changed step ids and params of `plan` against `parent`; () without a parent."""
    if parent is None:
        return ()
    before, after = {s.id: s for s in parent.steps}, {s.id: s for s in plan.steps}
    lines = [f"step {sid} {'added' if sid not in before else 'removed' if sid not in after else 'changed'}"
             for sid in sorted(before.keys() | after.keys()) if before.get(sid) != after.get(sid)]
    for cookbook in sorted(parent.params.keys() | plan.params.keys()):
        old, new = parent.params.get(cookbook), plan.params.get(cookbook)
        if isinstance(old, dict) and isinstance(new, dict):
            lines += [f"param {cookbook}.{p}: {json.dumps(old.get(p), sort_keys=True)} "
                      f"-> {json.dumps(new.get(p), sort_keys=True)}"
                      for p in sorted(old.keys() | new.keys()) if old.get(p) != new.get(p)]
        elif old != new:
            lines.append(f"param {cookbook}: {json.dumps(old, sort_keys=True)} -> {json.dumps(new, sort_keys=True)}")
    return tuple(lines)


def plan_gate_payload(plan: PlanRevision, parent: PlanRevision | None, review: CriticVerdict | None = None,
                      notes: tuple[str, ...] = ()) -> GatePayload:
    lines = tuple(PlanStepLine(id=s.id, title=s.title, level=s.side_effect_max, usd=s.budget.usd,
                               eta_s=None if s.eta_prior is None else s.eta_prior.p50_s) for s in plan.steps)
    etas = [s.eta_prior.p50_s for s in plan.steps if s.eta_prior is not None]
    eta80s = [s.eta_prior.p80_s for s in plan.steps if s.eta_prior is not None]       # §3.2: sums, "rough estimate"
    side_effects = tuple(f"{g.level} {s.id}: {g.name}" for s in plan.steps for g in s.tools if _LEVELS[g.level] >= 2)
    prereg = plan.preregistration
    body = PlanBody(steps=lines, side_effects=side_effects, budget_usd=plan.budgets.usd, eta_s=sum(etas) if etas else None,
                    eta_p80_s=sum(eta80s) if eta80s else None, eta_source="prior", diff=plan_diff(parent, plan),
                    preregistration=None if prereg is None else prereg.model_dump(mode="json"),
                    cookbooks=tuple(sorted(plan.params)), critic_status=None if review is None else review.status,
                    critic_notes=() if review is None else tuple(f.text for f in review.findings), notes=notes)
    return GatePayload(kind="plan", title=cut_chars(f"Plan: {plan.goal}", 200) if plan.goal else "Plan",
                       prompt=f"Revision {plan.revision} of the plan awaits your approval ({plan.reason}).",
                       run_id=plan.run_id, revision=plan.revision, step_id=None, body=body)


class PlanReviserError(Exception):
    """Base of the reviser's typed refusals (a moved catalogue, no recorded selection); an edit settles `invalid_state`."""


class PlanReviser(Protocol):
    async def __call__(self, conn: AsyncConnection, run_id: str, parent: PlanRevision,
                       changes: Mapping[str, Json]) -> CompileResult: ...


_REVISER: PlanReviser | None = None


def register_plan_reviser(fn: PlanReviser | None) -> None:
    """Set the function that recompiles a plan for an `edit`; `None` clears it (M4b registers the real one)."""
    global _REVISER
    _REVISER = fn


_SUPERSEDE = "UPDATE core.plan_revisions SET status = 'superseded' WHERE run_id = %s AND status = 'approved'"
_INSERT_REVISION = ("INSERT INTO core.plan_revisions (run_id, revision, parent_revision, digest, ir, reason, status) "
                    "VALUES (%s, %s, %s, %s, %s, %s, 'gated') ON CONFLICT (run_id, revision) DO NOTHING")


async def _same_plan(conn: AsyncConnection, run_id: str, revision: int, digest_: str) -> bool:
    """True when the revision is stored with this digest, False when absent; `RevisionTaken` when it holds another plan."""
    cur = await conn.execute("SELECT digest FROM core.plan_revisions WHERE run_id = %s AND revision = %s", (run_id, revision))
    found = await cur.fetchone()
    if found is not None and found[0] != digest_:
        raise RevisionTaken(run_id, revision)
    return found is not None


async def _first_approval_pending(conn: AsyncConnection, run_id: str) -> bool:
    cur = await conn.execute("SELECT NOT EXISTS (SELECT 1 FROM core.plan_revisions "
                             "WHERE run_id = %s AND approved_by IS NOT NULL)", (run_id,))
    return (await cur.fetchone())[0]


async def _plan_of(conn: AsyncConnection, run_id: str, revision: int) -> PlanRevision:
    cur = await conn.execute("SELECT ir FROM core.plan_revisions WHERE run_id = %s AND revision = %s", (run_id, revision))
    row = await cur.fetchone()
    if row is None:
        raise LookupError(f"run {run_id} has no revision {revision}")
    return PlanRevision.model_validate(row[0])


async def _approve_revision(conn: AsyncConnection, plan: PlanRevision, *, approved_by: str, actor: str, first: bool) -> None:
    run_id = plan.run_id
    await conn.execute(_SUPERSEDE, (run_id,))
    lock = plan.preregistration is not None and not _steps_refs(plan.preregistration)
    await conn.execute("UPDATE core.plan_revisions SET status = 'approved', approved_by = %s, "
                       "locked_at = CASE WHEN %s THEN now() END WHERE run_id = %s AND revision = %s",
                       (approved_by, lock, run_id, plan.revision))
    await conn.execute("UPDATE core.runs SET current_revision = %s, updated_at = now() WHERE id = %s", (plan.revision, run_id))
    await append_event(conn, run_id, "plan.revision_applied", actor=actor,
                       data={"revision": plan.revision, "digest": plan_digest(plan), "parent_revision": plan.parent_revision,
                             "reason": plan.reason[:500]})
    if first:
        await lifecycle.set_status(conn, run_id, "running", kind="run.started", actor=actor,
                                   data=RunStatusData(status="running", reason="plan_approved"))


async def _reject_revision(conn: AsyncConnection, plan: PlanRevision, *, actor: str, first: bool) -> None:
    await conn.execute("UPDATE core.plan_revisions SET status = 'rejected' WHERE run_id = %s AND revision = %s",
                       (plan.run_id, plan.revision))
    if first:
        await lifecycle.set_status(conn, plan.run_id, "cancelled", kind="run.cancelled", actor=actor,
                                   data=RunStatusData(status="cancelled", reason="plan_rejected", resumable=False))


async def open_plan_gate(conn: AsyncConnection, run_id: str, plan: PlanRevision, *, tier: str,
                         parent: PlanRevision | None, review: CriticVerdict | None = None, notes: tuple[str, ...] = (),
                         manual: bool = False) -> Literal["opened", "auto"]:
    """Gate a plan revision (status `gated`), or auto-approve it (`auto_ok(plan, tier)`, `_reviewed` and `_replan_within`; the
    row and both events are still written, no card). `review` is the plan pass's verdict (M5a §10.2): its status and findings are
    on the card. `notes` are `PlanBody.notes` (one card line each); `manual` skips auto-approval, the review kept (M4b Revision
    31 F1, L-164 R1 and R2: an escalated run's planner-written claims are approved by the owner).
    A replan of the lock revision is compared with the pre-lock revision (the lock's parent), not the lock itself.
    Before the first approval the run goes `awaiting_gate` (`run.planned`)."""
    if plan.run_id != run_id:
        raise ValueError(f"the plan is of {plan.run_id}, not {run_id}")
    digest_ = plan_digest(plan)
    ir = Jsonb(plan.model_dump(mode="json"))
    await conn.execute(_INSERT_REVISION, (run_id, plan.revision, plan.parent_revision, digest_, ir, plan.reason))
    await _same_plan(conn, run_id, plan.revision, digest_)
    await conn.execute("UPDATE core.plan_revisions SET status = 'gated' WHERE run_id = %s AND revision = %s AND status = 'draft'",
                       (run_id, plan.revision))
    first = await _first_approval_pending(conn, run_id)
    payload = plan_gate_payload(plan, parent, review, notes)
    slot_id = gate_id(run_id, f"{plan.revision}:_run:plan")
    baseline = parent
    if plan.reason.startswith("replan") and parent is not None and parent.reason == LOCK_REASON:
        if parent.parent_revision is None:
            raise ValueError("a 'preregistration locked' revision continues its parent, but its parent_revision is None")
        baseline = await _plan_of(conn, run_id, parent.parent_revision)
    if not manual and auto_ok(plan, tier) and _reviewed(plan, tier, review, baseline) and _replan_within(plan, parent):
        sha = payload_sha256(payload)
        decision = GateDecision(gate_id=slot_id, action="approve", decided_by=AUTO_APPROVER, payload_sha256=sha)
        cur = await conn.execute(
            "INSERT INTO core.gates (id, run_id, revision, step_id, kind, status, payload, payload_sha256, default_action, "
            "decision, decided_by, decided_at) VALUES (%s, %s, %s, NULL, 'plan', 'approved', %s, %s, 'reject', %s, %s, now()) "
            "ON CONFLICT (id) DO NOTHING RETURNING id",
            (slot_id, run_id, plan.revision, Jsonb(payload.model_dump(mode="json")), sha, _decision_json(decision),
             AUTO_APPROVER))
        if await cur.fetchone() is not None:
            await append_event(conn, run_id, "gate.opened", actor=ORCHESTRATOR, data={
                "gate_id": slot_id, "gate_kind": "plan", "revision": plan.revision, "owner_attempt": None, "payload_sha256": sha,
                "default_action": "reject", "deadline_at": None})
            row = _row(await (await conn.execute(_BY_ID, (slot_id,))).fetchone())
            await append_event(conn, run_id, "gate.decided", actor="system", data=_decided_event(row, decision))
            await _approve_revision(conn, plan, approved_by=AUTO_APPROVER, actor="system", first=first)
        return "auto"
    row = await open_gate(conn, run_id=run_id, gate_id=slot_id, gate_kind="plan", step_id=None, revision=plan.revision,
                          owner_attempt=None, payload=payload, default_action="reject", timeout_s=None)
    if row.inserted and first:
        cur = await conn.execute("SELECT status FROM core.runs WHERE id = %s", (run_id,))
        if (await cur.fetchone())[0] in ("created", "planning"):
            await conn.execute("UPDATE core.runs SET status = 'awaiting_gate', updated_at = now() WHERE id = %s", (run_id,))
            await append_event(conn, run_id, "run.planned", actor=ORCHESTRATOR,
                               data={"revision": plan.revision, "digest": digest_, "reason": plan.reason[:500]})
    return "opened"


async def apply_lock_revision(conn: AsyncConnection, run_id: str, plan: PlanRevision, facts: tuple[Fact, ...] | list[Fact], *,
                              revision: int) -> PlanRevision:
    """Apply `lock_revision()` as the next approved revision, `locked_at` set, no gate (M3a-D16): `plan.revision_proposed`,
    `plan.revision_applied` and `plan.locked`, in the driver's fenced transaction."""
    locked = lock_revision(plan, facts, revision=revision)
    if await _same_plan(conn, run_id, revision, plan_digest(locked)):
        return locked                                               # applied before (a retry): idempotent on (run, revision)
    digest_ = plan_digest(locked)
    data = {"revision": revision, "digest": digest_, "parent_revision": plan.revision, "reason": locked.reason}
    await conn.execute(_SUPERSEDE, (run_id,))
    await conn.execute(
        "INSERT INTO core.plan_revisions (run_id, revision, parent_revision, digest, ir, reason, status, approved_by, locked_at) "
        "VALUES (%s, %s, %s, %s, %s, %s, 'approved', 'auto:preregistration_lock', now())",
        (run_id, revision, plan.revision, digest_, Jsonb(locked.model_dump(mode="json")), locked.reason))
    await conn.execute("UPDATE core.runs SET current_revision = %s, updated_at = now() WHERE id = %s", (revision, run_id))
    for kind in ("plan.revision_proposed", "plan.revision_applied", "plan.locked"):
        await append_event(conn, run_id, kind, actor=ORCHESTRATOR, data=data)
    return locked


async def _append_deviation(conn: AsyncConnection, gate: GateRow, owner: str) -> None:
    """M5a §10.3: the approval of a deviation gate is the owner's acknowledgement, recorded as one `plan.deviation`. A scheduler
    gate (no owning attempt) is a whole-block change (`field` "*", `locked` the run's first locked pre-registration, `proposed`
    null: the diff is in the reason); an in-step gate carries its own field and values (real values, whatever the card showed)."""
    body = gate.payload.body
    assert isinstance(body, DeviationBody)
    if gate.owner_attempt is None:
        rows = await (await conn.execute(_LOCKED_PREREGS, (gate.run_id,))).fetchall()
        first = next((r[0] for r in rows if not _steps_refs(Preregistration.model_validate(r[0]))), None)
        field, locked, proposed, reason = "*", first, None, gate.payload.prompt[:500]
    else:
        field, locked, proposed, reason = body.field, body.locked, body.proposed, body.reason[:500]
    event = PlanDeviationEvent(gate_id=gate.gate_id, revision=gate.revision, field=field, locked=locked, proposed=proposed,
                               reason=reason, acknowledged_by=owner)
    await append_event(conn, gate.run_id, "plan.deviation", actor=owner, level="warn", step_id=gate.step_id,
                       attempt=gate.owner_attempt, data=event.model_dump(mode="json"))


# --- deciding (§8.4) ---------------------------------------------------------------------------------------------------------

_ACTIONS: dict[str, frozenset[str]] = {
    "plan": frozenset({"approve", "reject", "edit"}), "method_choice": frozenset({"choose", "reject"}),
    **dict.fromkeys(("approve_l2", "approve_l3", "confirm_l4", "deviation", "review", "report", "phase", "argus_plan"),
                    frozenset({"approve", "reject"}))}
_LOCKED_PREREGS = ("SELECT ir->'preregistration' FROM core.plan_revisions WHERE run_id = %s AND locked_at IS NOT NULL "
                   "AND ir->'preregistration' <> 'null'::jsonb ORDER BY revision")
_STATUS = {"approve": "approved", "choose": "approved", "reject": "rejected", "edit": "edited"}


def _refuse(code: str, message: str, run_id: str | None = None) -> Applied:
    return Applied(CommandResult(ok=False, code=code, message=message[:500], run_id=run_id))


def _reconcile(run_id: str):
    async def nudge(substrate) -> None:
        await substrate.reconcile(run_id)
    return nudge


async def _edit_plan(conn: AsyncConnection, row: GateRow,
                     cmd: GateDecisionCommand) -> tuple[PlanRevision, PlanRevision] | Applied:
    """§8.6: recompile the plan with the owner's parameters. The (parent, new plan) when it compiled, else the refusal."""
    if _REVISER is None:
        return _refuse("invalid_state", "Editing a plan arrives with T1 (M4b).", row.run_id)
    changes = cmd.changes
    parent = await _plan_of(conn, row.run_id, row.revision)
    params = changes.get("params") if isinstance(changes, dict) else None
    if (not isinstance(changes, dict) or set(changes) != {"params"} or not isinstance(params, dict) or not params
            or not all(isinstance(v, dict) and v and c in parent.params and isinstance(parent.params[c], dict)
                       and all(p in parent.params[c] for p in v) for c, v in params.items())):
        return _refuse("invalid_payload", 'Edit with {"params": {cookbook: {param: value}}} naming existing parameters.',
                       row.run_id)
    try:
        result = await _REVISER(conn, row.run_id, parent, changes)
    except PlanReviserError as exc:
        return _refuse("invalid_state", str(exc), row.run_id)
    if isinstance(result, NeedsChoice):                             # M5-3 ruling 20: the reviser runs outside any attempt
        ids = ", ".join(c.choice_id for c in result.choices)
        return _refuse("invalid_payload", f"edit_needs_choice: the edit leaves a method choice open ({ids}).", row.run_id)
    if not isinstance(result, Compiled):
        found = result.violations if result.status == "invalid" else result.questions
        text = "; ".join(getattr(v, "message", None) or f"{v.cookbook}.{v.param}" for v in found)
        return _refuse("invalid_payload", f"The edit does not compile: {text}", row.run_id)
    new = result.plan
    if new.run_id != row.run_id or new.revision <= parent.revision or new.parent_revision != parent.revision:
        return _refuse("invalid_payload", "The reviser returned a plan that does not follow the revision.", row.run_id)
    if plan_digest(new) == plan_digest(parent):
        return _refuse("invalid_payload", "The edit changes nothing.", row.run_id)
    cur = await conn.execute("SELECT 1 FROM core.plan_revisions WHERE run_id = %s AND revision = %s", (row.run_id, new.revision))
    if await cur.fetchone() is not None:
        return _refuse("invalid_payload", f"Revision {new.revision} already exists; the edit cannot take its number.", row.run_id)
    return parent, new


async def handle_gate_decision(ctx: PumpContext, conn: AsyncConnection, row: CommandRow) -> Applied:
    cmd = GateDecisionCommand.model_validate(row.payload)
    cur = await conn.execute("SELECT run_id FROM core.gates WHERE id = %s", (cmd.gate_id,))
    found = await cur.fetchone()
    if found is None:
        return _refuse("not_found", "No such gate.")
    run_id = found[0]
    if row.actor.split(":", 1)[0] not in ("telegram", "console"):
        return _refuse("invalid_payload", "Only the owner decides a gate.", run_id)
    await questions.lock_run(conn, run_id)
    gate = _row(await (await conn.execute(_BY_ID + " FOR UPDATE", (cmd.gate_id,))).fetchone())
    if gate.status != "open":
        d = gate.decision
        if d is not None and d.action == cmd.action and d.payload_sha256 == cmd.payload_sha256 and d.option == cmd.option:
            return Applied(CommandResult(ok=True, code="already", message="Already decided.", run_id=run_id))
        return _refuse("invalid_state", f"This gate is already {gate.status}.", run_id)
    if cmd.payload_sha256 != gate.payload_sha256:
        return _refuse("conflict", "This card is out of date.", run_id)
    if cmd.action not in _ACTIONS[gate.kind]:
        takes = ", ".join(sorted(_ACTIONS[gate.kind]))
        return _refuse("conflict", f"A {gate.kind} gate takes {takes}, not {cmd.action}.", run_id)
    owner = event_actor(row.actor)
    if cmd.action == "choose" and cmd.option not in {o.id for o in getattr(gate.payload.body, "options", ())}:
        return _refuse("invalid_payload", "That is not one of the options.", run_id)
    try:
        decision = GateDecision(gate_id=cmd.gate_id, action=cmd.action, decided_by=owner, payload_sha256=cmd.payload_sha256,
                                changes=cmd.changes, feedback=cmd.feedback, option=cmd.option)
    except ValidationError as error:
        return _refuse("invalid_payload", "; ".join(e["msg"] for e in error.errors()), run_id)
    plan_gate = gate.kind == "plan"
    edited: tuple[PlanRevision, PlanRevision] | None = None
    first = False
    plan = None
    if plan_gate:
        first = await _first_approval_pending(conn, run_id)
        plan = await _plan_of(conn, run_id, gate.revision)
        cur = await conn.execute("SELECT status, current_revision FROM core.runs WHERE id = %s", (run_id,))
        status, current = await cur.fetchone()
        if first and status not in ("created", "planning", "awaiting_gate"):
            return _refuse("invalid_state", f"The run is {status}; it cannot start.", run_id)
        if not first and cmd.action in ("approve", "edit") and current is not None and gate.revision < current:
            return _refuse("invalid_state", f"Revision {gate.revision} was replaced by revision {current}.", run_id)
        if cmd.action == "edit":
            outcome = await _edit_plan(conn, gate, cmd)
            if isinstance(outcome, Applied):
                return outcome
            edited = outcome
    status = _STATUS[cmd.action]
    await conn.execute("UPDATE core.gates SET status = %s, decision = %s, decided_by = %s, decided_at = now() WHERE id = %s",
                       (status, _decision_json(decision), owner, gate.gate_id))
    seq = await append_event(conn, run_id, "gate.decided", actor=owner, step_id=gate.step_id, data=_decided_event(gate, decision))
    await _settled_card(conn, gate, status, owner, seq)
    if gate.kind == "deviation" and cmd.action == "approve":
        await _append_deviation(conn, gate, owner)
    if plan_gate and cmd.action == "approve":
        await _approve_revision(conn, plan, approved_by=owner, actor=owner, first=first)
    elif plan_gate and cmd.action == "reject":
        await _reject_revision(conn, plan, actor=owner, first=first)
    elif edited is not None:
        parent, new = edited
        await conn.execute("UPDATE core.plan_revisions SET status = 'superseded' WHERE run_id = %s AND revision = %s",
                           (run_id, parent.revision))
        await conn.execute(_INSERT_REVISION, (run_id, new.revision, new.parent_revision, plan_digest(new),
                                              Jsonb(new.model_dump(mode="json")), new.reason))
        await append_event(conn, run_id, "plan.revision_proposed", actor=owner,
                           data={"revision": new.revision, "digest": plan_digest(new), "parent_revision": parent.revision,
                                 "reason": new.reason[:500]})
        cur = await conn.execute("SELECT tier FROM core.runs WHERE id = %s", (run_id,))
        await open_plan_gate(conn, run_id, new, tier=(await cur.fetchone())[0], parent=parent)
    verb = {"approved": "approved", "rejected": "rejected", "edited": "edited"}[status]
    return Applied(CommandResult(ok=True, code="applied", message=f"{gate.payload.title}: {verb}.", run_id=run_id),
                   (_reconcile(run_id),))


# --- gate-kind steps (§8.7) --------------------------------------------------------------------------------------------------

_OPTIONS_INVALID = "gate_options_invalid"
_OWNER = re.compile(r"owner:[0-9]+")                      # an owner's decision, never `auto:*` or `timeout`


async def _late_record(ctx: StepContext) -> MethodChoice:
    """The open tie a late-bound choose gate offers (M5-6b, Revision 20 F5): the platform's `method_choice.json` bound to the
    ask's `options_from` input, from a `tables.evaluate` step only (`input_source`'s own test). `StepKindUnavailable(
    "gate_options_invalid")`, from None, for anything else, before any gate is opened; a `MissingRef` (an unavailable input) is
    the runtime's own named error and propagates."""
    from ds_agents.engine.runtime import _input_kind, input_source, resolve_inputs  # lazy: the runtime imports this module;
    # `_input_kind` is private, used here as checks/report.py uses `_resolve`
    binding = next((b for b in ctx.step.inputs if b.name == ctx.step.ask.options_from), None)
    if binding is None:
        raise StepKindUnavailable(_OPTIONS_INVALID) from None
    if input_source(ctx.plan, binding, _input_kind(ctx.plan, binding)) != f"input:method_choice.platform:{binding.name}":
        raise StepKindUnavailable(_OPTIONS_INVALID) from None
    bound = resolve_inputs(ctx).get(binding.source)
    if bound is None:
        raise StepKindUnavailable(_OPTIONS_INVALID) from None
    try:
        record = MethodChoice.model_validate(json.loads(await ctx.blobs.get_bytes(bound.sha256)))
    except ValueError:
        raise StepKindUnavailable(_OPTIONS_INVALID) from None
    if record.tie is not True or record.chosen is not None or len(record.options) < 2:
        raise StepKindUnavailable(_OPTIONS_INVALID) from None
    return record


async def run_gate_step(ctx: StepContext) -> StepResult:
    """Run a gate-kind step: ask the owner (`ctx.gate` or `ctx.questions`) and end the attempt `succeeded`, or `cancelled` with
    failure `rejected` when the owner (or a timeout) rejected. A `choose` ask with `options_from` is late-bound (M5-6b): the
    options are those of the platform's open-tie `method_choice.json` bound to that input, the owner's pick is written as
    `tables.resolved` of it (the `{action, option, values}` body is not), an expiry rejects, and any other state is
    `gate_options_invalid`."""
    step, run, attempt = ctx.step, ctx.run, ctx.attempt
    ask = step.ask
    slot = f"{step.id}:{attempt}:ask"
    base = {"title": cut_chars(step.title, 200), "prompt": ask.prompt, "run_id": run.run_id, "revision": ctx.plan.revision,
            "step_id": step.id}
    action: str
    option: str | None = None
    values: dict[str, Json] = {}
    late = await _late_record(ctx) if ask.kind == "choose" and ask.options_from is not None else None
    chosen: MethodChoice | None = None
    if ask.kind in ("approve", "choose"):
        if ask.kind == "approve":
            request = GateRequest(gate_id(run.run_id, slot), "review", GatePayload(kind="review", body=ReviewBody(), **base),
                                  ask.default, ask.timeout_s)
        elif late is not None:           # platform text only: the authored prompt and the record's option ids and why_not
            body = ChoiceBody(options=tuple(ChoiceOption(id=o, label=o, why_not=late.why_not) for o in late.options),
                              default_option=None)
            request = GateRequest(gate_id(run.run_id, slot), "method_choice",
                                  GatePayload(kind="method_choice", body=body, **base), "reject", ask.timeout_s)
        else:
            body = ChoiceBody(options=tuple(ChoiceOption(id=o, label=o) for o in ask.options), default_option=ask.default)
            request = GateRequest(gate_id(run.run_id, slot), "method_choice",
                                  GatePayload(kind="method_choice", body=body, **base),
                                  "reject" if ask.default is None else "choose_default", ask.timeout_s)
        decision = await ctx.gate(request)
        action, option = decision.action, decision.option
        ok = action in ("approve", "choose")
        if late is not None and action != "reject":      # F6: no default, so an expiry rejects; only an owner's pick counts
            if action != "choose" or not _OWNER.fullmatch(decision.decided_by) or option not in late.options:
                raise StepKindUnavailable(_OPTIONS_INVALID) from None
            try:
                chosen = resolved(late, chosen=option, decided_by="owner", rationale=f"owner:{request.gate_id}")
            except ValueError:
                raise StepKindUnavailable(_OPTIONS_INVALID) from None
        reason = f"{'expired with' if decision.decided_by == 'timeout' else 'the owner chose to'} {action}"
    else:
        items = tuple(QuestionItem(
            question_id=question_id(run.run_id, f"{slot}:{field}"), text=f"{field}: {ask.prompt}",
            default_option=None if field not in ask.default else json.dumps(ask.default[field]),
            consequence="" if field not in ask.default else f"Default: {json.dumps(ask.default[field])}") for field in ask.fields)
        batch = QuestionBatch(questions.batch_id(run.run_id, f"{slot}:{ask.fields[0]}"), items, ask.timeout_s)
        answers = await ctx.questions(batch)
        for field, answer in zip(ask.fields, answers, strict=True):       # a field is free text: a default's option is its JSON
            values[field] = answer.value if answer.value is not None or answer.option is None else json.loads(answer.option)
        action = "answer" if all(a.status == "answered" for a in answers) else "default"
        ok, reason = True, ""
    if not ok:
        return StepResult("cancelled", error=AttemptError(failure="rejected", message=f"The ask was rejected ({reason})."))
    body_json = {"action": action, "option": option, "values": values}
    data = jcs(chosen.model_dump(mode="json")) if chosen is not None else jcs(nfc(body_json))
    sha = await ctx.blobs.put_bytes(data)
    prefix = f"art://{run.project_id}/{run.run_id}/{step.id}"
    outputs = tuple(OutputEntry(name=c.name, alias=f"{prefix}/{c.name}", sha256=sha) for c in step.outputs)

    async def finish(conn: AsyncConnection, seq: int) -> None:
        for out, contract in zip(outputs, step.outputs, strict=True):
            await artifacts.register(conn, alias=out.alias, sha256=sha, kind=contract.kind, media_type="application/json",
                                     size_bytes=len(data), revision=ctx.plan.revision, attempt=attempt, storage="cas",
                                     location=f"sha256/{sha[:2]}/{sha[2:4]}/{sha}", actor="system")

    return StepResult("succeeded", outputs=outputs, finish=finish)


# --- hiding (§8.8) -----------------------------------------------------------------------------------------------------------


def derived_ids(plan: PlanRevision, state: RunState, capacity: Capacity = DEFAULT_CAPACITY) -> frozenset[str]:
    """The gate and question ids `schedule()` derives for this plan and state: it is run with the open gates and the open
    `AskOwner` questions removed, and the ids of its `OpenGate` and `AskOwner` actions are collected (pure)."""
    bare = RunState(**{**dict(state), "gates": tuple(g for g in state.gates if g.status != "open"),
                       "questions": tuple(q for q in state.questions if q.status != "open")})
    actions = schedule(plan, bare, capacity)
    return (frozenset(a.gate_id for a in actions if isinstance(a, OpenGate))
            | frozenset(a.question_id for a in actions if isinstance(a, AskOwner)))


async def _is_hidden(conn: AsyncConnection, run_id: str, ident: str, by: str = "") -> bool:
    """Whether the last card edit sent for this gate or question was a hiding one (with `by`, one whose key goes on with `by`)."""
    hide, unhide = f"{run_id}:hide:{ident}:", f"{run_id}:unhide:{ident}:"
    cur = await conn.execute("SELECT starts_with(dedupe_key, %s) FROM core.outbox WHERE starts_with(dedupe_key, %s) "
                             "OR starts_with(dedupe_key, %s) ORDER BY id DESC LIMIT 1", (hide + by, hide, unhide))
    row = await cur.fetchone()
    return row is not None and row[0]


async def hide_underived(conn: AsyncConnection, plan: PlanRevision, state: RunState,
                         capacity: Capacity = DEFAULT_CAPACITY) -> tuple[str, ...]:
    """Edit the card of every open scheduler gate and question the plan no longer derives to "No longer needed: the plan
    changed", without buttons. The rows stay open, so an id that comes back finds its decision. Nothing while draining."""
    if state.draining:
        return ()
    keep = derived_ids(plan, state, capacity)
    run_id = plan.run_id
    chat = await questions.chat_of(conn, run_id)
    hidden: list[str] = []
    cur = await conn.execute(f"SELECT {_COLUMNS} FROM core.gates WHERE run_id = %s AND status = 'open' AND owner_attempt IS NULL "
                             f"AND step_id IS NOT NULL ORDER BY id", (run_id,))
    for values in await cur.fetchall():
        row = _row(values)
        if row.gate_id not in keep:
            hidden.append(row.gate_id)
            if chat is not None:
                edit = gate_cards.gate_settled_edit(row.gate_id, row.payload, "hidden", "",
                                                    console=gate_cards.console_configured())
                await enqueue_tg(conn, edit, dedupe_key=f"{run_id}:hide:{row.gate_id}:{plan.revision}", run_id=run_id,
                                 gate_id=row.gate_id)
        elif chat is not None and await _is_hidden(conn, run_id, row.gate_id):
            shown = gate_cards.chat_payload(row.payload, await questions._policy(conn, run_id))   # M7 §32.15 B.3
            edit = gate_cards.gate_restored_edit(row.gate_id, shown, row.payload_sha256, chat_key=chat_key(),
                                                 default_action=row.default_action, deadline_at=row.deadline_at,
                                                 console=gate_cards.console_configured())
            await enqueue_tg(conn, edit, dedupe_key=f"{run_id}:unhide:{row.gate_id}:{plan.revision}", run_id=run_id,
                             gate_id=row.gate_id)
    cur = await conn.execute("SELECT id, batch_id, step_id FROM core.questions WHERE run_id = %s AND status = 'open' "
                             "AND owner_attempt IS NULL AND step_id IS NOT NULL ORDER BY id", (run_id,))
    for qid, batch, q_step in await cur.fetchall():
        if qid not in keep:
            hidden.append(qid)
            if chat is not None:
                items = [QuestionItem(qid, text, ask=questions.ask_of(ask)) for (text, ask) in await (await conn.execute(
                    "SELECT question, ask FROM core.questions WHERE id = %s", (qid,))).fetchall()]     # M7 §32.14 2.10
                edit = gate_cards.question_hidden_edit(batch, items, run_id=run_id, revision=plan.revision, step_id=q_step,
                                                       console=gate_cards.console_configured())
                await enqueue_tg(conn, edit,
                                 dedupe_key=f"{run_id}:hide:{qid}:{plan.revision}", run_id=run_id)
        elif chat is not None and await _is_hidden(conn, run_id, qid):
            await questions.restore_card(conn, run_id, batch, f"{run_id}:unhide:{qid}:{plan.revision}")
    return tuple(hidden)


KEPT_NOTE = "Run cancelled; /continue brings this back"
_KEPT = "cancelled:"
_KEPT_GATES = (f"SELECT {_COLUMNS} FROM core.gates g WHERE run_id = %s AND status = 'open' AND EXISTS "
               "(SELECT 1 FROM core.outbox o WHERE o.gate_id = g.id AND o.kind = 'tg.send') ORDER BY id")
_KEPT_BATCHES = ("SELECT batch_id, id, question, ask, step_id FROM core.questions WHERE batch_id IN "
                 "(SELECT batch_id FROM core.questions WHERE run_id = %s AND status = 'open') ORDER BY batch_id, id")


_Batch = tuple[str, str, str | None, list[QuestionItem]]              # batch id, its first question id, step, items


async def _kept(conn: AsyncConnection, run_id: str) -> tuple[list[GateRow], list[_Batch]]:
    """The run's open gates that have a card, and its batches with an open question: (batch, first question id, step, items)."""
    gates_ = [_row(values) for values in await (await conn.execute(_KEPT_GATES, (run_id,))).fetchall()]
    batches: dict[str, _Batch] = {}
    for batch, qid, text, ask, step_id in await (await conn.execute(_KEPT_BATCHES, (run_id,))).fetchall():
        batches.setdefault(batch, (batch, qid, step_id, []))[3].append(QuestionItem(qid, text, ask=questions.ask_of(ask)))
    return gates_, list(batches.values())


async def close_kept(conn: AsyncConnection, run_id: str, seq: int) -> int:
    """A resumable cancel (`seq`: its `run.cancelled`): close the cards of the open gates and questions it keeps; the number."""
    if await questions.chat_of(conn, run_id) is None:
        return 0
    gates_, batches = await _kept(conn, run_id)
    console = gate_cards.console_configured()
    count = 0
    for row in gates_:
        if not await _is_hidden(conn, run_id, row.gate_id):
            edit = gate_cards.gate_settled_edit(row.gate_id, row.payload, "cancelled", "", note=KEPT_NOTE, console=console)
            await enqueue_tg(conn, edit, dedupe_key=f"{run_id}:hide:{row.gate_id}:{_KEPT}{seq}", run_id=run_id,
                             gate_id=row.gate_id)
            count += 1
    if batches:
        revision = (await (await conn.execute("SELECT current_revision FROM core.runs WHERE id = %s", (run_id,))).fetchone())[0]
    for batch, first, step_id, items in batches:
        if not await _is_hidden(conn, run_id, first):
            edit = gate_cards.question_hidden_edit(batch, items, note=KEPT_NOTE, run_id=run_id, revision=revision,
                                                   step_id=step_id, console=console)
            await enqueue_tg(conn, edit, dedupe_key=f"{run_id}:hide:{first}:{_KEPT}{seq}", run_id=run_id)
            count += 1
    return count


async def reopen_kept(conn: AsyncConnection, run_id: str, seq: int) -> int:
    """`/continue` (`seq`: its `run.resumed`): give back the buttons of the cards `close_kept` closed; the number."""
    if await questions.chat_of(conn, run_id) is None:
        return 0
    gates_, batches = await _kept(conn, run_id)
    count = 0
    for row in gates_:
        if await _is_hidden(conn, run_id, row.gate_id, _KEPT):
            shown = gate_cards.chat_payload(row.payload, await questions._policy(conn, run_id))   # M7 §32.15 B.3
            edit = gate_cards.gate_restored_edit(row.gate_id, shown, row.payload_sha256, chat_key=chat_key(),
                                                 default_action=row.default_action, deadline_at=row.deadline_at,
                                                 console=gate_cards.console_configured())
            await enqueue_tg(conn, edit, dedupe_key=f"{run_id}:unhide:{row.gate_id}:resumed:{seq}", run_id=run_id,
                             gate_id=row.gate_id)
            count += 1
    for batch, first, _step, _items in batches:
        if await _is_hidden(conn, run_id, first, _KEPT):
            await questions.restore_card(conn, run_id, batch, f"{run_id}:unhide:{first}:resumed:{seq}")
            count += 1
    return count


register_handler("gate_decision", handle_gate_decision, GateDecisionCommand)
