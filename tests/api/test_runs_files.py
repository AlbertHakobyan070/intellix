"""`POST /api/runs` and attached files, after M5-11 (docs/contracts/M7.md sections 3.1, 3.2 and 3.4; F2-2, S3-1, R3-2, R3-5,
FC-3; M7-6's acceptance).

The console never sends a ref: `StartRunIn.uploads` names the owner's own uploads, and the api builds each `RunFile` from
the `ingest` command its `finish` wrote (`dedupe_key` `api:upload:<id>`), as recorded. With a `local_only` project Q
holding an artifact X and a `cloud_ok` project P: naming X's hex, or sending `files` or `attachments`, is 400; an upload
into Q named by a run in P is 400; an open, rejected or unknown upload is 400 naming `uploads.<i>`; an ingest still `new`
is 409 naming it and writes nothing, and the same key once the pump has applied it is 202; `uploads` without `project_id`
is 400. The hermetic tests drive the app over `support.FakeDb` ("writes nothing" is its list of statements); the `pg`
tests run the real upload routes, the real pump and its `ingest` and `start_run` handlers."""
from __future__ import annotations

import hashlib
import os
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest
from psycopg.types.json import Jsonb

from ds_agents.api import auth
from ds_agents.artifacts.cas import LocalCas
from ds_agents.engine import commands, ingest
from ds_agents.payloads import RunFile, StartRun
from tests.api.support import NOW, OWNER_ID, FakeDb, client_for, make_deps, pg_deps, sha
from tests.engine.test_commands import Env as CommandsEnv

TOKEN = "runs-files-token-sentinel".ljust(43, "x")
BEARER = {"Authorization": f"Bearer {TOKEN}"}
UPLOAD = "up_" + "0" * 25 + "1"
X_HEX = "ab" * 32
REF = f"art://secret/sha256/{X_HEX}"
DATA = b"order_date,amount\n2026-01-03,1100\n"


async def post(client, body: Any, idem: str) -> tuple[int, Any]:
    response = await client.post("/api/runs", json=body, headers={**BEARER, "Idempotency-Key": idem})
    return response.status, await response.json()


def signed_in() -> FakeDb:
    db = FakeDb()
    db.sessions[sha(TOKEN)] = {"user_id": OWNER_ID, "created_at": NOW, "expires_at": NOW + timedelta(hours=1), "revoked": False,
                               "revoked_at": None, "local": False}
    return db


@pytest.mark.parametrize("field, value", [("files", []), ("files", [REF]), ("attachments", [REF]),
                                          ("files", [{"ref": REF, "file_name": "a.csv", "media_type": "text/csv",
                                                      "size_bytes": 1}])])
async def test_a_body_with_files_or_attachments_is_400_an_unknown_field(field, value):
    db = signed_in()
    async with client_for(make_deps(db)) as client:
        status, body = await post(client, {"text": "compare the arms", "project_id": "demo", field: value}, "files-action-00002")
    assert (status, body) == (400, {"error": {"code": "bad_request", "message": f"invalid or unknown field: {field}"}})
    assert db.statements == [auth.SQL_CHECK]


@pytest.mark.parametrize("uploads", [["nope"], [X_HEX], [UPLOAD] * 21, UPLOAD])
async def test_a_malformed_uploads_is_400_naming_the_field(uploads):
    db = signed_in()
    async with client_for(make_deps(db)) as client:
        status, body = await post(client, {"text": "compare the arms", "uploads": uploads}, "files-action-00003")
    assert status == 400 and body["error"]["code"] == "bad_request" and "uploads" in body["error"]["message"]
    assert "nope" not in body["error"]["message"] and X_HEX not in body["error"]["message"]
    assert db.statements == [auth.SQL_CHECK]


# --- pg: the real upload routes and the real pump -------------------------------------------------------------------------


@pytest.fixture
def world(pg_dsn, tmp_path, monkeypatch):
    monkeypatch.setenv("DS_AGENTS_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("DSA_PATHS_VIEW", raising=False)
    monkeypatch.setattr(os, "statvfs", lambda p: SimpleNamespace(f_bavail=1000, f_frsize=1 << 30), raising=False)
    monkeypatch.setattr("ds_agents.api.uploads._disk_free", lambda path: 1 << 40)
    monkeypatch.setattr(commands, "_HANDLERS", dict(commands._HANDLERS))
    ingest.register(LocalCas(tmp_path / "cas"), disk_floor_bytes=0)
    admin = psycopg.connect(pg_dsn, autocommit=True)
    admin.execute("INSERT INTO core.sessions (token_sha256, user_id, expires_at) VALUES (%s, %s, now() + interval '1 hour')",
                  (sha(TOKEN), OWNER_ID))
    admin.execute("INSERT INTO core.projects (id, title, data_policy) VALUES ('demo', 'P', 'cloud_ok'), "
                  "('secret', 'Q', 'local_only')")
    admin.execute("INSERT INTO core.runs (id, project_id, tier, status, request, origin, data_policy, engines_profile) "
                  "VALUES (%s, 'secret', 'T1', 'running', '{}', 'cli', 'local_only', 'free-proxy')", ("run_" + "0" * 26,))
    admin.execute("INSERT INTO core.artifacts (alias, sha256, project_id, run_id, revision, attempt, kind, media_type, "
                  "size_bytes, storage, location) VALUES (%s, %s, 'secret', %s, 1, 1, 'dataset.tabular', 'text/csv', 1, "
                  "'cas', 'x')", (f"art://secret/{'run_' + '0' * 26}/data.load/x", X_HEX, "run_" + "0" * 26))
    try:
        yield SimpleNamespace(admin=admin, env=CommandsEnv(pg_dsn))
    finally:
        admin.close()


async def upload(client, n: int, project: str | None, *, name: str = "sales.csv", finish: bool = True) -> str:
    body = {"file_name": name, "size_bytes": len(DATA)} | ({"project_id": project} if project else {})
    response = await client.post("/api/uploads", json=body, headers={**BEARER, "Idempotency-Key": f"files-upload-{n:05d}"})
    uid = (await response.json())["upload_id"]
    assert (await client.put(f"/api/uploads/{uid}/chunk?offset=0", data=DATA, headers=BEARER)).status == 200
    if finish:
        assert (await client.post(f"/api/uploads/{uid}/finish", headers=BEARER)).status == 202
    return uid


def written(world) -> list[tuple]:
    return world.admin.execute("SELECT payload FROM core.commands WHERE kind = 'start_run' ORDER BY id").fetchall()


@pytest.mark.pg
async def test_pg_an_upload_into_the_runs_project_is_forwarded_as_recorded_and_the_real_pump_starts_the_run(pg_dsn, world):
    async with pg_deps(pg_dsn) as deps, client_for(deps) as client:
        uid = await upload(client, 1, "demo", name="Sales 2026.csv")
        body = {"text": "plot sales by month", "project_id": "demo", "uploads": [uid]}
        pending = await post(client, body, "files-action-00010")
        assert pending == (409, {"error": {"code": "conflict", "message": "uploads.0: the file is still being stored: retry"}})
        assert written(world) == []
        pump = world.env.pump()
        try:
            assert await pump.run_once() == 1                         # the ingest: stored, and its data card run (ADR-0018 2.1)
            status, accepted = await post(client, {"text": "plot sales by month", "project_id": "demo", "uploads": [uid]},
                                          "files-action-00010")       # the same key, once applied (R3-2)
            assert (status, accepted["kind"]) == (202, "start_run")
            again = await post(client, {"text": "plot sales by month", "project_id": "demo", "uploads": [uid]},
                               "files-action-00010")
            assert again == (202, accepted)                           # a replay
            assert await pump.run_once() == 1                         # start_run
        finally:
            await pump.close()
    expected = RunFile(ref=f"art://demo/sha256/{hashlib.sha256(DATA).hexdigest()}", file_name="Sales 2026.csv",
                       media_type="text/csv", size_bytes=len(DATA))
    command = StartRun(text="plot sales by month", project_id="demo", files=(expected,))
    assert written(world) == [(command.model_dump(mode="json"),)]
    rows = world.admin.execute("SELECT id, request ->> 'cookbook', request -> 'files' FROM core.runs "
                               "WHERE project_id = 'demo' ORDER BY id").fetchall()
    [card] = [r for r in rows if r[1] == "eda.data_card"]                   # the no-request upload's data card run (UX-6)
    [(run_id, _cookbook, files)] = [r for r in rows if r[0] != card[0]]
    shown = [expected.model_dump(mode="json")]
    assert (run_id, files, card[2]) == (accepted["run_id"], shown, shown)


@pytest.mark.pg
async def test_pg_the_uploads_a_run_may_not_name_are_400_and_write_nothing(pg_dsn, world):
    async with pg_deps(pg_dsn) as deps, client_for(deps) as client:
        into_q = await upload(client, 2, "secret")
        opened = await upload(client, 3, "demo", finish=False)
        refused = await upload(client, 4, "demo")
        world.admin.execute("UPDATE core.commands SET status = 'rejected', result = %s WHERE dedupe_key = %s",
                            (Jsonb({"ok": False, "code": "not_found", "message": "x"}), f"api:upload:{refused}"))
        pump = world.env.pump()
        try:
            assert await pump.run_once() == 1                         # Q's ingest is done
        finally:
            await pump.close()
        cases = [([into_q], "uploads.0"), ([opened], "uploads.0"), ([UPLOAD], "uploads.0"), ([refused], "uploads.0"),
                 ([into_q, UPLOAD], "uploads.0, uploads.1")]
        for n, (named, fields) in enumerate(cases):
            answer = await post(client, {"text": "compare", "project_id": "demo", "uploads": named}, f"files-action-2{n:04d}")
            assert answer == (400, {"error": {"code": "bad_request", "message": f"invalid or unknown field: {fields}"}}), named
        answer = await post(client, {"text": "compare", "uploads": [into_q]}, "files-action-30000")
        assert answer == (400, {"error": {"code": "bad_request", "message": "invalid or unknown field: project_id"}})
        status, accepted = await post(client, {"text": "compare", "project_id": "demo"}, "files-action-30001")
        assert status == 202                                          # no uploads: the base's StartRun
        again = await post(client, {"text": "compare", "project_id": "demo", "uploads": [UPLOAD]}, "files-action-30001")
        assert again == (409, {"error": {"code": "conflict", "message": "this Idempotency-Key was used for another request"}})
    assert written(world) == [(StartRun(text="compare", project_id="demo").model_dump(mode="json"),)]
