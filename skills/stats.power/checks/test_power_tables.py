"""The MDE-method decision table: specification conformance, goldens, and that every function it names exists."""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import power  # noqa: E402
from _shared.decision_table import DecisionTable, run_goldens  # noqa: E402

TABLE = Path(__file__).resolve().parents[1] / "tables" / "mde_method.csv"
GOLDEN = TABLE.with_name("mde_method.golden.json")


def test_table_conforms_to_spec():
    assert DecisionTable.load(TABLE).validate() == []


def test_goldens():
    assert run_goldens(TABLE, GOLDEN) == []


def test_every_row_is_reached_and_every_function_exists():
    table = DecisionTable.load(TABLE)
    reached = {c["expect"]["rule_id"] for c in json.loads(GOLDEN.read_text(encoding="utf-8"))["cases"]}
    assert {r.rule_id for r in table.rows} == reached
    for row in table.rows[:-1]:
        assert row.outs["function"] == "none" or callable(getattr(power, row.outs["function"])), row.rule_id
