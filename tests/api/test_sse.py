"""The run stream, the polling route and the home stream (docs/contracts/M7.md sections 5.1 to 5.3, section 4 on every frame,
section 2.5's check on every stream; M7-3's acceptance, section 13).

The hermetic tests run the app as `server.serve` runs it (`build_app`, `setup_modules`, `server.runner`) over a fake database
(`Db`: `support.FakeDb` for the sessions, plus this module's run lookup, `api.policy`'s two reads and `events.listen`'s
read), a fake event source in place of `events.listen.follow` and a fake clock in place of `sse.clock`. The `pg` tests run
as `dsa_api` on a clone, with the real `follow` on a dedicated connection and a real NOTIFY. The home stream's builder is
always a fake in place of `routes.core.home_view` (W0g's stub on this base; section 5.3), and its notifications are a fake
in place of `sse.notifications` except in the `pg` tests. The red-team tests (S2-10) run `/logout`'s UPDATE as
`dsa_gateway` on a clone and move the fake clock. Every test runs with the log at DEBUG; the autouse `watch` fixture fails
it when a record holds a key, a token or the sentinel (which every fake frame's data holds)."""
from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import json
import logging
import re
from collections.abc import AsyncIterator, Callable
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import aiohttp
import psycopg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from psycopg.types.json import Jsonb

from ds_agents.api import ApiDeps, policy, server, sse, studio
from ds_agents.api.models import EventPage, EventView, HealthItem, HomeView, SpendView, WaitingItem
from ds_agents.api.routes import core
from ds_agents.events import listen
from ds_agents.events.listen import EventRow
from tests.api import support
from tests.api.support import NOW, FakeDb, make_deps, pg_deps, sign_init_data

SENTINEL = "ZQX-M7-SENTINEL"                                   # section 14.1's sentinel
RUN = "run_" + "0" * 25 + "1"
OTHER_RUN = "run_" + "0" * 25 + "2"                            # well-formed, in no database
HEX_PLAN, HEX_OUT, HEX_GATE = "a1" * 32, "b2" * 32, "c3" * 32  # section 14.1's hash rule: the fixture's events carry them
HEX64 = re.compile(r"[0-9a-fA-F]{64}")
STREAM, EVENTS, HOME = f"/api/runs/{RUN}/stream", f"/api/runs/{RUN}/events", "/api/stream"
RETRY, HB = b"retry: 2000\n\n", b": hb\n\n"


@pytest.fixture(autouse=True)
def watch(caplog):
    """Every record at DEBUG; at the end no record holds a key, the sentinel or a value the test appended (a token)."""
    caplog.set_level(logging.DEBUG)
    values: list[str] = [SENTINEL]
    yield values
    assert support.leaks(caplog, values) == []


@pytest.fixture(autouse=True)
def no_studio_service(monkeypatch):
    """M7-9's studio hook would start a real StudioService over these fake databases; these tests are about /events."""
    monkeypatch.setattr(studio, "setup", lambda app: None)


# --- the fixture run -----------------------------------------------------------------------------------------------------


def event(seq: int, kind: str = "step.progress", data: dict | None = None, *, step: str | None = "s1") -> EventRow:
    return EventRow(id=1000 + seq, run_id=RUN, seq=seq, ts=NOW + timedelta(seconds=seq), kind=kind, step_id=step,
                    attempt=1 if step else None, call_seq=None, actor="system", level="info", summary=f"note {SENTINEL}",
                    data={"note": SENTINEL} if data is None else data, cost=None, trace_id=None, span_id=None, schema_v=1)


def fixture_events() -> list[EventRow]:
    """45 events: a plan, an output, a gate (each with its 64-hex in `data`; C6-1), progress, then `run.completed` and the
    publisher's `artifact.published` after it (M4b-D10)."""
    head = [event(1, "run.planned", {"digest": HEX_PLAN, "note": SENTINEL}, step=None),
            event(2, "step.started"),
            event(3, "step.completed", {"outputs": [{"name": "t", "ref": f"art://demo/{RUN}/s1/t", "sha256": HEX_OUT}]}),
            event(4, "gate.opened", {"gate_id": "gate_x", "payload_sha256": HEX_GATE}, step=None)]
    return [*head, *(event(seq) for seq in range(5, 44)), event(44, "run.completed", {}, step=None),
            event(45, "artifact.published", {"alias": f"art://demo/{RUN}/s1/t"}, step=None)]


def wire(row: EventRow, data_policy: str = "cloud_ok") -> bytes:
    """Section 5.1's frame for `row` under `data_policy`, through `policy.event_view` (section 4)."""
    view = policy.event_view(row, data_policy).model_dump(mode="json")
    return f"id: {row.seq}\nevent: {row.kind}\ndata: {json.dumps(view, separators=(',', ':'))}\n\n".encode()


# --- the fake database, event source and clock ---------------------------------------------------------------------------


class _Cursor:
    def __init__(self, conn: _Conn) -> None:
        self._conn, self._rows = conn, []

    async def __aenter__(self) -> _Cursor:
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def execute(self, sql: str, params: tuple = ()) -> _Cursor:
        self._rows = await self._conn.answer(sql, params)
        return self

    async def fetchall(self) -> list:
        return self._rows

    async def fetchone(self) -> Any:
        return self._rows[0] if self._rows else None


class _Conn:
    def __init__(self, db: Db, inner: Any) -> None:
        self._db, self._inner = db, inner

    def cursor(self, row_factory: Any = None) -> _Cursor:
        return _Cursor(self)

    def transaction(self) -> Any:
        return self._inner.transaction()

    async def execute(self, sql: str, params: tuple = ()) -> _Cursor:
        return await _Cursor(self).execute(sql, params)

    async def answer(self, sql: str, params: tuple) -> list:
        db = self._db
        if sql in (sse.SQL_SNAPSHOT, sse.SQL_RUN, policy._PROJECT, policy._RUN, listen._READ):
            db.asked.append(sql)
        if sql == sse.SQL_SNAPSHOT:
            return []
        if sql == sse.SQL_RUN:
            run = db.runs.get(params[0])
            return [(run.project, len(run.events))] if run else []
        if sql == policy._PROJECT:
            return [(db.projects[params[0]],)] if params[0] in db.projects else []
        if sql == policy._RUN:
            run = db.runs.get(params[0])
            return [(run.data_policy,)] if run and run.project == params[1] else []
        if sql == listen._READ:
            run_id, after, limit = params
            return [row.model_dump() for row in db.runs[run_id].events if row.seq > after][:limit]
        row = await (await self._inner.execute(sql, params)).fetchone()        # `api.auth`'s statements, else it fails the test
        return [] if row is None else [row]


class Db(FakeDb):
    """`support.FakeDb` (the sessions and the fake database clock) plus one project and one run with its events."""

    def __init__(self) -> None:
        super().__init__()
        self.projects = {"demo": "cloud_ok"}
        self.runs = {RUN: SimpleNamespace(project="demo", data_policy="cloud_ok", events=fixture_events())}
        self.asked: list[str] = []                  # the statements of this module, of `api.policy` and of `read_events`
        self.follows: list[int] = []                # each fake follow's `after_seq`
        self.followers = 0                          # fake follows open now (a dedicated connection each, in the real one)
        self.fail: BaseException | None = None      # raised by the fake follow once its backlog is read
        self._appended = asyncio.Event()

    @contextlib.asynccontextmanager
    async def connection(self) -> AsyncIterator[_Conn]:
        async with super().connection() as inner:
            yield _Conn(self, inner)

    def append(self, kind: str = "step.progress", data: dict | None = None) -> EventRow:
        events = self.runs[RUN].events
        row = event(len(events) + 1, kind, data)
        events.append(row)
        self.wake()
        return row

    def wake(self) -> None:
        """The fake follows read again (as after a NOTIFY)."""
        waking, self._appended = self._appended, asyncio.Event()
        waking.set()

    async def follow(self, conninfo: str, run_id: str, *, after_seq: int = 0, poll_s: float = 5.0) -> AsyncIterator[EventRow]:
        """`events.listen.follow`'s surface: the rows after `after_seq` in `seq` order, then each appended one; never ends."""
        self.follows.append(after_seq)
        self.followers += 1
        last = after_seq
        try:
            while True:
                rows = [row for row in self.runs[run_id].events if row.seq > last]
                if not rows:
                    if self.fail is not None:
                        raise self.fail
                    await self._appended.wait()
                for row in rows:
                    yield row
                    last = row.seq
        finally:
            self.followers -= 1


class FakeClock:
    """`sse.clock`'s surface over a time the test moves: `wait` returns when a future is done or the time has come."""

    def __init__(self) -> None:
        self.t = 1000.0
        self._moved = asyncio.Event()

    def now(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds
        moved, self._moved = self._moved, asyncio.Event()
        moved.set()

    async def wait(self, futures: set[asyncio.Future], seconds: float) -> None:
        await asyncio.sleep(0)                      # as the real wait: a stream that loops over it fails a test, never hangs it
        until = self.t + seconds
        while self.t < until and not any(f.done() for f in futures):
            moved = asyncio.ensure_future(self._moved.wait())
            try:
                await asyncio.wait({*futures, moved}, return_when=asyncio.FIRST_COMPLETED)
            finally:
                moved.cancel()


@pytest.fixture
def db(monkeypatch) -> Db:
    made = Db()
    monkeypatch.setattr(sse, "follow", made.follow)
    return made


@pytest.fixture
def clock(monkeypatch) -> FakeClock:
    made = FakeClock()
    monkeypatch.setattr(sse, "clock", made)
    return made


@contextlib.asynccontextmanager
async def serving(deps: ApiDeps) -> AsyncIterator[SimpleNamespace]:
    """The api as `server.serve` runs it, on a loopback port: the route tables, each module's hook, `server.runner` (so a
    closed client is not a cancelled handler). `stop()` is `serve`'s stop."""
    app = server.build_app(deps)
    server.setup_modules(app)
    running = server.runner(app)
    await running.setup()
    await web.TCPSite(running, "127.0.0.1", 0).start()
    stopped = False

    async def stop() -> None:
        nonlocal stopped
        if not stopped:
            stopped = True
            await running.cleanup()

    async with aiohttp.ClientSession(f"http://127.0.0.1:{running.addresses[0][1]}") as http:
        try:
            yield SimpleNamespace(http=http, stop=stop, deps=deps, port=running.addresses[0][1])
        finally:
            await stop()


async def sign_in(http: Any, watch: list[str], auth_date: int | None = None, *, local: bool = False) -> dict[str, str]:
    """A session through `POST /api/session` (`local`: `dsa console open`'s, section 2.8); the `Authorization` header of
    its token (never logged: `watch`)."""
    fields = support.local_fields if local else support.init_fields
    async with http.post("/api/session", headers={"Authorization": "tma " + sign_init_data(fields(auth_date=auth_date))}) as resp:
        assert resp.status == 201
        token = (await resp.json())["token"]
    watch.append(token)
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
async def api(db, clock, watch) -> AsyncIterator[SimpleNamespace]:
    async with serving(make_deps(db)) as served:
        served.auth = await sign_in(served.http, watch)
        yield served


async def frame(resp: Any) -> bytes:
    return await asyncio.wait_for(resp.content.readuntil(b"\n\n"), 5)


async def frames(resp: Any, count: int) -> list[bytes]:
    return [await frame(resp) for _ in range(count)]


async def rest(resp: Any) -> bytes:
    """What is left of the body, read to its clean end (a cut connection raises instead)."""
    return await asyncio.wait_for(resp.content.read(), 5)


async def cut(resp: Any) -> None:
    """The body does not end cleanly: the connection is cut, which `stream.js` counts as a failure (section 5.4)."""
    with pytest.raises(aiohttp.ClientError):
        await rest(resp)


def errors_logged(caplog: Any) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == "ds_agents.api" and r.levelno >= logging.ERROR]


async def until(cond: Callable[[], bool]) -> None:
    for _ in range(200):
        if cond():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("the condition never held")


async def refusal(resp: Any, status: int, code: str) -> str:
    """Asserts section 2.6's envelope with `no-store`; returns its message."""
    assert resp.status == status                         # first: an open stream's body would never end
    body = await resp.json()
    assert body["error"]["code"] == code
    assert resp.headers["Cache-Control"] == "no-store" and resp.headers["Content-Type"] == "application/json; charset=utf-8"
    return body["error"]["message"]


def opened(api: SimpleNamespace) -> int:
    return api.deps.counters.get("streams_open", 0)


# --- section 5.1: frames, headers, resume, reset ---------------------------------------------------------------------------


async def test_the_stream_starts_with_retry_then_one_byte_exact_frame_per_event_in_seq_order(api, db):
    async with api.http.get(STREAM, headers=api.auth) as resp:
        assert resp.status == 200
        assert resp.headers["Content-Type"] == "text/event-stream; charset=utf-8"
        assert resp.headers["Cache-Control"] == "no-store"                 # section 2.3 (S2-4)
        assert "Content-Encoding" not in resp.headers
        assert resp.headers["Content-Security-Policy"] == server.CSP and resp.headers["X-Content-Type-Options"] == "nosniff"
        assert await asyncio.wait_for(resp.content.readexactly(len(RETRY)), 5) == RETRY    # the first bytes
        got = await frames(resp, 45)
    assert got[0] == (
        b"id: 1\nevent: run.planned\ndata: "
        b'{"id":1001,"seq":1,"ts":"2026-06-01T10:00:01Z","kind":"run.planned","step_id":null,"attempt":null,"call_seq":null,'
        b'"actor":"system","level":"info","summary":"note ZQX-M7-SENTINEL","data":{"digest":"' + HEX_PLAN.encode()
        + b'","note":"ZQX-M7-SENTINEL"},"cost":null,"withheld":[]}\n\n')
    assert got == [wire(row) for row in db.runs[RUN].events]
    assert [f.split(b"\n")[0] for f in got] == [b"id: %d" % seq for seq in range(1, 46)]
    assert all(f.count(b"\n") == 4 for f in got)                           # id, event, one data line, the blank line
    assert db.follows == [0]                                               # no `Last-Event-ID` is 0: seq 1 on


async def test_last_event_id_41_resumes_at_42_and_last_seq_itself_waits_for_the_next_event(api, db):
    rows = db.runs[RUN].events
    async with api.http.get(STREAM, headers=api.auth | {"Last-Event-ID": "41"}) as resp:
        assert await frames(resp, 5) == [RETRY, *(wire(row) for row in rows[41:])]          # 42, 43, 44, 45
    async with api.http.get(STREAM, headers=api.auth | {"Last-Event-ID": "45"}) as resp:
        assert await frame(resp) == RETRY
        added = db.append()
        assert added.seq == 46 and await frame(resp) == wire(added)        # no reset at `last_seq` itself
    assert db.follows == [41, 45]


async def test_a_last_event_id_above_last_seq_gets_reset_then_frames_from_the_next_seq(api, db):
    async with api.http.get(STREAM, headers=api.auth | {"Last-Event-ID": "46"}) as resp:     # one above `last_seq`
        assert await frames(resp, 2) == [RETRY, b'event: reset\ndata: {"last_seq": 45}\n\n']
        added = db.append("step.started")
        assert await frame(resp) == wire(added) and added.seq == 46       # from n + 1, nothing of the old timeline again
    assert db.follows == [45]


@pytest.mark.parametrize("value", ["-1", "abc", "1.5", "", "0x10", "9" * 19, f"4{SENTINEL}"])
async def test_a_bad_last_event_id_is_400_naming_the_field_and_never_the_value(api, db, value):
    async with api.http.get(STREAM, headers=api.auth | {"Last-Event-ID": value}) as resp:
        message = await refusal(resp, 400, "bad_request")
    assert message == "Last-Event-ID must be a non-negative integer"       # a fixed text: it cannot hold the value
    assert db.follows == [] and opened(api) == 0


@pytest.mark.parametrize("route", ["stream", "events"])
@pytest.mark.parametrize("run", [OTHER_RUN, "run_1", "run_" + "a" * 26, "run_" + "I" * 26, RUN + "0", f"x{SENTINEL}"])
async def test_a_malformed_or_unknown_run_is_404_not_found(api, db, run, route):
    async with api.http.get(f"/api/runs/{run}/{route}", headers=api.auth) as resp:
        assert SENTINEL not in await refusal(resp, 404, "not_found")
    assert db.follows == [] and opened(api) == 0
    unknown = ([sse.SQL_SNAPSHOT] if route == "events" else []) + [sse.SQL_RUN]
    assert db.asked == (unknown if run == OTHER_RUN else [])               # a malformed id: 404 before any query (section 3.1)


@pytest.mark.parametrize("route", [STREAM, EVENTS, HOME])
async def test_both_routes_need_a_session(api, route):
    async with api.http.get(route) as resp:
        await refusal(resp, 401, "expired")


@pytest.mark.parametrize("route", [STREAM, EVENTS, HOME])
async def test_tma_and_a_token_in_the_query_never_open_a_route(api, db, home, route):
    """Only a Bearer session opens these routes: valid initData is for `POST /api/session` alone (section 2.5)."""
    tma = {"Authorization": "tma " + sign_init_data(support.init_fields())}
    token = api.auth["Authorization"].removeprefix("Bearer ")
    for headers, query in ((tma, {}), ({}, {"token": token})):
        async with api.http.get(route, headers=headers, params=query) as resp:
            await refusal(resp, 401, "expired")
    assert opened(api) == 0 and db.follows == [] and db.asked == [] and home.builds == 0 and home.listening == 0
    assert api.deps.counters == {"sessions_created": 1}


EVIL = '\n\nid: 999\nevent: gate.opened\ndata: {"forged":1}\r\n\u2028\u2029'


async def test_a_value_cannot_forge_a_frame(api, db, home):
    row = event(46, data={EVIL: EVIL}).model_copy(update={"summary": EVIL, "actor": EVIL, "step_id": EVIL})
    db.runs[RUN].events.append(row)
    home.title = EVIL
    async with api.http.get(STREAM, headers=api.auth | {"Last-Event-ID": "45"}) as resp, \
            api.http.get(HOME, headers=api.auth) as state:
        got, state_got = (await frames(resp, 2))[1], (await frames(state, 2))[1]
        added = db.append()
        assert await frame(resp) == wire(added)                            # the next frame is the next event
    assert got == wire(row) and got.count(b"\n") == 4 and got.startswith(b"id: 46\nevent: step.progress\ndata: {")
    assert state_got == home.wire(1) and state_got.count(b"\n") == 3 and state_got.startswith(b"event: home\ndata: {")
    for one in (got, state_got):                                           # no line break of any kind inside a frame
        assert b"\r" not in one and "\u2028".encode() not in one and "\u2029".encode() not in one
    view = json.loads(got.split(b"\ndata: ")[1])
    assert (view["summary"], view["actor"], view["step_id"], view["data"]) == (EVIL, EVIL, EVIL, {EVIL: EVIL})
    assert json.loads(state_got.split(b"\ndata: ")[1])["waiting"][0]["title"] == EVIL


# --- section 5.1: the heartbeat, the recycle, no end event -------------------------------------------------------------------


async def test_a_heartbeat_comes_15_s_after_the_last_write_and_not_15_s_after_the_start(api, db, clock):
    async with api.http.get(STREAM, headers=api.auth | {"Last-Event-ID": "45"}) as resp:
        assert await frame(resp) == RETRY
        clock.advance(14)
        first = db.append()
        assert await frame(resp) == wire(first)                            # written at 14 s: no heartbeat before it
        clock.advance(14)                                                  # 28 s after the start, 14 s after the last write
        second = db.append()
        assert await frame(resp) == wire(second)                           # still no heartbeat
        clock.advance(15)
        assert await frame(resp) == HB
        clock.advance(15)
        assert await frame(resp) == HB                                     # and every 15 s of silence after it


async def test_the_body_ends_30_min_after_the_open_after_a_frame_boundary(api, db, clock):
    async with api.http.get(STREAM, headers=api.auth | {"Last-Event-ID": "44"}) as resp:
        body = b"".join(await frames(resp, 2))
        for _ in range(119):                                               # 15 s steps to 29 min 45 s
            clock.advance(15)
            body += await frame(resp)
        assert body.endswith(HB * 119) and opened(api) == 1
        clock.advance(14)
        late = db.append()
        body += await frame(resp)                                          # 29 min 59 s: still open
        clock.advance(1)
        body += await rest(resp)                                           # 30 min: a clean end
    assert body.endswith(wire(late)) and body.endswith(b"\n\n")           # nothing after the last whole frame
    await until(lambda: opened(api) == 0 and db.followers == 0)            # its source is closed with it
    async with api.http.get(STREAM, headers=api.auth | {"Last-Event-ID": str(late.seq)}) as resp:
        assert resp.status == 200 and await frame(resp) == RETRY           # the reconnect is a new stream, not a failure


async def test_a_finished_run_keeps_its_stream_and_no_end_event_follows_run_completed(api, db, clock):
    async with api.http.get(STREAM, headers=api.auth | {"Last-Event-ID": "43"}) as resp:
        got = await frames(resp, 3)
        assert got[1].startswith(b"id: 44\nevent: run.completed\n") and got[2].startswith(b"id: 45\nevent: artifact.published\n")
        published = db.append("artifact.published", {"alias": f"art://demo/{RUN}/s1/u"})
        assert await frame(resp) == wire(published)                        # the publisher's later event arrives (M4b-D10)
        clock.advance(15)
        assert await frame(resp) == HB and opened(api) == 1                # open, and nothing but events and heartbeats


# --- section 2.7: the cap and the counters -------------------------------------------------------------------------------


async def test_the_ninth_stream_is_429_busy_and_streams_open_follows_opens_and_closes(api, db, clock):
    assert api.deps.config.max_streams == 8
    streams = []
    for count in range(1, 9):
        streams.append(await api.http.get(STREAM, headers=api.auth | {"Last-Event-ID": "45"}))
        assert streams[-1].status == 200 and await frame(streams[-1]) == RETRY and opened(api) == count
    async with api.http.get(STREAM, headers=api.auth) as ninth:
        assert "stream" in await refusal(ninth, 429, "busy")
    assert api.deps.counters["streams_refused"] == 1 and opened(api) == 8 and db.followers == 8
    streams[0].close()                                                     # a client that goes away (no handler is cancelled)
    for _ in range(14):                                                    # under 15 s: no write tells the stream
        clock.advance(1)
        await asyncio.sleep(0.05)
        if opened(api) == 7:
            break
    assert opened(api) == 7 and db.followers == 7 and clock.t < 1000 + sse.HEARTBEAT_S
    async with api.http.get(STREAM, headers=api.auth | {"Last-Event-ID": "45"}) as again:
        assert again.status == 200 and opened(api) == 8                    # the freed place is taken
        assert api.deps.counters["streams_refused"] == 1
    for stream in streams[1:]:
        stream.close()


async def test_a_cancelled_client_closes_its_stream_and_streams_open_is_0_again(db, clock, watch):
    """aiohttp's test server cancels the handler of a client that went away (`handler_cancellation`)."""
    deps = make_deps(db)
    app = server.build_app(deps)
    server.setup_modules(app)
    served = TestServer(app)
    await served.start_server(access_log=None)
    async with TestClient(served) as client:
        auth = await sign_in(client, watch)
        resp = await client.get(STREAM, headers=auth)
        assert resp.status == 200 and await frame(resp) == RETRY and deps.counters["streams_open"] == 1
        resp.close()
        await until(lambda: deps.counters["streams_open"] == 0 and db.followers == 0)
    assert "streams_refused" not in deps.counters


async def test_a_stop_ends_open_streams_at_once_through_the_modules_hook(api, db):
    async with api.http.get(STREAM, headers=api.auth) as resp:
        body = b"".join(await frames(resp, 46))
        await asyncio.wait_for(api.stop(), server.STOP_GRACE_S * 0.75)     # not the grace period's cancellation
        assert await rest(resp) == b"" and body.endswith(b"\n\n")          # a clean end at a frame boundary
    assert opened(api) == 0 and db.followers == 0


async def test_setup_makes_the_set_of_open_streams_and_the_table_holds_the_three_routes():
    app = web.Application()
    assert sse.setup(app) is None and app[sse.STREAMS] == set()
    assert {(r.method, r.path) for r in sse.routes} == {("GET", "/api/runs/{run}/stream"), ("GET", "/api/runs/{run}/events"),
                                                        ("GET", "/api/stream")}


async def test_a_failure_after_the_body_started_cuts_the_connection_and_is_logged_by_its_type(api, db, caplog):
    async with api.http.get(STREAM, headers=api.auth | {"Last-Event-ID": "44"}) as resp:
        assert resp.status == 200 and await frames(resp, 2) == [RETRY, wire(db.runs[RUN].events[44])]
        db.fail = RuntimeError(f"boom {SENTINEL}")
        db.wake()
        await cut(resp)                                                    # no clean end: the client backs off (no hot loop)
    await until(lambda: opened(api) == 0 and db.followers == 0)
    lines = errors_logged(caplog)
    assert len(lines) == 1 and "RuntimeError" in lines[0] and "boom" not in lines[0] and RUN not in lines[0]


async def test_a_source_that_cannot_start_is_500_before_any_body_and_never_a_clean_200(api, db, caplog):
    db.fail = OSError(f"refused {SENTINEL}")                               # `follow`'s dedicated connection, say
    for _ in range(2):
        async with api.http.get(STREAM, headers=api.auth | {"Last-Event-ID": "45"}) as resp:
            assert await refusal(resp, 500, "internal") == "internal error"
    assert opened(api) == 0 and db.followers == 0 and db.follows == [45, 45]
    lines = errors_logged(caplog)
    assert len(lines) == 2 and all("OSError" in line and "refused" not in line for line in lines)


async def test_a_reader_that_stalls_is_cut_and_gives_its_place_back(api, db, monkeypatch, caplog):
    """S2-10: a client that reads nothing blocks the write; it must not keep the stream from its check and its place."""
    monkeypatch.setattr(sse, "WRITE_S", 0.3)
    calls = spy_transport(monkeypatch)
    calls = spy_transport(monkeypatch)
    db.runs[RUN].events = [event(seq, data={"pad": "x" * 65536}) for seq in range(1, 201)]     # more than the buffers hold
    reader, writer = await asyncio.open_connection("127.0.0.1", api.port)  # a plain socket: nothing reads it by itself
    try:
        writer.write(f"GET {STREAM} HTTP/1.1\r\nHost: 127.0.0.1\r\nAuthorization: {api.auth['Authorization']}\r\n\r\n".encode())
        await until(lambda: opened(api) == 1)
        started = asyncio.get_running_loop().time()
        await until(lambda: opened(api) == 0 and db.followers == 0)        # with no check and no stop: the write's bound
        assert asyncio.get_running_loop().time() - started >= 0.2
        try:
            got = await asyncio.wait_for(reader.read(), 5)                 # what was sent, to the connection's end
        except ConnectionError:
            got = b""
        assert not got.endswith(b"0\r\n\r\n")                             # cut: no clean end of the body
        assert calls[:1] == ["abort"]                                      # aborted, not `close`d: that waits for the reader
    finally:
        writer.close()
    assert errors_logged(caplog) == []                                     # a client that went away is no error


# --- section 4 on every frame ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(("project", "run"), [("cloud_ok", "local_only"), ("local_only", "cloud_ok"), ("local_only", "redacted")])
async def test_local_only_frames_hold_no_summary_no_data_no_hash_and_no_sentinel(api, db, project, run):
    db.projects["demo"], db.runs[RUN].data_policy = project, run           # the effective policy: the strictest of the two
    async with api.http.get(STREAM, headers=api.auth) as resp:
        got = await frames(resp, 46)
    body = b"".join(got).decode()
    assert SENTINEL not in body and HEX64.search(body) is None             # sections 14.1's sentinel and hash rules (C6-1)
    views = [json.loads(f.split(b"\ndata: ")[1]) for f in got[1:]]
    assert all((v["summary"], v["data"], v["withheld"]) == ("", {}, ["summary", "data"]) for v in views)
    assert [v["seq"] for v in views] == list(range(1, 46)) and views[3]["kind"] == "gate.opened"
    assert got[1:] == [wire(row, "local_only") for row in db.runs[RUN].events]


async def test_frames_after_a_reset_on_a_local_only_run_are_withheld_too(api, db):
    db.projects["demo"] = "local_only"
    async with api.http.get(STREAM, headers=api.auth | {"Last-Event-ID": "99"}) as resp:
        assert await frames(resp, 2) == [RETRY, b'event: reset\ndata: {"last_seq": 45}\n\n']
        added = db.append("step.completed", {"outputs": [{"sha256": HEX_OUT}], "note": SENTINEL})
        got = await frame(resp)
    assert got == wire(added, "local_only") and SENTINEL.encode() not in got and HEX64.search(got.decode()) is None


async def test_the_fixture_does_carry_the_three_hashes_and_the_sentinel_under_cloud_ok(api, db):
    async with api.http.get(STREAM, headers=api.auth) as resp:
        body = b"".join(await frames(resp, 46)).decode()
    assert all(value in body for value in (HEX_PLAN, HEX_OUT, HEX_GATE, SENTINEL))


async def test_redacted_frames_and_pages_are_event_views_under_redacted(api, db):
    """Section 14.1: check and error text planted with the sentinel is blank and named, on frames and on polling pages."""
    db.runs[RUN].data_policy = "redacted"
    planted = [event(46, "check.fail", {"check_id": "srm", "detail": f"raw {SENTINEL}"}),
               event(47, "step.failed", {"error": {"code": "tool_error", "message": f"raw {SENTINEL}"}}),
               event(48, "run.failed", {"reason": f"internal_error:KeyError: raw {SENTINEL}"}, step=None),
               event(49, "gate.cancelled", {"gate_id": "gate_x", "reason": f"raw {SENTINEL}"}, step=None)]
    db.runs[RUN].events.extend(row.model_copy(update={"summary": row.kind}) for row in planted)
    rows = db.runs[RUN].events[45:]
    async with api.http.get(STREAM, headers=api.auth | {"Last-Event-ID": "45"}) as resp:
        got = (await frames(resp, 5))[1:]
    assert got == [wire(row, "redacted") for row in rows] and SENTINEL.encode() not in b"".join(got)
    views = [json.loads(one.split(b"\ndata: ")[1]) for one in got]
    assert views[0]["data"] == {"check_id": "srm", "detail": ""} and views[1]["data"]["error"]["message"] == ""
    assert views[2]["data"] == {"reason": "internal_error:KeyError"} and views[3]["data"]["reason"] == ""
    assert [v["withheld"] for v in views] == [["data.detail"], ["data.error.message"], ["data.reason"], ["data.reason"]]
    async with api.http.get(EVENTS, headers=api.auth, params={"after": "45"}) as resp:
        text = await resp.text()
    assert SENTINEL not in text and json.loads(text) == page_of(rows, "redacted", last_seq=49)
    assert json.loads(text)["events"] == views                             # the page shows what the stream shows


# --- section 5.1's session check: the 15 s timer (its pg red-team is S2-10's, the next stage's) ---------------------------------


async def test_the_15_s_check_rereads_the_policy_so_later_frames_carry_the_stricter_one(api, db, clock):
    async with api.http.get(STREAM, headers=api.auth | {"Last-Event-ID": "45"}) as resp:
        assert await frame(resp) == RETRY
        db.projects["demo"] = "local_only"                                 # tightened mid-stream
        clock.advance(15)
        assert await frame(resp) == HB
        added = db.append("step.completed", {"outputs": [{"sha256": HEX_OUT}]})
        got = await frame(resp)
    assert got == wire(added, "local_only") and HEX_OUT.encode() not in got and SENTINEL.encode() not in got


async def test_the_15_s_check_runs_on_a_busy_stream_and_a_revoked_session_ends_the_body(api, db, clock, caplog):
    async with api.http.get(STREAM, headers=api.auth | {"Last-Event-ID": "45"}) as resp:
        body = await frame(resp)
        for _ in range(2):                                                 # an event every 5 s: the stream is never idle
            clock.advance(5)
            added = wire(db.append())
            assert await frame(resp) == added
            body += added
        db.logout()
        clock.advance(5)                                                   # 15 s after the start, with an event ready:
        db.append()                                                        # the check comes before the frame
        assert await rest(resp) == b""                                     # ended, cleanly; no heartbeat was ever due
    assert HB not in body and body.endswith(b"\n\n")
    await until(lambda: opened(api) == 0 and db.followers == 0)
    assert errors_logged(caplog) == []                                     # a session's end is no error
    async with api.http.get(STREAM, headers=api.auth) as again:
        await refusal(again, 401, "expired")                               # the reconnect


async def test_the_check_uses_the_opening_requests_is_local_answer(api, db, clock, monkeypatch):
    asked: list[bool] = []
    real = sse.auth.session_owner

    async def spy(deps, token_sha256, *, local_request):
        asked.append(local_request)
        return await real(deps, token_sha256, local_request=local_request)

    monkeypatch.setattr(sse.auth, "session_owner", spy)
    async with api.http.get(STREAM, headers=api.auth | {"Last-Event-ID": "45", "X-Forwarded-For": "203.0.113.9"}) as resp:
        assert await frame(resp) == RETRY
        asked.clear()                                                      # the middleware's own check
        clock.advance(15)
        assert await frame(resp) == HB
        clock.advance(15)
        assert await frame(resp) == HB
    assert asked == [False, False]                                         # a proxy header: not local (section 2.9)


# --- section 5.2: the polling route ------------------------------------------------------------------------------------------


async def page(api: SimpleNamespace, **query: str) -> dict:
    async with api.http.get(EVENTS, headers=api.auth, params=query) as resp:
        assert resp.status == 200, await resp.text()
        assert resp.headers["Content-Type"] == "application/json; charset=utf-8" and resp.headers["Cache-Control"] == "no-store"
        return await resp.json()


def page_of(rows: list[EventRow], data_policy: str = "cloud_ok", last_seq: int = 45) -> dict:
    return EventPage(events=tuple(policy.event_view(row, data_policy) for row in rows), last_seq=last_seq).model_dump(mode="json")


async def test_polling_pages_by_seq_with_the_streams_cursor(api, db):
    rows = db.runs[RUN].events
    assert await page(api) == page_of(rows)                                # after 0, limit 200
    assert await page(api, after="41") == page_of(rows[41:])               # as `Last-Event-ID: 41`: 42 on
    assert await page(api, after="0", limit="20") == page_of(rows[:20])
    assert await page(api, after="20", limit="20") == page_of(rows[20:40])
    assert await page(api, after="40", limit="20") == page_of(rows[40:])   # shorter than `limit`: caught up
    assert await page(api, after="45") == page_of([]) == {"events": [], "last_seq": 45}
    assert await page(api, after="99", limit="500") == page_of([])         # above `last_seq`: the page says so by `last_seq`
    assert db.follows == [] and api.deps.counters == {"sessions_created": 1}   # a plain read counts nothing
    # one snapshot for the run's `last_seq`, its policy and its events: the first statement of each page's transaction
    assert db.asked == [sse.SQL_SNAPSHOT, sse.SQL_RUN, policy._PROJECT, policy._RUN, listen._READ] * 7


async def test_the_default_limit_is_200(api, db):
    for _ in range(160):
        db.append()
    got = await page(api)
    assert [v["seq"] for v in got["events"]] == list(range(1, 201)) and got["last_seq"] == 205
    assert len((await page(api, limit="500"))["events"]) == 205


@pytest.mark.parametrize("reason", ["ios", "quick_tunnel", "failures"])
async def test_poll_adds_1_to_its_counter_on_each_request(api, db, reason):
    assert await page(api, poll=reason) == page_of(db.runs[RUN].events)
    assert await page(api, after="45", poll=reason) == page_of([])
    assert api.deps.counters == {"sessions_created": 1, f"live_polling:{reason}": 2}


@pytest.mark.parametrize("query", [
    {"poll": "android"}, {"poll": ""}, {"poll": "IOS"}, {"poll": f"ios{SENTINEL}"}, {"after": "-1"}, {"after": "x"},
    {"after": ""}, {"after": "1.0"}, {"limit": "0"}, {"limit": "501"}, {"limit": "-5"}, {"limit": "many"}, {"limit": ""},
    {"after": f"1{SENTINEL}", "poll": "ios"}])
async def test_a_bad_after_limit_or_poll_is_400_naming_the_field_and_counts_nothing(api, db, query):
    async with api.http.get(EVENTS, headers=api.auth, params=query) as resp:
        message = await refusal(resp, 400, "bad_request")
    assert message == {"after": "after must be a non-negative integer", "limit": "limit must be an integer from 1 to 500",
                       "poll": "poll must be ios, quick_tunnel or failures"}[next(iter(query))]     # fixed texts, no value
    assert api.deps.counters == {"sessions_created": 1}


async def test_a_repeated_query_field_is_400(api):
    async with api.http.get(EVENTS + "?after=1&after=2", headers=api.auth) as resp:
        assert "after" in await refusal(resp, 400, "bad_request")


@pytest.mark.parametrize(("project", "run"), [("cloud_ok", "local_only"), ("local_only", "cloud_ok")])
async def test_a_local_only_page_is_withheld_under_the_same_event_view(api, db, project, run):
    db.projects["demo"], db.runs[RUN].data_policy = project, run
    async with api.http.get(EVENTS, headers=api.auth, params={"poll": "ios"}) as resp:
        text = await resp.text()
    assert SENTINEL not in text and HEX64.search(text) is None
    assert json.loads(text) == page_of(db.runs[RUN].events, "local_only")
    assert all(v["withheld"] == ["summary", "data"] for v in json.loads(text)["events"])


# --- pg: the real schema, the real follow, a real NOTIFY ------------------------------------------------------------------------


def db_epoch(pg_dsn: str) -> int:
    with psycopg.connect(pg_dsn, autocommit=True) as conn:
        return conn.execute("SELECT floor(extract(epoch FROM now()))::bigint").fetchone()[0]


def seed(pg_dsn: str, *, project: str = "cloud_ok", run: str = "cloud_ok") -> None:
    with psycopg.connect(pg_dsn) as conn:
        conn.execute("INSERT INTO core.projects (id, title, data_policy) VALUES ('demo', 'Demo', %s)", (project,))
        conn.execute("INSERT INTO core.runs (id, project_id, tier, status, request, origin, data_policy, engines_profile) "
                     "VALUES (%s, 'demo', 'T2', 'running', '{}', 'cli', %s, 'free-proxy')", (RUN, run))


def append(pg_dsn: str, kind: str, data: dict) -> int:
    """One event through `core.append_event`, committed (so notified) when this returns."""
    with psycopg.connect(pg_dsn) as conn:
        return conn.execute("SELECT core.append_event(%s, %s, 'system', %s, p_summary => %s)",
                            (RUN, kind, Jsonb(data), f"note {SENTINEL}")).fetchone()[0]


def parsed(got: bytes) -> tuple[str, str, dict]:
    head, kind, data = got.decode().removesuffix("\n\n").split("\n")
    return head, kind, json.loads(data.removeprefix("data: "))


@pytest.mark.pg
async def test_pg_an_event_appended_while_the_stream_is_open_arrives_by_notify(pg_dsn, watch):
    seed(pg_dsn)
    assert [append(pg_dsn, "run.planned", {"digest": HEX_PLAN}), append(pg_dsn, "step.started", {})] == [1, 2]
    async with pg_deps(pg_dsn) as deps, serving(deps) as api:
        auth = await sign_in(api.http, watch, db_epoch(pg_dsn))
        async with api.http.get(STREAM, headers=auth) as resp:
            assert resp.status == 200 and await frame(resp) == RETRY
            backlog = [parsed(f) for f in await frames(resp, 2)]
            assert [(b[0], b[1]) for b in backlog] == [("id: 1", "event: run.planned"), ("id: 2", "event: step.started")]
            assert backlog[0][2]["data"] == {"digest": HEX_PLAN} and backlog[0][2]["withheld"] == []
            assert deps.counters["streams_open"] == 1
            started = asyncio.get_running_loop().time()
            assert append(pg_dsn, "step.completed", {"outputs": [{"name": "t", "sha256": HEX_OUT}]}) == 3
            head, kind, view = parsed(await frame(resp))
            assert asyncio.get_running_loop().time() - started < 4         # the NOTIFY, not follow's 5 s poll
            assert (head, kind, view["seq"], view["summary"]) == ("id: 3", "event: step.completed", 3, f"note {SENTINEL}")
            assert view["data"] == {"outputs": [{"name": "t", "sha256": HEX_OUT}]}
            assert set(view) == set(EventView.model_fields)
        await api.stop()
        assert deps.counters["streams_open"] == 0
        with psycopg.connect(pg_dsn, autocommit=True) as conn:              # the stream's dedicated connection is closed
            assert conn.execute("SELECT count(*) FROM pg_stat_activity WHERE application_name = %s AND datname = "
                                "current_database()", (listen.APPLICATION_NAME,)).fetchone() == (0,)
            assert conn.execute("SELECT count(*), max(seq) FROM core.events").fetchone() == (3, 3)   # the api appended none


@pytest.mark.pg
async def test_pg_a_tightened_projects_run_is_withheld_on_the_stream_and_the_page_with_reset_and_404(pg_dsn, watch):
    seed(pg_dsn, project="local_only", run="cloud_ok")                     # the run's copy is older and weaker (M7-D14)
    append(pg_dsn, "run.planned", {"digest": HEX_PLAN, "note": SENTINEL})
    append(pg_dsn, "gate.opened", {"gate_id": "gate_x", "payload_sha256": HEX_GATE})
    append(pg_dsn, "step.completed", {"outputs": [{"name": "t", "sha256": HEX_OUT}]})
    async with pg_deps(pg_dsn) as deps, serving(deps) as api:
        auth = await sign_in(api.http, watch, db_epoch(pg_dsn))
        async with api.http.get(STREAM, headers=auth | {"Last-Event-ID": "4"}) as resp:      # one above `last_seq`
            assert await frames(resp, 2) == [RETRY, b'event: reset\ndata: {"last_seq": 3}\n\n']
        async with api.http.get(STREAM, headers=auth) as resp:
            body = b"".join(await frames(resp, 4)).decode()
        async with api.http.get(EVENTS, headers=auth, params={"after": "1", "limit": "1", "poll": "failures"}) as resp:
            assert resp.status == 200
            text = await resp.text()
        for answer in (body, text):
            assert SENTINEL not in answer and HEX64.search(answer) is None
        got = json.loads(text)
        assert got["last_seq"] == 3 and [(v["seq"], v["kind"]) for v in got["events"]] == [(2, "gate.opened")]
        only = got["events"][0]
        assert (only["summary"], only["data"], only["withheld"]) == ("", {}, ["summary", "data"])
        assert body.count('"withheld":["summary","data"]') == 3
        for route in ("stream", "events"):
            async with api.http.get(f"/api/runs/{OTHER_RUN}/{route}", headers=auth) as resp:
                await refusal(resp, 404, "not_found")
        assert deps.counters.get("live_polling:failures") == 1
        await until(lambda: deps.counters["streams_open"] == 0)


# --- section 5.3: the home stream (a fake `home_view`) -----------------------------------------------------------------------


class Home:
    """The fake builder in place of `routes.core.home_view`, and a fake `sse.notifications`. Every build has a later `at`;
    the rest of the view changes only when the test changes `title` (or with `changing`, on every build)."""

    def __init__(self) -> None:
        self.title = f"first {SENTINEL}"            # a frame's data holds the sentinel: `watch` fails a log that quotes it
        self.changing = False
        self.builds = 0
        self.fail: BaseException | None = None
        self.deaf: BaseException | None = None      # raised by the fake listener in place of listening
        self.slow = 0.0                             # how long a build takes (real seconds)
        self.listening = 0                          # fake listeners open now (a dedicated connection each, in the real one)
        self._asks = 0
        self._queue: asyncio.Queue[str | None] = asyncio.Queue()           # None: a notification; else the listener fails

    def view(self, build: int) -> HomeView:
        title = f"build {build} {SENTINEL}" if self.changing else self.title
        waiting = WaitingItem(object="questions", id="batch_1", run_id=RUN, gate_kind=None, title=title, step_id=None,
                              opened_at=NOW, deadline_at=None)
        return HomeView(at=NOW + timedelta(seconds=build), active=(), recent=(), waiting=(waiting,),
                        spend=SpendView(today_usd=1.5, cap_usd=None, warn=False),
                        health=(HealthItem(name="api", state="up", age_s=0.5),))

    def wire(self, build: int) -> bytes:
        """Section 5.3's frame for the view of the `build`-th call, under the title of now."""
        data = json.dumps(self.view(build).model_dump(mode="json"), separators=(",", ":"))
        return f"event: home\ndata: {data}\n\n".encode()

    async def __call__(self, conn: Any, deps: ApiDeps) -> HomeView:
        assert isinstance(deps, ApiDeps) and hasattr(conn, "execute")      # `home_view(conn, deps)`: the frozen signature
        self.builds += 1
        await asyncio.sleep(self.slow)
        if self.fail is not None:
            raise self.fail
        return self.view(self.builds)

    async def notifications(self, conninfo: str) -> AsyncIterator[None]:
        self.listening += 1
        try:
            if self.deaf is not None:
                raise self.deaf
            yield None                              # it listens
            while True:
                self._asks += 1
                if await self._queue.get() is not None:
                    raise OSError(f"the listener's connection went {SENTINEL}")
                yield None
        finally:
            self.listening -= 1

    async def note(self, count: int = 1) -> None:
        """`count` notifications, each one taken by the (one) open home stream when this returns."""
        for _ in range(count):
            asked = self._asks
            self._queue.put_nowait(None)
            await until(lambda asked=asked: self._asks > asked)


@pytest.fixture
def builder(monkeypatch) -> Home:
    made = Home()
    monkeypatch.setattr(core, "home_view", made)                           # looked up at each build (section 5.3)
    return made


@pytest.fixture
def home(builder, monkeypatch) -> Home:
    monkeypatch.setattr(sse, "notifications", builder.notifications)
    return builder


async def test_the_home_stream_sends_one_home_frame_at_once_with_no_id(api, home):
    async with api.http.get(HOME, headers=api.auth | {"Last-Event-ID": "7"}) as resp:    # a state stream: no cursor
        assert resp.status == 200
        assert resp.headers["Content-Type"] == "text/event-stream; charset=utf-8"
        assert resp.headers["Cache-Control"] == "no-store" and "Content-Encoding" not in resp.headers
        assert await asyncio.wait_for(resp.content.readexactly(len(RETRY)), 5) == RETRY
        got = await frame(resp)
    assert got == (
        b'event: home\ndata: {"at":"2026-06-01T10:00:01Z","active":[],"recent":[],"waiting":[{"object":"questions",'
        b'"id":"batch_1","run_id":"' + RUN.encode() + b'","gate_kind":null,"title":"first ZQX-M7-SENTINEL","step_id":null,'
        b'"opened_at":"2026-06-01T10:00:00Z","deadline_at":null}],"spend":{"today_usd":1.5,"cap_usd":null,"warn":false},'
        b'"health":[{"name":"api","state":"up","age_s":0.5,"detail":""}]}\n\n')
    assert got == home.wire(1) and got.count(b"\n") == 3 and b"id:" not in got
    assert HomeView.model_validate_json(got.split(b"\ndata: ")[1]) == home.view(1)
    assert home.builds == 1                                                # the first frame is the first build: at once


async def test_the_home_stream_sends_a_frame_only_when_homeview_changed_and_a_change_of_at_alone_sends_nothing(api, home, clock):
    async with api.http.get(HOME, headers=api.auth) as resp:
        assert await frames(resp, 2) == [RETRY, home.wire(1)]
        await home.note()
        clock.advance(3)                                                   # 3 s: the notification's recompute
        await until(lambda: home.builds == 2)                              # only `at` differs: nothing is sent
        clock.advance(12)
        assert await frame(resp) == HB                                     # 15 s of silence since the first frame
        home.title = "second"
        clock.advance(2)                                                   # 17 s: 14 s after the last build
        await asyncio.sleep(0.05)
        assert home.builds == 2
        clock.advance(1)                                                   # 18 s: every 15 s, with no notification
        assert await frame(resp) == home.wire(3)
        home.title = "first " + SENTINEL                                   # back to the first view: a change again
        await home.note()
        clock.advance(1)
        assert await frame(resp) == home.wire(4)
        assert home.builds == 4 and opened(api) == 1


async def test_notifications_are_debounced_1_s_into_one_recompute(api, home, clock):
    async with api.http.get(HOME, headers=api.auth) as resp:
        assert await frames(resp, 2) == [RETRY, home.wire(1)]
        home.title = "second"
        await home.note(3)
        clock.advance(0.75)
        await asyncio.sleep(0.05)
        assert home.builds == 1                                            # not at once, and not once per notification
        await home.note()                                                  # inside the window: it does not start another
        clock.advance(0.25)                                                # 1 s after the first notification
        assert await frame(resp) == home.wire(2)
        clock.advance(1)
        await asyncio.sleep(0.05)
        assert home.builds == 2                                            # four notifications, one recompute
        home.title = "third"
        await home.note()
        clock.advance(1)
        assert await frame(resp) == home.wire(3)


async def test_the_home_streams_own_15_s_check_ends_a_busy_stream_of_a_revoked_session(api, db, home, clock):
    home.changing = True
    async with api.http.get(HOME, headers=api.auth) as resp:
        body = b"".join(await frames(resp, 2))
        for build in (2, 3):                                               # a new Home every 5 s: the stream is never idle
            await home.note()
            clock.advance(5)
            assert await frame(resp) == home.wire(build)
            body += home.wire(build)
        db.logout()
        await home.note()
        clock.advance(5)                                                   # 15 s after the start, a new Home on its way
        assert await rest(resp) == b""                                     # ended, cleanly; the check came first
    assert HB not in body and body.endswith(b"\n\n")
    await until(lambda: opened(api) == 0 and home.listening == 0)
    built = home.builds
    async with api.http.get(HOME, headers=api.auth) as again:
        await refusal(again, 401, "expired")                               # the reconnect
    assert home.builds == built                                            # refused before any build


async def test_a_local_sessions_streams_follow_section_2_5s_rule_too(db, clock, watch, home, monkeypatch):
    """C7-3: a local session's token opens a stream only on a local request; its streams get the same 15 s check."""
    asked: list[bool] = []
    real = sse.auth.session_owner

    async def spy(deps, token_sha256, *, local_request):
        asked.append(local_request)
        return await real(deps, token_sha256, local_request=local_request)

    monkeypatch.setattr(sse.auth, "session_owner", spy)
    async with serving(make_deps(db)) as api:
        auth = await sign_in(api.http, watch, local=True)
        assert [s["local"] for s in db.sessions.values()] == [True]
        for route in (STREAM, HOME):
            async with api.http.get(route, headers=auth | {"Cf-Ray": "8f1"}) as resp:      # through the tunnel: not local
                await refusal(resp, 401, "expired")
        assert home.builds == 0 and db.follows == [] and opened(api) == 0
        async with api.http.get(STREAM, headers=auth | {"Last-Event-ID": "45"}) as run, \
                api.http.get(HOME, headers=auth) as state:
            assert await frame(run) == RETRY and await frames(state, 2) == [RETRY, home.wire(1)]
            asked.clear()                                                  # the middleware's own checks
            clock.advance(15)
            assert await frame(run) == HB and await frame(state) == HB     # a live local session passes its check
            assert asked == [True, True]                                   # with the opening request's answer: local
            db.logout()
            clock.advance(15)
            assert await rest(run) == b"" and await rest(state) == b""
        await until(lambda: opened(api) == 0 and home.listening == 0 and db.followers == 0)
        for route in (STREAM, HOME):
            async with api.http.get(route, headers=auth) as resp:
                await refusal(resp, 401, "expired")


async def test_the_home_stream_takes_a_place_under_the_same_cap(api, db, home):
    streams = [await api.http.get(STREAM, headers=api.auth | {"Last-Event-ID": "45"}) for _ in range(7)]
    streams.append(await api.http.get(HOME, headers=api.auth))
    assert [s.status for s in streams] == [200] * 8
    for stream in streams:
        assert await frame(stream) == RETRY
    assert opened(api) == 8 and home.listening == 1
    for route in (HOME, STREAM):                                           # the ninth of either kind
        async with api.http.get(route, headers=api.auth) as ninth:
            assert "stream" in await refusal(ninth, 429, "busy")
    assert api.deps.counters["streams_refused"] == 2 and opened(api) == 8 and home.listening == 1
    for stream in streams:
        stream.close()


async def test_the_home_streams_body_ends_30_min_after_the_open_with_heartbeats_in_its_silence(api, home, clock):
    async with api.http.get(HOME, headers=api.auth) as resp:
        assert await frames(resp, 2) == [RETRY, home.wire(1)]
        for _ in range(119):                                               # 15 s steps to 29 min 45 s; Home never changes
            clock.advance(15)
            assert await frame(resp) == HB
        assert opened(api) == 1
        clock.advance(15)
        assert await rest(resp) == b""                                     # 30 min: a clean end at a frame boundary
    await until(lambda: opened(api) == 0 and home.listening == 0)          # its listener is closed with it
    async with api.http.get(HOME, headers=api.auth) as resp:
        assert resp.status == 200 and await frame(resp) == RETRY           # the reconnect is a new stream, not a failure


async def test_a_builder_that_raises_cuts_the_home_stream_never_with_an_empty_home(api, home, clock, caplog):
    async with api.http.get(HOME, headers=api.auth) as resp:
        assert await frames(resp, 2) == [RETRY, home.wire(1)]
        home.fail = RuntimeError(f"boom {SENTINEL}")
        await home.note()
        clock.advance(1)
        await cut(resp)                                                    # nothing after the last whole frame: no empty Home
    await until(lambda: opened(api) == 0 and home.listening == 0)
    lines = errors_logged(caplog)
    assert len(lines) == 1 and "RuntimeError" in lines[0] and "/api/stream" in lines[0] and "boom" not in lines[0]
    home.slow = sse.START_S * 3                                            # however long the first build takes to fail
    async with api.http.get(HOME, headers=api.auth) as again:              # the reconnect: the failure's own answer,
        assert await refusal(again, 500, "internal") == "internal error"   # before any body, and no place taken
    assert opened(api) == 0 and home.listening == 0 and home.builds == 3
    home.fail, home.deaf = None, OSError(f"refused {SENTINEL}")           # and a listener that cannot start: the same
    async with api.http.get(HOME, headers=api.auth) as again:
        assert await refusal(again, 500, "internal") == "internal error"
    assert opened(api) == 0 and home.listening == 0 and home.builds == 3 and "OSError" in errors_logged(caplog)[2]
    home.deaf = None
    async with api.http.get(HOME, headers=api.auth) as again:              # the failure over: a stream again
        assert again.status == 200 and await frames(again, 2) == [RETRY, home.wire(4)]
    assert all("boom" not in line and "refused" not in line for line in errors_logged(caplog))
    assert len(errors_logged(caplog)) == 3


async def test_a_listener_that_fails_ends_the_home_stream_and_is_logged_by_its_type(api, home, caplog):
    async with api.http.get(HOME, headers=api.auth) as resp:
        assert await frames(resp, 2) == [RETRY, home.wire(1)]
        home._queue.put_nowait("fail")
        await cut(resp)                                                    # never a stream that silently stopped following
    await until(lambda: opened(api) == 0 and home.listening == 0)
    lines = errors_logged(caplog)
    assert len(lines) == 1 and "OSError" in lines[0] and "went" not in lines[0] and home.builds == 1


async def test_w0gs_stub_builder_is_an_explicit_500_on_this_base_never_an_empty_home(api, caplog, monkeypatch):
    monkeypatch.setattr(sse, "notifications", Home().notifications)        # the listener listens before the first build
    assert core.home_view.__module__ == "ds_agents.api.routes.core"       # not replaced: W0g's stub, or M7-2a's builder
    try:
        await core.home_view(None, api.deps)                               # type: ignore[arg-type]
    except NotImplementedError:
        pass
    except Exception:  # noqa: BLE001 - M7-2a's builder is merged: it needs a real connection, and this test has nothing to say
        pytest.skip("home_view is implemented on this base")
    async with api.http.get(HOME, headers=api.auth) as resp:
        await refusal(resp, 500, "internal")
    assert opened(api) == 0 and "NotImplementedError" in errors_logged(caplog)[0]


async def test_a_stop_ends_the_home_stream_and_closes_its_listener(api, home):
    async with api.http.get(HOME, headers=api.auth) as resp:
        assert await frames(resp, 2) == [RETRY, home.wire(1)]
        await until(lambda: home.listening == 1)
        await asyncio.wait_for(api.stop(), server.STOP_GRACE_S * 0.75)
        assert await rest(resp) == b""
    assert opened(api) == 0 and home.listening == 0


# --- pg red-team: a session that ends, a project that tightens (sections 2.5, 4; S2-10) -----------------------------------------

LOGOUT_LOCK = "SELECT pg_advisory_xact_lock(hashtextextended('dsa:sessions', 0))"         # section 2.5 (FC-7)
LOGOUT_LIVE = ("UPDATE core.sessions SET revoked = true, revoked_at = greatest(now(), to_timestamp(%(date)s)) "
               "WHERE user_id = %(owner)s AND NOT revoked AND expires_at > now()")       # `/logout`'s first UPDATE
STREAM_CONNECTIONS = ("SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND application_name = ANY(%s)")


def logout(pg_dsn: str) -> None:
    """`/logout`'s transaction as the gateway's role: the sessions lock, then its first UPDATE, which finds the session."""
    with psycopg.connect(pg_dsn) as conn:
        conn.execute("SET ROLE dsa_gateway")
        conn.execute(LOGOUT_LOCK)
        (date,) = conn.execute("SELECT extract(epoch FROM now())::float8").fetchone()
        assert conn.execute(LOGOUT_LIVE, {"date": date, "owner": support.OWNER_ID}).rowcount == 1


def expire(pg_dsn: str) -> None:
    """`expires_at` passes: from this statement's commit on, `expires_at > now()` is false; the row is not revoked."""
    with psycopg.connect(pg_dsn) as conn:
        assert conn.execute("UPDATE core.sessions SET expires_at = now() WHERE NOT revoked").rowcount == 1


def sql(pg_dsn: str, statement: str, params: tuple = ()) -> Any:
    with psycopg.connect(pg_dsn, autocommit=True) as conn:
        return conn.execute(statement, params).fetchone()


@pytest.fixture
def heard(monkeypatch) -> list[int]:
    """The real `sse.notifications`, with a record of each hint it gave (the first: it is listening)."""
    real, hints = sse.notifications, []

    async def notifications(conninfo: str) -> AsyncIterator[None]:
        async with contextlib.aclosing(real(conninfo)) as inner:
            async for _ in inner:
                hints.append(1)
                yield None

    monkeypatch.setattr(sse, "notifications", notifications)
    return hints


async def taken(heard: list, count: int) -> None:
    """The home stream has taken its `count`-th hint (so its debounce runs from the fake clock's now)."""
    await until(lambda: len(heard) >= count)
    await asyncio.sleep(0.05)
    assert len(heard) == count


async def session_ends_streams(pg_dsn: str, watch: list, clock: FakeClock, builder: Home, heard: list, end: Callable[[str], None],
                               *, busy: bool, local: bool) -> None:
    """A run stream and the home stream of one session; `end` ends the session in the database; 15 s later (5 s when
    `busy`: the check's timer runs from the stream's start) each body has ended, each reconnect is 401 `expired` and
    `streams_open` is 0. `busy`: the run gets an event every 5 s, so neither stream is ever idle (S2-10)."""
    builder.changing = busy
    seed(pg_dsn)
    append(pg_dsn, "run.planned", {"digest": HEX_PLAN})
    async with pg_deps(pg_dsn) as deps, serving(deps) as api:
        auth = await sign_in(api.http, watch, db_epoch(pg_dsn), local=local)
        assert sql(pg_dsn, "SELECT local, revoked, expires_at > now() FROM core.sessions") == (local, False, True)
        async with api.http.get(STREAM, headers=auth | {"Last-Event-ID": "1"}) as run, api.http.get(HOME, headers=auth) as state:
            assert await frame(run) == RETRY and await frames(state, 2) == [RETRY, builder.wire(1)]
            assert deps.counters["streams_open"] == 2
            await taken(heard, 1)                                          # the home stream listens
            bodies = [b"", b""]
            if busy:
                for step in (2, 3):
                    assert append(pg_dsn, "step.progress", {"n": step}) == step
                    bodies[0] += await frame(run)
                    await taken(heard, step)
                    clock.advance(5)
                    bodies[1] += await frame(state)
                assert bodies[1] == builder.wire(2) + builder.wire(3) and bodies[0].count(b"\nevent: step.progress\n") == 2
                end(pg_dsn)                                                # 10 s after the start
                append(pg_dsn, "step.progress", {"n": 4})
                bodies[0] += await frame(run)                              # not yet checked: the stream still serves
                await taken(heard, 4)
                clock.advance(5)                                           # the check, 5 s after the session ended
            else:
                clock.advance(15)
                assert await frame(run) == HB and await frame(state) == HB     # a live session passes its check
                end(pg_dsn)
                clock.advance(14)
                await asyncio.sleep(0.2)
                assert deps.counters["streams_open"] == 2                  # nothing before the timer
                clock.advance(1)                                           # 15 s after the session ended
            bodies[0] += await rest(run)                                   # each body has ended, cleanly
            bodies[1] += await rest(state)
        # after the session ended: no heartbeat, and nothing but whole frames (none at all on the quiet streams)
        assert all(HB not in body and body[-2:] == (b"\n\n" if busy else b"") for body in bodies)
        await until(lambda: deps.counters["streams_open"] == 0)
        for route in (STREAM, HOME):
            async with api.http.get(route, headers=auth) as again:
                await refusal(again, 401, "expired")                       # each reconnect
        assert deps.counters["streams_open"] == 0 and "streams_refused" not in deps.counters
        names = [listen.APPLICATION_NAME, sse.HOME_APPLICATION_NAME]       # the streams' dedicated connections are closed
        await until(lambda: sql(pg_dsn, STREAM_CONNECTIONS, (names,)) == (0,))
        assert sql(pg_dsn, "SELECT count(*) FROM core.sessions") == (1,)    # the api wrote nothing (M7-D26)


@pytest.mark.pg
@pytest.mark.parametrize(("busy", "local"), [(False, False), (True, False), (False, True)])
async def test_revoked_session_ends_streams(pg_dsn, watch, clock, builder, heard, busy, local):
    await session_ends_streams(pg_dsn, watch, clock, builder, heard, logout, busy=busy, local=local)
    assert sql(pg_dsn, "SELECT revoked, revoked_at IS NOT NULL FROM core.sessions") == (True, True)


@pytest.mark.pg
@pytest.mark.parametrize(("busy", "local"), [(False, False), (True, False), (False, True)])
async def test_expired_session_ends_streams(pg_dsn, watch, clock, builder, heard, busy, local):
    await session_ends_streams(pg_dsn, watch, clock, builder, heard, expire, busy=busy, local=local)
    assert sql(pg_dsn, "SELECT revoked, expires_at <= now() FROM core.sessions") == (False, True)


@pytest.mark.pg
async def test_pg_a_project_tightened_to_local_only_mid_stream_gives_withheld_frames_after_the_next_check(pg_dsn, watch, clock):
    seed(pg_dsn)
    append(pg_dsn, "run.planned", {"digest": HEX_PLAN, "note": SENTINEL})
    async with pg_deps(pg_dsn) as deps, serving(deps) as api:
        auth = await sign_in(api.http, watch, db_epoch(pg_dsn))
        async with api.http.get(STREAM, headers=auth) as resp:
            before = b"".join(await frames(resp, 2)).decode()
            assert SENTINEL in before and HEX_PLAN in before and '"withheld":[]' in before       # cloud_ok: nothing withheld
            assert sql(pg_dsn, "UPDATE core.projects SET data_policy = 'local_only' WHERE id = 'demo' RETURNING id") == ("demo",)
            assert sql(pg_dsn, "SELECT data_policy FROM core.runs") == ("cloud_ok",)             # the run's copy stays weaker
            clock.advance(15)
            assert await frame(resp) == HB                                 # the check: the effective policy is read again
            append(pg_dsn, "gate.opened", {"gate_id": "gate_x", "payload_sha256": HEX_GATE})
            append(pg_dsn, "step.completed", {"outputs": [{"name": "t", "sha256": HEX_OUT}]})
            append(pg_dsn, "check.fail", {"check_id": "srm", "detail": f"raw {SENTINEL}"})
            later = await frames(resp, 3)
            clock.advance(15)
            later.append(await frame(resp))
        text = b"".join(later).decode()
        assert SENTINEL not in text and HEX64.search(text) is None         # section 14.1's sentinel and hash rules
        views = [parsed(got)[2] for got in later[:3]]
        assert [(v["seq"], v["kind"]) for v in views] == [(2, "gate.opened"), (3, "step.completed"), (4, "check.fail")]
        assert all((v["summary"], v["data"], v["withheld"]) == ("", {}, ["summary", "data"]) for v in views)
        assert later[3] == HB
        async with api.http.get(EVENTS, headers=auth) as resp:             # the page agrees: the first event is withheld now
            page_text = await resp.text()
        assert SENTINEL not in page_text and HEX64.search(page_text) is None and json.loads(page_text)["last_seq"] == 4
        await api.stop()                                                   # the fake clock stands still: no `GONE_S` look
        assert deps.counters["streams_open"] == 0


@pytest.mark.pg
async def test_pg_the_home_stream_recomputes_after_a_run_events_or_a_gates_notification_and_no_other(pg_dsn, watch, clock,
                                                                                                    builder, heard):
    seed(pg_dsn)
    async with pg_deps(pg_dsn) as deps, serving(deps) as api:
        auth = await sign_in(api.http, watch, db_epoch(pg_dsn))
        async with api.http.get(HOME, headers=auth) as resp:
            assert await frames(resp, 2) == [RETRY, builder.wire(1)]
            await taken(heard, 1)                                          # it listened before the first build
            clock.advance(1)
            await asyncio.sleep(0.2)
            assert builder.builds == 1                                     # so that hint starts no other
            builder.title = "second"
            append(pg_dsn, "run.planned", {})                              # `core.append_event` notifies `run_events`
            await taken(heard, 2)
            clock.advance(1)
            assert await frame(resp) == builder.wire(2)
            builder.title = "third"
            sql(pg_dsn, "SELECT pg_notify('gates', 'gate_x')")             # the channel of 0003_triggers.sql's gate trigger
            await taken(heard, 3)
            clock.advance(1)
            assert await frame(resp) == builder.wire(3)
            sql(pg_dsn, "SELECT pg_notify('commands', '1'), pg_notify('outbox', 'x:1')")
            await asyncio.sleep(0.3)
            assert len(heard) == 3 and builder.builds == 3                 # no other channel; 3 s on the clock: not the 15 s read
            assert sql(pg_dsn, STREAM_CONNECTIONS, ([sse.HOME_APPLICATION_NAME],)) == (1,)
        await api.stop()
        assert deps.counters["streams_open"] == 0
        await until(lambda: sql(pg_dsn, STREAM_CONNECTIONS, ([sse.HOME_APPLICATION_NAME],)) == (0,))
        assert sql(pg_dsn, "SELECT count(*) FROM core.events") == (1,)     # the api appended none (M7-D26)


# --- the final rechecks: bounded clean end, a vanished run, an unreachable source, the cut's two halves ----------------------


def spy_transport(monkeypatch) -> list[str]:
    """Which of `abort` and `close` each stream's transport is given, in order (told apart at `prepare`)."""
    calls: list[str] = []
    real = web.StreamResponse.prepare

    async def prepare(self: web.StreamResponse, request: web.BaseRequest) -> Any:
        out = await real(self, request)
        for name in ("abort", "close"):
            original = getattr(request.transport, name)
            setattr(request.transport, name, lambda *a, _n=name, _o=original: (calls.append(_n), _o(*a))[1])
        return out
    monkeypatch.setattr(web.StreamResponse, "prepare", prepare)
    return calls


async def test_a_clean_end_to_a_reader_that_stalls_is_bounded_and_aborts_the_transport(api, db, clock, monkeypatch, caplog):
    monkeypatch.setattr(sse, "WRITE_S", 0.3)
    calls, real, hung = spy_transport(monkeypatch), web.StreamResponse.write_eof, []

    async def write_eof(self: web.StreamResponse, *args: Any) -> Any:
        if hung:
            return await real(self, *args)
        hung.append(1)
        await asyncio.sleep(3600)                                          # a reader that never lets the end through

    monkeypatch.setattr(web.StreamResponse, "write_eof", write_eof)
    async with api.http.get(STREAM, headers=api.auth | {"Last-Event-ID": "45"}) as resp:
        assert await frame(resp) == RETRY
        db.logout()
        clock.advance(15)                                                  # the check ends the body: a clean end is due
        await cut(resp)                                                    # not a clean end, and within WRITE_S
    await until(lambda: opened(api) == 0 and db.followers == 0)
    assert calls[:1] == ["abort"] and errors_logged(caplog) == []


async def test_a_run_that_vanishes_ends_the_body_cleanly_and_the_reconnect_is_404(api, db, clock, caplog):
    async with api.http.get(STREAM, headers=api.auth | {"Last-Event-ID": "45"}) as resp:
        assert await frame(resp) == RETRY
        del db.runs[RUN]
        clock.advance(15)
        assert await rest(resp) == b""                                     # the check finds no run: a clean end
    await until(lambda: opened(api) == 0 and db.followers == 0)
    assert errors_logged(caplog) == []
    async with api.http.get(STREAM, headers=api.auth) as again:
        await refusal(again, 404, "not_found")


async def test_a_write_that_raises_connection_reset_cuts_with_abort_and_is_no_error(api, db, monkeypatch, caplog):
    calls = spy_transport(monkeypatch)

    async def write(self: web.StreamResponse, data: bytes) -> None:
        raise ConnectionResetError

    monkeypatch.setattr(web.StreamResponse, "write", write)
    reader, writer = await asyncio.open_connection("127.0.0.1", api.port)
    try:
        writer.write(f"GET {STREAM} HTTP/1.1\r\nHost: 127.0.0.1\r\nAuthorization: {api.auth['Authorization']}\r\n\r\n".encode())
        await until(lambda: "abort" in calls)
        await until(lambda: opened(api) == 0 and db.followers == 0)
    finally:
        writer.close()
    assert calls[0] == "abort" and errors_logged(caplog) == []


@pytest.mark.pg
async def test_pg_a_source_whose_database_cannot_be_reached_is_503_unavailable_before_any_body(pg_dsn, watch):
    seed(pg_dsn)
    async with pg_deps(pg_dsn) as good:
        deps = dataclasses.replace(good, conninfo=psycopg.conninfo.make_conninfo(good.conninfo, dbname="no_such_database_m73"))
        async with serving(deps) as api:
            auth = await sign_in(api.http, watch, db_epoch(pg_dsn))
            async with api.http.get(STREAM, headers=auth) as resp:
                await refusal(resp, 503, "unavailable")
            assert deps.counters.get("streams_open", 0) == 0
