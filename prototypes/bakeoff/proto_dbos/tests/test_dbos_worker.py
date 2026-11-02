"""Hermetic regressions for the worker (M0 review findings 1, 2, 7, 8, 12, 22, 30, 33), against a stubbed `dbos` module and an
in-memory stand-in for the few SQL statements the worker issues (no Postgres, no DBOS)."""

import contextlib
import importlib
import sys
import types

import pytest
from harness.digest import canonical, sha256_hex
from harness.plan import CallSpec, GateSpec, Plan, StepSpec

RUN = "r1"


class Res:
    def __init__(self, rows=(), rowcount=-1):
        self.rows, self.rowcount = list(rows), rowcount

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def fetchall(self):
        return self.rows


class FakePg:
    """calls_done / steps / runs rows plus a log of every statement."""

    def __init__(self):
        self.calls_done: dict[str, dict] = {}
        self.run = {"revision": 1, "plan": {}, "mode": "reconcile", "adopted": 1, "to_cancel": []}
        self.steps: dict[str, list] = {}  # step_id -> [req_rev, done_rev, outcome]
        self.log: list[tuple[str, tuple]] = []
        self.on_issue = None  # called while the call is "in the air"

    def connect(self, url):
        return Conn(self)


class Conn:
    def __init__(self, db):
        self.db = db

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params=()):
        db = self.db
        db.log.append((sql, params))
        if "FROM bakeoff_dbos.calls_done" in sql:
            r = db.calls_done.get(params[0])
            return Res([(r,)] if r else [])
        if "INSERT INTO bakeoff_dbos.calls_done" in sql:
            new = params[0] not in db.calls_done
            if new:
                db.calls_done[params[0]] = {"inserted": True}
            return Res(rowcount=int(new))
        if "FROM bakeoff_dbos.runs" in sql and "FOR UPDATE" in sql:
            return Res([(db.run["revision"], db.run["plan"], db.run["mode"])])
        if "SELECT adopted_rev, to_cancel" in sql:
            return Res([(db.run["adopted"], db.run["to_cancel"])])
        if "SELECT req_rev, done_rev FROM" in sql:
            return Res([tuple(db.steps[params[1]][:2])])
        if "SELECT step_id, req_rev, done_rev, outcome" in sql:
            return Res([(k, *v) for k, v in db.steps.items()])
        return Res()


class Rec:
    def __init__(self):
        self.writes, self.charges, self.drive_open = [], [], False

    def write_artifact(self, run_id, revision, step_id, attempt, name, data, worker_id, *, conn=None):
        self.writes.append((revision, step_id))
        return sha256_hex(data)

    def charge(self, run_id, call_key, usd, worker_id, *, conn=None):
        self.charges.append(call_key)

    def step_event(self, *a):
        pass

    @contextlib.contextmanager
    def drive(self, run_id, worker_id):
        self.drive_open = True
        try:
            yield
        finally:
            self.drive_open = False


@pytest.fixture
def w(monkeypatch):
    stub = types.ModuleType("dbos")

    class DBOS:
        def __init__(self, *a, **k):
            pass

        @staticmethod
        def step(**k):
            return lambda f: f

        workflow = step

    class SetWorkflowID:
        def __init__(self, *a):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    stub.DBOS, stub.DBOSConfig, stub.SetWorkflowID = DBOS, dict, SetWorkflowID
    monkeypatch.setitem(sys.modules, "dbos", stub)
    env = {"BAKEOFF_WORKER_ID": "w1", "BAKEOFF_TIME_SCALE": "0", "BAKEOFF_DB_URL": "x", "BAKEOFF_DBOS_SYS_URL": "x"}
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr("proto_dbos.store.sa_url", lambda u: u)
    monkeypatch.delitem(sys.modules, "proto_dbos.worker", raising=False)
    mod = importlib.import_module("proto_dbos.worker")
    db, rec = FakePg(), Rec()
    monkeypatch.setattr(mod, "connect", db.connect)
    monkeypatch.setattr(mod, "REC", rec)
    monkeypatch.setattr(mod.kill, "point", lambda *a: None)
    mod.db, mod.rec = db, rec
    yield mod
    sys.modules.pop("proto_dbos.worker", None)


def _tool_spec(step="s5"):
    return StepSpec(id=step, name=step, needs=[], calls=[CallSpec(kind="tool", latency_s=0)]).model_dump()


def _fake_issue(w, monkeypatch, issued):
    def call(self, run_id, step_id, seq, *, input_digests):
        issued.append(dict(input_digests))
        if w.db.on_issue:
            w.db.on_issue()
        return {"step": step_id, "seq": seq, "kind": "tool", "text": canonical(input_digests)}

    monkeypatch.setattr(w.FakeDriver, "call", call)


# ---- findings 1 and 2
def test_call_takes_the_advisory_lock_before_it_looks_the_row_up(w, monkeypatch):
    _fake_issue(w, monkeypatch, [])
    w._call(RUN, 1, "s5", 1, {"s3": "a"}, _tool_spec())
    sqls = [s for s, _ in w.db.log]
    assert "pg_advisory_xact_lock" in sqls[0] and "calls_done" in sqls[1]


def test_a_rival_commit_during_the_call_is_adopted_not_charged_twice(w, monkeypatch):
    _fake_issue(w, monkeypatch, [])
    key = f"{RUN}:s5:1:{sha256_hex(canonical({'s3': 'a'}))}"
    w.db.on_issue = lambda: w.db.calls_done.update({key: {"won": True}})  # another executor committed first
    out = w._call(RUN, 2, "s5", 1, {"s3": "a"}, _tool_spec())
    assert out == {"won": True} and w.rec.charges == []


def test_a_call_with_changed_inputs_is_not_served_from_the_old_response(w, monkeypatch):
    issued = []
    _fake_issue(w, monkeypatch, issued)
    w._call(RUN, 1, "s5", 1, {"s3": "old"}, _tool_spec())
    out = w._call(RUN, 2, "s5", 1, {"s3": "new"}, _tool_spec())
    assert issued == [{"s3": "old"}, {"s3": "new"}] and "new" in out["text"]


def test_the_same_inputs_in_a_later_revision_reuse_the_row(w, monkeypatch):
    issued = []
    _fake_issue(w, monkeypatch, issued)
    w.db.calls_done[f"{RUN}:s5:1:{sha256_hex(canonical({'s3': 'a'}))}"] = {"done": 1}
    assert w._call(RUN, 2, "s5", 1, {"s3": "a"}, _tool_spec()) == {"done": 1} and issued == []


# ---- finding 22
def test_artifact_records_the_attempts_revision_and_a_superseded_attempt_writes_nothing(w):
    w.db.run["revision"] = 2
    w.db.steps = {"s1": [1, None, None], "s5": [2, None, None]}
    assert w._finish(RUN, 1, "s1", 1, {}, []) is True and w.rec.writes == [(1, "s1")]  # untouched step: its own revision
    assert w._finish(RUN, 1, "s5", 1, {}, []) is False and w.rec.writes == [(1, "s1")]  # superseded: fenced


# ---- finding 33
def test_gate_close_stores_a_digest_so_dependents_list_the_gate_as_input(w):
    w.db.steps = {"s4": [1, None, None]}
    assert w._gate_close(RUN, 1, "s4", f"{RUN}:1:s4", "approve", "owner")
    sql, params = next((s, p) for s, p in w.db.log if "UPDATE bakeoff_dbos.steps SET done_rev" in s)
    assert "sha = %s" in sql and params[1] == sha256_hex(canonical({"step": "s4", "decision": "approve"}))


# ---- findings 8 and 12
def test_step_workflow_runs_inside_a_drive_and_the_gate_id_carries_the_revision(w, monkeypatch):
    seen = {}
    spec = StepSpec(
        id="s4", name="s4", needs=[], gate=GateSpec(kind="approve_l3", branch="A", default_on_timeout="reject")
    ).model_dump()
    monkeypatch.setattr(w, "_inputs", lambda *a: (seen.update(drive=w.rec.drive_open), {})[1])
    monkeypatch.setattr(w, "_event", lambda *a: None)
    monkeypatch.setattr(w, "_gate_open", lambda run_id, step_id, gid: seen.update(open=gid))
    monkeypatch.setattr(w, "_gate_close", lambda run_id, rev, step_id, gid, d, r: True)
    monkeypatch.setattr(w, "_launch", lambda *a: None)
    monkeypatch.setattr(w, "reconcile", lambda *a: {})
    monkeypatch.setattr(w.DBOS, "recv", lambda topic, timeout_seconds: seen.update(topic=topic), raising=False)
    monkeypatch.setattr(w.threading, "Timer", lambda *a: types.SimpleNamespace(start=lambda: None))
    w.step_workflow(RUN, 2, "s4", 1, spec, 5)
    assert seen["drive"] is True and not w.rec.drive_open
    assert seen["open"] == f"{RUN}:2:s4" and seen["topic"] == f"gate:{RUN}:2:s4"


def test_dag_workflow_runs_inside_a_drive(w, monkeypatch):
    seen = {}
    plan = Plan(plan_id="p", gate_timeout_s=1, steps=[StepSpec.model_validate(_tool_spec("a"))])
    monkeypatch.setattr(w, "_load_plan", lambda r: (seen.update(drive=w.rec.drive_open), plan.model_dump())[1])
    monkeypatch.setattr(w, "_launch", lambda *a: None)
    monkeypatch.setattr(w, "_trace", lambda *a: None)
    monkeypatch.setattr(w.DBOS, "retrieve_workflow", lambda wid: types.SimpleNamespace(workflow_id=wid), raising=False)
    monkeypatch.setattr(w.DBOS, "wait_first", lambda hs: hs[0], raising=False)
    assert w.dag_workflow(RUN) == ["a"] and seen["drive"] is True


# ---- finding 30
def test_reconcile_does_not_consume_the_cancel_list_and_adopt_clears_only_what_ran(w, monkeypatch):
    plan = Plan(plan_id="p", gate_timeout_s=1, steps=[StepSpec.model_validate(_tool_spec("s5"))])
    w.db.run.update(revision=2, plan=plan.model_dump(), adopted=1, to_cancel=[f"{RUN}:1:s5:1"])
    w.db.steps = {"s5": [2, None, None]}
    first, second = w.reconcile(RUN), w.reconcile(RUN)  # a crash before the output is recorded re-runs the step
    assert first == second and first["cancel"] == [f"{RUN}:1:s5:1"] and first["adopt"] == 2
    assert not any("UPDATE bakeoff_dbos.runs" in s for s, _ in w.db.log)
    order = []
    monkeypatch.setattr(w, "_cancel", lambda wid: order.append(("cancel", wid)))
    monkeypatch.setattr(w, "_adopt", lambda run_id, rev, cancelled: order.append(("adopt", rev, tuple(cancelled))))
    monkeypatch.setattr(w.DBOS, "retrieve_queue", lambda q: types.SimpleNamespace(enqueue=lambda *a: None), raising=False)
    w._launch(RUN, first)
    assert order == [("cancel", f"{RUN}:1:s5:1"), ("adopt", 2, (f"{RUN}:1:s5:1",))]


# ---- finding 7
def test_watchdog_exits_when_the_lease_connection_is_gone(w):
    class Alive:
        n = 0

        def execute(self, sql):
            self.n += 1
            if self.n == 3:
                raise OSError("terminating connection due to administrator command")

    codes, alive = [], Alive()
    w._watchdog(alive, interval=0, die=codes.append)
    assert codes == [70] and alive.n == 3
