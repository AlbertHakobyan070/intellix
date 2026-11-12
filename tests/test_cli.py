"""The dsa CLI (docs/contracts/M1.md §10.1, §5.2): --version, the ds_agents.cli_* loader, `dsa db migrate` exit codes and the
rule that no conninfo reaches any output. `dsa doctor` itself is tested in tests/health/test_doctor.py (M2a moved M0's
test_cli_doctor.py there)."""
import hashlib
import importlib
import sys
from importlib import metadata

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict

import ds_agents
from ds_agents import cli
from ds_agents.db import migrate as runner
from ds_agents.db.migrate import Migration, discover
from ds_agents.db.pool import describe

PASSWORD = "s3cr3tpw"
UNREACHABLE = f"postgresql://dsa_admin:{PASSWORD}@127.0.0.1:1/dsa?connect_timeout=2"     # a refused connection takes the timeout


def run(argv, capsys):
    code = cli.main(argv)
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def shows_passfile(dsn, text):
    """Whether `text` names the DSN's passfile. CI's Postgres trusts its clients, so its DSN has no passfile to leak."""
    passfile = conninfo_to_dict(dsn).get("passfile")
    return passfile is not None and passfile in text


# --- --version ----------------------------------------------------------------------------------------------------------


def test_version_prints_dsa_and_the_distribution_version(capsys):
    assert run(["--version"], capsys) == (0, f"dsa {metadata.version('ds-agents')}\n", "")


# --- the loader ---------------------------------------------------------------------------------------------------------


@pytest.fixture
def cli_dirs(tmp_path, monkeypatch):
    """Two folders on ds_agents.__path__ (so a module in one can be listed before a lower name in the other) and a cleanup of
    whatever the test imported from them."""
    dirs = [tmp_path / "one", tmp_path / "two"]
    for folder in dirs:
        folder.mkdir()
    monkeypatch.setattr(ds_agents, "__path__", [*ds_agents.__path__, *map(str, dirs)])
    before = set(sys.modules)
    yield dirs
    for name in set(sys.modules) - before:
        if name.startswith("ds_agents."):
            del sys.modules[name]
    vars(ds_agents).pop("_registered", None)


def write_module(folder, name, body):
    (folder / f"{name}.py").write_text(body, encoding="utf-8")
    importlib.invalidate_caches()


def command_module(command, code):
    return (
        "import ds_agents\n\n\n"
        "def register(subparsers):\n"
        "    vars(ds_agents).setdefault('_registered', []).append(__name__)\n"
        f"    subparsers.add_parser({command!r}).set_defaults(func=lambda args: {code})\n"
    )


def test_every_cli_module_is_imported_in_name_order_and_registers_its_commands(cli_dirs):
    one, two = cli_dirs
    write_module(one, "cli_zzz", command_module("zzz", 7))               # listed first, sorted last
    write_module(two, "cli_aaa", command_module("aaa", 3))
    assert cli.main(["zzz"]) == 7
    assert ds_agents._registered == ["ds_agents.cli_aaa", "ds_agents.cli_zzz"]
    assert cli.main(["aaa"]) == 3


def test_the_real_commands_are_registered_next_to_doctor(capsys):
    code, out, err = run(["db", "migrate", "--help"], capsys)
    assert code == 0 and "migrate" in out and err == ""


def test_a_cli_module_that_fails_to_import_stops_the_cli(cli_dirs):
    write_module(cli_dirs[0], "cli_broken", "raise ImportError('broken on purpose')\n")
    with pytest.raises(ImportError, match="broken on purpose"):
        cli.main(["doctor", "--only", "python"])


def test_a_cli_module_without_register_is_an_error_not_a_skipped_command(cli_dirs):
    write_module(cli_dirs[0], "cli_noreg", "X = 1\n")
    with pytest.raises(AttributeError, match="register"):
        cli.main(["doctor", "--only", "python"])


def test_only_modules_named_cli_underscore_are_imported(cli_dirs, capsys):
    write_module(cli_dirs[0], "cli", "raise RuntimeError('not a command module')\n")
    write_module(cli_dirs[0], "clix", "raise RuntimeError('not a command module')\n")
    write_module(cli_dirs[1], "other", "raise RuntimeError('not a command module')\n")
    code, out, _ = run(["doctor", "--only", "python"], capsys)
    assert code == 0 and out.startswith("python")


# --- dsa db migrate: configuration and arguments (exit 2) ---------------------------------------------------------------


def test_migrate_without_configuration_exits_2_and_names_both_options(capsys):
    code, out, err = run(["db", "migrate"], capsys)
    assert code == 2 and out == "" and "DSA_DB_ADMIN_URL" in err and "PGHOST" in err


@pytest.mark.parametrize("argv", [["db"], ["db", "nope"], ["db", "migrate", "--nope"], ["db", "migrate", "extra"]])
def test_migrate_with_bad_arguments_exits_2(argv, capsys):
    code, out, err = run(argv, capsys)
    assert code == 2 and out == "" and err


# --- dsa db migrate against PostgreSQL ----------------------------------------------------------------------------------


def test_migrate_lists_what_it_applied_then_has_nothing_to_apply(pg_template, pg_empty_dsn, monkeypatch, capsys):
    monkeypatch.setenv("DSA_DB_ADMIN_URL", pg_empty_dsn)
    code, out, err = run(["db", "migrate"], capsys)
    assert code == 0 and err == ""
    assert out.splitlines() == [f"applied {m.version:04d}_{m.name}" for m in discover()]
    assert run(["db", "migrate"], capsys) == (0, "nothing to apply\n", "")
    assert pg_empty_dsn not in out and not shows_passfile(pg_empty_dsn, out)


def test_migrate_reads_the_libpq_environment_when_there_is_no_url(pg_template, pg_empty_dsn, monkeypatch, capsys):
    # what the compose `migrate` container does: PGHOST and friends, no URL (M1-D18); PGPASSFILE stands in for PGPASSWORD here
    params = conninfo_to_dict(pg_empty_dsn)
    env_names = {"PGHOST": "host", "PGPORT": "port", "PGUSER": "user", "PGDATABASE": "dbname", "PGPASSFILE": "passfile"}
    for name, key in env_names.items():
        if key in params:
            monkeypatch.setenv(name, str(params[key]))
    code, out, err = run(["db", "migrate"], capsys)
    assert code == 0 and err == "" and len(out.splitlines()) == len(discover())


def test_migrate_marks_a_file_applied_out_of_order(pg_empty_dsn, monkeypatch, capsys):
    def mig(version, name):
        sql = f"CREATE TABLE core.t_{name} (x int);"
        return Migration(version, name, hashlib.sha256(sql.encode()).hexdigest(), sql)

    a, b, c = mig(1, "a"), mig(2, "b"), mig(3, "c")
    runner.migrate(pg_empty_dsn, [a, c])
    monkeypatch.setattr(runner, "discover", lambda: (a, b, c))
    monkeypatch.setenv("DSA_DB_ADMIN_URL", pg_empty_dsn)
    assert run(["db", "migrate"], capsys) == (0, "applied 0002_b (out of order)\n", "")


def test_migrate_exits_1_naming_the_version_on_a_checksum_mismatch(pg_template, pg_empty_dsn, monkeypatch, capsys):
    monkeypatch.setenv("DSA_DB_ADMIN_URL", pg_empty_dsn)
    assert run(["db", "migrate"], capsys)[0] == 0
    with psycopg.connect(pg_empty_dsn, autocommit=True) as conn:
        conn.execute("UPDATE core.schema_migrations SET sha256 = repeat('0', 64) WHERE version = 3")
    code, out, err = run(["db", "migrate"], capsys)
    assert code == 1 and out == "" and "0003_triggers" in err
    assert pg_empty_dsn not in err and not shows_passfile(pg_empty_dsn, err)


def test_migrate_exits_1_with_the_sqlstate_when_a_file_fails(pg_empty_dsn, monkeypatch, capsys):
    bad = Migration(1, "bad", hashlib.sha256(b"SELECT 1/0;").hexdigest(), "SELECT 1/0;")
    monkeypatch.setattr(runner, "discover", lambda: (bad,))
    monkeypatch.setenv("DSA_DB_ADMIN_URL", pg_empty_dsn)
    code, out, err = run(["db", "migrate"], capsys)
    assert code == 1 and out == "" and "0001_bad" in err and "22012" in err


def test_migrate_exits_1_on_a_bad_migration_file(monkeypatch, capsys):
    def broken():
        raise runner.MigrationFileError("notes.txt: not a migration file name")

    monkeypatch.setattr(runner, "discover", broken)
    monkeypatch.setenv("DSA_DB_ADMIN_URL", UNREACHABLE)
    code, out, err = run(["db", "migrate"], capsys)
    assert code == 1 and out == "" and "notes.txt" in err and PASSWORD not in err


# --- no conninfo in any output ------------------------------------------------------------------------------------------


def test_a_connection_error_exits_1_and_shows_neither_the_url_nor_the_password(monkeypatch, capsys):
    monkeypatch.setenv("DSA_DB_ADMIN_URL", UNREACHABLE)
    code, out, err = run(["db", "migrate"], capsys)
    assert code == 1 and out == ""
    assert "dsa_admin@127.0.0.1:1/dsa" in err                            # describe(): user, host, port, database
    assert PASSWORD not in out + err and UNREACHABLE not in out + err


def test_a_connection_error_through_the_libpq_environment_shows_no_password(monkeypatch, capsys):
    for name, value in {"PGHOST": "127.0.0.1", "PGPORT": "1", "PGUSER": "dsa_admin", "PGDATABASE": "dsa",
                        "PGPASSWORD": PASSWORD, "PGCONNECT_TIMEOUT": "2"}.items():
        monkeypatch.setenv(name, value)
    code, out, err = run(["db", "migrate"], capsys)
    assert code == 1 and out == "" and "dsa_admin@127.0.0.1:1/dsa" in err and PASSWORD not in out + err


# the doctor tests' passwords (tests/health/test_doctor.py, M0 review #25), unescaped in a URL: libpq ends the userinfo at
# the first '/' or '@' and reads the rest of the password as host, port and database name, which its connection error then names
SPLIT_PASSWORDS = ("4321/Xy", "ab/cd", "p@ss", "S3cr/et")
NOT_A_URL = "dsa db migrate: DSA_DB_ADMIN_URL is not a valid PostgreSQL URL (percent-encode / ? # @ in the password)\n"


@pytest.mark.parametrize("url", [
    f"postgresql://u:{PASSWORD}@[::1/db",             # libpq's own error message echoes the whole URI
    f"postgresql://u:{PASSWORD}@h/db?bogus=1",
    f"u:{PASSWORD}@h",
    *(f"postgresql://dsa_admin:{pw}@127.0.0.1:1/dsa" for pw in SPLIT_PASSWORDS),
    *(f"postgres://dsa_admin:{pw}@db.example:5433/postgres?sslmode=require" for pw in SPLIT_PASSWORDS),
])
def test_a_malformed_url_exits_1_without_echoing_any_part_of_it(url, monkeypatch, capsys):
    """Refused with a fixed message before anything connects: whatever libpq made of the URL would reach its error message."""
    def connected(*args, **kwargs):
        pytest.fail("a malformed URL must not be handed to libpq")

    monkeypatch.setattr(runner, "migrate", connected)
    monkeypatch.setenv("DSA_DB_ADMIN_URL", url)
    assert run(["db", "migrate"], capsys) == (1, "", NOT_A_URL)


def test_a_server_error_that_is_no_migration_failure_exits_1_with_its_class_and_text_and_no_conninfo(
        pg_empty_dsn, monkeypatch, capsys):
    def divide_by_zero(conninfo, migrations=None):
        with psycopg.connect(conninfo) as conn:
            conn.execute("SELECT 1/0")

    monkeypatch.setattr(runner, "migrate", divide_by_zero)
    monkeypatch.setenv("DSA_DB_ADMIN_URL", pg_empty_dsn)
    code, out, err = run(["db", "migrate"], capsys)
    assert code == 1 and out == "" and err.endswith(": DivisionByZero (22012): division by zero\n")
    assert f"database error on {describe(pg_empty_dsn)}: " in err and not shows_passfile(pg_empty_dsn, err)
