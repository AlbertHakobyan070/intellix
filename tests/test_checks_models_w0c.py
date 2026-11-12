"""W0c (docs/contracts/M5a.md sections 2, 5, 6.1, 6.4, 7.7, 11): the shared pure models in `checks/models.py`, the profile
table in `policy.v1.json`, and the defaulted IR additions. M5-2 owns `tests/checks/**` and extends these; this file is W0c's."""
import json
import subprocess
import sys
from importlib.resources import files

import pytest
from pydantic import ValidationError

from ds_agents.checks import models as m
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


# --- the id sets ----------------------------------------


def test_the_platform_check_ids_are_section_6_4s_table():
    assert m.PLATFORM_CHECK_IDS == {
        "report.numbers_traced", "report.citations_resolve", "report.claims_cited", "report.sections_present",
        "report.limitations_present", "report.prereg_adherence", "report.why_not_present", "schema.json",
        "schema.method_choice_within_options", "schema.scheme_matches_choice", "stat.method_matches_choice",
        "stat.prereg_followed", "repro.seeded"}


def test_the_check_error_codes_are_section_7_7s_set_and_pack_changed_is_not_one():
    assert m.CHECK_ERROR_CODES == {"checks_kernel_unavailable", "checks_payload_too_large", "checks_output_invalid",
                                   "no_time_column", "unparseable_time", "embargo_unit_mismatch", "ratios_need_arm_names"}
    assert "pack_changed" not in m.CHECK_ERROR_CODES and all(isinstance(c, str) and ":" not in c for c in m.CHECK_ERROR_CODES)


def test_the_module_is_pure_it_imports_no_engine_policy_or_llm_code():
    code = ("import sys, ds_agents.checks.models; bad = [n for n in sys.modules if n.split('.')[:2] in "
            "(['ds_agents', 'engine'], ['ds_agents', 'policy'], ['ds_agents', 'llm'], ['ds_agents', 'engines'])]; print(bad)")
    out = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, check=True).stdout
    assert out.strip() == "[]"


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
    "analyst": ["artifact.read", "artifact.write", "ask_owner", "knowledge.ask", "lake.write_table", "math.verify",
                "prereg.deviate", "sandbox.exec"],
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
