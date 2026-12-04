"""The artifact routes: card, download, preview and send (docs/contracts/M7.md sections 3.1, 3.3, 4, 7.3 and 7.4; §16.35; S2-11,
S3-1, S3-3, C3-1, C3-2, C4-3, C6-1, C7-5, O-1, R8-6; M7-6's acceptance).

`pg`: the app over a real pool on a clone (as `dsa_api`), a fixture CAS under `DS_AGENTS_HOME` (the container view, as
the api runs), and every row the tests read planted by the admin connection. `ZQX-M7-SENTINEL` is planted where section 4
says "no"; each refusal is checked with Bearer and with a valid signature alike."""
from __future__ import annotations

import hashlib
import json
from types import SimpleNamespace
from typing import Any, get_args
from urllib.parse import parse_qs, urlsplit

import psycopg
import pytest
from psycopg.types.json import Jsonb

from ds_agents import tag_key
from ds_agents.api.routes import artifacts
from ds_agents.plan.ir import ArtifactKind
from tests.api.support import INITDATA_KEY, K_DOWNLOAD, OWNER_ID, client_for, pg_deps, sha

pytestmark = pytest.mark.pg

TOKEN = "artifacts-token-sentinel".ljust(43, "x")
BEARER = {"Authorization": f"Bearer {TOKEN}"}
SENTINEL = "ZQX-M7-SENTINEL"
STEP = "analyst.plot"
SESSION = sha(TOKEN)


def run_id(n: int) -> str:
    return f"run_{n:026d}"


def profile(sha256: str, *, pii: tuple[str, ...] = ("email",), arms: dict | None = None, n_rows: int = 50) -> bytes:
    """A DataProfile (M4b section 7) of two columns, `email` flagged by `pii`, and `amount`."""
    columns = [{"name": "email", "dtype": "string", "role": "text", "n_non_null": 50, "n_null": 0, "n_unique": 50,
                "numeric": None, "pii": list(pii)},
               {"name": "amount", "dtype": "int", "role": "numeric", "n_non_null": 50, "n_null": 0, "n_unique": 40,
                "numeric": {"q25": 1, "q50": 2, "q75": 3, "mean": 2.0, "std": 1.0, "min": 0, "max": 9}, "pii": []}]
    doc = {"schema_v": 1, "input": "data", "sha256": sha256, "media_type": "text/csv", "n_rows": n_rows, "columns": columns,
           "outcome_blind": True, "profiler": "dsa_kernel.profile 1.0.0", "image_digest": "sha256:" + "1" * 64}
    if arms is not None:
        doc["arms"] = arms
    return json.dumps(doc).encode()


def preview_doc(sha256: str, *, masked: tuple[str, ...] = ("email",), rows: list | None = None, n_rows: int = 50) -> bytes:
    """A TablePreviewDoc (M7 section 32.8): the first 25 `rows` are its head (numbered from 1), the rest its tail (ending at
    `n_rows`)."""
    rows = [["***", str(n)] for n in range(3)] if rows is None else rows
    head = [{"n": k + 1, "cells": r} for k, r in enumerate(rows[:25])]
    tail = [{"n": n_rows - len(rows[25:]) + k + 1, "cells": r} for k, r in enumerate(rows[25:])]
    return json.dumps({"sha256": sha256, "columns": ["email", "amount"], "masked": list(masked), "n_rows": n_rows,
                       "head": head, "tail": tail}).encode()


TABLE = f"email,amount\n{SENTINEL}@example.com,3\n".encode()


class World:
    """The admin's hands on the clone and the fixture CAS."""

    def __init__(self, dsn: str, cas_root) -> None:
        self.admin = psycopg.connect(dsn, autocommit=True)
        self.cas_root = cas_root

    def x(self, sql: str, params: Any = ()) -> list[tuple]:
        cur = self.admin.execute(sql, params)
        return cur.fetchall() if cur.description else []

    def project(self, project: str, data_policy: str = "cloud_ok") -> None:
        self.x("INSERT INTO core.projects (id, title, data_policy) VALUES (%s, %s, %s)", (project, project, data_policy))

    def run(self, n: int, project: str, data_policy: str = "cloud_ok") -> str:
        self.x("INSERT INTO core.runs (id, project_id, tier, status, request, origin, data_policy, engines_profile) "
               "VALUES (%s, %s, 'T2', 'running', '{}', 'cli', %s, 'free-proxy')", (run_id(n), project, data_policy))
        return run_id(n)

    def put(self, data: bytes) -> str:
        digest = hashlib.sha256(data).hexdigest()
        path = self.cas_root / "sha256" / digest[:2] / digest[2:4] / digest
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return digest

    def bind(self, run: str, name: str, data: bytes, kind: str, media_type: str = "application/octet-stream", *,
             step: str = STEP, inputs: list | None = None, published: str | None = None) -> str:
        """The alias as a path ref (no `art://`)."""
        project = self.x("SELECT project_id FROM core.runs WHERE id = %s", (run,))[0][0]
        digest, binding = self.put(data), 0 if step == "_run" else 1
        alias = f"{project}/{run}/{step}/{name}"
        self.x("INSERT INTO core.artifacts (alias, sha256, project_id, run_id, revision, attempt, kind, media_type, size_bytes, "
               "storage, location, lineage, published_path) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'cas', %s, %s, %s)",
               ("art://" + alias, digest, project, run, binding, binding, kind, media_type, len(data), f"sha256/{digest}",
                Jsonb({} if inputs is None else {"inputs": inputs}), published))
        return alias

    def profiled(self, run: str, table: bytes, name: str = "profile", **kw: Any) -> str:
        digest = hashlib.sha256(table).hexdigest()
        return self.bind(run, name, profile(digest, **kw), "profile.json", "application/json", step="profiler.profile",
                         inputs=[["data", digest]])

    def epoch(self) -> int:
        return self.x("SELECT floor(extract(epoch FROM now()))::bigint")[0][0]


@pytest.fixture
def world(pg_dsn, tmp_path, monkeypatch):
    monkeypatch.setenv("DS_AGENTS_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("DSA_PATHS_VIEW", "container")
    w = World(pg_dsn, tmp_path / "home" / "cas")
    w.x("INSERT INTO core.sessions (token_sha256, user_id, expires_at) VALUES (%s, %s, now() + interval '1 hour')",
        (SESSION, OWNER_ID))
    try:
        yield w
    finally:
        w.admin.close()


class Api:
    def __init__(self, client, deps, world: World) -> None:
        self.client, self.deps, self.world = client, deps, world
        self.bodies: list[bytes] = []                                   # every answer, for the sentinel search

    async def call(self, method: str, path: str, *, auth: bool = True, **kw: Any) -> SimpleNamespace:
        headers = {**(BEARER if auth else {}), **kw.pop("headers", {})}
        response = await self.client.request(method, path, headers=headers, **kw)
        body = await response.read()
        self.bodies.append(body)
        return SimpleNamespace(status=response.status, body=body, headers=response.headers,
                               json=json.loads(body) if response.content_type == "application/json" else None)

    async def view(self, ref: str) -> dict:
        answer = await self.call("GET", f"/api/artifacts/{ref}")
        assert answer.status == 200, answer.body
        return answer.json

    def signed(self, ref: str, *, inline: bool = False, exp: int | None = None, session: str = SESSION) -> str:
        exp = self.world.epoch() + 300 if exp is None else exp
        sig = artifacts.sign(K_DOWNLOAD, ref, exp, inline, session)
        return f"/api/artifacts/{ref}/download?exp={exp}&sig={sig}" + ("&inline=1" if inline else "")

    async def refused(self, ref: str, code: str = "policy", status: int = 403) -> None:
        """The download refused with Bearer and with a valid signature alike."""
        for answer in (await self.call("GET", f"/api/artifacts/{ref}/download"),
                       await self.call("GET", self.signed(ref), auth=False)):
            assert (answer.status, answer.json["error"]["code"]) == (status, code), ref

    def leaked(self) -> bool:
        return any(SENTINEL.encode() in body for body in self.bodies)


@pytest.fixture
async def api(pg_dsn, world):
    async with pg_deps(pg_dsn) as deps, client_for(deps) as client:
        yield Api(client, deps, world)


def query(url: str) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}


# --- signed URLs (section 7.4; S2-11, R8-6) -------------------------------------------------------------------------------


async def test_a_signed_url_serves_without_authorization_until_it_expires_is_altered_or_its_session_is_revoked(api, world):
    world.project("demo")
    run = world.run(1, "demo")
    ref = world.bind(run, "report", b"# Sales\n\nSales rose.\n", "report.md", "text/markdown", published="projects/demo/r.md")
    view = await api.view(ref)
    assert view["viewer"] == "report" and "<h1>Sales</h1>" in view["html"] and view["withheld"] == []
    url, before = view["download_url"], world.epoch()
    signed = query(url)
    assert url.startswith(f"/api/artifacts/{ref}/download?") and set(signed) == {"exp", "sig"} and view["content_url"] is None
    assert before + 299 <= int(signed["exp"]) <= before + 301
    assert signed["sig"] == artifacts.sign(K_DOWNLOAD, ref, int(signed["exp"]), False, SESSION)
    assert signed["sig"] != artifacts.sign(tag_key.derive(INITDATA_KEY, tag_key.DOWNLOAD), ref, int(signed["exp"]), False,
                                           SESSION)                     # R8-6: k_download is DSA_TAG_KEY's
    assert api.deps.counters["downloads_signed"] == 1
    served = await api.call("GET", url, auth=False)
    assert (served.status, served.body) == (200, b"# Sales\n\nSales rose.\n")
    assert served.headers["Content-Type"] == "application/octet-stream"
    assert served.headers["Content-Disposition"] == "attachment; filename*=UTF-8''r.md"
    assert served.headers.getall("Content-Security-Policy") == [artifacts.DOWNLOAD_CSP]
    assert served.headers["X-Content-Type-Options"] == "nosniff" and served.headers["Cache-Control"] == "no-store"
    assert served.headers["Access-Control-Allow-Origin"] == "https://web.telegram.org"
    assert (await api.call("GET", f"/api/artifacts/{ref}/download")).status == 200          # Bearer alone
    altered = url[:-1] + ("A" if url[-1] != "A" else "B")
    exp = int(signed["exp"])
    for bad in (altered, url.replace(f"exp={exp}", f"exp={exp + 1}"), api.signed(ref, exp=before - 1),
                api.signed(ref, session="0" * 64), f"/api/artifacts/{ref}/download?sig={signed['sig']}"):
        answer = await api.call("GET", bad, auth=False)
        assert (answer.status, answer.json["error"]["code"]) == (401, "expired"), bad
    world.x("UPDATE core.sessions SET revoked = true, revoked_at = now() WHERE user_id = %s", (OWNER_ID,))   # /logout
    answer = await api.call("GET", url, auth=False)
    assert (answer.status, answer.json["error"]["code"]) == (401, "expired")


async def test_active_media_never_rendered(api, world):
    world.project("demo")
    run = world.run(1, "demo")
    page = b"<form action=https://example.invalid><input name=p></form><script src=/static/app.js></script>"
    ref = world.bind(run, "result", page, "result.json", "text/html")
    view = await api.view(ref)
    assert view["viewer"] == "json" and view["html"] is None and view["content_url"] is None
    for answer in (await api.call("GET", view["download_url"], auth=False),
                   await api.call("GET", f"/api/artifacts/{ref}/download"),
                   await api.call("GET", api.signed(ref, inline=True), auth=False)):
        assert answer.status == 200 and answer.headers["Content-Type"] == "application/octet-stream"
        assert answer.headers["Content-Disposition"].startswith("attachment;")
        assert answer.headers.getall("Content-Security-Policy") == [artifacts.DOWNLOAD_CSP]
    svg = world.bind(run, "figure", b'<svg xmlns="http://www.w3.org/2000/svg"><rect style="fill:red"/></svg>', "figure.png",
                     "image/svg+xml")
    view = await api.view(svg)
    assert view["viewer"] == "figure" and query(view["content_url"])["inline"] == "1"
    answer = await api.call("GET", view["content_url"], auth=False)
    assert answer.status == 200 and answer.headers["Content-Type"] == "image/svg+xml"
    assert answer.headers["Content-Disposition"].startswith("inline;")
    assert answer.headers.getall("Content-Security-Policy") == [artifacts.DOWNLOAD_CSP]


# --- what no policy, or this one, serves (section 4's "Downloads by kind"; S3-1, S3-3, O-1) ---------------------------------


async def test_the_sentinel_and_kind_matrix_refuses_what_section_4_withholds(api, world):
    world.project("demo")
    world.project("other")
    world.project("red", "redacted")
    run, far, red = world.run(1, "demo"), world.run(2, "other"), world.run(3, "red", "redacted")
    # a cloud_ok table with the sentinel in a flagged column: the preview masks it, the bytes never download
    table = world.bind(run, "table", TABLE, "dataset.tabular", "text/csv")
    world.profiled(run, TABLE)
    world.bind(run, "preview", preview_doc(hashlib.sha256(TABLE).hexdigest()), "table_preview.json", "application/json",
               step="profiler.preview", inputs=[["data", hashlib.sha256(TABLE).hexdigest()]])
    preview = (await api.call("GET", f"/api/artifacts/{table}/preview")).json
    assert preview["withheld"] is None and preview["tail"] == []
    assert preview["head"] == [{"n": 1, "cells": ["***", "0"]}, {"n": 2, "cells": ["***", "1"]}, {"n": 3, "cells": ["***", "2"]}]
    assert [(c["name"], c["pii"], c["masked"]) for c in preview["columns"]] == [("email", True, True), ("amount", False, False)]
    await api.refused(table)
    # without a profile: no preview and no download
    bare_bytes = f"email,amount\n{SENTINEL}-2,1\n".encode()
    bare = world.bind(run, "bare", bare_bytes, "dataset.tabular", "text/csv")
    assert (await api.call("GET", f"/api/artifacts/{bare}/preview")).json["withheld"] == "not_profiled"
    assert (await api.view(bare))["download_url"] is None
    await api.refused(bare)
    # a preview document whose masked lacks the flagged column: no_preview, and its own download 403
    leaky_table = f"email,amount\n{SENTINEL}-3,1\n".encode()
    leaky = world.bind(run, "leaky", leaky_table, "dataset.tabular", "text/csv")
    world.profiled(run, leaky_table, name="leaky_profile")
    doc = world.bind(run, "leaky_preview", preview_doc(hashlib.sha256(leaky_table).hexdigest(), masked=(),
                                                       rows=[[f"{SENTINEL}-3", "1"]]),
                     "table_preview.json", "application/json", step="profiler.preview",
                     inputs=[["data", hashlib.sha256(leaky_table).hexdigest()]])
    assert (await api.call("GET", f"/api/artifacts/{leaky}/preview")).json["withheld"] == "no_preview"
    await api.refused(doc)
    # cloud_ok: a model never downloads; a file.blob of bytes another project's profile flags is refused (S3-1)
    await api.refused(world.bind(run, "model", SENTINEL.encode() + b"-model", "model.sklearn"))
    flagged = f"email\n{SENTINEL}-4\n".encode()
    world.bind(far, "table", flagged, "dataset.tabular", "text/csv")
    world.profiled(far, flagged)
    await api.refused(world.bind(run, "copy", flagged, "file.blob"))
    # redacted: a notebook, a preview document, a model and a kind outside the allow-list
    await api.refused(world.bind(red, "notebook", SENTINEL.encode() + b"-nb", "notebook.ipynb", "application/x-ipynb+json"))
    await api.refused(world.bind(red, "tp", SENTINEL.encode() + b"-tp", "table_preview.json", "application/json"))
    await api.refused(world.bind(red, "model", SENTINEL.encode() + b"-m2", "model.sklearn"))
    await api.refused(world.bind(red, "choice", SENTINEL.encode() + b"-mc", "method_choice.json", "application/json"))
    # O-1: the flagged bytes collected as result.json in a redacted run: refused by alias and by identity
    copied = world.bind(red, "result", flagged, "result.json", "application/json")
    await api.refused(copied)
    await api.refused(f"red/sha256/{hashlib.sha256(flagged).hexdigest()}")
    view = await api.view(copied)
    assert (view["download_url"], view["html"]) == (None, None)
    assert {"download_url", "html", "content_url", "verify"} <= set(view["withheld"])
    assert not api.leaked()


async def test_cloud_ok_blob_input_withheld(api, world):
    world.project("demo")
    run = world.run(1, "demo")
    customers = f'{{"name": "{SENTINEL}"}}'.encode()
    run_input = world.bind(run, "customers", customers, "file.blob", "application/json", step="_run")
    identity = f"demo/sha256/{hashlib.sha256(customers).hexdigest()}"
    agent_copy = world.bind(run, "copy", customers, "file.blob", "application/json")
    other = world.bind(run, "collected", b'{"rows": 3}', "file.blob", "application/json")
    notes = world.bind(run, "notes", f"# Notes\n\n{SENTINEL}\n".encode(), "file.blob", "text/markdown", step="_run")
    for ref in (run_input, identity, agent_copy):
        await api.refused(ref)
        view = await api.view(ref)
        assert view["download_url"] is None and "download_url" in view["withheld"]
    assert (await api.call("GET", (await api.view(other))["download_url"], auth=False)).status == 200
    view = await api.view(notes)
    assert (view["viewer"], view["html"]) == ("none", None)                  # C4-3: by kind, never by media type
    assert not api.leaked()


async def test_cloud_ok_names_only_the_fields_its_viewer_would_carry_in_withheld(api, world):
    # F5 (the owner's session of 2026-11-26): a flagged cloud_ok table named content_url, html and verify as withheld,
    # three fields a table never carries; the viewer's own fields only, while redacted keeps naming all four
    world.project("demo")
    world.project("red", "redacted")
    run, red = world.run(1, "demo"), world.run(2, "red", "redacted")
    table = world.bind(run, "table", TABLE, "dataset.tabular", "text/csv")
    world.profiled(run, TABLE)
    view = await api.view(table)
    assert (view["viewer"], view["download_url"], view["withheld"]) == ("table", None, ["download_url"])
    # the flagged bytes collected under other kinds (O-1): refused, each naming what its viewer would have carried
    figure = world.bind(run, "figure", TABLE, "figure.png", "image/svg+xml")
    assert (await api.view(figure))["withheld"] == ["content_url", "download_url"]
    notebook = world.bind(run, "nb", TABLE, "notebook.ipynb", "application/x-ipynb+json")
    assert (await api.view(notebook))["withheld"] == ["download_url", "html"]
    report = world.bind(run, "report", TABLE, "report.md", "text/markdown")
    assert (await api.view(report))["withheld"] == ["download_url", "html", "verify"]
    red_table = world.bind(red, "table", TABLE, "dataset.tabular", "text/csv")
    assert (await api.view(red_table))["withheld"] == ["content_url", "download_url", "html", "verify"]
    assert not api.leaked()


async def test_profile_never_served_raw(api, world):
    world.project("demo")
    run = world.run(1, "demo")
    label = f"{SENTINEL}@example.com"
    table = world.bind(run, "table", TABLE, "dataset.tabular", "text/csv")
    raw = world.profiled(run, TABLE, arms={"column": "email", "k": 2, "counts": {label: 30, "b@example.com": 20}, "n_min": 20})
    view = await api.view(raw)
    assert view["viewer"] == "none" and view["download_url"] is None and "download_url" in view["withheld"]
    await api.refused(raw)
    preview = (await api.call("GET", f"/api/artifacts/{table}/preview")).json
    assert [c["name"] for c in preview["columns"]] == ["email", "amount"] and preview["withheld"] == "no_preview"
    assert not any(label.encode() in body for body in api.bodies)


def _unmasked_preview(world: World, run: str, table: bytes) -> None:
    """A `table_preview.json` of `table` that masks nothing, its one row the sentinel's."""
    digest = hashlib.sha256(table).hexdigest()
    world.bind(run, "tp", preview_doc(digest, masked=(), rows=[[f"{SENTINEL}@example.com", "3"]]), "table_preview.json",
               "application/json", step="profiler.preview", inputs=[["data", digest]])


async def _no_preview(api: Api, ref: str) -> None:
    await api.refused(ref)
    preview = (await api.call("GET", f"/api/artifacts/{ref}/preview")).json
    assert (preview["withheld"], preview["head"], preview["tail"]) == ("no_preview", [], [])
    assert not api.leaked()


async def test_a_second_profile_that_flags_a_column_withholds_the_preview_of_a_document_that_masks_none(api, world):
    world.project("demo")
    run = world.run(1, "demo")
    ref = world.bind(run, "table", TABLE, "dataset.tabular", "text/csv")
    digest = hashlib.sha256(TABLE).hexdigest()
    n = next(n for n in range(50, 500)                                  # the quiet profile sorts first by sha256
             if hashlib.sha256(profile(digest, pii=(), n_rows=n)).digest() < hashlib.sha256(profile(digest, n_rows=n)).digest())
    world.profiled(run, TABLE, "p_quiet", pii=(), n_rows=n)
    world.profiled(run, TABLE, "p_loud", n_rows=n)
    _unmasked_preview(world, run, TABLE)
    await _no_preview(api, ref)


async def test_a_profile_of_another_project_that_flags_a_column_withholds_the_preview(api, world):
    world.project("demo")
    world.project("other")
    run = world.run(1, "demo")
    ref = world.bind(run, "table", TABLE, "dataset.tabular", "text/csv")
    world.profiled(run, TABLE, "p_quiet", pii=())
    world.profiled(world.run(2, "other"), TABLE, "p_loud")
    _unmasked_preview(world, run, TABLE)
    await _no_preview(api, ref)


async def test_an_invalid_profile_candidate_withholds_the_preview(api, world):
    world.project("demo")
    run = world.run(1, "demo")
    ref = world.bind(run, "table", TABLE, "dataset.tabular", "text/csv")
    digest = hashlib.sha256(TABLE).hexdigest()
    world.profiled(run, TABLE, "p_ok", pii=())
    world.bind(run, "p_bad", b"{not json", "profile.json", "application/json", step="profiler.profile",
               inputs=[["data", digest]])
    _unmasked_preview(world, run, TABLE)
    await _no_preview(api, ref)


# --- the viewer by kind (section 3.3; C4-3) --------------------------------------------------------------------------------


EXPECTED = {"dataset.tabular": "table", "table.parquet": "table", "figure.png": "figure", "notebook.ipynb": "notebook",
            "report.md": "report", "report.html": "report", "result.json": "json", "spec.json": "json",
            "method_choice.json": "json", "evidence.json": "json", "engines_snapshot.json": "json", "ddl.sql": "text"}


async def test_the_viewer_follows_the_kind_table_for_every_artifact_kind_and_an_unknown_one(api, world):
    world.project("demo")
    run = world.run(1, "demo")
    for n, kind in enumerate([*get_args(ArtifactKind), "later.kind"]):
        ref = world.bind(run, f"a{n}", f"body {n}".encode(), kind, "text/markdown")
        assert (await api.view(ref))["viewer"] == EXPECTED.get(kind, "none"), kind


# --- one 404 for an unbound and a local_only identity (section 3.1; C6-1, C7-5) ---------------------------------------------


async def test_a_local_only_identity_is_the_unbound_identitys_404_byte_for_byte_on_all_four_routes(api, world):
    world.project("secret", "local_only")
    run = world.run(1, "secret")
    data = f"secret {SENTINEL}".encode()
    alias = world.bind(run, "result", data, "result.json", "application/json")
    bound, unbound = f"secret/sha256/{hashlib.sha256(data).hexdigest()}", "secret/sha256/" + "e" * 64
    for method, suffix, extra in (("GET", "", {}), ("GET", "/preview", {}), ("GET", "/download", {}),
                                  ("POST", "/send", {"headers": {"Idempotency-Key": "send-action-000001"}})):
        one = await api.call(method, f"/api/artifacts/{bound}{suffix}", **extra)
        other = await api.call(method, f"/api/artifacts/{unbound}{suffix}", **extra)
        assert (one.status, one.body) == (other.status, other.body) == (404, other.body), suffix
        assert other.json["error"]["code"] == "not_found"
    view = await api.view(alias)
    assert view["card"]["identity"] is None and "card.identity" in view["withheld"] and view["download_url"] is None
    assert world.x("SELECT count(*) FROM core.commands") == [(0,)] and not api.leaked()


# --- the send route (section 3.4; §16.35) ----------------------------------------------------------------------------------


async def test_send_takes_an_alias_and_an_identity_ref_is_400_naming_ref_with_nothing_written(api, world):
    world.project("demo")
    run = world.run(1, "demo")
    data = b'{"ok": true}'
    alias = world.bind(run, "result", data, "result.json", "application/json", published="projects/demo/result.json")
    answer = await api.call("POST", f"/api/artifacts/demo/sha256/{hashlib.sha256(data).hexdigest()}/send",
                            headers={"Idempotency-Key": "send-action-000002"})
    assert (answer.status, answer.json["error"]) == (400, {"code": "bad_request", "message": "invalid or unknown field: ref"})
    assert world.x("SELECT count(*) FROM core.commands") == [(0,)]
    answer = await api.call("POST", f"/api/artifacts/{alias}/send", headers={"Idempotency-Key": "send-action-000003"})
    assert (answer.status, answer.json["kind"], answer.json["run_id"]) == (202, "send_artifact", run)
    assert world.x("SELECT kind, run_id, payload ->> 'ref', actor FROM core.commands") == [
        ("send_artifact", run, "art://" + alias, f"console:{OWNER_ID}")]
    missing = await api.call("POST", f"/api/artifacts/demo/{run}/{STEP}/nothing/send",
                             headers={"Idempotency-Key": "send-action-000004"})
    assert missing.status == 404
    assert (await api.call("POST", f"/api/artifacts/{alias}/send")).status == 400          # no Idempotency-Key
