"""The projects, cookbooks, compile preview and evidence routes (docs/contracts/M7.md sections 3.1, 3.2, 3.5 and 4; M7-2b's
acceptance, section 13).

The app runs over `test_routes_core.Db` (canned answers by statement text; any other statement fails the request), so "an id
is checked before any query" and "the preview writes nothing" are statement counts. The cookbook routes read the catalogue
as section 8.1 mounts it (`test_routes_core.catalogue`, which also makes any model call fail). The evidence routes read
bundles from a CAS under the test's home (`test_routes_core.cas`)."""
from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import pytest

from ds_agents.api import policy
from ds_agents.api.models import CompilePreviewOut, CookbookDetail, CookbookList, EvidenceView, ProjectDetail
from ds_agents.api.render import render_markdown
from ds_agents.api.routes import catalogue as routes_catalogue
from ds_agents.api.routes import core
from ds_agents.artifacts.cas import LocalCas
from ds_agents.engine import console_commands
from ds_agents.payloads import SetProject
from tests.api import support, test_routes_core
from tests.api.support import EDGE_HOST, OWNER_ID, client_for, make_deps
from tests.api.test_routes_core import ROOT, TOKEN, Db, get, post, refusal, run_id
from tests.knowledge.test_models import bundle as make_bundle

cas = test_routes_core.cas                                               # the fixtures, by their names
catalogue = test_routes_core.catalogue

IDEM = "project-action-0001"
MS = 1_780_000_000_000
AT = datetime(2026, 6, 1, 10, 0, tzinfo=UTC)
TUNNEL = {"Host": EDGE_HOST, "Cf-Ray": "8f0000000000-AMS"}
SQL_PROJECT = console_commands.SQL_PROJECT
HEX = "ab" * 32


@pytest.fixture(autouse=True)
def watch(caplog) -> Iterator[list[str]]:
    caplog.set_level(logging.DEBUG)
    values: list[str] = [TOKEN]
    yield values
    assert support.leaks(caplog, values) == []


async def put(client, path: str, body: Any = None, *, data: bytes | None = None, idem: str | None = IDEM,
              **headers: str) -> tuple[int, Any]:
    head = {"Authorization": f"Bearer {TOKEN}"} | ({} if idem is None else {"Idempotency-Key": idem}) | headers
    kwargs = {"data": data} if data is not None else {"json": body}
    response = await client.put(path, headers=head, **kwargs)
    return response.status, await response.json()


# --- GET /api/projects/{slug} ------------------------------------------------------------------------------------------------


def card_row(n: int, project: str = "demo") -> tuple:
    """A `core._CARDS` row: a running T1 run with no spend."""
    return (run_id(n), f"Run {n}", "T1", project, "running", "console", "cloud_ok", "redacted", AT, AT, None, {}, "text", 1, 5,
            0, 0, 0)


async def test_project_detail_has_the_card_the_newest_20_runs_and_the_published_path():
    rows = [card_row(n) for n in range(20, 0, -1)]
    db = Db({routes_catalogue.SQL_PROJECT_CARD: [("demo", "Demo", "A goal", "redacted", AT, 23, AT)],
             core.SQL_SETTING: [("demo",)], core._CARDS: rows})
    async with client_for(make_deps(db)) as client:
        status, body = await get(client, "/api/projects/demo")
    view = ProjectDetail.model_validate(body)
    assert status == 200 and view.published_path == "projects/demo"
    assert view.project.model_dump(mode="json") == {"project_id": "demo", "title": "Demo", "goal": "A goal",
                                                    "data_policy": "redacted", "created_at": "2026-06-01T10:00:00Z",
                                                    "runs": 23, "last_run_at": "2026-06-01T10:00:00Z", "default": True}
    assert [card.run_id for card in view.runs] == [run_id(n) for n in range(20, 0, -1)]
    assert view.runs[0].data_policy == "redacted"                       # the strictest of the run's and the project's
    (_, cards_params), = [call for call in db.calls if call[0] == core._CARDS]
    assert cards_params["project"] == "demo" and cards_params["limit"] == 20


@pytest.mark.parametrize("slug", ["Demo", "a", "demo_x", "x" * 41, "bench", "bench-nightly"])
async def test_unknown_malformed_and_bench_slugs_are_404(slug):
    db = Db()
    async with client_for(make_deps(db)) as client:
        assert refusal(await get(client, f"/api/projects/{slug}")) == (404, "not_found")
        assert refusal(await put(client, f"/api/projects/{slug}", {"title": "T"})) == (404, "not_found")
    assert db.queries() == []                                            # before any query
    db = Db({routes_catalogue.SQL_PROJECT_CARD: []})
    async with client_for(make_deps(db)) as client:
        assert refusal(await get(client, "/api/projects/nope")) == (404, "not_found")


async def test_put_project_creates_with_expect_null_and_updates_with_the_stored_policy():
    db = Db({SQL_PROJECT: [], core.SQL_DEDUPE: [], core.SQL_INSERT: [(5, MS)]})
    async with client_for(make_deps(db)) as client:
        answer = await put(client, "/api/projects/fresh", {"title": "Fresh", "data_policy": "cloud_ok"}, **TUNNEL)
    assert answer == (202, {"command_id": 5, "kind": "set_project", "run_id": None})
    assert db.queries() == [SQL_PROJECT, core.SQL_DEDUPE, core.SQL_INSERT]
    kind, run, payload, actor, dedupe = db.calls[-1][1]
    assert (kind, run, actor, dedupe) == ("set_project", None, f"console:{OWNER_ID}", f"api:{IDEM}")
    assert payload.obj == SetProject(project_id="fresh", expect=None, title="Fresh", data_policy="cloud_ok").model_dump(
        mode="json")

    db = Db({SQL_PROJECT: [("redacted",)], core.SQL_DEDUPE: [], core.SQL_INSERT: [(6, MS)]})
    async with client_for(make_deps(db)) as client:
        assert (await put(client, "/api/projects/demo", {"goal": "Another goal"}, **TUNNEL))[0] == 202
    assert db.calls[-1][1][2].obj == {"reply_to": None, "project_id": "demo", "expect": "redacted", "title": None,
                                      "goal": "Another goal", "data_policy": None}


async def test_put_project_create_without_title_and_an_empty_body_are_400():
    db = Db({SQL_PROJECT: []})
    async with client_for(make_deps(db)) as client:
        answer = await put(client, "/api/projects/fresh", {"goal": "no title"})
        assert refusal(answer) == (400, "bad_request") and answer[1]["error"]["message"] == "invalid or unknown field: title"
        assert db.queries() == [SQL_PROJECT]
        for empty in ({}, None):
            answer = await put(client, "/api/projects/fresh", empty) if empty is not None else await put(
                client, "/api/projects/fresh", data=b"")
            assert refusal(answer) == (400, "bad_request") and answer[1]["error"]["message"] == "invalid or unknown field: body"
    assert core.SQL_INSERT not in db.queries() and db.queries() == [SQL_PROJECT]


async def test_a_put_project_without_an_idempotency_key_is_400_before_any_query():
    db = Db()
    async with client_for(make_deps(db)) as client:
        answer = await put(client, "/api/projects/demo", {"title": "T"}, idem=None)
    assert refusal(answer) == (400, "bad_request") and db.queries() == []


# --- cookbooks ---------------------------------------------------------------------------------------------------------------


async def test_cookbook_list_and_detail_match_what_cookbooks_js_reads(catalogue):
    db = Db()
    async with client_for(make_deps(db)) as client:
        status, body = await get(client, "/api/cookbooks")
        listed = CookbookList.model_validate(body)
        assert status == 200
        loaded = sorted(catalogue.cookbooks.values(), key=lambda c: (c.spec.area, c.spec.id))
        assert [(c.cookbook_id, c.title, c.area, c.version, c.status, c.tier_min) for c in listed.cookbooks] == [
            (c.spec.id, c.spec.title, c.spec.area, c.spec.version, c.spec.status, c.spec.tier_min) for c in loaded]
        for each in loaded:
            status, body = await get(client, f"/api/cookbooks/{each.spec.id}")
            detail = CookbookDetail.model_validate(body)
            assert status == 200 and detail.card.cookbook_id == each.spec.id
            assert [p["name"] for p in detail.params] == list(each.front_matter["params"])
            for p, written in zip(body["params"], each.front_matter["params"].values(), strict=True):    # as written
                assert {k: v for k, v in p.items() if k != "name"} == json.loads(json.dumps(written)) and "type" in p
            assert [(s["id"], s["kind"]) for s in detail.steps] == [(s["id"], s["kind"]) for s in each.front_matter["steps"]]
            lines = (ROOT / each.path).read_text(encoding="utf-8").split("\n")
            assert detail.body_html == render_markdown("\n".join(lines[lines.index("---", 1) + 1:]))    # the body only
            assert "<h2" in detail.body_html
        for missing in ("nope.nope", "NOPE", "eda"):
            assert refusal(await get(client, f"/api/cookbooks/{missing}")) == (404, "not_found")
    assert db.queries() == []


async def test_three_compile_previews_give_one_digest(catalogue):
    async with client_for(make_deps(Db())) as client:
        outs = [CompilePreviewOut.model_validate((await post(client, "/api/cookbooks/eda.profile/compile_preview", {}))[1])
                for _ in range(3)]
    assert {out.status for out in outs} == {"compiled"} and len({out.digest for out in outs}) == 1 and outs[0].digest
    assert outs[0].steps and all(step.state == "pending" and step.attempt is None for step in outs[0].steps)
    assert {step.depth for step in outs[0].steps} >= {0, 1}             # the DAG layers cookbooks.js groups by


async def test_compile_preview_writes_nothing_and_calls_no_model(catalogue):
    db = Db()                                                            # any statement would fail the request
    async with client_for(make_deps(db)) as client:
        status, _ = await post(client, "/api/cookbooks/eda.profile/compile_preview", {"params": {}, "tier": "T1"})
    assert status == 200 and db.queries() == []                          # no command, no run, no INSERT


async def test_compile_preview_reports_needs_answers_and_invalid_as_messages(catalogue):
    async with client_for(make_deps(Db())) as client:
        _, body = await post(client, "/api/cookbooks/stats.ab_test/compile_preview", {})
        out = CompilePreviewOut.model_validate(body)
        assert (out.status, out.digest, out.steps) == ("needs_answers", None, ())
        assert any("stats.ab_test" in m and "mode" in m for m in out.messages)
        _, body = await post(client, "/api/cookbooks/ml.tabular_classification/compile_preview", {"tier": "T1"})
        out = CompilePreviewOut.model_validate(body)
        assert (out.status, out.digest, out.steps) == ("invalid", None, ()) and any(m.startswith("C002") for m in out.messages)
        answer = await post(client, "/api/cookbooks/eda.profile/compile_preview", {"tier": "T0"})
        assert refusal(answer) == (400, "bad_request") and answer[1]["error"]["message"] == "invalid or unknown field: tier"
        answer = await post(client, "/api/cookbooks/eda.profile/compile_preview", {"params": {}, "extra": 1})
        assert refusal(answer) == (400, "bad_request")
        assert refusal(await post(client, "/api/cookbooks/nope.nope/compile_preview", {})) == (404, "not_found")


async def test_unmounted_catalogue_is_503(catalogue, monkeypatch, tmp_path):
    monkeypatch.setenv("DS_AGENTS_HOME", str(tmp_path))
    core._load_catalogue.cache_clear()
    async with client_for(make_deps(Db())) as client:
        for answer in (await get(client, "/api/cookbooks"), await get(client, "/api/cookbooks/eda.profile"),
                       await post(client, "/api/cookbooks/eda.profile/compile_preview", {})):
            assert refusal(answer) == (503, "unavailable") and str(tmp_path) not in answer[1]["error"]["message"]


# --- GET /api/evidence/{ref} -------------------------------------------------------------------------------------------------

RUN = run_id(7)
ALIAS = f"demo/{RUN}/research.gather/evidence"


async def raw(client, path: str) -> tuple[int, bytes]:
    response = await client.get(path, headers={"Authorization": f"Bearer {TOKEN}"})
    return response.status, await response.read()


def alias_db(kind: str, sha256: str, run_policy: str = "cloud_ok", project_policy: str = "cloud_ok") -> Db:
    return Db({routes_catalogue.SQL_ARTIFACT_ALIAS: [("demo", RUN, kind, sha256)], policy._PROJECT: [(project_policy,)],
               policy._RUN: [(run_policy,)]})


async def test_evidence_shows_the_bundle_of_an_evidence_alias(cas: LocalCas):
    written = make_bundle()
    sha256 = await cas.put_bytes(json.dumps(written).encode())
    db = alias_db("evidence.json", sha256)
    async with client_for(make_deps(db)) as client:
        status, body = await get(client, f"/api/evidence/{ALIAS}")
    view = EvidenceView.model_validate(body)
    assert status == 200 and (view.ref, view.withheld) == (ALIAS, ()) and view.bundle["id"] == written["id"]
    assert db.calls[0] == (routes_catalogue.SQL_ARTIFACT_ALIAS, (f"art://{ALIAS}",))
    db = Db({policy._PROJECT: [("redacted",)], policy._BINDERS: [("cloud_ok",)],
             routes_catalogue.SQL_ARTIFACT_IDENTITY: [("demo", RUN, "evidence.json", sha256)]})
    async with client_for(make_deps(db)) as client:                     # the identity shows its newest binding
        status, body = await get(client, f"/api/evidence/demo/sha256/{sha256}")
    assert status == 200 and body["bundle"]["id"] == written["id"] and body["ref"] == f"demo/sha256/{sha256}"


async def test_evidence_of_a_local_only_run_is_withheld(cas: LocalCas):
    db = alias_db("evidence.json", HEX, run_policy="local_only")         # no blob: it is never read
    async with client_for(make_deps(db)) as client:
        status, body = await get(client, f"/api/evidence/{ALIAS}")
    assert status == 200 and body == {"ref": ALIAS, "bundle": None, "withheld": ["bundle"]}
    db = alias_db("evidence.json", HEX, project_policy="local_only")      # a tightened project withholds an older run's
    async with client_for(make_deps(db)) as client:
        assert (await get(client, f"/api/evidence/{ALIAS}"))[1]["bundle"] is None


async def test_local_only_identity_404_is_byte_equal_to_an_unbound_identity(cas: LocalCas):
    bodies = []
    for binders in ([], [("local_only",)]):
        db = Db({policy._PROJECT: [("cloud_ok",)], policy._BINDERS: binders, routes_catalogue.SQL_ARTIFACT_IDENTITY: [
            ("demo", RUN, "evidence.json", HEX)]})
        async with client_for(make_deps(db)) as client:
            status, text = await raw(client, f"/api/evidence/demo/sha256/{HEX}")
        assert status == 404
        assert routes_catalogue.SQL_ARTIFACT_IDENTITY not in db.queries()
        bodies.append(text)
    assert bodies[0] == bodies[1] and HEX not in bodies[0].decode()
    db = Db({policy._PROJECT: []})                                       # an unknown project: the same body
    async with client_for(make_deps(db)) as client:
        assert await raw(client, f"/api/evidence/nope/sha256/{HEX}") == (404, bodies[0])


@pytest.mark.parametrize("ref", ["demo/run_1/a.b/evidence", f"Demo/{RUN}/a.b/evidence", f"demo/{RUN}/a.b/Evidence",
                                 "demo/sha256/AB", f"demo/sha256/{HEX}/x", f"art://{ALIAS}"])
async def test_a_malformed_ref_is_404_before_any_query(ref):
    db = Db()
    async with client_for(make_deps(db)) as client:
        assert refusal(await get(client, f"/api/evidence/{ref}")) == (404, "not_found")
    assert db.queries() == []


async def test_non_evidence_kind_is_404_and_an_invalid_bundle_is_500(cas: LocalCas):
    async with client_for(make_deps(alias_db("report.md", HEX))) as client:
        assert refusal(await get(client, f"/api/evidence/{ALIAS}")) == (404, "not_found")
    async with client_for(make_deps(Db({routes_catalogue.SQL_ARTIFACT_ALIAS: []}))) as client:
        assert refusal(await get(client, f"/api/evidence/{ALIAS}")) == (404, "not_found")
    invalid = await cas.put_bytes(json.dumps({"schema_v": 1, "id": "not a bundle"}).encode())
    for sha256 in (invalid, HEX):                                        # invalid, and not in the CAS at all
        async with client_for(make_deps(alias_db("evidence.json", sha256))) as client:
            answer = await get(client, f"/api/evidence/{ALIAS}")
        assert refusal(answer) == (500, "internal") and sha256 not in json.dumps(answer)
