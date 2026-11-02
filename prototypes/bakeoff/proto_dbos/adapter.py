"""Runner-side `Adapter` (contract §5.6) for the DBOS prototype.

It never launches DBOS: it talks to the system database through `DBOSClient` (enqueue, send, list steps) and to the
prototype's own tables through psycopg. Workers (`proto_dbos.worker`) do the durable execution. dbos and psycopg are
imported lazily so this module imports in an environment without the `bakeoff-dbos` extra.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Literal

from harness.digest import sha256_hex
from harness.fakes import artifact_bytes
from harness.plan import Plan
from harness.recorder import PgRecorder

from .store import QUEUES, SCHEMA, app_version, connect, lock_run, migrate, sa_url


def _runnable(plan: Plan, outcome: dict[str, str | None]) -> bool:
    """True if some step is unfinished and not blocked behind a rejected one (so it is running or can still start)."""
    blocked = {k for k, o in outcome.items() if o == "rejected"}
    for s in plan.steps:  # declaration order is topological
        if blocked & set(s.needs):
            blocked.add(s.id)
    return any(o is None and k not in blocked for k, o in outcome.items())


class DbosAdapter:
    name: Literal["dbos"] = "dbos"

    def __init__(self) -> None:
        self.env: dict[str, str] = {}
        self._client: Any = None
        self._rec: PgRecorder | None = None

    # ---- plumbing
    @property
    def db(self) -> str:
        return self.env["BAKEOFF_DB_URL"]

    @property
    def rec(self) -> PgRecorder:
        if self._rec is None:
            self._rec = PgRecorder(self.db, Path(self.env["BAKEOFF_ART_DIR"]))
        return self._rec

    @property
    def client(self) -> Any:
        if self._client is None:
            from dbos import DBOSClient

            self._client = DBOSClient(system_database_url=sa_url(self.env["BAKEOFF_DBOS_SYS_URL"]))
        return self._client

    def enqueue(self, name: str, queue: str, workflow_id: str, *args: Any) -> None:
        self.client.enqueue(
            {"workflow_name": name, "queue_name": queue, "workflow_id": workflow_id, "app_version": app_version()}, *args
        )

    def sql(self, query: str, params: tuple = (), *, sys: bool = False) -> list[tuple]:
        """Read-only helper for criteria: our own database, or the DBOS system database with sys=True."""
        import psycopg

        with psycopg.connect(self.env["BAKEOFF_DBOS_SYS_URL"] if sys else self.db, autocommit=True) as c:
            return c.execute(query, params).fetchall()

    def kick(self, run_id: str) -> None:
        """Ask a worker to reconcile the run (a uniquely named workflow on the `control` queue)."""
        with connect(self.db) as c:
            seq = c.execute(
                f"UPDATE {SCHEMA}.runs SET recon_seq = recon_seq + 1 WHERE run_id = %s RETURNING recon_seq", (run_id,)
            ).fetchone()[0]
        self.enqueue("reconcile_workflow", "control", f"{run_id}:reconcile:{seq}", run_id)

    # ---- Adapter protocol
    def setup(self, env: dict[str, str]) -> None:
        from dbos import DBOS

        self.env = dict(env)
        self._client = self._rec = None
        migrate(self.db, upto=1)
        DBOS.migrate(sa_url(env["BAKEOFF_DBOS_SYS_URL"]))  # DBOS creates and versions its own schema, in its own database
        for name, cfg in QUEUES.items():
            self.client.register_queue(name, **cfg)

    def worker_argv(self) -> list[str]:
        return [sys.executable, "-m", "proto_dbos.worker"]

    def _create(self, run_id: str, plan: Plan, mode: str, reuse: dict[str, str | None] | None = None) -> None:
        with connect(self.db) as c:
            c.execute(
                f"INSERT INTO {SCHEMA}.runs (run_id, revision, plan, mode) VALUES (%s, 1, %s::jsonb, %s)",
                (run_id, plan.model_dump_json(), mode),
            )
            for s in plan.steps:
                reused = s.id in (reuse or {})
                c.execute(
                    f"INSERT INTO {SCHEMA}.steps (run_id, step_id, req_rev, done_rev, sha, outcome) VALUES (%s,%s,1,%s,%s,%s)",
                    (run_id, s.id, 1 if reused else None, (reuse or {}).get(s.id), "ok" if reused else None),
                )
        self.rec.commit_revision(run_id, 1, [s.id for s in plan.steps])

    def submit(self, run_id: str, plan: Plan) -> None:
        self._create(run_id, plan, "reconcile")
        self.kick(run_id)

    def submit_dag(self, run_id: str, plan: Plan) -> None:
        """Criterion 8: the same plan driven by one `dag_workflow` that waits with `DBOS.wait_first`."""
        self._create(run_id, plan, "wait_first")
        self.enqueue("dag_workflow", "control", f"{run_id}:dag", run_id)

    def decide_gate(self, run_id: str, step_id: str, decision: Literal["approve", "reject"]) -> None:
        with connect(self.db) as c:
            req = c.execute(
                f"SELECT req_rev FROM {SCHEMA}.steps WHERE run_id = %s AND step_id = %s", (run_id, step_id)
            ).fetchone()[0]
        wid = f"{run_id}:{req}:{step_id}:1"
        self.client.send(wid, decision, topic=f"gate:{run_id}:{req}:{step_id}", idempotency_key=f"decide:{wid}")

    def replan(self, run_id: str, plan: Plan) -> int:
        with connect(self.db) as c:
            rev, old_json, _ = lock_run(c, run_id)
            old = Plan.model_validate(old_json)
            old_specs = {s.id: s for s in old.steps}
            invalid = {s.id for s in plan.steps if s.id not in old_specs or s != old_specs[s.id]}
            grew = True
            while grew:  # dependents of a replaced step are replaced too
                grew = False
                for s in plan.steps:
                    if s.id not in invalid and invalid & set(s.needs):
                        invalid.add(s.id)
                        grew = True
            new = rev + 1
            stale = [
                f"{run_id}:{r}:{sid}:1"
                for sid, r in c.execute(
                    f"SELECT step_id, req_rev FROM {SCHEMA}.steps WHERE run_id = %s AND step_id = ANY(%s)",
                    (run_id, sorted(invalid)),
                ).fetchall()
            ]
            c.execute(
                f"UPDATE {SCHEMA}.runs SET revision = %s, plan = %s::jsonb, to_cancel = to_cancel || %s WHERE run_id = %s",
                (new, plan.model_dump_json(), stale, run_id),
            )
            for sid in sorted(invalid):
                c.execute(
                    f"INSERT INTO {SCHEMA}.steps (run_id, step_id, req_rev) VALUES (%s,%s,%s) ON CONFLICT (run_id, step_id) "
                    f"DO UPDATE SET req_rev = %s, done_rev = NULL, sha = NULL, outcome = NULL",
                    (run_id, sid, new, new),
                )
            c.execute(  # a waiting gate of a replaced step is superseded; the new revision announces its own
                f"UPDATE {SCHEMA}.gates SET status = 'superseded' WHERE run_id = %s AND step_id = ANY(%s) AND status = 'waiting'",
                (run_id, sorted(invalid)),
            )
            self.rec.commit_revision(run_id, new, sorted(invalid))  # committed while the run row is still locked
        self.kick(run_id)
        return new

    def fork(self, run_id: str, new_run_id: str, from_step: str) -> dict[str, str | None]:
        """Criterion 9: a new run that reuses every step outside `from_step` and its dependents, by artifact hash."""
        with connect(self.db) as c:
            _, plan_json, _ = lock_run(c, run_id)
            plan = Plan.model_validate(plan_json)
            shas = dict(c.execute(f"SELECT step_id, sha FROM {SCHEMA}.steps WHERE run_id = %s AND outcome = 'ok'", (run_id,)))
        redo = {from_step}
        for s in plan.steps:  # plan order is topological (Plan validates the DAG; the loader keeps declaration order)
            if redo & set(s.needs):
                redo.add(s.id)
        reuse = {k: v for k, v in shas.items() if k not in redo}
        art = Path(self.env["BAKEOFF_ART_DIR"])
        for step, sha in ((k, v) for k, v in reuse.items() if v and plan.step(k).calls):  # gates/effects have no file
            data = (art / run_id / f"{step}.json").read_bytes()
            if sha256_hex(data) != sha:
                raise RuntimeError(f"artifact {run_id}/{step}.json does not match its recorded sha256")
            (art / new_run_id).mkdir(parents=True, exist_ok=True)
            (art / new_run_id / f"{step}.json").write_bytes(data)
        self._create(new_run_id, plan, "reconcile", reuse)
        self.kick(new_run_id)
        return reuse

    def status(self, run_id: str) -> Literal["running", "waiting", "succeeded", "failed", "cancelled"]:
        with connect(self.db) as c:
            steps = c.execute(f"SELECT step_id, outcome FROM {SCHEMA}.steps WHERE run_id = %s", (run_id,)).fetchall()
            plan_row = c.execute(f"SELECT plan FROM {SCHEMA}.runs WHERE run_id = %s", (run_id,)).fetchone()
            waiting = c.execute(f"SELECT 1 FROM {SCHEMA}.gates WHERE run_id = %s AND status = 'waiting'", (run_id,)).fetchone()
        outcomes = [r[1] for r in steps]
        if "rejected" in outcomes and not _runnable(Plan.model_validate(plan_row[0]), dict(steps)):
            return "cancelled"  # only when nothing else is still runnable or in flight (other branches keep spending)
        if outcomes and all(o == "ok" for o in outcomes):
            return "succeeded"
        failed = self.client.list_workflows(
            workflow_id_prefix=f"{run_id}:",
            status=["ERROR", "MAX_RECOVERY_ATTEMPTS_EXCEEDED"],
            load_input=False,
            load_output=False,
        )
        if failed:
            return "failed"
        return "waiting" if waiting else "running"

    def replay_offline(self, run_id: str, art_dir: Path) -> None:
        """Re-derive every artifact from the recorded DBOS step outputs (no FakeDriver, no latency, no worker)."""
        with connect(self.db) as c:
            _, plan_json, _ = lock_run(c, run_id)
            state = {
                r[0]: r[1:]
                for r in c.execute(f"SELECT step_id, req_rev, sha FROM {SCHEMA}.steps WHERE run_id = %s", (run_id,)).fetchall()
            }
        plan, shas = Plan.model_validate(plan_json), {}
        for s in plan.steps:  # declaration order is topological for the shared plan
            if not s.calls:
                if state[s.id][1]:  # a gate's digest is an input of its dependents
                    shas[s.id] = state[s.id][1]
                continue
            steps = self.client.list_workflow_steps(f"{run_id}:{state[s.id][0]}:{s.id}:1")
            responses = [x["output"] for x in sorted(steps, key=lambda x: x["function_id"]) if x["function_name"] == "call"]
            data = artifact_bytes(s.id, {n: shas[n] for n in s.needs if n in shas}, responses)
            out = art_dir / run_id / f"{s.id}.json"
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(data)
            shas[s.id] = sha256_hex(data)

    def extra_criteria(self) -> dict:
        from .criteria import EXTRA

        return EXTRA


ADAPTER = DbosAdapter()
