"""The resumable upload routes (docs/contracts/M7.md sections 3.2, 4 and 7.1; F2-7, F2-9, S2-8, S2-9, C6-1; M7-6's acceptance).

The app over a real pool on a pg clone (`support.pg_deps`, as `dsa_api`), `DS_AGENTS_HOME` under `tmp_path`, and the module's
seams patched where a test says so: `_disk_free` (a roomy disk unless a test sets it), `_write_chunk` (a slow or held write)
and the `after_mkdir` and `after_rename` hooks (an injected crash)."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import threading
from datetime import datetime, timedelta
from typing import Any

import psycopg
import pytest
from aiohttp.test_utils import TestClient, TestServer
from psycopg.types.json import Jsonb

from ds_agents.api import auth, server, sse, uploads
from ds_agents.gateway.inbox import safe_name
from ds_agents.payloads import Ingest
from tests.api.support import OWNER_ID, client_for, pg_deps, sha

pytestmark = pytest.mark.pg

TOKEN = "uploads-token-sentinel".ljust(43, "x")
BEARER = {"Authorization": f"Bearer {TOKEN}"}
CHUNK = uploads.CHUNK_BYTES
GIB = 1 << 30
RUN = "run_" + "0" * 25 + "7"
CHECKS: list[float] = []                 # the session checks the held-write test records


def key(n: int) -> str:
    return f"upload-action-{n:06d}"


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setenv("DS_AGENTS_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("DSA_PATHS_VIEW", "container")       # the api's view: GET reads the profile from paths().cas
    monkeypatch.setattr(uploads, "_disk_free", lambda path: 1 << 40)
    return tmp_path / "home" / "workspace" / "inbox" / "uploads"


@pytest.fixture
def admin(pg_dsn):
    with psycopg.connect(pg_dsn, autocommit=True) as conn:
        conn.execute("INSERT INTO core.sessions (token_sha256, user_id, expires_at) VALUES (%s, %s, now() + interval '1 hour')",
                     (sha(TOKEN), OWNER_ID))
        conn.execute("INSERT INTO core.projects (id, title, data_policy) VALUES ('demo', 'Demo', 'cloud_ok'), "
                     "('secret', 'Secret', 'local_only')")
        yield conn


def commands(admin) -> list[tuple]:
    return admin.execute("SELECT id, kind, run_id, payload, actor, dedupe_key, status FROM core.commands ORDER BY id").fetchall()


class Api:
    def __init__(self, client, deps) -> None:
        self.client, self.deps = client, deps

    async def call(self, method: str, path: str, **kw: Any) -> tuple[int, Any]:
        response = await self.client.request(method, path, headers={**BEARER, **kw.pop("headers", {})}, **kw)
        body = await response.read()
        return response.status, json.loads(body) if body else None

    async def create(self, n: int, **body: Any) -> tuple[int, Any]:
        return await self.call("POST", "/api/uploads", json=body, headers={"Idempotency-Key": key(n)})

    async def put(self, uid: str, offset: int, data: bytes) -> tuple[int, Any]:
        return await self.call("PUT", f"/api/uploads/{uid}/chunk?offset={offset}", data=data,
                               headers={"Content-Type": "application/octet-stream"})

    async def finish(self, uid: str) -> tuple[int, Any]:
        return await self.call("POST", f"/api/uploads/{uid}/finish")

    async def get(self, uid: str) -> tuple[int, Any]:
        return await self.call("GET", f"/api/uploads/{uid}")

    async def send(self, uid: str, data: bytes, start: int = 0) -> None:
        for offset in range(start, len(data), CHUNK):
            status, out = await self.put(uid, offset, data[offset:offset + CHUNK])
            assert status == 200 and out["received"] == min(offset + CHUNK, len(data)), out

    async def upload(self, n: int, data: bytes, **body: Any) -> tuple[str, Any]:
        status, out = await self.create(n, **({"file_name": "sales.csv", "size_bytes": len(data)} | body))
        assert status == 201, out
        await self.send(out["upload_id"], data)
        status, accepted = await self.finish(out["upload_id"])
        assert status == 202, accepted
        return out["upload_id"], accepted


@pytest.fixture
async def api(pg_dsn, admin, root):
    async with pg_deps(pg_dsn) as deps, client_for(deps) as client:
        yield Api(client, deps)


def body_of(n: int) -> bytes:
    return hashlib.sha256(str(n).encode()).digest() * 4 + b"a,b\n1,2\n"


# --- create, chunks, finish ------------------------------------------------------------------------------------------------


async def test_an_upload_cut_after_chunk_3_resumes_after_an_api_restart_and_finishes_with_the_right_hash(
        pg_dsn, admin, root, caplog):
    caplog.set_level(logging.DEBUG)
    data = os.urandom(3 * CHUNK + 1000)
    digest = hashlib.sha256(data).hexdigest()
    async with pg_deps(pg_dsn) as deps, client_for(deps) as client:
        api = Api(client, deps)
        status, out = await api.create(1, file_name="Sales 2026.csv", size_bytes=len(data), project_id="demo")
        assert status == 201 and out["upload_id"] == uploads.upload_id(key(1)) and out["status"] == "open"
        assert (out["received"], out["chunk_bytes"], out["file"], out["command_id"]) == (0, CHUNK, None, None)
        uid = out["upload_id"]
        for offset in (0, CHUNK, 2 * CHUNK):                          # the cut: three chunks, then the api goes away
            assert (await api.put(uid, offset, data[offset:offset + CHUNK]))[0] == 200
    async with pg_deps(pg_dsn) as deps, client_for(deps) as client:  # a restart: the state is in the files
        api = Api(client, deps)
        status, out = await api.get(uid)
        assert (status, out["status"], out["received"]) == (200, "open", 3 * CHUNK)
        await api.send(uid, data, start=out["received"])
        status, accepted = await api.finish(uid)
        assert (status, accepted["kind"], accepted["run_id"]) == (202, "ingest", None)
        status, out = await api.get(uid)
    assert (status, out["status"], out["received"], out["command_id"]) == (200, "finished", len(data), accepted["command_id"])
    assert out["file"] == {"ref": f"art://demo/sha256/{digest}", "file_name": "Sales 2026.csv", "media_type": "text/csv",
                           "size_bytes": len(data)} and out["withheld"] == []
    stored = safe_name("Sales 2026.csv")
    assert (root / uid / stored).read_bytes() == data and not (root / f"{uid}.part").exists()
    [(command_id, kind, run_id, payload, actor, dedupe_key, state)] = commands(admin)
    assert (command_id, kind, run_id, actor, dedupe_key, state) == (
        accepted["command_id"], "ingest", None, f"console:{OWNER_ID}", f"api:upload:{uid}", "new")
    assert Ingest.model_validate(payload) == Ingest(
        source="upload", inbox_path=f"uploads/{uid}/{stored}", file_name="Sales 2026.csv", size_bytes=len(data),
        sha256=digest, media_type="text/csv", project_id="demo", caption="")
    for secret in (digest, digest[:12], "Sales 2026", str(root), TOKEN):     # no name, hash or path in a log line
        assert secret not in caplog.text


async def test_a_wrong_offset_is_409_and_the_client_resumes_from_a_re_read(api):
    data = os.urandom(CHUNK + 10)
    status, out = await api.create(2, file_name="t.csv", size_bytes=len(data))
    uid = out["upload_id"]
    assert (await api.put(uid, CHUNK, data[CHUNK:]))[0] == 409       # ahead of the .part
    status, out = await api.get(uid)
    assert out["received"] == 0
    assert (await api.put(uid, 0, data[:CHUNK]))[0] == 200
    status, body = await api.put(uid, 0, data[:CHUNK])                # an offset already written
    assert (status, body["error"]["code"]) == (409, "conflict")
    assert (await api.get(uid))[1]["received"] == CHUNK


@pytest.mark.parametrize("cut", [-1, +1])
async def test_a_chunk_of_the_wrong_length_is_400_and_writes_nothing(api, root, cut):
    data = b"x" * 100
    status, out = await api.create(3, file_name="t.csv", size_bytes=len(data))
    uid = out["upload_id"]
    status, body = await api.put(uid, 0, data + b"y" if cut > 0 else data[:-1])
    assert (status, body["error"]["code"]) == (400, "bad_request")
    assert (root / f"{uid}.part").stat().st_size == 0
    assert (await api.put(uid, 100, b""))[0] == 400                   # an offset at or past the end has no chunk


async def test_concurrent_chunks_same_offset(api, root, monkeypatch):
    """Two PUTs at offset 0 started together while a slow write holds the first: one 200, one 409, chunk 0 stored once."""
    data = os.urandom(CHUNK + 5000)
    real, entered, release = uploads._write_chunk, threading.Event(), threading.Event()

    def slow(path, offset, chunk):
        entered.set()
        release.wait(10)
        real(path, offset, chunk)

    monkeypatch.setattr(uploads, "_write_chunk", slow)
    status, out = await api.create(4, file_name="t.csv", size_bytes=len(data), sha256=hashlib.sha256(data).hexdigest())
    uid = out["upload_id"]
    first = asyncio.ensure_future(api.put(uid, 0, data[:CHUNK]))
    while not entered.is_set():
        await asyncio.sleep(0.01)
    second = asyncio.ensure_future(api.put(uid, 0, data[:CHUNK]))
    await asyncio.sleep(0.3)                                          # the second waits on the upload's lock
    assert not second.done()
    release.set()
    answers = sorted([(await first)[0], (await second)[0]])
    assert answers == [200, 409]
    assert (root / f"{uid}.part").stat().st_size == CHUNK
    monkeypatch.setattr(uploads, "_write_chunk", real)
    await api.send(uid, data, start=CHUNK)
    assert (await api.finish(uid))[0] == 202
    assert (await api.get(uid))[1]["file"]["ref"].endswith(hashlib.sha256(data).hexdigest())


async def test_a_declared_sha256_that_differs_is_409_at_finish_and_the_files_are_gone(api, root, admin):
    data = b"a,b\n1,2\n"
    status, out = await api.create(5, file_name="t.csv", size_bytes=len(data), sha256=hashlib.sha256(b"a,b\n1,3\n").hexdigest())
    uid = out["upload_id"]
    await api.send(uid, data)
    status, body = await api.finish(uid)
    assert (status, body["error"]) == (409, {"code": "conflict", "message": "sha256 differs: send the file again"})
    assert list(root.iterdir()) == [] and commands(admin) == []
    assert (await api.get(uid))[0] == 404


async def test_a_second_finish_answers_the_same_command(api, admin):
    uid, accepted = await api.upload(6, body_of(6))
    assert await api.finish(uid) == (202, accepted)
    assert len(commands(admin)) == 1


async def test_a_finish_before_every_byte_is_409(api):
    status, out = await api.create(7, file_name="t.csv", size_bytes=10)
    assert (await api.put(out["upload_id"], 0, b"x" * 10))[0] == 200
    status, out = await api.create(8, file_name="u.csv", size_bytes=10)
    assert (await api.finish(out["upload_id"]))[0] == 409


async def crash() -> None:
    raise RuntimeError("injected crash")


@pytest.mark.parametrize("recover", ["finish", "sweep"])
async def test_a_crash_between_the_rename_and_the_insert_is_recovered_with_exactly_one_command(api, admin, root, monkeypatch,
                                                                                               recover):
    data = body_of(9)
    status, out = await api.create(9, file_name="t.csv", size_bytes=len(data), project_id="demo")
    uid = out["upload_id"]
    await api.send(uid, data)
    monkeypatch.setattr(uploads, "after_rename", crash)
    assert (await api.finish(uid))[0] == 500
    status, out = await api.get(uid)
    assert (out["status"], out["command_id"], commands(admin)) == ("finished", None, [])
    monkeypatch.setattr(uploads, "after_rename", lambda: asyncio.sleep(0))
    if recover == "finish":
        assert (await api.finish(uid))[0] == 202
    else:
        await uploads.sweep(api.deps)                                  # the hourly pass completes step 4.4
    [row] = commands(admin)
    assert row[3]["sha256"] == hashlib.sha256(data).hexdigest() and row[3]["project_id"] == "demo"
    assert (await api.finish(uid))[1]["command_id"] == row[0] and len(commands(admin)) == 1


async def test_a_crash_after_the_folder_and_before_the_rename_leaves_the_upload_open_and_a_retry_completes_it(
        api, admin, root, monkeypatch):
    data = body_of(10)
    status, out = await api.create(10, file_name="t.csv", size_bytes=len(data))
    uid = out["upload_id"]
    await api.send(uid, data)
    monkeypatch.setattr(uploads, "after_mkdir", crash)
    assert (await api.finish(uid))[0] == 500
    assert (root / uid).is_dir() and list((root / uid).iterdir()) == []
    status, out = await api.get(uid)
    assert (out["status"], out["received"]) == ("open", len(data))   # F2-7: the file, not the folder
    monkeypatch.setattr(uploads, "after_mkdir", lambda: asyncio.sleep(0))
    assert (await api.finish(uid))[0] == 202
    [row] = commands(admin)
    assert row[3]["sha256"] == hashlib.sha256(data).hexdigest() and row[3]["project_id"] == "chat"   # projects.default


async def test_file_ref_carries_the_hash_and_the_project_and_is_withheld_into_a_local_only_project(api):
    data = body_of(11)
    digest = hashlib.sha256(data).hexdigest()
    uid, _ = await api.upload(11, data, project_id="demo")
    assert (await api.get(uid))[1]["file"]["ref"] == f"art://demo/sha256/{digest}"
    uid, _ = await api.upload(12, data)                               # no project_id: projects.default, read at finish
    assert (await api.get(uid))[1]["file"]["ref"] == f"art://chat/sha256/{digest}"
    uid, _ = await api.upload(13, data, project_id="secret")
    status, out = await api.get(uid)
    assert out["file"]["ref"] is None and out["withheld"] == ["file.ref"] and digest not in json.dumps(out)


async def test_a_create_retried_with_the_same_key_is_200_and_another_body_409_with_one_open_upload_counted(pg_dsn, admin, root):
    async with pg_deps(pg_dsn, upload_max_open=1) as deps, client_for(deps) as client:
        api = Api(client, deps)
        body = {"file_name": "t.csv", "size_bytes": 10, "project_id": "demo"}
        status, first = await api.create(14, **body)
        assert status == 201
        assert await api.create(14, **body) == (200, first)          # not 429: the retry is the open upload itself
        status, error = await api.create(14, **body | {"size_bytes": 11})
        assert (status, error["error"]["code"]) == (409, "conflict")
        assert sorted(p.name for p in root.iterdir()) == [f"{first['upload_id']}.json", f"{first['upload_id']}.part"]
        status, error = await api.create(15, **body)
        assert (status, error["error"]["code"]) == (429, "busy")
        assert (await api.call("POST", "/api/uploads", json=body))[0] == 400      # no Idempotency-Key


@pytest.mark.parametrize("name", ["a:b?.csv", "CON.csv", "x.csv. ", "‮gpj.exe", "表" * 251 + ".csv"],
                         ids=["colon", "reserved", "trailing", "bidi", "cjk-255"])
async def test_a_hostile_name_finishes_stored_as_safe_name_and_ingested_under_its_own_name(api, admin, root, name):
    data = body_of(16)
    uid, _ = await api.upload(16, data, file_name=name)
    assert (root / uid / safe_name(name)).read_bytes() == data
    status, out = await api.get(uid)
    assert out["file_name"] == out["file"]["file_name"] == name
    [row] = commands(admin)
    assert row[3]["file_name"] == name and row[3]["inbox_path"] == f"uploads/{uid}/{safe_name(name)}"


async def test_a_held_chunk_write_leaves_a_streams_heartbeat_and_session_check_on_time(pg_dsn, admin, root, monkeypatch):
    """S2-9: the 20 s write stands as one the test holds for 2 s, with the stream's 15 s timers scaled to 0.25 s; the
    heartbeats and the session checks keep coming while the write's thread holds the upload's lock."""
    admin.execute("INSERT INTO core.runs (id, project_id, tier, status, request, origin, data_policy, engines_profile) "
                  "VALUES (%s, 'demo', 'T1', 'running', '{}', 'cli', 'cloud_ok', 'free-proxy')", (RUN,))
    monkeypatch.setattr(sse, "HEARTBEAT_S", 0.25)
    monkeypatch.setattr(sse, "CHECK_S", 0.25)
    real_check = auth.session_owner

    async def session_owner(*args, **kw):
        CHECKS.append(asyncio.get_running_loop().time())
        return await real_check(*args, **kw)

    monkeypatch.setattr(auth, "session_owner", session_owner)
    real_write, entered, release = uploads._write_chunk, threading.Event(), threading.Event()

    def held(path, offset, chunk):
        entered.set()
        release.wait(10)
        real_write(path, offset, chunk)

    monkeypatch.setattr(uploads, "_write_chunk", held)
    async with pg_deps(pg_dsn) as deps:
        app = server.build_app(deps)
        server.setup_modules(app)                                     # the stream's state, as `serve` starts it
        async with TestClient(TestServer(app)) as client:
            await held_write_and_stream(Api(client, deps), entered, release)


async def held_write_and_stream(api: Api, entered: threading.Event, release: threading.Event) -> None:
    status, out = await api.create(17, file_name="t.csv", size_bytes=100)
    async with api.client.get(f"/api/runs/{RUN}/stream", headers=BEARER) as stream:
        assert stream.status == 200 and await stream.content.readuntil(b"\n\n") == sse.RETRY
        writing = asyncio.ensure_future(api.put(out["upload_id"], 0, b"x" * 100))
        while not entered.is_set():
            await asyncio.sleep(0.01)
        loop = asyncio.get_running_loop()
        started, beats = loop.time(), []
        checks = CHECKS
        checks.clear()
        while loop.time() - started < 2.0:
            frame = await asyncio.wait_for(stream.content.readuntil(b"\n\n"), 1.0)
            beats.append((loop.time(), frame))
        assert not writing.done()                                     # the write was held the whole time
        release.set()
        assert (await writing)[0] == 200
    assert {frame for _, frame in beats} == {sse.HEARTBEAT} and len(beats) >= 5
    assert max(b - a for (a, _), (b, _) in zip(beats, beats[1:], strict=False)) < 0.75
    assert len(checks) >= 5 and max(b - a for a, b in zip(checks, checks[1:], strict=False)) < 0.75


# --- the caps ----------------------------------------------------------------------------------------------------------------


async def test_the_size_cap_is_400_naming_size_bytes(pg_dsn, admin, root):
    async with pg_deps(pg_dsn, upload_max_bytes=100) as deps, client_for(deps) as client:
        status, body = await Api(client, deps).create(18, file_name="t.csv", size_bytes=101)
    assert (status, body["error"]) == (400, {"code": "bad_request", "message": "invalid or unknown field: size_bytes"})
    assert not root.exists() or list(root.iterdir()) == []


async def test_the_disk_floor_refuses_a_second_4_gib_upload_and_a_chunk_below_it_with_received_unchanged(api, root, monkeypatch):
    monkeypatch.setattr(uploads, "_disk_free", lambda path: 9 * GIB)
    status, out = await api.create(19, file_name="big.csv", size_bytes=4 * GIB)
    assert status == 201                                              # 9 GiB free: 4 GiB plus the 5 GiB floor fits
    status, body = await api.create(20, file_name="big2.csv", size_bytes=4 * GIB)
    assert (status, body["error"]["code"]) == (503, "unavailable") and body["error"]["message"].startswith("disk_low")
    monkeypatch.setattr(uploads, "_disk_free", lambda path: 5 * GIB + 10)
    status, body = await api.put(out["upload_id"], 0, b"x" * CHUNK)
    assert (status, body["error"]["code"]) == (503, "unavailable") and body["error"]["message"].startswith("disk_low")
    assert (await api.get(out["upload_id"]))[1]["received"] == 0 and (root / f"{out['upload_id']}.part").stat().st_size == 0


# --- delete and the hourly pass ----------------------------------------------------------------------------------------------


async def test_delete_removes_an_open_upload_refuses_a_finished_one_and_a_malformed_id_is_404(api, root):
    status, out = await api.create(21, file_name="t.csv", size_bytes=10)
    assert (await api.call("DELETE", f"/api/uploads/{out['upload_id']}"))[0] == 204
    assert list(root.iterdir()) == [] and (await api.get(out["upload_id"]))[0] == 404
    uid, _ = await api.upload(22, body_of(22))
    assert (await api.call("DELETE", f"/api/uploads/{uid}"))[0] == 409
    for path in ("/api/uploads/up_nope", "/api/uploads/" + "up_" + "I" * 26):
        assert (await api.call("GET", path))[0] == 404
        assert (await api.call("POST", path + "/finish"))[0] == 404
        assert (await api.call("PUT", path + "/chunk?offset=0", data=b"x"))[0] == 404


def age(root, uid: str, seconds: int) -> None:
    path = root / f"{uid}.json"
    meta = json.loads(path.read_bytes())
    meta["created_at"] = (datetime.fromisoformat(meta["created_at"]) - timedelta(seconds=seconds)).isoformat()
    path.write_bytes(json.dumps(meta).encode())


async def test_the_ttl_pass_deletes_old_open_and_settled_uploads_and_keeps_the_rest(api, admin, root):
    ttl = api.deps.config.upload_ttl_s
    _, old_open = await api.create(23, file_name="t.csv", size_bytes=10)
    _, new_open = await api.create(24, file_name="t.csv", size_bytes=10)
    old_done, accepted = await api.upload(25, body_of(25))
    old_waiting, _ = await api.upload(26, body_of(26))
    admin.execute("UPDATE core.commands SET status = 'done' WHERE id = %s", (accepted["command_id"],))
    for uid in (old_open["upload_id"], old_done, old_waiting):
        age(root, uid, ttl + 60)
    await uploads.sweep(api.deps)
    assert (await api.get(old_open["upload_id"]))[0] == 404 and (await api.get(old_done))[0] == 404
    assert (await api.get(new_open["upload_id"]))[0] == 200 and (await api.get(old_waiting))[0] == 200   # its ingest is new
    assert api.deps.counters["uploads_open"] == 1
    assert sorted(p.name for p in root.iterdir()) == sorted([
        f"{new_open['upload_id']}.json", f"{new_open['upload_id']}.part", f"{old_waiting}.json", old_waiting])
    admin.execute("UPDATE core.commands SET status = 'rejected', result = %s WHERE dedupe_key = %s",
                  (Jsonb({"ok": False, "code": "invalid_payload", "message": "x"}), f"api:upload:{old_waiting}"))
    await uploads.sweep(api.deps)
    assert (await api.get(old_waiting))[0] == 404


async def test_a_create_that_crashed_before_its_json_leaves_files_the_ttl_pass_deletes_once_old(api, root, monkeypatch):
    def crash(*args: Any) -> None:
        raise OSError("injected")

    with monkeypatch.context() as patch:
        patch.setattr(uploads, "_write_meta", crash)
        assert (await api.create(27, file_name="t.csv", size_bytes=10))[0] == 500
    uid = uploads.upload_id(key(27))
    (root / f"{uid}.json.tmp").write_bytes(b"{")                        # a crash inside `_write_meta`, before its replace
    orphans = sorted(p.name for p in root.iterdir())
    assert orphans == [f"{uid}.json.tmp", f"{uid}.part"]
    await uploads.sweep(api.deps)
    assert sorted(p.name for p in root.iterdir()) == orphans                 # young: a create may be writing them now
    old = os.stat(root / f"{uid}.part").st_mtime - api.deps.config.upload_ttl_s - 60
    for name in orphans:
        os.utime(root / name, (old, old))
    await uploads.sweep(api.deps)
    assert list(root.iterdir()) == []
