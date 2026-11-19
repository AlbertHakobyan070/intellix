"""The studio's api (docs/contracts/M7.md sections 2.5, 3.2, 5.1, 5.2 and 9.1 to 9.3; M7-D21; FC-6, R3-4; SEC-1, SEC-2;
M7-9's acceptance, section 13): the setup hook, `GET /api/studio` (the snapshot and the poll), the studio stream and the
run timeline.

The route tests run over fakes: `Db` (`support.FakeDb` with one session, plus the run rows and `api.policy`'s two reads)
and `FakeService` in the place of `api.studio.StudioService`, so the hook runs as `serve` runs it. The stream tests run the
app as `server.serve` runs it (`build_app`, `setup_modules`, `server.runner`) with a fake clock in place of `sse.clock`, as
tests/api/test_sse.py does. The `pg` tests build the app as `server.serve` does as `dsa_api` on a clone, with the real
`StudioService` over M7-8's recorded scenarios (`tests/studio/scenarios.py`), which a second, admin connection writes. Every
test runs with the log at DEBUG; the autouse `watch` fixture fails it when a record holds a key, the token, the sentinel, a
run id, a cursor or a query value (section 1.4).

The fixtures of these tests live here: `tests/api/support.py` and `tests/studio/scenarios.py` are only imported."""
from __future__ import annotations

import asyncio
import contextlib
import functools
import json
import logging
import re
from collections import deque
from collections.abc import AsyncIterator, Callable, Iterator
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any

import aiohttp
import psycopg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from multidict import CIMultiDict
from psycopg.types.json import Jsonb

from ds_agents.api import DEPS, policy, server, sse, studio
from ds_agents.db.pool import connect
from ds_agents.events.append import append_event
from ds_agents.events.listen import EventRow, read_events
from ds_agents.studio import projector as p
from ds_agents.studio import service as svc
from ds_agents.studio.models import (
    Activity,
    AgentPresence,
    StudioDelta,
    StudioPoll,
    StudioScope,
    StudioSnapshot,
    StudioTimeline,
)
from tests.api import support
from tests.api.support import NOW, OWNER_ID, FakeDb, make_deps, pg_deps, sha
from tests.studio import scenarios as sc

SENTINEL = "ZQX-M7-SENTINEL"                                       # section 14.1's sentinel
TOKEN = "studio-api-token-sentinel".ljust(43, "x")
BEARER = {"Authorization": f"Bearer {TOKEN}"}
ALL = StudioScope()
UNKNOWN_RUN = "run_" + "0" * 25 + "9"                              # well-formed, held by nothing
NEW_CLOUD, NEW_LOCAL = "run_" + "0" * 25 + "7", "run_" + "0" * 25 + "8"     # runs that enter a scope (cloud_ok, local_only)
STUDIO = "/api/studio"
BANNERS = (svc.STALE, svc.UNREADABLE)
CURSOR = "cafe0001.7"
NOT_RUNNING = "the studio service is not running"


def timeline(run: str) -> str:
    return f"/api/runs/{run}/studio/timeline"


@pytest.fixture(autouse=True)
def watch(caplog) -> Iterator[list[str]]:
    """Every record at DEBUG; at the end none holds a key, the token, the sentinel, a run id or a value a test appended (a
    cursor, a query value)."""
    caplog.set_level(logging.DEBUG)
    values = [TOKEN, SENTINEL, sc.RUN_A, sc.RUN_B, UNKNOWN_RUN, NEW_CLOUD, NEW_LOCAL, CURSOR]
    yield values
    assert support.leaks(caplog, values) == []


async def get(http: TestClient, path: str, params: Any = None) -> tuple[int, Any]:
    response = await http.get(path, params=params, headers=BEARER)
    return response.status, await response.json()


def refused(answer: tuple[int, Any], status: int, code: str) -> str:
    """Section 2.6's envelope with that status and code; its message."""
    got, body = answer
    assert (got, set(body), body["error"]["code"]) == (status, {"error"}, code), body
    return body["error"]["message"]


# --- the fakes -----------------------------------------------------------------------------------------------------------


class _Rows:
    def __init__(self, rows: list[tuple]) -> None:
        self._rows = rows

    async def fetchone(self) -> tuple | None:
        return self._rows[0] if self._rows else None

    async def fetchall(self) -> list[tuple]:
        return list(self._rows)


class _Conn:
    """`api.studio`'s statements and `api.policy`'s two reads over `Db`'s rows; any other statement goes to `FakeDb` (api.auth's
    five), which fails the request on one it does not own."""

    def __init__(self, inner: Any, db: Db) -> None:
        self._inner, self._db = inner, db

    def transaction(self) -> Any:
        return self._inner.transaction()

    @contextlib.asynccontextmanager
    async def cursor(self, **_: Any) -> AsyncIterator[_Conn]:
        yield self

    async def execute(self, sql: str, params: Any = ()) -> Any:
        db = self._db
        if sql not in (studio.SQL_SNAPSHOT, studio.SQL_PROJECTS, studio.SQL_RUN, policy._PROJECT, policy._RUN, sse.SQL_RUN):
            return await self._inner.execute(sql, params)
        db.asked.append(sql)
        if sql == sse.SQL_RUN:                                                         # the run stream's lookup (the cap test)
            row = db.runs.get(params[0])
            return _Rows([] if row is None else [(row[0], 0)])
        if sql == studio.SQL_PROJECTS:
            return _Rows([(run, db.runs[run][0]) for run in params[0] if run in db.runs])
        if sql == studio.SQL_RUN:
            row = db.runs.get(params[0])
            return _Rows([] if row is None else [(row[0], 0, NOW)])
        if sql == policy._PROJECT:
            return _Rows([(db.projects[params[0]],)] if params[0] in db.projects else [])
        if sql == policy._RUN:
            row = db.runs.get(params[0])
            return _Rows([(row[1],)] if row is not None and row[0] == params[1] else [])
        return _Rows([])


class Db(FakeDb):
    """`FakeDb` with the session of TOKEN, each project's policy and each run's (project, its own policy)."""

    def __init__(self) -> None:
        super().__init__()
        self.projects = {"demo-proj": "cloud_ok", "other-proj": "cloud_ok", "third-proj": "local_only"}
        self.runs = {sc.RUN_A: ("demo-proj", "cloud_ok"), sc.RUN_B: ("other-proj", "cloud_ok"),
                     NEW_CLOUD: ("demo-proj", "cloud_ok"), NEW_LOCAL: ("third-proj", "cloud_ok")}
        self.asked: list[str] = []                      # api.studio's and api.policy's statements, in order
        self.sessions[sha(TOKEN)] = {"user_id": OWNER_ID, "created_at": NOW, "expires_at": NOW + timedelta(hours=1),
                                     "revoked": False, "revoked_at": None, "local": False}

    @contextlib.asynccontextmanager
    async def connection(self) -> AsyncIterator[_Conn]:
        async with super().connection() as inner:
            yield _Conn(inner, self)


def room() -> StudioSnapshot:
    """Two runs (A of demo-proj, B of other-proj) as M7-8's projector shows them, with a cursor and both banners."""
    s = sc.SCENARIOS["two_concurrent_runs"]
    return p.project(s.events, s.plans, s.events[-1].ts, ALL).model_copy(update={"cursor": CURSOR, "banners": BANNERS})


def entered(snapshot: StudioSnapshot, run: str, note: str) -> StudioSnapshot:
    """`snapshot` once `run` has entered its scope (a chip), the analyst working on it with `note`."""
    chip = snapshot.runs[0].model_copy(update={"run_id": run, "tag": "C"})
    agents = tuple(presence(0, note, run=run).presence if a.agent == "analyst" else a for a in snapshot.agents)
    return snapshot.model_copy(update={"runs": (*snapshot.runs, chip), "agents": agents})


def counted_reads(monkeypatch: Any) -> list[str]:
    """The timeline's reads as an empty run's (no event, no plan); each run whose events are read, in order."""
    reads: list[str] = []

    async def no_events(conn: Any, run_id: str, **_: Any) -> list[EventRow]:
        reads.append(run_id)
        return []

    async def no_plans(conn: Any, run_id: str) -> dict:
        return {}

    monkeypatch.setattr(studio, "read_events", no_events)
    monkeypatch.setattr(studio, "_plans", no_plans)
    return reads


class FakeSubscription:
    """`Subscription`'s surface (studio/service.py:10-13): `.snapshot`, `get()` (the queued deltas first, then it waits; the
    error once it has ended), `close()`."""

    def __init__(self, snapshot: StudioSnapshot | None, missed: tuple[StudioDelta, ...]) -> None:
        self.snapshot, self.closed = snapshot, False
        self._items, self._error, self._wake = deque(missed), None, asyncio.Event()

    def push(self, *deltas: StudioDelta) -> None:
        self._items.extend(deltas)
        self._wake.set()

    def end(self, error: Exception) -> None:
        self._error = error
        self._wake.set()

    async def get(self) -> StudioDelta:
        while True:
            if self._error is not None:
                raise self._error
            if self._items:
                return self._items.popleft()
            self._wake.clear()
            await self._wake.wait()

    def close(self) -> None:
        self.closed = True
        self.end(svc.StudioClosed("the subscription is closed"))


class FakeService:
    """`StudioService`'s surface (studio/service.py:4-22) over a canned room, recording each call; called with the conninfo
    it stands in for the class. `withhold` and `release` refuse one id as a string, as the real ones do. `subscribe` resumes
    with `missed` when it is set (its subscription's snapshot None), else its subscription starts with the room."""

    def __init__(self) -> None:
        self.snap = room()
        self.missed: tuple[StudioDelta, ...] | None = None
        self.subs: list[FakeSubscription] = []
        self.polled: StudioPoll | None = None
        self.error: Exception | None = None                 # raised by `snapshot` and `poll`
        self.start_error: Exception | None = None
        self.calls: list[tuple] = []
        self.conninfo: str | None = None
        self.started = self.closed = False
        self.healthy = True
        self.counted: dict[str, int] = {}

    def __call__(self, conninfo: str) -> FakeService:
        self.conninfo = conninfo
        return self

    async def start(self) -> None:
        if self.start_error is not None:
            raise self.start_error
        self.started = True

    async def close(self) -> None:
        self.closed = True

    def _asked(self, *call: Any) -> None:
        self.calls.append(call)
        if self.error is not None:
            raise self.error

    def snapshot(self, scope: StudioScope) -> StudioSnapshot:
        self._asked("snapshot", scope)
        return self.snap.model_copy(update={"scope": scope})

    def poll(self, scope: StudioScope, after: str) -> StudioPoll:
        self._asked("poll", scope, after)
        return self.polled or StudioPoll(cursor=self.snap.cursor, snapshot=self.snap.model_copy(update={"scope": scope}),
                                         deltas=())

    def subscribe(self, scope: StudioScope, after: str | None = None) -> FakeSubscription:
        self._asked("subscribe", scope, after)
        resumed = self.missed is not None
        self.subs.append(FakeSubscription(None if resumed else self.snap.model_copy(update={"scope": scope}), self.missed or ()))
        return self.subs[-1]

    def _runs(self, name: str, run_ids: Any) -> None:
        if isinstance(run_ids, str | bytes):                # service.py:173-180: its characters would be read as run ids
            raise TypeError("withhold and release take a collection of run ids")
        self.calls.append((name, frozenset(run_ids)))

    def withhold(self, run_ids: Any) -> None:
        self._runs("withhold", run_ids)

    def release(self, run_ids: Any) -> None:
        self._runs("release", run_ids)

    def counters(self) -> dict[str, int]:
        return dict(self.counted)


@contextlib.asynccontextmanager
async def client(db: Db, service: FakeService | None, monkeypatch: Any) -> AsyncIterator[TestClient]:
    """The app over `db`; with `service`, the studio's hook ran (`service` in the class's place), else only `build_app`."""
    app = support.make_app(make_deps(db, conninfo="dbname=studio-test"))
    if service is not None:
        monkeypatch.setattr(studio, "StudioService", service)
        studio.setup(app)
    served = TestServer(app)
    await served.start_server(access_log=None)
    async with TestClient(served) as http:
        yield http


# --- the setup hook (sections 2.1, 3.1, 9.2; ruling 10) --------------------------------------------------------------------


async def test_setup_starts_one_service_on_the_apis_conninfo_at_the_start_and_closes_it_at_the_cleanup(monkeypatch):
    service = FakeService()
    app = support.make_app(make_deps(Db(), conninfo="dbname=studio-test"))
    monkeypatch.setattr(studio, "StudioService", service)
    studio.setup(app)
    assert service.conninfo is None and studio.SERVICE not in app          # the hook only registers; the start runs it
    served = TestServer(app)
    await served.start_server(access_log=None)
    try:
        assert service.started and not service.closed and app[studio.SERVICE] is service
        assert service.conninfo == "dbname=studio-test"                    # ApiDeps.conninfo: a dedicated connection
    finally:
        await served.close()
    assert service.closed


async def test_a_service_whose_first_fold_fails_fails_the_apis_start_never_a_silently_empty_studio(monkeypatch):
    service = FakeService()
    service.start_error = psycopg.OperationalError("the first fold failed")
    app = support.make_app(make_deps(Db()))
    monkeypatch.setattr(studio, "StudioService", service)
    studio.setup(app)
    with pytest.raises(psycopg.OperationalError):
        await TestServer(app).start_server(access_log=None)
    assert studio.SERVICE not in app and service.closed


@pytest.mark.parametrize("path", [STUDIO, f"{STUDIO}?after={CURSOR}", timeline(sc.RUN_A)])
async def test_an_app_built_without_the_hook_answers_every_studio_route_503(path, monkeypatch):
    db = Db()
    async with client(db, None, monkeypatch) as http:
        assert refused(await get(http, path), 503, "unavailable") == NOT_RUNNING
    assert db.asked == []


@pytest.mark.parametrize("error", [svc.StudioNotStarted("not yet"), svc.StudioClosed("closed")], ids=["not_started", "closed"])
@pytest.mark.parametrize("query", [{}, {"after": CURSOR}], ids=["snapshot", "poll"])
async def test_a_service_that_is_not_started_or_is_closed_is_503_never_500(error, query, monkeypatch, caplog):
    service = FakeService()
    service.error = error
    async with client(Db(), service, monkeypatch) as http:
        assert refused(await get(http, STUDIO, query), 503, "unavailable") == NOT_RUNNING
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


@pytest.mark.parametrize("path", [STUDIO, f"{STUDIO}?after={CURSOR}&poll=ios", "/api/studio/stream", timeline(sc.RUN_A)])
@pytest.mark.parametrize("auth", [None, "tma query_id=x&hash=y", "Bearer " + "n" * 43, "bearer " + TOKEN],
                         ids=["none", "tma", "unknown", "lowercase"])
async def test_every_studio_route_needs_the_bearer_before_the_service_or_the_db_is_asked(path, auth, monkeypatch):
    db, service = Db(), FakeService()
    async with client(db, service, monkeypatch) as http:
        response = await http.get(path, headers={} if auth is None else {"Authorization": auth})
        refused((response.status, await response.json()), 401, "expired")                # section 2.5
        assert "live_polling:ios" not in http.app[DEPS].counters
    assert service.calls == [] and db.asked == []


# --- GET /api/studio: the snapshot and the poll (section 9.3) --------------------------------------------------------------


async def test_the_snapshot_is_the_services_for_the_scope_with_its_cursor_and_both_banners_unchanged(monkeypatch):
    service = FakeService()
    async with client(Db(), service, monkeypatch) as http:
        status, body = await get(http, STUDIO)
    got = StudioSnapshot.model_validate(body)
    assert status == 200 and got == service.snap.model_copy(update={"scope": ALL})
    assert got.cursor == CURSOR and got.banners == BANNERS
    assert service.calls[-1] == ("snapshot", ALL)


async def test_after_answers_the_services_poll_of_that_cursor_and_its_banners_pass_unchanged(monkeypatch):
    service = FakeService()
    banner = StudioDelta(cursor="cafe0001.8", at=service.snap.at, kind="banner", banners=BANNERS)
    service.polled = StudioPoll(cursor="cafe0001.8", snapshot=None, deltas=(banner,))
    async with client(Db(), service, monkeypatch) as http:
        status, body = await get(http, STUDIO, {"after": CURSOR})
        assert status == 200 and StudioPoll.model_validate(body) == service.polled
        assert service.calls[-1] == ("poll", ALL, CURSOR)
        service.polled = StudioPoll(cursor=CURSOR, snapshot=service.snap, deltas=())     # a cursor it cannot resume
        status, body = await get(http, STUDIO, {"after": "x"})
    got = StudioPoll.model_validate(body)
    assert status == 200 and got == service.polled and got.snapshot.banners == BANNERS
    assert service.calls[-1] == ("poll", ALL, "x")                                       # the service judges the cursor


@pytest.mark.parametrize(("query", "scope"), [
    ({"run": sc.RUN_B}, StudioScope(run_id=sc.RUN_B)),
    ({"project": "demo-proj"}, StudioScope(project="demo-proj")),
    ({"run": sc.RUN_A, "project": "demo-proj"}, StudioScope(run_id=sc.RUN_A, project="demo-proj")),
    ({"run": "", "project": "", "after": "", "poll": ""}, ALL)], ids=["run", "project", "both", "empty"])
async def test_run_and_project_make_the_scope_of_the_snapshot_and_the_poll_and_an_empty_value_is_no_value(query, scope,
                                                                                                          monkeypatch):
    service = FakeService()
    async with client(Db(), service, monkeypatch) as http:
        status, body = await get(http, STUDIO, query)
        assert http.app[DEPS].counters == {} and service.calls[-1] == ("snapshot", scope)
        assert (await get(http, STUDIO, {**query, "after": CURSOR}))[0] == 200
    assert status == 200 and StudioSnapshot.model_validate(body).scope == scope
    assert service.calls[-1] == ("poll", scope, CURSOR)                                 # a scoped poll keeps its scope


@pytest.mark.parametrize(("query", "field", "hidden"), [
    ({"run": "run_zqx"}, "run", "run_zqx"),
    ({"run": sc.RUN_A.lower()}, "run", sc.RUN_A.lower()),
    ({"project": "Zqx_Proj"}, "project", "Zqx_Proj"),
    ({"project": "-zqx"}, "project", "-zqx"),
    ({"poll": "zqx"}, "poll", "zqx"),
    ({"poll": "IOS"}, "poll", "IOS"),
    ([("poll", "ios"), ("poll", "ios")], "poll", None),
    ([("run", sc.RUN_A), ("run", sc.RUN_A)], "run", None),
    ([("after", "zqx1"), ("after", "zqx2")], "after", "zqx"),
    ({"zqx_field": "zqx-value"}, "zqx_field", "zqx-value")])
async def test_a_bad_query_is_400_naming_the_field_never_its_value_and_counts_and_asks_nothing(query, field, hidden, monkeypatch,
                                                                                               watch):
    watch.extend(v for _, v in (query.items() if isinstance(query, dict) else query))
    db, service = Db(), FakeService()
    async with client(db, service, monkeypatch) as http:
        message = refused(await get(http, STUDIO, query), 400, "bad_request")
        assert http.app[DEPS].counters == {}
    assert field in message and (hidden is None or hidden not in message)
    assert service.calls == [] and db.asked == []


@pytest.mark.parametrize("reason", sse.POLL_REASONS)
async def test_poll_adds_1_to_live_polling_with_and_without_after_and_without_poll_counts_nothing(reason, monkeypatch):
    async with client(Db(), FakeService(), monkeypatch) as http:
        counters = http.app[DEPS].counters
        assert (await get(http, STUDIO))[0] == 200 and counters == {}
        assert (await get(http, STUDIO, {"poll": reason}))[0] == 200                     # the first poll: no cursor yet (R3-4)
        assert counters == {f"live_polling:{reason}": 1}
        assert (await get(http, STUDIO, {"poll": reason, "after": CURSOR}))[0] == 200
        assert counters == {f"live_polling:{reason}": 2}
        assert (await get(http, STUDIO, {"after": CURSOR}))[0] == 200
        assert counters == {f"live_polling:{reason}": 2}


# --- section 4: each run's effective policy, read on every request ---------------------------------------------------------


async def test_each_run_the_scope_holds_is_read_through_effective_policy_then_withheld_or_released_by_collections(monkeypatch):
    db, service = Db(), FakeService()
    db.projects["other-proj"] = "local_only"                 # B's project tightened; the run keeps its cloud_ok copy (M7-D14)
    async with client(db, service, monkeypatch) as http:
        assert (await get(http, STUDIO))[0] == 200
        assert service.calls == [("snapshot", ALL), ("withhold", frozenset({sc.RUN_B})), ("release", frozenset({sc.RUN_A})),
                                 ("snapshot", ALL)]           # the answer is rendered after the calls
        assert db.asked == [studio.SQL_PROJECTS, policy._PROJECT, policy._RUN, policy._PROJECT, policy._RUN]
        service.calls.clear()
        assert (await get(http, STUDIO, {"after": CURSOR}))[0] == 200
        assert service.calls == [("snapshot", ALL), ("withhold", frozenset({sc.RUN_B})), ("release", frozenset({sc.RUN_A})),
                                 ("snapshot", ALL), ("poll", ALL, CURSOR)]
        service.calls.clear()
        db.projects["other-proj"] = "redacted"               # notes show under redacted (section 4's studio row)
        assert (await get(http, STUDIO))[0] == 200
        assert service.calls[1:3] == [("withhold", frozenset()), ("release", frozenset({sc.RUN_A, sc.RUN_B}))]


@pytest.mark.parametrize("gone", ["run_row", "project"])
async def test_a_run_whose_policy_cannot_be_read_is_withheld_fail_closed(gone, monkeypatch):
    db, service = Db(), FakeService()
    if gone == "run_row":
        del db.runs[sc.RUN_B]
    else:
        del db.projects["other-proj"]                        # NotBound: counted as local_only (ruling 14)
    async with client(db, service, monkeypatch) as http:
        assert (await get(http, STUDIO))[0] == 200
    assert service.calls[1:3] == [("withhold", frozenset({sc.RUN_B})), ("release", frozenset({sc.RUN_A}))]


async def test_a_run_that_enters_the_scope_while_the_policies_are_read_is_read_before_the_answer(monkeypatch):
    db, service = Db(), FakeService()
    db.projects["other-proj"] = "local_only"
    full = service.snap
    service.snap = full.model_copy(update={"runs": full.runs[:1]})                     # A alone at the first look
    read = policy.effective_policy

    async def reading(conn: Any, **kw: Any) -> str:
        service.snap = full                                                            # B is folded meanwhile
        return await read(conn, **kw)

    monkeypatch.setattr(policy, "effective_policy", reading)
    async with client(db, service, monkeypatch) as http:
        assert (await get(http, STUDIO))[0] == 200
    assert service.calls == [("snapshot", ALL), ("withhold", frozenset()), ("release", frozenset({sc.RUN_A})),
                             ("snapshot", ALL), ("withhold", frozenset({sc.RUN_B})), ("release", frozenset()),
                             ("snapshot", ALL)]


# --- GET /api/runs/{run}/studio/timeline: refusals -------------------------------------------------------------------------


async def test_the_timelines_run_is_checked_before_any_query_and_an_unknown_or_unbound_run_is_404(monkeypatch, watch):
    bad = ("run_zqx", sc.RUN_A.lower(), "run_" + "0" * 27)
    watch.extend(bad)
    db = Db()
    async with client(db, FakeService(), monkeypatch) as http:
        for run in bad:
            refused(await get(http, timeline(run)), 404, "not_found")
        assert db.asked == []
        refused(await get(http, timeline(UNKNOWN_RUN)), 404, "not_found")
        del db.projects["demo-proj"]
        refused(await get(http, timeline(sc.RUN_A)), 404, "not_found")                 # NotBound (ruling 14)


@pytest.mark.parametrize(("query", "field", "hidden"), [
    ({"from": "zqx-yesterday"}, "from", "zqx-yesterday"),
    ({"to": "2026-11-18T09:00:00"}, "to", "2026-11-18"),                              # no time zone
    ({"from": "2026-11-18T09:01:00Z", "to": "2026-11-18T09:00:00Z"}, "from", "09:0"),
    ([("from", "2026-11-18T09:00:00Z"), ("from", "2026-11-18T09:00:00Z")], "from", None),
    ({"at": "2026-11-18T09:00:00Z"}, "at", "2026-11-18")])
async def test_from_and_to_are_aware_iso_times_from_not_after_to_each_given_once(query, field, hidden, monkeypatch, watch):
    watch.extend(v for _, v in (query.items() if isinstance(query, dict) else query))
    db = Db()
    async with client(db, FakeService(), monkeypatch) as http:
        message = refused(await get(http, timeline(sc.RUN_A), query), 400, "bad_request")
    assert field in message and (hidden is None or hidden not in message) and db.asked == []


# --- the timeline's cache (section 9.3: cached by (run, last_seq)) ----------------------------------------------------------


async def test_the_timeline_cache_lets_the_least_recently_asked_go_first(monkeypatch):
    reads = counted_reads(monkeypatch)
    monkeypatch.setattr(studio, "TIMELINE_CACHE", 2)
    async with client(Db(), FakeService(), monkeypatch) as http:
        for run in (sc.RUN_A, sc.RUN_B, sc.RUN_A, NEW_CLOUD, sc.RUN_A):
            assert (await get(http, timeline(run)))[0] == 200
    assert reads == [sc.RUN_A, sc.RUN_B, NEW_CLOUD]                    # A was asked again before C came: B went, A stayed


async def test_a_cached_timeline_pushed_out_while_its_connection_goes_back_is_answered_never_a_500(monkeypatch):
    class SlowDb(Db):
        slow = 0.0                                                    # the next timeline read's connection exit takes this long

        @contextlib.asynccontextmanager
        async def connection(self) -> AsyncIterator[_Conn]:
            seen = len(self.asked)
            async with super().connection() as conn:
                yield conn
            if self.slow and studio.SQL_RUN in self.asked[seen:]:     # the pool's exit (commit, putconn) is an await
                seconds, self.slow = self.slow, 0.0
                await asyncio.sleep(seconds)

    counted_reads(monkeypatch)
    monkeypatch.setattr(studio, "TIMELINE_CACHE", 1)
    db = SlowDb()
    async with client(db, FakeService(), monkeypatch) as http:
        assert (await get(http, timeline(sc.RUN_A)))[0] == 200                         # A is cached
        db.slow = 0.3
        hit = asyncio.ensure_future(get(http, timeline(sc.RUN_A)))                     # a hit, slow to give its connection back
        await asyncio.sleep(0.05)
        assert (await get(http, timeline(sc.RUN_B)))[0] == 200                         # B pushes A out meanwhile
        status, body = await hit
    assert status == 200, body


# --- GET /api/studio/stream: the machinery of section 5.1, the frames of section 9.3 -----------------------------------------

STREAM = "/api/studio/stream"
RUN_STREAM = f"/api/runs/{sc.RUN_A}/stream"
RETRY, HB = b"retry: 2000\n\n", b": hb\n\n"


class FakeClock:
    """`sse.clock`'s surface over a time the test moves (tests/api/test_sse.py's): `wait` returns when a future is done or the
    time has come."""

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
        await asyncio.sleep(0)
        until = self.t + seconds
        while self.t < until and not any(f.done() for f in futures):
            moved = asyncio.ensure_future(self._moved.wait())
            try:
                await asyncio.wait({*futures, moved}, return_when=asyncio.FIRST_COMPLETED)
            finally:
                moved.cancel()


@pytest.fixture
def clock(monkeypatch) -> FakeClock:
    made = FakeClock()
    monkeypatch.setattr(sse, "clock", made)
    return made


@contextlib.asynccontextmanager
async def serving(deps: Any) -> AsyncIterator[SimpleNamespace]:
    """The api as `server.serve` runs it (`build_app`, each module's hook, `server.runner`: a client that goes away is not a
    cancelled handler) on a loopback port; its client sends the Bearer of TOKEN."""
    app = server.build_app(deps)
    server.setup_modules(app)
    running = server.runner(app)
    await running.setup()
    try:
        await web.TCPSite(running, "127.0.0.1", 0).start()
        async with aiohttp.ClientSession(f"http://127.0.0.1:{running.addresses[0][1]}", headers=BEARER) as http:
            yield SimpleNamespace(http=http, app=app, deps=deps)
    finally:
        await running.cleanup()


@contextlib.asynccontextmanager
async def streaming(db: Db, service: FakeService, monkeypatch: Any, **over: Any) -> AsyncIterator[SimpleNamespace]:
    monkeypatch.setattr(studio, "StudioService", service)
    async with serving(make_deps(db, conninfo="dbname=studio-test", **over)) as api:
        yield api


async def frame(resp: Any) -> bytes:
    return await asyncio.wait_for(resp.content.readuntil(b"\n\n"), 5)


async def rest(resp: Any) -> bytes:
    """What is left of the body, read to its clean end (a cut connection raises instead)."""
    return await asyncio.wait_for(resp.content.read(), 5)


async def read_until(resp: Any, done: Callable[[bytes], bool]) -> list[bytes]:
    """The frames up to the first one `done` holds for, heartbeats included."""
    got = [await frame(resp)]
    while not done(got[-1]):
        got.append(await frame(resp))
    return got


async def until(cond: Callable[[], bool]) -> None:
    for _ in range(200):
        if cond():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("the condition never held")


def wire(model: StudioSnapshot | StudioDelta) -> bytes:
    """Section 9.3's frame: `id: <cursor>`, `event: snapshot` or the delta's kind, `data:` compact JSON on one line."""
    kind = "snapshot" if isinstance(model, StudioSnapshot) else model.kind
    data = json.dumps(model.model_dump(mode="json"), separators=(",", ":"))
    return f"id: {model.cursor}\nevent: {kind}\ndata: {data}\n\n".encode()


def parsed(raw: bytes) -> StudioSnapshot | StudioDelta:
    """A frame's data, validated against StudioSnapshot (`event: snapshot`) or StudioDelta (its kind is the event); its id
    is the data's cursor."""
    head, event, data = raw.decode().removesuffix("\n\n").split("\n")
    kind, data = event.removeprefix("event: "), data.removeprefix("data: ")
    got = StudioSnapshot.model_validate_json(data) if kind == "snapshot" else StudioDelta.model_validate_json(data)
    assert head == f"id: {got.cursor}" and kind == ("snapshot" if isinstance(got, StudioSnapshot) else got.kind), raw
    return got


async def deltas_until(resp: Any, cursor: str) -> list[StudioDelta]:
    """The deltas the stream sends up to the one with `cursor`, heartbeats skipped."""
    raw = await read_until(resp, lambda one: one != HB and parsed(one).cursor == cursor)
    return [parsed(one) for one in raw if one != HB]


def presence(n: int, note: str | None, run: str = sc.RUN_A) -> StudioDelta:
    """The analyst's presence as the delta numbered `n`: working on `run`'s step, with the note `note`."""
    doing = Activity(run_id=run, run_tag="A", step_id="stats.describe", title="Describe the table", state="working", since=NOW,
                     note=note)
    agent = AgentPresence(agent="analyst", state="working", since=NOW, activities=(doing,), flags=(), desk=())
    return StudioDelta(cursor=f"cafe0001.{n}", at=NOW + timedelta(seconds=n), kind="presence", presence=agent)


def errors_logged(caplog: Any) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]


async def test_the_stream_reads_the_policy_then_sends_retry_the_snapshot_and_each_delta_as_one_frame(clock, monkeypatch):
    db, service = Db(), FakeService()
    db.projects["other-proj"] = "local_only"
    scope = StudioScope(project="demo-proj")
    async with streaming(db, service, monkeypatch) as api:
        async with api.http.get(STREAM, params={"project": "demo-proj"}) as resp:
            assert resp.status == 200
            assert resp.headers["Content-Type"] == "text/event-stream; charset=utf-8"
            assert resp.headers["Cache-Control"] == "no-store" and "Content-Encoding" not in resp.headers   # section 5.1
            assert await asyncio.wait_for(resp.content.readexactly(len(RETRY)), 5) == RETRY               # the first bytes
            snap = service.snap.model_copy(update={"scope": scope})
            first = await frame(resp)
            assert first == wire(snap) and parsed(first) == snap and snap.banners == BANNERS               # banners unchanged
            # section 4 before the first frame: each run read and withheld or released, then the subscription
            assert service.calls == [("snapshot", scope), ("withhold", frozenset({sc.RUN_B})), ("release", frozenset({sc.RUN_A})),
                                     ("snapshot", scope), ("subscribe", scope, None)]
            live = (presence(8, "a note"), StudioDelta(cursor="cafe0001.9", at=NOW, kind="banner", banners=BANNERS))
            service.subs[0].push(*live)
            got = [await frame(resp) for _ in live]
            assert api.deps.counters["streams_open"] == 1
    assert got == [wire(d) for d in live] and [parsed(one) for one in got] == list(live)    # the banner delta as it came
    assert all(one.count(b"\n") == 4 for one in got) and first.count(b"\n") == 4             # id, event, one data line
    assert service.subs[0].closed                                                           # closed when the body ended


async def test_a_last_event_id_the_service_resumes_gets_the_missed_deltas_then_live_ones_and_no_snapshot(clock, monkeypatch):
    service = FakeService()
    service.missed = (presence(8, "missed"), presence(9, "missed too"))
    async with streaming(Db(), service, monkeypatch) as api:
        async with api.http.get(STREAM, headers={"Last-Event-ID": CURSOR}) as resp:
            assert await frame(resp) == RETRY                                                # no snapshot frame
            assert [await frame(resp) for _ in range(2)] == [wire(d) for d in service.missed]
            live = presence(10, "live")
            service.subs[0].push(live)
            assert await frame(resp) == wire(live)
    assert service.calls[-1] == ("subscribe", ALL, CURSOR)


@pytest.mark.parametrize("value", [f"zqx.{SENTINEL}", "cafe0001.-1", "x" * 300, ""])
async def test_a_last_event_id_it_cannot_resume_gets_the_snapshot_first_and_is_never_echoed_or_logged(value, clock, monkeypatch,
                                                                                                     watch):
    watch.append(value)
    service = FakeService()
    async with streaming(Db(), service, monkeypatch) as api:
        async with api.http.get(STREAM, headers={"Last-Event-ID": value}) as resp:
            body = await frame(resp) + await frame(resp)
    assert body == RETRY + wire(service.snap.model_copy(update={"scope": ALL}))
    assert value == "" or value not in body.decode()
    assert service.calls[-1] == ("subscribe", ALL, value or None)                            # the service judges a cursor


@pytest.mark.parametrize(("query", "headers", "field", "hidden"), [
    ({}, [("Last-Event-ID", "zqx1"), ("Last-Event-ID", "zqx2")], "Last-Event-ID", "zqx"),
    ({"run": "run_zqx"}, [], "run", "run_zqx"),
    ({"project": "Zqx_Proj"}, [], "project", "Zqx_Proj"),
    ([("project", "demo-proj"), ("project", "demo-proj")], [], "project", None),
    ({"after": CURSOR}, [], "after", CURSOR),
    ({"zqx_field": "zqx-value"}, [], "zqx_field", "zqx-value")], ids=["last_event_id_twice", "run", "project", "project_twice",
                                                                      "after", "unknown"])
async def test_a_bad_query_or_a_repeated_last_event_id_is_400_naming_the_field_before_any_stream(query, headers, field, hidden,
                                                                                               clock, monkeypatch, watch):
    watch.extend(v for _, v in [*(query.items() if isinstance(query, dict) else query), *headers])
    db, service = Db(), FakeService()
    async with streaming(db, service, monkeypatch) as api:
        async with api.http.get(STREAM, params=query, headers=CIMultiDict(headers)) as resp:
            message = refused((resp.status, await resp.json()), 400, "bad_request")
        assert "streams_open" not in api.deps.counters
    assert field in message and (hidden is None or hidden not in message)
    assert service.calls == [] and db.asked == []


@pytest.mark.parametrize("why", ["no_hook", "closed"])
async def test_without_the_hook_or_with_a_closed_service_the_stream_is_503_before_any_body(why, clock, monkeypatch):
    service = FakeService()
    if why == "no_hook":
        monkeypatch.setattr(studio, "setup", lambda app: None)
    else:
        service.error = svc.StudioClosed("closed")
    async with streaming(Db(), service, monkeypatch) as api:
        async with api.http.get(STREAM) as resp:
            assert refused((resp.status, await resp.json()), 503, "unavailable") == NOT_RUNNING
        assert "streams_open" not in api.deps.counters and service.subs == []


async def test_a_heartbeat_after_15_s_of_silence_and_the_body_ends_30_min_after_the_open_closing_its_subscription(clock,
                                                                                                                monkeypatch):
    service = FakeService()
    async with streaming(Db(), service, monkeypatch) as api:
        async with api.http.get(STREAM) as resp:
            body = await frame(resp) + await frame(resp)
            clock.advance(14)
            live = presence(8, "at 14 s")
            service.subs[0].push(live)
            assert await frame(resp) == wire(live)                                           # no heartbeat before it
            for _ in range(119):                                                             # 15 s steps to 29 min 59 s
                clock.advance(15)
                body += await frame(resp)
            assert body.endswith(HB * 119) and api.deps.counters["streams_open"] == 1
            clock.advance(1)
            assert await rest(resp) == b""                                                   # 30 min: a clean end
        await until(lambda: api.deps.counters["streams_open"] == 0 and service.subs[0].closed)
        async with api.http.get(STREAM) as again:
            assert again.status == 200 and await frame(again) == RETRY                       # the reconnect: a new stream


async def test_the_stream_ends_within_15_s_of_logout_even_when_busy_and_the_reconnect_is_401(clock, monkeypatch, caplog):
    db, service = Db(), FakeService()
    async with streaming(db, service, monkeypatch) as api:
        async with api.http.get(STREAM) as resp:
            body = await frame(resp) + await frame(resp)
            for n in (8, 9):                                                                 # a delta every 5 s: never idle
                clock.advance(5)
                service.subs[0].push(presence(n, f"step {n}"))
                body += await frame(resp)
            db.logout()                                                                      # 10 s after the start
            clock.advance(5)                                                                 # the check, 15 s after the start,
            service.subs[0].push(presence(10, "after the logout"))                           # before the delta that is ready
            body += await rest(resp)
        assert HB not in body and body.endswith(b"\n\n") and b"after the logout" not in body
        await until(lambda: api.deps.counters["streams_open"] == 0 and service.subs[0].closed)
        async with api.http.get(STREAM) as again:
            assert refused((again.status, await again.json()), 401, "expired")              # the reconnect
    assert errors_logged(caplog) == []                                                      # a session's end is no error


async def test_the_stream_ends_within_15_s_of_its_sessions_expiry(clock, monkeypatch):
    db, service = Db(), FakeService()
    async with streaming(db, service, monkeypatch) as api:
        async with api.http.get(STREAM) as resp:
            await frame(resp)
            await frame(resp)
            clock.advance(15)
            assert await frame(resp) == HB                                                   # a live session passes its check
            db.now = db.sessions[sha(TOKEN)]["expires_at"]                                   # it expires; nothing is revoked
            clock.advance(14)
            await asyncio.sleep(0.1)
            assert api.deps.counters["streams_open"] == 1                                    # nothing before the timer
            clock.advance(1)
            assert await rest(resp) == b""                                                   # 15 s after the expiry
        await until(lambda: api.deps.counters["streams_open"] == 0 and service.subs[0].closed)
        async with api.http.get(STREAM) as again:
            refused((again.status, await again.json()), 401, "expired")


async def test_a_project_tightened_to_local_only_loses_its_notes_at_the_next_check_and_no_later_frame_holds_the_sentinel(
        clock, monkeypatch):
    db, service = Db(), FakeService()
    async with streaming(db, service, monkeypatch) as api:
        async with api.http.get(STREAM) as resp:
            await frame(resp)
            await frame(resp)
            service.subs[0].push(presence(8, SENTINEL))
            assert SENTINEL.encode() in await frame(resp)                                    # cloud_ok: the note shows
            service.calls.clear()
            db.projects["demo-proj"] = "local_only"                                          # A's project; its run stays cloud_ok
            clock.advance(15)                                                                # the check, with deltas holding
            service.subs[0].push(presence(9, SENTINEL), presence(10, f"later {SENTINEL}"),   # the note taken before it is done
                                 presence(11, "B's note", run=sc.RUN_B))
            after = await read_until(resp, lambda one: one != HB and parsed(one).cursor == "cafe0001.11")
    assert service.calls[1:3] == [("withhold", frozenset({sc.RUN_A})), ("release", frozenset({sc.RUN_B}))]
    assert not [one for one in after if SENTINEL.encode() in one]                            # no frame after the check
    notes = [parsed(one).presence.activities[0].note for one in after if one != HB]
    assert notes == [None, None, "B's note"]                                                 # B is still cloud_ok


async def test_a_run_that_enters_an_open_streams_scope_shows_no_note_until_a_check_has_read_its_policy(clock, monkeypatch):
    """A1: the service forgets a run's withholding when it leaves the scope (a /continue brings it back): a note shows only
    for a run the last check read and found not local_only."""
    db, service = Db(), FakeService()
    async with streaming(db, service, monkeypatch) as api:
        async with api.http.get(STREAM) as resp:
            await frame(resp)
            await frame(resp)                                                                # A and B, both read
            service.snap = entered(entered(service.snap, NEW_CLOUD, "x"), NEW_LOCAL, "y")    # both fold between two checks
            service.subs[0].push(presence(8, SENTINEL, run=NEW_LOCAL), presence(9, f"cloud {SENTINEL}", run=NEW_CLOUD))
            before = [await frame(resp) for _ in range(2)]
            service.calls.clear()
            clock.advance(15)                                                                # the check reads both
            service.subs[0].push(presence(10, SENTINEL, run=NEW_LOCAL), presence(11, "cloud note", run=NEW_CLOUD))
            after = await read_until(resp, lambda one: one != HB and parsed(one).cursor == "cafe0001.11")
    assert [parsed(one).presence.activities[0].note for one in before] == [None, None]      # neither read yet: fail closed
    assert service.calls[1:3] == [("withhold", frozenset({NEW_LOCAL})),
                                  ("release", frozenset({sc.RUN_A, sc.RUN_B, NEW_CLOUD}))]
    assert [parsed(one).presence.activities[0].note for one in after if one != HB] == [None, "cloud note"]


def two_runs(n: int, first: tuple[str, str], second: tuple[str, str]) -> StudioDelta:
    """The analyst's presence holding two activities, (run, note) each: one agent on several runs in scope all."""
    acts = tuple(Activity(run_id=run, run_tag=tag, step_id="stats.describe", title="Describe", state="working", since=NOW,
                          note=note) for (run, note), tag in ((first, "A"), (second, "C")))
    agent = AgentPresence(agent="analyst", state="working", since=NOW, activities=acts, flags=(), desk=())
    return StudioDelta(cursor=f"cafe0001.{n}", at=NOW + timedelta(seconds=n), kind="presence", presence=agent)


@pytest.mark.parametrize("order", ["cleared_first", "entered_first"])
async def test_a_presence_holding_a_cleared_and_an_unread_runs_activities_blanks_only_the_unread_note(order, clock, monkeypatch):
    """A1 (R2): `_unnoted` works per activity: the read run's note stays, the run that entered since the check is blanked."""
    db, service = Db(), FakeService()
    async with streaming(db, service, monkeypatch) as api:
        async with api.http.get(STREAM) as resp:
            await frame(resp)
            await frame(resp)                                                    # A and B read and cleared
            service.snap = entered(service.snap, NEW_LOCAL, "y")                 # NEW_LOCAL folds between two checks
            pair = ((sc.RUN_A, "A note"), (NEW_LOCAL, SENTINEL))
            service.subs[0].push(two_runs(8, *(pair if order == "cleared_first" else pair[::-1])))
            got = await frame(resp)
    assert SENTINEL.encode() not in got
    assert {a.run_id: a.note for a in parsed(got).presence.activities} == {sc.RUN_A: "A note", NEW_LOCAL: None}


async def test_the_timelines_two_warnings_hold_no_run_id_and_no_plan_text(caplog):
    """Section 1.4: the fold's counters (a step event with no plan) and an unreadable plan revision log a line each; the
    lines hold no run id and nothing of the plan's text (a validation error quotes its input)."""
    s = sc.SCENARIOS["t1_step"]
    studio.keyframes(sc.RUN_A, list(s.events), {}, withheld=False)

    class Rows:
        async def fetchall(self):
            return [(1, '{"zqx": "' + SENTINEL + '", "run_id": "' + sc.RUN_A + '"}'), (2, '{"steps": [' * 2000)]

    class Conn:
        async def execute(self, sql, params=()):
            return Rows()

    assert await studio._plans(Conn(), sc.RUN_A) == {}
    said = [r.getMessage() for r in caplog.records if r.name == "ds_agents.api"]
    assert len(said) == 3, said                                                  # one counter line, two unreadable plans
    assert not [m for m in said if sc.RUN_A in m or SENTINEL in m or "zqx" in m], said


async def test_a_run_that_enters_the_scope_after_the_last_read_is_in_neither_the_poll_nor_the_first_frame(clock, monkeypatch):
    """The answer and the first frame are rendered with no await after the policy reads: a run folded at the loop's next
    turn (here NEW_LOCAL, its note the sentinel) is in neither."""
    db, service = Db(), FakeService()
    released = service.release

    def release(run_ids: Any) -> None:                                                       # the reads are done
        released(run_ids)
        asyncio.get_running_loop().call_soon(setattr, service, "snap", entered(room(), NEW_LOCAL, SENTINEL))

    monkeypatch.setattr(service, "release", release)
    async with streaming(db, service, monkeypatch) as api:
        async with api.http.get(STUDIO, params={"after": CURSOR}) as resp:
            polled = await resp.text()
        service.snap = room()
        async with api.http.get(STREAM) as resp:
            first = await frame(resp) + await frame(resp)
    assert SENTINEL not in polled and NEW_LOCAL not in polled
    assert SENTINEL.encode() not in first and NEW_LOCAL.encode() not in first


async def test_a_check_that_cannot_read_the_policy_cuts_the_stream_with_no_later_frame(clock, monkeypatch, caplog):
    db, service = Db(), FakeService()
    reads, local_only = [], studio._local_only

    async def failing(deps: Any, runs: set[str]) -> set[str]:
        reads.append(runs)
        if len(reads) > 1:                                                                   # the opening read passes
            raise psycopg.OperationalError("the database went away")
        return await local_only(deps, runs)

    monkeypatch.setattr(studio, "_local_only", failing)
    async with streaming(db, service, monkeypatch) as api:
        async with api.http.get(STREAM) as resp:
            await frame(resp)
            await frame(resp)
            clock.advance(15)                                                                # the check fails
            service.subs[0].push(presence(8, SENTINEL))
            got = []
            with pytest.raises(aiohttp.ClientError):                                         # cut: fail closed
                while one := await frame(resp):
                    got.append(one)
        await until(lambda: api.deps.counters["streams_open"] == 0 and service.subs[0].closed)
    assert not [one for one in got if SENTINEL.encode() in one]
    assert errors_logged(caplog) == ["stream ended on an error: route=/api/studio/stream error=OperationalError"]


async def test_the_studio_stream_takes_a_place_under_the_cap_it_shares_with_the_run_stream(clock, monkeypatch):
    async def follow(conninfo: str, run_id: str, *, after_seq: int = 0, poll_s: float = 5.0) -> AsyncIterator[EventRow]:
        await asyncio.Event().wait()                                                         # `follow`'s surface: no event yet
        yield

    monkeypatch.setattr(sse, "follow", follow)
    service = FakeService()
    async with streaming(Db(), service, monkeypatch, max_streams=2) as api:
        room_stream, run_stream = await api.http.get(STREAM), await api.http.get(RUN_STREAM)
        assert (room_stream.status, run_stream.status) == (200, 200)
        assert await frame(room_stream) == RETRY and await frame(run_stream) == RETRY
        assert api.deps.counters["streams_open"] == 2
        for path in (STREAM, RUN_STREAM):                                                    # one more of either kind
            async with api.http.get(path) as resp:
                assert "stream" in refused((resp.status, await resp.json()), 429, "busy")
        assert api.deps.counters["streams_refused"] == 2 and api.deps.counters["streams_open"] == 2
        assert len(service.subs) == 2 and service.subs[1].closed and not service.subs[0].closed     # the refused one's is closed
        room_stream.close()
        run_stream.close()


@pytest.mark.parametrize("end", ["lagged", "closed"])
async def test_a_lagged_subscription_ends_the_body_cleanly_and_a_closed_service_cuts_it_logged_by_its_type(end, clock,
                                                                                                         monkeypatch, caplog):
    service = FakeService()
    async with streaming(Db(), service, monkeypatch) as api:
        async with api.http.get(STREAM) as resp:
            await frame(resp)
            await frame(resp)
            service.subs[0].end(svc.StudioLagged("behind") if end == "lagged" else svc.StudioClosed("closed"))
            if end == "lagged":
                assert await rest(resp) == b""                                               # the client reconnects at once
            else:
                with pytest.raises(aiohttp.ClientError):
                    await rest(resp)                                                         # cut: the client backs off
        await until(lambda: api.deps.counters["streams_open"] == 0 and service.subs[0].closed)
    expected = [] if end == "lagged" else ["stream ended on an error: route=/api/studio/stream error=StudioClosed"]
    assert errors_logged(caplog) == expected


# --- pg: the real service over M7-8's recorded scenarios -------------------------------------------------------------------


@pytest.fixture
async def admin(pg_dsn) -> AsyncIterator[psycopg.AsyncConnection]:
    """The admin's hands on the clone (autocommit), with the session of TOKEN."""
    conn = await connect(pg_dsn, autocommit=True)
    try:
        await conn.execute("INSERT INTO core.sessions (token_sha256, user_id, expires_at, local) "
                           "VALUES (%s, %s, now() + interval '1 hour', false)", (sha(TOKEN), OWNER_ID))
        yield conn
    finally:
        await conn.close()


async def seed(admin: psycopg.AsyncConnection, s: sc.Scenario) -> None:
    """The scenario's projects (cloud_ok), its runs (running, cloud_ok) and their plan revisions."""
    for run, revisions in s.plans.items():
        project = revisions[1].project
        await admin.execute("INSERT INTO core.projects (id, title) VALUES (%s, %s) ON CONFLICT (id) DO NOTHING",
                            (project, project))
        await admin.execute("INSERT INTO core.runs (id, project_id, tier, status, request, origin, data_policy, "
                            "engines_profile) VALUES (%s, %s, 'T1', 'running', '{}', 'cli', 'cloud_ok', 'free-proxy')",
                            (run, project))
        for n, plan in revisions.items():
            await admin.execute("INSERT INTO core.plan_revisions (run_id, revision, digest, ir, reason, status) "
                                "VALUES (%s, %s, %s, %s, 'initial', 'approved')",
                                (run, n, sc.SHA, Jsonb(plan.model_dump(mode="json"))))


async def load(admin: psycopg.AsyncConnection, s: sc.Scenario, upto: int, start: int = 0) -> None:
    """The scenario's events `start` to `upto` as rows of core.events (their ts kept), each with its notification."""
    for e in s.events[start:upto]:
        async with admin.transaction():
            await admin.execute("UPDATE core.runs SET last_seq = %s WHERE id = %s", (e.seq, e.run_id))
            await admin.execute("INSERT INTO core.events (run_id, seq, ts, kind, step_id, attempt, call_seq, actor, data) "
                                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                                (e.run_id, e.seq, e.ts, e.kind, e.step_id, e.attempt, e.call_seq, e.actor, Jsonb(e.data)))
            await admin.execute("SELECT pg_notify('run_events', %s)", (f"{e.run_id}:{e.seq}",))


async def progress(admin: psycopg.AsyncConnection, run: str, note: str) -> int:
    """A step.progress of the scenario's one step, through core.append_event; its seq."""
    return await append_event(admin, run, "step.progress", actor="system", step_id="stats.describe",
                              data={"revision": 1, "attempt": 1, "note": note})


async def folded(service: svc.StudioService, run: str, seq: int) -> None:
    """Until the service's loop has folded the run up to `seq`."""
    for _ in range(300):
        if service.state.last_seq(run) >= seq:
            return
        await asyncio.sleep(0.05)
    raise AssertionError("the service did not fold the run in time")


async def folded_all(service: svc.StudioService, s: sc.Scenario) -> None:
    for run in s.plans:
        await folded(service, run, max(e.seq for e in s.events if e.run_id == run))


@contextlib.asynccontextmanager
async def pg_api(pg_dsn: str) -> AsyncIterator[TestClient]:
    """The app as `serve` builds it (`build_app`, then each module's hook) as `dsa_api` on the clone: the real service."""
    async with pg_deps(pg_dsn) as deps:
        app = server.build_app(deps)
        server.setup_modules(app)
        served = TestServer(app)
        await served.start_server(access_log=None)
        async with TestClient(served) as http:
            yield http


def bare(snapshot: StudioSnapshot) -> StudioSnapshot:
    return snapshot.model_copy(update={"cursor": ""})


def number(cursor: str) -> int:
    return int(cursor.partition(".")[2])


def note(snapshot: StudioSnapshot) -> str | None:
    return next(a for a in snapshot.agents if a.agent == "analyst").activities[0].note


async def test_pg_the_snapshot_validates_and_the_polls_deltas_on_snapshot_n_give_the_next_snapshot(pg_dsn, admin, watch):
    s = sc.SCENARIOS["two_concurrent_runs"]
    await seed(admin, s)
    await load(admin, s, 6)
    async with pg_api(pg_dsn) as http:
        service = http.app[studio.SERVICE]
        assert isinstance(service, svc.StudioService) and service.healthy
        status, body = await get(http, STUDIO)
        first = StudioSnapshot.model_validate(body)
        watch.append(first.cursor)
        assert status == 200 and re.fullmatch(rf"{service.epoch}\.[0-9]+", first.cursor)
        assert [chip.run_id for chip in first.runs] == [sc.RUN_A, sc.RUN_B]
        await load(admin, s, len(s.events), 6)
        await folded_all(service, s)
        status, body = await get(http, STUDIO, {"after": first.cursor})
        poll = StudioPoll.model_validate(body)
        assert status == 200 and poll.snapshot is None and len(poll.deltas) > 3
        assert all(d.cursor.startswith(f"{service.epoch}.") for d in poll.deltas)
        nxt = StudioSnapshot.model_validate((await get(http, STUDIO))[1])
        mine = functools.reduce(p.apply_delta, poll.deltas, first)                   # AGENT_STUDIO.md:507
        assert mine.model_copy(update={"at": nxt.at, "cursor": nxt.cursor}) == nxt and nxt.cursor == poll.cursor
        events = [e for run in (sc.RUN_A, sc.RUN_B) for e in await read_events(admin, run)]
        assert bare(nxt) == p.project(events, s.plans, nxt.at, ALL)
    assert not service.healthy                                                       # the cleanup closed it
    (count,), = await (await admin.execute("SELECT count(*) FROM core.events")).fetchall()
    assert count == len(s.events)                                                    # the api appended none (M7-D26)


async def test_pg_a_cursor_out_of_the_window_of_another_epoch_ahead_or_malformed_gets_a_fresh_snapshot(pg_dsn, admin, watch,
                                                                                                    monkeypatch):
    monkeypatch.setattr(studio, "StudioService", functools.partial(svc.StudioService, window=4))
    s = sc.SCENARIOS["two_concurrent_runs"]
    await seed(admin, s)
    await load(admin, s, 6)
    async with pg_api(pg_dsn) as http:
        service = http.app[studio.SERVICE]
        first = StudioSnapshot.model_validate((await get(http, STUDIO))[1])
        await load(admin, s, len(s.events), 6)
        await folded_all(service, s)
        now = StudioSnapshot.model_validate((await get(http, STUDIO))[1])
        n = number(now.cursor)
        assert n - number(first.cursor) > 4                                          # more deltas than the window holds
        other = "0" * 8 if service.epoch != "0" * 8 else "1" * 8
        cursors = (first.cursor, f"{other}.{n}", f"{service.epoch}.{n + 5}", "not-a-cursor", f"{service.epoch}.-1")
        watch.extend(cursors)
        for cursor in cursors:
            status, body = await get(http, STUDIO, {"after": cursor})
            poll = StudioPoll.model_validate(body)
            assert status == 200 and poll.deltas == () and poll.snapshot is not None, cursor
            assert poll.snapshot == now.model_copy(update={"at": poll.snapshot.at}) and poll.cursor == now.cursor
        inside = StudioPoll.model_validate((await get(http, STUDIO, {"after": now.cursor}))[1])
        assert inside.snapshot is None and inside.deltas == () and inside.cursor == now.cursor


async def test_pg_run_and_project_filter_the_room_and_a_run_the_studio_does_not_hold_is_a_room_without_it(pg_dsn, admin):
    s = sc.SCENARIOS["two_concurrent_runs"]
    await seed(admin, s)
    await load(admin, s, len(s.events))
    async with pg_api(pg_dsn) as http:
        await folded_all(http.app[studio.SERVICE], s)
        for query, held in (({}, [sc.RUN_A, sc.RUN_B]), ({"run": sc.RUN_B}, [sc.RUN_B]), ({"project": "demo-proj"}, [sc.RUN_A]),
                            ({"project": "other-proj", "run": sc.RUN_A}, []), ({"run": UNKNOWN_RUN}, [])):
            status, body = await get(http, STUDIO, query)
            snap = StudioSnapshot.model_validate(body)
            assert status == 200 and [chip.run_id for chip in snap.runs] == held, query
            assert snap.scope == StudioScope(run_id=query.get("run"), project=query.get("project"))
    assert all(a.state == "idle" and a.activities == () for a in snap.agents)


async def test_pg_a_note_is_gone_from_snapshot_poll_and_timeline_once_its_project_is_local_only_and_a_released_run_shows_new_ones(
        pg_dsn, admin, watch):
    s = sc.SCENARIOS["t1_step"]
    await seed(admin, s)
    upto = next(i for i, e in enumerate(s.events, 1) if e.kind == "step.progress")
    await load(admin, s, upto - 1)
    async with pg_api(pg_dsn) as http:
        service = http.app[studio.SERVICE]
        first = StudioSnapshot.model_validate((await get(http, STUDIO))[1])
        watch.append(first.cursor)

        async def answers() -> list[str]:
            got = []
            for path, query in ((STUDIO, None), (STUDIO, {"after": first.cursor}), (timeline(sc.RUN_A), None)):
                response = await http.get(path, params=query, headers=BEARER)
                assert response.status == 200
                got.append(await response.text())
            return got

        await folded(service, sc.RUN_A, await progress(admin, sc.RUN_A, SENTINEL))
        assert all(SENTINEL in text for text in await answers())                    # cloud_ok shows the note
        await admin.execute("UPDATE core.projects SET data_policy = 'local_only' WHERE id = 'demo-proj'")
        shown = await answers()
        assert not [text for text in shown if SENTINEL in text]                     # at the next request (section 4)
        assert note(StudioSnapshot.model_validate_json(shown[0])) is None
        assert StudioPoll.model_validate_json(shown[1]).snapshot is None             # resumed, without the text
        await admin.execute("UPDATE core.projects SET data_policy = 'cloud_ok' WHERE id = 'demo-proj'")
        assert note(StudioSnapshot.model_validate((await get(http, STUDIO))[1])) is None      # released: fail closed
        await folded(service, sc.RUN_A, await progress(admin, sc.RUN_A, "written after the release"))
        assert note(StudioSnapshot.model_validate((await get(http, STUDIO))[1])) == "written after the release"


# --- pg: the timeline ------------------------------------------------------------------------------------------------------


def iso(t: datetime) -> str:
    return t.isoformat().replace("+00:00", "Z")


def replay(keyframes: tuple, t: datetime) -> tuple:
    """The room at `t` from the keyframes up to `t`: each agent and station as last given, the last transients active at `t`."""
    agents: dict[str, Any] = {}
    stations: dict[str, Any] = {}
    transients: tuple = ()
    for k in keyframes:
        if k.at > t:
            break
        agents |= {a.agent: a for a in k.agents}
        stations |= {s.station: s for s in k.stations}
        transients = k.transients
    live = tuple(x for x in transients if x.at <= t < x.at + timedelta(milliseconds=x.duration_ms))
    return tuple(agents.values()), tuple(stations.values()), live


def alone(events: list[EventRow], plans: Any, run: str, t: datetime) -> tuple:
    """The run folded alone up to `t` and seen at `t` (M7-8's pure projector)."""
    snap = p.project([e for e in events if e.ts <= t], plans, t, StudioScope(run_id=run))
    return snap.agents, snap.stations, snap.transients


def grid(start: datetime, end: datetime) -> list[datetime]:
    """Every 100 ms from `start` to `end` (the windows of P5 and the transients end on it)."""
    return [start + timedelta(milliseconds=100 * n) for n in range(int((end - start).total_seconds() * 10) + 1)]


@pytest.mark.parametrize(("name", "run"), [("t2_ab_test", sc.RUN_A), ("retry_then_fail", sc.RUN_A),
                                           ("two_concurrent_runs", sc.RUN_B)])
async def test_pg_the_timeline_is_the_run_folded_alone_with_a_keyframe_at_each_change(name, run, pg_dsn, admin):
    s = sc.SCENARIOS[name]
    await seed(admin, s)
    await load(admin, s, len(s.events))
    async with pg_api(pg_dsn) as http:
        status, body = await get(http, timeline(run))
    got = StudioTimeline.model_validate(body)
    frames = got.keyframes
    events = await read_events(admin, run)
    assert status == 200 and got.run_id == run and (got.start, got.end) == (frames[0].at, frames[-1].at)
    assert frames[0].at == events[0].ts and len(frames[0].agents) == 7 and len(frames[0].stations) == 9
    assert [k.at for k in frames] == sorted(k.at for k in frames) and [k.seq for k in frames] == sorted(k.seq for k in frames)
    assert frames[-1].seq == events[-1].seq and frames[-1].at > events[-1].ts       # the windows after the last event end too
    for before, k in zip(frames, frames[1:], strict=False):                          # each one a change
        assert k.agents or k.stations or {x.id for x in k.transients} != {x.id for x in before.transients}
    for t in sorted({*grid(events[0].ts, frames[-1].at + timedelta(seconds=2)), *(e.ts for e in events)}):
        assert replay(frames, t) == alone(events, s.plans, run, t), t


async def test_pg_a_window_of_the_timeline_starts_with_the_whole_room_at_from_and_holds_the_changes_up_to_to(pg_dsn, admin,
                                                                                                           watch):
    s = sc.SCENARIOS["t2_ab_test"]
    await seed(admin, s)
    await load(admin, s, len(s.events))
    start, end = sc.T + timedelta(seconds=35.3), sc.T + timedelta(seconds=50)
    early = {"from": iso(sc.T - timedelta(hours=1)), "to": iso(sc.T + timedelta(seconds=9))}
    watch.extend([iso(start), iso(end), *early.values()])
    async with pg_api(pg_dsn) as http:
        whole = StudioTimeline.model_validate((await get(http, timeline(sc.RUN_A)))[1])
        status, body = await get(http, timeline(sc.RUN_A), {"from": iso(start), "to": iso(end)})
        before = StudioTimeline.model_validate((await get(http, timeline(sc.RUN_A), early))[1])
    got = StudioTimeline.model_validate(body)
    events = await read_events(admin, sc.RUN_A)
    first = got.keyframes[0]
    assert status == 200 and (got.start, got.end) == (start, end) and first.at == start
    assert len(first.agents) == 7 and len(first.stations) == 9 and first.seq == max(e.seq for e in events if e.ts <= start)
    assert got.keyframes[1:] == tuple(k for k in whole.keyframes if start < k.at <= end)
    for t in grid(start, end):
        assert replay(got.keyframes, t) == alone(events, s.plans, sc.RUN_A, t), t
    assert (before.start, before.end) == (sc.T - timedelta(hours=1), sc.T + timedelta(seconds=9))
    assert before.keyframes == tuple(k for k in whole.keyframes if k.at <= sc.T + timedelta(seconds=9))


async def test_pg_the_timeline_is_cached_by_run_and_last_seq_in_a_bounded_cache(pg_dsn, admin, monkeypatch):
    reads: list[str] = []
    read = studio.read_events

    async def counting(conn: Any, run_id: str, **kw: Any) -> list[EventRow]:
        reads.append(run_id)
        return await read(conn, run_id, **kw)

    monkeypatch.setattr(studio, "read_events", counting)
    monkeypatch.setattr(studio, "TIMELINE_CACHE", 1)
    s = sc.SCENARIOS["two_concurrent_runs"]
    await seed(admin, s)
    await load(admin, s, len(s.events))
    async with pg_api(pg_dsn) as http:
        for run in (sc.RUN_A, sc.RUN_A, sc.RUN_B, sc.RUN_B, sc.RUN_A):
            assert (await get(http, timeline(run)))[0] == 200
        assert reads == [sc.RUN_A, sc.RUN_B, sc.RUN_A]                               # one entry: B pushed A out
        await progress(admin, sc.RUN_A, "a later note")                              # last_seq moves: folded again
        for _ in range(2):
            assert (await get(http, timeline(sc.RUN_A)))[0] == 200
        assert reads == [sc.RUN_A, sc.RUN_B, sc.RUN_A, sc.RUN_A]


# --- pg: the studio stream over the real service (sections 2.5, 4, 5.1, 9.3) ----------------------------------------------


@contextlib.asynccontextmanager
async def pg_streaming(pg_dsn: str) -> AsyncIterator[SimpleNamespace]:
    """The app as `serve` runs it, as `dsa_api` on the clone, with the real service."""
    async with pg_deps(pg_dsn) as deps, serving(deps) as api:
        yield api


async def opened(resp: Any) -> StudioSnapshot:
    """A stream's first frames: `retry`, then its snapshot."""
    assert resp.status == 200 and await frame(resp) == RETRY
    first = parsed(await frame(resp))
    assert isinstance(first, StudioSnapshot)
    return first


async def everything(admin: psycopg.AsyncConnection) -> list[EventRow]:
    return [e for run in (sc.RUN_A, sc.RUN_B) for e in await read_events(admin, run)]


async def test_pg_a_last_event_id_in_the_window_gets_the_missed_deltas_then_live_ones_and_across_an_epoch_a_snapshot(
        pg_dsn, admin, clock, watch):
    s = sc.SCENARIOS["two_concurrent_runs"]
    await seed(admin, s)
    await load(admin, s, 6)
    async with pg_streaming(pg_dsn) as api:
        service = api.app[studio.SERVICE]
        async with api.http.get(STREAM) as resp:
            first = await opened(resp)
        await load(admin, s, len(s.events) - 2, 6)                                     # written while the client was away
        for e in s.events[:-2]:
            await folded(service, e.run_id, e.seq)
        missed = StudioPoll.model_validate((await get(api.http, STUDIO, {"after": first.cursor}))[1])
        assert missed.snapshot is None and missed.deltas
        async with api.http.get(STREAM, headers={"Last-Event-ID": first.cursor}) as resp:
            assert await frame(resp) == RETRY                                          # no snapshot: the missed deltas first
            assert await deltas_until(resp, missed.cursor) == list(missed.deltas)
            await load(admin, s, len(s.events), len(s.events) - 2)                      # then the live ones
            await folded_all(service, s)
            now = StudioSnapshot.model_validate((await get(api.http, STUDIO))[1])
            live = await deltas_until(resp, now.cursor)
        assert functools.reduce(p.apply_delta, (*missed.deltas, *live), first).model_copy(update={"at": now.at}) == now
    watch.extend([first.cursor, missed.cursor, now.cursor])
    async with pg_streaming(pg_dsn) as api:                                            # another api process: another epoch
        epoch = api.app[studio.SERVICE].epoch
        async with api.http.get(STREAM, headers={"Last-Event-ID": now.cursor}) as resp:
            again = await opened(resp)                                                 # the snapshot first
    assert again.cursor.startswith(f"{epoch}.") and not now.cursor.startswith(f"{epoch}.")
    assert bare(again) == p.project(await everything(admin), s.plans, again.at, ALL)


async def test_pg_a_last_event_id_out_of_the_window_gets_the_snapshot_first(pg_dsn, admin, clock, watch, monkeypatch):
    monkeypatch.setattr(studio, "StudioService", functools.partial(svc.StudioService, window=4))
    s = sc.SCENARIOS["two_concurrent_runs"]
    await seed(admin, s)
    await load(admin, s, 6)
    async with pg_streaming(pg_dsn) as api:
        async with api.http.get(STREAM) as resp:
            first = await opened(resp)
        await load(admin, s, len(s.events), 6)
        await folded_all(api.app[studio.SERVICE], s)
        watch.append(first.cursor)
        async with api.http.get(STREAM, headers={"Last-Event-ID": first.cursor}) as resp:
            again = await opened(resp)
    assert number(again.cursor) - number(first.cursor) > 4                             # more deltas than the window holds
    assert bare(again) == p.project(await everything(admin), s.plans, again.at, ALL)


async def test_pg_polling_equals_the_stream(pg_dsn, admin, clock, watch):
    s = sc.SCENARIOS["two_concurrent_runs"]
    await seed(admin, s)
    await load(admin, s, 6)
    async with pg_streaming(pg_dsn) as api:
        service = api.app[studio.SERVICE]
        async with api.http.get(STREAM) as resp:
            first = await opened(resp)
            await load(admin, s, len(s.events), 6)
            await folded_all(service, s)
            polled = StudioPoll.model_validate((await get(api.http, STUDIO, {"after": first.cursor, "poll": "ios"}))[1])
            streamed = await deltas_until(resp, polled.cursor)
        assert api.deps.counters["live_polling:ios"] == 1
    watch.extend([first.cursor, polled.cursor])
    assert polled.snapshot is None and len(streamed) > 3 and tuple(streamed) == polled.deltas
    assert functools.reduce(p.apply_delta, streamed, first) == functools.reduce(p.apply_delta, polled.deltas, first)


@pytest.mark.parametrize("end", ["logout", "expiry"])
async def test_pg_the_stream_ends_within_15_s_of_logout_and_of_its_sessions_expiry(end, pg_dsn, admin, clock, watch):
    s = sc.SCENARIOS["t1_step"]
    await seed(admin, s)
    await load(admin, s, len(s.events))
    async with pg_streaming(pg_dsn) as api:
        await folded_all(api.app[studio.SERVICE], s)
        async with api.http.get(STREAM) as resp:
            await opened(resp)
            clock.advance(15)
            assert await frame(resp) == HB                                             # a live session passes its check
            if end == "logout":                                                        # section 2.5's revocation
                await admin.execute("UPDATE core.sessions SET revoked = true, revoked_at = now() "
                                    "WHERE user_id = %s AND NOT revoked AND expires_at > now()", (OWNER_ID,))
            else:                                                                      # expires_at passes; nothing revoked
                await admin.execute("UPDATE core.sessions SET expires_at = now() WHERE NOT revoked")
            clock.advance(14)
            await asyncio.sleep(0.2)
            assert api.deps.counters["streams_open"] == 1                              # nothing before the timer
            clock.advance(1)
            assert await rest(resp) == b""                                             # 15 s after: a clean end
        await until(lambda: api.deps.counters["streams_open"] == 0)
        async with api.http.get(STREAM) as again:
            refused((again.status, await again.json()), 401, "expired")               # the reconnect


async def test_pg_a_project_tightened_to_local_only_loses_its_notes_on_the_stream_after_the_next_check(pg_dsn, admin, clock,
                                                                                                    watch):
    s = sc.SCENARIOS["t1_step"]
    await seed(admin, s)
    upto = next(i for i, e in enumerate(s.events, 1) if e.kind == "step.progress")
    await load(admin, s, upto - 1)

    def analyst(one: bytes) -> bool:
        return one != HB and parsed(one).kind == "presence" and parsed(one).presence.agent == "analyst"

    async with pg_streaming(pg_dsn) as api:
        service = api.app[studio.SERVICE]
        await folded(service, sc.RUN_A, s.events[upto - 2].seq)
        async with api.http.get(STREAM) as resp:
            await opened(resp)
            await progress(admin, sc.RUN_A, SENTINEL)
            await read_until(resp, lambda one: SENTINEL.encode() in one)               # cloud_ok: the note shows
            await admin.execute("UPDATE core.projects SET data_policy = 'local_only' WHERE id = 'demo-proj'")
            clock.advance(15)                                                          # the check reads the policy again
            after = await read_until(resp, analyst)
            assert parsed(after[-1]).presence.activities[0].note is None               # the note goes at the check
            await folded(service, sc.RUN_A, await progress(admin, sc.RUN_A, f"later {SENTINEL}"))
            clock.advance(15)
            after += await read_until(resp, lambda one: one == HB)                     # every frame up to the next check
        text = await (await api.http.get(STUDIO)).text()
    assert not [one for one in after if SENTINEL.encode() in one] and SENTINEL not in text
