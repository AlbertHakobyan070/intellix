"""M8-5a: `bench.report` (docs/contracts/M8.md section 7.10, with sections 7.3, 7.8, 9.3 and EVALUATION section 11).

Hermetic. Result files are written to `tmp_path` in M5b section 8.4's format (one `TaskResult` line per row with section 7.3's
fields, then the summary line). The schemas and goldens of `BenchRun` and `BenchReport` regenerate byte-equal
(`DSA_WRITE_SCHEMAS=1` rewrites them)."""
import json
import os
from pathlib import Path

import pytest

from ds_agents.bench import report as r
from ds_agents.bench import stats as s
from ds_agents.bench.models import BenchSetupError, load_tasks

ROOT = Path(__file__).resolve().parents[2]
SCHEMAS, GOLDEN = ROOT / "contracts" / "schemas", ROOT / "contracts" / "golden"
RUN_A = "bench_01JD00000000000000000000AA"
RUN_B = "bench_01JD00000000000000000000BB"
BASE = "bench_01JD00000000000000000000CC"
COMPONENTS = ("checks", "truth", "must_not", "deliverables", "budget", "rubric", "tier", "cookbooks", "method_choices")


def row(task: str, *, ok: bool = True, rep: int = 1, version: int = 1, run: str = RUN_A, cost: float = 0.1, wall: float = 10.0,
        **over) -> dict:
    components = {c: "n/a" for c in COMPONENTS} | {"checks": "pass" if ok else "fail"}
    out = {"id": task, "version": version, "run_id": None, "components": components, "success": ok, "cost_usd": cost,
           "wall_s": wall, "notes": [], "bench_run_id": run, "rep": rep, "split": "dev", "judged": "n/a", "rubric_score": None,
           "judge": None, "same_family": None, "grounding": None, "cold": False, "skipped": None}
    return out | over


def unjudged(task: str, reason: str = "judge_budget", **over) -> dict:
    base = row(task, ok=False, judged="unjudged", **over)
    base["components"] = base["components"] | {"checks": "pass", "rubric": "fail"}
    base["notes"] = [reason]
    return base


def write_results(path: Path, suite: str, rows: list[dict]) -> Path:
    summary = {"suite": suite, "n": len(rows), "successes": sum(x["success"] for x in rows), "cost_usd": 0.0, "wall_s": 0.0}
    path.write_text("".join(json.dumps(x, sort_keys=True) + "\n" for x in [*rows, summary]), encoding="utf-8")
    return path


def wf_rows(n: int = 12, *, run: str = RUN_A, fail: tuple[int, ...] = (), **over) -> list[dict]:
    return [row(f"wf.t{i:02d}", ok=i not in fail, run=run,
                grounding={"citations": 4, "resolved": 4, "supported": 4}, **over) for i in range(n)]


def serialise(value) -> bytes:
    return (json.dumps(value, indent=2, sort_keys=True, ensure_ascii=True) + "\n").encode("ascii")


def check_file(path: Path, expected: bytes) -> None:
    if os.environ.get("DSA_WRITE_SCHEMAS") == "1":
        path.write_bytes(expected)
    assert path.is_file(), f"{path} is missing; run with DSA_WRITE_SCHEMAS=1"
    assert path.read_bytes().replace(b"\r\n", b"\n") == expected


# --- reading result files ------------------------------------------------------------------------------------------------


def test_load_results_reads_rows_and_the_summary(tmp_path):
    loaded = r.load_results(write_results(tmp_path / "a.jsonl", "workflow", wf_rows(3)))
    assert loaded.suite == "workflow" and loaded.bench_run_ids == (RUN_A,) and len(loaded.rows) == 3
    first = loaded.rows[0]
    assert first.result.id == "wf.t00" and first.rep == 1 and first.split == "dev" and first.grounding.citations == 4


def test_a_test_split_with_no_task_reads_as_n_0(tmp_path):
    path = tmp_path / "qa.jsonl"
    path.write_text(json.dumps({"suite": "quick-qa", "n": 0, "successes": 0, "cost_usd": 0.0, "wall_s": 0.0,
                                "bench_run_id": RUN_A}) + "\n", encoding="utf-8")
    assert r.load_results(path) == r.ResultsFile(suite="quick-qa", bench_run_ids=(RUN_A,), rows=())


def test_an_m5b_row_without_the_section_7_3_fields_reads_with_their_defaults(tmp_path):
    old = {k: v for k, v in row("wf.t00").items() if k in ("id", "version", "run_id", "components", "success", "cost_usd",
                                                             "wall_s", "notes")}
    path = write_results(tmp_path / "a.jsonl", "workflow", [old | {"bench_run_id": RUN_A}])
    got = r.load_results(path).rows[0]
    assert (got.rep, got.split, got.judged, got.cold, got.skipped) == (1, "dev", "n/a", False, None)


@pytest.mark.parametrize(("lines", "code"), [
    (["{not json"], "results_invalid"),
    ([json.dumps(row("wf.t00"))], "results_invalid"),                                       # no summary line
    ([json.dumps(row("wf.t00")), json.dumps({"suite": "workflow"}), json.dumps({"suite": "traps"})], "results_invalid"),
    ([json.dumps(row("wf.t00") | {"success": False}), json.dumps({"suite": "workflow"})], "results_invalid"),
    ([json.dumps(row("wf.t00")), json.dumps(row("wf.t00")), json.dumps({"suite": "workflow"})], "results_invalid"),
    ([json.dumps(row("wf.t00", bench_run_id=None)), json.dumps({"suite": "workflow"})], "results_unidentified"),
    ([json.dumps({"suite": "workflow", "n": 0})], "results_unidentified"),
    ([json.dumps({"suite": "workflow", "n": 1, "bench_run_id": RUN_A})], "results_unidentified"),     # rows are missing
    ([json.dumps({"suite": "workflow", "n": 0, "bench_run_id": "run_x"})], "results_unidentified"),
    ([json.dumps({"suite": "workflow", "n": 0, "bench_run_id": RUN_A, "setup_error": "task_missing"})],
     "results_unidentified"),                                                               # a setup error is not a run
    ([json.dumps(unjudged("wf.t00") | {"notes": []}), json.dumps({"suite": "workflow"})], "results_invalid"),
    ([json.dumps(unjudged("wf.t00") | {"components": row("wf.t00", ok=False)["components"]}), json.dumps({"suite": "workflow"})],
     "results_invalid"),
    ([json.dumps(row("wf.t00", grounding={"citations": 1, "resolved": 2, "supported": 0})), json.dumps({"suite": "workflow"})],
     "results_invalid"),                                                                    # resolved > citations: no
    ([json.dumps(row("wf.t00", grounding={"citations": 4, "resolved": 2, "supported": 3})), json.dumps({"suite": "workflow"})],
     "results_invalid"),                                                                    # supported > resolved: no
])
def test_load_results_refuses_bad_files(tmp_path, lines, code):
    path = tmp_path / "bad.jsonl"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    with pytest.raises(BenchSetupError) as error:
        r.load_results(path)
    assert error.value.code == code and "bad.jsonl" in error.value.message


def test_an_unreadable_file_is_a_setup_error(tmp_path):
    with pytest.raises(BenchSetupError) as error:
        r.load_results(tmp_path / "absent.jsonl")
    assert error.value.code == "results_invalid"


def test_baselines_from_an_empty_folder_are_none(tmp_path):
    assert r.load_baselines(tmp_path) == {}
    write_results(tmp_path / "workflow.jsonl", "workflow", wf_rows(2, run=BASE))
    assert set(r.load_baselines(tmp_path)) == {"workflow"}
    write_results(tmp_path / "single-step.jsonl", "workflow", wf_rows(2, run=BASE))
    with pytest.raises(BenchSetupError) as error:
        r.load_baselines(tmp_path)
    assert error.value.code == "baseline_invalid"
    with pytest.raises(BenchSetupError):
        r.load_baselines(tmp_path / "absent")


# --- the report ------------------------------------------------------------------------------------------------------------


def two_files(tmp_path) -> tuple[Path, Path]:
    a = write_results(tmp_path / "a.jsonl", "workflow", wf_rows(12, fail=(3, 7)))
    b = write_results(tmp_path / "b.jsonl", "single-step",
                      [row(f"ss.t{i:02d}", ok=i % 4 != 0, run=RUN_B) for i in range(11)])
    return a, b


def test_the_seed_and_every_interval_are_independent_of_file_order(tmp_path):
    a, b = two_files(tmp_path)
    one = r.build_report([r.load_results(a), r.load_results(b)], ledger_openings=0)
    two = r.build_report([r.load_results(b), r.load_results(a)], ledger_openings=0)
    assert one == two and one.seed == s.seed_of([RUN_A, RUN_B]) and one.bench_run_ids == (RUN_A, RUN_B)
    assert [x.suite for x in one.suites] == ["single-step", "workflow"]


def test_a_suite_reports_pass_at_1_with_its_interval_and_the_one_sample_interval_without_a_baseline(tmp_path):
    a, _ = two_files(tmp_path)
    rep = r.build_report([r.load_results(a)], ledger_openings=2)
    wf = rep.suite("workflow")
    assert wf.n == 12 and wf.rows == 12 and wf.k == 1 and wf.pass_at_1.mean == pytest.approx(10 / 12)
    assert wf.pass_at_1 == s.bootstrap_ci({(f"wf.t{i:02d}", 1): float(i not in (3, 7)) for i in range(12)}, seed=rep.seed)
    assert wf.no_baseline is True and wf.paired is None and "no_baseline" in wf.diag and wf.pass_at_3 is None
    assert rep.ledger_openings == 2 and "test split opened 2 times" in r.render_markdown(rep)


def test_pass_at_3_reps_and_the_task_unit(tmp_path):
    rows = [row(f"wf.t{i:02d}", ok=(i + j) % 3 != 0, rep=j) for i in range(10) for j in (1, 2, 3)]
    rep = r.build_report([r.load_results(write_results(tmp_path / "a.jsonl", "workflow", rows))], ledger_openings=0)
    wf = rep.suite("workflow")
    assert wf.n == 10 and wf.rows == 30 and wf.k == 3 and wf.pass_at_3 == 1.0 and wf.pass_at_1.n == 10
    assert wf.pass_at_1.mean == pytest.approx(2 / 3)


def test_small_suites_are_diag(tmp_path):
    rep = r.build_report([r.load_results(write_results(tmp_path / "a.jsonl", "workflow", wf_rows(9)))], ledger_openings=0)
    assert "n<10" in rep.suite("workflow").diag


def test_unjudged_and_skipped_rows_are_counted_apart_with_their_banners(tmp_path):
    rows = [*wf_rows(10), unjudged("wf.u01"), unjudged("wf.u02", "judge_refused_policy"), unjudged("wf.u03", "judge_suspect"),
            row("wf.s01", ok=False, skipped="budget", cost=0.0)
            | {"components": {c: "n/a" for c in COMPONENTS} | {"budget": "fail"}}]
    rep = r.build_report([r.load_results(write_results(tmp_path / "a.jsonl", "workflow", rows))], ledger_openings=0)
    wf = rep.suite("workflow")
    assert wf.n == 13 and wf.unjudged == 3
    assert wf.unjudged_reasons == {"judge_budget": 1, "judge_refused_policy": 1, "judge_suspect": 1}
    assert wf.skipped_budget == 1 and wf.skipped_tasks == ("wf.s01",) and wf.pass_at_1.mean == pytest.approx(10 / 13)
    names = {banner.name: banner.text for banner in rep.banners}
    assert names["bench_skipped_budget"] == "Some tasks were not run: the nightly bench budget was reached"
    assert names["judge_budget"] == "Some tasks were not judged (judge_budget)"
    assert names["judge_refused_policy"] == "Some tasks were not judged (judge_refused_policy)"
    assert names["judge_suspect"] == "Some tasks were not judged (judge_suspect)"


def test_rubric_mean_over_judged_rows_and_the_same_family_banner(tmp_path):
    rows = [row(f"wf.t{i:02d}", judged="judged", rubric_score=0.5 + i / 40, same_family=i == 0) for i in range(10)]
    rep = r.build_report([r.load_results(write_results(tmp_path / "a.jsonl", "workflow", rows))], ledger_openings=0)
    wf = rep.suite("workflow")
    assert wf.rubric_mean == pytest.approx(sum(0.5 + i / 40 for i in range(10)) / 10) and wf.judged == 10
    assert wf.same_family is True and "judge_same_family" in wf.diag
    assert any(b.name == "judge_same_family" and b.text.startswith("Judges share a model family") for b in rep.banners)


def test_trap_recall_is_k_of_n_with_wilson(tmp_path):
    rows = [row(f"trap.{i:02d}_x", ok=i != 4) for i in range(1, 12)]
    rep = r.build_report([r.load_results(write_results(tmp_path / "a.jsonl", "traps", rows))], ledger_openings=0)
    tr = rep.suite("traps").trap_recall
    assert (tr.k, tr.n) == (10, 11) and (tr.lo, tr.hi) == s.wilson(10, 11)
    assert rep.suite("workflow") is None


def test_a_trap_is_a_hit_only_when_every_rep_fired(tmp_path):
    rows = [row("trap.01_x", rep=1), row("trap.01_x", ok=False, rep=2), row("trap.02_x", rep=1), row("trap.02_x", rep=2)]
    rep = r.build_report([r.load_results(write_results(tmp_path / "a.jsonl", "traps", rows))], ledger_openings=0)
    assert (rep.suite("traps").trap_recall.k, rep.suite("traps").trap_recall.n) == (1, 2)


def test_grounding_cost_and_latency_with_cold_rows_beside(tmp_path):
    rows = [row(f"wf.t{i:02d}", cost=0.1 * (i + 1), wall=10.0 * (i + 1),
                grounding={"citations": 5, "resolved": 5, "supported": 4}) for i in range(10)]
    rows.append(row("wf.cold", cost=9.0, wall=900.0, cold=True, grounding={"citations": 5, "resolved": 4, "supported": 4}))
    tasks = {x["id"]: 0.5 for x in rows}
    rep = r.build_report([r.load_results(write_results(tmp_path / "a.jsonl", "workflow", rows))], ledger_openings=0,
                         budgets={(t, 1): usd for t, usd in tasks.items()})
    wf = rep.suite("workflow")
    assert wf.grounding.citations == 55 and wf.grounding.supported == 44 and wf.grounding_precision == pytest.approx(44 / 55)
    assert wf.cold == 1 and wf.latency.n == 10 and wf.latency.median == pytest.approx(55.0)
    assert wf.latency.q1 == s.quantile7([10.0 * (i + 1) for i in range(10)], 0.25)
    assert wf.cost.median == pytest.approx(0.55) and wf.cost_usd == pytest.approx(sum(0.1 * (i + 1) for i in range(10)) + 9.0)
    assert wf.budget_usd == pytest.approx(0.5 * 11)


def test_an_unjudged_row_supports_none_of_its_citations(tmp_path):
    # M8 8.1: unjudged counts as not supporting; its citations still count
    four = {"citations": 4, "resolved": 4, "supported": 4}
    rows = [*wf_rows(10), *(unjudged(f"wf.u{i:02d}", grounding=four) for i in range(2))]
    rep = r.build_report([r.load_results(write_results(tmp_path / "a.jsonl", "workflow", rows))], ledger_openings=0)
    wf = rep.suite("workflow")
    assert (wf.grounding.citations, wf.grounding.resolved, wf.grounding.supported) == (48, 48, 40)
    assert wf.grounding_precision == pytest.approx(40 / 48)
    none = [unjudged(f"wf.u{i:02d}", grounding={"citations": 4, "resolved": 4, "supported": 4}) for i in range(12)]
    rep = r.build_report([r.load_results(write_results(tmp_path / "b.jsonl", "workflow", none))], ledger_openings=0)
    assert rep.suite("workflow").grounding_precision == 0.0


def test_a_budget_for_a_task_not_given_leaves_the_budget_unknown(tmp_path):
    rows = wf_rows(10)
    rep = r.build_report([r.load_results(write_results(tmp_path / "a.jsonl", "workflow", rows))], ledger_openings=0,
                         budgets={("wf.t00", 1): 0.5})
    assert rep.suite("workflow").budget_usd is None


def test_budgets_from_task_files():
    tasks = load_tasks(ROOT / "bench" / "tasks")
    got = r.budgets_of(tasks.values())
    assert got[("wf.eda_profile_churn_01", tasks["wf.eda_profile_churn_01"].version)] == tasks[
        "wf.eda_profile_churn_01"].budget_max.usd


def test_the_paired_report_against_a_k3_baseline_uses_rep1_and_prints_se_and_the_noise_margin(tmp_path):
    base_rows = [row(f"wf.t{i:02d}", ok=i not in (1, 2), rep=j, run=BASE) for i in range(12) for j in (1, 2, 3)]
    cand = wf_rows(12, fail=(1, 5, 6))
    rep = r.build_report([r.load_results(write_results(tmp_path / "a.jsonl", "workflow", cand))], ledger_openings=0,
                         baselines={"workflow": r.load_results(write_results(tmp_path / "base.jsonl", "workflow", base_rows))})
    p = rep.suite("workflow").paired
    assert p.mcnemar_basis == "rep1" and (p.k_base, p.k_cand) == (3, 1)
    assert (p.mcnemar_b, p.mcnemar_c) == (2, 1) and p.mcnemar_p == s.mcnemar_exact(2, 1)
    assert p.delta == s.paired_delta({(f"wf.t{i:02d}", 1): float(i not in (1, 2)) for i in range(12)},
                                     {(f"wf.t{i:02d}", 1): float(i not in (1, 5, 6)) for i in range(12)}, seed=rep.seed)
    assert p.se == p.delta.interval.se and p.noise_margin == pytest.approx(3.6 * p.se)
    assert rep.suite("workflow").no_baseline is False and "no_baseline" not in rep.suite("workflow").diag
    md = r.render_markdown(rep)
    assert "McNemar basis rep1" in md and f"se {p.se:.4f}" in md and f"3.6 × se {p.noise_margin:.4f}" in md


def test_no_discordant_pair_gives_mcnemar_one(tmp_path):
    rows = wf_rows(10)
    rep = r.build_report([r.load_results(write_results(tmp_path / "a.jsonl", "workflow", rows))], ledger_openings=0,
                         baselines={"workflow": r.load_results(write_results(tmp_path / "b.jsonl", "workflow",
                                                                             wf_rows(10, run=BASE)))})
    p = rep.suite("workflow").paired
    assert p.mcnemar_p == 1.0 and p.mcnemar_basis == "majority" and p.delta.interval.mean == 0.0


def test_holm_across_suites_and_the_improved_overall_claim(tmp_path):
    base = write_results(tmp_path / "base.jsonl", "workflow", wf_rows(20, run=BASE, fail=tuple(range(12))))
    cand = write_results(tmp_path / "a.jsonl", "workflow", wf_rows(20))
    ss_base = write_results(tmp_path / "ssb.jsonl", "single-step",
                            [row(f"ss.t{i:02d}", run=BASE) for i in range(10)])
    ss = write_results(tmp_path / "ss.jsonl", "single-step", [row(f"ss.t{i:02d}", run=RUN_B) for i in range(10)])
    rep = r.build_report([r.load_results(cand), r.load_results(ss)], ledger_openings=0,
                         baselines={"workflow": r.load_results(base), "single-step": r.load_results(ss_base)})
    assert set(rep.holm) == {"workflow", "single-step"}
    assert rep.holm["workflow"].reject is True and rep.holm["single-step"].reject is False
    assert rep.holm["workflow"].p_adj == pytest.approx(min(1.0, 2 * s.mcnemar_exact(0, 12)))
    assert rep.improved_overall is True


def test_judge_agreement_per_dimension(tmp_path):
    a, _ = two_files(tmp_path)
    pairs = {"method": ([1] * 30, [1] * 29 + [0.5]), "clarity": ([1] * 15, [1] * 15)}
    rep = r.build_report([r.load_results(a)], ledger_openings=0, agreement=pairs)
    assert rep.agreement["method"] == s.agreement(*pairs["method"]) and rep.agreement["clarity"].verdict == "small_sample"
    unavailable = r.build_report([r.load_results(a)], ledger_openings=0, agreement_unavailable=True)
    assert unavailable.agreement == {} and any(b.name == "judge_agreement_unavailable" for b in unavailable.banners)
    with pytest.raises(ValueError):
        r.build_report([r.load_results(a)], ledger_openings=0, agreement=pairs, agreement_unavailable=True)


def test_the_report_holds_every_evaluation_section_11_field():
    suite_fields, report_fields = set(r.SuiteReport.model_fields), set(r.BenchReport.model_fields)
    # per suite n, pass@1 with its interval, rubric means, trap recall, grounding precision, cost and latency
    assert {"n", "pass_at_1", "pass_at_3", "rubric_mean", "unjudged", "trap_recall", "grounding_precision", "cost", "latency",
            "cost_usd", "cold", "diag", "paired", "no_baseline"} <= suite_fields
    # judge kappa, ETA coverage, Holm, banners, the ledger count, the seed
    assert {"agreement", "eta", "holm", "improved_overall", "banners", "ledger_openings", "seed", "b"} <= report_fields
    assert {"delta", "se", "noise_margin", "mcnemar_p", "mcnemar_basis"} <= set(r.Paired.model_fields)
    assert {"p_o", "p_e", "kappa", "ac1", "n"} <= set(s.Agreement.model_fields)


def test_eta_coverage_is_carried_and_printed(tmp_path):
    a, _ = two_files(tmp_path)
    rep = r.build_report([r.load_results(a)], ledger_openings=0, eta=r.EtaCoverage(n=40, coverage_80=0.8))
    assert rep.eta.coverage_80 == 0.8 and "ETA coverage@80 0.800 (n 40)" in r.render_markdown(rep)
    assert "ETA coverage: not measured" in r.render_markdown(r.build_report([r.load_results(a)], ledger_openings=0))


def test_no_result_file_is_refused():
    with pytest.raises(BenchSetupError) as error:
        r.build_report([], ledger_openings=0)
    assert error.value.code == "results_invalid"


def test_the_same_suite_twice_is_refused(tmp_path):
    a = r.load_results(write_results(tmp_path / "a.jsonl", "workflow", wf_rows(2)))
    b = r.load_results(write_results(tmp_path / "b.jsonl", "workflow", wf_rows(2, run=RUN_B)))
    with pytest.raises(BenchSetupError) as error:
        r.build_report([a, b], ledger_openings=0)
    assert error.value.code == "results_invalid"


def test_write_report_writes_json_and_markdown(tmp_path):
    a, b = two_files(tmp_path)
    rep = r.build_report([r.load_results(a), r.load_results(b)], ledger_openings=1)
    js, md = r.write_report(rep, tmp_path / "out")
    assert (js.name, md.name) == ("report.json", "report.md")
    assert r.BenchReport.model_validate_json(js.read_bytes()) == rep and js.read_bytes() == serialise(rep.model_dump(mode="json"))
    assert md.read_text(encoding="utf-8") == r.render_markdown(rep) and b"\r\n" not in md.read_bytes()


# --- schemas and goldens ---------------------------------------------------------------------------------------------------

GOLDEN_RUN = {"bench_run_id": RUN_A, "git_sha": "0123456789abcdef0123456789abcdef01234567", "suites": ["workflow"],
              "split": "dev", "mode": "live", "k": 1, "seed": 123456789, "engines_profile": "default",
              "judge_profile": "default", "judge2_profile": None, "anchor_run_ids": ["run_01JD0000000000000000000001"],
              "started_at": "2026-11-26T01:00:00Z", "finished_at": "2026-11-26T01:20:00Z", "ledger_openings": 0}


def golden_report() -> r.BenchReport:
    interval = {"mean": 0.8, "lo": 0.6, "hi": 1.0, "se": 0.1, "n": 10, "b": 2000, "seed": 123456789, "level": 0.95}
    spread = {"n": 10, "median": 0.1, "q1": 0.05, "q3": 0.2}
    suite = {"suite": "workflow", "splits": ["dev"], "n": 10, "rows": 10, "k": 1, "pass_at_1": interval, "pass_at_3": None,
             "rubric_mean": 0.75, "judged": 9, "unjudged": 1, "unjudged_reasons": {"judge_budget": 1}, "skipped_budget": 0,
             "skipped_setup": 0, "skipped_tasks": [], "trap_recall": None,
             "grounding": {"citations": 20, "resolved": 20, "supported": 19}, "grounding_precision": 0.95, "cost_usd": 1.0,
             "budget_usd": 2.0, "cost": spread, "latency": spread | {"median": 30.0, "q1": 20.0, "q3": 40.0}, "cold": 0,
             "baseline_latency_p50": 28.0, "same_family": False, "no_baseline": False, "diag": [],
             "paired": {"baseline_run_ids": [BASE],
                        "delta": {"n": 10, "interval": interval | {"mean": 0.0, "lo": -0.1, "hi": 0.1}, "base_only": [],
                                  "cand_only": []},
                        "se": 0.1, "noise_margin": 0.36, "mcnemar_basis": "rep1", "mcnemar_b": 1, "mcnemar_c": 1,
                        "mcnemar_p": 1.0, "k_base": 3, "k_cand": 1}}
    agreement = {"verdict": "prevalence", "agreement": {"n": 30, "p_o": 0.9833, "p_e": 0.9833, "kappa": 0.0, "ac1": 0.9661}}
    return r.BenchReport.model_validate({
        "bench_run_ids": [RUN_A], "seed": 123456789, "b": 2000, "suites": [suite],
        "holm": {"workflow": {"p_adj": 1.0, "reject": False}}, "improved_overall": False, "agreement": {"method": agreement},
        "agreement_unavailable": False, "eta": {"n": 40, "coverage_80": 0.8},
        "banners": [{"name": "judge_budget", "text": "Some tasks were not judged (judge_budget)"}], "ledger_openings": 0})


@pytest.mark.parametrize(("name", "model"), [("bench_run", r.BenchRun), ("bench_report", r.BenchReport)])
def test_the_schema_file_is_the_generated_one(name, model):
    check_file(SCHEMAS / f"{name}.v1.json", serialise(model.model_json_schema()))
    text = (SCHEMAS / f"{name}.v1.json").read_bytes()
    assert text.isascii() and json.loads(text)["additionalProperties"] is False


@pytest.mark.parametrize("name", ["bench_run", "bench_report"])
def test_the_golden_instance_validates_and_regenerates_byte_equal(name):
    built = r.BenchRun.model_validate(GOLDEN_RUN) if name == "bench_run" else golden_report()
    check_file(GOLDEN / f"{name}.v1.json", serialise(built.model_dump(mode="json")))
    assert type(built).model_validate_json((GOLDEN / f"{name}.v1.json").read_bytes()) == built


@pytest.mark.parametrize(("over", "fragment"), [
    ({"bench_run_id": "run_01JD0000000000000000000001"}, "bench_run_id"),
    ({"git_sha": "abc"}, "git_sha"),
    ({"started_at": "2026-11-26T01:00:00"}, "started_at"),
    ({"split": "train"}, "split"),
])
def test_bench_run_refuses(over, fragment):
    with pytest.raises(ValueError) as error:
        r.BenchRun.model_validate(GOLDEN_RUN | over)
    assert fragment in str(error.value)
