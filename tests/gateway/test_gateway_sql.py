"""The gateway's SQL under SET ROLE dsa_gateway (docs/contracts/M2a.md §3, §12): every statement `PgGatewayStore` runs.

These tests need the throwaway PostgreSQL server of M1 §3.3 (the `pg` marker): `pg_dsn` is a database cloned from a template
migrated to the latest version, so migrations 0010-0012 are applied. Each store call goes through a pool whose connections
`SET ROLE dsa_gateway` first, so a statement the role may not run fails here, as it would in the service."""
import json
from decimal import Decimal

import psycopg
import pytest
from psycopg import errors
from psycopg_pool import AsyncConnectionPool

from ds_agents.gateway.store import PgGatewayStore, RunLine

RUN1 = "run_01JC0000000000000000000001"
RUN2 = "run_01JC0000000000000000000002"
RUN3 = "run_01JC0000000000000000000003"


async def _as_gateway(conn) -> None:
    await conn.execute("SET ROLE dsa_gateway")
    await conn.commit()


@pytest.fixture
async def pool(pg_dsn):
    pool = AsyncConnectionPool(pg_dsn, min_size=1, max_size=2, open=False, configure=_as_gateway)
    await pool.open(wait=True)
    yield pool
    await pool.close()


@pytest.fixture
def admin(pg_dsn):
    with psycopg.connect(pg_dsn, autocommit=True) as conn:
        yield conn


def _runs(admin) -> None:
    for run_id, title, age in ((RUN1, "oldest", "3 hours"), (RUN2, "middle", "2 hours"), (RUN3, "newest", "1 hour")):
        admin.execute(
            "INSERT INTO core.runs (id, project_id, tier, status, title, request, origin, data_policy, engines_profile, "
            "created_at) VALUES (%s, 'chat', 'T0', 'running', %s, '{}', 'telegram', 'redacted', 'free-proxy', "
            "now() - %s::interval)",
            (run_id, title, age))


async def test_the_pool_runs_as_the_gateway_role(pool):
    async with pool.connection() as conn:
        assert (await (await conn.execute("SELECT current_user")).fetchone())[0] == "dsa_gateway"


async def test_insert_command_inserts_once_per_dedupe_key(pool, admin):
    store = PgGatewayStore(pool)
    payload = {"text": "hello", "reply_to": {"chat_id": 1, "message_id": 2}, "attachments": []}
    assert await store.insert_command("start_run", payload, actor="telegram:1", run_id=None, dedupe_key="tg:1:2") is True
    assert await store.insert_command("start_run", payload, actor="telegram:1", run_id=None, dedupe_key="tg:1:2") is False
    assert await store.insert_command("cancel", {"mode": "now"}, actor="telegram:1", run_id=RUN1, dedupe_key="cb:q1") is True
    rows = admin.execute("SELECT kind, run_id, payload, actor, dedupe_key, status FROM core.commands ORDER BY id").fetchall()
    assert rows == [("start_run", None, payload, "telegram:1", "tg:1:2", "new"),
                    ("cancel", RUN1, {"mode": "now"}, "telegram:1", "cb:q1", "new")]


async def test_the_gateway_cannot_read_commands_back(pool):
    async with pool.connection() as conn:
        with pytest.raises(errors.InsufficientPrivilege):
            await conn.execute("SELECT payload FROM core.commands")
    async with pool.connection() as conn:
        assert (await (await conn.execute("SELECT count(dedupe_key) FROM core.commands")).fetchone())[0] == 0


async def test_recent_runs_are_newest_first_with_committed_spend_only(pool, admin):
    _runs(admin)
    for key, phase, qty in (("1" * 64, "reserve", "0.50"), ("1" * 64, "commit", "0.125"), ("2" * 64, "commit", "0.04"),
                            ("2" * 64, "release", "0.99")):
        admin.execute("INSERT INTO core.ledger (run_id, call_key, kind, phase, qty) VALUES (%s, %s, 'llm_usd', %s, %s)",
                      (RUN3, key, phase, qty))
    store = PgGatewayStore(pool)
    assert await store.recent_runs(10) == [
        RunLine(RUN3, "T0", "running", "newest", Decimal("0.165")),
        RunLine(RUN2, "T0", "running", "middle", None),
        RunLine(RUN1, "T0", "running", "oldest", None)]
    assert [r.id for r in await store.recent_runs(2)] == [RUN3, RUN2]


async def test_recent_runs_of_an_empty_database(pool):
    assert await PgGatewayStore(pool).recent_runs(10) == []


async def test_heartbeat_age_is_that_of_the_freshest_instance(pool, admin):
    store = PgGatewayStore(pool)
    assert await store.heartbeat_age("orchestrator") is None
    admin.execute("INSERT INTO core.heartbeats (service, instance, beat_at) VALUES "
                  "('orchestrator', 'old:1', now() - interval '10 minutes')")
    assert 590 < await store.heartbeat_age("orchestrator") < 700
    admin.execute("INSERT INTO core.heartbeats (service, instance, beat_at) VALUES ('orchestrator', 'new:2', now())")
    assert await store.heartbeat_age("orchestrator") < 10
    assert await store.heartbeat_age("gateway") is None


async def test_freshest_heartbeat_returns_its_detail(pool, admin):
    store = PgGatewayStore(pool)
    assert await store.freshest_heartbeat("gateway") is None
    admin.execute("INSERT INTO core.heartbeats (service, instance, beat_at, detail) VALUES "
                  "('gateway', 'a:1', now() - interval '1 hour', '{\"pid\": 1}'), ('gateway', 'b:2', now(), '{\"pid\": 2}')")
    age, detail = await store.freshest_heartbeat("gateway")
    assert age < 10 and detail == {"pid": 2}


async def test_the_dead_count_covers_the_last_24_hours_of_gateway_chat_rows(pool, admin):
    store = PgGatewayStore(pool)
    assert await store.outbox_dead_count() == 0

    def dead(key, *, consumer="gateway", side="L1", done="now()"):
        admin.execute(
            "INSERT INTO core.outbox (dedupe_key, kind, side_effect, consumer, payload, status, next_attempt_at, done_at) "
            f"VALUES (%s, 'tg.send', %s, %s, '{{}}', 'failed', 'infinity', {done})", (key, side, consumer))

    dead("recent-1")
    dead("recent-2")
    dead("old", done="now() - interval '25 hours'")
    dead("other-consumer", consumer="orchestrator")
    admin.execute("INSERT INTO core.outbox (dedupe_key, kind, side_effect, consumer, payload, status) "
                  "VALUES ('retrying', 'tg.send', 'L1', 'gateway', '{}', 'failed')")
    assert await store.outbox_dead_count() == 2


async def test_used_drop_files_reads_the_view_as_the_gateway_and_skips_rejected_and_telegram_commands(pool, admin):
    def ingest(key, path, size, mtime, *, source="drop", status="new"):
        payload = {"inbox_path": path, "size_bytes": size, "source": source}
        if mtime is not None:
            payload["drop_mtime_ns"] = mtime
        admin.execute("INSERT INTO core.commands (kind, payload, actor, dedupe_key, status) VALUES ('ingest', %s::jsonb, "
                      "'telegram:1', %s, %s)", (json.dumps(payload), key, status))

    ingest("k1", "drop/a.csv", 10, 111, status="new")
    ingest("k2", "drop/b.csv", 20, 222, status="taken")
    ingest("k3", "drop/c.csv", 30, 333, status="done")
    ingest("k4", "drop/d.csv", 40, 444, status="rejected")
    ingest("k5", "2026-11-04/1_e.csv", 50, None, source="telegram", status="done")
    ingest("k6", "drop/big.csv", 4 * 1024**3, 1762000000123456789, status="done")
    store = PgGatewayStore(pool)
    paths = ["drop/a.csv", "drop/b.csv", "drop/c.csv", "drop/d.csv", "drop/big.csv", "drop/never.csv", "2026-11-04/1_e.csv"]
    assert await store.used_drop_files(paths) == {
        ("drop/a.csv", 10, 111), ("drop/b.csv", 20, 222), ("drop/c.csv", 30, 333),
        ("drop/big.csv", 4 * 1024**3, 1762000000123456789)}
    assert await store.used_drop_files(["drop/a.csv"]) == {("drop/a.csv", 10, 111)}
    assert await store.used_drop_files([]) == set()


async def test_command_seen_reads_only_the_dedupe_key_as_the_gateway(pool):
    store = PgGatewayStore(pool)
    assert await store.command_seen("tg:1:2") is False
    await store.insert_command("start_run", {"text": "x"}, actor="telegram:1", run_id=None, dedupe_key="tg:1:2")
    assert await store.command_seen("tg:1:2") is True and await store.command_seen("tg:1:3") is False


async def test_the_gateway_has_no_other_access_to_the_outbox(pool):
    async with pool.connection() as conn:
        with pytest.raises(errors.InsufficientPrivilege):
            await conn.execute("SELECT 1 FROM core.outbox")
