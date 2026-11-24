"""`stat.prereg_followed` (docs/contracts/M5a.md 6.4 as amended): Revision 4's cases, M5-1 ruling 4 (e)'s three on
`stats.hypothesis_test`'s block, Revision 13 ruling 25's two guardrail cases, and Revision 16's M5-2 rulings 18 to 20 and S3.

Every case runs the platform check and the pure `prereg_followed` (ruling 18) on the same bytes and asserts that they agree."""
from __future__ import annotations

import pytest

from ds_agents.checks.method import deviation_refs, prereg_followed
from ds_agents.checks.models import CheckResult, DeviationRef, prereg_projection
from ds_agents.engine.gates import DeviationBody, GatePayload
from ds_agents.engine.runtime import PROFILE_MAX_BYTES
from ds_agents.engine.state import gate_id
from ds_agents.plan.canonical import jcs
from ds_agents.plan.ir import GateDecision, Hypothesis, Preregistration
from tests.checks.support import GATE2, RUN, Fixture, dev, leaks, make_plan, make_step, out, plain

ABSENT = object()
CLAIM = "the treatment arms differ from control on conversion"
H1 = {"id": "H1", "claim": CLAIM, "family": "welch_t", "sided": "two", "alpha": 0.05}


def ab_block(**fields) -> Preregistration:
    """`stats.ab_test`'s lock (cookbooks/stats/ab_test.md:37-46): alpha authored on H1 only, guardrails, a baseline."""
    return Preregistration(**{"primary_metric": "conversion", "multiplicity": "holm", "stop_rule": "fixed_horizon",
                              "guardrails": ("latency_ms", "error_rate"), "baselines": ("naive_difference",),
                              "hypotheses": (Hypothesis(id="H1", claim=CLAIM, family="welch_t", alpha=0.05, sided="two"),),
                              **fields})


AB_MEMBER = {"primary_metric": "conversion", "guardrails": ["latency_ms", "error_rate"], "baselines": ["naive_difference"],
             "hypotheses": [H1], "multiplicity": "holm", "stop_rule": "fixed_horizon"}


def ht_block() -> Preregistration:
    """`stats.hypothesis_test` 1.8.2's block (cookbooks/stats/hypothesis_test.md:31-42): H1 sets alpha 0.05, `locked` holds
    `mde_baseline_rate` and `null_value`."""
    return Preregistration(primary_metric="response", multiplicity="none",
                           locked={"mde_baseline_rate": "pooled", "null_value": None},
                           hypotheses=(Hypothesis(id="H1", claim="the outcome differs across the arms", family="welch_t",
                                                  alpha=0.05, sided="two"),))


HT_MEMBER = {"primary_metric": "response", "locked": {"mde_baseline_rate": "pooled", "null_value": None},
             "hypotheses": [{"id": "H1", "claim": "the outcome differs across the arms", "family": "welch_t", "sided": "two",
                             "alpha": 0.05}], "multiplicity": "none", "stop_rule": "fixed_horizon"}
BASELINES = ("dummy_most_frequent", "dummy_stratified", "logistic_regression_l2", "gradient_boosting_default")
ML_MEMBER = {"primary_metric": "roc_auc", "cv_scheme": "stratified_kfold", "holdout_fingerprint": "a" * 64,
             "baselines": list(BASELINES), "locked": {"threshold_policy": "chosen_on_validation_folds_never_on_holdout"}}


def ml_block(**fields) -> Preregistration:
    return Preregistration(**{"primary_metric": "roc_auc", "cv_scheme": "stratified_kfold", "holdout_fingerprint": "a" * 64,
                              "baselines": BASELINES, "outcome_blind_profile": False,
                              "locked": {"threshold_policy": "chosen_on_validation_folds_never_on_holdout"}, **fields})


def ts_block() -> Preregistration:
    return Preregistration(primary_metric="mase", baselines=("naive", "seasonal_naive"),
                           locked={"horizon": 14, "backtest": {"scheme": "rolling_origin_expanding", "n_windows": 5, "step": 14},
                                   "interval_levels": [0.8, 0.95]})


def analysis(prereg: Preregistration | None, *, optional: bool = False) -> Fixture:
    step = make_step("ab.analyze", confirmatory=True, outputs=(
        out("result", "result.json", optional=optional), out("report", "report.md"), out("claims", "result.json"),
        out("checks", "result.json")))
    return Fixture(make_plan([step], prereg=prereg), "ab.analyze")


async def followed(prereg: Preregistration | None, result=ABSENT, deviations: tuple[DeviationRef, ...] = (), *,
                   optional: bool = False) -> CheckResult:
    """The platform check over a step whose only authored `result.json` holds `result` (unwritten when ABSENT); `claims` and
    `checks` are unwritten (ruling 20). The pure function, given the same bytes, must give the same `CheckResult`."""
    fx = analysis(prereg, optional=optional)
    written = () if result is ABSENT else fx.written(result=result)
    platform = await fx.run("stat.prereg_followed", outputs=written, deviations=deviations)
    pure = prereg_followed(prereg, deviations, [fx.blobs.data[written[0].sha256] if written else None], names=["result"])
    assert platform == pure
    assert platform.check_id == "stat.prereg_followed"
    return platform


def member(base: dict, **changes) -> dict:
    return {"estimate": 0.4, "prereg": {**base, **changes}}


def with_h1(base: dict, **fields) -> dict:
    return {**base, "hypotheses": [{**base["hypotheses"][0], **fields}]}


# --- 13's M5-2 acceptance and Revision 4 ----------------------------------------------------------------------------------------


async def test_a_member_that_echoes_the_ab_projection_passes():
    assert prereg_projection(ab_block()) == AB_MEMBER
    result = await followed(ab_block(), member(AB_MEMBER))
    assert (result.status, result.message, plain(result.details)) == (
        "pass", "every prereg member equals the pre-registration", {})


async def test_an_alpha_the_cell_changed_fails_and_an_approved_deviation_lets_it_pass():
    used = member(with_h1(AB_MEMBER, alpha=0.1))
    failed = await followed(ab_block(), used)
    assert failed.status == "fail"
    assert plain(failed.details["differs"]) == [
        {"output": "result", "path": "hypotheses.H1.alpha", "expected": 0.05, "found": 0.1}]
    assert "hypotheses.H1.alpha" in failed.message
    assert (await followed(ab_block(), used, (dev("hypotheses.H1.alpha", 0.1),))).status == "pass"


async def test_revision_4_an_approved_alpha_of_001_echoed_as_01_fails_and_as_001_passes():
    approved = (dev("hypotheses.H1.alpha", 0.01),)
    assert (await followed(ab_block(), member(with_h1(AB_MEMBER, alpha=0.1)), approved)).status == "fail"
    assert (await followed(ab_block(), member(with_h1(AB_MEMBER, alpha=0.01)), approved)).status == "pass"


async def test_no_prereg_member_fails_and_an_optional_result_left_unwritten_counts_as_absent():
    result = await followed(ab_block(), {"estimate": 0.4})
    assert (result.status, result.details["rule"]) == ("fail", "no_member")
    assert result.message == "no result.json output carries a prereg member"
    assert (await followed(ab_block(), optional=True)).status == "fail"


async def test_a_forecast_member_with_horizon_7_against_a_locked_14_fails():
    result = await followed(ts_block(), member({"primary_metric": "mase", "locked": {"horizon": 7}}))
    assert result.status == "fail"
    assert {"output": "result", "path": "locked.horizon", "expected": 14, "found": 7} in result.details["differs"]
    assert [m["path"] for m in result.details["missing"]] == ["baselines", "locked.backtest", "locked.interval_levels"]


async def test_an_ml_member_with_one_baseline_dropped_fails_and_the_whole_one_passes():
    assert (await followed(ml_block(), member(ML_MEMBER))).status == "pass"
    dropped = await followed(ml_block(), member(ML_MEMBER, baselines=list(BASELINES[:3])))
    assert dropped.status == "fail" and [d["path"] for d in dropped.details["differs"]] == ["baselines"]


async def test_a_sided_echo_that_differs_fails_and_its_twin_passes():
    assert (await followed(ab_block(), member(with_h1(AB_MEMBER, sided="one_greater")))).status == "fail"
    assert (await followed(ab_block(), member(with_h1(AB_MEMBER, sided="two")))).status == "pass"


async def test_a_member_with_an_extra_path_fails():
    result = await followed(ab_block(), member(AB_MEMBER, cv_scheme="kfold"))
    assert result.status == "fail"
    assert plain(result.details["extra"]) == [{"output": "result", "path": "cv_scheme", "found": "kfold"}]
    extra_field = await followed(ab_block(), member(with_h1(AB_MEMBER, power=0.8)))
    assert plain(extra_field.details["extra"]) == [{"output": "result", "path": "hypotheses.H1.power", "found": 0.8}]


async def test_hypotheses_in_another_order_fail_as_a_whole():
    block = ab_block(hypotheses=(Hypothesis(id="H1", claim="a", family="welch_t"),
                                 Hypothesis(id="H2", claim="b", family="welch_t")))
    projection = prereg_projection(block)
    swapped = {**projection, "hypotheses": list(reversed(projection["hypotheses"]))}
    assert (await followed(block, member(projection))).status == "pass"
    result = await followed(block, member(swapped))
    assert result.status == "fail" and [d["path"] for d in result.details["differs"]] == ["hypotheses"]


# --- M5-1 ruling 4 (e): stats.hypothesis_test 1.8.2's block ---------------------------------------------------------------------


async def test_a_member_equal_to_the_pre_registration_excerpt_fails():
    p = ht_block()
    excerpt = {"primary_metric": p.primary_metric, "alpha": p.alpha, "multiplicity": p.multiplicity,
               "hypotheses": [h.model_dump(mode="json") for h in p.hypotheses], "locked": dict(p.locked)}   # runtime's excerpt
    result = await followed(p, {"prereg": excerpt})
    assert result.status == "fail"
    assert [m["path"] for m in result.details["missing"]] == ["stop_rule"]
    assert [e["path"] for e in result.details["extra"]] == ["alpha"]


async def test_a_block_alpha_deviation_echoed_as_h1_alpha_fails_and_an_h1_alpha_deviation_passes():
    echo = member(with_h1(HT_MEMBER, alpha=0.1))
    assert (await followed(ht_block(), member(HT_MEMBER))).status == "pass"
    assert (await followed(ht_block(), echo, (dev("alpha", 0.1),))).status == "fail"           # H1's own alpha still binds
    assert (await followed(ht_block(), echo, (dev("hypotheses.H1.alpha", 0.1),))).status == "pass"


# --- Revision 13 ruling 25: guardrails ----------------------------------------------------------------------------------------


async def test_a_member_that_drops_a_guardrail_fails_and_one_that_echoes_them_passes():
    dropped = await followed(ab_block(), member(AB_MEMBER, guardrails=["latency_ms"]))
    assert dropped.status == "fail"
    assert plain(dropped.details["differs"]) == [
        {"output": "result", "path": "guardrails", "expected": ["latency_ms", "error_rate"], "found": ["latency_ms"]}]
    assert (await followed(ab_block(), member(AB_MEMBER))).status == "pass"


# --- ruling 19: paths still bound to $steps; ruling 20: claims and checks -------------------------------------------------------


async def test_a_cv_scheme_still_bound_to_steps_is_compared_on_neither_side():
    block = ml_block(cv_scheme="$steps.ml.split.split_spec.scheme")
    without = {k: v for k, v in ML_MEMBER.items() if k != "cv_scheme"}
    assert (await followed(block, member(without))).status == "pass"
    assert (await followed(block, member(ML_MEMBER))).status == "pass"


async def test_claims_and_checks_never_count_as_authored_results():
    fx = analysis(ab_block())
    written = fx.written(result=member(AB_MEMBER), claims={"claims": []}, checks={"outcomes": []})
    assert (await fx.run("stat.prereg_followed", outputs=written)).status == "pass"


# --- errors ---------------------------------------------------------------------------------------------------------------------


async def test_a_plan_without_a_pre_registration_is_error():
    result = await followed(None, member(AB_MEMBER))
    assert (result.status, result.message, plain(result.details)) == (
        "error", "the plan has no pre-registration", {"reason": "no_preregistration"})


async def test_a_deviation_the_overlay_refuses_is_error():
    result = await followed(ab_block(), member(AB_MEMBER), (dev("hypotheses.H9.alpha", 0.1),))
    assert (result.status, plain(result.details)) == ("error", {"reason": "deviation_error", "error": "not a deviable path"})


async def test_result_bytes_that_are_not_strict_json_are_error():
    for raw in (b'{"prereg": NaN}', b'{"prereg": {}, "prereg": {}}', b'{"x": 1e999}', b"\xff"):
        result = await followed(ab_block(), raw)
        assert (result.status, result.message, plain(result.details)) == (
            "error", "output result: not strict JSON", {"reason": "not_strict_json", "output": "result"}), raw


async def test_a_result_above_the_bound_is_not_decoded():
    raw = jcs(member(AB_MEMBER)) + b" " * PROFILE_MAX_BYTES
    result = await followed(ab_block(), raw)
    assert (result.status, result.message, result.details["reason"]) == ("error", "checks_payload_too_large", "payload_too_large")


# --- S3: different failures, different bytes; equal inputs, equal bytes ---------------------------------------------------------


async def test_two_different_failures_give_different_bytes_and_one_failure_twice_the_same():
    first = await followed(ab_block(), member(with_h1(AB_MEMBER, alpha=0.1)))
    second = await followed(ab_block(), member(with_h1(AB_MEMBER, alpha=0.2)))
    again = await followed(ab_block(), member(with_h1(AB_MEMBER, alpha=0.1)))
    assert jcs(first.model_dump(mode="json")) != jcs(second.model_dump(mode="json"))
    assert jcs(first.model_dump(mode="json")) == jcs(again.model_dump(mode="json"))


async def test_planted_values_reach_no_prompt():
    planted = member(AB_MEMBER, primary_metric="ZQX-SENTINEL-41 alice@example.com", stop_rule=7319.8642,
                     **{"ZQX-SENTINEL-41": "alice@example.com", "alice@example.com": 7319.8642})
    result = await followed(ab_block(), planted)
    assert result.status == "fail" and leaks(result) == []


# --- ruling 18: the script's DeviationRef builder ------------------------------------------------------------------------------


def gate(seq: int, field: str, proposed, *, decided_by: str = "owner:7", action: str = "approve", attempt: int = 1,
         step: str = "ab.analyze"):
    gid = gate_id(RUN, f"{step}:{attempt}:{seq}:deviation")
    payload = GatePayload(kind="deviation", title=f"Deviation: {field}", prompt="p", run_id=RUN, revision=1, step_id=step,
                          body=DeviationBody(locked=0.05, proposed=proposed, reason="the inputs show it", field=field))
    return gid, payload, GateDecision(gate_id=gid, action=action, decided_by=decided_by, payload_sha256="0" * 64)


def test_the_builder_keeps_only_the_owners_approvals_of_this_attempt_in_call_order():
    rows = [gate(5, "hypotheses.H1.alpha", 0.1), gate(3, "alpha", 0.1, decided_by="timeout"),
            gate(4, "locked.null_value", 1, decided_by="auto:policy"), gate(2, "multiplicity", "none", attempt=2),
            gate(1, "stop_rule", "sequential_msprt"), gate(6, "hypotheses.H1.sided", "one_greater", action="reject"),
            gate(7, "guardrails", ["latency_ms"], step="ab.other")]
    rows.append((gate_id(RUN, "ab.analyze:1:8:deviation"), rows[0][1], None))           # an open gate has no decision
    refs = deviation_refs(rows, run_id=RUN, step_id="ab.analyze", attempt=1)
    assert refs == (DeviationRef(gate_id=rows[4][0], field="stop_rule", decision="approved", proposed="sequential_msprt"),
                    DeviationRef(gate_id=rows[0][0], field="hypotheses.H1.alpha", decision="approved", proposed=0.1))


@pytest.mark.parametrize("decided_by", ["timeout", "auto:x"])
def test_a_gate_approved_by_anyone_but_the_owner_gives_no_ref(decided_by):
    assert deviation_refs([gate(1, "hypotheses.H1.alpha", 0.1, decided_by=decided_by)], run_id=RUN, step_id="ab.analyze",
                          attempt=1) == ()


def test_a_gate_of_another_attempt_gives_no_ref():
    assert deviation_refs([gate(1, "hypotheses.H1.alpha", 0.1, attempt=2)], run_id=RUN, step_id="ab.analyze", attempt=1) == ()


async def test_the_builders_refs_feed_the_pure_function_as_the_runtime_feeds_the_check():
    rows = [gate(2, "hypotheses.H1.alpha", 0.1)]
    refs = deviation_refs(rows, run_id=RUN, step_id="ab.analyze", attempt=1)
    used = member(with_h1(AB_MEMBER, alpha=0.1))
    assert (await followed(ab_block(), used, refs)).status == "pass"
    assert (await followed(ab_block(), used, (DeviationRef(gate_id=GATE2, field="hypotheses.H1.alpha", decision="approved",
                                                            proposed=0.1),))).status == "pass"
