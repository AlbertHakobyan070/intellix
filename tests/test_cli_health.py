"""M2-7's `dsa healthcheck <service>` tests (docs/contracts/M2b.md §10.3, M2b-D20): exit 0 when this container's freshest beat
is at most `STALE_AFTER_S` old, 1 when it is older, missing, another host's, or on any error; one line, no secret.

On a throwaway database (`pg_dsn`, given as `DSA_DB_URL`); "this container" is `socket.gethostname()`."""
from __future__ import annotations

import re
import socket

import psycopg
import pytest

from ds_agents import cli
from ds_agents.payloads import STALE_AFTER_S

HOST = socket.gethostname()


@pytest.fixture
def db(pg_dsn, monkeypatch):
    monkeypatch.setenv("DSA_DB_URL", pg_dsn)
    monkeypatch.delenv("PGHOST", raising=False)
    with psycopg.connect(pg_dsn, autocommit=True) as conn:
        yield conn


def beat(conn, *, service: str = "orchestrator", host: str = HOST, pid: int = 7, age_s: float = 0) -> None:
    conn.execute("INSERT INTO core.heartbeats (service, instance, beat_at, detail) VALUES (%s, %s, now() - make_interval("
                 "secs => %s), '{}')", (service, f"{host}:{pid}", age_s))


def check(service: str, capsys) -> tuple[int, str]:
    code = cli.main(["healthcheck", service])
    out = capsys.readouterr()
    assert out.err == ""
    return code, out.out


def test_a_fresh_beat_of_this_host_is_healthy(db, capsys):
    beat(db, age_s=1)
    code, out = check("orchestrator", capsys)
    assert code == 0
    assert out.startswith(f"orchestrator@{HOST}: healthy: last beat ") and out.count("\n") == 1


def test_a_beat_older_than_stale_after_s_is_unhealthy(db, capsys):
    beat(db, age_s=STALE_AFTER_S + 5)
    code, out = check("orchestrator", capsys)
    assert code == 1 and "unhealthy" in out


def test_the_freshest_beat_of_this_host_decides(db, capsys):
    beat(db, pid=1, age_s=STALE_AFTER_S + 60)                                   # a previous process of this container
    beat(db, pid=2, age_s=1)
    assert check("orchestrator", capsys)[0] == 0


def test_no_beat_at_all_is_unhealthy(db, capsys):
    code, out = check("gateway", capsys)
    assert code == 1 and out == f"gateway@{HOST}: unhealthy: no heartbeat yet\n"


def test_another_hosts_fresh_beat_or_another_service_does_not_count(db, capsys):
    beat(db, host=f"not-{HOST}", age_s=1)
    beat(db, service="gateway", age_s=1)
    assert check("orchestrator", capsys)[0] == 1


def test_a_database_error_is_unhealthy_and_prints_no_password(monkeypatch, capsys):
    monkeypatch.setenv("DSA_DB_URL", "postgresql://dsa_gateway:hc-pw-s3cret@127.0.0.1:1/dsa")
    code, out = check("gateway", capsys)
    assert code == 1
    # the error's type name (an OperationalError, or psycopg's ConnectionTimeout subclass of it) and the database by describe()
    assert re.fullmatch(r"gateway@\S+: unhealthy: \w+ \(dsa_gateway@127\.0\.0\.1:1/dsa\)\n", out), out
    assert "hc-pw-s3cret" not in out


def test_no_database_setting_is_unhealthy(monkeypatch, capsys):
    for name in ("DSA_DB_URL", "PGHOST"):
        monkeypatch.delenv(name, raising=False)
    code, out = check("gateway", capsys)
    assert code == 1 and "unhealthy: DbConfigError" in out


def test_an_unknown_service_is_refused_by_the_parser(capsys):
    assert cli.main(["healthcheck", "nope"]) == 2
