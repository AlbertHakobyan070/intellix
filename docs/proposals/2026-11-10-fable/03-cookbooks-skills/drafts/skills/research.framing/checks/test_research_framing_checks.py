"""Tests for the research.framing checks and tables (DRAFT)."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from framing_checks import MODEL_LABEL, hypotheses_falsifiable, model_knowledge_labelled, stop_rule_recorded, subquestions_typed  # noqa: E402

APP = Path(__file__).resolve()
while APP.name != "app" and APP.parent != APP:
    APP = APP.parent
sys.path.insert(0, str(APP / "skills"))
from _shared.decision_table import DecisionTable, run_goldens  # noqa: E402

TABLES = Path(__file__).resolve().parents[1] / "tables"


def _check_table(name: str) -> None:
    table = DecisionTable.load(TABLES / f"{name}.csv")
    assert table.validate() == []
    failures = run_goldens(TABLES / f"{name}.csv", TABLES / f"{name}.golden.json")
    assert not failures, "\n".join(failures)


def test_direction_feasibility_table():
    _check_table("direction_feasibility")


def test_voi_priority_table():
    _check_table("voi_priority")


def test_knowledge_questions_never_compute():
    table = DecisionTable.load(TABLES / "direction_feasibility.csv")
    row = next(r for r in table.rows if r.rule_id == "knowledge_question")
    assert row.outs["verdict"] == "answer_from_knowledge"


TREE = {
    "id": "root",
    "text": "is churn driven by onboarding?",
    "children": [
        {"id": "q1", "text": "what is churn per onboarding cohort?", "kind": "empirical"},
        {"id": "q2", "text": "what did my notes say about survival for churn?", "kind": "method"},
        {"id": "q3", "text": "can we randomise the onboarding flow?", "kind": "owner_context"},
    ],
}


def test_tree_typed_passes_and_untyped_fails():
    assert subquestions_typed(TREE)["status"] == "pass"
    bad = {"id": "root", "children": [{"id": "q1", "text": "x"}]}
    r = subquestions_typed(bad)
    assert r["status"] == "fail" and r["details"]["untyped"] == ["q1"]


def test_tree_cycle_and_bound():
    node = {"id": "a", "kind": "empirical"}
    node["children"] = [{"id": "b", "children": [node]}]
    assert subquestions_typed(node)["details"]["cycles"] == ["a"]
    wide = {"id": "root", "children": [{"id": f"q{i}", "kind": "empirical"} for i in range(13)]}
    assert subquestions_typed(wide)["status"] == "fail"


def test_hypotheses_need_a_refuter_and_an_inventoried_quantity():
    inv = ["churn_30d", "onboarding_completed", "signup_week"]
    good = [
        {
            "id": "H1",
            "claim": "completing onboarding lowers 30-day churn",
            "estimand": {"quantity": "churn_30d"},
            "refuted_if": "the adjusted risk difference's 95% interval lies above -0.5 pp",
        }
    ]
    assert hypotheses_falsifiable(good, inv)["status"] == "pass"
    bad = [{"id": "H2", "claim": "users feel better", "estimand": {"quantity": "sentiment"}, "refuted_if": ""}]
    r = hypotheses_falsifiable(bad, inv)
    assert (
        r["status"] == "fail" and r["details"]["no_refuted_if"] == ["H2"] and r["details"]["quantity_not_in_inventory"] == ["H2"]
    )
    assert hypotheses_falsifiable([], inv)["status"] == "error"


def test_stop_rule_recorded():
    ok = {
        "generation_stop_rule": "covered",
        "directions": [{"id": "d1", "inquiry_stop_criterion": "interval excludes 0 or lies inside ±0.5 pp"}],
    }
    assert stop_rule_recorded(ok)["status"] == "pass"
    assert stop_rule_recorded({"generation_stop_rule": "tired", "directions": []})["status"] == "fail"
    assert stop_rule_recorded({"generation_stop_rule": "budget", "directions": [{"id": "d1"}]})["status"] == "fail"


def test_model_knowledge_labelled_and_generated_refused():
    claims = [{"id": "c1", "provenance": "authored"}, {"id": "c2", "provenance": "model", "label": MODEL_LABEL}]
    assert model_knowledge_labelled(claims)["status"] == "pass"
    assert model_knowledge_labelled(claims + [{"id": "c3", "provenance": "model"}])["status"] == "fail"
    assert model_knowledge_labelled([{"id": "c4", "provenance": "generated"}])["status"] == "fail"
