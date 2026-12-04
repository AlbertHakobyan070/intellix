"""Migration 0071 (docs/contracts/M7.md §32.2; ADR-0018 1.1): `core.questions.ask`, what a question asks.

The hermetic tests read the SQL: it is the contract's block. The `pg` tests run on the migrated clone: the column is a nullable
jsonb with no default (an existing row keeps null, no backfill), its CHECK takes null or an object whose `kind` is `param` or
`step_failed`, and both readers of `core.questions` (`dsa_api`, `dsa_gateway`) read it through their table-wide grants."""
import re
from pathlib import Path

import psycopg
import pytest
from psycopg import errors
from psycopg.types.json import Jsonb

from ds_agents.db.migrate import discover

CONTRACT = Path(__file__).resolve().parent.parent.parent / "docs" / "contracts" / "M7.md"
RUN = "run_01JCX8Z4M6Q9R2T5V7W0Y3A1BD"


def sql_0071() -> str:
    (found,) = [m for m in discover() if m.version == 71]
    assert found.name == "question_ask"
    return found.sql


def test_the_migration_is_the_contracts_block():
    (block,) = re.findall(r"```sql\n(-- 0071_question_ask\.sql.*?)```", CONTRACT.read_text(encoding="utf-8"), flags=re.S)
    assert sql_0071() == block


@pytest.fixture()
def admin(pg_dsn):
    with psycopg.connect(pg_dsn, autocommit=True) as conn:
        conn.execute("INSERT INTO core.runs (id, project_id, tier, status, title, request, origin, data_policy, engines_profile) "
                     "VALUES (%s, 'chat', 'T1', 'running', 'T', '{}', 'telegram', 'cloud_ok', 'p')", (RUN,))
        yield conn


def insert(conn, n: int, ask) -> None:
    conn.execute("INSERT INTO core.questions (id, batch_id, run_id, question, ask) VALUES (%s, 'b_x', %s, 'q?', %s)",
                 (f"q_{n:026d}", RUN, ask))


@pytest.mark.pg
def test_the_column_is_a_nullable_jsonb_without_a_default(admin):
    assert admin.execute(
        "SELECT data_type, is_nullable, column_default FROM information_schema.columns "
        "WHERE table_schema = 'core' AND table_name = 'questions' AND column_name = 'ask'").fetchone() == ("jsonb", "YES", None)
    admin.execute("INSERT INTO core.questions (id, batch_id, run_id, question) VALUES (%s, 'b_x', %s, 'q?')",
                  (f"q_{9:026d}", RUN))
    assert admin.execute("SELECT ask FROM core.questions").fetchone() == (None,)


@pytest.mark.pg
def test_the_check_takes_null_and_the_two_kinds_and_refuses_anything_else(admin):
    insert(admin, 1, None)
    insert(admin, 2, Jsonb({"kind": "param", "cookbook": "stats.ab_test"}))
    insert(admin, 3, Jsonb({"kind": "step_failed", "step_id": "t.a"}))
    # an object with no `kind` passes: `NULL IN (...)` is NULL, which a CHECK lets through (the frozen block; reported)
    for n, bad in enumerate((Jsonb({"kind": "gate"}), Jsonb(["param"]), Jsonb("param")), start=4):
        with pytest.raises(errors.CheckViolation):
            insert(admin, n, bad)
    assert admin.execute("SELECT count(*) FROM core.questions").fetchone() == (3,)


@pytest.mark.pg
@pytest.mark.parametrize("role", ["dsa_api", "dsa_gateway"])
def test_the_api_and_the_gateway_read_the_column(admin, pg_dsn, role):
    insert(admin, 1, Jsonb({"kind": "step_failed", "step_id": "t.a"}))
    with psycopg.connect(pg_dsn, autocommit=True) as conn:
        conn.execute(f"SET ROLE {role}")
        assert conn.execute("SELECT ask ->> 'kind' FROM core.questions").fetchone() == ("step_failed",)
