"""The ``ingest`` command handler (docs/contracts/M4b.md section 3.4, Revision 8; M4-7a).

Contract:
- ``register(cas, disk_floor_bytes=...)`` is called by ``serve()``: it stores the blob store and the disk floor and registers
  ``handle_ingest`` for the kind ``ingest`` with the ``Ingest`` payload model. A repeat replaces the stored CAS and floor and does
  not raise; it raises (``register_handler``'s rule) only when the kind is held by another handler. The handler refuses to run
  before the first call.
- In the pump's transaction: the file is ``paths().inbox / inbox_path`` (missing: ``not_found``). A ``drop`` file whose ``lstat``
  size or mtime differs from the command's is ``invalid_payload``. For either source, free space on the CAS filesystem minus the
  file's size below the floor is ``invalid_state``, so an ingest never takes sandboxd's floor (M4a-D17).
- The bytes go in through ``BlobStore.put_file`` (M1's streamed, link-refusing put) for both sources, never ``put_bytes`` or a
  whole-file read: memory stays flat. A sha256 or size differing from the command's, or an ``UnsafeSource``, is
  ``invalid_payload`` with no run; a blob left without a row is harmless (blobs are never deleted).
- A caption makes the run exactly as ``start_run`` does, with ``RunRequest.files`` holding the one ``RunFile``; no caption (a
  telegram ingest only) saves the file and tells the owner. The result's ``message`` is the owner's notice: the pump sends it.
- No file content reaches a log, a message or an event: only name, size and a sha256 prefix.
- ``upload`` (docs/contracts/M7.md section 7.2; M7-6) is a drop file without the size and mtime check (the api wrote it
  once and never touches it after the rename), under ``Ingest.project_id``, never ``projects.default``. With a caption it
  creates the run in that project; without one it saves the file, and its message names the file only: no hash, no
  prefix of one and no identity (``GET /api/commands/{id}`` returns it; C6-1).
"""
from __future__ import annotations

import os
from typing import TYPE_CHECKING

from ds_agents.artifacts.cas import UnsafeSource
from ds_agents.config import paths
from ds_agents.engine import lifecycle
from ds_agents.engine.commands import (
    Applied,
    CommandRow,
    PumpContext,
    handler_for,
    origin_of,
    reconcile_nudge,
    register_handler,
    title_of,
)
from ds_agents.ids import run_id_for_command
from ds_agents.payloads import CommandResult, Ingest, RunFile, RunRequest, cut_chars, short_ref
from ds_agents.redact import scrub_text

if TYPE_CHECKING:
    from psycopg import AsyncConnection

    from ds_agents.artifacts.cas import LocalCas

__all__ = ["handle_ingest", "register"]

_GIB = 1 << 30
_state: tuple[LocalCas, int] | None = None      # (the CAS, the disk floor in bytes), set by register()


def register(cas: LocalCas, *, disk_floor_bytes: int) -> None:
    """Set the blob store and the disk floor and register the handler of ``ingest``. Repeatable for its own handler (a second call
    replaces the CAS and the floor); a kind held by another handler raises ValueError (``register_handler``'s refusal)."""
    global _state
    if handler_for("ingest") is not handle_ingest:
        register_handler("ingest", handle_ingest, Ingest)
    _state = (cas, disk_floor_bytes)


def _human(n: int) -> str:
    size = float(n)
    for unit in ("B", "KiB", "MiB", "GiB"):
        if size < 1024 or unit == "GiB":
            return f"{size:.1f} {unit}" if unit != "B" else f"{n} B"
        size /= 1024
    raise AssertionError("unreachable")


def _refuse(code: str, message: str) -> Applied:
    return Applied(CommandResult(ok=False, code=code, message=cut_chars(message, 500)))


async def handle_ingest(ctx: PumpContext, conn: AsyncConnection, row: CommandRow) -> Applied:
    if _state is None:
        raise RuntimeError("ingest.register(cas, disk_floor_bytes=...) was not called")
    cas, floor = _state
    cmd = Ingest.model_validate(row.payload)
    path = paths().inbox / cmd.inbox_path
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return _refuse("not_found", f"{cmd.file_name} is not in the inbox any more; send it again.")
    if cmd.source == "drop" and (st.st_size != cmd.size_bytes or st.st_mtime_ns != cmd.drop_mtime_ns):
        return _refuse("invalid_payload", f"{cmd.file_name} changed after /inbox use; send /inbox again")
    vfs = os.statvfs(cas.root)
    free = vfs.f_bavail * vfs.f_frsize
    if free - cmd.size_bytes < floor:
        return _refuse("invalid_state", f"Not enough disk for {cmd.file_name} ({_human(cmd.size_bytes)}): {_human(free)} free, "
                                        f"the floor is {floor / _GIB:g} GiB.")
    try:
        sha256, size = await cas.put_file(path)
    except UnsafeSource as exc:
        reason = str(exc).removeprefix(f"unsafe source {exc.path}: ") or "it is not a regular file"
        reason = scrub_text(reason).replace(str(path), cmd.file_name)
        return _refuse("invalid_payload", f"{cmd.file_name} cannot be saved: {reason}")
    except FileNotFoundError:
        return _refuse("not_found", f"{cmd.file_name} is not in the inbox any more; send it again.")
    if sha256 != cmd.sha256 or size != cmd.size_bytes:
        return _refuse("invalid_payload", f"{cmd.file_name} does not match what was sent; send it again.")
    if cmd.source == "upload" and not cmd.caption.strip():      # M7 section 7.2: the name only, never a hash (C6-1)
        return Applied(CommandResult(ok=True, code="applied", message=cut_chars(
            f"Saved {cmd.file_name}. To use it, attach it to a new run in the console.", 500)))
    if not cmd.caption.strip():
        return Applied(CommandResult(
            ok=True, code="applied", message=cut_chars(
                f"Saved {cmd.file_name} ({sha256[:12]}). To use it, send it again with a caption saying what to do.", 500)))
    project_id = cmd.project_id if cmd.source == "upload" else await _default_project(conn)   # M7 section 7.2
    request = RunRequest(
        text=cmd.caption, files=(RunFile(ref=f"art://{project_id}/sha256/{sha256}", file_name=cmd.file_name,
                                         media_type=cmd.media_type, size_bytes=cmd.size_bytes),),
        tier_forced=cmd.tier, reply_to=cmd.reply_to, actor=row.actor, command_id=row.id)     # M5b §5: a "/plan " caption
    try:
        run, inserted = await lifecycle.create_run(
            conn, run_id=run_id_for_command(row.id, row.created_ms), project_id=project_id, request=request,
            origin=origin_of(row.actor), engines_profile=ctx.engines_profile(), title=title_of(cmd.caption),
            tier=cmd.tier or "T0")
    except lifecycle.UnknownProject as exc:
        return _refuse("not_found", f'No project "{exc.project_id}".')
    message = f"Created {short_ref(run.id)}." if inserted else f"{short_ref(run.id)} was already created."
    return Applied(CommandResult(ok=True, code="applied" if inserted else "already", message=message, run_id=run.id),
                   (reconcile_nudge(run.id),))


async def _default_project(conn: AsyncConnection) -> str:
    setting = await (await conn.execute("SELECT value FROM core.settings WHERE key = 'projects.default'")).fetchone()
    if setting is None or not isinstance(setting[0], str):
        raise lifecycle.LifecycleError("the setting projects.default is not set to a project id")
    return setting[0]
