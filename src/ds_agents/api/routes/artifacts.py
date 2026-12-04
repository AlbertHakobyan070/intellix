"""The artifact card, preview, download and send routes (docs/contracts/M7.md sections 3.1 to 3.4, 4, 7.3 and 7.4; §16.35;
M7-6).

Contract:
- A ref in a path is the `art://` URI without `art://` (section 3.1): `{project}/{run}/{step}/{name}` or
  `{project}/sha256/{hex}`; one `registry.parse_ref` refuses is 404 before any query. An alias is its row; an identity is
  its newest binding, judged by `policy.effective_policy(project, sha256=hex)`. An unknown alias, an unbound identity and an
  identity whose effective policy is `local_only` get one 404 body, byte for byte, on every route here (C6-1, C7-5).
- Routes, registered in this order so that the plain card route never shadows the other three (aiohttp keeps the first
  of two routes that match a path): `GET .../download`, `GET .../preview`, `POST .../send`, `GET /api/artifacts/{ref}`.
- `GET /api/artifacts/{ref}` is `ArtifactView`: the viewer by kind alone (`VIEWERS`, section 3.3; any other kind is
  `none`). `content_url` (only for `INLINE` media types), `download_url`, `html` (notebook and report: `render_markdown`
  of the text, a notebook as its Markdown cells and fenced code and text outputs) and `verify` (the `<name>_verify` sibling
  as `ReportVerify`) are set only when `policy.download_allowed(kind, effective, **blob_flags)` admits the object; else
  all four are null and named in `withheld` (under `cloud_ok` only those the viewer would have carried: `content_url` for
  an `INLINE` media type, `download_url`, `html` for a notebook or report, `verify` for a report; F5, M7 section 7.4's note
  of 2026-11-26), and `card.identity` too under `local_only`. Under `redacted` intake's recorded
  selection (`<run>/intake.t0/selection`, `planner_selection.v1`) is never admitted, by card or download: its params hold
  flagged columns' real names as stored (§32.15 B.3).
- Signed URLs (section 7.4): `exp` is the database's clock plus `SIGNED_S`, `sig` is `sign(k_download, ref, exp, inline,
  session)` with `k_download = tag_key.derive(config.tag_key, tag_key.DOWNLOAD)` and `session` the signing request's
  `Owner.token_sha256`. The URL names no session; each one signed adds 1 to `downloads_signed`.
- `GET .../download?exp=&sig=&inline=`: Bearer, or the signature alone, which must verify (`hmac.compare_digest`) against
  one of the owner's live sessions and be unexpired by the database's clock, else 401 `expired`. The policy and the
  blob's flags are read again at serve time: a refusal is 403 `policy` (by identity under `local_only`, 404). The bytes are
  streamed from the CAS through `cas.open_source` in a worker thread with `Content-Disposition` (`attachment`, or `inline`
  for `inline=1` and an `INLINE` media type), `filename*=UTF-8''<name>`, `X-Content-Type-Options: nosniff`,
  `DOWNLOAD_CSP` in place of `server.CSP` and `Access-Control-Allow-Origin: https://web.telegram.org`. A media type
  outside `INLINE` is sent as `application/octet-stream`, whatever was registered.
- `GET .../preview` is `artifacts.preview.table_preview`'s answer, validated as `TablePreview` (sections 7.3, 32.8, 32.9).
  When it serves rows, the route first runs `core.record_rows_viewed(run, project, sha256, n, owner)` (migration 0072: the
  api's one write beyond section 1.4's list, §32.12 ruling 1) on the request's connection and commits, so a viewed row is
  always recorded; a failed write or commit is 500 `internal` (logged by the error's type only) and no row leaves.
- `POST .../send` (no body, `Idempotency-Key`): an identity that is not `local_only` is 400 naming `ref` and writes
  nothing (§16.35); an alias is `core._write` of `send_artifact`, `SendArtifact(ref="art://" + alias)`, the run's id in the
  `run_id` column. The handler (engine/console_commands.py) judges what may be sent.
- No message or log line holds a value, a hash, a path or a signature.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import os
from dataclasses import asdict
from typing import Any, Literal
from urllib.parse import quote

import psycopg
from aiohttp import web
from psycopg import AsyncConnection
from psycopg.rows import dict_row
from pydantic import Field, ValidationError

from ds_agents import tag_key
from ds_agents.agents.intake import STEP_ID as INTAKE_STEP
from ds_agents.api import DEPS, ApiDeps, auth, policy
from ds_agents.api.models import ArtifactCard, ArtifactView, DataPolicy, TablePreview
from ds_agents.api.render import render_markdown
from ds_agents.api.routes import core
from ds_agents.api.server import ApiFailure
from ds_agents.artifacts import registry
from ds_agents.artifacts.cas import LocalCas, open_source
from ds_agents.artifacts.preview import table_preview
from ds_agents.config import paths
from ds_agents.payloads import SendArtifact
from ds_agents.plan.ir import Frozen
from ds_agents.render.verify import ReportVerify

__all__ = ["CORS_ORIGIN", "DOWNLOAD_CSP", "INLINE", "SIGNED_S", "VIEWERS", "routes", "sign"]

log = logging.getLogger("ds_agents.api")
routes = web.RouteTableDef()

DOWNLOAD_CSP = "default-src 'none'; style-src 'unsafe-inline'; sandbox"          # section 7.4
CORS_ORIGIN = "https://web.telegram.org"                                         # section 2.3: the download route's only
INLINE = frozenset({"image/png", "image/jpeg", "image/svg+xml"})
SIGNED_S = 300                                                                   # section 12.4
READ_MAX = 8 * 1024 * 1024                                                       # a report or notebook rendered as html
REF_MAX = 512
VIEWERS = {"dataset.tabular": "table", "table.parquet": "table", "figure.png": "figure", "notebook.ipynb": "notebook",
           "report.md": "report", "report.html": "report", "result.json": "json", "spec.json": "json",
           "method_choice.json": "json", "evidence.json": "json", "engines_snapshot.json": "json", "ddl.sql": "text"}
_NEWEST = ("SELECT * FROM core.artifacts WHERE project_id = %s AND sha256 = %s "
           "ORDER BY created_at DESC, alias DESC LIMIT 1")                       # an identity shows its newest binding
_EPOCH = "SELECT floor(extract(epoch FROM now()))::bigint"
_LIVE = "SELECT token_sha256 FROM core.sessions WHERE user_id = %s AND NOT revoked AND expires_at > now()"
_RECORD = "SELECT core.record_rows_viewed(%s, %s, %s, %s, %s)"                  # section 32.9; migration 0072
_SELECTION = (INTAKE_STEP, "selection")                                        # §32.15 B.3: intake's recorded PlannerSelection


def sign(key: bytes, ref: str, exp: int, inline: bool, session: str) -> str:
    """Section 7.4's signature: base64url, unpadded, of HMAC-SHA256(k_download, "<ref>|<exp>|<0 or 1>|<session>")."""
    mac = hmac.new(key, f"{ref}|{exp}|{int(inline)}|{session}".encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(mac).rstrip(b"=").decode("ascii")


def _ref(request: web.Request) -> tuple[str, registry.AliasRef | registry.IdentityRef]:
    ref = request.match_info["ref"]
    try:
        if len(ref) > REF_MAX:
            raise ValueError
        return ref, registry.parse_ref("art://" + ref)
    except ValueError:
        raise core._not_found("artifact") from None                     # before any query (section 3.1)


async def _found(conn: AsyncConnection, ref: str,
                 parsed: registry.AliasRef | registry.IdentityRef) -> tuple[registry.ArtifactRow, DataPolicy]:
    """The artifact and its effective policy; one 404 for an unknown alias, an unbound identity and a `local_only` one."""
    try:
        if isinstance(parsed, registry.AliasRef):
            row = await registry.resolve(conn, "art://" + ref)
            return row, await policy.effective_policy(conn, project_id=row.project_id, run_id=row.run_id)
        async with conn.cursor(row_factory=dict_row) as cur:
            record = await (await cur.execute(_NEWEST, (parsed.project, parsed.sha256))).fetchone()
        if record is None:
            raise registry.ArtifactNotFound("unbound")
        effective = await policy.effective_policy(conn, project_id=parsed.project, sha256=parsed.sha256)
        if effective == "local_only":
            raise registry.ArtifactNotFound("local_only")               # addressed by its alias only (C6-1, C7-5)
        return registry._row(record), effective
    except (registry.ArtifactNotFound, policy.NotBound):
        raise core._not_found("artifact") from None


async def _allowed(conn: AsyncConnection, row: registry.ArtifactRow, effective: DataPolicy) -> bool:
    if effective == "local_only":
        return False                                                     # nothing is read for it
    alias = registry.parse_ref(row.alias)
    if effective == "redacted" and (alias.step, alias.name) == _SELECTION:
        return False                                                     # §32.15 B.3: real column names, fail closed
    flags = await policy.blob_flags(conn, project_id=row.project_id, sha256=row.sha256)
    return policy.download_allowed(row.kind, effective, **asdict(flags))


def _read_blob(cas: LocalCas, sha256: str) -> bytes | None:
    """The blob when readable, at most `READ_MAX` bytes and the bytes its name says. Runs in a worker thread."""
    try:
        with open_source(cas.path(sha256)) as source:
            data = source.read(READ_MAX + 1)
    except (OSError, ValueError):                                        # UnsafeSource is a ValueError
        return None
    return data if len(data) <= READ_MAX and hashlib.sha256(data).hexdigest() == sha256 else None


def _fenced(text: str) -> str:
    """`text` as a fenced block whose fence is longer than any run of backticks inside it."""
    longest = run = 0
    for char in text:
        run = run + 1 if char == "`" else 0
        longest = max(longest, run)
    fence = "`" * max(3, longest + 1)
    return f"{fence}\n{text}\n{fence}"


def _notebook_markdown(notebook: Any) -> str:
    """A notebook as Markdown: its Markdown cells as written, each code cell fenced and its text outputs fenced after it."""
    parts: list[str] = []
    cells = notebook.get("cells") if isinstance(notebook, dict) else None
    for cell in cells if isinstance(cells, list) else ():
        if not isinstance(cell, dict):
            continue
        source = cell.get("source")
        text = "".join(str(piece) for piece in source) if isinstance(source, list) else str(source or "")
        if cell.get("cell_type") == "markdown":
            parts.append(text)
        elif cell.get("cell_type") == "code":
            parts.append(_fenced(text))
            if output := core._cell_text(cell.get("outputs")):
                parts.append(_fenced(output))
    return "\n\n".join(parts)


def _html(data: bytes, kind: str) -> str:
    text = data.decode("utf-8", errors="replace")
    if kind == "notebook.ipynb":
        try:
            text = _notebook_markdown(json.loads(text))
        except (ValueError, RecursionError):
            text = ""
    return render_markdown(text)


async def _rendered(cas: LocalCas, row: registry.ArtifactRow) -> str | None:
    data = await asyncio.to_thread(_read_blob, cas, row.sha256)
    if data is None:
        log.warning("an artifact to render is unreadable or over 8 MiB: kind=%s", row.kind)
        return None
    return await asyncio.to_thread(_html, data, row.kind)


async def _verify(conn: AsyncConnection, cas: LocalCas, row: registry.ArtifactRow) -> dict[str, Any] | None:
    """The report's `<name>_verify` sibling as `ReportVerify`; None when there is none or it does not read back."""
    try:
        sibling = await registry.resolve(conn, f"{row.alias}_verify")
    except (registry.ArtifactNotFound, ValueError):
        return None
    data = await asyncio.to_thread(_read_blob, cas, sibling.sha256)
    try:
        return None if data is None else ReportVerify.model_validate_json(data).model_dump(mode="json")
    except ValidationError as err:
        log.warning("a report's verify output does not read back: error=%s", type(err).__name__)
        return None


async def _epoch(conn: AsyncConnection) -> int:
    return (await (await conn.execute(_EPOCH)).fetchone())[0]


def _signed(deps: ApiDeps, ref: str, exp: int, inline: bool, session: str) -> str:
    deps.counters["downloads_signed"] = deps.counters.get("downloads_signed", 0) + 1
    sig = sign(tag_key.derive(deps.config.tag_key, tag_key.DOWNLOAD), ref, exp, inline, session)
    return f"/api/artifacts/{ref}/download?exp={exp}&sig={sig}" + ("&inline=1" if inline else "")


# --- the routes, in this order (the first of two matching routes wins) ------------------------------------------------------


class _DownloadQuery(Frozen):
    exp: int | None = Field(default=None, ge=0, le=2**62)
    sig: str | None = Field(default=None, max_length=128)
    inline: Literal["1"] | None = None


async def _signature(conn: AsyncConnection, deps: ApiDeps, ref: str, query: _DownloadQuery) -> None:
    """Section 7.4: an unexpired signature that verifies against one of the owner's live sessions, else 401 `expired`."""
    expired = ApiFailure("expired", auth.MESSAGES["expired"])
    if query.exp is None or query.sig is None or not query.sig.isascii() or query.exp < await _epoch(conn):
        raise expired
    key = tag_key.derive(deps.config.tag_key, tag_key.DOWNLOAD)
    sessions = await (await conn.execute(_LIVE, (deps.config.owner_id,))).fetchall()
    if not any(hmac.compare_digest(sign(key, ref, query.exp, query.inline == "1", session), query.sig)
               for (session,) in sessions):
        raise expired


@routes.get("/api/artifacts/{ref:.+}/download")
async def download(request: web.Request) -> web.StreamResponse:
    ref, parsed = _ref(request)
    query = core._query(request, _DownloadQuery)
    deps = request.app[DEPS]
    async with deps.pool.connection() as conn:
        if "owner" not in request:                                       # the signature alone: the middleware let it by
            await _signature(conn, deps, ref, query)
        row, effective = await _found(conn, ref, parsed)                 # the policy read again at serve time
        if not await _allowed(conn, row, effective):
            raise ApiFailure("policy", "this artifact does not download under its data policy")
    inline = query.inline == "1" and row.media_type in INLINE
    name = (row.published_path or row.alias).rsplit("/", 1)[-1]
    source = await asyncio.to_thread(open_source, LocalCas(paths().cas).path(row.sha256))
    try:
        response = web.StreamResponse(headers={
            "Content-Disposition": f"{'inline' if inline else 'attachment'}; filename*=UTF-8''{quote(name, safe='')}",
            "X-Content-Type-Options": "nosniff", "Content-Security-Policy": DOWNLOAD_CSP,
            "Access-Control-Allow-Origin": CORS_ORIGIN})
        response.content_type = row.media_type if row.media_type in INLINE else "application/octet-stream"
        response.content_length = os.fstat(source.fileno()).st_size
        await response.prepare(request)
        while chunk := await asyncio.to_thread(source.read, 1 << 20):
            await response.write(chunk)
        await response.write_eof()
    finally:
        source.close()
    return response


@routes.get("/api/artifacts/{ref:.+}/preview")
async def preview(request: web.Request) -> web.Response:
    ref, parsed = _ref(request)
    core._query(request, core._NoQuery)
    owner = request["owner"].user_id
    async with request.app[DEPS].pool.connection() as conn:
        row, effective = await _found(conn, ref, parsed)

        async def viewed(run_id: str, project_id: str, sha256: str, n: int) -> None:
            """Section 32.9: the view is committed before any row is answered; a failure lets no row out."""
            try:
                await conn.execute(_RECORD, (run_id, project_id, sha256, n, owner))
                await conn.commit()
            except psycopg.Error as err:
                log.error("rows viewed were not recorded: error=%s", type(err).__name__)
                raise ApiFailure("internal", "internal error") from None

        fields = await table_preview(conn, LocalCas(paths().cas), ref=ref, row=row, effective=effective, viewed=viewed)
    return core._json(TablePreview.model_validate(fields))


@routes.post("/api/artifacts/{ref:.+}/send")
async def send(request: web.Request) -> web.Response:
    ref, parsed = _ref(request)
    core._query(request, core._NoQuery)
    dedupe_key = core._dedupe_key(request)
    if await request.read():                                             # no body; an empty object is none
        await core._body(request, core._NoQuery)
    async with request.app[DEPS].pool.connection() as conn:
        row, _effective = await _found(conn, ref, parsed)
        if isinstance(parsed, registry.IdentityRef):
            raise core._fields(["ref"])                                  # §16.35: SendArtifact takes an alias only
        return await core._write(request, conn, dedupe_key, "send_artifact", SendArtifact(ref="art://" + ref), row.run_id)


@routes.get("/api/artifacts/{ref:.+}")
async def view(request: web.Request) -> web.Response:
    ref, parsed = _ref(request)
    core._query(request, core._NoQuery)
    deps = request.app[DEPS]
    async with deps.pool.connection() as conn:
        row, effective = await _found(conn, ref, parsed)
        alias = registry.parse_ref(row.alias)
        withheld: list[str] = []
        identity: str | None = f"{row.project_id}/sha256/{row.sha256}"
        if effective == "local_only":
            identity = None
            withheld.append("card.identity")
        viewer = VIEWERS.get(row.kind, "none")
        content_url = download_url = html = verify = None
        if await _allowed(conn, row, effective):
            exp, session, cas = await _epoch(conn) + SIGNED_S, request["owner"].token_sha256, LocalCas(paths().cas)
            download_url = _signed(deps, ref, exp, False, session)
            if row.media_type in INLINE:
                content_url = _signed(deps, ref, exp, True, session)
            if viewer in ("notebook", "report"):
                html = await _rendered(cas, row)
            if viewer == "report":
                verify = await _verify(conn, cas, row)
        elif effective == "cloud_ok":                   # F5 (2026-11-26): only the fields this viewer would have carried
            withheld += [field for field, carried in (("content_url", row.media_type in INLINE), ("download_url", True),
                                                      ("html", viewer in ("notebook", "report")), ("verify", viewer == "report"))
                         if carried]
        else:
            withheld += ["content_url", "download_url", "html", "verify"]          # section 3.3: each is null and named
    card = ArtifactCard(ref=row.alias.removeprefix("art://"), identity=identity, kind=row.kind, media_type=row.media_type,
                        size_bytes=row.size_bytes, run_id=row.run_id, step=alias.step, name=alias.name,
                        created_at=row.created_at, published_path=row.published_path, checks_passed=row.checks_passed)
    return core._json(ArtifactView(card=card, viewer=viewer, content_url=content_url, download_url=download_url, html=html,
                                   verify=verify, withheld=tuple(withheld)))
