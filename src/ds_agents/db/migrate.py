"""The migration runner (docs/contracts/M1.md §5.2, M1-D14): ``dsa db migrate`` applies the SQL files of
``ds_agents.db.migrations``.

Every file not yet recorded in ``core.schema_migrations`` is applied in number order, even below the highest recorded number (a
file merged later from another branch); each file and its row commit in one transaction. A recorded file that is gone, renamed or
changed is fatal before anything is applied. Concurrent runners are serialised by an advisory lock taken before the bootstrap.
Sync psycopg: it needs no event loop, so it runs on Windows as it is.

The checksum is the sha256 of the file's bytes with CRLF replaced by LF (``core.autocrlf=true`` on the PC), so one file has one
checksum on every checkout.
"""
from __future__ import annotations

import codecs
import hashlib
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from importlib.resources import files

import psycopg

_FILE_NAME = re.compile(r"([0-9]{4})_([a-z0-9_]+)\.sql")
_LOCK = "SELECT pg_advisory_lock(hashtextextended('dsa:migrate', 0))"
_BOOTSTRAP = (
    "CREATE SCHEMA IF NOT EXISTS core",
    "CREATE TABLE IF NOT EXISTS core.schema_migrations (version integer PRIMARY KEY, name text NOT NULL, "
    "sha256 text NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'), applied_at timestamptz NOT NULL DEFAULT now())",
)


@dataclass(frozen=True)
class Migration:
    version: int       # the first four digits of the file name
    name: str          # the rest of the name, without the underscore after the digits and without ".sql"
    sha256: str        # of the file's bytes with CRLF replaced by LF
    sql: str           # the file's text, line ends LF


@dataclass(frozen=True)
class MigrateReport:
    applied: tuple[int, ...]        # versions applied by this call, ascending
    out_of_order: tuple[int, ...]   # the applied ones below the highest version recorded before this call
    already: int                    # how many versions were recorded before this call


class MigrationError(RuntimeError):
    """Base of the runner's errors (``dsa db migrate`` exits 1 on any of them)."""


class MigrationFileError(MigrationError):
    """A bad file name, a duplicate version, a byte order mark, or a file that is not UTF-8."""


class MigrationChecksumMismatch(MigrationError):
    """A recorded migration's file changed (or was renamed) after it was applied."""

    def __init__(self, version: int, name: str, recorded: str, current: str, file_name: str | None = None) -> None:
        super().__init__(f"migration {version:04d}_{name} changed after it was applied: recorded sha256 {recorded}, "
                         f"but the file {file_name or name} has {current}")
        self.version, self.name, self.recorded, self.current = version, name, recorded, current


class MigrationMissing(MigrationError):
    """A version recorded in the database has no file."""

    def __init__(self, version: int, name: str) -> None:
        super().__init__(f"migration {version:04d}_{name} is recorded in the database but has no file")
        self.version, self.name = version, name


class MigrationFailed(MigrationError):
    """A file failed; it was rolled back, the files applied before it stay applied."""

    def __init__(self, version: int, name: str, sqlstate: str | None, detail: str = "") -> None:
        super().__init__(f"migration {version:04d}_{name} failed (SQLSTATE {sqlstate or 'none'}): {detail}")
        self.version, self.name, self.sqlstate = version, name, sqlstate


def _ordered(migrations: Iterable[Migration]) -> tuple[Migration, ...]:
    ordered = tuple(sorted(migrations, key=lambda m: m.version))
    for first, second in zip(ordered, ordered[1:], strict=False):
        if first.version == second.version:
            raise MigrationFileError(f"duplicate migration version {first.version:04d}: {first.name} and {second.name}")
    return ordered


def _load(entries: Iterable[tuple[str, bytes]]) -> tuple[Migration, ...]:
    """The migrations in ``(file name, bytes)`` pairs, ascending; ``__init__.py`` is skipped, any other bad name is an error."""
    found: list[Migration] = []
    for file_name, data in entries:
        if file_name == "__init__.py":
            continue
        match = _FILE_NAME.fullmatch(file_name)
        if not match:
            raise MigrationFileError(f"{file_name}: not a migration file name (NNNN_name.sql: four digits, then a-z, 0-9, _)")
        if data.startswith(codecs.BOM_UTF8):
            raise MigrationFileError(f"{file_name}: starts with a byte order mark (BOM); save it as UTF-8 without one")
        lf = data.replace(b"\r\n", b"\n")
        try:
            sql = lf.decode("utf-8")
        except UnicodeDecodeError as e:
            raise MigrationFileError(f"{file_name}: not valid UTF-8 ({e.reason} at byte {e.start})") from e
        found.append(Migration(int(match.group(1)), match.group(2), hashlib.sha256(lf).hexdigest(), sql))
    return _ordered(found)


def discover() -> tuple[Migration, ...]:
    """The migrations of the package ``ds_agents.db.migrations`` (importlib.resources), ascending."""
    return _load((entry.name, entry.read_bytes()) for entry in files("ds_agents.db.migrations").iterdir() if not entry.is_dir())


def migrate(conninfo: str, migrations: Sequence[Migration] | None = None) -> MigrateReport:
    """Apply every unapplied migration (default: ``discover()``) and report what was done. Raises a ``MigrationError``, or a
    psycopg error when the database cannot be reached or the bootstrap fails."""
    wanted = _ordered(discover() if migrations is None else migrations)
    by_version = {m.version: m for m in wanted}
    with psycopg.connect(conninfo, autocommit=True) as conn:       # the connection owns the lock: closing it releases the lock
        conn.execute(_LOCK)
        with conn.transaction():
            for statement in _BOOTSTRAP:
                conn.execute(statement)
        recorded = {v: (name, sha) for v, name, sha in conn.execute("SELECT version, name, sha256 FROM core.schema_migrations")}
        for version in sorted(recorded):                            # verify everything before applying anything
            name, sha = recorded[version]
            if version not in by_version:
                raise MigrationMissing(version, name)
            current = by_version[version]
            if (current.name, current.sha256) != (name, sha):
                raise MigrationChecksumMismatch(version, name, sha, current.sha256, file_name=current.name)
        highest = max(recorded, default=0)
        pending = [m for m in wanted if m.version not in recorded]
        for m in pending:
            try:
                with conn.transaction():
                    conn.execute(m.sql)
                    conn.execute("INSERT INTO core.schema_migrations (version, name, sha256) VALUES (%s, %s, %s)",
                                 (m.version, m.name, m.sha256))
            except psycopg.Error as e:
                raise MigrationFailed(m.version, m.name, e.sqlstate, e.diag.message_primary or str(e)) from e
    return MigrateReport(applied=tuple(m.version for m in pending),
                         out_of_order=tuple(m.version for m in pending if m.version < highest), already=len(recorded))
