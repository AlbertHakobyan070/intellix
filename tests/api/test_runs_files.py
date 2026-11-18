"""`POST /api/runs` and attached files (docs/contracts/M7.md sections 3.2 and 3.4; F2-2, S3-1, FC-3; M7-2a's acceptance).

Until M5-11's `start_run` edit merges, a non-empty `uploads` is 503 `unavailable` and writes no command; a body with
`files` is 400, an unknown field (the console never sends a ref); and with no `uploads` the written payload is the base's
own `StartRun(text, tier, project_id)` as `model_dump(mode="json")`, so these tests hold before and after M5-12 adds a
defaulted `files`.

This file passes to M7-6 with the route's `uploads` lines (section 1.1), so it is self-contained: it imports M7-1's
`tests/api/support.py` and nothing of M7-2a's other tests. The hermetic tests drive the app over `support.FakeDb`, which
fails any statement but the session check, so "writes nothing" is the list of statements; the `pg` test reads the rows."""
from __future__ import annotations

from datetime import timedelta
from typing import Any

import psycopg
import pytest

from ds_agents.api import auth
from ds_agents.payloads import StartRun
from tests.api.support import NOW, OWNER_ID, FakeDb, client_for, make_deps, pg_deps, sha

TOKEN = "runs-files-token-sentinel".ljust(43, "x")
UPLOAD = "up_" + "0" * 25 + "1"
REF = "art://other/sha256/" + "ab" * 32


async def post(client, body: Any, idem: str) -> tuple[int, Any]:
    response = await client.post("/api/runs", json=body, headers={"Authorization": f"Bearer {TOKEN}", "Idempotency-Key": idem})
    return response.status, await response.json()


def signed_in() -> FakeDb:
    db = FakeDb()
    db.sessions[sha(TOKEN)] = {"user_id": OWNER_ID, "created_at": NOW, "expires_at": NOW + timedelta(hours=1), "revoked": False,
                               "revoked_at": None, "local": False}
    return db


@pytest.mark.parametrize("project", [{}, {"project_id": "demo"}])
async def test_a_non_empty_uploads_is_503_and_runs_no_statement(project):
    db = signed_in()
    async with client_for(make_deps(db)) as client:
        answer = await post(client, {"text": "compare the arms", "uploads": [UPLOAD]} | project, "files-action-00001")
    assert answer == (503, {"error": {"code": "unavailable", "message": "attached files need M5-11"}})
    assert db.statements == [auth.SQL_CHECK]                             # no key is read, no command written


@pytest.mark.parametrize("files", [[], [REF], [{"ref": REF, "file_name": "a.csv", "media_type": "text/csv", "size_bytes": 1}]])
async def test_a_body_with_files_is_400_an_unknown_field(files):
    db = signed_in()
    async with client_for(make_deps(db)) as client:
        status, body = await post(client, {"text": "compare the arms", "files": files}, "files-action-00002")
    assert (status, body) == (400, {"error": {"code": "bad_request", "message": "invalid or unknown field: files"}})
    assert db.statements == [auth.SQL_CHECK]


@pytest.mark.parametrize("uploads", [["nope"], [UPLOAD] * 21, UPLOAD])
async def test_a_malformed_uploads_is_400_naming_the_field(uploads):
    db = signed_in()
    async with client_for(make_deps(db)) as client:
        status, body = await post(client, {"text": "compare the arms", "uploads": uploads}, "files-action-00003")
    assert status == 400 and body["error"]["code"] == "bad_request" and "uploads" in body["error"]["message"]
    assert "nope" not in body["error"]["message"] and db.statements == [auth.SQL_CHECK]


async def test_pg_without_uploads_the_written_payload_is_the_bases_start_run(pg_dsn):
    with psycopg.connect(pg_dsn, autocommit=True) as admin:
        admin.execute("INSERT INTO core.sessions (token_sha256, user_id, expires_at) VALUES (%s, %s, now() + interval '1 hour')",
                      (sha(TOKEN), OWNER_ID))

        def written() -> list[tuple]:
            return admin.execute("SELECT kind, run_id, payload, actor FROM core.commands ORDER BY id").fetchall()

        async with pg_deps(pg_dsn) as deps, client_for(deps) as client:
            refused = await post(client, {"text": "with a file", "project_id": "demo", "uploads": [UPLOAD]}, "files-action-00004")
            assert refused == (503, {"error": {"code": "unavailable", "message": "attached files need M5-11"}})
            assert (await post(client, {"text": "with a ref", "files": [REF]}, "files-action-00005"))[0] == 400
            assert written() == []
            bodies = ({"text": "compare the arms", "tier": "T1", "project_id": "demo"}, {"text": "what is a p-value?"},
                      {"text": "an empty list", "tier": "T0", "uploads": []})
            for n, body in enumerate(bodies):
                status, accepted = await post(client, body, f"files-action-1000{n}")
                assert (status, accepted["kind"]) == (202, "start_run")
            # the same key, now naming a file: still refused, never a replay of the command without it
            again = await post(client, bodies[0] | {"uploads": [UPLOAD]}, "files-action-10000")
            assert again == refused
        expected = [StartRun(text=body["text"], tier=body.get("tier"), project_id=body.get("project_id")).model_dump(mode="json")
                    for body in bodies]
        assert written() == [("start_run", None, payload, f"console:{OWNER_ID}") for payload in expected]
