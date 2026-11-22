"""Migration 0061 (docs/contracts/M6.md §8.2; W0k-a's acceptance, §13): `core.memory_episodes` and its full-text index.

`pg` tests: it applies on a database that already holds 0070 and on one that does not; the CHECKs refuse an unknown episode kind,
a summary that disagrees with its status, a bad id and an unknown data policy; the generated `search` column finds a title word
and a fact value with the `simple` configuration (no stemming); `dsa_gateway` cannot read the table."""

import psycopg
import pytest
from psycopg import errors
from psycopg.types.json import Jsonb

from ds_agents.db.migrate import discover, migrate

RUN = "run_01JC000000000000000000000A"
ID = "ep_" + "a" * 26
INSERT = ("INSERT INTO core.memory_episodes (id, project_id, run_id, kind, key, title, facts, summary, summary_status, "
          "data_policy) "
          "VALUES (%s, 'demo', %s, %s, 'summary', %s, %s, %s, %s, %s)")


def test_the_multi_column_check_has_its_own_name():
    (found,) = [m for m in discover() if m.version == 61]
    assert "CONSTRAINT memory_episodes_summary_status CHECK ((summary IS NULL) = (summary_status = 'skipped'))" in found.sql


@pytest.mark.pg
def test_it_applies_on_a_database_that_already_holds_0070(pg_empty_dsn):
    migrate(pg_empty_dsn, [m for m in discover() if m.version not in (60, 61)])
    assert migrate(pg_empty_dsn).applied == (60, 61)


@pytest.mark.pg
def test_it_applies_on_a_database_that_does_not(pg_empty_dsn):
    migrate(pg_empty_dsn, [m for m in discover() if m.version < 60])
    assert migrate(pg_empty_dsn).applied[:2] == (60, 61)


@pytest.fixture
def conn(pg_dsn):
    with psycopg.connect(pg_dsn, autocommit=True) as c:
        c.execute("INSERT INTO core.projects (id, title) VALUES ('demo', 'Demo')")
        c.execute("INSERT INTO core.runs (id, project_id, tier, status, request, origin, data_policy, engines_profile) "
                  "VALUES (%s, 'demo', 'T2', 'running', '{}', 'cli', 'cloud_ok', 'free-proxy')", (RUN,))
        yield c


def row(id=ID, kind="run_summary", title="Run summary", facts=None, summary=None, status="skipped", policy="cloud_ok"):
    return (id, RUN, kind, title, Jsonb({"request": "AB test"} if facts is None else facts), summary, status, policy)


def refused(conn, params, constraint=None):
    with pytest.raises(errors.CheckViolation) as err, conn.transaction():
        conn.execute(INSERT, params)
    if constraint is not None:
        assert err.value.diag.constraint_name == constraint


@pytest.mark.pg
def test_a_valid_episode_is_inserted_and_a_repeat_is_a_conflict_the_writer_skips(conn):
    conn.execute(INSERT, row())
    conn.execute(INSERT + " ON CONFLICT (id) DO NOTHING", row())
    assert conn.execute("SELECT count(*), min(refs::text) FROM core.memory_episodes").fetchone() == (1, "[]")
    conn.execute(INSERT, row(id="ep_" + "b" * 26, kind="decision", summary="why", status="ok", policy="redacted"))


@pytest.mark.pg
def test_the_checks_refuse_an_unknown_kind_a_summary_that_disagrees_with_its_status_a_bad_id_and_an_unknown_policy(conn):
    refused(conn, row(kind="note"))
    refused(conn, row(summary="text", status="skipped"), "memory_episodes_summary_status")
    refused(conn, row(summary=None, status="ok"), "memory_episodes_summary_status")
    refused(conn, row(status="pending", summary=None))
    refused(conn, row(id="ep_" + "A" * 26))
    refused(conn, row(id="ep_" + "a" * 25))
    refused(conn, row(policy="public"))


@pytest.mark.pg
def test_the_search_column_reads_the_title_and_the_facts_with_the_simple_configuration(conn):
    conn.execute(INSERT, row(title="Chose Welch t-test", facts={"option": "welch_t", "decided_by": "owner:7"}))
    hit = "SELECT count(*) FROM core.memory_episodes WHERE search @@ websearch_to_tsquery('simple', %s)"
    assert conn.execute(hit, ("welch",)).fetchone() == (1,)
    assert conn.execute(hit, ("welch_t",)).fetchone() == (1,)
    assert conn.execute(hit, ("chosen",)).fetchone() == (0,)        # `simple`: "Chose" is not stemmed to match "chosen"
    assert conn.execute(hit, ("nothing",)).fetchone() == (0,)


@pytest.mark.pg
def test_the_gateway_cannot_read_the_table(pg_dsn):
    with psycopg.connect(pg_dsn, autocommit=True) as c:
        assert not c.execute("SELECT has_table_privilege('dsa_gateway', 'core.memory_episodes', 'SELECT')").fetchone()[0]
        assert c.execute("SELECT has_table_privilege('dsa_orchestrator', 'core.memory_episodes', 'INSERT')").fetchone()[0]
        c.execute("SET ROLE dsa_gateway")
        with pytest.raises(errors.InsufficientPrivilege):
            c.execute("SELECT count(*) FROM core.memory_episodes")
