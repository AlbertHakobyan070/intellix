"""The studio service (docs/contracts/M7.md section 9.2, M7-D21; AGENT_STUDIO.md P8): scope, the per-run cursor, the
notification and the 5 s re-read, the `<epoch>.<n>` cursors with the 2,000-delta window, and `at` from the database clock.

Every test runs on a throwaway database (`pg_dsn`) with a fake monotonic clock: `turn(0.05)` is one turn of the loop."""
from __future__ import annotations

import ast
import asyncio
import collections
import contextlib
import functools
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from psycopg.types.json import Jsonb

from ds_agents.db.pool import connect
from ds_agents.events.append import append_event
from ds_agents.events.listen import read_events
from ds_agents.studio import projector as p
from ds_agents.studio import service as svc
from ds_agents.studio.models import StudioPoll, StudioScope, StudioSnapshot
from tests.events.support import run_id
from tests.studio import scenarios as sc

ALL = StudioScope()
WAIT = 0.05


class Clock:
    """A monotonic clock that moves only when a test moves it."""

    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


@pytest.fixture
async def db(pg_dsn):
    conn = await connect(pg_dsn, autocommit=True)
    try:
        yield conn
    finally:
        await conn.close()


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
async def make(pg_dsn, clock):
    made: list[svc.StudioService] = []

    def factory(**kw) -> svc.StudioService:
        made.append(svc.StudioService(pg_dsn, monotonic=clock, **kw))
        return made[-1]

    try:
        yield factory
    finally:
        for service in made:
            await service.close()


async def rows(db, query: str, *params) -> list[tuple]:
    cur = await db.execute(query, params)
    return await cur.fetchall() if cur.description else []


async def new_run(db, n: int, *, status: str = "running", ended_min: float | None = None, project: str = "demo",
                  policy: str = "cloud_ok", created: bool = True) -> str:
    """A run row (ended `ended_min` minutes ago when given) and, unless `created` is False, its run.created."""
    run = run_id(n)
    await db.execute("INSERT INTO core.projects (id, title) VALUES (%s, %s) ON CONFLICT (id) DO NOTHING", (project, project))
    await db.execute(
        "INSERT INTO core.runs (id, project_id, tier, status, request, origin, data_policy, engines_profile, finished_at) "
        "VALUES (%s, %s, 'T2', %s, '{}', 'cli', %s, 'free-proxy', now() - make_interval(secs => %s))",
        (run, project, status, policy, None if ended_min is None else ended_min * 60))
    if created:
        await emit(db, run, "run.created", tier="T2", origin="cli", project_id=project, title=f"Run {n}", actor="owner:1")
    return run


async def emit(conn, run: str, kind: str, step: str | None = None, /, **data) -> int:
    """One event through core.append_event (which notifies run_events at commit)."""
    return await append_event(conn, run, kind, actor="system", data=data, step_id=step)


async def silent(db, run: str, kind: str, /, **data) -> None:
    """One event as append_event writes it, but with no notification: a lost NOTIFY."""
    async with db.transaction():
        (seq,), = await rows(db, "UPDATE core.runs SET last_seq = last_seq + 1 WHERE id = %s RETURNING last_seq", run)
        await db.execute("INSERT INTO core.events (run_id, seq, kind, actor, data) VALUES (%s, %s, %s, 'system', %s)",
                         (run, seq, kind, Jsonb(data)))


def ids(snapshot: StudioSnapshot) -> set[str]:
    return {chip.run_id for chip in snapshot.runs}


def status(snapshot: StudioSnapshot, run: str) -> str:
    return next(chip.status for chip in snapshot.runs if chip.run_id == run)


def bare(snapshot: StudioSnapshot) -> StudioSnapshot:
    return snapshot.model_copy(update={"cursor": ""})


def number(cursor: str) -> int:
    return int(cursor.partition(".")[2])


async def projected(db, service: svc.StudioService, runs, scope: StudioScope = ALL) -> StudioSnapshot:
    """The pure projection of what the database holds, at the service's instant."""
    events = [e for run in runs for e in await read_events(db, run)]
    return p.project(events, service.plans, service.snapshot(scope).at, scope)


# --- scope -------------------------------------------------------------------------------------------------------------------


async def test_start_folds_every_non_terminal_run_and_each_run_for_10_minutes_after_it_ends(db, make, clock):
    live = await new_run(db, 1)
    paused = await new_run(db, 2, status="paused")
    fresh = await new_run(db, 3, status="completed", ended_min=9)
    old = await new_run(db, 4, status="failed", ended_min=11)
    service = make()
    await service.open()
    assert ids(service.snapshot(ALL)) == {live, paused, fresh}
    assert service.state.last_seq(old) == 0                                  # never read: memory is bounded

    sub = service.subscribe(ALL)
    await db.execute("UPDATE core.runs SET finished_at = now() - interval '601 seconds' WHERE id = %s", (fresh,))
    clock.t += 4.5
    await service.turn(WAIT)
    assert fresh in ids(service.snapshot(ALL))                               # the scope is re-read every 5 s, not sooner
    clock.t += 0.5
    await service.turn(WAIT)
    assert ids(service.snapshot(ALL)) == {live, paused}
    assert service.state.last_seq(fresh) == 0 and fresh not in service.plans
    removed = [d for d in sub.pending() if d.kind == "run_removed"]
    assert [d.run_id for d in removed] == [fresh]
    await emit(db, old, "run.started", status="running")                     # a notification of a run out of scope
    await service.turn(WAIT)
    assert service.state.last_seq(old) == 0 and ids(service.snapshot(ALL)) == {live, paused}


async def test_a_run_that_ends_stays_10_minutes_by_the_database_clock(db, make, clock):
    run = await new_run(db, 1)
    service = make()
    await service.open()
    await emit(db, run, "run.completed", status="completed")
    await db.execute("UPDATE core.runs SET status = 'completed', finished_at = now() WHERE id = %s", (run,))
    clock.t += 5
    await service.turn(WAIT)
    assert status(service.snapshot(ALL), run) == "completed"                 # ended, still shown
    await db.execute("UPDATE core.runs SET finished_at = now() - interval '10 minutes 1 second' WHERE id = %s", (run,))
    clock.t += 5
    await service.turn(WAIT)
    assert ids(service.snapshot(ALL)) == set()


# --- the per-run cursor, the notification and the 5 s re-read ----------------------------------------------------------------


async def test_an_event_that_commits_with_a_smaller_id_after_another_runs_larger_id_is_folded(db, pg_dsn, make):
    """M7-D21: `id` is given at insert, so run A's event can commit after run B's larger id; `id > cursor` would skip it."""
    a, b = await new_run(db, 1), await new_run(db, 2)
    service = make()
    await service.open()
    slow = await connect(pg_dsn)                                             # a transaction that stays open
    try:
        await emit(slow, a, "run.started", status="running")                 # the smaller id, not committed yet
        await emit(db, b, "run.started", status="running")                   # the larger id, committed first
        await service.turn(WAIT)
        snap = service.snapshot(ALL)
        assert (status(snap, a), status(snap, b)) == ("created", "running")
        assert (service.state.last_seq(a), service.state.last_seq(b)) == (1, 2)
        await slow.commit()
    finally:
        await slow.close()
    await service.turn(WAIT)
    assert status(service.snapshot(ALL), a) == "running" and service.state.last_seq(a) == 2
    (id_a,), = await rows(db, "SELECT id FROM core.events WHERE run_id = %s AND seq = 2", a)
    (id_b,), = await rows(db, "SELECT id FROM core.events WHERE run_id = %s AND seq = 2", b)
    assert id_a < id_b                                                       # the case the id cursor loses
    assert bare(service.snapshot(ALL)) == await projected(db, service, (a, b))


async def test_a_notification_names_the_run_to_read_and_a_lost_one_costs_at_most_5_s(db, make, clock):
    a, b = await new_run(db, 1), await new_run(db, 2)
    service = make()
    await service.open()
    await silent(db, a, "run.started", status="running")
    await silent(db, b, "run.started", status="running")
    await service.turn(WAIT)
    assert (service.state.last_seq(a), service.state.last_seq(b)) == (1, 1)  # nothing said so: nothing read
    await db.execute("SELECT pg_notify('run_events', %s)", (f"{a}:2",))
    await service.turn(WAIT)
    assert (service.state.last_seq(a), service.state.last_seq(b)) == (2, 1)  # the payload chose the run
    clock.t += 4.5
    await service.turn(WAIT)
    assert service.state.last_seq(b) == 1
    clock.t += 0.5
    await service.turn(WAIT)
    assert service.state.last_seq(b) == 2 and status(service.snapshot(ALL), b) == "running"
    for payload in ("not a payload", f"{run_id(9)}:1", ":", f"{a}:x"):       # a hint only: never an error
        await db.execute("SELECT pg_notify('run_events', %s)", (payload,))
    await service.turn(WAIT)
    assert service.healthy


async def test_a_burst_of_events_of_several_runs_is_folded_in_one_turn(db, make):
    a, b = await new_run(db, 1), await new_run(db, 2)
    service = make()
    await service.open()
    for run in (a, b, a, b):
        await emit(db, run, "run.classified", tier="T2", confidence=0.9)
    await asyncio.sleep(0.2)                                                 # the notifications reach the listener
    await service.turn(WAIT)
    assert (service.state.last_seq(a), service.state.last_seq(b)) == (3, 3)


async def test_new_runs_come_from_core_runs_at_their_notification_or_within_5_s(db, make, clock):
    service = make()
    await service.open()
    assert service.snapshot(ALL).runs == ()
    a = await new_run(db, 1)                                                 # notified: an unknown run reads core.runs
    await service.turn(WAIT)
    assert ids(service.snapshot(ALL)) == {a}
    b = await new_run(db, 2, created=False)
    await silent(db, b, "run.created", tier="T2", origin="cli", project_id="demo", title="Run 2", actor="owner:1")
    await service.turn(WAIT)
    assert ids(service.snapshot(ALL)) == {a}
    clock.t += 5
    await service.turn(WAIT)
    assert [chip.tag for chip in service.snapshot(ALL).runs] == ["A", "B"]


# --- the fold equals the pure projection; deltas rebuild each snapshot -------------------------------------------------------


async def load(db, s: sc.Scenario, upto: int, start: int = 0) -> None:
    """The scenario's events `start` to `upto` as rows of core.events (their ts kept), each with a notification."""
    for e in s.events[start:upto]:
        async with db.transaction():
            await db.execute("UPDATE core.runs SET last_seq = %s WHERE id = %s", (e.seq, e.run_id))
            await db.execute("INSERT INTO core.events (run_id, seq, ts, kind, step_id, attempt, call_seq, actor, data) "
                             "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                             (e.run_id, e.seq, e.ts, e.kind, e.step_id, e.attempt, e.call_seq, e.actor, Jsonb(e.data)))
            await db.execute("SELECT pg_notify('run_events', %s)", (f"{e.run_id}:{e.seq}",))


async def seed(db, s: sc.Scenario) -> tuple[str, ...]:
    for run, revisions in s.plans.items():
        project = revisions[1].project
        await db.execute("INSERT INTO core.projects (id, title) VALUES (%s, %s) ON CONFLICT (id) DO NOTHING", (project, "p"))
        await db.execute("INSERT INTO core.runs (id, project_id, tier, status, request, origin, data_policy, engines_profile) "
                         "VALUES (%s, %s, 'T1', 'running', '{}', 'cli', 'cloud_ok', 'free-proxy')", (run, project))
        for n, plan in revisions.items():
            await db.execute("INSERT INTO core.plan_revisions (run_id, revision, digest, ir, reason, status) "
                             "VALUES (%s, %s, %s, %s, 'initial', 'approved')",
                             (run, n, sc.SHA, Jsonb(plan.model_dump(mode="json"))))
    return tuple(s.plans)


@pytest.mark.parametrize("scope", [ALL, StudioScope(run_id=sc.RUN_B), StudioScope(project="demo-proj")], ids=str)
async def test_the_service_equals_the_projection_and_its_deltas_rebuild_each_snapshot(db, make, clock, scope):
    s = sc.SCENARIOS["two_concurrent_runs"]
    runs = await seed(db, s)
    await load(db, s, 6)
    service = make()
    await service.open()
    assert sc.RUN_B not in service.plans                                     # a plan is read when its event is folded
    first = service.snapshot(scope)
    assert bare(first) == await projected(db, service, runs, scope)
    sub = service.subscribe(scope, first.cursor)
    assert sub.snapshot is None                                              # resumed: nothing was missed
    mine, seen = first, [number(first.cursor)]
    for upto in range(7, len(s.events) + 1):
        await load(db, s, upto, upto - 1)                                    # one more event
        await service.turn(WAIT)
        for delta in sub.pending():
            assert delta.cursor.startswith(service.epoch + ".")
            seen.append(number(delta.cursor))
            mine = p.apply_delta(mine, delta)
        now = service.snapshot(scope)
        assert mine.model_copy(update={"at": now.at, "cursor": now.cursor}) == now
        assert bare(now) == await projected(db, service, runs, scope)
    assert seen == sorted(set(seen)) and len(seen) > 3                       # every delta its own, growing number
    assert service.plans == s.plans                                          # read from core.plan_revisions
    await db.execute("UPDATE core.runs SET status = 'completed', finished_at = now() - interval '11 minutes'")
    clock.t += 5
    await service.turn(WAIT)
    assert service.plans == {} and service.snapshot(scope).runs == ()        # a dropped run takes its plans with it
    assert service.counters()["studio_orphan_events"] == 0 == service.counters()["studio_unplanned_events"]


async def test_a_plan_that_does_not_validate_is_counted_and_its_steps_are_not_guessed(db, make):
    s = sc.SCENARIOS["t1_step"]
    await seed(db, s)
    await db.execute("UPDATE core.plan_revisions SET ir = '{}'")
    await load(db, s, len(s.events))
    service = make()
    await service.open()
    assert service.plans.get(sc.RUN_A, {}) == {}
    counters = service.counters()
    assert counters["studio_plans_unreadable"] == 1 and counters["studio_unplanned_events"] > 0
    assert ids(service.snapshot(ALL)) == {sc.RUN_A}


# --- cursors: the epoch, the numbers, the window -----------------------------------------------------------------------------


async def test_the_epoch_is_8_random_hex_characters_per_service_and_a_snapshot_carries_the_cursor(db, make):
    await new_run(db, 1)
    one, two = make(), make()
    assert re.fullmatch(r"[0-9a-f]{8}", one.epoch) and one.epoch != two.epoch
    with pytest.raises(svc.StudioNotStarted):
        one.snapshot(ALL)
    await one.open()
    assert one.snapshot(ALL).cursor == f"{one.epoch}.0"                      # nothing sent yet


async def test_a_cursor_in_the_window_gets_its_deltas_and_any_other_gets_a_snapshot(db, make):
    run = await new_run(db, 1)
    service = make(window=4)
    await service.open()
    first = service.snapshot(ALL)
    await emit(db, run, "run.classified", tier="T2", confidence=0.9)
    await service.turn(WAIT)
    poll = service.poll(ALL, first.cursor)
    assert isinstance(poll, StudioPoll) and poll.snapshot is None and len(poll.deltas) >= 2
    assert poll.cursor == poll.deltas[-1].cursor == service.snapshot(ALL).cursor
    assert [number(d.cursor) for d in poll.deltas] == list(range(1, len(poll.deltas) + 1))
    mine = functools.reduce(p.apply_delta, poll.deltas, first)
    assert bare(mine) == bare(service.snapshot(ALL)).model_copy(update={"at": mine.at})
    again = service.poll(ALL, poll.cursor)                                   # up to date: no delta, no snapshot
    assert (again.snapshot, again.deltas, again.cursor) == (None, (), poll.cursor)
    middle = service.poll(ALL, poll.deltas[0].cursor)                        # a cursor in the middle of a step
    assert middle.deltas == poll.deltas[1:]

    now = service.snapshot(ALL)
    for cursor in ("", "garbage", "00000000.1", f"{service.epoch}.999", f"{service.epoch}.-1", f"{service.epoch}.x",
                   f"{service.epoch}.1.2", "deadbeef." + first.cursor.partition(".")[2]):
        fresh = service.poll(ALL, cursor)                                    # another epoch, or not a position of this one
        assert fresh.snapshot == now and fresh.deltas == () and fresh.cursor == now.cursor
        assert service.subscribe(ALL, cursor).snapshot == now

    await emit(db, run, "run.planned", revision=1, digest=sc.SHA, reason="initial")
    await emit(db, run, "run.started", status="running")
    await emit(db, run, "gate.opened", gate_id=sc.GATE_1, kind="plan", payload_sha256=sc.SHA)
    await service.turn(WAIT)
    await service.turn(WAIT)
    sent = number(service.snapshot(ALL).cursor)
    assert sent > 6                                                          # more than the window of 4 holds
    outside = service.poll(ALL, first.cursor)
    assert outside.snapshot == service.snapshot(ALL) and outside.deltas == ()
    edge = service.poll(ALL, f"{service.epoch}.{sent - 4}")                  # the oldest cursor still served
    assert edge.snapshot is None and [number(d.cursor) for d in edge.deltas] == [sent - 3, sent - 2, sent - 1, sent]
    assert service.poll(ALL, f"{service.epoch}.{sent - 5}").snapshot is not None


def test_the_window_holds_2000_deltas_the_reread_is_5_s_the_clock_sample_60_s_and_a_run_stays_10_minutes():
    assert (svc.WINDOW, svc.REREAD_S, svc.CLOCK_SAMPLE_S, svc.KEEP_ENDED_S) == (2000, 5.0, 60.0, 600.0)


async def test_a_scope_first_asked_for_later_cannot_resume_from_an_earlier_cursor(db, make):
    run = await new_run(db, 1)
    service = make()
    await service.open()
    first = service.snapshot(ALL)
    await emit(db, run, "run.classified", tier="T2", confidence=0.9)
    await service.turn(WAIT)
    one = StudioScope(run_id=run)
    assert service.poll(one, first.cursor).snapshot is not None              # its deltas were not kept before it was asked
    assert service.poll(one, first.cursor).snapshot is not None              # nor from before it was first asked
    here = service.snapshot(one).cursor
    await emit(db, run, "run.started", status="running")
    await service.turn(WAIT)
    poll = service.poll(one, here)
    assert poll.snapshot is None and [d.kind for d in poll.deltas] == ["run"]
    assert poll.deltas[0].run.tag == "A" and service.poll(ALL, here).deltas[0].run == poll.deltas[0].run


# --- subscriptions -----------------------------------------------------------------------------------------------------------


async def test_a_subscription_gets_the_missed_deltas_then_the_live_ones_and_ends_explicitly(db, make):
    run = await new_run(db, 1)
    service = make(window=8)
    await service.open()
    first = service.snapshot(ALL)
    await emit(db, run, "run.classified", tier="T2", confidence=0.9)
    await service.turn(WAIT)
    sub = service.subscribe(ALL, first.cursor)
    missed = service.poll(ALL, first.cursor).deltas
    assert sub.snapshot is None and await sub.get() == missed[0]
    waiting = asyncio.ensure_future(_drain(sub, len(missed)))                # the rest, then one live delta
    await emit(db, run, "run.started", status="running")
    await service.turn(WAIT)
    got = await asyncio.wait_for(waiting, 5)
    assert got[:-1] == list(missed[1:]) and got[-1].kind == "run" and got[-1].run.status == "running"

    sub.close()
    with pytest.raises(svc.StudioClosed):
        await sub.get()
    slow = service.subscribe(ALL)                                            # nobody reads it
    assert slow.snapshot == service.snapshot(ALL)
    for kind in ("run.paused", "run.resumed") * 5:
        await emit(db, run, kind, status="paused" if kind == "run.paused" else "running")
    await asyncio.sleep(0.2)
    await service.turn(WAIT)
    with pytest.raises(svc.StudioLagged):                                    # more than the window: reconnect, not silence
        await asyncio.wait_for(slow.get(), 5)                                # each of these short batches is a step per event
    await service.close()
    with pytest.raises(svc.StudioClosed):
        service.subscribe(ALL)


async def test_the_scopes_kept_are_bounded_and_a_scope_with_a_subscriber_stays(db, make):
    run = await new_run(db, 1)
    service = make()
    await service.open()
    held, loose = StudioScope(project="held"), StudioScope(project="loose")
    sub = service.subscribe(held)
    cursor = service.snapshot(loose).cursor
    assert service.poll(loose, cursor).snapshot is None
    polled = StudioScope(project="polled")
    mine = service.snapshot(polled).cursor
    for n in range(svc.MAX_SCOPES):
        service.snapshot(StudioScope(project=f"p{n}"))
        assert service.poll(polled, mine).snapshot is None                   # a poll is a request: never the least recent
    assert service.poll(held, cursor).snapshot is None                       # kept: someone listens
    await emit(db, run, "run.started", status="running")
    await service.turn(WAIT)
    for n in range(svc.MAX_SCOPES):
        service.snapshot(StudioScope(project=f"p{n}"))
    assert service.poll(loose, cursor).snapshot is not None                  # dropped: a snapshot, and it is kept again
    assert len(service._views) <= svc.MAX_SCOPES + 1 and sub.pending() == []


async def test_an_unexpected_error_in_the_loop_is_logged_and_closes_the_service(db, pg_dsn, monkeypatch, caplog):
    await new_run(db, 1)
    service = svc.StudioService(pg_dsn)

    async def broken(wait_s: float = 0.0) -> None:
        raise RuntimeError("ZQX-M7-SENTINEL")

    monkeypatch.setattr(service, "turn", broken)
    with caplog.at_level("CRITICAL", logger="ds_agents.studio"):
        await service.start()
        sub = service.subscribe(ALL)
        with pytest.raises(svc.StudioClosed):
            await asyncio.wait_for(sub.get(), 5)
    assert [r.levelname for r in caplog.records if r.name == "ds_agents.studio"] == ["CRITICAL"]
    assert "ZQX-M7-SENTINEL" not in caplog.text and "RuntimeError at test_service.py, broken, line" in caplog.text
    assert all(r.exc_info is None and r.exc_text is None for r in caplog.records)
    assert not service.healthy
    with pytest.raises(svc.StudioClosed):
        service.snapshot(ALL)
    await service.close()


async def _drain(sub, count: int) -> list:
    return [await sub.get() for _ in range(count)]


async def test_start_runs_the_loop_and_close_ends_it(db, pg_dsn):
    run = await new_run(db, 1)
    service = svc.StudioService(pg_dsn)                                      # the real monotonic clock
    await service.start()
    try:
        sub = service.subscribe(ALL)
        await emit(db, run, "run.started", status="running")
        delta = await asyncio.wait_for(sub.get(), 5)
        assert delta.kind == "run" and delta.run.status == "running"
    finally:
        await service.close()
    await service.close()                                                    # closing twice is fine
    with pytest.raises(svc.StudioClosed):
        await sub.get()


# --- notes -------------------------------------------------------------------------------------------------------------------


async def test_notes_are_withheld_under_local_only_and_for_the_runs_the_api_names(db, make):
    s = sc.SCENARIOS["t1_step"]
    await seed(db, s)
    upto = next(i for i, e in enumerate(s.events, 1) if e.kind == "step.progress")
    await load(db, s, upto)
    service = make()
    await service.open()

    def note(snapshot: StudioSnapshot) -> str | None:
        return next(a for a in snapshot.agents if a.agent == "analyst").activities[0].note

    first = service.snapshot(ALL)
    assert note(first) == "running a cell"                                   # cloud_ok
    service.withhold({sc.RUN_A})                                             # the api: its policy tightened (section 9.3)
    assert note(service.snapshot(ALL)) is None
    deltas = service.poll(ALL, first.cursor).deltas
    assert [d.kind for d in deltas] == ["presence"] and deltas[0].presence.activities[0].note is None
    service.withhold({sc.RUN_A})                                             # the same set: no step
    service.release({sc.RUN_B})
    assert service.snapshot(ALL).cursor == deltas[-1].cursor

    await db.execute("TRUNCATE core.events")
    await db.execute("UPDATE core.runs SET last_seq = 0")
    local = sc.plan(sc.RUN_A, sc.ONE_STEP, tier="T1", policy="local_only")
    await db.execute("UPDATE core.plan_revisions SET ir = %s", (Jsonb(local.model_dump(mode="json")),))
    await load(db, s, upto)
    other = make()
    await other.open()
    assert note(other.snapshot(ALL)) is None and "running a cell" not in other.snapshot(ALL).model_dump_json()


# --- the clock (P8) ----------------------------------------------------------------------------------------------------------


async def test_p8_at_is_the_database_clock_through_an_offset_sampled_every_60_s(db, make, clock, monkeypatch):
    await new_run(db, 1)
    service = make()
    await service.open()
    (db_now,), = await rows(db, "SELECT clock_timestamp()")
    assert abs((service.instant() - db_now).total_seconds()) < 5
    base = service.instant()
    clock.t += 30
    assert service.instant() - base == timedelta(seconds=30)                     # the offset, not a query
    assert service.snapshot(ALL).at == service.instant()

    samples: list[float] = []
    sample = service._sample_clock

    async def counted(conn) -> None:
        samples.append(clock.t)
        await sample(conn)

    monkeypatch.setattr(service, "_sample_clock", counted)
    await service.turn(WAIT)
    clock.t += 29.5
    await service.turn(WAIT)
    assert samples == []
    clock.t += 0.5
    await service.turn(WAIT)
    assert samples == [clock.t]                                              # 60 s after the first sample
    assert abs((service.instant() - base).total_seconds() - 60) > 1              # re-based on the database, not on the fake clock

    before = service.snapshot(ALL).at
    clock.t -= 3600                                                          # whatever the local clock does, `at` never goes back
    assert service.snapshot(ALL).at == before


def test_p8_the_service_reads_no_wall_clock_and_the_studio_imports_no_provider():
    tree = ast.parse(Path(svc.__file__).read_text(encoding="utf-8"))
    called = {n.func.attr for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)}
    assert not called & {"now", "utcnow", "today", "time", "time_ns"}
    names = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)} | {n.id for n in ast.walk(tree)
                                                                                 if isinstance(n, ast.Name)}
    assert "monotonic" in names and "token_hex" in names
    imported = {n.module if isinstance(n, ast.ImportFrom) else a.name
                for n in ast.walk(tree) if isinstance(n, ast.Import | ast.ImportFrom) for a in n.names}
    assert not {m for m in imported if m.startswith(("ds_agents.llm", "ds_agents.engines", "ds_agents.api", "aiohttp"))}


# --- a lost connection is declared -------------------------------------------------------------------------------------------


async def test_a_lost_connection_shows_a_banner_and_the_service_catches_up_when_it_is_back(db, make, clock, caplog):
    run = await new_run(db, 1)
    service = make()
    await service.open()
    first = service.snapshot(ALL)
    await db.execute("SELECT pg_terminate_backend(pid, 5000) FROM pg_stat_activity WHERE application_name = %s",
                     (svc.APPLICATION_NAME,))
    with caplog.at_level("WARNING", logger="ds_agents.studio"):
        await service.turn(WAIT)
    assert not service.healthy and service.counters()["studio_connection_lost"] == 1
    assert [r.levelname for r in caplog.records if r.name == "ds_agents.studio"] == ["WARNING"]
    assert "password" not in caplog.text and "host=" not in caplog.text
    stale = service.snapshot(ALL)
    assert stale.banners == (svc.STALE,) and bare(stale).model_copy(update={"banners": (), "at": first.at}) == bare(first)
    assert [d.kind for d in service.poll(ALL, first.cursor).deltas] == ["banner"]

    await emit(db, run, "run.started", status="running")                     # its notification has nobody to reach
    clock.t += 4.5
    await service.turn(WAIT)
    assert not service.healthy                                               # one attempt per 5 s
    clock.t += 0.5
    await service.turn(WAIT)
    assert service.healthy
    back = service.snapshot(ALL)
    assert back.banners == () and status(back, run) == "running"
    assert datetime(2026, 1, 1, tzinfo=UTC) < back.at
    caplog.clear()
    with caplog.at_level("WARNING", logger="ds_agents.studio"):              # the line holds the error's class, never its text
        await service._lose(OSError("ZQX-M7-SENTINEL host=db password=hunter2"))
    assert "(OSError)" in caplog.text and "ZQX-M7-SENTINEL" not in caplog.text and "hunter2" not in caplog.text


# --- review findings: one run never stops the others; withheld notes leave the window ----------------------------------------

SENTINEL = "ZQX-M7-SENTINEL"


async def raw(db, run: str, kind: str, data: str) -> None:
    """One event row whose `data` is any JSON text (the table checks only its size), with its notification."""
    async with db.transaction():
        (seq,), = await rows(db, "UPDATE core.runs SET last_seq = last_seq + 1 WHERE id = %s RETURNING last_seq", run)
        await db.execute("INSERT INTO core.events (run_id, seq, kind, actor, data) VALUES (%s, %s, %s, 'system', %s::jsonb)",
                         (run, seq, kind, data))
        await db.execute("SELECT pg_notify('run_events', %s)", (f"{run}:{seq}",))


HUGE = "1" + "0" * 5000            # a jsonb number Python 3.12 will not read as an int (4,300 digits at most): ValueError
BAD_ROWS = {"not_an_object": f'["{SENTINEL}"]', "5001_digits": f'{{"usd": {HUGE}, "note": "{SENTINEL}"}}',
            "fold_raises": f'{{"x": "{SENTINEL}"}}'}


@pytest.mark.parametrize("bad", sorted(BAD_ROWS))
async def test_a_row_that_does_not_validate_stops_its_run_only_and_a_fresh_service_still_starts(db, make, clock, caplog,
                                                                                                monkeypatch, bad):
    if bad == "fold_raises":                                                 # whatever the fold raises: this run's only
        advance = p.advance

        def raising(state, event, plans):
            if event.data == {"x": SENTINEL}:
                raise RuntimeError(SENTINEL)
            return advance(state, event, plans)

        monkeypatch.setattr(svc.projector, "advance", raising)
    a, b = await new_run(db, 1), await new_run(db, 2)
    service = make()
    await service.open()
    sub = service.subscribe(ALL)
    await emit(db, b, "run.started", status="running")                       # readable, in the same batch as the bad row
    await raw(db, b, "step.progress", BAD_ROWS[bad])                         # not an object, a decoder's error, a fold's error
    await emit(db, b, "run.paused", status="paused")                         # behind it: not reached
    await emit(db, a, "run.started", status="running")
    with caplog.at_level("DEBUG", logger="ds_agents.studio"):
        for _ in range(3):
            await service.turn(WAIT)
        clock.t += 5
        await service.turn(WAIT)                                             # the re-read meets the row again: said once
    assert service.healthy and SENTINEL not in caplog.text
    assert [r.levelname for r in caplog.records if r.name == "ds_agents.studio"] == ["ERROR"] and b in caplog.text
    snap = service.snapshot(ALL)
    assert (status(snap, a), status(snap, b)) == ("running", "running")      # the rows before it were folded, a's all
    assert (service.state.last_seq(a), service.state.last_seq(b)) == (2, 2)
    assert snap.banners == (svc.UNREADABLE,) and service.counters()["studio_rows_unreadable"] == 1
    assert service.snapshot(StudioScope(run_id=a)).banners == ()             # not that run's
    assert service.snapshot(StudioScope(run_id=b)).banners == (svc.UNREADABLE,)
    got = sub.pending()
    assert {d.kind for d in got} >= {"run", "banner"} and [d.banners for d in got if d.kind == "banner"] == [(svc.UNREADABLE,)]

    other = make()
    await other.open()                                                       # a restart is not blocked by that run
    assert ids(other.snapshot(ALL)) == {a, b} and other.snapshot(ALL).banners == (svc.UNREADABLE,)
    await emit(db, a, "run.paused", status="paused")
    await other.turn(WAIT)
    assert status(other.snapshot(ALL), a) == "paused"

    await db.execute("UPDATE core.events SET data = '{}' WHERE run_id = %s AND seq = 3", (b,))     # the row is readable again
    clock.t += 5
    await service.turn(WAIT)
    assert service.snapshot(ALL).banners == () and status(service.snapshot(ALL), b) == "paused"
    assert service.state.last_seq(b) == 4 and service.counters()["studio_rows_unreadable"] == 1


async def test_a_run_whose_plans_cannot_be_loaded_stops_before_its_plan_event(db, make, monkeypatch):
    a = await new_run(db, 1)
    service = make()
    await service.open()

    async def broken(conn, run: str) -> None:
        raise RuntimeError(SENTINEL)

    monkeypatch.setattr(service, "_load_plans", broken)
    await emit(db, a, "run.started", status="running")
    await emit(db, a, "run.planned", revision=1, digest=sc.SHA, reason="initial")       # one batch with the row before it
    for _ in range(2):
        await service.turn(WAIT)
    assert service.state.last_seq(a) == 2 and service.snapshot(ALL).banners == (svc.UNREADABLE,)     # never folded planless


async def test_a_number_beyond_a_floats_range_in_one_runs_event_stops_nothing(db, make):
    a, b = await new_run(db, 1), await new_run(db, 2)
    service = make()
    await service.open()
    await raw(db, b, "llm.call", '{"usd": 1e400}')                           # a jsonb number Python reads as a 401-digit int
    await raw(db, b, "eta.updated", '{"p50_s": 1e400, "p80_s": 1e400}')
    await emit(db, a, "run.started", status="running")
    for _ in range(3):
        await service.turn(WAIT)
    snap = service.snapshot(ALL)
    assert service.healthy and status(snap, a) == "running" and service.state.last_seq(b) == 3
    assert next(chip.usd for chip in snap.runs if chip.run_id == b) == 0.0
    assert service.counters()["studio_bad_events"] == 0 == service.counters()["studio_rows_unreadable"]
    other = make()
    await other.open()
    assert ids(other.snapshot(ALL)) == {a, b}


async def noted(db, make) -> tuple[svc.StudioService, sc.Scenario, int, StudioSnapshot]:
    """A service at the t1 scenario just after its step.progress, and the snapshot (with its cursor) just before it."""
    s = sc.SCENARIOS["t1_step"]
    await seed(db, s)
    upto = next(i for i, e in enumerate(s.events, 1) if e.kind == "step.progress")
    await load(db, s, upto - 1)
    service = make()
    await service.open()
    first = service.snapshot(ALL)
    await load(db, s, upto, upto - 1)                                        # the note
    await service.turn(WAIT)
    return service, s, upto, first


def texts(deltas) -> str:
    return "".join(d.model_dump_json() for d in deltas)


async def test_a_note_withheld_later_is_not_served_from_the_window_or_a_waiting_subscription(db, make):
    service, _, _, first = await noted(db, make)
    cursor = first.cursor
    waiting = service.subscribe(ALL, cursor)                                 # holds the delta with the note, unread
    assert "running a cell" in texts(service.poll(ALL, cursor).deltas)       # shown while the policy allows it
    service.withhold({sc.RUN_A})
    assert "running a cell" not in service.snapshot(ALL).model_dump_json()
    poll = service.poll(ALL, cursor)                                         # an older cursor still resumes, without the text
    assert poll.snapshot is None and "running a cell" not in poll.model_dump_json()
    notes = [d.presence.activities[0].note for d in poll.deltas if d.kind == "presence" and d.presence.agent == "analyst"]
    assert notes and set(notes) == {None}
    assert "running a cell" not in texts(service.subscribe(ALL, cursor).pending())
    assert "running a cell" not in texts(waiting.pending())
    mine = functools.reduce(p.apply_delta, poll.deltas, first)
    assert bare(mine) == bare(service.snapshot(ALL)).model_copy(update={"at": mine.at})      # the rewritten deltas still rebuild


@pytest.mark.parametrize("two", ["local_only", "unreadable", "5001_digits"])
async def test_a_revision_that_is_local_only_or_cannot_be_read_takes_the_notes_out_of_the_window(db, make, two):
    service, _, _, first = await noted(db, make)
    cursor = first.cursor
    ir = sc.plan(sc.RUN_A, sc.ONE_STEP, tier="T1", revision=2, policy="local_only" if two == "local_only" else "cloud_ok")
    ir = ir.model_dump(mode="json") | ({"x": 1} if two == "unreadable" else {})
    huge = "jsonb_set(%s, '{params}', jsonb_build_object('n', ('1' || repeat('0', 5000))::numeric))"
    value = huge if two == "5001_digits" else "%s"
    await db.execute("INSERT INTO core.plan_revisions (run_id, revision, digest, ir, reason, status) "
                     f"VALUES (%s, 2, %s, {value}, 'owner', 'draft')", (sc.RUN_A, sc.SHA, Jsonb(ir)))
    await emit(db, sc.RUN_A, "plan.revision_applied", revision=2, digest=sc.SHA, parent_revision=1)
    await service.turn(WAIT)
    assert service.healthy and service.counters()["studio_plans_unreadable"] == (0 if two == "local_only" else 1)
    assert "running a cell" not in service.snapshot(ALL).model_dump_json()
    poll = service.poll(ALL, cursor)
    assert poll.snapshot is None and poll.deltas and "running a cell" not in poll.model_dump_json()


async def test_withhold_is_per_run_so_a_caller_that_checked_another_scope_releases_nothing(db, make):
    service, _, _, _ = await noted(db, make)

    def note() -> str | None:
        return next(a for a in service.snapshot(ALL).agents if a.agent == "analyst").activities[0].note

    async def progress(text: str) -> None:
        await emit(db, sc.RUN_A, "step.progress", "stats.describe", revision=1, attempt=1, note=text)
        await service.turn(WAIT)

    assert note() == "running a cell"
    service.withhold({sc.RUN_A})                                             # the stream of every run found it tightened
    assert "running a cell" not in p.snapshot(service.state, service.state.at, ALL).model_dump_json()    # not kept either
    await progress("written while withheld")
    service.withhold(set())                                                  # the stream of another run found nothing
    service.release({sc.RUN_B})
    assert note() is None
    service.release({sc.RUN_A})                                              # the one that checked it found it loosened
    assert note() is None and "withheld" not in service.snapshot(ALL).model_dump_json()     # fail closed: only what comes after
    await progress("written after")
    assert note() == "written after"
    service.withhold({sc.RUN_A, sc.RUN_B})
    await db.execute("UPDATE core.runs SET status = 'completed', finished_at = now() - interval '11 minutes'")
    await service._scan(service._conn)
    assert service._withheld == {sc.RUN_B}                                   # a dropped run is forgotten


async def test_withholding_one_run_keeps_the_other_runs_note_in_the_window(db, make):
    s = sc.SCENARIOS["two_concurrent_runs"]
    await seed(db, s)
    await load(db, s, next(i for i, e in enumerate(s.events, 1) if e.kind == "check.warn"))       # both steps run
    service = make()
    await service.open()
    first = service.snapshot(ALL)
    for run in (sc.RUN_A, sc.RUN_B):
        await emit(db, run, "step.progress", "stats.describe", revision=1, attempt=1, note=f"note of {run[-1]}")
    for _ in range(2):
        await service.turn(WAIT)
    sent = texts(service.poll(ALL, first.cursor).deltas)
    assert "note of A" in sent and "note of B" in sent
    last = number(service.snapshot(ALL).cursor)
    service.withhold({sc.RUN_A})
    resumed = texts(d for d in service.poll(ALL, first.cursor).deltas if number(d.cursor) <= last)    # those sent before it
    assert "note of A" not in resumed and "note of B" in resumed


def test_withhold_and_release_refuse_one_id_as_a_string_and_anything_that_is_not_a_run_id():
    service = svc.StudioService("unused")                                   # never opened: the arguments are checked first
    for call in (service.withhold, service.release):
        with pytest.raises(TypeError):
            call(sc.RUN_A)                                                   # its characters are no run ids
        for wrong in (["run_x"], [sc.RUN_A, "not a run"], [7], [sc.RUN_A.lower()]):
            with pytest.raises(ValueError):
                call(wrong)
    assert service._withheld == frozenset()
    service.withhold([sc.RUN_A])
    assert service._withheld == {sc.RUN_A}


async def test_the_banner_of_a_run_stopped_at_its_first_row_shows_only_in_the_scopes_that_hold_it(db, make, clock):
    a = await new_run(db, 1)                                                 # project demo
    c = await new_run(db, 3, project="gamma", created=False)
    await raw(db, c, "run.created", f'["{SENTINEL}"]')                       # its first row does not validate: not in the state
    service = make()
    await service.open()

    def banners(**scope) -> tuple[str, ...]:
        return service.snapshot(StudioScope(**scope)).banners

    assert banners() == banners(run_id=c) == banners(project="gamma") == (svc.UNREADABLE,)
    assert banners(project="demo") == () == banners(run_id=a)               # another project's scope, another run's
    await db.execute("UPDATE core.runs SET status = 'failed', finished_at = now() - interval '11 minutes' WHERE id = %s", (c,))
    clock.t += 5
    await service.turn(WAIT)
    assert banners() == banners(run_id=c) == banners(project="gamma") == ()  # the run left the scope: so did its banner


async def test_a_long_batch_is_folded_whole_and_emitted_once_and_a_reread_yields_between_runs(db, make, monkeypatch):
    a, b = await new_run(db, 1), await new_run(db, 2)
    service = make()
    await service.open()
    one = StudioScope(run_id=a)
    first, sub = service.snapshot(ALL), service.subscribe(one)
    async with db.transaction():                                            # 500 rows behind run.created, no notification
        await db.execute("UPDATE core.runs SET last_seq = 501 WHERE id = %s", (a,))
        await db.execute(
            "INSERT INTO core.events (run_id, seq, kind, actor, data) SELECT %s, s, k, 'system', "
            "jsonb_build_object('usd', 0.01, 'status', CASE k WHEN 'run.paused' THEN 'paused' ELSE 'running' END) "
            "FROM generate_series(2, 501) s, "
            "LATERAL (SELECT (ARRAY['llm.call', 'run.paused', 'run.resumed'])[s %% 3 + 1] k) x", (a,))
    rendered: collections.Counter[StudioScope] = collections.Counter()
    render = service._render

    def counted(scope: StudioScope) -> StudioSnapshot:
        rendered[scope] += 1
        return render(scope)

    monkeypatch.setattr(service, "_render", counted)
    await service._read(service._conn, a)
    assert service.state.last_seq(a) == 501 and rendered == {ALL: 1, one: 1}             # one step for the batch, per scope
    assert bare(service.snapshot(ALL)) == await projected(db, service, (a, b))           # the same end as one event at a time
    mine = functools.reduce(p.apply_delta, sub.pending(), sub.snapshot)
    assert mine.model_copy(update={"at": service.snapshot(one).at, "cursor": ""}) == bare(service.snapshot(one))
    assert first.runs != service.snapshot(ALL).runs

    order: list[str] = []

    async def ticker() -> None:
        while True:
            order.append("tick")
            await asyncio.sleep(0)

    async def read(conn, run: str) -> None:                                  # no await: only the scan's own yield lets others in
        order.append(run)

    monkeypatch.setattr(service, "_read", read)
    task = asyncio.create_task(ticker())
    try:
        await service._scan(service._conn)
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
    assert [x for x in order if x != "tick"] == [a, b] and order.index(b) - order.index(a) > 1       # another task ran between
