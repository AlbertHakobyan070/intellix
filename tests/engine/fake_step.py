"""FakeStepContext: a `StepContext` (docs/contracts/M3b.md section 4) over `FakeSubstrate`, for wave 1's hermetic tests.

W0's file, read-only for M3-4 and M3-6. No database, no network, no Docker.

Contract:
- `durable_call` is `FakeSubstrate.durable_call`; the attempt is started on the first call (`start_step` is idempotent). It also
  times each call with `clock` (the first run of a call_seq only; a replay keeps the first time) for `call_seconds`;
  `set_call_seconds(n, s)` overrides one, since the fake journal holds no timestamps.
- `gate(request)` and `questions(batch)` follow section 4's five steps: StepCancelled if the attempt is cancelled; open the row
  once (a row that exists is not opened again: no second event); a non-gate attempt goes `waiting_gate` and releases its slot
  (`slot_log` gets "release"); wait for `decide_gate` / `answer` / `use_defaults`, or for the deadline (`timeout_s`, `sleep`
  injectable), when the default applies (`confirm_l4` always rejects; a question with no default stays open); a `cancel()` during
  the wait raises StepCancelled; re-take the slot ("take") and go back to `running`. A decided row returns at once.
  `choose_default` needs `default_options[gate_id]`.
- `external_write` checks the gate (L3: decided approve; L4: a decided approve of kind `confirm_l4`), dedupes on `call_key`
  (a second write returns the first result, `effects` counts one) and raises StepCancelled for a cancelled attempt.
- `events` is a list of `(kind, data)` of gate and question events, validated against `EVENT_MODELS`.
- `redrive()` is a new context over the same substrate and the same held rows: a re-driven attempt after a crash.
- Not part of the protocol: `decide_gate`, `answer`, `use_defaults`, `cancel`, `set_call_seconds`, `redrive`, and the views
  `gates`, `question_rows`, `events`, `slot_log`, `effects`, `status`.
"""
from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from ds_agents.engine.program import (
    ExternalWrite,
    GateRequest,
    QuestionAnswer,
    QuestionBatch,
    RunSnapshot,
)
from ds_agents.engine.substrate import StepCancelled
from ds_agents.engine.substrate_fake import FakeSubstrate
from ds_agents.events.models import EVENT_MODELS
from ds_agents.plan.canonical import digest, substrate_ref
from ds_agents.plan.ir import GateDecision, Json, PlanRevision, Step

__all__ = ["FakeStepContext", "HeldRows"]


@dataclass
class _GateRow:
    request: GateRequest
    sha: str
    decision: GateDecision | None = None
    cancelled: bool = False
    changed: asyncio.Event = field(default_factory=asyncio.Event)


@dataclass
class _QuestionRow:
    batch: QuestionBatch
    item: Any
    answer: QuestionAnswer | None = None
    cancelled: bool = False
    changed: asyncio.Event = field(default_factory=asyncio.Event)


@dataclass
class HeldRows:
    """What survives a crash: the gate and question rows, the outbox and the event list (the database's part)."""

    gates: dict[str, _GateRow] = field(default_factory=dict)
    questions: dict[str, _QuestionRow] = field(default_factory=dict)
    outbox: dict[str, Json] = field(default_factory=dict)
    events: list[tuple[str, dict]] = field(default_factory=list)
    effects: list[ExternalWrite] = field(default_factory=list)
    slot_log: list[str] = field(default_factory=list)
    durations: dict[int, float] = field(default_factory=dict)
    cancel: asyncio.Event = field(default_factory=asyncio.Event)


class FakeStepContext:
    def __init__(self, substrate: FakeSubstrate, run: RunSnapshot, plan: PlanRevision, step: Step, *, attempt: int = 1,
                 step_key: str = "5" * 64, blobs: Any = None, ledger: Any = None, resource: str = "interactive",
                 holds_slot: bool = True, default_options: Mapping[str, str] | None = None,
                 sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep, clock: Callable[[], float] = time.monotonic,
                 effect: Callable[[ExternalWrite], Awaitable[Json]] | None = None, held: HeldRows | None = None) -> None:
        self.substrate, self.run, self.plan, self.step, self.attempt = substrate, run, plan, step, attempt
        self.step_key, self.blobs, self.ledger = step_key, blobs, ledger
        self.substrate_ref = substrate_ref(run.run_id, plan.revision, step.id, attempt)
        self.drive = "worker@fake:1:1"
        self._resource, self._holds_slot, self._default_options = resource, holds_slot, dict(default_options or {})
        self._sleep, self._clock, self._effect = sleep, clock, effect
        self._held = held if held is not None else HeldRows()
        self._writes: dict[str, list[str]] = {}
        self._started = False
        self.quota_paused: list[str] = []
        self.resumed = 0

    # --- views and test helpers -------------------------------------------------------------------------------------------------

    def redrive(self) -> FakeStepContext:
        return FakeStepContext(self.substrate, self.run, self.plan, self.step, attempt=self.attempt, step_key=self.step_key,
                               blobs=self.blobs, ledger=self.ledger, resource=self._resource, holds_slot=self._holds_slot,
                               default_options=self._default_options, sleep=self._sleep, clock=self._clock,
                               effect=self._effect, held=self._held)

    @property
    def events(self) -> list[tuple[str, dict]]:
        return [(kind, dict(data)) for kind, data in self._held.events]

    @property
    def gates(self) -> Mapping[str, GateRequest]:
        return {gate_id: row.request for gate_id, row in self._held.gates.items()}

    @property
    def question_rows(self) -> Mapping[str, QuestionAnswer | None]:
        return {qid: row.answer for qid, row in self._held.questions.items()}

    @property
    def slot_log(self) -> tuple[str, ...]:
        return tuple(self._held.slot_log)

    @property
    def effects(self) -> tuple[ExternalWrite, ...]:
        return tuple(self._held.effects)

    @property
    def status(self) -> str:
        """The attempt's status in the substrate: running, waiting_gate or cancelled."""
        return self.substrate._attempts[self.substrate_ref].status

    def gate_sha(self, gate_id: str) -> str:
        return self._held.gates[gate_id].sha

    async def cancel(self, reason: str = "cancelled") -> None:
        await self._start()
        await self.substrate.cancel_step(self.substrate_ref, reason)
        self._held.cancel.set()

    def decide_gate(self, decision: GateDecision) -> None:
        row = self._held.gates[decision.gate_id]
        if row.decision is not None or row.cancelled:
            raise ValueError(f"gate {decision.gate_id} is not open")
        if decision.payload_sha256 != row.sha:
            raise ValueError(f"gate {decision.gate_id}: stale payload_sha256 (a conflict)")
        row.decision = decision
        self._event("gate.decided", {"gate_id": decision.gate_id, "gate_kind": row.request.gate_kind, "action": decision.action,
                                     "decided_by": decision.decided_by, "payload_sha256": row.sha, "option": decision.option,
                                     "feedback": decision.feedback})
        row.changed.set()

    def answer(self, question_id: str, option: str | None, value: Json = None) -> None:
        row = self._held.questions[question_id]
        if row.answer is not None:
            raise ValueError(f"question {question_id} is settled")
        row.answer = QuestionAnswer(question_id, "answered", option, value)
        self._event("question.answered", {"question_id": question_id, "batch_id": row.batch.batch_id, "option": option,
                                          "answered_by": "owner:1"})
        row.changed.set()

    def use_defaults(self, batch_id: str) -> None:
        for qid, row in self._held.questions.items():
            if row.batch.batch_id == batch_id and row.answer is None:
                self.answer(qid, row.item.default_option)

    def set_call_seconds(self, call_seq: int, seconds: float) -> None:
        self._held.durations[call_seq] = seconds

    # --- StepContext ------------------------------------------------------------------------------------------------------------

    async def _start(self) -> None:
        if not self._started:
            await self.substrate.start_step(self.run.run_id, self.plan.revision, self.step.id, self.attempt, self._resource,
                                            self.step_key)
            self._started = True

    def _cancelled(self) -> None:
        if self.status == "cancelled":
            raise StepCancelled(self.substrate_ref)

    def _event(self, kind: str, data: dict) -> None:
        EVENT_MODELS[kind].model_validate(data)
        self._held.events.append((kind, data))

    async def durable_call(self, spec, thunk, *, hooks=None) -> Json:
        await self._start()
        began = self._clock()
        try:
            return await self.substrate.durable_call(spec, thunk, hooks=hooks)
        finally:
            self._held.durations.setdefault(spec.call_seq, self._clock() - began)

    async def pause_quota(self, detail: str) -> None:
        self.quota_paused.append(detail)

    async def resume_quota(self) -> None:
        self.resumed += 1

    async def wait_run(self, timeout_s: float) -> str:
        await self._sleep(timeout_s)
        return self.run.status

    async def call_seconds(self, before_call_seq: int) -> float:
        return float(sum(s for seq, s in self._held.durations.items() if seq < before_call_seq))

    async def _wait(self, rows: list[Any], deadline_s: float | None) -> bool:
        """Wait until every row is settled, a cancel, or the deadline; True when the deadline passed with a row still open."""
        async def settled() -> None:
            while not all(self._is_settled(r) for r in rows):
                waits = [asyncio.ensure_future(r.changed.wait()) for r in rows if not self._is_settled(r)]
                try:
                    await asyncio.wait(waits, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    for w in waits:
                        w.cancel()
                for r in rows:
                    r.changed.clear()
        tasks = [asyncio.ensure_future(settled()), asyncio.ensure_future(self._held.cancel.wait())]
        if deadline_s is not None:
            tasks.append(asyncio.ensure_future(self._sleep(deadline_s)))
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for t in tasks:
                t.cancel()
        self._cancelled()
        return not all(self._is_settled(r) for r in rows)

    @staticmethod
    def _is_settled(row: Any) -> bool:
        done = row.answer if isinstance(row, _QuestionRow) else row.decision
        return done is not None or row.cancelled

    async def _park(self) -> None:
        """Step 2: a non-gate attempt goes waiting_gate and releases its slot."""
        if self._holds_slot:
            self.substrate._attempts[self.substrate_ref].status = "waiting_gate"
            self._held.slot_log.append("release")

    async def _unpark(self) -> None:
        """Step 4: re-take the slot, then waiting_gate -> running."""
        if self._holds_slot:
            self._cancelled_after_wait()
            self._held.slot_log.append("take")
            self.substrate._attempts[self.substrate_ref].status = "running"

    def _cancelled_after_wait(self) -> None:
        if self._held.cancel.is_set():
            raise StepCancelled(self.substrate_ref)

    async def gate(self, request: GateRequest) -> GateDecision:
        await self._start()
        self._cancelled()
        row = self._held.gates.get(request.gate_id)
        if row is None:
            sha = digest(request.payload.model_dump(mode="json"))
            row = self._held.gates[request.gate_id] = _GateRow(request, sha)
            deadline = (None if request.timeout_s is None else datetime.now(UTC) + timedelta(seconds=request.timeout_s))
            self._event("gate.opened", {"gate_id": request.gate_id, "gate_kind": request.gate_kind,
                                        "revision": self.plan.revision, "owner_attempt": self.attempt, "payload_sha256": sha,
                                        "default_action": request.default_action, "deadline_at": deadline})
        elif row.request != request and row.sha != digest(request.payload.model_dump(mode="json")):
            raise ValueError(f"gate {request.gate_id} was opened with a different payload (GateDiverged)")
        if row.decision is not None:
            return row.decision
        await self._park()
        try:
            if await self._wait([row], request.timeout_s) and row.decision is None:
                self._expire(row)
        except StepCancelled:
            await self.cancel_gates("attempt cancelled")
            raise
        await self._unpark()
        return row.decision

    def _expire(self, row: _GateRow) -> None:
        request = row.request
        action = "reject" if request.gate_kind == "confirm_l4" else request.default_action
        option = None
        if action == "choose_default":
            action, option = "choose", self._default_options.get(request.gate_id)
            if option is None:
                raise ValueError(f"gate {request.gate_id}: choose_default needs default_options[gate_id]")
        row.decision = GateDecision(gate_id=request.gate_id, action=action, decided_by="timeout", payload_sha256=row.sha,
                                    option=option)
        self._event("gate.expired", {"gate_id": request.gate_id, "gate_kind": request.gate_kind, "action": action})
        self._event("gate.decided", {"gate_id": request.gate_id, "gate_kind": request.gate_kind, "action": action,
                                     "decided_by": "timeout", "payload_sha256": row.sha, "option": option})

    async def cancel_gates(self, reason: str) -> None:
        """What CancelAttempt does to the attempt's open rows (gates.cancel_owned)."""
        for gate_id, row in self._held.gates.items():
            if row.decision is None and not row.cancelled:
                row.cancelled = True
                self._event("gate.cancelled", {"gate_id": gate_id, "gate_kind": row.request.gate_kind, "reason": reason})
        for qid, row in self._held.questions.items():
            if row.answer is None and not row.cancelled:
                row.cancelled = True
                self._event("question.cancelled", {"question_id": qid, "batch_id": row.batch.batch_id, "reason": reason})

    async def questions(self, batch: QuestionBatch) -> tuple[QuestionAnswer, ...]:
        await self._start()
        self._cancelled()
        if not batch.items:
            raise ValueError("a batch has one item or more")
        deadline = datetime.now(UTC) + timedelta(seconds=batch.timeout_s)
        rows = []
        for item in batch.items:
            row = self._held.questions.get(item.question_id)
            if row is None:
                row = self._held.questions[item.question_id] = _QuestionRow(batch, item)
                self._event("question.asked", {"question_id": item.question_id, "batch_id": batch.batch_id,
                                               "owner_attempt": self.attempt, "default_option": item.default_option,
                                               "deadline_at": deadline})
            rows.append(row)
        if any(r.answer is None for r in rows):
            await self._park()
            try:
                if await self._wait(rows, batch.timeout_s):
                    for r in rows:      # questions.expire_due: only a question with a default is defaulted
                        if r.answer is None and r.item.default_option is not None:
                            r.answer = QuestionAnswer(r.item.question_id, "defaulted", r.item.default_option)
                            self._event("question.defaulted", {"question_id": r.item.question_id,
                                                               "batch_id": batch.batch_id, "option": r.item.default_option})
                    if any(r.answer is None for r in rows):      # no default: stays open, waiting for the owner
                        await self._wait(rows, None)
            except StepCancelled:
                await self.cancel_gates("attempt cancelled")
                raise
            await self._unpark()
        return tuple(r.answer for r in rows)

    async def external_write(self, write: ExternalWrite) -> Json:
        await self._start()
        self._cancelled()
        row = self._held.gates.get(write.gate_id)
        wanted: tuple[str, ...] = ("confirm_l4",) if write.side_effect == "L4" else ()
        if (row is None or row.decision is None or row.decision.action not in ("approve", "choose")
                or (wanted and row.request.gate_kind not in wanted)):
            raise ValueError(f"external write {write.call_key[:8]}: gate {write.gate_id} is not a decided approval "
                             "(outbox_l3_needs_gate)")
        body = write.payload
        if isinstance(body, dict):
            body = {name: value for name, value in body.items() if name != "call_id"}
        slots = self._writes.setdefault(json.dumps([write.kind, write.side_effect, body], sort_keys=True), [])
        if write.call_key not in slots:
            slots.append(write.call_key)
        identity = json.dumps([write.kind, write.side_effect, body, self.step_key, slots.index(write.call_key)], sort_keys=True)
        if identity in self._held.outbox:                   # M3b section 11.1's identity, as the reconciler's `_identity`
            return self._held.outbox[identity]
        self._held.effects.append(write)
        result = await self._effect(write) if self._effect is not None else {"written": True, "kind": write.kind}
        result = json.loads(json.dumps(result))
        self._held.outbox[identity] = result
        return result
