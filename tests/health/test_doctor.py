"""`dsa doctor` (docs/contracts/M2a.md §10.6): hermetic. The Docker CLI, the TCP probe, the database, `.wslconfig` and the HTTP
probes are replaced; nothing leaves the process. M0's cases (tests/test_cli_doctor.py, handed over to M2-6) are kept as
scenarios, with the outcomes §10.6 gives them: without a conninfo the postgres check warns, `ok` needs a login, and a failed
login's detail is `describe()`."""
import json
import os
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg
import pytest

from ds_agents import cli
from ds_agents.db.migrate import discover
from ds_agents.engines import registry
from ds_agents.health import doctor
from ds_agents.health.doctor import CHECK_NAMES, PG_VOLUME, run_checks
from ds_agents.payloads import ProbeResult
from tests.conftest import TEST_CONFIG

ROOT = Path(__file__).resolve().parents[2]
AT = "2026-11-05T09:00:00+00:00"
OK = ProbeResult(ok=True, ms=12, at=AT)


def fail_probe(detail: str) -> ProbeResult:
    return ProbeResult(ok=False, ms=3, detail=detail, at=AT)


def one(name: str) -> doctor.DoctorCheck:
    (check,) = run_checks([name])
    return check


# --- the outside world ---------------------------------------------------------------------------------------------------

def docker_outputs(monkeypatch, **out):
    """``docker <first arg>`` answers ``out[first arg]``; an Exception value is raised as unreachable."""
    def run(*args, timeout=15):
        value = out[args[0]]
        if isinstance(value, Exception):
            raise doctor._DockerUnreachable(str(value))
        return value
    monkeypatch.setattr(doctor, "_docker", run)


def tcp(monkeypatch, ok=True):
    seen: list = []

    def conn(addr, timeout):
        if not ok:
            raise ConnectionRefusedError
        seen.append(addr)
        return type("S", (), {"close": lambda s: None})()

    monkeypatch.setattr(doctor.socket, "create_connection", conn)
    return seen


def login(monkeypatch, result=("dsa_admin", "17.11")):
    def fake(conninfo):
        if isinstance(result, Exception):
            raise result
        return result
    monkeypatch.setattr(doctor, "_login", fake)


def engines(monkeypatch, tmp_path, config=None):
    path = tmp_path / "engines.json"
    path.write_text(json.dumps(config or TEST_CONFIG), encoding="utf-8")
    cfg = registry.load_config_sync([path, tmp_path / "missing.local.json"])
    monkeypatch.setattr(doctor, "_engines_config", lambda: cfg)
    return cfg


def probes(monkeypatch, *, noetrix=OK, argus=OK, providers=None):
    monkeypatch.setattr(doctor, "probe_noetrix", lambda prov: noetrix)
    monkeypatch.setattr(doctor, "probe_argus", lambda base: argus)
    monkeypatch.setattr(doctor, "probe_provider", lambda prov: (providers or {}).get(prov.name, OK))


@pytest.fixture
def world(monkeypatch, tmp_path):
    """Everything answers: Docker 29 with 8 GiB and the project's volume, the database (logged in, migrated, same clock),
    Noetrix, ARGUS and the providers. A test changes the one part it is about."""
    monkeypatch.setenv("P1_KEY", "sk-test-p1-secret")
    monkeypatch.setenv("DSA_DB_ADMIN_URL", "postgresql://dsa_admin:s3cr3tpw@127.0.0.1:55432/dsa")
    docker_outputs(monkeypatch, version=json.dumps({"Server": {"Version": "29.0.0"}}),
                   info=json.dumps({"MemTotal": 8 * 2**30}), volume=f"{PG_VOLUME}\ndsagents_workspace\nother_x\n")
    tcp(monkeypatch)
    login(monkeypatch)
    monkeypatch.setattr(doctor, "_recorded", lambda conninfo: {m.version: (m.name, m.sha256) for m in discover()})
    monkeypatch.setattr(doctor, "_db_clock", lambda conninfo: datetime.now(UTC))
    monkeypatch.setattr(doctor, "_is_windows", lambda: False)
    monkeypatch.setattr(doctor, "_wslconfig_path", lambda: tmp_path / ".wslconfig")
    for name in ("docker_desktop", "wsl", "host_snapshot"):     # M4a §8's host checks have their own tests (test_host_doctor.py)
        monkeypatch.setitem(doctor._CHECKS, name, lambda name=name: doctor.DoctorCheck(name, "ok", "stubbed"))
    engines(monkeypatch, tmp_path)
    probes(monkeypatch)
    return tmp_path


# --- M0's checks and its cases -------------------------------------------------------------------------------------------

def _docker_cli(monkeypatch, ver=None, exc=None, code=0):
    def run(*a, **k):
        if exc:
            raise exc
        return subprocess.CompletedProcess(a, code, json.dumps({"Server": {"Version": ver}}), "")

    monkeypatch.setattr(doctor.subprocess, "run", run)


def test_docker_states(monkeypatch):
    _docker_cli(monkeypatch, exc=FileNotFoundError())
    assert (one("docker").status, one("docker").detail) == ("fail", "docker CLI unavailable (FileNotFoundError)")
    _docker_cli(monkeypatch, code=1)
    assert one("docker").detail == "docker daemon not reachable"
    _docker_cli(monkeypatch, None)
    assert one("docker").status == "fail"
    _docker_cli(monkeypatch, "25.0.3")
    assert one("docker").status == "warn"
    _docker_cli(monkeypatch, "26.1.0")
    assert one("docker").status == "ok"


def test_postgres_default_and_refused(monkeypatch):
    seen = tcp(monkeypatch)
    c = one("postgres")
    assert (c.status, seen) == ("warn", [("127.0.0.1", 55432)])            # M0: ok; §10.6: no conninfo is a warning
    assert c.detail == "127.0.0.1:55432 accepts connections; no conninfo configured (set DSA_DB_ADMIN_URL or PGHOST)"
    tcp(monkeypatch, ok=False)
    assert (one("postgres").status, one("postgres").detail) == ("fail", "127.0.0.1:55432 unreachable (ConnectionRefusedError)")


def test_postgres_logs_in(monkeypatch):
    monkeypatch.setenv("DSA_DB_ADMIN_URL", "postgresql://dsa_admin:s3cr3tpw@127.0.0.1:55432/dsa")
    tcp(monkeypatch)
    login(monkeypatch)
    assert (one("postgres").status, one("postgres").detail) == (
        "ok", "dsa_admin@127.0.0.1:55432/dsa: logged in as dsa_admin, PostgreSQL 17.11")
    login(monkeypatch, psycopg.errors.InvalidPassword("password authentication failed for user dsa_admin"))
    c = one("postgres")
    assert c.status == "fail" and c.detail == "dsa_admin@127.0.0.1:55432/dsa: login failed (InvalidPassword, SQLSTATE 28P01)"


def test_postgres_from_the_libpq_environment(monkeypatch):
    monkeypatch.setenv("PGHOST", "dbhost")
    monkeypatch.setenv("PGPORT", "6543")
    seen = tcp(monkeypatch)
    login(monkeypatch)
    c = one("postgres")
    assert seen == [("dbhost", 6543)] and c.status == "ok" and c.detail.startswith("?@dbhost:6543/?")
    monkeypatch.setenv("PGPORT", "nope")
    assert (one("postgres").status, one("postgres").detail) == ("fail", "PGPORT is not a port number")


def test_only_filters_and_order(world):
    assert [c.name for c in run_checks(["postgres", "python"])] == ["python", "postgres"]
    assert [c.name for c in run_checks()] == list(CHECK_NAMES)
    with pytest.raises(ValueError, match="nope"):
        run_checks(["nope"])


def test_every_check_ok_in_a_healthy_world(world):
    statuses = {c.name: c.status for c in run_checks()}
    assert statuses.pop("home") in ("ok", "warn")
    assert statuses.pop("python") in ("ok", "fail")
    assert statuses.pop("providers") == "skip"          # TEST_CONFIG's providers list no models: nothing to probe
    assert set(statuses.values()) == {"ok"}, statuses


def test_json_shape_and_exit_codes(monkeypatch, capsys):
    tcp(monkeypatch, ok=False)
    assert cli.main(["doctor", "--json", "--only", "postgres"]) == 1
    out = json.loads(capsys.readouterr().out)
    assert out[0].keys() == {"name", "status", "detail"} and out[0]["status"] == "fail"
    tcp(monkeypatch)
    assert cli.main(["doctor", "--only", "postgres"]) == 0                  # a warning is not a failure
    assert capsys.readouterr().out.startswith("postgres       warn  ")
    assert cli.main(["doctor", "--only", "nope"]) == 2


def test_no_secret_leakage(world, monkeypatch, capsys):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-fake-secret-value")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-fake-secret-value")
    cli.main(["doctor", "--json"])
    cli.main(["doctor"])
    login(monkeypatch, psycopg.errors.InvalidPassword("password authentication failed"))
    cli.main(["doctor"])
    tcp(monkeypatch, ok=False)
    cli.main(["doctor", "--json"])
    out = capsys.readouterr().out
    assert "s3cr3tpw" not in out and "fake-secret" not in out and "sk-test-p1-secret" not in out


def test_ci_ruff_paths_exist():
    line = next(x for x in (ROOT / ".github/workflows/ci.yml").read_text().splitlines() if "ruff check" in x)
    paths = line.split("ruff check", 1)[1].split()
    assert paths and all((ROOT / p).exists() for p in paths), paths


def test_password_with_url_delimiters_never_leaks(monkeypatch):
    # M0 review #25: '4321/Xy' used to parse as host dsa_admin, port 4321; 'ab/cd' made u.port raise. The TCP target is still
    # dbhost:5433. libpq would read a raw '/' or '@' in the password as host and port, so describe() refuses those
    # (M1 §5.1) and the doctor never logs in with them; the others log in, and a refused one names describe().
    for pw, valid in (("4321/Xy", False), ("ab/cd", False), ("a?b#c", True), ("p@ss", False), ("9999", True)):
        monkeypatch.setenv("DSA_DB_ADMIN_URL", f"postgresql://dsa_admin:{pw}@dbhost:5433/postgres")
        seen = tcp(monkeypatch)
        login(monkeypatch)
        c = one("postgres")
        assert seen == [("dbhost", 5433)] and pw not in c.detail, pw
        if valid:
            assert c.status == "ok" and c.detail.startswith("dsa_admin@dbhost:5433/postgres: logged in"), pw
        else:
            assert c.status == "fail" and c.detail.startswith("<invalid conninfo>"), pw
        login(monkeypatch, psycopg.OperationalError("connection failed"))
        c = one("postgres")
        assert c.status == "fail" and pw not in c.detail, pw
        tcp(monkeypatch, ok=False)
        c = one("postgres")
        assert c.detail.startswith("dbhost:5433") and pw not in c.detail, pw


def test_malformed_url_prints_fixed_message(monkeypatch):
    tcp(monkeypatch)
    for url in ("postgresql://u:secret123@h:notaport/db", "u:secret123@h", "postgresql://u:secret123@h:99999999/db"):
        monkeypatch.setenv("DSA_DB_ADMIN_URL", url)
        c = one("postgres")
        assert c.status == "fail" and "malformed" in c.detail and "secret123" not in c.detail, url


# --- §10.6's new checks --------------------------------------------------------------------------------------------------

def test_schema(world, monkeypatch):
    files = discover()
    assert one("schema").status == "ok" and f"the latest {files[-1].version:04d}" in one("schema").detail
    recorded = {m.version: (m.name, m.sha256) for m in files[:-1]}
    monkeypatch.setattr(doctor, "_recorded", lambda conninfo: recorded)
    c = one("schema")
    assert c.status == "fail" and f"not applied: {files[-1].version:04d}_{files[-1].name}" in c.detail
    recorded = {m.version: (m.name, "0" * 64 if m is files[0] else m.sha256) for m in files} | {9999: ("ghost", "f" * 64)}
    c = one("schema")
    assert c.status == "fail" and f"{files[0].version:04d}_{files[0].name}" in c.detail and "9999_ghost" in c.detail


def test_schema_errors_and_no_conninfo(world, monkeypatch):
    def missing(conninfo):
        raise psycopg.errors.UndefinedTable("relation core.schema_migrations does not exist")

    monkeypatch.setattr(doctor, "_recorded", missing)
    assert one("schema").detail.endswith("core.schema_migrations is missing (run dsa db migrate)")

    def down(conninfo):
        raise psycopg.OperationalError("connection refused")

    monkeypatch.setattr(doctor, "_recorded", down)
    c = one("schema")
    assert c.status == "fail" and c.detail == ("dsa_admin@127.0.0.1:55432/dsa: cannot read core.schema_migrations "
                                               "(OperationalError, SQLSTATE none)")
    monkeypatch.delenv("DSA_DB_ADMIN_URL")
    assert (one("schema").status, one("clock").status) == ("skip", "skip")
    monkeypatch.setenv("DSA_DB_ADMIN_URL", "postgresql://u:a/b@h:5432/db")
    assert (one("schema").status, one("clock").status) == ("fail", "fail")


@pytest.mark.parametrize(("offset", "status"), [(0, "ok"), (1.5, "ok"), (-30, "warn"), (59, "warn"), (120, "fail")])
def test_clock(world, monkeypatch, offset, status):
    monkeypatch.setattr(doctor, "_db_clock", lambda conninfo: datetime.now(UTC) + timedelta(seconds=offset))
    assert one("clock").status == status


def test_wsl_memory(world, monkeypatch):
    assert (one("wsl_memory").status, one("wsl_memory").detail) == ("ok", "8.0 GiB")
    monkeypatch.setattr(doctor, "_is_windows", lambda: True)
    c = one("wsl_memory")
    assert c.status == "warn" and "sets no memory= under [wsl2]" in c.detail and c.detail.startswith("8.0 GiB")
    cfg = world / ".wslconfig"
    cfg.write_text("[boot]\nmemory=4GB\n[wsl2]\nprocessors=4\n", encoding="utf-8")
    assert one("wsl_memory").status == "warn"
    cfg.write_text("\ufeff[WSL2]\n# a comment\nMemory = 12GB  # the cap\n", encoding="utf-8")
    assert (one("wsl_memory").status, one("wsl_memory").detail) == ("ok", "8.0 GiB (.wslconfig memory=12GB)")
    docker_outputs(monkeypatch, info=RuntimeError("docker daemon not reachable"))
    assert (one("wsl_memory").status, one("wsl_memory").detail) == ("fail", "docker daemon not reachable")
    docker_outputs(monkeypatch, info=json.dumps({"MemTotal": 0, "ServerErrors": ["Cannot connect"]}))
    assert one("wsl_memory").status == "fail"


def test_volumes(world, monkeypatch):
    assert (one("volumes").status, one("volumes").detail) == ("ok", f"{PG_VOLUME}, dsagents_workspace")
    docker_outputs(monkeypatch, volume="dsagents_workspace\n")
    assert (one("volumes").status, one("volumes").detail) == (
        "fail", f"{PG_VOLUME} is missing (the project's volumes: dsagents_workspace)")
    docker_outputs(monkeypatch, volume="")
    assert one("volumes").detail.endswith("(the project's volumes: none)")
    docker_outputs(monkeypatch, volume=RuntimeError("docker CLI unavailable (FileNotFoundError)"))
    assert (one("volumes").status, one("volumes").detail) == ("skip", "docker CLI unavailable (FileNotFoundError)")


def test_noetrix(world, monkeypatch, tmp_path):
    assert (one("noetrix").status, one("noetrix").detail) == ("ok", "nx: 12 ms")
    probes(monkeypatch, noetrix=fail_probe("cannot connect"))
    assert (one("noetrix").status, one("noetrix").detail) == ("warn", "nx: cannot connect (grounding degrades with a banner)")
    no_grounding = json.loads(json.dumps(TEST_CONFIG))
    del no_grounding["profiles"]["test"]["roles"]["knowledge.synthesize"]
    engines(monkeypatch, tmp_path, no_grounding)
    assert (one("noetrix").status, one("noetrix").detail) == ("skip", "no Noetrix provider in profile test")


def test_the_engines_config_does_not_load(world, monkeypatch):
    def broken():
        raise registry.EngineConfigError("engines file is not valid JSON")

    monkeypatch.setattr(doctor, "_engines_config", broken)
    statuses = {c.name: (c.status, c.detail) for c in run_checks(["engines", "noetrix", "providers"])}
    assert statuses["engines"] == ("fail", "engines file is not valid JSON")
    assert statuses["noetrix"] == statuses["providers"] == ("skip", "the engines config does not load (see engines)")


def test_argus(world, monkeypatch):
    monkeypatch.setenv("ARGUS_API_URL", "http://argus.invalid:8787")
    assert (one("argus").status, one("argus").detail) == ("ok", "http://argus.invalid:8787: 12 ms")
    probes(monkeypatch, argus=fail_probe("HTTP 503"))
    assert (one("argus").status, one("argus").detail) == ("warn", "http://argus.invalid:8787: HTTP 503 (ARGUS degrades, D15)")


def _listing_config():
    config = json.loads(json.dumps(TEST_CONFIG))
    config["providers"]["p1"].update(models_endpoint=True, known_models=[])
    config["providers"]["p2"].update(models_endpoint=True, known_models=[])
    return config


def test_providers(world, monkeypatch, tmp_path):
    engines(monkeypatch, tmp_path, _listing_config())
    assert (one("providers").status, one("providers").detail) == ("ok", "p1: 12 ms; p2: 12 ms")
    probes(monkeypatch, providers={"p2": fail_probe("key rejected (HTTP 401)")})
    assert (one("providers").status, one("providers").detail) == ("warn", "p1: 12 ms; p2: key rejected (HTTP 401)")
    probes(monkeypatch, providers={"p1": fail_probe("HTTP 500"), "p2": fail_probe("timed out after 5 s")})
    assert one("providers").status == "fail"
    monkeypatch.delenv("P1_KEY")                      # a provider whose key is missing is not probed (engines reports it)
    probes(monkeypatch)
    assert one("providers").detail == "p2: 12 ms"


def test_secrets(monkeypatch):
    for name in [n for n in os.environ if doctor.SECRET_NAME.search(n)]:
        monkeypatch.delenv(name)
    monkeypatch.setenv("PWD", "C:/")
    monkeypatch.setenv("OLDPWD", "/")
    monkeypatch.setenv("EMPTY_TOKEN", "")
    monkeypatch.setenv("LONG_API_KEY", "a-long-enough-value")
    assert (one("secrets").status, one("secrets").detail) == ("ok", "no secret shorter than 8 characters")
    monkeypatch.setenv("SHORT_TOKEN", "abc1234")
    monkeypatch.setenv("DB_PASSWORD", "pw")
    c = one("secrets")
    assert c.status == "fail" and c.detail.endswith("cannot redact them: DB_PASSWORD, SHORT_TOKEN")
    assert "abc1234" not in c.detail and "pw" not in c.detail


def test_wsl_memory_gives_docker_info_60_s_and_docker_version_stays_at_15(monkeypatch):
    timeouts = []

    def run(argv, **k):
        timeouts.append((argv[1], k["timeout"]))
        return subprocess.CompletedProcess(argv, 0, json.dumps({"MemTotal": 2**33, "Server": {"Version": "26.1.0"}}), "")

    monkeypatch.setattr(doctor.subprocess, "run", run)
    assert doctor._wsl_memory().status in ("ok", "warn")
    doctor._docker_check()
    assert timeouts == [("info", 60), ("version", 15)]


def test_the_wsl_check_gives_docker_info_60_s(monkeypatch):
    monkeypatch.setenv("DSA_WSL_VERIFIED", "3.0.3.0")
    monkeypatch.setattr(doctor, "_wsl_output", lambda: b"WSL version: 3.0.3.0\r\nKernel version: 6.18.54.1-1\r\n")
    seen = []
    monkeypatch.setattr(doctor, "_docker", lambda *a, **k: seen.append((a[0], k.get("timeout", 15))) or "6.18.54.1-microsoft")
    assert doctor._wsl().status == "ok"
    assert seen == [("info", 60)]
