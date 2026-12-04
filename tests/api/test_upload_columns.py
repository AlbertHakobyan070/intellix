"""An upload's columns, with no rows (docs/contracts/M7.md section 32.11, the lead's note of 2026-11-26 on UX-8's review).

`GET /api/uploads/{id}` of a finished upload carries `columns`: the profiled column names and dtypes of the upload's profile,
through `core._profiled_columns` over the input intake binds the file to, each a `ColumnChoice` as a question field lists it
(a flagged column's alias and "personal-data column (name hidden)" under `redacted`), with `columns_state` naming why none
are listed: `not_profiled` (a staged upload has no profile) or `withheld:local_only` (no profile read). It reads only (the
dedupe read, the policy reads of file.ref's judge `_ref_policy`, unpatched, and the profile lookup) and writes nothing: the
statements are exactly the command's dedupe read and `api.policy`'s project and binder reads, each a SELECT
(test_routes_core's `Db` fails any other, an event's insert included), and no row and no numeric summary of the profile
reaches the body. An open upload lists none (`columns_state` null). Hermetic: the route over a canned `Db`, the files under
`tmp_path`, `preview.profile_of` is test_routes_gates' fake (its own read is the fake's)."""
from __future__ import annotations

import json

import pytest

from ds_agents.api import policy, uploads
from ds_agents.api.models import UploadIn, UploadOut
from ds_agents.api.routes import core
from ds_agents.policy.data_policy import column_alias
from tests.api.support import client_for, make_deps
from tests.api.test_routes_core import Db, get
from tests.api.test_routes_gates import FLAGGED, SHA, profiles, watch  # noqa: F401  (fixtures, used by name)

UID = "up_" + "0" * 25 + "9"
STAT = 98765.4321                                          # a numeric summary of the profile: never in the body
CELL = "zqx_row_cell_sentinel"                             # a row cell, were a profile to hold one: never in the body


def stage(staged: bool = False, finished: bool = True) -> None:
    """The upload's files as finish leaves them (`<id>.json`, `<id>/<stored>`), or an open one (`<id>.part`)."""
    root = uploads._root()
    root.mkdir(parents=True, exist_ok=True)
    request = UploadIn(file_name="sales 2026.csv", size_bytes=12, staged=staged).model_dump(mode="json")
    meta = {"request": request, "created_at": "2026-11-26T09:00:00+00:00", "stored": "sales 2026.csv",
            "sha256": SHA if finished else None, "project_id": "demo" if finished else None}
    uploads._write_meta(root, UID, meta)
    if finished:
        (root / UID).mkdir()
        (root / UID / "sales 2026.csv").write_bytes(b"arm,y\na,1\n")
    else:
        (root / f"{UID}.part").write_bytes(b"")


READS = [core.SQL_DEDUPE, policy._PROJECT, policy._BINDERS]          # every statement a finished upload's GET makes


async def read(effective: str) -> tuple[dict, Db]:
    """The GET with the real `_ref_policy` over canned policy rows: a known project and a binder of `effective`, or, for
    `local_only`, an unknown project (the judge fails closed)."""
    known = [] if effective == "local_only" else [(effective,)]
    rows = {policy._PROJECT: known, policy._BINDERS: known}
    db = Db({core.SQL_DEDUPE: [(18, "ingest", None, {}, 0)], **rows})
    async with client_for(make_deps(db)) as client:
        status, body = await get(client, f"/api/uploads/{UID}")
    assert status == 200, body
    UploadOut.model_validate(body)
    return body, db


@pytest.fixture
def rich(profiles):  # noqa: F811
    """The fake profile with a numeric summary and a row cell the route must not pass on."""
    profile, flagged, intact = profiles[SHA]
    columns = [{**c, "numeric": {"mean": STAT}} for c in profile["columns"]]
    profiles[SHA] = ({**profile, "columns": columns, "head": [{"n": 1, "cells": [CELL]}]}, flagged, intact)
    return profiles


async def test_cloud_ok_lists_the_profiled_columns_by_name_and_dtype_reading_no_row_and_writing_nothing(rich):
    stage(staged=False)
    body, db = await read("cloud_ok")
    assert body["columns_state"] == "listed"
    assert body["columns"] == [{"input": "sales_2026", "value": "arm", "label": "arm", "dtype": "string"},
                               {"input": "sales_2026", "value": FLAGGED, "label": FLAGGED, "dtype": "string"},
                               {"input": "sales_2026", "value": "revenue", "label": "revenue", "dtype": "float"}]
    assert db.queries() == READS and all(q.startswith("SELECT") for q in db.queries())  # no data.rows_viewed, no event
    assert rich["calls"] == [("demo", SHA)]
    text = json.dumps(body)
    assert str(STAT) not in text and CELL not in text and "cells" not in text and "head" not in body


async def test_redacted_shows_a_flagged_column_as_its_alias_as_a_question_field_does(rich, watch):  # noqa: F811
    stage()
    body, db = await read("redacted")
    assert body["columns_state"] == "listed" and FLAGGED not in json.dumps(body)
    assert body["columns"][1] == {"input": "sales_2026", "value": column_alias(FLAGGED),
                                  "label": core.HIDDEN_COLUMN, "dtype": "string"}
    assert [c["value"] for c in body["columns"]] == ["arm", column_alias(FLAGGED), "revenue"]
    assert db.queries() == READS


async def test_local_only_withholds_the_columns_unread(rich):
    stage()
    body, db = await read("local_only")
    assert (body["columns"], body["columns_state"]) == ([], "withheld:local_only")
    assert rich["calls"] == [] and FLAGGED not in json.dumps(body)
    assert db.queries() == [core.SQL_DEDUPE, policy._PROJECT, policy._PROJECT]   # unknown project: fails closed


async def test_an_upload_with_no_profile_names_it_not_profiled(rich):
    rich.pop(SHA)                                                    # a staged upload: stored, never profiled
    stage(staged=True)
    body, _ = await read("cloud_ok")
    assert (body["columns"], body["columns_state"]) == ([], "not_profiled")


async def test_an_open_upload_lists_no_columns_and_reads_no_profile(rich):
    stage(finished=False)
    body, db = await read("cloud_ok")
    assert (body["status"], body["columns"], body["columns_state"]) == ("open", [], None)
    assert rich["calls"] == [] and db.queries() == []
