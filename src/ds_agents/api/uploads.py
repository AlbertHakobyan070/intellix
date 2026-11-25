"""The resumable upload routes (docs/contracts/M7.md sections 3.2, 3.4, 4 and 7.1; M7-D17; M7-6).

Ported from ARGUS webapp/media_api.py at 44f7076 (`upload_open`, `upload_chunk`, `upload_finish`, `_expire_uploads`): the
chunk-at-an-offset discipline and the expiry pass. Its in-memory table and its `bad_offset` code do not carry over: an
upload's state lives in files, so an api restart loses nothing, and a wrong offset is 409 `conflict`.

Contract:
- Files, under `paths().inbox / "uploads"`: `<id>.json` (the `UploadIn` as JSON, `created_at` from the database clock,
  `stored` = `gateway.inbox.safe_name(file_name)`, and `sha256` and `project_id` once finish has hashed it; always replaced
  atomically: a temporary file, fsync, `os.replace`), `<id>.part` (the bytes received) and `<id>/<stored>` (the finished
  file). An upload is `finished` once that file exists (the file, not the folder, F2-7); else `received` is the `.part`'s
  size. The id is `"up_" + engine.state._ulid_shaped("api:upload:" + <Idempotency-Key>)`; a malformed id is 404 before
  anything is read.
- `POST /api/uploads` (`UploadIn`, `Idempotency-Key` required): a size over `upload_max_bytes` is 400; under the module's
  create lock, an existing `<id>.json` answers 200 with its `UploadOut` for the same request and 409 `conflict` for another;
  `upload_max_open` open uploads already is 429 `busy`; `free - sum(size_bytes - received)` over the open uploads below
  `size_bytes + upload_disk_floor_gib` GiB is 503 `unavailable` "disk_low" (`free` is `_disk_free`). Else the empty
  `.part`, then `<id>.json`, and 201.
- `PUT /api/uploads/{id}/chunk?offset=n`: the body is streamed from `request.content`, at most one byte past what is
  expected (the app's 64 KiB cap lives in `Request.read`, never called here), and must be exactly
  `min(CHUNK_BYTES, size_bytes - offset)` bytes, else 400. Free space less the chunk below the floor is 503 "disk_low",
  nothing written. Under the upload's `asyncio.Lock` the offset must equal the `.part`'s size, else 409; then
  `_write_chunk` (seek, write, fsync) runs in a worker thread while the lock is held, so no stream waits on the disk (S2-9).
- `POST /api/uploads/{id}/finish` (no key, no body), under the same lock: 4.1 the command `api:upload:<id>` exists: 202
  with it; 4.2 the finished file exists (a crash after the rename): the hash and project `<id>.json` holds; 4.3 else
  `received` must be `size_bytes` (409), the `.part` is hashed in a worker thread, a declared sha256 that differs deletes
  the upload (409 "sha256 differs: send the file again"), the hash and the project (`project_id`, else `projects.default`
  read now) go into `<id>.json`, then `<id>/` is made (`after_mkdir`) and the `.part` renamed into it (`after_rename`);
  4.4 the `ingest` command (`core.SQL_INSERT`; kind `ingest`, run null, actor `console:<owner>`, dedupe
  `api:upload:<id>`, `Ingest(source="upload", ...)`, section 7.2; `staged` copied from the request, section 32's note of
  2026-11-26) and 202 `Accepted`. A crash at any point is recovered by
  a retried finish or by `sweep`.
- `GET /api/uploads/{id}` is `UploadOut` from the files (plus the command's id once finished). `UploadOut.file.ref` is
  null and named `file.ref` when the effective policy is `local_only`: `effective_policy(project, sha256=hex)`, by the
  project alone while nothing binds the hash yet, and `local_only` for an unknown project (fail closed; C6-1).
  A finished upload's `columns` (section 32.11, the lead's note of 2026-11-26) are `core._profiled_columns` over the input
  intake binds the file to (`core._file_inputs`), each a `ColumnChoice` as a question field lists it (a flagged column's
  alias and `core.HIDDEN_COLUMN` under `redacted`); `columns_state` is `listed`, `not_profiled` (no profile: a staged
  upload has none) or `withheld:local_only` (under that same policy; no profile read). The profile only: no row is read and
  no event is written (no `data.rows_viewed`). An open upload has none and `columns_state` null.
- `DELETE /api/uploads/{id}` removes an open upload (204); a finished one is 409.
- `sweep(deps)` (section 7.1 step 6), at the start and every `SWEEP_S` through `setup(app)`'s cleanup context: an open
  upload older than `upload_ttl_s` is deleted; a finished one with no command gets step 4.4; a finished one whose command
  is `done` or `rejected` and older than `upload_ttl_s` is deleted; a `<id>.part` or `<id>.json.tmp` with no `<id>.json`
  (a create that crashed between its writes) last modified over `upload_ttl_s` ago by the file system's clock (the clock
  that wrote the mtime) is deleted under the id's lock. Its file work runs in worker threads.
- `run_files(conn, owner_id, project_id, uploads)` is `POST /api/runs`' check of `StartRunIn.uploads` (section 3.4; S3-1).
- Test seams: `_write_chunk`, `_disk_free`, `after_mkdir` and `after_rename` are module globals, looked up at each call.
- No log line or message holds a file name, a hash, a path or a key.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import shutil
import time
import weakref
from collections.abc import Sequence
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from aiohttp import web
from psycopg import AsyncConnection
from psycopg.types.json import Jsonb
from pydantic import Field, ValidationError

from ds_agents.api import DEPS, ApiDeps, auth, policy
from ds_agents.api.models import ColumnChoice, DataPolicy, UploadFile, UploadIn, UploadOut
from ds_agents.api.routes import core
from ds_agents.api.server import ApiFailure
from ds_agents.config import paths
from ds_agents.engine.state import _ulid_shaped
from ds_agents.gateway.inbox import safe_name
from ds_agents.payloads import DROP_MEDIA_TYPES, Ingest, RunFile
from ds_agents.plan.ir import PROJECT_ID, Frozen
from ds_agents.policy.data_policy import column_alias

__all__ = ["CHUNK_BYTES", "SWEEP_S", "after_mkdir", "after_rename", "routes", "run_files", "setup", "sweep", "upload_id"]

log = logging.getLogger("ds_agents.api")
routes = web.RouteTableDef()

CHUNK_BYTES = 8_388_608                  # section 12.4
SWEEP_S = 3600.0                         # section 7.1 step 6: every hour
_GIB = 1 << 30
_ID = re.compile(r"up_[0-9A-HJKMNP-TV-Z]{26}")
_PROJECT = re.compile(PROJECT_ID)
_STATUS = "SELECT status FROM core.commands WHERE dedupe_key = %s"
_INGEST = "SELECT status, payload FROM core.commands WHERE dedupe_key = %s AND actor = %s AND kind = 'ingest'"
DISK_LOW = "disk_low: the inbox disk is too full for this upload; free some space and retry"
STILL_STORING = "the file is still being stored: retry"

# ponytail: one lock per upload id per event loop, never dropped while the api runs (a few a day); a TTL map if that grows.
_LOCKS: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[str, asyncio.Lock]] = weakref.WeakKeyDictionary()


def _lock(name: str) -> asyncio.Lock:
    """The lock of one upload id ("" is the create lock), in the running loop."""
    return _LOCKS.setdefault(asyncio.get_running_loop(), {}).setdefault(name, asyncio.Lock())


def upload_id(key: str) -> str:
    """Section 7.1 step 1: the upload id of an `Idempotency-Key`."""
    return "up_" + _ulid_shaped("api:upload:" + key)


# --- test seams ---------------------------------------------------------------------------------------------------------------


def _write_chunk(path: Path, offset: int, data: bytes) -> None:
    """Seek, write, fsync (`os.pwrite` is Unix-only, section 18). Runs in a worker thread."""
    with path.open("r+b") as part:
        part.seek(offset)
        part.write(data)
        part.flush()
        os.fsync(part.fileno())


def _disk_free(path: Path) -> int:
    return shutil.disk_usage(path).free


async def after_mkdir() -> None:
    """Nothing: the seam between `<id>/`'s creation and the rename, where a test injects a crash (F2-7)."""


async def after_rename() -> None:
    """Nothing: the seam between the rename and the insert, where a test injects a crash."""


# --- the files (each function runs in a worker thread) ------------------------------------------------------------------------


def _root() -> Path:
    return paths().inbox / "uploads"


def _read_meta(root: Path, uid: str) -> dict[str, Any] | None:
    try:
        return json.loads((root / f"{uid}.json").read_bytes())
    except FileNotFoundError:
        return None


def _write_meta(root: Path, uid: str, meta: dict[str, Any]) -> None:
    temporary = root / f"{uid}.json.tmp"
    with temporary.open("wb") as out:
        out.write(json.dumps(meta, ensure_ascii=False).encode("utf-8"))
        out.flush()
        os.fsync(out.fileno())
    os.replace(temporary, root / f"{uid}.json")


def _state(root: Path, uid: str, meta: dict[str, Any]) -> tuple[int, bool]:
    """(`received`, finished): the finished file's existence, else the `.part`'s size (0 when it is gone)."""
    if (root / uid / meta["stored"]).is_file():
        return meta["request"]["size_bytes"], True
    try:
        return (root / f"{uid}.part").stat().st_size, False
    except FileNotFoundError:
        return 0, False


def _scan(root: Path) -> list[tuple[str, dict[str, Any], int, bool]]:
    if not root.is_dir():
        return []
    found = []
    for path in sorted(root.glob("up_*.json")):
        uid = path.stem
        if _ID.fullmatch(uid) and (meta := _read_meta(root, uid)) is not None:
            found.append((uid, meta, *_state(root, uid, meta)))
    return found


def _orphans(root: Path) -> list[str]:
    """The ids of a `.part` or `.json.tmp` with no `<id>.json`."""
    if not root.is_dir():
        return []
    found = {path.name.split(".", 1)[0] for path in (*root.glob("up_*.part"), *root.glob("up_*.json.tmp"))}
    return sorted(uid for uid in found if _ID.fullmatch(uid) and not (root / f"{uid}.json").exists())


def _drop_orphan(root: Path, uid: str, ttl_s: float) -> None:
    """Unlink `uid`'s `.part` and `.json.tmp` when it still has no `<id>.json` and each is older than `ttl_s`."""
    if (root / f"{uid}.json").exists():
        return
    before = time.time() - ttl_s
    for path in (root / f"{uid}.part", root / f"{uid}.json.tmp"):
        try:
            if path.stat().st_mtime < before:
                path.unlink()
        except FileNotFoundError:
            pass


def _create(root: Path, uid: str, meta: dict[str, Any]) -> None:
    (root / f"{uid}.part").write_bytes(b"")        # the empty part first: `<id>.json` marks the upload as made
    _write_meta(root, uid, meta)


def _hash(path: Path) -> str:
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def _settle_file(root: Path, uid: str, meta: dict[str, Any]) -> None:
    """Step 4.3's last writes, the seams between them awaited by the caller (`_move`)."""
    _write_meta(root, uid, meta)
    (root / uid).mkdir(exist_ok=True)


def _rename(root: Path, uid: str, stored: str) -> None:
    os.replace(root / f"{uid}.part", root / uid / stored)


def _remove(root: Path, uid: str, meta: dict[str, Any]) -> None:
    for path in (root / uid / meta["stored"], root / f"{uid}.part", root / f"{uid}.json.tmp"):
        path.unlink(missing_ok=True)
    if (root / uid).is_dir():
        (root / uid).rmdir()
    (root / f"{uid}.json").unlink(missing_ok=True)   # last: an upload half removed is still found and removed again


# --- shared -------------------------------------------------------------------------------------------------------------------


def _path_id(request: web.Request) -> str:
    uid = request.match_info["id"]
    if _ID.fullmatch(uid) is None:
        raise core._not_found("upload")                                  # before anything is read (section 3.1)
    return uid


async def _db_now(conn: AsyncConnection) -> datetime:
    return (await (await conn.execute(auth.SQL_NOW)).fetchone())[0]


async def _meta(root: Path, uid: str) -> dict[str, Any]:
    meta = await asyncio.to_thread(_read_meta, root, uid)
    if meta is None:
        raise core._not_found("upload")
    return meta


async def _ref_policy(conn: AsyncConnection, project_id: str, sha256: str) -> DataPolicy:
    try:
        return await policy.effective_policy(conn, project_id=project_id, sha256=sha256)
    except policy.NotBound:
        try:
            return await policy.effective_policy(conn, project_id=project_id)   # nothing binds the hash yet
        except policy.NotBound:
            return "local_only"                                          # an unknown project: fail closed


async def _out(conn: AsyncConnection, deps: ApiDeps, uid: str, meta: dict[str, Any], received: int,
               finished: bool) -> UploadOut:
    request = meta["request"]
    expires_at = datetime.fromisoformat(meta["created_at"]) + timedelta(seconds=deps.config.upload_ttl_s)
    command_id, file, withheld, columns, columns_state = None, None, (), (), None
    if finished:
        found = await (await conn.execute(core.SQL_DEDUPE, (f"api:upload:{uid}",))).fetchone()
        command_id = None if found is None else found[0]
        stored, sha256, project_id = meta["stored"], meta["sha256"], meta["project_id"]
        ref: str | None = f"art://{project_id}/sha256/{sha256}"
        effective = await _ref_policy(conn, project_id, sha256)
        if effective == "local_only":
            ref, withheld = None, ("file.ref",)                          # C6-1
        file = UploadFile(ref=ref, file_name=request["file_name"], media_type=_media_type(stored),
                          size_bytes=request["size_bytes"])
        columns, columns_state = await _columns(conn, project_id, effective, file, sha256)
    return UploadOut(upload_id=uid, file_name=request["file_name"], size_bytes=request["size_bytes"], received=received,
                     status="finished" if finished else "open", expires_at=expires_at, command_id=command_id, file=file,
                     withheld=withheld, columns=columns, columns_state=columns_state)


async def _columns(conn: AsyncConnection, project_id: str, effective: DataPolicy, file: UploadFile,
                   sha256: str) -> tuple[tuple[ColumnChoice, ...], core._ColumnsState]:
    """A finished upload's `columns` and `columns_state` (see the module's contract): its profile's names, never its rows."""
    if effective == "local_only":
        return (), "withheld:local_only"
    run_file = RunFile(ref=f"art://{project_id}/sha256/{sha256}", file_name=file.file_name, media_type=file.media_type,
                       size_bytes=file.size_bytes)
    found = await core._profiled_columns(conn, project_id, core._file_inputs([run_file]), effective)
    if found is None:
        return (), "not_profiled"
    return tuple(ColumnChoice(input=name, value=column_alias(column) if alias else column,
                              label=core.HIDDEN_COLUMN if alias else column, dtype=dtype)
                 for name, column, dtype, alias in found), "listed"


def _media_type(stored: str) -> str:
    return DROP_MEDIA_TYPES.get(Path(stored).suffix.lower(), "application/octet-stream")


async def _insert(conn: AsyncConnection, deps: ApiDeps, uid: str, meta: dict[str, Any]) -> tuple[int, int]:
    """Step 4.4: the `ingest` command, once; (its id, its created_ms)."""
    request, stored, dedupe_key = meta["request"], meta["stored"], f"api:upload:{uid}"
    command = Ingest(source="upload", inbox_path=f"uploads/{uid}/{stored}", file_name=request["file_name"],
                     size_bytes=request["size_bytes"], sha256=meta["sha256"], media_type=_media_type(stored),
                     project_id=meta["project_id"], caption=request.get("request") or "",
                     staged=request.get("staged", False))                # New's attachment: no data card run (§32)
    actor = f"console:{deps.config.owner_id}"                            # section 3.1: the api's actor, an ingest's included
    row = await (await conn.execute(core.SQL_INSERT, ("ingest", None, Jsonb(command.model_dump(mode="json")), actor,
                                                      dedupe_key))).fetchone()
    if row is None:                                                      # inserted meanwhile (the sweep and a finish)
        found = await (await conn.execute(core.SQL_DEDUPE, (dedupe_key,))).fetchone()
        return found[0], found[4]
    deps.counters["uploads_finished"] = deps.counters.get("uploads_finished", 0) + 1
    return row[0], row[1]


# --- the routes ---------------------------------------------------------------------------------------------------------------


@routes.post("/api/uploads")
async def create(request: web.Request) -> web.Response:
    core._query(request, core._NoQuery)
    key = core._dedupe_key(request).removeprefix("api:")
    body = await core._body(request, UploadIn)
    deps = request.app[DEPS]
    config = deps.config
    if body.size_bytes > config.upload_max_bytes:
        raise core._fields(["size_bytes"])
    uid, root, wanted = upload_id(key), _root(), body.model_dump(mode="json")
    async with _lock(""), deps.pool.connection() as conn:
        await asyncio.to_thread(root.mkdir, parents=True, exist_ok=True)
        meta = await asyncio.to_thread(_read_meta, root, uid)
        if meta is not None:                                             # a retried create (F2-9)
            if meta["request"] != wanted:
                raise ApiFailure("conflict", "this Idempotency-Key was used for another request")
            return core._json(await _out(conn, deps, uid, meta, *await asyncio.to_thread(_state, root, uid, meta)))
        uploads = [entry for entry in await asyncio.to_thread(_scan, root) if not entry[3]]
        if len(uploads) >= config.upload_max_open:
            raise ApiFailure("busy", "too many uploads are open: finish or delete one first")
        owed = sum(meta["request"]["size_bytes"] - received for _uid, meta, received, _finished in uploads)
        if await asyncio.to_thread(_disk_free, root) - owed < body.size_bytes + config.upload_disk_floor_gib * _GIB:
            raise ApiFailure("unavailable", DISK_LOW)
        meta = {"request": wanted, "created_at": (await _db_now(conn)).isoformat(), "stored": safe_name(body.file_name),
                "sha256": None, "project_id": None}
        await asyncio.to_thread(_create, root, uid, meta)
        deps.counters["uploads_open"] = len(uploads) + 1
        return core._json(await _out(conn, deps, uid, meta, 0, False), status=201)


@routes.get("/api/uploads/{id}")
async def read(request: web.Request) -> web.Response:
    uid = _path_id(request)
    core._query(request, core._NoQuery)
    deps, root = request.app[DEPS], _root()
    meta = await _meta(root, uid)
    async with deps.pool.connection() as conn:
        return core._json(await _out(conn, deps, uid, meta, *await asyncio.to_thread(_state, root, uid, meta)))


class _ChunkQuery(Frozen):
    offset: int = Field(ge=0, le=2**62)


async def _chunk_body(request: web.Request, expected: int) -> bytes:
    """At most `expected + 1` bytes of the body, streamed: never `request.read()` (its cap is the app's 64 KiB)."""
    data = bytearray()
    while len(data) <= expected:
        piece = await request.content.read(expected + 1 - len(data))
        if not piece:
            break
        data += piece
    return bytes(data)


@routes.put("/api/uploads/{id}/chunk")
async def chunk(request: web.Request) -> web.Response:
    uid = _path_id(request)
    offset = core._query(request, _ChunkQuery).offset
    deps, root = request.app[DEPS], _root()
    size = (await _meta(root, uid))["request"]["size_bytes"]
    expected = min(CHUNK_BYTES, size - offset)
    if expected <= 0:
        raise core._fields(["offset"])
    data = await _chunk_body(request, expected)
    if len(data) != expected:
        raise ApiFailure("bad_request", "a chunk is exactly min(chunk_bytes, size_bytes - offset) bytes")
    if await asyncio.to_thread(_disk_free, root) - len(data) < deps.config.upload_disk_floor_gib * _GIB:
        raise ApiFailure("unavailable", DISK_LOW)                        # nothing written: the upload stays resumable
    async with _lock(uid):
        meta = await _meta(root, uid)
        received, finished = await asyncio.to_thread(_state, root, uid, meta)
        if finished or received != offset:
            raise ApiFailure("conflict", "this offset is not the upload's next one: read the upload and resume")
        await asyncio.to_thread(_write_chunk, root / f"{uid}.part", offset, data)   # S2-9: the lock held, the loop free
        received += len(data)
    async with deps.pool.connection() as conn:
        return core._json(await _out(conn, deps, uid, meta, received, False))


async def _settled(conn: AsyncConnection, uid: str) -> web.Response | None:
    found = await (await conn.execute(core.SQL_DEDUPE, (f"api:upload:{uid}",))).fetchone()
    return None if found is None else core._accepted(found[0], "ingest", None, found[4])


@routes.post("/api/uploads/{id}/finish")
async def finish(request: web.Request) -> web.Response:
    uid = _path_id(request)
    core._query(request, core._NoQuery)
    deps, root = request.app[DEPS], _root()
    async with _lock(uid):
        meta = await _meta(root, uid)
        async with deps.pool.connection() as conn:
            if (answer := await _settled(conn, uid)) is not None:        # 4.1
                return answer
        received, finished = await asyncio.to_thread(_state, root, uid, meta)
        if not finished:                                                 # else 4.2: the hash and project are recorded
            request_ = meta["request"]
            if received != request_["size_bytes"]:                       # 4.3
                raise ApiFailure("conflict", "the upload is not complete: send its remaining chunks")
            sha256 = await asyncio.to_thread(_hash, root / f"{uid}.part")
            if request_.get("sha256") is not None and request_["sha256"] != sha256:
                await asyncio.to_thread(_remove, root, uid, meta)
                raise ApiFailure("conflict", "sha256 differs: send the file again")
            project_id = request_.get("project_id")
            if project_id is None:
                async with deps.pool.connection() as conn:
                    project_id = await core._setting(conn, "projects.default")
                if not isinstance(project_id, str) or _PROJECT.fullmatch(project_id) is None:
                    raise ApiFailure("unavailable", "the setting projects.default is not a project id")
            meta = {**meta, "sha256": sha256, "project_id": project_id}
            await asyncio.to_thread(_settle_file, root, uid, meta)
            await after_mkdir()
            await asyncio.to_thread(_rename, root, uid, meta["stored"])
            await after_rename()
        async with deps.pool.connection() as conn:                       # 4.4
            command_id, created_ms = await _insert(conn, deps, uid, meta)
    return core._accepted(command_id, "ingest", None, created_ms)


@routes.delete("/api/uploads/{id}")
async def delete(request: web.Request) -> web.Response:
    uid = _path_id(request)
    core._query(request, core._NoQuery)
    root = _root()
    async with _lock(uid):
        meta = await _meta(root, uid)
        if (await asyncio.to_thread(_state, root, uid, meta))[1]:
            raise ApiFailure("conflict", "a finished upload is not deleted: its file is being stored")
        await asyncio.to_thread(_remove, root, uid, meta)
    return web.Response(status=204)


# --- the hourly pass (section 7.1 step 6) -------------------------------------------------------------------------------------


async def sweep(deps: ApiDeps) -> None:
    root = _root()
    ttl = timedelta(seconds=deps.config.upload_ttl_s)
    open_now = 0
    async with deps.pool.connection() as conn:
        now = await _db_now(conn)
        for uid, _meta_read, _received, _finished in await asyncio.to_thread(_scan, root):
            async with _lock(uid):
                meta = await asyncio.to_thread(_read_meta, root, uid)
                if meta is None:
                    continue
                old = now - datetime.fromisoformat(meta["created_at"]) > ttl
                if not (await asyncio.to_thread(_state, root, uid, meta))[1]:
                    if old:
                        await asyncio.to_thread(_remove, root, uid, meta)
                    else:
                        open_now += 1
                    continue
                found = await (await conn.execute(_STATUS, (f"api:upload:{uid}",))).fetchone()
                if found is None:
                    await _insert(conn, deps, uid, meta)                 # its finish was called: the owner asked for it
                    await conn.commit()
                elif found[0] in ("done", "rejected") and old:
                    await asyncio.to_thread(_remove, root, uid, meta)
    for uid in await asyncio.to_thread(_orphans, root):                 # a create that crashed between its two writes
        async with _lock(uid):
            await asyncio.to_thread(_drop_orphan, root, uid, deps.config.upload_ttl_s)
    if open_now or "uploads_open" in deps.counters:    # absent means 0 (section 2.7): no zero entry from the pass
        deps.counters["uploads_open"] = open_now


async def _sweeping(deps: ApiDeps) -> None:
    while True:
        try:
            await sweep(deps)
        except Exception as err:  # noqa: BLE001 - the next hour tries again; the type only (a message may hold a path)
            log.error("the upload sweep failed: error=%s", type(err).__name__)
        await asyncio.sleep(SWEEP_S)


def setup(app: web.Application) -> None:
    """The hourly pass, from the start until the app's cleanup (section 7.1 step 6)."""
    async def sweeping(app: web.Application):
        task = asyncio.create_task(_sweeping(app[DEPS]))
        yield
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    app.cleanup_ctx.append(sweeping)


# --- the uploads a run names (section 3.4; S3-1) ------------------------------------------------------------------------------


async def run_files(conn: AsyncConnection, owner_id: int, project_id: str | None,
                    uploads: Sequence[str]) -> tuple[tuple[RunFile, ...], ApiFailure | None, bool]:
    """`StartRunIn.uploads` as `RunFile`s from the owner's own upload ingests, as recorded: (the files, the refusal or None,
    whether every upload gave a file). A missing `project_id` is 400 naming it, the uploads unread (no `projects.default` is
    read, section 3.4); an upload that is not a `done` or pending upload ingest of `project_id` is 400 naming each
    `uploads.<i>`; else one still `new` or `taken` is 409 naming it."""
    if project_id is None:
        return (), core._fields(["project_id"]), False
    files: list[RunFile] = []
    bad: list[str] = []
    pending: list[str] = []
    for i, uid in enumerate(uploads):
        found = await (await conn.execute(_INGEST, (f"api:upload:{uid}", f"console:{owner_id}"))).fetchone()
        try:
            status, payload = found if found is not None else (None, None)
            command = Ingest.model_validate(payload)
        except ValidationError:                                          # no such row, or not an ingest payload
            bad.append(f"uploads.{i}")
            continue
        files.append(RunFile(ref=f"art://{command.project_id}/sha256/{command.sha256}", file_name=command.file_name,
                             media_type=command.media_type, size_bytes=command.size_bytes))
        if command.source != "upload" or command.project_id != project_id or status == "rejected":
            bad.append(f"uploads.{i}")
        elif status in ("new", "taken"):
            pending.append(f"uploads.{i}")
    complete = len(files) == len(uploads)
    if bad:
        return tuple(files), core._fields(bad), complete
    if pending:
        return tuple(files), ApiFailure("conflict", f"{pending[0]}: {STILL_STORING}"), complete
    return tuple(files), None, complete
