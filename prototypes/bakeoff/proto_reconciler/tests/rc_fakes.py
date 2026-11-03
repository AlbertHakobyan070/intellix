"""Hermetic stand-ins for the reconciler's Postgres and worker processes (no Postgres, no network, no signals).

* `MemStore` has store.PgStore's semantics method by method: one lock is the transaction, every check runs before any
  mutation (a failed check changes nothing, like a rollback), the fence and its `run.fenced` event, NOTIFY, a database
  clock (`FakeClock`, which the tests can jump: c7's 24 h timer).
* `MemLease` is a session: re-entrant advisory locks that the "server" drops when the session dies.
* `ThreadWorker` runs a real `kernel.Worker` on its own event loop in a thread. kill -9 (a kill point), os._exit (die)
  and SIGTERM (terminate) all freeze that loop forever and drop its sessions, so nothing runs after the "process" died.
* `MemWorld` ties them to a MemoryRecorder and builds harness `Ctx` objects, so the harness criteria run unchanged.
"""
from __future__ import annotations

import asyncio
import itertools
import os
import threading
import traceback
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from harness import kill
from harness.adapter import Ctx
from harness.plan import Plan, load_plan
from harness.recorder import MemoryRecorder
from proto_reconciler.adapter import ReconcilerAdapter
from proto_reconciler.kernel import (
    Cancelled,
    Claim,
    DriveId,
    Fenced,
    GateState,
    LeaseLost,
    RunView,
    StepRow,
    Superseded,
    Worker,
    affected,
    effect_digest,
    gate_digest,
)


class FakeClock:
    """The database clock: wall time plus an offset that `advance` jumps (every waiter is then notified)."""

    def __init__(self) -> None:
        self.offset = 0.0
        self.on_jump: list[Any] = []

    def now(self) -> datetime:
        return datetime.now(UTC) + timedelta(seconds=self.offset)

    def advance(self, seconds: float) -> None:
        self.offset += seconds
        for cb in list(self.on_jump):
            cb()


class MemStore:
    def __init__(self, rec: MemoryRecorder, clock: FakeClock):
        self.rec, self.clock = rec, clock
        self.lock = threading.RLock()
        self.runs: dict[str, dict] = {}
        self.steps: dict[tuple[str, str], dict] = {}
        self.journal: dict[tuple[str, str], dict] = {}
        self.gates: dict[tuple[str, str, int], dict] = {}
        self.decisions: dict[tuple[str, str, int], dict] = {}
        self.outbox: dict[str, dict] = {}
        self.revisions: dict[tuple[str, int], list[str]] = {}
        self.evs: list[dict] = []
        self.locks: dict[tuple, list] = {}             # advisory lock key -> [session, count]
        self.subs: list[tuple[MemLease, Any]] = []      # (session of the listener, callback)
        self.sessions: dict[str, MemLease] = {}
        self.flaws: set[str] = set()                    # seeded faults for the "fails for its cause" tests
        clock.on_jump.append(lambda: self.notify("*"))

    # ---- plumbing
    def notify(self, payload: str) -> None:
        for _sess, cb in list(self.subs):   # LISTEN is its own backend: a cut lease does not mute it; a dead process does
            cb(payload)

    def _ev(self, run_id: str, kind: str, actor: str, detail: dict) -> None:
        self.evs.append({"run_id": run_id, "kind": kind, "actor": actor, "detail": dict(detail), "at": self.clock.now()})

    def _fence(self, d: DriveId, op: str, cancel: bool = True) -> None:
        r = self.runs.get(d.run_id)
        if r is None:
            raise LookupError(f"unknown run {d.run_id}")
        if r["epoch"] != d.epoch and "no_fence" not in self.flaws:
            self._ev(d.run_id, "run.fenced", d.ident, {"op": op, "ours": d.epoch, "current": r["epoch"]})
            raise Fenced(f"{d.run_id}: driver_epoch {r['epoch']} != ours {d.epoch} ({op})", r["epoch"])
        if cancel and r["status"] == "cancelled":
            raise Cancelled(f"{d.run_id} is cancelled ({op})")

    def _attempt(self, run_id: str, step_id: str, revision: int, allowed: tuple[str, ...]) -> dict:
        row = self.steps.get((run_id, step_id))
        if row is None or row["revision"] != revision or row["status"] not in allowed:
            raise Superseded(f"{run_id}/{step_id}: revision {revision} attempt superseded by {row}")
        return row

    def try_lock(self, sess: MemLease, key: tuple) -> bool:
        with self.lock:
            held = self.locks.get(key)
            if held is None:
                self.locks[key] = [sess, 1]
                return True
            if held[0] is sess:
                held[1] += 1
                return True
            return False

    def unlock(self, sess: MemLease, key: tuple) -> bool:
        with self.lock:
            held = self.locks.get(key)
            if held is None or held[0] is not sess:
                return False
            held[1] -= 1
            if held[1] == 0:
                del self.locks[key]
            return True

    def end_session(self, sess: MemLease, *, listener: bool) -> None:
        """The server side of a dead session: its advisory locks go, and with the process its LISTEN too."""
        with self.lock:
            sess.alive = False
            for key in [k for k, v in self.locks.items() if v[0] is sess]:
                del self.locks[key]
            if listener:
                self.subs = [(s, cb) for s, cb in self.subs if s is not sess]

    # ---- worker side (store.PgStore)
    def now(self) -> datetime:
        return self.clock.now()

    def running_runs(self) -> list[str]:
        with self.lock:
            return [k for k, r in self.runs.items() if r["status"] == "running"]

    def claim(self, run_id: str, who: str) -> Claim | None:
        with self.lock:
            r = self.runs.get(run_id)
            if r is None or r["status"] != "running":
                return None
            previous, r["epoch"] = r["driver"], r["epoch"] + 1
            r["driver"] = f"{who}:{r['epoch']}"
            self._ev(run_id, "run.claimed", r["driver"], {"epoch": r["epoch"], "previous": previous})
            return Claim(r["epoch"], r["driver"], previous)

    def load(self, run_id: str) -> RunView:
        with self.lock:
            r = self.runs.get(run_id)
            if r is None:
                raise LookupError(f"unknown run {run_id}")
            steps = {sid: StepRow(v["revision"], v["attempt"], v["status"], v["sha"])
                     for (rid, sid), v in self.steps.items() if rid == run_id}
            return RunView(r["plan"], r["revision"], r["status"], r["epoch"], steps)

    def begin_step(self, d: DriveId, step_id: str, revision: int, attempt: int, needs: list[str]) -> tuple[bool, dict]:
        with self.lock:
            self._fence(d, "begin_step")
            row = self._attempt(d.run_id, step_id, revision, ("pending", "running"))
            inputs = {n: self.steps[(d.run_id, n)]["sha"] for n in needs if self.steps[(d.run_id, n)]["status"] == "done"}
            if set(inputs) != set(needs):
                raise RuntimeError(f"{d.run_id}/{step_id}: needs {needs} but only {sorted(inputs)} are done")
            started = row["status"] == "pending"
            if started:
                row.update(status="running", attempt=attempt)
            return started, inputs

    def call_begin(self, d: DriveId, step_id: str, revision: int, key: str, digest: str) -> dict | None:
        with self.lock:
            self._fence(d, "call_begin")
            self._attempt(d.run_id, step_id, revision, ("running",))
            row = self.journal.get((key, digest))
            if row is not None and row["state"] == "ok" and "redo" not in self.flaws:
                return row["response"]
            if row is not None and row["state"] == "issued":
                self._ev(d.run_id, "call.reissued_uncommitted", d.ident,
                         {"call_key": key, "prior_epoch": row["epoch"], "step": step_id, "revision": revision})
            self.journal[(key, digest)] = {"run_id": d.run_id, "state": "issued", "epoch": d.epoch, "response": None}
            return None

    def call_commit(self, d: DriveId, step_id: str, revision: int, key: str, digest: str, response: dict, usd) -> None:
        with self.lock:
            if "no_commit_fence" not in self.flaws:   # that seeded fault drops this one write's fence
                self._fence(d, "call_commit", cancel=False)
            row = self.journal.get((key, digest))
            if row is None or row["state"] != "issued" or row["epoch"] != d.epoch:
                raise RuntimeError(f"journal {key} is not issued by epoch {d.epoch}")
            row.update(state="ok", response=response)
            self.rec.charge(d.run_id, key, usd, d.ident)

    def finish_step(self, d: DriveId, step_id: str, revision: int, attempt: int, data: bytes) -> str:
        with self.lock:
            self._fence(d, "finish_step")
            row = self._attempt(d.run_id, step_id, revision, ("running",))
            sha = self.rec.write_artifact(d.run_id, revision, step_id, attempt, f"{step_id}.json", data, d.ident)
            row.update(status="done", sha=sha)
            return sha

    def _gate(self, run_id: str, step_id: str, revision: int) -> GateState:
        g, now = self.gates[(run_id, step_id, revision)], self.clock.now()
        dec = self.decisions.get((run_id, step_id, revision))
        decision = dec["decision"] if dec is not None and dec["at"] <= g["deadline_at"] else None
        return GateState(g["deadline_at"], g["announced"], g["deadline_at"] <= now, decision)

    def gate_open(self, d: DriveId, step_id: str, revision: int, timeout_s: int) -> GateState:
        with self.lock:
            self._fence(d, "gate_open")
            row = self._attempt(d.run_id, step_id, revision, ("pending", "running"))
            row["status"] = "running"
            self.gates.setdefault((d.run_id, step_id, revision), {
                "status": "waiting", "deadline_at": self.clock.now() + timedelta(seconds=timeout_s), "announced": False,
                "decision": None, "reason": None})
            return self._gate(d.run_id, step_id, revision)

    def gate_announced(self, d: DriveId, step_id: str, revision: int) -> None:
        with self.lock:
            self._fence(d, "gate_announced")
            self._attempt(d.run_id, step_id, revision, ("running",))
            self.gates[(d.run_id, step_id, revision)]["announced"] = True

    def gate_state(self, d: DriveId, step_id: str, revision: int) -> GateState:
        with self.lock:
            self._fence(d, "gate_state")
            self._attempt(d.run_id, step_id, revision, ("running",))
            return self._gate(d.run_id, step_id, revision)

    def gate_resolve(self, d: DriveId, step_id: str, revision: int, decision: str, reason: str) -> None:
        with self.lock:
            self._fence(d, "gate_resolve")
            row = self._attempt(d.run_id, step_id, revision, ("running",))
            g = self.gates[(d.run_id, step_id, revision)]
            if g["status"] != "waiting":
                raise RuntimeError(f"gate {d.run_id}/{step_id} revision {revision} is not waiting")
            if (owner := self._gate(d.run_id, step_id, revision).decision) is not None:
                decision, reason = owner, "owner"   # a timely decision that landed after the driver's read still wins
            g.update(status="resolved", decision=decision, reason=reason)
            row.update(status="done" if decision == "approve" else "rejected", sha=gate_digest(step_id, decision))
            self._ev(d.run_id, "gate.decided", d.ident, {"step": step_id, "revision": revision, "decision": decision,
                                                        "reason": reason})

    def outbox_claim(self, d: DriveId, step_id: str, revision: int, key: str) -> str:
        with self.lock:
            self._fence(d, "outbox_claim")
            self._attempt(d.run_id, step_id, revision, ("running",))
            row = self.outbox.setdefault(key, {"run_id": d.run_id, "step_id": step_id, "state": "pending", "epoch": d.epoch})
            if row["state"] == "pending" or "retry_unknown" in self.flaws:
                row.update(state="in_flight", epoch=d.epoch)
                return "claimed"
            if row["state"] == "in_flight":
                row["state"] = "unknown"
                self._ev(d.run_id, "outbox.unknown", d.ident, {"effect_key": key, "step": step_id})
                return "unknown"
            return row["state"]

    def outbox_done(self, d: DriveId, step_id: str, revision: int, key: str) -> None:
        with self.lock:
            self._fence(d, "outbox_done", cancel=False)
            ob = self.outbox.get(key)
            if ob is None or ob["state"] != "in_flight" or ob["epoch"] != d.epoch:
                raise RuntimeError(f"outbox {key} is not in flight under epoch {d.epoch}")
            ob["state"] = "done"
            row = self.steps.get((d.run_id, step_id))
            current = row is not None and row["revision"] == revision and row["status"] == "running"
            if current:
                row.update(status="done", sha=effect_digest(key))
        if not current:
            raise Superseded(f"{d.run_id}/{step_id}: revision {revision} was superseded after its effect was applied")

    def step_done(self, d: DriveId, step_id: str, revision: int, sha: str) -> None:
        with self.lock:
            self._fence(d, "step_done")
            self._attempt(d.run_id, step_id, revision, ("running",)).update(status="done", sha=sha)

    def step_fail(self, d: DriveId, step_id: str, revision: int, reason: str) -> None:
        with self.lock:
            self._fence(d, "step_fail")
            self._attempt(d.run_id, step_id, revision, ("pending", "running"))["status"] = "failed"
            self._ev(d.run_id, "step.failed", d.ident, {"step": step_id, "revision": revision, "reason": reason})

    def finish(self, d: DriveId, status: str, revision: int) -> None:
        with self.lock:
            self._fence(d, "finish")
            if self.runs[d.run_id]["revision"] != revision:
                raise Superseded(f"{d.run_id}: revision {revision} was replanned before it finished")
            self.runs[d.run_id]["status"] = status
            self._ev(d.run_id, "run.finished", d.ident, {"status": status})

    def event(self, run_id: str, kind: str, actor: str, detail: dict) -> None:
        with self.lock:
            self._ev(run_id, kind, actor, detail)

    async def listen_as(self, sess: MemLease, on_notify: Any) -> None:
        loop = asyncio.get_running_loop()
        with self.lock:
            self.subs.append((sess, lambda p: loop.call_soon_threadsafe(on_notify, p)))
        on_notify("*")
        await asyncio.Event().wait()   # until cancelled, like a healthy LISTEN connection

    # ---- runner side
    def create_run(self, run_id: str, plan: Plan, reuse: dict[str, str] | None = None) -> None:
        reuse = reuse or {}
        with self.lock:
            if run_id in self.runs:
                raise ValueError(f"run {run_id} exists")   # the primary key
            superseded = [k for k, r in self.runs.items() if r["status"] == "running"]
            for old in superseded:
                self.runs[old]["status"] = "cancelled"
                self._ev(old, "run.cancelled", "runner", {"reason": f"superseded by {run_id}"})
            self.runs[run_id] = {"plan": plan, "revision": 1, "status": "running", "epoch": 0, "driver": None}
            for s in plan.steps:
                self.steps[(run_id, s.id)] = {"revision": 1, "attempt": 1, "status": "done" if s.id in reuse else "pending",
                                              "sha": reuse.get(s.id)}
            self.revisions[(run_id, 1)] = [s.id for s in plan.steps]
        for old in superseded:
            self.notify(old)
        self.notify(run_id)
        self.rec.commit_revision(run_id, 1, [s.id for s in plan.steps])

    def decide(self, run_id: str, step_id: str, decision: str) -> None:
        with self.lock:
            r, row = self.runs.get(run_id), self.steps.get((run_id, step_id))
            if r is None or row is None:
                raise LookupError(f"unknown run or step {run_id}/{step_id}")
            if r["plan"].step(step_id).gate is None:
                raise ValueError(f"{step_id} is not a gate")
            g, now = self.gates.get((run_id, step_id, row["revision"])), self.clock.now()
            if g is not None and g["status"] != "waiting":
                raise ValueError(f"gate {run_id}/{step_id} revision {row['revision']} is {g['status']}")
            if g is not None and now > g["deadline_at"]:
                raise ValueError(f"gate {run_id}/{step_id} revision {row['revision']} passed its deadline: the default applies")
            self.decisions[(run_id, step_id, row["revision"])] = {"decision": decision, "at": now}
        self.notify(run_id)

    def replan(self, run_id: str, plan: Plan) -> tuple[int, list[str]]:
        with self.lock:
            r = self.runs.get(run_id)
            if r is None:
                raise LookupError(f"unknown run {run_id}")
            if r["status"] == "cancelled":
                raise ValueError(f"run {run_id} is cancelled")
            changed = affected(r["plan"], plan)
            if "small_steps" in self.flaws:
                changed = changed[:1]
            r.update(plan=plan, revision=r["revision"] + 1, status="running")
            for sid in changed:
                self.steps[(run_id, sid)] = {"revision": r["revision"], "attempt": 1, "status": "pending", "sha": None}
            keep = {s.id for s in plan.steps}
            for k in [k for k in self.steps if k[0] == run_id and k[1] not in keep]:
                del self.steps[k]
            for (rid, sid, _), g in self.gates.items():
                if rid == run_id and sid in changed and g["status"] == "waiting":
                    g["status"] = "superseded"
            self.revisions[(run_id, r["revision"])] = changed
            self.rec.commit_revision(run_id, r["revision"], changed)
            revision = r["revision"]
        self.notify(run_id)
        return revision, changed

    def run_status(self, run_id: str) -> str:
        with self.lock:
            r = self.runs.get(run_id)
            if r is None:
                raise LookupError(f"unknown run {run_id}")
            waiting = any(rid == run_id and g["status"] == "waiting" and self.steps.get((rid, sid), {}).get("revision") == rev
                          for (rid, sid, rev), g in self.gates.items())
            return "waiting" if r["status"] == "running" and waiting else r["status"]

    def replay_rows(self, run_id: str) -> tuple[RunView, dict[str, str], dict[tuple[str, str], dict]]:
        with self.lock:
            view = self.load(run_id)
            gates = {sid: g["decision"] for (rid, sid, rev), g in self.gates.items()
                     if rid == run_id and g["status"] == "resolved" and view.steps.get(sid) and view.steps[sid].revision == rev}
            journal = {k: v["response"] for k, v in self.journal.items() if v["run_id"] == run_id and v["state"] == "ok"}
            return view, gates, journal

    def events(self, run_id: str) -> list[dict]:
        with self.lock:
            return [{k: v for k, v in e.items() if k != "run_id"} for e in self.evs if e["run_id"] == run_id]

    def gate_outcome(self, run_id: str, step_id: str) -> tuple[str, str] | None:
        with self.lock:
            done = sorted((rev, g) for (rid, sid, rev), g in self.gates.items()
                          if rid == run_id and sid == step_id and g["status"] == "resolved")
            return None if not done else (done[-1][1]["decision"], done[-1][1]["reason"])

    def terminate_lease(self, worker_id: str) -> tuple[int, datetime]:
        """pg_terminate_backend of the lease session only: the worker process (and its LISTEN) lives on."""
        sess = self.sessions.get(worker_id)
        if sess is None or not sess.alive:
            return 0, self.clock.now()
        self.end_session(sess, listener=False)
        return 1, self.clock.now()


class MemLease:
    """A lease session: run locks, slot locks, the probe; every statement on a dead session raises LeaseLost."""

    def __init__(self, store: MemStore, worker_id: str):
        self.store, self.worker_id, self.alive = store, worker_id, True
        store.sessions[worker_id] = self

    def _check(self) -> None:
        if not self.alive:
            raise LeaseLost("OperationalError: terminating connection due to administrator command")

    def try_lock_run(self, run_id: str) -> bool:
        self._check()
        return self.store.try_lock(self, ("run", run_id)) or "no_lease" in self.store.flaws

    def unlock_run(self, run_id: str) -> None:
        self._check()
        if not self.store.unlock(self, ("run", run_id)) and "no_lease" not in self.store.flaws:
            raise RuntimeError(f"run lock {run_id} was not held by this session")

    def try_slot(self, cls: str, n: int) -> bool:
        self._check()
        return self.store.try_lock(self, ("slot", cls, n))

    def release_slot(self, cls: str, n: int) -> None:
        self._check()
        if not self.store.unlock(self, ("slot", cls, n)):
            raise RuntimeError(f"slot {cls}/{n} was not held by this session")

    def probe(self) -> None:
        self._check()


class WorkerStore:
    """What one worker process sees: the shared MemStore, with LISTEN bound to its own session."""

    def __init__(self, store: MemStore, sess: MemLease):
        self._store, self._sess = store, sess

    def __getattr__(self, name: str) -> Any:
        return getattr(self._store, name)

    async def listen(self, on_notify: Any) -> None:
        await self._store.listen_as(self._sess, on_notify)


def _kill_spec(kill_at: str) -> tuple[str, int] | None:
    if not kill_at:
        return None
    name, _, n = kill_at.rpartition(":")
    if name not in kill.KILL_POINTS or not n.isdigit() or int(n) < 1:
        raise ValueError(f"bad kill spec {kill_at!r}")
    return name, int(n)


class ThreadWorker:
    """harness.adapter.Worker for a kernel.Worker on its own event loop in a daemon thread."""

    def __init__(self, world: MemWorld, worker_id: str, kill_at: str, env: dict[str, str], scale: float):
        self.worker_id, self.world, self.rc = worker_id, world, None
        self.lease = MemLease(world.store, worker_id)
        self._dead, self._closed = threading.Event(), False
        spec, counts = _kill_spec(kill_at), {}

        def point(name: str) -> None:   # harness.kill.point, per "process"
            if name not in kill.KILL_POINTS:
                raise ValueError(f"unknown kill point {name!r}")
            if spec and name == spec[0]:
                counts[name] = counts.get(name, 0) + 1
                if counts[name] == spec[1]:
                    self._die(-9)

        probe_s = float(env.get("RECONCILER_PROBE_S", world.probe_s))
        self.worker = Worker(WorkerStore(world.store, self.lease), self.lease, world.rec, worker_id, scale=scale,
                             point=point, die=self._die, poll_s=world.poll_s, probe_s=probe_s, retry_s=world.retry_s)
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self._main, name=f"worker-{worker_id}", daemon=True)
        self.thread.start()

    def _main(self) -> None:
        try:
            self.loop.run_until_complete(self.worker.run())
        except BaseException:   # a crashed process: exit 1 with its traceback in the log
            traceback.print_exc()
            self.rc = 1 if self.rc is None else self.rc
            self.world.store.end_session(self.lease, listener=True)
            self._dead.set()

    def _die(self, rc: int) -> None:
        """Runs on the worker's own thread: the process is gone, then the server drops its sessions; frozen forever."""
        if self.rc is None:
            self.rc = rc
        self.world.store.end_session(self.lease, listener=True)
        self._dead.set()
        threading.Event().wait()

    def _observed(self) -> int | None:
        if self.rc is not None and not self._closed:   # as harness.run.ProcWorker: end the dead worker's open drives
            self.world.rec.close_drives(self.worker_id)
            self._closed = True
        return self.rc

    def poll(self) -> int | None:
        return self._observed()

    def wait(self, timeout_s: float) -> int | None:
        self._dead.wait(timeout_s)
        return self._observed()

    def terminate(self) -> None:
        if self.rc is None:
            self.loop.call_soon_threadsafe(self._die, -15)
            self._dead.wait(10)
        self._observed()


class MemWorld:
    """One hermetic "database server" plus the recorder; `ctx()` builds a harness Ctx whose workers are ThreadWorkers."""

    def __init__(self, tmp_path: Path, scale: float = 0.002, *, poll_s: float = 0.005, probe_s: float = 0.05,
                 retry_s: float = 0.02):
        self.clock = FakeClock()
        self.rec = MemoryRecorder(art_dir=tmp_path / "art", clock=self.clock.now)
        self.store = MemStore(self.rec, self.clock)
        self.adapter = ReconcilerAdapter(self.store, tmp_path / "art")
        self.scale, self.poll_s, self.probe_s, self.retry_s = scale, poll_s, probe_s, retry_s
        self._ids = itertools.count(1)
        self.workers: list[ThreadWorker] = []

    def spawn(self, kill_at: str = "", prefix: str = "w", scale: float | None = None) -> ThreadWorker:
        """A worker "process" with the runner's environment (BAKEOFF_TIME_SCALE is the ctx's time scale)."""
        w = ThreadWorker(self, f"{prefix}{next(self._ids)}", kill_at, dict(os.environ), scale or self.scale)
        self.workers.append(w)
        return w

    def ctx(self, run_id: str, plan: Plan | None = None, *, scale: float | None = None, slack_s: float = 20.0) -> Ctx:
        s = scale or self.scale
        return Ctx(self.adapter, plan or load_plan(), run_id, self.rec.art_dir, s, self.rec,
                   lambda kill_at: self.spawn(kill_at, f"{run_id}-w", s), slack_s=slack_s, poll_s=0.002)

    def close(self) -> None:
        for w in self.workers:
            w.terminate()
