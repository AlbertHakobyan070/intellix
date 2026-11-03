"""Create/reset the bake-off databases (contract §5.4) and gate the runner's role.

Needs the `bakeoff` extra (psycopg), imported lazily.
"""
from __future__ import annotations

BAKEOFF_DB = "dsa_bakeoff"
DBOS_SYS_DB = "dsa_bakeoff_dbos_sys"
RECONCILER_DB = "dsa_bakeoff_reconciler"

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


def reset(admin_url: str, *, bakeoff_db: str = BAKEOFF_DB, dbos_sys_db: str | None = DBOS_SYS_DB) -> tuple[str, str]:
    """Drop and recreate `bakeoff_db` (with the §5.4 schema) and, unless `dbos_sys_db` is None, an empty DBOS system database.

    Returns (bakeoff_url, dbos_sys_url) as conninfo strings; dbos_sys_url is "" when there is no system database
    (the reconciler has none: it neither drops nor creates one). The defaults give dsa_bakeoff + dsa_bakeoff_dbos_sys.
    """
    import psycopg

    names = (bakeoff_db,) if dbos_sys_db is None else (bakeoff_db, dbos_sys_db)
    with psycopg.connect(admin_url, autocommit=True) as admin:
        for name in names:
            admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
            admin.execute(f'CREATE DATABASE "{name}"')
    bakeoff_url = database_url(admin_url, bakeoff_db)
    with psycopg.connect(bakeoff_url, autocommit=True) as conn:
        conn.execute(DDL)
    return bakeoff_url, "" if dbos_sys_db is None else database_url(admin_url, dbos_sys_db)


def role_problems(attrs: dict[str, object], member_of: list[str]) -> list[str]:
    """What stops a role from being a CREATEDB-only runner role; `attrs` is its pg_roles row, `member_of` its parent roles."""
    problems = [label for key, label in (("rolsuper", "superuser"), ("rolcreaterole", "createrole"),
                                         ("rolreplication", "replication"), ("rolbypassrls", "bypassrls")) if attrs[key]]
    if not attrs["rolcreatedb"]:
        problems.append("no createdb")
    if member_of:
        problems.append(f"member of {', '.join(member_of)}")
    return problems


def require_createdb_only(url: str) -> None:
    """Raise PermissionError unless `url` connects as a CREATEDB-only role (review M0 #26); the message never carries the URL."""
    import psycopg

    cols = ("rolname", "rolsuper", "rolcreaterole", "rolcreatedb", "rolreplication", "rolbypassrls")
    with psycopg.connect(url, autocommit=True) as c:
        row = c.execute(f"SELECT {', '.join(cols)} FROM pg_roles WHERE rolname = current_user").fetchone()
        member_of = [r[0] for r in c.execute(
            "SELECT r.rolname FROM pg_auth_members m JOIN pg_roles r ON r.oid = m.roleid "
            "JOIN pg_roles u ON u.oid = m.member WHERE u.rolname = current_user ORDER BY 1").fetchall()]
    attrs = dict(zip(cols, row, strict=True))
    if problems := role_problems(attrs, member_of):
        raise PermissionError(
            f"DSA_BAKEOFF_DB_URL connects as role '{attrs['rolname']}' ({', '.join(problems)}); the reconciler runner needs a "
            "CREATEDB-only role (review M0 #26): see prototypes/bakeoff/compose.bakeoff.yaml")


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
