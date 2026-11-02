"""dsa doctor: hermetic (subprocess and socket monkeypatched)."""
import json
import subprocess

from ds_agents import cli


def _docker(monkeypatch, ver=None, exc=None):
    def run(*a, **k):
        if exc:
            raise exc
        return subprocess.CompletedProcess(a, 0, json.dumps({"Server": {"Version": ver}}), "")

    monkeypatch.setattr(cli.subprocess, "run", run)


def _pg(monkeypatch, ok=True):
    seen: list = []

    def conn(addr, timeout):
        if not ok:
            raise ConnectionRefusedError
        seen.append(addr)
        return type("S", (), {"close": lambda s: None})()

    monkeypatch.setattr(cli.socket, "create_connection", conn)
    return seen


def test_docker_states(monkeypatch):
    _docker(monkeypatch, exc=FileNotFoundError())
    assert cli.run_checks(["docker"])[0].status == "fail"
    _docker(monkeypatch, "25.0.3")
    assert cli.run_checks(["docker"])[0].status == "warn"
    _docker(monkeypatch, "26.1.0")
    assert cli.run_checks(["docker"])[0].status == "ok"


def test_postgres_default_and_refused(monkeypatch):
    monkeypatch.delenv("DSA_DB_ADMIN_URL", raising=False)
    seen = _pg(monkeypatch)
    assert cli.run_checks(["postgres"])[0].status == "ok" and seen == [("127.0.0.1", 55432)]
    _pg(monkeypatch, ok=False)
    assert cli.run_checks(["postgres"])[0].status == "fail"


def test_only_filters_and_order(monkeypatch):
    _pg(monkeypatch)
    assert [c.name for c in cli.run_checks(["postgres", "python"])] == ["python", "postgres"]
    _docker(monkeypatch, "29.0.0")
    assert [c.name for c in cli.run_checks()] == list(cli.CHECK_NAMES)


def test_json_shape_and_exit_codes(monkeypatch, capsys):
    _pg(monkeypatch, ok=False)
    assert cli.main(["doctor", "--json", "--only", "postgres"]) == 1
    out = json.loads(capsys.readouterr().out)
    assert out[0].keys() == {"name", "status", "detail"} and out[0]["status"] == "fail"
    _pg(monkeypatch)
    assert cli.main(["doctor", "--only", "postgres"]) == 0
    assert cli.main(["doctor", "--only", "nope"]) == 2


def test_no_secret_leakage(monkeypatch, capsys):
    monkeypatch.setenv("DSA_DB_ADMIN_URL", "postgresql://dsa_admin:s3cr3tpw@127.0.0.1:55432/dsa")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-fake-secret-value")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-fake-secret-value")
    _pg(monkeypatch)
    _docker(monkeypatch, "29.0.0")
    cli.main(["doctor", "--json"])
    cli.main(["doctor"])
    out = capsys.readouterr().out
    assert "s3cr3tpw" not in out and "fake-secret" not in out
    _pg(monkeypatch, ok=False)
    assert "s3cr3tpw" not in cli.run_checks(["postgres"])[0].detail


def test_ci_ruff_paths_exist():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    line = next(x for x in (root / ".github/workflows/ci.yml").read_text().splitlines() if "ruff check" in x)
    paths = line.split("ruff check", 1)[1].split()
    assert paths and all((root / p).exists() for p in paths), paths


def test_password_with_url_delimiters_never_leaks(monkeypatch):
    # review #25: '4321/Xy' used to parse as host dsa_admin, port 4321; 'ab/cd' made u.port raise
    for pw in ("4321/Xy", "ab/cd", "a?b#c", "p@ss", "9999"):
        monkeypatch.setenv("DSA_DB_ADMIN_URL", f"postgresql://dsa_admin:{pw}@dbhost:5433/postgres")
        seen = _pg(monkeypatch)
        c = cli.run_checks(["postgres"])[0]
        assert c.status == "ok" and seen == [("dbhost", 5433)], pw
        assert pw not in c.detail and "dsa_admin" not in c.detail
        _pg(monkeypatch, ok=False)
        c = cli.run_checks(["postgres"])[0]
        assert c.detail.startswith("dbhost:5433") and pw not in c.detail


def test_malformed_url_prints_fixed_message(monkeypatch):
    _pg(monkeypatch)
    for url in ("postgresql://u:secret123@h:notaport/db", "u:secret123@h", "postgresql://u:secret123@h:99999999/db"):
        monkeypatch.setenv("DSA_DB_ADMIN_URL", url)
        c = cli.run_checks(["postgres"])[0]
        assert c.status == "fail" and "malformed" in c.detail and "secret123" not in c.detail, url
