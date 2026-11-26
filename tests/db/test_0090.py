"""Migration 0090 (docs/contracts/M6.md M6-D2, M6-D34, M6-D40, §19.3 row W0k-b2e): the M6 command kinds.

0090 rewrites `commands_kind_check` to every kind of `engine.commands.KINDS` (M7.md §12.1's rule): 0070's kinds plus
`resolve_conflict` and `pin_memory`. The hermetic tests read the SQL and `register_handler`. The `pg` test applies 0090 on a
database that already holds 0070-0081 (the live database: `db/migrate.py` applies a lower number after a higher one) and
compares the live CHECK with `KINDS`, so a list that drops a later kind fails (Q-9)."""
import re

import psycopg
import pytest
from psycopg import errors
from psycopg.types.json import Jsonb

from ds_agents.db.migrate import discover, migrate
from ds_agents.engine import commands
from ds_agents.engine.commands import KINDS, register_handler

M6_KINDS = ("resolve_conflict", "pin_memory")


def sql_0090() -> str:
    (found,) = [m for m in discover() if m.version == 90]
    assert found.name == "m6_commands"
    return found.sql


def kinds_in(check: str) -> set[str]:
    return set(re.findall(r"'([a-z_]+)'", check))


def test_kinds_equals_the_checks_list_and_holds_the_two_m6_kinds():
    assert sql_0090().count("DROP CONSTRAINT commands_kind_check") == 1
    (check,) = re.findall(r"ADD CONSTRAINT commands_kind_check\s+CHECK \((.*?)\);", sql_0090(), flags=re.S)
    assert kinds_in(check) == KINDS and set(M6_KINDS) < KINDS


@pytest.mark.parametrize("kind", M6_KINDS)
def test_register_handler_accepts_the_m6_kinds(monkeypatch, kind):
    registry: dict = {}
    monkeypatch.setattr(commands, "_HANDLERS", registry)

    async def handler(ctx, conn, row):
        raise AssertionError("not called")

    register_handler(kind, handler)
    assert registry == {kind: (handler, None)}


@pytest.mark.pg
def test_on_a_database_that_holds_0070_to_0081_the_check_is_kinds(pg_empty_dsn):
    migrate(pg_empty_dsn, [m for m in discover() if m.version != 90])
    assert migrate(pg_empty_dsn).applied == (90,)
    insert = "INSERT INTO core.commands (kind, payload, actor) VALUES (%s, %s, 'console:1')"
    with psycopg.connect(pg_empty_dsn, autocommit=True) as conn:
        (check,) = conn.execute("SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conname = 'commands_kind_check' "
                                "AND conrelid = 'core.commands'::regclass").fetchone()
        assert kinds_in(check) == KINDS
        for kind in M6_KINDS:
            conn.execute(insert, (kind, Jsonb({})))
        for kind in ("pin_memories", "resolve", ""):
            with pytest.raises(errors.CheckViolation):
                conn.execute(insert, (kind, Jsonb({})))


@pytest.mark.pg
def test_a_fresh_migrate_accepts_every_kind(pg_empty_dsn):
    """Review W33-A4: 0062 ran before 0070 on a fresh migrate, and 0070 rebuilt the CHECK with only its kinds; hence 0090 (L-164)."""
    migrate(pg_empty_dsn)
    refused = []
    with psycopg.connect(pg_empty_dsn, autocommit=True) as conn:
        for kind in sorted(KINDS):
            try:
                conn.execute("INSERT INTO core.commands (kind, payload, actor) VALUES (%s, %s, 'console:1')", (kind, Jsonb({})))
            except errors.CheckViolation:
                refused.append(kind)
    assert refused == []
