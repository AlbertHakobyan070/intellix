"""`follow` (docs/contracts/M1.md §8.4): a run's events in `seq` order with no gaps, woken by NOTIFY run_events and
re-reading the table on every wake-up and at least every `poll_s`, so a lost NOTIFY delays an event by at most `poll_s`."""
import asyncio
import time
from contextlib import aclosing

import pytest
from pydantic import ValidationError

from ds_agents.db.pool import connect
from ds_agents.events import listen
from ds_agents.events.append import append_event
from ds_agents.events.listen import EventRow, follow
from tests.events.support import STEP, seed_run


async def take(stream, n: int, *, timeout: float = 15.0) -> list[EventRow]:
    """The next `n` rows of the stream (it stays open), or TimeoutError."""
    rows: list[EventRow] = []
    async with asyncio.timeout(timeout):
        async for row in stream:
            rows.append(row)
            if len(rows) == n:
                break
    return rows


async def add(conn, run: str, count: int, *, first: int = 0, pause: float = 0.0, committed: list | None = None) -> None:
    """`count` events, one transaction each; `committed` collects the monotonic time of each commit."""
    for i in range(first, first + count):
        await append_event(conn, run, "step.progress", actor="system", data={"i": i}, step_id=STEP)
        await conn.commit()
        if committed is not None:
            committed.append(time.monotonic())
        if pause:
            await asyncio.sleep(pause)


async def test_follow_yields_the_events_of_the_run_in_seq_order(pg_conn, pg_dsn, run):
    await add(pg_conn, run, 5)
    async with aclosing(follow(pg_dsn, run)) as stream:
        rows = await take(stream, 5)
    assert [r.seq for r in rows] == [1, 2, 3, 4, 5]
    assert [r.data["i"] for r in rows] == [0, 1, 2, 3, 4]
    first = rows[0]
    assert (first.run_id, first.kind, first.actor, first.level, first.step_id, first.summary) == (
        run, "step.progress", "system", "info", STEP, "")
    assert first.ts.utcoffset() is not None and first.schema_v == 1 and first.cost is None


async def test_after_seq_skips_what_the_caller_already_has(pg_conn, pg_dsn, run):
    await add(pg_conn, run, 5)
    async with aclosing(follow(pg_dsn, run, after_seq=3)) as stream:
        assert [r.seq for r in await take(stream, 2)] == [4, 5]


async def test_follow_yields_only_the_events_of_its_own_run(pg_conn, pg_dsn, run):
    other = await seed_run(pg_conn, 2)
    await add(pg_conn, other, 3, first=100)
    await add(pg_conn, run, 2)
    await add(pg_conn, other, 1, first=200)
    async with aclosing(follow(pg_dsn, run)) as stream:
        rows = await take(stream, 2)
        await add(pg_conn, other, 1, first=300)
        await add(pg_conn, run, 1, first=2)
        rows += await take(stream, 1)
    assert [(r.run_id, r.seq, r.data["i"]) for r in rows] == [(run, 1, 0), (run, 2, 1), (run, 3, 2)]


async def test_an_event_appended_while_waiting_arrives_by_notify_not_by_the_poll(pg_conn, pg_dsn, run):
    await add(pg_conn, run, 1)
    async with aclosing(follow(pg_dsn, run, poll_s=300.0)) as stream:
        assert [r.seq for r in await take(stream, 1)] == [1]          # the stream is up, listening and has read the table
        await add(pg_conn, run, 1, first=1)
        assert [r.seq for r in await take(stream, 1, timeout=10.0)] == [2]


async def test_dropping_every_notification_delays_an_event_by_at_most_poll_s(pg_conn, pg_dsn, run, monkeypatch):
    monkeypatch.setattr(listen, "CHANNEL", "run_events_nobody_notifies")           # every NOTIFY of core.append_event is lost
    poll_s, committed, arrived = 0.25, [], []
    await add(pg_conn, run, 1)
    async with aclosing(follow(pg_dsn, run, poll_s=poll_s)) as stream:
        await take(stream, 1)
        writer = asyncio.create_task(add(pg_conn, run, 8, first=1, pause=0.1, committed=committed))
        rows = []
        async with asyncio.timeout(30):
            async for row in stream:
                rows.append(row)
                arrived.append(time.monotonic())
                if len(rows) == 8:
                    break
        await writer
    assert [r.seq for r in rows] == list(range(2, 10))
    # 1.5 s of slack for a loaded machine
    assert max(got - sent for got, sent in zip(arrived, committed, strict=True)) <= poll_s + 1.5


async def test_with_the_channel_dead_and_a_long_poll_nothing_arrives(pg_conn, pg_dsn, run, monkeypatch):
    """The control of the test above: it measures the poll because the NOTIFY really is gone."""
    monkeypatch.setattr(listen, "CHANNEL", "run_events_nobody_notifies")
    await add(pg_conn, run, 1)
    async with aclosing(follow(pg_dsn, run, poll_s=300.0)) as stream:
        await take(stream, 1)
        await add(pg_conn, run, 1, first=1)
        with pytest.raises(TimeoutError):
            await take(stream, 1, timeout=1.5)


async def test_concurrent_appenders_are_followed_without_gaps_and_in_order(pg_dsn, run):
    conns = [await connect(pg_dsn) for _ in range(4)]
    try:
        async with aclosing(follow(pg_dsn, run)) as stream:
            writers = [asyncio.create_task(add(conn, run, 25, first=k * 25)) for k, conn in enumerate(conns)]
            rows = await take(stream, 100, timeout=60.0)
            await asyncio.gather(*writers)
    finally:
        for conn in conns:
            await conn.close()
    assert [r.seq for r in rows] == list(range(1, 101))
    assert sorted(r.data["i"] for r in rows) == list(range(100))


async def test_a_rolled_back_append_leaves_neither_an_event_nor_a_gap(pg_conn, pg_dsn, run):
    async with aclosing(follow(pg_dsn, run, poll_s=0.2)) as stream:
        reader = asyncio.create_task(take(stream, 2, timeout=30.0))
        await asyncio.sleep(0.5)                                       # the stream is up and polling
        await append_event(pg_conn, run, "step.progress", actor="system", data={"i": "never committed"})
        await asyncio.sleep(0.8)                                       # several polls pass over the uncommitted row
        assert not reader.done()
        await pg_conn.rollback()
        await add(pg_conn, run, 2)
        rows = await reader
    assert [(r.seq, r.data["i"]) for r in rows] == [(1, 0), (2, 1)]


async def test_a_backlog_larger_than_one_read_is_delivered_whole(pg_conn, pg_dsn, run, monkeypatch):
    monkeypatch.setattr(listen, "BATCH", 7)
    await pg_conn.execute("INSERT INTO core.events (run_id, seq, kind, actor, data) "
                          "SELECT %s, n, 'step.progress', 'system', jsonb_build_object('i', n) FROM generate_series(1, 30) n",
                          (run,))
    await pg_conn.commit()
    async with aclosing(follow(pg_dsn, run)) as stream:
        assert [r.seq for r in await take(stream, 30)] == list(range(1, 31))


async def test_closing_the_stream_closes_its_connection(pg_conn, pg_dsn, run):
    async def listeners() -> int:
        await pg_conn.commit()                                 # pg_stat_activity is one snapshot per transaction
        cur = await pg_conn.execute("SELECT count(*) FROM pg_stat_activity "
                                    "WHERE application_name = %s AND datname = current_database()", (listen.APPLICATION_NAME,))
        return (await cur.fetchone())[0]

    await add(pg_conn, run, 1)
    stream = follow(pg_dsn, run)
    await take(stream, 1)
    assert await listeners() == 1
    await stream.aclose()
    for _ in range(40):                                        # the server notices the closed socket a moment later
        if await listeners() == 0:
            break
        await asyncio.sleep(0.05)
    assert await listeners() == 0


async def test_event_row_is_a_frozen_model_of_the_columns_of_core_events(pg_conn, pg_dsn, run):
    cur = await pg_conn.execute("SELECT column_name FROM information_schema.columns "
                                "WHERE table_schema = 'core' AND table_name = 'events' ORDER BY ordinal_position")
    assert list(EventRow.model_fields) == [name for (name,) in await cur.fetchall()]
    await add(pg_conn, run, 1)
    async with aclosing(follow(pg_dsn, run)) as stream:
        [row] = await take(stream, 1)
    with pytest.raises(ValidationError, match="frozen"):
        row.seq = 99
