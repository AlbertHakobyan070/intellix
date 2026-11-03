"""The artifact store: blobs and registrations together (docs/contracts/M1.md section 6.4).

Contract:
- ``put`` and ``put_file`` store the blob first, outside the database (a refused registration leaves a blob nothing refers to,
  which is harmless), then ``register`` it with ``storage = "cas"`` and ``location = "sha256/<ab>/<cd>/<hex>"`` relative to the
  CAS root. Every method that touches the database takes the caller's connection and runs inside the caller's (fenced)
  transaction.
- Lake registration (TRD Storage rule 2). ``location`` is ``<project>/(raw|bronze|silver|gold)/<table>/<hex>.parquet`` relative
  to ``lake_root``, ``<table>`` a NAME and the project segment the alias's project. The file is opened under ``put_file``'s
  source rules, so a link cannot register another project's file (``UnsafeSource``), is hashed in place and must hash to
  ``<hex>`` (``BlobCorrupt``), and is registered with ``storage = "lake"``: never copied, never rewritten. ``get`` of a lake
  artifact reads that file under the same rules and verifies its hash. ``lake_root`` is resolved first, so a link above the lake
  is the operator's choice; a link below it is refused.
- ``S3Store`` is the interface only (Stage 2, D19): every method raises ``NotImplementedError``.
- ``synced_folder`` is defined in ``cas`` (``LocalCas`` needs it and this module imports ``cas``) and exposed here, where the
  publisher (M4-5) and the events mirror (M1-5) import it from.
"""
from __future__ import annotations

import asyncio
import hashlib
import os
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Protocol

from psycopg import AsyncConnection

from ds_agents.artifacts import registry
from ds_agents.artifacts.cas import BlobCorrupt, BlobNotFound, LocalCas, hash_stream, open_source, synced_folder
from ds_agents.artifacts.registry import AliasRef, ArtifactRow
from ds_agents.plan.ir import NAME, ArtifactKind, Json

__all__ = ["ArtifactStore", "LocalStore", "S3Store", "synced_folder"]

_LAYERS = frozenset({"raw", "bronze", "silver", "gold"})
_LAKE_FILE = re.compile(r"([0-9a-f]{64})\.parquet")
_S3 = "S3Store: Stage 2 (D19)"


class ArtifactStore(Protocol):
    async def put(self, conn: AsyncConnection, *, data: bytes, alias: str, kind: ArtifactKind, media_type: str, revision: int,
                  attempt: int, contract: str | None = None, meta: Mapping[str, Json] | None = None,
                  lineage: Mapping[str, Json] | None = None, actor: str = "system") -> ArtifactRow: ...
    async def put_file(self, conn: AsyncConnection, *, src: Path, alias: str, kind: ArtifactKind, media_type: str, revision: int,
                       attempt: int, contract: str | None = None, meta: Mapping[str, Json] | None = None,
                       lineage: Mapping[str, Json] | None = None, actor: str = "system") -> ArtifactRow: ...
    async def register_lake(self, conn: AsyncConnection, *, location: str, alias: str, kind: ArtifactKind, media_type: str,
                            revision: int, attempt: int, contract: str | None = None, meta: Mapping[str, Json] | None = None,
                            lineage: Mapping[str, Json] | None = None, actor: str = "system") -> ArtifactRow: ...
    async def get(self, conn: AsyncConnection, ref: str) -> bytes: ...
    async def resolve(self, conn: AsyncConnection, ref: str) -> ArtifactRow: ...


def _hash_lake_file(path: Path, expected: str) -> int:
    """The size of the lake file at ``path`` once it has passed the source rules and hashed to ``expected``."""
    try:
        with open_source(path) as source:
            digest, size = hash_stream(source)
    except FileNotFoundError:
        raise BlobNotFound(expected) from None
    if digest != expected:
        raise BlobCorrupt(expected)
    return size


def _read_lake_file(path: Path, expected: str) -> bytes:
    try:
        with open_source(path) as source:
            data = source.read()
    except FileNotFoundError:
        raise BlobNotFound(expected) from None
    if hashlib.sha256(data).hexdigest() != expected:
        raise BlobCorrupt(expected)
    return data


class LocalStore:
    """``ArtifactStore`` over a ``LocalCas`` and a lake root (``Paths.projects`` in the services; None where there is no lake)."""

    def __init__(self, cas: LocalCas, lake_root: Path | None = None):
        self._cas = cas
        self._lake_root = None if lake_root is None else Path(lake_root)

    async def put(self, conn: AsyncConnection, *, data: bytes, alias: str, kind: ArtifactKind, media_type: str, revision: int,
                  attempt: int, contract: str | None = None, meta: Mapping[str, Json] | None = None,
                  lineage: Mapping[str, Json] | None = None, actor: str = "system") -> ArtifactRow:
        digest = await self._cas.put_bytes(data)
        return await self._register_cas(conn, digest, len(data), alias, kind, media_type, revision, attempt, contract, meta,
                                        lineage, actor)

    async def put_file(self, conn: AsyncConnection, *, src: Path, alias: str, kind: ArtifactKind, media_type: str, revision: int,
                       attempt: int, contract: str | None = None, meta: Mapping[str, Json] | None = None,
                       lineage: Mapping[str, Json] | None = None, actor: str = "system") -> ArtifactRow:
        digest, size = await self._cas.put_file(src)
        return await self._register_cas(conn, digest, size, alias, kind, media_type, revision, attempt, contract, meta, lineage,
                                        actor)

    async def register_lake(self, conn: AsyncConnection, *, location: str, alias: str, kind: ArtifactKind, media_type: str,
                            revision: int, attempt: int, contract: str | None = None, meta: Mapping[str, Json] | None = None,
                            lineage: Mapping[str, Json] | None = None, actor: str = "system") -> ArtifactRow:
        ref = registry.parse_ref(alias)
        if not isinstance(ref, AliasRef):
            raise ValueError(f"{alias!r} is an identity: only an alias can be registered")
        path, digest = self._lake_file(ref.project, location)
        size = await asyncio.to_thread(_hash_lake_file, path, digest)
        return await registry.register(conn, alias=alias, sha256=digest, kind=kind, media_type=media_type, size_bytes=size,
                                       revision=revision, attempt=attempt, storage="lake", location=location, contract=contract,
                                       meta=meta, lineage=lineage, actor=actor)

    async def get(self, conn: AsyncConnection, ref: str) -> bytes:
        row = await registry.resolve(conn, ref)
        if row.storage == "lake":
            path, _ = self._lake_file(row.project_id, row.location)
            return await asyncio.to_thread(_read_lake_file, path, row.sha256)
        return await self._cas.get_bytes(row.sha256)

    async def resolve(self, conn: AsyncConnection, ref: str) -> ArtifactRow:
        return await registry.resolve(conn, ref)

    async def _register_cas(self, conn: AsyncConnection, digest: str, size: int, alias: str, kind: ArtifactKind, media_type: str,
                            revision: int, attempt: int, contract: str | None, meta: Mapping[str, Json] | None,
                            lineage: Mapping[str, Json] | None, actor: str) -> ArtifactRow:
        location = self._cas.path(digest).relative_to(self._cas.root).as_posix()
        return await registry.register(conn, alias=alias, sha256=digest, kind=kind, media_type=media_type, size_bytes=size,
                                       revision=revision, attempt=attempt, storage="cas", location=location, contract=contract,
                                       meta=meta, lineage=lineage, actor=actor)

    def _lake_file(self, project: str, location: str) -> tuple[Path, str]:
        """``(path, sha256 the location names)`` of a lake file of ``project``; ``ValueError`` unless ``location`` fits."""
        if self._lake_root is None:
            raise RuntimeError("this LocalStore has no lake_root: lake artifacts are not available")
        parts = location.split("/")
        named = _LAKE_FILE.fullmatch(parts[-1])
        if len(parts) != 4 or parts[1] not in _LAYERS or re.fullmatch(NAME, parts[2]) is None or named is None:
            raise ValueError(f"not a lake location, <project>/(raw|bronze|silver|gold)/<table>/<sha256>.parquet: {location!r}")
        if parts[0] != project:
            raise ValueError(f"the project segment of a lake location is the alias's project {project!r}, not {parts[0]!r}")
        return Path(os.path.realpath(self._lake_root)).joinpath(*parts), named.group(1)


class S3Store:
    """The S3 backend (Stage 2, D19): the interface only."""

    async def put(self, conn: AsyncConnection, *, data: bytes, alias: str, kind: ArtifactKind, media_type: str, revision: int,
                  attempt: int, contract: str | None = None, meta: Mapping[str, Json] | None = None,
                  lineage: Mapping[str, Json] | None = None, actor: str = "system") -> ArtifactRow:
        raise NotImplementedError(_S3)

    async def put_file(self, conn: AsyncConnection, *, src: Path, alias: str, kind: ArtifactKind, media_type: str, revision: int,
                       attempt: int, contract: str | None = None, meta: Mapping[str, Json] | None = None,
                       lineage: Mapping[str, Json] | None = None, actor: str = "system") -> ArtifactRow:
        raise NotImplementedError(_S3)

    async def register_lake(self, conn: AsyncConnection, *, location: str, alias: str, kind: ArtifactKind, media_type: str,
                            revision: int, attempt: int, contract: str | None = None, meta: Mapping[str, Json] | None = None,
                            lineage: Mapping[str, Json] | None = None, actor: str = "system") -> ArtifactRow:
        raise NotImplementedError(_S3)

    async def get(self, conn: AsyncConnection, ref: str) -> bytes:
        raise NotImplementedError(_S3)

    async def resolve(self, conn: AsyncConnection, ref: str) -> ArtifactRow:
        raise NotImplementedError(_S3)
