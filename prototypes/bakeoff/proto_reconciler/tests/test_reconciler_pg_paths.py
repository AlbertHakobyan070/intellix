"""Hermetic: store.PgStore and store.PgLease against a recording fake connection (no Postgres).

Checks the transaction shape ADR-0001 item 2 requires: every write begins with `SELECT driver_epoch ... FOR SHARE`; a
foreign epoch rolls back and only then records run.fenced on its own; a cancelled run stops every write but the commit
of a call that already happened; the ledger charge and the artifact row commit inside our transaction (recorder conn=).
The SQL itself runs against Postgres only in the live tests.
"""
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from harness.plan import load_plan
from harness.recorder import PgRecorder
from proto_reconciler import store as store_mod
from proto_reconciler.kernel import Cancelled, DriveId, Fenced, LeaseLost, Superseded
from proto_reconciler.store import PgLease, PgStore

D = DriveId("r", 3, "w1@h:1:3")
NOW = datetime(2026, 11, 3, tzinfo=UTC)


class Cur:
    def __init__(self, rows, rowcount=1):
        self.rows, self.rowcount = list(rows), rowcount

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def fetchall(self):
        return self.rows


class Tx:
    def __init__(self, conn):
        self.conn = conn

    def __enter__(self):
        self.conn.log.append("BEGIN")

    def __exit__(self, exc_type, *a):
        self.conn.log.append("ROLLBACK" if exc_type else "COMMIT")
        return False


class FakeConn:
    """Answers by SQL fragment; logs BEGIN/COMMIT/ROLLBACK and every statement (whitespace-normalised)."""

    closed = broken = False

    def __init__(self, epoch=3, status="running", step=(1, "running"), journal=None, gate_state="waiting", revision=1,
                 owner=None, late=False):
        self.epoch, self.status, self.step, self.journal, self.gate_state = epoch, status, step, journal, gate_state
        self.revision, self.owner, self.late = revision, owner, late
        self.log: list = []
        self.params: list = []

    def transaction(self):
        return Tx(self)

    def execute(self, sql, params=()):
        q = " ".join(sql.split())
        self.log.append(q)
        self.params.append((q, params))
        if q.startswith("SELECT driver_epoch, status FROM reconciler.runs"):
            return Cur([(self.epoch, self.status)])
        if q.startswith("SELECT revision, status FROM reconciler.steps"):
            return Cur([self.step])
        if q.startswith("SELECT step_id, sha FROM reconciler.steps"):
            return Cur([(n, f"sha-{n}") for n in params[1]])
        if q.startswith("SELECT state, epoch, response FROM reconciler.journal"):
            return Cur([self.journal] if self.journal else [])
        if q.startswith("SELECT g.deadline_at"):
            return Cur([(NOW, False, False, self.owner)])
        if q.startswith("SELECT status FROM reconciler.gates"):
            return Cur([(self.gate_state,)])
        if q.startswith("SELECT status, deadline_at, clock_timestamp() FROM reconciler.gates"):
            return Cur([(self.gate_state, NOW, NOW + timedelta(seconds=1 if self.late else -1))])
        if q.startswith("SELECT r.plan, s.revision"):
            return Cur([(load_plan().model_dump(mode="json"), 1)])
        if q.startswith("SELECT state FROM reconciler.outbox"):
            return Cur([("pending",)])
        if q.startswith("UPDATE reconciler.steps SET status = 'done'") and q.endswith("AND status = 'running'"):
            return Cur([], rowcount=1 if self.step == (params[3], "running") else 0)
        if q.startswith("UPDATE reconciler.runs SET status"):
            return Cur([], rowcount=1 if params[2] == self.revision else 0)
        if q.startswith("UPDATE reconciler.gates SET status = 'resolved'"):
            return Cur([], rowcount=1 if self.gate_state == "waiting" else 0)
        return Cur([])


def _store(tmp_path, **kw):
    conn = FakeConn(**kw)
    s = PgStore("postgresql://x", PgRecorder("postgresql://x", tmp_path), "w1")
    s._c = conn
    return s, conn


WRITES = {
    "begin_step": lambda s: s.begin_step(D, "s3", 1, 1, ["s1"]),
    "call_begin": lambda s: s.call_begin(D, "s3", 1, "r:s3:1", "dg"),
    "finish_step": lambda s: s.finish_step(D, "s3", 1, 1, b"{}"),
    "gate_open": lambda s: s.gate_open(D, "s4", 1, 30),
    "gate_announced": lambda s: s.gate_announced(D, "s4", 1),
    "gate_state": lambda s: s.gate_state(D, "s4", 1),
    "gate_resolve": lambda s: s.gate_resolve(D, "s4", 1, "approve", "owner"),
    "outbox_claim": lambda s: s.outbox_claim(D, "s7", 1, "publish:r"),
    "step_done": lambda s: s.step_done(D, "s7", 1, "sha"),
    "step_fail": lambda s: s.step_fail(D, "s7", 1, "boom"),
    "finish": lambda s: s.finish(D, "succeeded", 1),
}


@pytest.mark.parametrize("op", sorted(WRITES))
def test_every_write_transaction_begins_with_the_fence(tmp_path, op):
    s, conn = _store(tmp_path)
    WRITES[op](s)
    assert conn.log[0] == "BEGIN" and conn.log[-1] == "COMMIT", conn.log
    assert conn.log[1] == "SELECT driver_epoch, status FROM reconciler.runs WHERE run_id = %s FOR SHARE"


@pytest.mark.parametrize("op", sorted(WRITES))
def test_a_foreign_epoch_rolls_back_then_records_run_fenced_on_its_own(tmp_path, op):
    s, conn = _store(tmp_path, epoch=4)
    with pytest.raises(Fenced) as e:
        WRITES[op](s)
    assert e.value.current == 4
    assert conn.log[:3] == ["BEGIN", conn.log[1], "ROLLBACK"]           # nothing after the fence in that transaction
    event = "INSERT INTO reconciler.events (run_id, kind, actor, detail) VALUES (%s, %s, %s, %s::jsonb)"
    assert conn.log[3:5] == ["BEGIN", event]
    assert conn.log[-1] == "COMMIT"


@pytest.mark.parametrize("op", sorted(set(WRITES) - {"outbox_done"}))
def test_a_cancelled_run_stops_every_write_but_the_record_of_an_applied_effect(tmp_path, op):
    s, conn = _store(tmp_path, status="cancelled")
    with pytest.raises(Cancelled):
        WRITES[op](s)
    assert conn.log == ["BEGIN", conn.log[1], "ROLLBACK"]


def test_call_commit_records_and_charges_a_call_that_happened_even_after_a_cancel(tmp_path):
    s, conn = _store(tmp_path, status="cancelled")
    s.call_commit(D, "s3", 1, "r:s3:1", "dg", {"text": "t"}, Decimal("0.01"))
    sql = [q for q in conn.log if q not in ("BEGIN", "COMMIT")]
    assert sql[0].endswith("FOR SHARE") and sql[1].startswith("UPDATE reconciler.journal SET state = 'ok'")
    assert sql[2].startswith("INSERT INTO bakeoff.ledger") and conn.log[-1] == "COMMIT"   # the charge, same transaction


def test_an_applied_effect_is_recorded_done_after_a_cancel_and_after_a_replan(tmp_path):
    s, conn = _store(tmp_path, status="cancelled")
    s.outbox_done(D, "s7", 1, "publish:r")
    assert any(q.startswith("UPDATE reconciler.outbox SET state = 'done'") for q in conn.log) and conn.log[-1] == "COMMIT"
    s, conn = _store(tmp_path, step=(2, "pending"))   # replanned during the write: the outbox row still commits done
    with pytest.raises(Superseded):
        s.outbox_done(D, "s7", 1, "publish:r")
    assert any(q.startswith("UPDATE reconciler.outbox SET state = 'done'") for q in conn.log) and conn.log[-1] == "COMMIT"


def test_the_artifact_row_commits_inside_the_fenced_transaction(tmp_path):
    s, conn = _store(tmp_path)
    s.finish_step(D, "s3", 1, 1, b'{"x":1}')
    i = conn.log.index("COMMIT")
    assert any(q.startswith("INSERT INTO bakeoff.writes") for q in conn.log[:i]) and (tmp_path / "r" / "s3.json").exists()


def test_a_superseded_attempt_writes_nothing(tmp_path):
    s, conn = _store(tmp_path, step=(2, "pending"))
    with pytest.raises(Superseded):
        s.finish_step(D, "s3", 1, 1, b"{}")
    assert conn.log[-1] == "ROLLBACK" and not any("bakeoff.writes" in q for q in conn.log)
    assert not (tmp_path / "r" / "s3.json").exists()


def test_finish_of_a_revision_replanned_since_the_schedule_writes_nothing(tmp_path):
    s, conn = _store(tmp_path, revision=2)
    with pytest.raises(Superseded):
        s.finish(D, "succeeded", 1)
    assert conn.log[-1] == "ROLLBACK" and not any(q.startswith("INSERT INTO reconciler.events") for q in conn.log)


def test_call_begin_returns_an_ok_response_and_reissues_an_issued_row_visibly(tmp_path):
    s, conn = _store(tmp_path, journal=("ok", 1, {"text": "paid"}))
    assert s.call_begin(D, "s3", 1, "r:s3:1", "dg") == {"text": "paid"}
    assert not any(q.startswith(("UPDATE reconciler.journal", "INSERT INTO reconciler.journal")) for q in conn.log)
    s, conn = _store(tmp_path, journal=("issued", 2, None))
    assert s.call_begin(D, "s3", 1, "r:s3:1", "dg") is None
    assert any(q.startswith("UPDATE reconciler.journal SET epoch") for q in conn.log)
    assert any(q.startswith("INSERT INTO reconciler.events") for q in conn.log) and conn.log[-1] == "COMMIT"


def test_gate_resolve_locks_the_gate_row_and_a_timely_owner_decision_wins_over_a_timeout(tmp_path):
    s, conn = _store(tmp_path, owner="approve")
    s.gate_resolve(D, "s4", 1, "reject", "timeout")
    lock = next(i for i, q in enumerate(conn.log) if q.startswith("SELECT status FROM reconciler.gates"))
    assert conn.log[lock].endswith("FOR UPDATE") and conn.log[-1] == "COMMIT"
    update = next(p for q, p in conn.params if q.startswith("UPDATE reconciler.gates SET status = 'resolved'"))
    assert update[:2] == ("approve", "owner")


def test_decide_locks_the_gate_row_and_refuses_a_resolved_or_expired_gate(tmp_path):
    s, conn = _store(tmp_path, late=True)
    with pytest.raises(ValueError, match="deadline"):
        s.decide("r", "s4", "approve")
    assert conn.log[-1] == "ROLLBACK" and not any(q.startswith("INSERT INTO reconciler.decisions") for q in conn.log)
    s, conn = _store(tmp_path, gate_state="resolved")
    with pytest.raises(ValueError, match="resolved"):
        s.decide("r", "s4", "approve")
    s, conn = _store(tmp_path)
    s.decide("r", "s4", "approve")
    check = next(q for q in conn.log if q.startswith("SELECT status, deadline_at, clock_timestamp() FROM reconciler.gates"))
    insert = next(p for q, p in conn.params if q.startswith("INSERT INTO reconciler.decisions"))
    assert check.endswith("FOR UPDATE") and insert[-1] == NOW - timedelta(seconds=1)   # `at` = the reading checked
    assert conn.log[-1] == "COMMIT"


def test_resolving_a_gate_that_is_not_waiting_is_an_error(tmp_path):
    s, conn = _store(tmp_path, gate_state="resolved")
    with pytest.raises(RuntimeError, match="not waiting"):
        s.gate_resolve(D, "s4", 1, "approve", "owner")
    assert conn.log[-1] == "ROLLBACK"


def test_lease_statements_raise_lease_lost_on_any_psycopg_error(monkeypatch):
    psycopg = pytest.importorskip("psycopg", exc_type=ImportError)

    class Dead:
        def execute(self, *a):
            raise psycopg.OperationalError("terminating connection due to administrator command")

    lease = PgLease.__new__(PgLease)
    lease.conn = Dead()
    for call in (lease.probe, lambda: lease.try_lock_run("r"), lambda: lease.try_slot("batch", 0)):
        with pytest.raises(LeaseLost, match="administrator command"):
            call()


def test_the_schema_is_the_prototypes_own():
    assert store_mod.SCHEMA == "reconciler" and "CREATE SCHEMA IF NOT EXISTS reconciler" in store_mod.DDL
    assert "core." not in store_mod.DDL   # contract M0: no core.* tables in M0
