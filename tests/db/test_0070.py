"""Migration 0070 (docs/contracts/M7.md §12.1; W0g's acceptance, §13): the console's columns, grants and command kinds.

The hermetic tests read the SQL: it is the contract's block, and its CHECK's list is `engine.commands.KINDS` less 0090's two
kinds (M6.md §19.3). The `pg` tests run on the migrated clone, as each service role (`SET ROLE`): `dsa_api` gains no right (it
never revokes, §2.5), the gateway reads five columns of `core.sessions` and updates two (`/logout`, §8.7) and reads
`core.plan_revisions` (`/team`, §9.4)."""
import re
from pathlib import Path

import psycopg
import pytest
from psycopg import errors
from psycopg.types.json import Jsonb

from ds_agents.db.migrate import discover
from ds_agents.engine.commands import KINDS

CONTRACT = Path(__file__).resolve().parent.parent.parent / "docs" / "contracts" / "M7.md"
NEW_KINDS = ("set_project", "send_artifact")
M6_KINDS = ("resolve_conflict", "pin_memory")          # 0090 (test_0090.py)
SHA = "c" * 64


def sql_0070() -> str:
    (found,) = [m for m in discover() if m.version == 70]
    assert found.name == "console"
    return found.sql


def kinds_in(check: str) -> set[str]:
    return set(re.findall(r"'([a-z_]+)'", check))


def test_the_migration_is_the_contracts_block():
    (block,) = re.findall(r"```sql\n(-- 0070_console\.sql.*?)```", CONTRACT.read_text(encoding="utf-8"), flags=re.S)
    assert sql_0070() == block


def test_kinds_equals_the_checks_list():
    (check,) = re.findall(r"ADD CONSTRAINT commands_kind_check\s+CHECK \((.*?)\);", sql_0070(), flags=re.S)
    assert kinds_in(check) == KINDS - set(M6_KINDS) and set(NEW_KINDS) < KINDS   # 0090 adds the M6 kinds (M6.md §19.3)


@pytest.fixture()
def admin(pg_dsn):
    with psycopg.connect(pg_dsn, autocommit=True) as conn:
        yield conn


@pytest.fixture()
def as_role(pg_dsn):
    opened = []

    def connect(role: str) -> psycopg.Connection:
        conn = psycopg.connect(pg_dsn, autocommit=True)
        opened.append(conn)
        conn.execute(f"SET ROLE {role}")
        return conn

    yield connect
    for conn in opened:
        conn.close()


def column(conn, table: str, name: str) -> tuple[str, str, str | None]:
    return conn.execute(
        "SELECT data_type, is_nullable, column_default FROM information_schema.columns "
        "WHERE table_schema = 'core' AND table_name = %s AND column_name = %s", (table, name)).fetchone()


@pytest.mark.pg
def test_the_new_columns_are_nullable_and_local_defaults_to_false(admin):
    assert column(admin, "sessions", "revoked_at") == ("timestamp with time zone", "YES", None)
    assert column(admin, "sessions", "local") == ("boolean", "NO", "false")
    assert column(admin, "gates", "hidden_at") == ("timestamp with time zone", "YES", None)
    assert column(admin, "questions", "hidden_at") == ("timestamp with time zone", "YES", None)


@pytest.mark.pg
def test_dsa_api_inserts_a_local_session_reads_revoked_at_and_cannot_update(admin, as_role):
    api = as_role("dsa_api")
    insert = "INSERT INTO core.sessions (token_sha256, user_id, expires_at{}) VALUES (%s, 1, now() + interval '1 hour'{})"
    api.execute(insert.format("", ""), ("a" * 64,))                        # local defaults to false
    api.execute(insert.format(", local", ", true"), ("b" * 64,))           # S3-4: the api writes local
    rows = api.execute("SELECT token_sha256, local, revoked, revoked_at FROM core.sessions ORDER BY token_sha256").fetchall()
    assert rows == [("a" * 64, False, False, None), ("b" * 64, True, False, None)]
    for sql in ("UPDATE core.sessions SET revoked = true", "UPDATE core.sessions SET revoked_at = now()",
                "UPDATE core.sessions SET local = true", "DELETE FROM core.sessions"):
        with pytest.raises(errors.InsufficientPrivilege):
            api.execute(sql)
    assert admin.execute("SELECT count(*) FROM core.sessions WHERE revoked OR revoked_at IS NOT NULL").fetchone() == (0,)


@pytest.mark.pg
def test_the_gateway_reads_only_its_five_session_columns_and_updates_only_the_two_marks(admin, as_role):
    admin.execute("INSERT INTO core.sessions (token_sha256, user_id, expires_at, local) "
                  "VALUES (%s, 7, now() + interval '1 hour', true)", (SHA,))
    gateway = as_role("dsa_gateway")
    assert gateway.execute("SELECT user_id, revoked, revoked_at, created_at IS NOT NULL, expires_at > now() "
                           "FROM core.sessions").fetchall() == [(7, False, None, True, True)]
    for sql in ("SELECT token_sha256 FROM core.sessions", "SELECT local FROM core.sessions", "SELECT * FROM core.sessions",
                "SELECT count(*) FROM core.sessions WHERE token_sha256 = 'x'"):
        with pytest.raises(errors.InsufficientPrivilege):
            gateway.execute(sql)
    done = gateway.execute("UPDATE core.sessions SET revoked = true, revoked_at = now() WHERE user_id = 7 AND NOT revoked")
    assert done.rowcount == 1                                              # /logout (§8.7)
    for sql in ("UPDATE core.sessions SET expires_at = now() + interval '1 year'", "UPDATE core.sessions SET local = false",
                "UPDATE core.sessions SET user_id = 8", "UPDATE core.sessions SET token_sha256 = 'x'",
                "DELETE FROM core.sessions",
                "INSERT INTO core.sessions (token_sha256, user_id, expires_at) VALUES ('x', 7, now())"):
        with pytest.raises(errors.InsufficientPrivilege):
            gateway.execute(sql)
    assert admin.execute("SELECT token_sha256, user_id, local, revoked, revoked_at IS NOT NULL, expires_at < now() + "
                         "interval '2 hours' FROM core.sessions").fetchall() == [(SHA, 7, True, True, True, True)]


@pytest.mark.pg
def test_the_gateway_reads_plan_revisions_and_writes_nothing_there(as_role):
    gateway = as_role("dsa_gateway")
    assert gateway.execute("SELECT count(*) FROM core.plan_revisions").fetchone() == (0,)      # /team (§9.4)
    with pytest.raises(errors.InsufficientPrivilege):
        gateway.execute("DELETE FROM core.plan_revisions")


def rights(conn, role: str, table: str) -> tuple[set[str], set[tuple[str, str]]]:
    """A role's rights on a table, from the privilege catalogue: the table-wide ones, and (privilege, column) for each
    column the role may use, table-wide or by a column grant."""
    wide = conn.execute("SELECT p FROM unnest(ARRAY['SELECT','INSERT','UPDATE','DELETE','TRUNCATE','REFERENCES','TRIGGER']) p "
                        "WHERE has_table_privilege(%s::name, %s::text, p)", (role, table)).fetchall()
    cols = conn.execute("SELECT p, attname::text FROM pg_attribute, unnest(ARRAY['SELECT','INSERT','UPDATE','REFERENCES']) p "
                        "WHERE attrelid = %s::regclass AND attnum > 0 AND NOT attisdropped "
                        "AND has_column_privilege(%s::name, %s::text, attname, p)", (table, role, table)).fetchall()
    return {p for (p,) in wide}, set(cols)


@pytest.mark.pg
def test_the_catalogue_holds_exactly_the_grants_of_0001_to_0070_on_sessions_and_plan_revisions(admin):
    """The whole grant, not sample statements: a later migration that widens one (S3-4: the api never updates a session;
    the gateway marks a logout and nothing else) fails here."""
    columns = {"token_sha256", "user_id", "created_at", "expires_at", "revoked", "revoked_at", "local"}
    wide, cols = rights(admin, "dsa_api", "core.sessions")
    assert wide == {"SELECT", "INSERT"}                                    # 0004_roles_grants.sql:28, :30
    assert cols == {(p, c) for p in ("SELECT", "INSERT") for c in columns}
    wide, cols = rights(admin, "dsa_gateway", "core.sessions")
    assert wide == set()
    assert cols == ({("SELECT", c) for c in ("user_id", "created_at", "expires_at", "revoked", "revoked_at")}
                    | {("UPDATE", "revoked"), ("UPDATE", "revoked_at")})
    wide, cols = rights(admin, "dsa_gateway", "core.plan_revisions")
    assert wide == {"SELECT"} and {p for p, _ in cols} == {"SELECT"}


@pytest.mark.pg
def test_the_check_takes_the_two_new_kinds_refuses_an_unknown_one_and_lists_kinds(admin):
    insert = "INSERT INTO core.commands (kind, payload, actor) VALUES (%s, %s, 'console:1')"
    for kind in NEW_KINDS:
        admin.execute(insert, (kind, Jsonb({})))
    for kind in ("set_projects", "upload", ""):
        with pytest.raises(errors.CheckViolation):
            admin.execute(insert, (kind, Jsonb({})))
    assert sorted(k for (k,) in admin.execute("SELECT kind FROM core.commands").fetchall()) == sorted(NEW_KINDS)
    (check,) = admin.execute("SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conname = 'commands_kind_check' "
                             "AND conrelid = 'core.commands'::regclass").fetchone()
    assert kinds_in(check) == KINDS                            # 0090 runs after 0070 (L-164)
