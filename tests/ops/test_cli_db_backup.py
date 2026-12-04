"""``dsa db backup-verify`` and ``dsa db restore-verify`` (M10-1): exit codes and output, on temp folders and a fake
PostgreSQL."""
from __future__ import annotations

import json
import shutil

import psycopg
import pytest

from ds_agents import cli
from tests.ops.support import FakePg, stage

PASSWORD = "s3cr3tpw"


def run(argv, capsys):
    code = cli.main(argv)
    captured = capsys.readouterr()
    return code, captured.out, captured.err


@pytest.fixture
def container(home, monkeypatch):
    root, _, _, _ = home
    monkeypatch.setenv("DS_AGENTS_HOME", str(root))
    monkeypatch.setenv("DSA_PATHS_VIEW", "container")
    return home


def test_backup_verify_seals_and_prints_a_summary(container, capsys):
    _, _, backups, _ = container
    stage(backups)
    code, out, err = run(["db", "backup-verify", "--keep", "14"], capsys)
    assert (code, err) == (0, "")
    assert out.splitlines()[0].startswith("sealed 20261130T101500Z: dump ")
    assert "3 tables, 2 migrations, 2 CAS blobs (2 new)" in out
    assert (backups / "pg" / "20261130T101500Z" / "manifest.json").is_file()


def test_backup_verify_without_a_staged_dump_exits_1(container, capsys):
    code, out, err = run(["db", "backup-verify", "--keep", "14"], capsys)
    assert code == 1 and out == "" and err.startswith("dsa db backup-verify: no staged dump")


@pytest.mark.parametrize("argv", [["db", "backup-verify"], ["db", "backup-verify", "--keep", "0"],
                                  ["db", "backup-verify", "--keep", "x"], ["db", "restore-verify", "a", "b"]])
def test_bad_arguments_exit_2(container, capsys, argv):
    assert run(argv, capsys)[0] == 2


def test_backup_verify_in_the_host_view_exits_2(home, monkeypatch, capsys):
    monkeypatch.setenv("DS_AGENTS_HOME", str(home[0]))
    monkeypatch.setenv("DSA_PATHS_VIEW", "host")
    code, _, err = run(["db", "backup-verify", "--keep", "14"], capsys)
    assert code == 2 and "container view" in err


def sealed_with_fake_pg(container, monkeypatch, capsys, pg):
    _, cas, backups, _ = container
    stage(backups)
    assert run(["db", "backup-verify", "--keep", "14"], capsys)[0] == 0
    shutil.rmtree(cas)                                                 # the drill's CAS volume starts empty
    cas.mkdir()
    seen = []
    monkeypatch.setattr(psycopg, "connect", lambda conninfo, **kw: seen.append(conninfo) or pg)
    monkeypatch.setenv("PGHOST", "drill-db")
    monkeypatch.setenv("PGPASSWORD", PASSWORD)
    return seen


def test_restore_verify_passes_and_prints_each_check(container, monkeypatch, capsys):
    seen = sealed_with_fake_pg(container, monkeypatch, capsys, FakePg())
    code, out, err = run(["db", "restore-verify"], capsys)
    assert (code, err) == (0, "")
    assert seen == [""]                                                # the libpq environment, as `dsa db migrate`
    assert out.splitlines() == [
        "backup 20261130T101500Z: dump sha256 ok",
        "database: 2 migrations and 3 table counts equal the manifest",
        "cas: 2 blobs copied, 0 already present, 2 files hash to their names",
        "restore-verify ok",
    ]
    assert PASSWORD not in out + err


def test_restore_verify_lists_the_problems_and_exits_1(container, monkeypatch, capsys):
    sealed_with_fake_pg(container, monkeypatch, capsys, FakePg(tables={"core.events": 1}))
    code, out, err = run(["db", "restore-verify", "20261130T101500Z"], capsys)
    assert code == 1 and "restore-verify ok" not in out
    assert "core.events" in err and err.rstrip().endswith("restore-verify failed: 3 problem(s)")


def test_restore_verify_without_a_database_exits_2(container, capsys):
    _, _, backups, _ = container
    stage(backups)
    run(["db", "backup-verify", "--keep", "14"], capsys)
    code, _, err = run(["db", "restore-verify"], capsys)
    assert code == 2 and "DSA_DB_ADMIN_URL" in err


def test_restore_verify_of_an_unknown_backup_exits_1(container, monkeypatch, capsys):
    monkeypatch.setenv("PGHOST", "drill-db")
    code, _, err = run(["db", "restore-verify", "20261101T000000Z"], capsys)
    assert code == 1 and "no sealed backup" in err


def test_a_manifest_missing_a_key_exits_1_without_a_traceback(container, monkeypatch, capsys):
    _, _, backups, _ = container
    sealed_with_fake_pg(container, monkeypatch, capsys, FakePg())
    path = backups / "pg" / "20261130T101500Z" / "manifest.json"
    manifest = json.loads(path.read_text("utf-8"))
    del manifest["tables"]
    path.write_text(json.dumps(manifest), "utf-8")
    code, out, err = run(["db", "restore-verify"], capsys)
    assert code == 1 and out == "" and err.startswith("dsa db restore-verify: ") and "manifest.json" in err


def test_a_non_utf8_staged_file_exits_1_without_a_traceback(container, capsys):
    _, _, backups, _ = container
    (stage(backups) / "counts.tsv").write_bytes(b"core.\xff\t1\n")
    code, out, err = run(["db", "backup-verify", "--keep", "14"], capsys)
    assert code == 1 and out == "" and err.startswith("dsa db backup-verify: ") and "not UTF-8" in err


def test_a_connection_failure_names_the_server_never_the_password(container, monkeypatch, capsys):
    sealed_with_fake_pg(container, monkeypatch, capsys, FakePg())

    def refuse(conninfo, **kw):
        raise psycopg.OperationalError("connection refused")

    monkeypatch.setattr(psycopg, "connect", refuse)
    code, _, err = run(["db", "restore-verify"], capsys)
    assert code == 1 and "cannot connect to" in err and "drill-db" in err and PASSWORD not in err
