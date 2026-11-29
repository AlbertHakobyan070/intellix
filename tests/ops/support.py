"""Builders for the M10-1 tests: a CAS tree, the dump step's staging folder, a fake PostgreSQL connection and the `home` fixture
(re-exported by tests/ops/conftest.py)."""
from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from ds_agents.ops import backup

MIGRATIONS = [(1, "core_tables", "a" * 64), (2, "functions", "b" * 64)]
TABLES = {"core.events": 12, "core.runs": 3, "core.schema_migrations": 2}


def put_blob(root: Path, data: bytes) -> str:
    sha = hashlib.sha256(data).hexdigest()
    path = root / "sha256" / sha[:2] / sha[2:4] / sha
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return sha


def stage(backups: Path, stamp: str = "20261130T101500Z", dump: bytes = b"PGDMP fake dump", ok: bool = True) -> Path:
    """What the `backup-dump` service leaves in backups/pg/.incoming (compose.yaml)."""
    incoming = backups / "pg" / backup.INCOMING
    incoming.mkdir(parents=True)
    (incoming / "stamp.txt").write_text(stamp + "\n")
    (incoming / "counts.tsv").write_text("".join(f"{t}\t{n}\n" for t, n in TABLES.items()))
    (incoming / "migrations.tsv").write_text("".join(f"{v}\t{n}\t{s}\n" for v, n, s in MIGRATIONS))
    (incoming / backup.ROLES).write_text("SELECT 'CREATE ROLE dsa_api NOLOGIN' WHERE NOT EXISTS (SELECT 1) \\gexec\n")
    (incoming / backup.DUMP).write_bytes(dump)
    if ok:
        (incoming / "dump.ok").write_text("ok\n")
    return incoming


class _Rows:
    def __init__(self, rows):
        self._rows = list(rows)

    def fetchall(self):
        return self._rows


class FakePg:
    """Answers the two queries restore-verify runs, nothing else (an unknown query fails the test)."""

    def __init__(self, migrations=MIGRATIONS, tables=TABLES):
        self.migrations, self.tables, self.queries = list(migrations), dict(tables), []

    def execute(self, query):
        self.queries.append(query)
        if query == backup.MIGRATIONS_SQL:
            return _Rows(self.migrations)
        if query == backup.COUNTS_SQL:
            return _Rows(self.tables.items())
        raise AssertionError(f"unexpected query {query!r}")

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


@pytest.fixture
def home(tmp_path):
    """A DS_AGENTS_HOME with a live CAS holding two blobs and an in-flight temporary file."""
    cas = tmp_path / "cas"
    shas = [put_blob(cas, b"one"), put_blob(cas, b"two" * 1000)]
    tmp = cas / "sha256" / shas[0][:2] / shas[0][2:4] / f"{shas[0]}.tmp-1234abcd"
    tmp.write_bytes(b"half")
    return tmp_path, cas, tmp_path / "backups", shas
