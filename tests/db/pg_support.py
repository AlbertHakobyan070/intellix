"""PostgreSQL for tests (docs/contracts/M1.md §3.3, M1-D19): the code behind the ``pg_*`` fixtures of ``tests/conftest.py``.

Test infrastructure only: ``src/`` never imports it, and it is the one place that talks to the ``docker`` CLI.

* Server: ``DSA_TEST_PG_URL`` if set, else the local throwaway container ``dsa-test-pg`` (used if running, started if
  stopped, created if absent). Never the dev database ``dsa``: a server that has one is refused.
* Databases: one template per session, migrated by ``ds_agents.db.migrate`` while holding a server-wide advisory lock, and
  one clone per test. Every database a session creates is dropped ``WITH (FORCE)``; leftovers of killed sessions
  (``dsa_t_<yyyymmddHHMM>_<4 hex>`` older than 6 hours) are dropped at session start, and nothing else is.
* Secrets: no conninfo carries a password (pytest prints fixture values in failure tracebacks). The password goes into a
  passfile and conninfos name it with ``passfile=``; messages use ``ds_agents.db.pool.describe``.
"""
from __future__ import annotations

import contextlib
import itertools
import json
import os
import re
import secrets
import subprocess
import sys
import time
import warnings
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from ds_agents.db.pool import INVALID_CONNINFO, describe

CONTAINER = "dsa-test-pg"
IMAGE = "pgvector/pgvector:0.8.7-pg17@sha256:7d0a41464797aeb9862dfdc0bbf1526b82cfd324cdd8036df19e3545f4a9ccb8"
RUN_ARGS = (
    "run", "-d", "--name", CONTAINER, "--label", "com.dsagents.test-pg=1", "--restart", "no", "--memory", "512m",
    "-e", "POSTGRES_PASSWORD", "-p", "127.0.0.1::5432", IMAGE,
    "-c", "fsync=off", "-c", "synchronous_commit=off", "-c", "full_page_writes=off", "-c", "max_connections=200",
    "-c", "shared_buffers=32MB",
)
DEV_DB = "dsa"                                       # the compose dev database: tests never run on a server that has it
LIVE_DB_ENV = ("DSA_DB_", "DSA_PG_", "PG")           # variables that can point a test at a live database
TEMPLATE_LOCK = "SELECT pg_advisory_lock(hashtextextended('dsa:test-template', 0))"
HELP = 'set DSA_TEST_PG_URL to a throwaway PostgreSQL server, or start Docker, or deselect with -m "not live and not pg"'
STALE_AFTER = timedelta(hours=6)

PREFIX = f"dsa_t_{datetime.now(UTC):%Y%m%d%H%M}_{secrets.token_hex(2)}"      # this session's database names
_STALE = re.compile(r"^dsa_t_([0-9]{12})_[0-9a-f]{4}(_.*)?$")
_numbers = itertools.count(1)


def live_db_env() -> list[str]:
    """The names of the environment variables that must not reach a test (DSA_DB_*, DSA_PG_*, PG*)."""
    return [name for name in os.environ if name.startswith(LIVE_DB_ENV)]


@contextlib.contextmanager
def clean_env() -> Iterator[None]:
    """Session fixtures are set up before the per-test cleanup: blank the live-database variables for them too (a PGPASSWORD in
    the shell would otherwise beat the passfile)."""
    with pytest.MonkeyPatch.context() as mp:
        for name in live_db_env():
            mp.delenv(name)
        yield


# --- the server ---------------------------------------------------------------------------------------------------------


def _escape(field: str) -> str:
    return field.replace("\\", "\\\\").replace(":", "\\:")


def write_passfile(directory: Path, host: str, port: str, user: str, password: str) -> Path:
    """``host:port:*:user:password`` (libpq's passfile format; owner-only on POSIX, where libpq insists)."""
    path = directory / "pgpass"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
        f.write(":".join((_escape(host), _escape(port), "*", _escape(user), _escape(password))) + "\n")
    return path


def server_from_url(url: str, passdir: Path) -> str:
    """The admin conninfo for ``DSA_TEST_PG_URL``; a password in it is moved into a passfile. A URL libpq cannot parse, or whose
    password holds an unescaped '/' or '@' (libpq would read the rest as host, port and database name, and no passfile would be
    written), fails the session without being echoed."""
    if describe(url) == INVALID_CONNINFO:
        pytest.fail("DSA_TEST_PG_URL is not a valid PostgreSQL conninfo (not echoed: it may hold a password; "
                    "percent-encode / ? # @ in the password)", pytrace=False)
    params: dict[str, Any] = conninfo_to_dict(url)
    password = params.pop("password", None)
    if password:
        params["passfile"] = str(write_passfile(
            passdir, params.get("host") or "localhost", str(params.get("port") or 5432), params.get("user") or "*", password))
    params.setdefault("connect_timeout", 10)
    return make_conninfo("", **params)


def _docker(*args: str, env: dict[str, str] | None = None, timeout: float = 120) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["docker", *args], capture_output=True, text=True, env=env, timeout=timeout, check=False)


def _inspect() -> dict[str, Any] | None:
    """``docker inspect`` of the container; None when there is none. Its output holds the password: never printed."""
    done = _docker("inspect", "--type", "container", CONTAINER)
    if done.returncode == 0:
        return json.loads(done.stdout)[0]
    if "no such" in done.stderr.lower():
        return None
    pytest.fail(f"docker inspect {CONTAINER} failed: {done.stderr.strip()}; {HELP}", pytrace=False)


def _published_port() -> int:
    done = _docker("port", CONTAINER, "5432/tcp")
    lines = done.stdout.strip().splitlines() if done.returncode == 0 else []
    port = lines[0].rpartition(":")[2] if lines else ""
    if not port.isdigit():
        pytest.fail(f"docker port {CONTAINER} 5432/tcp: no published port ({done.stderr.strip()}); {HELP}", pytrace=False)
    return int(port)


def server_from_container(passdir: Path, announce: Callable[[str], None]) -> str:
    """Use the container if running, start it if stopped, create it if absent; the admin conninfo (passfile) for it."""
    created = False
    try:
        state = _inspect()
        if state is None:
            done = _docker(*RUN_ARGS, env={**os.environ, "POSTGRES_PASSWORD": secrets.token_urlsafe(24)}, timeout=900)
            if done.returncode != 0 and "already in use" not in done.stderr:
                pytest.fail(f"docker run {CONTAINER} failed: {done.stderr.strip()}; {HELP}", pytrace=False)
            created = done.returncode == 0           # "already in use": another session created it a moment ago; read it again
            state = _inspect()
        elif not state["State"]["Running"]:
            done = _docker("start", CONTAINER)
            if done.returncode != 0:
                pytest.fail(f"docker start {CONTAINER} failed: {done.stderr.strip()}; {HELP}", pytrace=False)
            state = _inspect()
        if state is None:
            pytest.fail(f"container {CONTAINER} vanished while it was being set up; {HELP}", pytrace=False)
        port = _published_port()
    except (OSError, subprocess.SubprocessError) as e:
        pytest.fail(f"Docker is not usable ({type(e).__name__}); {HELP}", pytrace=False)
    if created:
        announce(f"created the test PostgreSQL container {CONTAINER} on 127.0.0.1:{port}")
    params: dict[str, Any] = {"host": "127.0.0.1", "port": port, "user": "postgres", "dbname": "postgres", "connect_timeout": 10}
    password = next((e.partition("=")[2] for e in state["Config"]["Env"] if e.startswith("POSTGRES_PASSWORD=")), "")
    if password:
        params["passfile"] = str(write_passfile(passdir, "127.0.0.1", str(port), "postgres", password))
    return make_conninfo("", **params)


def wait_ready(conninfo: str, timeout_s: float = 30.0) -> None:
    """Wait for the server to accept a connection (a container that has just started refuses, then says 'starting up')."""
    deadline = time.monotonic() + timeout_s
    while True:
        try:
            psycopg.connect(conninfo, connect_timeout=2).close()
            return
        except psycopg.OperationalError as e:
            if e.sqlstate not in (None, "57P03") or time.monotonic() > deadline:          # None: refused; 57P03: starting up
                pytest.fail(f"cannot connect to {describe(conninfo)}: {e}; {HELP}", pytrace=False)
            time.sleep(0.5)


def refuse_dev(conninfo: str, name: str = DEV_DB) -> None:
    """Refuse a server that has the dev database (never run tests where the owner's data lives)."""
    with psycopg.connect(conninfo, autocommit=True) as conn:
        found = conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,)).fetchone()
    if found:
        pytest.fail(f"{describe(conninfo)} has a database named {name!r} (the dev database); tests need a throwaway server: "
                    f"{HELP}", pytrace=False)


def open_server(passdir: Path, announce: Callable[[str], None]) -> str:
    """The ``pg_server`` fixture: resolve, wait for, vet and tidy the throwaway server; returns its admin conninfo."""
    with clean_env():
        url = os.environ.get("DSA_TEST_PG_URL")
        conninfo = server_from_url(url, passdir) if url else server_from_container(passdir, announce)
        wait_ready(conninfo)
        refuse_dev(conninfo)
        drop_stale(conninfo)
    return conninfo


def announce(config: pytest.Config, message: str) -> None:
    """Write a line to the real terminal (a session fixture runs while pytest captures output)."""
    capman = config.pluginmanager.getplugin("capturemanager")
    with capman.global_and_fixture_disabled() if capman else contextlib.nullcontext():
        sys.stderr.write(message + "\n")
        sys.stderr.flush()


# --- the databases ------------------------------------------------------------------------------------------------------


def new_name() -> str:
    return f"{PREFIX}_{next(_numbers)}"


def create_database(server: str, name: str, template: str | None = None) -> str:
    """CREATE DATABASE (optionally from a template); returns the conninfo of the new database."""
    query = sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name))
    if template:
        query += sql.SQL(" TEMPLATE {}").format(sql.Identifier(template))
    with psycopg.connect(server, autocommit=True) as conn:
        conn.execute(query)
    return make_conninfo(server, dbname=name)


def drop_database(server: str, name: str) -> None:
    with psycopg.connect(server, autocommit=True) as conn:
        conn.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))


def drop_stale(server: str, now: datetime | None = None) -> list[str]:
    """Drop the databases of killed sessions: ``dsa_t_<yyyymmddHHMM>_<4 hex>[_...]`` older than 6 hours, and nothing else."""
    now = now or datetime.now(UTC)
    dropped: list[str] = []
    with psycopg.connect(server, autocommit=True) as conn:
        for (name,) in conn.execute("SELECT datname FROM pg_database ORDER BY datname").fetchall():
            match = _STALE.match(name)
            if not match:
                continue
            try:
                stamp = datetime.strptime(match.group(1), "%Y%m%d%H%M").replace(tzinfo=UTC)
            except ValueError:
                continue                                             # twelve digits that are not a time: not ours
            if now - stamp <= STALE_AFTER:
                continue
            try:
                conn.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))
                dropped.append(name)
            except psycopg.Error as e:                               # best effort on a stranger's leftover, but declared
                warnings.warn(f"could not drop the stale test database {name!r} ({type(e).__name__})", stacklevel=2)
    return dropped


def build_template(server: str, name: str | None = None) -> str:
    """Create this session's template database (``<prefix>_tpl``) and migrate it, holding the server-wide template lock on the
    database ``postgres`` (advisory locks are per database, so the runner's own lock does not serialise sessions migrating
    different databases, and the cluster-wide roles of migration 0004 would collide in pg_authid)."""
    from ds_agents.db.migrate import migrate

    name = name or f"{PREFIX}_tpl"
    with psycopg.connect(make_conninfo(server, dbname="postgres"), autocommit=True) as lock:
        lock.execute(TEMPLATE_LOCK)
        try:
            migrate(create_database(server, name))
        except BaseException:
            drop_database(server, name)
            raise
    return name                                                      # the lock goes with the closed connection
