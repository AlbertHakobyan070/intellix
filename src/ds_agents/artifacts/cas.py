"""The content-addressed blob store (docs/contracts/M1.md section 6.2; M1-D30).

Contract:
- A blob is named by the sha256 of its bytes and lives at ``<root>/sha256/<hex[0:2]>/<hex[2:4]>/<hex>``. Blobs are write-once and
  never deleted in M1; the same bytes under any number of aliases are one blob.
- A write goes to a temporary file in the blob's own directory (``<hex>.tmp-<random>``), is flushed and ``fsync``-ed, then
  ``os.link``-ed to the final name: a ``FileExistsError`` means the same bytes are already stored. The temporary file is then
  removed, the final file made read-only (by the writer whose link won: on NTFS the attribute belongs to the file, so a loser
  would make the winner's temporary name undeletable) and, where a directory can be opened, the directory ``fsync``-ed, so a
  committed journal row never outlives its blob after a power loss. Not ``os.replace``: on NTFS it fails over a read-only final
  file, on ext4 it would silently replace a stored blob. A crash leaves at most a temporary file, never a partial blob.
- ``put_file`` copies (never moves) and only from regular files: a source that is a link, lies under one or is not a regular file
  is an ``UnsafeSource`` (a link to ``/proc/self/environ`` would copy the orchestrator's environment into the CAS). The file is
  opened with ``O_NOFOLLOW`` where the platform has it, hashed, then copied from the same open file while hashing again, so a
  source that changes in between is refused instead of stored under the wrong name.
- File I/O runs through ``asyncio.to_thread``. A sha256 that is not 64 lower-case hex digits is a ``ValueError`` before it can
  become a path. ``LocalCas`` refuses a root inside a synced folder.

Stdlib only, so the run substrate and the events can use ``BlobStore`` without a database driver.
"""
from __future__ import annotations

import asyncio
import errno
import hashlib
import os
import re
import secrets
import stat
from collections.abc import Callable
from pathlib import Path
from typing import BinaryIO, Protocol

__all__ = ["BlobCorrupt", "BlobNotFound", "BlobStore", "LocalCas", "SyncedFolderError", "UnsafeSource", "hash_stream",
           "open_source", "synced_folder"]

_CHUNK = 1 << 20
_SHA256 = re.compile(r"[0-9a-f]{64}")
_SYNC_VARIABLES = ("OneDrive", "OneDriveConsumer", "OneDriveCommercial")
# by lower-case name; a name starting with "onedrive - " (a tenant's folder) is checked separately
_SYNC_FOLDERS = {"onedrive": "OneDrive", "dropbox": "Dropbox", "google drive": "Google Drive", "iclouddrive": "iCloud Drive",
                 "icloud drive": "iCloud Drive"}
_OPEN_SOURCE = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)


class BlobNotFound(LookupError):
    """No blob is stored under ``sha256``."""

    def __init__(self, sha256: str):
        super().__init__(f"no blob {sha256}")
        self.sha256 = sha256


class BlobCorrupt(RuntimeError):
    """The bytes stored under ``sha256`` no longer hash to their name."""

    def __init__(self, sha256: str):
        super().__init__(f"the bytes stored under {sha256} no longer hash to it")
        self.sha256 = sha256


class SyncedFolderError(RuntimeError):
    """``path`` lies inside a folder that ``provider`` syncs: nothing is stored in a synced folder."""

    def __init__(self, path: Path | str, provider: str):
        super().__init__(f"{path} is inside a {provider} folder; nothing is stored in a synced folder")
        self.path = Path(path)
        self.provider = provider


class UnsafeSource(ValueError):
    """``path`` is a link, lies under one, is not a regular file, or changed while it was being stored."""

    def __init__(self, path: Path | str, reason: str = "it is a link, lies under one, or is not a regular file"):
        super().__init__(f"unsafe source {path}: {reason}")
        self.path = Path(path)


class BlobStore(Protocol):
    """What a blob store offers; also what the substrate (section 9) and the events (section 8) need for large bodies."""

    async def put_bytes(self, data: bytes) -> str: ...            # -> sha256; write-once, idempotent
    async def put_file(self, src: Path) -> tuple[str, int]: ...   # copies (never moves) -> (sha256, size)
    async def get_bytes(self, sha256: str) -> bytes: ...          # verifies the hash (BlobCorrupt), BlobNotFound
    async def has(self, sha256: str) -> bool: ...


def synced_folder(path: Path | str) -> str | None:
    """The cloud-sync provider whose folder holds ``path`` (resolved first, so a link into one counts), else None.

    A match is the folder of the environment variable ``OneDrive``, ``OneDriveConsumer`` or ``OneDriveCommercial`` (when set), or
    a path component equal, case-insensitively, to ``OneDrive``, ``Dropbox``, ``Google Drive``, ``iCloudDrive`` or
    ``iCloud Drive``, or starting with ``OneDrive - ``. (``store`` exposes it too: section 6.2 places it there, ``LocalCas``
    needs it here.)"""
    resolved = Path(path).resolve()
    for variable in _SYNC_VARIABLES:
        folder = os.environ.get(variable)
        if folder and resolved.is_relative_to(Path(folder).resolve()):
            return "OneDrive"
    for part in resolved.parts:
        name = part.casefold()
        if name in _SYNC_FOLDERS:
            return _SYNC_FOLDERS[name]
        if name.startswith("onedrive - "):
            return "OneDrive"
    return None


def open_source(src: Path | str) -> BinaryIO:
    """``src`` opened for reading, if it is a regular file that is neither a link nor under one; else ``UnsafeSource``.

    A missing file is a ``FileNotFoundError``. ``O_NONBLOCK`` keeps a FIFO swapped in after the checks from blocking the open;
    the final ``fstat`` then refuses it."""
    path = os.fspath(src)
    if os.path.normcase(os.path.realpath(path)) != os.path.normcase(os.path.abspath(path)):
        raise UnsafeSource(path, "it is a link or lies under one")
    if not stat.S_ISREG(os.lstat(path).st_mode):
        raise UnsafeSource(path, "it is not a regular file")
    try:
        fd = os.open(path, _OPEN_SOURCE)
    except OSError as error:
        if error.errno == errno.ELOOP:                                # O_NOFOLLOW met a link
            raise UnsafeSource(path, "it is a link") from error
        raise
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise UnsafeSource(path, "it is not a regular file")
        return os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise


def hash_stream(source: BinaryIO) -> tuple[str, int]:
    """``(sha256, byte count)`` of what is left to read of ``source``."""
    return hashlib.file_digest(source, "sha256").hexdigest(), source.tell()


def _fsync_dir(directory: Path) -> None:
    if os.name != "posix":                    # Windows cannot open a directory; NTFS journals the link itself
        return
    fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


class LocalCas:
    """A ``BlobStore`` on a local directory. ``root`` is ``paths().cas`` in the services (the container view only)."""

    def __init__(self, root: Path):
        provider = synced_folder(root)
        if provider is not None:
            raise SyncedFolderError(root, provider)
        self.root = Path(root)

    def path(self, sha256: str) -> Path:
        if not isinstance(sha256, str) or _SHA256.fullmatch(sha256) is None:
            raise ValueError(f"not a sha256 (64 lower-case hex digits): {sha256!r}")
        return self.root / "sha256" / sha256[0:2] / sha256[2:4] / sha256

    async def put_bytes(self, data: bytes) -> str:
        return await asyncio.to_thread(self._put_bytes, data)

    async def put_file(self, src: Path) -> tuple[str, int]:
        return await asyncio.to_thread(self._put_file, src)

    async def get_bytes(self, sha256: str) -> bytes:
        return await asyncio.to_thread(self._get_bytes, sha256)

    async def has(self, sha256: str) -> bool:
        return await asyncio.to_thread(self.path(sha256).is_file)

    def _put_bytes(self, data: bytes) -> str:
        digest = hashlib.sha256(data).hexdigest()
        self._store(digest, lambda out: out.write(data))
        return digest

    def _put_file(self, src: Path) -> tuple[str, int]:
        with open_source(src) as source:
            digest, size = hash_stream(source)

            def copy(out: BinaryIO) -> None:
                source.seek(0)
                check = hashlib.sha256()
                while chunk := source.read(_CHUNK):
                    check.update(chunk)
                    out.write(chunk)
                if check.hexdigest() != digest:
                    raise UnsafeSource(src, "it changed while it was being stored")

            self._store(digest, copy)
        return digest, size

    def _get_bytes(self, sha256: str) -> bytes:
        try:
            data = self.path(sha256).read_bytes()
        except FileNotFoundError:
            raise BlobNotFound(sha256) from None
        if hashlib.sha256(data).hexdigest() != sha256:
            raise BlobCorrupt(sha256)
        return data

    def _store(self, digest: str, write: Callable[[BinaryIO], object]) -> None:
        """Make the blob ``digest`` exist, durably, filling a temporary file with ``write``; touch nothing already stored."""
        final = self.path(digest)
        if not final.is_file():
            final.parent.mkdir(parents=True, exist_ok=True)
            tmp = final.with_name(f"{digest}.tmp-{secrets.token_hex(8)}")
            linked = False
            try:
                with open(tmp, "xb") as out:
                    write(out)
                    out.flush()
                    os.fsync(out.fileno())
                try:
                    os.link(tmp, final)
                    linked = True
                except FileExistsError:
                    pass                      # a concurrent writer stored the same bytes first
            finally:
                tmp.unlink(missing_ok=True)
            if linked:                        # only the writer that linked: on NTFS the read-only attribute belongs to the file,
                os.chmod(final, 0o444)        # so a loser's chmod would make the winner's temporary name undeletable
        _fsync_dir(final.parent)
