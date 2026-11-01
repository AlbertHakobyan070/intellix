"""The test-selector decision table: specification conformance and goldens."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from _shared.decision_table import DecisionTable, run_goldens  # noqa: E402

TABLE = Path(__file__).resolve().parents[1] / "tables" / "test_selector.csv"
GOLDEN = TABLE.with_name("test_selector.golden.json")


def test_table_conforms_to_spec():
    table = DecisionTable.load(TABLE)
    assert table.validate() == []
    assert table.rows[-1].rule_id == "default"
    assert "why_not" in table.header and "source" in table.header
    assert all(row.source.strip() for row in table.rows)


def test_goldens():
    failures = run_goldens(TABLE, GOLDEN)
    assert not failures, "\n".join(failures)


def test_welch_is_the_default_two_sample_test_not_student():
    table = DecisionTable.load(TABLE)
    tests = {row.outs["test"] for row in table.rows}
    assert "welch_t" in tests and "student_t" not in tests


def test_every_non_default_row_has_an_effect_size_and_a_citation():
    table = DecisionTable.load(TABLE)
    for row in table.rows[:-1]:
        assert row.outs["effect_size"] not in ("", "*"), row.rule_id
        assert row.outs["ci_method"] not in ("", "*"), row.rule_id
        assert any(ch.isdigit() for ch in row.source), f"{row.rule_id}: source should carry a year"
