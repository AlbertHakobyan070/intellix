"""The chart-choice decision table: specification conformance, goldens, row coverage and the why_not/source contract."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import json  # noqa: E402

from _shared.decision_table import DecisionTable, run_goldens  # noqa: E402

TABLE = Path(__file__).resolve().parents[1] / "tables" / "chart_choice.csv"
GOLDEN = TABLE.with_name("chart_choice.golden.json")
ALLOWED_ROOTS = ("params.", "profile.")
# The paths data_profile.v1 actually has as scalars (M4b section 7); a condition may read nothing else of the profile.
PROFILE_SCALARS = {"profile.n_rows", "profile.arms.k", "profile.arms.n_min", "profile.outcome.type"}


def test_table_conforms_to_spec():
    assert DecisionTable.load(TABLE).validate() == []


def test_goldens():
    failures = run_goldens(TABLE, GOLDEN)
    assert not failures, "\n".join(failures)


def test_conditions_read_only_params_and_real_profile_paths():
    table = DecisionTable.load(TABLE)
    for column in table.cond_columns:
        assert column.startswith(ALLOWED_ROOTS), column
        if column.startswith("profile."):
            assert column in PROFILE_SCALARS, f"{column} is not a data_profile.v1 path"


def test_every_row_is_reached_by_a_golden():
    reached = {c["expect"]["rule_id"] for c in json.loads(GOLDEN.read_text(encoding="utf-8"))["cases"]}
    ids = {row.rule_id for row in DecisionTable.load(TABLE).rows}
    assert ids == reached, f"rows without a golden: {sorted(ids - reached)}"


def test_every_row_has_why_not_and_a_source():
    for row in DecisionTable.load(TABLE).rows:
        assert row.why_not.strip() not in ("", "-"), row.rule_id
        if row.rule_id != "default":
            assert row.source.strip() not in ("", "-"), row.rule_id


def test_pie_rows_precede_question_rows():
    ids = [row.rule_id for row in DecisionTable.load(TABLE).rows]
    assert ids.index("pie_many") < ids.index("pie_ok") < ids.index("pie_declined") < ids.index("trend")
