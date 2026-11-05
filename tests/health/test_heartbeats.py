"""Heartbeats (docs/contracts/M2a.md §10.1): hermetic over a fake pool, and the SQL of `beat` and `read_health` as `pg` tests
under `SET ROLE dsa_gateway` (the role that writes the gateway's beat and reads every service's)."""
import asyncio
import contextlib
import os
import socket

import psycopg
import pytest
from psycopg_pool import AsyncConnectionPool

from ds_agents.health import heartbeats
from ds_agents.health.heartbeats import INTERVAL_S, STALE_AFTER_S, Heartbeater, beat
from ds_agents.health.status import read_health
from ds_agents.payloads import HeartbeatDetail
from tests.health.fakes import FakeConn, FakePool

DETAIL = HeartbeatDetail(version="0.1.0", pid=7, started_at="2026-11-05T09:00:00+00:00", mode="owner")


def test_constants():
    assert (INTERVAL_S, STALE_AFTER_S) == (15, 45)


async def test_beat_upserts_the_instance_row_with_the_database_clock():
    conn = FakeConn()
    await beat(conn, "gateway", "h:1", DETAIL)
    (sql, params), = conn.calls
    assert "now()" in sql and "ON CONFLICT (service, instance) DO UPDATE" in sql
    assert params[:2] == ("gateway", "h:1")
    assert params[2].obj == {"version": "0.1.0", "pid": 7, "started_at": "2026-11-05T09:00:00+00:00", "mode": "owner",
                             "probes": {}, "announced_down": [], "counters": {}}


def test_unknown_service_and_default_instance():
    with pytest.raises(ValueError, match="service 'web'"):
        Heartbeater(FakePool(FakeConn()), "web", detail=lambda: DETAIL)
    assert Heartbeater(FakePool(FakeConn()), "api", detail=lambda: DETAIL).instance == f"{socket.gethostname()}:{os.getpid()}"


class _Stop(Exception):
    pass


async def _run_ticks(monkeypatch, hb: Heartbeater, ticks: int) -> list[float]:
    slept: list[float] = []

    async def sleep(s):
        slept.append(s)
        if len(slept) == ticks:
            raise _Stop

    monkeypatch.setattr(heartbeats.asyncio, "sleep", sleep)
    with pytest.raises(_Stop):
        await hb.run()
    return slept


async def test_run_beats_at_once_then_every_interval_with_an_async_detail(monkeypatch):
    conn = FakeConn()

    async def detail():
        return DETAIL

    slept = await _run_ticks(monkeypatch, Heartbeater(FakePool(conn), "orchestrator", detail=detail, instance="o:1",
                                                      interval_s=2.5), 3)
    assert slept == [2.5, 2.5, 2.5] and len(conn.calls) == 3


async def test_a_failed_beat_is_logged_warning_then_error_and_the_loop_goes_on(monkeypatch, caplog):
    conn = FakeConn(fail=OSError("database down"))
    await _run_ticks(monkeypatch, Heartbeater(FakePool(conn), "gateway", detail=lambda: DETAIL, instance="g:1"), 3)
    levels = [r.levelname for r in caplog.records if "heartbeat of gateway failed" in r.getMessage()]
    assert levels == ["WARNING", "ERROR", "ERROR"] and len(conn.calls) == 3
    conn.fail = None
    await _run_ticks(monkeypatch, Heartbeater(FakePool(conn), "gateway", detail=lambda: DETAIL, instance="g:1"), 1)
    assert len(conn.calls) == 4


async def test_a_failing_detail_callable_is_a_failed_beat(monkeypatch, caplog):
    def detail():
        raise RuntimeError("probe state unavailable")

    conn = FakeConn()
    await _run_ticks(monkeypatch, Heartbeater(FakePool(conn), "orchestrator", detail=detail, instance="o:1"), 2)
    assert conn.calls == [] and "heartbeat of orchestrator failed (2 in a row)" in caplog.text


async def _as_gateway(conn) -> None:
    await conn.execute("SET ROLE dsa_gateway")
    await conn.commit()


async def test_beat_and_read_health_on_postgres_as_dsa_gateway(pg_dsn):
    pool = AsyncConnectionPool(pg_dsn, min_size=1, max_size=1, open=False, configure=_as_gateway)
    await pool.open(wait=True)
    try:
        async with pool.connection() as conn:
            await beat(conn, "gateway", "old:1", DETAIL)
            await conn.execute("UPDATE core.heartbeats SET beat_at = now() - interval '10 minutes' WHERE instance = 'old:1'")
        async with pool.connection() as conn:
            await beat(conn, "gateway", "new:2", DETAIL.model_copy(update={"pid": 8}))
            await beat(conn, "gateway", "new:2", DETAIL.model_copy(update={"pid": 9}))       # an upsert, not a second row
        async with pool.connection() as conn:
            health, db_now = await read_health(conn)
        gateway, orchestrator = health[0], health[1]
        assert (gateway.state, gateway.instance, gateway.detail.pid) == ("up", "new:2", 9)
        assert 0 <= gateway.age_s < STALE_AFTER_S and db_now.tzinfo is not None
        assert orchestrator.state == "absent"
        async with pool.connection() as conn:
            await conn.execute("UPDATE core.heartbeats SET beat_at = now() - interval '1 minute'")
        async with pool.connection() as conn:
            health, _ = await read_health(conn)
        assert health[0].state == "down" and health[0].instance == "new:2"
    finally:
        await pool.close()
        await asyncio.sleep(0)


class CancelBecomesOperationalError:
    """A pool whose connection waits forever and, when its task is cancelled, raises what psycopg raises when the backend is
    gone (an outage): an ``OperationalError`` instead of the ``CancelledError``."""

    @contextlib.asynccontextmanager
    async def connection(self):
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            raise psycopg.OperationalError("consuming input failed: server closed the connection unexpectedly") from None
        yield


async def test_a_cancel_that_psycopg_turns_into_a_database_error_still_stops_the_heartbeat():
    detail = HeartbeatDetail(version="0", pid=1, started_at="2026-11-05T00:00:00+00:00")
    beater = Heartbeater(CancelBecomesOperationalError(), "gateway", detail=lambda: detail, interval_s=60)
    task = asyncio.create_task(beater.run())
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 2)
