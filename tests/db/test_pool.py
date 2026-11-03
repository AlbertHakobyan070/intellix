"""ds_agents.db.pool (docs/contracts/M1.md §5.1): conninfo from the environment, describe(), connect(), make_pool()."""
import pytest
from psycopg.conninfo import conninfo_to_dict

from ds_agents.db.pool import DbConfigError, connect, conninfo_from_env, describe, make_pool

PASSWORD = "s3cr3tpw"
KEEPALIVES = ("keepalives", "keepalives_idle", "keepalives_interval", "keepalives_count")


# --- conninfo_from_env --------------------------------------------------------------------------------------------------


def test_conninfo_from_env_returns_the_variable():
    url = f"postgresql://dsa_admin:{PASSWORD}@127.0.0.1:55432/dsa"
    assert conninfo_from_env(env={"DSA_DB_ADMIN_URL": url}) == url


def test_conninfo_from_env_reads_the_named_variable():
    env = {"DSA_DB_ADMIN_URL": "postgresql://admin@h/a", "DSA_DB_URL": "postgresql://svc@h/b"}
    assert conninfo_from_env("DSA_DB_URL", env) == "postgresql://svc@h/b"


@pytest.mark.parametrize("env", [{"PGHOST": "postgres"}, {"PGHOST": "postgres", "DSA_DB_ADMIN_URL": ""}])
def test_conninfo_from_env_is_empty_when_pghost_is_set(env):
    # libpq then reads PGHOST, PGPORT, PGUSER, PGPASSWORD and PGDATABASE itself: no URL is ever built from a password
    assert conninfo_from_env(env=env) == ""


def test_conninfo_from_env_prefers_the_variable_over_pghost():
    assert conninfo_from_env(env={"DSA_DB_ADMIN_URL": "postgresql://u@h/d", "PGHOST": "other"}) == "postgresql://u@h/d"


@pytest.mark.parametrize("env", [{}, {"DSA_DB_ADMIN_URL": ""}, {"PGHOST": "", "PGUSER": "u"}])
def test_conninfo_from_env_without_configuration_names_both_options(env):
    with pytest.raises(DbConfigError) as err:
        conninfo_from_env(env=env)
    assert "DSA_DB_ADMIN_URL" in str(err.value) and "PGHOST" in str(err.value)


def test_conninfo_from_env_names_the_variable_it_was_asked_for():
    with pytest.raises(DbConfigError, match="DSA_DB_URL"):
        conninfo_from_env("DSA_DB_URL", {})


def test_conninfo_from_env_defaults_to_os_environ(monkeypatch):
    monkeypatch.setenv("DSA_DB_ADMIN_URL", "postgresql://u@h/d")
    assert conninfo_from_env() == "postgresql://u@h/d"
    monkeypatch.delenv("DSA_DB_ADMIN_URL")
    with pytest.raises(DbConfigError):
        conninfo_from_env()
    monkeypatch.setenv("PGHOST", "postgres")
    assert conninfo_from_env() == ""


# --- describe -----------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("conninfo, expected", [
    (f"postgresql://dsa_admin:{PASSWORD}@127.0.0.1:55432/dsa", "dsa_admin@127.0.0.1:55432/dsa"),
    (f"postgres://dsa_admin:{PASSWORD}@db.example:5433/x?sslmode=require", "dsa_admin@db.example:5433/x"),
    (f"host=h port=5 user=u password={PASSWORD} dbname=d", "u@h:5/d"),
    (f"host=h port=5 user=u password='{PASSWORD} with space' dbname=d passfile=/x/pgpass", "u@h:5/d"),
    ("postgresql://u:p%40ss%2Fword@h:1/d", "u@h:1/d"),
])
def test_describe_is_user_host_port_dbname_without_the_password(conninfo, expected):
    assert describe(conninfo) == expected


def test_describe_of_an_empty_conninfo_comes_from_the_libpq_environment(monkeypatch):
    for name, value in {"PGUSER": "dsa_admin", "PGHOST": "postgres", "PGPORT": "5432", "PGDATABASE": "dsa",
                        "PGPASSWORD": PASSWORD}.items():
        monkeypatch.setenv(name, value)
    assert describe("") == "dsa_admin@postgres:5432/dsa"


def test_describe_fills_what_the_conninfo_lacks_from_the_environment(monkeypatch):
    monkeypatch.setenv("PGPORT", "6543")
    monkeypatch.setenv("PGUSER", "from_env")
    assert describe("host=h dbname=d") == "from_env@h:6543/d"
    assert describe("host=h dbname=d user=explicit port=1") == "explicit@h:1/d"


def test_describe_says_so_for_what_is_unknown():
    assert describe("") == "?@?:?/?"


# tests/test_cli_doctor.py's passwords (M0 review #25), unescaped in a URL: libpq ends the userinfo at the first '/' or '@' and
# reads the rest of the password as host, port and database name ('4321/Xy' and 'ab/cd' as "port/dbname", 'p@ss' as "ss@host")
SPLIT_PASSWORDS = ("4321/Xy", "ab/cd", "p@ss", "S3cr/et")


@pytest.mark.parametrize("conninfo", [
    f"postgresql://u:{PASSWORD}@[::1/db",           # libpq's own error message echoes the whole URI
    f"u:{PASSWORD}@h",
    f"postgresql://u:{PASSWORD}@h/db?bogus",
    f"postgresql://u:{PASSWORD}@h/db?a=%zz",
    *(f"postgresql://dsa_admin:{pw}@dbhost:5433/postgres" for pw in SPLIT_PASSWORDS),
    *(f"postgres://dsa_admin:{pw}@dbhost:5433/postgres?sslmode=require" for pw in SPLIT_PASSWORDS),
])
def test_describe_never_raises_and_never_echoes_a_malformed_conninfo(conninfo):
    assert describe(conninfo) == "<invalid conninfo>"


NAMED = "dsa_admin@dbhost:5433/postgres"


@pytest.mark.parametrize("conninfo, expected", [
    ("postgresql://dsa_admin:a?b#c@dbhost:5433/postgres", NAMED),              # libpq takes '?' and '#' as they are
    ("postgresql://dsa_admin:9999@dbhost:5433/postgres", NAMED),
    ("postgresql://dsa_admin:p:ss@dbhost:5433/postgres", NAMED),
    ("postgresql://dsa_admin:ab%2Fcd@dbhost:5433/postgres", NAMED),            # percent-encoded, as the message asks
    ("postgresql://dsa_admin:p%40ss@dbhost:5433/postgres", NAMED),
    ("postgresql://dbhost:5433/postgres", "?@dbhost:5433/postgres"),           # no userinfo at all
    ("host=dbhost port=5433 user=dsa_admin password=ab/cd dbname=postgres", NAMED),
    ("host=dbhost port=5433 user=dsa_admin password='p@ss w/rd' dbname=postgres", NAMED),
])
def test_describe_still_names_what_libpq_reads_correctly(conninfo, expected):
    assert describe(conninfo) == expected


# --- make_pool (no server needed) ---------------------------------------------------------------------------------------


async def test_make_pool_is_not_opened_and_carries_the_defaults():
    pool = make_pool(f"postgresql://u:{PASSWORD}@127.0.0.1:1/d", name="unit", min_size=2, max_size=5)
    assert pool.closed and pool.name == "unit" and (pool.min_size, pool.max_size) == (2, 5)
    params = conninfo_to_dict(pool.conninfo)
    assert params["connect_timeout"] == "10" and params["application_name"] == "unit"
    assert [params[k] for k in KEEPALIVES] == ["1", "30", "10", "3"]
    assert params["host"] == "127.0.0.1" and params["dbname"] == "d"             # the caller's conninfo is kept


async def test_make_pool_defaults_to_one_to_ten_connections():
    pool = make_pool("", name="unit")
    assert (pool.min_size, pool.max_size) == (1, 10) and pool.closed


# --- connect and make_pool against PostgreSQL (pg) ----------------------------------------------------------------------


async def test_connect_adds_the_defaults_and_application_name(pg_dsn):
    conn = await connect(pg_dsn)
    try:
        params = conn.info.get_parameters()
        assert params["connect_timeout"] == "10" and params["application_name"] == "dsa"
        assert [params[k] for k in KEEPALIVES] == ["1", "30", "10", "3"]
        assert conn.autocommit is False
        assert (await (await conn.execute("SHOW application_name")).fetchone())[0] == "dsa"
    finally:
        await conn.close()


async def test_connect_takes_autocommit_and_application_name(pg_dsn):
    conn = await connect(pg_dsn, autocommit=True, application_name="dsa-test")
    try:
        assert conn.autocommit is True
        assert (await (await conn.execute("SHOW application_name")).fetchone())[0] == "dsa-test"
    finally:
        await conn.close()


async def test_a_pool_opens_and_serves_connections(pg_dsn):
    pool = make_pool(pg_dsn, name="dsa-unit-pool", min_size=1, max_size=2)
    assert pool.closed
    await pool.open()
    try:
        await pool.wait(timeout=15)
        async with pool.connection() as conn:
            assert (await (await conn.execute("SHOW application_name")).fetchone())[0] == "dsa-unit-pool"
            assert conn.info.get_parameters()["keepalives_idle"] == "30"
    finally:
        await pool.close()
