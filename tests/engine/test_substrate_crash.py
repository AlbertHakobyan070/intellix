"""The substrate under kill -9 and a cut lease (docs/contracts/M2b.md §11): child processes run a real `Worker` over
`TestProgram` (`substrate_child.py`) on a throwaway database; the parent kills, cuts and restarts them and checks rows.

* c3: a worker dies (`os._exit(137)`) after call 3 of 5 returns and before its commit; a restart of the same worker id finishes
  the run: every call `ok`, only call 3 re-issued, with `call.reissued_uncommitted`, one effect.
* c6: two workers, three runs: each run claimed once, by one worker; all complete.
* c11: a worker with another id takes over after the kill.
* lease-kill, both legs (ADR-0001, ported from `proto_reconciler/criteria.py` `_lease_kill`): `pg_terminate_backend` on A's lease
  session while a 20 s call is in the air; fence leg `--probe-s 3600`, probe leg `--probe-s 5`.

The children share a `--blobs` directory (a `LocalCas`), so a restarted worker replays `ok` calls from it."""
from __future__ import annotations

import queue
import subprocess
import sys
import threading
import time
from pathlib import Path

import psycopg
import pytest

ROOT = Path(__file__).resolve().parents[2]


class Child:
    """A `substrate_child` process: stdout lines are read by a thread, stderr goes to a file."""

    def __init__(self, dsn: str, worker: str, blobs: Path, logs: Path, *args: str) -> None:
        self.worker = worker
        self.log = (logs / f"{worker}-{len(list(logs.iterdir()))}.err").open("w", encoding="utf-8")
        self.proc = subprocess.Popen(
            [sys.executable, "-X", "utf8", "-m", "tests.engine.substrate_child", dsn, worker, *args, "--blobs", str(blobs)],
            cwd=ROOT, stdout=subprocess.PIPE, stderr=self.log, text=True)
        self.lines: queue.Queue[str | None] = queue.Queue()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        for line in self.proc.stdout:
            self.lines.put(line.strip())
        self.lines.put(None)

    def stderr(self) -> str:
        self.log.flush()
        return Path(self.log.name).read_text(encoding="utf-8", errors="replace")[-3000:]

    def wait_ready(self, timeout: float = 90) -> None:
        deadline = time.monotonic() + timeout
        while True:
            try:
                line = self.lines.get(timeout=max(0.1, deadline - time.monotonic()))
            except queue.Empty:
                raise AssertionError(f"{self.worker} was not ready in {timeout}s: {self.stderr()}") from None
            if line is None:
                raise AssertionError(f"{self.worker} exited {self.proc.poll()} before it was ready: {self.stderr()}")
            if line == "ready":
                return
            if time.monotonic() > deadline:
                raise AssertionError(f"{self.worker} was not ready in {timeout}s")

    def wait(self, timeout: float) -> int:
        try:
            return self.proc.wait(timeout)
        except subprocess.TimeoutExpired:
            raise AssertionError(f"{self.worker} did not exit in {timeout}s: {self.stderr()}") from None

    def stop(self) -> None:
        if self.proc.poll() is None:
            self.proc.kill()
        self.proc.wait()
        self.log.close()


class Children:
    def __init__(self, dsn: str, tmp_path: Path) -> None:
        self.dsn, self.blobs, self.logs = dsn, tmp_path / "blobs", tmp_path / "logs"
        self.blobs.mkdir()
        self.logs.mkdir()
        self.all: list[Child] = []

    def spawn(self, worker: str, *args: str) -> Child:
        child = Child(self.dsn, worker, self.blobs, self.logs, *args)
        self.all.append(child)
        return child


@pytest.fixture
def children(pg_dsn, tmp_path):
    kids = Children(pg_dsn, tmp_path)
    try:
        yield kids
    finally:
        for child in kids.all:
            child.stop()


@pytest.fixture
def db(pg_dsn):
    with psycopg.connect(pg_dsn, autocommit=True) as conn:
        yield conn


# --- helpers --------------------------------------------------------------------------------------------------------------------

def run_id(n: int) -> str:
    return f"run_{n:026d}"


def make_run(db: psycopg.Connection, n: int) -> str:
    run = run_id(n)
    db.execute("INSERT INTO core.projects (id, title) VALUES ('demo', 'Demo') ON CONFLICT (id) DO NOTHING")
    db.execute("INSERT INTO core.runs (id, project_id, tier, status, request, origin, data_policy, engines_profile) "
               "VALUES (%s, 'demo', 'T2', 'created', '{}', 'cli', 'cloud_ok', 'test')", (run,))
    db.execute("SELECT pg_notify('run_events', %s)", (run + ":1",))
    return run


def until(db: psycopg.Connection, query: str, params: tuple, want, timeout: float, what: str) -> list:
    deadline = time.monotonic() + timeout
    while True:
        rows = db.execute(query, params).fetchall()
        if want(rows):
            return rows
        if time.monotonic() > deadline:
            raise AssertionError(f"timed out after {timeout}s waiting for {what}; last rows {rows}")
        time.sleep(0.1)


def completed(db: psycopg.Connection, run: str, timeout: float = 90) -> None:
    until(db, "SELECT status FROM core.runs WHERE id = %s", (run,), lambda r: r[0][0] in ("completed", "failed"), timeout,
          f"{run} to end")
    assert db.execute("SELECT status FROM core.runs WHERE id = %s", (run,)).fetchone() == ("completed",), \
        db.execute("SELECT kind, data FROM core.events WHERE run_id = %s ORDER BY seq", (run,)).fetchall()


def locks_gone(db: psycopg.Connection, timeout: float = 20) -> None:
    """The server drops a dead process's advisory locks when it notices the closed socket."""
    until(db, "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND database = "
              "(SELECT oid FROM pg_database WHERE datname = current_database())", (), lambda r: r[0][0] == 0, timeout,
          "the dead worker's locks to go")


def journal(db: psycopg.Connection, run: str) -> list[tuple]:
    return db.execute("SELECT call_seq, status, issue_count FROM core.journal WHERE run_id = %s ORDER BY call_seq",
                      (run,)).fetchall()


def events(db: psycopg.Connection, run: str, kind: str) -> list[dict]:
    return [d for (d,) in db.execute("SELECT data FROM core.events WHERE run_id = %s AND kind = %s ORDER BY seq", (run, kind))]


def claims(db: psycopg.Connection, run: str) -> list[tuple]:
    return [(c["epoch"], c["worker"], c["previous_epoch"]) for c in events(db, run, "run.claimed")]


def assert_one_effect_and_no_double_charge(db: psycopg.Connection, run: str) -> None:
    assert db.execute("SELECT count(*) FROM core.outbox WHERE dedupe_key = %s", (run + ":effect",)).fetchone() == (1,)
    assert db.execute("SELECT count(*) FROM core.outbox WHERE run_id = %s", (run,)).fetchone() == (1,)
    # TestProgram's calls carry no ledger hooks, so nothing is charged at all: a charge appearing twice would be the bug
    assert db.execute("SELECT count(*) FROM (SELECT 1 FROM core.ledger WHERE run_id = %s GROUP BY call_key, kind, phase "
                      "HAVING count(*) > 1) d", (run,)).fetchone() == (0,)
    assert db.execute("SELECT count(*) FROM core.step_attempts WHERE run_id = %s", (run,)).fetchone() == (1,)
    assert len(events(db, run, "step.started")) == 1 and len(events(db, run, "step.completed")) == 1
    assert len(events(db, run, "run.completed")) == 1


# --- c3, c11 --------------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("second", ["w-a", "w-b"], ids=["c3-restart-same-worker", "c11-takeover-by-another-worker"])
def test_kill9_after_a_call_returns_then_a_second_worker_finishes_with_only_that_call_reissued(db, children, second):
    first = children.spawn("w-a", "--calls", "5", "--call-s", "0.2", "--kill-after", "3")
    first.wait_ready()
    run = make_run(db, 1)
    assert first.wait(60) == 137, first.stderr()
    assert journal(db, run) == [(1, "ok", 1), (2, "ok", 1), (3, "issued", 1)]            # call 3 returned and was never committed
    assert db.execute("SELECT status FROM core.runs WHERE id = %s", (run,)).fetchone() == ("running",)
    assert claims(db, run) == [(1, "w-a", 0)]
    locks_gone(db)

    children.spawn(second, "--calls", "5", "--call-s", "0.2").wait_ready()
    completed(db, run)
    # only call 3 was re-issued
    assert journal(db, run) == [(1, "ok", 1), (2, "ok", 1), (3, "ok", 2), (4, "ok", 1), (5, "ok", 1)]
    assert claims(db, run) == [(1, "w-a", 0), (2, second, 1)]
    (key3,) = db.execute("SELECT call_key FROM core.journal WHERE run_id = %s AND call_seq = 3", (run,)).fetchone()
    reissued = events(db, run, "call.reissued_uncommitted")
    assert [(r["call_key"], r["prior_epoch"], r["prior_issue"], r["issue"]) for r in reissued] == [(key3, 1, 1, 2)]
    assert db.execute("SELECT call_seq, epoch FROM core.journal WHERE run_id = %s ORDER BY call_seq", (run,)).fetchall() == [
        (1, 1), (2, 1), (3, 2), (4, 2), (5, 2)]
    assert_one_effect_and_no_double_charge(db, run)


# --- c6 -------------------------------------------------------------------------------------------------------------------------

def test_two_workers_three_runs_each_run_is_claimed_by_exactly_one_and_all_complete(db, children):
    a, b = children.spawn("w-a", "--calls", "5", "--call-s", "0.3"), children.spawn("w-b", "--calls", "5", "--call-s", "0.3")
    a.wait_ready()
    b.wait_ready()
    runs = [make_run(db, n) for n in (1, 2, 3)]
    for run in runs:
        completed(db, run)
    for run in runs:
        found = claims(db, run)
        assert len(found) == 1, found                                                   # claimed once, by one worker
        assert found[0][0] == 1 and found[0][1] in ("w-a", "w-b") and found[0][2] == 0
        assert journal(db, run) == [(i, "ok", 1) for i in range(1, 6)]
        assert events(db, run, "call.reissued_uncommitted") == []
        assert_one_effect_and_no_double_charge(db, run)
    epochs = db.execute("SELECT id, driver_epoch FROM core.runs ORDER BY id").fetchall()
    assert [e for _, e in epochs] == [1, 1, 1]


# --- lease-kill -----------------------------------------------------------------------------------------------------------------

def lease_kill(db: psycopg.Connection, children: Children, leg: str) -> list[tuple[str, str]]:
    """Both legs' pass conditions (M2b §11); returns A's run.fenced events as (at, worker) for the leg's own assertion.

    A's 20 s call is also held on a file (B-14), so B's start-up on a loaded PC can never let it end before the cut. The probe
    leg never opens it, so only the probe can end A; the fence leg opens it once B has finished the run, so A's commit comes
    after B's claim and is fenced."""
    probe_s = {"fence": "3600", "probe": "5"}[leg]
    hold = children.blobs.parent / "open-a"
    a = children.spawn("w-a", "--calls", "1", "--call-s", "20", "--probe-s", probe_s, "--hold", str(hold))
    a.wait_ready()
    run = make_run(db, 1)
    until(db, "SELECT status FROM core.journal WHERE run_id = %s", (run,), lambda r: r == [("issued",)], 60,
          "A's 20 s call issued")
    b = children.spawn("w-b", "--calls", "1", "--call-s", "2")
    b.wait_ready()
    assert db.execute("SELECT status FROM core.runs WHERE id = %s", (run,)).fetchone() == ("running",)
    assert claims(db, run) == [(1, "w-a", 0)]                                           # B waits: the lease is A's
    cut_at = db.execute("SELECT clock_timestamp()").fetchone()[0]                      # before: B claims as the lock goes
    cut = time.monotonic()
    killed = db.execute("SELECT count(*) FROM (SELECT pg_terminate_backend(pid, 10000) FROM pg_stat_activity "
                        "WHERE application_name = 'dsa-lease:w-a') t").fetchone()[0]
    assert killed == 1

    completed(db, run, timeout=60)
    if leg == "fence":
        hold.touch()                                                                    # A's call returns only now
    assert a.wait(90) == 70, a.stderr()                                                # A exits 70
    if leg == "probe":
        assert not hold.exists() and time.monotonic() - cut < 60                       # the probe, not the call, ended A
    # B claims, with A's epoch as the previous one, and re-issues only the issued call
    assert claims(db, run) == [(1, "w-a", 0), (2, "w-b", 1)]
    (key,) = db.execute("SELECT call_key FROM core.journal WHERE run_id = %s", (run,)).fetchone()
    assert [(r["call_key"], r["prior_epoch"], r["issue"]) for r in events(db, run, "call.reissued_uncommitted")] == [(key, 1, 2)]
    assert journal(db, run) == [(1, "ok", 2)]
    assert_one_effect_and_no_double_charge(db, run)
    # A records no call, ledger row, artifact or effect after the cut; nothing of epoch 1 is dated after epoch 2's claim
    (claimed_2,) = db.execute("SELECT max(ts) FROM core.events WHERE run_id = %s AND kind = 'run.claimed'", (run,)).fetchone()
    assert claimed_2 > cut_at
    assert db.execute("SELECT epoch, finished_at > %s FROM core.journal WHERE run_id = %s",
                      (claimed_2, run)).fetchone() == (2, True)
    assert db.execute("SELECT created_at > %s FROM core.outbox WHERE dedupe_key = %s",
                      (claimed_2, run + ":effect")).fetchone() == (True,)
    assert db.execute("SELECT count(*) FROM core.ledger WHERE ts > %s", (cut_at,)).fetchone() == (0,)
    assert db.execute("SELECT count(*) FROM core.artifacts").fetchone() == (0,)
    after = [k for (k,) in db.execute("SELECT kind FROM core.events WHERE run_id = %s AND ts > %s ORDER BY seq",
                                      (run, claimed_2))]
    assert [k for k in after if k != "run.fenced"] == ["call.reissued_uncommitted", "step.completed", "run.completed"]
    return [(d["at"], d["worker"]) for d in events(db, run, "run.fenced")]


def test_lease_kill_fence_leg_the_deposed_writes_commit_is_fenced(db, children):
    fenced = lease_kill(db, children, "fence")
    # A's next write was Fenced: its commit. (A "load" fence is its driver's re-read after run.claimed woke it, not a write.)
    assert [at for at, worker in fenced if at != "load"] == ["commit"], fenced
    assert {worker for _, worker in fenced} == {"w-a"}


def test_lease_kill_probe_leg_the_deposed_attempts_no_write(db, children):
    fenced = lease_kill(db, children, "probe")
    # M2b-D25: A attempts no fenced write; its only run.fenced, if any, is its driver's re-read (at = "load")
    assert [at for at, _ in fenced] in ([], ["load"]), fenced
