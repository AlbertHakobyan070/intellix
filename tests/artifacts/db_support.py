"""Database helpers of the artifact tests (M1-3): a seeded project and run, `register` with sensible defaults, and the rows and
events a test looks at."""
from __future__ import annotations

from psycopg.rows import namedtuple_row

from ds_agents.artifacts.registry import ArtifactRow, register
from tests.artifacts.support import PROJECT, cas_location, run_id, sha


async def seed_run(conn, n: int = 1, project: str = PROJECT) -> str:
    """`project` and a running run of it; committed."""
    await conn.execute("INSERT INTO core.projects (id, title) VALUES (%s, 'Demo') ON CONFLICT (id) DO NOTHING", (project,))
    await conn.execute(
        "INSERT INTO core.runs (id, project_id, tier, status, request, origin, data_policy, engines_profile) "
        "VALUES (%s, %s, 'T2', 'running', '{}', 'cli', 'cloud_ok', 'free-proxy')", (run_id(n), project))
    await conn.commit()
    return run_id(n)


async def bind(conn, alias: str, *, data: bytes = b"one", revision: int = 1, attempt: int = 1, **override) -> ArtifactRow:
    """`register` for `data` as a CAS result.json at (revision, attempt); `override` replaces any other argument."""
    arguments = {
        "alias": alias, "sha256": sha(data), "kind": "result.json", "media_type": "application/json", "size_bytes": len(data),
        "revision": revision, "attempt": attempt, "location": cas_location(sha(data))}
    arguments.update(override)
    return await register(conn, **arguments)


async def artifact_rows(conn) -> list:
    """Every row of `core.artifacts` as named tuples, by alias."""
    cur = conn.cursor(row_factory=namedtuple_row)
    await cur.execute("SELECT alias, sha256, revision, attempt, storage, location, created_at, bound_at "
                      "FROM core.artifacts ORDER BY alias")
    return await cur.fetchall()


async def event_rows(conn, run: str, kind: str | None = None) -> list:
    """The run's events in `seq` order, as named tuples (seq, kind, level, actor, step_id, attempt, summary, data)."""
    cur = conn.cursor(row_factory=namedtuple_row)
    await cur.execute("SELECT seq, kind, level, actor, step_id, attempt, summary, data FROM core.events "
                      "WHERE run_id = %s AND (%s::text IS NULL OR kind = %s) ORDER BY seq", (run, kind, kind))
    return await cur.fetchall()
