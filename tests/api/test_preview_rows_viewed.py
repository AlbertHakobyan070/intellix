"""Blind before the lock, the api's half (docs/contracts/M7.md section 32.9; §32.12 ruling 1; UX-9).

Hermetic: the app over the fake pool of `tests/api/support.py`, with `_found` and `table_preview` replaced. When the preview
serves rows, the route calls `core.record_rows_viewed(run, project, sha256, n, owner)` and commits **before** it answers; a
failed write or commit is 500 `internal` and no row leaves; an answer that serves no rows writes nothing."""
from __future__ import annotations

import contextlib
from datetime import UTC, datetime

import psycopg
import pytest
from psycopg import errors

from ds_agents.api.routes import artifacts
from ds_agents.artifacts.registry import ArtifactRow
from tests.api.support import OWNER_ID, FakeDb, _Conn, client_for, make_deps, sign_init_data

SHA = "a" * 64
RUN = "run_01JCX8Z4M6Q9R2T5V7W0Y3A1BH"
REF = f"demo/{RUN}/_run/data"
ROW = ArtifactRow(alias="art://" + REF, sha256=SHA, project_id="demo", run_id=RUN, revision=0, attempt=0,
                  kind="dataset.tabular", media_type="text/csv", size_bytes=10, storage="cas", location="x", contract=None,
                  meta={}, lineage={}, checks_passed=(), published_path=None,
                  created_at=datetime(2026, 1, 1, tzinfo=UTC), bound_at=datetime(2026, 1, 1, tzinfo=UTC))
PREVIEW_RUN = "run_01JCX8Z4M6Q9R2T5V7W0Y3A1BJ"
SECRET_CELL = "ZQX-ROW-SENTINEL"


class Db(FakeDb):
    """The fake pool, plus the record statement and `commit` of the preview route; `fail` makes either raise."""

    def __init__(self) -> None:
        super().__init__()
        self.log: list[tuple] = []
        self.fail: str | None = None

    @contextlib.asynccontextmanager
    async def connection(self):
        db = self

        class Conn(_Conn):
            async def execute(self, sql, params=()):
                if sql == artifacts._RECORD:
                    db.log.append(("record", params))
                    if db.fail == "execute":
                        raise errors.RaiseException("record_rows_viewed: bad argument")
                    return None
                return await super().execute(sql, params)

            async def commit(self):
                db.log.append(("commit",))
                if db.fail == "commit":
                    raise psycopg.OperationalError("connection lost")

        yield Conn(self)


def fields(head: int = 2, tail: int = 1, withheld: str | None = None) -> dict:
    row = {"cells": [SECRET_CELL]}
    return {"ref": REF, "columns": (), "head": tuple({"n": k, **row} for k in range(1, head + 1)),
            "tail": tuple({"n": 50 - tail + k, **row} for k in range(1, tail + 1)), "n_rows": 50, "flags": None,
            "withheld": withheld}


@pytest.fixture
def db(monkeypatch, tmp_path):
    monkeypatch.setenv("DS_AGENTS_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("DSA_PATHS_VIEW", "container")
    db = Db()

    async def found(conn, ref, parsed):
        return ROW, "cloud_ok"
    monkeypatch.setattr(artifacts, "_found", found)
    return db


def serve(monkeypatch, db: Db, answer: dict, *, rows: bool = True) -> list:
    seen: list = []

    async def table_preview(conn, cas, *, ref, row, effective, viewed):
        if rows:
            await viewed(PREVIEW_RUN, "demo", row.sha256, len(answer["head"]) + len(answer["tail"]))
            seen.append(list(db.log))                                        # what was written before the rows return
        return answer
    monkeypatch.setattr(artifacts, "table_preview", table_preview)
    return seen


async def get(db: Db):
    async with client_for(make_deps(db)) as client:
        r = await client.post("/api/session", headers={"Authorization": "tma " + sign_init_data()})
        token = (await r.json())["token"]
        response = await client.get(f"/api/artifacts/{REF}/preview", headers={"Authorization": f"Bearer {token}"})
        return response.status, await response.json()


async def test_the_view_is_recorded_and_committed_before_the_rows_are_answered(db, monkeypatch):
    seen = serve(monkeypatch, db, fields())
    status, body = await get(db)
    assert status == 200 and [r["n"] for r in body["head"]] == [1, 2] and body["tail"][0]["n"] == 50
    assert seen == [[("record", (PREVIEW_RUN, "demo", SHA, 3, OWNER_ID)), ("commit",)]]


@pytest.mark.parametrize("fail", ["execute", "commit"])
async def test_a_failed_write_is_500_and_no_row_leaves(db, monkeypatch, fail):
    db.fail = fail
    serve(monkeypatch, db, fields())
    status, body = await get(db)
    assert (status, body["error"]["code"]) == (500, "internal")
    assert SECRET_CELL not in str(body) and "head" not in body


async def test_an_answer_without_rows_writes_nothing(db, monkeypatch):
    serve(monkeypatch, db, fields(0, 0, "before_lock"), rows=False)
    status, body = await get(db)
    assert (status, body["withheld"], body["head"]) == (200, "before_lock", [])
    assert db.log == []
