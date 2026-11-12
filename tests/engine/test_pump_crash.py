"""The pump under kill -9 (docs/contracts/M2a.md §12): a child process runs the real pump and dies (``os._exit(137)``) after the
handler's writes and the notice but before the commit, or right after the commit before the nudges; a second child then finishes.

Three commands are queued, each with ``reply_to``: a ``start_run``, a ``cancel`` drain of a run with a live attempt and a
``cancel`` now of another. The child dies while applying the k-th of them. Every command is applied once (one new run, one
``run.created``, one ``run.draining`` per cancelled run), ends ``done``, and has its owner notice at most once (none for the
``start_run``). Before the commit the second child applies the command from scratch and runs its nudges; after it the nudges are
lost (a ``reconcile`` is left to M2-4's worker loop, M2a-D13) except that the second child's sweep re-issues ``cancel_step`` for
the run cancelled ``now``."""
import json
import subprocess
import sys
import time
from pathlib import Path

import psycopg
import pytest
from psycopg.types.json import Jsonb

from ds_agents import ids

ROOT = Path(__file__).resolve().parents[2]
RUN_A, RUN_B = "run_01JC" + "0" * 20 + "A1", "run_01JC" + "0" * 20 + "B2"
REPLY = {"chat_id": 42, "message_id": 9}
SWEEP = ["cancel_step", f"{RUN_B}:1:s1:1", "owner"]


def child(dsn: str, mode: str, k: int) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-X", "utf8", "-m", "tests.engine.pump_child", dsn, mode, str(k)], cwd=ROOT,
                          capture_output=True, text=True, timeout=120, check=False)


def lines(done: subprocess.CompletedProcess) -> list:
    return [json.loads(line) for line in done.stdout.splitlines() if line.strip()]


def wait_for_the_lock_to_go(conn: psycopg.Connection) -> None:
    """The dead child's session ends when the server notices its socket is closed; its advisory lock goes with it."""
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        held = conn.execute("SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' "
                            "AND database = (SELECT oid FROM pg_database WHERE datname = current_database())").fetchone()[0]
        if held == 0:
            return
        time.sleep(0.1)
    raise AssertionError("the first child's pump lock was never released")


@pytest.fixture
def queued(pg_dsn):
    with psycopg.connect(pg_dsn, autocommit=True) as conn:
        for run in (RUN_A, RUN_B):
            conn.execute("INSERT INTO core.runs (id, project_id, tier, status, title, request, origin, data_policy, "
                         "engines_profile) VALUES (%s, 'chat', 'T0', 'running', 'target', '{}', 'telegram', 'redacted', "
                         "'free-proxy')", (run,))
            conn.execute("INSERT INTO core.plan_revisions (run_id, revision, digest, ir, reason, status) "
                         "VALUES (%s, 1, %s, '{}', 'initial', 'approved')", (run, "a" * 64))
            conn.execute("INSERT INTO core.step_attempts (run_id, revision, step_id, attempt, step_key, status, substrate_ref, "
                         "resource) VALUES (%s, 1, 's1', 1, %s, 'running', %s, 'interactive')", (run, "a" * 64, f"{run}:1:s1:1"))
        ids_ = [conn.execute("INSERT INTO core.commands (kind, run_id, payload, actor, dedupe_key) VALUES (%s, NULL, %s, "
                             "'telegram:42', %s) RETURNING id", (kind, Jsonb({**payload, "reply_to": REPLY}), key)).fetchone()[0]
                for kind, payload, key in (("start_run", {"text": "Analyse the sales data"}, "tg:42:1"),
                                           ("cancel", {"run_ref": RUN_A, "mode": "drain"}, "tg:42:2"),
                                           ("cancel", {"run_ref": RUN_B, "mode": "now"}, "tg:42:3"))]
        yield conn, ids_


def nudges_of(command: int, new_run: str) -> list:
    return {1: [["reconcile", new_run]], 2: [], 3: [["cancel_step", f"{RUN_B}:1:s1:1", "owner"]]}[command]


@pytest.mark.parametrize("mode", ["before_commit", "after_commit"])
@pytest.mark.parametrize("k", [1, 2, 3])
def test_a_pump_killed_while_applying_the_kth_command_leaves_every_command_applied_once(pg_dsn, queued, mode, k):
    conn, (start, drain, now) = queued
    first = child(pg_dsn, mode, k)
    assert first.returncode == 137, first.stderr
    settled = k - 1 if mode == "before_commit" else k
    states = [r[0] for r in conn.execute("SELECT status FROM core.commands ORDER BY id")]
    assert states == ["done"] * settled + ["new"] * (3 - settled)               # the dying transaction left nothing behind
    wait_for_the_lock_to_go(conn)

    second = child(pg_dsn, "none", 0)
    assert second.returncode == 0, second.stderr
    assert [r[0] for r in conn.execute("SELECT status FROM core.commands ORDER BY id")] == ["done"] * 3
    assert lines(second)[-1] == ["applied", 3 - settled]

    (new_run,) = [r[0] for r in conn.execute("SELECT id FROM core.runs WHERE id NOT IN (%s, %s)", (RUN_A, RUN_B))]
    created_ms = conn.execute("SELECT floor(extract(epoch FROM created_at) * 1000)::bigint FROM core.commands WHERE id = %s",
                              (start,)).fetchone()[0]
    assert new_run == ids.run_id_for_command(start, created_ms)
    created = conn.execute("SELECT count(*) FROM core.events WHERE run_id = %s AND kind = 'run.created'", (new_run,)).fetchone()
    assert created == (1,)
    for run, mode_ in ((RUN_A, "drain"), (RUN_B, "now")):
        assert [(e[0], e[1]["mode"]) for e in conn.execute(
            "SELECT kind, data FROM core.events WHERE run_id = %s AND seq > 0 ORDER BY seq", (run,))] == [("run.draining", mode_)]
    assert sorted(r[0] for r in conn.execute("SELECT dedupe_key FROM core.outbox")) == sorted([f"cmd:{drain}", f"cmd:{now}"])

    # the first child ran the nudges of the commands before the k-th; the k-th's died with it (after the commit) or never was
    expected_first = [n for c in range(1, k) for n in nudges_of(c, new_run)]
    expected_second = [n for c in range(1, 4) if c > k or (c == k and mode == "before_commit") for n in nudges_of(c, new_run)]
    assert [line for line in lines(first) if line[0] != "applied"] == expected_first
    assert [line for line in lines(second) if line[0] != "applied"] == expected_second + [SWEEP]
