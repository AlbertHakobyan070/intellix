"""The database-selection decision table: specification conformance, goldens and the why_not contract."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from _shared.decision_table import DecisionTable, parse_cell, run_goldens  # noqa: E402

TABLE = Path(__file__).resolve().parents[1] / "tables" / "db_selection.csv"
GOLDEN = TABLE.with_name("db_selection.golden.json")


def test_table_conforms_to_spec():
    table = DecisionTable.load(TABLE)
    assert table.validate() == []


def test_goldens():
    failures = run_goldens(TABLE, GOLDEN)
    assert not failures, "\n".join(failures)


def test_every_row_names_rejected_alternatives_in_why_not():
    """The why_not column must mention at least one of the row's declared alternatives, so the
    plan gate can show 'why not X' next to the chosen engine."""
    table = DecisionTable.load(TABLE)
    for row in table.rows[:-1]:
        alternatives = parse_cell(row.outs["alternatives"]).value
        assert alternatives, row.rule_id
        text = row.why_not.lower()
        assert any(str(a).split("_")[0] in text for a in alternatives), f"{row.rule_id}: why_not does not discuss {alternatives}"


def test_specialised_shapes_precede_generic_workloads():
    """Shape-specific rows (graph, vector, timeseries, document, keyvalue) must come before the
    workload-only rows, or a graph workload declared as 'oltp' would be sent to Postgres."""
    table = DecisionTable.load(TABLE)
    ids = [row.rule_id for row in table.rows]
    assert ids.index("keyvalue") < ids.index("oltp")
    assert ids.index("graph") < ids.index("oltp")
    assert ids.index("timeseries") < ids.index("olap_large_volume")
