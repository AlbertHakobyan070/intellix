"""Sign-in, sessions and local requests (docs/contracts/M7.md sections 2.4, 2.5, 2.9; M7-D3, M7-D4; M7-1).

Ported from ARGUS `webapp/auth.py` at 44f7076 (the initData recipe, the reason codes, the field-names-only refusal line),
with the derived key in place of the bot token and a session in place of initData on every call.

Contract:
- `POST /api/session` (`routes`) is the only route that takes `Authorization: tma <initData>`. Section 2.4's steps, in
  order: the header; a strict parse (a parse error, a byte that is not UTF-8 or a repeated key is `hash_mismatch`;
  no `hash`, `auth_date` or `user` is `missing_field`); the HMAC over every field but `hash`, sorted, joined by a line
  feed (`signature` stays in), keyed with
  k_local when the pairs hold `dsa_local` and with `config.initdata_key` otherwise (C8-3); `dsa_local` must be `1` on a
  local request, else `expired` (S2-6); then one transaction that takes the sessions lock first (FC-7), reads the database's
  `now()` (too old: `expired`; over 300 s ahead: `expired` with its own message, counted and logged as `clock_ahead`, C4-2),
  checks the user (`wrong_user`, 403), refuses an `auth_date` not later than the last `/logout`'s mark (S2-5) and inserts
  the session: `sha256(token)`, `now()` plus the TTL, `local` true only for an accepted `dsa_local` (S3-4).
- `middleware` checks `Authorization: Bearer <token>` on every `/api/*` request but that route and a download that carries
  a signature and no header (section 7.4: its route checks the signature). A download is a request the router matched to
  `DOWNLOAD_ROUTE` (`is_download`), never a path that looks like one: an encoded slash is routed elsewhere.
  No header, a malformed one, `tma`, no row, a revoked or expired row, or a local session's token on a request that is
  not local (C7-3): 401 `expired`. Another user's
  row: 403 `wrong_user`. It stores `Owner` in `request["owner"]`. `session_owner` is the same check for a stream's timer.
- `is_local(request)` is section 2.9's rule: a loopback `Host` and none of the nine proxy headers; either alone fails closed.
- A sign-in refusal logs `session refused: <code> fields=<names>` (names only, sorted, at most 10, `?` for one that is not
  `[a-z_]{1,32}`) and adds 1 to `auth_refused:<code>`. No value, header, token or key is logged or put in a message.
- Keys: k_local is `tag_key.derive(config.tag_key, tag_key.LOCAL)`; this module has no HMAC of its own for a tag-key use.
  `sign_init_data` signs fields by the same recipe (for `dsa console open` and the tests).
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re
import secrets
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import parse_qsl, urlencode

from aiohttp import web

from ds_agents import tag_key
from ds_agents.api import DEPS, ApiConfig, ApiDeps
from ds_agents.api.models import ApiError, ApiErrorBody, SessionOut

__all__ = ["CLOCK_AHEAD_MESSAGE", "DOWNLOAD_ROUTE", "PROXY_HEADERS", "AuthError", "Owner", "check_string", "init_data_hash",
           "is_download", "is_local", "middleware", "routes", "session_owner", "sign_in", "sign_init_data"]

log = logging.getLogger("ds_agents.api")

CLOCK_AHEAD_S = 300                    # section 2.4 step 5: a clock skew cannot stretch initData's hour (C3-3)
CLOCK_AHEAD_MESSAGE = "initData is dated ahead of the database clock: check Docker's clock against the PC's"
MESSAGES = {
    "missing_field": "sign-in data is missing or incomplete",
    "hash_mismatch": "sign-in data failed its signature check",
    "expired": "the session or its sign-in data has expired",
    "wrong_user": "this console belongs to another Telegram user",
}
PROXY_HEADERS = ("Cf-Ray", "Cf-Connecting-Ip", "Cf-Visitor", "X-Forwarded-For", "X-Forwarded-Host", "X-Forwarded-Proto",
                 "X-Real-Ip", "Forwarded", "Via")                         # section 2.9: any one makes a request not local

# One transaction, the lock first: `/logout` takes the same lock first (section 2.5; FC-7).
SQL_LOCK = "SELECT pg_advisory_xact_lock(hashtextextended('dsa:sessions', 0))"
SQL_NOW = "SELECT now()"
SQL_MARK = "SELECT max(revoked_at) FROM core.sessions WHERE user_id = %s"
SQL_INSERT = ("INSERT INTO core.sessions (token_sha256, user_id, expires_at, local) "
              "VALUES (%s, %s, now() + %s * interval '1 second', %s) RETURNING expires_at")
SQL_CHECK = "SELECT user_id, expires_at, expires_at > now(), revoked, local FROM core.sessions WHERE token_sha256 = %s"

_HASH = re.compile(r"[0-9a-f]{64}")                                       # `compare_digest` takes ASCII-only `str`
_AUTH_DATE = re.compile(r"[0-9]{1,12}")
_FIELD_NAME = re.compile(r"[a-z_]{1,32}")
_LOCAL_HOST = re.compile(r"(127\.0\.0\.1|localhost|\[::1\])(:[0-9]{1,5})?", re.IGNORECASE)
_BEARER = re.compile(r"Bearer ([A-Za-z0-9_-]{43})")                      # `secrets.token_urlsafe(32)`
DOWNLOAD_ROUTE = "/api/artifacts/{ref}/download"                          # section 3.1's pattern, as the router names it


class AuthError(Exception):
    """A refusal: its code (401, or 403 for `wrong_user`), the names of the fields present and, for step 5's future
    `auth_date`, the reason `clock_ahead`. It never carries a value."""

    def __init__(self, code: str, fields: Iterable[str] = (), *, reason: str | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.fields = tuple(fields)
        self.reason = reason

    @property
    def status(self) -> int:
        return 403 if self.code == "wrong_user" else 401

    @property
    def message(self) -> str:
        return CLOCK_AHEAD_MESSAGE if self.reason == "clock_ahead" else MESSAGES[self.code]

    def response(self) -> web.Response:
        body = ApiError(error=ApiErrorBody(code=self.code, message=self.message))
        return web.Response(status=self.status, text=body.model_dump_json(), content_type="application/json", charset="utf-8")


@dataclass(frozen=True)
class Owner:                           # request["owner"] (section 2.5)
    user_id: int
    expires_at: datetime
    token_sha256: str
    local: bool


@dataclass(frozen=True)
class InitData:                        # what steps 2 to 4 accept; the transaction judges the rest
    auth_date: int
    user: str
    local: bool
    fields: tuple[str, ...]


# --- local requests (section 2.9) -------------------------------------------------------------------------------------


def is_local(request: web.Request) -> bool:
    """True only when the one `Host` header's host is `127.0.0.1`, `localhost` or `[::1]` (any port) and no proxy header is
    present. Both signals come from the request, so section 3.5 also needs a local session."""
    hosts = request.headers.getall("Host", [])
    if len(hosts) != 1 or _LOCAL_HOST.fullmatch(hosts[0]) is None:
        return False
    return not any(name in request.headers for name in PROXY_HEADERS)


# --- initData (section 2.4 steps 2 to 4; M7-D3) -----------------------------------------------------------------------


def check_string(pairs: Iterable[tuple[str, str]]) -> str:
    """Every received field but `hash` (so `signature` is in), sorted by key, joined by a line feed."""
    return "\n".join(f"{k}={v}" for k, v in sorted(pairs) if k != "hash")


def init_data_hash(pairs: Iterable[tuple[str, str]], key: bytes) -> str:
    return hmac.new(key, check_string(pairs).encode(), hashlib.sha256).hexdigest()


def sign_init_data(fields: Mapping[str, object], key: bytes) -> str:
    """initData for `fields` (a dict value is JSON-encoded, as Telegram's `user` is), signed by the recipe with `key`: k_local
    for `dsa console open` (section 2.8), a test key in the tests. The api itself signs nothing."""
    pairs = [(k, json.dumps(v, separators=(",", ":")) if isinstance(v, dict) else str(v)) for k, v in fields.items()]
    return urlencode([*pairs, ("hash", init_data_hash(pairs, key))])


def parse_init_data(raw: str, config: ApiConfig, *, local_request: bool) -> InitData:
    """Steps 2 to 4: the parse, the HMAC and the `dsa_local` rule; `AuthError` on a refusal."""
    try:
        raw.encode()                                                      # a header's raw high byte arrives as a lone surrogate
        pairs = parse_qsl(raw, keep_blank_values=True, strict_parsing=True)
    except ValueError:                                                    # UnicodeEncodeError is one
        raise AuthError("hash_mismatch") from None
    fields = tuple(k for k, _ in pairs)
    data = dict(pairs)
    if len(data) != len(pairs):                                           # a repeated key
        raise AuthError("hash_mismatch", fields)
    if not all(name in data for name in ("hash", "auth_date", "user")):
        raise AuthError("missing_field", fields)
    local = "dsa_local" in data                                           # whatever its value: checked with k_local only
    key = tag_key.derive(config.tag_key, tag_key.LOCAL) if local else config.initdata_key
    given = data["hash"]
    if _HASH.fullmatch(given) is None or not hmac.compare_digest(init_data_hash(pairs, key).encode(), given.encode()):
        raise AuthError("hash_mismatch", fields)
    if local and not (data["dsa_local"] == "1" and local_request):       # step 4 (S2-6)
        raise AuthError("expired", fields)
    if _AUTH_DATE.fullmatch(data["auth_date"]) is None:                   # signed, yet no date to judge (ARGUS's code)
        raise AuthError("missing_field", fields)
    return InitData(auth_date=int(data["auth_date"]), user=data["user"], local=local, fields=fields)


def _user_id(raw: str) -> int | None:
    """Step 6: `user` is JSON with an integer `id`; None when it is not."""
    try:
        user = json.loads(raw)
    except ValueError:
        return None
    found = user.get("id") if isinstance(user, dict) else None
    return found if type(found) is int else None


async def between_mark_and_insert() -> None:
    """Nothing: the seam between step 7 and step 8 where the race test holds a sign-in (FC-7)."""


async def sign_in(deps: ApiDeps, raw: str, *, local_request: bool) -> SessionOut:
    """Steps 2 to 9 for the initData `raw`: the new session's token and expiry, or `AuthError` with nothing written."""
    config = deps.config
    init = parse_init_data(raw, config, local_request=local_request)
    async with deps.pool.connection() as conn, conn.transaction():        # a refusal rolls back; nothing was written
        await conn.execute(SQL_LOCK)                                      # step 5: the first statement
        (now,) = await (await conn.execute(SQL_NOW)).fetchone()
        age = now.timestamp() - init.auth_date
        if age > config.initdata_max_age_s:
            raise AuthError("expired", init.fields)
        if -age > CLOCK_AHEAD_S:
            raise AuthError("expired", init.fields, reason="clock_ahead")
        user_id = _user_id(init.user)                                     # step 6
        if user_id is None:
            raise AuthError("missing_field", init.fields)
        if user_id != config.owner_id:
            raise AuthError("wrong_user", init.fields)
        (mark,) = await (await conn.execute(SQL_MARK, (config.owner_id,))).fetchone()
        if mark is not None and init.auth_date <= mark.timestamp():       # step 7: issued before the last /logout (S2-5)
            raise AuthError("expired", init.fields)
        await between_mark_and_insert()
        token = secrets.token_urlsafe(32)                                 # step 8
        digest = hashlib.sha256(token.encode()).hexdigest()
        inserted = await conn.execute(SQL_INSERT, (digest, config.owner_id, config.session_ttl_s, init.local))
        (expires_at,) = await inserted.fetchone()
    return SessionOut(token=token, expires_at=expires_at)


def _count(deps: ApiDeps, name: str) -> None:
    deps.counters[name] = deps.counters.get(name, 0) + 1


def _refuse(deps: ApiDeps, err: AuthError) -> web.Response:
    """The refusal line and counter of section 2.4: field names only (ARGUS api.py:94-101)."""
    names = ",".join(sorted({name if _FIELD_NAME.fullmatch(name) else "?" for name in err.fields})[:10])
    if err.reason is None:
        log.info("session refused: %s fields=%s", err.code, names)
    else:
        log.info("session refused: %s reason=%s fields=%s", err.code, err.reason, names)
    _count(deps, f"auth_refused:{err.reason or err.code}")
    return err.response()


routes = web.RouteTableDef()


@routes.post("/api/session")
async def create_session(request: web.Request) -> web.Response:
    deps = request.app[DEPS]
    header = request.headers.get("Authorization", "")
    try:
        if not header.startswith("tma "):                                 # step 1
            raise AuthError("missing_field")
        out = await sign_in(deps, header[4:], local_request=is_local(request))
    except AuthError as err:
        return _refuse(deps, err)
    _count(deps, "sessions_created")
    return web.Response(status=201, text=out.model_dump_json(), content_type="application/json", charset="utf-8")


# --- sessions (section 2.5) -------------------------------------------------------------------------------------------


async def session_owner(deps: ApiDeps, token_sha256: str, *, local_request: bool) -> Owner:
    """The check's query for one session: its `Owner`, or `AuthError`. A stream re-runs it on its timer (S2-10)."""
    async with deps.pool.connection() as conn:
        row = await (await conn.execute(SQL_CHECK, (token_sha256,))).fetchone()
    if row is None:
        raise AuthError("expired")
    user_id, expires_at, live, revoked, local = row
    if revoked or not live or (local and not local_request):             # a local session answers only a local request
        raise AuthError("expired")
    if user_id != deps.config.owner_id:                                   # the variable changed
        raise AuthError("wrong_user")
    return Owner(user_id=user_id, expires_at=expires_at, token_sha256=token_sha256, local=local)


def is_download(request: web.Request) -> bool:
    """True when the router matched the request to the download route. The decoded path is never asked: `x%2Fdownload` is
    one segment to the router, which gives it to another route."""
    resource = request.match_info.route.resource
    return resource is not None and resource.canonical == DOWNLOAD_ROUTE


def _unchecked(request: web.Request) -> bool:
    """The two requests the Bearer check leaves to their route: the sign-in, and a download that brings a signature and no
    `Authorization` (section 7.4: the download route verifies it and finds no `request["owner"]`)."""
    if request.method == "POST" and request.path == "/api/session":
        return True
    return (request.method in ("GET", "HEAD") and is_download(request)
            and "sig" in request.query and "Authorization" not in request.headers)


@web.middleware
async def middleware(request: web.Request, handler: Callable[[web.Request], Awaitable[web.StreamResponse]]) -> web.StreamResponse:
    if not request.path.startswith("/api/") or _unchecked(request):
        return await handler(request)
    found = _BEARER.fullmatch(request.headers.get("Authorization", ""))   # `tma` here is 401 `expired` too
    try:
        if found is None:
            raise AuthError("expired")
        digest = hashlib.sha256(found.group(1).encode()).hexdigest()
        request["owner"] = await session_owner(request.app[DEPS], digest, local_request=is_local(request))
    except AuthError as err:
        return err.response()
    return await handler(request)
