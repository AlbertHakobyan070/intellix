"""Content rules of the shipped cookbooks and the analyst charter that the compiler does not check (M4b section 11, M4-7c;
Revisions 13 and 16). Hermetic: reads files only.

- every ``profiler.profile`` step, and every step granted ``sandbox.exec*``, authors ``sandbox_cpu_s`` above 0 (with 0 it ends
  ``budget``, and the compiler refuses the step, C008);
- every T1 cookbook that requires a ``dataset.tabular`` or ``table.parquet`` has exactly one ``outcome_blind`` profiler step that
  every executor depends on;
- every desk a shipped T1 cookbook names has its ``charters/<agent>.<desk>.md`` text, and charter plus desk fit the cap
  (``DESK_TOKEN_CAP`` 6000 estimated tokens, M5a section 4.1);
- ``KNOWN_GAPS`` lists failures that belong to other work packages' files (reported to the lead as blockers, M4b Revision 16):
  each is asserted still failing, so fixing the file forces its entry out;
- ``stats.hypothesis_test``: no ``time_column`` (v1 has no time-index detector), a ``null_value`` param that reaches the
  pre-registration and the method check, goldens that exist, and a result schema that carries every field the checks read;
- ``agents/charters/analyst.md`` holds the rules every analyst step shares; ``analyst.statistics.md`` (the desk of
  ``stats.hypothesis_test``) holds the hypothesis-test rules, including every ``result.json`` field the structural checks read.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
COOKBOOKS = ROOT / "cookbooks"
HYPOTHESIS = COOKBOOKS / "stats" / "hypothesis_test.md"
CHARTERS = ROOT / "src" / "ds_agents" / "agents" / "charters"
CHARTER = CHARTERS / "analyst.md"
DESK = CHARTERS / "analyst.statistics.md"
SCHEMA = ROOT / "skills" / "stats.test_selection" / "templates" / "hypothesis_result.v1.schema.json"
DESK_TOKEN_CAP = 6000

# Failures in files this work package does not own (cookbook id -> test -> what is wrong). Each is asserted still failing, so
# the owner's fix removes the entry. Reported to the lead (M4b Revision 16).
KNOWN_GAPS: dict[str, dict[str, str]] = {
    "ml/tabular_classification": {
        "sandbox_grant": "its executors grant sandbox.exec.py, which no registered tool matches (not_granted)",
        "exec_cpu": "split, features, evaluate, explain author no sandbox_cpu_s (the step ends budget)",
        "profiler_cpu": "its profiler.profile step authors no sandbox_cpu_s",
    },
    "stats/ab_test": {
        "sandbox_grant": "design, srm, analyze grant sandbox.exec.py, which no registered tool matches (not_granted)",
        "exec_cpu": "design, srm, analyze author no sandbox_cpu_s",
        "profile_first": "the design executor does not depend on the profile step",
    },
    "db/select_engine": {"desk": "charters/data_engineer.db_design.md is missing (desk_text_missing)"},
    "ts/forecast_univariate": {
        "desk": "charters/analyst.time_series.md is missing (desk_text_missing)",
        "sandbox_grant": "its executors grant sandbox.exec.py, which no registered tool matches (not_granted)",
        "exec_cpu": "diagnostics, forecast author no sandbox_cpu_s",
        "profile_first": "a T1 cookbook that requires dataset.tabular has no profiler.profile step",
    },
}


def front_matter(path: Path) -> dict:
    text = path.read_text(encoding="utf-8").replace("\r\n", "\n")
    assert text.startswith("---\n"), path
    return yaml.safe_load(text.split("\n---\n", 1)[0][4:])


def shipped() -> list[Path]:
    return sorted(p for p in COOKBOOKS.rglob("*.md") if p.read_text(encoding="utf-8").startswith("---"))


def cid(path: Path) -> str:
    return path.relative_to(COOKBOOKS).with_suffix("").as_posix()


def _verify(path: Path, name: str, problems: list[str]) -> None:
    gap = KNOWN_GAPS.get(cid(path), {}).get(name)
    if gap is None:
        assert not problems, f"{cid(path)}: {problems}"
    else:
        assert problems, f"{cid(path)}: KNOWN_GAPS[{name!r}] ({gap}) is fixed: remove the entry"


def _steps(path: Path) -> list[dict]:
    return front_matter(path).get("steps") or []


def _cpu_ok(step: dict) -> bool:
    cpu = (step.get("budget") or {}).get("sandbox_cpu_s")
    return isinstance(cpu, (int, float)) and not isinstance(cpu, bool) and cpu > 0


@pytest.mark.parametrize("path", shipped(), ids=cid)
def test_every_profiler_step_authors_sandbox_cpu(path: Path) -> None:
    _verify(path, "profiler_cpu", [s["id"] for s in _steps(path) if s.get("tool") == "profiler.profile" and not _cpu_ok(s)])


@pytest.mark.parametrize("path", shipped(), ids=cid)
def test_every_step_granted_sandbox_exec_authors_sandbox_cpu(path: Path) -> None:
    bad = [
        s["id"] for s in _steps(path) if any(str(t).startswith("sandbox.exec") for t in s.get("tools") or []) and not _cpu_ok(s)
    ]
    _verify(path, "exec_cpu", bad)


def _ungranted_exec_steps(path: Path) -> list[str]:
    """Agent steps that grant a sandbox.exec* name which a ``sandbox.exec`` call cannot match: registry.check_call matches the
    called tool against each grant name with fnmatchcase, and only ``sandbox.exec`` is registered (M4b-D6)."""
    from fnmatch import fnmatchcase

    return [
        s["id"]
        for s in _steps(path)
        if s.get("kind") == "agent_task"
        and any(str(t).startswith("sandbox.exec") for t in s.get("tools") or [])
        and not any(fnmatchcase("sandbox.exec", str(t)) for t in s["tools"])
    ]


@pytest.mark.parametrize("path", shipped(), ids=cid)
def test_a_sandbox_exec_grant_matches_the_registered_tool(path: Path) -> None:
    _verify(path, "sandbox_grant", _ungranted_exec_steps(path))


@pytest.mark.parametrize(
    ("cookbook", "golden"),
    [
        ("stats.hypothesis_test", "trap15_students_t"),
        ("viz.chart", "sales_by_month_known"),
        ("math.derive_verify", "known_truth_all_kinds"),
    ],
)
def test_check_call_of_sandbox_exec_against_the_compiled_step_is_not_not_granted(cookbook: str, golden: str) -> None:
    from ds_agents import cli_cookbook as cc
    from ds_agents.engine.protocol import Call
    from ds_agents.plan.catalogue import load_catalogue
    from ds_agents.plan.compiler import compile_plan
    from ds_agents.tools import registry, sandbox_tools

    if registry.implementation("sandbox.exec") is None:
        sandbox_tools.register()
    cat = load_catalogue(ROOT)
    ctx = cc._context()
    snap = cc._snapshot(ctx)
    cb, goldens = cc.load_goldens(ROOT, cat, cookbook)
    g = next(x for x in goldens if x.golden.endswith(golden))
    plan = compile_plan(cc._request(cb, g, cc._input_bytes(g, ROOT), snap), cat, ctx).plan
    steps = [s for s in plan.steps if s.kind == "agent_task" and s.id.startswith(cookbook)]
    assert steps
    for s in steps:
        r = registry.check_call(Call(id="c1", tool="sandbox.exec", args={"code": "print(1)"}), s, None, "cloud_ok")
        assert not (isinstance(r, registry.Refusal) and r.code == "not_granted"), (s.id, r)


def _profile_first(path: Path) -> list[str]:
    spec = front_matter(path)
    if spec.get("tier_min") != "T1" or not any(
        r.get("kind") in ("dataset.tabular", "table.parquet") for r in spec.get("requires") or []
    ):
        return []
    steps = {s["id"]: s for s in spec["steps"]}
    profilers = [s for s in steps.values() if s.get("tool") == "profiler.profile"]
    if len(profilers) != 1:
        return [f"{len(profilers)} profiler.profile steps, exactly one is needed"]
    out = (
        [] if (profilers[0].get("args") or {}).get("outcome_blind") is True else ["the profiler step is not outcome_blind: true"]
    )

    def depends(step_id: str, seen: frozenset = frozenset()) -> bool:
        deps = steps[step_id].get("depends_on") or []
        return profilers[0]["id"] in deps or any(d not in seen and depends(d, seen | {step_id}) for d in deps)

    return out + [
        f"executor {s['id']} does not depend on the profile step"
        for s in steps.values()
        if s.get("kind") == "agent_task" and not depends(s["id"])
    ]


@pytest.mark.parametrize("path", shipped(), ids=cid)
def test_a_tabular_t1_cookbook_has_one_outcome_blind_profile_that_every_executor_depends_on(path: Path) -> None:
    _verify(path, "profile_first", _profile_first(path))


def _desk_files(path: Path) -> list[Path]:
    spec = front_matter(path)
    if spec.get("tier_min") != "T1":
        return []
    out = []
    for s in spec.get("steps") or []:
        if s.get("kind") == "agent_task" and s.get("desk"):
            desk = (
                s["desk"] if "." in s["desk"] else f"{s['agent']}.{s['desk']}"
            )  # compiler.py: the desk file is <agent>.<desk>.md
            out.append(CHARTERS / f"{desk}.md")
    return out


@pytest.mark.parametrize("path", shipped(), ids=cid)
def test_every_desk_a_t1_cookbook_names_has_its_text_and_fits_the_cap(path: Path) -> None:
    from ds_agents.engine.runtime import est_tokens

    bad = []
    for desk in _desk_files(path):
        if not desk.is_file():
            bad.append(f"{desk.name} is missing")
        elif est_tokens(CHARTER.read_text(encoding="utf-8") + desk.read_text(encoding="utf-8")) > DESK_TOKEN_CAP:
            bad.append(f"charter + {desk.name} exceed {DESK_TOKEN_CAP} tokens")
    _verify(path, "desk", bad)


def test_ab_test_profile_step_has_cpu() -> None:
    steps = {s["id"]: s for s in front_matter(COOKBOOKS / "stats" / "ab_test.md")["steps"]}
    assert steps["profile"]["budget"]["sandbox_cpu_s"] > 0


def test_hypothesis_test_has_no_time_column_and_no_time_ordered_refusal() -> None:
    spec = front_matter(HYPOTHESIS)
    assert "time_column" not in spec["params"]
    for step in spec["steps"]:
        assert "time_index" not in (step.get("args") or {}), step["id"]
    assert "time_ordered_arms" not in HYPOTHESIS.read_text(encoding="utf-8")
    assert "not detected until M5b" in HYPOTHESIS.read_text(encoding="utf-8")
    assert not (HYPOTHESIS.parent / "goldens" / "time_ordered_arms.yaml").exists()
    for golden in spec["goldens"]:
        assert (HYPOTHESIS.parent / golden).is_file(), golden


def test_the_design_facts_are_required_and_outcome_name_is_not() -> None:
    """M4-7c: the required design facts are paired, layout and outcome_type; no required param the profile can answer."""
    params = front_matter(HYPOTHESIS)["params"]
    assert {n for n, p in params.items() if p.get("required") is True} == {"paired", "layout", "outcome_type"}
    assert "default" in params["outcome_name"] or "required_if" in params["outcome_name"]


def test_every_golden_is_listed_and_every_listed_golden_exists() -> None:
    spec = front_matter(HYPOTHESIS)
    listed = {Path(g).name for g in spec["goldens"]}
    on_disk = {
        p.name
        for p in (HYPOTHESIS.parent / "goldens").glob("*.yaml")
        if (yaml.safe_load(p.read_text("utf-8")) or {}).get("cookbook") == spec["id"]
    }
    assert listed == on_disk
    for name in ("ord2_small_finite", "count2_paired12", "headers_free"):  # M4b section 11.1's cookbook goldens
        assert f"{name}.yaml" in listed, name


def test_null_value_is_a_param_a_locked_field_and_a_check_arg() -> None:
    spec = front_matter(HYPOTHESIS)
    param = spec["params"]["null_value"]
    assert param["type"] == "float" and param["default"] is None and "required" not in param
    assert spec["preregistration"]["null_value"] == "$params.null_value"
    analyze = next(s for s in spec["steps"] if s["id"] == "analyze")
    check = next(c for c in analyze["acceptance"] if c["check"] == "stat.method_matches_choice")
    assert check["args"]["null_value"] == "$params.null_value"
    golden = yaml.safe_load((HYPOTHESIS.parent / "goldens" / "tie_owner_chooses.yaml").read_text(encoding="utf-8"))
    assert golden["params"]["null_value"] == 0.5  # the owner states the null before the data is read


def test_the_pooled_skew_limitation_is_stated_not_denied() -> None:
    text = HYPOTHESIS.read_text(encoding="utf-8")
    assert "is what keeps the table's choice independent of the result" not in text
    assert "not independent of the effect" in text


def test_the_primary_effect_is_the_mean_difference_for_both_mean_tests() -> None:
    table = (ROOT / "skills" / "stats.test_selection" / "tables" / "test_selector.csv").read_text(encoding="utf-8")
    for rule in ("cont2_paired", "cont2"):
        row = next(line for line in table.splitlines() if line.startswith(rule + ","))
        assert ",mean_difference," in row, rule
    for golden in ("paired_wide", "trap15_students_t"):
        assert "mean_difference" in (HYPOTHESIS.parent / "goldens" / f"{golden}.yaml").read_text(encoding="utf-8")


def test_the_table_deviations_from_section_11_1_are_documented_with_sources() -> None:
    """The ratified deviations (the fallback_effect_size column, Boschloo, the tie options, cont1 as a tie, the count report
    token) are named in the cookbook with a source each; an undocumented one would ship under 'exactly section 11.1'."""
    text = HYPOTHESIS.read_text(encoding="utf-8")
    section = text.split("## Table deviations from M4b section 11.1", 1)
    assert len(section) == 2, "the cookbook has no 'Table deviations from M4b section 11.1' section"
    body = section[1].split("\n## ", 1)[0]
    for token in (
        "out.fallback_effect_size",
        "bin2_sparse",
        "boschloo_exact",
        "ord_tie",
        "count_tie",
        "cont1",
        "exposure_assumed_equal",
        # Revision 16 ruling 5: five more changed rows, each with the row's field before and after
        "cont2_paired",
        "hedges_g_av",
        "mean_difference",
        "mann_whitney_u",
        "wilcoxon_signed_rank",
        "newcombe_hybrid_score",
        "score_interval_uncorrected",
        "srm_check",
        "contk_small_skew",
        "permutation_anova",
        "ordk",
        "ordinal_logistic_regression",
    ):
        assert token in body, token
    sources = ("Boschloo 1970", "Lydersen", "Garwood 1936", "Lakens 2013", "Conover 1999", "Mee 1984", "Fagerland & Sandvik 2009")
    for source in sources:
        assert source in body, source
    assert "ten places" in body and "five places" not in body
    assert len(re.findall(r"^- \*\*", body, flags=re.M)) == 10  # one bullet per deviation


def test_the_cookbook_states_its_known_limits_and_the_null_value_gate_as_built() -> None:
    text = HYPOTHESIS.read_text(encoding="utf-8")
    assert "B-61" in text and "open item" not in text  # S10: the plan gate does not refuse; stat.method_matches_choice does
    assert "reference_missing" in text and "one constant label" in text  # S8: a one-sample long layout needs an arm column
    assert "outcome_name" in text and "generic unless the owner names it" in text  # S7: no coalesce binding exists
    assert "ci_level_not_achieved_coverage" in text and "ci_level_expected" in text  # S4/S5
    assert "its nominal level, exactly `1 - alpha`" in text


def test_the_result_schema_carries_every_field_the_checks_read() -> None:
    props = json.loads(SCHEMA.read_text(encoding="utf-8"))["properties"]
    source = (ROOT / "skills" / "stats.test_selection" / "checks" / "hypothesis_checks.py").read_text(encoding="utf-8")
    read = set(re.findall(r'res(?:ult)?(?:\.get\(|\[)"([a-z_]+)"', source))
    assert {"constant_value", "fallback_statistic", "null_value", "primary_statistic"} <= read
    assert read - {"p"} <= set(props), sorted(read - set(props))
    cookbook = HYPOTHESIS.read_text(encoding="utf-8")
    for name in props:
        assert name in cookbook, f"the cookbook never names result.json's {name}"


CHARTER_FACTS = [
    "method_used",
    "not_run_reason",
    "fallback_reason",
    "primary_statistic",
    "fallback_statistic",
    "constant_value",
    "null_value",
    "companion_effect",
    "mean_difference",
    "ci_level",
    "ci_not_estimable",
    "arm_totals",
    "## Result",
    "## Diagnostics",
    "## Assumptions and limitations",
    "Unit of analysis:",
    "DSA_RNG",
    "DSA_SEED",
    "dsa_kernel.show",
    "dsa_kernel.col",
    "(b + 1)/(m + 1)",
    "equal spreads",
    "matched_pairs_dominance",
    "median difference",
    "collect",
    "never `default_rng()`",
    "cannot reject at alpha",  # S9: no order-statistic interval reaches the target
    "2 * 0.5^n",
    "pairwise_mcnemar_mid_p",  # S9: bin_k_paired's post-hoc
    "at least 4 decimals",  # S4: an order-statistic interval prints its achieved coverage
]


def test_the_analyst_charter_is_general_and_the_hypothesis_rules_live_in_the_statistics_desk() -> None:
    assert CHARTER.is_file(), "agents/charters/analyst.md is missing: every T1 agent step fails StepKindUnavailable"
    general = CHARTER.read_text(encoding="utf-8")
    for fact in ("DSA_RNG", "dsa_kernel.show", "dsa_kernel.col", "collect"):
        assert fact in general, fact
    # a viz or maths step must not be told to write result.json's p or the stat.* report headings
    for fact in ("method_used", "## Result", "stat.", "hypothesis_result", "ci_level"):
        assert fact not in general, f"{fact} is a hypothesis-test rule: it belongs in analyst.statistics.md"


def test_the_charter_says_how_a_cell_reads_its_inputs_writes_its_outputs_and_what_reaches_the_model() -> None:
    """L-97: in B9's second live run the executor was never told DSA_INPUTS, DSA_OUT, the collect base or show's two shapes, and
    searched the filesystem until its budget or the cell timeout ran out (M4b Revision 24)."""
    general = CHARTER.read_text(encoding="utf-8")
    for fact in ('DSA_INPUTS["<name>"]', "never search the filesystem", "PAR1", "`DSA_OUT`", "relative to `DSA_OUT`",
                 "not importable", "collects nothing", "`ref=`", "integer column `n`", "no `n=` argument", "small-cell limit",
                 "never an error"):
        assert fact in general, fact
    sources = (ROOT / "skills" / "viz.charts" / "SKILL.md", CHARTERS / "analyst.visualisation.md", COOKBOOKS / "viz" / "chart.md",
               HYPOTHESIS)   # the cookbooks reach the model verbatim in # Procedure (stats 1.8.2, viz 1.0.8)
    viz = "".join(p.read_text(encoding="utf-8") for p in sources)
    for wrong in ("show(<aggregate frame>, n=", "print `df.shape`", "show(..., n=...)"):   # a table refuses n=; a tuple is none
        assert wrong not in viz, wrong
    assert "show(..., n=...)" not in general


def test_the_charter_keeps_the_executor_to_one_cell_a_computed_n_and_fixed_keys() -> None:
    """L-98: in B9's third live run the executor spent its turns trying to see under redacted, lost files to a show in the writing
    cell, forged n to pass the small-cell gate, and lost aggregates to masked keys (M4b Revision 25)."""
    from ds_agents.policy.data_policy import FILTER_V1

    general = CHARTER.read_text(encoding="utf-8")
    for fact in ("**One cell, then submit.**", "never guess one", "never call `dsa_kernel.show`, `assert` or `sys.exit`",
                 "never added to, scaled or", "mapping under the total `n`", "is the answer, not an",
                 "a record of the plan", "fixed identifier",
                 "never shortened", "no claim of kind `number`", "can both come back as"):
        assert fact in general, fact
    # the stated limit is FILTER_V1's, so a FILTER change must update the charter (M4a-D20)
    assert f"the small-cell limit is {FILTER_V1.small_cell_n}" in general and f"`<{FILTER_V1.small_cell_n}`" in general
    assert f"smallest arm has fewer than {FILTER_V1.small_cell_n} rows shows" in general        # M4a Revision 17's blind step
    desk = DESK.read_text(encoding="utf-8")
    for fact in ("`not_run_reason: non_finite_no_fallback`, `primary_statistic: null`", "it is the test, not a fallback",
                 "a nan `nct.cdf` counted as 0", "the plan's target power", "`count` with two arms", "is the `family` under",
                 "never Welch's df2", "almost never holds 0", "`paired=True`: whole subjects"):
        assert fact in desk, fact


@pytest.mark.parametrize("fact", CHARTER_FACTS)
def test_the_statistics_desk_and_charter_state(fact: str) -> None:
    assert fact in DESK.read_text(encoding="utf-8") + CHARTER.read_text(encoding="utf-8"), fact


def test_the_charter_matches_the_cookbook_on_the_rules_that_can_drift() -> None:
    desk = DESK.read_text(encoding="utf-8")
    assert "time_ordered_arms" not in desk
    assert "no word of significance" not in desk  # a no-test report may say 'significance level'; only a verdict is refused
    for test in ("paired_t", "one_sample_t", "welch_t", "rm_anova_greenhouse_geisser"):
        assert test in desk  # the constant-sample list is the checks' CONSTANT_SAMPLE_TESTS
    for test in ("one_sample_t", "wilcoxon_signed_rank", "binomial_test", "sign_test", "poisson_exact_test"):
        assert test in desk  # NULL_VALUE_TESTS


def test_viz_truth_keys_are_named_in_skill_step6() -> None:
    """A golden truth key the pack never asks the executor to write cannot pass (bin_count_total, B9 r4)."""
    skill = (ROOT / "skills" / "viz.charts" / "SKILL.md").read_text(encoding="utf-8").replace("\r\n", "\n")
    step6 = skill.split("6. **Write `result.json`**", 1)[1].split("\n7. ", 1)[0]
    goldens = sorted((COOKBOOKS / "viz" / "goldens").glob("*.yaml"))
    assert goldens
    missing = set()
    for path in goldens:
        golden = yaml.safe_load(path.read_text(encoding="utf-8"))
        for key in _truth_keys(golden):
            if key != "tolerance" and f"`{key}`" not in step6:
                missing.add(f"{path.name}: {key}")
    assert not missing, sorted(missing)


def _truth_keys(node) -> set[str]:
    found: set[str] = set()
    if isinstance(node, dict):
        for k, v in node.items():
            if k == "truth" and isinstance(v, dict):
                found |= set(v)
            found |= _truth_keys(v)
    elif isinstance(node, list):
        for item in node:
            found |= _truth_keys(item)
    return found
