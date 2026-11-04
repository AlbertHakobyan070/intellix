"""The migration files and their discovery (docs/contracts/M1.md §5.2, §5.3): hermetic, no server needed.

Migrations are append-only: the checksums of the five files committed with the contract are pinned here, so editing one
fails the build (a change is a new file, never an edit).
"""
import hashlib
from importlib import resources

import pytest

from ds_agents.db import migrate as runner
from ds_agents.db.migrate import Migration, MigrationFileError, discover

# version -> (name, sha256 of the file's bytes with CRLF replaced by LF), as committed with the M1 contract (0b55f1a, d36bc64)
PINNED = {
    1: ("core_tables", "d1e110bfe80a15b130a32d466fe3ba1cdcfa4014ba8fdc9fb835ac99b87ce1d1"),
    2: ("functions", "47e193ddb0992099a6fafcb1626f7640aba86ed89951c1967e19e703cb78a898"),
    3: ("triggers", "5b246db999e38892920ca6bc18a2393e186686fec6a433bf771e356a93a3fca2"),
    4: ("roles_grants", "8bdba0b8598f68fcb3f4177209a75ebbe71703e588035a935e0b151c29c30d30"),
    5: ("kinds_v1", "4e52c1c42152c38309eee06a76d1ec90c8e2dcd2c7100a5fd705b3e7bb6aeb6f"),
}


def test_the_files_committed_with_the_contract_keep_their_sha256():
    found = {m.version: m for m in discover()}
    assert {v: (found[v].name, found[v].sha256) for v in PINNED} == PINNED


def test_the_pinned_hash_is_the_sha256_of_the_file_with_lf_line_ends():
    folder = resources.files("ds_agents.db.migrations")
    for version, (name, sha) in PINNED.items():
        data = folder.joinpath(f"{version:04d}_{name}.sql").read_bytes()
        assert hashlib.sha256(data.replace(b"\r\n", b"\n")).hexdigest() == sha


def test_discover_is_ascending_unique_and_starts_with_the_frozen_files():
    versions = [m.version for m in discover()]
    assert versions == sorted(set(versions)) and versions[:5] == [1, 2, 3, 4, 5]
    assert all(m.sql.strip() and "\r" not in m.sql for m in discover())


def test_load_splits_the_version_from_the_name_and_hashes_the_lf_bytes():
    (m,) = runner._load([("0042_add_things.sql", b"SELECT 1;\n")])
    assert m == Migration(42, "add_things", hashlib.sha256(b"SELECT 1;\n").hexdigest(), "SELECT 1;\n")


def test_load_hashes_crlf_files_as_if_they_had_lf_line_ends():
    # core.autocrlf=true on the PC: the working tree has CRLF, the repository and CI have LF; both must give one checksum
    lf = b"CREATE TABLE core.t (x int);\nSELECT 1;\n"
    (a,) = runner._load([("0001_a.sql", lf)])
    (b,) = runner._load([("0001_a.sql", lf.replace(b"\n", b"\r\n"))])
    assert a == b and a.sha256 == hashlib.sha256(lf).hexdigest() and "\r" not in b.sql


def test_load_sorts_ascending_and_ignores_init():
    found = runner._load(
        [("0003_c.sql", b"SELECT 3;"), ("__init__.py", b""), ("0001_a.sql", b"SELECT 1;"), ("0002_b.sql", b"SELECT 2;")])
    assert [(m.version, m.name) for m in found] == [(1, "a"), (2, "b"), (3, "c")]


@pytest.mark.parametrize("name", [
    "1_x.sql", "001_x.sql", "00001_x.sql", "0001_X.sql", "0001-x.sql", "0001_x.txt", "0001_.sql", "0001x.sql", "0001_x.SQL",
    "README.md", ".gitkeep", "_0001_x.sql", "0001_x y.sql",
])
def test_load_rejects_a_file_name_that_is_not_a_migration(name):
    with pytest.raises(MigrationFileError) as err:
        runner._load([(name, b"SELECT 1;")])
    assert name in str(err.value)


def test_load_rejects_a_duplicate_version():
    with pytest.raises(MigrationFileError, match="0001"):
        runner._load([("0001_a.sql", b"SELECT 1;"), ("0001_b.sql", b"SELECT 2;")])


def test_load_rejects_a_byte_order_mark():
    with pytest.raises(MigrationFileError, match="BOM"):
        runner._load([("0001_a.sql", b"\xef\xbb\xbfSELECT 1;")])


def test_load_rejects_a_file_that_is_not_utf8():
    with pytest.raises(MigrationFileError, match="UTF-8"):
        runner._load([("0001_a.sql", "SELECT 'é';".encode("latin-1"))])


def test_discover_reads_the_package_folder_and_skips_init_and_directories(tmp_path, monkeypatch):
    (tmp_path / "__init__.py").write_text("")
    (tmp_path / "__pycache__").mkdir()
    (tmp_path / "0007_only.sql").write_text("SELECT 7;\r\n", encoding="utf-8", newline="")
    monkeypatch.setattr(runner, "files", lambda package: tmp_path)
    assert [(m.version, m.name, m.sql) for m in discover()] == [(7, "only", "SELECT 7;\n")]


def test_discover_fails_on_a_stray_file_in_the_folder(tmp_path, monkeypatch):
    (tmp_path / "notes.txt").write_text("not a migration")
    monkeypatch.setattr(runner, "files", lambda package: tmp_path)
    with pytest.raises(MigrationFileError, match=r"notes\.txt"):
        discover()
