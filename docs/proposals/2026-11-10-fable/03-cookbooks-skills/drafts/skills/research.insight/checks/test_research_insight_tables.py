"""The research.insight decision tables: specification conformance and goldens (DRAFT).

Imports the reference evaluator from the live ``skills/_shared`` (read only). When the pack
moves into ``skills/``, the ``sys.path`` line becomes ``parents[2]`` as in the shipped packs.
"""

from __future__ import annotations

import sys
from pathlib import Path

APP = Path(__file__).resolve()
while APP.name != "app" and APP.parent != APP:
    APP = APP.parent
sys.path.insert(0, str(APP / "skills"))

from _shared.decision_table import DecisionTable, run_goldens  # noqa: E402

TABLES = Path(__file__).resolve().parents[1] / "tables"


def _check(name: str) -> None:
    table = DecisionTable.load(TABLES / f"{name}.csv")
    assert table.validate() == []
    failures = run_goldens(TABLES / f"{name}.csv", TABLES / f"{name}.golden.json")
    assert not failures, "\n".join(failures)


def test_insight_test_ladder():
    _check("insight_test_ladder")


def test_insight_grade():
    _check("insight_grade")


def test_causal_language_is_forbidden_everywhere_but_randomised():
    table = DecisionTable.load(TABLES / "insight_test_ladder.csv")
    for row in table.rows:
        allowed = row.outs["causal_language"] == "allowed_within_design"
        assert allowed == (row.rule_id == "diff_randomised"), row.rule_id


def test_every_ladder_row_screens_multiplicity_and_dq():
    table = DecisionTable.load(TABLES / "insight_test_ladder.csv")
    for row in table.rows:
        alts = row.outs["alternatives"].split(";")
        assert "multiplicity_over_candidates" in alts or "multiplicity_over_segments" in alts, row.rule_id
        assert "dq_screen" in alts, row.rule_id


def test_only_strong_linked_reaches_grade_a():
    table = DecisionTable.load(TABLES / "insight_grade.csv")
    a_rows = [r.rule_id for r in table.rows if r.outs["grade"] == "A_actionable"]
    assert a_rows == ["strong_linked"]
