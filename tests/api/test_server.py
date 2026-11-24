"""The api's app and its start (docs/contracts/M7.md sections 2.1, 2.2, 2.3, 2.6, 2.7, 3.1; M7-D6, M7-D7, M7-D8; M7-1's
acceptance, section 13).

The app is `server.build_app` over `support.FakeDb` with a static directory of the test's own (the package's is M7-4's);
the paths the allow-list must refuse are sent over a raw socket, so no client normalises them first. Every test runs with
the log at DEBUG and the autouse `watch` fixture fails it when a record holds a key or a value the test named. The `pg`
tests write the heartbeat row as `dsa_api` and run `serve` itself on a loopback port. ARGUS's CSP tests are ported from
tests/test_webapp_render.py at 44f7076 (`test_csp_has_no_inline_script`, `test_security_headers_on_every_response`)."""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import re
import subprocess
import sys
import types
from importlib import metadata
from pathlib import Path

import psycopg
import pytest
from aiohttp import web
from aiohttp.test_utils import unused_port
from psycopg_pool import PoolTimeout
from pydantic import BaseModel, ValidationError
from pydantic_core import PydanticCustomError
from yarl import URL

from ds_agents import cli_serve
from ds_agents.api import DEPS, ApiConfigError, auth, routes, server, sse
from ds_agents.api.models import ApiError
from tests.api import support
from tests.api.support import EDGE_HOST, client_for, make_deps, pg_deps, sign_init_data

# Section 2.3 as section 30.2 amends it, written out: the eight directives in order, joined by one space into one line.
CSP = ("default-src 'self'; "
       "script-src 'self' 'wasm-unsafe-eval' https://telegram.org/js/telegram-web-app.js; "
       "style-src 'self'; "
       "img-src 'self' data:; "
       "connect-src 'self'; "
       "frame-ancestors https://web.telegram.org https://*.telegram.org; "
       "base-uri 'none'; "
       "form-action 'none'")
DOWNLOAD_CSP = "default-src 'none'; style-src 'unsafe-inline'; sandbox"             # section 7.4's (M7-6's constant)
IMMUTABLE = "public, max-age=31536000, immutable"
STATUS = {"missing_field": 401, "hash_mismatch": 401, "expired": 401, "wrong_user": 403, "policy": 403, "bad_request": 400,
          "not_found": 404, "conflict": 409, "busy": 429, "budget": 409, "unavailable": 503, "internal": 500}   # section 2.6


@pytest.fixture(autouse=True)
def watch(caplog):
    caplog.set_level(logging.DEBUG)
    values: list[str] = []
    yield values
    assert support.leaks(caplog, values) == []


def link(target: Path, at: Path) -> bool:
    try:
        at.symlink_to(target, target_is_directory=target.is_dir())
    except OSError:                                    # Windows without the privilege: a junction for a directory, else none
        if os.name != "nt" or not target.is_dir():
            return False
        import _winapi

        _winapi.CreateJunction(str(target), str(at))
    return True


@pytest.fixture
def static(tmp_path, monkeypatch) -> Path:
    """A static directory of the test's own, with a file beside it that a traversal would reach."""
    root = tmp_path / "pkg" / "static"
    for name, text in (("index.html", "<!doctype html><title>console</title>"), ("app.js", "export const app = 1;\n"),
                       ("style.css", "body{}"), ("views/home.js", "export {};\n"), ("vendor/lib@1.2.3/lib.js", "/*lib*/"),
                       ("studio/vendor/x@0.1/deep/x.js", "/*x*/"), ("vendor/readme.txt", "plain"),
                       (".hidden", "ZQX-DOT"), ("views/.env", "ZQX-DOT"), (".git/config", "ZQX-DOT"),
                       ("../compose.yaml", "ZQX-OUTSIDE"), ("../x", "ZQX-OUTSIDE")):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode())
    monkeypatch.setattr(server, "STATIC_DIR", root)
    return root


class Strict(BaseModel):
    n: int
    inner: dict[str, int] = {}


def probe_routes() -> web.RouteTableDef:
    table = web.RouteTableDef()

    @table.get("/api/things/{id}")
    async def thing(request: web.Request) -> web.Response:
        return web.json_response({"ok": True, "user_id": request["owner"].user_id})

    @table.get("/api/boom")
    async def boom(request: web.Request) -> web.Response:
        raise RuntimeError("ZQX-boom-detail")

    @table.get("/api/failure/{code}")
    async def failure(request: web.Request) -> web.Response:
        if request.query.get("big"):
            raise server.ApiFailure(request.match_info["code"], "the body is too large", status=413)
        raise server.ApiFailure(request.match_info["code"], "a message")

    @table.post("/api/echo")
    async def echo(request: web.Request) -> web.Response:
        return web.json_response(await request.json())

    @table.post("/api/invalid")
    async def invalid(request: web.Request) -> web.Response:          # a handler that validates wrongly: its error escapes
        async def validate() -> dict:
            return Strict.model_validate(await request.json()).model_dump()

        try:
            if request.query.get("grouped"):                           # the error arrives inside an ExceptionGroup
                async with asyncio.TaskGroup() as group:
                    task = group.create_task(validate())
                return web.json_response(task.result())
            return web.json_response(await validate())
        except ValidationError as err:
            if request.query.get("wrapped"):
                raise RuntimeError("the body was refused") from err
            if request.query.get("implicit"):
                raise RuntimeError("the body was refused")  # noqa: B904 - `__context__` alone holds the error
            raise

    @table.get("/api/value")
    async def value(request: web.Request) -> web.Response:            # an error whose message quotes the request
        if request.query.get("int"):
            return web.json_response(int(request.query["v"]))
        raise ValueError(request.query["v"])

    @table.get("/api/db")
    async def db(request: web.Request) -> web.Response:
        raise psycopg.OperationalError("connection to ZQX-host failed")

    @table.get("/api/pool")
    async def pool(request: web.Request) -> web.Response:
        raise PoolTimeout("ZQX-host")

    @table.get("/api/artifacts/{ref:.+}/download")
    async def download(request: web.Request) -> web.Response:
        return web.Response(body=b"bytes", headers={"Content-Security-Policy": DOWNLOAD_CSP, "Cache-Control": "public"})

    @table.get("/api/own-csp")
    async def own_csp(request: web.Request) -> web.Response:
        return web.Response(text="x", headers={"Content-Security-Policy": "default-src *", "Cache-Control": "max-age=60"})

    return table


async def raw(client, target: str, method: str = "GET") -> tuple[int, dict, bytes]:
    """One request with the target's bytes as written: (status, headers by lowercase name, body)."""
    reader, writer = await asyncio.open_connection("127.0.0.1", client.port)
    writer.write(f"{method} {target} HTTP/1.1\r\nHost: 127.0.0.1:8794\r\nConnection: close\r\n\r\n".encode())
    data = await reader.read()
    writer.close()
    head, _, body = data.partition(b"\r\n\r\n")
    lines = head.decode("latin-1").split("\r\n")
    return int(lines[0].split()[1]), {k.lower(): v for k, v in (line.split(": ", 1) for line in lines[1:])}, body


async def token(client, watch) -> dict[str, str]:
    """Sign in with Telegram's initData: the Bearer header of the new session."""
    raw_init = sign_init_data()
    watch.append(raw_init)
    r = await client.post("/api/session", headers={"Authorization": "tma " + raw_init})
    assert r.status == 201
    watch.append((await r.json())["token"])
    return {"Authorization": "Bearer " + (await r.json())["token"]}


def api_lines(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == "ds_agents.api"]


# --- headers (section 2.3; M7-D6) -------------------------------------------------------------------------------------


def test_the_csp_is_section_2_3s_byte_for_byte_and_has_no_inline_script():
    assert server.CSP == CSP
    d = {part.split()[0]: part.split()[1:] for part in server.CSP.split("; ")}
    assert list(d) == ["default-src", "script-src", "style-src", "img-src", "connect-src", "frame-ancestors", "base-uri",
                       "form-action"]
    # the one file (S2-12) and section 30.2's one keyword, which lets the studio engine's module compile (ADR-0017)
    assert d["script-src"] == ["'self'", "'wasm-unsafe-eval'", "https://telegram.org/js/telegram-web-app.js"]
    assert "'unsafe-inline'" not in server.CSP and "'unsafe-eval'" not in server.CSP
    assert d["base-uri"] == d["form-action"] == ["'none'"]


async def test_no_answer_but_the_download_carries_unsafe_eval_or_unsafe_inline(static, watch, monkeypatch):
    """Section 30.2: the quoted tokens, searched with their quotes (the bare word is inside `'wasm-unsafe-eval'`), on `/`, a
    static file, an `/api/` answer and an error. The download route's own CSP (section 7.4, with its `'unsafe-inline'`) is
    M7-6's and not on this base: the probe route only shows that the server passes a download's own header through."""
    monkeypatch.setattr("ds_agents.api.routes.artifacts.routes", web.RouteTableDef())   # B-3: M7-6's routes shadow the probe's
    quoted = ("'unsafe-eval'", "'unsafe-inline'")
    assert not [t for t in quoted if t in server.CSP] and "unsafe-eval" in server.CSP     # the control: the bare word is there
    async with client_for(make_deps(), probe_routes()) as client:
        bearer = await token(client, watch)
        for path, headers, status in (("/", {}, 200), ("/static/app.js", {}, 200), ("/api/things/7", bearer, 200),
                                      ("/api/boom", bearer, 500), ("/api/none", {}, 401)):
            r = await client.get(path, headers=headers)
            assert r.status == status, path
            assert not [(k, t) for k, v in r.headers.items() for t in quoted if t in v], path
        r = await client.get("/api/artifacts/p1/r1/s1/figure.svg/download", headers=bearer)
        assert r.headers.getall("Content-Security-Policy") == [DOWNLOAD_CSP]


async def test_the_headers_are_on_every_answer(static, watch):
    """The CSP, `nosniff` and `no-referrer` on `/`, a static file, a JSON answer, `SessionOut`, an error and each 404; no
    CORS header; `no-store` on every `/api/*` answer and `no-cache` on the page, its files and the empty 404."""
    async with client_for(make_deps(), probe_routes()) as client:
        bearer = await token(client, watch)
        raw_init = sign_init_data()
        watch.append(raw_init)
        cases = [("GET", "/", {}, 200, "no-cache"), ("HEAD", "/", {}, 200, "no-cache"),
                 ("GET", "/static/app.js", {}, 200, "no-cache"), ("GET", "/static/views/home.js", {}, 200, "no-cache"),
                 ("GET", "/static/none.js", {}, 404, "no-cache"), ("GET", "/nope", {}, 404, "no-cache"),
                 ("GET", "/healthz", {}, 404, "no-cache"), ("POST", "/", {}, 404, "no-cache"),
                 ("GET", "/api/things/7", bearer, 200, "no-store"), ("GET", "/api/things/7", {}, 401, "no-store"),
                 ("POST", "/api/session", {"Authorization": "tma " + raw_init}, 201, "no-store"),
                 ("POST", "/api/session", {}, 401, "no-store"), ("GET", "/api/none", bearer, 404, "no-store"),
                 ("GET", "/api/none", {}, 401, "no-store"), ("GET", "/api/boom", bearer, 500, "no-store"),
                 ("GET", "/api/failure/conflict", bearer, 409, "no-store"), ("GET", "/api/own-csp", bearer, 200, "no-store"),
                 ("PUT", "/api/things/7", bearer, 404, "no-store")]
        for method, path, headers, status, cache in cases:
            r = await client.request(method, path, headers=headers)
            where = (method, path, status)
            assert r.status == status, where
            assert r.headers.getall("Content-Security-Policy") == [CSP], where
            assert r.headers.getall("X-Content-Type-Options") == ["nosniff"], where
            assert r.headers.getall("Referrer-Policy") == ["no-referrer"], where
            assert r.headers.getall("Cache-Control") == [cache], where
            assert not [name for name in r.headers if name.lower().startswith("access-control-")], where
            if status == 201:
                watch.append((await r.json())["token"])


async def test_static_files_revalidate_and_versioned_vendor_files_are_immutable(static):
    async with client_for(make_deps()) as client:
        for path, kind in (("/", "text/html"), ("/static/app.js", "javascript"), ("/static/style.css", "text/css")):
            r = await client.get(path)
            assert r.status == 200 and kind in r.headers["Content-Type"], path
            assert r.headers["Cache-Control"] == "no-cache" and r.headers["ETag"] and r.headers["Last-Modified"], path
            again = await client.get(path, headers={"If-None-Match": r.headers["ETag"]})
            assert again.status == 304 and again.headers["Cache-Control"] == "no-cache", path
            assert again.headers["Content-Security-Policy"] == CSP
        assert await (await client.get("/")).text() == "<!doctype html><title>console</title>"
        for path in ("/static/vendor/lib@1.2.3/lib.js", "/static/studio/vendor/x@0.1/deep/x.js"):
            r = await client.get(path)
            assert r.status == 200 and r.headers.getall("Cache-Control") == [IMMUTABLE], path
            assert r.headers["Content-Security-Policy"] == CSP and r.headers["X-Content-Type-Options"] == "nosniff"
        for path, status in (("/static/vendor/readme.txt", 200), ("/static/vendor/lib@1.2.3/none.js", 404),
                             ("/static/views/vendor/lib@1.2.3/lib.js", 404), ("/static/vendor/lib@1.2.3", 404)):
            r = await client.get(path)                  # not a versioned vendor file, or not there: never a year's cache
            assert r.status == status and r.headers.getall("Cache-Control") == ["no-cache"], path


async def test_only_the_download_route_replaces_the_csp_and_its_answer_is_not_stored(static, watch, monkeypatch):
    monkeypatch.setattr("ds_agents.api.routes.artifacts.routes", web.RouteTableDef())   # B-3: M7-6's routes shadow the probe's
    async with client_for(make_deps(), probe_routes()) as client:
        bearer = await token(client, watch)
        r = await client.get("/api/artifacts/p1/r1/s1/figure.svg/download", headers=bearer)
        assert r.status == 200 and r.headers.getall("Content-Security-Policy") == [DOWNLOAD_CSP]       # section 7.4
        assert r.headers.getall("Cache-Control") == ["no-store"] and r.headers["X-Content-Type-Options"] == "nosniff"
        r = await client.get("/api/own-csp", headers=bearer)
        assert r.headers.getall("Content-Security-Policy") == [CSP] and r.headers.getall("Cache-Control") == ["no-store"]


async def test_an_encoded_slash_does_not_make_another_route_the_download_route(static, watch, monkeypatch):
    """The download route is the matched route, never the decoded path: `{id}` taking `x%2Fdownload` keeps the api's CSP."""
    monkeypatch.setattr("ds_agents.api.routes.artifacts.routes", web.RouteTableDef())   # B-3: M7-6's routes shadow the probe's
    table = web.RouteTableDef()

    @table.get("/api/artifacts/{ref}")
    async def view(request: web.Request) -> web.Response:
        return web.Response(text="x", headers={"Content-Security-Policy": "default-src *"})

    async with client_for(make_deps(), table) as client:
        bearer = await token(client, watch)
        r = await client.get(URL("/api/artifacts/x%2Fdownload", encoded=True), headers=bearer)
        assert r.status == 200 and r.headers.getall("Content-Security-Policy") == [CSP]


async def served(request_bytes: bytes) -> tuple[int, dict, bytes, bytes]:
    """One raw request to the built app behind `server.runner`, as `serve` listens: (status, headers, body, every byte)."""
    runner = server.runner(server.build_app(make_deps()))
    await runner.setup()
    try:
        port = unused_port()
        await web.TCPSite(runner, "127.0.0.1", port).start()
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(request_bytes)
        await writer.drain()
        data = await asyncio.wait_for(reader.read(), 5)
        writer.close()
    finally:
        await runner.cleanup()
    head, _, body = data.partition(b"\r\n\r\n")
    lines = head.decode("latin-1").split("\r\n")
    return int(lines[0].split()[1]), {k.lower(): v for k, v in (line.split(": ", 1) for line in lines[1:])}, body, data


@pytest.mark.parametrize("request_bytes", [
    b"GET /api/things/1 HTTP/1.1\r\nHost: h\r\nAuthorization: Bearer ZQX-TOKEN" + b"a" * 8200 + b"\r\n\r\n",
    b"GET /api/artifacts/p/download?exp=1&sig=ZQX-SIG HTTP/9.9\r\nHost: h\r\n\r\n",
    b"GET / HTTP/1.1\r\nHost: h\r\nBad Header<script>: ZQX-VALUE\r\n\r\n",
    b"GET /" + b"a" * 9000 + b"?sig=ZQX-SIG HTTP/1.1\r\nHost: h\r\n\r\n"], ids=["header", "version", "name", "line"])
async def test_a_request_the_parser_refuses_is_an_empty_400_with_the_headers_and_none_of_its_bytes_logged(
        request_bytes, static, watch, caplog):
    """Such a request never reaches the app: the api's own protocol answers it (sections 2.3 and 2.7; M7-D8), where
    aiohttp's would quote the request's bytes in a text/plain body and in an ERROR record with a traceback."""
    watch.append("ZQX-")
    status, headers, body, data = await served(request_bytes)
    assert status == 400 and body == b"" and b"ZQX-" not in data
    assert headers["content-security-policy"] == CSP and headers["x-content-type-options"] == "nosniff"
    assert headers["referrer-policy"] == "no-referrer" and headers["cache-control"] == "no-store"
    (line,) = api_lines(caplog)                         # the type's name differs between aiohttp's two parsers
    assert re.fullmatch(r"request refused as malformed: status=400 error=[A-Za-z]+", line)
    assert "ZQX-" not in caplog.text and "Traceback" not in caplog.text
    assert not [r for r in caplog.records if r.name.startswith("aiohttp") and r.levelno >= logging.WARNING]


@pytest.mark.parametrize("first, more, route", [
    (b"GET /api/artifacts/p?sig=ZQX-SIG HTTP/1.1", b"Expect: ZQX-EXPECT<script>", "-"),
    (b"POST /api/session HTTP/1.1", b"Content-Length: 0\r\nExpect: ZQX-EXPECT", "/api/session"),
    (b"GET /api/none HTTP/1.1", b"Expect: ZQX-EXPECT", "-"),
    (b"GET / HTTP/1.1", b"Expect: ZQX-EXPECT", "/")], ids=["api", "session", "unknown", "page"])
async def test_an_unknown_expect_is_refused_as_malformed_with_the_headers_and_its_one_request_line(
        first, more, route, static, watch, caplog, monkeypatch):
    """aiohttp answers an `Expect` it does not know before any middleware runs: 417, text/plain, the header's value in the
    body, no request line. The api answers it as it answers what the parser refuses (the lead's ruling 3 on M7-1's recheck):
    under `/api/` the envelope with `bad_request`, elsewhere an empty 400; section 2.3's headers; one request line."""
    monkeypatch.setattr("ds_agents.api.routes.artifacts.routes", web.RouteTableDef())   # B-3: M7-6's routes shadow the probe's
    watch.append("ZQX-")
    status, headers, body, data = await served(first + b"\r\nHost: h\r\nConnection: close\r\n" + more + b"\r\n\r\n")
    assert status == 400 and b"ZQX-" not in data and b"Expect" not in body
    assert headers["content-security-policy"] == CSP and headers["x-content-type-options"] == "nosniff"
    assert headers["referrer-policy"] == "no-referrer"
    if first.split()[1].startswith(b"/api/"):
        assert headers["content-type"] == "application/json; charset=utf-8" and headers["cache-control"] == "no-store"
        error = ApiError.model_validate_json(body).error
        assert (error.code, error.message) == ("bad_request", "the request was refused as malformed")
    else:
        assert body == b"" and headers["cache-control"] == "no-cache"
    (line,) = api_lines(caplog)
    assert re.fullmatch(rf"request method={first.split()[0].decode()} route={re.escape(route)} status=400 ms=\d+", line)
    assert "ZQX-" not in caplog.text and "Traceback" not in caplog.text
    assert not [r for r in caplog.records if r.name.startswith("aiohttp") and r.levelno >= logging.WARNING]


async def test_expect_100_continue_still_reaches_the_middlewares(static, watch):
    status, _, body, data = await served(b"GET /api/me HTTP/1.1\r\nHost: h\r\nConnection: close\r\nExpect: 100-Continue\r\n\r\n")
    assert data.startswith(b"HTTP/1.1 100 Continue\r\n\r\nHTTP/1.1 401 ")
    assert status == 100 and json.loads(data.rpartition(b"\r\n\r\n")[2])["error"]["code"] == "expired"


# --- the path allow-list and static files (section 2.2; M7-D7) --------------------------------------------------------


async def test_only_the_page_its_files_and_the_api_answer(static):
    """404, empty, from the api itself for every other path: no health, metrics or docs route, no traversal (plain or
    percent-encoded), no dot-file, no directory, no listing."""
    refused = ["/healthz", "/metrics", "/docs", "/static/../compose.yaml", "/static/%2e%2e/x", "/static/%2E%2E/compose.yaml",
               "/static/..%2fcompose.yaml", "/static/..%5ccompose.yaml", "/static/views/../../compose.yaml",
               "/static/views/%2e%2e/%2e%2e/x", "/static/.hidden", "/static/views/.env", "/static/.git/config",
               "/static/%2ehidden", "/static/views", "/static/views/", "/static/", "/static", "/static/vendor/lib@1.2.3/",
               "/static//app.js", "/static/./app.js", "/static/app.js/", "/static/app.js%00", "/static/APP.JS%20",
               "/static/app.js::$DATA", "/static/C:/Windows/win.ini", "/static/%5c%5chost%5cshare", "/index.html",
               "/app.js", "/compose.yaml", "/api", "/..", "/%2e%2e/x", "//static/app.js", "/static/index.html/x"]
    async with client_for(make_deps()) as client:
        assert (await raw(client, "/static/app.js"))[::2] == (200, b"export const app = 1;\n")       # the helper itself
        assert (await raw(client, "/"))[0] == 200 and (await raw(client, "/static/index.html"))[0] == 200
        for target in refused:
            status, headers, body = await raw(client, target)
            assert (status, body) == (404, b""), target
            assert headers["content-security-policy"] == CSP and headers["cache-control"] == "no-cache", target
            assert headers["x-content-type-options"] == "nosniff" and headers["referrer-policy"] == "no-referrer", target
        for method in ("POST", "PUT", "DELETE"):
            assert (await raw(client, "/", method))[::2] == (404, b""), method
            assert (await raw(client, "/static/app.js", method))[::2] == (404, b""), method
        status, _, body = await raw(client, "/", "HEAD")
        assert (status, body) == (200, b"")


async def test_a_symlink_under_static_is_never_followed(static):
    cases = {"link.js": static / "app.js", "out.yaml": static.parent / "compose.yaml", "linked/home.js": static / "views",
             "outside/compose.yaml": static.parent}
    made = [rel for rel, target in cases.items() if link(target, static / rel.split("/")[0])]
    assert "linked/home.js" in made and "outside/compose.yaml" in made      # a directory link can be made everywhere
    async with client_for(make_deps()) as client:
        assert (await raw(client, "/static/views/home.js"))[0] == 200
        for rel in made:
            assert (static / rel).read_bytes()                               # the link itself works: only the api refuses it
            assert (await raw(client, "/static/" + rel))[::2] == (404, b""), rel
            assert server.static_file(static, rel) is None, rel
    if len(made) < len(cases):
        pytest.skip(f"only {made} checked: this platform does not let the test link a file (Windows without the privilege)")


def test_static_file_names_a_plain_file_under_the_root_or_nothing(static):
    assert server.static_file(static, "app.js") == static / "app.js"
    assert server.static_file(static, "vendor/lib@1.2.3/lib.js") == static / "vendor" / "lib@1.2.3" / "lib.js"
    for rel in ("", "/", ".", "..", "../compose.yaml", "views/../app.js", "views/../../compose.yaml", "views", "views/",
                "/app.js", "app.js/", "./app.js", ".hidden", "views/.env", ".git/config", "none.js", "..\\compose.yaml",
                "views\\home.js", "app.js\x00", "app.js ", "app.js.", "app.js::$DATA", "C:/x", "C:app.js", "%2e%2e/x",
                "NUL", "con", str(static / "app.js"), (static.parent / "compose.yaml").as_posix()):
        assert server.static_file(static, rel) is None, rel
    assert server.static_file(static.parent / "none", "app.js") is None            # no static directory: nothing, no error


async def test_a_package_without_its_page_answers_an_empty_404(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "STATIC_DIR", tmp_path / "none")
    async with client_for(make_deps()) as client:
        for target in ("/", "/static/app.js"):
            assert (await raw(client, target))[::2] == (404, b""), target


def test_the_static_directory_is_the_packages():
    assert server.STATIC_DIR == Path(server.__file__).parent / "static"


# --- errors (section 2.6; M7-D8) --------------------------------------------------------------------------------------


async def envelope(r) -> tuple[int, str, str]:
    assert r.headers["Content-Type"] == "application/json; charset=utf-8"
    body = ApiError.model_validate_json(await r.read())                 # exactly `{error: {code, message}}`
    return r.status, body.error.code, body.error.message


async def test_every_code_has_its_one_status_and_the_body_is_always_api_error(static, watch):
    async with client_for(make_deps(), probe_routes()) as client:
        bearer = await token(client, watch)
        for code, status in STATUS.items():
            r = await client.get(f"/api/failure/{code}", headers=bearer)
            assert await envelope(r) == (status, code, "a message"), code
        r = await client.get("/api/failure/bad_request?big=1", headers=bearer)      # the one code with two statuses
        assert await envelope(r) == (413, "bad_request", "the body is too large")
        for code in ("conflict", "not_found", "nonsense"):                           # no other status, no other code: a bug
            r = await client.get(f"/api/failure/{code}?big=1" if code != "nonsense" else "/api/failure/nonsense", headers=bearer)
            assert await envelope(r) == (500, "internal", "internal error"), code
    assert server.STATUS == STATUS


def test_error_response_refuses_a_code_or_a_status_the_table_does_not_hold():
    assert server.error_response("busy", "too many streams").status == 429
    assert server.error_response("bad_request", "too large", status=413).status == 413
    for code, status in (("teapot", None), ("conflict", 413), ("bad_request", 422)):
        with pytest.raises(ValueError):
            server.error_response(code, "x", status=status)


async def test_an_unknown_api_path_or_method_is_not_found_in_the_envelope(static, watch):
    async with client_for(make_deps(), probe_routes()) as client:
        bearer = await token(client, watch)
        for method, path in (("GET", "/api/none"), ("GET", "/api/"), ("PUT", "/api/things/7"), ("DELETE", "/api/session"),
                             ("GET", "/api/session"), ("POST", "/api/session/")):
            status, code, _ = await envelope(await client.request(method, path, headers=bearer))
            assert (status, code) == (404, "not_found"), (method, path)
        status, _, body = await raw(client, "/api/%2e%2e/static/app.js")              # no way out of /api/ either
        assert status == 401 and json.loads(body)["error"]["code"] == "expired"
        status, _, body = await raw(client, "/%61pi/things/7")                        # an encoded prefix is still the api
        assert status == 401 and json.loads(body)["error"]["code"] == "expired"


def failed_record(caplog) -> logging.LogRecord:
    """The api's one ERROR record, which holds no exception: frames and type names only (sections 1.4 and 2.6)."""
    (failed,) = [rec for rec in caplog.records if rec.name == "ds_agents.api" and rec.levelno == logging.ERROR]
    assert failed.exc_info is None and failed.exc_text is None and "Traceback" not in caplog.text
    assert not any(isinstance(arg, BaseException) for arg in failed.args)
    return failed


def frame_of(handler: str, message: str) -> bool:
    return re.search(rf'\n  File "[^"\n]*test_server\.py", line \d+, in \S*\.{handler}\n', message + "\n") is not None


async def test_an_unexpected_error_is_internal_with_its_frames_in_the_log_and_none_in_the_body(static, watch, caplog):
    watch.append("ZQX-")                                                              # the error's message
    async with client_for(make_deps(), probe_routes()) as client:
        r = await client.get("/api/boom", headers=await token(client, watch))
        text = await r.text()
        assert await envelope(r) == (500, "internal", "internal error") and "ZQX" not in text and "Traceback" not in text
    message = failed_record(caplog).getMessage()
    assert message.startswith("request failed: method=GET route=/api/boom error=RuntimeError\nbuiltins.RuntimeError\n")
    assert frame_of("boom", message) and "ZQX" not in caplog.text                     # the route's pattern, the handler


@pytest.mark.parametrize("query, error", [("", "ValidationError"), ("?wrapped=1", "RuntimeError"),
                                          ("?implicit=1", "RuntimeError"), ("?grouped=1", "ExceptionGroup")])
async def test_a_validation_error_that_escapes_a_handler_is_logged_without_any_input_value(query, error, static, watch, caplog):
    """Sections 1.4 and 2.6 (the lead's ruling 5, tightened in round 3): pydantic's message quotes the input and a `loc`
    may hold a key of it, so the record holds each error's `type` only, wherever the error is in the graph (the cause, the
    implicit context, an exception group); the answer is 500 `internal`."""
    watch.append("ZQX-")
    async with client_for(make_deps(), probe_routes()) as client:
        r = await client.post("/api/invalid" + query, json={"n": "ZQX-SENTINEL", "inner": {"ZQX-KEY": "ZQX-OTHER"}},
                              headers=await token(client, watch))
        assert await envelope(r) == (500, "internal", "internal error") and "ZQX" not in await r.text()
    message = failed_record(caplog).getMessage()
    assert message.split("\n")[0] == (f"request failed: method=POST route=/api/invalid error={error} "
                                      "errors=int_parsing")                    # each type once (M7-1b ruling 6)
    assert message.count("\npydantic_core._pydantic_core.ValidationError\n") == 1     # each exception once
    assert frame_of("invalid", message) and frame_of("validate", message)
    assert "ZQX-" not in caplog.text and "Input should" not in caplog.text and "input_value" not in caplog.text
    assert "the body was refused" not in caplog.text and "unhandled errors" not in caplog.text   # no link's message


@pytest.mark.parametrize("query", ["?v=ZQX-VALUE", "?int=1&v=ZQX-INT"])
async def test_no_exception_message_reaches_the_log(query, static, watch, caplog):
    """Section 1.4 over section 2.6 (round 3's ruling 3): any exception's message may quote the request (`int()`'s does),
    so the record names the type and the frames, and never holds the message, `args` or the exception itself."""
    watch.append("ZQX-")
    async with client_for(make_deps(), probe_routes()) as client:
        r = await client.get("/api/value" + query, headers=await token(client, watch))
        assert await envelope(r) == (500, "internal", "internal error") and "ZQX" not in await r.text()
    failed = failed_record(caplog)
    message = failed.getMessage()
    assert message.startswith("request failed: method=GET route=/api/value error=ValueError\nbuiltins.ValueError\n  File ")
    assert frame_of("value", message) and "ZQX-" not in message + repr(failed.args) + str(failed.__dict__)
    assert "ZQX-" not in caplog.text and "invalid literal" not in caplog.text


def test_an_error_graph_is_logged_once_each_and_up_to_a_bound():
    """Round 3's ruling 3 (a): past its bound the walk stops and says so (a cycle is the next test's)."""
    trace, kinds = server._trace(ExceptionGroup("ZQX-MANY", [ValueError(f"ZQX-{i}") for i in range(200)]))
    lines = trace.split("\n")
    assert lines[0] == "builtins.ExceptionGroup" and lines[-1] == "..." and set(lines[1:-1]) == {"builtins.ValueError"}
    assert len(lines) == server.TRACE_MAX + 1 and kinds == "" and "ZQX" not in trace
    lone = RuntimeError("ZQX-LONE")                                                   # a cause that is no context
    lone.__cause__ = pytest.raises(ValidationError, Strict.model_validate, {"n": "ZQX-N"}).value
    trace, kinds = server._trace(lone)
    assert kinds == "int_parsing" and trace.startswith("builtins.RuntimeError\npydantic_core.") and "ZQX" not in trace


def test_the_errors_part_names_each_distinct_type_once_and_up_to_a_bound():
    """M7-1b ruling 6 (R4A-NF-5): the record is bounded in its `errors=` part too. One word for each error made a list of
    1000 invalid items 1000 words; it holds the distinct types in first-seen order, `TRACE_MAX` at most, then `...`."""
    class Many(BaseModel):
        n: list[int]
        s: str

    err = pytest.raises(ValidationError, Many.model_validate, {"n": ["ZQX-N"] * 1000, "s": 1}).value
    trace, kinds = server._trace(err)
    assert err.error_count() == 1001 and kinds == "int_parsing string_type" and "ZQX" not in trace + kinds
    outer = RuntimeError("ZQX-OUTER")                                                 # across the graph: still once each
    outer.__cause__, err.__context__ = err, pytest.raises(ValidationError, Strict.model_validate, {"n": "ZQX-N"}).value
    assert server._trace(outer)[1] == "int_parsing string_type"

    def custom(count: int) -> ValidationError:
        return ValidationError.from_exception_data("ZQX-TITLE", [
            {"type": PydanticCustomError(f"kind_{i % (count - 1)}", "ZQX-MESSAGE"), "loc": ("ZQX-LOC",), "input": "ZQX-INPUT"}
            for i in range(count)])

    names = [f"kind_{i}" for i in range(server.TRACE_MAX + 4)]
    assert server._trace(custom(server.TRACE_MAX + 1))[1] == " ".join(names[:server.TRACE_MAX])     # the bound itself: whole
    assert server._trace(custom(server.TRACE_MAX + 5))[1] == " ".join(names[:server.TRACE_MAX] + ["..."])


def test_a_cycle_in_an_error_graph_ends_the_walk_under_a_hard_bound():
    """Round 4's ruling 4 (R3B-NF-2): each exception once, so a cycle ends. It runs in a process of its own with a
    timeout: a walk that regressed into a loop fails here and is killed, where it would hang the suite and grow."""
    code = ("from ds_agents.api import server\n"
            "one, two = KeyError('ZQX-ONE'), OSError('ZQX-TWO')\n"
            "one.__context__, two.__context__ = two, one\n"
            "print(repr(server._trace(one)))\n")
    env = os.environ | {"PYTHONPATH": os.pathsep.join(p for p in sys.path if p)}
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60, env=env, check=True)
    assert done.stdout.strip() == repr(("builtins.KeyError\nbuiltins.OSError", ""))


def test_the_walk_of_an_error_graph_is_bounded_by_its_steps_too():
    """Round 4's ruling 4: the bound on distinct exceptions never trips on repeats (a cycle walked without the dedupe, a
    group that holds one exception many times), so the steps are bounded as well and the trace says so."""
    same = ValueError("ZQX-SAME")
    trace, kinds = server._trace(ExceptionGroup("ZQX-MANY", [same] * server.WALK_MAX))
    assert trace == "builtins.ExceptionGroup\nbuiltins.ValueError\n..." and kinds == ""
    trace, _ = server._trace(ExceptionGroup("ZQX-MANY", [same] * (server.WALK_MAX - 1)))       # the group and its members
    assert trace == "builtins.ExceptionGroup\nbuiltins.ValueError" and server.WALK_MAX > 2 * server.TRACE_MAX


def raised(call) -> BaseException:
    try:
        call()
    except BaseException as err:  # noqa: BLE001 - the error itself, with its traceback
        return err
    raise AssertionError("nothing was raised")


def chain(cause: BaseException) -> None:
    raise RuntimeError("ZQX-TOP") from cause


def test_an_exception_is_logged_with_its_last_64_frames_at_most():
    """Round 4's ruling 4: a deep stack (a RecursionError's thousand frames) is its last `FRAMES_MAX`, after a `...`."""
    def down(n: int) -> None:
        if n == 0:
            raise ValueError("ZQX-DEEP")
        down(n - 1)

    def forever() -> None:
        forever()

    def lines_of(err: BaseException) -> list[str]:
        trace, kinds = server._trace(err)
        assert kinds == "" and "ZQX" not in trace
        return trace.split("\n")

    whole = lines_of(raised(lambda: down(server.FRAMES_MAX - 3)))                     # `raised`, the lambda, then `down`s
    assert whole[0] == "builtins.ValueError" and len(whole) == 1 + server.FRAMES_MAX == 65 and "  ..." not in whole
    assert whole[1].endswith(", in raised") and whole[-1].endswith(".down")
    cut = lines_of(raised(lambda: down(server.FRAMES_MAX - 2)))                       # one frame more
    assert cut[:2] == ["builtins.ValueError", "  ..."] and len(cut) == 2 + server.FRAMES_MAX
    assert cut[2].endswith("<lambda>") and cut[-1].endswith(".down")                  # the last frames: where it was raised
    deep = raised(forever)
    assert isinstance(deep, RecursionError)
    lines = lines_of(deep)
    assert lines[:2] == ["builtins.RecursionError", "  ..."] and len(lines) == 2 + server.FRAMES_MAX
    assert all(line.endswith(".forever") for line in lines[2:])
    lines = lines_of(raised(lambda: chain(deep)))                                     # per exception, not per record
    assert lines[0] == "builtins.RuntimeError" and lines.count("  ...") == 1 and len(lines) == 1 + 3 + 2 + server.FRAMES_MAX


@pytest.mark.parametrize("status, chained, first", [
    (500, True, "request failed outside the app: status=500 error=RuntimeError"),
    (504, False, "request failed outside the app: status=504 error=NoneType")], ids=["error", "timeout"])
def test_a_failure_outside_the_app_is_logged_by_its_frames_and_never_its_message(status, chained, first, watch, caplog):
    """Round 4's ruling 4: `handle_error` is aiohttp's last resort for what no middleware saw (its 504 comes with no
    exception). Its record is `_trace`'s, never `exc_info`: no record the api writes holds an exception's message."""
    watch.append("ZQX-")
    exc = raised(lambda: chain(raised(lambda: int("ZQX-INT")))) if chained else None
    request = types.SimpleNamespace(writer=types.SimpleNamespace(output_size=0))
    response = server._Protocol.handle_error(None, request, status, exc, "ZQX-MESSAGE")
    assert response.status == status and response.body is None and response.headers["Cache-Control"] == "no-store"
    assert response.headers["Content-Security-Policy"] == CSP and response.headers["X-Content-Type-Options"] == "nosniff"
    message = failed_record(caplog).getMessage()
    lines = message.split("\n")
    assert lines[0] == first and "ZQX-" not in caplog.text and "invalid literal" not in caplog.text
    if chained:
        assert lines[1] == "builtins.RuntimeError" and "builtins.ValueError" in lines and lines[2].startswith('  File "')
        assert re.search(r'\n  File "[^"\n]*test_server\.py", line \d+, in chain\n', message)
    else:
        assert lines[1:] == [""]


async def test_a_json_body_over_64_kib_is_413_bad_request(static, watch):
    async with client_for(make_deps(), probe_routes()) as client:
        bearer = await token(client, watch)
        fits = json.dumps({"text": "a" * (64 * 1024 - 12)})
        assert len(fits) == 64 * 1024
        r = await client.post("/api/echo", data=fits, headers=bearer | {"Content-Type": "application/json"})
        assert r.status == 200 and len((await r.json())["text"]) == 64 * 1024 - 12
        r = await client.post("/api/echo", data=fits + " ", headers=bearer | {"Content-Type": "application/json"})
        status, code, message = await envelope(r)
        assert (status, code) == (413, "bad_request") and "64 KiB" in message
    assert server.JSON_MAX_BYTES == 64 * 1024


async def test_a_database_that_is_down_is_503_unavailable_and_the_log_names_only_the_type(static, watch, caplog):
    watch.append("ZQX-host")
    async with client_for(make_deps(), probe_routes()) as client:
        bearer = await token(client, watch)
        for path, kind in (("/api/db", "OperationalError"), ("/api/pool", "PoolTimeout")):
            caplog.clear()
            status, code, message = await envelope(await client.get(path, headers=bearer))
            assert (status, code) == (503, "unavailable") and "ZQX" not in message, path
            assert any(kind in line for line in api_lines(caplog)), path


# --- logging (section 2.7) --------------------------------------------------------------------------------------------


async def test_one_line_per_request_names_the_routes_pattern_never_the_url(static, watch, caplog, monkeypatch):
    monkeypatch.setattr("ds_agents.api.routes.artifacts.routes", web.RouteTableDef())   # B-3: M7-6's routes shadow the probe's
    watch += ["ZQX-ID-77", "ZQX-QUERY", "ZQX-PATH"]
    async with client_for(make_deps(), probe_routes()) as client:
        bearer = await token(client, watch)
        caplog.clear()
        await client.get("/api/things/ZQX-ID-77?poll=ZQX-QUERY", headers=bearer)
        await client.get("/api/things/ZQX-ID-77?poll=ZQX-QUERY")
        await client.get("/api/ZQX-PATH", headers=bearer)
        await client.get("/ZQX-PATH?x=ZQX-QUERY")
        await client.get("/static/app.js?v=ZQX-QUERY")
        await client.get("/static/ZQX-PATH.js")
        await client.get("/")
        await client.get("/api/artifacts/ZQX-PATH/a/b/download?sig=ZQX-QUERY&exp=1")
    lines = [line for line in api_lines(caplog) if line.startswith("request ")]
    assert [re.sub(r"ms=\d+$", "ms=N", line) for line in lines] == [
        "request method=GET route=/api/things/{id} status=200 ms=N",
        "request method=GET route=/api/things/{id} status=401 ms=N",
        "request method=GET route=- status=404 ms=N",
        "request method=GET route=- status=404 ms=N",
        "request method=GET route=/static/{path} status=200 ms=N",
        "request method=GET route=/static/{path} status=404 ms=N",
        "request method=GET route=/ status=200 ms=N",
        "request method=GET route=/api/artifacts/{ref}/download status=200 ms=N"]
    assert all(re.search(r" ms=\d+$", line) for line in lines)


# --- the route table (sections 2.5, 3.1; ruling 10) -------------------------------------------------------------------


async def test_every_api_route_of_the_built_app_but_the_sign_in_refuses_tma_and_no_header(static, watch):
    """ARGUS's `test_every_api_route_requires_auth` over `build_app`'s own table, each refusal with section 2.3's headers."""
    deps = make_deps()
    app = server.build_app(deps)
    app.add_routes(probe_routes())
    raw_init = sign_init_data()
    watch.append(raw_init)
    walked = []
    async with support.TestClient(support.TestServer(app)) as client:
        for route in app.router.routes():
            info = route.resource.get_info()
            path = re.sub(r"\{[^}]+\}", "x", info.get("path") or info["formatter"])
            method = "GET" if route.method == "*" else route.method
            if not path.startswith("/api/") or (method, path) == ("POST", "/api/session"):
                continue
            walked.append((method, path))
            for headers in ({}, {"Authorization": "tma " + raw_init}, {"Authorization": "tma " + raw_init, "Host": EDGE_HOST}):
                r = await client.request(method, path, headers=headers)
                assert r.status == 401 and r.headers["Cache-Control"] == "no-store", (method, path)
                assert r.headers["Content-Security-Policy"] == CSP, (method, path)
                if method != "HEAD":
                    assert (await r.json())["error"]["code"] == "expired", (method, path)
    assert {("GET", "/api/things/x"), ("POST", "/api/echo"), ("GET", "/api/artifacts/x/download")} <= set(walked)
    assert ("POST", "/api/session") in {(r.method, r.resource.canonical) for r in app.router.routes()}
    assert deps.pool.sessions == {}


def test_build_app_is_pure_wiring_and_the_start_calls_each_modules_setup_hook_in_order(static, monkeypatch):
    called = []
    for module in routes.MODULES:
        monkeypatch.setattr(module, "setup", lambda app, name=module.__name__: called.append((name, app)), raising=False)
    monkeypatch.delattr(routes.MODULES[2], "setup")                    # a module may define none (section 3.1)
    deps = make_deps()
    app = server.build_app(deps)
    assert called == [] and app[DEPS] is deps                          # ruling 10: `build_app` runs no hook
    assert app.middlewares[0] is server.errors and app.middlewares[1] is auth.middleware
    server.setup_modules(app)
    names = [m.__name__ for m in routes.MODULES]
    assert [name for name, _ in called] == names[:2] + names[3:] and all(got is app for _, got in called)


# --- the heartbeat and the start (sections 2.1, 2.7) ------------------------------------------------------------------


def heartbeat_rows(pg_dsn: str) -> list[tuple]:
    with psycopg.connect(pg_dsn, autocommit=True) as conn:
        return conn.execute("SELECT instance, detail, beat_at <= clock_timestamp() FROM core.heartbeats "
                            "WHERE service = 'api'").fetchall()


async def test_pg_the_heartbeat_row_api_carries_the_counters_as_they_are_at_each_beat(pg_dsn, static):
    async with pg_deps(pg_dsn) as deps, client_for(deps) as client:
        beater = server.heartbeater(deps, "2026-06-01T10:00:00+00:00")
        assert beater.service == "api"
        await beater.beat_once()
        ((instance, detail, in_the_past),) = heartbeat_rows(pg_dsn)
        assert instance == beater.instance and in_the_past
        assert detail["counters"] == {} and detail["pid"] == os.getpid() and detail["started_at"] == "2026-06-01T10:00:00+00:00"
        assert detail["version"] == metadata.version("ds-agents")
        assert (await client.post("/api/session")).status == 401            # a handler adds; the next beat reads (F2-5)
        deps.counters["streams_open"] = 3
        await beater.beat_once()
        ((_, detail, _),) = heartbeat_rows(pg_dsn)                           # still one row for this instance
        assert detail["counters"] == {"auth_refused:missing_field": 1, "streams_open": 3}


async def wait_for(check, what: str, seconds: float = 20.0):
    for _ in range(int(seconds / 0.05)):
        found = check()
        if asyncio.iscoroutine(found):
            found = await found
        if found:
            return found
        await asyncio.sleep(0.05)
    raise AssertionError(f"timed out waiting for {what}")


async def test_pg_serve_starts_in_the_contracts_order_answers_and_stops_cleanly(pg_dsn, static, monkeypatch, caplog):
    """Section 2.1: the pool, `SELECT 1`, the heartbeater, each module's hook, then listen; a stop closes the pool."""
    monkeypatch.setenv("DSA_DB_URL", pg_dsn + " options='-c role=dsa_api'")
    order: list[str] = []
    pools = []
    make_pool = server.make_pool

    def pool_made(conninfo, **kw):
        order.append(f"pool {kw['name']} {kw['min_size']}..{kw['max_size']}")
        pools.append(make_pool(conninfo, **kw))
        return pools[-1]

    monkeypatch.setattr(server, "make_pool", pool_made)
    runner = server.runner

    def runner_made(app):                                                 # the protocol of the api's own: never a plain AppRunner
        order.append("runner")
        return runner(app)

    monkeypatch.setattr(server, "runner", runner_made)
    monkeypatch.setattr(sse, "setup", lambda app: order.append(f"hook, heartbeat rows: {len(heartbeat_rows(pg_dsn))}"),
                        raising=False)
    port, stopping = unused_port(), asyncio.Event()

    class Client:                                                         # `raw` wants only the port
        pass

    Client.port = port
    task = asyncio.create_task(server.serve(support.config(), host="127.0.0.1", port=port, stopping=stopping))
    try:
        async def listening():
            if task.done():
                task.result()
            try:
                return await raw(Client, "/?q=ZQX-QUERY")
            except OSError:
                return None

        status, headers, body = await wait_for(listening, "the api to listen")
        assert status == 200 and headers["content-security-policy"] == CSP and b"console" in body
        assert (await raw(Client, "/healthz"))[::2] == (404, b"")
        reader, writer = await asyncio.open_connection("127.0.0.1", port)   # what the parser refuses: the api's empty 400
        writer.write(b"GET /?q=ZQX-QUERY HTTP/9.9\r\nHost: h\r\n\r\n")
        refused = await asyncio.wait_for(reader.read(), 5)
        writer.close()
        assert refused.split()[1] == b"400" and refused.endswith(b"\r\n\r\n") and CSP.encode() in refused
        status, headers, body = await raw(Client, "/api/me")
        assert status == 401 and headers["cache-control"] == "no-store" and json.loads(body)["error"]["code"] == "expired"
        ((_, detail, _),) = heartbeat_rows(pg_dsn)
        assert detail["pid"] == os.getpid() and re.fullmatch(r"20\d\d-.*\+00:00", detail["started_at"])
    finally:
        stopping.set()
        await asyncio.wait_for(task, 20)
    assert task.result() is None
    assert order == ["pool api 1..8", "hook, heartbeat rows: 1", "runner"] and pools[0].closed
    assert not [r for r in caplog.records if r.name == "aiohttp.access"]                      # the access log is off
    assert "ZQX-QUERY" not in caplog.text and any("listening" in line for line in api_lines(caplog))


class LostPool:
    closed = False

    def __init__(self, error: Exception) -> None:
        self.error = error

    async def open(self, **kw) -> None:
        raise self.error

    async def close(self) -> None:
        self.closed = True


@pytest.mark.parametrize("error", [psycopg.OperationalError("connection to ZQX-host failed"), PoolTimeout("ZQX-host")])
async def test_serve_without_a_database_is_exit_70_naming_only_the_errors_type(error, static, monkeypatch, watch):
    watch.append("ZQX-host")
    monkeypatch.setenv("DSA_DB_URL", "postgresql://dsa_api:ZQX-password@ZQX-host/dsa")
    watch.append("ZQX-password")
    pool = LostPool(error)
    monkeypatch.setattr(server, "make_pool", lambda conninfo, **kw: pool)
    with pytest.raises(server.ServeExit) as caught:
        await server.serve(support.config(), host="127.0.0.1", port=unused_port())
    assert caught.value.code == 70 and "ZQX" not in str(caught.value) and type(error).__name__ in str(caught.value)
    assert pool.closed


# --- `dsa serve api` (section 2.1) ------------------------------------------------------------------------------------

ENV = {"DSA_INITDATA_KEY": support.INITDATA_KEY.hex(), "DSA_TAG_KEY": support.TAG_KEY.hex(),
       "DSA_TELEGRAM_ALLOWED_USER_ID": str(support.OWNER_ID), "DSA_DB_URL": "postgresql://dsa_api@db.invalid/dsa"}
NAMES = ("DSA_INITDATA_KEY", "DSA_TAG_KEY", "DSA_TELEGRAM_ALLOWED_USER_ID", "DSA_DB_URL", "PGHOST", "DS_WEBAPP_PUBLIC_URL",
         "DSA_INITDATA_MAX_AGE_S", "DSA_SESSION_TTL_S", "DSA_API_MAX_STREAMS", "DSA_UPLOAD_MAX_BYTES", "DSA_UPLOAD_MAX_OPEN",
         "DSA_UPLOAD_TTL_S", "DSA_UPLOAD_DISK_FLOOR_GIB")


@pytest.fixture
def env(monkeypatch):
    def set_env(**over: str | None) -> None:
        for name in NAMES:
            monkeypatch.delenv(name, raising=False)
        for name, value in (ENV | over).items():
            if value is not None:
                monkeypatch.setenv(name, value)

    return set_env


def test_dsa_serve_api_is_a_service_of_the_parser(env, monkeypatch):
    from ds_agents import cli

    seen = []
    monkeypatch.setattr(cli_serve, "setup_logging", lambda service: seen.append(("log", service)))

    async def serve(config):
        seen.append(("serve", config, type(asyncio.get_running_loop()).__name__))

    monkeypatch.setattr(server, "serve", serve)
    env()
    assert cli.main(["serve", "api"]) == 0
    assert seen[0] == ("log", "api") and seen[1][1].owner_id == support.OWNER_ID
    assert seen[1][1].initdata_key == support.INITDATA_KEY and seen[1][1].tag_key == support.TAG_KEY
    assert "Selector" in seen[1][2] or os.name != "nt"                   # the selector loop on win32 (cli_serve.py)
    sub = argparse.ArgumentParser().add_subparsers()
    cli_serve.register(sub)
    assert list(sub.choices["serve"]._actions[1].choices) == ["gateway", "orchestrator", "sandboxd", "api"]


@pytest.mark.parametrize("over, name", [
    ({"DSA_INITDATA_KEY": None}, "DSA_INITDATA_KEY"), ({"DSA_INITDATA_KEY": ""}, "DSA_INITDATA_KEY"),
    ({"DSA_INITDATA_KEY": "zz" + "1d" * 31}, "DSA_INITDATA_KEY"), ({"DSA_TAG_KEY": None}, "DSA_TAG_KEY"),
    ({"DSA_TAG_KEY": ""}, "DSA_TAG_KEY"), ({"DSA_TAG_KEY": "7A" * 32}, "DSA_TAG_KEY"),
    ({"DSA_TAG_KEY": "7a" * 31}, "DSA_TAG_KEY"), ({"DSA_TELEGRAM_ALLOWED_USER_ID": None}, "DSA_TELEGRAM_ALLOWED_USER_ID"),
    ({"DSA_TELEGRAM_ALLOWED_USER_ID": "0"}, "DSA_TELEGRAM_ALLOWED_USER_ID"),
    ({"DSA_TELEGRAM_ALLOWED_USER_ID": "-5"}, "DSA_TELEGRAM_ALLOWED_USER_ID"), ({"DSA_DB_URL": None}, "DSA_DB_URL"),
    ({"DSA_INITDATA_MAX_AGE_S": "3601"}, "DSA_INITDATA_MAX_AGE_S"), ({"DSA_SESSION_TTL_S": "43201"}, "DSA_SESSION_TTL_S")])
def test_dsa_serve_api_exits_2_on_a_refused_configuration_naming_the_variable_never_its_value(over, name, env, monkeypatch,
                                                                                                capsys):
    async def serve(config):
        raise AssertionError("a refused configuration never starts the server")

    monkeypatch.setattr(server, "serve", serve)
    env(**over)
    assert cli_serve._api() == 2
    out = capsys.readouterr()
    assert out.out == "" and out.err.startswith("dsa serve api: ") and name in out.err
    for value in [v for v in (ENV | over).values() if v and len(v) > 3]:
        assert value not in out.err, name


@pytest.mark.parametrize("raised, code", [
    (None, 0), (KeyboardInterrupt(), 0), (server.ServeExit(70, "database lost: PoolTimeout"), 70),
    (psycopg.OperationalError("connection to ZQX-host failed"), 70), (PoolTimeout("ZQX-host"), 70),
    (ApiConfigError("DSA_DB_URL is not set"), 2), (RuntimeError("an unexpected error"), 1)])
def test_dsa_serve_api_exit_codes(raised, code, env, monkeypatch, capsys, caplog):
    async def serve(config):
        if raised is not None:
            raise raised

    monkeypatch.setattr(server, "serve", serve)
    env()
    assert cli_serve._api() == code
    err = capsys.readouterr().err
    assert "ZQX" not in err and (err.startswith("dsa serve api: ") if code in (2, 70) else err == "")
    critical = [r for r in caplog.records if r.levelno == logging.CRITICAL]
    assert (len(critical) == 1 and critical[0].name == "ds_agents.api" and critical[0].exc_info) if code == 1 else not critical
