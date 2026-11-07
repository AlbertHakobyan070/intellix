"""Replay of a recorded run from its journal (docs/contracts/M3b.md §11.3; M3b-D34): `dsa replay <run> --audit`.

Contract:
- `ReplayContext` implements `StepContext` over a `Journal` and issues nothing. `durable_call` serves by `(revision, step,
  attempt, call_seq)` and the request sha256 of `jcs(scrub(request))`: a different hash is a `ReplayDivergence` that names the
  step and the call, and the thunk is never invoked. `gate` and `questions` return the recorded rows and never open or wait;
  `external_write` returns the slot's own outbox row, and a slot with no row raises `OutboxUnknown` when the write's identity
  (kind, level, step key, occurrence) shows an `unknown` row; `call_seconds` sums the recorded rows. `pause_quota`, `resume_quota`
  and `wait_run` are never reached by a replay and raise `ReplayDivergence` if they are.
- A call the journal has no row for is where the recorded attempt ended: when that attempt ended on a budget, the same
  `BudgetExceeded` is raised from its `budget.exhausted` event; otherwise it is a `ReplayDivergence`. No such call is issued.
- `replay_attempt` runs the program's `run_step` for one recorded attempt and compares its end (status, failure, outputs) with
  the record, as the driver would have ended it (any other exception is `failed`, `budget` for `BudgetExceeded`); every recorded
  call of the attempt must have been served, and a recorded output must be readable from the CAS. `replay_run` does it for every
  attempt that ended `succeeded`, `failed` or `cancelled` on a rejection; an attempt the driver only marked (memo hit, named
  degradation: no step ran) is listed, not replayed, and its outputs are checked; others (live, owner-cancelled) are counted as
  skipped. A report that replayed nothing is not ok. Nothing is written.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from ds_agents.artifacts.cas import BlobCorrupt
from ds_agents.engine.program import QuestionAnswer, StepResult
from ds_agents.engine.substrate import RecordedCallError, SubstrateError
from ds_agents.engine.substrate_reconciler import OutboxUnknown
from ds_agents.engines.ledger import BudgetExceeded
from ds_agents.events.models import AttemptError
from ds_agents.plan.canonical import jcs, substrate_ref
from ds_agents.redact import scrub

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from ds_agents.artifacts.cas import BlobStore
    from ds_agents.engine.journal import Journal
    from ds_agents.engine.program import (
        AttemptRow,
        ExternalWrite,
        GateRequest,
        QuestionBatch,
        RunProgram,
        RunSnapshot,
    )
    from ds_agents.engine.substrate import CallHooks, CallSpec
    from ds_agents.plan.ir import GateDecision, Json, PlanRevision, Step

__all__ = ["AttemptReport", "ReplayContext", "ReplayDivergence", "ReplayReport", "replay_attempt", "replay_run"]

REPLAYED = ("succeeded", "failed")
STOP_RULE_KINDS = ("tokens", "wall_s")      # ended by the runtime's own stop rule, not by a refused call
_UNREADABLE = (LookupError, BlobCorrupt, ValueError)


class ReplayDivergence(SubstrateError):
    """The replay of `step_id`'s attempt `attempt` asked for something the record does not hold: `call_seq` names the call
    (None for a gate, question or write slot, which `reason` names)."""

    def __init__(self, step_id: str, attempt: int, call_seq: int | None, reason: str) -> None:
        where = f"call {call_seq}" if call_seq is not None else "a non-call slot"
        super().__init__(f"replay diverged at step {step_id} attempt {attempt}, {where}: {reason}")
        self.step_id, self.attempt, self.call_seq, self.reason = step_id, attempt, call_seq, reason


class ReplayContext:
    def __init__(self, journal: Journal, attempt: AttemptRow, blobs: BlobStore) -> None:
        self.journal, self._row, self.blobs = journal, attempt, blobs
        # the run as the attempt saw it: a step that finished after this one started is not among its inputs
        self.run: RunSnapshot = replace(journal.run, attempts=tuple(
            a for a in journal.run.attempts
            if a.finished_at is not None and attempt.started_at is not None and a.finished_at <= attempt.started_at))
        self.plan: PlanRevision = journal.plans[attempt.revision]
        self.step: Step = next(s for s in self.plan.steps if s.id == attempt.step_id)
        self.attempt, self.step_key = attempt.attempt, attempt.step_key
        self.substrate_ref = substrate_ref(journal.run.run_id, attempt.revision, attempt.step_id, attempt.attempt)
        self.drive = "replay"
        self.ledger = None                  # the hooks that use it are never run by a replay
        self._writes: dict[str, list[str]] = {}
        self._own = (attempt.revision, attempt.step_id, attempt.attempt)
        self._last_seq = max((seq for (r, s, a, seq) in journal.calls if (r, s, a) == self._own), default=0)
        self.served: set[int] = set()       # the call_seqs of this attempt that were served from a row

    def _budget_stop(self) -> BudgetExceeded | None:
        """The stop the recorded attempt ended on, when a refused call (not the stop rule) ended it."""
        error = self._row.error
        if error is None or error.failure != "budget":
            return None
        held = self.journal.exhausted.get(self._own)
        if held is not None:
            kind, used, cap = held
            return None if kind in STOP_RULE_KINDS else BudgetExceeded(kind, cap, used, 0)
        # a T0 revision appends no budget.exhausted event: the failure class is all the record holds
        return BudgetExceeded("unrecorded", 0, 0, 0) if self.plan.reason == "intake" else None

    def _diverged(self, call_seq: int | None, reason: str) -> ReplayDivergence:
        return ReplayDivergence(self.step.id, self.attempt, call_seq, reason)

    async def durable_call(self, spec: CallSpec, thunk: Callable[[], Awaitable[Json]], *,
                           hooks: CallHooks | None = None) -> Json:
        row = self.journal.calls.get((spec.revision, spec.step_id, spec.attempt, spec.call_seq))
        if row is None:
            stop = self._budget_stop() if spec.call_seq > self._last_seq else None
            if stop is not None:
                raise stop
            raise self._diverged(spec.call_seq, "the journal has no row for this call, and the recorded attempt did not "
                                                "stop on a budget at it")
        requested = hashlib.sha256(jcs(scrub(spec.request))).hexdigest()
        if row.request_sha256 != requested:
            raise self._diverged(spec.call_seq, f"recorded request {row.request_sha256}, now {requested}")
        self.served.add(spec.call_seq)
        if row.status == "ok":
            try:
                return json.loads(await self.blobs.get_bytes(row.response_sha256))
            except _UNREADABLE as error:
                raise self._diverged(spec.call_seq, f"the recorded response {row.response_sha256} cannot be read: "
                                                    f"{type(error).__name__}") from error
        if row.status == "error":
            raise RecordedCallError(row.call_key, row.error)
        if row.status in ("issued", "retryable") and (stop := self._budget_stop()) is not None:
            raise stop                      # the re-issue was refused by the ledger and rolled back (the row stayed retryable)
        raise self._diverged(spec.call_seq, f"the recorded call is {row.status}, not final")

    async def gate(self, request: GateRequest) -> GateDecision:
        from ds_agents.engine.gates import payload_sha256

        row = self.journal.gates.get(request.gate_id)
        if row is None or row.decision is None:
            raise self._diverged(None, f"gate {request.gate_id} has no recorded decision")
        if payload_sha256(request.payload) != row.payload_sha256:
            raise self._diverged(None, f"gate {request.gate_id} was recorded with another payload")
        return row.decision

    async def questions(self, batch: QuestionBatch) -> tuple[QuestionAnswer, ...]:
        answers: list[QuestionAnswer] = []
        for item in batch.items:
            answer = self.journal.answers.get(item.question_id)
            if answer is None:
                raise self._diverged(None, f"question {item.question_id} has no recorded answer")
            answers.append(answer)
        return tuple(answers)

    async def external_write(self, write: ExternalWrite) -> Json:
        body = scrub(write.payload)
        if isinstance(body, dict):
            body = {name: value for name, value in body.items() if name != "call_id"}
        slots = self._writes.setdefault(jcs([write.kind, write.side_effect, body]), [])
        if write.call_key not in slots:
            slots.append(write.call_key)
        identity = {"write": body, "step_key": self.step_key, "occurrence": slots.index(write.call_key)}
        rows = self.journal.outbox_by_identity(write.kind, write.side_effect, identity)
        own = next((r for r in rows if r.dedupe_key == write.call_key), None)
        if own is not None and own.status == "done":
            return own.result
        blocked = own or next((r for r in rows if r.status == "unknown"), None)
        if blocked is not None and blocked.status == "unknown":
            raise OutboxUnknown(blocked.dedupe_key)
        raise self._diverged(None, f"external write {write.call_key[:12]} has no recorded outcome")

    async def call_seconds(self, before_call_seq: int) -> float:
        rev, step, attempt = self._row.revision, self.step.id, self.attempt
        return float(sum(row.seconds for (r, s, a, seq), row in self.journal.calls.items()
                         if (r, s, a) == (rev, step, attempt) and seq < before_call_seq and row.seconds is not None))

    async def pause_quota(self, detail: str) -> None:
        raise self._diverged(None, "a replay never pauses the run for quota")

    async def resume_quota(self) -> None:
        raise self._diverged(None, "a replay never resumes the run from quota")

    async def wait_run(self, timeout_s: float) -> str:
        raise self._diverged(None, "a replay never waits")


@dataclass(frozen=True)
class AttemptReport:
    revision: int
    step_id: str
    attempt: int
    ok: bool
    reason: str | None = None           # why not, naming the step and call when a call diverged
    replayed: bool = True               # False: marked by the driver, listed and its outputs checked, no step ran


@dataclass(frozen=True)
class ReplayReport:
    attempts: tuple[AttemptReport, ...]
    skipped: int = 0                    # attempts not replayed: live, skipped, or ended by the owner

    @property
    def ok(self) -> bool:
        """Something was replayed, and everything listed agrees (an audit that compared nothing is not a pass)."""
        return any(a.replayed for a in self.attempts) and all(a.ok for a in self.attempts)


def _compare(recorded: AttemptRow, result: StepResult) -> str | None:
    if recorded.status == "succeeded":
        if result.status != "succeeded":
            return f"recorded {recorded.status}, replayed {result.status}"
        if result.outputs != recorded.outputs:
            return (f"output digests differ: recorded {[o.sha256 for o in recorded.outputs]}, "
                    f"replayed {[o.sha256 for o in result.outputs]}")
        return None
    want = None if recorded.error is None else recorded.error.failure
    got = None if result.error is None else result.error.failure
    if result.status != recorded.status or got != want:
        return f"recorded {recorded.status} ({want}), replayed {result.status} ({got})"
    return None


async def _unreadable(attempt: AttemptRow, blobs: BlobStore) -> str | None:
    """The first recorded output whose bytes the CAS cannot give back (it verifies the hash)."""
    for o in attempt.outputs:
        try:
            await blobs.get_bytes(o.sha256)
        except _UNREADABLE as error:
            return f"recorded output {o.name} ({o.sha256}) cannot be read: {type(error).__name__}"
    return None


async def replay_attempt(program: RunProgram, journal: Journal, attempt: AttemptRow, blobs: BlobStore) -> AttemptReport:
    ctx = ReplayContext(journal, attempt, blobs)
    where = (attempt.revision, attempt.step_id, attempt.attempt)
    try:
        result = await program.run_step(ctx)
    except ReplayDivergence as divergence:
        return AttemptReport(*where, ok=False, reason=str(divergence))
    except Exception as exc:  # noqa: BLE001 - what the driver does with anything run_step lets escape
        failure = "budget" if isinstance(exc, BudgetExceeded) else "error"
        result = StepResult("failed", error=AttemptError(failure=failure, message=str(exc)[:500]))
    unserved = sorted(seq for (r, s, a, seq) in journal.calls if (r, s, a) == where and seq not in ctx.served)
    reason = (f"step {attempt.step_id} attempt {attempt.attempt}: recorded call(s) {unserved} were never served"
              if unserved else _compare(attempt, result))
    if reason is None and attempt.status == "succeeded":
        reason = await _unreadable(attempt, blobs)
    return AttemptReport(*where, ok=reason is None, reason=reason)


def _marked(a: AttemptRow) -> bool:
    """The driver wrote this row without running a step (memo hit, named degradation): one statement set both stamps."""
    return a.started_at is not None and a.started_at == a.finished_at


async def replay_run(program: RunProgram, journal: Journal, blobs: BlobStore) -> ReplayReport:
    reports: list[AttemptReport] = []
    skipped = 0
    for a in journal.run.attempts:
        where = (a.revision, a.step_id, a.attempt)
        if _marked(a):
            reason = await _unreadable(a, blobs)
            reports.append(AttemptReport(*where, ok=reason is None, reason=reason or "marked, not replayed", replayed=False))
        elif a.status in REPLAYED or (a.status == "cancelled" and a.error is not None and a.error.failure == "rejected"):
            reports.append(await replay_attempt(program, journal, a, blobs))
        else:
            skipped += 1
    return ReplayReport(tuple(reports), skipped)
