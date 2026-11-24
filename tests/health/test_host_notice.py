"""M4-11: the orchestrator's host-state notice (docs/contracts/M4a.md §8; ADR-0008 amendment A1), against a throwaway database
(``pg``): the real ``core.outbox`` UNIQUE ``dedupe_key``, the real ``core.heartbeats`` and ``core.events``.

A change of the ``host_snapshot`` probe's state between heartbeats enqueues one owner notice with a null ``run_id`` and appends no
event; an unchanged state enqueues none. A process's first beat compares with the freshest ``orchestrator`` row of any
instance."""
from __future__ import annotations

import logging

import pytest

from ds_agents.db.pool import connect, make_pool
from ds_agents.engine.orchestrator import HostNoticeHeartbeater
from ds_agents.payloads import HeartbeatDetail, ProbeResult
from tests.engine.test_orchestrator import engines  # noqa: F401, F811  (a fixture serve() needs)

AT = "2026-11-09T00:00:00+00:00"
OWNER = 42
NOTICES = "SELECT dedupe_key, run_id, payload FROM core.outbox WHERE dedupe_key LIKE 'host_snapshot:%%' ORDER BY id"


class Probe:
    """The latest probe results a beat reports; ``state`` None means the probe has not run yet (no ``host_snapshot`` key)."""

    def __init__(self, state: str | None) -> None:
        self.state = state

    def detail(self) -> HeartbeatDetail:
        age = 12 if self.state == "fresh" else "null"
        probes = {} if self.state is None else {"host_snapshot": ProbeResult(
            ok=self.state == "fresh", at=AT, detail=f"host_state={self.state} host_age_s={age}")}
        return HeartbeatDetail(version="test", pid=1, started_at=AT, probes=probes)


@pytest.fixture
async def pool(pg_dsn):
    p = make_pool(pg_dsn, name="host-notice-test", max_size=2)
    await p.open()
    yield p
    await p.close()


@pytest.fixture
def sql(pg_dsn):
    async def run(query: str, params: tuple = ()) -> list[tuple]:
        async with await connect(pg_dsn, autocommit=True) as conn:
            cur = await conn.execute(query, params)
            return await cur.fetchall() if cur.description else []
    return run


def process(pool, instance: str, state: str | None, owner: int | None = OWNER) -> tuple[HostNoticeHeartbeater, Probe]:
    probe = Probe(state)
    return HostNoticeHeartbeater(pool, detail=probe.detail, owner_chat_id=owner, instance=instance, notice_after_s=0), probe


async def test_a_change_enqueues_one_owner_notice_with_a_null_run_id_and_appends_no_event(pool, sql):
    events = (await sql("SELECT count(*) FROM core.events"))[0][0]
    beater, probe = process(pool, "host:1", "fresh")
    await beater.beat_once()
    assert await sql(NOTICES) == []                                              # first beat, fresh, no row: no change
    probe.state = "stale"
    await beater.beat_once()
    (key, run_id, payload), = await sql(NOTICES)
    beat_at = (await sql("SELECT beat_at FROM core.heartbeats WHERE service = 'orchestrator' AND instance = 'host:1'"))[0][0]
    assert key == f"host_snapshot:stale:{beat_at.isoformat()}" and run_id is None
    assert payload["chat_id"] == OWNER and "stale" in payload["text"]
    await beater.beat_once()                                                     # unchanged: nothing more
    assert len(await sql(NOTICES)) == 1
    assert (await sql("SELECT count(*) FROM core.events"))[0][0] == events      # never an event (core.events.run_id is NOT NULL)


async def test_absent_then_fresh_then_absent_enqueues_two_absent_notices_and_one_fresh(pool, sql):
    beater, probe = process(pool, "host:1", "absent")
    await beater.beat_once()
    probe.state = "fresh"
    await beater.beat_once()
    probe.state = "absent"
    await beater.beat_once()
    keys = [k for k, _, _ in await sql(NOTICES)]
    assert [k.split(":")[1] for k in keys] == ["absent", "fresh", "absent"] and len(set(keys)) == 3   # distinct beat_at parts


async def test_a_change_between_two_non_fresh_states_is_a_change(pool, sql):
    beater, probe = process(pool, "host:1", "stale")
    await beater.beat_once()
    probe.state = "unknown"
    await beater.beat_once()
    assert [k.split(":")[1] for k, _, _ in await sql(NOTICES)] == ["stale", "unknown"]


@pytest.mark.parametrize(("then", "notices"), [("stale", 1), ("fresh", 2)])
async def test_a_restart_repeats_nothing_and_forgets_nothing(pool, sql, then, notices):
    """Two heartbeat loops with different instance names, one after the other: the second's first beat compares with the first
    one's row. The first saw ``stale`` (its notice is the first); unchanged enqueues none, changed exactly one."""
    old, old_probe = process(pool, "host:1", "fresh")
    await old.beat_once()
    old_probe.state = "stale"
    await old.beat_once()
    assert len(await sql(NOTICES)) == 1
    new, _ = process(pool, "host:2", then)
    await new.beat_once()
    assert len(await sql(NOTICES)) == notices
    await new.beat_once()
    assert len(await sql(NOTICES)) == notices                                    # and its own next beat repeats nothing


@pytest.mark.parametrize(("state", "notices"), [("stale", 1), ("fresh", 0)])
async def test_with_no_orchestrator_row_the_previous_state_counts_as_fresh(pool, sql, state, notices):
    assert await sql("SELECT 1 FROM core.heartbeats WHERE service = 'orchestrator'") == []
    beater, _ = process(pool, "host:1", state)
    await beater.beat_once()
    assert len(await sql(NOTICES)) == notices


async def test_a_previous_row_without_the_probe_counts_as_fresh(pool, sql):
    first, _ = process(pool, "host:1", None)
    await first.beat_once()                                                      # a beat before the first probe result
    second, _ = process(pool, "host:2", "stale")
    await second.beat_once()
    assert len(await sql(NOTICES)) == 1


async def test_a_first_beat_without_probe_results_does_not_lose_the_previous_state(pool, sql):
    old, _ = process(pool, "host:1", "stale")
    await old.beat_once()
    assert len(await sql(NOTICES)) == 1
    new, probe = process(pool, "host:2", None)                                   # the probe thread has not answered yet
    await new.beat_once()
    probe.state = "stale"
    await new.beat_once()                                                        # the state did not change across the restart
    assert len(await sql(NOTICES)) == 1
    probe.state = "fresh"
    await new.beat_once()
    assert [k.split(":")[1] for k, _, _ in await sql(NOTICES)] == ["stale", "fresh"]


async def test_a_probe_less_first_beat_that_dies_does_not_erase_the_known_state(pool, sql):
    """Finding: p1 saw stale; p2 (same instance, so the same row) beats once without the probe and dies; p3 must not repeat."""
    p1, _ = process(pool, "host:1", "stale")
    await p1.beat_once()
    p2, _ = process(pool, "host:1", None)
    await p2.beat_once()
    p3, _ = process(pool, "host:1", "stale")
    await p3.beat_once()
    assert [k.split(":")[1] for k, _, _ in await sql(NOTICES)] == ["stale"]


async def test_the_beat_and_its_notice_commit_together(pool, sql, monkeypatch):
    import ds_agents.engine.orchestrator as orchestrator

    async def boom(*a, **k):
        raise RuntimeError("outbox down")
    beater, probe = process(pool, "host:1", "fresh")
    await beater.beat_once()
    probe.state = "stale"
    monkeypatch.setattr(orchestrator, "enqueue_tg", boom)
    with pytest.raises(RuntimeError, match="outbox down"):
        await beater.beat_once()
    monkeypatch.undo()
    assert await sql(NOTICES) == []
    (detail,), = await sql("SELECT detail FROM core.heartbeats WHERE service = 'orchestrator'")
    assert detail["probes"]["host_snapshot"]["detail"].startswith("host_state=fresh")   # the failed beat left the old row whole
    await beater.beat_once()                                                     # and the retry still sees the change
    assert len(await sql(NOTICES)) == 1


async def test_without_an_owner_chat_the_change_is_logged_and_no_notice_is_sent(pool, sql, caplog):
    beater, probe = process(pool, "host:1", "fresh", owner=None)
    await beater.beat_once()
    probe.state = "stale"
    with caplog.at_level(logging.WARNING, logger="ds_agents.engine"):
        await beater.beat_once()
    assert await sql(NOTICES) == []
    assert "DSA_TELEGRAM_ALLOWED_USER_ID" in caplog.text and "stale" in caplog.text


async def test_a_change_seen_by_a_process_is_never_dropped(pool, sql):
    """No process gate: a notice per process that sees the change (a duplicate at worst, never zero)."""
    probe = Probe("fresh")
    standby = HostNoticeHeartbeater(pool, detail=probe.detail, owner_chat_id=OWNER, instance="host:2", notice_after_s=0)
    await standby.beat_once()
    probe.state = "stale"
    await standby.beat_once()
    assert len(await sql(NOTICES)) == 1


@pytest.mark.parametrize(("raw", "expected"), [(None, None), ("", None), ("42", 42), (" 42 ", 42)])
def test_owner_chat_id_reads_the_allowed_user_id(raw, expected):
    from ds_agents.engine.orchestrator import _owner_chat_id
    assert _owner_chat_id({} if raw is None else {"DSA_TELEGRAM_ALLOWED_USER_ID": raw}) == expected


@pytest.mark.parametrize("raw", ["0", "abc", "-5"])
def test_owner_chat_id_rejects_a_malformed_value(raw):
    from ds_agents.engine.orchestrator import OrchestratorExit, _owner_chat_id
    with pytest.raises(OrchestratorExit) as info:
        _owner_chat_id({"DSA_TELEGRAM_ALLOWED_USER_ID": raw})
    assert info.value.code == 2


@pytest.mark.parametrize(("then", "expected"), [("stale", ["stale"]), ("fresh", ["stale", "fresh"])])
async def test_several_probe_less_beats_keep_the_known_state_for_the_next_restart(pool, sql, then, expected):
    """Finding: only the first probe-less beat carried the stored probe; a later one wrote a row a restart read as fresh."""
    p1, _ = process(pool, "host:1", "stale")
    await p1.beat_once()
    p2, _ = process(pool, "host:2", None)
    await p2.beat_once()
    await p2.beat_once()
    await p2.beat_once()
    p3, _ = process(pool, "host:3", then)
    await p3.beat_once()
    assert [k.split(":")[1] for k, _, _ in await sql(NOTICES)] == expected




async def test_a_flap_shorter_than_the_notice_delay_sends_nothing_and_a_lasting_one_is_told_once(pool, sql):
    """L-142 (the owner, 2026-11-20: the chat filled with "unknown" / "fresh again" pairs): a problem reaches the chat only
    once it has lasted notice_after_s, and "fresh again" only after a told problem."""
    now = [1000.0]
    probe = Probe("fresh")
    beater = HostNoticeHeartbeater(pool, detail=probe.detail, owner_chat_id=OWNER, instance="host:1", notice_after_s=600,
                                   clock=lambda: now[0])
    await beater.beat_once()
    for state, step in (("unknown", 20), ("fresh", 20), ("unknown", 20), ("fresh", 20)):      # four flaps, 20 s apart
        probe.state, now[0] = state, now[0] + step
        await beater.beat_once()
    assert await sql(NOTICES) == []
    probe.state = "unknown"
    for _ in range(3):                                                           # lasting: 599 s is not yet 600
        now[0] += 299.5
        await beater.beat_once()
    assert await sql(NOTICES) == []
    for _ in range(2):                                                           # 619 s: told, then not again
        now[0] += 20
        await beater.beat_once()
    assert [k.split(":")[1] for k, _, _ in await sql(NOTICES)] == ["unknown"]
    probe.state, now[0] = "fresh", now[0] + 20
    await beater.beat_once()
    assert [k.split(":")[1] for k, _, _ in await sql(NOTICES)] == ["unknown", "fresh"]
