"""M6-2b: the ``resolve_conflict`` handler (M6.md §3.4, M6-D34). One resolved ``knowledge.conflict`` event, no bundle."""
from __future__ import annotations

import psycopg
import pytest
from psycopg.types.json import Jsonb

from ds_agents.db.pool import make_pool
from ds_agents.engine import commands
from ds_agents.engine.commands import CommandRow
from ds_agents.knowledge import commands as kcommands

RUN = "run_" + "1".zfill(26)
BUNDLE = "b" * 64
OTHER = "c" * 64
BID = "eb_" + "a" * 26
SHA = "a" * 64


@pytest.fixture
def db(pg_dsn):
    with psycopg.connect(pg_dsn, autocommit=True) as conn:
        conn.execute("INSERT INTO core.projects (id, title, data_policy) VALUES ('demo', 'demo', 'cloud_ok')")
        conn.execute("INSERT INTO core.runs (id, project_id, tier, status, title, request, origin, data_policy, engines_profile, "
                     "current_revision) VALUES (%s, 'demo', 'T2', 'running', '', %s, 'cli', 'cloud_ok', 'free-proxy', 1)",
                     (RUN, Jsonb({"text": "q", "actor": "cli"})))
        conn.execute("INSERT INTO core.plan_revisions (run_id, revision, digest, ir, reason, status) VALUES (%s, 1, %s, %s, 'r', "
                     "'approved')", (RUN, SHA, Jsonb({})))
        yield conn


@pytest.fixture
async def pool(pg_dsn, monkeypatch):
    monkeypatch.setattr(commands, "_HANDLERS", {k: v for k, v in commands._HANDLERS.items() if k != "resolve_conflict"})
    p = make_pool(pg_dsn, name="dsa-conflict-test", min_size=1, max_size=2)
    await p.open()
    try:
        yield p
    finally:
        await p.close()


def attempt(db, sha: str = BUNDLE, producer: str | None = "knowledge.program") -> None:
    out = {"name": "evidence_q1", "alias": "x", "sha256": sha, **({} if producer is None else {"producer": producer})}
    db.execute("INSERT INTO core.step_attempts (run_id, revision, step_id, attempt, step_key, status, substrate_ref, resource, "
               "outputs) VALUES (%s, 1, 'know.ask', 1, %s, 'succeeded', 'x', 'batch', %s)", (RUN, SHA, Jsonb([out])))


def conflict(db, *, cid="cf1", status="open", sha: str = BUNDLE, actor="system", winner=None, items=("nx001", "ar001")) -> None:
    data = {"bundle_id": BID, "bundle_sha256": sha, "conflict_id": cid, "rule": "method", "status": status, "items": list(items),
            "winner": winner, "note": "owner" if actor != "system" else ""}
    db.execute("SELECT core.append_event(%s, 'knowledge.conflict', %s, %s)", (RUN, actor, Jsonb(data)))


def events(db) -> list[tuple]:
    return db.execute("SELECT actor, data FROM core.events WHERE run_id = %s AND kind = 'knowledge.conflict' ORDER BY seq",
                      (RUN,)).fetchall()


def tables(db) -> tuple:
    return tuple(db.execute(f"SELECT count(*) FROM core.{t}").fetchone() for t in ("artifacts", "evidence_index"))


async def resolve(pool, actor="console:7", **over):
    kcommands.register(pool=pool)
    payload = {"run_id": RUN, "bundle_sha256": BUNDLE, "conflict_id": "cf1", "winner": "nx001", **over}
    row = CommandRow(id=1, kind="resolve_conflict", run_id=RUN, payload=payload, actor=actor, dedupe_key=None, created_ms=0)
    async with pool.connection() as conn, conn.transaction():
        return (await commands.handler_for("resolve_conflict")(None, conn, row)).result


@pytest.mark.pg
async def test_an_open_conflict_gets_one_resolved_event_and_no_bundle(db, pool):
    attempt(db)
    conflict(db)
    before = tables(db)
    result = await resolve(pool)
    assert result.ok and result.code == "applied"
    rows = events(db)
    assert len(rows) == 2 and rows[1][0] == "owner:7"
    assert rows[1][1] == {"bundle_id": BID, "bundle_sha256": BUNDLE, "conflict_id": "cf1", "rule": "method", "status": "resolved",
                          "items": ["nx001", "ar001"], "winner": "nx001", "note": "owner"}
    assert tables(db) == before
    again = await resolve(pool)                       # the second identical command appends nothing
    assert again.ok and again.code == "already" and len(events(db)) == 2


@pytest.mark.pg
@pytest.mark.parametrize("case", ["winner_outside", "unknown_conflict", "no_producer", "other_winner_after", "unknown_bundle"])
async def test_a_refused_command_appends_nothing_and_carries_a_code(db, pool, case):
    over: dict = {}
    if case == "no_producer":
        attempt(db, producer=None)
    else:
        attempt(db)
    conflict(db)
    if case == "winner_outside":
        over["winner"] = "wb009"
    elif case == "unknown_conflict":
        over["conflict_id"] = "nope"
    elif case == "unknown_bundle":
        over["bundle_sha256"] = OTHER
    elif case == "other_winner_after":
        assert (await resolve(pool)).ok
        over["winner"] = "ar001"
    n = len(events(db))
    result = await resolve(pool, **over)
    assert not result.ok and result.code in {"not_found", "invalid_state", "invalid_payload"} and result.message
    assert len(events(db)) == n


@pytest.mark.pg
async def test_setup_registers_the_handler(pool):
    assert commands.handler_for("resolve_conflict") is None
    kcommands.register(pool=pool)
    handler = commands.handler_for("resolve_conflict")
    assert handler is not None
    kcommands.register(pool=pool)
    assert commands.handler_for("resolve_conflict") is handler
