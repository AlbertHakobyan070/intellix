"""The run stream, the polling route and the home stream (docs/contracts/M7.md sections 3.2 and 5; M7-D12; M7-3).

Contract:
- `GET /api/runs/{run}/stream` (section 5.1) answers `text/event-stream; charset=utf-8`, uncompressed (`no-store` is the
  server's, section 2.3). The first bytes are `retry: 2000\\n\\n`; then one frame per event of the run in `seq` order, from
  `Last-Event-ID + 1` (absent: 0): `id: <seq>`, `event: <kind>`, `data: <one EventView as compact JSON on one line>`.
  A `Last-Event-ID` above the run's `last_seq` gets `event: reset` with `data: {"last_seq": <n>}`, then frames from
  `n + 1`. The source is `events.listen.follow` on a dedicated connection (`ApiDeps.conninfo`), so the stream has no gap.
  There is no end event: a finished run keeps its stream (M4b-D10).
- `GET /api/stream` (section 5.3) is a state stream: after `retry`, frames of `event: home` with `data:` one `HomeView`
  as compact JSON on one line, and no `id` (a `Last-Event-ID` is not read). The view is built by `routes.core.home_view`,
  looked up at each build (F2-5: the one builder of both Home routes). The stream takes its place under the cap, then
  its listener listens, then the first view is built, all before the body starts: its frame comes at once, nothing
  after that build is missed, and a listener or a builder that fails then is the middleware's 503 or 500. It is
  built again `DEBOUNCE_S` after a hint of `notifications` (hints inside that second start no other) and at least every
  `HOME_S`, and sent only when `plan.canonical.digest` of the view without `at` changed. A builder that fails later ends
  the body like any other failure (below); no frame is ever sent in a failed view's place.
- `notifications(conninfo)` gives the hints: a dedicated connection that LISTENs on `run_events` and `gates`, one hint
  once it listens and one per batch of notifications. A payload is never read.
- Every stream (`_stream`; the home stream of section 5.3 is served by it too): `: hb\\n\\n` whenever `HEARTBEAT_S` pass
  with nothing written; a check every `CHECK_S` from the stream's start, whatever was written (S2-10), which re-runs
  `auth.session_owner` with the opening request's `is_local` answer and then the stream's own `recheck` (the run stream
  re-reads its effective policy, section 4; the home stream has none: its builder reads what it shows at each build);
  the body's end `RECYCLE_S` after the open. A due check comes before a ready
  frame, and a frame is one write, so the body always ends at a frame boundary. A session that is revoked, expired or
  unknown ends the body; the reconnect gets its 401. The server does not cancel the handler of a client that went away
  (`server.runner`), so a stream looks at its transport at least every `GONE_S` and gives its place back. A write is
  given `WRITE_S`: a client that reads nothing for that long is cut (its connection aborted) and its place given back,
  so a reader that stalls cannot keep a stream from its check, its recycle or the stop.
- A body ends cleanly (so the client reconnects at once, section 5.4) only at the recycle, at the server's stop and when
  the session ended or the run is gone (the reconnect gets the 401 or the 404). Every other failure cuts the connection
  (a frame is one write, and no clean end follows), so the client counts a failure and backs off; it is logged by its
  type's name. A source is started before the body: a run stream's `follow` that fails inside `START_S`, or Home's
  listener or first build whenever they fail, is the middleware's 503 `unavailable` for a connection failure and
  500 `internal` otherwise, and no body starts.
- At most `config.max_streams` streams of every kind are open per api: one more is 429 `busy` and adds 1 to
  `streams_refused`. `streams_open` is the number open now. `setup(app)` makes the set of open streams (`STREAMS`) and
  ends them when the server stops; the handlers need it (the server's start calls it, section 2.1).
- `GET /api/runs/{run}/events?after=&limit=&poll=` (section 5.2) answers `EventPage`: the events with `seq > after`
  (default 0), at most `limit` (default 200, 1 to 500), and the run's `last_seq`, read in one snapshot. `poll` is `ios`,
  `quick_tunnel` or `failures` and adds 1 to `live_polling:<poll>`; without it the route counts nothing.
- Section 4 on every frame and page: each event is `policy.event_view(row, <the run's effective policy>)`, the policy
  from `policy.effective_policy`; this module implements none of that rule.
- Refusals before the body starts are `server.ApiFailure`: 404 `not_found` for a malformed or unknown run (the id is
  matched before any query), 400 `bad_request` for a bad `Last-Event-ID`, `after`, `limit` or `poll`, with a fixed message
  that names the field and never the value. Once the body has started nothing is raised to the middleware (above).
- These routes write nothing and append no event (M7-D26). No log line holds a run id, a header or a query value.
- `follow`, `notifications` and `clock` are module attributes: the tests put fake sources and a fake clock in their place.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from typing import Any

from aiohttp import web
from psycopg import sql

from ds_agents.api import DEPS, ApiDeps, auth, policy
from ds_agents.api.models import DataPolicy, EventPage
from ds_agents.api.routes import core
from ds_agents.api.server import ApiFailure
from ds_agents.db.pool import connect
from ds_agents.events.listen import EventRow, follow, read_events
from ds_agents.plan import canonical

__all__ = ["CHECK_S", "DEBOUNCE_S", "HEARTBEAT_S", "HOME_S", "RECYCLE_S", "START_S", "STREAMS", "WRITE_S", "clock",
           "notifications", "routes", "setup"]

log = logging.getLogger("ds_agents.api")

RETRY = b"retry: 2000\n\n"             # section 5.1: the first bytes of every stream
HEARTBEAT = b": hb\n\n"
HEARTBEAT_S = 15.0                     # of silence
CHECK_S = 15.0                         # the session check's timer, from the stream's start (section 2.5; S2-10)
RECYCLE_S = 30 * 60.0                  # the body ends this long after the open; the client reconnects at once
GONE_S = 1.0                           # how often a quiet stream looks whether its client is still there
WRITE_S = 15.0                         # a write that takes longer has a reader that stopped reading: its stream is cut
START_S = 0.1                          # how long a run stream's open waits for its source's first step to fail
HOME_S = 15.0                          # section 5.3: Home is built again at least this often
DEBOUNCE_S = 1.0                       # and this long after a notification, once for all that come meanwhile
HOME_CHANNELS = ("run_events", "gates")                # 0002_functions.sql's append_event, 0003_triggers.sql's gate trigger
HOME_APPLICATION_NAME = "dsa-api-home"
LIMIT_DEFAULT, LIMIT_MAX = 200, 500    # section 5.2
POLL_REASONS = ("ios", "quick_tunnel", "failures")     # section 2.7's counter names: `live_polling:<reason>`

SQL_RUN = "SELECT project_id, last_seq FROM core.runs WHERE id = %s"
SQL_SNAPSHOT = "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"     # a page's events and `last_seq` agree

_RUN_ID = re.compile(r"run_[0-9A-HJKMNP-TV-Z]{26}")    # core.runs' CHECK (0001_core_tables.sql)
_NUMBER = re.compile(r"[0-9]{1,18}")                   # a non-negative integer that fits a bigint
# Fixed texts (section 2.6): a message names the field, never the value.
_BAD = {"Last-Event-ID": "Last-Event-ID must be a non-negative integer",
        "after": "after must be a non-negative integer",
        "limit": f"limit must be an integer from 1 to {LIMIT_MAX}",
        "poll": "poll must be ios, quick_tunnel or failures"}

STREAMS: web.AppKey[set[asyncio.Event]] = web.AppKey("streams", set)   # one stop event per open stream

routes = web.RouteTableDef()


class _Clock:
    """The streams' time: a monotonic `now()` and a `wait` that returns when a future is done or `seconds` have passed."""

    now = staticmethod(time.monotonic)

    @staticmethod
    async def wait(futures: set[asyncio.Future], seconds: float) -> None:
        await asyncio.wait(futures, timeout=max(seconds, 0.0), return_when=asyncio.FIRST_COMPLETED)


clock = _Clock()


def setup(app: web.Application) -> None:
    """The module's hook (section 3.1): the set of open streams, each ended at a frame boundary when the server stops."""
    app[STREAMS] = set()
    app.on_shutdown.append(_end_streams)


async def _end_streams(app: web.Application) -> None:
    for stop in app[STREAMS]:
        stop.set()


def _count(deps: ApiDeps, name: str) -> None:
    deps.counters[name] = deps.counters.get(name, 0) + 1


# --- what a request names ---------------------------------------------------------------------------------------------


def _one(values: Mapping[str, str], name: str) -> str | None:
    """The one value of the header or query field `name`, None when it is absent; 400 when it is repeated."""
    found = values.getall(name, [])                      # type: ignore[attr-defined]  # a multidict
    if len(found) > 1:
        raise ApiFailure("bad_request", _BAD[name])
    return found[0] if found else None


def _number(raw: str | None, name: str, *, default: int) -> int:
    if raw is None:
        return default
    if _NUMBER.fullmatch(raw) is None:
        raise ApiFailure("bad_request", _BAD[name])
    return int(raw)


def _run_id(request: web.Request) -> str:
    run_id = request.match_info["run"]
    if _RUN_ID.fullmatch(run_id) is None:                # section 3.1: checked before any query
        raise ApiFailure("not_found", "no such run")
    return run_id


async def _run(conn: Any, run_id: str) -> tuple[str, int, DataPolicy]:
    """The run's project, its `last_seq` and its effective policy (section 4), or 404. This module's own lookup."""
    row = await (await conn.execute(SQL_RUN, (run_id,))).fetchone()
    if row is None:
        raise ApiFailure("not_found", "no such run")
    try:
        return row[0], row[1], await policy.effective_policy(conn, project_id=row[0], run_id=run_id)
    except policy.NotBound:                              # the run went between the two reads
        raise ApiFailure("not_found", "no such run") from None


# --- a stream (sections 5.1, 5.3) -------------------------------------------------------------------------------------


async def _next(source: AsyncIterator[Any]) -> Any:
    return await anext(source)


class _Gone(Exception):
    """The client went away, or read nothing for `WRITE_S`."""


async def _send(sending: Awaitable[Any]) -> None:
    """`sending` (the response's `prepare` or a `write`), given `WRITE_S`: a reader that stalls must not keep the stream
    from its checks, its recycle and its stop (S2-10)."""
    try:
        async with asyncio.timeout(WRITE_S):
            await sending
    except (ConnectionError, TimeoutError):
        raise _Gone from None


async def _stream(request: web.Request, source: AsyncIterator[Any], frame: Callable[[Any], bytes], *, first: bytes = b"",
                  recheck: Callable[[], Awaitable[None]] | None = None, patient: bool = False) -> web.StreamResponse:
    """One SSE body: `RETRY`, `first`, then `frame(item)` for each item of `source`, with the heartbeat, the session check
    (then `recheck`), the recycle and the cap of the module's contract. `source` is started before the body: a failure of
    its first step inside `START_S` (`patient`: however long that step takes) is raised. It is closed when the body ends."""
    deps, streams = request.app[DEPS], request.app[STREAMS]
    if len(streams) >= deps.config.max_streams:          # no await between this and the add below
        _count(deps, "streams_refused")
        raise ApiFailure("busy", "too many live streams are open; try again shortly")
    owner, local = request["owner"], auth.is_local(request)
    stop = asyncio.Event()
    streams.add(stop)
    deps.counters["streams_open"] = len(streams)
    response = web.StreamResponse()
    response.content_type, response.charset = "text/event-stream", "utf-8"
    pending = asyncio.ensure_future(_next(source))
    halted = asyncio.ensure_future(stop.wait())
    started = cut = False
    try:
        # ponytail: `follow` does not say when it listens, so a run stream's source gets `START_S` to fail; one that
        # fails later is a cut body (the client backs off, but its first byte keeps it from polling). Exact for Home.
        await asyncio.wait({pending, halted}, timeout=None if patient else START_S, return_when=asyncio.FIRST_COMPLETED)
        if pending.done() and (err := pending.exception()) is not None:
            raise err                                    # before the body: the middleware's answer, so the client backs off
        started = True
        await _send(response.prepare(request))
        await _send(response.write(RETRY + first))
        opened = written = clock.now()
        next_check = opened + CHECK_S
        while True:
            now = clock.now()
            if now >= next_check:                        # before any frame that is ready (S2-10)
                await auth.session_owner(deps, owner.token_sha256, local_request=local)
                if recheck is not None:
                    await recheck()
                while next_check <= now:
                    next_check += CHECK_S
            if now >= opened + RECYCLE_S or halted.done() or request.transport is None:
                break                                    # the recycle, the server's stop, or the client went away
            if pending.done():
                await _send(response.write(frame(pending.result())))     # one write: the body never ends inside a frame
                pending = asyncio.ensure_future(_next(source))
            elif now >= written + HEARTBEAT_S:
                await _send(response.write(HEARTBEAT))
            else:
                await clock.wait({pending, halted},
                                 min(next_check, opened + RECYCLE_S, written + HEARTBEAT_S, now + GONE_S) - now)
                continue
            written = clock.now()
    except (auth.AuthError, policy.NotBound):
        if not started:
            raise
        # the session ended, or the run is gone: a clean end, and the reconnect is told
    except _Gone:
        cut = True
    except Exception as err:  # noqa: BLE001 - once the body has started nothing is raised to the middleware
        if not started:
            raise
        cut = True
        resource = request.match_info.route.resource     # the type's name only: a message may quote data
        log.error("stream ended on an error: route=%s error=%s", resource.canonical if resource else "-", type(err).__name__)
    finally:
        streams.discard(stop)
        deps.counters["streams_open"] = len(streams)
        for task in (pending, halted):
            task.cancel()
        await asyncio.gather(pending, halted, return_exceptions=True)
        await source.aclose()                            # type: ignore[attr-defined]  # follow's dedicated connection
    if not cut:
        try:
            await _send(response.write_eof())            # a clean end, bounded like every write (section 5.4)
        except _Gone:
            cut = True
    if cut and request.transport is not None:            # no clean end: the client counts a failure and backs off
        request.transport.abort()                        # not `close`: that waits for a reader that does not read
    return response


@routes.get("/api/runs/{run}/stream")
async def run_stream(request: web.Request) -> web.StreamResponse:
    deps = request.app[DEPS]
    run_id = _run_id(request)
    last_id = _number(_one(request.headers, "Last-Event-ID"), "Last-Event-ID", default=0)
    async with deps.pool.connection() as conn:
        project_id, last_seq, current = await _run(conn, run_id)

    async def recheck() -> None:                         # at each check: a tightened project withholds from here on
        nonlocal current
        async with deps.pool.connection() as conn:
            current = await policy.effective_policy(conn, project_id=project_id, run_id=run_id)

    def frame(row: EventRow) -> bytes:
        view = policy.event_view(row, current).model_dump(mode="json")
        return f"id: {row.seq}\nevent: {row.kind}\ndata: {json.dumps(view, separators=(',', ':'))}\n\n".encode()

    # above `last_seq` (a database restored from a backup): the client drops its timeline and reads on from `last_seq`
    first = b'event: reset\ndata: {"last_seq": %d}\n\n' % last_seq if last_id > last_seq else b""
    return await _stream(request, follow(deps.conninfo, run_id, after_seq=min(last_id, last_seq)), frame, first=first,
                         recheck=recheck)


# --- Home (section 5.3) -----------------------------------------------------------------------------------------------


async def notifications(conninfo: str) -> AsyncIterator[None]:
    """Hints that Home may have changed; see the module docstring. It never ends by itself; closing it closes the connection."""
    conn = await connect(conninfo, autocommit=True, application_name=HOME_APPLICATION_NAME)
    try:
        for channel in HOME_CHANNELS:
            await conn.execute(sql.SQL("LISTEN {}").format(sql.Identifier(channel)))
        while True:
            yield None                                   # the first: it listens, so nothing is missed from here on
            async for _ in conn.notifies(stop_after=1):  # the generator must end: it keeps the connection locked
                pass
    finally:
        await conn.close()


async def _home(deps: ApiDeps) -> tuple[bytes, str]:
    """Home now, as its frame, and the digest of the view without `at` (what "changed" means)."""
    async with deps.pool.connection() as conn:
        view = (await core.home_view(conn, deps)).model_dump(mode="json")     # looked up at each build: M7-2a's, or a test's
    frame = f"event: home\ndata: {json.dumps(view, separators=(',', ':'))}\n\n".encode()
    del view["at"]
    return frame, canonical.digest(view)


async def _homes(deps: ApiDeps) -> AsyncIterator[bytes]:
    """Home's frames: the first once the listener listens (so nothing after that build is missed); then Home is built
    `DEBOUNCE_S` after a hint and at least every `HOME_S`, and yielded when its digest changed."""
    hints = notifications(deps.conninfo)
    hint: asyncio.Future | None = None
    try:
        await anext(hints)
        frame, last = await _home(deps)
        yield frame
        while True:
            end = clock.now() + HOME_S
            while (left := end - clock.now()) > 0:
                hint = hint or asyncio.ensure_future(_next(hints))
                await clock.wait({hint}, left)
                if hint.done():
                    hint.result()                        # a listener that failed ends the stream, never silently
                    hint = None
                    end = min(end, clock.now() + DEBOUNCE_S)     # the first of a burst sets the time; the rest are taken
            frame, digest = await _home(deps)
            if digest != last:
                last = digest
                yield frame
    finally:
        if hint is not None:
            hint.cancel()
            await asyncio.gather(hint, return_exceptions=True)
        await hints.aclose()                             # type: ignore[attr-defined]  # the dedicated connection


@routes.get("/api/stream")
async def home_stream(request: web.Request) -> web.StreamResponse:
    # `patient`: the first frame is awaited before the body, so a listener or a builder that fails then is answered
    return await _stream(request, _homes(request.app[DEPS]), bytes, patient=True)


# --- polling (section 5.2) --------------------------------------------------------------------------------------------


@routes.get("/api/runs/{run}/events")
async def run_events(request: web.Request) -> web.Response:
    deps = request.app[DEPS]
    run_id = _run_id(request)
    after = _number(_one(request.query, "after"), "after", default=0)
    limit = _number(_one(request.query, "limit"), "limit", default=LIMIT_DEFAULT)
    poll = _one(request.query, "poll")
    if not 1 <= limit <= LIMIT_MAX:
        raise ApiFailure("bad_request", _BAD["limit"])
    if poll is not None:
        if poll not in POLL_REASONS:
            raise ApiFailure("bad_request", _BAD["poll"])
        _count(deps, f"live_polling:{poll}")             # the named degradation's record (section 5.5; FC-6)
    async with deps.pool.connection() as conn:
        await conn.execute(SQL_SNAPSHOT)
        _, last_seq, current = await _run(conn, run_id)
        rows = await read_events(conn, run_id, after_seq=after, limit=limit)
    page = EventPage(events=tuple(policy.event_view(row, current) for row in rows), last_seq=last_seq)
    return web.Response(text=page.model_dump_json(), content_type="application/json", charset="utf-8")
