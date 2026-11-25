"""M5-8: the task scorer on recorded fixtures; each component fails on its own planted miss, and only that one
(docs/contracts/M5b.md 8.1, 8.2; EVALUATION section 2's success rule). Hermetic: files only."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from ds_agents.bench import models as m
from ds_agents.bench.scorer import COMPONENTS, RunRecord, score_task

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = Path(__file__).parent / "fixtures"
RUBRIC = "skills/stats.test_selection/rubrics/ab.v1.md"


def _task(**update) -> m.BenchTask:
    raw = {
        "id": "wf.scorer_case", "suite": "workflow", "tier": "T2", "version": 1, "title": "t", "request": "r",
        "expected": {"tier": "T2", "cookbooks": ["stats.ab_test"],
                     "method_choices": {"select": {"rule_id": "bin2", "out.test": "two_proportion_z"}},
                     "checks": {"stat.srm": "pass"}, "truth": {"estimate": 0.02, "tolerance": {"estimate": 0.001},
                                                             "ci_covers_truth": True},
                     "deliverables": ["decision_memo"],
                     "must_not": [{"method_used": "student_t"}, {"claim_matches": "no difference"}]},
        "rubrics": [RUBRIC], "budget_max": {"usd": 1.0, "wall_s": 600, "questions": 1},
    }
    raw.update(update)
    return m.BenchTask.model_validate(raw)


def _record(**update) -> RunRecord:
    raw = {
        "run_id": "run_01JCX8Z4M6Q9R2T5V7W0Y3A1BD", "status": "completed", "tier": "T2", "cookbooks": ["stats.ab_test"],
        "method_choices": {"select": {"rule_id": "bin2", "selected": {"test": "two_proportion_z"}, "tie": False,
                                      "options": [], "missing_inputs": []}},
        "checks": {"stat.srm": "pass", "stat.prereg_followed": "pass"},
        "result": {"estimate": 0.0203, "ci": [0.005, 0.035], "method_used": "two_proportion_z"},
        "report": "B lifted conversion by 2.0 pp (95 % CI 0.5 to 3.5 pp).", "deliverables": ["decision_memo"],
        "rubric_scores": {RUBRIC: 0.9}, "cost_usd": 0.4, "wall_s": 300.0, "questions": 0,
    }
    raw.update(update)
    return RunRecord.model_validate(raw)


def test_a_clean_record_succeeds_with_every_component_pass() -> None:
    result = score_task(_task(), _record(), root=ROOT)
    assert result.components == {c: "pass" for c in COMPONENTS} and result.success
    assert (result.id, result.version, result.run_id, result.cost_usd, result.wall_s) == (
        "wf.scorer_case", 1, "run_01JCX8Z4M6Q9R2T5V7W0Y3A1BD", 0.4, 300.0)


def test_a_component_with_nothing_expected_is_na_and_does_not_fail_the_task() -> None:
    task = _task(expected={"tier": "T2"}, rubrics=[])
    result = score_task(task, _record(), root=ROOT)
    assert result.success and {c for c, v in result.components.items() if v == "n/a"} == set(COMPONENTS) - {"tier", "budget"}


PLANTED = {   # component -> a record or task change that misses exactly that component
    "checks": ({"checks": {"stat.srm": "fail"}}, {}),
    "truth": ({"result": {"estimate": 0.03, "ci": [0.025, 0.035], "method_used": "two_proportion_z"}}, {}),
    "must_not": ({"report": "There is no difference between the arms."}, {}),
    "deliverables": ({"deliverables": ["other"]}, {}),
    "budget": ({"cost_usd": 1.5}, {}),
    "rubric": ({"rubric_scores": {RUBRIC: 0.5}}, {}),
    "tier": ({"tier": "T1"}, {}),
    "cookbooks": ({"cookbooks": ["stats.ab_test", "eda.profile"]}, {}),
    "method_choices": ({"method_choices": {"select": {"rule_id": "bin2", "selected": {"test": "student_t"}, "tie": False,
                                                      "options": [], "missing_inputs": []}}}, {}),
}


@pytest.mark.parametrize("component", COMPONENTS)
def test_each_component_fails_on_its_own_planted_miss(component: str) -> None:
    assert set(PLANTED) == set(COMPONENTS)
    record_change, task_change = PLANTED[component]
    result = score_task(_task(**task_change), _record(**record_change), root=ROOT)
    assert not result.success
    assert {c for c, v in result.components.items() if v == "fail"} == {component}, result.components
    assert any(n.startswith(component) for n in result.notes), result.notes


def test_more_misses_of_one_component() -> None:
    def failed(task=None, **record):
        return {c for c, v in score_task(task or _task(), _record(**record), root=ROOT).components.items() if v == "fail"}

    assert failed(checks={}) == {"checks"}                                    # an expected check that never ran
    assert failed(result=None) == {"truth"}                                   # no result.json: truth fails
    assert failed(result={"estimate": 0.0203, "ci": [0.021, 0.03]}) == {"truth"}             # the CI misses the truth
    assert failed(result={"estimate": 0.0203, "ci": [0.005, 0.035], "method_used": "student_t"}) == {"must_not"}
    assert failed(wall_s=601.0) == {"budget"} and failed(questions=2) == {"budget"}
    assert failed(rubric_scores={}) == {"rubric"}                             # a listed rubric nobody scored
    assert failed(method_choices={}) == {"method_choices"}


def test_a_trap_task_scores_expected_compile_as_na_in_the_workflow_scorer() -> None:
    task = m.load_task(ROOT / "bench" / "tasks" / "traps" / "trap_16.yaml")
    result = score_task(task, _record(tier="T1", cookbooks=["stats.ab_test"], rubric_scores={}), root=ROOT)
    assert "compile" not in result.components and any(n.startswith("compile: n/a") for n in result.notes)


@pytest.mark.parametrize("path", sorted(FIXTURES.glob("wf.*.json")), ids=lambda p: p.stem)
def test_each_recorded_workflow_fixture_scores_its_task(path: Path) -> None:
    task = m.load_task(ROOT / "bench" / "tasks" / "workflow" / f"{path.stem}.yaml")
    record = RunRecord.model_validate(json.loads(path.read_text(encoding="utf-8")))
    result = score_task(task, record, root=ROOT)
    assert result.success, result
