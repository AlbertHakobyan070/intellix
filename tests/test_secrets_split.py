"""M2-7's `dsa secrets` tests (docs/contracts/M2b.md §10.2, §12 M2-7 row): `split` writes exactly the allow-listed names,
atomically, prints no value and refuses a missing password; `logins` sends client-side SCRAM verifiers, never a password.

Hermetic: `.env` files under `tmp_path`, the engines file is TEST_CONFIG, and `logins` runs either against a recording connection
(the statements' text is checked) or, once, for real against a throwaway role on the test server, whose login then works with the
password; the real `dsa_gateway` and `dsa_orchestrator` roles (cluster-wide, shared by every test database) are never altered."""
from __future__ import annotations

import json
import os
import re
import sys
import uuid

import psycopg
import pytest
from dotenv import dotenv_values
from psycopg import sql
from psycopg.conninfo import make_conninfo

from ds_agents import cli, cli_secrets
from tests.conftest import TEST_CONFIG

VALUES = {
    "DSA_DB_ORCHESTRATOR_PASSWORD": "orch-pw-0rch",
    "DSA_DB_GATEWAY_PASSWORD": "gw-pw-g4te",
    "DSA_PG_ADMIN_PASSWORD": "admin-pw-4dm1n",
    "DSA_TELEGRAM_BOT_TOKEN": "123456:tg-token-t3l3",
    "P1_KEY": "sk-p1-key-p1p1",
    "RAG_API_TOKEN": "rag-token-r4g",
    "ARGUS_LINK_TOKEN": "argus-token-4rgus",
    "DSA_SANDBOXD_TOKEN": "sbx-token-s4ndb0x",
    "UNRELATED": "unrelated-value-un",
}
FIXED = {"PGHOST": "postgres", "PGPORT": "5432", "PGDATABASE": "dsa", "PGUSER": "dsa_orchestrator"}
SCRAM = re.compile(r"SCRAM-SHA-256\$4096:[A-Za-z0-9+/=]+\$[A-Za-z0-9+/=]+:[A-Za-z0-9+/=]+")


@pytest.fixture
def engines(tmp_path, monkeypatch):
    """The engines file `split` reads its `api_key_env` names from (TEST_CONFIG, plus `extra` providers when a test asks)."""
    def write(extra: dict | None = None):
        cfg = json.loads(json.dumps(TEST_CONFIG))
        cfg["providers"].update(extra or {})
        path = tmp_path / "engines.json"
        path.write_text(json.dumps(cfg), encoding="utf-8")
        monkeypatch.setenv("DS_AGENTS_ENGINES_FILE", str(path))
        monkeypatch.setenv("DS_AGENTS_ENGINES_LOCAL_FILE", str(tmp_path / "missing.local.json"))
        return sorted({p["api_key_env"] for p in cfg["providers"].values() if p.get("api_key_env")})

    return write


def env_file(tmp_path, values: dict[str, str]):
    path = tmp_path / ".env"
    path.write_text("".join(f"{k}={json.dumps(v)}\n" for k, v in values.items()), encoding="utf-8")
    return path


def split(tmp_path, values: dict[str, str]) -> tuple[int, object]:
    out = tmp_path / ".env.orchestrator"
    return cli.main(["secrets", "split", "--env", str(env_file(tmp_path, values)), "--out", str(out)]), out


# --- split ------------------------------------------------------------------------------------------------------------------

def test_split_writes_exactly_the_allow_listed_names_and_prints_no_value(tmp_path, engines, capsys):
    keys = engines()
    assert keys == ["P1_KEY", "RAG_API_TOKEN"]                                  # TEST_CONFIG's api_key_env names
    code, out = split(tmp_path, VALUES)
    assert code == 0
    written = dotenv_values(out)
    assert written == {**FIXED, "PGPASSWORD": VALUES["DSA_DB_ORCHESTRATOR_PASSWORD"], "P1_KEY": VALUES["P1_KEY"],
                       "RAG_API_TOKEN": VALUES["RAG_API_TOKEN"], "ARGUS_LINK_TOKEN": VALUES["ARGUS_LINK_TOKEN"],
                       "DSA_SANDBOXD_TOKEN": VALUES["DSA_SANDBOXD_TOKEN"]}   # M4a §9
    printed = capsys.readouterr()
    assert all(v not in printed.out + printed.err for v in VALUES.values())     # names only, never a value
    assert all(name in printed.out for name in written)


def test_split_leaves_out_what_is_not_set_and_never_writes_the_telegram_token(tmp_path, engines):
    engines({"tg": {"name": "tg", "base_url": "http://tg.invalid/v1", "api_key_env": "DSA_TELEGRAM_BOT_TOKEN",
                    "models_endpoint": False, "known_models": ["t"]}})          # even when an engine names it
    values = {k: v for k, v in VALUES.items() if k not in ("RAG_API_TOKEN", "ARGUS_LINK_TOKEN", "DSA_SANDBOXD_TOKEN")}
    code, out = split(tmp_path, values)
    assert code == 0
    written = dotenv_values(out)
    assert set(written) == {*FIXED, "PGPASSWORD", "P1_KEY"}
    assert VALUES["DSA_TELEGRAM_BOT_TOKEN"] not in out.read_text(encoding="utf-8")


def test_split_warns_naming_the_sandboxd_token_when_it_is_absent(tmp_path, engines, capsys):
    engines()
    code, _ = split(tmp_path, {k: v for k, v in VALUES.items() if k != "DSA_SANDBOXD_TOKEN"})
    assert code == 0
    err = capsys.readouterr().err
    assert "DSA_SANDBOXD_TOKEN" in err and VALUES["P1_KEY"] not in err


def test_split_without_the_orchestrator_password_exits_2_naming_it_and_writes_nothing(tmp_path, engines, capsys):
    engines()
    code, out = split(tmp_path, {k: v for k, v in VALUES.items() if k != "DSA_DB_ORCHESTRATOR_PASSWORD"})
    assert code == 2
    assert "DSA_DB_ORCHESTRATOR_PASSWORD" in capsys.readouterr().err
    assert not out.exists()


def test_split_refuses_a_value_with_a_line_break_naming_it_never_its_value(tmp_path, engines, capsys):
    engines()
    code, out = split(tmp_path, {**VALUES, "P1_KEY": "first-line\nsecond-line"})
    assert code == 2
    err = capsys.readouterr().err
    assert "P1_KEY" in err and "first-line" not in err
    assert not out.exists()


def test_split_replaces_the_file_atomically_and_leaves_no_temp_file(tmp_path, engines, monkeypatch):
    engines()
    out = tmp_path / ".env.orchestrator"
    out.write_text("OLD=1\n", encoding="utf-8")

    def broken_replace(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(cli_secrets.os, "replace", broken_replace)
    with pytest.raises(OSError, match="disk full"):
        split(tmp_path, VALUES)
    assert out.read_text(encoding="utf-8") == "OLD=1\n"                         # the old file is whole
    assert sorted(p.name for p in tmp_path.iterdir()) == [".env", ".env.orchestrator", "engines.json"]   # no temp left
    monkeypatch.undo()
    engines()
    code, out = split(tmp_path, VALUES)
    assert code == 0 and "OLD" not in dotenv_values(out)
    assert sorted(p.name for p in tmp_path.iterdir()) == [".env", ".env.orchestrator", "engines.json"]


@pytest.mark.skipif(sys.platform == "win32", reason="Windows keeps only the read-only bit of a mode")
def test_split_writes_mode_0600(tmp_path, engines):
    engines()
    code, out = split(tmp_path, VALUES)
    assert code == 0 and (os.stat(out).st_mode & 0o777) == 0o600


# --- logins -----------------------------------------------------------------------------------------------------------------

class Recording:
    """A connection whose `execute` records the statement's text instead of running it; `pgconn` is a real one, for
    `encrypt_password`."""

    def __init__(self, real: psycopg.Connection) -> None:
        self.real, self.statements = real, []

    @property
    def pgconn(self):
        return self.real.pgconn

    def execute(self, statement, params=None):
        self.statements.append(statement.as_string(self.real) if isinstance(statement, sql.Composable) else statement)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.real.close()


@pytest.fixture
def logins_env(pg_dsn, monkeypatch):
    monkeypatch.setenv("DSA_DB_ADMIN_URL", pg_dsn)
    monkeypatch.setenv("DSA_DB_GATEWAY_PASSWORD", VALUES["DSA_DB_GATEWAY_PASSWORD"])
    monkeypatch.setenv("DSA_DB_ORCHESTRATOR_PASSWORD", VALUES["DSA_DB_ORCHESTRATOR_PASSWORD"])
    return pg_dsn


def test_logins_sends_scram_verifiers_never_a_password(logins_env, monkeypatch, capsys):
    real_connect, seen = psycopg.connect, []

    def recording(conninfo, **kw):
        seen.append((conninfo, kw.get("autocommit")))
        rec = Recording(real_connect(conninfo))
        recordings.append(rec)
        return rec

    recordings: list[Recording] = []
    monkeypatch.setattr(cli_secrets.psycopg, "connect", recording)
    assert cli.main(["secrets", "logins"]) == 0
    assert seen == [(logins_env, True)]                                         # DSA_DB_ADMIN_URL, autocommit
    statements = recordings[0].statements
    assert [s.split(" WITH ")[0] for s in statements] == ['ALTER ROLE "dsa_gateway"', 'ALTER ROLE "dsa_orchestrator"']
    for statement in statements:
        assert re.fullmatch(r'ALTER ROLE "\w+" WITH LOGIN PASSWORD \'' + SCRAM.pattern + "'", statement), statement
        assert VALUES["DSA_DB_GATEWAY_PASSWORD"] not in statement and VALUES["DSA_DB_ORCHESTRATOR_PASSWORD"] not in statement
    printed = capsys.readouterr()
    assert printed.out == "dsa_gateway: login set\ndsa_orchestrator: login set\n"
    assert all(v not in printed.out + printed.err for v in VALUES.values())


def test_a_verifier_from_logins_lets_the_role_log_in_with_its_password(logins_env, monkeypatch, capsys):
    role, password = f"dsa_t_login_{uuid.uuid4().hex[:8]}", "a-fresh-p4ssword"
    with psycopg.connect(logins_env, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE ROLE {} NOLOGIN").format(sql.Identifier(role)))
    try:
        monkeypatch.setattr(cli_secrets, "ROLES", {role: "DSA_T_LOGIN_PASSWORD"})
        monkeypatch.setenv("DSA_T_LOGIN_PASSWORD", password)
        assert cli.main(["secrets", "logins"]) == 0
        assert cli.main(["secrets", "logins"]) == 0                             # idempotent
        assert capsys.readouterr().out == f"{role}: login set\n" * 2
        with psycopg.connect(make_conninfo(logins_env, user=role, password=password), autocommit=True) as conn:
            assert conn.execute("SELECT current_user").fetchone() == (role,)
        with psycopg.connect(logins_env, autocommit=True) as admin:
            (verifier,) = admin.execute("SELECT rolpassword FROM pg_authid WHERE rolname = %s", (role,)).fetchone()
        assert SCRAM.fullmatch(verifier)
    finally:
        with psycopg.connect(logins_env, autocommit=True) as admin:
            admin.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(role)))


@pytest.mark.parametrize("missing", ["DSA_DB_GATEWAY_PASSWORD", "DSA_DB_ORCHESTRATOR_PASSWORD"])
def test_logins_without_a_password_exits_2_naming_it(logins_env, monkeypatch, capsys, missing):
    monkeypatch.delenv(missing)
    assert cli.main(["secrets", "logins"]) == 2
    assert missing in capsys.readouterr().err


def test_logins_without_an_admin_url_exits_2(monkeypatch, capsys):
    for name in ("DSA_DB_ADMIN_URL", "PGHOST"):
        monkeypatch.delenv(name, raising=False)
    assert cli.main(["secrets", "logins"]) == 2
    assert "DSA_DB_ADMIN_URL" in capsys.readouterr().err


def test_a_failed_login_change_exits_1_with_the_sqlstate_and_no_password(monkeypatch, capsys):
    monkeypatch.setenv("DSA_DB_ADMIN_URL", "postgresql://dsa_admin:admin-pw-4dm1n@127.0.0.1:1/dsa")
    monkeypatch.setenv("DSA_DB_GATEWAY_PASSWORD", VALUES["DSA_DB_GATEWAY_PASSWORD"])
    monkeypatch.setenv("DSA_DB_ORCHESTRATOR_PASSWORD", VALUES["DSA_DB_ORCHESTRATOR_PASSWORD"])

    def refused(conninfo, **kw):
        raise psycopg.OperationalError("connection refused")

    monkeypatch.setattr(cli_secrets.psycopg, "connect", refused)
    assert cli.main(["secrets", "logins"]) == 1
    err = capsys.readouterr().err
    assert "OperationalError" in err and "dsa_admin@127.0.0.1:1/dsa" in err
    assert all(v not in err for v in VALUES.values())
