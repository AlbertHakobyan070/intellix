"""sandboxd's disk watcher (docs/contracts/M4a.md §3.4 "Disk watcher"; M4a-D17; Revisions 6 and 7).

Contract:
- ``walk_work`` measures one project's ``/work`` (total apparent size and the number of entries, files, directories and links
  alike) **relative to descriptors**: the root is opened with ``O_RDONLY | O_DIRECTORY | O_NOFOLLOW`` and each directory with the
  same flags and ``dir_fd=<parent>``, so path length never matters and no symlink is followed. It is sandboxd's own walk, since
  ``os.walk`` and ``os.fwalk`` skip what they cannot open. It stops as soon as either quota is exceeded (so it visits at most
  ``quota_files + 1`` entries) and **fails closed**: an ``OSError`` on an entry (``EACCES``, ``ELOOP``, ``EMFILE``) or a directory
  deeper than ``WALK_MAX_DEPTH`` counts the project as over quota. The one exception is ``ENOENT`` for an entry deleted while the
  walk runs. An entry is classified from ``DirEntry.is_dir(follow_symlinks=False)``; a symlink is one entry with its ``lstat``
  size and is never opened. It runs in a worker thread, never on the event loop, and is best-effort against an adversarial cell.
- ``OsLayer`` is the injected ``os`` of M4a §10: the default tests drive the walk and §3.7's collect through an in-memory fake,
  because the Windows host has no ``O_NOFOLLOW``, ``O_DIRECTORY`` or ``dir_fd``; ``RealOs`` is the Linux form (``posix`` marker).
- ``disk_pass`` is the watcher's one definition of the actions (Revision 7). Below either floor (free bytes of the projects
  volume, or ``f_favail`` as a percentage of ``f_files``) every running cell is interrupted (``DiskLow``) and creates and
  executes answer ``409 disk_low``; every kernel with no execute in flight is killed, and so is one still running a watcher
  pass after its interrupt. A project over its quota has its running cell interrupted (``DiskQuotaExceeded``) and its kernel
  stopped if no execute is in flight (Revision 10: no reprieve, no write detection; a create is admitted).
  A ``statvfs`` that fails reads as below the floor (fail closed).
"""
from __future__ import annotations

import asyncio
import os
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from typing import Any, Protocol

__all__ = ["DiskState", "OsLayer", "RealOs", "WALK_MAX_DEPTH", "WalkResult", "disk_pass", "walk_work"]

WALK_MAX_DEPTH = 128                      # the walk holds one descriptor per level (Revision 6)


class OsLayer(Protocol):
    O_RDONLY: int
    O_DIRECTORY: int
    O_NOFOLLOW: int
    O_NONBLOCK: int

    def open(self, path: str, flags: int, *, dir_fd: int | None = None) -> int: ...
    def close(self, fd: int) -> None: ...
    def scandir(self, fd: int) -> AbstractContextManager[Any]: ...
    def fstat(self, fd: int) -> Any: ...
    def read(self, fd: int, n: int) -> bytes: ...
    def statvfs(self, path: str) -> Any: ...


class RealOs:
    """The real syscalls. Constants are read on use, so importing this module works on Windows and using it there fails loudly."""

    @property
    def O_RDONLY(self) -> int:
        return os.O_RDONLY

    @property
    def O_DIRECTORY(self) -> int:
        return os.O_DIRECTORY

    @property
    def O_NOFOLLOW(self) -> int:
        return os.O_NOFOLLOW

    @property
    def O_NONBLOCK(self) -> int:
        return os.O_NONBLOCK

    def open(self, path: str, flags: int, *, dir_fd: int | None = None) -> int:
        return os.open(path, flags, dir_fd=dir_fd)

    def close(self, fd: int) -> None:
        os.close(fd)

    def scandir(self, fd: int) -> AbstractContextManager[Any]:
        return os.scandir(fd)

    def fstat(self, fd: int) -> Any:
        return os.fstat(fd)

    def read(self, fd: int, n: int) -> bytes:
        return os.read(fd, n)

    def statvfs(self, path: str) -> Any:
        return os.statvfs(path)


@dataclass
class WalkResult:
    bytes: int = 0
    files: int = 0                        # entries: files, directories and links alike
    over: bool = False
    visited: int = 0


def walk_work(layer: OsLayer, root: str, quota_bytes: int, quota_files: int) -> WalkResult:
    """One project's ``/work`` by descriptors; ``over`` is True when it exceeds a quota or could not be read (fails closed)."""
    flags = layer.O_RDONLY | layer.O_DIRECTORY | layer.O_NOFOLLOW
    result = WalkResult()
    try:
        fd = layer.open(root, flags)
    except OSError:
        result.over = True
        return result
    try:
        _scan(layer, fd, 1, result, quota_bytes, quota_files, flags)
    finally:
        layer.close(fd)
    return result


def _scan(layer: OsLayer, fd: int, depth: int, r: WalkResult, quota_bytes: int, quota_files: int, flags: int) -> None:
    try:
        with layer.scandir(fd) as entries:
            for entry in entries:
                r.visited += 1
                r.files += 1
                if r.files > quota_files:
                    r.over = True
                    return
                try:
                    is_dir = entry.is_dir(follow_symlinks=False)
                    size = entry.stat(follow_symlinks=False).st_size
                except FileNotFoundError:
                    r.files -= 1                      # deleted while the walk runs: not counted
                    continue
                except OSError:
                    r.over = True
                    return
                r.bytes += size
                if r.bytes > quota_bytes:
                    r.over = True
                    return
                if not is_dir:
                    continue
                if depth >= WALK_MAX_DEPTH:
                    r.over = True
                    return
                try:
                    child = layer.open(entry.name, flags, dir_fd=fd)
                except FileNotFoundError:
                    continue
                except OSError:                         # ELOOP (swapped for a symlink), EACCES, EMFILE: over quota
                    r.over = True
                    return
                try:
                    _scan(layer, child, depth + 1, r, quota_bytes, quota_files, flags)
                finally:
                    layer.close(child)
                if r.over:
                    return
    except FileNotFoundError:
        return
    except OSError:                                     # a listing that cannot be read (chmod 0300): over quota
        r.over = True


@dataclass
class DiskState:
    """What the last watcher pass read, for ``Health`` and the 409 floor checks (``over`` is per-pass only: no 409 reads it)."""

    low: bool = False
    free_bytes: int | None = None
    inodes_free_pct: float = 100.0
    used_bytes: dict[str, int] = field(default_factory=dict)
    used_files: dict[str, int] = field(default_factory=dict)
    over: dict[str, bool] = field(default_factory=dict)
    passes: int = 0


async def disk_pass(sd: Any) -> None:
    """One watcher pass over the projects volume and every project with a live kernel (``sd`` is the ``Sandboxd``)."""
    cfg, state = sd.cfg, sd.disk
    async with sd.disk_lock:                                   # one walk at a time
        state.passes += 1
        try:
            vfs = sd.os.statvfs(str(cfg.projects_dir))
            state.free_bytes = vfs.f_bavail * vfs.f_frsize
            state.inodes_free_pct = 100.0 * vfs.f_favail / vfs.f_files if vfs.f_files else 100.0
            state.low = state.free_bytes < cfg.disk_floor_gib * 2**30 or state.inodes_free_pct < cfg.inode_floor_pct
        except OSError:
            state.free_bytes, state.low = None, True                # an unreadable floor fails closed (ADR-0008 A6)
        projects = sorted({k.project for k in sd.kernels.values()})
        over: dict[str, bool] = {}
        walks: dict[str, WalkResult] = {}
        for project in projects:
            result = await asyncio.to_thread(walk_work, sd.os, str(cfg.projects_dir / project / "work"), cfg.work_quota_bytes,
                                             cfg.work_quota_files)
            walks[project] = result
            state.used_bytes[project], state.used_files[project], over[project] = result.bytes, result.files, result.over
        for stale in set(state.used_bytes) - set(projects):
            state.used_bytes.pop(stale, None)
            state.used_files.pop(stale, None)
        state.over = over
        for kernel in list(sd.kernels.values()):
            if kernel.state == "starting" or kernel.pinned:
                continue                                        # not handed to its creator yet: no cell has run in it
            reason = "DiskLow" if state.low else ("DiskQuotaExceeded" if over.get(kernel.project) else None)
            if reason is None:
                kernel.interrupted_pass = None
                continue
            if kernel.current is None:
                # Revision 10: over a quota with no execute in flight: stop it, no reprieve and no write detection (the next
                # create is admitted, and its cell can delete files).
                await sd.end_kernel(kernel, reason)
            elif state.low and kernel.interrupted_pass is not None:
                await sd.end_kernel(kernel, "disk_low_uninterruptible")     # still running one pass after its interrupt: lost
            else:
                kernel.interrupted_pass = state.passes
                await sd.interrupt_current(kernel, reason)
