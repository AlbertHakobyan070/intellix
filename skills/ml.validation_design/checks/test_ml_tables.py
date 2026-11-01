"""The CV-scheme decision table: specification conformance and goldens."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from _shared.decision_table import DecisionTable, run_goldens  # noqa: E402

TABLE = Path(__file__).resolve().parents[1] / "tables" / "cv_scheme.csv"
GOLDEN = TABLE.with_name("cv_scheme.golden.json")


def test_table_conforms_to_spec():
    table = DecisionTable.load(TABLE)
    assert table.validate() == []


def test_goldens():
    failures = run_goldens(TABLE, GOLDEN)
    assert not failures, "\n".join(failures)


def test_time_index_always_wins_over_everything_else():
    table = DecisionTable.load(TABLE)
    for groups in (True, False):
        for n in (100, 10 ** 6):
            r = table.evaluate({"profile": {"time_index": True, "groups_present": groups, "class_min_share": 0.01, "n_rows": n},
                                "task": {"target_type": "binary"}})
            assert r["selected"]["embargo"] == "forecast_horizon", r["rule_id"]


def test_tuning_is_nested_unless_the_table_is_large():
    table = DecisionTable.load(TABLE)
    for row in table.rows:
        if row.rule_id == "large":
            assert row.outs["tuning"] == "inner_validation_split"
        else:
            assert row.outs["tuning"].startswith("nested"), row.rule_id
