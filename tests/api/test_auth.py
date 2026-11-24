"""Sign-in, sessions, `is_local` and `ApiConfig.from_env` (docs/contracts/M7.md sections 2.1, 2.4, 2.5, 2.9, 3.5, 8.4, 12.3;
M7-1's acceptance, section 13).

ARGUS's auth tests are ported (tests/test_webapp_auth.py:86-145 at 44f7076): a changed field, another bot's key, an old
`auth_date`, the wrong user, each missing field, a repeated key, a refusal line with field names and no value. Every test runs
with the log at DEBUG, and the autouse `watch` fixture fails it when a record holds a key (the two test keys and k_gate,
k_download and k_local, as hex and as a bytes repr; C8-4) or a value the test named (initData, its values, a token). The
hermetic tests drive the app over `support.FakeDb`, whose clock the test sets; the `pg` ones run as `dsa_api` on a clone, and
`/logout`'s statements as `dsa_gateway` (S2-5, FC-7)."""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import re
from datetime import timedelta
from urllib.parse import parse_qsl, quote, urlencode

import psycopg
import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from yarl import URL

from ds_agents import tag_key
from ds_agents.api import ApiConfig, ApiConfigError, ApiDeps, auth
from tests.api import support
from tests.api.support import (
    EDGE_HOST,
    INITDATA_KEY,
    K_LOCAL,
    LOCAL_HOST,
    NOW,
    OTHER_KEY,
    OWNER_ID,
    TAG_KEY,
    FakeDb,
    client_for,
    init_fields,
    local_fields,
    make_deps,
    pg_deps,
    probe_routes,
    sha,
    sign_init_data,
)

T0 = int(NOW.timestamp())
CLOCK_AHEAD = "initData is dated ahead of the database clock: check Docker's clock against the PC's"


@pytest.fixture(autouse=True)
def watch(caplog):
    """Every record at DEBUG; at the end no record holds a key or a value the test appended (initData, tokens)."""
    caplog.set_level(logging.DEBUG)
    values: list[str] = []
    yield values
    assert support.leaks(caplog, values) == []


def test_the_watch_itself_names_a_key_or_a_value_in_a_record(caplog):
    """The check behind `watch` bites: each key form and a named value, in a message or its arguments, at DEBUG."""
    logger = logging.getLogger("ds_agents.api")
    assert support.leaks(caplog, ["ZQX-value"]) == []
    logger.debug("a %s", "ZQX-value")
    logger.debug("hex %s", K_LOCAL.hex())
    logger.info("repr %r", TAG_KEY)
    logger.debug("config %s", {"key": INITDATA_KEY})
    found = support.leaks(caplog, ["ZQX-value"])
    assert len(found) >= 4 and all(name.startswith("ds_agents.api: ") for name in found)
    assert {name.split(": ")[1].split(" form")[0] for name in found} == {"value 0", "key 2", "key 1", "key 0"}
    caplog.clear()


def secret_parts(raw: str) -> list[str]:
    """The initData and each of its values a log could repeat: the hash, the user JSON, the query id (plain and URL-encoded)."""
    values = [v for _, v in parse_qsl(raw, keep_blank_values=True) if len(v) > 12]
    return [raw, *values, *(quote(v) for v in values)]


def api_lines(caplog) -> list[str]:
    """The api's lines but the server's one line per request (section 2.7; tests/api/test_server.py reads those)."""
    lines = [r.getMessage() for r in caplog.records if r.name == "ds_agents.api"]
    return [line for line in lines if not line.startswith("request method=")]


async def post(client, watch, raw: str | None, *, scheme: str = "tma", **headers: str):
    """`POST /api/session`: (status, body). The TestClient's own Host is `127.0.0.1:<port>`: local unless a header says not."""
    if raw is not None:
        watch += secret_parts(raw)
        headers["Authorization"] = f"{scheme} {raw}"
    r = await client.post("/api/session", headers=headers)
    body = await r.json()
    if r.status == 201:
        watch.append(body["token"])
    return r.status, body


async def refused(client, watch, raw: str | None, **headers: str) -> tuple[int, str]:
    status, body = await post(client, watch, raw, **headers)
    assert set(body) == {"error"} and set(body["error"]) == {"code", "message"}
    return status, body["error"]["code"]


async def probe(client, token: str | None, *, scheme: str = "Bearer", **headers: str):
    if token is not None:
        headers["Authorization"] = f"{scheme} {token}"
    r = await client.get("/api/probe", headers=headers)
    return r.status, await r.json()


def without(raw: str, name: str) -> str:
    return urlencode([(k, v) for k, v in parse_qsl(raw, keep_blank_values=True) if k != name])


# --- the recipe (section 2.4 steps 2-3; M7-D3) ----------------------------------------------------------------------------


def test_the_check_string_is_every_field_but_hash_sorted_and_joined_by_a_line_feed():
    """An independent computation of the recipe, so `support.sign_init_data` (which calls `auth.sign_init_data`) cannot hide
    a wrong check string."""
    pairs = [("user", '{"id":7}'), ("auth_date", "1700000000"), ("signature", "sig-value"), ("chat_type", ""), ("hash", "x")]
    check = 'auth_date=1700000000\nchat_type=\nsignature=sig-value\nuser={"id":7}'
    assert auth.check_string(pairs) == check
    assert auth.init_data_hash(pairs, INITDATA_KEY) == hmac.new(INITDATA_KEY, check.encode(), hashlib.sha256).hexdigest()
    raw = auth.sign_init_data({"user": {"id": 7}, "auth_date": 1700000000, "signature": "sig-value", "chat_type": ""}, OTHER_KEY)
    signed = dict(parse_qsl(raw, keep_blank_values=True))
    assert signed.pop("hash") == hmac.new(OTHER_KEY, check.encode(), hashlib.sha256).hexdigest()
    assert signed == {"user": '{"id":7}', "auth_date": "1700000000", "signature": "sig-value", "chat_type": ""}


def test_k_local_is_the_helpers_derivation_and_the_statements_are_the_contracts():
    assert K_LOCAL == hmac.new(TAG_KEY, b"dsa:local:v1", "sha256").digest() != INITDATA_KEY
    assert auth.SQL_LOCK == "SELECT pg_advisory_xact_lock(hashtextextended('dsa:sessions', 0))"
    assert auth.SQL_CHECK == ("SELECT user_id, expires_at, expires_at > now(), revoked, local FROM core.sessions "
                              "WHERE token_sha256 = %s")
    assert auth.SQL_MARK == "SELECT max(revoked_at) FROM core.sessions WHERE user_id = %s"


async def test_a_valid_init_data_mints_a_session_stored_as_its_sha256(watch):
    db = FakeDb()
    deps = make_deps(db)
    async with client_for(deps, probe_routes()) as client:
        r = await client.post("/api/session", headers={"Authorization": "tma " + sign_init_data()})
        body = await r.json()
        assert r.status == 201 and r.content_type == "application/json" and r.charset == "utf-8"
        assert set(body) == {"token", "expires_at"} and re.fullmatch(r"[A-Za-z0-9_-]{43}", body["token"])
        watch.append(body["token"])
        assert db.sessions == {sha(body["token"]): {
            "user_id": OWNER_ID, "created_at": NOW, "expires_at": NOW + timedelta(hours=12), "revoked": False,
            "revoked_at": None, "local": False}}
        assert body["expires_at"] == "2026-06-01T22:00:00Z"
        assert db.statements[0] == auth.SQL_LOCK                          # step 5: the transaction's first statement (FC-7)
        assert deps.counters == {"sessions_created": 1}
        assert await probe(client, body["token"]) == (200, {
            "user_id": OWNER_ID, "local": False, "token_sha256": sha(body["token"]),
            "expires_at": (NOW + timedelta(hours=12)).isoformat()})


async def test_blank_values_are_kept_in_the_check_string(watch):
    async with client_for(make_deps()) as client:
        assert (await post(client, watch, sign_init_data(init_fields(start_param="", chat_type=""))))[0] == 201


async def test_a_changed_field_is_a_hash_mismatch(watch):
    async with client_for(make_deps()) as client:
        raw = sign_init_data().replace("AAH-sentinel", "AAH-changed")
        assert await refused(client, watch, raw) == (401, "hash_mismatch")


async def test_another_bots_key_is_a_hash_mismatch(watch):
    async with client_for(make_deps()) as client:
        assert await refused(client, watch, sign_init_data(init_fields(), key=OTHER_KEY)) == (401, "hash_mismatch")
        assert await refused(client, watch, sign_init_data(init_fields(), key=TAG_KEY)) == (401, "hash_mismatch")
        assert await refused(client, watch, sign_init_data(init_fields(), key=K_LOCAL)) == (401, "hash_mismatch")


async def test_signature_validates_in_the_check_string_and_fails_when_left_out(watch):
    """M7-D3: `signature` stays in the check string."""
    fields = init_fields(signature="ZQX-sentinel-signature-value")
    async with client_for(make_deps()) as client:
        assert (await post(client, watch, sign_init_data(fields)))[0] == 201
        unsigned = {k: v for k, v in fields.items() if k != "signature"}
        left_out = sign_init_data(unsigned) + "&signature=ZQX-sentinel-signature-value"     # the hash covers no signature
        assert await refused(client, watch, left_out) == (401, "hash_mismatch")


@pytest.mark.parametrize("given", ["%C3%A9", "a" * 63, "a" * 65, "A" * 64, "", "g" * 64, "a" * 64 + "%0A"])
async def test_a_hash_that_is_not_64_lowercase_hex_is_a_mismatch_never_a_500(watch, given):
    raw = without(sign_init_data(), "hash") + "&hash=" + given
    async with client_for(make_deps()) as client:
        assert await refused(client, watch, raw) == (401, "hash_mismatch")


async def test_an_uppercase_copy_of_the_right_hash_is_a_mismatch(watch):
    raw = sign_init_data()
    right = dict(parse_qsl(raw))["hash"]
    async with client_for(make_deps()) as client:
        assert await refused(client, watch, without(raw, "hash") + "&hash=" + right.upper()) == (401, "hash_mismatch")


@pytest.mark.parametrize("drop", ["hash", "auth_date", "user"])
async def test_each_missing_field(watch, drop):
    fields = init_fields()
    raw = without(sign_init_data(fields), "hash") if drop == "hash" else sign_init_data(
        {k: v for k, v in fields.items() if k != drop})
    async with client_for(make_deps()) as client:
        assert await refused(client, watch, raw) == (401, "missing_field")


@pytest.mark.parametrize("fields", [
    init_fields(auth_date="soon"), init_fields(auth_date=""), init_fields(auth_date="-5"), init_fields(auth_date="1" * 13),
    init_fields() | {"user": "not json"}, init_fields() | {"user": {"name": "x"}}, init_fields() | {"user": {"id": "4242"}},
    init_fields() | {"user": {"id": True}}, init_fields() | {"user": {"id": 4242.0}}, init_fields() | {"user": "[4242]"}])
async def test_a_signed_but_unreadable_auth_date_or_user_is_a_missing_field(watch, fields):
    async with client_for(make_deps()) as client:
        assert await refused(client, watch, sign_init_data(fields)) == (401, "missing_field")


async def test_no_header_or_another_scheme_is_a_missing_field(watch):
    deps = make_deps()
    async with client_for(deps) as client:
        assert await refused(client, watch, None) == (401, "missing_field")
        for scheme in ("Bearer", "TMA", "tma\t"):
            status, body = await post(client, watch, sign_init_data(), scheme=scheme)
            assert (status, body["error"]["code"]) == (401, "missing_field")
        r = await client.post("/api/session", headers={"Authorization": "tma"})
        assert (r.status, (await r.json())["error"]["code"]) == (401, "missing_field")
    assert deps.counters == {"auth_refused:missing_field": 5} and deps.pool.sessions == {}


async def test_a_repeated_key_or_a_string_that_does_not_parse_is_a_hash_mismatch(watch):
    raw = sign_init_data()
    async with client_for(make_deps()) as client:
        assert await refused(client, watch, raw + "&auth_date=" + str(T0)) == (401, "hash_mismatch")
        assert await refused(client, watch, raw + "&hash=" + dict(parse_qsl(raw))["hash"]) == (401, "hash_mismatch")
        assert await refused(client, watch, raw + "&novalue") == (401, "hash_mismatch")        # strict_parsing
        assert await refused(client, watch, "&&") == (401, "hash_mismatch")


async def test_the_wrong_user_is_403_and_user_id_0_is_never_the_owner(watch):
    db = FakeDb()
    async with client_for(make_deps(db)) as client:
        assert await refused(client, watch, sign_init_data(init_fields(user_id=7))) == (403, "wrong_user")
        assert await refused(client, watch, sign_init_data(init_fields(user_id=0))) == (403, "wrong_user")
    assert db.sessions == {}


# --- the database clock (section 2.4 step 5; C3-3, C4-2) -----------------------------------------------------------------


async def test_an_old_auth_date_is_expired_against_the_database_clock(watch):
    db = FakeDb()
    async with client_for(make_deps(db)) as client:
        assert await refused(client, watch, sign_init_data(init_fields(auth_date=T0 - 3601))) == (401, "expired")
        assert (await post(client, watch, sign_init_data(init_fields(auth_date=T0 - 3600))))[0] == 201
        db.now = NOW + timedelta(days=400)                     # the host's clock plays no part: only the database's does
        assert (await post(client, watch, sign_init_data(init_fields(auth_date=T0 + 400 * 86400 - 5))))[0] == 201


async def test_the_same_init_data_gives_two_tokens_and_is_expired_at_3601_s(watch):
    db = FakeDb()
    raw = sign_init_data()
    async with client_for(make_deps(db)) as client:
        (one, first), (two, second) = await post(client, watch, raw), await post(client, watch, raw)
        assert (one, two) == (201, 201) and first["token"] != second["token"]
        assert set(db.sessions) == {sha(first["token"]), sha(second["token"])}
        db.now = NOW + timedelta(seconds=3600)
        assert (await post(client, watch, raw))[0] == 201
        db.now = NOW + timedelta(seconds=3601)
        assert await refused(client, watch, raw) == (401, "expired")
    assert len(db.sessions) == 3


async def test_a_shorter_max_age_setting_is_the_limit(watch):
    async with client_for(make_deps(initdata_max_age_s=60)) as client:
        assert await refused(client, watch, sign_init_data(init_fields(auth_date=T0 - 61))) == (401, "expired")
        assert (await post(client, watch, sign_init_data(init_fields(auth_date=T0 - 60))))[0] == 201


async def test_an_auth_date_301_s_ahead_is_refused_as_clock_ahead_and_299_s_ahead_signs_in(watch, caplog):
    deps = make_deps()
    async with client_for(deps) as client:
        assert await refused(client, watch, sign_init_data(init_fields(auth_date=T0 - 3601))) == (401, "expired")
        assert deps.counters == {"auth_refused:expired": 1}
        caplog.clear()
        status, body = await post(client, watch, sign_init_data(init_fields(auth_date=T0 + 301)))
        assert (status, body) == (401, {"error": {"code": "expired", "message": CLOCK_AHEAD}})
        assert deps.counters == {"auth_refused:expired": 1, "auth_refused:clock_ahead": 1}
        assert api_lines(caplog) == ["session refused: expired reason=clock_ahead fields=auth_date,hash,query_id,user"]
        assert "301" not in caplog.text                                                   # a fixed word, never the skew
        for ahead in (299, 300):
            assert (await post(client, watch, sign_init_data(init_fields(auth_date=T0 + ahead))))[0] == 201
        assert deps.counters == {"auth_refused:expired": 1, "auth_refused:clock_ahead": 1, "sessions_created": 2}


# --- the refusal line (section 2.4; ARGUS api.py:94-101) -------------------------------------------------------------------


@pytest.mark.parametrize("make,status,code", [
    (lambda: sign_init_data().replace("AAH-sentinel", "AAH-changed"), 401, "hash_mismatch"),
    (lambda: sign_init_data(init_fields(auth_date=T0 - 4000)), 401, "expired"),
    (lambda: sign_init_data(init_fields(user_id=7)), 403, "wrong_user"),
    (lambda: without(sign_init_data(), "user"), 401, "missing_field"),
])
async def test_a_refusal_logs_its_code_and_the_field_names_and_no_value(watch, caplog, make, status, code):
    raw = make()
    deps = make_deps()
    async with client_for(deps) as client:
        got, body = await post(client, watch, raw)
    assert (got, body["error"]["code"]) == (status, code)
    names = ",".join(sorted(k for k, _ in parse_qsl(raw)))
    assert api_lines(caplog) == [f"session refused: {code} fields={names}"]
    assert deps.counters == {f"auth_refused:{code}": 1}
    logged = caplog.text
    assert raw not in logged and "ZQX" not in logged and "AAH-" not in logged and str(T0)[:6] not in logged
    assert not any(v in logged or v in body["error"]["message"] for _, v in parse_qsl(raw) if len(v) > 4)
    assert "tma" not in logged and "Authorization" not in logged


async def test_a_newline_in_a_field_name_cannot_forge_a_log_line(watch, caplog):
    async with client_for(make_deps()) as client:
        raw = "a%0AFAKE%20LOG%20LINE%20INFO%20root%3A%20injected=1&hash=x&auth_date=1"
        assert await refused(client, watch, raw) == (401, "missing_field")
    assert api_lines(caplog) == ["session refused: missing_field fields=?,auth_date,hash"]


async def test_field_names_are_capped_at_ten_and_a_long_or_odd_name_is_a_question_mark(watch, caplog):
    names = [f"f{c}" for c in "abcdefghijklmn"]
    raw = "&".join(f"{n}=1" for n in [*reversed(names), "x" * 33, "Upper", "d1git"])
    async with client_for(make_deps()) as client:
        assert await refused(client, watch, raw) == (401, "missing_field")
    assert api_lines(caplog) == ["session refused: missing_field fields=?,fa,fb,fc,fd,fe,ff,fg,fh,fi"]


# --- is_local (section 2.9) ----------------------------------------------------------------------------------------------

PROXY_HEADERS = ("Cf-Ray", "Cf-Connecting-Ip", "Cf-Visitor", "X-Forwarded-For", "X-Forwarded-Host", "X-Forwarded-Proto",
                 "X-Real-Ip", "Forwarded", "Via")


def request_with(headers: dict[str, str] | list[tuple[str, str]]) -> web.Request:
    return make_mocked_request("GET", "/api/me", headers=headers)


@pytest.mark.parametrize("host", ["127.0.0.1:8794", "localhost:8794", "[::1]:8794", "127.0.0.1", "localhost", "[::1]",
                                  "127.0.0.1:80", "LOCALHOST:8794"])
def test_is_local_for_a_loopback_host_with_no_proxy_header(host):
    assert auth.is_local(request_with({"Host": host})) is True


@pytest.mark.parametrize("header", PROXY_HEADERS)
def test_is_local_is_false_with_any_one_proxy_header(header):
    assert auth.PROXY_HEADERS == PROXY_HEADERS
    for name in (header, header.lower(), header.upper()):
        for value in ("1", ""):
            assert auth.is_local(request_with({"Host": "127.0.0.1:8794", name: value})) is False


@pytest.mark.parametrize("host", [
    "console.example.invalid", "api:8790", "127.0.0.1.example.invalid", "localhost.example.invalid:8794", "127.0.0.2:8794",
    "::1", "[::1", "[::2]:8794", "0.0.0.0:8794", "127.0.0.1:", "127.0.0.1:8794:1", "127.0.0.1:port", "user@127.0.0.1",
    "127.0.0.1 ", "127.0.0.1:8794, console.example.invalid", "", "127.0.0.1:123456"])
def test_is_local_is_false_for_any_other_host(host):
    assert auth.is_local(request_with({"Host": host})) is False


def test_is_local_is_false_with_no_host_or_two():
    assert auth.is_local(request_with({})) is False
    assert auth.is_local(request_with([("Host", "127.0.0.1:8794"), ("Host", "127.0.0.1:8794")])) is False


# --- the desktop initData (sections 2.4 steps 3, 4 and 8, 2.8; S2-6, S3-4, C8-1, C8-3) ------------------------------------


async def test_the_desktop_init_data_signs_in_only_on_a_local_request_and_its_session_is_local(watch):
    db = FakeDb()
    raw = sign_init_data(local_fields())
    async with client_for(make_deps(db)) as client:
        assert await refused(client, watch, raw, **{"Host": LOCAL_HOST, "Cf-Ray": "8f0-EVN"}) == (401, "expired")
        assert await refused(client, watch, raw, Host=EDGE_HOST) == (401, "expired")
        assert await refused(client, watch, raw, Host="api:8790") == (401, "expired")
        assert db.sessions == {}
        status, body = await post(client, watch, raw, Host=LOCAL_HOST)
        assert status == 201 and db.sessions[sha(body["token"])]["local"] is True


async def test_the_desktop_fields_signed_with_the_initdata_key_are_a_hash_mismatch_even_when_local(watch):
    """C8-3: a `dsa_local` initData is checked with k_local only, so no holder of the bot token can sign one."""
    db = FakeDb()
    async with client_for(make_deps(db)) as client:
        for key in (INITDATA_KEY, TAG_KEY, OTHER_KEY):
            raw = sign_init_data(local_fields(), key=key)
            assert await refused(client, watch, raw, Host=LOCAL_HOST) == (401, "hash_mismatch")
        telegram_like = sign_init_data(init_fields(dsa_local=1), key=INITDATA_KEY)
        assert await refused(client, watch, telegram_like, Host=LOCAL_HOST) == (401, "hash_mismatch")
    assert db.sessions == {}


@pytest.mark.parametrize("value", ["0", "", "true", "11", " 1"])
async def test_a_dsa_local_that_is_not_1_is_expired_even_when_local_and_signed_with_k_local(watch, value):
    db = FakeDb()
    async with client_for(make_deps(db)) as client:
        raw = sign_init_data(local_fields(dsa_local=value))
        assert await refused(client, watch, raw, Host=LOCAL_HOST) == (401, "expired")
    assert db.sessions == {}


async def test_a_telegram_init_data_mints_a_session_that_is_not_local_whatever_the_headers(watch):
    db = FakeDb()
    async with client_for(make_deps(db)) as client:
        for headers in ({"Host": LOCAL_HOST}, {"Host": EDGE_HOST, "Cf-Ray": "8f0-EVN"}, {"Host": "localhost:8794"}):
            status, body = await post(client, watch, sign_init_data(), **headers)
            assert status == 201 and db.sessions[sha(body["token"])]["local"] is False


async def test_the_probes_init_data_is_wrong_user_when_local_and_expired_otherwise_and_mints_nothing(watch):
    """Section 2.8's `--probe` (C8-1): user id 0, signed with k_local; no credential on any request."""
    db = FakeDb()
    raw = sign_init_data(local_fields(user_id=0))
    async with client_for(make_deps(db)) as client:
        assert await refused(client, watch, raw, Host=LOCAL_HOST) == (403, "wrong_user")
        assert await refused(client, watch, raw, **{"Host": LOCAL_HOST, "Cf-Ray": "8f0-EVN"}) == (401, "expired")
        assert await refused(client, watch, raw, Host=EDGE_HOST) == (401, "expired")
    assert db.sessions == {}


# --- the Bearer check (section 2.5; C7-3) --------------------------------------------------------------------------------


async def test_a_local_sessions_token_answers_only_a_local_request_and_a_telegram_one_answers_both(watch):
    async with client_for(make_deps(), probe_routes()) as client:
        _, local = await post(client, watch, sign_init_data(local_fields()), Host=LOCAL_HOST)
        _, remote = await post(client, watch, sign_init_data(), Host=EDGE_HOST)
        status, owner = await probe(client, local["token"], Host=LOCAL_HOST)
        assert status == 200 and owner["local"] is True
        for headers in ({"Host": LOCAL_HOST, "Cf-Ray": "8f0-EVN"}, {"Host": EDGE_HOST}):
            status, body = await probe(client, local["token"], **headers)
            assert (status, body["error"]["code"]) == (401, "expired")
            status, owner = await probe(client, remote["token"], **headers)
            assert status == 200 and owner["local"] is False
        assert (await probe(client, remote["token"], Host=LOCAL_HOST))[0] == 200


async def test_no_header_a_malformed_one_tma_and_an_unknown_token_are_401_expired(watch):
    deps = make_deps()
    async with client_for(deps, probe_routes()) as client:
        _, session = await post(client, watch, sign_init_data())
        token = session["token"]
        assert (await probe(client, token))[0] == 200
        tries = [(None, "Bearer"), (token, "bearer"), (token, "Token"), (token + "x", "Bearer"), (token[:-1], "Bearer"),
                 (token + " x", "Bearer"), ("x" * 43, "Bearer"), (sign_init_data(), "tma"), (token, "tma"), ("", "Bearer")]
        for value, scheme in tries:
            status, body = await probe(client, value, scheme=scheme)
            assert (status, body["error"]["code"]) == (401, "expired"), (value, scheme)
    assert deps.counters == {"sessions_created": 1}                        # section 2.4's counters are the sign-in's


async def test_a_revoked_or_expired_session_is_401_and_another_users_is_403(watch):
    db = FakeDb()
    async with client_for(make_deps(db), probe_routes()) as client:
        tokens = [(await post(client, watch, sign_init_data()))[1]["token"] for _ in range(3)]
        db.sessions[sha(tokens[0])]["revoked"] = True
        db.sessions[sha(tokens[1])]["user_id"] = 7                         # the owner variable changed
        for token, expected in zip(tokens, [(401, "expired"), (403, "wrong_user")], strict=False):
            status, body = await probe(client, token)
            assert (status, body["error"]["code"]) == expected
        assert (await probe(client, tokens[2]))[0] == 200
        db.now = NOW + timedelta(hours=12)                                 # expires_at > now() is false at the instant
        status, body = await probe(client, tokens[2])
        assert (status, body["error"]["code"]) == (401, "expired")


async def test_logout_revokes_the_sessions_and_refuses_the_same_init_data_from_then_on(watch):
    """S2-5 over the fake: the mark is the newest `revoked_at`; an `auth_date` not later than it is expired."""
    db = FakeDb()
    raw = sign_init_data()
    async with client_for(make_deps(db), probe_routes()) as client:
        _, session = await post(client, watch, raw)
        db.now = NOW + timedelta(seconds=10)
        db.logout()
        assert (await probe(client, session["token"]))[0] == 401
        assert await refused(client, watch, raw) == (401, "expired")
        assert await refused(client, watch, sign_init_data(init_fields(auth_date=T0 + 10))) == (401, "expired")
        assert (await post(client, watch, sign_init_data(init_fields(auth_date=T0 + 11))))[0] == 201


async def test_every_api_route_but_the_sign_in_refuses_tma_and_no_header(watch):
    """ARGUS's `test_every_api_route_requires_auth`, over the app's own route table: it covers each route a package adds."""
    deps = make_deps()
    app = support.make_app(deps, probe_routes())
    raw = sign_init_data()
    watch += secret_parts(raw)
    walked = []
    async with support.TestClient(support.TestServer(app)) as client:
        for route in app.router.routes():
            info = route.resource.get_info()
            path = re.sub(r"\{[^}]+\}", "x", info.get("path") or info["formatter"])
            method = "GET" if route.method == "*" else route.method
            if not path.startswith("/api/") or (method, path) == ("POST", "/api/session"):
                continue
            walked.append((method, path))
            for headers in ({}, {"Authorization": "tma " + raw}):
                r = await client.request(method, path, headers=headers)
                assert r.status == 401, (method, path)
                if method != "HEAD":
                    assert (await r.json())["error"]["code"] == "expired", (method, path)
        for method, path in (("GET", "/api/none"), ("POST", "/api/session/"), ("GET", "/api/session"), ("PUT", "/api/session")):
            r = await client.request(method, path, headers={"Authorization": "tma " + raw})
            assert r.status == 401 and (await r.json())["error"]["code"] == "expired", (method, path)
    assert ("GET", "/api/probe") in walked and deps.pool.sessions == {}


async def test_only_a_download_with_a_signature_and_no_header_passes_the_middleware_unchecked(watch, monkeypatch):
    """Section 2.5's one other exception (section 7.4): the download route checks the signature itself (M7-6)."""
    monkeypatch.setattr("ds_agents.api.routes.artifacts.routes", web.RouteTableDef())   # B-3: M7-6's routes shadow the probe's
    routes = web.RouteTableDef()

    @routes.get("/api/artifacts/{ref:.+}/download")
    async def download(request: web.Request) -> web.Response:
        return web.json_response({"owner": "owner" in request})

    @routes.get("/api/artifacts/{ref:.+}")
    async def card(request: web.Request) -> web.Response:
        return web.json_response({"owner": "owner" in request})

    async with client_for(make_deps(), routes) as client:
        _, session = await post(client, watch, sign_init_data())
        bearer = {"Authorization": "Bearer " + session["token"]}
        r = await client.get("/api/artifacts/p/r/s/n/download?exp=1&sig=abc")
        assert (r.status, await r.json()) == (200, {"owner": False})
        r = await client.get("/api/artifacts/p/r/s/n/download", headers=bearer)
        assert (r.status, await r.json()) == (200, {"owner": True})
        for path, headers in (("/api/artifacts/p/r/s/n/download", {}), ("/api/artifacts/p/r/s/n?sig=abc", {}),
                              ("/api/artifacts/p/r/s/n/download?sig=abc", {"Authorization": "Bearer " + "x" * 43}),
                              ("/api/artifacts/p/r/s/n/download?sig=abc", {"Authorization": "tma x"}),
                              ("/api/artifacts/p/download/more?sig=abc", {}), ("/api/artifacts/p/downloadx?sig=abc", {})):
            assert (await client.get(path, headers=headers)).status == 401, (path, headers)
        assert (await client.post("/api/artifacts/p/r/s/n/download?sig=abc")).status == 401


@pytest.mark.parametrize("target", ["/api/artifacts/abc%2Fdownload?sig=x", "/api/artifacts/abc%2Fdownload?exp=1&sig=x&inline=1",
                                    "/api/artifacts/a/b%2Fdownload?sig=x", "/api/artifacts/abc%2fdownload?sig=x"])
async def test_an_encoded_slash_never_takes_another_route_past_the_bearer_check(target, monkeypatch):
    """The exemption is the matched route's, never the decoded path's: `%2Fdownload` is routed to `{ref}`, which is checked."""
    monkeypatch.setattr("ds_agents.api.routes.artifacts.routes", web.RouteTableDef())   # B-3: M7-6's routes shadow the probe's
    calls: list = []
    routes = web.RouteTableDef()

    @routes.get("/api/artifacts/{ref}")
    async def view(request: web.Request) -> web.Response:
        calls.append(("view", "owner" in request))
        return web.json_response({})

    @routes.get("/api/artifacts/{ref}/download")
    async def download(request: web.Request) -> web.Response:
        calls.append(("download", "owner" in request))
        return web.json_response({})

    async with client_for(make_deps(), routes) as client:
        r = await client.get(URL(target, encoded=True))
        assert r.status == 401 and (await r.json())["error"]["code"] == "expired"
        assert calls == []
        assert (await client.get("/api/artifacts/abc/download?sig=x")).status == 200 and calls == [("download", False)]


async def test_a_raw_non_utf8_byte_in_the_tma_header_is_a_mismatch_never_a_500(caplog):
    """aiohttp decodes a header's bytes with surrogateescape: a lone surrogate cannot be encoded for the HMAC."""
    raw = sign_init_data().replace("ZQX-Sentinel", "ZQX-Sentinel\xff").encode("latin-1")
    deps = make_deps()
    async with client_for(deps) as client:
        reader, writer = await asyncio.open_connection("127.0.0.1", client.port)
        writer.write(b"POST /api/session HTTP/1.1\r\nHost: 127.0.0.1:8794\r\nConnection: close\r\nContent-Length: 0\r\n"
                     b"Authorization: tma " + raw + b"\r\n\r\n")
        await writer.drain()
        answer = await asyncio.wait_for(reader.read(), 5)
        writer.close()
    assert answer.startswith(b"HTTP/1.1 401 ") and b'"hash_mismatch"' in answer
    assert deps.counters == {"auth_refused:hash_mismatch": 1} and deps.pool.sessions == {}
    assert api_lines(caplog) == ["session refused: hash_mismatch fields="] and "Traceback" not in caplog.text


# --- ApiConfig.from_env (sections 2.1, 8.4, 12.3; LR3, C7-4, C8-1, C8-2) ---------------------------------------------------

ENV = {"DSA_INITDATA_KEY": INITDATA_KEY.hex(), "DSA_TAG_KEY": TAG_KEY.hex(), "DSA_TELEGRAM_ALLOWED_USER_ID": str(OWNER_ID),
       "DSA_DB_URL": "dbname=zqx-sentinel-db"}


def test_from_env_reads_the_required_names_and_keeps_the_defaults():
    assert ApiConfig.from_env(ENV) == support.config()
    assert ApiConfig.from_env(ENV | {name: "" for name in (
        "DS_WEBAPP_PUBLIC_URL", "DSA_INITDATA_MAX_AGE_S", "DSA_SESSION_TTL_S", "DSA_API_MAX_STREAMS", "DSA_UPLOAD_MAX_BYTES",
        "DSA_UPLOAD_MAX_OPEN", "DSA_UPLOAD_TTL_S", "DSA_UPLOAD_DISK_FLOOR_GIB")}) == support.config()
    assert ApiConfig.from_env(ENV | {"DSA_INITDATA_KEY": INITDATA_KEY.hex().upper()}).initdata_key == INITDATA_KEY
    libpq = {k: v for k, v in ENV.items() if k != "DSA_DB_URL"} | {"PGHOST": "postgres"}
    assert ApiConfig.from_env(libpq) == support.config()


def test_from_env_reads_every_setting_of_section_12_3():
    got = ApiConfig.from_env(ENV | {
        "DS_WEBAPP_PUBLIC_URL": "https://console.example.invalid", "DSA_INITDATA_MAX_AGE_S": "60", "DSA_SESSION_TTL_S": "300",
        "DSA_API_MAX_STREAMS": "3", "DSA_UPLOAD_MAX_BYTES": "1024", "DSA_UPLOAD_MAX_OPEN": "2", "DSA_UPLOAD_TTL_S": "600",
        "DSA_UPLOAD_DISK_FLOOR_GIB": "9"})
    assert got == support.config(public_url="https://console.example.invalid", initdata_max_age_s=60, session_ttl_s=300,
                                 max_streams=3, upload_max_bytes=1024, upload_max_open=2, upload_ttl_s=600,
                                 upload_disk_floor_gib=9)
    top = ApiConfig.from_env(ENV | {"DSA_INITDATA_MAX_AGE_S": "3600", "DSA_SESSION_TTL_S": "43200"})
    assert (top.initdata_max_age_s, top.session_ttl_s) == (3600, 43200)


def test_from_env_reads_the_process_environment_by_default(monkeypatch):
    for name in ("DSA_INITDATA_MAX_AGE_S", "DSA_SESSION_TTL_S", "DS_WEBAPP_PUBLIC_URL", "DSA_API_MAX_STREAMS",
                 "DSA_UPLOAD_MAX_BYTES", "DSA_UPLOAD_MAX_OPEN", "DSA_UPLOAD_TTL_S", "DSA_UPLOAD_DISK_FLOOR_GIB"):
        monkeypatch.delenv(name, raising=False)
    for name, value in ENV.items():
        monkeypatch.setenv(name, value)
    assert ApiConfig.from_env() == support.config()


HEX = INITDATA_KEY.hex()
TAG_HEX = TAG_KEY.hex()


@pytest.mark.parametrize("name,value", [
    ("DSA_INITDATA_KEY", None), ("DSA_INITDATA_KEY", ""), ("DSA_INITDATA_KEY", HEX[:63]), ("DSA_INITDATA_KEY", HEX + "0"),
    ("DSA_INITDATA_KEY", "g" + HEX[1:]), ("DSA_INITDATA_KEY", " " + HEX), ("DSA_INITDATA_KEY", HEX + "\n"),
    ("DSA_INITDATA_KEY", HEX[:32] + " " + HEX[32:]), ("DSA_INITDATA_KEY", "0x" + HEX[2:]),
    ("DSA_TAG_KEY", None), ("DSA_TAG_KEY", ""), ("DSA_TAG_KEY", TAG_HEX[:63]), ("DSA_TAG_KEY", TAG_HEX + "0"),
    ("DSA_TAG_KEY", TAG_HEX.upper()), ("DSA_TAG_KEY", "g" + TAG_HEX[1:]), ("DSA_TAG_KEY", TAG_HEX + " "),
    ("DSA_TELEGRAM_ALLOWED_USER_ID", None), ("DSA_TELEGRAM_ALLOWED_USER_ID", ""), ("DSA_TELEGRAM_ALLOWED_USER_ID", "0"),
    ("DSA_TELEGRAM_ALLOWED_USER_ID", "-4242"), ("DSA_TELEGRAM_ALLOWED_USER_ID", "42.5"),
    ("DSA_TELEGRAM_ALLOWED_USER_ID", "owner-sentinel"), ("DSA_TELEGRAM_ALLOWED_USER_ID", "00"),
    ("DSA_DB_URL", None), ("DSA_DB_URL", ""),
    ("DSA_INITDATA_MAX_AGE_S", "3601"), ("DSA_INITDATA_MAX_AGE_S", "59"), ("DSA_INITDATA_MAX_AGE_S", "0"),
    ("DSA_INITDATA_MAX_AGE_S", "86400"), ("DSA_INITDATA_MAX_AGE_S", "an-hour-sentinel"), ("DSA_INITDATA_MAX_AGE_S", "-60"),
    ("DSA_INITDATA_MAX_AGE_S", "60.0"),
    ("DSA_SESSION_TTL_S", "43201"), ("DSA_SESSION_TTL_S", "299"), ("DSA_SESSION_TTL_S", "604800"),
    ("DSA_SESSION_TTL_S", "half-a-day-sentinel"),
    ("DS_WEBAPP_PUBLIC_URL", "http://console.example.invalid"), ("DS_WEBAPP_PUBLIC_URL", "https://console.example.invalid/"),
    ("DSA_API_MAX_STREAMS", "0"), ("DSA_API_MAX_STREAMS", "many-sentinel"), ("DSA_UPLOAD_MAX_BYTES", "-1"),
    ("DSA_UPLOAD_MAX_OPEN", "0"), ("DSA_UPLOAD_TTL_S", "1d-sentinel"), ("DSA_UPLOAD_DISK_FLOOR_GIB", "5.5"),
])
def test_from_env_refuses_naming_the_variable_and_never_its_value(name, value):
    env = {k: v for k, v in ENV.items() if k != name} | ({} if value is None else {name: value})
    with pytest.raises(ApiConfigError) as caught:
        ApiConfig.from_env(env)
    message = str(caught.value)
    assert name in message
    stripped = (value or "").strip()
    assert len(stripped) < 4 or stripped not in message
    if name in ("DSA_INITDATA_KEY", "DSA_TAG_KEY"):                    # no part of a key either (C10-7's rule)
        assert not any(stripped[i:i + 8] in message for i in range(max(len(stripped) - 7, 0)))
    for key in (INITDATA_KEY, TAG_KEY):
        assert not any(form in message for form in support.key_forms(key))
    assert "zqx-sentinel-db" not in message and caught.value.__cause__ is None


def test_a_refusal_of_one_name_does_not_echo_another_names_value():
    with pytest.raises(ApiConfigError) as caught:
        ApiConfig.from_env(ENV | {"DSA_SESSION_TTL_S": "43201"})
    assert HEX not in str(caught.value) and TAG_HEX not in str(caught.value) and str(OWNER_ID) not in str(caught.value)


def test_neither_key_is_in_the_repr_of_a_config_from_env_or_of_its_deps():
    """C10-5: as hex or as a bytes repr; the derived keys are in no repr either."""
    config = ApiConfig.from_env(ENV)
    deps = ApiDeps(config=config, pool=FakeDb(), conninfo="")
    for text in (repr(config), repr(deps), str(config), str(deps), f"{config}", f"{deps!r}"):
        for key in support.KEYS:
            assert not any(form in text for form in support.key_forms(key))
        assert "initdata_key" not in text and "tag_key" not in text and f"owner_id={OWNER_ID}" in text
    assert (config.initdata_key, config.tag_key) == (INITDATA_KEY, TAG_KEY)
    assert tag_key.derive(config.tag_key, tag_key.LOCAL) == K_LOCAL


# --- pg: the session row, the check, /logout (sections 2.4, 2.5; S2-5, S3-4, FC-7) -----------------------------------------

LOGOUT_SET = "UPDATE core.sessions SET revoked = true, revoked_at = greatest(now(), to_timestamp(%(date)s)) "
LOGOUT_LIVE = LOGOUT_SET + "WHERE user_id = %(owner)s AND NOT revoked AND expires_at > now()"
LOGOUT_MARK = LOGOUT_SET + ("WHERE user_id = %(owner)s AND created_at = "
                            "(SELECT max(created_at) FROM core.sessions WHERE user_id = %(owner)s)")
LOCK = "SELECT pg_advisory_xact_lock(hashtextextended('dsa:sessions', 0))"
LIVE = "SELECT count(*) FROM core.sessions WHERE user_id = %s AND NOT revoked AND expires_at > now()"
WAITERS = ("SELECT count(*) FROM pg_locks l JOIN pg_database d ON d.oid = l.database "
           "WHERE d.datname = current_database() AND l.locktype = 'advisory' AND NOT l.granted")


def db_epoch(pg_dsn: str) -> int:
    """The database clock in whole Unix seconds: the tests' `auth_date` (the host's clock plays no part)."""
    with psycopg.connect(pg_dsn, autocommit=True) as conn:
        return conn.execute("SELECT floor(extract(epoch FROM now()))::bigint").fetchone()[0]


def run_logout(conn: psycopg.Connection) -> int:
    """Section 2.5's two statements after the lock, on a connection already in `/logout`'s transaction as `dsa_gateway`;
    `$2` is the database's `now()` in Unix seconds. Returns the first statement's row count (the reply's)."""
    (date,) = conn.execute("SELECT extract(epoch FROM now())::float8").fetchone()
    done = conn.execute(LOGOUT_LIVE, {"date": date, "owner": OWNER_ID}).rowcount
    if done == 0:
        conn.execute(LOGOUT_MARK, {"date": date, "owner": OWNER_ID})
    return done


def logout(pg_dsn: str) -> int:
    with psycopg.connect(pg_dsn) as conn:                                  # one transaction, committed on exit
        conn.execute("SET ROLE dsa_gateway")
        conn.execute(LOCK)
        return run_logout(conn)


def rows(pg_dsn: str, sql: str, params: tuple = ()) -> list[tuple]:
    with psycopg.connect(pg_dsn, autocommit=True) as conn:
        return conn.execute(sql, params).fetchall()


async def wait_for_a_lock_waiter(pg_dsn: str) -> None:
    for _ in range(200):
        if rows(pg_dsn, WAITERS) == [(1,)]:
            return
        await asyncio.sleep(0.05)
    raise AssertionError("no transaction came to wait for the sessions lock")


async def test_pg_a_session_row_holds_the_tokens_sha256_and_expires_12_h_after_the_database_now(pg_dsn, watch):
    async with pg_deps(pg_dsn) as deps, client_for(deps, probe_routes()) as client:
        t = db_epoch(pg_dsn)
        _, remote = await post(client, watch, sign_init_data(init_fields(auth_date=t)), **{"Host": LOCAL_HOST})
        _, edge = await post(client, watch, sign_init_data(init_fields(auth_date=t)), **{"Host": EDGE_HOST, "Cf-Ray": "8f0"})
        _, local = await post(client, watch, sign_init_data(local_fields(auth_date=t)), **{"Host": LOCAL_HOST})
        got = rows(pg_dsn, "SELECT token_sha256, user_id, expires_at - created_at, created_at <= clock_timestamp(), revoked, "
                           "revoked_at, local, expires_at FROM core.sessions ORDER BY created_at")
        assert [r[:7] for r in got] == [
            (sha(s["token"]), OWNER_ID, timedelta(hours=12), True, False, None, is_local)       # created_at is now()
            for s, is_local in ((remote, False), (edge, False), (local, True))]
        assert [r[7].isoformat().replace("+00:00", "Z") for r in got] == [s["expires_at"] for s in (remote, edge, local)]
        stored = "".join(str(r) for r in rows(pg_dsn, "SELECT * FROM core.sessions"))
        assert not any(s["token"] in stored for s in (remote, edge, local))
        status, owner = await probe(client, local["token"], Host=LOCAL_HOST)
        assert status == 200 and owner == {"user_id": OWNER_ID, "local": True, "token_sha256": sha(local["token"]),
                                           "expires_at": got[2][7].isoformat()}
        assert (await probe(client, local["token"], Host=EDGE_HOST))[0] == 401
        assert (await probe(client, remote["token"], Host=EDGE_HOST))[0] == 200


async def test_pg_a_shorter_ttl_is_the_rows_life_and_the_database_clock_judges_auth_date(pg_dsn, watch):
    async with pg_deps(pg_dsn, session_ttl_s=300) as deps, client_for(deps) as client:
        t = db_epoch(pg_dsn)
        assert (await post(client, watch, sign_init_data(init_fields(auth_date=t - 3590))))[0] == 201
        assert rows(pg_dsn, "SELECT expires_at - created_at FROM core.sessions") == [(timedelta(seconds=300),)]
        assert await refused(client, watch, sign_init_data(init_fields(auth_date=t - 3601))) == (401, "expired")
        status, body = await post(client, watch, sign_init_data(init_fields(auth_date=t + 400)))
        assert (status, body["error"]["message"]) == (401, CLOCK_AHEAD)
        assert deps.counters == {"sessions_created": 1, "auth_refused:expired": 1, "auth_refused:clock_ahead": 1}


async def test_pg_a_revoked_expired_or_unknown_token_is_401_expired_and_another_users_is_403(pg_dsn, watch):
    insert = ("INSERT INTO core.sessions (token_sha256, user_id, expires_at, revoked) "
              "VALUES (%s, %s, now() + %s * interval '1 second', %s)")
    tokens = {name: f"{name}-token-sentinel".ljust(43, "x") for name in ("live", "revoked", "expired", "other", "unknown")}
    watch += tokens.values()
    rows_in = [("live", OWNER_ID, 60, False), ("revoked", OWNER_ID, 60, True), ("expired", OWNER_ID, -1, False),
               ("other", 7, 60, False)]
    with psycopg.connect(pg_dsn, autocommit=True) as conn:
        for name, user, life, revoked in rows_in:
            conn.execute(insert, (sha(tokens[name]), user, life, revoked))
    async with pg_deps(pg_dsn) as deps, client_for(deps, probe_routes()) as client:
        status, owner = await probe(client, tokens["live"])
        assert status == 200 and owner["user_id"] == OWNER_ID and owner["local"] is False
        for name, expected in (("revoked", (401, "expired")), ("expired", (401, "expired")), ("unknown", (401, "expired")),
                               ("other", (403, "wrong_user"))):
            status, body = await probe(client, tokens[name])
            assert (status, body["error"]["code"]) == expected, name
        with psycopg.connect(pg_dsn, autocommit=True) as conn:                      # the api never writes on a check
            assert conn.execute("SELECT count(*) FROM core.sessions").fetchone() == (4,)


async def test_pg_red_team_logout_as_the_gateway_refuses_init_data_a_and_a_fresh_b_signs_in(pg_dsn, watch):
    """S2-5: mint with A, run `/logout`'s two statements as `dsa_gateway`, then A is 401 `expired` and B, dated after the
    logout, is 201."""
    async with pg_deps(pg_dsn) as deps, client_for(deps, probe_routes()) as client:
        a = sign_init_data(init_fields(auth_date=db_epoch(pg_dsn)))
        _, session = await post(client, watch, a)
        assert (await probe(client, session["token"]))[0] == 200
        assert logout(pg_dsn) == 1
        assert (await probe(client, session["token"]))[0] == 401
        assert await refused(client, watch, a) == (401, "expired")
        (mark,) = rows(pg_dsn, "SELECT max(revoked_at) FROM core.sessions WHERE user_id = %s", (OWNER_ID,))[0]
        at_the_mark = sign_init_data(init_fields(auth_date=int(mark.timestamp())))
        assert await refused(client, watch, at_the_mark) == (401, "expired")
        b = sign_init_data(init_fields(auth_date=int(mark.timestamp()) + 1))
        status, fresh = await post(client, watch, b)
        assert status == 201 and (await probe(client, fresh["token"]))[0] == 200
        assert rows(pg_dsn, LIVE, (OWNER_ID,)) == [(1,)]


async def test_pg_red_team_with_no_live_session_the_second_statement_still_leaves_the_mark(pg_dsn, watch):
    async with pg_deps(pg_dsn) as deps, client_for(deps) as client:
        a = sign_init_data(init_fields(auth_date=db_epoch(pg_dsn)))
        await post(client, watch, a)
        await post(client, watch, a)
        with psycopg.connect(pg_dsn, autocommit=True) as conn:              # both sessions end by themselves
            conn.execute("UPDATE core.sessions SET expires_at = now() - interval '1 second'")
        assert rows(pg_dsn, LIVE, (OWNER_ID,)) == [(0,)]
        assert logout(pg_dsn) == 0                                          # the first statement finds no live session
        marked = rows(pg_dsn, "SELECT count(*) FROM core.sessions WHERE revoked_at IS NOT NULL AND revoked")
        assert marked == [(1,)]                                             # the newest row carries the mark
        assert await refused(client, watch, a) == (401, "expired")
        assert rows(pg_dsn, "SELECT count(*) FROM core.sessions") == [(2,)]


async def test_pg_a_logout_before_any_sign_in_leaves_no_mark_and_refuses_nothing(pg_dsn, watch):
    """Section 2.5: the mark lands whenever the owner has ever signed in; with no row there is nothing to mark."""
    async with pg_deps(pg_dsn) as deps, client_for(deps) as client:
        assert logout(pg_dsn) == 0
        assert (await post(client, watch, sign_init_data(init_fields(auth_date=db_epoch(pg_dsn)))))[0] == 201


async def test_pg_race_a_sign_in_held_before_its_insert_is_revoked_by_the_logout_that_waits_for_it(pg_dsn, watch, monkeypatch):
    """FC-7, the sign-in takes the lock first: held between step 7 and step 8 (the fake hook), it makes `/logout` wait on
    the other connection; its insert commits, then `/logout` revokes that session too."""
    held, release = asyncio.Event(), asyncio.Event()

    async def hold() -> None:
        held.set()
        await release.wait()

    async with pg_deps(pg_dsn) as deps, client_for(deps, probe_routes()) as client:
        a = sign_init_data(init_fields(auth_date=db_epoch(pg_dsn)))
        _, first = await post(client, watch, a)
        monkeypatch.setattr(auth, "between_mark_and_insert", hold)
        sign_in = asyncio.create_task(post(client, watch, a))
        await asyncio.wait_for(held.wait(), 20)
        revoke = asyncio.create_task(asyncio.to_thread(logout, pg_dsn))
        await wait_for_a_lock_waiter(pg_dsn)                                # /logout waits for the sign-in's transaction
        assert not revoke.done() and rows(pg_dsn, LIVE, (OWNER_ID,)) == [(1,)]
        release.set()
        status, second = await asyncio.wait_for(sign_in, 20)
        assert status == 201                                               # it committed before the logout ran
        assert await asyncio.wait_for(revoke, 20) == 2                     # which then revoked both sessions
        assert rows(pg_dsn, LIVE, (OWNER_ID,)) == [(0,)]
        for token in (first["token"], second["token"]):
            assert (await probe(client, token))[0] == 401
        assert await refused(client, watch, a) == (401, "expired")          # the hook no longer holds: release is set


async def test_pg_race_a_logout_that_holds_the_lock_first_commits_its_mark_before_the_sign_in_reads_it(pg_dsn, watch):
    """FC-7, `/logout` takes the lock first: the sign-in waits at step 5, then reads the committed mark at step 7."""
    async with pg_deps(pg_dsn) as deps, client_for(deps, probe_routes()) as client:
        a = sign_init_data(init_fields(auth_date=db_epoch(pg_dsn)))
        _, first = await post(client, watch, a)
        with psycopg.connect(pg_dsn) as gateway:
            gateway.execute("SET ROLE dsa_gateway")
            gateway.execute(LOCK)
            sign_in = asyncio.create_task(post(client, watch, a))
            await wait_for_a_lock_waiter(pg_dsn)                            # the sign-in waits for /logout's transaction
            assert not sign_in.done()
            assert run_logout(gateway) == 1
        status, body = await asyncio.wait_for(sign_in, 20)
        assert (status, body["error"]["code"]) == (401, "expired")
        assert rows(pg_dsn, LIVE, (OWNER_ID,)) == [(0,)] and rows(pg_dsn, "SELECT count(*) FROM core.sessions") == [(1,)]
        assert (await probe(client, first["token"]))[0] == 401
