"""Create/reset the bake-off databases (contract §5.4). Needs the `bakeoff` extra (psycopg), imported lazily."""
from __future__ import annotations

BAKEOFF_DB = "dsa_bakeoff"
DBOS_SYS_DB = "dsa_bakeoff_dbos_sys"

DDL = """
CREATE SCHEMA bakeoff;
CREATE TABLE bakeoff.calls      (id bigserial PRIMARY KEY, run_id text NOT NULL, call_key text NOT NULL, step_id text NOT NULL,
                                 seq int NOT NULL, worker_id text NOT NULL, at timestamptz NOT NULL DEFAULT clock_timestamp());
CREATE TABLE bakeoff.ledger     (id bigserial PRIMARY KEY, run_id text NOT NULL, call_key text NOT NULL, usd numeric(12,6) NOT NULL,
                                 worker_id text NOT NULL, at timestamptz NOT NULL DEFAULT clock_timestamp());
CREATE TABLE bakeoff.writes     (id bigserial PRIMARY KEY, run_id text NOT NULL, revision int NOT NULL, step_id text NOT NULL,
                                 attempt int NOT NULL, name text NOT NULL, sha256 char(64) NOT NULL, worker_id text NOT NULL,
                                 at timestamptz NOT NULL DEFAULT clock_timestamp());
CREATE TABLE bakeoff.revisions  (run_id text NOT NULL, revision int NOT NULL, steps text[] NOT NULL,
                                 committed_at timestamptz NOT NULL DEFAULT clock_timestamp(), PRIMARY KEY (run_id, revision));
CREATE TABLE bakeoff.step_events(id bigserial PRIMARY KEY, run_id text NOT NULL, step_id text NOT NULL, attempt int NOT NULL,
                                 event text NOT NULL CHECK (event IN ('started','finished','gate_waiting','gate_resolved')),
                                 worker_id text NOT NULL, at timestamptz NOT NULL DEFAULT clock_timestamp());
CREATE TABLE bakeoff.drives     (id bigserial PRIMARY KEY, run_id text NOT NULL, worker_id text NOT NULL,
                                 started_at timestamptz NOT NULL DEFAULT clock_timestamp(), ended_at timestamptz);
CREATE TABLE bakeoff.effects    (id bigserial PRIMARY KEY, run_id text NOT NULL, effect_key text NOT NULL, worker_id text NOT NULL,
                                 at timestamptz NOT NULL DEFAULT clock_timestamp());
"""  # noqa: E501 - the §5.4 DDL verbatim


def database_url(admin_url: str, dbname: str) -> str:
    """`admin_url` with its database replaced."""
    from psycopg.conninfo import make_conninfo

    return make_conninfo(admin_url, dbname=dbname)


def reset(admin_url: str) -> tuple[str, str]:
    """Drop and recreate dsa_bakeoff (with the §5.4 schema) and an empty dsa_bakeoff_dbos_sys.

    Returns (bakeoff_url, dbos_sys_url) as conninfo strings.
    """
    import psycopg

    with psycopg.connect(admin_url, autocommit=True) as admin:
        for name in (BAKEOFF_DB, DBOS_SYS_DB):
            admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
            admin.execute(f'CREATE DATABASE "{name}"')
    bakeoff_url = database_url(admin_url, BAKEOFF_DB)
    with psycopg.connect(bakeoff_url, autocommit=True) as conn:
        conn.execute(DDL)
    return bakeoff_url, database_url(admin_url, DBOS_SYS_DB)


def cancel_pending(sys_url: str) -> int:
    """Cancel every PENDING/ENQUEUED DBOS workflow left in the system database; returns how many.

    Run after each criterion: a DBOS worker's reaper recovers the work of any dead executor, so a failed criterion's
    leftovers would otherwise be driven (and counted) inside the next criterion. No-op while DBOS has no tables yet."""
    import psycopg

    with psycopg.connect(sys_url, autocommit=True) as c:
        if c.execute("SELECT to_regclass('dbos.workflow_status')").fetchone()[0] is None:
            return 0
        return c.execute("UPDATE dbos.workflow_status SET status = 'CANCELLED' "
                         "WHERE status IN ('PENDING', 'ENQUEUED')").rowcount
