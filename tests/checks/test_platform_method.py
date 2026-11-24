"""`stat.method_matches_choice` with the pack function's evidence rules (Revision 16's M5-2 ruling 4) and
`schema.method_choice_within_options` against the pinned row and the platform input (ruling 17).

Records are built as docs/contracts/evidence/M5a-rev16/run_rev16_checks.py builds them: `evaluate_table` on inputs that reach
the row (asserted), completed to a valid `MethodChoice`."""
from __future__ import annotations

import copy
import importlib.util
import inspect
import math
import sys
from typing import Any

import pytest

from ds_agents.checks import method as method_module
from ds_agents.checks import schema as schema_module
from ds_agents.checks.models import CheckResult, DeviationRef, prereg_projection
from ds_agents.engine import runtime
from ds_agents.engine.protocol import StepKindUnavailable
from ds_agents.plan.catalogue import Catalogue
from ds_agents.plan.ir import Hypothesis, MethodChoice, Preregistration
from ds_agents.plan.tables import evaluate_table
from tests.checks.support import (
    EMPTY_CATALOGUE,
    GATE2,
    ROOT,
    Fixture,
    dev,
    leaks,
    make_plan,
    make_step,
    out,
    plain,
    selector_record,
    table,
)

PACK = ROOT / "skills/stats.test_selection/checks"
CHOICE = {"choice": "$steps.ht.select.method"}
NF = {"method_used": "none", "not_run_reason": "non_finite_no_fallback", "primary_statistic": None}
NF2 = {**NF, "fallback_statistic": None}
PE = {"method_used": "poisson_exact_test", "fallback_reason": "zero_arm_total"}
WILSON = "wilson_interval_only"


def _load(path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def analysis(record: dict, *, prereg: Preregistration | None = None, results: tuple[str, ...] = ("result",)) -> Fixture:
    """`stats.hypothesis_test`'s shape: a `tables.evaluate` step `ht.select` and the analyst step `ht.analyze` under check."""
    select = make_step("ht.select", kind="tool", tool="tables.evaluate", outputs=(out("method", "method_choice.json"),))
    analyze = make_step("ht.analyze", inputs=(("method", "ht.select.method"),), confirmatory=True, outputs=(
        *(out(n, "result.json", optional=True) for n in results), out("report", "report.md"), out("claims", "result.json"),
        out("checks", "result.json")))
    fx = Fixture(make_plan([select, analyze], prereg=prereg), "ht.analyze")
    fx.produce("ht.select", method=record)
    return fx


async def matches(record: dict, result: Any, *, prereg: Preregistration | None = None, deviations: tuple = (),
                  null_value: Any = None) -> CheckResult:
    fx = analysis(record, prereg=prereg)
    return await fx.run("stat.method_matches_choice", {**CHOICE, "null_value": null_value}, outputs=fx.written(result=result),
                        deviations=deviations)


def block(family: str = "welch_t", *, h2: str | None = None, **locked: Any) -> Preregistration:
    hypotheses = (Hypothesis(id="H1", claim="the arms differ", family=family, alpha=0.05),)
    if h2 is not None:
        hypotheses += (Hypothesis(id="H2", claim="the second arm is larger", family=h2, alpha=0.05),)
    return Preregistration(primary_metric="response", multiplicity="none", hypotheses=hypotheses, locked=locked)


async def status(record: dict, result: Any, **kw: Any) -> str:
    return (await matches(record, result, **kw)).status


# --- ruling 4: the pack function and the platform check agree on the pack's own cases -------------------------------------------


def pack_calls() -> list[tuple[str, dict, dict, Any, str]]:
    """Every call of `method_matches_choice` in the pack's test_hypothesis_checks.py, recorded by running the tests that make one:
    (function:line, result, choice, null_value, the pack function's status). The module is loaded by path; sys.path and the two
    top-level modules it imports are restored after."""
    saved_path, saved = list(sys.path), {k: sys.modules.get(k) for k in ("hypothesis_checks", "power")}
    try:
        tests = _load(PACK / "test_hypothesis_checks.py", "_m52_pack_test_hypothesis_checks")
        real, calls = tests.method_matches_choice, []

        def spy(result, choice, null_value=None):
            got = real(result, choice, null_value)
            caller = inspect.currentframe().f_back
            calls.append((f"{caller.f_code.co_name}:{caller.f_lineno}", copy.deepcopy(result), copy.deepcopy(choice), null_value,
                          got["status"]))
            return got

        tests.method_matches_choice = spy
        for name, fn in list(vars(tests).items()):
            if name.startswith("test_") and "method_matches_choice(" in inspect.getsource(fn):
                fn()
        return calls
    finally:
        sys.path[:] = saved_path
        for key, module in saved.items():
            if module is None:
                sys.modules.pop(key, None)
            else:
                sys.modules[key] = module


def completed(choice: dict) -> dict:
    """A pack test's partial choice completed to a valid `MethodChoice`; `tie`, `chosen` and `selected` unchanged."""
    chosen = choice.get("chosen")
    return MethodChoice.model_validate({
        "table": "test_selector.csv", "digest": "0" * 64, "rule_id": choice.get("rule_id", "case"),
        "selected": choice["selected"], "alternatives": [], "rule_or_rationale": "case", "why_not": "case", "source": "case",
        "tie": choice["tie"], "options": [], "missing_inputs": [], "choice_id": "ht.select:test_selector.csv", "inputs": {},
        "decided_by": choice.get("decided_by", "owner" if chosen else "table"), "chosen": chosen}).model_dump(mode="json")


def nulled(value: Any) -> Any:
    """Strict JSON has no NaN or infinity: each non-finite float is written as null."""
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, dict):
        return {k: nulled(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [nulled(v) for v in value]
    return value


async def test_the_platform_check_and_the_pack_function_agree_on_every_pack_case_but_one():
    calls = pack_calls()
    assert len(calls) >= 50
    differ = []
    for where, result, choice, null_value, pack_status in calls:
        prereg = Preregistration(primary_metric="response", locked={"null_value": null_value})   # the case's argument, locked
        got = await matches(completed(choice), nulled(result), prereg=prereg)
        if got.status != pack_status:
            differ.append((where, pack_status, got.status))
    # :138: zero_arm_total on a mean_difference row; the platform reads it only on a rate_ratio row (ruling 4)
    assert differ == [("test_defect3_fallback_needs_its_reason:138", "pass", "fail")]


def test_the_ported_sets_are_the_pack_functions():
    pack = _load(PACK / "hypothesis_checks.py", "_m52_pack_hypothesis_checks")
    assert set(method_module.NOT_RUN) == pack.NOT_RUN and set(method_module.FALLBACK) == pack.FALLBACK
    assert method_module.CONSTANT_SAMPLE_TESTS == pack.CONSTANT_SAMPLE_TESTS
    assert method_module.NULL_VALUE_TESTS == pack.NULL_VALUE_TESTS and method_module.ESTIMATE_ONLY == pack.ESTIMATE_ONLY


# --- ruling 4's platform-only cases ---------------------------------------------------------------------------------------------


async def test_g_a_a_one_sample_t_tie_never_takes_non_finite_no_fallback():
    assert await status(selector_record("cont1", "one_sample_t"), NF2) == "fail"
    assert await status(selector_record("cont1", "one_sample_t", resolved=True), NF2) == "fail"


async def test_g_b_a_tie_has_no_fallback_so_none_is_owed():
    assert await status(selector_record("ord_tie", "sign_test"), NF) == "pass"


async def test_g_c_zero_arm_total_needs_a_rate_ratio_row():
    result = {"method_used": "kruskal_wallis", "fallback_reason": "zero_arm_total", "arm_totals": {"a": 0, "b": 3.2, "c": 1.1}}
    assert await status(selector_record("contk"), result) == "fail"


async def test_g_d_non_finite_statistic_needs_a_null_primary_statistic():
    result = {"method_used": "brunner_munzel_studentized_permutation", "fallback_reason": "non_finite_statistic",
              "primary_statistic": "2.1"}
    assert await status(selector_record("ord2"), result) == "fail"


async def test_d3_an_approved_family_deviation_replaces_the_expected_test():
    record, approved = selector_record("cont2_paired"), (dev("hypotheses.H1.family", "wilcoxon_signed_rank"),)
    p = block("paired_t")
    constant = {"method_used": "none", "not_run_reason": "constant_sample", "constant_value": 1.0}
    assert await status(record, constant, prereg=p, deviations=approved) == "fail"
    assert await status(record, {"method_used": "wilcoxon_signed_rank"}, prereg=p, deviations=approved) == "pass"
    assert await status(record, {"method_used": "paired_t"}, prereg=p, deviations=approved) == "fail"


async def test_d4_an_approved_null_value_deviation_is_the_expected_null():
    record = selector_record("bin_tie", "binomial_test", resolved=True)
    moved, locked = (dev("locked.null_value", 0.6),), block("binomial_test", null_value=0.5)
    assert await status(record, {"method_used": "binomial_test", "null_value": 0.6}, prereg=locked, deviations=moved,
                        null_value=0.5) == "pass"
    stated, open_null = (dev("locked.null_value", 0.5),), block("binomial_test", null_value=None)
    stated_result = {"method_used": "binomial_test", "null_value": 0.5}
    assert await status(record, stated_result, prereg=open_null, deviations=stated) == "pass"


async def test_d5_a_family_deviation_settles_an_open_t1_tie():
    record, p, approved = selector_record("ord_tie"), block("tie", null_value=3), (dev("hypotheses.H1.family", "sign_test"),)
    assert await status(record, {"method_used": "sign_test", "null_value": 3}, prereg=p, deviations=approved) == "pass"
    assert await status(record, {"method_used": "none", "not_run_reason": "tie"}, prereg=p, deviations=approved) == "fail"


async def test_g_e_a_tie_settled_only_by_a_family_deviation():
    record, p, approved = selector_record("default"), block("tie"), (dev("hypotheses.H1.family", "welch_t"),)
    assert await status(record, {"method_used": "welch_t"}, prereg=p, deviations=approved) == "pass"
    assert await status(record, {"method_used": "mann_whitney_u"}, prereg=p, deviations=approved) == "fail"
    shopped = {"method_used": "mann_whitney_u", "fallback_reason": "non_finite_statistic", "primary_statistic": None}
    assert await status(record, shopped, prereg=p, deviations=approved) == "fail"
    assert await status(record, {"method_used": "none", "not_run_reason": "tie"}, prereg=p, deviations=approved) == "fail"
    constant = {"method_used": "none", "not_run_reason": "constant_sample", "constant_value": 2.0}
    assert await status(record, constant, prereg=p, deviations=approved) == "pass"
    binary, to_test = selector_record("bin_tie"), (dev("hypotheses.H1.family", "binomial_test"),)
    p05 = block("tie", null_value=0.5)
    assert await status(binary, {"method_used": "binomial_test", "null_value": 0.5}, prereg=p05, deviations=to_test) == "pass"
    assert await status(binary, {"method_used": "binomial_test", "null_value": 0.3}, prereg=p05, deviations=to_test) == "fail"


@pytest.mark.parametrize("deviations", [(), (dev("hypotheses.H1.alpha", 0.1),)])
async def test_g_f_an_open_tie(deviations):
    record, p = selector_record("default"), block("tie")
    assert await status(record, {"method_used": "none", "not_run_reason": "tie"}, prereg=p, deviations=deviations) == "pass"
    assert await status(record, {"method_used": "welch_t"}, prereg=p, deviations=deviations) == "fail"
    assert await status(record, NF, prereg=p, deviations=deviations) == "fail"


@pytest.mark.parametrize("resolved", [False, True])
async def test_g_g_both_record_shapes(resolved):
    record = selector_record("bin_tie", "binomial_test", resolved=resolved)
    p, approved = block("binomial_test" if resolved else "tie", null_value=0.5), (dev("hypotheses.H1.family", WILSON),)
    assert await status(record, {"method_used": WILSON}, prereg=p, deviations=approved) == "pass"
    assert await status(record, {"method_used": "binomial_test", "null_value": 0.5}, prereg=p, deviations=approved) == "fail"


async def test_g_h_only_a_deviation_of_the_hypothesis_whose_family_is_the_test_applies():
    record = selector_record("cont2")
    other, h2_other = (dev("hypotheses.H2.family", "mann_whitney_u"),), block("welch_t", h2="brunner_munzel")
    assert await status(record, {"method_used": "welch_t"}, prereg=h2_other, deviations=other) == "pass"
    two = (dev("hypotheses.H1.family", "student_t"), dev("hypotheses.H2.family", "mann_whitney_u", GATE2))
    result = await matches(record, {"method_used": "welch_t"}, prereg=block("welch_t", h2="welch_t"), deviations=two)
    assert (result.status, result.details["reason"]) == ("error", "deviation_conflict")
    refused = (DeviationRef(gate_id=GATE2, field="hypotheses.H1.family", decision="approved", proposed="$steps.a.b"),)
    result = await matches(record, {"method_used": "welch_t"}, prereg=block("welch_t"), deviations=refused)
    assert (result.status, result.details["reason"]) == ("error", "deviation_error")


@pytest.mark.parametrize("rule", ["cont2_tiny_skew", "ord2_small"])
async def test_g_i_the_permutation_test_always_runs(rule):
    assert await status(selector_record(rule), NF) == "fail"


async def test_g_j_an_estimate_only_option_computes_no_statistic():
    assert await status(selector_record("bin_tie", WILSON), NF2) == "fail"


async def test_g_k_a_constant_value_is_a_number_and_a_zero_arm_total_a_number_in_arm_totals():
    constant = {"method_used": "none", "not_run_reason": "constant_sample", "constant_value": True}
    assert await status(selector_record("cont2"), constant) == "fail"
    count = selector_record("count")
    assert await status(count, {**PE, "arm_totals": {"a": False, "b": 4}}) == "fail"
    assert await status(count, {**PE, "n": {"a": 0, "b": 5}}) == "fail"
    assert await status(count, {**PE, "arm_totals": {"a": 0, "b": 4}}) == "pass"


async def test_g_l_the_locked_null_value_wins_over_the_argument():
    record = selector_record("bin_tie", "binomial_test", resolved=True)
    unlocked = block("binomial_test")
    assert await status(record, {"method_used": "binomial_test", "null_value": 0.5}, prereg=unlocked, null_value=0.5) == "pass"
    assert await status(record, {"method_used": "binomial_test", "null_value": 0.3}, prereg=unlocked, null_value=0.5) == "fail"
    locked = block("binomial_test", null_value=0.5)
    assert await status(record, {"method_used": "binomial_test", "null_value": 0.5}, prereg=locked, null_value=0.3) == "pass"


async def test_g_m_every_authored_result_with_method_used_is_judged():
    record = selector_record("cont2")
    assert await status(record, {"estimate": 0.4}) == "fail"
    fx = analysis(record, results=("first", "second"))
    args = {**CHOICE, "null_value": None}
    both = fx.written(first={"estimate": 0.4}, second={"method_used": "welch_t"})
    assert (await fx.run("stat.method_matches_choice", args, outputs=both)).status == "pass"
    mixed = fx.written(first={"method_used": "welch_t"}, second={"method_used": "mann_whitney_u"})
    result = await fx.run("stat.method_matches_choice", args, outputs=mixed)
    assert result.status == "fail" and result.details["output"] == "second" and result.message.startswith("output second:")


async def test_raw_nan_bytes_are_error():
    result = await matches(selector_record("cont2"), b'{"method_used": "welch_t", "p": NaN}')
    assert (result.status, result.message) == ("error", "output result: not strict JSON")


# --- 13's M5-2 acceptance and Revision 4 ----------------------------------------------------------------------------------------


async def test_a_resolved_tie_passes_on_chosen_and_fails_on_another_test():
    record = selector_record("default", "welch_t")
    assert await status(record, {"method_used": "welch_t"}) == "pass"
    assert await status(record, {"method_used": "mann_whitney_u"}) == "fail"


async def test_a_default_row_tie_resolved_to_welch_t_passes_both_checks():
    record, p = selector_record("default", "welch_t", resolved=True), block("welch_t")
    fx = analysis(record, prereg=p)
    written = fx.written(result={"method_used": "welch_t", "prereg": prereg_projection(p)})
    assert prereg_projection(p)["hypotheses"][0]["family"] == "welch_t"
    assert (await fx.run("stat.method_matches_choice", {**CHOICE, "null_value": None}, outputs=written)).status == "pass"
    assert (await fx.run("stat.prereg_followed", outputs=written)).status == "pass"


async def test_revision_4_an_approved_family_deviation_to_fisher_exact_fails_welch_t():
    approved = (dev("hypotheses.H1.family", "fisher_exact"),)
    result = await matches(selector_record("cont2"), {"method_used": "welch_t"}, prereg=block("welch_t"), deviations=approved)
    assert result.status == "fail"
    assert result.details["expected"] == "fisher_exact" and '"fisher_exact"' in result.message   # a deviation's value: quoted


async def test_a_choice_from_an_agent_step_is_error():
    record = selector_record("cont2")
    select = make_step("ht.select", kind="agent_task", outputs=(out("method", "method_choice.json"),))
    analyze = make_step("ht.analyze", inputs=(("method", "ht.select.method"),), outputs=(out("result", "result.json"),))
    fx = Fixture(make_plan([select, analyze]), "ht.analyze")
    fx.produce("ht.select", method=record)
    result = await fx.run("stat.method_matches_choice", CHOICE, outputs=fx.written(result={"method_used": "welch_t"}))
    assert (result.status, result.details["reason"]) == ("error", "not_a_platform_record")


async def test_planted_values_in_the_result_reach_no_prompt():
    record = selector_record("cont2")
    planted = [{"method_used": "ZQX-SENTINEL-41 alice@example.com 7319.8642"},
               {"method_used": "none", "not_run_reason": "ZQX-SENTINEL-41", "constant_value": 7319.8642},
               {"method_used": "none", "not_run_reason": "constant_sample", "constant_value": "alice@example.com"},
               {"method_used": "mann_whitney_u", "fallback_reason": "alice@example.com ZQX-SENTINEL-41"},
               {"method_used": "mann_whitney_u", "fallback_reason": "non_finite_statistic", "primary_statistic": 7319.8642},
               {"method_used": "none", "not_run_reason": "non_finite_no_fallback", "primary_statistic": "ZQX-SENTINEL-41"},
               {"method_used": "welch_t", "ZQX-SENTINEL-41": "alice@example.com"}]
    for result in planted:
        got = await matches(record, result)
        assert leaks(got) == [], result
    tied = selector_record("bin_tie", "binomial_test")
    got = await matches(tied, {"method_used": "binomial_test", "null_value": "ZQX-SENTINEL-41 alice@example.com 7319.8642"},
                        prereg=block("tie", null_value=0.5))
    assert got.status == "fail" and leaks(got) == []
    deviated = await matches(record, {"method_used": "welch_t"}, prereg=block("welch_t"),
                             deviations=(dev("hypotheses.H1.family", "ZQX-SENTINEL-41 alice@example.com"),))
    assert deviated.status == "fail" and leaks(deviated) == []


# --- ruling 17: schema.method_choice_within_options -----------------------------------------------------------------------------


def db_record(**changes: Any) -> dict:
    db = table("db.selection", "db_selection.csv")
    record = evaluate_table(db, {})                                            # unknown workload and shape: the default tie row
    assert record["rule_id"] == "default" and record["tie"]
    record.update(choice_id="db.select:db_selection.csv", inputs={}, decided_by="table", chosen=None)
    return MethodChoice.model_validate({**record, **changes}).model_dump(mode="json")


def db_fixture(*, platform_input: bool = True, pin: str | None = None) -> tuple[Fixture, Catalogue]:
    """`db.select_engine`'s shape: `db.select` (tables.evaluate) and `db.resolve_tie`, a planner step writing `db_choice`."""
    db = table("db.selection", "db_selection.csv")
    select = make_step("db.select", kind="tool", tool="tables.evaluate", outputs=(out("db_choice", "method_choice.json"),),
                       args={"table": "skills/db.selection/tables/db_selection.csv"})
    resolve =make_step("db.resolve_tie", inputs=(("db_choice", "db.select.db_choice"),) if platform_input else (),
                        outputs=(out("db_choice", "method_choice.json"),))
    plan = make_plan([select, resolve], tables=(("db_selection.csv", pin or db.digest),))
    fx = Fixture(plan, "db.resolve_tie")
    fx.produce("db.select", db_choice=db_record())
    return fx, Catalogue(cookbooks={}, packs={}, tables={"db_selection.csv": db}, checks={}, schema_ids=frozenset(), issues=())


async def within(fx: Fixture, catalogue: Catalogue, output: Any) -> CheckResult:
    return await fx.run("schema.method_choice_within_options", outputs=fx.written(db_choice=output), catalogue=catalogue)


async def test_an_output_equal_to_its_input_with_chosen_among_the_rows_options_passes():
    fx, catalogue = db_fixture()
    result = await within(fx, catalogue, db_record(chosen="duckdb", decided_by="owner"))
    assert (result.status, plain(result.details)) == ("pass", {})


@pytest.mark.parametrize("platform_input", [True, False])
async def test_options_widened_by_one_engine_and_chosen_set_to_it_fail(platform_input):
    fx, catalogue = db_fixture(platform_input=platform_input)
    widened = db_record(options=["postgresql", "duckdb", "neo4j"], chosen="neo4j", decided_by="owner")
    result = await within(fx, catalogue, widened)
    assert result.status == "fail"
    rules = [p["rule"] for p in result.details["problems"]]
    assert rules == (["chosen_not_an_option", "differs_from_input"] if platform_input else ["chosen_not_an_option"])
    assert plain(result.details["problems"][0]["options"]) == ["postgresql", "duckdb"]


async def test_a_rule_id_that_is_not_a_row_fails():
    fx, catalogue = db_fixture(platform_input=False)
    result = await within(fx, catalogue, db_record(rule_id="graph_plus", chosen="postgresql", decided_by="owner"))
    assert result.status == "fail" and result.details["problems"][0]["rule"] == "rule_id_not_a_row"


async def test_an_unpinned_table_and_a_digest_other_than_the_pin_are_error():
    fx, catalogue = db_fixture()
    unpinned = await within(fx, catalogue, db_record(table="other.csv"))
    assert (unpinned.status, unpinned.details["reason"]) == ("error", "table_unpinned")
    moved = await within(fx, catalogue, db_record(digest="f" * 64))
    assert (moved.status, moved.details["reason"]) == ("error", "digest_not_pinned")


async def test_a_live_table_that_changed_after_pinning_ends_the_attempt():
    fx, catalogue = db_fixture()
    changed = Catalogue(cookbooks={}, packs={}, tables={"db_selection.csv": catalogue.tables["db_selection.csv"].model_copy(
        update={"digest": "f" * 64})}, checks={}, schema_ids=frozenset(), issues=())
    with pytest.raises(StepKindUnavailable, match="^pack_changed:db.selection$"):
        await within(fx, changed, db_record())
    with pytest.raises(StepKindUnavailable, match="^pack_changed:db.selection$"):
        await within(fx, EMPTY_CATALOGUE, db_record())


async def test_the_platform_record_is_compared_on_the_runtimes_tie_fields():
    assert schema_module._TIE_FIELDS is runtime._TIE_FIELDS                    # imported, never copied: moving it fails here
    fx, catalogue = db_fixture()
    result = await within(fx, catalogue, db_record(why_not="a reason the planner wrote", chosen="postgresql", decided_by="owner"))
    assert result.status == "fail" and plain(result.details["problems"][0]["fields"]) == ["why_not"]


async def test_planted_values_in_a_planner_record_reach_no_prompt():
    fx, catalogue = db_fixture(platform_input=False)
    planted = db_record(rule_id="ZQX-SENTINEL-41", chosen="alice@example.com 7319.8642", decided_by="owner")
    result = await within(fx, catalogue, planted)
    assert result.status == "fail" and leaks(result) == []
    chosen = await within(fx, catalogue, db_record(chosen="ZQX-SENTINEL-41 alice@example.com", decided_by="owner"))
    assert chosen.status == "fail" and leaks(chosen) == []
