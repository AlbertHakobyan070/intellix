"""Migration 0080 (docs/contracts/M8.md section 3; W0m-a's acceptance, section 11): the ETA tables, the span exporter's cursor,
the ledger kind `judge_usd`, the project `bench`, the three M8 settings, `core.append_event`'s trace and span ids and the
events index.

`pg` tests: 0080 applies on a database that already holds 0070 but not 0060-0062 (the runner applies a lower number after a
higher one) and on one that holds everything else; events from before keep NULL ids and the SQL ids equal `obs/ids.py`'s for
the four branches; the named CHECKs refuse bad rows; the cursor's foreign key and CHECK; `dsa_gateway` cannot read the new
tables; the seeds never overwrite an owner's value. The hermetic tests read the SQL and the kinds file."""
import json
from pathlib import Path

import psycopg
import pytest
from psycopg import errors
from psycopg.types.json import Jsonb

from ds_agents.db.migrate import discover, migrate
from ds_agents.obs import ids

KINDS_FILE = Path(__file__).resolve().parents[2] / "src" / "ds_agents" / "budget" / "kinds.d" / "M8.json"
RUN = "run_01JC000000000000000000000A"
STEP = "a.b.c"
TABLES = ("eta_predictions", "eta_runs", "eta_calibration", "export_cursors")


def migration(version: int):
    (found,) = [m for m in discover() if m.version == version]
    return found


def test_the_migration_is_named_and_numbered_as_the_contract_has_it():
    assert migration(80).name == "m8"


def test_the_ledger_kind_file_names_this_migration_and_declares_the_usd_kind_with_zero_caps():
    document = json.loads(KINDS_FILE.read_text(encoding="utf-8"))
    assert document == {"piece": "M8", "migration": "0080_m8.sql",
                        "kinds": {"judge_usd": {"unit": "usd", "caps": {"T0": 0, "T1": 0, "T2": 0, "T3": 0}}}}
    assert "VALUES ('judge_usd', 'usd', 'M8')" in migration(80).sql


def test_every_multi_column_check_has_its_own_name():
    sql = migration(80).sql
    for name in ("eta_predictions_p80", "eta_predictions_settled", "eta_predictions_observed", "eta_predictions_excluded",
                 "eta_runs_p80", "eta_runs_step", "eta_runs_first", "eta_runs_outcome"):
        assert f"CONSTRAINT {name} CHECK" in sql, name


# --- applying ------------------------------------------------------------------------------------------------------------


def versions_but(*skip: int):
    return [m for m in discover() if m.version not in skip]


@pytest.mark.pg
def test_it_applies_on_a_database_that_holds_0070_but_not_0060_to_0062_and_the_lower_ones_follow_out_of_order(pg_empty_dsn):
    migrate(pg_empty_dsn, versions_but(60, 61, 80, 81, 90))         # 0090 came after 0081 on the live database (L-164)
    report = migrate(pg_empty_dsn, versions_but(60, 61, 90))
    assert report.applied == (80, 81) and report.out_of_order == ()
    report = migrate(pg_empty_dsn)
    assert report.applied == (60, 61, 90) and report.out_of_order == (60, 61)


@pytest.mark.pg
def test_it_applies_on_a_database_that_holds_every_other_migration(pg_empty_dsn):
    migrate(pg_empty_dsn, versions_but(80, 81, 90))                 # 0090 came after 0081 on the live database (L-164)
    report = migrate(pg_empty_dsn)
    assert report.applied == (80, 81, 90) and report.out_of_order == ()


@pytest.mark.pg
def test_an_event_from_before_0080_keeps_null_ids_and_a_later_one_has_both(pg_empty_dsn):
    migrate(pg_empty_dsn, versions_but(80, 81))
    with psycopg.connect(pg_empty_dsn, autocommit=True) as c:
        seed_run(c)
        old = c.execute("SELECT core.append_event(%s, 'run.started', 'system', '{}'::jsonb)", (RUN,)).fetchone()[0]
        migrate(pg_empty_dsn)
        new = c.execute("SELECT core.append_event(%s, 'run.started', 'system', '{}'::jsonb)", (RUN,)).fetchone()[0]
        rows = dict(c.execute("SELECT seq, trace_id IS NULL AND span_id IS NULL FROM core.events WHERE run_id = %s",
                              (RUN,)).fetchall())
        assert rows[old] is True and rows[new] is False
        assert c.execute("SELECT trace_id, span_id FROM core.events WHERE run_id = %s AND seq = %s", (RUN, new)).fetchone() == (
            ids.trace_id(RUN), ids.span_id(RUN, kind="run.started", seq=new, step_id=None, attempt=None, call_seq=None))


# --- on the template -----------------------------------------------------------------------------------------------------


def seed_run(conn):
    conn.execute("INSERT INTO core.projects (id, title) VALUES ('demo', 'Demo')")
    conn.execute("INSERT INTO core.runs (id, project_id, tier, status, request, origin, data_policy, engines_profile) "
                 "VALUES (%s, 'demo', 'T2', 'running', '{}', 'cli', 'cloud_ok', 'free-proxy')", (RUN,))
    conn.execute("INSERT INTO core.plan_revisions (run_id, revision, digest, ir, reason, status) "
                 "VALUES (%s, 1, %s, '{}', 'initial', 'approved')", (RUN, "a" * 64))


@pytest.fixture
def conn(pg_dsn):
    with psycopg.connect(pg_dsn, autocommit=True) as c:
        seed_run(c)
        yield c


def add_attempt(conn, n=1):
    """One live attempt per step (step_one_live): attempt 1 of the step `a.b.s<n>`."""
    conn.execute("INSERT INTO core.step_attempts (run_id, revision, step_id, attempt, step_key, status, substrate_ref, resource) "
                 "VALUES (%s, 1, %s, 1, %s, 'running', 'x', 'batch')", (RUN, f"a.b.s{n}", "c" * 64))


@pytest.mark.pg
def test_the_sql_ids_equal_obs_ids_for_the_four_branches(conn):
    append = ("SELECT core.append_event(%s, %s, 'system', '{}'::jsonb, p_step => %s, p_attempt => %s, p_call_seq => %s)")
    cases = [("llm.call", None, None, None), ("tool.call", STEP, 2, 3), ("tool.result", STEP, 2, 3), ("tool.refused", STEP, 2, 3),
             ("tool.call", STEP, 2, None), ("step.progress", STEP, 2, None), ("run.started", None, None, None),
             ("llm.call", STEP, 2, None)]
    for kind, step, attempt, call_seq in cases:
        seq = conn.execute(append, (RUN, kind, step, attempt, call_seq)).fetchone()[0]
        got = conn.execute("SELECT trace_id, span_id FROM core.events WHERE run_id = %s AND seq = %s", (RUN, seq)).fetchone()
        want = (ids.trace_id(RUN), ids.span_id(RUN, kind=kind, seq=seq, step_id=step, attempt=attempt, call_seq=call_seq))
        assert got == want, (kind, step, attempt, call_seq)


PREDICTION = ("INSERT INTO core.eta_predictions (run_id, revision, step_id, attempt, key, family, population, basis, n, mu, "
              "scale, df, c, p50_s, p80_s, prior_source, outcome, excluded_reason, actual_s, pit, settled_at) "
              "VALUES (%s, 1, %s, %s, 'k', 'f', 'production', 'prior', 0, 4.0, 0.5, 4.0, 1.0, %s, %s, 'default', "
              "%s, %s, %s, %s, %s)")
NOW = "2026-11-23T10:00:00Z"


def prediction(n=1, p50=100.0, p80=200.0, outcome=None, reason=None, actual=None, pit=None, settled=None):
    return (RUN, f"a.b.s{n}", 1, p50, p80, outcome, reason, actual, pit, settled)


def refused(conn, query, params, constraint, exception=errors.CheckViolation):
    with pytest.raises(exception) as err, conn.transaction():
        conn.execute(query, params)
    assert err.value.diag.constraint_name == constraint, err.value.diag.constraint_name


@pytest.mark.pg
def test_eta_predictions_refuses_bad_rows_by_name_and_accepts_valid_ones(conn):
    for n in range(1, 4):
        add_attempt(conn, n)
    refused(conn, PREDICTION, prediction(1, outcome="observed", settled=NOW), "eta_predictions_observed")        # no actual, pit
    refused(conn, PREDICTION, prediction(1, outcome="excluded", settled=NOW), "eta_predictions_excluded")        # no reason
    refused(conn, PREDICTION, prediction(1, p50=100.0, p80=99.0), "eta_predictions_p80")
    refused(conn, PREDICTION, prediction(1, outcome="observed", actual=5.0, pit=0.4), "eta_predictions_settled")  # no settled
    refused(conn, PREDICTION, prediction(1, reason="quota_wait"), "eta_predictions_excluded")     # reason only
    conn.execute(PREDICTION, prediction(1))
    conn.execute(PREDICTION, prediction(2, outcome="observed", actual=130.0, pit=0.6, settled=NOW))
    conn.execute(PREDICTION, prediction(3, outcome="excluded", reason="redriven", settled=NOW))
    assert conn.execute("SELECT count(*) FROM core.eta_predictions").fetchone() == (3,)


RUNS = ("INSERT INTO core.eta_runs (run_id, population, revision, seen_seq, method, p50_s, p80_s, basis, n, owner_wait, seed) "
        "VALUES (%s, 'production', 1, 0, 'monte_carlo', %s, %s, 'prior', 0, false, %s)")


@pytest.mark.pg
def test_eta_runs_refuses_a_seed_of_54_bits_and_a_p80_below_the_p50(conn):
    with pytest.raises(errors.CheckViolation), conn.transaction():
        conn.execute(RUNS, (RUN, 10.0, 20.0, 2**53))
    refused(conn, RUNS, (RUN, 10.0, 9.0, 5), "eta_runs_p80")
    conn.execute(RUNS, (RUN, 10.0, 20.0, 2**53 - 1))
    assert conn.execute("SELECT seed FROM core.eta_runs").fetchone() == (2**53 - 1,)


@pytest.mark.pg
def test_export_cursors_need_a_run_and_a_non_negative_sequence(conn):
    insert = "INSERT INTO core.export_cursors (run_id, last_seq) VALUES (%s, %s)"
    with pytest.raises(errors.ForeignKeyViolation), conn.transaction():
        conn.execute(insert, ("run_01JC000000000000000000000Z", 1))
    with pytest.raises(errors.CheckViolation), conn.transaction():
        conn.execute(insert, (RUN, -1))
    conn.execute(insert, (RUN, 0))


@pytest.mark.pg
def test_the_gateway_cannot_read_the_new_tables_the_api_reads_and_the_orchestrator_writes(pg_dsn):
    with psycopg.connect(pg_dsn, autocommit=True) as c:
        def has(role, table, privilege):
            return c.execute("SELECT has_table_privilege(%s::name, %s, %s)", (role, f"core.{table}", privilege)).fetchone()[0]
        for table in TABLES:
            assert not has("dsa_gateway", table, "SELECT") and not has("dsa_gateway", table, "INSERT"), table
            assert has("dsa_api", table, "SELECT") and not has("dsa_api", table, "INSERT"), table
            assert has("dsa_orchestrator", table, "INSERT") and has("dsa_orchestrator", table, "SELECT"), table
        c.execute("SET ROLE dsa_gateway")
        for table in TABLES:
            with pytest.raises(errors.InsufficientPrivilege):
                c.execute(f"SELECT count(*) FROM core.{table}")


@pytest.mark.pg
def test_the_ledger_kind_the_bench_project_and_the_settings_are_seeded(pg_dsn):
    with psycopg.connect(pg_dsn, autocommit=True) as c:
        assert c.execute("SELECT kind, unit, since FROM core.ledger_kinds WHERE kind = 'judge_usd'").fetchall() == [
            ("judge_usd", "usd", "M8")]
        assert c.execute("SELECT title, data_policy FROM core.projects WHERE id = 'bench'").fetchone() == (
            "Benchmark", "cloud_ok")
        settings = dict(c.execute("SELECT key, value FROM core.settings WHERE updated_by = 'migration:0080'").fetchall())
        assert settings == {"eta.method": "monte_carlo", "bench.nightly_usd": 3.0, "bench.judge_usd": 1.0}


@pytest.mark.pg
def test_the_seeds_never_overwrite_an_owners_value(pg_empty_dsn):
    migrate(pg_empty_dsn, versions_but(80, 81))
    with psycopg.connect(pg_empty_dsn, autocommit=True) as c:
        c.execute("INSERT INTO core.settings (key, value, updated_by) VALUES ('eta.method', %s, 'owner:1')",
                  (Jsonb("critical_path"),))
        c.execute("INSERT INTO core.projects (id, title, data_policy) VALUES ('bench', 'Mine', 'local_only')")
        migrate(pg_empty_dsn)
        assert c.execute("SELECT value, updated_by FROM core.settings WHERE key = 'eta.method'").fetchone() == (
            "critical_path", "owner:1")
        assert c.execute("SELECT title, data_policy FROM core.projects WHERE id = 'bench'").fetchone() == ("Mine", "local_only")


@pytest.mark.pg
def test_the_step_stats_column_and_the_events_index(pg_dsn):
    with psycopg.connect(pg_dsn, autocommit=True) as c:
        assert c.execute("SELECT is_nullable, column_default FROM information_schema.columns WHERE table_schema = 'core' AND "
                         "table_name = 'step_stats' AND column_name = 'recent_kernel_share'").fetchone() == (
            "NO", "'{}'::double precision[]")
        assert c.execute("SELECT count(*) FROM pg_indexes WHERE schemaname = 'core' AND indexname = 'events_kind_ts'"
                         ).fetchone() == (1,)
