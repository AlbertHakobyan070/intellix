"""Migration 0072 (docs/contracts/M7.md §32.9; ADR-0018 2.4): the event kind `data.rows_viewed`, its index and
`core.record_rows_viewed`, the one function the api may call to write (§32.12 ruling 1).

The hermetic tests read the SQL: it is the contract's block verbatim (the contract amended 2026-11-26, wave 25b: the
piece `M7u`, because `core.event_kinds.since` is `CHECK (since ~ '^M[0-9]+[a-z]?$')` (0001_core_tables.sql:84), and the
guard that refuses a NULL argument, since in SQL `NULL !~ x` and `NULL < 1` are NULL, which PL/pgSQL's IF reads as
false, and a run that is not the project's, ruling 1's audit). The `pg` tests run on the migrated
clone: the function writes the event with the contract's data, actor and summary; it refuses a bad hash, a count below one,
a NULL argument and another project's run; only `dsa_api` (and the owner) may execute it, never `dsa_gateway` or PUBLIC."""
import json
import re
from pathlib import Path

import psycopg
import pytest
from psycopg import errors

from ds_agents.db.migrate import discover
from ds_agents.events.kinds import load_event_kinds

ROOT = Path(__file__).resolve().parent.parent.parent
CONTRACT = ROOT / "docs" / "contracts" / "M7.md"
KINDS = ROOT / "src" / "ds_agents" / "events" / "kinds.d"
SINCE = re.compile(r"^M[0-9]+[a-z]?$")              # core.event_kinds.since's CHECK (0001_core_tables.sql:84)
RUN = "run_01JCX8Z4M6Q9R2T5V7W0Y3A1BE"
SHA = "a" * 64
GUARD = ("    IF p_run IS NULL OR p_project IS NULL OR p_sha256 IS NULL OR p_n IS NULL OR p_owner IS NULL\n"
         "       OR p_sha256 !~ '^[0-9a-f]{64}$' OR p_n < 1\n"
         "       OR NOT EXISTS (SELECT 1 FROM core.runs WHERE id = p_run AND project_id = p_project) THEN\n"
         "        RAISE EXCEPTION 'record_rows_viewed: bad argument';\n"
         "    END IF;\n")


def sql_0072() -> str:
    (found,) = [m for m in discover() if m.version == 72]
    assert found.name == "rows_viewed"
    return found.sql


def test_the_migration_is_the_contracts_block_with_the_piece_the_check_admits_and_the_null_safe_guard():
    (block,) = re.findall(r"```sql\n(-- 0072_rows_viewed\.sql.*?)```", CONTRACT.read_text(encoding="utf-8"), flags=re.S)
    assert block.count(GUARD) == 1
    assert sql_0072() == block


def test_the_contract_names_the_piece_the_check_admits():
    assert "M7ux" not in CONTRACT.read_text(encoding="utf-8")


def test_the_guard_refuses_every_null_argument_and_another_projects_run():
    guard = " ".join(sql_0072().split())
    for argument in ("p_run", "p_project", "p_sha256", "p_n", "p_owner"):
        assert f"{argument} IS NULL OR" in guard, argument
    assert "OR NOT EXISTS (SELECT 1 FROM core.runs WHERE id = p_run AND project_id = p_project) THEN" in guard


def test_the_kinds_file_names_this_migration_and_its_one_kind():
    document = json.loads((KINDS / "M7u.json").read_text(encoding="utf-8"))
    assert document == {"piece": "M7u", "migration": "0072_rows_viewed.sql", "kinds": ["data.rows_viewed"]}
    assert load_event_kinds()["data.rows_viewed"] == "M7u"
    assert "VALUES ('data.rows_viewed', 'M7u')" in sql_0072()


def test_every_piece_of_kinds_d_passes_the_since_check():
    # the guard that would have caught `M7ux`: a piece the CHECK refuses makes its migration fail at apply
    assert sorted(p for p in set(load_event_kinds().values()) if not SINCE.fullmatch(p)) == []


def test_the_function_is_a_security_definer_granted_to_dsa_api_only():
    sql = sql_0072()
    assert "SECURITY DEFINER SET search_path = pg_catalog, pg_temp" in sql
    assert "REVOKE ALL ON FUNCTION core.record_rows_viewed(text, text, text, integer, bigint) FROM PUBLIC;" in sql
    grants = re.findall(r"GRANT .*", sql)
    assert grants == ["GRANT EXECUTE ON FUNCTION core.record_rows_viewed(text, text, text, integer, bigint) TO dsa_api;"]


# --- on the migrated clone ---------------------------------------------------------------------------------------------------


@pytest.fixture()
def admin(pg_dsn):
    with psycopg.connect(pg_dsn, autocommit=True) as conn:
        conn.execute("INSERT INTO core.runs (id, project_id, tier, status, title, request, origin, data_policy, engines_profile) "
                     "VALUES (%s, 'chat', 'T1', 'running', 'T', '{}', 'telegram', 'cloud_ok', 'p')", (RUN,))
        yield conn


def as_role(dsn: str, role: str) -> psycopg.Connection:
    conn = psycopg.connect(dsn, autocommit=True)
    conn.execute(f"SET ROLE {role}")
    return conn


RECORD = "SELECT core.record_rows_viewed(%s, %s, %s, %s, %s)"


@pytest.mark.pg
def test_the_function_appends_the_event_as_the_contract_has_it(admin, pg_dsn):
    with as_role(pg_dsn, "dsa_api") as api:
        seq = api.execute(RECORD, (RUN, "chat", SHA, 20, 4242)).fetchone()[0]
    row = admin.execute("SELECT kind, actor, level, summary, data FROM core.events WHERE run_id = %s AND seq = %s",
                        (RUN, seq)).fetchone()
    assert row == ("data.rows_viewed", "owner:4242", "info", "rows viewed",
                   {"project_id": "chat", "sha256": SHA, "n_rows_shown": 20})


@pytest.mark.pg
@pytest.mark.parametrize("run, project, sha, n, owner", [
    (RUN, "chat", "A" * 64, 1, 1), (RUN, "chat", "a" * 63, 1, 1), (RUN, "chat", SHA, 0, 1),
    (None, "chat", SHA, 1, 1), (RUN, None, SHA, 1, 1), (RUN, "chat", None, 1, 1), (RUN, "chat", SHA, None, 1),
    (RUN, "chat", SHA, 1, None), (RUN, "other", SHA, 1, 1)])
def test_a_bad_hash_a_count_below_one_a_null_or_another_projects_run_is_refused(admin, run, project, sha, n, owner):
    with pytest.raises(errors.RaiseException, match="record_rows_viewed: bad argument"):
        admin.execute(RECORD, (run, project, sha, n, owner))
    assert admin.execute("SELECT count(*) FROM core.events WHERE kind = 'data.rows_viewed'").fetchone() == (0,)


@pytest.mark.pg
def test_the_gateway_may_not_execute_it_and_the_api_may_not_append_any_other_event(admin, pg_dsn):
    with as_role(pg_dsn, "dsa_gateway") as gateway:
        with pytest.raises(errors.InsufficientPrivilege):
            gateway.execute(RECORD, (RUN, "chat", SHA, 1, 1))
    with as_role(pg_dsn, "dsa_api") as api:
        with pytest.raises(errors.InsufficientPrivilege):
            api.execute("SELECT core.append_event(%s, 'run.started', 'system', '{}'::jsonb)", (RUN,))
    assert admin.execute("SELECT count(*) FROM core.events").fetchone() == (0,)
