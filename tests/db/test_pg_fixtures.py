"""The PostgreSQL fixtures of tests/conftest.py (docs/contracts/M1.md §3.2, §3.3, M1-D19) and the code behind them
(tests/db/pg_support.py). Hermetic parts use a fake `docker`; the rest runs on the throwaway server the fixtures resolve."""
import json
import os
import re
import subprocess
import sys
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from tests import conftest
from tests.db import pg_support
from tests.db.pg_support import CONTAINER, IMAGE

ROOT = Path(__file__).resolve().parents[2]
PROBES = Path(__file__).with_name("probe_pg_fixtures.py")
PASSWORD = "fake-container-pw"


# --- the env cleanup, the `pg` marker and the async hook, in a nested pytest session --------------------------------------


def nested_pytest(*args: str) -> subprocess.CompletedProcess:
    live = {"DSA_TEST_KEEP": "1", "PGPASSWORD": "live-secret", "PGHOST": "live-host.invalid", "PGUSER": "live",
            "PGDATABASE": "dsa", "PGPASSFILE": "nowhere", "DSA_DB_ADMIN_URL": "postgresql://live:live-secret@live-host.invalid:55432/dsa",
            "DSA_DB_URL": "postgresql://live:live-secret@live-host.invalid:55432/dsa", "DSA_PG_PORT": "1",
            "DSA_PG_ADMIN_PASSWORD": "live-secret"}
    return subprocess.run([sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-q", "--no-header", *args], cwd=ROOT,
                          env={**os.environ, **live}, capture_output=True, text=True, timeout=600, check=False)


@pytest.mark.pg          # the nested session uses the throwaway server although this test asks for no fixture
def test_every_test_runs_without_the_live_database_variables_and_with_working_pg_fixtures():
    """DSA_DB_*, DSA_PG_* and PG* are deleted for every test (also while the session fixtures connect: a PGPASSWORD in the
    shell must not beat the passfile), the pg fixtures work, pg_conn is an async connection closed at teardown (on Windows
    that needs the selector loop of the §3.2 hook)."""
    done = nested_pytest(str(PROBES))
    assert done.returncode == 0, (done.stdout + done.stderr)[-3000:]
    assert "4 passed" in done.stdout
    assert "live-secret" not in done.stdout + done.stderr


def test_the_documented_deselection_command_skips_the_pg_tests():
    """-m "not live and not pg" (a command-line -m replaces the addopts -m 'not live') leaves only the test that needs no server:
    the conftest marker is added before the mark plugin deselects."""
    done = nested_pytest("-m", "not live and not pg", str(PROBES))
    assert done.returncode == 0, (done.stdout + done.stderr)[-3000:]
    assert "1 passed, 3 deselected" in done.stdout


def test_the_collection_hook_marks_what_requests_a_pg_fixture_directly_or_through_another_fixture():
    marked: list[str] = []

    def item(name: str, *fixtures: str) -> SimpleNamespace:
        return SimpleNamespace(fixturenames=fixtures, add_marker=lambda mark, name=name: marked.append(f"{name}:{mark.name}"))

    items = [item("plain", "tmp_path"), item("server", "pg_server"), item("template", "x", "pg_template"),
             item("empty", "pg_empty_dsn"), item("clone", "pg_dsn", "tmp_path"), item("conn", "pg_dsn", "pg_conn")]
    conftest.pytest_collection_modifyitems(None, items)
    assert marked == ["server:pg", "template:pg", "empty:pg", "clone:pg", "conn:pg"]


@pytest.mark.skipif(sys.platform != "win32", reason="the hook exists only on win32 (it must not on Linux, where it would raise)")
def test_the_selector_loop_hook_exists_on_windows():
    import asyncio

    assert conftest.pytest_asyncio_loop_factories(None, None) == {"selector": asyncio.SelectorEventLoop}


@pytest.mark.skipif(sys.platform == "win32", reason="on Linux the hook must not exist: pytest-asyncio raises UsageError on None")
def test_the_selector_loop_hook_does_not_exist_off_windows():
    assert not hasattr(conftest, "pytest_asyncio_loop_factories")


def test_pg_support_selects_the_same_variables_as_the_autouse_fixture():
    names = {"DSA_DB_ADMIN_URL", "DSA_DB_URL", "DSA_PG_PORT", "PGHOST", "PGPASSWORD", "PGPASSFILE", "PGSSLMODE"}
    keep = {"DSA_TEST_PG_URL", "DSA_PG", "DSA_DBX", "XPGHOST", "DS_AGENTS_HOME", "PATH"}
    with pytest.MonkeyPatch.context() as mp:
        for name in names | keep:
            mp.setenv(name, "x")
        assert names <= set(pg_support.live_db_env()) and not keep & set(pg_support.live_db_env())
        with pg_support.clean_env():
            assert pg_support.live_db_env() == [] and all(os.environ[name] == "x" for name in keep)
        assert names <= set(pg_support.live_db_env())                            # restored when the block ends


# --- passfile and the server conninfo ------------------------------------------------------------------------------------


def test_the_passfile_is_host_port_any_database_user_password_with_colons_and_backslashes_escaped(tmp_path):
    path = pg_support.write_passfile(tmp_path, "127.0.0.1", "5432", "postgres", r"p:w\d")
    assert path.read_text(encoding="utf-8") == "127.0.0.1:5432:*:postgres:p\\:w\\\\d\n"


@pytest.mark.skipif(sys.platform == "win32", reason="libpq checks the mode of the passfile on POSIX only")
def test_the_passfile_is_private_to_its_owner(tmp_path):
    assert (pg_support.write_passfile(tmp_path, "h", "1", "u", "p").stat().st_mode & 0o777) == 0o600


def test_a_url_with_a_password_becomes_a_conninfo_with_a_passfile(tmp_path):
    conninfo = pg_support.server_from_url("postgresql://svc:p%3Aw%40x@db.example:5555/admin", tmp_path)
    params = conninfo_to_dict(conninfo)
    assert "password" not in params and "p:w@x" not in conninfo and "p%3Aw" not in conninfo
    assert (params["host"], params["port"], params["user"], params["dbname"], params["connect_timeout"]) == (
        "db.example", "5555", "svc", "admin", "10")
    assert Path(params["passfile"]).read_text(encoding="utf-8") == "db.example:5555:*:svc:p\\:w@x\n"


def test_a_url_without_a_password_needs_no_passfile(tmp_path):
    params = conninfo_to_dict(pg_support.server_from_url("postgresql://postgres@localhost:5432/postgres", tmp_path))
    assert "passfile" not in params and "password" not in params and params["user"] == "postgres"
    assert list(tmp_path.iterdir()) == []


def test_a_malformed_url_fails_without_echoing_it(tmp_path):
    with pytest.raises(pytest.fail.Exception) as err:
        pg_support.server_from_url("postgresql://u:s3cr3tpw@[::1/db", tmp_path)
    assert "DSA_TEST_PG_URL" in str(err.value) and "s3cr3tpw" not in str(err.value)


@pytest.mark.parametrize("password", ["4321/Xy", "ab/cd", "p@ss", "S3cr/et"])      # the doctor's review #25 passwords, unescaped
def test_a_password_that_libpq_would_split_into_host_port_and_dbname_fails_instead_of_leaking(tmp_path, password):
    # libpq ends the userinfo at the first '/' or '@': the pieces would go into the conninfo (which pytest prints in
    # tracebacks) and no passfile would be written
    with pytest.raises(pytest.fail.Exception) as err:
        pg_support.server_from_url(f"postgresql://svc:{password}@db.example:5555/admin", tmp_path)
    message = str(err.value)
    assert err.value.pytrace is False and "DSA_TEST_PG_URL" in message and "percent-encode" in message
    assert password not in message and "db.example" not in message and "svc" not in message
    assert list(tmp_path.iterdir()) == []


# --- the container, with a fake docker ----------------------------------------------------------------------------------------


class FakeDocker:
    """`docker inspect|start|run|port` for a container named dsa-test-pg, as far as pg_support uses them."""

    def __init__(self, *, exists=True, running=True, port=45373, daemon_up=True, race=False, publishes_port=True):
        self.exists, self.running, self.port, self.daemon_up, self.race = exists, running, port, daemon_up, race
        self.publishes_port, self.password = publishes_port, PASSWORD
        self.calls: list[tuple[str, ...]] = []
        self.envs: list[dict[str, str] | None] = []

    def __call__(self, *args, env=None, timeout=120):
        self.calls.append(args)
        self.envs.append(env)
        done = subprocess.CompletedProcess
        if not self.daemon_up:
            return done(args, 1, "", "error during connect: the docker daemon is not running")
        verb = args[0]
        if verb == "inspect":
            if not self.exists:
                return done(args, 1, "[]", f"Error: No such container: {CONTAINER}")
            body = [{"State": {"Running": self.running}, "Config": {"Env": ["PATH=/bin", f"POSTGRES_PASSWORD={self.password}"]}}]
            return done(args, 0, json.dumps(body), "")
        if verb == "start":
            self.running = True
            return done(args, 0, CONTAINER, "")
        if verb == "run":
            if self.race:                                    # another session created it between our inspect and our run
                self.exists = self.running = True
                self.password = "the-other-sessions-pw"
                return done(args, 125, "", f'docker: Error response from daemon: Conflict. The container name "/{CONTAINER}" is '
                                           "already in use by container abc. You have to remove (or rename) that container.")
            self.exists = self.running = True
            self.password = env["POSTGRES_PASSWORD"]
            return done(args, 0, "abc123", "")
        if verb == "port":
            if not self.publishes_port:
                return done(args, 1, "", f"Error: No public port '5432/tcp' published for {CONTAINER}")
            return done(args, 0, f"127.0.0.1:{self.port}\n[::1]:{self.port}\n", "")
        raise AssertionError(f"unexpected docker call {args}")


def resolve(monkeypatch, tmp_path, fake):
    monkeypatch.setattr(pg_support, "_docker", fake)
    said: list[str] = []
    return pg_support.server_from_container(tmp_path, said.append), said


def passfile_line(conninfo):
    return Path(conninfo_to_dict(conninfo)["passfile"]).read_text(encoding="utf-8").rstrip("\n")


def test_a_running_container_is_used_as_it_is(monkeypatch, tmp_path):
    fake = FakeDocker()
    conninfo, said = resolve(monkeypatch, tmp_path, fake)
    params = conninfo_to_dict(conninfo)
    assert (params["host"], params["port"], params["user"], params["dbname"]) == ("127.0.0.1", "45373", "postgres", "postgres")
    assert passfile_line(conninfo) == f"127.0.0.1:45373:*:postgres:{PASSWORD}"
    assert PASSWORD not in conninfo and "password" not in params
    assert [call[0] for call in fake.calls] == ["inspect", "port"] and said == []


def test_a_stopped_container_is_started_and_its_new_port_is_read(monkeypatch, tmp_path):
    fake = FakeDocker(running=False, port=50001)
    conninfo, said = resolve(monkeypatch, tmp_path, fake)
    assert [call[0] for call in fake.calls] == ["inspect", "start", "inspect", "port"]
    assert conninfo_to_dict(conninfo)["port"] == "50001" and said == []


def test_an_absent_container_is_created_with_exactly_the_documented_command(monkeypatch, tmp_path):
    fake = FakeDocker(exists=False, port=50002)
    conninfo, said = resolve(monkeypatch, tmp_path, fake)
    run = next(call for call in fake.calls if call[0] == "run")
    assert run == (
        "run", "-d", "--name", "dsa-test-pg", "--label", "com.dsagents.test-pg=1", "--restart", "no", "--memory", "512m",
        "-e", "POSTGRES_PASSWORD", "-p", "127.0.0.1::5432", IMAGE,
        "-c", "fsync=off", "-c", "synchronous_commit=off", "-c", "full_page_writes=off", "-c", "max_connections=200",
        "-c", "shared_buffers=32MB")
    assert IMAGE == "pgvector/pgvector:0.8.7-pg17@sha256:7d0a41464797aeb9862dfdc0bbf1526b82cfd324cdd8036df19e3545f4a9ccb8"
    # the password is generated, handed over in the subprocess's environment only, and used in the passfile
    password = fake.envs[fake.calls.index(run)]["POSTGRES_PASSWORD"]
    assert len(password) >= 32 and not any(password in part for part in run)
    assert passfile_line(conninfo) == f"127.0.0.1:50002:*:postgres:{password}"
    assert password not in conninfo
    # announced once, with the name and the port, never the password
    assert len(said) == 1 and CONTAINER in said[0] and "50002" in said[0] and password not in said[0]


def test_losing_the_creation_race_reads_the_other_sessions_container_and_announces_nothing(monkeypatch, tmp_path):
    fake = FakeDocker(exists=False, race=True, port=50003)
    conninfo, said = resolve(monkeypatch, tmp_path, fake)
    assert passfile_line(conninfo) == "127.0.0.1:50003:*:postgres:the-other-sessions-pw"
    assert [call[0] for call in fake.calls] == ["inspect", "run", "inspect", "port"] and said == []


@pytest.mark.parametrize("fake, words", [
    (FakeDocker(daemon_up=False), "daemon"),
    (FakeDocker(publishes_port=False), "no published port"),
])
def test_an_unusable_docker_fails_with_the_three_ways_out(monkeypatch, tmp_path, fake, words):
    with pytest.raises(pytest.fail.Exception) as err:
        resolve(monkeypatch, tmp_path, fake)
    message = str(err.value)
    assert words in message and "DSA_TEST_PG_URL" in message and "start Docker" in message and 'not live and not pg' in message
    assert PASSWORD not in message and not any(call[0] == "run" for call in fake.calls)       # a down daemon never creates


def test_a_missing_docker_cli_fails_with_the_three_ways_out(monkeypatch, tmp_path):
    def no_docker(*args, **kwargs):
        raise FileNotFoundError(2, "No such file or directory", "docker")

    monkeypatch.setattr(pg_support, "_docker", no_docker)
    with pytest.raises(pytest.fail.Exception, match="DSA_TEST_PG_URL.*start Docker.*not live and not pg"):
        pg_support.server_from_container(tmp_path, lambda message: None)


def test_the_server_comes_from_dsa_test_pg_url_when_it_is_set(monkeypatch, tmp_path):
    monkeypatch.setenv("DSA_TEST_PG_URL", "postgresql://svc:s3cr3tpw@db.example:5555/admin")
    monkeypatch.setattr(pg_support, "wait_ready", lambda conninfo, timeout_s=30.0: None)
    monkeypatch.setattr(pg_support, "refuse_dev", lambda conninfo, name="dsa": None)
    monkeypatch.setattr(pg_support, "drop_stale", lambda conninfo, now=None: [])
    monkeypatch.setattr(pg_support, "_docker", lambda *a, **k: pytest.fail("docker must not be asked when the URL is set"))
    conninfo = pg_support.open_server(tmp_path, lambda message: None)
    assert conninfo_to_dict(conninfo)["host"] == "db.example" and "s3cr3tpw" not in conninfo


# --- the real server (pg) ---------------------------------------------------------------------------------------------------


def only_non_secret_parts(conninfo: str) -> dict:
    params = conninfo_to_dict(conninfo)
    assert "password" not in params, "a conninfo must not carry a password (pytest prints fixture values in tracebacks)"
    return params


def test_no_conninfo_of_the_fixtures_carries_a_password(pg_server, pg_template, pg_empty_dsn, pg_dsn):
    for conninfo in (pg_server, pg_empty_dsn, pg_dsn):
        only_non_secret_parts(conninfo)
    passfile = conninfo_to_dict(pg_server).get("passfile")
    if passfile:                    # the container (or a URL with a password): the secret sits in the passfile alone
        line = Path(passfile).read_text(encoding="utf-8").splitlines()[0]
        secret = line.rsplit(":", 1)[-1].replace("\\:", ":").replace("\\\\", "\\")
        assert secret and all(secret not in c for c in (pg_server, pg_empty_dsn, pg_dsn, pg_template))


def test_the_databases_are_named_after_the_session_and_never_dsa(pg_server, pg_template, pg_empty_dsn, pg_dsn):
    assert re.fullmatch(r"dsa_t_[0-9]{12}_[0-9a-f]{4}", pg_support.PREFIX) and pg_template == f"{pg_support.PREFIX}_tpl"
    names = [conninfo_to_dict(c)["dbname"] for c in (pg_empty_dsn, pg_dsn)]
    assert all(re.fullmatch(rf"{pg_support.PREFIX}_[0-9]+", name) for name in names) and names[0] != names[1]
    with psycopg.connect(pg_server, autocommit=True) as conn:
        assert conn.execute("SELECT 1 FROM pg_database WHERE datname = 'dsa'").fetchone() is None


def test_a_new_empty_database_is_empty_and_a_clone_has_the_migrated_schema(pg_empty_dsn, pg_dsn):
    with psycopg.connect(pg_empty_dsn) as empty, psycopg.connect(pg_dsn) as clone:
        assert empty.execute("SELECT to_regnamespace('core') IS NULL").fetchone()[0]
        assert clone.execute("SELECT count(*) FROM core.schema_migrations").fetchone()[0] >= 5
        assert clone.execute("SELECT count(*) FROM core.runs").fetchone()[0] == 0


SEEDED_PROJECTS = [("bench", "Benchmark", "cloud_ok"),   # M8's 0080: the bench project (M8.md section 3)
                   ("chat", "Chat", "redacted")]      # M2a's 0012: the project chat runs belong to (M2a B-37)


def _projects(conn) -> list[tuple]:
    return conn.execute("SELECT id, title, data_policy FROM core.projects ORDER BY id").fetchall()


def test_clones_do_not_share_data(pg_dsn):
    with psycopg.connect(pg_dsn, autocommit=True) as conn:
        assert _projects(conn) == SEEDED_PROJECTS
        conn.execute("INSERT INTO core.projects (id, title) VALUES ('demo', 'Demo')")


def test_clones_do_not_share_data_second(pg_dsn):
    with psycopg.connect(pg_dsn, autocommit=True) as conn:
        assert _projects(conn) == SEEDED_PROJECTS


def test_a_server_that_has_the_dev_database_is_refused(pg_server, pg_template):
    pg_support.refuse_dev(pg_server)                                             # this one has none
    with pytest.raises(pytest.fail.Exception) as err:
        pg_support.refuse_dev(pg_server, name=pg_template)                      # pretend the template is the dev database
    message = str(err.value)
    assert "dev database" in message and "DSA_TEST_PG_URL" in message and pg_support.describe(pg_server) in message


def test_the_stale_databases_of_killed_sessions_are_dropped_and_nothing_else(pg_server):
    old = ["dsa_t_202001010000_abcd", "dsa_t_202001010000_abcd_tpl", "dsa_t_202001010000_abcd_7"]
    kept = ["dsa_t_202001010001_abcd",            # 5 h 59 min old at the injected time: not more than 6 hours
            "dsa_t_202001010000_ABCD", "dsa_t_20200101000_abcd", "dsa_t_202013010000_abcd",      # not the pattern / not a time
            "dsa_other_202001010000_abcd", "xdsa_t_202001010000_abcd", "dsa_t_ddlcheck_1"]
    now = datetime(2020, 1, 1, 6, 0, 30, tzinfo=UTC)                  # an injected clock: other sessions' databases are
    try:                                                                         # in its future, so none of them is touched
        for name in old + kept:
            pg_support.create_database(pg_server, name)
        dropped = pg_support.drop_stale(pg_server, now=now)
        with psycopg.connect(pg_server, autocommit=True) as conn:
            present = {r[0] for r in conn.execute("SELECT datname FROM pg_database")}
        assert sorted(dropped) == sorted(old)
        assert not present & set(old) and set(kept) <= present
    finally:
        for name in old + kept:
            pg_support.drop_database(pg_server, name)


def test_the_template_is_migrated_while_holding_the_server_wide_lock(pg_server, pg_template):
    from ds_agents.db.migrate import discover

    name = pg_support.new_name()
    postgres = make_conninfo(pg_server, dbname="postgres")
    built: list[str] = []
    waiting = ("SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted "
               "AND ((classid::bigint << 32) | objid::bigint) = hashtextextended('dsa:test-template', 0)")
    try:
        with psycopg.connect(postgres, autocommit=True) as holder:
            holder.execute("SELECT pg_advisory_lock(hashtextextended('dsa:test-template', 0))")
            builder = threading.Thread(target=lambda: built.append(pg_support.build_template(pg_server, name)))
            builder.start()
            deadline = time.monotonic() + 20
            while not holder.execute(waiting).fetchone()[0] and time.monotonic() < deadline:
                time.sleep(0.05)
            assert holder.execute(waiting).fetchone()[0] >= 1 and builder.is_alive()         # it waits for the lock ...
            created = holder.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,)).fetchone()
            assert created is None                                                           # ... before creating anything
            holder.execute("SELECT pg_advisory_unlock(hashtextextended('dsa:test-template', 0))")
            builder.join(timeout=120)
        assert built == [name] and not builder.is_alive()
        with psycopg.connect(make_conninfo(pg_server, dbname=name)) as conn:
            assert [r[0] for r in conn.execute("SELECT version FROM core.schema_migrations ORDER BY version")] == [
                m.version for m in discover()]
        with psycopg.connect(postgres, autocommit=True) as probe:                              # the lock went with the builder
            assert probe.execute("SELECT pg_try_advisory_lock(hashtextextended('dsa:test-template', 0))").fetchone()[0] is True
    finally:
        pg_support.drop_database(pg_server, name)


def test_a_template_that_fails_to_migrate_is_dropped_and_the_lock_is_released(pg_server, monkeypatch):
    import ds_agents.db.migrate as runner

    def boom(conninfo, migrations=None):
        raise RuntimeError("migration failed on purpose")

    monkeypatch.setattr(runner, "migrate", boom)
    name = pg_support.new_name()
    with pytest.raises(RuntimeError, match="on purpose"):
        pg_support.build_template(pg_server, name)
    with psycopg.connect(pg_server, autocommit=True) as conn:
        assert conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,)).fetchone() is None
    with psycopg.connect(make_conninfo(pg_server, dbname="postgres"), autocommit=True) as conn:
        assert conn.execute("SELECT pg_try_advisory_lock(hashtextextended('dsa:test-template', 0))").fetchone()[0] is True
