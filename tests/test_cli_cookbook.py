"""`dsa cookbook test <id>` (docs/contracts/M4b.md section 11, M4-7c; M4b-D29).

The content root is tests/fixtures/cookbooks/cookbook_cli: one T1 cookbook, `stats.mini_test`, modelled on
`stats.hypothesis_test` (a profiler step, a `tables.evaluate` step whose inputs hold `$profile` references, one executor) with
three goldens on M4-7p's seeded fixtures. A variant is the fixture tree copied under `tmp_path` with one golden or file edited.
The pure half needs pandas and scipy (the `checks` extra), as the skill-pack checks do. The live half runs against a fake
`LiveRunner`; `DbLiveRunner`'s refusals need no database (the `pg` tests are tests/test_cli_cookbook_live.py); nothing here is run
live."""
from __future__ import annotations

import importlib
import json
import shutil
import sys
from pathlib import Path

import pytest

pytest.importorskip("pandas")
pytest.importorskip("scipy")

from ds_agents import cli, cli_cookbook  # noqa: E402  (after the importorskip: the pure half needs the `checks` extra)
from ds_agents.cli_cookbook import UNPROVABLE, CookbookTestError, Golden, LiveResult  # noqa: E402
from ds_agents.plan.compiler import Compiled  # noqa: E402

REPO = Path(__file__).resolve().parents[1]
ROOT = REPO / "tests" / "fixtures" / "cookbooks" / "cookbook_cli"
ID = "stats.mini_test"
GOLDENS = "cookbooks/stats/goldens"


def run(capsys, *argv: str) -> tuple[int, dict | None, str]:
    code = cli.main(["cookbook", "test", *argv])
    captured = capsys.readouterr()
    return code, (json.loads(captured.out) if captured.out else None), captured.err


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    target = tmp_path / "content"
    shutil.copytree(ROOT, target)
    return target


def edit(root: Path, name: str, old: str, new: str) -> None:
    path = root / GOLDENS / name
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new), encoding="utf-8")


def by_golden(doc: dict) -> dict[str, dict]:
    return {g["golden"].split("/")[1]: g for g in doc["goldens"]}


def failed(golden: dict) -> list[str]:
    return [a["name"] for a in golden["assertions"] if a["status"] == "fail"]


# --- the pure half ------------------------------------------------------------------------------------------------------------


def test_shipped_fixture_goldens_pass(capsys) -> None:
    code, doc, err = run(capsys, ID, "--root", str(ROOT))
    assert (code, err) == (0, "")
    assert doc["status"] == "pass" and not doc["live"]
    goldens = by_golden(doc)
    assert set(goldens) == {"trap_long", "paired_wide", "clustered"}
    names = {a["name"] for a in goldens["trap_long"]["assertions"]}
    wanted = {"compile.digest_stable", "compile.steps", "compile.gates", "method_choice.select", "must_not.method_used=student_t"}
    assert wanted <= names
    assert len(goldens["trap_long"]["digest"]) == 64


def test_a_declared_type_the_data_contradicts_is_the_profiles_refusal(tree: Path, capsys) -> None:
    # trap15.csv holds non-integral values: declared ordinal, the profile raises outcome_type_mismatch, the golden fails
    edit(tree, "trap_long.yaml", "outcome_type: continuous", "outcome_type: ordinal")
    code, doc, err = run(capsys, ID, "--root", str(tree))
    assert code == 1 and failed(by_golden(doc)["trap_long"])[0] == "profile"
    assert "outcome_type_mismatch" in err


def test_wrong_rule_id_fails_and_names_the_rule(tree: Path, capsys) -> None:
    edit(tree, "trap_long.yaml", "rule_id: cont2,", "rule_id: cont2_paired,")
    code, doc, err = run(capsys, ID, "--root", str(tree))
    assert code == 1
    assert failed(by_golden(doc)["trap_long"]) == ["method_choice.select"]
    assert "rule_id = 'cont2', expected 'cont2_paired'" in err


def test_wrong_test_fails(tree: Path, capsys) -> None:
    edit(tree, "paired_wide.yaml", "paired_t}", "welch_t}")
    code, doc, _ = run(capsys, ID, "--root", str(tree))
    assert code == 1 and failed(by_golden(doc)["paired_wide"]) == ["method_choice.select"]


def test_must_not_on_the_plan_fails_when_the_choice_is_the_forbidden_method(tree: Path, capsys) -> None:
    edit(tree, "trap_long.yaml", "student_t", "welch_t")
    code, doc, _ = run(capsys, ID, "--root", str(tree))
    assert code == 1 and failed(by_golden(doc)["trap_long"]) == ["must_not.method_used=welch_t"]


def test_the_paired_golden_reads_the_wide_layout_through_value_columns(tree: Path, capsys) -> None:
    # paired12.csv: A,B wide; a wrong value column name is the profile's refusal, never a quiet pass
    edit(tree, "paired_wide.yaml", "[A, B]", "[A, Z]")
    code, doc, _ = run(capsys, ID, "--root", str(tree))
    assert code == 1 and failed(by_golden(doc)["paired_wide"]) == ["profile"]


def test_a_dropped_param_is_needs_answers(tree: Path, capsys) -> None:
    edit(tree, "paired_wide.yaml", "paired: true, ", "")
    code, doc, _ = run(capsys, ID, "--root", str(tree))
    assert code == 1
    (a,) = [a for a in by_golden(doc)["paired_wide"]["assertions"] if a["status"] == "fail"]
    assert a["name"] == "compile" and "stats.mini_test.paired" in a["detail"]


def test_an_expected_failure_passes_only_with_its_code(tree: Path, capsys) -> None:
    code, doc, _ = run(capsys, ID, "--root", str(tree))
    clustered = by_golden(doc)["clustered"]
    assert code == 0 and [a["name"] for a in clustered["assertions"] if a["name"] == "failure"] == ["failure"]
    edit(tree, "clustered.yaml", "failure: clustered_units", "failure: outcome_constant")
    code, doc, _ = run(capsys, ID, "--root", str(tree))
    assert code == 1 and failed(by_golden(doc)["clustered"]) == ["failure"]


def test_an_expected_failure_that_does_not_happen_fails(tree: Path, capsys) -> None:
    edit(tree, "clustered.yaml", "unit_column: unit}", "unit_column: null}")
    code, doc, _ = run(capsys, ID, "--root", str(tree))
    assert code == 1 and failed(by_golden(doc)["clustered"]) == ["failure"]


def test_three_compiles_must_give_one_digest(monkeypatch, capsys) -> None:
    real, calls = cli_cookbook.compile_plan, []

    def flaky(request, catalogue, context):
        result = real(request, catalogue, context)
        calls.append(1)
        return result.model_copy(update={"digest": f"{len(calls):064d}"}) if isinstance(result, Compiled) else result

    monkeypatch.setattr(cli_cookbook, "compile_plan", flaky)
    code, doc, _ = run(capsys, ID, "--root", str(ROOT))
    assert code == 1 and "compile.digest_stable" in failed(by_golden(doc)["trap_long"])
    assert len(calls) == 3 * 3                                      # three goldens, three compiles each


def test_the_profile_paths_of_the_select_step_are_resolved_against_the_profile(tree: Path, capsys) -> None:
    path = tree / "cookbooks" / "stats" / "mini_test.md"
    path.write_text(path.read_text(encoding="utf-8").replace("$profile.arms.n_min", "$profile.arms.nonsense"), encoding="utf-8")
    code, doc, err = run(capsys, ID, "--root", str(tree))
    names = failed(by_golden(doc)["trap_long"])
    assert code == 1 and any(n.startswith("reference_missing:") and n.endswith("arms.nonsense") for n in names)
    assert "reference_missing:" in err


def test_a_missing_design_module_is_a_named_refusal(tmp_path: Path, capsys) -> None:
    code, doc, err = run(capsys, ID, "--root", str(ROOT), "--checkout", str(tmp_path))
    assert (code, doc) == (2, None) and err.startswith("design_module_missing: ")
    with pytest.raises(CookbookTestError) as info:
        cli_cookbook.load_design(tmp_path)
    assert info.value.code == "design_module_missing"


def test_design_is_loaded_by_path_not_as_a_package_import() -> None:
    module = cli_cookbook.load_design(REPO)
    assert module.__name__ == "_dsa_kernel_design" and callable(module.outcome_and_arms)


def test_unknown_cookbook_and_bad_golden_are_named_refusals(tree: Path, capsys) -> None:
    code, _, err = run(capsys, "stats.nope", "--root", str(ROOT))
    assert code == 2 and err.startswith("cookbook_unknown: ")
    (tree / GOLDENS / "clustered.yaml").write_text("golden: x\ncookbook: stats.mini_test\nsurprise: 1\n", encoding="utf-8")
    code, _, err = run(capsys, ID, "--root", str(tree))
    assert code == 2 and err.startswith("golden_invalid: ")


def test_a_golden_input_outside_the_checkout_is_refused(tree: Path, capsys) -> None:
    edit(tree, "trap_long.yaml", "tests/fixtures/stats/trap15.csv", "../outside.csv")
    code, _, err = run(capsys, ID, "--root", str(tree))
    assert code == 2 and err.startswith("golden_invalid: ") and "below the checkout" in err


def test_inline_csv_data_is_read(tree: Path, capsys) -> None:
    (tree / GOLDENS / "clustered.yaml").write_text(
        'golden: stats.mini_test/inline\ncookbook: stats.mini_test\n'
        'params: {paired: false, layout: long, outcome_type: continuous, arm_column: arm, outcome_column: y}\n'
        'inputs:\n  data: {csv: "arm,y\\na,1.5\\na,2.5\\na,3.5\\nb,4.5\\nb,6.5\\nb,9.5\\n"}\n'
        'expect:\n  method_choices: {select: {rule_id: cont2, "out.test": welch_t, tie: false}}\n', encoding="utf-8")
    code, doc, _ = run(capsys, ID, "--root", str(tree))
    assert code == 0 and by_golden(doc)["inline"]["status"] == "pass"


def test_expect_checks_are_reported_unprovable(capsys) -> None:
    _, doc, _ = run(capsys, ID, "--root", str(ROOT))
    (check,) = [a for a in by_golden(doc)["trap_long"]["assertions"] if a["name"] == "check.stat.effect_ci_present"]
    assert check["status"] == UNPROVABLE == "unprovable_until:M5-2"


def test_the_command_is_registered_by_the_cli_loader() -> None:
    parser = cli.argparse.ArgumentParser(prog="dsa")
    cli._load_commands(parser.add_subparsers(dest="cmd", required=True))
    assert parser.parse_args(["cookbook", "test", "x"]).func is cli_cookbook._handler


def test_importing_the_module_needs_no_pandas(monkeypatch) -> None:
    # M1's loader imports every cli_* module for every `dsa` command; pandas is only the `checks` extra
    monkeypatch.delitem(sys.modules, "ds_agents.cli_cookbook")
    monkeypatch.setitem(sys.modules, "pandas", None)
    importlib.import_module("ds_agents.cli_cookbook")


def test_pure_half_without_pandas_is_a_named_refusal(monkeypatch, capsys) -> None:
    monkeypatch.setitem(sys.modules, "pandas", None)
    code, doc, err = run(capsys, ID, "--root", str(ROOT))
    assert (code, doc) == (2, None) and err.startswith("checks_extra_missing: ")


def test_a_cookbook_without_a_profiler_step_is_compiled_and_digest_checked(capsys) -> None:
    code, doc, err = run(capsys, "math.derive_test", "--root", str(ROOT))
    assert (code, err) == (0, "")
    (golden,) = doc["goldens"]
    assert {a["name"] for a in golden["assertions"]} == {"compile.digest_stable", "compile.steps"}


def test_a_golden_that_needs_a_profile_but_has_no_profiler_step_is_refused(tree: Path, capsys) -> None:
    path = tree / "cookbooks" / "math" / "goldens" / "derive.yaml"
    path.write_text(path.read_text(encoding="utf-8") + "  method_choices: {select: {rule_id: cont2}}\n", encoding="utf-8")
    code, _, err = run(capsys, "math.derive_test", "--root", str(tree))
    assert code == 2 and err.startswith("no_profiler_step: ")


def test_a_resolved_null_profile_field_is_passed_as_present(monkeypatch, capsys) -> None:
    # M3a 4.3 stage 4: only null literals are dropped; a value a reference resolves to is passed as it is, null included
    class Design:
        check_layout = staticmethod(lambda args: "long")

        @staticmethod
        def outcome_and_arms(frame, args):
            return {"type": "continuous", "skew_severe": None}, {"n_min": 15, "k": 2}

    seen = []
    real = cli_cookbook.evaluate_table
    monkeypatch.setattr(cli_cookbook, "load_design", lambda checkout: Design)
    monkeypatch.setattr(cli_cookbook, "evaluate_table", lambda table, inputs: seen.append(inputs) or real(table, inputs))
    run(capsys, ID, "--root", str(ROOT))
    assert seen and all(i["profile"]["outcome"]["skew_severe"] is None for i in seen)


def test_a_golden_defaults_local_only_and_a_golden_may_set_data_policy(tree: Path, capsys, monkeypatch) -> None:
    policies = []
    real = cli_cookbook.compile_plan
    monkeypatch.setattr(cli_cookbook, "compile_plan", lambda r, c, x: policies.append(r.data_policy) or real(r, c, x))
    run(capsys, ID, "--root", str(ROOT))
    assert set(policies) == {"local_only"}
    edit(tree, "trap_long.yaml", "mode: hermetic", "mode: hermetic\ndata_policy: cloud_ok")
    policies.clear()
    run(capsys, ID, "--root", str(tree))
    assert "cloud_ok" in policies                                        # C1: a golden may set its data_policy



def test_the_compile_is_at_the_cookbooks_tier_min(tree: Path, capsys, monkeypatch) -> None:
    # M5b Revision 17 F3: a T2 cookbook compiled at T1 is C002 before anything else is checked
    tiers = []
    real = cli_cookbook.compile_plan
    monkeypatch.setattr(cli_cookbook, "compile_plan", lambda r, c, x: tiers.append(r.selection.tier) or real(r, c, x))
    run(capsys, ID, "--root", str(tree))
    assert set(tiers) == {"T1"}
    path = tree / "cookbooks" / "stats" / "mini_test.md"
    path.write_text(path.read_text(encoding="utf-8").replace("tier_min: T1", "tier_min: T2", 1), encoding="utf-8")
    tiers.clear()
    run(capsys, ID, "--root", str(tree))
    assert set(tiers) == {"T2"}


# --- the live half (fake runner) ----------------------------------------------------------------------------------------------


def choice(rule_id: str, test: str, key: str = "select", **changes) -> dict:
    return {
        "table": "pick.csv", "digest": "a" * 64, "rule_id": rule_id, "selected": {"test": test}, "alternatives": [],
        "rule_or_rationale": f"table:pick.csv@aaaaaaaaaaaa#{rule_id}", "why_not": "", "source": "S", "tie": False, "options": [],
        "missing_inputs": [], "choice_id": f"{ID}.{key}:pick.csv", "inputs": {}, "decided_by": "table", "chosen": None, **changes}


class FakeRunner:
    def __init__(self, results: dict[str, LiveResult]) -> None:
        self.results, self.seen = results, []

    async def run(self, golden: Golden, inputs) -> LiveResult:
        self.seen.append((golden.golden, sorted(inputs)))
        return self.results[golden.golden.split("/")[1]]


GOOD = {
    "trap_long": LiveResult("completed", choices=(choice("cont2", "welch_t"),),
                            result={"mean_difference": 0.9, "method_used": "welch_t", "p": 0.2}, report="## Result"),
    "paired_wide": LiveResult("completed", choices=(choice("cont2_paired", "paired_t"),),
                              result={"mean_difference": 1.6442, "method_used": "paired_t"}),
    "clustered": LiveResult("failed", failure_code="clustered_units"),
}


async def live(runner: FakeRunner, root: Path = ROOT):
    return {r.golden.split("/")[1]: r for r in await cli_cookbook.run_live(root, ID, runner, checkout=REPO)}


async def test_live_passes_on_matching_records_truth_and_must_not() -> None:
    runner = FakeRunner(GOOD)
    reports = await live(runner)
    assert {k: r.status for k, r in reports.items()} == {"trap_long": "pass", "paired_wide": "pass", "clustered": "pass"}
    assert sorted(g for g, _ in runner.seen) == [f"{ID}/clustered", f"{ID}/paired_wide", f"{ID}/trap_long"]
    assert dict((g.split("/")[1], i) for g, i in runner.seen)["trap_long"] == ["data"]
    assert any(a["status"] == UNPROVABLE for a in reports["trap_long"].assertions)


async def test_live_truth_outside_tolerance_fails() -> None:
    results = {**GOOD, "paired_wide": LiveResult("completed", choices=GOOD["paired_wide"].choices,
                                                  result={"mean_difference": 1.70, "method_used": "paired_t"})}
    reports = await live(FakeRunner(results))
    assert [a["name"] for a in reports["paired_wide"].assertions if a["status"] == "fail"] == ["truth.mean_difference"]
    assert reports["trap_long"].status == "pass"


async def test_live_forbidden_method_used_and_wrong_choice_fail() -> None:
    results = {**GOOD, "paired_wide": LiveResult(
        "completed", choices=(choice("cont2", "welch_t"),), result={"mean_difference": 1.64, "method_used": "welch_t"})}
    reports = await live(FakeRunner(results))
    assert [a["name"] for a in reports["paired_wide"].assertions if a["status"] == "fail"] == [
        "method_choice.select", "must_not.method_used=welch_t"]


async def test_live_a_failure_golden_needs_its_code_and_no_test_run() -> None:
    results = {**GOOD, "clustered": LiveResult("failed", failure_code="outcome_constant")}
    assert (await live(FakeRunner(results)))["clustered"].status == "fail"
    results = {**GOOD, "clustered": LiveResult("failed", failure_code="clustered_units", result={"method_used": "welch_t"})}
    reports = await live(FakeRunner(results))
    assert [a["name"] for a in reports["clustered"].assertions if a["status"] == "fail"] == ["failure.no_test_run"]


async def test_live_a_missing_or_malformed_choice_fails() -> None:
    results = {**GOOD, "trap_long": LiveResult("completed", choices=(), result=GOOD["trap_long"].result)}
    report = (await live(FakeRunner(results)))["trap_long"]
    assert "method_choice.select" in [a["name"] for a in report.assertions if a["status"] == "fail"]
    bad = {"choice_id": f"{ID}.select:pick.csv", "rule_id": "cont2"}
    results = {**GOOD, "trap_long": LiveResult("completed", choices=(bad,), result=GOOD["trap_long"].result)}
    (a,) = [a for a in (await live(FakeRunner(results)))["trap_long"].assertions if a["status"] == "fail"]
    assert a["name"] == "method_choice.select" and "malformed" in a["detail"]


async def test_live_claim_budget_deliverable_and_ci_assertions(tree: Path) -> None:
    edit(tree, "trap_long.yaml", "must_not: [{method_used: student_t}]",
         "must_not: [{claim_matches: 'no difference'}]\n  deliverables: [report]\nbudget_max: {usd: 0.5}")
    edit(tree, "trap_long.yaml", "0.6}}", "0.6}, ci_covers_truth: true}")
    book = tree / "cookbooks/stats/mini_test.md"      # one golden: one over its cap would stop the next
    book.write_text(book.read_text(encoding="utf-8").replace(
        "goldens: [goldens/trap_long.yaml, goldens/paired_wide.yaml, goldens/clustered.yaml]",
        "goldens: [goldens/trap_long.yaml]"),
        encoding="utf-8")
    ok = LiveResult("completed", choices=GOOD["trap_long"].choices, result={"mean_difference": 0.9, "ci": [0.1, 0.9]},
                    report="a difference", deliverables=("report",), usd=0.3)
    assert (await live(FakeRunner({**GOOD, "trap_long": ok}), tree))["trap_long"].status == "pass"
    bad = LiveResult("completed", choices=GOOD["trap_long"].choices, result={"mean_difference": 0.9, "ci": [0.6, 0.9]},
                     report="there is no difference", deliverables=(), usd=0.9)
    r = (await live(FakeRunner({**GOOD, "trap_long": bad}), tree))["trap_long"]
    assert [a["name"] for a in r.assertions if a["status"] == "fail"] == [
        "truth.ci_covers_truth", "must_not.claim_matches=no difference", "deliverables", "budget_max.usd"]


async def test_live_also_requires_the_digest_to_be_stable(monkeypatch) -> None:
    real = cli_cookbook.compile_plan
    calls = []

    def flaky(request, catalogue, context):
        result = real(request, catalogue, context)
        calls.append(1)
        return result.model_copy(update={"digest": f"{len(calls):064d}"}) if isinstance(result, Compiled) else result

    monkeypatch.setattr(cli_cookbook, "compile_plan", flaky)
    reports = await live(FakeRunner(GOOD))
    assert "compile.digest_stable" in [a["name"] for a in reports["trap_long"].assertions if a["status"] == "fail"]


def test_live_without_a_database_is_a_named_refusal(tmp_path: Path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("DSA_PATHS_VIEW", "container")
    for name in ("DSA_DB_URL", "PGHOST"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DS_AGENTS_HOME", str(tmp_path / "home"))
    (tmp_path / "home" / "cas").mkdir(parents=True)
    code, doc, err = run(capsys, ID, "--live", "--root", str(ROOT))
    assert (code, doc) == (2, None) and err.startswith("db_unconfigured: ") and "Traceback" not in err


def test_live_through_the_command_uses_the_injected_runner(monkeypatch, capsys) -> None:
    monkeypatch.setattr(cli_cookbook, "default_live_runner", lambda: FakeRunner(GOOD))
    code, doc, _ = run(capsys, ID, "--live", "--root", str(ROOT))
    assert code == 0 and doc["live"] is True and doc["status"] == "pass"
    results = {**GOOD, "trap_long": LiveResult("completed", choices=(), result={})}
    monkeypatch.setattr(cli_cookbook, "default_live_runner", lambda: FakeRunner(results))
    code, doc, err = run(capsys, ID, "--live", "--root", str(ROOT))
    assert code == 1 and doc["status"] == "fail" and "trap_long" in err


def test_a_profiler_step_without_sandbox_cpu_s_fails_the_pure_half(tree: Path, capsys) -> None:
    # M4b Revision 13: with sandbox_cpu_s 0 the profiler tool ends `budget` on every live run
    path = tree / "cookbooks/stats/mini_test.md"
    text = path.read_text(encoding="utf-8")
    assert "budget: {wall_s: 40, sandbox_cpu_s: 30}" in text
    path.write_text(text.replace("budget: {wall_s: 40, sandbox_cpu_s: 30}", "budget: {wall_s: 40}"), encoding="utf-8")
    code, doc, err = run(capsys, ID, "--root", str(tree))
    assert code == 1
    assert all("profile.sandbox_cpu_s" in failed(g) for g in doc["goldens"])
    assert "sandbox_cpu_s 0" in err


# --- M4b Revision 15 ---------------------------------------------------------------------------------------------------------


def test_reference_descent_is_the_runtimes() -> None:
    from ds_agents.engine import runtime

    node = {"a": {"b": [10, 20, {"c": None}], "n": None}}
    cases = [["a", "b", "1"], ["a", "b", "2", "c"], ["a", "x"], ["a", "n", "z"], ["a", "b", "9"], ["a", "b", "-1"],
             ["a", "b", "k"], ["a", "b", "2", "c", "d"], []]
    for path in cases:
        try:
            want = ("ok", runtime._descend(node, path, "t"))
        except runtime.MissingRef:
            want = ("missing", None)
        try:
            got = ("ok", cli_cookbook._descend(node, path, "t"))
        except cli_cookbook.ReferenceMissing:
            got = ("missing", None)
        assert got == want, path


def test_a_reference_below_a_null_arms_is_missing_not_none(monkeypatch, capsys) -> None:
    class Design:
        check_layout = staticmethod(lambda args: "long")

        @staticmethod
        def outcome_and_arms(frame, args):
            return {"type": "continuous", "skew_severe": False}, None

    monkeypatch.setattr(cli_cookbook, "load_design", lambda checkout: Design)
    code, doc, _ = run(capsys, ID, "--root", str(ROOT))
    names = failed(by_golden(doc)["trap_long"])
    assert code == 1 and names and all(n.startswith("reference_missing:") and "arms" in n for n in names)


def test_digest_stable_is_a_removed_field(tree: Path, capsys) -> None:
    edit(tree, "trap_long.yaml", "    gates: [plan]", "    gates: [plan]\n    digest_stable: true")
    code, _, err = run(capsys, ID, "--root", str(tree))
    assert code == 2 and err.startswith("golden_invalid: ") and "digest_stable" in err and "removed" in err


def test_the_digest_assertion_is_always_made(tree: Path, capsys) -> None:
    code, doc, _ = run(capsys, ID, "--root", str(tree))
    assert code == 0
    for g in doc["goldens"]:
        assert "compile.digest_stable" in [a["name"] for a in g["assertions"]]


def test_a_malformed_csv_is_the_kernels_profile_unreadable(tree: Path, capsys) -> None:
    (tree / GOLDENS / "clustered.yaml").write_text(
        "golden: stats.mini_test/clustered\ncookbook: stats.mini_test\n"
        "params: {paired: false, layout: long, outcome_type: continuous, arm_column: arm, outcome_column: y}\n"
        'inputs:\n  data: {csv: ""}\nexpect:\n  failure: profile_unreadable\n', encoding="utf-8")
    code, doc, _ = run(capsys, ID, "--root", str(tree))
    assert code == 0 and by_golden(doc)["clustered"]["status"] == "pass"
    edit(tree, "clustered.yaml", "failure: profile_unreadable", "failure: clustered_units")
    code, doc, _ = run(capsys, ID, "--root", str(tree))
    assert code == 1 and failed(by_golden(doc)["clustered"]) == ["failure"]


@pytest.mark.parametrize("truth", [
    "{mean_difference: abc, tolerance: {mean_difference: 0.6}}",
    "{mean_difference: .nan, tolerance: {mean_difference: 0.6}}",
    "{mean_difference: true, tolerance: {mean_difference: 0.6}}",
    "{mean_difference: 0.5}",
    "{mean_difference: 0.5, tolerance: 0.6}",
    "{mean_difference: 0.5, tolerance: {other: 0.6}}",
    "{mean_difference: 0.5, tolerance: {mean_difference: x}}",
    "{mean_difference: 0.5, tolerance: {mean_difference: .inf}}",
    "{mean_difference: 0.5, tolerance: {mean_difference: 0.6}, ci_covers_truth: 1}",
    "{mean_difference: 0.5, other: 2, tolerance: {mean_difference: 0.6, other: 1}, ci_covers_truth: true}",
    "{ci_covers_truth: true}",
    "{mean_difference: 0.5, tolerance: {mean_difference: -0.6}}",
    "{mean_difference: 0.5, tolerance: {mean_difference: 0.6, typo_key: 3}}",
])
def test_a_badly_typed_truth_is_golden_invalid_at_load(tree: Path, capsys, truth: str) -> None:
    edit(tree, "trap_long.yaml", "{mean_difference: 0.5, tolerance: {mean_difference: 0.6}}", truth)
    code, doc, err = run(capsys, ID, "--root", str(tree))
    assert (code, doc) == (2, None) and err.startswith("golden_invalid: ") and "Traceback" not in err


def test_compile_steps_are_a_set_and_respect_depends_on(tree: Path, capsys) -> None:
    edit(tree, "trap_long.yaml", "steps: [profile, select, analyze]", "steps: [select, profile, analyze]")
    code, doc, _ = run(capsys, ID, "--root", str(tree))
    assert code == 1 and failed(by_golden(doc)["trap_long"]) == ["compile.steps"]
    edit(tree, "trap_long.yaml", "steps: [select, profile, analyze]", "steps: [profile, select]")
    code, doc, _ = run(capsys, ID, "--root", str(tree))
    assert code == 1 and failed(by_golden(doc)["trap_long"]) == ["compile.steps"]


def test_claim_matches_is_skipped_in_the_pure_half(tree: Path, capsys) -> None:
    edit(tree, "trap_long.yaml", "must_not: [{method_used: student_t}]", "must_not: [{claim_matches: 'x'}]")
    code, doc, _ = run(capsys, ID, "--root", str(tree))
    (a,) = [a for a in by_golden(doc)["trap_long"]["assertions"] if a["name"].startswith("must_not.claim_matches")]
    assert code == 0 and a["status"] == "skipped"


def test_dsa_help_works_without_pandas(monkeypatch, capsys) -> None:
    monkeypatch.setitem(sys.modules, "pandas", None)
    monkeypatch.delitem(sys.modules, "ds_agents.cli_cookbook")   # so the loader really re-imports the module
    assert cli.main(["--help"]) == 0
    assert "cookbook" in capsys.readouterr().out


# --- M4-7c: the second review ------------------------------------------------------------------------------------------------


def edit_book(root: Path, old: str, new: str) -> None:
    path = root / "cookbooks" / "stats" / "mini_test.md"
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new), encoding="utf-8")


DESIGN = "design: {groups: $profile.arms.k, paired: $params.paired}"


def test_a_reference_inside_a_list_is_resolved_like_the_runtime(tree: Path, capsys) -> None:
    edit_book(tree, DESIGN, "design: {groups: $profile.arms.k, paired: $params.paired, extra: [$profile.arms.nonsense]}")
    code, doc, _ = run(capsys, ID, "--root", str(tree))
    assert code == 1
    assert any(n.startswith("reference_missing:") and "nonsense" in n for n in failed(by_golden(doc)["trap_long"]))


def test_resolve_walks_tuples_as_the_runtime_does() -> None:
    step = type("S", (), {"id": "c.p", "outputs": [type("O", (), {"name": "profile"})]})()
    got = cli_cookbook._resolve(({"a": ("$steps.c.p.profile.n_rows",)},), {"n_rows": 3}, step, "w")
    assert got == [{"a": [3]}]


def test_n_rows_resolves_and_an_uncomputed_profile_field_is_a_named_refusal(tree: Path, capsys) -> None:
    edit_book(tree, DESIGN, "design: {groups: $profile.arms.k, paired: $params.paired, n: $profile.n_rows}")
    code, _, _ = run(capsys, ID, "--root", str(tree))
    assert code == 0
    edit_book(tree, "n: $profile.n_rows", "n: $profile.sha256")
    code, doc, err = run(capsys, ID, "--root", str(tree))
    assert code == 1, err
    assert any(n.startswith("profile_field_not_computed:") for n in failed(by_golden(doc)["trap_long"]))


def test_duplicate_golden_names_are_golden_invalid(tree: Path, capsys) -> None:
    shutil.copy(tree / GOLDENS / "trap_long.yaml", tree / GOLDENS / "trap_dup.yaml")
    edit_book(tree, "goldens: [goldens/trap_long.yaml,", "goldens: [goldens/trap_dup.yaml, goldens/trap_long.yaml,")
    code, doc, err = run(capsys, ID, "--root", str(tree))
    assert (code, doc) == (2, None) and err.startswith("golden_invalid: ") and "twice" in err


def _csv_golden(tree: Path, csv: str, params: str, failure: str) -> None:
    lines = ["golden: stats.mini_test/clustered", "cookbook: stats.mini_test", f"params: {params}", "inputs:",
             f"  data: {{csv: {json.dumps(csv)}}}", "expect:", f"  failure: {failure}"]
    (tree / GOLDENS / "clustered.yaml").write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_a_bad_layout_is_refused_before_the_file_is_read(tree: Path, capsys) -> None:
    _csv_golden(tree, "", "{paired: false, layout: long, outcome_type: continuous}", "profile_args")
    code, doc, _ = run(capsys, ID, "--root", str(tree))
    assert code == 0 and by_golden(doc)["clustered"]["status"] == "pass"


def test_a_too_wide_file_is_profile_too_wide(tree: Path, capsys) -> None:
    header = ",".join(["arm", "y"] + [f"c{i}" for i in range(1999)])
    _csv_golden(tree, header + "\n" + ",".join(["a"] + ["1"] * 2000) + "\n",
                "{paired: false, layout: long, outcome_type: continuous, arm_column: arm, outcome_column: y}", "profile_too_wide")
    code, doc, _ = run(capsys, ID, "--root", str(tree))
    assert code == 0 and by_golden(doc)["clustered"]["status"] == "pass"


def test_compile_gates_is_equality_so_an_unexpected_step_gate_fails() -> None:
    from types import SimpleNamespace as NS

    def plan(*kinds: str) -> NS:
        return NS(steps=[NS(id=f"{ID}.s{i}", depends_on=[], gate=NS(kind=k) if k else None) for i, k in enumerate(kinds)])

    def check(p: NS, gates: tuple[str, ...]) -> str:
        report = cli_cookbook.GoldenReport("g")
        cli_cookbook._check_compile(p, ID, cli_cookbook.CompileExpect(gates=gates), report)
        (a,) = [a for a in report.assertions if a["name"] == "compile.gates"]
        return a["status"]

    assert check(plan(None), ("plan",)) == "pass"
    assert check(plan("approve_l3"), ("plan",)) == "fail"
    assert check(plan("approve_l3"), ("plan", "approve_l3")) == "pass"


# --- M4b Revision 16: a tool step's args are validated as the runtime's check_call does --------------------------------------


def test_a_profile_step_with_an_argument_profileargs_lacks_fails_every_golden(tree: Path, capsys) -> None:
    old = "      paired: $params.paired\n    outputs: [{name: profile"
    edit_book(tree, old, old.replace("\n    outputs", "\n      bogus: 1\n    outputs"))
    code, doc, err = run(capsys, ID, "--root", str(tree))
    assert code == 1
    assert all("tool_args_invalid:stats.mini_test.profile" in failed(g) for g in doc["goldens"])
    assert "tool_args_invalid:stats.mini_test.profile: " in err and "bogus" in err


def test_valid_tool_args_add_a_passing_assertion(capsys) -> None:
    code, doc, _ = run(capsys, ID, "--root", str(ROOT))
    assert code == 0
    for g in doc["goldens"]:
        names = {a["name"]: a["status"] for a in g["assertions"]}
        assert names["tool_args.stats.mini_test.profile"] == "pass" and names["tool_args.stats.mini_test.select"] == "pass"


def test_an_unregistered_tool_step_is_tool_unknown(tree: Path, capsys) -> None:
    edit_book(tree, "    tool: tables.evaluate\n", "    tool: math.verify\n")
    code, doc, _ = run(capsys, ID, "--root", str(tree))
    assert code == 1
    assert any(n.startswith("tool_unknown:stats.mini_test.select") for g in doc["goldens"] for n in failed(g))


# --- expect.checks: pass | fail | ask_owner (M4b Revision 16, item 8) ----------------------------------------


def test_an_unknown_check_expectation_is_golden_invalid(tree: Path, capsys) -> None:
    edit(tree, "trap_long.yaml", "stat.effect_ci_present: pass", "stat.effect_ci_present: maybe")
    code, _, err = run(capsys, ID, "--root", str(tree))
    assert code == 2 and err.startswith("golden_invalid: ") and "maybe" in err


def test_ask_owner_is_allowed_and_unprovable_in_the_pure_half(tree: Path, capsys) -> None:
    edit(tree, "trap_long.yaml", "stat.effect_ci_present: pass", "stat.effect_ci_present: ask_owner")
    code, doc, _ = run(capsys, ID, "--root", str(tree))
    (check,) = [a for a in by_golden(doc)["trap_long"]["assertions"] if a["name"] == "check.stat.effect_ci_present"]
    assert code == 0 and check["status"] == UNPROVABLE


def test_warn_is_allowed_and_unprovable_in_the_pure_half_but_error_is_not(tree: Path, capsys) -> None:
    """M5b Revision 12 B5 / Revision 13 C9: a golden may expect `warn` (trap 18's dq.pii_scan); `error` stays refused."""
    edit(tree, "trap_long.yaml", "stat.effect_ci_present: pass", "stat.effect_ci_present: warn")
    code, doc, _ = run(capsys, ID, "--root", str(tree))
    (check,) = [a for a in by_golden(doc)["trap_long"]["assertions"] if a["name"] == "check.stat.effect_ci_present"]
    assert code == 0 and check["status"] == UNPROVABLE
    edit(tree, "trap_long.yaml", "stat.effect_ci_present: warn", "stat.effect_ci_present: error")
    code, _, err = run(capsys, ID, "--root", str(tree))
    assert code == 2 and err.startswith("golden_invalid: ") and "error" in err


def ask_tree(tree: Path) -> Path:
    edit(tree, "trap_long.yaml", "stat.effect_ci_present: pass", "stat.effect_ci_present: ask_owner")
    return tree


async def test_live_every_check_even_ask_owner_is_unprovable_until_m5_2(tree: Path) -> None:
    """M4b Revision 21: no check runs before M5-2, so an `ask_owner` check is reported, never proved by an owner question."""
    root = ask_tree(tree)
    ended = LiveResult("awaiting_owner", choices=GOOD["trap_long"].choices, failure_code="owner_question:intake.t0")
    report = (await live(FakeRunner({**GOOD, "trap_long": ended}), root))["trap_long"]
    checks = [a for a in report.assertions if a["name"] == "check.stat.effect_ci_present"]    # the pure half's and the live one's
    assert len(checks) == 2 and {a["status"] for a in checks} == {UNPROVABLE} and report.status == "pass"
    names = [a["name"] for a in report.assertions]
    assert "run.completed" not in names and not any(n.startswith("truth.") for n in names)
    done = (await live(FakeRunner(GOOD)))["trap_long"]
    assert {a["status"] for a in done.assertions if a["name"] == "check.stat.effect_ci_present"} == {UNPROVABLE}


# --- the live runner (M4b Revision 21, M4-7l): everything that needs no database -----------------------------------------------

SENTINEL_PW = "pw-SENTINEL-7f3a91"
DSN = f"postgresql://runner:{SENTINEL_PW}@db.invalid:5432/dsa"


def stable(root: Path) -> Path:
    path = root / "cookbooks/stats/mini_test.md"
    path.write_text(path.read_text(encoding="utf-8").replace("status: draft", "status: stable"), encoding="utf-8")
    return root


def runner_for(tmp_path: Path, conninfo: str = DSN, **kw) -> cli_cookbook.DbLiveRunner:
    from ds_agents.artifacts.cas import LocalCas

    (tmp_path / "cas").mkdir(exist_ok=True)
    return cli_cookbook.DbLiveRunner(conninfo=conninfo, cas=LocalCas(tmp_path / "cas"), inbox=tmp_path / "inbox", **kw)


@pytest.fixture
def no_connection(monkeypatch):
    """A refusal before any write is made with no connection: any attempt to connect is a failure of the test."""
    import ds_agents.db.pool as pool

    async def boom(*a, **k):
        raise AssertionError("prepare connected before its offline refusals")

    monkeypatch.setattr(pool, "connect", boom)


async def prepare(runner, root: Path):
    catalogue = cli_cookbook.load_catalogue(root)
    cookbook, goldens = cli_cookbook.load_goldens(root, catalogue, ID)
    await runner.prepare(cookbook, goldens, catalogue)
    return cookbook, goldens


async def refusal_of(runner, root: Path) -> CookbookTestError:
    with pytest.raises(CookbookTestError) as caught:
        await prepare(runner, root)
    return caught.value


async def test_a_draft_cookbook_is_not_stable_and_nothing_connects(tmp_path, no_connection) -> None:
    error = await refusal_of(runner_for(tmp_path), ROOT)                  # the fixture cookbook is a draft
    assert error.code == "cookbook_not_stable" and ID in error.message
    assert not (tmp_path / "inbox").exists()


@pytest.mark.parametrize("two", [False, True])
async def test_a_golden_without_exactly_one_input_is_unsupported(tree, tmp_path, no_connection, two) -> None:
    root = stable(tree)
    if two:
        edit(root, "trap_long.yaml", "inputs:\n", "inputs:\n  other: {csv: 'a,b\\n1,2\\n'}\n")
    else:
        edit(root, "trap_long.yaml", "inputs:\n  data: {path: tests/fixtures/stats/trap15.csv}\n", "inputs: {}\n")
    error = await refusal_of(runner_for(tmp_path), root)
    assert error.code == "live_inputs_unsupported" and "trap_long" in error.message


async def test_a_caption_over_1024_characters_is_refused(tree, tmp_path, no_connection) -> None:
    root = stable(tree)
    edit(root, "trap_long.yaml", "layout: long", "layout: long, note: " + "x" * 1100)
    error = await refusal_of(runner_for(tmp_path), root)
    assert error.code == "caption_too_long"


async def test_a_conninfo_libpq_cannot_read_safely_is_db_unconfigured_and_never_connects(tree, tmp_path, no_connection) -> None:
    root = stable(tree)
    bad = f"postgresql://runner:{SENTINEL_PW}/x@db.invalid/dsa"           # an unescaped '/' in the password
    error = await refusal_of(runner_for(tmp_path, bad), root)
    assert error.code == "db_unconfigured" and SENTINEL_PW not in str(error) and "percent" in error.message


async def test_a_failed_connect_names_the_type_not_the_password(tree, tmp_path, monkeypatch, caplog, capsys) -> None:
    import logging

    import psycopg

    import ds_agents.db.pool as pool

    async def refused(conninfo, **kw):
        raise psycopg.OperationalError(f"connection to server failed: {conninfo}")      # a driver message that repeats the DSN

    monkeypatch.setattr(pool, "connect", refused)
    root = stable(tree)
    with caplog.at_level(logging.DEBUG):
        error = await refusal_of(runner_for(tmp_path), root)
    out = capsys.readouterr()
    assert error.code == "db_unavailable" and "OperationalError" in error.message
    assert "runner@db.invalid:5432/dsa" in error.message
    assert SENTINEL_PW not in str(error) + out.out + out.err + caplog.text
    assert error.__cause__ is None


def test_the_cas_must_exist_and_not_be_a_synced_folder_and_the_host_view_has_none(tmp_path, monkeypatch, capsys) -> None:
    code, _, err = run(capsys, ID, "--live", "--root", str(ROOT), "--cas", str(tmp_path / "missing"))
    assert code == 2 and err.startswith("cas_unavailable: ") and "Traceback" not in err
    monkeypatch.setenv("DSA_PATHS_VIEW", "host")
    monkeypatch.setenv("DS_AGENTS_HOME", str(tmp_path / "home"))
    code, _, err = run(capsys, ID, "--live", "--root", str(ROOT))
    assert code == 2 and err.startswith("cas_unavailable: ") and "--cas" in err and "Traceback" not in err
    synced = tmp_path / "synced"
    synced.mkdir()
    monkeypatch.setattr("ds_agents.artifacts.cas.synced_folder", lambda path: "TestDrive")
    code, _, err = run(capsys, ID, "--live", "--root", str(ROOT), "--cas", str(synced))
    assert code == 2 and err.startswith("cas_unavailable: ") and "Traceback" not in err


def test_cas_is_passed_to_the_runner_only_when_given(monkeypatch, capsys, tmp_path) -> None:
    seen = []
    monkeypatch.setattr(cli_cookbook, "default_live_runner", lambda *a: seen.append(a) or FakeRunner(GOOD))
    assert run(capsys, ID, "--live", "--root", str(ROOT))[0] == 0
    assert run(capsys, ID, "--live", "--root", str(ROOT), "--cas", str(tmp_path))[0] == 0
    assert seen == [(), (str(tmp_path),)]


def test_the_live_branch_runs_on_the_selector_loop_on_windows(monkeypatch, capsys) -> None:
    import asyncio

    seen = {}

    def fake_run(coro, **kw):
        coro.close()
        seen.update(kw)
        return []

    monkeypatch.setattr(cli_cookbook.asyncio, "run", fake_run)
    monkeypatch.setattr(cli_cookbook, "default_live_runner", lambda: FakeRunner(GOOD))
    monkeypatch.setattr(cli_cookbook.sys, "platform", "win32")
    run(capsys, ID, "--live", "--root", str(ROOT))
    assert seen == {"loop_factory": asyncio.SelectorEventLoop}


def test_the_drop_path_fullmatches_drop_path_and_names_the_golden_input_and_the_payload_validates() -> None:
    import re

    from ds_agents.agents.intake import input_name
    from ds_agents.payloads import DROP_PATH, Ingest

    for name in ("data", "events", "a_b2"):
        rel = cli_cookbook.drop_path("0123456789ab", 2, name)
        assert re.fullmatch(DROP_PATH, rel) and rel == f"drop/cookbook-test/0123456789ab/2/{name}.csv"
        assert input_name(rel.rsplit("/", 1)[1]) == name
    payload = cli_cookbook.ingest_payload(
        "drop/cookbook-test/0123456789ab/0/data.csv", b"a,b\n1,2\n", size_bytes=8, mtime_ns=5_000_000_000,
        caption="cookbook test g: use the cookbook c with exactly these parameters: {}")
    assert Ingest.model_validate(payload.model_dump()) == payload
    assert (payload.source, payload.reply_to, payload.media_type, payload.size_bytes) == ("drop", None, "text/csv", 8)


def test_the_caption_is_a_pure_function_of_the_golden() -> None:
    golden = Golden(golden=f"{ID}/g", cookbook=ID, params={"b": 1, "a": "x"}, owner_answers={"c": True})
    text = cli_cookbook.live_caption(golden, ID)
    assert text == f'cookbook test {ID}/g: use the cookbook {ID} with exactly these parameters: {{"a": "x", "b": 1, "c": true}}'
    assert cli_cookbook.live_caption(golden, ID) == text


@pytest.mark.parametrize(("reason", "message", "want"), [
    ("replan_failed:stats.t.profile", "clustered_units: 40 units for 400 rows", "clustered_units"),
    ("abort:stats.t.profile:error", "profile_args: duplicate unit", "profile_args"),
    ("lock_failed:stats.t.analyze:x", "outcome_constant", "outcome_constant"),
    ("owner_abort:stats.t.profile", "no_such_code...", "no_such_code"),
    ("replan_failed:stats.t.profile", None, "replan_failed"),                 # no failed attempt row: the reason's own token
    ("missing_output:stats.t.analyze.result", "whatever", "missing_output"),   # no step in the reason: its own token
    ("replan_failed:stats.t.profile", "9 starts with a digit", "replan_failed"),
])
def test_the_failure_code_is_the_leading_token_of_the_failed_attempts_message(reason, message, want) -> None:
    assert cli_cookbook.failure_code(reason, message) == want


def test_the_failed_step_of_a_run_failure_reason() -> None:
    assert cli_cookbook.failed_step("replan_failed:stats.t.profile") == "stats.t.profile"
    assert cli_cookbook.failed_step("abort:stats.t.profile:error") == "stats.t.profile"
    assert cli_cookbook.failed_step("lock_failed:a.b:detail: more") == "a.b"
    assert cli_cookbook.failed_step("owner_abort:a.b") == "a.b"
    assert cli_cookbook.failed_step("missing_output:a.b.c") is None


async def test_live_plan_comes_first_and_passes_only_without_a_mismatch() -> None:
    good = (await live(FakeRunner(GOOD)))["trap_long"]
    first = [a for a in good.assertions if a["name"].startswith("live.")][0]
    assert (first["name"], first["status"]) == ("live.plan", "pass")
    mismatch = {**GOOD, "trap_long": LiveResult(
        "cancelled", plan_mismatch="params_mismatch:paired", choices=GOOD["trap_long"].choices, result=GOOD["trap_long"].result,
        run_id="run_X")}
    bad = (await live(FakeRunner(mismatch)))["trap_long"]
    names = [a["name"] for a in bad.assertions]
    (plan,) = [a for a in bad.assertions if a["name"] == "live.plan"]
    assert plan["status"] == "fail" and "params_mismatch:paired" in plan["detail"]
    assert bad.run_id == "run_X" and bad.as_json()["run_id"] == "run_X" and good.as_json()["run_id"] is None
    assert names.index("live.plan") > names.index("compile.digest_stable")


async def test_a_golden_whose_pure_half_failed_never_reaches_the_runner(tree: Path) -> None:
    edit(tree, "trap_long.yaml", "rule_id: cont2", "rule_id: cont9")
    runner = FakeRunner(GOOD)
    reports = await live(runner, tree)
    assert [g for g, _ in runner.seen] == [f"{ID}/paired_wide", f"{ID}/clustered"]
    assert reports["trap_long"].status == "fail"
    by_name = {a["name"]: a for a in reports["trap_long"].assertions}
    assert by_name["live.skipped"]["status"] == "fail" and by_name["method_choice.select"]["status"] == "fail"
    assert reports["paired_wide"].status == "pass"


async def test_a_golden_over_its_usd_cap_stops_the_next_golden(tree: Path) -> None:
    path = tree / GOLDENS / "trap_long.yaml"
    path.write_text(path.read_text(encoding="utf-8") + "budget_max: {usd: 0.5}\n", encoding="utf-8")
    runner = FakeRunner({**GOOD, "trap_long": LiveResult("completed", choices=GOOD["trap_long"].choices,
                                                         result=GOOD["trap_long"].result, usd=0.9, run_id="run_A")})
    runner.tag = "tagtag"
    with pytest.raises(CookbookTestError) as caught:
        await cli_cookbook.run_live(tree, ID, runner, checkout=REPO)
    assert caught.value.code == "spend_exceeded" and "run_A" in caught.value.message and "tagtag" in caught.value.message
    assert [g for g, _ in runner.seen] == [f"{ID}/trap_long"]


async def test_a_refusal_after_the_first_write_names_the_tag_and_every_run_created_so_far() -> None:
    class Refuses(FakeRunner):
        tag = "abcabcabcabc"
        run_ids = ["run_ONE"]

        async def run(self, golden, inputs):
            raise CookbookTestError("ingest_rejected", "invalid_state: no disk")

    with pytest.raises(CookbookTestError) as caught:
        await cli_cookbook.run_live(ROOT, ID, Refuses(GOOD), checkout=REPO)
    assert caught.value.code == "ingest_rejected" and "abcabcabcabc" in caught.value.message and "run_ONE" in caught.value.message


async def test_run_live_prepares_once_before_any_run_and_closes_the_runner() -> None:
    events = []

    class Prepared(FakeRunner):
        async def prepare(self, cookbook, goldens, catalogue):
            events.append(("prepare", cookbook.spec.id, [g.golden for g in goldens], sorted(catalogue.cookbooks)))

        async def run(self, golden, inputs):
            events.append(("run", golden.golden))
            return await super().run(golden, inputs)

        async def aclose(self):
            events.append(("close",))

    await cli_cookbook.run_live(ROOT, ID, Prepared(GOOD), checkout=REPO)
    assert [e[0] for e in events] == ["prepare", "run", "run", "run", "close"]
    assert events[0][1:3] == (ID, [f"{ID}/trap_long", f"{ID}/paired_wide", f"{ID}/clustered"])


class FakeConn:
    """A connection whose statements raise: the cancel cannot be sent."""

    async def execute(self, query, params=()):
        import psycopg

        raise psycopg.OperationalError(f"server closed the connection {DSN}")


async def test_a_cancel_that_cannot_be_inserted_is_cancel_unconfirmed_and_names_the_run(tmp_path) -> None:
    runner = runner_for(tmp_path)
    runner._conn, runner.tag = FakeConn(), "abcabcabcabc"
    with pytest.raises(CookbookTestError) as caught:
        await runner._cancel("run_00000000000000000000000001", f"{ID}/trap_long")
    assert caught.value.code == "cancel_unconfirmed" and caught.value.message.startswith("run_00000000000000000000000001 ")
    assert SENTINEL_PW not in str(caught.value)


def test_an_unreadable_output_fails_live_readable_and_the_command_exits_1(monkeypatch, capsys) -> None:
    bad = {**GOOD, "trap_long": LiveResult("completed", choices=GOOD["trap_long"].choices, result=None,
                                           unreadable=("step stats.mini_test.run output result: not a UTF-8 JSON object",))}
    monkeypatch.setattr(cli_cookbook, "default_live_runner", lambda: FakeRunner(bad))
    code, doc, err = run(capsys, ID, "--root", str(ROOT), "--live")
    assert code == 1 and doc["status"] == "fail"
    readable = [a for a in by_golden(doc)["trap_long"]["assertions"] if a["name"] == "live.readable"]
    assert [a["status"] for a in readable] == ["fail"] and "stats.mini_test.run" in readable[0]["detail"]
    assert "live.readable" in err


def test_the_pure_half_of_tabular_classification_passes_on_its_golden(capsys) -> None:
    """M5b 17.11 acceptance 5: the none layout's profile is the kernel profiler's (bench.traps.child_profile), so the tables'
    `$profile.time_index.present`, `groups`, `target` and `categoricals` paths resolve."""
    code, doc, err = run(capsys, "ml.tabular_classification", "--root", str(REPO))
    assert (code, err) == (0, ""), failed(by_golden(doc)["tabular_known_signal"]) if doc else err
    names = {a["name"] for a in by_golden(doc)["tabular_known_signal"]["assertions"]}
    assert {"method_choice.cv_select", "method_choice.family_select", "compile.digest_stable"} <= names
