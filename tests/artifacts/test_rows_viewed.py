"""The pre-registration fact's source (docs/contracts/M7.md section 32.9; M4b Revision 30 item 4; UX-9).

`rows_seen_before_lock(conn, run_id=, inputs=)` is the sorted names of the inputs whose sha256 has a `data.rows_viewed` event
(any run, any project) before the run's first `locked_at`, or at any time when the run has none or `run_id` is None.
Hermetic: a stub connection answers the one query with the hashes it was given. `pg`: the query over a clone, with events
before and after a lock."""
from __future__ import annotations

import psycopg
import pytest
from psycopg.types.json import Jsonb

from ds_agents.artifacts import rows_viewed
from ds_agents.artifacts.rows_viewed import rows_seen_before_lock
from ds_agents.plan.ir import RunInput

RUN = "run_01JCX8Z4M6Q9R2T5V7W0Y3A1BF"
OTHER = "run_01JCX8Z4M6Q9R2T5V7W0Y3A1BG"


def inp(name: str, sha: str) -> RunInput:
    return RunInput(name=name, kind="dataset.tabular", sha256=sha, alias=f"art://demo/{RUN}/_run/{name}")


INPUTS = (inp("sales", "a" * 64), inp("costs", "b" * 64), inp("users", "c" * 64))


class Conn:
    """Answers `_SEEN` with the viewed hashes among those asked for."""

    def __init__(self, viewed: set[str]) -> None:
        self.viewed, self.asked = viewed, []

    async def execute(self, sql, params=()):
        self.asked.append((sql, params))
        rows = [(s,) for s in sorted(self.viewed & set(params[0]))]

        class Cur:
            async def fetchall(self_inner):
                return rows
        return Cur()


async def test_the_names_of_the_viewed_inputs_sorted():
    conn = Conn({"c" * 64, "b" * 64})
    assert await rows_seen_before_lock(conn, run_id=RUN, inputs=INPUTS) == ("costs", "users")
    ((sql, params),) = conn.asked
    assert sql == rows_viewed._SEEN and params == (["a" * 64, "b" * 64, "c" * 64], RUN)


async def test_none_viewed_and_no_inputs_are_empty_and_no_inputs_asks_nothing():
    assert await rows_seen_before_lock(Conn(set()), run_id=RUN, inputs=INPUTS) == ()
    conn = Conn({"a" * 64})
    assert await rows_seen_before_lock(conn, run_id=None, inputs=()) == () and conn.asked == []


async def test_a_preview_without_a_run_asks_with_a_null_run():
    conn = Conn({"a" * 64})
    assert await rows_seen_before_lock(conn, run_id=None, inputs=INPUTS[:1]) == ("sales",)
    assert conn.asked[0][1] == (["a" * 64], None)


async def test_two_inputs_of_one_blob_are_both_named():
    conn = Conn({"a" * 64})
    assert await rows_seen_before_lock(conn, run_id=RUN, inputs=(inp("x", "a" * 64), inp("w", "a" * 64))) == ("w", "x")


def test_the_query_reads_any_run_before_the_first_lock():
    sql = " ".join(rows_viewed._SEEN.split())
    assert "kind = 'data.rows_viewed'" in sql and "min(locked_at)" in sql and "'infinity'" in sql
    assert "project_id" not in sql                         # any project


# --- pg -----------------------------------------------------------------------------------------------------------------------


@pytest.fixture
def admin(pg_dsn):
    with psycopg.connect(pg_dsn, autocommit=True) as conn:
        for run in (RUN, OTHER):
            conn.execute("INSERT INTO core.runs (id, project_id, tier, status, title, request, origin, data_policy, "
                         "engines_profile) VALUES (%s, 'chat', 'T1', 'running', 'T', '{}', 'telegram', 'cloud_ok', 'p')", (run,))
        yield conn


def view(admin, run: str, sha: str) -> None:
    admin.execute("SELECT core.record_rows_viewed(%s, 'chat', %s, 3, 1)", (run, sha))


def lock(admin, revision: int, status: str) -> None:
    admin.execute("INSERT INTO core.plan_revisions (run_id, revision, digest, ir, reason, status, locked_at) "
                  "VALUES (%s, %s, %s, %s, 'r', %s, clock_timestamp())", (RUN, revision, "d" * 64, Jsonb({}), status))


@pytest.mark.pg
async def test_views_of_any_run_before_the_first_lock_count_and_later_ones_do_not(admin, pg_conn):
    view(admin, OTHER, "a" * 64)                           # another run's view of the same blob
    assert await rows_seen_before_lock(pg_conn, run_id=RUN, inputs=INPUTS) == ("sales",)
    lock(admin, 1, "superseded")                           # one approved revision per run (plan_one_approved)
    view(admin, RUN, "b" * 64)                             # after the lock: not a fact of this run
    assert await rows_seen_before_lock(pg_conn, run_id=RUN, inputs=INPUTS) == ("sales",)
    lock(admin, 2, "approved")                             # a later lock does not move the first
    assert await rows_seen_before_lock(pg_conn, run_id=RUN, inputs=INPUTS) == ("sales",)
    assert await rows_seen_before_lock(pg_conn, run_id=None, inputs=INPUTS) == ("costs", "sales")
    assert await rows_seen_before_lock(pg_conn, run_id=OTHER, inputs=INPUTS) == ("costs", "sales")   # OTHER has no lock
