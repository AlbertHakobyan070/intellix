"""The Agent Studio's routes and the studio service's setup hook (docs/contracts/M7.md sections 2.5, 3.2, 4, 5.1, 5.2 and 9.1
to 9.3; M7-D21, M7-D26; FC-6, R3-4, SEC-1, SEC-2; M7-9).

Contract:
- `setup(app)` (section 3.1; the lead's W0g ruling 10: `server.setup_modules` calls it from `serve`, `build_app` does not)
  puts one `StudioService(ApiDeps.conninfo)` per api process on the app's start and cleanup (`cleanup_ctx`): `start` (its
  connection and first fold) runs at the app's start, and its failure fails the api's start (section 2.1), never a
  silently empty studio; `close` runs at the cleanup. The service is `app[SERVICE]`, the timeline cache `app[TIMELINES]`.
  Without the hook every studio route answers 503 `unavailable` ("the studio service is not running"), and so does
  `GET /api/studio` while the service raises `StudioNotStarted` or `StudioClosed`; never 500.
- `GET /api/studio?run=&project=&after=&poll=` answers `service.snapshot(scope)` (`StudioSnapshot`, its cursor set); with
  `after`, `service.poll(scope, after)` (`StudioPoll`: the deltas after a cursor of this epoch still in the window, else a
  fresh snapshot; the service judges the cursor, so a malformed one gets a snapshot). The scope is
  `StudioScope(run_id=run, project=project)`. A well-formed run or project that the studio does not hold is a room
  without it (a filter, not a 404). `poll` is one of `sse.POLL_REASONS` and adds 1 to `live_polling:<poll>` with or
  without `after` (section 5.2; FC-6, R3-4); without `poll` nothing is counted. The service's banners (`studio_stale`,
  `studio_events_unreadable`) pass through every snapshot, banner delta and poll as the service gives them.
- Section 4 through `api/policy.py` (section 1.4), on every request: before the answer, each run the scope holds (its
  `RunChip`s) is read with `policy.effective_policy`, its project from `core.runs`; a run with no row, or `NotBound`, counts
  as `local_only` (fail closed). Then one `service.withhold(...)` names the `local_only` runs and one `service.release(...)`
  the others, each a set of run ids (never one id as a string). A run that enters the scope during these reads is read
  too, and the answer is rendered with no await after the last read, so it holds no note of a run that was not read.
  `checked(deps, service, scope)` is that step (it also answers the runs its snapshot holds that were found not to be
  `local_only`, the cleared runs); the stream runs it again at each 15 s check (section 9.3).
- `GET /api/studio/stream?run=&project=` (sections 5.1, 9.3) is `sse._stream` as M7-3 left it: `retry: 2000` first, the
  heartbeat, the session check every `sse.CHECK_S` from the stream's start (`auth.session_owner` with the opening request's
  `is_local`), the end `sse.RECYCLE_S` after the open and the cap every stream shares (one more than `max_streams` is 429
  `busy`, counted `streams_refused`). Before the body, section 4 runs (`checked`), then `service.subscribe(scope,
  after=<Last-Event-ID>)` with no await between: a cursor the service resumes gets the missed deltas, then live ones;
  any other (out of the window, another epoch, malformed, absent or empty) gets `event: snapshot` first. Each frame is
  `id: <cursor>`, `event: snapshot` or the delta's kind, `data:` the snapshot or the delta as compact JSON on one line;
  the banners pass as the service gives them. At each check, after the session's, `checked` runs again, so a project
  tightened to `local_only` loses its notes within 15 s (the service sends that step's presence deltas, note None). Fail
  closed per stream: a delta shows a note only for a run the last check cleared; every other run's note is None in its
  frame (a run that entered the scope since the check, which the service no longer withholds once it left the scope,
  or a delta `sse._stream` took before the check). A
  `Last-Event-ID` given twice is 400; its value is never echoed or logged (the service judges it). `StudioLagged` ends the
  body cleanly (the client reconnects at once and resumes or gets a snapshot); `StudioClosed` ends it like any failure
  (cut, logged by its type). The subscription is closed when the body ends, and when the cap refuses the stream.
- `GET /api/runs/{run}/studio/timeline?from=&to=` answers `StudioTimeline` from folding that run alone with M7-8's projector:
  its events (`read_events`, seq order) and its plan revisions, read in one snapshot with its `last_seq`. A keyframe is
  taken at each change of the run's room (scope `run_id`): after each event, and at each instant before the next one where
  a transient or a timed window of P5 (`done`, `handing_off`, the `blocked` a failed run leaves) ends. It holds the agents
  and stations that changed since the one before, the transients active at its `at`, and `seq`, the run's last folded seq.
  `start` is `from`, else the first keyframe's `at` (the run's `created_at` when it has none); `end` is `to`, else the last
  keyframe's `at`. The answer's first keyframe holds the whole room at `start` (every frame up to `start` merged, the
  transients active then), unless the run had not begun; then come the keyframes with `start < at <= end`. Notes are
  withheld when the run's effective policy is `local_only`. Frames are cached by `(run, last_seq, withheld)` in a cache of
  `TIMELINE_CACHE` entries (the least recently used goes), so a tightening is a new key and never serves a cached note. The
  fold runs in a worker thread (section 1.4: no blocking work on the event loop).
- Refusals are `server.ApiFailure` with fixed messages that name the field and never its value: 400 `bad_request` for an
  unknown query field, a field given twice, a malformed `run` or `project`, another `poll` value, a `from` or `to` that is
  not an ISO 8601 time with a zone, and `from` after `to`; 404 `not_found` for a malformed run id in the path (checked
  before any query), an unknown run and `NotBound`. An empty value is no value (section 3.1). No pydantic
  `ValidationError` of a request leaves a handler.
- The studio's counters stay in `StudioService.counters()`, never in `ApiDeps.counters` (section 2.7's names are frozen);
  section 9 names no surface for them and these routes show none.
- These routes write nothing and append no event (M7-D26). No log line holds a run id, a note, a cursor, a header or a
  query value (section 1.4): a timeline fold that M7-8's projector counts something in, or that meets a plan revision it
  cannot read, is logged by the counters' names and the error's type alone.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from collections import OrderedDict
from collections.abc import AsyncIterator, Mapping
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from aiohttp import web
from pydantic import BaseModel

from ds_agents.api import DEPS, ApiDeps, policy, sse
from ds_agents.api.server import ApiFailure
from ds_agents.events.listen import EventRow, read_events
from ds_agents.plan.ir import PROJECT_ID, RUN_ID, PlanRevision
from ds_agents.studio import projector
from ds_agents.studio.models import Keyframe, StudioDelta, StudioScope, StudioSnapshot, StudioTimeline
from ds_agents.studio.service import StudioClosed, StudioLagged, StudioNotStarted, StudioService, Subscription

if TYPE_CHECKING:
    from psycopg import AsyncConnection

__all__ = ["SERVICE", "TIMELINES", "TIMELINE_CACHE", "checked", "keyframes", "routes", "setup"]

log = logging.getLogger("ds_agents.api")

TIMELINE_CACHE = 16                    # timelines kept, the least recently asked out first
NOT_RUNNING = "the studio service is not running"
# P5's timed windows, by the state each shows (studio/projector.py's docstring): when one ends, the room changes
_WINDOWS = {"done": projector.DONE_MS, "handing_off": projector.HANDOFF_MS, "blocked": projector.BLOCKED_AFTER_END_MS}

SQL_SNAPSHOT = "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"     # last_seq, the events and the plans agree
SQL_PROJECTS = "SELECT id, project_id FROM core.runs WHERE id = ANY(%s)"
SQL_RUN = "SELECT project_id, last_seq, created_at FROM core.runs WHERE id = %s"
SQL_PLANS = "SELECT revision, ir::text FROM core.plan_revisions WHERE run_id = %s ORDER BY revision"

_RUN, _PROJECT = re.compile(RUN_ID), re.compile(PROJECT_ID)
_NAME = re.compile(r"[A-Za-z0-9_]{1,40}")              # a query field's name the message may repeat
# Fixed texts (section 2.6): a message names the field, never the value.
_BAD = {"run": "run must be a run id", "project": "project must be a project id",
        "poll": "poll must be ios, quick_tunnel or failures", "from": "from must be an ISO 8601 time with a time zone",
        "to": "to must be an ISO 8601 time with a time zone"}

SERVICE: web.AppKey[StudioService] = web.AppKey("studio", StudioService)
TIMELINES: web.AppKey[OrderedDict] = web.AppKey("studio_timelines", OrderedDict)

routes = web.RouteTableDef()


# --- the service (sections 2.1, 9.2) ----------------------------------------------------------------------------------------


def setup(app: web.Application) -> None:
    """The module's hook (section 3.1): the studio service runs from the app's start to its cleanup."""
    app.cleanup_ctx.append(_service)


async def _service(app: web.Application) -> AsyncIterator[None]:
    service = StudioService(app[DEPS].conninfo)
    try:
        await service.start()                          # the first fold: a failure fails the api's start (section 2.1)
        app[SERVICE], app[TIMELINES] = service, OrderedDict()
        yield
    finally:
        await service.close()


def _running(request: web.Request) -> StudioService:
    service = request.app.get(SERVICE)
    if service is None:                                # an app built without the hook
        raise ApiFailure("unavailable", NOT_RUNNING)
    return service


# --- what a request names ---------------------------------------------------------------------------------------------------


def _query(request: web.Request, names: tuple[str, ...]) -> dict[str, str | None]:
    """The one value of each field of `names`, None when absent or empty (section 3.1); 400 for any other field and for a
    field given twice."""
    query = request.query
    for name in query:
        if name not in names:
            raise ApiFailure("bad_request", f"unknown query field: {name if _NAME.fullmatch(name) else '?'}")
    values: dict[str, str | None] = {}
    for name in names:
        found = query.getall(name, [])
        if len(found) > 1:
            raise ApiFailure("bad_request", f"{name} is given more than once")
        values[name] = found[0] if found and found[0] else None
    return values


def _matched(values: Mapping[str, str | None], name: str, pattern: re.Pattern[str]) -> str | None:
    value = values[name]
    if value is not None and pattern.fullmatch(value) is None:
        raise ApiFailure("bad_request", _BAD[name])
    return value


def _time(values: Mapping[str, str | None], name: str) -> datetime | None:
    raw = values[name]
    if raw is None:
        return None
    try:
        at = datetime.fromisoformat(raw)
    except ValueError:
        raise ApiFailure("bad_request", _BAD[name]) from None
    if at.utcoffset() is None:                         # a time without a zone names no instant
        raise ApiFailure("bad_request", _BAD[name])
    return at


def _json(answer: BaseModel) -> web.Response:
    return web.Response(text=answer.model_dump_json(), content_type="application/json", charset="utf-8")


# --- section 4: each run's effective policy ---------------------------------------------------------------------------------


async def _local_only(deps: ApiDeps, runs: set[str]) -> set[str]:
    """The runs among `runs` whose effective policy is `local_only`, with each run that has no row or is `NotBound`."""
    local: set[str] = set()
    async with deps.pool.connection() as conn:
        projects = dict(await (await conn.execute(SQL_PROJECTS, (sorted(runs),))).fetchall())
        for run in sorted(runs):
            try:
                if run not in projects or \
                        await policy.effective_policy(conn, project_id=projects[run], run_id=run) == "local_only":
                    local.add(run)
            except policy.NotBound:                    # fail closed (the lead's ruling 14)
                local.add(run)
    return local


async def checked(deps: ApiDeps, service: StudioService, scope: StudioScope) -> tuple[StudioSnapshot, frozenset[str]]:
    """The scope's snapshot once each run it holds was read through section 4 and withheld or released (it is rendered with
    no await after the last read), and the runs it holds that were found not to be `local_only` (cleared)."""
    read: set[str] = set()
    local: set[str] = set()
    while True:
        snapshot = service.snapshot(scope)
        held = {chip.run_id for chip in snapshot.runs}
        runs = held - read
        if not runs:
            return snapshot, frozenset(held - local)
        found = await _local_only(deps, runs)
        service.withhold(frozenset(found))             # a collection, never one id as a string
        service.release(frozenset(runs - found))       # only the runs found not to be local_only
        read |= runs
        local |= found


# --- GET /api/studio (sections 5.2, 9.3) ------------------------------------------------------------------------------------


@routes.get("/api/studio")
async def room(request: web.Request) -> web.Response:
    deps = request.app[DEPS]
    values = _query(request, ("run", "project", "after", "poll"))
    scope = StudioScope(run_id=_matched(values, "run", _RUN), project=_matched(values, "project", _PROJECT))
    poll = values["poll"]
    if poll is not None:
        if poll not in sse.POLL_REASONS:
            raise ApiFailure("bad_request", _BAD["poll"])
        name = f"live_polling:{poll}"                  # the named degradation's record, with or without `after` (R3-4)
        deps.counters[name] = deps.counters.get(name, 0) + 1
    service = _running(request)
    try:
        snapshot, _ = await checked(deps, service, scope)
        answer = snapshot if values["after"] is None else service.poll(scope, values["after"])
    except (StudioNotStarted, StudioClosed):
        raise ApiFailure("unavailable", NOT_RUNNING) from None
    return _json(answer)


# --- GET /api/studio/stream (sections 5.1, 9.3) -----------------------------------------------------------------------------


class _Behind(policy.NotBound):
    """The subscription fell a whole window behind (`StudioLagged`). `sse._stream` ends a body cleanly on `NotBound` (as for a
    run that went), so the client reconnects at once with its `Last-Event-ID` (studio/service.py:12-13)."""


async def _deltas(sub: Subscription) -> AsyncIterator[StudioDelta]:
    while True:
        try:
            delta = await sub.get()
        except StudioLagged:
            raise _Behind("the stream fell behind") from None
        yield delta


def _unnoted(delta: StudioDelta, cleared: frozenset[str]) -> StudioDelta:
    """The delta with a note only for the `cleared` runs. The service scrubs its window and what waits in a subscription
    when a run is withheld (service.py:44-46), but it forgets a run that left the scope (service.py:398-400), and
    `sse._stream` takes the next delta before it runs a check: a run the last check did not clear shows no note."""
    presence = delta.presence
    if presence is None or all(a.note is None or a.run_id in cleared for a in presence.activities):
        return delta
    activities = tuple(a if a.run_id in cleared else a.model_copy(update={"note": None}) for a in presence.activities)
    return delta.model_copy(update={"presence": presence.model_copy(update={"activities": activities})})


def _frame(model: StudioSnapshot | StudioDelta) -> bytes:
    """Section 9.3's frame; the data is one line of compact JSON, as sse.py writes it (section 5.1)."""
    kind = "snapshot" if isinstance(model, StudioSnapshot) else model.kind
    data = json.dumps(model.model_dump(mode="json"), separators=(",", ":"))
    return f"id: {model.cursor}\nevent: {kind}\ndata: {data}\n\n".encode()


@routes.get("/api/studio/stream")
async def room_stream(request: web.Request) -> web.StreamResponse:
    deps = request.app[DEPS]
    values = _query(request, ("run", "project"))
    scope = StudioScope(run_id=_matched(values, "run", _RUN), project=_matched(values, "project", _PROJECT))
    resume = request.headers.getall("Last-Event-ID", [])
    if len(resume) > 1:
        raise ApiFailure("bad_request", "Last-Event-ID is given more than once")
    service = _running(request)
    try:
        _, cleared = await checked(deps, service, scope)   # section 4 before the first frame
        sub = service.subscribe(scope, after=resume[0] if resume and resume[0] else None)
    except (StudioNotStarted, StudioClosed):
        raise ApiFailure("unavailable", NOT_RUNNING) from None

    async def recheck() -> None:                           # at each 15 s check, after the session's (section 9.3)
        nonlocal cleared
        _, cleared = await checked(deps, service, scope)

    def frame(delta: StudioDelta) -> bytes:                # fail closed: a note only for a run the last check cleared
        return _frame(_unnoted(delta, cleared))

    try:
        # ponytail: sse's loop is reused through its private name (M7-3 exports none); a contract question, never a copy
        return await sse._stream(request, _deltas(sub), frame, first=b"" if sub.snapshot is None else _frame(sub.snapshot),
                                 recheck=recheck)
    finally:
        sub.close()                                        # the body ended, or the cap refused the stream


# --- GET /api/runs/{run}/studio/timeline (section 9.3) ----------------------------------------------------------------------


def _ends(snapshot: StudioSnapshot) -> set[datetime]:
    """The instants at which something in `snapshot` ends by itself: each transient and each timed window (P5)."""
    ends = {t.at + timedelta(milliseconds=t.duration_ms) for t in snapshot.transients}
    return ends | {a.since + timedelta(milliseconds=_WINDOWS[a.state])
                   for agent in snapshot.agents for a in agent.activities if a.state in _WINDOWS}


def keyframes(run_id: str, events: list[EventRow], plans: projector.PlanIndex, *, withheld: bool) -> tuple[Keyframe, ...]:
    """The run folded alone, a keyframe at each change (the module's contract); the first holds the whole room. Pure."""
    scope, hold = StudioScope(run_id=run_id), frozenset({run_id} if withheld else ())
    state, frames = projector.EMPTY, []
    last: StudioSnapshot | None = None

    def frame(at: datetime) -> None:
        nonlocal last
        now = projector.snapshot(state, at, scope, withhold_notes=hold)
        agents = {} if last is None else {a.agent: a for a in last.agents}
        stations = {} if last is None else {s.station: s for s in last.stations}
        changed = (tuple(a for a in now.agents if agents.get(a.agent) != a),
                   tuple(s for s in now.stations if stations.get(s.station) != s))
        if any(changed) or last is None or {t.id for t in now.transients} != {t.id for t in last.transients}:
            frames.append(Keyframe(at=at, seq=state.last_seq(run_id), agents=changed[0], stations=changed[1],
                                   transients=now.transients))
        last = now

    for n, event in enumerate(events):
        state = projector.advance(state, event, plans)
        at = state.at                                  # the latest ts folded: never earlier (projector.snapshot's rule)
        frame(at)
        upto = events[n + 1].ts if n + 1 < len(events) else None
        while ends := sorted(t for t in _ends(last) if t > at and (upto is None or t < upto)):
            at = ends[0]                               # an end at the next event's ts is that event's frame
            frame(at)
    counted = ",".join(f"{name}={n}" for name, n in sorted(state.counters().items()) if n)
    if counted:                                        # declared, never silent; the names alone, no run id
        log.warning("studio timeline: the fold counted %s", counted)
    return tuple(frames)


async def _plans(conn: AsyncConnection, run_id: str) -> dict[int, PlanRevision]:
    plans: dict[int, PlanRevision] = {}
    for revision, ir in await (await conn.execute(SQL_PLANS, (run_id,))).fetchall():
        try:
            plans[revision] = PlanRevision.model_validate(json.loads(ir))
        except (ValueError, RecursionError) as err:   # its steps are not shown (the projector counts them), as the service
            log.warning("studio timeline: a plan revision cannot be read (%s); its steps are not shown", type(err).__name__)
    return plans


def _window(run_id: str, frames: tuple[Keyframe, ...], start: datetime | None, end: datetime | None,
            created_at: datetime) -> StudioTimeline:
    """The keyframes from `start` to `end` (the module's contract); the first holds the whole room at `start`."""
    begin = frames[0].at if frames else created_at
    start = start if start is not None else begin if end is None else min(begin, end)
    end = end if end is not None else max(start, frames[-1].at if frames else start)
    base = [k for k in frames if k.at <= start]
    rest = tuple(k for k in frames if start < k.at <= end)
    if not base:                                       # the run had not begun at `start`: its first frame is whole
        return StudioTimeline(run_id=run_id, start=start, end=end, keyframes=rest)
    agents, stations = {}, {}
    for k in base:
        agents |= {a.agent: a for a in k.agents}
        stations |= {s.station: s for s in k.stations}
    live = tuple(t for t in base[-1].transients if t.at <= start < t.at + timedelta(milliseconds=t.duration_ms))
    head = Keyframe(at=start, seq=base[-1].seq, agents=tuple(agents.values()), stations=tuple(stations.values()),
                    transients=live)
    return StudioTimeline(run_id=run_id, start=start, end=end, keyframes=(head, *rest))


@routes.get("/api/runs/{run}/studio/timeline")
async def run_timeline(request: web.Request) -> web.Response:
    deps = request.app[DEPS]
    run_id = request.match_info["run"]
    if _RUN.fullmatch(run_id) is None:                 # section 3.1: checked before any query
        raise ApiFailure("not_found", "no such run")
    values = _query(request, ("from", "to"))
    start, end = _time(values, "from"), _time(values, "to")
    if start is not None and end is not None and start > end:
        raise ApiFailure("bad_request", "from must not be after to")
    _running(request)
    cache = request.app[TIMELINES]
    async with deps.pool.connection() as conn:
        await conn.execute(SQL_SNAPSHOT)
        row = await (await conn.execute(SQL_RUN, (run_id,))).fetchone()
        if row is None:
            raise ApiFailure("not_found", "no such run")
        project_id, last_seq, created_at = row
        try:
            withheld = await policy.effective_policy(conn, project_id=project_id, run_id=run_id) == "local_only"
        except policy.NotBound:                        # the run went between the two reads
            raise ApiFailure("not_found", "no such run") from None
        key = (run_id, last_seq, withheld)             # the policy is part of the key: a tightening is never served notes
        frames = cache.get(key)
        if frames is not None:
            cache.move_to_end(key)                     # no await since the get: the key is still there
        else:
            events, plans = await read_events(conn, run_id), {run_id: await _plans(conn, run_id)}
    if frames is None:
        frames = await asyncio.to_thread(keyframes, run_id, events, plans, withheld=withheld)
        cache[key] = frames
        while len(cache) > TIMELINE_CACHE:
            cache.popitem(last=False)
    return _json(_window(run_id, frames, start, end, created_at))
