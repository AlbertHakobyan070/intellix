"""The migration runner (docs/contracts/M1.md §5.2, M1-D14) against PostgreSQL (pg fixtures).

Synthetic migrations use the schema `core` (the runner's bootstrap creates it); the real ones are the frozen 0001-0005.
"""
import hashlib
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import psycopg
import pytest
from psycopg import errors

from ds_agents.db.migrate import (
    MigrateReport,
    Migration,
    MigrationChecksumMismatch,
    MigrationFailed,
    MigrationFileError,
    MigrationMissing,
    discover,
    migrate,
)

RUNNER_LOCK = "hashtextextended('dsa:migrate', 0)"


def mig(version: int, name: str, sql: str) -> Migration:
    return Migration(version, name, hashlib.sha256(sql.encode()).hexdigest(), sql)


def table(letter: str) -> str:
    return f"CREATE TABLE core.t_{letter} (x int);"


A, B, C, D = (mig(i, letter, table(letter)) for i, letter in enumerate("abcd", 1))


def recorded(dsn: str) -> list[tuple[int, str, str]]:
    with psycopg.connect(dsn, autocommit=True) as conn:
        return conn.execute("SELECT version, name, sha256 FROM core.schema_migrations ORDER BY version").fetchall()


def has_table(dsn: str, letter: str) -> bool:
    with psycopg.connect(dsn, autocommit=True) as conn:
        return conn.execute("SELECT to_regclass(%s) IS NOT NULL", (f"core.t_{letter}",)).fetchone()[0]


# The real migrations create the cluster-wide roles of 0004 on a server that has none; the template fixture does that once,
# under the server-wide lock, so every runner test that applies the real files asks for pg_template first.


def test_an_empty_database_gets_every_migration(pg_template, pg_empty_dsn):
    files = discover()
    report = migrate(pg_empty_dsn)
    assert report == MigrateReport(applied=tuple(m.version for m in files), out_of_order=(), already=0)
    assert recorded(pg_empty_dsn) == [(m.version, m.name, m.sha256) for m in files]
    with psycopg.connect(pg_empty_dsn, autocommit=True) as conn:
        assert conn.execute("SELECT to_regclass('core.runs') IS NOT NULL").fetchone()[0]
        assert conn.execute("SELECT count(*) FROM core.event_kinds").fetchone()[0] > 0
        stamped = conn.execute("SELECT count(*) FROM core.schema_migrations WHERE applied_at IS NOT NULL").fetchone()[0]
        assert stamped == len(files)


def test_a_second_run_applies_nothing(pg_template, pg_empty_dsn):
    files = discover()
    migrate(pg_empty_dsn)
    before = recorded(pg_empty_dsn)
    assert migrate(pg_empty_dsn) == MigrateReport(applied=(), out_of_order=(), already=len(files))
    assert recorded(pg_empty_dsn) == before


def test_the_bootstrap_alone_is_idempotent_and_guards_the_checksum_format(pg_empty_dsn):
    assert migrate(pg_empty_dsn, ()) == MigrateReport((), (), 0)
    assert migrate(pg_empty_dsn, ()) == MigrateReport((), (), 0)
    with psycopg.connect(pg_empty_dsn, autocommit=True) as conn, pytest.raises(errors.CheckViolation):
        conn.execute("INSERT INTO core.schema_migrations (version, name, sha256) VALUES (1, 'x', 'not-a-sha256')")


def test_a_changed_applied_file_is_fatal_before_anything_is_applied(pg_empty_dsn):
    migrate(pg_empty_dsn, [A, B])
    changed = mig(2, "b", "CREATE TABLE core.t_b (x int, y int);")
    with pytest.raises(MigrationChecksumMismatch) as err:
        migrate(pg_empty_dsn, [A, changed, C])
    assert (err.value.version, err.value.name, err.value.recorded, err.value.current) == (2, "b", B.sha256, changed.sha256)
    assert "0002" in str(err.value)
    assert [r[0] for r in recorded(pg_empty_dsn)] == [1, 2] and not has_table(pg_empty_dsn, "c")


def test_a_renamed_applied_file_counts_as_changed(pg_empty_dsn):
    migrate(pg_empty_dsn, [A])
    with pytest.raises(MigrationChecksumMismatch) as err:
        migrate(pg_empty_dsn, [Migration(1, "renamed", A.sha256, A.sql), B])
    assert err.value.version == 1 and "renamed" in str(err.value) and not has_table(pg_empty_dsn, "b")


def test_a_recorded_version_without_a_file_is_fatal_before_anything_is_applied(pg_empty_dsn):
    migrate(pg_empty_dsn, [A, B])
    with pytest.raises(MigrationMissing) as err:
        migrate(pg_empty_dsn, [A, C])                                   # version 2 is recorded, no file has it
    assert (err.value.version, err.value.name) == (2, "b") and "0002" in str(err.value)
    assert [r[0] for r in recorded(pg_empty_dsn)] == [1, 2] and not has_table(pg_empty_dsn, "c")


def test_a_file_merged_below_the_highest_applied_version_is_applied_and_reported(pg_empty_dsn):
    migrate(pg_empty_dsn, [A, C])
    report = migrate(pg_empty_dsn, [A, B, C, D])
    assert report == MigrateReport(applied=(2, 4), out_of_order=(2,), already=2)
    assert [r[0] for r in recorded(pg_empty_dsn)] == [1, 2, 3, 4]
    assert all(has_table(pg_empty_dsn, letter) for letter in "abcd")


def test_the_input_order_does_not_matter(pg_empty_dsn):
    assert migrate(pg_empty_dsn, [C, A, B]).applied == (1, 2, 3)


def test_a_failing_file_leaves_nothing_and_the_files_before_it_stay(pg_empty_dsn):
    bad = mig(2, "bad", "CREATE TABLE core.t_bad (x int);\nINSERT INTO core.t_bad VALUES (1);\nSELECT 1/0;")
    with pytest.raises(MigrationFailed) as err:
        migrate(pg_empty_dsn, [A, bad, C])
    assert (err.value.version, err.value.name, err.value.sqlstate) == (2, "bad", "22012")
    assert "0002" in str(err.value) and "division by zero" in str(err.value)
    assert has_table(pg_empty_dsn, "a") and not has_table(pg_empty_dsn, "bad") and not has_table(pg_empty_dsn, "c")
    assert [r[0] for r in recorded(pg_empty_dsn)] == [1]
    with psycopg.connect(pg_empty_dsn, autocommit=True) as conn:        # and the runner's lock went with the failure
        assert conn.execute(f"SELECT pg_try_advisory_lock({RUNNER_LOCK})").fetchone()[0] is True


def test_the_lock_is_released_before_migrate_returns(pg_empty_dsn):
    migrate(pg_empty_dsn, [A])
    with psycopg.connect(pg_empty_dsn, autocommit=True) as conn:
        assert conn.execute(f"SELECT pg_try_advisory_lock({RUNNER_LOCK})").fetchone()[0] is True


def test_a_malformed_input_is_refused_before_connecting():
    unreachable = "host=127.0.0.1 port=1 connect_timeout=1"
    with pytest.raises(MigrationFileError, match="0001"):
        migrate(unreachable, [A, mig(1, "again", "SELECT 1;")])


def test_two_concurrent_runners_on_a_fresh_database_are_serialised(pg_template, pg_empty_dsn):
    files = discover()
    barrier = threading.Barrier(2)

    def run() -> MigrateReport:
        barrier.wait(timeout=15)
        return migrate(pg_empty_dsn)

    with ThreadPoolExecutor(max_workers=2) as pool:
        reports = [f.result(timeout=180) for f in [pool.submit(run), pool.submit(run)]]
    # one applied everything, the other waited for the lock and found nothing left to do (neither failed)
    assert sorted(r.applied for r in reports) == [(), tuple(m.version for m in files)]
    assert sorted(r.already for r in reports) == [0, len(files)]
    assert [r[0] for r in recorded(pg_empty_dsn)] == [m.version for m in files]


def test_the_runner_takes_its_lock_before_it_bootstraps(pg_empty_dsn):
    # Taken after the bootstrap, two runners on a fresh database collide in pg_namespace (reproduced in the pre-build review)
    outcome: list = []
    with psycopg.connect(pg_empty_dsn, autocommit=True) as holder:
        holder.execute(f"SELECT pg_advisory_lock({RUNNER_LOCK})")
        runner = threading.Thread(target=lambda: outcome.append(migrate(pg_empty_dsn, [A])))
        runner.start()
        deadline = time.monotonic() + 15
        waiting = 0
        while not waiting and time.monotonic() < deadline:
            waiting = holder.execute("SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted "
                                     "AND database = (SELECT oid FROM pg_database WHERE datname = current_database())"
                                     ).fetchone()[0]
            time.sleep(0.05)
        assert waiting == 1 and runner.is_alive() and not outcome
        assert holder.execute("SELECT to_regnamespace('core') IS NULL").fetchone()[0]       # not even the bootstrap has run
        holder.execute(f"SELECT pg_advisory_unlock({RUNNER_LOCK})")
        runner.join(timeout=60)
    assert outcome == [MigrateReport(applied=(1,), out_of_order=(), already=0)]
