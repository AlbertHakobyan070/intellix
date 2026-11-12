"""DBOS worker process: the TRD "DBOS mapping" on the bake-off plan.

    python -m proto_dbos.worker [--exit-after-launch]

* one `@DBOS.workflow` per step attempt, started under `SetWorkflowID("<run>:<rev>:<step>:<attempt>")` on a queue per
  resource class;
* every FakeDriver call is a `@DBOS.step` that records the response, the charge and its own `calls_done` row in ONE
  transaction, then hits `kill.point("call.committed")`; a re-run after a crash finds `calls_done` and issues nothing;
* the branch-local gate is `DBOS.recv(topic="gate:<id>", timeout)`; the owner's decision is `DBOS.send` (adapter side);
* each step workflow ends with `reconcile`, a step that takes `SELECT ... FOR UPDATE` on the run row;
* executor id = worker id, so two live workers never share one. A dead executor's work is taken over by the surviving
  workers (`_reaper`), liveness being a Postgres advisory lock held on a connection for the worker's lifetime.
Env: BAKEOFF_DB_URL, BAKEOFF_DBOS_SYS_URL, BAKEOFF_WORKER_ID, BAKEOFF_TIME_SCALE, BAKEOFF_KILL_AT, BAKEOFF_ART_DIR.
"""

from __future__ import annotations

import os
import sys
import threading
import time
from decimal import Decimal

from dbos import DBOS, DBOSConfig, SetWorkflowID
from harness import kill
from harness.digest import canonical, sha256_hex
from harness.fakes import FakeDriver, artifact_bytes, call_key
from harness.plan import Plan, StepSpec
from harness.recorder import PgRecorder

from .store import QUEUES, SCHEMA, app_version, connect, lock_run, sa_url

WORKER = os.environ["BAKEOFF_WORKER_ID"]
SCALE = float(os.environ["BAKEOFF_TIME_SCALE"])
DB = os.environ["BAKEOFF_DB_URL"]
REC = PgRecorder.from_env()

DBOS(
    config=DBOSConfig(
        name="bakeoff",
        system_database_url=sa_url(os.environ["BAKEOFF_DBOS_SYS_URL"]),
        executor_id=WORKER,
        application_version=app_version(),
        enable_otlp=False,
        log_level="WARNING",
    )
)


def queue_for(st: StepSpec) -> str:
    if st.gate:
        return "gate"
    return "argus" if any(c.external for c in st.calls) else "batch"


class _Driver(FakeDriver):
    def _issue(self, *a):  # the harness has no public hook between "recorded" and "sleeping"
        out = super()._issue(*a)
        kill.point("call.issued")
        return out


@DBOS.step(name="inputs")
def _inputs(run_id: str, needs: list[str]) -> dict[str, str]:
    with connect(DB) as c:
        rows = c.execute(
            f"SELECT step_id, sha FROM {SCHEMA}.steps WHERE run_id = %s AND step_id = ANY(%s) AND sha IS NOT NULL",
            (run_id, needs),
        ).fetchall()
    return dict(rows)


@DBOS.step(name="event")
def _event(run_id: str, step_id: str, attempt: int, event: str, point: str | None = None) -> None:
    REC.step_event(run_id, step_id, attempt, event, WORKER)  # type: ignore[arg-type]
    if point:
        kill.point(point)


@DBOS.step(name="call")
def _call(run_id: str, rev: int, step_id: str, seq: int, ins: dict[str, str], spec: dict) -> dict:
    """Issue one call at most once per (call key, input digest), whatever the revision or executor.

    A transaction-scoped advisory lock on the revisionless key is held from the lookup to the commit, so a second attempt
    (a replanned revision, or a second executor running the same workflow) waits for the first and then reads its row
    instead of issuing and charging again. A changed input digest is a different call and gets its own row.
    """
    key = call_key(run_id, step_id, seq)
    jkey = f"{key}:{sha256_hex(canonical(ins))}"
    lookup = f"SELECT response FROM {SCHEMA}.calls_done WHERE call_key = %s"
    with connect(DB) as c:  # one transaction: lock, lookup, issue, response + charge
        c.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (f"call:{jkey}",))
        row = c.execute(lookup, (jkey,)).fetchone()
        if row:  # committed before a crash, by an earlier revision or by another executor
            return row[0]
        st = StepSpec.model_validate(spec).model_copy(update={"needs": []})
        drv = _Driver(Plan(plan_id="one", gate_timeout_s=0, steps=[st]), REC, worker_id=WORKER, time_scale=SCALE)
        resp = drv.call(run_id, step_id, seq, input_digests=ins)
        kill.point("call.returned")
        usd = Decimal("0.010000") if resp["kind"] == "llm" else Decimal("0.001000")
        ins_sql = f"INSERT INTO {SCHEMA}.calls_done (call_key, response) VALUES (%s, %s::jsonb) ON CONFLICT DO NOTHING"
        if c.execute(ins_sql, (jkey, _json(resp))).rowcount == 1:
            REC.charge(run_id, key, usd, WORKER, conn=c)
        else:  # lost a race the lock should have prevented: take the winner's response, charge nothing
            resp = c.execute(lookup, (jkey,)).fetchone()[0]
    kill.point("call.committed")
    return resp


def _json(obj) -> str:
    import json

    return json.dumps(obj)


@DBOS.step(name="finish")
def _finish(run_id: str, rev: int, step_id: str, attempt: int, ins: dict[str, str], responses: list[dict]) -> bool:
    """Write the artifact unless a replan superseded this attempt; the run-row lock orders it against `replan`."""
    with connect(DB) as c:
        cur, _, _ = lock_run(c, run_id)
        req, done = c.execute(
            f"SELECT req_rev, done_rev FROM {SCHEMA}.steps WHERE run_id = %s AND step_id = %s", (run_id, step_id)
        ).fetchone()
        if req != rev:
            return False
        if done is None:
            sha = REC.write_artifact(
                run_id, rev, step_id, attempt, f"{step_id}.json", artifact_bytes(step_id, ins, responses), WORKER, conn=c
            )
            c.execute(
                f"UPDATE {SCHEMA}.steps SET done_rev = %s, sha = %s, outcome = 'ok' WHERE run_id = %s AND step_id = %s",
                (cur, sha, run_id, step_id),
            )
    return True


@DBOS.step(name="gate_open")
def _gate_open(run_id: str, step_id: str, gate_id: str) -> None:
    with connect(DB) as c:
        if c.execute(f"SELECT 1 FROM {SCHEMA}.gates WHERE gate_id = %s", (gate_id,)).fetchone():
            return  # re-entered after a crash: already announced
    REC.step_event(run_id, step_id, 1, "gate_waiting", WORKER)
    with connect(DB) as c:
        c.execute(
            f"INSERT INTO {SCHEMA}.gates (gate_id, run_id, step_id, status) VALUES (%s,%s,%s,'waiting') ON CONFLICT DO NOTHING",
            (gate_id, run_id, step_id),
        )


@DBOS.step(name="gate_close")
def _gate_close(run_id: str, rev: int, step_id: str, gate_id: str, decision: str, reason: str) -> bool:
    with connect(DB) as c:
        cur, _, _ = lock_run(c, run_id)
        req, done = c.execute(
            f"SELECT req_rev, done_rev FROM {SCHEMA}.steps WHERE run_id = %s AND step_id = %s", (run_id, step_id)
        ).fetchone()
        if req != rev:
            return False
        c.execute(
            f"UPDATE {SCHEMA}.gates SET status = 'resolved', decision = %s, reason = %s WHERE gate_id = %s",
            (decision, reason, gate_id),
        )
        if done is None:  # the gate's digest is what downstream artifacts list under `inputs` (contract §4)
            sha = sha256_hex(canonical({"step": step_id, "decision": decision}))
            c.execute(
                f"UPDATE {SCHEMA}.steps SET done_rev = %s, sha = %s, outcome = %s WHERE run_id = %s AND step_id = %s",
                (cur, sha, "ok" if decision == "approve" else "rejected", run_id, step_id),
            )
    REC.step_event(run_id, step_id, 1, "gate_resolved", WORKER)
    return True


@DBOS.step(name="effect")
def _effect(run_id: str, rev: int, step_id: str, key_template: str) -> bool:
    """At most once: the dedupe row and the effect row commit in one transaction."""
    key = key_template.format(run_id=run_id)
    kill.point("effect.before")
    with connect(DB) as c:
        cur, _, _ = lock_run(c, run_id)
        req, done = c.execute(
            f"SELECT req_rev, done_rev FROM {SCHEMA}.steps WHERE run_id = %s AND step_id = %s", (run_id, step_id)
        ).fetchone()
        if req != rev:
            return False
        if c.execute(f"INSERT INTO {SCHEMA}.effects_done (effect_key) VALUES (%s) ON CONFLICT DO NOTHING", (key,)).rowcount:
            REC.effect(run_id, key, WORKER, conn=c)
        if done is None:
            c.execute(
                f"UPDATE {SCHEMA}.steps SET done_rev = %s, outcome = 'ok' WHERE run_id = %s AND step_id = %s",
                (cur, run_id, step_id),
            )
    kill.point("effect.after")
    return True


@DBOS.step(name="reconcile")
def reconcile(run_id: str) -> dict:
    """Run-row lock -> schedule (pure function of the rows) -> actions. Starts are idempotent by workflow id."""
    with connect(DB) as c:
        rev, plan_json, mode = lock_run(c, run_id)
        with REC.drive(run_id, WORKER):  # opened after the lock is held, closed before it is released
            if mode != "reconcile":
                return {"start": [], "cancel": []}
            plan = Plan.model_validate(plan_json)
            adopted, to_cancel = c.execute(
                f"SELECT adopted_rev, to_cancel FROM {SCHEMA}.runs WHERE run_id = %s", (run_id,)
            ).fetchone()
            cancel: list[str] = []
            if adopted < rev:  # consumed by `_adopt` after the cancels ran, so a crash in between cancels again
                kill.point("replan.committed")
                cancel = list(to_cancel)
            state = {
                r[0]: r[1:]
                for r in c.execute(
                    f"SELECT step_id, req_rev, done_rev, outcome FROM {SCHEMA}.steps WHERE run_id = %s", (run_id,)
                ).fetchall()
            }
            start = [
                {
                    "rev": state[s.id][0],
                    "step": s.id,
                    "attempt": 1,
                    "queue": queue_for(s),
                    "spec": s.model_dump(),
                    "gate_timeout_s": plan.gate_timeout_s,
                }
                for s in plan.steps
                if state[s.id][1] is None and all(state[n][1] is not None and state[n][2] == "ok" for n in s.needs)
            ]
            return {"start": start, "cancel": cancel, "adopt": rev if adopted < rev else None}


@DBOS.step(name="cancel")
def _cancel(wid: str) -> bool:
    if DBOS.get_workflow_status(wid) is None:
        return False
    DBOS.cancel_workflow(wid)
    return True


@DBOS.step(name="adopt")
def _adopt(run_id: str, rev: int, cancelled: list[str]) -> None:
    with connect(DB) as c:
        c.execute(
            f"UPDATE {SCHEMA}.runs SET adopted_rev = GREATEST(adopted_rev, %s), "
            f"to_cancel = ARRAY(SELECT unnest(to_cancel) EXCEPT SELECT unnest(%s::text[])) WHERE run_id = %s",
            (rev, cancelled, run_id),
        )


def _launch(run_id: str, actions: dict) -> list:
    for wid in actions["cancel"]:
        _cancel(wid)
    if actions.get("adopt"):
        _adopt(run_id, actions["adopt"], actions["cancel"])
    handles = []
    for a in actions["start"]:
        with SetWorkflowID(f"{run_id}:{a['rev']}:{a['step']}:{a['attempt']}"):
            handles.append(
                DBOS.retrieve_queue(a["queue"]).enqueue(
                    step_workflow, run_id, a["rev"], a["step"], a["attempt"], a["spec"], a["gate_timeout_s"]
                )
            )
    return handles


@DBOS.workflow(name="reconcile_workflow")
def reconcile_workflow(run_id: str) -> None:
    _launch(run_id, reconcile(run_id))


@DBOS.workflow(name="step_workflow")
def step_workflow(run_id: str, rev: int, step_id: str, attempt: int, spec: dict, gate_timeout_s: int) -> None:
    with REC.drive(run_id, WORKER):  # contract §5.3: the whole section in which this worker drives the run
        st = StepSpec.model_validate(spec)
        ins = _inputs(run_id, list(st.needs))
        _event(run_id, step_id, attempt, "started", "step.started")
        if st.gate:
            gid = f"{run_id}:{rev}:{step_id}"
            _gate_open(run_id, step_id, gid)
            # the kill point sits while the recv is blocked; recv records its deadline durably before it blocks
            threading.Timer(1.0, kill.point, ("gate.waiting",)).start()
            msg = DBOS.recv(topic=f"gate:{gid}", timeout_seconds=gate_timeout_s)
            decision, reason = (msg, "owner") if msg in ("approve", "reject") else (st.gate.default_on_timeout, "timeout")
            ok = _gate_close(run_id, rev, step_id, gid, decision, reason)
        elif st.effect:
            ok = _effect(run_id, rev, step_id, st.effect.effect_key)
        else:
            responses = [_call(run_id, rev, step_id, seq, ins, spec) for seq in range(1, len(st.calls) + 1)]
            ok = _finish(run_id, rev, step_id, attempt, ins, responses)
        if ok:  # a superseded attempt ends here: its replacement is scheduled by the replan's reconcile
            _event(run_id, step_id, attempt, "finished", "step.finished")
            _launch(run_id, reconcile(run_id))


@DBOS.step(name="dag_trace")
def _trace(run_id: str, seq: int, step_id: str) -> None:
    with connect(DB) as c:
        c.execute(
            f"INSERT INTO {SCHEMA}.dag_trace (run_id, seq, step_id, worker_id) VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING",
            (run_id, seq, step_id, WORKER),
        )


@DBOS.step(name="load_plan")
def _load_plan(run_id: str) -> dict:
    with connect(DB) as c:
        return lock_run(c, run_id)[1]


@DBOS.workflow(name="dag_workflow")
def dag_workflow(run_id: str) -> list[str]:
    """Criterion 8: a dynamic DAG driven by `DBOS.wait_first` (a recorded step), so a recovery replays the same order."""
    with REC.drive(run_id, WORKER):  # contract §5.3
        plan = Plan.model_validate(_load_plan(run_id))
        pending, launched, order = {}, set(), []
        while len(order) < len(plan.steps):
            for s in plan.steps:  # deterministic order
                if s.id not in launched and all(n in order for n in s.needs):
                    launched.add(s.id)
                    a = {
                        "rev": 1,
                        "step": s.id,
                        "attempt": 1,
                        "queue": queue_for(s),
                        "spec": s.model_dump(),
                        "gate_timeout_s": plan.gate_timeout_s,
                    }
                    pending[f"{run_id}:1:{s.id}:1"] = s.id
                    _launch(run_id, {"cancel": [], "start": [a]})
            first = DBOS.wait_first([DBOS.retrieve_workflow(w) for w in pending])
            step = pending.pop(first.workflow_id)
            order.append(step)
            _trace(run_id, len(order), step)
        return order


def _reaper() -> None:
    """Take over the pending work of executors whose advisory lock nobody holds (their process is gone)."""
    import psycopg

    with psycopg.connect(DB, autocommit=True) as c:
        while True:
            time.sleep(1.0)
            others = {w.executor_id for w in DBOS.list_workflows(status="PENDING", load_input=False, load_output=False)}
            for ex in sorted(others - {WORKER, None}):
                if c.execute("SELECT pg_try_advisory_lock(hashtextextended(%s, 0))", (f"exec:{ex}",)).fetchone()[0]:
                    c.execute("SELECT pg_advisory_unlock(hashtextextended(%s, 0))", (f"exec:{ex}",))
                    DBOS._recover_pending_workflows([ex])


def _watchdog(alive, interval: float = 1.0, die=os._exit) -> None:
    """Exit when the liveness connection is gone: its advisory lock is released with it, so another executor may recover
    this worker's workflows and two executors must never run the same one. (ponytail: a silent network hang is not seen.)"""
    while True:
        time.sleep(interval)
        try:
            alive.execute("SELECT 1")
        except Exception:  # noqa: BLE001 - any failure of the lease connection means the lease is lost
            die(70)
            return


def main() -> None:
    import psycopg

    alive = psycopg.connect(DB, autocommit=True)  # held until this process dies: the liveness signal
    alive.execute("SELECT pg_advisory_lock(hashtextextended(%s, 0))", (f"exec:{WORKER}",))
    DBOS.launch()
    for name, cfg in QUEUES.items():  # queues live in the system database and need a launched DBOS
        DBOS.register_queue(name, **cfg)
    if "--exit-after-launch" in sys.argv:
        DBOS.destroy()
        return
    threading.Thread(target=_watchdog, args=(alive,), daemon=True).start()
    threading.Thread(target=_reaper, daemon=True).start()
    threading.Event().wait()


if __name__ == "__main__":
    main()
