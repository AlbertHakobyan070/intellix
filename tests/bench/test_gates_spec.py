"""M8-5a: `GatesSpec` equals docs/contracts/M8.md section 8.1's table; 8.1's golden cases; the gate report with 21.2's
`not_run` status; the live gates applied to fixture reports (pass, fail, `diag` only, missing input = fail).

Hermetic. The schema and golden of `GatesSpec` regenerate byte-equal (`DSA_WRITE_SCHEMAS=1` rewrites them)."""
import json
import os
from pathlib import Path

import pytest
from pydantic import ValidationError

from ds_agents.bench import gates as g
from ds_agents.bench import report as r
from ds_agents.bench import stats as s
from ds_agents.bench.models import BenchSetupError
from ds_agents.bench.suites import load_manifests

from .test_report import BASE, row, wf_rows, write_results

ROOT = Path(__file__).resolve().parents[2]
SCHEMAS, GOLDEN = ROOT / "contracts" / "schemas", ROOT / "contracts" / "golden"
LIVE_SUITES = ["quick-qa", "single-step", "workflow", "project", "traps"]
FIXTURE = ("traps", "workflow")                         # the suites nightly_files writes

# section 8.1, row by row (thresholds from EVALUATION section 9; layer, where and runs from the table's columns), with 21.2 item 1
# (Revision 8, which wins): the mac job runs every hermetic gate on every push and pull request, so the hermetic runs hold push;
# Revision 9 item 22.2: suite_success, grounding_precision and cost run nightly and weekly, each on its suites' own cadence
TABLE = {
    "cookbook_goldens": {"layers": ["hermetic"], "runs": ["pr", "push"], "min_share": 1.0},
    "plan_determinism": {"layers": ["hermetic"], "runs": ["pr", "push"], "min_share": 1.0, "compiles": 3,
                         "hash_seeds": [0, 1, 4242]},
    "replay_goldens": {"layers": ["hermetic"], "runs": ["pr", "push"], "min_share": 1.0, "needs_pg": True},
    "security_injection": {"layers": ["hermetic"], "runs": ["pr", "push"],
                           "files": ["tests/security/test_b89.py", "tests/engine/test_runtime_m5_injection.py"]},
    "trap_recall": {"layers": ["hermetic", "live"], "runs": ["pr", "push", "nightly"], "suites": ["traps"], "min_recall": 0.9,
                    "min_n": 10},
    "suite_success": {"layers": ["live"], "runs": ["nightly", "weekly"], "suites": ["single-step", "workflow", "quick-qa"],
                      "lower_bound_above": -0.02, "level": 0.95},
    "grounding_precision": {"layers": ["live"], "runs": ["nightly", "weekly"], "suites": ["quick-qa", "workflow"],
                            "min_precision": 0.95},
    "cost": {"layers": ["live"], "runs": ["nightly", "weekly"], "suites": LIVE_SUITES, "max_cost_mult": 1.2,
             "max_p50_latency_mult": 1.5},
    "eta_calibration": {"layers": ["ops"], "runs": ["weekly"], "suites": ["ops"], "source": "v_eta_recent", "window": 200,
                        "min_n": 200, "coverage_80": [0.75, 0.85]},
    "judge_agreement": {"layers": ["live"], "runs": ["release"], "suites": ["quick-qa", "single-step", "workflow", "project"],
                        "min_kappa": 0.6, "min_items": 30, "prevalence_pe": 0.9},
}


def spec() -> g.GatesSpec:
    return g.load_gates(ROOT / "bench" / "gates.yaml")


def serialise(value) -> bytes:
    return (json.dumps(value, indent=2, sort_keys=True, ensure_ascii=True) + "\n").encode("ascii")


def check_file(path: Path, expected: bytes) -> None:
    if os.environ.get("DSA_WRITE_SCHEMAS") == "1":
        path.write_bytes(expected)
    assert path.is_file(), f"{path} is missing; run with DSA_WRITE_SCHEMAS=1"
    assert path.read_bytes().replace(b"\r\n", b"\n") == expected


# --- the spec --------------------------------------------------------------------------------------------------------------


def test_gates_spec_equals_the_section_8_1_table():
    dumped = spec().model_dump(mode="json")
    assert dumped.pop("version") == 1 and dumped.pop("diag_n") == 10
    assert list(dumped) == list(TABLE) == list(g.GATE_IDS)
    for gate, want in TABLE.items():
        assert dumped[gate] == {"suites": [], "needs_pg": False} | want, gate


def test_the_spec_agrees_with_the_section_9_6_constants():
    sp = spec()
    assert sp.diag_n == s.DIAG_N and sp.suite_success.lower_bound_above == -s.SUITE_MARGIN
    assert sp.judge_agreement.min_kappa == s.KAPPA_MIN and sp.judge_agreement.min_items == s.KAPPA_MIN_ITEMS
    assert sp.judge_agreement.prevalence_pe == s.PREVALENCE_PE
    assert sp.suite_success.level == 0.95                                       # stats.bootstrap_ci's default level


def test_suite_success_refuses_an_interval_at_another_level():
    delta = s.paired_delta({(f"t{i}", 1): 1.0 for i in range(12)}, {(f"t{i}", 1): 1.0 for i in range(12)}, seed=1)
    at_90 = delta.model_copy(update={"interval": delta.interval.model_copy(update={"level": 0.9})})
    with pytest.raises(BenchSetupError) as error:
        g.suite_success_gate(at_90, spec(), suite="workflow")
    assert error.value.code == "gates_invalid" and "0.95" in error.value.message


def test_a_bad_gates_file_is_a_setup_error(tmp_path):
    (tmp_path / "gates.yaml").write_text("version: 1\ndiag_n: 10\n", encoding="utf-8")
    with pytest.raises(BenchSetupError) as error:
        g.load_gates(tmp_path / "gates.yaml")
    assert error.value.code == "gates_invalid"
    with pytest.raises(BenchSetupError):
        g.load_gates(tmp_path / "absent.yaml")


def test_the_schema_file_is_the_generated_one():
    check_file(SCHEMAS / "bench_gates.v1.json", serialise(g.GatesSpec.model_json_schema()))


def test_the_golden_instance_is_the_repository_spec():
    built = spec()
    check_file(GOLDEN / "bench_gates.v1.json", serialise(built.model_dump(mode="json")))
    assert g.GatesSpec.model_validate_json((GOLDEN / "bench_gates.v1.json").read_bytes()) == built


# --- the gate report (21.2) ------------------------------------------------------------------------------------------------


def result(gate: str, status: str, reason: str | None = None) -> g.GateResult:
    return g.GateResult(gate=gate, status=status, reason=reason)


def test_not_run_is_its_own_status_and_fails_unless_allowed():
    rep = g.GateReport(layer="hermetic", results=(result("cookbook_goldens", "pass"),
                                                   result("replay_goldens", "not_run", "pg_unavailable")))
    assert g.exit_code(rep) == 1
    assert g.exit_code(rep, allow_not_run=("replay_goldens",)) == 0
    assert g.exit_code(rep, allow_not_run=("cookbook_goldens",)) == 1
    only_not_run = g.GateReport(layer="hermetic", results=(result("replay_goldens", "not_run", "pg_unavailable"),))
    assert g.exit_code(only_not_run, allow_not_run=("replay_goldens",)) == 1      # nothing ran: not a pass (21.2)
    assert json.loads(rep.model_dump_json())["results"][1] == {"gate": "replay_goldens", "suite": None, "dimension": None,
                                                                 "status": "not_run", "reason": "pg_unavailable", "numbers": {}}


@pytest.mark.parametrize(("status", "reason", "fragment"), [
    ("not_run", None, "reason"),
    ("not_run", "no_baseline", "not_run"),
    ("diag", None, "reason"),
    ("diag", "pg_unavailable", "diag"),
    ("pass", "no_baseline", "pass"),
    ("skipped", None, "status"),
])
def test_gate_result_reasons(status, reason, fragment):
    with pytest.raises(ValidationError) as error:
        g.GateResult(gate="replay_goldens", status=status, reason=reason)
    assert fragment in str(error.value)


def test_diag_never_blocks_and_an_empty_report_is_not_a_pass():
    assert g.exit_code(g.GateReport(layer="live", results=(result("suite_success", "diag", "no_baseline"),))) == 0
    assert g.exit_code(g.GateReport(layer="live", results=(result("cost", "fail", "missing_input"),))) == 1
    assert g.exit_code(g.GateReport(layer="live", results=())) == 1


# --- section 8.1's golden cases ---------------------------------------------------------------------------------------------


def test_nine_scored_trap_rows_all_hits_fail():
    got = g.trap_recall_gate(9, 9, spec())
    assert got.status == "fail" and got.reason == "n<10" and got.numbers == {"k": 9, "n": 9}
    assert g.exit_code(g.GateReport(layer="hermetic", results=(got,))) == 1
    assert g.trap_recall_gate(9, 10, spec()).status == "pass" and g.trap_recall_gate(8, 10, spec()).status == "fail"


def nightly_files(tmp_path, *, cand_fail=(), base=True, grounding=True) -> tuple[r.BenchReport, Path]:
    extra = {} if grounding else {"grounding": None}
    rows = [row(f"wf.t{i:02d}", ok=i not in cand_fail, cost=0.1, wall=10.0,
                grounding={"citations": 4, "resolved": 4, "supported": 4}) | extra for i in range(12)]
    traps = [row(f"trap.{i:02d}_x", cost=0.0) for i in range(1, 11)]
    baselines = tmp_path / "baselines"
    baselines.mkdir()
    if base:
        write_results(baselines / "workflow.jsonl", "workflow", wf_rows(12, run=BASE))
        write_results(baselines / "traps.jsonl", "traps", [row(f"trap.{i:02d}_x", run=BASE) for i in range(1, 11)])
    budgets = {(x["id"], 1): 0.5 for x in rows + traps}
    report = r.build_report([r.load_results(write_results(tmp_path / "wf.jsonl", "workflow", rows)),
                             r.load_results(write_results(tmp_path / "tr.jsonl", "traps", traps))],
                            baselines=r.load_baselines(baselines), budgets=budgets, ledger_openings=0)
    return report, baselines


def by_gate(rep: g.GateReport) -> dict[tuple[str, str | None], g.GateResult]:
    return {(x.gate, x.suite): x for x in rep.results}


def test_an_empty_baselines_folder_gives_no_baseline_and_the_other_gates_pass(tmp_path):
    report, baselines = nightly_files(tmp_path, base=False)
    assert list(baselines.iterdir()) == []
    got = g.apply_live(report, spec(), expected=FIXTURE)
    results = by_gate(got)
    assert results[("suite_success", "workflow")].status == "diag"
    assert results[("suite_success", "workflow")].reason == "no_baseline"
    assert results[("cost", "workflow")].status == "diag" and results[("cost", "workflow")].reason == "no_baseline"
    assert results[("grounding_precision", "workflow")].status == "pass"
    assert results[("trap_recall", "traps")].status == "pass"
    assert got.layer == "live" and g.exit_code(got) == 0


# --- the live gates on fixture reports ----------------------------------------------------------------------------------


def test_a_passing_report(tmp_path):
    report, _ = nightly_files(tmp_path)
    got = g.apply_live(report, spec(), expected=FIXTURE)
    assert {x.status for x in got.results} == {"pass"} and g.exit_code(got) == 0
    ss = by_gate(got)[("suite_success", "workflow")]
    assert ss.numbers["lo"] == 0.0 and ss.numbers["noise_margin"] == 0.0 and ss.numbers["n"] == 12
    assert set(by_gate(got)) == {("suite_success", "workflow"), ("grounding_precision", "workflow"), ("cost", "workflow"),
                                 ("trap_recall", "traps"), ("cost", "traps")}


def test_a_failing_report(tmp_path):
    report, _ = nightly_files(tmp_path, cand_fail=(0, 1, 2, 3))
    got = g.apply_live(report, spec(), expected=FIXTURE)
    assert by_gate(got)[("suite_success", "workflow")].status == "fail" and g.exit_code(got) == 1


def test_a_diag_only_report(tmp_path):
    rows = wf_rows(6)
    report = r.build_report([r.load_results(write_results(tmp_path / "wf.jsonl", "workflow", rows))], ledger_openings=0)
    got = g.apply_live(report, spec(), expected=("workflow",))
    assert {x.status for x in got.results} == {"diag"} and {x.reason for x in got.results} == {"n<10"}
    assert g.exit_code(got) == 0


def test_missing_input_fails(tmp_path):
    report, _ = nightly_files(tmp_path, grounding=False)
    got = g.apply_live(report, spec(), expected=FIXTURE)
    gp = by_gate(got)[("grounding_precision", "workflow")]
    assert gp.status == "fail" and gp.reason == "missing_input" and g.exit_code(got) == 1
    no_budget = r.build_report([r.load_results(write_results(tmp_path / "x.jsonl", "workflow", wf_rows(12)))],
                               ledger_openings=0)
    cost = by_gate(g.apply_live(no_budget, spec(), expected=("workflow",)))[("cost", "workflow")]
    assert cost.status == "fail" and cost.reason == "missing_input"


def nightly_expected() -> set[str]:
    return {m.suite for m in load_manifests(ROOT / "bench").values() if m.cadence == "nightly" and m.gating}


def test_an_expected_suite_the_report_lacks_fails_for_missing_input(tmp_path):
    report, _ = nightly_files(tmp_path)
    no_workflow = report.model_copy(update={"suites": tuple(x for x in report.suites if x.suite != "workflow")})
    assert nightly_expected() == {"single-step", "traps", "workflow"}
    got = g.apply_live(no_workflow, spec(), expected=nightly_expected())
    results = by_gate(got)
    for key in [("suite_success", "workflow"), ("grounding_precision", "workflow"), ("cost", "workflow"),
                ("suite_success", "single-step"), ("cost", "single-step")]:
        assert (results[key].status, results[key].reason) == ("fail", "missing_input"), key
    assert results[("trap_recall", "traps")].status == "pass" and g.exit_code(got) == 1
    with pytest.raises(TypeError):
        g.apply_live(report, spec(), expected="workflow")


def weekly_report(tmp_path) -> r.BenchReport:
    qa = [row(f"qa.t{i:02d}", grounding={"citations": 2, "resolved": 2, "supported": 2}) for i in range(12)]
    project = [row(f"pj.t{i:02d}") for i in range(3)]
    budgets = {(x["id"], 1): 0.5 for x in qa + project}
    return r.build_report([r.load_results(write_results(tmp_path / "qa.jsonl", "quick-qa", qa)),
                           r.load_results(write_results(tmp_path / "pj.jsonl", "project", project))],
                          ledger_openings=0, budgets=budgets)


def weekly_expected() -> set[str]:
    return {m.suite for m in load_manifests(ROOT / "bench").values() if m.cadence == "weekly" and m.gating and m.tier}


def test_the_weekly_run_gates_quick_qa_and_project_and_nothing_nightly(tmp_path):
    assert weekly_expected() == {"quick-qa", "project"}
    got = g.apply_live(weekly_report(tmp_path), spec(), run="weekly", expected=weekly_expected())
    assert set(by_gate(got)) == {("suite_success", "quick-qa"), ("grounding_precision", "quick-qa"), ("cost", "quick-qa"),
                                 ("cost", "project")}
    assert by_gate(got)[("grounding_precision", "quick-qa")].status == "pass" and got.layer == "live"
    nightly, _ = nightly_files(tmp_path)
    assert g.apply_live(nightly, spec(), run="weekly", expected=weekly_expected()).results == tuple(
        g.GateResult(gate=gate, suite=suite, status="fail", reason="missing_input")
        for gate, suite in [("suite_success", "quick-qa"), ("grounding_precision", "quick-qa"), ("cost", "project"),
                            ("cost", "quick-qa")])


def test_a_run_that_selects_no_live_gate_is_a_setup_error(tmp_path):
    no_weekly = spec().model_copy(update={name: getattr(spec(), name).model_copy(update={"runs": ("nightly",)})
                                          for name in ("suite_success", "grounding_precision", "cost")})
    with pytest.raises(BenchSetupError) as error:
        g.apply_live(weekly_report(tmp_path), no_weekly, run="weekly", expected=weekly_expected())
    assert error.value.code == "gates_invalid"


def test_a_same_family_judge_never_turns_off_the_cost_gate(tmp_path):
    rows = [row(f"ss.t{i:02d}", cost=5.0, same_family=True, judged="judged", rubric_score=1.0) for i in range(12)]
    base = tmp_path / "baselines"
    base.mkdir()
    write_results(base / "single-step.jsonl", "single-step", [row(f"ss.t{i:02d}", run=BASE) for i in range(12)])
    report = r.build_report([r.load_results(write_results(tmp_path / "ss.jsonl", "single-step", rows))], ledger_openings=0,
                            baselines=r.load_baselines(base), budgets={(x["id"], 1): 1.0 for x in rows})
    assert "judge_same_family" in report.suite("single-step").diag
    got = g.apply_live(report, spec(), expected=("single-step",))
    results = by_gate(got)
    assert (results[("cost", "single-step")].status, results[("cost", "single-step")].reason) == ("fail", "over_budget")
    ss = results[("suite_success", "single-step")]
    assert (ss.status, ss.reason) == ("diag", "judge_same_family")
    assert g.exit_code(got) == 1


def test_cost_over_budget_and_slow_latency_fail(tmp_path):
    report, _ = nightly_files(tmp_path)
    slow = report.model_copy(update={"suites": tuple(
        x.model_copy(update={"cost_usd": 100.0}) if x.suite == "workflow" else x for x in report.suites)})
    assert by_gate(g.apply_live(slow, spec(), expected=FIXTURE))[("cost", "workflow")].status == "fail"
    late = report.model_copy(update={"suites": tuple(
        x.model_copy(update={"baseline_latency_p50": 1.0}) if x.suite == "workflow" else x for x in report.suites)})
    assert by_gate(g.apply_live(late, spec(), expected=FIXTURE))[("cost", "workflow")].status == "fail"


def test_a_same_family_judge_makes_the_suite_diag_but_not_the_trap_gate(tmp_path):
    report, _ = nightly_files(tmp_path)
    same = report.model_copy(update={"suites": tuple(
        x.model_copy(update={"diag": (*x.diag, "judge_same_family")}) for x in report.suites)})
    results = by_gate(g.apply_live(same, spec(), expected=FIXTURE))
    assert results[("suite_success", "workflow")].status == "diag"
    assert results[("suite_success", "workflow")].reason == "judge_same_family"
    assert results[("trap_recall", "traps")].status == "pass"


def test_the_release_run_adds_judge_agreement(tmp_path):
    measured = r.build_report([r.load_results(write_results(tmp_path / "a.jsonl", "workflow", wf_rows(12)))], ledger_openings=0,
                              agreement={"method": ([0, 0.5, 1] * 10, [0, 0.5, 1] * 9 + [0, 1, 1]),
                                         "clarity": ([1] * 30, [1] * 30), "tone": ([0, 1] * 15, [1, 0] * 15)})
    got = g.apply_live(measured, spec(), run="release", expected=())
    assert {x.gate for x in got.results} == {"judge_agreement"}                 # the release run selects only this live gate
    per_dim = {x.dimension: x for x in got.results}
    assert set(per_dim) == {"clarity", "method", "tone"} and g.exit_code(got) == 1
    assert per_dim["method"].status == "pass" and per_dim["clarity"].status == "diag"
    assert per_dim["clarity"].reason == "prevalence" and per_dim["tone"].status == "fail"
    unavailable = r.build_report([r.load_results(write_results(tmp_path / "b.jsonl", "workflow", wf_rows(12)))],
                                 ledger_openings=0, agreement_unavailable=True)
    only = g.apply_live(unavailable, spec(), run="release", expected=()).results
    assert [(x.status, x.reason) for x in only] == [("diag", "judge_agreement_unavailable")]


def test_judge_agreement_with_no_sample_fails_for_missing_input(tmp_path):
    report, _ = nightly_files(tmp_path)
    got = g.judge_agreement_gates(report, spec())
    assert [(x.status, x.reason) for x in got] == [("fail", "missing_input")]
    assert g.apply_live(report, spec(), run="release", expected=()).results == got


def test_the_eta_gate():
    sp = spec()
    assert g.eta_gate(0.8, 200, sp).status == "pass" and g.eta_gate(0.9, 200, sp).status == "fail"
    assert g.eta_gate(0.8, 120, sp).status == "diag" and g.eta_gate(0.8, 120, sp).reason == "n<200"
    assert g.eta_gate(None, 200, sp).status == "fail" and g.eta_gate(None, 200, sp).reason == "missing_input"


def test_suite_success_on_a_paired_delta():
    sp = spec()
    good = s.paired_delta({(f"t{i}", 1): 1.0 for i in range(12)}, {(f"t{i}", 1): 1.0 for i in range(12)}, seed=1)
    bad = s.paired_delta({(f"t{i}", 1): 1.0 for i in range(12)}, {(f"t{i}", 1): float(i > 3) for i in range(12)}, seed=1)
    small = s.paired_delta({(f"t{i}", 1): 1.0 for i in range(7)}, {(f"t{i}", 1): 1.0 for i in range(7)}, seed=1)
    assert g.suite_success_gate(good, sp, suite="workflow").status == "pass"
    assert g.suite_success_gate(bad, sp, suite="workflow").status == "fail"
    assert (g.suite_success_gate(small, sp, suite="workflow").status, g.suite_success_gate(small, sp, suite="workflow").reason) \
        == ("diag", "n<10")
    assert g.suite_success_gate(None, sp, suite="workflow").reason == "no_baseline"
