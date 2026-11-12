"""Reconciler kernel (ADR-0001 plan A): the pure `schedule()`, one `Driver` per leased run, one `Worker` per process.

`proto_langgraph`'s lease, fence and journal without LangGraph, plus ADR-0001 items 1-10:
* the driver loop is `rows -> schedule(plan, rows) -> start step tasks`; any step completion, gate decision, replan or
  cancel wakes it. There is no superstep: a dependent starts as soon as its inputs exist (c1) and a gate is a task
  waiting on a row, blocking only its branch (c2) (item 3);
* every write is one fenced transaction of the `Store` (store.PgStore; an in-memory store in the hermetic tests): it
  begins with the epoch check and raises `Fenced` plus a `run.fenced` event on a foreign epoch (item 2), and checks the
  run's cancel and the attempt's revision (item 8);
* `durable_call` in three phases (item 4): fenced lookup (`ok` -> the recorded response, never re-issued or re-charged)
  or `issued`; the call outside any transaction; fenced `ok` + response + ledger charge in one commit. The store emits
  `call.reissued_uncommitted` (with the prior epoch) when it hands out an `issued` row again;
* a gate is a row with a database-clock `deadline_at` (item 5); the outbox claims `pending -> in_flight` with its dedupe
  key in one fenced transaction, and an interrupted `in_flight` becomes `unknown`, never retried (item 6);
* the `Worker` holds the lease connection: a session advisory lock per run then a `driver_epoch` bump (item 1), global
  resource-class slots (item 9), a liveness probe; drive spans log `worker@host:pid:epoch` (item 10). On a lost lease it
  cancels every in-flight task, retries the probe twice, then exits 70.
Kill points are the harness's (contract §5.2); `point` and `die` are injectable so the hermetic tests run workers in-process.
"""
from __future__ import annotations

import asyncio
import os
import socket
import sys
import traceback
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any, Protocol

from harness import kill
from harness.digest import canonical, sha256_hex
from harness.fakes import FakeDriver, artifact_bytes, call_key
from harness.plan import CallSpec, Plan, StepSpec

SLOTS = {"interactive": 1, "batch": 3, "gpu": 1, "argus": 1}   # item 9: capacity per class, global across workers
USD = {"llm": Decimal("0.010000"), "tool": Decimal("0.001000")}  # ledger charge of one completed call
SLOT_POLL_S = 0.25
GATE_RECHECK_S = 5.0   # a gate wait re-reads the database clock at least this often, so a clock step is never missed long
EXIT_LEASE_LOST = 70


class Fenced(RuntimeError):
    """Another driver claimed a newer driver_epoch for the run: this one must change nothing more (item 2)."""

    def __init__(self, msg: str, current: int | None = None):
        super().__init__(msg)
        self.current = current


class Cancelled(RuntimeError):
    """The run was cancelled; raised at a call boundary or a fenced write (item 8)."""


class Superseded(RuntimeError):
    """A replan moved the step to a newer revision: this attempt stops without writing."""


class LeaseLost(RuntimeError):
    """A statement on the lease connection failed (probe, run lock or slot): the session's locks may be gone (item 1)."""


@dataclass(frozen=True)
class DriveId:
    run_id: str
    epoch: int
    ident: str                 # worker@host:pid:epoch (item 10)


@dataclass(frozen=True)
class StepRow:
    revision: int              # the revision whose attempt must produce this step
    attempt: int
    status: str                # pending | running | done | rejected | failed
    sha: str | None = None     # artifact sha256, gate digest or effect digest once done


@dataclass(frozen=True)
class RunView:
    plan: Plan
    revision: int
    status: str                # running | succeeded | failed | cancelled
    driver_epoch: int
    steps: dict[str, StepRow]


@dataclass(frozen=True)
class Claim:
    epoch: int
    ident: str
    previous: str | None       # drive identity of the epoch this claim supersedes


@dataclass(frozen=True)
class GateState:
    deadline_at: datetime      # database clock
    announced: bool            # gate_waiting recorded
    expired: bool              # deadline_at <= database clock
    decision: str | None       # the owner's decision for this gate revision, if made before the deadline


@dataclass(frozen=True)
class Start:
    step_id: str
    revision: int
    attempt: int


@dataclass(frozen=True)
class Actions:
    start: tuple[Start, ...] = ()
    terminal: str | None = None   # succeeded | cancelled (a rejected gate blocks the rest) | failed


class Store(Protocol):
    """Worker side of the durable state. Every method that writes is one transaction beginning with the fence. `listen`
    calls on_notify('*') as soon as LISTEN is up: a Worker claims nothing before its first notification."""

    def now(self) -> datetime: ...
    def running_runs(self) -> list[str]: ...
    def claim(self, run_id: str, who: str) -> Claim | None: ...
    def load(self, run_id: str) -> RunView: ...
    def begin_step(self, d: DriveId, step_id: str, revision: int, attempt: int, needs: list[str]) -> tuple[bool, dict]: ...
    def call_begin(self, d: DriveId, step_id: str, revision: int, key: str, digest: str) -> dict | None: ...
    def call_commit(self, d: DriveId, step_id: str, revision: int, key: str, digest: str, response: dict,
                    usd: Decimal) -> None: ...
    def finish_step(self, d: DriveId, step_id: str, revision: int, attempt: int, data: bytes) -> str: ...
    def gate_open(self, d: DriveId, step_id: str, revision: int, timeout_s: int) -> GateState: ...
    def gate_announced(self, d: DriveId, step_id: str, revision: int) -> None: ...
    def gate_state(self, d: DriveId, step_id: str, revision: int) -> GateState: ...
    def gate_resolve(self, d: DriveId, step_id: str, revision: int, decision: str, reason: str) -> None: ...
    def outbox_claim(self, d: DriveId, step_id: str, revision: int, key: str) -> str: ...
    def outbox_done(self, d: DriveId, step_id: str, revision: int, key: str) -> None: ...
    def step_done(self, d: DriveId, step_id: str, revision: int, sha: str) -> None: ...
    def step_fail(self, d: DriveId, step_id: str, revision: int, reason: str) -> None: ...
    def finish(self, d: DriveId, status: str, revision: int) -> None: ...
    def event(self, run_id: str, kind: str, actor: str, detail: dict) -> None: ...
    async def listen(self, on_notify: Callable[[str], None]) -> None: ...


def resource_class(step: StepSpec) -> str | None:
    """Gates hold no slot; a step with an external call uses `argus` (concurrency 1), everything else `batch`."""
    if step.gate:
        return None
    return "argus" if any(c.external for c in step.calls) else "batch"


def call_digest(inputs: dict[str, str], call: CallSpec) -> str:
    """Journal key next to call_key: a changed input artifact or call spec is a different call."""
    return sha256_hex(canonical({"inputs": inputs, "call": call.model_dump(mode="json")}))


def gate_digest(step_id: str, decision: str) -> str:
    """What dependents list for a gate under `inputs` (contract §4)."""
    return sha256_hex(canonical({"step": step_id, "decision": decision}))


def effect_digest(effect_key: str) -> str:
    return sha256_hex(canonical({"effect": effect_key}))


def affected(old: Plan, new: Plan) -> list[str]:
    """Steps whose spec changed in `new`, plus everything downstream of them (plan order)."""
    prev = {s.id: s for s in old.steps}
    hit = {s.id for s in new.steps if prev.get(s.id) != s}
    grew = True
    while grew:  # to a fixpoint: Plan rejects cycles but not steps listed before their needs
        grew = False
        for s in new.steps:
            if s.id not in hit and hit & set(s.needs):
                hit.add(s.id)
                grew = True
    return [s.id for s in new.steps if s.id in hit]


def schedule(plan: Plan, steps: dict[str, StepRow], running: set[str]) -> Actions:
    """Pure: which steps to start now, or the terminal status. `running`: steps with a live local task, of any revision.

    A step starts when it is not done, rejected, failed or behind one of those, all its needs are done and no local task
    runs it (an attempt a replan superseded first stops at its next call boundary). A `running` row without a local task
    is a crashed driver's attempt: it is resumed."""
    status = {sid: row.status for sid, row in steps.items()}
    blocked: set[str] = set()
    for s in plan.steps:
        if status[s.id] in ("rejected", "failed") or blocked & set(s.needs):
            blocked.add(s.id)
    if all(status[s.id] == "done" for s in plan.steps):
        return Actions(terminal="succeeded")
    start = tuple(Start(s.id, steps[s.id].revision, steps[s.id].attempt) for s in plan.steps
                  if status[s.id] in ("pending", "running") and s.id not in blocked and s.id not in running
                  and all(status[n] == "done" for n in s.needs))
    if not start and not running:
        if "failed" in status.values():
            return Actions(terminal="failed")
        return Actions(terminal="cancelled")   # only rejected gates and their dependents are left
    return Actions(start=start)


class _Call(FakeDriver):
    """The harness FakeDriver for one step, firing `call.issued` once the issue is recorded (before the latency)."""

    def __init__(self, spec: StepSpec, rec: Any, ident: str, scale: float, point: Callable[[str], None]):
        one = Plan(plan_id=spec.id, gate_timeout_s=0, steps=[spec.model_copy(update={"needs": []})])
        super().__init__(one, rec, worker_id=ident, time_scale=scale)
        self._point = point

    def _issue(self, run_id: str, step_id: str, seq: int, input_digests: dict[str, str]) -> tuple[float, dict]:
        out = super()._issue(run_id, step_id, seq, input_digests)
        self._point("call.issued")
        return out


def _reraise(t: asyncio.Task) -> None:
    """A finished step task: Fenced and LeaseLost end the drive; Superseded and Cancelled are handled by re-reading."""
    if not t.cancelled() and (e := t.exception()) is not None and not isinstance(e, Superseded | Cancelled):
        raise e


class Driver:
    """One asyncio loop driving one run for one epoch (item 3)."""

    def __init__(self, worker: Worker, d: DriveId):
        self.w, self.d, self.store, self.rec = worker, d, worker.store, worker.rec
        self.wake = asyncio.Event()
        self.view: RunView | None = None   # the rows as last read
        self._watchers: set[asyncio.Event] = set()

    def check(self, step_id: str, revision: int) -> None:
        """Boundary check from the rows as last read, for waits that hold no transaction (a slot)."""
        if self.view is not None and self.view.status != "running":
            raise Cancelled(f"{self.d.run_id} is {self.view.status}")
        if self.view is not None and (row := self.view.steps.get(step_id)) is not None and row.revision != revision:
            raise Superseded(f"{self.d.run_id}/{step_id}: revision {revision} superseded by {row.revision}")

    def poke(self) -> None:
        """A NOTIFY for this run (decision, replan, cancel): re-read the rows. Nothing notifies a clock change; gate waits
        re-read the database clock every GATE_RECHECK_S instead."""
        self.wake.set()
        for e in self._watchers:
            e.set()

    async def wait_until(self, until: datetime) -> None:
        """Until poked or until `until` passes on the database clock; the caller re-reads the rows either way."""
        e = asyncio.Event()
        self._watchers.add(e)
        waiter = asyncio.ensure_future(e.wait())
        try:
            await asyncio.wait({waiter}, timeout=min(GATE_RECHECK_S, max(0.0, (until - self.store.now()).total_seconds())))
        finally:
            waiter.cancel()
            self._watchers.discard(e)

    async def run(self) -> None:
        """Drive until the run is terminal or cancelled; raises Fenced once another epoch owns it.

        A cancel or a replan never interrupts a call in the air: the attempt stops at its next boundary (item 8), so the
        call is recorded and charged. Only a lost lease (Worker._recover) or Fenced cancels tasks outright (item 1)."""
        tasks: dict[str, asyncio.Task] = {}
        revision = None
        try:
            while True:
                self.wake.clear()
                for sid, t in list(tasks.items()):   # first: a task's own Fenced or LeaseLost ends the drive
                    if t.done():
                        del tasks[sid]
                        _reraise(t)
                view = self.view = self.store.load(self.d.run_id)
                if view.driver_epoch != self.d.epoch:
                    self.store.event(self.d.run_id, "run.fenced", self.d.ident,
                                     {"op": "load", "ours": self.d.epoch, "current": view.driver_epoch})
                    raise Fenced(f"{self.d.run_id}: driver_epoch {view.driver_epoch} != ours {self.d.epoch}",
                                 view.driver_epoch)
                if revision is not None and view.revision != revision:
                    self.w.point("replan.committed")
                revision = view.revision
                if view.status != "running":
                    if not tasks:
                        return
                    await self.wake.wait()   # the attempts still running stop at their next boundary
                    continue
                acts = schedule(view.plan, view.steps, set(tasks))
                if acts.terminal:
                    try:
                        self.store.finish(self.d, acts.terminal, view.revision)
                        return
                    except (Superseded, Cancelled):   # a replan or a cancel committed after our load: re-read
                        continue
                for st in acts.start:
                    t = tasks[st.step_id] = asyncio.create_task(self._step(view.plan.step(st.step_id), st,
                                                                           view.plan.gate_timeout_s))
                    t.add_done_callback(lambda _: self.wake.set())
                await self.wake.wait()
        finally:
            for t in tasks.values():
                t.cancel()
            await asyncio.gather(*tasks.values(), return_exceptions=True)

    async def _step(self, spec: StepSpec, st: Start, gate_timeout_s: int) -> None:
        cls = resource_class(spec)
        slot = await self.w.slots.acquire(cls, self, spec.id, st.revision) if cls else None
        try:
            if spec.gate:
                await self._gate(spec, st, gate_timeout_s)
            elif spec.effect:
                await self._effect(spec, st)
            else:
                await self._calls(spec, st)
        except (Fenced, Cancelled, Superseded, LeaseLost):
            raise
        except Exception as e:  # recorded as a failed step (step.failed, then the run fails), never retried silently
            traceback.print_exc()
            self.store.step_fail(self.d, spec.id, st.revision, f"{type(e).__name__}: {e}")
        finally:
            if slot is not None:
                self.w.slots.release(cls, slot)

    def _started(self, spec: StepSpec, st: Start, needs: list[str]) -> dict[str, str]:
        started, inputs = self.store.begin_step(self.d, spec.id, st.revision, st.attempt, needs)
        if started:  # a re-driven attempt (crash recovery) is not started again
            self.rec.step_event(self.d.run_id, spec.id, st.attempt, "started", self.d.ident)
            self.w.point("step.started")
        return inputs

    def _finished(self, spec: StepSpec, st: Start) -> None:
        self.rec.step_event(self.d.run_id, spec.id, st.attempt, "finished", self.d.ident)
        self.w.point("step.finished")

    async def _calls(self, spec: StepSpec, st: Start) -> None:
        d, run_id = self.d, self.d.run_id
        inputs = self._started(spec, st, list(spec.needs))
        driver = _Call(spec, self.rec, d.ident, self.w.scale, self.w.point)
        responses = []
        for seq, call in enumerate(spec.calls, 1):
            key, digest = call_key(run_id, spec.id, seq), call_digest(inputs, call)
            resp = self.store.call_begin(d, spec.id, st.revision, key, digest)      # (a) fenced
            if resp is None:
                resp = await driver.acall(run_id, spec.id, seq, input_digests=inputs)  # (b) outside any transaction
                self.w.point("call.returned")
                self.store.call_commit(d, spec.id, st.revision, key, digest, resp, USD[call.kind])  # (c) fenced
                self.w.point("call.committed")
                self.w.point("call.charged")   # the charge commits with the `ok` row
            responses.append(resp)
        self.store.finish_step(d, spec.id, st.revision, st.attempt, artifact_bytes(spec.id, inputs, responses))
        self._finished(spec, st)

    async def _gate(self, spec: StepSpec, st: Start, timeout_s: int) -> None:
        d = self.d
        g = self.store.gate_open(d, spec.id, st.revision, timeout_s)
        if not g.announced:  # a re-driven gate keeps its row and deadline and is not announced twice
            self.rec.step_event(d.run_id, spec.id, st.attempt, "gate_waiting", d.ident)
            self.store.gate_announced(d, spec.id, st.revision)
            self.w.point("gate.waiting")
        while not (g := self.store.gate_state(d, spec.id, st.revision)).decision and not g.expired:
            await self.wait_until(g.deadline_at)
        decision, reason = (g.decision, "owner") if g.decision else (spec.gate.default_on_timeout, "timeout")
        self.store.gate_resolve(d, spec.id, st.revision, decision, reason)
        self.rec.step_event(d.run_id, spec.id, st.attempt, "gate_resolved", d.ident)

    async def _effect(self, spec: StepSpec, st: Start) -> None:
        d = self.d
        key = spec.effect.effect_key.format(run_id=d.run_id)
        self._started(spec, st, [])
        self.w.point("effect.before")
        state = self.store.outbox_claim(d, spec.id, st.revision, key)
        if state == "claimed":
            self.rec.effect(d.run_id, key, d.ident)      # the external write (its own connection, outside our state)
            self.store.outbox_done(d, spec.id, st.revision, key)
        elif state == "done":                            # applied by an earlier revision of this step: never again
            self.store.step_done(d, spec.id, st.revision, effect_digest(key))
        else:                                            # unknown: interrupted in flight earlier; the owner must look
            self.store.step_fail(d, spec.id, st.revision, f"outbox {key} is {state}; it is never retried")
            return
        self.w.point("effect.after")
        self._finished(spec, st)


class Slots:
    """Resource-class slots (item 9): slot n < capacity of class c is a session advisory lock on the lease connection,
    held for the step's lifetime, global across workers and released by the server when the worker dies."""

    def __init__(self, lease: Any, worker: Worker):
        self.lease, self.w = lease, worker
        self.mine: set[tuple[str, int]] = set()   # session advisory locks are re-entrant: track our own

    async def acquire(self, cls: str, drv: Driver, step_id: str, revision: int) -> int:
        queued = False
        while True:
            drv.check(step_id, revision)   # a cancelled run or a replanned step stops waiting
            for n in range(SLOTS[cls]):
                if (cls, n) not in self.mine and self.lease.try_slot(cls, n):
                    self.mine.add((cls, n))
                    return n
            if not queued:  # named, once per wait
                drv.store.event(drv.d.run_id, "step.queued", drv.d.ident, {"step": step_id, "class": cls})
                queued = True
            await asyncio.sleep(SLOT_POLL_S)

    def release(self, cls: str, n: int) -> None:
        self.mine.discard((cls, n))
        try:
            self.lease.release_slot(cls, n)
        except LeaseLost as e:  # the server released it with the session; recovery handles the lost lease
            self.w.lost(f"slot release: {e}")


class Worker:
    """One worker process: once its LISTEN is up, claims running runs (lease + epoch), drives each with a `Driver`,
    probes the lease."""

    def __init__(self, store: Store, lease: Any, rec: Any, worker_id: str, *, scale: float,
                 point: Callable[[str], None] = kill.point, die: Callable[[int], Any] = os._exit,
                 poll_s: float = 0.2, probe_s: float = 5.0, retry_s: float = 1.0):
        self.store, self.lease, self.rec, self.scale = store, lease, rec, scale
        self.point, self.die = point, die
        self.poll_s, self.probe_s, self.retry_s = poll_s, probe_s, retry_s
        self.who = f"{worker_id}@{socket.gethostname()}:{os.getpid()}"
        self.slots = Slots(lease, self)
        self.drivers: dict[str, Driver] = {}
        self.tasks: dict[str, asyncio.Task] = {}
        self.held: set[str] = set()   # runs whose advisory lock this session holds

    def _log(self, msg: str) -> None:
        print(f"{self.who}: {msg}", file=sys.stderr, flush=True)

    def lost(self, why: str) -> None:
        """Any failed statement on the lease connection."""
        if not self._lost.is_set():
            self._log(f"lease connection failed ({why})")
        self._lost.set()
        self._kick.set()

    def _notified(self, payload: str) -> None:
        """NOTIFY on the reconciler channel: a run id, or '*' for every run (the listener (re)started, so notifications
        may have been missed; the hermetic fake also sends it when a test jumps the clock)."""
        self._listening = True   # any notification means LISTEN is up: from now on _claim may claim
        for run_id, drv in list(self.drivers.items()):
            if payload in ("*", run_id):
                drv.poke()
        self._kick.set()

    async def run(self) -> None:
        self._lost, self._kick, self._listening = asyncio.Event(), asyncio.Event(), False
        helpers = [asyncio.create_task(self.store.listen(self._notified), name="listener"),
                   asyncio.create_task(self._probe(), name="probe")]
        while True:
            if self._lost.is_set():
                await self._recover()
            self._reap()
            self._claim()
            kick = asyncio.ensure_future(self._kick.wait())
            await asyncio.wait({kick, *helpers}, timeout=self.poll_s, return_when=asyncio.FIRST_COMPLETED)
            kick.cancel()
            self._kick.clear()
            for h in helpers:
                if h.done():  # the listener connection failed: notifications are lost, so stop like a lost lease
                    self._log(f"{h.get_name()} ended: {h.exception() if not h.cancelled() else 'cancelled'!r}")
                    self.die(EXIT_LEASE_LOST)

    async def _probe(self) -> None:
        while True:
            await asyncio.sleep(self.probe_s)
            if not self._lost.is_set():
                try:
                    self.lease.probe()
                except LeaseLost as e:
                    self.lost(f"probe: {e}")

    async def _recover(self) -> None:
        """Item 1: cancel every in-flight task of the runs held, retry the probe twice, then exit."""
        for t in self.tasks.values():
            t.cancel()
        await asyncio.gather(*self.tasks.values(), return_exceptions=True)
        self.tasks.clear()
        self.drivers.clear()
        for attempt in (1, 2):
            await asyncio.sleep(self.retry_s)
            try:
                self.lease.probe()
            except LeaseLost as e:
                self._log(f"probe retry {attempt} failed ({e})")
                continue
            self._log("probe retry succeeded: the session and its locks are intact, re-driving from rows")
            self._lost.clear()
            return
        self._log(f"lease lost, exiting {EXIT_LEASE_LOST}")
        self.die(EXIT_LEASE_LOST)

    def _reap(self) -> None:
        for run_id, t in list(self.tasks.items()):
            if t.done():
                del self.tasks[run_id]
                self.drivers.pop(run_id, None)
                t.result()   # _drive handles Fenced and LeaseLost; anything else is a bug and ends the process loudly

    def _claim(self) -> None:
        if not self._listening:   # LISTEN's first '*' pokes every driver: it must never wake a drive a successor took over
            return
        try:
            for run_id in self.store.running_runs():
                if run_id in self.tasks:
                    continue
                if run_id not in self.held:
                    if not self.lease.try_lock_run(run_id):
                        continue   # another worker drives it
                    self.held.add(run_id)
                c = self.store.claim(run_id, self.who)
                if c is None:      # finished or cancelled since it was listed
                    self.release(run_id)
                    continue
                if c.previous:     # the superseded epoch can commit nothing more for this run: its drive ends here
                    self.rec.close_drives(c.previous, run_id=run_id)
                drv = self.drivers[run_id] = Driver(self, DriveId(run_id, c.epoch, c.ident))
                self.tasks[run_id] = asyncio.create_task(self._drive(drv))
        except LeaseLost as e:
            self.lost(f"claim: {e}")

    async def _drive(self, drv: Driver) -> None:
        try:
            with self.rec.drive(drv.d.run_id, drv.d.ident):
                await drv.run()
        except Fenced as e:
            self._log(f"fenced: {e}")
        except LeaseLost as e:
            self.lost(f"{drv.d.run_id}: {e}")
            return   # the session may be gone: _recover decides; the lock stays ours if the session is alive
        self.release(drv.d.run_id)

    def release(self, run_id: str) -> None:
        self.held.discard(run_id)
        try:
            self.lease.unlock_run(run_id)
        except LeaseLost as e:
            self.lost(f"unlock {run_id}: {e}")
