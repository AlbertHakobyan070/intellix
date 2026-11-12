"""Staging inputs and collecting outputs (docs/contracts/M4a.md §3.7; Revisions 6 and 7).

Contract:
- ``stage_inputs`` copies ``cas/sha256/<ab>/<cd>/<hex>`` to ``<project>/inputs/<hex>`` through a temporary file and
  ``os.replace``, checking the hash while it copies; idempotent (a staged copy that matches is kept, one that does not is
  replaced). A blob that is missing or fails its hash is a ``StageError`` ``not_found`` and is never staged.
- ``collect_all`` is part of the execute (there is no collect route): each ``CollectItem`` is read **by descriptors only**,
  because kernel code can swap a path component for a symlink between a check and an open: ``<project>/work`` is opened once with
  ``O_RDONLY | O_DIRECTORY | O_NOFOLLOW`` and its ``st_dev`` noted; each component of the session's ``out_dir`` and of the item's
  ``path`` is opened with ``dir_fd`` and ``O_DIRECTORY | O_NOFOLLOW``; the leaf with ``O_RDONLY | O_NOFOLLOW | O_NONBLOCK``,
  and ``fstat`` must show a regular file on the root's device. The size is checked and the bytes are read from that descriptor
  only, at most ``min(item.max_bytes, collect_max_bytes)``.
- Items are read and stored **one at a time under one lock for the whole process**, so sandboxd holds at most one item's bytes.
- The errno mapping is fixed (Revision 7): ``ENOENT`` or ``ENOTDIR`` on any open is ``not_found``; ``ELOOP``, an absolute ``path``
  or one with a ``..``, ``.`` or empty component is ``outside_work``; any other ``OSError`` (``EACCES``, ``EIO``, ``EMFILE``,
  ``ENOSPC``) is ``unreadable``, logged with its errno name only. Collection never raises out of the execute.
"""
from __future__ import annotations

import asyncio
import errno
import hashlib
import logging
import os
import re
import secrets
import stat
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from ds_agents.plan.ir import Frozen, Sha256Str
from ds_agents.sandboxd.contract import CollectedItem, CollectItem
from ds_agents.sandboxd.disk import OsLayer

__all__ = ["StageError", "StageRequest", "collect_all", "stage_inputs"]

log = logging.getLogger("ds_agents.sandboxd")
_SHA = re.compile(r"^[0-9a-f]{64}$")
_CHUNK = 1 << 20


class StageRequest(Frozen):
    inputs: tuple[Sha256Str, ...]


class StageError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code, self.message = code, message


def _hash_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(_CHUNK):
            h.update(chunk)
    return h.hexdigest()


def _stage_one(cas: Any, inputs: Path, digest: str) -> dict[str, Any]:
    dest = inputs / digest
    if dest.is_file() and _hash_file(dest) == digest:
        return {"sha256": digest, "path": f"/data/in/{digest}", "size_bytes": dest.stat().st_size}
    src = cas.path(digest)
    if not src.is_file():
        raise StageError("not_found", "an input is not in the artifact store")
    tmp = inputs / f".{digest}.tmp-{secrets.token_hex(8)}"
    h = hashlib.sha256()
    size = 0
    try:
        with open(src, "rb") as source, open(tmp, "xb") as out:
            while chunk := source.read(_CHUNK):
                h.update(chunk)
                size += len(chunk)
                out.write(chunk)
            out.flush()
            os.fsync(out.fileno())
        if h.hexdigest() != digest:
            raise StageError("not_found", "an input blob fails its hash and is not staged")
        os.replace(tmp, dest)
    finally:
        tmp.unlink(missing_ok=True)
    return {"sha256": digest, "path": f"/data/in/{digest}", "size_bytes": size}


async def stage_inputs(cas: Any, projects_dir: Path, project: str, hashes: Sequence[str]) -> list[dict[str, Any]]:
    """Copy the named blobs into the project's ``inputs`` folder; returns ``[{sha256, path, size_bytes}]`` in order."""
    for digest in hashes:
        if not _SHA.fullmatch(digest):
            raise StageError("bad_request", "not a sha256")
    inputs = projects_dir / project / "inputs"

    def run() -> list[dict[str, Any]]:
        inputs.mkdir(parents=True, exist_ok=True)
        return [_stage_one(cas, inputs, d) for d in hashes]

    return await asyncio.to_thread(run)


def _read_item(layer: OsLayer, work: str, out_parts: Sequence[str], item: CollectItem, limit: int
               ) -> tuple[bytes | None, str | None]:
    """The item's bytes, or the error code of §3.7's fixed mapping. Blocking: call it in a thread."""
    rel = item.path
    parts = rel.split("/")
    if "\0" in rel or any(p in ("", ".", "..") for p in parts):
        return None, "outside_work"
    dir_flags = layer.O_RDONLY | layer.O_DIRECTORY | layer.O_NOFOLLOW
    fds: list[int] = []
    try:
        parent = layer.open(work, dir_flags)
        fds.append(parent)
        root_dev = layer.fstat(parent).st_dev
        for part in (*out_parts, *parts[:-1]):
            parent = layer.open(part, dir_flags, dir_fd=parent)
            fds.append(parent)
        leaf = layer.open(parts[-1], layer.O_RDONLY | layer.O_NOFOLLOW | layer.O_NONBLOCK, dir_fd=parent)
        fds.append(leaf)
        st = layer.fstat(leaf)
        if not stat.S_ISREG(st.st_mode):
            return None, "not_regular"
        if st.st_dev != root_dev:
            return None, "outside_work"
        cap = min(item.max_bytes, limit)
        if st.st_size > cap:
            return None, "too_large"
        buf = bytearray()
        while chunk := layer.read(leaf, min(_CHUNK, cap + 1 - len(buf))):
            buf += chunk
            if len(buf) > cap:
                return None, "too_large"
        return bytes(buf), None
    except OSError as error:
        if error.errno in (errno.ENOENT, errno.ENOTDIR):
            return None, "not_found"
        if error.errno == errno.ELOOP:
            return None, "outside_work"
        log.warning("collect_unreadable errno=%s", errno.errorcode.get(error.errno or 0, "unknown"))
        return None, "unreadable"
    finally:
        for fd in reversed(fds):
            layer.close(fd)


async def collect_all(layer: OsLayer, work: str, out_parts: Sequence[str], items: Sequence[CollectItem], cas: Any,
                      lock: asyncio.Lock, limit: int) -> list[CollectedItem]:
    """Read and store each item, one at a time under ``lock``; one ``CollectedItem`` per item, in order. Never raises."""
    collected: list[CollectedItem] = []
    for item in items:
        async with lock:
            data, error = await asyncio.to_thread(_read_item, layer, work, out_parts, item, limit)
            if data is not None:
                try:
                    digest = await cas.put_bytes(data)
                except Exception as exc:  # noqa: BLE001 - §3.7: collection never raises out of the execute; named, not silent
                    log.warning("collect_store_failed %s", type(exc).__name__)
                    data, error = None, "unreadable"
        if data is None:
            collected.append(CollectedItem(path=item.path, error=error))                      # type: ignore[arg-type]
        else:
            collected.append(CollectedItem(path=item.path, sha256=digest, size_bytes=len(data)))
        del data
    return collected
