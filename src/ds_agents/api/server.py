"""The api service: its app, headers, errors and start (docs/contracts/M7.md sections 2.1-2.3, 2.6, 2.7; M7-D6, M7-D7,
M7-D8; M7-1).

Ported from ARGUS `webapp/server.py` at 44f7076 (`build_app`, the CSP and the headers on every response, static files with
no index and no symlink), without its bot and tunnel state.

Contract:
- `build_app(deps)` is pure wiring: the `errors` and `auth.middleware` middlewares, the page and its static files, the
  sign-in route and `api.routes.add_routes(app)`. It runs no hook and opens nothing. `setup_modules(app)` calls each route
  module's `setup(app)` hook, in `routes.MODULES`' order; `serve` calls it at the start (the lead's W0g ruling 10).
- Paths (section 2.2; M7-D7): `GET`/`HEAD /` is `static/index.html`; `GET /static/{path}` is a plain file under
  `STATIC_DIR` (`static_file`: no index, no symlink followed, no dot-file, no `..`); `/api/...` is the route tables', and
  an unknown `/api/` path or method is 404 `not_found` in the envelope; any other path is an empty 404 from the api itself.
  There is no health, metrics or docs route.
- Headers (section 2.3), on every response: `CSP` (only the download route may bring its own, section 7.4; it is the
  route the router matched, `auth.is_download`, never a path that looks like it), `nosniff`, `no-referrer`;
  `Cache-Control: no-store` on every `/api/*` answer, whatever the handler set (S2-4); elsewhere `no-cache`
  unless the handler set one, and a versioned vendor file is `immutable`. No CORS header is added here.
- Errors (section 2.6): the body of every non-2xx `/api/*` answer is `ApiError`, one status per code (`STATUS`), 413 for an
  oversized body. A handler raises `ApiFailure(code, message)`; a message never holds a data value, a header, a token or
  initData (M7-D8). A database that is down is 503 `unavailable`; anything else is 500 `internal`, the message "internal
  error". A JSON body is at most `JSON_MAX_BYTES` (section 3.1).
- No log record holds a request's value, by construction (section 1.4 over section 2.6's "logged with a traceback"): an
  unexpected exception is logged as frames and type names only (`_trace`). For it and every exception reachable through
  `__cause__`, `__context__` and an exception group's `exceptions` (up to `TRACE_MAX`, then `...`), the record holds the
  type's qualified name and the stack's frames (file, line, function), and never a message, `args`, a source line, a
  local or `exc_info`: any message may quote the request (`int()`'s does, pydantic's always). A pydantic
  `ValidationError` anywhere in that graph adds `errors=`, the errors' distinct `type`s only (a `loc` may hold a key of the
  input; in first-seen order, up to `TRACE_MAX`, then `...`), and is still 500 `internal`; a route module validates its
  own body (400). The record is bounded: the walk
  ends after `WALK_MAX` steps whatever the graph (then `...`), and an exception is logged with its last `FRAMES_MAX`
  frames (a `...` line before them when there were more). What fails outside the app (`_Protocol.handle_error`) is
  logged the same way. The only records with a traceback's messages are `cli_serve.py`'s critical ones for a service
  that stopped on an unexpected error (`exc_info`): no request is in hand there.
- A request aiohttp's parser refuses (a line or a header over its limit, a bad version or header name) never reaches the
  app. `runner(app)` gives the server a protocol of the api's own for it: an empty 400 with section 2.3's headers and
  `no-store`, and one line naming the error's type. aiohttp's own answer and log record would quote the request's bytes.
  An `Expect` other than `100-continue`, which aiohttp answers before any middleware (417, the header's value in a text
  body, no request line), is refused the same way by the runner's handler: under `/api/` the envelope with `bad_request`,
  elsewhere an empty 400, with section 2.3's headers and the one request line.
- Logging (section 2.7): no access log; one line per request with the method, the route's pattern (never the URL), the
  status and the milliseconds. No line holds a path value, a query string, a header or a body.
- `serve(config)` (section 2.1): the pool (min 1, max 8), `SELECT 1`, the heartbeat (service `api`, `ApiDeps.counters` in
  its detail, read at each beat), each module's hook, then listen on `0.0.0.0:8790`. A stop (SIGINT, SIGTERM) stops
  accepting, ends open streams and closes the pool. No database at the start is `ServeExit(70)`, naming the error's type
  only. Once it runs, a lost database is answered 503 and the pool reconnects by itself.
- This module imports the route tables inside `build_app`, so a route module may import `ApiFailure` from here.
"""
from __future__ import annotations

import asyncio
import importlib.resources
import logging
import os
import re
import signal
import threading
import time
import types
from collections.abc import Awaitable, Callable
from datetime import UTC
from importlib import metadata
from pathlib import Path

import psycopg
from aiohttp import web
from aiohttp.http_exceptions import HttpProcessingError
from psycopg_pool import PoolTimeout
from pydantic import ValidationError

from ds_agents.api import DEPS, ApiConfig, ApiDeps, auth
from ds_agents.api.models import ApiError, ApiErrorBody
from ds_agents.db.pool import conninfo_from_env, make_pool
from ds_agents.health.heartbeats import Heartbeater
from ds_agents.payloads import HeartbeatDetail

__all__ = ["CSP", "HOST", "JSON_MAX_BYTES", "PORT", "STATIC_DIR", "STATUS", "ApiFailure", "ServeExit", "build_app",
           "error_response", "errors", "heartbeater", "runner", "serve", "setup_modules", "static_file"]

log = logging.getLogger("ds_agents.api")

HOST, PORT = "0.0.0.0", 8790           # inside the container (section 2.1); compose publishes it on 127.0.0.1 only
STATIC_DIR = Path(str(importlib.resources.files("ds_agents.api") / "static"))
JSON_MAX_BYTES = 64 * 1024             # section 3.1: a larger JSON body is 413 `bad_request`
OPEN_TIMEOUT_S = 30.0                  # how long the start waits for the pool's first connection
STOP_GRACE_S = 2.0                     # how long a stop waits for open requests before it ends them (streams reconnect)
TRACE_MAX = 32                         # how many exceptions of one failure's graph the log names; past it, `...`
WALK_MAX = 8 * TRACE_MAX               # how many steps that walk takes, repeats included; past it, `...`
FRAMES_MAX = 64                        # how many frames of one exception the log holds: the last ones, after a `...`

# Section 2.3: the eight directives, in this order, joined by one space into one line. 'wasm-unsafe-eval' lets the studio
# engine's module compile, and nothing else (section 30.2; ADR-0017 Decision 5).
CSP = " ".join((
    "default-src 'self';",
    "script-src 'self' 'wasm-unsafe-eval' https://telegram.org/js/telegram-web-app.js;",
    "style-src 'self';",
    "img-src 'self' data:;",
    "connect-src 'self';",
    "frame-ancestors https://web.telegram.org https://*.telegram.org;",
    "base-uri 'none';",
    "form-action 'none'"))
IMMUTABLE = "public, max-age=31536000, immutable"

# Section 2.6: one HTTP status per code; `bad_request` alone has a second one, 413.
STATUS = {"missing_field": 401, "hash_mismatch": 401, "expired": 401, "wrong_user": 403, "policy": 403, "bad_request": 400,
          "not_found": 404, "conflict": 409, "busy": 429, "budget": 409, "unavailable": 503, "internal": 500}

_PART = re.compile(r"[A-Za-z0-9_@+-][A-Za-z0-9._@+-]*")                 # one path segment: never empty, never a dot first
_VENDOR = re.compile(r"(studio/)?vendor/[^/]+@[^/]+/.+")                 # its path changes with its version


class ServeExit(Exception):  # noqa: N818 - an exit, not an error: 70 a lost database (section 2.1)
    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code


# --- errors (section 2.6) ---------------------------------------------------------------------------------------------


def error_response(code: str, message: str, *, status: int | None = None) -> web.Response:
    """The `ApiError` envelope with the code's status; `status=413` only with `bad_request`. `ValueError` otherwise."""
    if code not in STATUS or (status is not None and (code, status) != ("bad_request", 413)):
        raise ValueError(f"no such api error: code {code!r}, status {status!r}")
    body = ApiError(error=ApiErrorBody(code=code, message=message))
    return web.Response(status=status or STATUS[code], text=body.model_dump_json(), content_type="application/json",
                        charset="utf-8")


class ApiFailure(Exception):  # noqa: N818 - an answer, raised by a handler; `errors` turns it into the envelope
    """A handler's refusal: a code of section 2.6 and a message for the owner, which never holds a data value."""

    def __init__(self, code: str, message: str, *, status: int | None = None) -> None:
        super().__init__(code)
        self.response = error_response(code, message, status=status)        # a wrong code or status fails here, loudly


def _route(request: web.Request) -> str:
    resource = request.match_info.route.resource
    return resource.canonical if resource is not None else "-"             # a pattern, never the URL


def _trace(err: BaseException) -> tuple[str, str]:
    """What the log may hold of an unexpected error (see the contract above): a line for each exception's type with a line
    for each of its frames under it, and the distinct `type`s of the pydantic errors in first-seen order (`TRACE_MAX` at
    most, then `...`), joined by a space ("" when there is none)."""
    lines: list[str] = []
    kinds: dict[str, None] = {}                                             # a set that keeps its order
    todo, seen = [err], set()
    for walked, exc in enumerate(todo):                                     # it grows as the walk goes
        if walked == WALK_MAX:                                              # by steps too: it ends should the dedupe not hold
            lines.append("...")
            break
        if id(exc) in seen:
            continue
        if len(seen) == TRACE_MAX:
            lines.append("...")
            break
        seen.add(id(exc))
        lines.append(f"{type(exc).__module__}.{type(exc).__qualname__}")
        frames: list[str] = []
        tb: types.TracebackType | None = exc.__traceback__
        while tb is not None:                                               # by hand: no source line, no local
            frames.append(f'  File "{tb.tb_frame.f_code.co_filename}", line {tb.tb_lineno}, in {tb.tb_frame.f_code.co_qualname}')
            tb = tb.tb_next
        lines += frames if len(frames) <= FRAMES_MAX else ["  ...", *frames[-FRAMES_MAX:]]
        if isinstance(exc, ValidationError):
            found = exc.errors(include_url=False, include_context=False, include_input=False)
            kinds.update(dict.fromkeys(e["type"] for e in found))
        todo += [e for e in (exc.__cause__, exc.__context__) if e is not None]
        if isinstance(exc, BaseExceptionGroup):
            todo += exc.exceptions
    return "\n".join(lines), " ".join([*kinds][:TRACE_MAX] + ["..."] * (len(kinds) > TRACE_MAX))


@web.middleware
async def errors(request: web.Request, handler: Callable[[web.Request], Awaitable[web.StreamResponse]]) -> web.StreamResponse:
    """The outermost middleware: every failure becomes its answer, and each request leaves one log line."""
    started = time.monotonic()
    api = request.path.startswith("/api/")
    try:
        response = await handler(request)
    except ApiFailure as err:
        response = err.response
    except web.HTTPException as err:
        if err.status < 400:
            response = err
        elif not api:
            response = web.Response(status=404)                             # any other path: an empty 404 (M7-D7)
        elif err.status in (404, 405):
            response = error_response("not_found", "no such route")
        elif err.status == 413:
            response = error_response("bad_request", "the request body is larger than 64 KiB", status=413)
        elif err.status < 500:
            response = error_response("bad_request", "the request was refused as malformed")
        else:
            log.error("request failed: method=%s route=%s status=%d", request.method, _route(request), err.status)
            response = error_response("internal", "internal error")
    except (psycopg.OperationalError, PoolTimeout) as err:
        log.error("the database is unavailable: method=%s route=%s error=%s", request.method, _route(request),
                  type(err).__name__)                                       # the type only: a message may name the host
        response = error_response("unavailable", "the database is unavailable; try again shortly") if api \
            else web.Response(status=503)
    except Exception as err:  # noqa: BLE001 - section 2.6's last row: logged by its frames, answered "internal error"
        trace, kinds = _trace(err)                                          # never `exc_info`: a message quotes the request
        log.error("request failed: method=%s route=%s error=%s%s\n%s", request.method, _route(request), type(err).__name__,
                  f" errors={kinds}" if kinds else "", trace)
        response = error_response("internal", "internal error") if api else web.Response(status=500)
    log.info("request method=%s route=%s status=%d ms=%d", request.method, _route(request), response.status,
             int((time.monotonic() - started) * 1000))
    return response


# --- headers (section 2.3) --------------------------------------------------------------------------------------------


async def _headers(request: web.Request, response: web.StreamResponse) -> None:
    headers = response.headers
    if "Content-Security-Policy" not in headers or not auth.is_download(request):
        headers["Content-Security-Policy"] = CSP                           # the download route alone replaces it
    headers["X-Content-Type-Options"] = "nosniff"
    headers["Referrer-Policy"] = "no-referrer"
    if request.path.startswith("/api/"):
        headers["Cache-Control"] = "no-store"                               # no authenticated answer is kept on disk (S2-4)
    else:
        headers.setdefault("Cache-Control", "no-cache")                     # revalidate: a WebView never runs a stale app.js


class _Protocol(web.RequestHandler):
    """What answers a request that never reaches the app (so neither `errors` nor `_headers` sees it)."""

    def handle_error(self, request: web.BaseRequest, status: int = 500, exc: BaseException | None = None,
                     message: str | None = None) -> web.StreamResponse:
        if isinstance(exc, HttpProcessingError):                            # the parser's refusal: its text quotes the request
            log.info("request refused as malformed: status=%d error=%s", status, type(exc).__name__)
        else:                                                               # never `exc_info`: as `errors`, by its frames
            log.error("request failed outside the app: status=%d error=%s\n%s", status, type(exc).__name__,
                      _trace(exc)[0] if exc is not None else "")
        if request.writer.output_size > 0:                                  # as aiohttp's: the connection is broken
            raise ConnectionError("a response is already on the wire")
        response = web.Response(status=status, headers={
            "Content-Security-Policy": CSP, "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer",
            "Cache-Control": "no-store"})
        response.force_close()
        return response


def _expect(handler: Callable[[web.BaseRequest], Awaitable[web.StreamResponse]]
            ) -> Callable[[web.BaseRequest], Awaitable[web.StreamResponse]]:
    """`handler`, with an `Expect` aiohttp does not know refused as a malformed request (see the contract above)."""
    async def handle(request: web.BaseRequest) -> web.StreamResponse:
        started = time.monotonic()
        try:
            return await handler(request)
        except web.HTTPExpectationFailed:       # aiohttp's expect handler alone: `errors` answers whatever a handler raises
            response = error_response("bad_request", "the request was refused as malformed") \
                if request.path.startswith("/api/") else web.Response(status=400)
            log.info("request method=%s route=%s status=%d ms=%d", request.method, _route(request), response.status,
                     int((time.monotonic() - started) * 1000))
            return response                     # the route was resolved, so `_headers` runs when it is prepared

    return handle


class _Server(web.Server):
    def __call__(self) -> web.RequestHandler:
        return _Protocol(self, loop=self._loop, **self._kwargs)


class _Runner(web.AppRunner):
    # aiohttp has no public way to give an Application's server another protocol class; this hook and `_Server`'s two
    # attributes are aiohttp's private names (checked on 3.14.5). The parser-refusal test fails if an upgrade moves them.
    async def _make_server(self) -> web.Server:
        made = await super()._make_server()
        made.__class__ = _Server
        made.request_handler = _expect(made.request_handler)                # each connection's protocol reads it at its start
        return made


def runner(app: web.Application) -> web.AppRunner:
    """The runner `serve` listens with: no access log (section 2.7), and `_Protocol` for what the parser refuses."""
    return _Runner(app, access_log=None, shutdown_timeout=STOP_GRACE_S)


# --- the page and its files (section 2.2) -----------------------------------------------------------------------------


def static_file(root: Path, rel: str) -> Path | None:
    """The plain file `rel` names under `root`, or None: every segment starts with a letter, a digit or one of `_@+-`
    (so no dot-file, no `..`, no empty segment, no backslash, colon or control character), and the path resolves to itself
    (so no symlink or junction on the way, no device name, no other spelling of a name)."""
    parts = rel.split("/")
    if not all(_PART.fullmatch(part) for part in parts):
        return None
    path = root.joinpath(*parts)
    try:
        real, base = path.resolve(strict=True), root.resolve(strict=True)
    except (OSError, ValueError):
        return None
    return path if real == base.joinpath(*parts) and real.is_file() else None


async def _page(request: web.Request) -> web.StreamResponse:
    path = static_file(STATIC_DIR, "index.html")
    if path is None:
        raise web.HTTPNotFound
    return web.FileResponse(path)


async def _static(request: web.Request) -> web.StreamResponse:
    rel = request.match_info["path"]
    path = static_file(STATIC_DIR, rel)
    if path is None:
        raise web.HTTPNotFound
    return web.FileResponse(path, headers={"Cache-Control": IMMUTABLE} if _VENDOR.fullmatch(rel) else None)


# --- the app (section 2.1) --------------------------------------------------------------------------------------------


def build_app(deps: ApiDeps) -> web.Application:
    """Pure wiring: the middlewares, the page and its files, the sign-in route and the route modules' tables."""
    # imported here, so that a route module may import this module (no cycle)
    from ds_agents.api.routes import add_routes

    app = web.Application(middlewares=[errors, auth.middleware], client_max_size=JSON_MAX_BYTES)
    app[DEPS] = deps
    app.on_response_prepare.append(_headers)
    app.router.add_get("/", _page)                       # GET and HEAD
    app.router.add_get("/static/{path:.+}", _static)
    app.add_routes(auth.routes)                          # POST /api/session
    add_routes(app)
    return app


def setup_modules(app: web.Application) -> None:
    """Each route module's `setup(app)` hook, where it has one, in the modules' order (section 3.1; ruling 10)."""
    from ds_agents.api.routes import MODULES

    for module in MODULES:
        hook = getattr(module, "setup", None)
        if hook is not None:
            hook(app)


# --- the heartbeat and the start (sections 2.1, 2.7) ------------------------------------------------------------------


def heartbeater(deps: ApiDeps, started_at: str) -> Heartbeater:
    """The api's heartbeat: `deps.counters` as they are at each beat (F2-5); they restart from 0 with the api."""
    def detail() -> HeartbeatDetail:
        return HeartbeatDetail(version=metadata.version("ds-agents"), pid=os.getpid(), started_at=started_at,
                               counters=dict(deps.counters))

    return Heartbeater(deps.pool, "api", detail=detail)


def _on_signals(stopping: asyncio.Event) -> Callable[[], None]:
    """SIGINT (Ctrl-C) and SIGTERM set `stopping`; returns the function that puts the previous handlers back (as the
    gateway's, gateway/app.py)."""
    if threading.current_thread() is not threading.main_thread():
        return lambda: None
    loop = asyncio.get_running_loop()

    def handler(_signum, _frame) -> None:
        loop.call_soon_threadsafe(stopping.set)

    previous = {sig: signal.signal(sig, handler) for sig in (signal.SIGINT, signal.SIGTERM)}

    def restore() -> None:
        for sig, old in previous.items():
            signal.signal(sig, old)

    return restore


async def serve(config: ApiConfig, *, host: str = HOST, port: int = PORT, stopping: asyncio.Event | None = None) -> None:
    """Run the api until SIGINT, SIGTERM or `stopping` (the tests' stop). `ServeExit(70)` when there is no database."""
    conninfo = conninfo_from_env("DSA_DB_URL")
    stopping = asyncio.Event() if stopping is None else stopping
    restore = _on_signals(stopping)
    pool = make_pool(conninfo, name="api", min_size=1, max_size=8)
    running: web.AppRunner | None = None
    beats: asyncio.Task | None = None
    try:
        deps = ApiDeps(config=config, pool=pool, conninfo=conninfo)
        try:
            await pool.open(wait=True, timeout=OPEN_TIMEOUT_S)
            async with pool.connection() as conn:
                await conn.execute("SELECT 1")
                (now,) = await (await conn.execute("SELECT now()")).fetchone()      # `started_at` is the database's clock
            beater = heartbeater(deps, now.astimezone(UTC).isoformat())
            await beater.beat_once()                                                # the row is there before the api listens
        except (psycopg.OperationalError, PoolTimeout) as err:
            raise ServeExit(70, f"database lost: {type(err).__name__}") from None   # the type only, never the conninfo
        beats = asyncio.create_task(beater.run())
        app = build_app(deps)
        setup_modules(app)
        if static_file(STATIC_DIR, "index.html") is None:
            log.error("the console page is missing from the package (static/index.html): `/` answers 404")
        running = runner(app)
        await running.setup()
        await web.TCPSite(running, host, port).start()
        log.info("api listening on %s:%d", host, port)
        await stopping.wait()
        log.info("api stopping")
    finally:
        if running is not None:
            await running.cleanup()                      # stop accepting, end open streams (clients reconnect)
        if beats is not None:
            beats.cancel()
            await asyncio.gather(beats, return_exceptions=True)
        await pool.close()
        restore()
