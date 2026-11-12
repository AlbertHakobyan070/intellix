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
- `replay_cells` (`dsa replay --audit --cells`, docs/contracts/M4b.md section 5.5, Revisions 6 and 7) re-executes each attempt's
  recorded `sandbox.exec` and `profiler.profile` cells on a kernel (`CellKernel`: the `SandboxClient` methods) and compares what
  comes back with the journal. It is read-only on the run (the journal, the CAS and the database are only read; no provider
  call, no outbox, no egress grant, no `DELETE`). Each journaled `kernel_seq` 0 call opens a fresh session under a fresh replay
  run id and `cell_id = sha256("replay:" + call_key)`, so no recorded `(session, cell_id)` key is ever sent. Every execute is
  checked against the journal (`kernel_seq`, `started`, the session answered): a mismatch is `replay_interrupted`, never an
  output mismatch, and the attempt restarts ONCE from its last journaled `kernel_seq` 0 call; a call with no `ExecuteResponse` is
  `not_sent`, and a later call whose `kernel_seq` then disagrees is `unreplayable` (no restart). A row that is not the shape the
  replay needs is `unreplayable`, naming the step, attempt and call, never an exception. Cell code and outputs are compared by
  digest and never put in a verdict: a mismatch names the field, both sha256 digests, both sizes and the first differing offset.
  Revision 23: a call journaled `oom` or `lost` is `not_sent` too (re-running it would end the kernel the replay shares with
  live runs); `not_sent` is not a failure; a report passes when no call fails and at least one was compared equal.
  M4a Revision 17: every execute sends the attempt's recorded show limits. Under `redacted` its `max_n` is read from the
  attempt's first recorded setup cell (`set_limits(..., max_n=N)`); an attempt with none (recorded before Revision 17) has
  every call `unreplayable`, never a guessed bound.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Protocol

from ds_agents.artifacts.cas import BlobCorrupt
from ds_agents.engine.program import QuestionAnswer, StepResult
from ds_agents.engine.substrate import RecordedCallError, SubstrateError
from ds_agents.engine.substrate_reconciler import OutboxUnknown
from ds_agents.engines.ledger import BudgetExceeded
from ds_agents.events.models import AttemptError
from ds_agents.ids import new_ulid
from ds_agents.plan.canonical import jcs, step_seed, substrate_ref
from ds_agents.policy.data_policy import show_limits
from ds_agents.redact import scrub
from ds_agents.sandboxd.contract import (
    CollectItem,
    ExecuteRequest,
    ExecuteResponse,
    KernelCreate,
    KernelState,
    SandboxClientError,
    ShowLimits,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Mapping, Sequence

    from psycopg import AsyncConnection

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

__all__ = ["AttemptReport", "CallVerdict", "CellKernel", "CellMeta", "CellsAttempt", "CellsReport", "ReplayContext",
           "ReplayDivergence", "ReplayReport", "load_cell_meta", "replay_attempt", "replay_cells", "replay_run"]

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


# --- `--cells`: re-execution of the recorded cells (M4b section 5.5) ----------------------------------------------------------

CELL_TOOLS = ("sandbox.exec", "profiler.profile")
FINAL = ("succeeded", "failed", "cancelled")
_BAD = (LookupError, BlobCorrupt, ValueError, TypeError, RecursionError, OSError)    # a row that is not the shape 5.5 expects
_OUT_DIR = re.compile(r"DSA_OUT = _DsaPath\('(/work/out/[^'\s]+)'\)")  # the setup cell's out_dir (kernel_agent/setup.py)
_MAX_N = re.compile(r"^dsa_kernel\.show\.set_limits\(.*, max_n=(\d+)\)$", re.M)   # the setup cell's limits (M4a Revision 17)
_META = ("SELECT j.call_key, j.name, e.inputs FROM core.journal j LEFT JOIN core.sandbox_executions e ON e.call_key = j.call_key "
         "WHERE j.run_id = %s AND j.name = ANY(%s)")
_PASSING = ("ok", "not_sent")


class CellKernel(Protocol):
    """The `SandboxClient` methods the replay uses (the tests' fake kernel implements the same four)."""

    async def create_kernel(self, request: KernelCreate) -> KernelState: ...
    async def get_kernel(self, kernel_id: str) -> KernelState: ...
    async def stage(self, project: str, inputs: list[str]) -> list[dict[str, Any]]: ...
    async def execute(self, kernel_id: str, request: ExecuteRequest, *,
                      read_timeout_s: float | None = None) -> ExecuteResponse: ...


@dataclass(frozen=True)
class CellMeta:
    """What the journal rows do not hold: a call's tool and its inputs from `core.sandbox_executions` (None: no such row)."""

    tool: str
    inputs: tuple[tuple[str, str], ...] | None
    malformed: bool = False       # the inputs column is not [[name, sha256], ...]: the call is `unreplayable`, not an exception


@dataclass(frozen=True)
class CallVerdict:
    call_seq: int
    call_key: str
    verdict: str        # ok | mismatch | replay_interrupted | unreplayable | not_sent | sandbox_error | not_replayed
    detail: str = ""    # names step, attempt and call; digests, sizes and offsets only, never a cell's code or output


@dataclass(frozen=True)
class CellsAttempt:
    revision: int
    step_id: str
    attempt: int
    calls: tuple[CallVerdict, ...]
    interrupted: tuple[int, ...] = ()     # call_seq of every interruption, including the one the restart repaired
    restarted: bool = False

    @property
    def ok(self) -> bool:
        """Every call re-executed to an equal result or was not sent (Revision 23: it may hold nothing comparable)."""
        return all(c.verdict in _PASSING for c in self.calls)


@dataclass(frozen=True)
class CellsReport:
    attempts: tuple[CellsAttempt, ...]
    skipped: int = 0                      # attempts with cells that were not final (live)

    @property
    def ok(self) -> bool:
        """No attempt fails, and at least one call of the report was re-executed and compared equal."""
        return all(a.ok for a in self.attempts) and any(c.verdict == "ok" for a in self.attempts for c in a.calls)


async def load_cell_meta(conn: AsyncConnection, run_id: str) -> dict[str, CellMeta]:
    """`call_key -> CellMeta` of the run's cell calls, in one read-only transaction on `conn` (not in autocommit)."""
    async with conn.transaction():
        await conn.execute("SET TRANSACTION READ ONLY")
        rows = await (await conn.execute(_META, (run_id, list(CELL_TOOLS)))).fetchall()
    return {key: _meta(tool, inputs) for key, tool, inputs in rows}


def _meta(tool: str, inputs: Any) -> CellMeta:
    if inputs is None:
        return CellMeta(tool, None)
    pairs = isinstance(inputs, list) and all(
        isinstance(p, list) and len(p) == 2 and all(isinstance(x, str) for x in p) for p in inputs)
    return CellMeta(tool, tuple((p[0], p[1]) for p in inputs) if pairs else None, malformed=not pairs)


@dataclass(frozen=True)
class _Cell:
    seq: int
    key: str
    code: str
    response: ExecuteResponse
    inputs: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class _Skip:
    verdict: str
    detail: str
    ran: bool = True                      # False: the call never reached a kernel, so the session's cell count is unaffected
    restart: bool = False                 # the skipped call itself started a session (journaled kernel_seq 0)


@dataclass
class _Session:
    run_id: str
    kernel_id: str | None = None
    sent: int = 0                         # executes this session has had: the kernel_seq its next execute answers
    gap: bool = False                     # a call of this session has no ExecuteResponse: whether its cell ran is unknown
    broken: int | None = None             # the call_seq after which the session no longer follows the journal
    ids: dict[str, str] = field(default_factory=dict)   # replay cell_id -> recorded call_key, for every call sent so far
    recorded_out: str | None = None
    replay_out: str | None = None


class _KernelNotReady(Exception):
    pass


async def _parse(blobs: BlobStore, meta: CellMeta, seq: int, row: Any) -> _Cell | _Skip:
    if row.status != "ok" or row.response_sha256 is None:
        return _Skip("not_sent", f"journaled {row.status} with no ExecuteResponse: not sent, whether its cell ran is unknown")
    try:
        body = json.loads(await blobs.get_bytes(row.response_sha256))
        if isinstance(body, dict) and isinstance(body.get("refused"), dict):     # runtime.journal_refusal's body: nothing ran
            return _Skip("not_sent", "the call was refused at runtime (journaled refusal): not sent, no cell ran", ran=False)
        data = body.get("data") if isinstance(body, dict) else None
        if not isinstance(data, dict):
            return _Skip("unreplayable", "its journaled body is not a tool body {text, data, ...}")
        raw = data.get("response")
        if raw is None:
            return _Skip("not_sent", "the journaled body holds no ExecuteResponse (a refused body): not sent")
        if not isinstance(raw, dict):
            return _Skip("unreplayable", "its journaled ExecuteResponse is not an object")
        response = ExecuteResponse.model_validate(raw)
        if meta.tool == "profiler.profile":
            code = data.get("code")                       # a profiler call's cell is its body's data.code (section 7)
        else:
            req = json.loads(await blobs.get_bytes(row.request_sha256))
            args = req.get("args") if isinstance(req, dict) else None
            code = args.get("code") if isinstance(args, dict) else None
        if not isinstance(code, str) or not code:
            return _Skip("unreplayable", "the journal holds no cell code for this call")
    except _BAD as error:
        return _Skip("unreplayable", f"its journal row cannot be read ({type(error).__name__})")
    if response.status in ("oom", "lost"):                # Revision 23: its cell ended or lost the kernel it ran on
        return _Skip("not_sent", f"journaled status {response.status}: not re-executed, it would end the kernel the replay "
                                 "shares with the project's live runs", restart=response.kernel_seq == 0)
    if response.kernel_seq is None:
        return _Skip("unreplayable", "its journaled kernel_seq is null, so no replay can be checked against it")
    if meta.malformed:
        return _Skip("unreplayable", "its core.sandbox_executions.inputs is not [[name, sha256], ...]")
    if meta.inputs is None:
        return _Skip("unreplayable", "it has no core.sandbox_executions row, so its inputs are unknown")
    return _Cell(seq, row.call_key, code, response, meta.inputs)


def _view(r: ExecuteResponse) -> dict[str, Any]:
    """What 5.5 compares. The setup cell is not in it: it spells the out_dir in pieces, and sandboxd itself checks it against the
    setup it computes from the request (M4a section 3.4), which carries the same seed, inputs and show limits."""
    return {"status": r.status, "outputs": list(r.outputs), "error": r.error, "execution_count": r.execution_count,
            "collected": [i.model_dump(mode="json") for i in r.collected]}


def _out_dir(setup: str | None) -> str | None:
    match = _OUT_DIR.search(setup or "")
    return match.group(1) if match else None


def _differences(recorded: ExecuteResponse, replayed: ExecuteResponse, sess: _Session) -> str | None:
    """Field by field: sha256 of each side's canonical text, sizes and the first differing offset, after the replay's `out_dir`
    is replaced by the recorded one and then the replay `cell_id` by the recorded `call_key` (section 5.5). No value is shown."""
    want, got = _view(recorded), _view(replayed)
    parts = []
    for name, value in want.items():
        a, b = jcs(value).decode(), jcs(got[name]).decode()
        if sess.replay_out and sess.recorded_out:
            b = b.replace(sess.replay_out, sess.recorded_out)
        for cell_id, key in sess.ids.items():
            b = b.replace(cell_id, key)
        if a != b:
            at = next((i for i, (x, y) in enumerate(zip(a, b, strict=False)) if x != y), min(len(a), len(b)))
            parts.append(f"{name}: recorded sha256 {hashlib.sha256(a.encode()).hexdigest()} ({len(a)} chars), replayed sha256 "
                         f"{hashlib.sha256(b.encode()).hexdigest()} ({len(b)} chars), first difference at {at}")
    return "; ".join(parts) or None


async def _open(client: CellKernel, project: str, cell: _Cell, sleep: Callable[[float], Awaitable[Any]], wait_s: float) -> str:
    """A create (idempotent: it may reach the project's live kernel) with the journaled profile and the pinned image."""
    from ds_agents.tools.sandbox_tools import IMAGE

    state = await client.create_kernel(KernelCreate(project=project, language="py", image=IMAGE,  # type: ignore[arg-type]
                                                    image_digest=cell.response.image_digest, profile=cell.response.profile))
    waited = 0.0
    while state.state in ("queued", "starting"):
        if waited >= wait_s:
            raise _KernelNotReady(f"the kernel is still {state.state} after {int(waited)} s")
        await sleep(2.0)
        waited += 2.0
        state = await client.get_kernel(state.kernel_id)
    if state.state not in ("ready", "busy"):
        raise _KernelNotReady(f"the kernel is {state.state}")
    return state.kernel_id


@dataclass(frozen=True)
class _Ctx:
    journal: Journal
    blobs: BlobStore
    client: CellKernel
    new_run_id: Callable[[], str]
    sleep: Callable[[float], Awaitable[Any]]
    wait_s: float


def _restart_point(parsed: Sequence[_Cell | _Skip], upto: int) -> int | None:
    """The index of the last journaled kernel_seq 0 call at or before `upto`."""
    return next((k for k in range(upto, -1, -1)
                 if isinstance(parsed[k], _Cell) and parsed[k].response.kernel_seq == 0), None)  # type: ignore[union-attr]


async def _attempt(ctx: _Ctx, a: AttemptRow, items: Sequence[tuple[int, Any]], meta: Mapping[str, CellMeta]) -> CellsAttempt:
    from ds_agents.tools.sandbox_tools import COLLECT_ASK_BYTES

    run, step, n = ctx.journal.run, a.step_id, a.attempt
    plan = ctx.journal.plans.get(a.revision)
    policy = run.data_policy
    parsed = [await _parse(ctx.blobs, meta[row.call_key], seq, row) for seq, row in items]
    show: ShowLimits | None = show_limits(policy, max_n=None) if policy != "redacted" else None
    if show is None:
        found = next((m for c in parsed if isinstance(c, _Cell) and (m := _MAX_N.search(c.response.setup_code or ""))), None)
        show = show_limits(policy, max_n=int(found.group(1))) if found is not None else None
    out: list[CallVerdict | None] = [None] * len(items)
    sess: _Session | None = None
    restarted, interrupted, i = False, [], 0
    while i < len(items):
        seq, key = items[i][0], items[i][1].call_key
        p = parsed[i]

        def put(verdict: str, detail: str = "", at: int = i, seq: int = seq, key: str = key) -> None:
            out[at] = CallVerdict(seq, key, verdict, f"step {step} attempt {n} call {seq}: {detail}")
        if isinstance(p, _Skip):
            put(p.verdict, p.detail)
            if p.restart:                 # the calls after it ran in the session it started: only a kernel_seq 0 call reopens
                sess = None
            if sess is not None and p.ran:
                sess.gap = True
            i += 1
            continue
        want = p.response.kernel_seq
        if want == 0:
            sess = _Session(ctx.new_run_id())
        elif sess is None:
            put("unreplayable", f"journaled kernel_seq {want} and no kernel_seq 0 call opens its session")
            i += 1
            continue
        if sess.broken is not None:
            put("unreplayable", f"the replay session no longer follows the journal since call {sess.broken}")
            i += 1
            continue
        if sess.gap and want != sess.sent:
            put("unreplayable", f"journaled kernel_seq {want} but the replay session has run {sess.sent} cell(s): an earlier "
                                "call has no ExecuteResponse, so it was not sent and the kernels disagree")
            sess.broken = seq
            i += 1
            continue
        if show is None:
            put("unreplayable", "no recorded setup cell of this attempt carries max_n (recorded before M4a Revision 17)")
            i += 1
            continue
        try:
            if plan is None:
                raise LookupError(f"plan revision {a.revision}")
            request = ExecuteRequest(
                session=f"{sess.run_id}:{step}:{n}", cell_id=hashlib.sha256(("replay:" + key).encode()).hexdigest(), code=p.code,
                timeout_s=p.response.timeout_s_used, seed=step_seed(plan.pins.seed_root, step), inputs=p.inputs,
                mask_pii=policy != "local_only", show=show, run_id=sess.run_id, step_id=step, attempt=n,
                collect=tuple(CollectItem(path=c.path, max_bytes=COLLECT_ASK_BYTES) for c in p.response.collected))
        except _BAD as error:
            put("unreplayable", f"the cell cannot be sent ({type(error).__name__})")
            sess.broken = seq
            i += 1
            continue
        try:
            if sess.kernel_id is None:
                sess.kernel_id = await _open(ctx.client, run.project_id, p, ctx.sleep, ctx.wait_s)
            await ctx.client.stage(run.project_id, [sha for _, sha in p.inputs])
            r = await ctx.client.execute(sess.kernel_id, request)
        except (SandboxClientError, _KernelNotReady) as error:
            put("sandbox_error", str(error))
            break
        sess.sent += 1
        sess.ids[request.cell_id] = key
        started = r.setup_code is not None
        if r.session != request.session or r.kernel_seq != want or started != (want == 0):
            interrupted.append(seq)
            seen = f"journaled kernel_seq {want}, the replay's execute answered kernel_seq {r.kernel_seq} (started {started})"
            last = _restart_point(parsed, i)
            if restarted or last is None:
                put("replay_interrupted",
                    seen + ("; the one restart was spent" if restarted else "; no kernel_seq 0 call to restart from"))
                break
            restarted, sess, i = True, None, last              # ONCE: a busy live run could interrupt the replay forever
            for k in range(last, len(out)):
                out[k] = None
            continue
        if sess.sent == 1:
            sess.recorded_out, sess.replay_out = _out_dir(p.response.setup_code), _out_dir(r.setup_code)
        try:
            diff = _differences(p.response, r, sess)
        except _BAD as error:
            put("unreplayable", f"the outputs cannot be canonicalised ({type(error).__name__})")
            i += 1
            continue
        put("ok") if diff is None else put("mismatch", diff)
        i += 1
    done = tuple(v or CallVerdict(items[k][0], items[k][1].call_key, "not_replayed",
                                  f"step {step} attempt {n} call {items[k][0]}: the replay of this attempt ended earlier")
                 for k, v in enumerate(out))
    return CellsAttempt(a.revision, step, n, done, tuple(interrupted), restarted)


async def replay_cells(journal: Journal, blobs: BlobStore, meta: Mapping[str, CellMeta], client: CellKernel, *,
                       new_run_id: Callable[[], str] | None = None, sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
                       ready_wait_s: float = 120.0) -> CellsReport:
    """Re-execute every final attempt's recorded cells (`meta` names them) on `client` and compare (module docstring)."""
    ms = int(journal.run.now.timestamp() * 1000)               # the database clock's, not this process's
    ctx = _Ctx(journal, blobs, client, new_run_id or (lambda: "run_" + new_ulid(ms)), sleep, ready_wait_s)
    attempts: list[CellsAttempt] = []
    skipped = 0
    for a in journal.run.attempts:
        items = sorted(((seq, row) for (rev, step, att, seq), row in journal.calls.items()
                        if (rev, step, att) == (a.revision, a.step_id, a.attempt) and row.call_key in meta), key=lambda t: t[0])
        if not items:
            continue
        if a.status not in FINAL:
            skipped += 1
            continue
        attempts.append(await _attempt(ctx, a, items, meta))
    return CellsReport(tuple(attempts), skipped)
