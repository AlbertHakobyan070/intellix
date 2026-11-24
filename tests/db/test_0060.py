"""Migration 0060 (docs/contracts/M6.md §3.8, §12.2; W0k-a's acceptance, §13): `core.evidence_index`, the ledger kind `argus_usd`
and the three knowledge settings.

`pg` tests: 0060 applies on a database that already holds 0070 (the runner applies a lower number after a higher one,
M7.md:2277-2279) and on one that does not; the CHECKs refuse `generated`, an unknown source kind and a half-set conflict pair;
`dsa_gateway` cannot read the table. The hermetic tests read the SQL."""
import json
from pathlib import Path

import psycopg
import pytest
from psycopg import errors
from psycopg.types.json import Jsonb

from ds_agents.db.migrate import discover, migrate

KINDS_FILE = Path(__file__).resolve().parents[2] / "src" / "ds_agents" / "budget" / "kinds.d" / "M6.json"
RUN = "run_01JC000000000000000000000A"
SHA = "d" * 64
INSERT = ("INSERT INTO core.evidence_index (bundle_sha256, item_id, project_id, run_id, source_kind, provenance, credibility, "
          "quote_verified, conflict_group, conflict_status, locator) VALUES (%s, %s, 'demo', %s, %s, %s, %s, true, %s, %s, %s)")


def migration(version: int):
    (found,) = [m for m in discover() if m.version == version]
    return found


def test_the_migration_is_named_and_numbered_as_the_contract_has_it():
    assert (migration(60).name, migration(61).name) == ("evidence_index", "memory")


def test_the_ledger_kind_file_names_this_migration_and_declares_the_usd_kind_with_the_owners_caps():
    document = json.loads(KINDS_FILE.read_text(encoding="utf-8"))
    assert document["piece"] == "M6" and document["migration"] == "0060_evidence_index.sql"
    assert document["kinds"] == {"argus_usd": {"unit": "usd", "caps": {"T0": 0, "T1": 0, "T2": 1.0, "T3": 2.0}}}
    assert "VALUES ('argus_usd', 'usd', 'M6')" in migration(60).sql


def test_the_multi_column_check_has_its_own_name():
    pair = "CONSTRAINT evidence_index_conflict_pair CHECK ((conflict_group IS NULL) = (conflict_status IS NULL))"
    assert pair in migration(60).sql


@pytest.mark.pg
def test_it_applies_on_a_database_that_already_holds_0070(pg_empty_dsn):
    migrate(pg_empty_dsn, [m for m in discover() if m.version not in (60, 61)])
    report = migrate(pg_empty_dsn)
    assert report.applied == (60, 61) and report.out_of_order == (60, 61)


@pytest.mark.pg
def test_it_applies_on_a_database_that_does_not(pg_empty_dsn):
    migrate(pg_empty_dsn, [m for m in discover() if m.version < 60])
    report = migrate(pg_empty_dsn)
    assert report.applied[:2] == (60, 61) and 70 in report.applied and report.out_of_order == ()


@pytest.fixture
def conn(pg_dsn):
    with psycopg.connect(pg_dsn, autocommit=True) as c:
        c.execute("INSERT INTO core.projects (id, title) VALUES ('demo', 'Demo')")
        c.execute("INSERT INTO core.runs (id, project_id, tier, status, request, origin, data_policy, engines_profile) "
                  "VALUES (%s, 'demo', 'T2', 'running', '{}', 'cli', 'cloud_ok', 'free-proxy')", (RUN,))
        yield c


def row(item="nx001", kind="noetrix_chunk", provenance="source", credibility=0.85, group=None, status=None, bundle=SHA):
    return (bundle, item, RUN, kind, provenance, credibility, group, status, Jsonb({}))


def refused(conn, params, constraint=None):
    with pytest.raises(errors.CheckViolation) as err, conn.transaction():
        conn.execute(INSERT, params)
    if constraint is not None:
        assert err.value.diag.constraint_name == constraint


@pytest.mark.pg
def test_a_valid_row_is_inserted_once_and_a_repeat_is_a_conflict_the_writer_skips(conn):
    conn.execute(INSERT, row())
    conn.execute(INSERT + " ON CONFLICT DO NOTHING", row())
    assert conn.execute("SELECT count(*) FROM core.evidence_index").fetchone() == (1,)
    with pytest.raises(errors.UniqueViolation):
        conn.execute(INSERT, row())


@pytest.mark.pg
def test_the_checks_refuse_generated_an_unknown_source_kind_and_a_half_set_conflict_pair(conn):
    refused(conn, row(provenance="generated"))
    refused(conn, row(kind="vault_note"))
    refused(conn, row(group="g1", status=None), "evidence_index_conflict_pair")
    refused(conn, row(group=None, status="open"), "evidence_index_conflict_pair")
    refused(conn, row(group="g1", status="pending"))
    conn.execute(INSERT, row(item="nx002", group="g1", status="open"))
    conn.execute(INSERT, row(item="nx003", group="g1", status="resolved"))


@pytest.mark.pg
def test_the_checks_refuse_a_bad_bundle_hash_a_bad_item_id_and_a_credibility_outside_0_to_1(conn):
    refused(conn, row(bundle="D" * 64))
    refused(conn, row(bundle="d" * 63))
    refused(conn, row(item="xx001"))
    refused(conn, row(item="nx01"))
    refused(conn, row(credibility=1.01))
    refused(conn, row(credibility=-0.1))


@pytest.mark.pg
def test_a_row_needs_its_project_and_its_run(conn):
    with pytest.raises(errors.ForeignKeyViolation), conn.transaction():
        conn.execute(INSERT.replace("'demo'", "'nope'"), row())
    with pytest.raises(errors.ForeignKeyViolation), conn.transaction():
        no_run = "run_01JC000000000000000000000Z"
        conn.execute(INSERT, (SHA, "nx001", no_run, "noetrix_chunk", "source", 0.5, None, None, Jsonb({})))


@pytest.mark.pg
def test_the_gateway_cannot_read_the_table_and_the_orchestrator_and_api_can_as_0004_grants(pg_dsn):
    with psycopg.connect(pg_dsn, autocommit=True) as c:
        has = lambda role, privilege: c.execute(  # noqa: E731
            "SELECT has_table_privilege(%s::name, 'core.evidence_index', %s)", (role, privilege)).fetchone()[0]
        assert not has("dsa_gateway", "SELECT") and not has("dsa_gateway", "INSERT")
        assert has("dsa_orchestrator", "SELECT") and has("dsa_orchestrator", "INSERT")
        assert has("dsa_api", "SELECT") and not has("dsa_api", "INSERT")
        c.execute("SET ROLE dsa_gateway")
        with pytest.raises(errors.InsufficientPrivilege):
            c.execute("SELECT count(*) FROM core.evidence_index")


@pytest.mark.pg
def test_the_ledger_kind_and_the_three_settings_are_seeded(pg_dsn):
    with psycopg.connect(pg_dsn, autocommit=True) as c:
        assert c.execute("SELECT kind, unit, since FROM core.ledger_kinds WHERE kind = 'argus_usd'").fetchall() == [
            ("argus_usd", "usd", "M6")]
        settings = dict(c.execute("SELECT key, value FROM core.settings WHERE key LIKE 'knowledge.%'").fetchall())
        assert settings["knowledge.noetrix"] == {"provider": "noetrix", "vault": "DS_AUA_Toolkit"}
        assert settings["knowledge.web"] == {"providers": ["ddgs", "arxiv"]}
        assert settings["knowledge.argus"]["by_tier"]["T3"] == {"length": "medium", "depth": "standard"}
        assert settings["knowledge.argus"]["reserve_usd"] == 1.0 and settings["knowledge.argus"]["wait_busy_s"] == 900
        assert c.execute("SELECT DISTINCT updated_by FROM core.settings WHERE key LIKE 'knowledge.%'").fetchall() == [
            ("migration:0060",)]


@pytest.mark.pg
def test_the_seed_never_overwrites_an_owners_value(pg_dsn):
    with psycopg.connect(pg_dsn, autocommit=True) as c:
        c.execute("UPDATE core.settings SET value = %s, updated_by = 'owner:1' WHERE key = 'knowledge.web'",
                  (Jsonb({"providers": ["arxiv"]}),))
        c.execute("DELETE FROM core.schema_migrations WHERE version = 60")
        c.execute("DROP TABLE core.evidence_index")
        c.execute("DELETE FROM core.ledger_kinds WHERE kind = 'argus_usd'")
        migrate(pg_dsn)
        assert c.execute("SELECT value, updated_by FROM core.settings WHERE key = 'knowledge.web'").fetchone() == (
            {"providers": ["arxiv"]}, "owner:1")
