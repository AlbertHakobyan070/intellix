"""M10-1 (docs/IMPLEMENTATION_PLAN.md; ADR-0019 C1 item 3): sealing a backup and verifying a restore, on temp folders and a fake
PostgreSQL. compose.yaml's side is tests/ops/test_compose_backup.py."""
from __future__ import annotations

import hashlib
import json
import os
import stat

import pytest

from ds_agents.ops import backup
from tests.ops.support import MIGRATIONS, TABLES, FakePg, put_blob, stage


def sealed(home, stamp="20261130T101500Z", keep=14):
    _, cas, backups, _ = home
    stage(backups, stamp)
    return backup.seal(backups, cas, keep=keep)


# --- seal ----------------------------------------------------------------------------------------------------------------------


def test_seal_writes_the_manifest_mirrors_the_cas_and_dates_the_folder(home):
    _, cas, backups, shas = home
    result = sealed(home)
    folder = backups / "pg" / "20261130T101500Z"
    assert result.folder == folder and not (backups / "pg" / backup.INCOMING).exists()
    manifest = json.loads((folder / backup.MANIFEST).read_text("utf-8"))
    dump = b"PGDMP fake dump"
    assert manifest == {
        "format": backup.FORMAT,
        "stamp": "20261130T101500Z",
        "dump": {"file": backup.DUMP, "sha256": hashlib.sha256(dump).hexdigest(), "bytes": len(dump)},
        "roles": backup.ROLES,
        "migrations": [list(m) for m in MIGRATIONS],
        "tables": TABLES,
        "cas": {shas[0]: 3, shas[1]: 3000},
    }
    for sha in shas:                                                   # the mirror keeps the CAS layout
        assert (backups / "cas" / "sha256" / sha[:2] / sha[2:4] / sha).read_bytes() == \
            (cas / "sha256" / sha[:2] / sha[2:4] / sha).read_bytes()
    assert not list((backups / "cas").rglob("*.tmp-*"))                # an in-flight CAS write is not a blob
    assert (result.blobs, result.new_blobs, result.pruned) == (2, 2, [])


def test_a_second_seal_copies_only_the_new_blobs(home):
    _, cas, backups, _ = home
    sealed(home, "20261130T101500Z")
    put_blob(cas, b"three")
    result = sealed(home, "20261201T101500Z")
    assert (result.blobs, result.new_blobs) == (3, 1)


def test_retention_keeps_the_newest_dated_folders_and_never_the_mirror(home):
    _, _, backups, _ = home
    for stamp in ("20261127T010000Z", "20261128T010000Z", "20261129T010000Z"):
        sealed(home, stamp)
    (backups / "pg" / "notes").mkdir()                                 # not a dated folder: never pruned
    result = sealed(home, "20261130T010000Z", keep=2)
    assert result.pruned == ["20261127T010000Z", "20261128T010000Z"]
    assert sorted(p.name for p in (backups / "pg").iterdir()) == ["20261129T010000Z", "20261130T010000Z", "notes"]
    assert len(list((backups / "cas").rglob("*"))) > 0


@pytest.mark.parametrize("missing", ["dump.ok", "stamp.txt", "counts.tsv", "migrations.tsv", backup.ROLES, backup.DUMP])
def test_seal_refuses_an_incomplete_dump(home, missing):
    _, cas, backups, _ = home
    (stage(backups) / missing).unlink()
    with pytest.raises(backup.BackupError, match=missing.replace(".", r"\.")):
        backup.seal(backups, cas, keep=14)
    assert not (backups / "pg" / "20261130T101500Z").exists()


def test_seal_refuses_a_backup_newer_than_the_database_clock(home):
    _, cas, backups, _ = home
    sealed(home, "20991231T000000Z")                                   # e.g. taken while the VM clock ran ahead
    stage(backups, "20261130T101500Z")
    with pytest.raises(backup.BackupError, match="newer than the database clock"):
        backup.seal(backups, cas, keep=1)
    assert sorted(p.name for p in (backups / "pg").iterdir()) == [backup.INCOMING, "20991231T000000Z"]


def test_seal_refuses_no_staged_dump_and_a_bad_stamp_and_a_taken_stamp(home):
    _, cas, backups, _ = home
    with pytest.raises(backup.BackupError, match="no staged dump"):
        backup.seal(backups, cas, keep=14)
    stage(backups, stamp="yesterday")
    with pytest.raises(backup.BackupError, match="stamp"):
        backup.seal(backups, cas, keep=14)
    (backups / "pg" / backup.INCOMING / "stamp.txt").write_text("20261130T101500Z\n")
    (backups / "pg" / "20261130T101500Z").mkdir()
    with pytest.raises(backup.BackupError, match="already exists"):
        backup.seal(backups, cas, keep=14)


def test_seal_refuses_a_live_blob_that_does_not_hash_to_its_name(home):
    _, cas, backups, shas = home
    blob = cas / "sha256" / shas[1][:2] / shas[1][2:4] / shas[1]
    blob.write_bytes(b"rotted")
    stage(backups)
    with pytest.raises(backup.BackupError, match=shas[1]):
        backup.seal(backups, cas, keep=14)
    assert not list((backups / "cas").rglob(f"{shas[1]}*"))           # nothing half-copied stays behind


def test_seal_refuses_a_stray_file_in_the_cas_and_a_missing_cas(home, tmp_path):
    _, cas, backups, _ = home
    (cas / "sha256" / "stray.txt").write_text("?")
    stage(backups)
    with pytest.raises(backup.BackupError, match="stray.txt"):
        backup.seal(backups, cas, keep=14)
    with pytest.raises(backup.BackupError, match="CAS root"):
        backup.seal(backups, tmp_path / "nowhere", keep=14)


def test_keep_must_be_positive(home):
    _, cas, backups, _ = home
    stage(backups)
    with pytest.raises(ValueError):
        backup.seal(backups, cas, keep=0)


@pytest.mark.parametrize("line", ["core.events\tmany\n", "core.events\n"])
def test_a_malformed_counts_line_is_an_error(home, line):
    _, cas, backups, _ = home
    (stage(backups) / "counts.tsv").write_text(line)
    with pytest.raises(backup.BackupError, match="counts.tsv"):
        backup.seal(backups, cas, keep=14)


def test_a_non_utf8_staged_file_is_an_error(home):
    _, cas, backups, _ = home
    (stage(backups) / "counts.tsv").write_bytes(b"core.\xff\t1\n")
    with pytest.raises(backup.BackupError, match=r"counts\.tsv is not UTF-8"):
        backup.seal(backups, cas, keep=14)


# --- resolve and the manifest ---------------------------------------------------------------------------------------------------


def test_latest_is_the_newest_dated_folder(home):
    _, _, backups, _ = home
    sealed(home, "20261129T010000Z")
    sealed(home, "20261130T010000Z")
    stage(backups, "20261201T010000Z")                                 # staged, not sealed: never "latest"
    assert backup.resolve(backups, "latest").name == "20261130T010000Z"
    assert backup.resolve(backups, "20261129T010000Z").name == "20261129T010000Z"
    for name in ("20261101T010000Z", "../x", backup.INCOMING):
        with pytest.raises(backup.BackupError):
            backup.resolve(backups, name)


def test_latest_without_any_backup_is_an_error(tmp_path):
    with pytest.raises(backup.BackupError, match="no sealed backup"):
        backup.resolve(tmp_path, "latest")


def test_load_manifest_refuses_a_changed_dump(home):
    folder = sealed(home).folder
    assert backup.load_manifest(folder)["stamp"] == "20261130T101500Z"
    (folder / backup.DUMP).write_bytes(b"PGDMP fake dumq")
    with pytest.raises(backup.BackupError, match="sha256"):
        backup.load_manifest(folder)


@pytest.mark.parametrize("damage", [lambda m: m.pop("tables"), lambda m: m.pop("cas"), lambda m: m.pop("dump"),
                                    lambda m: m.update(dump="x"), lambda m: m["dump"].pop("sha256")])
def test_load_manifest_refuses_a_manifest_missing_a_key(home, damage):
    folder = sealed(home).folder
    manifest = json.loads((folder / backup.MANIFEST).read_text("utf-8"))
    damage(manifest)
    (folder / backup.MANIFEST).write_text(json.dumps(manifest), "utf-8")
    with pytest.raises(backup.BackupError, match="manifest.json"):
        backup.load_manifest(folder)


# --- restore-verify -------------------------------------------------------------------------------------------------------------


def test_restore_verify_copies_the_cas_and_finds_nothing_wrong(home, tmp_path):
    _, _, backups, shas = home
    sealed(home)
    target = tmp_path / "drill-cas"
    target.mkdir()
    pg = FakePg()
    result = backup.restore_verify(backups, "latest", target, pg)
    assert result.problems == []
    assert (result.stamp, result.migrations, result.tables, result.copied, result.present, result.verified) == (
        "20261130T101500Z", 2, 3, 2, 0, 2)
    assert pg.queries == [backup.MIGRATIONS_SQL, backup.COUNTS_SQL]
    blob = target / "sha256" / shas[0][:2] / shas[0][2:4] / shas[0]
    assert blob.read_bytes() == b"one"
    if os.name == "posix":
        assert not blob.stat().st_mode & (stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH)    # the CAS contract: read-only
    again = backup.restore_verify(backups, "latest", target, FakePg())  # a second run copies nothing
    assert (again.copied, again.present, again.problems) == (0, 2, [])


def test_restore_verify_names_every_database_difference(home, tmp_path):
    _, _, backups, _ = home
    sealed(home)
    target = tmp_path / "drill-cas"
    target.mkdir()
    pg = FakePg(migrations=MIGRATIONS[:1], tables={"core.events": 11, "core.runs": 3, "core.extra": 0})
    problems = backup.restore_verify(backups, "latest", target, pg).problems
    assert any("migrations" in p for p in problems)
    assert any("core.events" in p and "12" in p and "11" in p for p in problems)
    assert any("core.schema_migrations" in p and "missing" in p for p in problems)
    assert any("core.extra" in p and "not in the manifest" in p for p in problems)


def test_restore_verify_names_a_missing_or_rotted_mirror_blob_and_a_bad_target_file(home, tmp_path):
    _, _, backups, shas = home
    sealed(home)
    (backups / "cas" / "sha256" / shas[0][:2] / shas[0][2:4] / shas[0]).unlink()
    (backups / "cas" / "sha256" / shas[1][:2] / shas[1][2:4] / shas[1]).write_bytes(b"rotted")
    target = tmp_path / "drill-cas"
    wrong = put_blob(target, b"other")
    (target / "sha256" / wrong[:2] / wrong[2:4] / wrong).write_bytes(b"changed")
    problems = backup.restore_verify(backups, "latest", target, FakePg()).problems
    assert any(shas[0] in p and "missing from the mirror" in p for p in problems)
    assert any(shas[1] in p and "does not hash" in p for p in problems)
    assert any(wrong in p and "does not hash" in p for p in problems)


def test_verify_cas_checks_names_sizes_and_strays(tmp_path):
    root = tmp_path / "cas"
    sha = put_blob(root, b"abc")
    (root / "sha256" / "zz").mkdir()
    (root / "sha256" / "zz" / "junk").write_bytes(b"")
    verified, problems = backup.verify_cas(root, {sha: 3, "f" * 64: 1})
    assert verified == 1
    assert any("junk" in p for p in problems) and any("f" * 64 in p and "missing" in p for p in problems)
    _, problems = backup.verify_cas(root, {sha: 4})
    assert any(sha in p and "bytes" in p for p in problems)


def test_the_shared_sql_counts_every_user_table_and_reads_the_migrations_table():
    assert "pg_tables" in backup.COUNTS_SQL and "NOT IN ('pg_catalog', 'information_schema')" in backup.COUNTS_SQL
    assert "$" not in backup.COUNTS_SQL + backup.MIGRATIONS_SQL      # compose would interpolate it
    assert backup.MIGRATIONS_SQL == "SELECT version, name, sha256 FROM core.schema_migrations ORDER BY version"
