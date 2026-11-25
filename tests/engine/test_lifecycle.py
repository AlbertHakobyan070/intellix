"""Run lifecycle (docs/contracts/M2a.md §5): ``ALLOWED``, ``set_status``, ``create_run``, ``cancel``, ``settle_drain``, ``resume``

Each case runs against ``FakeWorld`` (an in-memory interpreter of exactly the statements lifecycle.py runs) and, marked ``pg``,
against a real database on one connection that is never committed. The fake proves the logic and the order of effects; the ``pg``
run proves the SQL. The world's views read what a reader of the tables would see: the run's status, drain flag and finish time,
and its events."""
import asyncio
import datetime as dt
from itertools import count

import pytest

from ds_agents.db.pool import connect
from ds_agents.engine import gates, lifecycle
from ds_agents.engine.lifecycle import (
    ALLOWED,
    CANCELLABLE,
    LIVE_ATTEMPT,
    RESUMABLE,
    TERMINAL,
    InvalidTransition,
    RunNotFound,
    UnknownProject,
    event_actor,
)
from ds_agents.engine.substrate import CallSpec, StepCancelled
from ds_agents.engine.substrate_fake import FakeSubstrate
from ds_agents.events.append import append_event
from ds_agents.payloads import RunRequest, RunStatusData, TgRef

STATUSES = ("created", "planning", "awaiting_gate", "running", "draining", "paused", "paused_quota", "completed", "failed",
            "cancelled")
NOW = dt.datetime(2026, 11, 4, 12, 0, tzinfo=dt.UTC)
STEP_KEY = "a" * 64
ACTOR = "owner:1"


def run_id(n: int) -> str:
    return f"run_01JC{n:022d}"


# --- the worlds ------------------------------------------------------------------------------------------------------------


class _Cursor:
    def __init__(self, rows: list[tuple]) -> None:
        self._rows = rows

    async def fetchone(self):
        return self._rows[0] if self._rows else None

    async def fetchall(self):
        return list(self._rows)


class FakeWorld:
    """The tables lifecycle.py touches, and the connection that runs its statements against them."""
    kind = "fake"

    def __init__(self) -> None:
        self.conn = self
        self.runs: dict[str, dict] = {}
        self.events_: dict[str, list[tuple[str, str, dict]]] = {}
        self.attempts: list[tuple[str, int, str, int, str, str]] = []        # run, revision, step, attempt, status, ref
        self.projects = {"chat": "redacted", "demo": "cloud_ok"}
        self.statements: list[str] = []

    # views and setup (the test's side)
    async def add_run(self, n: int, status: str, *, drain: bool = False) -> str:
        run = run_id(n)
        self.runs[run] = {"id": run, "project_id": "chat", "tier": "T0", "status": status, "title": "t", "origin": "telegram",
                          "request": {}, "drain_requested": drain, "created_at": NOW, "finished_at": None, "last_seq": 0}
        self.events_[run] = []
        return run

    async def add_attempt(self, run: str, step: str, attempt: int, status: str, revision: int = 1) -> str:
        ref = f"{run}:{revision}:{step}:{attempt}"
        self.attempts.append((run, revision, step, attempt, status, ref))
        return ref

    async def end_attempt(self, ref: str, status: str = "succeeded") -> None:
        self.attempts = [(*a[:4], status, a[5]) if a[5] == ref else a for a in self.attempts]

    async def state(self, run: str) -> tuple[str, bool, bool]:
        row = self.runs[run]
        return row["status"], row["drain_requested"], row["finished_at"] is not None

    async def events(self, run: str) -> list[tuple[str, str, dict]]:
        return list(self.events_[run])

    async def seed_event(self, run: str, kind: str, data: dict, actor: str = "system") -> None:
        self.events_[run].append((kind, actor, data))

    async def close(self) -> None:
        pass

    # the connection (lifecycle's side)
    def _tuple(self, run: dict) -> tuple:
        return (run["id"], run["project_id"], run["tier"], run["status"], run["title"], run["origin"], run["request"],
                run["drain_requested"], run["created_at"], run["finished_at"], run["last_seq"])

    async def execute(self, sql: str, params: tuple = ()) -> _Cursor:
        self.statements.append(sql)
        if "FOR NO KEY UPDATE" in sql or (sql.startswith("SELECT id, project_id") and "FROM core.runs WHERE id" in sql):
            run = self.runs.get(params[0])
            return _Cursor([self._tuple(run)] if run else [])
        if sql.startswith("UPDATE core.runs SET status"):
            to, terminal, run_id_ = params
            run = self.runs[run_id_]
            run.update(status=to, finished_at=NOW if terminal else None)
            return _Cursor([self._tuple(run)])
        if sql.startswith("UPDATE core.runs SET drain_requested"):
            self.runs[params[0]]["drain_requested"] = "= true" in sql
            return _Cursor([])
        if sql.startswith("SELECT core.append_event"):
            run, kind, actor, data = params[0], params[1], params[2], params[3]
            self.events_[run].append((kind, actor, data.obj))
            self.runs[run]["last_seq"] += 1
            return _Cursor([(self.runs[run]["last_seq"],)])
        if sql.startswith("SELECT data FROM core.events"):
            rows = [(data,) for kind, _, data in self.events_[params[0]] if kind == params[1]]
            return _Cursor(rows[-1:])
        if "FROM core.step_attempts" in sql:
            run, statuses = params
            rows = sorted((a for a in self.attempts if a[0] == run and a[4] in statuses), key=lambda a: a[1:4])
            return _Cursor([(a[5],) for a in rows])
        if sql.startswith("SELECT request -> 'reply_to' FROM core.runs"):              # gates.close_kept, reopen_kept: no chat
            return _Cursor([(None,)] if params[0] in self.runs else [])
        if "FROM core.gates" in sql or "FROM core.questions" in sql:                    # gates.cancel_all: nothing open
            return _Cursor([])
        if sql.startswith("SELECT data_policy FROM core.projects"):
            return _Cursor([(self.projects[params[0]],)] if params[0] in self.projects else [])
        if sql.startswith("INSERT INTO core.runs"):
            id_, project, tier, title, request, origin, _policy, _profile = params
            if id_ in self.runs:
                return _Cursor([])
            self.runs[id_] = {"id": id_, "project_id": project, "tier": tier, "status": "created", "title": title,
                              "origin": origin, "request": request.obj, "drain_requested": False, "created_at": NOW,
                              "finished_at": None, "last_seq": 0}
            self.events_[id_] = []
            return _Cursor([self._tuple(self.runs[id_])])
        raise AssertionError(f"FakeWorld does not know this statement: {sql}")


class PgWorld:
    """A real database: one connection, one transaction, never committed."""
    kind = "pg"

    def __init__(self, conn) -> None:
        self.conn = conn

    async def _sql(self, query: str, params: tuple = ()) -> list[tuple]:
        cur = await self.conn.execute(query, params)
        return await cur.fetchall() if cur.description else []

    async def add_run(self, n: int, status: str, *, drain: bool = False) -> str:
        run = run_id(n)
        await self._sql("INSERT INTO core.runs (id, project_id, tier, status, title, request, origin, data_policy, "
                        "engines_profile, drain_requested) "
                        "VALUES (%s, 'chat', 'T0', %s, 't', '{}', 'telegram', 'redacted', 'free-proxy', %s)",
                        (run, status, drain))
        return run

    async def add_attempt(self, run: str, step: str, attempt: int, status: str, revision: int = 1) -> str:
        await self._sql("INSERT INTO core.plan_revisions (run_id, revision, digest, ir, reason, status) "
                        "VALUES (%s, %s, %s, '{}', 'initial', 'approved') ON CONFLICT DO NOTHING", (run, revision, "a" * 64))
        ref = f"{run}:{revision}:{step}:{attempt}"
        await self._sql("INSERT INTO core.step_attempts (run_id, revision, step_id, attempt, step_key, status, substrate_ref, "
                        "resource) VALUES (%s, %s, %s, %s, %s, %s, %s, 'interactive')",
                        (run, revision, step, attempt, STEP_KEY, status, ref))
        return ref

    async def end_attempt(self, ref: str, status: str = "succeeded") -> None:
        await self._sql("UPDATE core.step_attempts SET status = %s WHERE substrate_ref = %s", (status, ref))

    async def state(self, run: str) -> tuple[str, bool, bool]:
        rows = await self._sql("SELECT status, drain_requested, finished_at IS NOT NULL FROM core.runs WHERE id = %s", (run,))
        return rows[0]

    async def events(self, run: str) -> list[tuple[str, str, dict]]:
        return await self._sql("SELECT kind, actor, data FROM core.events WHERE run_id = %s AND seq > 0 ORDER BY seq", (run,))

    async def seed_event(self, run: str, kind: str, data: dict, actor: str = "system") -> None:
        await append_event(self.conn, run, kind, actor=actor, data=data)

    async def close(self) -> None:
        await self.conn.rollback()
        await self.conn.close()


@pytest.fixture
async def world(request):
    # only the sync pg_dsn is asked for here: requesting the async pg_conn from inside this async fixture fails under
    # pytest-asyncio 1.4 ("Runner.run() cannot be called from a running event loop")
    w = FakeWorld() if request.param == "fake" else PgWorld(await connect(request.getfixturevalue("pg_dsn")))
    try:
        yield w
    finally:
        await w.close()


BOTH = pytest.mark.parametrize("world", ["fake", pytest.param("pg", marks=pytest.mark.pg)], indirect=True)


def data(**kw) -> RunStatusData:
    return RunStatusData(**kw)


# --- the pure parts --------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(("actor", "expected"), [
    ("telegram:4242", "owner:4242"), ("console:7", "owner:7"), ("cli", "owner:cli"), ("system", "system")])
def test_event_actor_maps_the_command_actors(actor, expected):
    assert event_actor(actor) == expected


@pytest.mark.parametrize("actor", ["", "owner:1", "agent:x", "service:orchestrator", "telegram:", "telegram:abc", "telegram:-1",
                                   "console:1x", "CLI", "cli ", " system", "telegram:1\n", "api:3"])
def test_event_actor_refuses_any_other_actor(actor):
    with pytest.raises(ValueError, match="telegram:<id>"):
        event_actor(actor)


def test_the_constants_follow_the_contract():
    assert TERMINAL == {"completed", "failed", "cancelled"}
    assert CANCELLABLE == {"created", "planning", "awaiting_gate", "running", "paused", "paused_quota"}
    assert RESUMABLE == {"cancelled", "paused", "paused_quota"}
    assert LIVE_ATTEMPT == ("running", "waiting_gate")
    assert CANCELLABLE.isdisjoint(TERMINAL | {"draining"})


def test_allowed_is_the_table_of_5_1():
    table = {
        "created": {"planning", "running", "awaiting_gate", "draining", "completed", "failed", "cancelled"},
        "planning": {"awaiting_gate", "running", "draining", "paused_quota", "failed", "cancelled"},
        "awaiting_gate": {"planning", "running", "draining", "failed", "cancelled"},
        "running": {"draining", "paused", "paused_quota", "completed", "failed", "cancelled"},
        "draining": {"cancelled", "completed", "failed"},
        "paused": {"running", "draining", "cancelled"},
        "paused_quota": {"running", "draining", "cancelled"},
        "cancelled": {"created"},
        "completed": set(),
        "failed": set(),
    }
    assert {k: set(v) for k, v in ALLOWED.items()} == table
    assert set(ALLOWED) == set(STATUSES)
    assert all(to in STATUSES for tos in ALLOWED.values() for to in tos)


def test_every_cancellable_status_may_drain_and_may_be_cancelled():
    assert all({"draining", "cancelled"} <= ALLOWED[s] for s in CANCELLABLE)


def test_the_errors_carry_their_fields():
    assert RunNotFound("run_x").run_id == "run_x"
    assert UnknownProject("p").project_id == "p"
    err = InvalidTransition("run_x", "completed", "running")
    assert (err.run_id, err.current, err.to) == ("run_x", "completed", "running")
    assert isinstance(err, lifecycle.LifecycleError)


# --- set_status ------------------------------------------------------------------------------------------------------------


@BOTH
@pytest.mark.parametrize("current", STATUSES)
async def test_set_status_allows_exactly_the_table_and_reports_each_change(world, current):
    n = count(1)
    for to in STATUSES:
        run = await world.add_run(next(n), current)
        if to in ALLOWED[current]:
            row = await lifecycle.set_status(world.conn, run, to, kind="run.paused", actor=ACTOR,
                                             data=data(status=to, reason="why"))
            assert row.status == to and (row.finished_at is not None) == (to in TERMINAL)
            assert await world.state(run) == (to, False, to in TERMINAL)
            assert await world.events(run) == [("run.paused", ACTOR, {"status": to, "reason": "why"})]
        else:
            with pytest.raises(InvalidTransition) as raised:
                await lifecycle.set_status(world.conn, run, to, kind="run.paused", actor=ACTOR, data=data(status=to))
            assert (raised.value.run_id, raised.value.current, raised.value.to) == (run, current, to)
            assert await world.state(run) == (current, False, False)
            assert await world.events(run) == []


@BOTH
async def test_set_status_clears_finished_at_when_a_cancelled_run_goes_back_to_created(world):
    run = await world.add_run(1, "running")
    await lifecycle.set_status(world.conn, run, "cancelled", kind="run.cancelled", actor=ACTOR, data=data(status="cancelled"))
    assert (await world.state(run))[2] is True
    await lifecycle.set_status(world.conn, run, "created", kind="run.resumed", actor=ACTOR, data=data(status="created"))
    assert await world.state(run) == ("created", False, False)


@BOTH
async def test_set_status_of_an_unknown_run_raises(world):
    with pytest.raises(RunNotFound) as raised:
        await lifecycle.set_status(world.conn, run_id(99), "running", kind="run.started", actor=ACTOR,
                                   data=data(status="running"))
    assert raised.value.run_id == run_id(99)


async def test_set_status_locks_the_run_row_before_it_changes_anything():
    world = FakeWorld()
    run = await world.add_run(1, "created")
    await lifecycle.set_status(world.conn, run, "running", kind="run.started", actor=ACTOR, data=data(status="running"))
    assert "FOR NO KEY UPDATE" in world.statements[0] and world.statements[1].startswith("UPDATE core.runs SET status")


# --- create_run ------------------------------------------------------------------------------------------------------------


def request(**kw) -> RunRequest:
    reply_to = TgRef(chat_id=42, message_id=9)
    return RunRequest(**{"text": "hello", "actor": "telegram:42", "command_id": 7, "reply_to": reply_to, **kw})


@BOTH
async def test_create_run_inserts_once_and_appends_run_created(world):
    asked = request()
    row, inserted = await lifecycle.create_run(world.conn, run_id=run_id(1), project_id="chat", request=asked, origin="telegram",
                                               engines_profile="free-proxy", title="hello", tier="T0")
    assert inserted and (row.id, row.project_id, row.tier, row.status, row.title, row.origin) == (
        run_id(1), "chat", "T0", "created", "hello", "telegram")
    assert row.drain_requested is False and row.finished_at is None
    assert row.request == asked.model_dump(mode="json", exclude_none=True)
    assert await world.events(run_id(1)) == [("run.created", "owner:42", {
        "tier": "T0", "origin": "telegram", "project_id": "chat", "title": "hello", "actor": "telegram:42"})]


@BOTH
async def test_create_run_again_returns_the_existing_run_and_appends_nothing(world):
    kw = {"run_id": run_id(1), "project_id": "chat", "request": request(), "origin": "telegram", "engines_profile": "free-proxy",
          "title": "hello", "tier": "T0"}
    first, inserted_first = await lifecycle.create_run(world.conn, **kw)
    again, inserted_again = await lifecycle.create_run(world.conn, **{**kw, "title": "changed", "tier": "T1"})
    assert (inserted_first, inserted_again) == (True, False)
    assert again == first and again.title == "hello" and again.tier == "T0"
    assert len(await world.events(run_id(1))) == 1


@BOTH
async def test_create_run_in_an_unknown_project_raises_before_anything_is_written(world):
    with pytest.raises(UnknownProject) as raised:
        await lifecycle.create_run(world.conn, run_id=run_id(1), project_id="nope", request=request(), origin="telegram",
                                   engines_profile="free-proxy", title="hello", tier="T0")
    assert raised.value.project_id == "nope"


@BOTH
@pytest.mark.parametrize(("actor", "event_by"), [("telegram:42", "owner:42"), ("console:3", "owner:3"), ("cli", "owner:cli"),
                                                 ("system", "system")])
async def test_create_run_appends_its_event_under_the_event_actor_and_keeps_the_command_actor(world, actor, event_by):
    await lifecycle.create_run(world.conn, run_id=run_id(1), project_id="chat", request=request(actor=actor), origin="cli",
                               engines_profile="free-proxy", title="hello", tier="T0")
    (kind, by, body), = await world.events(run_id(1))
    assert (kind, by, body["actor"]) == ("run.created", event_by, actor)


# --- cancel (§5.3) ---------------------------------------------------------------------------------------------------------


def draining(mode) -> tuple[str, str, dict]:
    return "run.draining", ACTOR, {"status": "draining", "reason": "owner", "mode": mode}


CANCELLED = ("run.cancelled", ACTOR, {"status": "cancelled", "reason": "owner", "resumable": True})


@BOTH
@pytest.mark.parametrize("current", sorted(CANCELLABLE))
@pytest.mark.parametrize("mode", ["drain", "now"])
async def test_cancel_with_nothing_running_cancels_at_once(world, current, mode):
    run = await world.add_run(1, current)
    out = await lifecycle.cancel(world.conn, run, mode=mode, actor=ACTOR, reason="owner")
    assert (out.code, out.run.status, out.refs, out.mode) == ("applied", "cancelled", (), mode)
    assert await world.state(run) == ("cancelled", True, True)
    assert await world.events(run) == [draining(mode), CANCELLED]


@BOTH
@pytest.mark.parametrize("status", ["running", "waiting_gate"])
async def test_cancel_drain_with_a_live_attempt_leaves_the_run_draining_and_nudges_nothing(world, status):
    run = await world.add_run(1, "running")
    await world.add_attempt(run, "s1", 1, status)
    out = await lifecycle.cancel(world.conn, run, mode="drain", actor=ACTOR, reason="owner")
    assert (out.code, out.run.status, out.refs) == ("applied", "draining", ())
    assert await world.state(run) == ("draining", True, False)
    assert await world.events(run) == [draining("drain")]


@BOTH
async def test_cancel_now_returns_every_live_attempt_in_order(world):
    run = await world.add_run(1, "running")
    refs = [await world.add_attempt(run, "s2", 1, "running"), await world.add_attempt(run, "s1", 2, "waiting_gate"),
            await world.add_attempt(run, "s1", 1, "failed"), await world.add_attempt(run, "s3", 1, "succeeded"),
            await world.add_attempt(run, "s0", 1, "running")]
    out = await lifecycle.cancel(world.conn, run, mode="now", actor=ACTOR, reason="owner")
    assert (out.code, out.run.status) == ("applied", "draining")
    assert out.refs == (refs[4], refs[1], refs[0])                         # ordered by step, attempt; live ones only
    assert await world.events(run) == [draining("now")]


@BOTH
async def test_cancel_drain_of_a_draining_run_is_already_and_writes_nothing(world):
    run = await world.add_run(1, "draining", drain=True)
    await world.add_attempt(run, "s1", 1, "running")
    out = await lifecycle.cancel(world.conn, run, mode="drain", actor=ACTOR, reason="owner")
    assert (out.code, out.run.status, out.refs) == ("already", "draining", ())
    assert await world.events(run) == []


@BOTH
async def test_cancel_now_of_a_draining_run_appends_one_more_draining_event_then_repeats_quietly(world):
    run = await world.add_run(1, "running")
    ref = await world.add_attempt(run, "s1", 1, "running")
    await lifecycle.cancel(world.conn, run, mode="drain", actor=ACTOR, reason="owner")
    out = await lifecycle.cancel(world.conn, run, mode="now", actor=ACTOR, reason="owner")
    assert (out.code, out.run.status, out.refs) == ("applied", "draining", (ref,))
    assert await world.events(run) == [draining("drain"), draining("now")]
    assert await world.state(run) == ("draining", True, False)             # the status did not change
    again = await lifecycle.cancel(world.conn, run, mode="now", actor=ACTOR, reason="owner")
    assert (again.code, again.refs) == ("applied", (ref,))                 # the nudge repeats; no third event
    assert await world.events(run) == [draining("drain"), draining("now")]


@BOTH
async def test_cancel_now_of_a_run_already_draining_with_mode_now_appends_nothing(world):
    run = await world.add_run(1, "draining", drain=True)
    await world.seed_event(run, "run.draining", {"status": "draining", "reason": "owner", "mode": "now"})
    before = await world.events(run)
    out = await lifecycle.cancel(world.conn, run, mode="now", actor=ACTOR, reason="owner")
    assert out.code == "applied" and await world.events(run) == before


@BOTH
@pytest.mark.parametrize("mode", ["drain", "now"])
async def test_cancel_of_a_cancelled_run_is_already(world, mode):
    run = await world.add_run(1, "cancelled")
    out = await lifecycle.cancel(world.conn, run, mode=mode, actor=ACTOR, reason="owner")
    assert (out.code, out.run.status, out.refs) == ("already", "cancelled", ())
    assert await world.events(run) == []


@BOTH
@pytest.mark.parametrize("current", ["completed", "failed"])
@pytest.mark.parametrize("mode", ["drain", "now"])
async def test_cancel_of_a_finished_run_is_invalid_state(world, current, mode):
    run = await world.add_run(1, current)
    out = await lifecycle.cancel(world.conn, run, mode=mode, actor=ACTOR, reason="owner")
    assert (out.code, out.run.status, out.refs) == ("invalid_state", current, ())
    assert await world.state(run) == (current, False, False) and await world.events(run) == []


@BOTH
async def test_cancel_of_an_unknown_run_raises(world):
    with pytest.raises(RunNotFound):
        await lifecycle.cancel(world.conn, run_id(99), mode="drain", actor=ACTOR, reason="owner")


async def test_cancel_now_stops_the_attempt_after_the_call_in_flight_has_been_recorded():
    """M1 §9.3: cancel_step marks the attempt cancelled; the call in flight finishes and is kept; the next call raises."""
    world, substrate = FakeWorld(), FakeSubstrate()
    run = await world.add_run(1, "running")
    substrate.set_run(run, status="running")
    ref = await substrate.start_step(run, 1, "s1", 1, "interactive", STEP_KEY)
    await world.add_attempt(run, "s1", 1, "running")
    release = asyncio.Event()

    def spec(call_seq: int) -> CallSpec:
        return CallSpec(run_id=run, revision=1, step_id="s1", attempt=1, call_seq=call_seq, step_key=STEP_KEY, kind="tool",
                        name="t", side_effect="L0", request={"n": call_seq})

    async def slow() -> dict:
        await release.wait()
        return {"done": True}

    in_flight = asyncio.create_task(substrate.durable_call(spec(1), slow))
    await asyncio.sleep(0.01)
    out = await lifecycle.cancel(world.conn, run, mode="now", actor=ACTOR, reason="owner")
    assert out.refs == (ref,)
    for each in out.refs:
        await substrate.cancel_step(each, "owner")
    release.set()
    with pytest.raises(StepCancelled):
        await in_flight
    assert substrate.journal[spec(1).call_key].status == "ok"              # the call finished and is recorded
    with pytest.raises(StepCancelled):
        await substrate.durable_call(spec(2), slow)


# --- settle_drain ----------------------------------------------------------------------------------------------------------


@BOTH
async def test_settle_drain_waits_for_the_last_live_attempt(world):
    run = await world.add_run(1, "running")
    ref = await world.add_attempt(run, "s1", 1, "running")
    await lifecycle.cancel(world.conn, run, mode="drain", actor=ACTOR, reason="owner")
    assert await lifecycle.settle_drain(world.conn, run, actor="service:orchestrator") is False
    assert (await world.state(run))[0] == "draining"
    await world.end_attempt(ref)
    assert await lifecycle.settle_drain(world.conn, run, actor="service:orchestrator") is True
    assert await world.state(run) == ("cancelled", True, True)
    assert (await world.events(run))[-1] == ("run.cancelled", "service:orchestrator",
                                              {"status": "cancelled", "reason": "drained", "resumable": True})
    assert await lifecycle.settle_drain(world.conn, run, actor="service:orchestrator") is False       # nothing left to do


@BOTH
@pytest.mark.parametrize("current", [s for s in STATUSES if s != "draining"])
async def test_settle_drain_leaves_a_run_that_is_not_draining_alone(world, current):
    run = await world.add_run(1, current)
    assert await lifecycle.settle_drain(world.conn, run, actor="service:orchestrator") is False
    assert await world.state(run) == (current, False, False) and await world.events(run) == []


@BOTH
async def test_settle_drain_of_an_unknown_run_raises(world):
    with pytest.raises(RunNotFound):
        await lifecycle.settle_drain(world.conn, run_id(99), actor="service:orchestrator")


# --- resume (§5.4) ---------------------------------------------------------------------------------------------------------


@BOTH
async def test_resume_of_a_cancelled_run_goes_to_created(world):
    run = await world.add_run(1, "running")
    await lifecycle.cancel(world.conn, run, mode="drain", actor=ACTOR, reason="owner")
    out = await lifecycle.resume(world.conn, run, actor=ACTOR, reason="owner")
    assert (out.code, out.run.status) == ("applied", "created")
    assert await world.state(run) == ("created", False, False)
    assert (await world.events(run))[-1] == ("run.resumed", ACTOR, {"status": "created", "reason": "owner"})


@BOTH
async def test_resume_of_a_drained_run_goes_to_created(world):
    run = await world.add_run(1, "running")
    ref = await world.add_attempt(run, "s1", 1, "running")
    await lifecycle.cancel(world.conn, run, mode="now", actor=ACTOR, reason="owner")
    await world.end_attempt(ref, "cancelled")
    await lifecycle.settle_drain(world.conn, run, actor="service:orchestrator")
    out = await lifecycle.resume(world.conn, run, actor=ACTOR, reason="owner")
    assert (out.code, out.run.status) == ("applied", "created") and (await world.state(run))[1] is False


@BOTH
async def test_resume_of_a_cancelled_run_that_is_not_resumable_is_invalid_state(world):
    run = await world.add_run(1, "cancelled")
    assert (await lifecycle.resume(world.conn, run, actor=ACTOR, reason="owner")).code == "invalid_state"   # no event at all
    await world.seed_event(run, "run.cancelled", {"status": "cancelled", "reason": "x", "resumable": False})
    out = await lifecycle.resume(world.conn, run, actor=ACTOR, reason="owner")
    assert (out.code, out.run.status) == ("invalid_state", "cancelled")
    assert await world.state(run) == ("cancelled", False, False)


@BOTH
async def test_resume_reads_the_latest_cancelled_event(world):
    run = await world.add_run(1, "cancelled")
    await world.seed_event(run, "run.cancelled", {"status": "cancelled", "reason": "x", "resumable": True})
    await world.seed_event(run, "run.cancelled", {"status": "cancelled", "reason": "y", "resumable": False})
    assert (await lifecycle.resume(world.conn, run, actor=ACTOR, reason="owner")).code == "invalid_state"


@BOTH
@pytest.mark.parametrize("current", ["paused", "paused_quota"])
async def test_resume_of_a_paused_run_goes_to_running(world, current):
    run = await world.add_run(1, current, drain=True)
    out = await lifecycle.resume(world.conn, run, actor=ACTOR, reason="owner")
    assert (out.code, out.run.status) == ("applied", "running")
    assert await world.state(run) == ("running", False, False)
    assert await world.events(run) == [("run.resumed", ACTOR, {"status": "running", "reason": "owner"})]


@BOTH
@pytest.mark.parametrize("current", ["created", "planning", "awaiting_gate", "running"])
async def test_resume_of_a_live_run_is_already(world, current):
    run = await world.add_run(1, current)
    out = await lifecycle.resume(world.conn, run, actor=ACTOR, reason="owner")
    assert (out.code, out.run.status) == ("already", current)
    assert await world.state(run) == (current, False, False) and await world.events(run) == []


@BOTH
@pytest.mark.parametrize("current", ["draining", "completed", "failed"])
async def test_resume_of_a_draining_or_finished_run_is_invalid_state(world, current):
    run = await world.add_run(1, current)
    out = await lifecycle.resume(world.conn, run, actor=ACTOR, reason="owner")
    assert (out.code, out.run.status) == ("invalid_state", current) and await world.events(run) == []


@BOTH
async def test_resume_of_an_unknown_run_raises(world):
    with pytest.raises(RunNotFound):
        await lifecycle.resume(world.conn, run_id(99), actor=ACTOR, reason="owner")


# --- live_attempts ---------------------------------------------------------------------------------------------------------


@BOTH
async def test_live_attempts_are_the_running_and_waiting_ones_of_that_run(world):
    run, other = await world.add_run(1, "running"), await world.add_run(2, "running")
    assert await lifecycle.live_attempts(world.conn, run) == []
    b = await world.add_attempt(run, "s2", 1, "waiting_gate")
    a = await world.add_attempt(run, "s1", 1, "running")
    await world.add_attempt(run, "s3", 1, "ready")
    await world.add_attempt(run, "s4", 1, "succeeded")
    await world.add_attempt(other, "s1", 1, "running")
    assert await lifecycle.live_attempts(world.conn, run) == [a, b]


# --- the run's open gates and questions at its end and at /continue (M3a-D29, M3a §6.5; L-154, L-155) -----------------------


@pytest.fixture
def items(monkeypatch):
    """The three `gates` calls `set_status` makes, recorded instead of run: (name, run, seq or reason)."""
    calls: list[tuple[str, str, object]] = []
    for name in ("close_kept", "reopen_kept", "cancel_all"):
        async def record(conn, run, arg, _name=name):
            calls.append((_name, run, arg))
            return 0
        monkeypatch.setattr(gates, name, record)
    return calls


FAKE = pytest.mark.parametrize("world", ["fake"], indirect=True)


@FAKE
@pytest.mark.parametrize("mode", ["drain", "now"])
async def test_a_resumable_cancel_keeps_the_open_items_and_closes_their_cards(world, items, mode):
    run = await world.add_run(1, "running")
    await lifecycle.cancel(world.conn, run, mode=mode, actor=ACTOR, reason="owner")
    assert items == [("close_kept", run, 2)]                     # seq 2: the run.cancelled event, after run.draining


@FAKE
async def test_a_drained_run_closes_its_kept_cards_once_it_settles(world, items):
    run = await world.add_run(1, "running")
    ref = await world.add_attempt(run, "s1", 1, "running")
    await lifecycle.cancel(world.conn, run, mode="now", actor=ACTOR, reason="owner")
    assert items == []                                           # draining: the cards stay as they are
    await world.end_attempt(ref, "cancelled")
    await lifecycle.settle_drain(world.conn, run, actor="service:orchestrator")
    assert items == [("close_kept", run, 2)]


@FAKE
async def test_continue_reopens_the_kept_cards(world, items):
    run = await world.add_run(1, "running")
    await lifecycle.cancel(world.conn, run, mode="now", actor=ACTOR, reason="owner")
    await lifecycle.resume(world.conn, run, actor=ACTOR, reason="owner")
    assert items == [("close_kept", run, 2), ("reopen_kept", run, 3)]


@FAKE
@pytest.mark.parametrize(("to", "resumable", "reason"), [("failed", None, "boom: x"), ("completed", None, "done"),
                                                         ("cancelled", False, "plan_rejected"), ("cancelled", None, None)])
async def test_any_other_end_settles_every_open_item(world, items, to, resumable, reason):
    run = await world.add_run(1, "running")
    await lifecycle.set_status(world.conn, run, to, kind=f"run.{to}", actor=ACTOR,
                               data=data(status=to, reason=reason, resumable=resumable))
    assert items == [("cancel_all", run, reason or to)]


@FAKE
@pytest.mark.parametrize(("current", "to"), [("created", "running"), ("running", "draining"), ("running", "paused"),
                                             ("paused", "running"), ("planning", "awaiting_gate")])
async def test_a_change_that_is_no_end_and_no_continue_leaves_the_items_alone(world, items, current, to):
    run = await world.add_run(1, current)
    await lifecycle.set_status(world.conn, run, to, kind="run.started", actor=ACTOR, data=data(status=to))
    assert items == []


@FAKE
async def test_with_no_chat_and_nothing_open_an_end_reads_the_chat_and_the_open_rows_only(world):
    run = await world.add_run(1, "running")
    await lifecycle.cancel(world.conn, run, mode="now", actor=ACTOR, reason="owner")
    other = await world.add_run(2, "running")
    await lifecycle.set_status(world.conn, other, "failed", kind="run.failed", actor=ACTOR, data=data(status="failed"))
    assert await world.state(run) == ("cancelled", True, True) and await world.state(other) == ("failed", False, True)
