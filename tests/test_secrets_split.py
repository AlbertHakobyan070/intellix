"""M2-7's `dsa secrets` tests (docs/contracts/M2b.md §10.2, §12 M2-7 row): `split` writes exactly the allow-listed names,
atomically, prints no value and refuses a missing password; `logins` sends client-side SCRAM verifiers, never a password.
M7 §16 item 31 (R8-4) adds `tag-key`, `split`'s copy of `DSA_TAG_KEY`, and the gateway's and the orchestrator's start refusals.

Hermetic: `.env` files under `tmp_path`, the engines file is TEST_CONFIG, and `logins` runs either against a recording connection
(the statements' text is checked) or, once, for real against a throwaway role on the test server, whose login then works with the
password; the real `dsa_gateway` and `dsa_orchestrator` roles (cluster-wide, shared by every test database) are never altered."""
from __future__ import annotations

import json
import os
import re
import secrets
import stat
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
    monkeypatch.setenv("DSA_DB_API_PASSWORD", "api-pw-4p1")                       # M7 §8.4: dsa_api's (a stand-in)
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
    assert [s.split(" WITH ")[0] for s in statements] == ['ALTER ROLE "dsa_gateway"', 'ALTER ROLE "dsa_orchestrator"',
                                                          'ALTER ROLE "dsa_api"']
    for statement in statements:
        assert re.fullmatch(r'ALTER ROLE "\w+" WITH LOGIN PASSWORD \'' + SCRAM.pattern + "'", statement), statement
        assert VALUES["DSA_DB_GATEWAY_PASSWORD"] not in statement and VALUES["DSA_DB_ORCHESTRATOR_PASSWORD"] not in statement
    printed = capsys.readouterr()
    assert printed.out == "dsa_gateway: login set\ndsa_orchestrator: login set\ndsa_api: login set\n"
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
    monkeypatch.setenv("DSA_DB_API_PASSWORD", "api-pw-4p1")

    def refused(conninfo, **kw):
        raise psycopg.OperationalError("connection refused")

    monkeypatch.setattr(cli_secrets.psycopg, "connect", refused)
    assert cli.main(["secrets", "logins"]) == 1
    err = capsys.readouterr().err
    assert "OperationalError" in err and "dsa_admin@127.0.0.1:1/dsa" in err
    assert all(v not in err for v in VALUES.values())


# --- DSA_TAG_KEY (docs/contracts/M7.md §8.4, §16 item 31; R8-4, C8-2): a start without a well-formed key exits 2 ------------


def _bad_tag_key(kind: str, good: str) -> str | None:
    """A value §8.4's rule refuses (unset, empty, not 64 lowercase hex), made from a random `good` key."""
    return {"unset": None, "empty": "", "uppercase": good.upper(), "63": good[:63], "65": good + "0", "padded": f" {good}"}[kind]


@pytest.mark.parametrize("kind", ["unset", "empty", "uppercase", "63", "65", "padded"])
def test_dsa_serve_gateway_exits_2_without_a_well_formed_tag_key_naming_it_never_its_value(kind, tmp_path, monkeypatch,
                                                                                          capsys):
    import ds_agents.cli_serve as cli_serve

    async def never(_config):
        raise AssertionError("the gateway started without a well-formed DSA_TAG_KEY")

    monkeypatch.setattr(cli_serve, "setup_logging", lambda service: None)
    monkeypatch.setattr(cli_serve, "serve", never)
    monkeypatch.setenv("DS_AGENTS_HOME", str(tmp_path))
    monkeypatch.setenv("DSA_TELEGRAM_BOT_TOKEN", VALUES["DSA_TELEGRAM_BOT_TOKEN"])
    for name in ("DSA_TELEGRAM_ALLOWED_USER_ID", "DS_WEBAPP_PUBLIC_URL", "DSA_TELEGRAM_WIDGETS", "DSA_INBOX_MAX_BYTES",
                 "DSA_INBOX_SETTLE_S"):
        monkeypatch.delenv(name, raising=False)                     # every older check passes: the key is what is refused
    good = secrets.token_hex(32)
    if (value := _bad_tag_key(kind, good)) is None:
        monkeypatch.delenv("DSA_TAG_KEY", raising=False)
    else:
        monkeypatch.setenv("DSA_TAG_KEY", value)
    assert cli.main(["serve", "gateway"]) == 2
    out = capsys.readouterr()
    assert "DSA_TAG_KEY" in out.err
    shown = (out.out + out.err).lower()
    assert not any(good[i:i + 8] in shown for i in range(len(good) - 7))          # no 8 characters of the value


@pytest.mark.parametrize("kind", ["unset", "empty", "uppercase", "63", "65", "padded"])
def test_dsa_serve_orchestrator_exits_2_without_a_well_formed_tag_key_naming_it_never_its_value(kind, tmp_path, monkeypatch,
                                                                                               capsys):
    """Item 34's start test: the orchestrator reads DSA_TAG_KEY last, after the database and the CAS root, which pass here."""
    import ds_agents.cli_serve as cli_serve
    from ds_agents.engine import orchestrator

    async def never(_config, **_kw):
        raise AssertionError("the orchestrator started without a well-formed DSA_TAG_KEY")

    monkeypatch.setattr(cli_serve, "setup_logging", lambda service: None)
    monkeypatch.setattr(orchestrator, "serve", never)
    monkeypatch.setenv("DSA_DB_URL", "postgresql://dsa@127.0.0.1:1/dsa")
    monkeypatch.setenv("DSA_PATHS_VIEW", "container")
    monkeypatch.setenv("DS_AGENTS_HOME", str(tmp_path))
    good = secrets.token_hex(32)
    if (value := _bad_tag_key(kind, good)) is None:
        monkeypatch.delenv("DSA_TAG_KEY", raising=False)
    else:
        monkeypatch.setenv("DSA_TAG_KEY", value)
    assert cli.main(["serve", "orchestrator"]) == 2
    out = capsys.readouterr()
    assert "DSA_TAG_KEY" in out.err
    shown = (out.out + out.err).lower()
    assert not any(good[i:i + 8] in shown for i in range(len(good) - 7))          # no 8 characters of the value


def test_the_orchestrator_config_holds_its_key_out_of_its_repr():
    """C10-5: `tag_key` is required, with no default, and no repr shows the key as hex, uppercase hex or a bytes repr."""
    from pathlib import Path

    from ds_agents.engine.orchestrator import OrchestratorConfig
    from ds_agents.tag_key import CHAT, derive

    key = secrets.token_hex(32)
    config = OrchestratorConfig.from_env({"DSA_DB_URL": "postgresql://dsa@db/dsa", "DSA_PATHS_VIEW": "container",
                                          "DS_AGENTS_HOME": str(Path("/srv/dsa")), "DSA_TAG_KEY": key})
    raw = bytes.fromhex(key)
    assert config.tag_key == raw
    shown = repr(config)
    for secret in (raw, derive(raw, CHAT)):
        assert secret.hex() not in shown and secret.hex().upper() not in shown and repr(secret) not in shown
    assert "tag_key" not in shown
    with pytest.raises(TypeError):
        OrchestratorConfig("postgresql://dsa@db/dsa", Path("cas"))                   # no default key


# --- `dsa secrets tag-key` and `split`'s copy of DSA_TAG_KEY (docs/contracts/M7.md §8.4, §16 item 31, §17's M2b §10.2; R8-4) -
# Every case works on a file under tmp_path, named by --env: never the owner's .env.

HEAD = b"# the owner's .env\r\nDSA_DB_ORCHESTRATOR_PASSWORD=\"orch-pw-0rch\"\n"
TAIL = b"\nexport UNRELATED=unrelated-value-un\n"


def tag_key(path, *extra: str) -> int:
    return cli.main(["secrets", "tag-key", "--env", str(path), *extra])


def the_tag_line(data: bytes) -> tuple[bytes, str]:
    """The one `DSA_TAG_KEY=` line of `data` and its value."""
    (line,) = [line for line in data.splitlines(keepends=True) if line.startswith(b"DSA_TAG_KEY=")]
    return line, line.removeprefix(b"DSA_TAG_KEY=").rstrip(b"\r\n").decode("ascii")


def shows_no_part_of(value: str, printed) -> bool:
    shown = (printed.out + printed.err).lower()
    return not any(value.lower()[i:i + 8] in shown for i in range(len(value) - 7))


@pytest.mark.parametrize("start", [b"", b"DSA_TAG_KEY=\n"], ids=["absent", "empty"])
def test_tag_key_writes_64_lowercase_hex_and_keeps_every_other_line_byte_for_byte(start, tmp_path, capsys):
    from ds_agents.tag_key import read_tag_key

    path = tmp_path / ".env"
    path.write_bytes(HEAD + start + TAIL)
    assert tag_key(path) == 0
    data = path.read_bytes()
    line, value = the_tag_line(data)
    assert re.fullmatch(r"[0-9a-f]{64}", value)
    assert data.replace(line, b"", 1) == HEAD + TAIL                       # every other line byte for byte, in its place
    assert data == (HEAD + line + TAIL if start else HEAD + TAIL + line)  # an empty line is filled where it stands
    assert read_tag_key(dotenv_values(path)) == bytes.fromhex(value)
    printed = capsys.readouterr()
    assert "DSA_TAG_KEY" in printed.out and shows_no_part_of(value, printed)
    assert sorted(p.name for p in tmp_path.iterdir()) == [".env"]          # no temp file left


def test_tag_key_on_a_file_that_already_holds_one_leaves_its_bytes_unchanged_and_says_so(tmp_path, capsys):
    key = secrets.token_hex(32)
    path = tmp_path / ".env"
    path.write_bytes(HEAD + b"DSA_TAG_KEY=" + key.encode() + b"\r\n" + TAIL.rstrip(b"\n"))
    before = path.read_bytes()
    assert tag_key(path) == 0
    assert path.read_bytes() == before
    printed = capsys.readouterr()
    assert "DSA_TAG_KEY" in printed.out and "unchanged" in printed.out
    assert shows_no_part_of(key, printed)
    assert sorted(p.name for p in tmp_path.iterdir()) == [".env"]


def test_tag_key_rotate_writes_a_different_value_on_the_same_line(tmp_path, capsys):
    old = secrets.token_hex(32)
    path = tmp_path / ".env"
    path.write_bytes(HEAD + b"DSA_TAG_KEY=" + old.encode() + b"\r\n" + TAIL)
    assert tag_key(path, "--rotate") == 0
    data = path.read_bytes()
    line, new = the_tag_line(data)
    assert re.fullmatch(r"[0-9a-f]{64}", new) and new != old
    assert data == HEAD + b"DSA_TAG_KEY=" + new.encode() + b"\r\n" + TAIL  # the line keeps its place and its ending
    printed = capsys.readouterr()
    assert "DSA_TAG_KEY" in printed.out
    assert shows_no_part_of(old, printed) and shows_no_part_of(new, printed)


def test_tag_key_refuses_a_malformed_value_naming_it_and_rotate_replaces_it(tmp_path, capsys):
    from ds_agents.tag_key import read_tag_key

    bad = secrets.token_hex(32).upper()                                    # §8.4: lowercase only
    path = tmp_path / ".env"
    path.write_bytes(HEAD + b"DSA_TAG_KEY=" + bad.encode() + b"\n" + TAIL)
    before = path.read_bytes()
    assert tag_key(path) == 2
    assert path.read_bytes() == before
    printed = capsys.readouterr()
    assert "DSA_TAG_KEY" in printed.err and "--rotate" in printed.err and shows_no_part_of(bad, printed)
    assert tag_key(path, "--rotate") == 0
    line, value = the_tag_line(path.read_bytes())
    assert read_tag_key(dotenv_values(path)) == bytes.fromhex(value)
    assert path.read_bytes() == HEAD + line + TAIL
    assert shows_no_part_of(value, capsys.readouterr())


def test_tag_key_without_the_env_file_exits_2_naming_it_and_creates_nothing(tmp_path, capsys):
    assert tag_key(tmp_path / ".env") == 2
    assert ".env" in capsys.readouterr().err
    assert list(tmp_path.iterdir()) == []


def test_tag_key_replaces_the_file_atomically_and_leaves_no_temp_file(tmp_path, monkeypatch):
    path = tmp_path / ".env"
    path.write_bytes(HEAD + TAIL)

    def broken_replace(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(cli_secrets.os, "replace", broken_replace)
    with pytest.raises(OSError, match="disk full"):
        tag_key(path)
    assert path.read_bytes() == HEAD + TAIL                                 # the old file is whole
    assert sorted(p.name for p in tmp_path.iterdir()) == [".env"]          # no temp left


def test_tag_key_on_a_read_only_env_that_cannot_be_replaced_exits_2_and_leaves_no_temp_file(tmp_path, monkeypatch, capsys):
    path = tmp_path / ".env"
    old = secrets.token_hex(32)
    path.write_bytes(HEAD + f"DSA_TAG_KEY={old}\n".encode() + TAIL)
    before = path.read_bytes()
    path.chmod(0o444)                                                       # Windows refuses to replace or delete it

    def refused(src, dst):
        raise PermissionError(13, "Access is denied")

    monkeypatch.setattr(cli_secrets.os, "replace", refused)
    try:
        assert tag_key(path, "--rotate") == 2
        assert sorted(p.name for p in tmp_path.iterdir()) == [".env"]      # no copy of the secrets left beside it
        assert path.read_bytes() == before
        printed = capsys.readouterr()
        assert "not writable" in printed.err and str(path) in printed.err and "Traceback" not in printed.err
        assert shows_no_part_of(old, printed)
        assert not re.search(r"[0-9a-f]{16}", printed.err.replace(str(path), "") + printed.out)
    finally:
        path.chmod(0o644)


@pytest.mark.parametrize("extra", [[], ["--rotate"]], ids=["absent", "rotate"])
def test_tag_key_gives_the_replaced_file_its_old_mode_by_one_chmod(extra, tmp_path, monkeypatch):
    path = tmp_path / ".env"
    path.write_bytes(HEAD + TAIL)
    path.chmod(0o600)
    want = stat.S_IMODE(path.stat().st_mode)
    calls = []
    real = os.chmod

    def recorder(target, mode, *a, **kw):
        calls.append((str(target), mode))
        return real(target, mode, *a, **kw)

    monkeypatch.setattr(cli_secrets.os, "chmod", recorder)
    assert tag_key(path, *extra) == 0
    assert calls == [(str(path), want)]
    assert stat.S_IMODE(path.stat().st_mode) == want


@pytest.mark.skipif(sys.platform == "win32", reason="Windows keeps only the read-only bit of a mode")
def test_tag_key_keeps_mode_0640_and_leaves_no_temp_file(tmp_path):
    path = tmp_path / ".env"
    path.write_bytes(HEAD + TAIL)
    path.chmod(0o640)
    assert tag_key(path) == 0
    assert stat.S_IMODE(path.stat().st_mode) == 0o640
    assert sorted(p.name for p in tmp_path.iterdir()) == [".env"]


def test_tag_key_rotate_replaces_the_last_of_several_lines_the_one_dotenv_reads(tmp_path, capsys):
    from ds_agents.tag_key import read_tag_key

    first, last = secrets.token_hex(32), secrets.token_hex(32)
    path = tmp_path / ".env"
    head = HEAD + b"DSA_TAG_KEY=" + first.encode() + b"\n" + b"OTHER=x\n"
    path.write_bytes(head + b"DSA_TAG_KEY=" + last.encode() + b"\n" + TAIL)
    assert read_tag_key(dotenv_values(path)) == bytes.fromhex(last)
    assert tag_key(path, "--rotate") == 0
    data = path.read_bytes()
    assert data.startswith(head) and data.endswith(TAIL)                    # the first line is kept byte for byte
    new = read_tag_key(dotenv_values(path))
    assert new not in (bytes.fromhex(first), bytes.fromhex(last))           # what split copies is the new key
    assert data == head + b"DSA_TAG_KEY=" + new.hex().encode() + b"\n" + TAIL
    printed = capsys.readouterr()
    assert all(shows_no_part_of(v, printed) for v in (first, last, new.hex()))


def test_split_copies_the_tag_key_when_it_is_set_and_warns_naming_it_when_it_is_missing(tmp_path, engines, capsys):
    engines()
    key = secrets.token_hex(32)
    code, out = split(tmp_path, {**VALUES, "DSA_TAG_KEY": key})
    assert code == 0 and dotenv_values(out)["DSA_TAG_KEY"] == key
    printed = capsys.readouterr()
    assert "DSA_TAG_KEY" in printed.out and "DSA_TAG_KEY" not in printed.err   # copied, no warning
    assert shows_no_part_of(key, printed)
    for missing in ({}, {"DSA_TAG_KEY": ""}):                                # unset, or the proposed file's empty line
        code, out = split(tmp_path, {**VALUES, **missing})
        assert code == 0 and "DSA_TAG_KEY" not in dotenv_values(out)
        printed = capsys.readouterr()
        assert "warning" in printed.err and "DSA_TAG_KEY" in printed.err and "DSA_TAG_KEY" not in printed.out
