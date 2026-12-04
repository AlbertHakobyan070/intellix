"""W0c (docs/contracts/M5a.md sections 2, 5, 6.1, 6.4, 7.7, 11): the shared pure models in `checks/models.py`, the profile
table in `policy.v1.json`, and the defaulted IR additions. M5-2 owns `tests/checks/**` and extends these; this file is W0c's."""
import copy
import json
import os
import re
import subprocess
import sys
from fractions import Fraction
from importlib.resources import files
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from ds_agents.checks import models as m
from ds_agents.engine.state import STEPS_REF, _flat
from ds_agents.plan.canonical import digest
from ds_agents.plan.ir import GatePolicy, Hypothesis, MethodChoice, Pins, Preregistration
from ds_agents.tools.registry import DECLARED

SHA = "a" * 64
GATE = "gate_01JC000000000000000000000G"


def prereg(**fields) -> Preregistration:
    return Preregistration(**{"primary_metric": "conversion_rate", **fields})


# --- prereg_projection (section 6.4) ----------------------------------------


def test_an_ab_projection_writes_each_hypothesis_in_full_with_its_effective_alpha_and_drops_the_block_alpha():
    p = prereg(hypotheses=(Hypothesis(id="H1", claim="arms differ", family="welch_t"),
                           Hypothesis(id="H2", claim="b beats a", family="welch_t", sided="one_greater", alpha=0.01)),
               exploratory_allowed=False, guardrails=("latency",))
    assert m.prereg_projection(p) == {
        "primary_metric": "conversion_rate", "multiplicity": "holm", "stop_rule": "fixed_horizon",
        "guardrails": ["latency"],
        "hypotheses": [{"id": "H1", "claim": "arms differ", "family": "welch_t", "sided": "two", "alpha": 0.05},
                       {"id": "H2", "claim": "b beats a", "family": "welch_t", "sided": "one_greater", "alpha": 0.01}]}


def test_a_projection_without_hypotheses_has_no_multiplicity_or_stop_rule_even_when_authored():
    p = prereg(multiplicity="bonferroni", stop_rule="sequential_msprt", cv_scheme="stratified_kfold", baselines=("majority",),
               holdout_fingerprint=SHA, locked={"horizon": 14})
    assert m.prereg_projection(p) == {
        "primary_metric": "conversion_rate", "cv_scheme": "stratified_kfold", "baselines": ["majority"],
        "holdout_fingerprint": SHA, "locked": {"horizon": 14}}
    assert m.prereg_projection(prereg()) == {"primary_metric": "conversion_rate"}


def test_a_default_sided_and_a_default_multiplicity_still_bind_when_there_are_hypotheses():
    out = m.prereg_projection(prereg(hypotheses=(Hypothesis(id="H1", claim="c", family="f"),), alpha=0.1))
    assert out["hypotheses"][0]["sided"] == "two" and out["hypotheses"][0]["alpha"] == 0.1
    assert out["multiplicity"] == "holm" and "alpha" not in out


def test_the_plan_only_facts_are_not_in_a_projection():
    out = m.prereg_projection(prereg(guardrails=("g",), exploratory_allowed=False, outcome_blind_profile=False))
    assert not set(m.PREREG_PLAN_ONLY) & set(out)


# --- deviation_paths and overlay (section 6.4, Revision 13 ruling 2) ----------------------------------------


def ab_block(family: str = "welch_t", **fields) -> Preregistration:
    return prereg(hypotheses=(Hypothesis(id="H1", claim="arms differ", family=family, alpha=0.05),),
                  locked={"mde_baseline_rate": 0.1, "null_value": 0}, **fields)


def dev(field: str, proposed, decision: str = "approved") -> m.DeviationRef:
    return m.DeviationRef(gate_id=GATE, field=field, decision=decision, proposed=proposed)


def test_a_deviation_paths_of_a_hypothesis_test_block_are_the_compared_paths_with_the_flat_values():
    p = ab_block()
    paths = m.deviation_paths(p)
    assert set(paths) == {"primary_metric", "alpha", "multiplicity", "stop_rule", "locked.mde_baseline_rate", "locked.null_value",
                          "hypotheses.H1.claim", "hypotheses.H1.family", "hypotheses.H1.sided", "hypotheses.H1.alpha"}
    flat = _flat(p, p)
    assert all(paths[k] == flat[k] for k in paths)


def test_b_a_steps_reference_removes_the_path_no_hypotheses_removes_alpha_and_dotted_locked_keys_stay_whole():
    assert "hypotheses.H1.family" not in m.deviation_paths(ab_block(family="$steps.select.method.test"))
    assert "alpha" not in m.deviation_paths(prereg())
    p = prereg(hypotheses=(Hypothesis(id="H1", claim="c", family="f"), Hypothesis(id="H2", claim="d", family="g")),
               locked={"a.b": 1}, guardrails=("latency",), cv_scheme="kfold")
    paths = m.deviation_paths(p)
    assert {"locked.a.b", "guardrails", "cv_scheme"} <= set(paths)
    assert {f"hypotheses.{i}.{f}" for i in ("H1", "H2") for f in ("claim", "family", "sided", "alpha")} <= set(paths)
    assert paths["hypotheses.H1.alpha"] is None
    assert not {"hypotheses", "locked", "baselines", "exploratory_allowed", "outcome_blind_profile"} & set(paths)
    assert "cv_scheme" not in m.deviation_paths(prereg()) and "guardrails" not in m.deviation_paths(prereg())
    assert "locked.k" not in m.deviation_paths(prereg(locked={"k": "$steps.a.b"}))
    assert "locked.k" not in m.deviation_paths(prereg(locked={"k": {"x": ["$steps.a.b"]}}))
    assert "primary_metric" in m.deviation_paths(prereg(primary_metric="see $steps.a.b"))   # only a whole reference is removed
    m.overlay(ab_block(), (dev("hypotheses.H1.claim", "uses $steps.a.b too"),))               # and only a whole one is refused


def test_the_steps_reference_is_the_state_modules_own():
    assert m._STEPS_REF.pattern == STEPS_REF.pattern       # a hand copy (models.py may not import engine): it must not drift


def test_the_plan_only_facts_stay_out_of_the_projection_and_the_paths():
    q = prereg(exploratory_allowed=False, outcome_blind_profile=False)
    assert m.prereg_projection(q) == {"primary_metric": "conversion_rate"} and set(m.deviation_paths(q)) == {"primary_metric"}


def test_c_overlay_of_no_refs_is_equal_and_the_input_is_unchanged():
    p = ab_block()
    before = p.model_dump(mode="json")
    assert m.overlay(p, ()) == p
    m.overlay(p, (dev("hypotheses.H1.alpha", 0.1),))
    assert p.model_dump(mode="json") == before
    for refs in [(dev("alpha", 0.1),), (dev("locked.null_value", 1),), (dev("locked.null_value", 1), dev("alpha", 1.5))]:
        try:
            m.overlay(p, refs)
        except m.DeviationError:
            pass
        assert p.model_dump(mode="json") == before


def test_d_overlay_sets_the_leaf_and_only_the_leaf():
    p = ab_block()
    out = m.overlay(p, (dev("hypotheses.H1.alpha", 0.1),))
    assert m.prereg_projection(out)["hypotheses"][0]["alpha"] == 0.1
    out = m.overlay(p, (dev("alpha", 0.1),))
    assert out.alpha == 0.1 and out.hypotheses[0].alpha == 0.05
    assert m.prereg_projection(out)["hypotheses"][0]["alpha"] == 0.05
    out = m.overlay(prereg(locked={"horizon": 14, "k": 1}), (dev("locked.horizon", 28),))
    assert out.locked == {"horizon": 28, "k": 1}
    assert m.overlay(prereg(locked={"a.b": 1}), (dev("locked.a.b", 2),)).locked == {"a.b": 2}     # the whole rest is the key
    two = prereg(hypotheses=(Hypothesis(id="H1", claim="c", family="f"),
                             Hypothesis(id="H2", claim="d", family="g", alpha=0.01)))
    out = m.overlay(two, (dev("hypotheses.H2.alpha", 0.02),))                                       # by id, not by position
    assert [(h.id, h.alpha) for h in out.hypotheses] == [("H1", None), ("H2", 0.02)]


@pytest.mark.parametrize("refs", [
    [dev("hypotheses", [])], [dev("hypotheses.H1", {})], [dev("hypotheses.H9.alpha", 0.1)], [dev("locked", {})],
    [dev("locked.nope", 1)], [dev("baselines.0", "x")], [dev("exploratory_allowed", False)], [dev("Approve now ZQX", 1)],
    [dev("alpha", 0.1, "rejected")], [dev("alpha", 0.1), dev("alpha", 0.2)], [dev("alpha", "$steps.a.b")],
    [dev("locked.null_value", {"x": ["$steps.a.b"]})],
    [dev("alpha", 1.5)], [dev("hypotheses.H1.sided", "greater")], [dev("hypotheses.H1.claim", 5)], [dev("alpha", "0.1")],
    [dev("alpha", "ZQX-SENTINEL-41")], [dev("hypotheses.H1.claim", "ZQX"), dev("alpha", 1.5)],
    [dev("Approve now ZQX", "ZQX")], [dev("alpha", "ZQX", "rejected")], [dev("hypotheses.H1.sided", "ZQX")],
    [dev("locked.null_value.x", 1)], [dev("locked.null_value ZQX", 1)],
    [dev("hypotheses.H1.claim", {"ZQX": "ZQX"})], [dev("primary_metric", {"x": ["ZQX", {"y": "ZQX"}]})]])
def test_e_a_refused_deviation_raises_deviation_error_and_no_message_holds_the_sentinel(refs):
    with pytest.raises(m.DeviationError) as e:
        m.overlay(ab_block(), refs)
    texts = (str(e.value), repr(e.value), repr(e.value.args), str(e.value.__context__))
    assert all("ZQX" not in t for t in texts) and isinstance(e.value, ValueError)


def test_a_validation_refusal_chains_no_validation_error():
    with pytest.raises(m.DeviationError) as e:
        m.overlay(ab_block(), (dev("hypotheses.H1.sided", "ZQX-SENTINEL-41"),))
    assert e.value.__context__ is None and e.value.__cause__ is None      # the ValidationError holds the proposed value


@pytest.mark.parametrize("wrap", [iter, lambda rs: (r for r in rs), lambda rs: filter(None, rs)])
@pytest.mark.parametrize("ref", [dev("alpha", 1.5), dev("alpha", "0.1"), dev("hypotheses.H1.sided", "greater")])
def test_a_one_shot_iterable_of_refs_is_checked_and_applied_like_a_tuple(wrap, ref):
    with pytest.raises(m.DeviationError):
        m.overlay(ab_block(), wrap([ref]))
    assert m.overlay(ab_block(), wrap([dev("hypotheses.H1.alpha", 0.1)])).hypotheses[0].alpha == 0.1


def test_e_the_first_failing_check_is_named():
    with pytest.raises(m.DeviationError, match=r"^not a deviable path$"):
        m.overlay(ab_block(), (dev("Approve now ZQX", 1, "rejected"),))
    with pytest.raises(m.DeviationError, match=r"^not a deviable path$"):       # check 1 before check 4: no field in the text
        m.overlay(ab_block(), (dev("Approve now ZQX", "$steps.a.b"),))
    with pytest.raises(m.DeviationError, match=r"^alpha: not approved$"):
        m.overlay(ab_block(), (dev("alpha", 0.1, "rejected"),))
    with pytest.raises(m.DeviationError, match=r"^alpha: repeated$"):
        m.overlay(ab_block(), (dev("alpha", 0.1), dev("alpha", 0.2)))
    with pytest.raises(m.DeviationError, match=r"^alpha: holds a reference$"):
        m.overlay(ab_block(), (dev("alpha", "$steps.a.b"),))
    with pytest.raises(m.DeviationError, match=r"^alpha: coerced$"):
        m.overlay(ab_block(), (dev("alpha", "0.1"),))


def test_f_two_refs_in_either_order_give_equal_results():
    p, a, b = ab_block(), dev("hypotheses.H1.alpha", 0.1), dev("hypotheses.H1.claim", "arms differ a lot")
    assert m.overlay(p, (a, b)) == m.overlay(p, (b, a)) and m.overlay(p, (a, b)) != p


# --- the id sets ----------------------------------------


def test_the_platform_check_ids_are_section_6_4s_table():
    assert m.PLATFORM_CHECK_IDS == {
        "report.numbers_traced", "report.citations_resolve", "report.claims_cited", "report.sections_present",
        "report.limitations_present", "report.prereg_adherence", "report.why_not_present", "schema.json",
        "schema.method_choice_within_options", "schema.scheme_matches_choice", "stat.method_matches_choice",
        "stat.prereg_followed", "repro.seeded"}


def test_the_check_error_codes_are_section_7_7s_set_and_pack_changed_is_not_one():
    assert m.CHECK_ERROR_CODES == {"checks_kernel_unavailable", "checks_payload_too_large", "checks_output_invalid",
                                   "no_time_column", "unparseable_time", "embargo_unit_mismatch", "ratios_need_arm_names",
                                   "target_missing", "target_empty", "target_constant", "columns_not_unique",
                                   "columns_invalid",
                                   # M5b Revision 13 C10: the stats packs' codes and stat.effect_orientation's
                                   "key_missing", "arms_missing", "family_missing", "family_invalid", "method_unsupported",
                                   "spec_invalid", "rule_unknown", "column_missing", "metric_not_numeric",
                                   # M5b Revision 14 T4: the ml.validation_design floor's codes
                                   "holdout_keys_invalid", "split_side_empty", "purged_keys_invalid",
                                   # M5b Revision 17 (ML-b): the ml.evaluation, ml.explainability and fingerprint codes
                                   "metrics_invalid", "metric_unsupported", "feature_report_invalid", "explanations_invalid",
                                   "keys_invalid",
                                   # M5b Revision 18 section 18.3: the ts.diagnostics and ts.forecasting codes
                                   "freq_invalid", "value_not_numeric", "diagnostics_invalid", "backtest_invalid",
                                   "choice_invalid", "forecast_invalid", "forecast_checks_invalid", "metric_undefined",
                                   "lags_too_few"}
    assert "pack_changed" not in m.CHECK_ERROR_CODES and all(isinstance(c, str) and ":" not in c for c in m.CHECK_ERROR_CODES)


def test_the_module_is_pure_it_imports_no_engine_policy_or_llm_code():
    code = ("import sys, ds_agents.checks.models; bad = [n for n in sys.modules if n.split('.')[:2] in "
            "(['ds_agents', 'engine'], ['ds_agents', 'policy'], ['ds_agents', 'llm'], ['ds_agents', 'engines'])]; print(bad)")
    out = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, check=True).stdout
    assert out.strip() == "[]"


# --- the platform defaults, unlocked_paths and drop_paths (Revision 16, M5-2 rulings 5 and 19) ----------------------


def test_the_platform_check_defaults_are_section_6_4s_for_each_platform_id_and_read_only():
    assert set(m.PLATFORM_CHECK_DEFAULTS) == m.PLATFORM_CHECK_IDS
    assert dict(m.PLATFORM_CHECK_DEFAULTS) == {
        "report.numbers_traced": ("retry", True), "report.citations_resolve": ("retry", True),
        "report.claims_cited": ("retry", True), "report.sections_present": ("retry", True),
        "report.limitations_present": ("retry", True), "report.prereg_adherence": ("gate", True),
        "report.why_not_present": ("retry", True), "schema.json": ("retry", True),
        "schema.method_choice_within_options": ("retry", True), "schema.scheme_matches_choice": ("gate", True),
        "stat.method_matches_choice": ("retry", True), "stat.prereg_followed": ("gate", True), "repro.seeded": ("warn", False)}
    with pytest.raises(TypeError):
        m.PLATFORM_CHECK_DEFAULTS["repro.seeded"] = ("retry", True)      # type: ignore[index]


def projection_paths(p: Preregistration) -> set[str]:
    """Every path of the projection in deviation_paths' grammar: a top-level key, locked.<k>, hypotheses.<id>.<f>."""
    out: set[str] = set()
    for key, value in m.prereg_projection(p).items():
        if key == "locked":
            out |= {f"locked.{k}" for k in value}
        elif key == "hypotheses":
            out |= {f"hypotheses.{h['id']}.{f}" for h in value for f in h if f != "id"}
        else:
            out.add(key)
    return out


ML_BLOCK = prereg(cv_scheme="$steps.split.spec.scheme", baselines=("majority", "$steps.a.b"),
                  holdout_fingerprint="$steps.s.fp",
                  locked={"horizon": 14, "backtest": {"folds": ["$steps.ts.plan.folds"]}, "k": [[{"x": "$steps.a.b"}]]})
BLOCKS = [ab_block(), ab_block(family="$steps.select.method.test"), prereg(), ML_BLOCK,
          prereg(primary_metric="see $steps.a.b", guardrails=("latency",), locked={"a.b": "$steps.a.b"}),
          prereg(hypotheses=(Hypothesis(id="H1", claim="c", family="$steps.s.m.test"),
                             Hypothesis(id="H2", claim="d", family="g")))]


@pytest.mark.parametrize("p", BLOCKS)
def test_unlocked_paths_with_deviation_paths_minus_alpha_are_the_projections_whole_path_set(p):
    unlocked = m.unlocked_paths(p)
    assert isinstance(unlocked, frozenset) and not unlocked & set(m.deviation_paths(p))
    assert unlocked | (set(m.deviation_paths(p)) - {"alpha"}) == projection_paths(p)


def test_a_whole_steps_reference_at_any_depth_makes_its_path_unlocked():
    assert m.unlocked_paths(prereg(cv_scheme="$steps.select.cv.scheme", baselines=("majority",))) == {"cv_scheme"}
    assert m.unlocked_paths(ML_BLOCK) == {"cv_scheme", "baselines", "holdout_fingerprint", "locked.backtest", "locked.k"}
    assert m.unlocked_paths(BLOCKS[4]) == {"locked.a.b"} and m.unlocked_paths(BLOCKS[5]) == {"hypotheses.H1.family"}
    assert m.unlocked_paths(ab_block()) == frozenset()


def test_drop_paths_removes_a_top_level_key_a_locked_key_and_a_hypothesis_field_and_leaves_its_input_unchanged():
    projection = m.prereg_projection(ab_block(cv_scheme="kfold"))
    before = copy.deepcopy(projection)
    out = m.drop_paths(projection, ("cv_scheme", "locked.null_value", "hypotheses.H1.family"))
    assert out == {"primary_metric": "conversion_rate", "locked": {"mde_baseline_rate": 0.1}, "multiplicity": "holm",
                   "stop_rule": "fixed_horizon",
                   "hypotheses": [{"id": "H1", "claim": "arms differ", "sided": "two", "alpha": 0.05}]}
    assert projection == before and out is not projection
    out["hypotheses"][0]["claim"], out["locked"]["new"] = "changed", 1          # the result shares nothing with its input
    assert projection == before
    emptied = prereg(locked={"k": "$steps.a.b"})
    dropped = m.drop_paths(m.prereg_projection(emptied), m.unlocked_paths(emptied))
    assert dropped == {"primary_metric": "conversion_rate", "locked": {}}       # an emptied locked stays {}
    assert m.drop_paths(projection, ("hypotheses.H9.family", "locked.nope", "nope")) == before     # nothing there to remove
    assert m.drop_paths(projection, iter(["cv_scheme"])) == {k: v for k, v in before.items() if k != "cv_scheme"}


# --- the generated schemas (Revision 16, M5-2 ruling 5) ----------------------------------------

ROOT = Path(__file__).resolve().parents[1]
SCHEMA_MODELS = {"check_result": m.CheckResult, "checks_report": m.ChecksReport, "step_claims": m.StepClaims}


@pytest.mark.parametrize("name", SCHEMA_MODELS)
def test_the_three_schema_files_are_their_models_generated_text(name):
    path = ROOT / "contracts" / "schemas" / f"{name}.v1.json"
    schema = SCHEMA_MODELS[name].model_json_schema()
    expected = (json.dumps(schema, indent=2, sort_keys=True, ensure_ascii=True) + "\n").encode("ascii")
    if os.environ.get("DSA_WRITE_SCHEMAS") == "1":
        path.write_bytes(expected)
    assert path.is_file(), f"{path} is missing; run with DSA_WRITE_SCHEMAS=1"
    # git on Windows may check text files out with CRLF (core.autocrlf); the committed file has LF line ends
    assert path.read_bytes().replace(b"\r\n", b"\n") == expected


# --- the shared models ----------------------------------------


def test_a_checks_report_round_trips_and_defaults_its_optional_members():
    report = m.ChecksReport(step_id="stats.ab_test.analyze", attempt=1, outcomes=(
        m.CheckOutcome(check_id="stat.srm", status="skipped", on_fail="gate", blocking=True, effect="not_applicable", message="",
                       result_sha256=None),))
    assert report.critic is None and report.deviations == () and report.injection_suspect == 0
    assert m.ChecksReport.model_validate_json(report.model_dump_json()) == report
    full = report.model_copy(update={
        "critic": m.CriticRef(status="revise", rubric="ab.v1", verdict_sha256=SHA),
        "deviations": (m.DeviationRef(gate_id=GATE, field="alpha", decision="approved", proposed=0.1),)})
    assert m.ChecksReport.model_validate(full.model_dump(mode="json")) == full


@pytest.mark.parametrize("make", [
    lambda: m.CheckResult(check_id="stat.srm", status="skipped", message=""),
    lambda: m.CheckResult(check_id="stat.srm", status="pass", message="x" * 301),
    lambda: m.CheckResult(check_id="srm", status="pass", message=""),
    lambda: m.DeviationRef(gate_id="g1", field="alpha", decision="approved", proposed=1),
    lambda: m.DeviationRef(gate_id=GATE, field="", decision="approved", proposed=1),
    lambda: m.JudgeDimension(id="d1", score=0.7, evidence=""),
    lambda: m.JudgeDimension(id="dim1", score=1, evidence=""),
    lambda: m.JudgeDimension(id="d0", score=1, evidence=""),                 # Revision 18, M5-4 ruling 16: d<n>, n from 1,
    lambda: m.JudgeDimension(id="d01", score=1, evidence=""),                # written without a leading zero
    lambda: m.JudgeDimension(id="d100", score=1, evidence=""),
    lambda: m.CriticVerdict(stage="grounding", rubric="r", status="pass", score=1, judge=None, same_family=False),
    lambda: m.CriticVerdict(stage="plan", rubric="r", status="pass", score=1.1, judge=None, same_family=False),
    lambda: m.CriticFinding(id="f1", dimension=None, severity="fatal", text=""),
    lambda: m.GroundingVerdict(status="fail", reports=(), judge=None, same_family=False),
    lambda: m.ResolvedSource(ref="x", sha256=None, kind="url"),
])
def test_a_value_outside_the_contracts_type_is_refused(make):
    with pytest.raises(ValidationError):
        make()


def test_a_verdict_and_a_grounding_verdict_validate_in_their_minimal_and_full_shapes():
    judge = m.JudgeIdentity(role="review.critique", provider="p", model="q", family="f")
    v = m.CriticVerdict(stage="results", rubric="ab.v1", status="revise", score=0.6, judge=judge, same_family=True,
                        dimensions=(m.JudgeDimension(id="d1", score=0.5, evidence="q"),),
                        findings=(m.CriticFinding(id="missing_dimension", dimension="d2", severity="major", text="t"),))
    assert m.CriticVerdict.model_validate(v.model_dump(mode="json")) == v
    g = m.GroundingVerdict(status="attention", judge=None, same_family=False, reports=(
        m.GroundingReport(report="memo", untraced=("12%",), unknown_anchors=(), false_claims=(), citations_unresolved=(),
                          unsupported=(), partial=(), unjudged=()),))
    assert g.not_reviewed == () and g.overridden == () and g.reports[0].request_literals == ()


# --- Revision 18, M5-4 rulings 11, 16 and 36 (the lead's pre-step) ----------------------------------------


@pytest.mark.parametrize("dimension_id", ["d1", "d9", "d10", "d99"])
def test_a_judge_dimension_id_is_d_and_a_row_number_from_1_to_99(dimension_id):
    assert m.JudgeDimension(id=dimension_id, score=1, evidence="").id == dimension_id


GROUNDING_REPORT_LISTS = ("untraced", "unknown_anchors", "false_claims", "citations_unresolved", "unsupported", "partial",
                          "unjudged", "request_literals", "conflicts_hidden", "banners_unstated")   # the last two: M6-D47


def grounding_report(**lists) -> m.GroundingReport:
    return m.GroundingReport(report="memo", **{**{name: () for name in GROUNDING_REPORT_LISTS}, **lists})


def test_ruling_36s_validator_has_every_list_of_a_grounding_report_to_count():
    assert set(m.GroundingReport.model_fields) == {"report", *GROUNDING_REPORT_LISTS}


def test_a_grounding_verdict_has_warned_empty_by_default_beside_overridden():
    """Ruling 11: `warned` holds `<step>:critic` and `<step>:<check id>`; `overridden` keeps the owner's overrides."""
    g = m.GroundingVerdict(status="attention", reports=(), judge=None, same_family=False,
                           warned=("stats.ab_test.split:critic", "stats.ab_test.split:repro.seeded"))
    assert g.warned == ("stats.ab_test.split:critic", "stats.ab_test.split:repro.seeded") and g.overridden == ()
    assert m.GroundingVerdict.model_validate_json(g.model_dump_json()) == g
    passing = m.GroundingVerdict(status="pass", reports=(), judge=None, same_family=False)
    assert passing.warned == () and "warned" not in passing.model_dump(mode="json", exclude_defaults=True)


@pytest.mark.parametrize("fields", [
    *(dict(reports=name) for name in GROUNDING_REPORT_LISTS),
    dict(not_reviewed=("stats.ab_test.memo",)), dict(overridden=("stats.ab_test.analyze:stat.srm",)),
    dict(warned=("stats.ab_test.split:critic",))],
    ids=[*GROUNDING_REPORT_LISTS, "not_reviewed", "overridden", "warned"])
def test_a_grounding_verdict_is_pass_only_when_every_list_is_empty(fields):
    """Ruling 36: the gate trusts `status`, so an inconsistent `pass` can neither be built nor read back."""
    if "reports" in fields:                                     # the second of two reports holds the entry
        fields = dict(reports=(grounding_report(), grounding_report(**{fields["reports"]: ("x",)})))
    fields = {"reports": (), **fields}
    with pytest.raises(ValidationError):
        m.GroundingVerdict(status="pass", judge=None, same_family=False, **fields)
    for status in ("attention", "unreviewed"):                  # the same lists under another status are consistent
        held = m.GroundingVerdict(status=status, judge=None, same_family=False, **fields)
        blob = held.model_dump(mode="json")
        assert m.GroundingVerdict.model_validate(blob) == held
        with pytest.raises(ValidationError):                    # a stored blob edited to `pass` is refused when read
            m.GroundingVerdict.model_validate({**blob, "status": "pass"})
        with pytest.raises(ValidationError):
            m.GroundingVerdict.model_validate_json(json.dumps({**blob, "status": "pass"}))


def test_a_grounding_verdict_with_every_list_empty_validates_under_each_status():
    for status in ("pass", "attention", "unreviewed"):         # `pass` only when, not `pass` whenever (11.3: the batches)
        g = m.GroundingVerdict(status=status, reports=(grounding_report(),), judge=None, same_family=False)
        assert m.GroundingVerdict.model_validate_json(g.model_dump_json()) == g


def test_a_critic_verdict_is_unreviewed_only_with_no_score():
    """Ruling 36: `unreviewed` only with `score` None."""
    fields = dict(stage="results", rubric="ab.v1", judge=None, same_family=False)
    for score in (0, 0.5, 1):
        with pytest.raises(ValidationError):
            m.CriticVerdict(status="unreviewed", score=score, **fields)
        with pytest.raises(ValidationError):
            m.CriticVerdict.model_validate({**fields, "status": "unreviewed", "score": score})
    unreviewed = m.CriticVerdict(status="unreviewed", score=None, **fields)
    assert m.CriticVerdict.model_validate_json(unreviewed.model_dump_json()) == unreviewed
    for status in ("pass", "revise", "fail"):                   # the ruling binds `unreviewed` only
        assert m.CriticVerdict(status=status, score=0.5, **fields).score == 0.5


# --- Revision 18, M5-4 ruling 1: every shipped rubric's header lines parse by the ruling's grammar ----------------
# `parse_rubric` is M5-4's (agents/critic.py, tests/agents/test_critic.py). Until it exists this reads the same lines by the
# ruling's text, so the pre-step's edits are held by a test: the front matter (11.1), the optional `blocking_dimensions` line
# after `judge_role`, the table's row numbers, and the rows the `**Blocking conditions**` paragraph names.

RUBRICS = {     # ruling 1's Tests line: each shipped rubric, and the plan charter, with its blocking rows
    "skills/stats.test_selection/rubrics/ab.v1.md": (1, 2),
    "skills/math.verify/rubrics/derivation.v1.md": (1,),
    "skills/ml.validation_design/rubrics/validation.v1.md": (2, 3),
    "skills/stats.power/rubrics/power.v1.md": (2,),
    "skills/viz.charts/rubrics/chart.v1.md": (),
    "skills/db.selection/rubrics/db_selection.v1.md": (),
    "skills/knowledge.navigator/rubrics/knowledge_navigator.v1.md": (),     # M6 W0k-a (M6.md section 13 erratum)
    "skills/ts.forecasting/rubrics/forecast.v1.md": (1, 4),                 # M5b Revision 18 (t2, wave 31)
    "src/ds_agents/agents/charters/critic.plan.md": (2, 4),
}
_NAMED_ROWS = re.compile(r"\bdimensions?\s+(\d+(?:\s*(?:,|\bor\b|\band\b)\s*\d+)*)")


def rubric_header(raw: str) -> tuple[tuple[int, ...], tuple[int, ...]]:
    """`(blocking_dimensions, the rows the Blocking conditions paragraph names)` of a rubric's text, by 11.1 and ruling 1's
    grammar; an `AssertionError` names what does not parse."""
    raw = raw.replace("\r\n", "\n")                             # git on Windows may check text files out with CRLF
    assert raw.startswith("---\n"), "no front matter"
    head, body = raw[4:].split("\n---\n", 1)
    front = yaml.safe_load(head)
    keys = [line.split(":", 1)[0] for line in head.split("\n")]
    required = ["rubric", "version", "applies_to", "pass_score", "judge_role"]
    assert keys in (required, [*required, "blocking_dimensions"]), keys     # the one optional key, after judge_role
    key = front.get("blocking_dimensions", [])
    assert isinstance(key, list) and all(type(n) is int for n in key) and key == sorted(set(key)), key
    lines = body.split("\n")
    header = "| # | Dimension | Weight | 1 | 0.5 | 0 |"
    assert lines.count(header) == 1, "the table header"
    rows, weights = [], []
    for line in lines[lines.index(header) + 2:]:
        if not line.startswith("|"):
            break
        cells = [c.strip() for c in line.strip("|").split("|")]
        rows.append(int(cells[0]))
        weights.append(Fraction(cells[2]))
    assert rows == list(range(1, len(rows) + 1)) and sum(weights) == 1, (rows, weights)
    paragraphs = [p for p in body.split("\n\n") if p.startswith("**Blocking")]
    assert len(paragraphs) == 1 and paragraphs[0].startswith("**Blocking conditions**"), paragraphs
    named = sorted({int(n) for group in _NAMED_ROWS.findall(paragraphs[0]) for n in re.findall(r"\d+", group)})
    assert set(named) <= set(rows) and set(key) <= set(rows), (named, key, rows)
    return tuple(key), tuple(named)


@pytest.mark.parametrize("path", RUBRICS)
def test_every_shipped_rubric_lists_exactly_the_rows_its_blocking_conditions_paragraph_names(path):
    key, named = rubric_header((ROOT / path).read_text(encoding="utf-8"))
    assert key == RUBRICS[path]                 # ruling 1's values
    assert named == key                         # a named row missing from the key, and a key row not named, are each an error


def test_the_shipped_rubrics_are_the_six_ruling_1_lists():
    shipped = {p.relative_to(ROOT).as_posix() for p in (ROOT / "skills").glob("*/rubrics/*.md")}
    assert shipped == {path for path in RUBRICS if path.startswith("skills/")}


def test_the_rubric_grammar_reads_rows_joined_by_a_comma_or_and_and():
    def rubric(blocking: str, key: str = "") -> str:
        rows = "".join(f"| {n} | **r{n}** | 0.25 | a | b | c |\n" for n in range(1, 5))
        return ("---\nrubric: x/y.v1\nversion: 1.0.0\napplies_to: [x.y]\npass_score: 0.7\njudge_role: review.critique\n"
                f"{key}---\n\n# R\n\n| # | Dimension | Weight | 1 | 0.5 | 0 |\n|---|---|---|---|---|---|\n{rows}\n{blocking}\n")

    assert rubric_header(rubric("**Blocking conditions**: dimensions 1, 2 and 3 scored 0.", "blocking_dimensions: [1, 2, 3]\n")
                         ) == ((1, 2, 3), (1, 2, 3))
    assert rubric_header(rubric("**Blocking conditions**: dimension 1 or 2 scored 0; no `why_not`.")) == ((), (1, 2))
    assert rubric_header(rubric("**Blocking conditions**: dimension 2 scoring 0.", "blocking_dimensions: [2, 4]\n")
                         ) == ((2, 4), (2,))
    assert rubric_header(rubric("**Blocking conditions**: a pie of 6 or more slices.")) == ((), ())
    with pytest.raises(AssertionError):         # power.v1's paragraph start before the pre-step
        rubric_header(rubric("**Blocking:** dimension 2 scoring 0.", "blocking_dimensions: [2]\n"))
    with pytest.raises(AssertionError):         # a row the table does not have
        rubric_header(rubric("**Blocking conditions**: dimension 5 scored 0.", "blocking_dimensions: [5]\n"))


def test_step_claims_hold_a_claim_and_its_resolved_sources():
    claim = {"id": "g", "kind": "number", "text": "g was 0.69", "value": 0.6912, "sources": [f"art://demo/sha256/{SHA}#/g"]}
    from ds_agents.plan.ir import Claim
    c = Claim.model_validate(claim)
    sc = m.StepClaims(step_id="stats.ab_test.memo", attempt=1, claims=(
        m.StepClaim(claim=c, sources=(m.ResolvedSource(ref=c.sources[0], sha256=SHA, kind="artifact", locator="/g"),)),))
    assert m.StepClaims.model_validate_json(sc.model_dump_json()) == sc


# --- the defaulted IR additions (section 2): a plan that does not use them keeps its digest -------


def test_the_new_defaults_are_out_of_an_exclude_defaults_dump_and_so_out_of_the_digest():
    pins = Pins(engines_snapshot=SHA, cookbooks=(), skills=(), tables=(), images=(), seed_root=1)
    policy = GatePolicy(auto_approve_max_usd=0)
    assert policy.auto_approve_confirmatory is False and policy.report_auto_window_s == 0 and pins.prompts == ()
    assert digest(pins.model_dump(mode="json", exclude_defaults=True)) == digest(
        {k: v for k, v in pins.model_dump(mode="json").items() if k != "prompts"})
    assert policy.model_dump(mode="json", exclude_defaults=True) == {"auto_approve_max_usd": 0}
    set_ = GatePolicy(auto_approve_max_usd=0, auto_approve_confirmatory=True, report_auto_window_s=None)
    assert set_.model_dump(mode="json", exclude_defaults=True)["report_auto_window_s"] is None
    with pytest.raises(ValidationError):
        GatePolicy(auto_approve_max_usd=0, report_auto_window_s=-1)


def test_a_replan_decision_is_a_method_choice_provenance():
    assert "replan" in MethodChoice.model_fields["decided_by"].annotation.__args__


# --- the profile table (section 5) in policy.v1.json ----------------------------------------


PROFILES = {
    "intake": ["ask_owner", "catalog.search", "memory.search", "noetrix.search"],
    "planner": ["ask_owner", "catalog.search", "memory.search", "noetrix.search"],
    "researcher": ["argus.research", "ask_owner", "evidence.write", "noetrix.chunk", "noetrix.evidence_pack", "noetrix.search",
                   "web.fetch", "web.search"],
    "data_engineer": ["artifact.delete", "artifact.read", "artifact.write", "ask_owner", "data.api_pull", "data.fetch_url",
                      "data.sql_ddl_drop", "data.sql_read", "data.sql_write", "git.push", "image.build", "knowledge.ask",
                      "lake.drop", "lake.write_table", "sandbox.exec"],
    "analyst": ["artifact.read", "artifact.write", "ask_owner", "evidence.lookup", "knowledge.ask", "lake.write_table",
                "math.verify", "prereg.deviate", "sandbox.exec"],  # M6 section 24 (L-168)
    "reporter": ["artifact.read", "evidence.lookup", "report.render"],
    "critic": ["artifact.read", "checks.run", "evidence.lookup", "math.verify"],
}


def policy() -> dict:
    return json.loads((files("ds_agents.plan") / "policy.v1.json").read_text(encoding="utf-8"))


def test_policy_v1_holds_section_5s_profiles_and_the_l4_list_exactly():
    p = policy()
    assert p["agent_tools"] == PROFILES and p["l4_agents"] == ["data_engineer"]


def test_every_profile_tool_is_declared_and_the_l4_tools_are_the_three_the_data_engineer_lists():
    declared = {d.pattern for d in DECLARED}
    assert {t for tools in PROFILES.values() for t in tools} <= declared
    l4 = {name for name, level in policy()["tool_levels"] if level == "L4"}
    assert l4 == {"artifact.delete", "data.sql_ddl_drop", "lake.drop"} and l4 <= set(PROFILES["data_engineer"])
    assert not l4 & {t for a, tools in PROFILES.items() if a != "data_engineer" for t in tools}


def test_prereg_deviate_is_an_l0_row_before_sandbox_exec_in_the_policy_and_declared_the_same():
    rows = policy()["tool_levels"]
    assert ["prereg.deviate", "L0"] in rows and rows.index(["prereg.deviate", "L0"]) + 1 == rows.index(["sandbox.exec", "L1"])
    (decl,) = [d for d in DECLARED if d.pattern == "prereg.deviate"]
    assert (decl.level, decl.kind, decl.forwards_to, decl.data_derived) == ("L0", "tool", "none", False)


def test_plan_deviation_proposed_is_bounded_at_500_bytes_of_jcs():
    import pytest
    from pydantic import ValidationError

    from ds_agents.events.models import PlanDeviationEvent
    from tests.events.test_models import VALID

    base = dict(VALID["plan.deviation"])
    PlanDeviationEvent.model_validate({**base, "proposed": "x" * 498})     # 500 bytes with quotes
    PlanDeviationEvent.model_validate({**base, "proposed": None})
    with pytest.raises(ValidationError):
        PlanDeviationEvent.model_validate({**base, "proposed": "x" * 499})
