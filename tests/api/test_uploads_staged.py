"""A staged upload: New's attachment, its request to follow (docs/contracts/M7.md section 32, the lead's note of 2026-11-26).

`POST /api/uploads` takes an optional `staged: true`; the New form sets it, the standalone Upload does not. Its ingest command
carries `staged: true`, so the engine stores the file with no data card run. Left out when false, so an unstaged upload's
stored request (`<id>.json`) and its command stay byte-equal to what they were. Hermetic: `uploads._insert` over a fake
connection; the route's file and pool path is test_uploads.py's (pg)."""
from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from ds_agents.api import uploads
from ds_agents.api.models import UploadIn
from ds_agents.api.routes import core
from ds_agents.payloads import Ingest
from tests.api.support import make_deps

UID = "up_" + "0" * 25 + "8"
SHA = "c" * 64


def test_upload_in_dumps_staged_only_when_true():
    assert "staged" not in UploadIn(file_name="a.csv", size_bytes=1).model_dump(mode="json")
    assert UploadIn(file_name="a.csv", size_bytes=1, staged=True).model_dump(mode="json")["staged"] is True


def test_a_staged_upload_takes_no_request():
    with pytest.raises(ValidationError, match="staged"):
        UploadIn(file_name="a.csv", size_bytes=1, staged=True, request="plot it")


class Cursor:
    def __init__(self, row: tuple | None) -> None:
        self.row = row

    async def fetchone(self) -> tuple | None:
        return self.row


class Conn:
    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple]] = []

    async def execute(self, sql: str, params: tuple = ()) -> Cursor:
        self.calls.append((sql, params))
        return Cursor((7, 1_780_000_000_000))


def meta(**request: Any) -> dict[str, Any]:
    wanted = UploadIn(file_name="sales 2026.csv", size_bytes=12, **request).model_dump(mode="json")
    return {"request": wanted, "created_at": "2026-11-26T09:00:00+00:00", "stored": "sales 2026.csv", "sha256": SHA,
            "project_id": "demo"}


@pytest.mark.parametrize(("request_", "staged"), [({"staged": True}, True), ({}, False)])
async def test_the_ingest_command_carries_staged_exactly_when_the_upload_asked(request_, staged):
    conn = Conn()
    assert await uploads._insert(conn, make_deps(), UID, meta(**request_)) == (7, 1_780_000_000_000)
    ((sql, params),) = conn.calls
    payload = params[2].obj
    assert sql == core.SQL_INSERT and params[0] == "ingest"
    assert ("staged" in payload) is staged and Ingest.model_validate(payload).staged is staged
    assert payload["caption"] == "" and payload["source"] == "upload"
