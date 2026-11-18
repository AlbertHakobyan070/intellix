"""M7-7's `dsa secrets` tests (docs/contracts/M7.md §8.4, §8.8 step 2, §13's M7-7 row): `initdata-key` writes the right hex
into the env file in place, atomically, keeps every other line byte for byte and prints no value; `logins` gives `dsa_api`
its login from `DSA_DB_API_PASSWORD`.

Hermetic: every env file is written here under `tmp_path` with a fake bot token (never the owner's `.env`); `logins` runs
against a recording connection whose statements are read as text, so the cluster-wide role `dsa_api` is never altered.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import os
import re
import secrets
import sys
from pathlib import Path
from urllib.parse import urlencode

import psycopg
import pytest
from dotenv import dotenv_values
from psycopg import sql

from ds_agents import cli, cli_secrets
from ds_agents.api import ApiConfig, auth
from ds_agents.gateway.config import GatewayConfig

TOKEN = "123456789:AAfake-bot-token_for-the-TESTS-0nly"                # a stand-in in Telegram's shape, not a credential
OTHER = "987654321:BBanother-fake-token_for-the-tests"
NAME = "DSA_INITDATA_KEY"


def derived(token: str) -> str:
    """Telegram's recipe (M7-D5; §18): the lowercase hex of HMAC_SHA256(key="WebAppData", msg=<bot token>)."""
    return hmac.new(b"WebAppData", token.encode(), hashlib.sha256).hexdigest()


KEY, OTHER_KEY = derived(TOKEN), derived(OTHER)


@pytest.fixture(autouse=True)
def no_token_in_the_environment(monkeypatch):
    monkeypatch.delenv("DSA_TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv(NAME, raising=False)


def write(tmp_path: Path, content: bytes) -> Path:
    path = tmp_path / ".env"
    path.write_bytes(content)
    return path


def run(path: Path) -> int:
    return cli.main(["secrets", "initdata-key", "--env", str(path)])


def secrets_in(text: str, *tokens: str) -> list[str]:
    """Each token and its derived key found in `text`: as text, as hex and as a bytes repr."""
    found = []
    for token in tokens:
        key = derived(token)
        forms = (token, token.split(":")[1], key, key.upper(), repr(token.encode()), repr(bytes.fromhex(key)),
                 token.encode().hex())
        found += [form for form in forms if form in text]
    return found


# --- the value ------------------------------------------------------------------------------------------------------------------

def test_the_recipe_is_telegrams_on_a_known_vector():
    # RFC 4231's HMAC-SHA256 is the standard library's; this pins the key and message order of M7-D5's recipe
    assert derived("x") == hmac.new(key=b"WebAppData", msg=b"x", digestmod="sha256").hexdigest()
    assert derived("x") != hmac.new(key=b"x", msg=b"WebAppData", digestmod="sha256").hexdigest()
    assert re.fullmatch(r"[0-9a-f]{64}", KEY) and KEY != OTHER_KEY


def test_initdata_key_writes_the_lowercase_hex_of_the_bot_tokens_key(tmp_path, capsys):
    path = write(tmp_path, f"DSA_TELEGRAM_BOT_TOKEN={TOKEN}\n".encode())
    assert run(path) == 0
    assert path.read_bytes() == f"DSA_TELEGRAM_BOT_TOKEN={TOKEN}\n{NAME}={KEY}\n".encode()
    assert dotenv_values(path)[NAME] == KEY


def test_the_api_accepts_the_written_key_and_checks_telegrams_signature_with_it(tmp_path):
    path = write(tmp_path, f"DSA_TELEGRAM_BOT_TOKEN={TOKEN}\n".encode())
    assert run(path) == 0
    env = {NAME: dotenv_values(path)[NAME], "DSA_TAG_KEY": secrets.token_hex(32), "DSA_TELEGRAM_ALLOWED_USER_ID": "4242",
           "PGHOST": "x"}                                               # a fresh tag key each run, never a fixed one (C8-5)
    config = ApiConfig.from_env(env)                                    # §2.1: 64 hex, else refused
    assert config.initdata_key == hmac.new(b"WebAppData", TOKEN.encode(), hashlib.sha256).digest()
    # initData signed as Telegram signs it, from the bot token alone (§18): the data-check string under the derived key
    pairs = [("auth_date", "1700000000"), ("query_id", "AAE"), ("user", '{"id":4242}')]
    check = "\n".join(f"{k}={v}" for k, v in sorted(pairs)).encode()
    secret = hmac.new(b"WebAppData", TOKEN.encode(), hashlib.sha256).digest()
    raw = urlencode([*pairs, ("hash", hmac.new(secret, check, hashlib.sha256).hexdigest())])
    assert auth.parse_init_data(raw, config, local_request=False) is not None
    wrong = urlencode([*pairs, ("hash", hmac.new(b"WebAppData", check, hashlib.sha256).hexdigest())])
    with pytest.raises(auth.AuthError):
        auth.parse_init_data(wrong, config, local_request=False)


# --- in place: every other line byte for byte -----------------------------------------------------------------------------------

BEFORE = (b"# the owner's file: comments, blank lines and order stay\n"
          b"\n"
          b"DSA_PG_ADMIN_PASSWORD='quoted value # not a comment'\n"
          b"   # an indented comment\n"
          b"export DSA_STACK=dsagents\n"
          b"DSA_TELEGRAM_BOT_TOKEN=" + TOKEN.encode() + b"\n"
          b"\n\n"
          b"UNICODE=\xd5\xa2\xd5\xa1\xd6\x80\xd6\x87   \n"
          b"TRAILING_TAB=1\t\n")


def test_a_new_line_is_appended_and_every_existing_byte_is_kept(tmp_path):
    path = write(tmp_path, BEFORE)
    assert run(path) == 0
    assert path.read_bytes() == BEFORE + f"{NAME}={KEY}\n".encode()


def test_an_existing_line_is_replaced_where_it_stands_and_nothing_else_moves(tmp_path):
    head, tail = BEFORE[:BEFORE.index(b"export")], BEFORE[BEFORE.index(b"export"):]
    path = write(tmp_path, head + f"{NAME}={OTHER_KEY}\n".encode() + tail)
    assert run(path) == 0
    assert path.read_bytes() == head + f"{NAME}={KEY}\n".encode() + tail
    assert OTHER_KEY.encode() not in path.read_bytes()                  # a rotated token leaves no old key behind


@pytest.mark.parametrize("old", [f"{NAME}=", f'{NAME}="{OTHER_KEY}"', f"{NAME} = {OTHER_KEY}", f"export {NAME}={OTHER_KEY}",
                                 f"  {NAME}={OTHER_KEY}  # stale"],
                         ids=["empty", "quoted", "spaced", "export", "indented-with-comment"])
def test_every_form_of_an_existing_line_is_replaced_by_the_plain_one(tmp_path, old):
    path = write(tmp_path, f"A=1\n{old}\nDSA_TELEGRAM_BOT_TOKEN={TOKEN}\nZ=26\n".encode())
    assert run(path) == 0
    assert path.read_bytes() == f"A=1\n{NAME}={KEY}\nDSA_TELEGRAM_BOT_TOKEN={TOKEN}\nZ=26\n".encode()


def test_a_comment_and_a_longer_name_are_not_the_line(tmp_path):
    before = f"# {NAME}=commented\n#{NAME}=commented\n{NAME}_OLD=kept\nX_{NAME}=kept\nDSA_TELEGRAM_BOT_TOKEN={TOKEN}\n".encode()
    path = write(tmp_path, before)
    assert run(path) == 0
    assert path.read_bytes() == before + f"{NAME}={KEY}\n".encode()


def test_a_file_without_a_trailing_newline_keeps_its_last_line_and_gains_one_line(tmp_path):
    before = f"A=1\nDSA_TELEGRAM_BOT_TOKEN={TOKEN}".encode()            # no line end after the last line
    path = write(tmp_path, before)
    assert run(path) == 0
    assert path.read_bytes() == before + f"\n{NAME}={KEY}\n".encode()
    assert dotenv_values(path) == {"A": "1", "DSA_TELEGRAM_BOT_TOKEN": TOKEN, NAME: KEY}


def test_an_existing_last_line_without_a_newline_is_replaced_without_adding_one(tmp_path):
    path = write(tmp_path, f"DSA_TELEGRAM_BOT_TOKEN={TOKEN}\n{NAME}={OTHER_KEY}".encode())
    assert run(path) == 0
    assert path.read_bytes() == f"DSA_TELEGRAM_BOT_TOKEN={TOKEN}\n{NAME}={KEY}".encode()


def test_a_crlf_file_keeps_its_line_ends_and_the_new_line_gets_the_files(tmp_path):
    before = f"# windows\r\nA=1\r\nDSA_TELEGRAM_BOT_TOKEN={TOKEN}\r\n".encode()
    path = write(tmp_path, before)
    assert run(path) == 0
    assert path.read_bytes() == before + f"{NAME}={KEY}\r\n".encode()
    replaced = write(tmp_path, f"{NAME}=old\r\nDSA_TELEGRAM_BOT_TOKEN={TOKEN}\r\n".encode())
    assert run(replaced) == 0
    assert replaced.read_bytes() == f"{NAME}={KEY}\r\nDSA_TELEGRAM_BOT_TOKEN={TOKEN}\r\n".encode()


def test_a_crlf_file_with_a_multi_line_quoted_value_reads_back_as_the_file_reads(tmp_path):
    """The read-back reads the new bytes as python-dotenv reads a file (universal newlines), so this is no refusal."""
    before = f'NOTE="first\r\nlast"\r\nDSA_TELEGRAM_BOT_TOKEN={TOKEN}\r\n'.encode()
    path = write(tmp_path, before)
    assert run(path) == 0
    assert path.read_bytes() == before + f"{NAME}={KEY}\r\n".encode()


def test_two_existing_lines_both_get_the_new_value_so_no_reader_sees_an_old_key(tmp_path):
    path = write(tmp_path, f"{NAME}=first\nDSA_TELEGRAM_BOT_TOKEN={TOKEN}\n{NAME}=second\n".encode())
    assert run(path) == 0
    assert path.read_bytes() == f"{NAME}={KEY}\nDSA_TELEGRAM_BOT_TOKEN={TOKEN}\n{NAME}={KEY}\n".encode()


def test_running_it_again_changes_no_byte(tmp_path):
    path = write(tmp_path, BEFORE)
    assert run(path) == 0
    once = path.read_bytes()
    assert run(path) == 0 and path.read_bytes() == once
    assert sorted(p.name for p in tmp_path.iterdir()) == [".env"]       # no temporary file is left beside it


def test_a_rotated_token_gives_the_new_key_on_the_next_run(tmp_path):
    path = write(tmp_path, f"DSA_TELEGRAM_BOT_TOKEN={TOKEN}\nB=2\n".encode())
    assert run(path) == 0
    path.write_bytes(path.read_bytes().replace(TOKEN.encode(), OTHER.encode()))
    assert run(path) == 0                                               # R8-2: run again, then recreate the api and gateway
    assert path.read_bytes() == f"DSA_TELEGRAM_BOT_TOKEN={OTHER}\nB=2\n{NAME}={OTHER_KEY}\n".encode()


# --- where the token comes from -------------------------------------------------------------------------------------------------

def test_a_quoted_token_in_the_file_is_read_as_dotenv_reads_it(tmp_path):
    path = write(tmp_path, f'DSA_TELEGRAM_BOT_TOKEN="{TOKEN}"\n'.encode())
    assert run(path) == 0
    assert dotenv_values(path)[NAME] == KEY


@pytest.mark.parametrize("line", [f'DSA_TELEGRAM_BOT_TOKEN=" {TOKEN} "', f"DSA_TELEGRAM_BOT_TOKEN='{TOKEN}\t'"],
                         ids=["spaces-in-double-quotes", "tab-in-single-quotes"])
def test_a_padded_token_gives_the_key_of_the_token_the_gateway_signs_in_with(tmp_path, monkeypatch, line):
    """The gateway strips its token (GatewayConfig.from_env); a key of the unstripped one would refuse every sign-in."""
    monkeypatch.setenv("DS_AGENTS_HOME", str(tmp_path))
    path = write(tmp_path, (line + "\n").encode())
    assert run(path) == 0
    env = dotenv_values(path)
    assert env["DSA_TELEGRAM_BOT_TOKEN"] != TOKEN                       # the file's value is padded
    gateway_env = {**env, "DSA_TAG_KEY": secrets.token_hex(32)}       # item 31: the gateway needs a tag key (a fresh one)
    assert GatewayConfig.from_env(gateway_env).bot_token == TOKEN       # the token the gateway uses
    assert env[NAME] == KEY


def test_a_padded_token_in_the_environment_is_stripped_and_a_blank_one_is_no_token(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("DSA_TELEGRAM_BOT_TOKEN", f"  {TOKEN}\t")
    path = write(tmp_path, b'A=1\nDSA_TELEGRAM_BOT_TOKEN="  "\n')       # blank in the file: the environment's is read
    assert run(path) == 0
    assert dotenv_values(path)[NAME] == KEY
    monkeypatch.setenv("DSA_TELEGRAM_BOT_TOKEN", " \t ")
    blank = write(tmp_path, b'A=1\nDSA_TELEGRAM_BOT_TOKEN="  "\n')
    assert run(blank) == 2
    assert "DSA_TELEGRAM_BOT_TOKEN" in capsys.readouterr().err and blank.read_bytes() == b'A=1\nDSA_TELEGRAM_BOT_TOKEN="  "\n'


def test_the_token_comes_from_the_process_environment_when_the_file_has_none(tmp_path, monkeypatch):
    monkeypatch.setenv("DSA_TELEGRAM_BOT_TOKEN", TOKEN)
    for content in (b"A=1\n", b"A=1\nDSA_TELEGRAM_BOT_TOKEN=\n"):       # absent, and present but empty
        path = write(tmp_path, content)
        assert run(path) == 0
        assert path.read_bytes() == content + f"{NAME}={KEY}\n".encode()


def test_the_files_token_wins_over_the_environments(tmp_path, monkeypatch):
    monkeypatch.setenv("DSA_TELEGRAM_BOT_TOKEN", OTHER)
    path = write(tmp_path, f"DSA_TELEGRAM_BOT_TOKEN={TOKEN}\n".encode())
    assert run(path) == 0
    assert dotenv_values(path)[NAME] == KEY                             # the file is what compose gives the gateway


def test_the_default_env_file_is_the_one_split_reads(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("DS_AGENTS_HOME", str(tmp_path))
    (tmp_path / "app").mkdir()
    path = tmp_path / "app" / ".env"
    path.write_bytes(f"DSA_TELEGRAM_BOT_TOKEN={TOKEN}\n".encode())
    assert cli.main(["secrets", "initdata-key"]) == 0
    assert dotenv_values(path)[NAME] == KEY


# --- refusals: explicit, exit 2, the file untouched -----------------------------------------------------------------------------

def test_a_missing_token_exits_2_naming_the_variable_and_writes_nothing(tmp_path, capsys):
    before = f"A=1\n{NAME}={OTHER_KEY}\n".encode()
    path = write(tmp_path, before)
    assert run(path) == 2
    printed = capsys.readouterr()
    assert "DSA_TELEGRAM_BOT_TOKEN" in printed.err and printed.out == ""
    assert OTHER_KEY not in printed.err                                 # the key already there is not echoed either
    assert path.read_bytes() == before
    assert sorted(p.name for p in tmp_path.iterdir()) == [".env"]


def test_a_missing_env_file_exits_2_naming_the_file_and_creates_none(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("DSA_TELEGRAM_BOT_TOKEN", TOKEN)                 # even with a token: "in place" needs the file
    path = tmp_path / "nowhere" / ".env"
    assert run(path) == 2
    printed = capsys.readouterr()
    assert ".env" in printed.err and printed.out == ""
    assert not path.exists() and not path.parent.exists()
    assert secrets_in(printed.err, TOKEN) == []


def test_a_token_holding_a_line_break_is_refused(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("DSA_TELEGRAM_BOT_TOKEN", TOKEN + "\nX=1")       # an env file cannot have carried it: a paste error
    path = write(tmp_path, b"A=1\n")
    assert run(path) == 2
    printed = capsys.readouterr()
    assert "DSA_TELEGRAM_BOT_TOKEN" in printed.err and secrets_in(printed.err, TOKEN) == []
    assert path.read_bytes() == b"A=1\n"


def test_a_key_line_inside_a_multi_line_quoted_value_is_refused_and_nothing_is_written(tmp_path, capsys):
    """Such a line is part of another variable's value: rewriting it would change that variable and set no key."""
    before = f'NOTE="first\n{NAME}=inside the note\nlast"\nDSA_TELEGRAM_BOT_TOKEN={TOKEN}\n'.encode()
    path = write(tmp_path, before)
    assert dotenv_values(path)["NOTE"] == f"first\n{NAME}=inside the note\nlast" and NAME not in dotenv_values(path)
    assert run(path) == 2
    printed = capsys.readouterr()
    assert NAME in printed.err and printed.out == ""
    assert secrets_in(printed.err, TOKEN) == [] and "inside the note" not in printed.err
    assert path.read_bytes() == before
    assert sorted(p.name for p in tmp_path.iterdir()) == [".env"]


# --- atomic ---------------------------------------------------------------------------------------------------------------------

def test_the_file_is_swapped_in_from_a_temporary_file_beside_it(tmp_path, monkeypatch):
    path = write(tmp_path, BEFORE)
    real, seen = os.replace, []

    def recording(src, dst):
        seen.append((Path(src).parent, Path(dst), Path(src).read_bytes(), path.read_bytes()))
        real(src, dst)

    monkeypatch.setattr(cli_secrets.os, "replace", recording)
    assert run(path) == 0
    ((folder, target, staged, live),) = seen                            # one swap
    assert folder == tmp_path and target == path                        # the same directory: the same volume, so a rename
    assert staged == BEFORE + f"{NAME}={KEY}\n".encode()                # complete before the swap
    assert live == BEFORE                                               # and the live file whole until then


def test_a_failed_swap_leaves_the_file_as_it_was_and_no_temporary_file(tmp_path, monkeypatch, capsys):
    path = write(tmp_path, BEFORE)

    def refused(src, dst):
        raise PermissionError("the file is open elsewhere")

    monkeypatch.setattr(cli_secrets.os, "replace", refused)
    with pytest.raises(PermissionError):                                # raised, never swallowed
        run(path)
    assert path.read_bytes() == BEFORE
    assert sorted(p.name for p in tmp_path.iterdir()) == [".env"]
    printed = capsys.readouterr()
    assert secrets_in(printed.out + printed.err, TOKEN) == []


# --- it prints only the name ----------------------------------------------------------------------------------------------------

def test_it_prints_the_name_and_never_the_token_or_the_key(tmp_path, capsys, caplog):
    caplog.set_level(logging.DEBUG)
    path = write(tmp_path, BEFORE + f"{NAME}={OTHER_KEY}\n".encode())
    assert run(path) == 0
    printed = capsys.readouterr()
    assert NAME in printed.out and printed.err == ""
    logged = "\n".join([record.getMessage() for record in caplog.records] + [caplog.text])
    everything = printed.out + printed.err + logged
    assert secrets_in(everything, TOKEN, OTHER) == []                   # neither token, neither key, as text, hex or bytes
    shown = printed.out.replace(str(path), "").lower()
    assert not re.search(r"[0-9a-f]{16,}", shown)                       # no part of a key either
    for key in (KEY, OTHER_KEY):                                        # not even a short prefix or any 8 characters of one
        assert not [key[i:i + 8] for i in range(len(key) - 7) if key[i:i + 8] in shown]
    assert "quoted value" not in everything                             # nor any other line of the file


@pytest.mark.skipif(sys.platform == "win32", reason="Windows keeps only the read-only bit of a mode")
def test_the_swapped_in_file_is_private_mode_0600(tmp_path):
    path = write(tmp_path, BEFORE)
    os.chmod(path, 0o644)
    assert run(path) == 0
    assert (os.stat(path).st_mode & 0o777) == 0o600                     # as `split` writes .env.orchestrator


def test_the_refusals_print_no_value_either(tmp_path, capsys, caplog, monkeypatch):
    caplog.set_level(logging.DEBUG)
    monkeypatch.setenv("DSA_TELEGRAM_BOT_TOKEN", "")
    path = write(tmp_path, BEFORE.replace(TOKEN.encode(), b""))
    assert run(path) == 2
    printed = capsys.readouterr()
    assert secrets_in(printed.out + printed.err + caplog.text, TOKEN) == []
    assert "quoted value" not in printed.out + printed.err + caplog.text


def test_the_subcommand_is_listed_beside_split_and_logins(capsys):
    assert cli.main(["secrets", "--help"]) == 0
    listed = capsys.readouterr().out
    assert "initdata-key" in listed and "split" in listed and "logins" in listed
    assert "initdata-key" in (cli_secrets.__doc__ or "")                # the module docstring states the contract


# --- logins: dsa_api (§8.4) ---------------------------------------------------------------------------------------------------

PASSWORDS = {"DSA_DB_GATEWAY_PASSWORD": "gw-pw-g4te", "DSA_DB_ORCHESTRATOR_PASSWORD": "orch-pw-0rch",
             "DSA_DB_API_PASSWORD": "api-pw-4p1"}                       # stand-ins, as tests/test_secrets_split.py's
SCRAM = r"SCRAM-SHA-256\$4096:[A-Za-z0-9+/=]+\$[A-Za-z0-9+/=]+:[A-Za-z0-9+/=]+"


class Recording:
    """A connection whose `execute` records the statement's text instead of running it (tests/test_secrets_split.py's):
    `pgconn` is a real one, for `encrypt_password`, so the cluster-wide roles are never altered."""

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


def test_the_api_role_reads_its_password_from_its_own_name():
    assert cli_secrets.ROLES["dsa_api"] == "DSA_DB_API_PASSWORD"
    assert list(cli_secrets.ROLES) == ["dsa_gateway", "dsa_orchestrator", "dsa_api"]
    assert "dsa_api" in (cli_secrets.__doc__ or "") and "waits for M7" not in (cli_secrets.__doc__ or "")


@pytest.fixture
def logins_env(pg_dsn, monkeypatch):
    monkeypatch.setenv("DSA_DB_ADMIN_URL", pg_dsn)
    for name, value in PASSWORDS.items():
        monkeypatch.setenv(name, value)
    return pg_dsn


def test_logins_gives_dsa_api_its_login_with_a_scram_verifier_never_the_password(logins_env, monkeypatch, capsys):
    real_connect, recordings = psycopg.connect, []

    def recording(conninfo, **kw):
        recordings.append(Recording(real_connect(conninfo)))
        return recordings[-1]

    monkeypatch.setattr(cli_secrets.psycopg, "connect", recording)
    assert cli.main(["secrets", "logins"]) == 0
    (rec,) = recordings
    assert [s.split(" WITH ")[0] for s in rec.statements] == [
        'ALTER ROLE "dsa_gateway"', 'ALTER ROLE "dsa_orchestrator"', 'ALTER ROLE "dsa_api"']
    for statement in rec.statements:
        assert re.fullmatch(r'ALTER ROLE "\w+" WITH LOGIN PASSWORD \'' + SCRAM + "'", statement), statement
        assert all(value not in statement for value in PASSWORDS.values())
    printed = capsys.readouterr()
    assert printed.out == "dsa_gateway: login set\ndsa_orchestrator: login set\ndsa_api: login set\n"
    assert all(value not in printed.out + printed.err for value in PASSWORDS.values())


def test_logins_without_the_apis_password_exits_2_naming_it_and_connects_nowhere(monkeypatch, capsys):
    monkeypatch.setenv("DSA_DB_ADMIN_URL", "postgresql://dsa_admin@db.example.invalid:1/dsa")
    for name, value in PASSWORDS.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("DSA_DB_API_PASSWORD")

    def never(conninfo, **kw):
        raise AssertionError("no connection is opened before every password is there")

    with monkeypatch.context() as patch:                                # psycopg.connect is the one module's: undone at once
        patch.setattr(cli_secrets.psycopg, "connect", never)
        assert cli.main(["secrets", "logins"]) == 2                     # never a silent skip of the role
    printed = capsys.readouterr()
    assert "DSA_DB_API_PASSWORD" in printed.err and printed.out == ""
    assert all(value not in printed.err for value in PASSWORDS.values())
