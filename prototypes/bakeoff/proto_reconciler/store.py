"""Postgres state of the reconciler (schema `reconciler` in the bakeoff database): DDL, `PgStore`, `PgLease`.

Every write of `PgStore` is ONE transaction that begins with the fence (ADR-0001 item 2):
`SELECT driver_epoch, status FROM reconciler.runs WHERE run_id = $run FOR SHARE`. A foreign epoch rolls the transaction
back, records `run.fenced` and raises `Fenced`; a cancelled run raises `Cancelled` (item 8). No provider call happens
inside a transaction, so a claimant's epoch UPDATE never waits behind one. Recorder rows that must commit with our own
state (the ledger charge, the artifact) go through the recorder's `conn=` passthrough. Runner-side methods (create_run,
decide, replan, ...) are used by adapter.py. psycopg is imported lazily: the adapter imports without the bakeoff extra.
Timestamps come from the database clock (`clock_timestamp()`).
"""
from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime
from decimal import Decimal
from typing import Any

from harness.plan import Plan

from .kernel import (
    Cancelled,
    Claim,
    DriveId,
    Fenced,
    GateState,
    LeaseLost,
    RunView,
    StepRow,
    Superseded,
    affected,
    effect_digest,
    gate_digest,
)

SCHEMA = "reconciler"
CHANNEL = "reconciler"   # NOTIFY payload: a run id
KEEPALIVE = {"keepalives": 1, "keepalives_idle": 5, "keepalives_interval": 1, "keepalives_count": 3, "connect_timeout": 10}

DDL = f"""
CREATE SCHEMA IF NOT EXISTS {SCHEMA};
CREATE TABLE IF NOT EXISTS {SCHEMA}.runs (run_id text PRIMARY KEY, plan jsonb NOT NULL, revision int NOT NULL DEFAULT 1,
    status text NOT NULL DEFAULT 'running' CHECK (status IN ('running', 'succeeded', 'failed', 'cancelled')),
    driver_epoch bigint NOT NULL DEFAULT 0, driver text, created_at timestamptz NOT NULL DEFAULT clock_timestamp());
CREATE TABLE IF NOT EXISTS {SCHEMA}.steps (run_id text NOT NULL REFERENCES {SCHEMA}.runs, step_id text NOT NULL,
    revision int NOT NULL, attempt int NOT NULL DEFAULT 1,
    status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'running', 'done', 'rejected', 'failed')),
    sha text, PRIMARY KEY (run_id, step_id));
CREATE TABLE IF NOT EXISTS {SCHEMA}.journal (call_key text NOT NULL, input_digest text NOT NULL, run_id text NOT NULL,
    state text NOT NULL CHECK (state IN ('issued', 'ok')), epoch bigint NOT NULL, response jsonb,
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(), PRIMARY KEY (call_key, input_digest));
CREATE TABLE IF NOT EXISTS {SCHEMA}.gates (run_id text NOT NULL, step_id text NOT NULL, revision int NOT NULL,
    status text NOT NULL CHECK (status IN ('waiting', 'resolved', 'superseded')),
    opened_at timestamptz NOT NULL DEFAULT clock_timestamp(), deadline_at timestamptz NOT NULL,
    announced boolean NOT NULL DEFAULT false, decision text, reason text, resolved_at timestamptz,
    PRIMARY KEY (run_id, step_id, revision));
CREATE TABLE IF NOT EXISTS {SCHEMA}.decisions (run_id text NOT NULL, step_id text NOT NULL, revision int NOT NULL,
    decision text NOT NULL CHECK (decision IN ('approve', 'reject')), at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (run_id, step_id, revision));
CREATE TABLE IF NOT EXISTS {SCHEMA}.outbox (effect_key text PRIMARY KEY, run_id text NOT NULL, step_id text NOT NULL,
    state text NOT NULL CHECK (state IN ('pending', 'in_flight', 'done', 'unknown')), epoch bigint NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp());
CREATE TABLE IF NOT EXISTS {SCHEMA}.revisions (run_id text NOT NULL, revision int NOT NULL, steps text[] NOT NULL,
    PRIMARY KEY (run_id, revision));
CREATE TABLE IF NOT EXISTS {SCHEMA}.events (id bigserial PRIMARY KEY, run_id text NOT NULL, kind text NOT NULL,
    actor text NOT NULL, detail jsonb NOT NULL DEFAULT '{{}}', at timestamptz NOT NULL DEFAULT clock_timestamp());
"""


def connect(url: str, name: str, *, timeout_ms: int = 30000):
    """Autocommit connection with libpq keepalives and a statement_timeout; `name` shows in pg_stat_activity."""
    import psycopg  # lazy: the adapter shape is importable without the bakeoff extra

    return psycopg.connect(url, autocommit=True, application_name=name, options=f"-c statement_timeout={timeout_ms}",
                           **KEEPALIVE)


class PgStore:
    """One per process (the worker's transactions run inline on its event loop thread, one at a time)."""

    def __init__(self, url: str, rec: Any, name: str):
        self.url, self.rec, self.name = url, rec, name
        self._c: Any = None

    def migrate(self) -> None:
        with connect(self.url, f"rc-setup:{self.name}") as c:
            c.execute(DDL)

    def _conn(self) -> Any:
        if self._c is None or self._c.closed or self._c.broken:
            self._c = connect(self.url, f"rc-tx:{self.name}")
        return self._c

    @contextmanager
    def _tx(self) -> Iterator[Any]:
        c = self._conn()
        with c.transaction():
            yield c

    @contextmanager
    def _fenced(self, d: DriveId, op: str, *, cancel: bool = True) -> Iterator[Any]:
        try:
            with self._tx() as c:
                row = c.execute(f"SELECT driver_epoch, status FROM {SCHEMA}.runs WHERE run_id = %s FOR SHARE",
                                (d.run_id,)).fetchone()
                if row is None:
                    raise LookupError(f"unknown run {d.run_id}")
                if row[0] != d.epoch:
                    raise Fenced(f"{d.run_id}: driver_epoch {row[0]} != ours {d.epoch} ({op})", row[0])
                if cancel and row[1] == "cancelled":
                    raise Cancelled(f"{d.run_id} is cancelled ({op})")
                yield c
        except Fenced as e:  # rolled back above; the event is written on its own
            self.event(d.run_id, "run.fenced", d.ident, {"op": op, "ours": d.epoch, "current": e.current})
            raise

    @staticmethod
    def _event(c: Any, run_id: str, kind: str, actor: str, detail: dict) -> None:
        c.execute(f"INSERT INTO {SCHEMA}.events (run_id, kind, actor, detail) VALUES (%s, %s, %s, %s::jsonb)",
                  (run_id, kind, actor, json.dumps(detail, sort_keys=True)))

    @staticmethod
    def _attempt(c: Any, run_id: str, step_id: str, revision: int, allowed: tuple[str, ...]) -> str:
        """The step row must still belong to this attempt's revision (else a replan superseded it)."""
        row = c.execute(f"SELECT revision, status FROM {SCHEMA}.steps WHERE run_id = %s AND step_id = %s FOR UPDATE",
                        (run_id, step_id)).fetchone()
        if row is None or row[0] != revision or row[1] not in allowed:
            raise Superseded(f"{run_id}/{step_id}: revision {revision} attempt superseded by {row}")
        return row[1]

    # ---- worker side
    def now(self) -> datetime:
        return self._conn().execute("SELECT clock_timestamp()").fetchone()[0]

    def running_runs(self) -> list[str]:
        sql = f"SELECT run_id FROM {SCHEMA}.runs WHERE status = 'running' ORDER BY created_at"
        return [r[0] for r in self._conn().execute(sql).fetchall()]

    def claim(self, run_id: str, who: str) -> Claim | None:
        """Called with the run's advisory lock held: bump driver_epoch (item 1), record who drives it now."""
        with self._tx() as c:
            row = c.execute(f"SELECT driver_epoch, driver, status FROM {SCHEMA}.runs WHERE run_id = %s FOR UPDATE",
                            (run_id,)).fetchone()
            if row is None or row[2] != "running":
                return None
            epoch = row[0] + 1
            ident = f"{who}:{epoch}"
            c.execute(f"UPDATE {SCHEMA}.runs SET driver_epoch = %s, driver = %s WHERE run_id = %s", (epoch, ident, run_id))
            self._event(c, run_id, "run.claimed", ident, {"epoch": epoch, "previous": row[1]})
        return Claim(epoch, ident, row[1])

    def load(self, run_id: str) -> RunView:
        row = self._conn().execute(
            f"SELECT r.plan, r.revision, r.status, r.driver_epoch, coalesce(jsonb_object_agg(s.step_id, "
            f"jsonb_build_array(s.revision, s.attempt, s.status, s.sha)) FILTER (WHERE s.step_id IS NOT NULL), '{{}}') "
            f"FROM {SCHEMA}.runs r LEFT JOIN {SCHEMA}.steps s USING (run_id) WHERE r.run_id = %s GROUP BY r.run_id",
            (run_id,)).fetchone()
        if row is None:
            raise LookupError(f"unknown run {run_id}")
        return RunView(Plan.model_validate(row[0]), row[1], row[2], row[3], {k: StepRow(*v) for k, v in row[4].items()})

    def begin_step(self, d: DriveId, step_id: str, revision: int, attempt: int, needs: list[str]) -> tuple[bool, dict]:
        """pending -> running (True) or a resumed running attempt (False); returns the needs' digests."""
        with self._fenced(d, "begin_step") as c:
            started = self._attempt(c, d.run_id, step_id, revision, ("pending", "running")) == "pending"
            inputs = dict(c.execute(f"SELECT step_id, sha FROM {SCHEMA}.steps WHERE run_id = %s AND step_id = ANY(%s) "
                                    "AND status = 'done'", (d.run_id, needs)).fetchall())
            if set(inputs) != set(needs):
                raise RuntimeError(f"{d.run_id}/{step_id}: needs {needs} but only {sorted(inputs)} are done")
            if started:
                c.execute(f"UPDATE {SCHEMA}.steps SET status = 'running', attempt = %s WHERE run_id = %s AND step_id = %s",
                          (attempt, d.run_id, step_id))
        return started, {n: inputs[n] for n in needs}

    def call_begin(self, d: DriveId, step_id: str, revision: int, key: str, digest: str) -> dict | None:
        """Phase (a): the recorded response of an `ok` row, else None after inserting or refreshing it as `issued`."""
        with self._fenced(d, "call_begin") as c:
            self._attempt(c, d.run_id, step_id, revision, ("running",))
            row = c.execute(f"SELECT state, epoch, response FROM {SCHEMA}.journal WHERE call_key = %s AND input_digest = %s "
                            "FOR UPDATE", (key, digest)).fetchone()
            if row is not None and row[0] == "ok":
                return row[2]
            if row is not None:  # issued by an earlier attempt that never committed: re-issue it, visibly
                c.execute(f"UPDATE {SCHEMA}.journal SET epoch = %s, updated_at = clock_timestamp() "
                          "WHERE call_key = %s AND input_digest = %s", (d.epoch, key, digest))
                self._event(c, d.run_id, "call.reissued_uncommitted", d.ident,
                            {"call_key": key, "prior_epoch": row[1], "step": step_id, "revision": revision})
            else:
                c.execute(f"INSERT INTO {SCHEMA}.journal (call_key, input_digest, run_id, state, epoch) "
                          "VALUES (%s, %s, %s, 'issued', %s)", (key, digest, d.run_id, d.epoch))
        return None

    def call_commit(self, d: DriveId, step_id: str, revision: int, key: str, digest: str, response: dict,
                    usd: Decimal) -> None:
        """Phase (c): response + `ok` + ledger charge in one commit. Fenced, but neither a cancel nor a replan stops it:
        a call that happened is always recorded and charged; the next boundary stops the work."""
        with self._fenced(d, "call_commit", cancel=False) as c:
            n = c.execute(f"UPDATE {SCHEMA}.journal SET state = 'ok', response = %s::jsonb, updated_at = clock_timestamp() "
                          "WHERE call_key = %s AND input_digest = %s AND state = 'issued' AND epoch = %s",
                          (json.dumps(response), key, digest, d.epoch)).rowcount
            if n != 1:
                raise RuntimeError(f"journal {key} is not issued by epoch {d.epoch}")
            self.rec.charge(d.run_id, key, usd, d.ident, conn=c)

    def finish_step(self, d: DriveId, step_id: str, revision: int, attempt: int, data: bytes) -> str:
        with self._fenced(d, "finish_step") as c:
            self._attempt(c, d.run_id, step_id, revision, ("running",))
            sha = self.rec.write_artifact(d.run_id, revision, step_id, attempt, f"{step_id}.json", data, d.ident, conn=c)
            c.execute(f"UPDATE {SCHEMA}.steps SET status = 'done', sha = %s WHERE run_id = %s AND step_id = %s",
                      (sha, d.run_id, step_id))
        return sha

    @staticmethod
    def _gate(c: Any, run_id: str, step_id: str, revision: int) -> GateState:
        row = c.execute(
            f"SELECT g.deadline_at, g.announced, g.deadline_at <= clock_timestamp(), (SELECT x.decision FROM "
            f"{SCHEMA}.decisions x WHERE x.run_id = g.run_id AND x.step_id = g.step_id AND x.revision = g.revision "
            f"AND x.at <= g.deadline_at) FROM {SCHEMA}.gates g WHERE g.run_id = %s AND g.step_id = %s AND g.revision = %s",
            (run_id, step_id, revision)).fetchone()
        return GateState(deadline_at=row[0], announced=row[1], expired=row[2], decision=row[3])

    def gate_open(self, d: DriveId, step_id: str, revision: int, timeout_s: int) -> GateState:
        """The gate row with deadline_at = database clock + timeout, written once (item 5); a re-drive reads it back."""
        with self._fenced(d, "gate_open") as c:
            if self._attempt(c, d.run_id, step_id, revision, ("pending", "running")) == "pending":
                c.execute(f"UPDATE {SCHEMA}.steps SET status = 'running' WHERE run_id = %s AND step_id = %s",
                          (d.run_id, step_id))
            c.execute(f"INSERT INTO {SCHEMA}.gates (run_id, step_id, revision, status, deadline_at) VALUES (%s, %s, %s, "
                      "'waiting', clock_timestamp() + make_interval(secs => %s::double precision)) ON CONFLICT DO NOTHING",
                      (d.run_id, step_id, revision, timeout_s))
            return self._gate(c, d.run_id, step_id, revision)

    def gate_announced(self, d: DriveId, step_id: str, revision: int) -> None:
        with self._fenced(d, "gate_announced") as c:
            self._attempt(c, d.run_id, step_id, revision, ("running",))
            c.execute(f"UPDATE {SCHEMA}.gates SET announced = true WHERE run_id = %s AND step_id = %s AND revision = %s",
                      (d.run_id, step_id, revision))

    def gate_state(self, d: DriveId, step_id: str, revision: int) -> GateState:
        with self._fenced(d, "gate_state") as c:
            self._attempt(c, d.run_id, step_id, revision, ("running",))
            return self._gate(c, d.run_id, step_id, revision)

    def gate_resolve(self, d: DriveId, step_id: str, revision: int, decision: str, reason: str) -> None:
        """Under the gate row lock (decide takes it too), an owner decision made by the deadline wins, even one that
        committed after the driver last read the gate."""
        with self._fenced(d, "gate_resolve") as c:
            self._attempt(c, d.run_id, step_id, revision, ("running",))
            g = c.execute(f"SELECT status FROM {SCHEMA}.gates WHERE run_id = %s AND step_id = %s AND revision = %s FOR UPDATE",
                          (d.run_id, step_id, revision)).fetchone()
            if g is None or g[0] != "waiting":
                raise RuntimeError(f"gate {d.run_id}/{step_id} revision {revision} is not waiting")
            if (owner := self._gate(c, d.run_id, step_id, revision).decision) is not None:
                decision, reason = owner, "owner"
            c.execute(f"UPDATE {SCHEMA}.gates SET status = 'resolved', decision = %s, reason = %s, "
                      "resolved_at = clock_timestamp() WHERE run_id = %s AND step_id = %s AND revision = %s",
                      (decision, reason, d.run_id, step_id, revision))
            c.execute(f"UPDATE {SCHEMA}.steps SET status = %s, sha = %s WHERE run_id = %s AND step_id = %s",
                      ("done" if decision == "approve" else "rejected", gate_digest(step_id, decision), d.run_id, step_id))
            self._event(c, d.run_id, "gate.decided", d.ident,
                        {"step": step_id, "revision": revision, "decision": decision, "reason": reason})

    def outbox_claim(self, d: DriveId, step_id: str, revision: int, key: str) -> str:
        """Item 6: pending -> in_flight and the dedupe key in one fenced transaction. Returns claimed | done | unknown;
        an `in_flight` left by an interrupted driver becomes `unknown` and is never retried (at most once)."""
        with self._fenced(d, "outbox_claim") as c:
            self._attempt(c, d.run_id, step_id, revision, ("running",))
            c.execute(f"INSERT INTO {SCHEMA}.outbox (effect_key, run_id, step_id, state, epoch) "
                      "VALUES (%s, %s, %s, 'pending', %s) ON CONFLICT DO NOTHING", (key, d.run_id, step_id, d.epoch))
            state = c.execute(f"SELECT state FROM {SCHEMA}.outbox WHERE effect_key = %s FOR UPDATE", (key,)).fetchone()[0]
            if state == "pending":
                c.execute(f"UPDATE {SCHEMA}.outbox SET state = 'in_flight', epoch = %s, updated_at = clock_timestamp() "
                          "WHERE effect_key = %s", (d.epoch, key))
                return "claimed"
            if state == "in_flight":
                c.execute(f"UPDATE {SCHEMA}.outbox SET state = 'unknown', updated_at = clock_timestamp() "
                          "WHERE effect_key = %s", (key,))
                self._event(c, d.run_id, "outbox.unknown", d.ident, {"effect_key": key, "step": step_id})
                return "unknown"
            return state

    def outbox_done(self, d: DriveId, step_id: str, revision: int, key: str) -> None:
        """The write happened, so its row becomes `done` even if a cancel or a replan landed meanwhile (as call_commit):
        a later attempt finds `done` and never applies it again. The step row moves only while this attempt is current."""
        with self._fenced(d, "outbox_done", cancel=False) as c:
            n = c.execute(f"UPDATE {SCHEMA}.outbox SET state = 'done', updated_at = clock_timestamp() WHERE effect_key = %s "
                          "AND state = 'in_flight' AND epoch = %s", (key, d.epoch)).rowcount
            if n != 1:
                raise RuntimeError(f"outbox {key} is not in flight under epoch {d.epoch}")
            current = c.execute(f"UPDATE {SCHEMA}.steps SET status = 'done', sha = %s WHERE run_id = %s AND step_id = %s "
                                "AND revision = %s AND status = 'running'",
                                (effect_digest(key), d.run_id, step_id, revision)).rowcount == 1
        if not current:
            raise Superseded(f"{d.run_id}/{step_id}: revision {revision} was superseded after its effect was applied")

    def step_done(self, d: DriveId, step_id: str, revision: int, sha: str) -> None:
        with self._fenced(d, "step_done") as c:
            self._attempt(c, d.run_id, step_id, revision, ("running",))
            c.execute(f"UPDATE {SCHEMA}.steps SET status = 'done', sha = %s WHERE run_id = %s AND step_id = %s",
                      (sha, d.run_id, step_id))

    def step_fail(self, d: DriveId, step_id: str, revision: int, reason: str) -> None:
        with self._fenced(d, "step_fail") as c:
            self._attempt(c, d.run_id, step_id, revision, ("pending", "running"))
            c.execute(f"UPDATE {SCHEMA}.steps SET status = 'failed' WHERE run_id = %s AND step_id = %s", (d.run_id, step_id))
            self._event(c, d.run_id, "step.failed", d.ident, {"step": step_id, "revision": revision, "reason": reason})

    def finish(self, d: DriveId, status: str, revision: int) -> None:
        """The terminal status of the revision the schedule saw; a replan committed since raises Superseded."""
        with self._fenced(d, "finish") as c:
            if c.execute(f"UPDATE {SCHEMA}.runs SET status = %s WHERE run_id = %s AND revision = %s",
                         (status, d.run_id, revision)).rowcount != 1:
                raise Superseded(f"{d.run_id}: revision {revision} was replanned before it finished")
            self._event(c, d.run_id, "run.finished", d.ident, {"status": status})

    def event(self, run_id: str, kind: str, actor: str, detail: dict) -> None:
        with self._tx() as c:
            self._event(c, run_id, kind, actor, detail)

    async def listen(self, on_notify: Callable[[str], None]) -> None:
        """LISTEN on its own connection; returns only by raising when that connection fails."""
        import psycopg

        a = await psycopg.AsyncConnection.connect(self.url, autocommit=True, application_name=f"rc-listen:{self.name}",
                                                  **KEEPALIVE)
        async with a:
            await a.execute(f"LISTEN {CHANNEL}")
            on_notify("*")   # whatever was sent before LISTEN was missed: every driver re-reads its rows
            async for n in a.notifies():
                on_notify(n.payload)
        raise ConnectionError("listener connection closed")

    # ---- runner side (adapter.py)
    def create_run(self, run_id: str, plan: Plan, reuse: dict[str, str] | None = None) -> None:
        """A run at revision 1; `reuse` pre-marks steps done with their digest (fork, c9)."""
        reuse = reuse or {}
        with self._tx() as c:
            # scenario hygiene (as proto_langgraph): a new run supersedes unfinished ones, so no worker drives a failed
            # scenario's leftovers inside a later criterion
            for (old,) in c.execute(f"UPDATE {SCHEMA}.runs SET status = 'cancelled' WHERE status = 'running' "
                                    "RETURNING run_id").fetchall():
                self._event(c, old, "run.cancelled", "runner", {"reason": f"superseded by {run_id}"})
                c.execute("SELECT pg_notify(%s, %s)", (CHANNEL, old))
            c.execute(f"INSERT INTO {SCHEMA}.runs (run_id, plan) VALUES (%s, %s::jsonb)", (run_id, plan.model_dump_json()))
            for s in plan.steps:
                c.execute(f"INSERT INTO {SCHEMA}.steps (run_id, step_id, revision, status, sha) VALUES (%s, %s, 1, %s, %s)",
                          (run_id, s.id, "done" if s.id in reuse else "pending", reuse.get(s.id)))
            c.execute(f"INSERT INTO {SCHEMA}.revisions (run_id, revision, steps) VALUES (%s, 1, %s)",
                      (run_id, [s.id for s in plan.steps]))
            c.execute("SELECT pg_notify(%s, %s)", (CHANNEL, run_id))
        self.rec.commit_revision(run_id, 1, [s.id for s in plan.steps])

    def decide(self, run_id: str, step_id: str, decision: str) -> None:
        """The owner's decision for the step's current gate revision. A resolved gate or one past its deadline refuses it
        (no silent no-op); the gate row lock orders it against gate_resolve, and `at` is the reading the deadline was
        checked against."""
        with self._tx() as c:
            row = c.execute(f"SELECT r.plan, s.revision FROM {SCHEMA}.runs r JOIN {SCHEMA}.steps s USING (run_id) "
                            "WHERE r.run_id = %s AND s.step_id = %s", (run_id, step_id)).fetchone()
            if row is None:
                raise LookupError(f"unknown run or step {run_id}/{step_id}")
            if Plan.model_validate(row[0]).step(step_id).gate is None:
                raise ValueError(f"{step_id} is not a gate")
            g = c.execute(f"SELECT status, deadline_at, clock_timestamp() FROM {SCHEMA}.gates WHERE run_id = %s "
                          "AND step_id = %s AND revision = %s FOR UPDATE", (run_id, step_id, row[1])).fetchone()
            if g is not None and g[0] != "waiting":
                raise ValueError(f"gate {run_id}/{step_id} revision {row[1]} is {g[0]}")
            if g is not None and g[2] > g[1]:
                raise ValueError(f"gate {run_id}/{step_id} revision {row[1]} passed its deadline {g[1].isoformat()}: "
                                 "the default applies")
            c.execute(f"INSERT INTO {SCHEMA}.decisions (run_id, step_id, revision, decision, at) VALUES (%s, %s, %s, %s, "
                      "coalesce(%s::timestamptz, clock_timestamp())) ON CONFLICT (run_id, step_id, revision) DO UPDATE SET "
                      "decision = EXCLUDED.decision, at = EXCLUDED.at", (run_id, step_id, row[1], decision, g and g[2]))
            c.execute("SELECT pg_notify(%s, %s)", (CHANNEL, run_id))

    def replan(self, run_id: str, plan: Plan) -> tuple[int, list[str]]:
        """A new revision under the run-row lock (FOR UPDATE waits out every fenced transaction in flight): changed
        steps and their dependents restart under it; their waiting gates are superseded."""
        with self._tx() as c:
            row = c.execute(f"SELECT plan, revision, status FROM {SCHEMA}.runs WHERE run_id = %s FOR UPDATE",
                            (run_id,)).fetchone()
            if row is None:
                raise LookupError(f"unknown run {run_id}")
            if row[2] == "cancelled":
                raise ValueError(f"run {run_id} is cancelled")
            changed, revision = affected(Plan.model_validate(row[0]), plan), row[1] + 1
            c.execute(f"UPDATE {SCHEMA}.runs SET plan = %s::jsonb, revision = %s, status = 'running' WHERE run_id = %s",
                      (plan.model_dump_json(), revision, run_id))
            for sid in changed:
                c.execute(f"INSERT INTO {SCHEMA}.steps (run_id, step_id, revision) VALUES (%s, %s, %s) "
                          "ON CONFLICT (run_id, step_id) DO UPDATE SET revision = EXCLUDED.revision, attempt = 1, "
                          "status = 'pending', sha = NULL", (run_id, sid, revision))
            c.execute(f"DELETE FROM {SCHEMA}.steps WHERE run_id = %s AND NOT (step_id = ANY(%s))",
                      (run_id, [s.id for s in plan.steps]))
            c.execute(f"UPDATE {SCHEMA}.gates SET status = 'superseded' WHERE run_id = %s AND step_id = ANY(%s) "
                      "AND status = 'waiting'", (run_id, changed))
            c.execute(f"INSERT INTO {SCHEMA}.revisions (run_id, revision, steps) VALUES (%s, %s, %s)",
                      (run_id, revision, changed))
            self.rec.commit_revision(run_id, revision, changed)   # while the run row is locked (contract §5.5)
            c.execute("SELECT pg_notify(%s, %s)", (CHANNEL, run_id))
        return revision, changed

    def run_status(self, run_id: str) -> str:
        row = self._conn().execute(
            f"SELECT r.status, EXISTS (SELECT 1 FROM {SCHEMA}.gates g JOIN {SCHEMA}.steps s ON s.run_id = g.run_id AND "
            f"s.step_id = g.step_id AND s.revision = g.revision WHERE g.run_id = r.run_id AND g.status = 'waiting') "
            f"FROM {SCHEMA}.runs r WHERE r.run_id = %s", (run_id,)).fetchone()
        if row is None:
            raise LookupError(f"unknown run {run_id}")
        return "waiting" if row[0] == "running" and row[1] else row[0]

    def replay_rows(self, run_id: str) -> tuple[RunView, dict[str, str], dict[tuple[str, str], dict]]:
        """The run, the decisions of its resolved current gates, and every `ok` journal response."""
        view, c = self.load(run_id), self._conn()
        gates = dict(c.execute(f"SELECT g.step_id, g.decision FROM {SCHEMA}.gates g JOIN {SCHEMA}.steps s ON s.run_id = "
                               "g.run_id AND s.step_id = g.step_id AND s.revision = g.revision WHERE g.run_id = %s "
                               "AND g.status = 'resolved'", (run_id,)).fetchall())
        journal = {(k, dg): r for k, dg, r in c.execute(f"SELECT call_key, input_digest, response FROM {SCHEMA}.journal "
                                                        "WHERE run_id = %s AND state = 'ok'", (run_id,)).fetchall()}
        return view, gates, journal

    def events(self, run_id: str) -> list[dict]:
        rows = self._conn().execute(f"SELECT kind, actor, detail, at FROM {SCHEMA}.events WHERE run_id = %s ORDER BY id",
                                    (run_id,)).fetchall()
        return [{"kind": k, "actor": a, "detail": dt, "at": at} for k, a, dt, at in rows]

    def gate_outcome(self, run_id: str, step_id: str) -> tuple[str, str] | None:
        row = self._conn().execute(f"SELECT decision, reason FROM {SCHEMA}.gates WHERE run_id = %s AND step_id = %s "
                                   "AND status = 'resolved' ORDER BY revision DESC LIMIT 1", (run_id, step_id)).fetchone()
        return None if row is None else (row[0], row[1])

    def terminate_lease(self, worker_id: str) -> tuple[int, datetime]:
        """c6 lease-kill: pg_terminate_backend on the worker's lease connection (waits up to 5 s for it to end)."""
        return self._conn().execute(
            "SELECT count(*) FILTER (WHERE pg_terminate_backend(pid, 5000)), clock_timestamp() FROM pg_stat_activity "
            "WHERE application_name = %s AND datname = current_database()", (f"rc-lease:{worker_id}",)).fetchone()


class PgLease:
    """The lease connection (items 1 and 9): run locks, slot locks and the liveness probe on ONE session, named
    `rc-lease:<worker>` so the lease-kill scenario can find it. Any failed statement raises LeaseLost."""

    def __init__(self, url: str, worker_id: str):
        self.conn = connect(url, f"rc-lease:{worker_id}", timeout_ms=5000)

    def _one(self, sql: str, params: tuple = ()) -> Any:
        import psycopg

        try:
            return self.conn.execute(sql, params).fetchone()[0]
        except psycopg.Error as e:
            raise LeaseLost(f"{type(e).__name__}: {e}".strip()) from e

    def try_lock_run(self, run_id: str) -> bool:
        return self._one("SELECT pg_try_advisory_lock(hashtextextended(%s, 0))", (run_id,))

    def unlock_run(self, run_id: str) -> None:
        if not self._one("SELECT pg_advisory_unlock(hashtextextended(%s, 0))", (run_id,)):
            raise RuntimeError(f"run lock {run_id} was not held by this session")

    def try_slot(self, cls: str, n: int) -> bool:
        return self._one("SELECT pg_try_advisory_lock(hashtext(%s), %s::int)", (f"{SCHEMA}.slot.{cls}", n))

    def release_slot(self, cls: str, n: int) -> None:
        if not self._one("SELECT pg_advisory_unlock(hashtext(%s), %s::int)", (f"{SCHEMA}.slot.{cls}", n)):
            raise RuntimeError(f"slot {cls}/{n} was not held by this session")

    def probe(self) -> None:
        self._one("SELECT 1")
