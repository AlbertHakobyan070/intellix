"""Test support for the api (docs/contracts/M7.md section 13, M7-1): the app over fakes, two distinct test keys (R8-6) and
`sign_init_data()` (C8-3).

- `INITDATA_KEY` and `TAG_KEY` are sentinels, never a real key; `K_LOCAL`, `K_GATE` and `K_DOWNLOAD` derive from `TAG_KEY`
  through `tag_key.derive`, never an HMAC of this module's own.
- `sign_init_data(fields)` signs Telegram's initData with `INITDATA_KEY`, and one that holds `dsa_local` with `K_LOCAL`
  (section 2.4 step 3); `key=` signs with another key, for the refusals.
- `FakeDb` stands in for the pool: it answers exactly `api.auth`'s five statements over a dict of sessions and a clock the
  test sets (the fake database clock); any other statement fails the test.
- `make_app(deps, extra)` is the app the tests drive: `server.build_app(deps)`, plus a test's own routes.
- `leaks(caplog, values)` names the secrets found in any log record: the keys as hex and as a bytes repr, and each value given.
"""
from __future__ import annotations

import contextlib
import hashlib
from collections.abc import AsyncIterator, Iterable
from datetime import UTC, datetime, timedelta
from typing import Any

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from ds_agents import tag_key
from ds_agents.api import ApiConfig, ApiDeps, auth, server
from ds_agents.db.pool import make_pool

INITDATA_KEY = bytes.fromhex("1d" * 31 + "a7")          # the test DSA_INITDATA_KEY
TAG_KEY = bytes.fromhex("7a" * 31 + "c3")               # the test DSA_TAG_KEY: distinct from it (R8-6)
OTHER_KEY = bytes.fromhex("0b" * 32)                    # another bot's key
K_LOCAL = tag_key.derive(TAG_KEY, tag_key.LOCAL)
K_GATE = tag_key.derive(TAG_KEY, tag_key.GATE)
K_DOWNLOAD = tag_key.derive(TAG_KEY, tag_key.DOWNLOAD)
KEYS = (INITDATA_KEY, TAG_KEY, K_LOCAL, K_GATE, K_DOWNLOAD)

OWNER_ID = 4242
NOW = datetime(2026, 6, 1, 10, 0, 0, tzinfo=UTC)        # the fake database clock's start
LOCAL_HOST = "127.0.0.1:8794"
EDGE_HOST = "console.example.invalid"


def config(**over: Any) -> ApiConfig:
    return ApiConfig(**{"initdata_key": INITDATA_KEY, "tag_key": TAG_KEY, "owner_id": OWNER_ID, "public_url": None} | over)


def init_fields(auth_date: int | None = None, user_id: int = OWNER_ID, **more: Any) -> dict[str, Any]:
    """Telegram's fields: a query id, the user (with a name, a sentinel value) and auth_date (the fake clock's now)."""
    when = int(NOW.timestamp()) if auth_date is None else auth_date
    return {"query_id": "AAH-sentinel-query", "user": {"id": user_id, "first_name": "ZQX-Sentinel"}, "auth_date": when} | more


def local_fields(auth_date: int | None = None, user_id: int = OWNER_ID, **more: Any) -> dict[str, Any]:
    """`dsa console open`'s fields (section 2.8): auth_date, dsa_local=1 and the user's id."""
    when = int(NOW.timestamp()) if auth_date is None else auth_date
    return {"auth_date": when, "dsa_local": 1, "user": {"id": user_id}} | more


def sign_init_data(fields: dict[str, Any] | None = None, *, key: bytes | None = None) -> str:
    fields = init_fields() if fields is None else fields
    if key is None:
        key = K_LOCAL if "dsa_local" in fields else INITDATA_KEY
    return auth.sign_init_data(fields, key)


def sha(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


# --- the fake pool ----------------------------------------------------------------------------------------------------


class _Cursor:
    def __init__(self, rows: list[tuple]) -> None:
        self._rows = rows

    async def fetchone(self) -> tuple | None:
        return self._rows[0] if self._rows else None


class _Conn:
    def __init__(self, db: FakeDb) -> None:
        self._db = db

    @contextlib.asynccontextmanager
    async def transaction(self) -> AsyncIterator[None]:
        yield

    async def execute(self, sql: str, params: tuple = ()) -> _Cursor:
        db = self._db
        db.statements.append(sql)
        if sql == auth.SQL_LOCK:
            return _Cursor([(None,)])
        if sql == auth.SQL_NOW:
            return _Cursor([(db.now,)])
        if sql == auth.SQL_MARK:
            marks = [s["revoked_at"] for s in db.sessions.values() if s["user_id"] == params[0] and s["revoked_at"]]
            return _Cursor([(max(marks, default=None),)])
        if sql == auth.SQL_INSERT:
            digest, user_id, ttl, local = params
            expires_at = db.now + timedelta(seconds=ttl)
            db.sessions[digest] = {"user_id": user_id, "created_at": db.now, "expires_at": expires_at, "revoked": False,
                                   "revoked_at": None, "local": local}
            return _Cursor([(expires_at,)])
        if sql == auth.SQL_CHECK:
            s = db.sessions.get(params[0])
            return _Cursor([(s["user_id"], s["expires_at"], s["expires_at"] > db.now, s["revoked"], s["local"])] if s else [])
        raise AssertionError(f"FakeDb: a statement api.auth does not own: {sql!r}")


class FakeDb:
    """The pool's surface `api.auth` uses: `connection()` as an async context manager, `transaction()`, `execute`."""

    def __init__(self, now: datetime = NOW) -> None:
        self.now = now
        self.sessions: dict[str, dict[str, Any]] = {}
        self.statements: list[str] = []

    @contextlib.asynccontextmanager
    async def connection(self) -> AsyncIterator[_Conn]:
        yield _Conn(self)

    def logout(self, user_id: int = OWNER_ID) -> None:
        """Section 2.5's revocation, with the fake clock as both the database's and the message's date."""
        for s in self.sessions.values():
            if s["user_id"] == user_id and not s["revoked"] and s["expires_at"] > self.now:
                s.update(revoked=True, revoked_at=self.now)


# --- the app ----------------------------------------------------------------------------------------------------------


def make_deps(db: Any = None, conninfo: str = "", **over: Any) -> ApiDeps:
    return ApiDeps(config=config(**over), pool=FakeDb() if db is None else db, conninfo=conninfo)


def make_app(deps: ApiDeps, extra: Iterable[web.RouteDef] = ()) -> web.Application:
    """The app under test, `server.build_app(deps)`; `extra` adds a test's own routes."""
    app = server.build_app(deps)
    app.add_routes(extra)
    return app


def probe_routes() -> web.RouteTableDef:
    """A Bearer route for the tests: it answers what the middleware stored in `request["owner"]`."""
    routes = web.RouteTableDef()

    @routes.get("/api/probe")
    async def probe(request: web.Request) -> web.Response:
        owner = request["owner"]
        return web.json_response({"user_id": owner.user_id, "local": owner.local, "token_sha256": owner.token_sha256,
                                  "expires_at": owner.expires_at.isoformat()})

    return routes


@contextlib.asynccontextmanager
async def client_for(deps: ApiDeps, extra: Iterable[web.RouteDef] = ()) -> AsyncIterator[TestClient]:
    served = TestServer(make_app(deps, extra))
    await served.start_server(access_log=None)          # as `server.serve` runs it: aiohttp's access log is off (section 2.7)
    async with TestClient(served) as client:
        yield client


@contextlib.asynccontextmanager
async def pg_deps(pg_dsn: str, **over: Any) -> AsyncIterator[ApiDeps]:
    """Deps over a real pool on the test's clone, as `dsa_api` (the role the service's login has)."""
    conninfo = pg_dsn + " options='-c role=dsa_api'"
    pool = make_pool(conninfo, name="api-test", min_size=1, max_size=4)
    await pool.open()
    try:
        yield ApiDeps(config=config(**over), pool=pool, conninfo=conninfo)
    finally:
        await pool.close()


# --- secrets in logs --------------------------------------------------------------------------------------------------


def key_forms(key: bytes) -> tuple[str, ...]:
    return (key.hex(), key.hex().upper(), repr(key), repr(key)[2:-1])


def leaks(caplog: Any, values: Iterable[str] = ()) -> list[str]:
    """What a log record gave away: `<logger>: <which>` for each key form and each value found in a record's text. It reads
    the setup and call phases' records, so a fixture may call it at teardown (where `caplog.records` is the empty list of
    the teardown phase)."""
    wanted = {f"key {i} form {j}": form for i, key in enumerate(KEYS) for j, form in enumerate(key_forms(key))}
    wanted |= {f"value {i}": value for i, value in enumerate(values)}
    found = []
    for record in [*caplog.get_records("setup"), *caplog.get_records("call")]:
        text = "\n".join((record.getMessage(), repr(record.args), str(record.exc_text)))
        found += [f"{record.name}: {name}" for name, value in wanted.items() if value and value in text]
    return found
