"""The projects, cookbooks, compile preview and evidence routes (docs/contracts/M7.md sections 3.1, 3.2, 3.5 and 4; M7-2b).

Contract:
- `routes`, mounted by `api.routes.add_routes` (section 3.1); no `setup`. Bearer on every route. A path id is checked
  against its pattern before any query (a malformed one is 404); requests use `api.routes.core`'s helpers, so a refused
  field is 400 naming its path, never its value.
- `GET /api/projects/{slug}` -> `ProjectDetail`: the `ProjectCard` as `GET /api/projects` builds it, the newest 20 run cards
  (`core._card_rows`, `core._card`) and `published_path` `projects/<slug>`. A `bench*` slug (`^bench(-|$)`, M8-D40) is 404
  before any query, as an unknown project is.
- `PUT /api/projects/{slug}`, `ProjectIn` -> 202 `Accepted` (`set_project`, `core._write`). An empty body is 400 naming
  `body`. In the one transaction that inserts, the stored `data_policy` (absent: null) becomes `SetProject.expect`; a
  create (no stored project) needs `title`, else 400 naming `title`, and may carry any policy (a new project holds no
  data). An update to a looser `data_policy` (cloud_ok < redacted < local_only) is `_write`'s refusal, 403 `policy`, unless
  `owner.local and is_local(request)` (section 3.5). A `bench*` slug is 404, as for the read.
- The cookbook routes read the mounted catalogue as the orchestrator loads it (`core._load_catalogue(paths().cookbooks
  .parent)`, in a worker thread); a catalogue that does not load is 503 `unavailable`, and so is a loaded cookbook whose
  file no longer reads. `GET /api/cookbooks` -> `CookbookList`, sorted by area, then id. `GET /api/cookbooks/{id}` ->
  `CookbookDetail` (an id that is not `COOKBOOK_ID` or not in the catalogue is 404): `params` the front matter's, each
  with its `name`; `steps` the front matter's, as written; `body_html` the file's Markdown after the front matter, through
  `render.render_markdown`.
- `POST /api/cookbooks/{id}/compile_preview`, `CompilePreviewIn` -> 200 `CompilePreviewOut`: `plan.compiler.compile_plan`
  on the mounted catalogue in a worker thread, with `dsa cookbook test`'s offline context and engines snapshot
  (`cli_cookbook._context`, `_snapshot`; run `RUN_ID`, image `IMAGE`, project `project_id` or `PROJECT`, `local_only`,
  drafts allowed). Each `requires` entry of the cookbook is bound to a placeholder input (a zero sha256), so the preview
  shows the plan of a run with its files attached. Tier `T0` is 400 naming `tier` (the compiler plans T1 to T3). Pure: no
  statement, no command, no run, no model call. `compiled` gives the digest and the steps (state `pending`, no hashes);
  the other outcomes give the compiler's questions, choices or violations as `messages`, with no digest and no steps.
  M7 §32.7 (UX-7): `compiled` also gives the plan's compile-time `choices` and its `late_choices`
  (`plan.compiler.late_choices`: the rows a run-time choice can still pick, none picked). With `uploads` the route builds the
  `RunFile`s with `api.uploads.run_files` (its refusals unchanged: 400 naming `project_id` or `uploads.<i>`, 409 while one is
  stored; reads only) and binds the requires entries to them as intake would (`core._file_inputs`: names by
  `intake.input_names`, kinds by `kind_for`, the real sha256) instead of the placeholders; a C005 is then the message
  `cookbook_unbindable: <its message>`, the text intake fails a pinned run with. M7 §32.9 (UX-9): with uploads the
  request's `rows_seen_before_lock` is `artifacts.rows_viewed.rows_seen_before_lock` over them with no run (one more read).
- `GET /api/evidence/{ref}` -> `EvidenceView`. `ref` is an alias `{project}/{run}/{step}/{name}` or an identity
  `{project}/sha256/{hex}` (section 3.1). An alias is read from `core.artifacts` and judged by `policy.effective_policy` of
  its project and run; an identity is judged by the project and every run binding it, then shows its newest binding
  (`bound_at`). Not an `evidence.json` artifact, not bound, an unknown project, or an identity whose policy is `local_only`:
  404 with one body, byte for byte (C7-5). Under `local_only` (an alias) the bundle is null and `withheld` is `("bundle",)`,
  and the CAS is not read. Otherwise the blob (at most 8 MiB, its sha256 checked, `core._read_json`) must validate as M6's
  `EvidenceBundle`, else 500 `internal`.
- No answer and no log line holds a data value; this module writes only `core.commands` rows, through `core._write`.
"""
from __future__ import annotations

import asyncio
import logging
import re
from pathlib import Path

from aiohttp import web
from pydantic import ValidationError

from ds_agents.api import DEPS, policy
from ds_agents.api.auth import is_local
from ds_agents.api.models import (
    CompilePreviewIn,
    CompilePreviewOut,
    CookbookCard,
    CookbookDetail,
    CookbookList,
    EvidenceView,
    LateChoice,
    OutputRef,
    ProjectCard,
    ProjectDetail,
    ProjectIn,
    StepRow,
)
from ds_agents.api.render import render_markdown
from ds_agents.api.routes import core
from ds_agents.api.routes.admin import POLICY_MESSAGE
from ds_agents.api.server import ApiFailure
from ds_agents.artifacts.cas import LocalCas
from ds_agents.artifacts.rows_viewed import rows_seen_before_lock
from ds_agents.cli_cookbook import IMAGE, PROJECT, RUN_ID, _context, _snapshot
from ds_agents.config import paths
from ds_agents.engine.console_commands import SQL_PROJECT
from ds_agents.knowledge.evidence import EvidenceBundle
from ds_agents.payloads import RunFile, SetProject
from ds_agents.plan.catalogue import Catalogue
from ds_agents.plan.compiler import Compiled, CompileRequest, Invalid, NeedsAnswers, compile_plan, late_choices
from ds_agents.plan.content import ContentError, normalise_text
from ds_agents.plan.cookbooks import LoadedCookbook, front_matter_end
from ds_agents.plan.ir import ALIAS, COOKBOOK_ID, PROJECT_ID, RunInput
from ds_agents.plan.selection import CookbookSelection, PlannerSelection

__all__ = ["SQL_ARTIFACT_ALIAS", "SQL_ARTIFACT_IDENTITY", "SQL_PROJECT_CARD", "routes"]

log = logging.getLogger("ds_agents.api")
routes = web.RouteTableDef()

_SLUG, _BENCH, _COOKBOOK = re.compile(PROJECT_ID), re.compile(r"bench(-|$)"), re.compile(COOKBOOK_ID)
_ALIAS = re.compile(ALIAS)                                               # matched against "art://" + the ref
_IDENTITY = re.compile(r"([a-z0-9][a-z0-9-]{1,39})/sha256/([0-9a-f]{64})")
_ZERO = "0" * 64                                                         # a placeholder input's sha256
SQL_PROJECT_CARD = """
SELECT p.id, p.title, p.goal, p.data_policy, p.created_at, count(r.id), max(r.created_at)
  FROM core.projects p LEFT JOIN core.runs r ON r.project_id = p.id
 WHERE p.id = %s GROUP BY p.id"""
SQL_ARTIFACT_ALIAS = "SELECT project_id, run_id, kind, sha256 FROM core.artifacts WHERE alias = %s"
SQL_ARTIFACT_IDENTITY = ("SELECT project_id, run_id, kind, sha256 FROM core.artifacts WHERE project_id = %s AND sha256 = %s "
                         "ORDER BY bound_at DESC, alias DESC LIMIT 1")


# --- projects (sections 3.2, 3.5) ------------------------------------------------------------------------------------------


def _slug(request: web.Request) -> str:
    slug = core._path_id(request, "slug", _SLUG, "project")
    if _BENCH.match(slug):                                               # the benchmark's projects are not the owner's
        raise core._not_found("project")
    return slug


@routes.get("/api/projects/{slug}")
async def project_detail(request: web.Request) -> web.Response:
    slug = _slug(request)
    core._query(request, core._NoQuery)
    async with request.app[DEPS].pool.connection() as conn:
        row = await (await conn.execute(SQL_PROJECT_CARD, (slug,))).fetchone()
        if row is None:
            raise core._not_found("project")
        default = await core._setting(conn, "projects.default")
        runs = await core._card_rows(conn, project=slug, limit=20)
    project_id, title, goal, data_policy, created_at, count, last_run_at = row
    card = ProjectCard(project_id=project_id, title=title, goal=goal, data_policy=policy.strictest(data_policy),
                       created_at=created_at, runs=count, last_run_at=last_run_at, default=project_id == default)
    return core._json(ProjectDetail(project=card, runs=tuple(map(core._card, runs)), published_path=f"projects/{slug}"))


@routes.put("/api/projects/{slug}")
async def set_project(request: web.Request) -> web.Response:
    slug = _slug(request)
    core._query(request, core._NoQuery)
    dedupe_key = core._dedupe_key(request)
    body = await core._body(request, ProjectIn)                          # no field at all: 400 naming body (its one rule)
    owner = request["owner"]
    async with request.app[DEPS].pool.connection() as conn:              # one transaction: the read and the insert
        found = await (await conn.execute(SQL_PROJECT, (slug,))).fetchone()
        stored = None if found is None else found[0]
        if stored is None and body.title is None:
            raise core._fields(["title"])                                # a create needs a title
        looser = (stored is not None and body.data_policy is not None
                  and policy.strictest(body.data_policy, stored) != body.data_policy)
        refusal = ApiFailure("policy", POLICY_MESSAGE) if looser and not (owner.local and is_local(request)) else None
        command = SetProject(project_id=slug, expect=stored, title=body.title, goal=body.goal, data_policy=body.data_policy)
        return await core._write(request, conn, dedupe_key, "set_project", command, None, refusal)


# --- cookbooks -------------------------------------------------------------------------------------------------------------


async def _catalogue() -> Catalogue:
    try:
        return await asyncio.to_thread(core._load_catalogue, paths().cookbooks.parent)
    except ContentError:
        raise ApiFailure("unavailable", "the cookbook catalogue is not mounted") from None


async def _cookbook(request: web.Request) -> tuple[LoadedCookbook, Catalogue]:
    cookbook_id = core._path_id(request, "id", _COOKBOOK, "cookbook")
    catalogue = await _catalogue()
    loaded = catalogue.cookbooks.get(cookbook_id)
    if loaded is None:
        raise core._not_found("cookbook")
    return loaded, catalogue


def _card(loaded: LoadedCookbook) -> CookbookCard:
    spec = loaded.spec
    return CookbookCard(cookbook_id=spec.id, title=spec.title, area=spec.area, version=spec.version, status=spec.status,
                        tier_min=spec.tier_min)


@routes.get("/api/cookbooks")
async def cookbooks(request: web.Request) -> web.Response:
    core._query(request, core._NoQuery)
    catalogue = await _catalogue()
    loaded = sorted(catalogue.cookbooks.values(), key=lambda c: (c.spec.area, c.spec.id))
    return core._json(CookbookList(cookbooks=tuple(map(_card, loaded))))


def _body_html(root: Path, rel: str) -> str:
    """The cookbook file's Markdown after its front matter, rendered (a worker thread: file I/O and rendering)."""
    lines = normalise_text((root / rel).read_bytes(), path=rel, require_nfc=True).split("\n")
    return render_markdown("\n".join(lines[front_matter_end(lines, rel) + 1:]))


@routes.get("/api/cookbooks/{id}")
async def cookbook(request: web.Request) -> web.Response:
    loaded, _ = await _cookbook(request)
    core._query(request, core._NoQuery)
    try:
        body_html = await asyncio.to_thread(_body_html, paths().cookbooks.parent, loaded.path)
    except (OSError, ContentError):
        raise ApiFailure("unavailable", "the cookbook file is not readable") from None
    front = loaded.front_matter
    params = tuple({"name": name, **spec} for name, spec in front["params"].items())
    return core._json(CookbookDetail(card=_card(loaded), params=params, steps=tuple(front["steps"]), body_html=body_html))


def _file_run_inputs(project: str, files: tuple[RunFile, ...]) -> tuple[RunInput, ...]:
    """§32.7: the uploads bound as intake binds them."""
    return tuple(RunInput(name=i["name"], kind=i["kind"], sha256=i["sha256"], alias=f"art://{project}/{RUN_ID}/_run/{i['name']}")
                 for i in core._file_inputs(files))


def _preview(loaded: LoadedCookbook, catalogue: Catalogue, body: CompilePreviewIn,
             files: tuple[RunFile, ...] = (), seen: tuple[str, ...] = ()) -> CompilePreviewOut:
    project = body.project_id or PROJECT
    context = _context()
    if files:                                                            # §32.7: bound as intake binds them
        inputs = _file_run_inputs(project, files)
    else:
        inputs = tuple(RunInput(name=r.name, kind=r.kind, sha256=_ZERO, alias=f"art://{project}/{RUN_ID}/_run/{r.name}")
                       for r in loaded.spec.requires)
    request = CompileRequest(
        run_id=RUN_ID, project=project, goal=f"compile preview {loaded.spec.id}", data_policy="local_only",
        selection=PlannerSelection(tier=body.tier, cookbooks=(CookbookSelection(id=loaded.spec.id, params=body.params),),
                                   rationale=f"compile-preview:{loaded.spec.id}"),
        inputs=inputs, images={"ds-py": IMAGE}, engines=_snapshot(context), allow_draft=True,
        rows_seen_before_lock=seen)                                      # §32.9: the uploads' fact, with no run
    result = compile_plan(request, catalogue, context)
    if isinstance(result, Compiled):
        depths = core._depths(result.plan.steps)
        steps = tuple(StepRow(
            step_id=s.id, title=s.title, kind=s.kind, agent=s.agent, desk=s.desk, skills=s.skills,
            inputs=tuple(b.source for b in s.inputs), engine=None, depends_on=s.depends_on, depth=depths[s.id],
            side_effect_max=s.side_effect_max, gated=s.gate is not None, state="pending", attempt=None, started_at=None,
            finished_at=None, usd=0.0, degradation=None,
            outputs=tuple(OutputRef(name=o.name, ref=f"{project}/{RUN_ID}/{s.id}/{o.name}", kind=o.kind, sha256=None)
                          for o in s.outputs)) for s in result.plan.steps)
        messages = tuple(f"{w.code}: {w.message}" for w in result.warnings)
        late = tuple(LateChoice(step_id=step_id, table=table, candidates=candidates)
                     for step_id, table, candidates in late_choices(result.plan, catalogue))
        return CompilePreviewOut(status="compiled", digest=result.digest, steps=steps, messages=messages,
                                 choices=result.plan.choices, late_choices=late)
    if isinstance(result, NeedsAnswers):
        messages = tuple(f"{q.cookbook}.{q.param}: needs an answer ({q.type})" for q in result.questions)
    elif isinstance(result, Invalid):
        messages = tuple(f"cookbook_unbindable: {v.message}" if files and v.code == "C005" else f"{v.code}: {v.message}"
                         for v in result.violations)
    else:                                                                # NeedsChoice (T2, T3)
        messages = tuple(f"{c.choice_id}: needs a choice" for c in result.choices)
    return CompilePreviewOut(status=result.status, digest=None, steps=(), messages=messages)


@routes.post("/api/cookbooks/{id}/compile_preview")
async def compile_preview(request: web.Request) -> web.Response:
    core._path_id(request, "id", _COOKBOOK, "cookbook")
    core._query(request, core._NoQuery)
    body = await core._body(request, CompilePreviewIn)
    if body.tier == "T0":
        raise core._fields(["tier"])
    loaded, catalogue = await _cookbook(request)
    files: tuple[RunFile, ...] = ()
    seen: tuple[str, ...] = ()
    if body.uploads:                                                     # §32.7: the owner's own uploads, as start_run reads them
        from ds_agents.api.uploads import run_files  # here: api.uploads imports api.routes.core
        async with request.app[DEPS].pool.connection() as conn:
            files, refusal, _ = await run_files(conn, request["owner"].user_id, body.project_id, body.uploads)
            if refusal is None and files:                                # §32.9: any view of the uploads counts (no run)
                seen = await rows_seen_before_lock(conn, run_id=None, inputs=_file_run_inputs(body.project_id or PROJECT, files))
        if refusal is not None:
            raise refusal
    return core._json(await asyncio.to_thread(_preview, loaded, catalogue, body, files, seen))


# --- evidence (sections 3.1, 4) --------------------------------------------------------------------------------------------


@routes.get(r"/api/evidence/{ref:.+}")
async def evidence(request: web.Request) -> web.Response:
    ref = request.match_info["ref"]
    identity = _IDENTITY.fullmatch(ref)
    if identity is None and (len(ref) > 400 or _ALIAS.fullmatch("art://" + ref) is None):
        raise core._not_found("evidence")                                # before any query (section 3.1)
    core._query(request, core._NoQuery)
    absent = core._not_found("evidence")                                 # one body for every absence (C7-5)
    async with request.app[DEPS].pool.connection() as conn:
        if identity is not None:
            project_id, sha256 = identity.groups()
            try:
                effective = await policy.effective_policy(conn, project_id=project_id, sha256=sha256)
            except policy.NotBound:
                raise absent from None
            if effective == "local_only":                                # a guessed hex confirms nothing (C6-1)
                raise absent
            row = await (await conn.execute(SQL_ARTIFACT_IDENTITY, (project_id, sha256))).fetchone()
            if row is None or row[2] != "evidence.json":
                raise absent
        else:
            row = await (await conn.execute(SQL_ARTIFACT_ALIAS, ("art://" + ref,))).fetchone()
            if row is None or row[2] != "evidence.json":
                raise absent
            effective = await core._effective(conn, row[0], row[1], "evidence")
    if effective == "local_only":
        return core._json(EvidenceView(ref=ref, bundle=None, withheld=("bundle",)))
    sha256 = row[3]
    data = await asyncio.to_thread(core._read_json, LocalCas(paths().cas).path(sha256), sha256)
    try:
        bundle = EvidenceBundle.model_validate(data)
    except ValidationError:
        log.warning("an evidence artifact does not read back as an EvidenceBundle")
        raise ApiFailure("internal", "internal error") from None
    return core._json(EvidenceView(ref=ref, bundle=bundle.model_dump(mode="json")))
