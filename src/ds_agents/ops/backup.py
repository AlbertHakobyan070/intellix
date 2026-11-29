"""Backup sealing and restore verification (M10-1; ADR-0019 C1 item 3; the procedure is docs/runbooks/restore.md).

Layout under ``<DS_AGENTS_HOME>/backups`` (``/srv/dsa/backups`` in the containers; never the repository):

- ``pg/.incoming/``: what compose's ``backup-dump`` service stages from one REPEATABLE READ, READ ONLY snapshot of the live
  database (it only reads): ``stamp.txt`` (the database clock, ``YYYYMMDDTHHMMSSZ``), ``counts.tsv`` (``COUNTS_SQL``),
  ``migrations.tsv`` (``MIGRATIONS_SQL``), ``roles.sql`` (one idempotent ``CREATE ROLE <name> NOLOGIN`` per non-``pg_`` role,
  never a password), ``dsa.dump`` (``pg_dump --format=custom --snapshot``) and ``dump.ok``, written only when pg_dump exited 0.
- ``pg/<stamp>/``: a sealed backup, the staged files plus ``manifest.json``. Only ``seal`` creates one, by renaming the staging
  folder once the manifest is written, so every dated folder has its manifest.
- ``cas/sha256/<xx>/<yy>/<sha256>``: an append-only mirror of the live CAS (blobs are write-once, so it is never pruned).

``seal(backups, cas, keep)`` (``dsa db backup-verify``): requires every staged file, copies each live blob the mirror lacks
while hashing it, writes the manifest (format, stamp, the dump's sha256 and size, the roles file, the migrations rows, the row
count of every user table, every CAS blob with its size), renames the folder, then keeps the ``keep`` newest dated folders.
A dated folder newer than the stamp is refused, so the sealed backup is always the newest by name (retention never prunes
it, ``latest`` resolves to it). A live blob that does not hash to its name, a file in the CAS that is not a blob, a mirror
blob of another size or a malformed or non-UTF-8 staged file is a ``BackupError`` and nothing is sealed. In-flight CAS
writes (``<sha256>.tmp-*``) are skipped.

``restore_verify(backups, name, cas, conn)`` (``dsa db restore-verify``): resolves ``name`` (a stamp, or ``latest``: the
newest dated folder), checks the dump against the manifest, compares the restored database's migrations rows and row counts
(``conn`` answers ``MIGRATIONS_SQL`` and ``COUNTS_SQL``) with the manifest, copies the manifest's blobs from the mirror into
``cas`` (read-only, as the CAS writes them; blobs already there are kept), then hashes every file under ``cas``: each must be
named by its sha256, and every manifest blob must be there with its size. Every difference is returned as a problem; it
raises ``BackupError`` only when the backup itself is unreadable. Stdlib only: the caller owns the connection.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

__all__ = ["COUNTS_SQL", "DUMP", "FORMAT", "INCOMING", "MANIFEST", "MIGRATIONS_SQL", "ROLES", "BackupError", "Sealed", "Verified",
           "load_manifest", "resolve", "restore_verify", "seal", "verify_cas"]

FORMAT = "dsa-backup/1"
INCOMING = ".incoming"
DUMP = "dsa.dump"
ROLES = "roles.sql"
MANIFEST = "manifest.json"
_STAGED = ("stamp.txt", "counts.tsv", "migrations.tsv", ROLES, DUMP, "dump.ok")
# One statement for both sides: the backup-dump service runs it verbatim in its snapshot (tests/ops/test_compose_backup.py), the
# verification runs it on the restored database. query_to_xml counts each user table inside the same statement and snapshot.
COUNTS_SQL = ("SELECT schemaname || '.' || tablename, (xpath('/row/n/text()', query_to_xml("
              "format('SELECT count(*) AS n FROM %I.%I', schemaname, tablename), false, true, '')))[1]::text::bigint "
              "FROM pg_tables WHERE schemaname NOT IN ('pg_catalog', 'information_schema') ORDER BY 1")
MIGRATIONS_SQL = "SELECT version, name, sha256 FROM core.schema_migrations ORDER BY version"

_STAMP = re.compile(r"[0-9]{8}T[0-9]{6}Z")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_IN_FLIGHT = re.compile(r"[0-9a-f]{64}\.tmp-.+")
_CHUNK = 1 << 20


class BackupError(RuntimeError):
    """A backup that cannot be sealed or read; the message names the file and what is wrong with it."""


class Connection(Protocol):
    def execute(self, query: str) -> Any: ...


@dataclass(frozen=True)
class Sealed:
    folder: Path
    stamp: str
    dump_bytes: int
    tables: int
    migrations: int
    blobs: int
    new_blobs: int
    pruned: list[str]


@dataclass(frozen=True)
class Verified:
    stamp: str
    migrations: int
    tables: int
    copied: int
    present: int
    verified: int
    db_problems: list[str]
    cas_problems: list[str]

    @property
    def problems(self) -> list[str]:
        return self.db_problems + self.cas_problems


def _blob_path(root: Path, sha: str) -> Path:
    return root / "sha256" / sha[:2] / sha[2:4] / sha


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def _scan(root: Path) -> tuple[dict[str, Path], list[Path]]:
    """({sha256: path} of the blobs under ``root``, the files that are not blobs); in-flight writes are neither."""
    blobs: dict[str, Path] = {}
    strays: list[Path] = []
    base = root / "sha256"
    if not base.is_dir():
        return blobs, strays
    for path in sorted(base.rglob("*")):
        if path.is_dir():
            continue
        parts = path.relative_to(base).parts
        name = parts[-1]
        if len(parts) == 3 and _IN_FLIGHT.fullmatch(name):
            continue
        if len(parts) == 3 and _SHA256.fullmatch(name) and parts[:2] == (name[:2], name[2:4]):
            blobs[name] = path
        else:
            strays.append(path)
    return blobs, strays


def _copy_blob(src: Path, dst: Path, sha: str, *, read_only: bool) -> None:
    """Copy ``src`` to ``dst`` through a temporary file beside it, hashing the bytes on the way: a mismatch leaves nothing."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(f"{sha}.tmp-{secrets.token_hex(4)}")
    digest = hashlib.sha256()
    try:
        with src.open("rb") as r, tmp.open("xb") as w:
            while chunk := r.read(_CHUNK):
                digest.update(chunk)
                w.write(chunk)
            w.flush()
            os.fsync(w.fileno())
        if digest.hexdigest() != sha:
            raise BackupError(f"{src} does not hash to its name")
        if read_only:
            os.chmod(tmp, 0o444)
        os.rename(tmp, dst)
    finally:
        tmp.unlink(missing_ok=True)


def _text(path: Path) -> str:
    try:
        return path.read_text("utf-8")
    except UnicodeDecodeError as e:
        raise BackupError(f"{path.name} is not UTF-8") from e


def _tsv(path: Path, convert: tuple[type, ...]) -> list[list[Any]]:
    rows = []
    for number, line in enumerate(_text(path).splitlines(), 1):
        if not line:
            continue
        cells = line.split("\t")
        try:
            if len(cells) != len(convert):
                raise ValueError(f"{len(cells)} fields, expected {len(convert)}")
            rows.append([kind(cell) for kind, cell in zip(convert, cells, strict=True)])
        except ValueError as e:
            raise BackupError(f"{path.name} line {number} is malformed: {e}") from e
    return rows


def _dated(pg: Path) -> list[str]:
    return sorted(p.name for p in pg.iterdir() if p.is_dir() and _STAMP.fullmatch(p.name)) if pg.is_dir() else []


def seal(backups: Path, cas: Path, keep: int) -> Sealed:
    """Turn the staged dump into ``backups/pg/<stamp>`` with its manifest, mirror the CAS, keep the ``keep`` newest backups."""
    if keep < 1:
        raise ValueError(f"keep must be at least 1, not {keep}")
    pg = backups / "pg"
    incoming = pg / INCOMING
    if not incoming.is_dir():
        raise BackupError(f"no staged dump in {incoming}: run the backup-dump service first")
    missing = [name for name in _STAGED if not (incoming / name).is_file()]
    if missing:
        raise BackupError(f"the staged dump in {incoming} is incomplete (missing {', '.join(missing)}): run backup-dump again")
    stamp = _text(incoming / "stamp.txt").strip()
    if not _STAMP.fullmatch(stamp):
        raise BackupError(f"stamp.txt holds {stamp!r}, not a YYYYMMDDTHHMMSSZ stamp")
    folder = pg / stamp
    if folder.exists():
        raise BackupError(f"{folder} already exists")
    if any(name > stamp for name in _dated(pg)):                     # retention and `latest` rank by name: the new one must lead
        raise BackupError(f"a backup newer than the database clock ({stamp}) exists under {pg}")
    tables = {name: count for name, count in _tsv(incoming / "counts.tsv", (str, int))}
    migrations = _tsv(incoming / "migrations.tsv", (int, str, str))
    if not cas.is_dir():
        raise BackupError(f"the CAS root {cas} does not exist (is the dsa_cas volume mounted?)")
    live, strays = _scan(cas)
    if strays:
        raise BackupError(f"the CAS holds files that are not blobs: {', '.join(map(str, strays))}")
    sizes: dict[str, int] = {}
    new = 0
    for sha, path in live.items():
        size = path.stat().st_size
        copy = _blob_path(backups / "cas", sha)
        if copy.exists():
            if copy.stat().st_size != size:
                raise BackupError(f"the mirror's {copy} holds {copy.stat().st_size} bytes, the CAS's {size}")
        else:
            _copy_blob(path, copy, sha, read_only=False)
            new += 1
        sizes[sha] = size
    dump = incoming / DUMP
    manifest = {"format": FORMAT, "stamp": stamp, "dump": {"file": DUMP, "sha256": _sha256(dump), "bytes": dump.stat().st_size},
                "roles": ROLES, "migrations": migrations, "tables": tables, "cas": sizes}
    (incoming / MANIFEST).write_text(json.dumps(manifest, indent=1, sort_keys=True) + "\n", "utf-8")
    incoming.rename(folder)
    pruned = _dated(pg)[:-keep]
    for name in pruned:
        shutil.rmtree(pg / name)
    return Sealed(folder, stamp, manifest["dump"]["bytes"], len(tables), len(migrations), len(sizes), new, pruned)


def resolve(backups: Path, name: str) -> Path:
    """The sealed backup folder ``name`` names: a stamp, or ``latest`` (the newest dated folder)."""
    pg = backups / "pg"
    if name == "latest":
        dated = _dated(pg)
        if not dated:
            raise BackupError(f"no sealed backup under {pg}")
        name = dated[-1]
    elif not _STAMP.fullmatch(name):
        raise BackupError(f"{name!r} is neither 'latest' nor a backup stamp (YYYYMMDDTHHMMSSZ)")
    folder = pg / name
    if not (folder / MANIFEST).is_file():
        raise BackupError(f"no sealed backup {folder}")
    return folder


def load_manifest(folder: Path) -> dict[str, Any]:
    """The folder's manifest, after checking that its dump still has the sha256 the manifest records."""
    try:
        manifest = json.loads((folder / MANIFEST).read_text("utf-8"))
    except (OSError, ValueError) as e:
        raise BackupError(f"cannot read {folder / MANIFEST}: {e}") from e
    if not isinstance(manifest, dict) or manifest.get("format") != FORMAT:
        raise BackupError(f"{folder / MANIFEST} is not a {FORMAT} manifest")
    dump_entry = manifest.get("dump")
    if not {"migrations", "tables", "cas"} <= manifest.keys() or not isinstance(dump_entry, dict) or "sha256" not in dump_entry:
        raise BackupError(f"{folder / MANIFEST} lacks one of dump.sha256, migrations, tables, cas")
    dump = folder / DUMP
    if not dump.is_file() or _sha256(dump) != manifest["dump"]["sha256"]:
        raise BackupError(f"{dump} is missing or its sha256 differs from the manifest's")
    return manifest


def _compare_db(manifest: Mapping[str, Any], conn: Connection) -> list[str]:
    problems = []
    migrations = [[int(v), str(n), str(s)] for v, n, s in conn.execute(MIGRATIONS_SQL).fetchall()]
    if migrations != manifest["migrations"]:
        problems.append(f"migrations differ (versions, names or checksums): the manifest has versions "
                        f"{[m[0] for m in manifest['migrations']]}, the database {[m[0] for m in migrations]}")
    tables = {str(t): int(n) for t, n in conn.execute(COUNTS_SQL).fetchall()}
    expected = manifest["tables"]
    for table in sorted(expected.keys() | tables.keys()):
        if table not in tables:
            problems.append(f"table {table}: missing from the database (the manifest counts {expected[table]} rows)")
        elif table not in expected:
            problems.append(f"table {table}: not in the manifest ({tables[table]} rows in the database)")
        elif tables[table] != expected[table]:
            problems.append(f"table {table}: {tables[table]} rows, the manifest counts {expected[table]}")
    return problems


def verify_cas(root: Path, expected: Mapping[str, int]) -> tuple[int, list[str]]:
    """(files under ``root`` that hash to their names, problems): strays, mismatches, and expected blobs missing or resized."""
    blobs, strays = _scan(root)
    problems = [f"{path}: not a CAS blob path (sha256/<xx>/<yy>/<sha256>)" for path in strays]
    verified = 0
    for sha, path in blobs.items():
        if _sha256(path) == sha:
            verified += 1
        else:
            problems.append(f"{path} does not hash to its name")
    for sha, size in sorted(expected.items()):
        if sha not in blobs:
            problems.append(f"blob {sha}: missing from {root}")
        elif (actual := blobs[sha].stat().st_size) != size:
            problems.append(f"blob {sha}: {actual} bytes, the manifest says {size}")
    return verified, problems


def restore_verify(backups: Path, name: str, cas: Path, conn: Connection) -> Verified:
    """Check a restored database against backup ``name``'s manifest and restore its blobs into ``cas``, then verify ``cas``."""
    folder = resolve(backups, name)
    manifest = load_manifest(folder)
    db_problems = _compare_db(manifest, conn)
    if not cas.is_dir():
        raise BackupError(f"the CAS target {cas} does not exist (is its volume mounted?)")
    copied = present = 0
    cas_problems = []
    for sha in sorted(manifest["cas"]):
        target = _blob_path(cas, sha)
        if target.exists():
            present += 1
            continue
        source = _blob_path(backups / "cas", sha)
        if not source.is_file():
            cas_problems.append(f"blob {sha}: missing from the mirror {backups / 'cas'}")
            continue
        try:
            _copy_blob(source, target, sha, read_only=True)
            copied += 1
        except BackupError as e:
            cas_problems.append(f"blob {sha}: {e}")
    verified, found = verify_cas(cas, manifest["cas"])
    return Verified(folder.name, len(manifest["migrations"]), len(manifest["tables"]), copied, present, verified, db_problems,
                    cas_problems + found)
