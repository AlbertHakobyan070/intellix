"""Prototype-owned Postgres state (schema `bakeoff_dbos` in the bakeoff database) and URL helpers.

These tables are this prototype's "own migrations": DBOS keeps its own system schema in a separate database
(`BAKEOFF_DBOS_SYS_URL`), so the two never share a migration history (criterion 10). psycopg is imported lazily.
"""

from __future__ import annotations

import os

DEFAULT_APP_VERSION = "bakeoff-1.0.0"
SCHEMA = "bakeoff_dbos"

MIGRATIONS = [  # 1 is applied by Adapter.setup; criterion 10 applies 2 later, across a DBOS restart
    f"""
CREATE SCHEMA IF NOT EXISTS {SCHEMA};
CREATE TABLE IF NOT EXISTS {SCHEMA}.runs (run_id text PRIMARY KEY, revision int NOT NULL, adopted_rev int NOT NULL DEFAULT 1,
    plan jsonb NOT NULL, mode text NOT NULL DEFAULT 'reconcile', recon_seq int NOT NULL DEFAULT 0,
    to_cancel text[] NOT NULL DEFAULT '{{}}');
CREATE TABLE IF NOT EXISTS {SCHEMA}.steps (run_id text NOT NULL, step_id text NOT NULL, req_rev int NOT NULL, done_rev int,
    sha text, outcome text, PRIMARY KEY (run_id, step_id));
CREATE TABLE IF NOT EXISTS {SCHEMA}.calls_done (call_key text PRIMARY KEY, response jsonb NOT NULL);
CREATE TABLE IF NOT EXISTS {SCHEMA}.effects_done (effect_key text PRIMARY KEY);
CREATE TABLE IF NOT EXISTS {SCHEMA}.gates (gate_id text PRIMARY KEY, run_id text NOT NULL, step_id text NOT NULL,
    status text NOT NULL, decision text, reason text);
CREATE TABLE IF NOT EXISTS {SCHEMA}.dag_trace (run_id text NOT NULL, seq int NOT NULL, step_id text NOT NULL,
    worker_id text NOT NULL,
    PRIMARY KEY (run_id, seq));
""",
    f"ALTER TABLE {SCHEMA}.runs ADD COLUMN IF NOT EXISTS note text",
]


_POLL = {"polling_interval_sec": 0.25}
QUEUES = {  # one queue per resource class (TRD); `gate` and `control` hold no resource
    "interactive": {"worker_concurrency": 1, **_POLL},
    "batch": {"worker_concurrency": 3, **_POLL},
    "gpu": {"worker_concurrency": 1, **_POLL},
    "argus": {"global_concurrency": 1, **_POLL},
    "gate": dict(_POLL),
    "control": dict(_POLL),
}


def app_version() -> str:
    return os.environ.get("BAKEOFF_DBOS_APP_VERSION", DEFAULT_APP_VERSION)


def connect(url: str):
    import psycopg  # lazy: the hermetic shape test has no psycopg requirement

    return psycopg.connect(url)  # not autocommit: `with connect(u) as c:` is one transaction


def migrate(url: str, upto: int | None = None) -> list[int]:
    """Apply our own numbered migrations (tracked in `migrations`); returns the applied versions."""
    with connect(url) as c:
        c.execute(f"CREATE SCHEMA IF NOT EXISTS {SCHEMA}")
        c.execute(
            f"CREATE TABLE IF NOT EXISTS {SCHEMA}.migrations (version int PRIMARY KEY, at timestamptz DEFAULT clock_timestamp())"
        )
        c.execute("SELECT pg_advisory_xact_lock(hashtextextended('bakeoff_dbos.migrate', 0))")
        for v, sql in enumerate(MIGRATIONS[:upto], 1):
            if not c.execute(f"SELECT 1 FROM {SCHEMA}.migrations WHERE version = %s", (v,)).fetchone():
                c.execute(sql)
                c.execute(f"INSERT INTO {SCHEMA}.migrations (version) VALUES (%s)", (v,))
        return [r[0] for r in c.execute(f"SELECT version FROM {SCHEMA}.migrations ORDER BY 1")]


def sa_url(conninfo: str) -> str:
    """psycopg conninfo (what harness.db returns) -> the SQLAlchemy URL DBOS wants."""
    from psycopg.conninfo import conninfo_to_dict
    from sqlalchemy.engine import URL

    d = conninfo_to_dict(conninfo)
    port = int(d["port"]) if d.get("port") else None
    return URL.create(
        "postgresql+psycopg", d.get("user"), d.get("password"), d.get("host"), port, d.get("dbname")
    ).render_as_string(hide_password=False)


def lock_run(c, run_id: str) -> tuple[int, dict, str]:
    """SELECT ... FOR UPDATE on the run row: serialises reconcile, replan and every artifact commit of one run."""
    row = c.execute(f"SELECT revision, plan, mode FROM {SCHEMA}.runs WHERE run_id = %s FOR UPDATE", (run_id,)).fetchone()
    if row is None:
        raise KeyError(f"unknown run {run_id}")
    return row[0], row[1], row[2]
