"""Migration 0050 (docs/contracts/M5a.md section 2): the M5a settings are seeded, and a second run changes nothing.

The hermetic test reads the SQL; the `pg` test runs it on the cloned database (the migrated template already holds the seeds)
and again after an owner has changed a value."""
import json
import re

import psycopg
import pytest

from ds_agents.db.migrate import discover

SEEDS = {
    "gates.auto_approve": {"max_usd": 3.0, "max_level": "L1", "confirmatory": False, "report_auto_window_s": 0},
    "method_choice.timeout_s": 14400,
    "deviation.timeout_s": 86400,
    "check_gate.timeout_s": 86400,
}


def sql_0050() -> str:
    (found,) = [m for m in discover() if m.version == 50]
    assert found.name == "settings_m5a"
    return found.sql


def test_the_migration_seeds_exactly_the_contracts_four_keys_and_never_overwrites():
    sql = sql_0050()
    rows = re.findall(r"\('([a-z_.]+)', '(.+?)'::jsonb", sql)
    assert {key: json.loads(value) for key, value in rows} == SEEDS
    assert "ON CONFLICT (key) DO NOTHING" in sql and "DO UPDATE" not in sql


@pytest.mark.pg
def test_the_seeds_exist_an_owners_value_survives_and_a_second_run_changes_nothing(pg_dsn):
    sql = sql_0050()
    everything = "SELECT key, value, updated_by, updated_at FROM core.settings ORDER BY key"
    with psycopg.connect(pg_dsn, autocommit=True) as conn:
        def seeded():
            return dict(conn.execute("SELECT key, value FROM core.settings WHERE key = ANY(%s)", (list(SEEDS),)).fetchall())

        assert seeded() == SEEDS
        before = conn.execute(everything).fetchall()
        conn.execute(sql)                                    # a second run: no change at all
        assert conn.execute(everything).fetchall() == before
        conn.execute("UPDATE core.settings SET value = '7200'::jsonb, updated_by = 'owner:1' WHERE key = 'deviation.timeout_s'")
        conn.execute(sql)                                    # never overwrites an owner's value
        assert seeded() == {**SEEDS, "deviation.timeout_s": 7200}
