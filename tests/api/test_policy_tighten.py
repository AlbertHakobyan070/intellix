"""A project tightened to `local_only` withholds its older runs at once (docs/contracts/M7.md sections 3.1, 4, 5.1, 7.3 and
7.4; C6-1, C7-2, C8-4; M7-6's acceptance, section 14.1's third fixture).

`pg`: M7-2a's `planted` fixture (tests/api/test_routes_core.py: the sentinel in a run's event data, cell output, agent
deviation's both sides and reason, scheduler-style deviation prompt and review findings) plus this file's report, table,
profile and preview document holding `ZQX-M7-SENTINEL`. After the project is set to `local_only`: every route M7-2a reads,
the artifact card, preview and events page, and an open run stream withhold it; a URL signed before the change answers 403
`policy` by alias and 404 by identity. The same for a `redacted` run (C8-4). An identity bound by one `cloud_ok` run and
one `local_only` run is 404. The autouse `watch` fails any test whose log holds the sentinel or a key."""
from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Iterator
from typing import Any

import pytest
from aiohttp.test_utils import TestClient, TestServer
from psycopg.types.json import Jsonb

from ds_agents.api import server, sse
from ds_agents.artifacts.cas import LocalCas
from tests.api import support
from tests.api.support import pg_deps
from tests.api.test_artifacts import preview_doc, profile
from tests.api.test_routes_core import SENTINEL, SHARED, STEP_B, TOKEN, Pg, answers, get, holding, own_paths, planted

pytestmark = pytest.mark.pg

BEARER = {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture(autouse=True)
def watch(caplog) -> Iterator[None]:
    """As M7-2a's: no log record holds the sentinel, the token or a key."""
    caplog.set_level(logging.DEBUG)
    yield
    assert support.leaks(caplog, [TOKEN, SENTINEL]) == []


@pytest.fixture
def pg(pg_dsn) -> Iterator[Pg]:
    hands = Pg(pg_dsn)
    hands.session()
    try:
        yield hands
    finally:
        hands.conn.close()


@pytest.fixture
def cas(tmp_path, monkeypatch) -> LocalCas:
    monkeypatch.setenv("DS_AGENTS_HOME", str(tmp_path))                  # the container view, as the api runs
    monkeypatch.setenv("DSA_PATHS_VIEW", "container")
    return LocalCas(tmp_path / "cas")


def bind(pg, run: str, project: str, name: str, digest: str, kind: str, media_type: str, size: int, *,
         inputs: list | None = None, step: str = STEP_B) -> str:
    pg.x("INSERT INTO core.artifacts (alias, sha256, project_id, run_id, revision, attempt, kind, media_type, size_bytes, "
         "storage, location, lineage) VALUES (%s, %s, %s, %s, 1, 1, %s, %s, %s, 'cas', %s, %s)",
         (f"art://{project}/{run}/{step}/{name}", digest, project, run, kind, media_type, size, f"sha256/{digest}",
          Jsonb({} if inputs is None else {"inputs": inputs})))
    return f"{project}/{run}/{step}/{name}"


async def artifacts_of(pg, cas, fixture: dict[str, Any]) -> dict[str, str]:
    """A report and a profiled table with a preview document, each holding the sentinel."""
    run, project = fixture["run"], fixture["project"]
    report = f"# Result\n\nThe mean is {SENTINEL}.\n".encode()
    table = f"email,amount\nx@example.com,{SENTINEL}\n".encode()
    report_sha, table_sha = await cas.put_bytes(report), await cas.put_bytes(table)
    profile_sha = await cas.put_bytes(profile(table_sha, pii=()))
    doc_sha = await cas.put_bytes(preview_doc(table_sha, masked=(), rows=[["x@example.com", SENTINEL]]))
    refs = {"report": bind(pg, run, project, "report", report_sha, "report.md", "text/markdown", len(report)),
            "table": bind(pg, run, project, "table", table_sha, "dataset.tabular", "text/csv", len(table))}
    bind(pg, run, project, "profile", profile_sha, "profile.json", "application/json", 1, inputs=[["data", table_sha]],
         step="stats.profile")
    bind(pg, run, project, "preview", doc_sha, "table_preview.json", "application/json", 1, inputs=[["data", table_sha]],
         step="stats.profile")
    refs["identity"] = f"{project}/sha256/{report_sha}"
    return refs


def artifact_paths(refs: dict[str, str]) -> list[str]:
    return [f"/api/artifacts/{refs['report']}", f"/api/artifacts/{refs['identity']}", f"/api/artifacts/{refs['table']}",
            f"/api/artifacts/{refs['table']}/preview"]


async def frame(stream) -> bytes:
    return await asyncio.wait_for(stream.content.readuntil(b"\n\n"), 5)


async def until(stream, seq: int) -> bytes:
    while not (got := await frame(stream)).startswith(f"id: {seq}\n".encode()):
        pass
    return got


@pytest.mark.parametrize("born_under", ["cloud_ok", "redacted"])
async def test_pg_a_project_tightened_to_local_only_withholds_its_older_run_everywhere_at_once(pg, pg_dsn, cas, monkeypatch,
                                                                                             born_under):
    monkeypatch.setattr(sse, "CHECK_S", 0.2)                          # the stream's 15 s session and policy check, scaled
    born = await planted(pg, cas, 1, "demo", born_under)
    refs = await artifacts_of(pg, cas, born)
    run = born["run"]
    events = f"/api/runs/{run}/events"
    paths = SHARED + own_paths(born) + artifact_paths(refs) + [events]
    async with pg_deps(pg_dsn) as deps:
        app = server.build_app(deps)
        server.setup_modules(app)
        async with TestClient(TestServer(app)) as client:
            before = await answers(client, paths)
            report = before[f"/api/artifacts/{refs['report']}"]
            assert SENTINEL in report["html"] and report["download_url"] is not None          # shown before: not an empty fixture
            alias_url, identity_url = report["download_url"], before[f"/api/artifacts/{refs['identity']}"]["download_url"]
            preview = before[f"/api/artifacts/{refs['table']}/preview"]
            if born_under == "cloud_ok":
                assert preview["head"] == [{"n": 1, "cells": ["x@example.com", SENTINEL]}]
            else:
                assert (preview["withheld"], preview["head"], preview["tail"]) == ("redacted", [], [])
            last_seq = before[events]["last_seq"]
            async with client.get(f"/api/runs/{run}/stream", headers=BEARER) as stream:
                assert stream.status == 200 and await frame(stream) == sse.RETRY
                await until(stream, last_seq)                         # the backlog
                pg.x("UPDATE core.projects SET data_policy = 'local_only' WHERE id = 'demo'")
                await asyncio.sleep(1.0)                              # past the stream's next check
                pg.event(run, "step.progress", {"note": f"later {SENTINEL}"}, step=STEP_B, attempt=1, summary=SENTINEL)
                later = await until(stream, last_seq + 1)
            view = json.loads(later.decode().split("data: ", 1)[1])
            assert SENTINEL not in later.decode() and (view["data"], view["summary"]) == ({}, "")
            after = await answers(client, [p for p in paths if p != f"/api/artifacts/{refs['identity']}"])
            assert holding(after, SENTINEL) == []
            report = after[f"/api/artifacts/{refs['report']}"]
            assert (report["html"], report["download_url"], report["card"]["identity"]) == (None, None, None)
            assert after[f"/api/artifacts/{refs['table']}/preview"]["withheld"] == "local_only"
            for url, status, code in ((alias_url, 403, "policy"), (identity_url, 404, "not_found")):
                response = await client.get(url)                      # signed before the change, no Authorization
                assert (response.status, (await response.json())["error"]["code"]) == (status, code)
            assert (await get(client, f"/api/artifacts/{refs['identity']}"))[0] == 404
    assert pg.x("SELECT data_policy FROM core.runs WHERE id = %s", (run,)) == [(born_under,)]         # its copy stays


async def test_pg_an_identity_bound_by_a_cloud_ok_run_and_a_local_only_run_is_404(pg, pg_dsn, cas):
    pg.project("demo", "cloud_ok")
    open_run, closed_run = pg.run(1, "demo", data_policy="cloud_ok"), pg.run(2, "demo", data_policy="local_only")
    data = f"shared {SENTINEL}".encode()
    digest = await cas.put_bytes(data)
    alias = bind(pg, open_run, "demo", "result", digest, "result.json", "application/json", len(data))
    bind(pg, closed_run, "demo", "result", digest, "result.json", "application/json", len(data))
    async with pg_deps(pg_dsn) as deps:
        async with TestClient(TestServer(server.build_app(deps))) as client:
            assert (await get(client, f"/api/artifacts/demo/sha256/{digest}"))[0] == 404
            status, view = await get(client, f"/api/artifacts/{alias}")
            assert status == 200 and view["card"]["identity"] == f"demo/sha256/{digest}"   # its own run is cloud_ok
