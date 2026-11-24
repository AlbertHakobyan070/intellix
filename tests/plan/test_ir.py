"""The Plan IR models and their validators (docs/contracts/M1.md sections 2.1-2.3 and 2.8)."""
from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from typing import get_args

import pytest
import yaml
from pydantic import ValidationError

from ds_agents.plan import ir
from ds_agents.plan.ir import (
    DEFAULT_CAPACITY,
    ArtifactContract,
    ArtifactKind,
    Budget,
    Capacity,
    CheckSpec,
    Claim,
    Conflict,
    Credibility,
    CriticSpec,
    EtaPrior,
    Frozen,
    GateDecision,
    GatePolicy,
    GateSpec,
    GateState,
    Hypothesis,
    InputBinding,
    MethodChoice,
    Origin,
    OutputClaim,
    OwnerAsk,
    Pins,
    PlanRevision,
    Preregistration,
    RetryPolicy,
    RunInput,
    Step,
    ToolGrant,
)

from .golden import apply_patch, load

BASE = load("digests.v1.json")["plan"]
RUN = BASE["run_id"]
SHA = "a" * 64
STEP = {"id": "a.b", "title": "t", "kind": "agent_task", "budget": {"usd": 0.1, "tokens": 100, "wall_s": 10}}


def rejects(model, data):
    with pytest.raises(ValidationError):
        model.model_validate(data)


def accepts(model, data):
    return model.model_validate(data)


def step(**kw):
    return {**STEP, **kw}


# --- Frozen, Json, NFC ------------------------------------------------------------------------------------------------

def test_models_are_frozen_forbid_extra_fields_and_use_tuples():
    s = accepts(Step, step(skills=["a", "b"], depends_on=["x.y"]))
    assert s.skills == ("a", "b") and isinstance(s.depends_on, tuple)
    with pytest.raises(ValidationError):
        s.title = "changed"
    rejects(Step, step(surprise=1))
    assert issubclass(Step, Frozen) and Frozen.model_config["frozen"] and Frozen.model_config["extra"] == "forbid"


def test_json_values_keep_their_types_and_lists_become_tuples():
    args = accepts(CheckSpec, {"id": "a.b", "args": {"b": True, "i": 1, "f": 1.0, "n": None, "l": [1, [2, {"k": [3]}]]}}).args
    assert type(args["b"]) is bool and type(args["i"]) is int and type(args["f"]) is float and args["n"] is None
    assert args["l"] == (1, (2, {"k": (3,)}))


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), -float("inf"), 2**53, -(2**53), "\ud800", [1, [float("nan")]],
                                 {"k": 2**60}, {"k": ["\udfff"]}], ids=repr)
def test_json_refuses_non_finite_floats_big_integers_and_lone_surrogates(bad):
    rejects(CheckSpec, {"id": "a.b", "args": {"x": bad}})
    rejects(Preregistration, {"primary_metric": "m", "locked": {"x": bad}})


def test_json_accepts_the_ijson_boundary():
    assert accepts(CheckSpec, {"id": "a.b", "args": {"hi": 2**53 - 1, "lo": -(2**53 - 1)}}).args["hi"] == 2**53 - 1


def test_strings_are_nfc_normalised_at_construction_values_and_keys_at_every_depth():
    s = accepts(Step, step(title="e\u0301", args={"e\u0301": ["a\u030a", {"o\u0308": "u\u0308"}]}))
    assert s.title == "\u00e9"
    assert s.args == {"\u00e9": ("\u00e5", {"\u00f6": "\u00fc"})}
    assert accepts(Step, step(title="e\u0301")) == accepts(Step, step(title="\u00e9"))


def test_keys_equal_after_normalisation_are_refused():
    rejects(Step, step(args={"\u00e9": 1, "e\u0301": 2}))
    rejects(Step, step(args={"k": {"\u00e9": 1, "e\u0301": 2}}))


def test_a_model_instance_is_kept_as_it_is():
    budget = Budget(usd=0.1, tokens=1, wall_s=1)
    assert Step(id="a.b", title="t", kind="tool", budget=budget).budget is budget


# --- identifier patterns ----------------------------------------------------------------------------------------------

ULID = "01JCX8Z4M6Q9R2T5V7W0Y3A1BD"
PATTERNS = {
    "RUN_ID": ([f"run_{ULID}"], [f"run_{ULID[:-1]}", f"run_{ULID}E", f"run_{ULID.lower()}", f"run_{'L' + ULID[1:]}", ULID,
                                 f"run_{ULID}\n", f"run_{'I' + ULID[1:]}", f"run_{'O' + ULID[1:]}", f"run_{'U' + ULID[1:]}"]),
    "PROJECT_ID": (["checkout-redesign", "ab", "x1", "a" * 40], ["a", "-ab", "Ab", "a_b", "a" * 41, "ab\n", ""]),
    "STEP_ID": (["stats.ab_test.profile", "critic.plan", "free.3", "a.b", "a_1.2_3"],
                ["stats", "Stats.ab", ".a.b", "a..b", "a.b.", "a.B", "1a.b", "a.b-c", "a.b\n"]),
    "NAME": (["events", "a1_b", "a"], ["1a", "A", "a-b", "a.b", "", "_a", "a\n"]),
    "SHA256": (["0" * 64, "abcdef0123456789" * 4], ["A" * 64, "a" * 63, "a" * 65, "g" * 64, "a" * 64 + "\n"]),
    "IMAGE_DIGEST": (["sha256:" + "0" * 64], ["sha256:" + "0" * 63, "0" * 64, "sha1:" + "0" * 64, "sha256:" + "G" * 64]),
    "SCHEMA_ID": (["ab_result.v1", "tabular.v12"], ["ab_result", "ab_result.v", "ab_result.v1.2", "Ab.v1", "ab_result.V1"]),
    "CHECK_ID": (["stat.srm", "dq.rows_min", "schema.json"], ["srm", "stat.srm.x", "Stat.srm", "stat.", ".srm"]),
    "TOOL_NAME": (["sandbox.exec.py", "web.fetch", "report"], ["Web.fetch", "web..fetch", "1web", "web.", "web-fetch"]),
    "ALIAS": ([f"art://checkout-redesign/run_{ULID}/_run/events", f"art://ab/run_{ULID}/stats.ab_test.profile/profile"],
              [f"checkout-redesign/run_{ULID}/_run/events", f"art://checkout-redesign/run_{ULID}/run/events",
               f"art://checkout-redesign/run_{ULID}/_run/Events", f"art://checkout-redesign/run_{ULID}/_run/events/x",
               f"art://checkout-redesign/{ULID}/_run/events", f"art://x/run_{ULID}/_run/events"]),
    "SEMVER": (["1.2.0", "0.0.1", "10.20.30"], ["1.2", "01.2.0", "1.2.0-rc1", "v1.2.0", "1.2.0.4", "1.2.x"]),
    "GATE_ID": ([f"gate_{ULID}"], [f"gate_{ULID[:-1]}", f"run_{ULID}", f"gate_{ULID.lower()}"]),
}


@pytest.mark.parametrize("name", PATTERNS)
def test_identifier_patterns(name):
    pattern = getattr(ir, name)
    good, bad = PATTERNS[name]
    for text in good:
        assert re.fullmatch(pattern, text), (name, text)
    for text in bad:
        assert not re.fullmatch(pattern, text), (name, text)


ENFORCED = [   # model, valid input, field, an input that breaks the field's pattern
    (PlanRevision, BASE, "run_id", f"run_{ULID.lower()}"),
    (PlanRevision, BASE, "project", "Not Valid"),
    (Step, STEP, "id", "nodot"),
    (Step, STEP, "id", "a." + "b" * 127),
    (ArtifactContract, {"name": "x", "kind": "report.md"}, "name", "X"),
    (ArtifactContract, {"name": "x", "kind": "report.md"}, "schema_id", "ab_result"),
    (InputBinding, {"name": "x", "source": "run.events"}, "name", "1x"),
    (InputBinding, {"name": "x", "source": "run.events"}, "source", "events"),
    (CheckSpec, {"id": "a.b"}, "id", "ab"),
    (ToolGrant, {"name": "web.fetch", "level": "L2"}, "name", "Web.fetch"),
    (Origin, {"cookbook": "stats.ab_test", "version": "1.2.0", "step": "profile"}, "version", "1.2"),
    (Origin, {"cookbook": "stats.ab_test", "version": "1.2.0", "step": "profile"}, "cookbook", "ab_test"),
    (Origin, {"cookbook": "stats.ab_test", "version": "1.2.0", "step": "profile"}, "step", "Profile"),
    (RunInput, BASE["inputs"][0], "sha256", "xyz"),
    (RunInput, BASE["inputs"][0], "name", "Events"),
    (MethodChoice, BASE["choices"][0], "digest", "xyz"),
    (Pins, BASE["pins"], "engines_snapshot", "xyz"),
]


@pytest.mark.parametrize("model, valid, field, bad", ENFORCED, ids=lambda x: x if isinstance(x, str) and len(x) < 20 else None)
def test_models_enforce_their_identifier_patterns(model, valid, field, bad):
    accepts(model, valid)
    rejects(model, {**valid, field: bad})


def test_step_id_is_at_most_128_characters():
    assert accepts(Step, step(id="a." + "b" * 126))
    rejects(Step, step(id="a." + "b" * 127))


@pytest.mark.parametrize("source, ok", [
    ("run.events", True), ("stats.ab_test.profile.profile", True), ("free.3.out", True), ("run.foo.out", True),
    ("a.b", False), ("events", False), ("run.Events", False), ("run.", False), ("Stats.x.y", False), ("a.b.1x", False),
    ("a." + "b" * 127 + ".out", False),
])
def test_input_source_is_run_name_or_step_dot_name(source, ok):
    if ok:
        accepts(InputBinding, {"name": "x", "source": source})
    else:
        rejects(InputBinding, {"name": "x", "source": source})


def test_run_input_alias_must_be_a_run_alias():
    ok = BASE["inputs"][0]
    accepts(RunInput, ok)
    rejects(RunInput, {**ok, "alias": f"art://checkout-redesign/run_{ULID}/stats.ab_test.profile/events"})
    rejects(RunInput, {**ok, "alias": "events"})
    rejects(RunInput, {**ok, "kind": "unknown.kind"})


# --- literal vocabularies ---------------------------------------------------------------------------------------------

def test_literal_vocabularies_are_the_contracts():
    assert get_args(ir.SideEffect) == ("L0", "L1", "L2", "L3", "L4")
    assert get_args(ir.StepKind) == ("agent_task", "tool", "knowledge", "gate", "map", "reduce", "free")
    assert get_args(ir.AgentId) == ("intake", "planner", "researcher", "data_engineer", "analyst", "reporter", "critic")
    assert get_args(ir.OnFail) == ("retry", "degrade", "gate", "abort", "warn")
    assert get_args(ir.Tier) == ("T0", "T1", "T2", "T3")
    assert get_args(ir.DataPolicy) == ("cloud_ok", "redacted", "local_only")
    assert get_args(ir.ResourceClass) == ("interactive", "batch", "gpu", "argus")
    assert get_args(ir.Multiplicity) == ("none", "holm", "hochberg", "bonferroni", "benjamini_hochberg", "benjamini_yekutieli")
    assert get_args(ir.StopRule) == ("fixed_horizon", "sequential_msprt", "bayesian_expected_loss")
    assert get_args(ArtifactKind) == (
        "dataset.tabular", "table.parquet", "result.json", "spec.json", "profile.json", "method_choice.json", "report.md",
        "figure.png", "model.sklearn", "model.sklearn_pipeline", "notebook.ipynb", "evidence.json", "ddl.sql",
        "engines_snapshot.json", "file.blob", "report.html", "report.pdf", "table_preview.json")   # M7 section 32.8 adds the last
    assert get_args(ir.GateKind) == ("plan", "report", "phase", "approve_l2", "approve_l3", "confirm_l4", "review", "deviation",
                                     "method_choice", "argus_plan")
    assert get_args(ir.GateStatus) == ("open", "approved", "edited", "rejected", "expired", "cancelled")


def test_artifact_kind_is_closed():
    rejects(ArtifactContract, {"name": "x", "kind": "Table"})
    rejects(ArtifactContract, {"name": "x", "kind": "result"})


# --- small models -----------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("score, ok", [(0, True), (1, True), (0.7, True), (-0.1, False), (1.1, False), (float("nan"), False),
                                       (float("inf"), False)])
def test_critic_min_score_is_a_fraction(score, ok):
    (accepts if ok else rejects)(CriticSpec, {"rubric": "r.md", "min_score": score})
    assert accepts(CriticSpec, {"rubric": "r.md"}).min_score == 0.7


def test_budget_is_non_negative_and_finite():
    b = accepts(Budget, {"usd": 0, "tokens": 0, "wall_s": 0})
    assert (b.tool_calls, b.sandbox_cpu_s) == (30, 0)
    for field in ("usd", "tokens", "wall_s", "tool_calls", "sandbox_cpu_s"):
        rejects(Budget, {"usd": 1, "tokens": 1, "wall_s": 1, field: -1})
    rejects(Budget, {"usd": float("inf"), "tokens": 1, "wall_s": 1})
    rejects(Budget, {"usd": float("nan"), "tokens": 1, "wall_s": 1})
    rejects(Budget, {"usd": 1, "tokens": 1.5, "wall_s": 1})


def test_retry_policy_defaults_and_ranges():
    r = RetryPolicy()
    assert (r.max_attempts, r.on, r.fresh_context, r.larger_profile_on_oom) == (2, ("transient", "acceptance_failed"), True, True)
    rejects(RetryPolicy, {"max_attempts": 0})
    rejects(RetryPolicy, {"on": ["transient", "sometimes"]})
    assert accepts(RetryPolicy, {"on": ["oom", "timeout"]}).on == ("oom", "timeout")


@pytest.mark.parametrize("kind, default, ok", [
    ("confirm_l4", "reject", True), ("confirm_l4", "approve", False), ("approve_l2", "approve", True),
    ("approve_l3", "reject", True),
    ("review", "approve", True), ("phase", "approve", True), ("deviation", "reject", False), ("plan", "reject", False),
])
def test_gate_spec_kinds_and_the_confirm_l4_default(kind, default, ok):
    data = {"when": "before", "kind": kind, "prompt": "p", "default": default}
    (accepts if ok else rejects)(GateSpec, data)


def test_gate_spec_defaults_and_ranges():
    g = accepts(GateSpec, {"when": "after", "kind": "review", "prompt": "p"})
    assert (g.default, g.timeout_s) == ("reject", 86_400)
    rejects(GateSpec, {"when": "after", "kind": "review", "prompt": "p", "timeout_s": 0})
    rejects(GateSpec, {"when": "during", "kind": "review", "prompt": "p"})
    assert accepts(GateSpec, {"when": "before", "kind": "confirm_l4", "prompt": "p"}).default == "reject"


def test_tool_grant_level_and_args():
    assert accepts(ToolGrant, {"name": "web.fetch", "level": "L2", "args": {"allow_hosts": ["api.example.org"]}}).args == {
        "allow_hosts": ("api.example.org",)}
    rejects(ToolGrant, {"name": "web.fetch", "level": "L5"})


@pytest.mark.parametrize("data, ok", [
    ({"kind": "approve", "prompt": "p", "default": "approve"}, True),
    ({"kind": "approve", "prompt": "p", "default": "reject"}, True),
    ({"kind": "approve", "prompt": "p"}, False),
    ({"kind": "approve", "prompt": "p", "default": "maybe"}, False),
    ({"kind": "approve", "prompt": "p", "default": None}, False),
    ({"kind": "question", "prompt": "p", "fields": ["a", "b"], "default": {"a": 1, "b": None}}, True),
    ({"kind": "question", "prompt": "p", "fields": ["a", "b"], "default": {"a": 1}}, True),
    ({"kind": "question", "prompt": "p", "fields": ["a"], "default": {"c": 1}}, False),
    ({"kind": "question", "prompt": "p", "fields": ["a"], "default": None}, False),
    ({"kind": "question", "prompt": "p", "fields": ["a"], "default": "a"}, False),
    ({"kind": "question", "prompt": "p", "fields": ["Bad"], "default": {}}, False),
    ({"kind": "choose", "prompt": "p", "options": ["x", "y"], "default": "x"}, True),
    ({"kind": "choose", "prompt": "p", "options": ["x", "y"]}, True),
    ({"kind": "choose", "prompt": "p", "options": ["x", "y"], "default": "z"}, False),
    ({"kind": "choose", "prompt": "p", "options": ["x"], "default": "x"}, False),
    ({"kind": "choose", "prompt": "p", "options": [], "default": None}, False),
    ({"kind": "approve", "prompt": "p", "default": "reject", "timeout_s": 0}, False),
    ({"kind": "confirm", "prompt": "p", "default": "reject"}, False),
])
def test_owner_ask_validators(data, ok):
    (accepts if ok else rejects)(OwnerAsk, data)


def test_owner_ask_defaults():
    a = accepts(OwnerAsk, {"kind": "choose", "prompt": "p", "options": ["x", "y"]})
    assert (a.default, a.timeout_s, a.fields) == (None, 86_400, ())


@pytest.mark.parametrize("p50, p80, ok", [(0, 0, True), (30, 75, True), (30, 30, True), (30, 29.9, False), (-1, 5, False),
                                          (float("nan"), 5, False), (1, float("inf"), False)])
def test_eta_prior_orders_p50_below_p80(p50, p80, ok):
    (accepts if ok else rejects)(EtaPrior, {"p50_s": p50, "p80_s": p80})


# --- Step -------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("value, ok", [("replan", True), ("skip", True), ("ask_owner", True), ("abort", True),
                                       ("degrade:fixed_horizon_only", True), ("retry", False), ("degrade:", False),
                                       ("degrade:Bad", False), ("Replan", False), ("degrade", False), ("replan\n", False)])
def test_on_exhausted_values(value, ok):
    (accepts if ok else rejects)(Step, step(on_exhausted=value))


GATE_ASK = {"kind": "approve", "prompt": "p", "default": "reject"}


def test_a_gate_step_has_an_ask_and_other_steps_have_none():
    accepts(Step, step(kind="gate", ask=GATE_ASK))
    rejects(Step, step(kind="gate"))
    for kind in ("agent_task", "tool", "knowledge", "map", "reduce", "free"):
        rejects(Step, step(kind=kind, ask=GATE_ASK))


def test_step_defaults():
    s = accepts(Step, STEP)
    assert (s.agent, s.desk, s.when, s.tool, s.ask, s.critic, s.gate, s.origin, s.eta_prior) == (None,) * 9
    assert (s.skills, s.depends_on, s.inputs, s.outputs, s.tools, s.checks, s.args) == ((), (), (), (), (), (), {})
    assert (s.side_effect_max, s.on_exhausted, s.resource, s.confirmatory, s.requires_lock) == (
        "L1", "replan", "batch", False, False)
    assert s.retry == RetryPolicy() and (s.map_over, s.map_item) == (None, None)


@pytest.mark.parametrize("field, value, ok", [
    ("agent", "analyst", True), ("agent", "boss", False), ("desk", "analyst.statistics", True), ("desk", "statistics", False),
    ("desk", "Analyst.stats", False), ("tool", "profiler.profile", True), ("tool", "Profiler", False),
    ("map_over", "events", True), ("map_over", "Events", False), ("map_item", "item", True), ("map_item", "1", False),
    ("resource", "gpu", True), ("resource", "tpu", False), ("side_effect_max", "L4", True), ("side_effect_max", "L9", False),
    ("kind", "wizard", False),
])
def test_step_field_values(field, value, ok):
    (accepts if ok else rejects)(Step, step(**{field: value}))


def test_step_when_is_an_ast_not_text():
    cond = {"op": "==", "path": "steps.a.b.c", "value": True}
    assert accepts(Step, step(when=cond)).when.path == "steps.a.b.c"
    rejects(Step, step(when="steps.a.b.c == true"))
    rejects(Step, step(when={"op": "==", "path": "bad path", "value": 1}))


# --- pre-registration -------------------------------------------------------------------------------------------------

def test_hypothesis():
    h = accepts(Hypothesis, {"id": "H1", "claim": "c", "family": "f"})
    assert (h.sided, h.alpha) == ("two", None)
    for sided in ("two", "one_greater", "one_less"):
        accepts(Hypothesis, {"id": "H12", "claim": "c", "family": "f", "sided": sided})
    for bad in ({"id": "h1"}, {"id": "H"}, {"id": "H1a"}, {"sided": "greater"}, {"alpha": 0}, {"alpha": 1},
                {"alpha": float("nan")}):
        rejects(Hypothesis, {"id": "H1", "claim": "c", "family": "f", **bad})
    assert accepts(Hypothesis, {"id": "H1", "claim": "c", "family": "f", "alpha": 0.01}).alpha == 0.01


def test_preregistration_defaults_and_ranges():
    p = accepts(Preregistration, {"primary_metric": "m"})
    assert (p.hypotheses, p.alpha, p.multiplicity, p.stop_rule, p.cv_scheme, p.baselines, p.guardrails) == (
        (), 0.05, "holm", "fixed_horizon", None, (), ())
    assert (p.holdout_fingerprint, p.exploratory_allowed, p.outcome_blind_profile, p.locked) == (None, True, True, {})
    for alpha in (0, 1, -0.1, 1.5, float("nan"), float("inf")):
        rejects(Preregistration, {"primary_metric": "m", "alpha": alpha})
    for name in get_args(ir.Multiplicity):
        accepts(Preregistration, {"primary_metric": "m", "multiplicity": name})
    for name in ("bh", "by", "greater", "Holm"):
        rejects(Preregistration, {"primary_metric": "m", "multiplicity": name})
    for rule in get_args(ir.StopRule):
        accepts(Preregistration, {"primary_metric": "m", "stop_rule": rule})
    rejects(Preregistration, {"primary_metric": "m", "stop_rule": "forever"})


def test_preregistration_accepts_unresolved_step_references_until_the_lock_point():
    p = accepts(Preregistration, {
        "primary_metric": "m", "cv_scheme": "$steps.split.split_spec.scheme",
        "holdout_fingerprint": "$steps.split.split_spec.holdout_fingerprint",
        "hypotheses": [{"id": "H1", "claim": "c", "family": "$steps.select.method.test"}],
        "locked": {"horizon": "$steps.split.split_spec.horizon", "levels": [0.8, 0.95]}})
    assert p.locked["horizon"].startswith("$steps.")
    accepts(Preregistration, {"primary_metric": "m", "holdout_fingerprint": SHA})


@pytest.mark.parametrize("fingerprint", ["abc", "A" * 64, "a" * 63, "sha256:" + "a" * 64, "$params.x", "steps.split.x", ""])
def test_a_resolved_holdout_fingerprint_must_be_sha256(fingerprint):      # bare hex (section 2.3), not an IMAGE_DIGEST
    rejects(Preregistration, {"primary_metric": "m", "holdout_fingerprint": fingerprint})


# --- method choices, pins, inputs, policy -----------------------------------------------------------------------------

CHOICE = BASE["choices"][0]


def test_method_choice_record_fields_and_defaults():
    c = accepts(MethodChoice, CHOICE)
    assert c.chosen is None and c.tie is False and c.decided_by == "table"
    assert c.alternatives[0]["rule_id"] == "default"
    rejects(MethodChoice, {k: v for k, v in CHOICE.items() if k != "rule_or_rationale"})
    rejects(MethodChoice, {**CHOICE, "decided_by": "coin"})


@pytest.mark.parametrize("choice_id, ok", [("a.b:t", True), ("stats.ab_test.analyze:skills/x/y.csv", True), ("a.b", False),
                                           ("a:t", False), ("A.b:t", False), ("a.b:", False), (":t", False)])
def test_method_choice_id_is_step_id_colon_table(choice_id, ok):
    (accepts if ok else rejects)(MethodChoice, {**CHOICE, "choice_id": choice_id})


def test_chosen_is_none_when_the_table_decided():
    rejects(MethodChoice, {**CHOICE, "chosen": "fisher_exact"})
    tie = {**CHOICE, "tie": True, "options": ["fisher_exact", "two_proportion_z"]}
    for by in ("llm", "owner", "timeout_default"):
        assert accepts(MethodChoice, {**tie, "decided_by": by, "chosen": "fisher_exact"}).chosen == "fisher_exact"
    assert accepts(MethodChoice, {**tie, "decided_by": "owner"}).chosen is None


def test_pins_are_sorted_and_unique():
    pins = BASE["pins"]
    assert accepts(Pins, pins).skills[0][0] == "stats.power"
    ck = [["a.b", "1.0.0", SHA], ["c.d", "1.0.0", SHA]]
    accepts(Pins, {**pins, "cookbooks": ck})
    rejects(Pins, {**pins, "cookbooks": ck[::-1]})                                       # not sorted
    rejects(Pins, {**pins, "cookbooks": [ck[0], ["a.b", "2.0.0", SHA]]})                 # same id twice
    rejects(Pins, {**pins, "skills": [["stats.test_selection", SHA], ["stats.power", SHA]]})
    rejects(Pins, {**pins, "skills": [["stats.power", SHA], ["stats.power", "b" * 64]]})
    rejects(Pins, {**pins, "tables": [["b.csv", SHA], ["a.csv", SHA]]})
    rejects(Pins, {**pins, "images": [["x", "sha256:" + SHA], ["x", "sha256:" + "b" * 64]]})
    accepts(Pins, {**pins, "cookbooks": [], "skills": [], "tables": [], "images": []})


def test_pins_formats_and_seed_range():
    pins = BASE["pins"]
    rejects(Pins, {**pins, "cookbooks": [["a.b", "1.0", SHA]]})
    rejects(Pins, {**pins, "cookbooks": [["a.b", "1.0.0", "xyz"]]})
    rejects(Pins, {**pins, "cookbooks": [["ab", "1.0.0", SHA]]})
    rejects(Pins, {**pins, "skills": [["p", "xyz"]]})
    rejects(Pins, {**pins, "tables": [["t", "xyz"]]})
    rejects(Pins, {**pins, "images": [["x", SHA]]})
    for seed in (0, 2**53 - 1):
        accepts(Pins, {**pins, "seed_root": seed})
    for seed in (-1, 2**53):
        rejects(Pins, {**pins, "seed_root": seed})


def test_gate_policy():
    p = accepts(GatePolicy, {"auto_approve_max_usd": 0})
    assert (p.auto_approve_max_level, p.degrade_banner_after) == ("L1", 2)
    for level in ("L0", "L1", "L2"):
        accepts(GatePolicy, {"auto_approve_max_usd": 1, "auto_approve_max_level": level})
    for bad in ({"auto_approve_max_level": "L3"}, {"auto_approve_max_level": "L4"}, {"auto_approve_max_usd": -1},
                {"auto_approve_max_usd": float("inf")}, {"degrade_banner_after": -1}):
        rejects(GatePolicy, {"auto_approve_max_usd": 1, **bad})


# --- PlanRevision -----------------------------------------------------------------------------------------------------

def test_the_fixture_plan_is_valid_and_complete():
    plan = accepts(PlanRevision, BASE)
    assert plan.schema_v == 1 and [s.id for s in plan.steps] == [s["id"] for s in BASE["steps"]]
    assert plan.preregistration.hypotheses[0].id == "H1" and plan.steps[2].when.op == "=="


@pytest.mark.parametrize("revision, parent, ok", [(1, None, True), (2, None, True), (2, 1, True), (5, 4, True), (5, 1, True),
                                                  (1, 1, False), (2, 2, False), (2, 3, False), (2, 0, False), (0, None, False),
                                                  (-1, None, False), (1, 0, False)])
def test_revision_and_parent(revision, parent, ok):
    data = {**BASE, "revision": revision, "parent_revision": parent}
    (accepts if ok else rejects)(PlanRevision, data)


def test_parent_revision_is_required_even_if_none():
    rejects(PlanRevision, {k: v for k, v in BASE.items() if k != "parent_revision"})
    rejects(PlanRevision, {k: v for k, v in BASE.items() if k != "preregistration"})


def test_schema_v_is_one():
    assert accepts(PlanRevision, {k: v for k, v in BASE.items() if k != "schema_v"}).schema_v == 1
    rejects(PlanRevision, {**BASE, "schema_v": 2})


def test_inputs_are_sorted_by_name_and_unique():
    a = {**BASE["inputs"][0], "name": "alpha"}
    b = {**BASE["inputs"][0], "name": "beta"}
    accepts(PlanRevision, {**BASE, "inputs": [a, b]})
    rejects(PlanRevision, {**BASE, "inputs": [b, a]})
    rejects(PlanRevision, {**BASE, "inputs": [a, a]})


def test_choices_are_sorted_by_choice_id_and_unique():
    c1 = {**CHOICE, "choice_id": "stats.ab_test.analyze:a.csv"}
    c2 = {**CHOICE, "choice_id": "stats.ab_test.analyze:b.csv"}
    accepts(PlanRevision, {**BASE, "choices": [c1, c2]})
    rejects(PlanRevision, {**BASE, "choices": [c2, c1]})
    rejects(PlanRevision, {**BASE, "choices": [c1, c1]})


def test_plan_level_rules_are_not_model_validators():
    # acyclic, unique step ids, bound inputs, ... are the validator codes V001-V016 of M3
    s = BASE["steps"][0]
    plan = accepts(PlanRevision, {**BASE, "steps": [s, s]})
    assert len(plan.steps) == 2
    accepts(PlanRevision, apply_patch(BASE, [{"op": "add", "path": "/steps/0/depends_on", "value": ["stats.ab_test.nope"]}]))
    assert accepts(PlanRevision, {**BASE, "steps": []}).steps == ()


def test_plan_revision_fields_and_their_ranges():
    for patch in ({"tier": "T9"}, {"data_policy": "public"}, {"params": []}, {"budgets": {"usd": -1, "tokens": 1, "wall_s": 1}}):
        rejects(PlanRevision, {**BASE, **patch})


# --- section 2.8: Capacity, GateDecision, GateState -------------------------------------------------------------------

def test_capacity():
    assert DEFAULT_CAPACITY.per_class == {"interactive": 1, "batch": 3, "gpu": 1, "argus": 1}
    assert DEFAULT_CAPACITY.max_parallel_steps == 3
    four = {"interactive": 0, "batch": 2, "gpu": 0, "argus": 0}
    assert accepts(Capacity, {"per_class": four}).max_parallel_steps == 3
    for missing in four:
        rejects(Capacity, {"per_class": {k: v for k, v in four.items() if k != missing}})
    rejects(Capacity, {"per_class": {**four, "tpu": 1}})
    rejects(Capacity, {"per_class": {**four, "gpu": -1}})
    rejects(Capacity, {"per_class": four, "max_parallel_steps": 0})
    accepts(Capacity, {"per_class": four, "max_parallel_steps": 1})


GID = f"gate_{ULID}"


def decision(action="approve", by="owner:42", **kw):
    d = {"gate_id": GID, "action": action, "decided_by": by, "payload_sha256": SHA}
    if action == "edit":
        d["changes"] = {"budget": {"usd": 0.2}}
    if action == "choose":
        d["option"] = "fisher_exact"
    d.update(kw)
    return d


@pytest.mark.parametrize("data, ok", [
    (decision("approve"), True), (decision("reject", feedback="no"), True), (decision("edit"), True), (decision("choose"), True),
    (decision("edit", changes=None), False), (decision("approve", changes={"a": 1}), False), (decision("edit", changes={}), True),
    (decision("choose", option=None), False), (decision("approve", option="x"), False), (decision("reject", option="x"), False),
    (decision("approve", by="auto:policy.v1_x-2"), True), (decision("approve", by="timeout"), True),
    (decision("approve", by="owner:"), False), (decision("approve", by="owner:x"), False),
    (decision("approve", by="auto:"), False),
    (decision("approve", by="someone"), False), (decision("approve", by="auto:Policy"), False),
    (decision("approve", gate_id="gate_x"), False), (decision("approve", payload_sha256="xyz"), False),
    (decision("veto"), False),
])
def test_gate_decision(data, ok):
    (accepts if ok else rejects)(GateDecision, data)


AWARE = datetime(2026, 11, 3, 12, 0, tzinfo=UTC)


def gate_state(kind="plan", status="approved", dec=None, **kw):
    data = {"gate_id": GID, "kind": kind, "step_id": None, "status": status, "deadline_at": AWARE}
    if dec is not None:
        data["decision"] = dec
    data.update(kw)
    return data


@pytest.mark.parametrize("data, ok", [
    (gate_state(status="open"), True),
    (gate_state(status="open", dec=decision()), False),
    (gate_state(status="cancelled"), True),
    (gate_state(status="cancelled", dec=decision()), False),
    (gate_state(status="approved", dec=decision("approve")), True),
    (gate_state(status="approved", dec=decision("choose")), True),
    (gate_state(status="approved"), False),
    (gate_state(status="approved", dec=decision("reject")), False),
    (gate_state(status="approved", dec=decision("edit")), False),
    (gate_state(status="edited", dec=decision("edit")), True),
    (gate_state(status="edited", dec=decision("approve")), False),
    (gate_state(status="rejected", dec=decision("reject")), True),
    (gate_state(status="rejected", dec=decision("approve")), False),
    (gate_state(status="expired", dec=decision("reject", by="timeout")), True),
    (gate_state(status="expired", dec=decision("approve", by="timeout")), True),
    (gate_state(status="expired", dec=decision("choose", by="timeout")), True),
    (gate_state(status="expired", dec=decision("edit", by="timeout")), False),
    (gate_state(status="expired", dec=decision("reject", by="owner:1")), False),
    (gate_state(status="expired"), False),
    (gate_state(status="approved", dec=decision("approve", by="timeout")), False),
    (gate_state(status="rejected", dec=decision("reject", by="timeout")), False),
    (gate_state(kind="confirm_l4", status="approved", dec=decision("approve", by="owner:7")), True),
    (gate_state(kind="confirm_l4", status="approved", dec=decision("approve", by="auto:policy")), False),
    (gate_state(kind="confirm_l4", status="expired", dec=decision("reject", by="timeout")), True),
    (gate_state(kind="confirm_l4", status="expired", dec=decision("approve", by="timeout")), False),
    (gate_state(kind="confirm_l4", status="expired", dec=decision("choose", by="timeout")), False),
    (gate_state(kind="confirm_l4", status="edited", dec=decision("edit", by="owner:7")), False),
    (gate_state(kind="confirm_l4", status="rejected", dec=decision("reject", by="auto:policy")), True),
    (gate_state(kind="approve_l3", status="approved", dec=decision("approve", by="auto:policy")), True),
    (gate_state(kind="method_choice", step_id="a.b", status="approved", dec=decision("choose")), True),
    (gate_state(kind="quarterly"), False),
    (gate_state(status="paused"), False),
    (gate_state(deadline_at=None, status="open"), True),
    (gate_state(deadline_at=datetime(2026, 11, 3, 12, 0), status="open"), False),
    (gate_state(deadline_at="2026-11-03T12:00:00", status="open"), False),
    (gate_state(deadline_at="2026-11-03T12:00:00Z", status="open"), True),
    (gate_state(gate_id="gate_x", status="open"), False),
    (gate_state(step_id="Bad", kind="approve_l2", status="open"), False),
])
def test_gate_state_consistency(data, ok):
    (accepts if ok else rejects)(GateState, data)


def test_gate_state_keeps_aware_datetimes_and_nested_decisions():
    s = accepts(GateState, gate_state(status="approved", dec=decision("choose"), deadline_at=AWARE + timedelta(hours=1)))
    assert s.deadline_at.utcoffset() == timedelta(0) and s.decision.option == "fisher_exact"


# --- section 2.8: OutputClaim, Claim, Credibility, Conflict -----------------------------------------------------------

@pytest.mark.parametrize("ref, ok", [
    (f"art://checkout-redesign/run_{ULID}/stats.ab_test.analyze/analysis", True),
    (f"art://checkout-redesign/run_{ULID}/_run/events", True),
    (f"art://checkout-redesign/sha256/{SHA}", True),
    ("art://checkout-redesign/sha256/xyz", False), ("art://checkout-redesign", False), ("/tmp/x.json", False),
    ("analysis", False), (f"art://x/sha256/{SHA}", False),
])
def test_output_claim_ref(ref, ok):
    (accepts if ok else rejects)(OutputClaim, {"name": "analysis", "ref": ref})


def test_output_claim_note_and_name():
    ref = f"art://checkout-redesign/sha256/{SHA}"
    assert accepts(OutputClaim, {"name": "analysis", "ref": ref}).note == ""
    accepts(OutputClaim, {"name": "analysis", "ref": ref, "note": "x" * 140})
    rejects(OutputClaim, {"name": "analysis", "ref": ref, "note": "x" * 141})
    rejects(OutputClaim, {"name": "Analysis", "ref": ref})


@pytest.mark.parametrize("data, ok", [
    ({"kind": "number", "value": 0.42}, True), ({"kind": "number", "value": 3}, True), ({"kind": "number"}, False),
    ({"kind": "number", "value": float("nan")}, False), ({"kind": "number", "value": float("inf")}, False),
    ({"kind": "fact"}, True), ({"kind": "method"}, True), ({"kind": "interpretation"}, True),
    ({"kind": "fact", "value": 1.0}, False), ({"kind": "opinion"}, False),
    ({"kind": "fact", "sources": [f"art://checkout-redesign/run_{ULID}/stats.ab_test.analyze/analysis#/lift/ci"]}, True),
    ({"kind": "fact", "sources": [f"art://checkout-redesign/sha256/{SHA}"]}, True),
    ({"kind": "fact", "sources": [f"evidence:{SHA}:item_3"]}, True),
    ({"kind": "fact", "sources": ["http://example.org"]}, False), ({"kind": "fact", "sources": ["evidence:xyz:item_3"]}, False),
    ({"kind": "fact", "sources": ["art://"]}, False),
    ({"kind": "fact", "id": "Bad"}, False),
])
def test_claim(data, ok):
    (accepts if ok else rejects)(Claim, {"id": "c1", "text": "t", **data})


@pytest.mark.parametrize("data, ok", [
    ({"base": 0.8, "freshness": 0.5, "score": 0.4}, True),
    ({"base": 0.8, "freshness": 0.5, "score": 0.5}, False),
    ({"base": 0.8, "corroboration": 1.0, "verdict": 0.5, "score": 0.4}, True),
    ({"base": 0.8, "score": 0.8}, True),
    ({"base": 2.0, "score": 1.0}, True),                                    # the product is capped at 1
    ({"base": 2.0, "score": 2.0}, False),
    ({"base": 0.8, "cap": 0.5, "score": 0.5}, True),                        # an unjudged ARGUS finding (D15)
    ({"base": 0.3, "cap": 0.5, "score": 0.3}, True),
    ({"base": 0.8, "cap": 0.5, "score": 0.8}, False),
    ({"base": 0.8, "score": 0.8 + 5e-10}, True),
    ({"base": 0.8, "score": 0.8 + 2e-9}, False),
    ({"base": -0.1, "score": 0.0}, False), ({"base": 0.5, "freshness": -1, "score": 0.0}, False),
    ({"base": 0.5, "corroboration": -1, "score": 0.0}, False), ({"base": 0.5, "verdict": -1, "score": 0.0}, False),
    ({"base": 0.5, "cap": 1.1, "score": 0.5}, False), ({"base": 0.5, "cap": -0.1, "score": 0.5}, False),
    ({"base": 0.0, "score": 0.0}, True), ({"base": float("nan"), "score": 0.0}, False),
])
def test_credibility_score_is_base_times_factors_capped(data, ok):
    (accepts if ok else rejects)(Credibility, data)


def test_credibility_defaults():
    c = accepts(Credibility, {"base": 0.6, "score": 0.6})
    assert (c.freshness, c.corroboration, c.verdict, c.cap) == (1.0, 1.0, 1.0, None)


# --- no set, no lone surrogate: what is stored must be what is hashed -------------------------------------------------------

def test_a_set_where_a_tuple_is_expected_is_refused_not_turned_into_a_tuple_in_hash_order():
    """The order of a set of strings follows PYTHONHASHSEED; pydantic would store it as a tuple in that order, and the plan
    digest and the step keys would change from one process to the next for one logical input."""
    with pytest.raises(ValidationError, match="set"):
        Step(id="a.b", title="t", kind="tool", skills={"a", "b"}, budget={"usd": 0.1, "tokens": 100, "wall_s": 10})
    with pytest.raises(ValidationError, match="set"):
        CheckSpec(id="a.b", args={"x": {"a"}})
    assert accepts(Step, step(skills=["a", "b"])).skills == ("a", "b")                   # the same content as a list is fine


SET_INPUTS = {
    "Step.skills": (Step, step(skills={"a", "b"})),
    "Step.depends_on (frozenset)": (Step, step(depends_on=frozenset({"x.a", "x.b"}))),
    "Step.args": (Step, step(args={"cols": {"region", "device"}})),
    "Step.args, deep": (Step, step(args={"a": [{"b": ({"c"},)}]})),
    "CheckSpec.args": (CheckSpec, {"id": "a.b", "args": {"x": {"a"}}}),
    "ToolGrant.args": (ToolGrant, {"name": "web.fetch", "level": "L2", "args": {"allow_hosts": frozenset({"a.org"})}}),
    "OwnerAsk.options": (OwnerAsk, {"kind": "choose", "prompt": "p", "options": {"x", "y"}}),
    "RetryPolicy.on": (RetryPolicy, {"on": {"oom", "timeout"}}),
    "Preregistration.baselines": (Preregistration, {"primary_metric": "m", "baselines": {"x", "y"}}),
    "Preregistration.locked": (Preregistration, {"primary_metric": "m", "locked": {"levels": {0.8, 0.95}}}),
    "MethodChoice.options": (MethodChoice, {**CHOICE, "options": {"fisher_exact", "two_proportion_z"}}),
    "PlanRevision.success_criteria": (PlanRevision, {**BASE, "success_criteria": {"a", "b"}}),
    "PlanRevision.params": (PlanRevision, {**BASE, "params": {**BASE["params"], "cols": {"a", "b"}}}),
    "PlanRevision.steps[1].skills": (
        PlanRevision, apply_patch(BASE, [{"op": "replace", "path": "/steps/1/skills", "value": {"a", "b"}}])),
    "GateDecision.changes": (GateDecision, decision("edit", changes={"x": {"a"}})),
    "Step.skills, an empty set": (Step, step(skills=set())),
}


@pytest.mark.parametrize("name", SET_INPUTS)
def test_every_field_refuses_a_set_or_frozenset(name):
    model, data = SET_INPUTS[name]
    with pytest.raises(ValidationError, match="set"):
        model.model_validate(data)


def test_a_yaml_set_from_a_cookbook_is_refused():
    cols = yaml.safe_load("cols: !!set {region, device, channel}")["cols"]
    assert isinstance(cols, set)
    with pytest.raises(ValidationError, match="set"):
        CheckSpec(id="a.b", args={"cols": cols})


SURROGATE_INPUTS = {
    "CheckSpec.args key (the review's case)": (CheckSpec, {"id": "a.b", "args": {"\ud800": 1}}),
    "CheckSpec.args nested key": (CheckSpec, {"id": "a.b", "args": {"x": {"k\udc80": [1]}}}),
    "CheckSpec.args key in a list": (CheckSpec, {"id": "a.b", "args": {"x": [{"\udfff": 1}]}}),
    "Step.args key": (Step, step(args={"\udbff": 1})),
    "Step.title": (Step, step(title="\ud800")),
    "Step.skills item": (Step, step(skills=["ok", "\udfff"])),
    "ToolGrant.args key": (ToolGrant, {"name": "web.fetch", "level": "L2", "args": {"\ud800": 1}}),
    "Preregistration.locked key": (Preregistration, {"primary_metric": "m", "locked": {"\ud800": 1}}),
    "Preregistration.primary_metric": (Preregistration, {"primary_metric": "\ud800"}),
    "MethodChoice.selected key": (MethodChoice, {**CHOICE, "selected": {"\ud800": "x"}}),
    "MethodChoice.alternatives key": (MethodChoice, {**CHOICE, "alternatives": [{"k\udc80": "x"}]}),
    "MethodChoice.inputs key": (MethodChoice, {**CHOICE, "inputs": {"\ud800": 1}}),
    "PlanRevision.params key": (PlanRevision, {**BASE, "params": {**BASE["params"], "\udc80": 1}}),
    "PlanRevision.goal": (PlanRevision, {**BASE, "goal": "\ud800"}),
    "GateDecision.changes key": (GateDecision, decision("edit", changes={"\ud800": 1})),
}


@pytest.mark.parametrize("name", SURROGATE_INPUTS)
def test_every_field_refuses_a_lone_surrogate_in_a_key_or_a_value(name):
    """A key is not checked by the Json validator, and pydantic dumps a lone surrogate in a key as U+FFFD before the digest
    sees it: the plan would hash a different string than the one it stores."""
    model, data = SURROGATE_INPUTS[name]
    with pytest.raises(ValidationError, match="surrogate"):
        model.model_validate(data)


def test_the_review_case_is_refused_in_the_form_the_review_gives_it():
    rejects(CheckSpec, {"id": "a.b", "args": {"\ud800": 1}})


def test_supplementary_plane_characters_are_kept_in_keys_and_values():
    args = accepts(CheckSpec, {"id": "a.b", "args": {"k\U0001f600": "\U0001f601", "é": ["\U0001f602"]}}).args
    assert args == {"k\U0001f600": "\U0001f601", "é": ("\U0001f602",)}


def conflict(**kw):
    return {"id": "k1", "items": ["e1", "e2"], "rule": "data", "status": "open", **kw}


@pytest.mark.parametrize("data, ok", [
    (conflict(), True), (conflict(items=["e1"]), False), (conflict(items=[]), False), (conflict(items=["e1", "e1"]), False),
    (conflict(items=["e1", "e2", "e3"]), True),
    (conflict(rule="method", default="e1"), True), (conflict(rule="method", default="e9"), False),
    (conflict(rule="vibes"), False), (conflict(status="closed"), False),
    (conflict(status="resolved", winner="e1", resolution="the dated source prevails (D9 time_sensitive)"), True),
    (conflict(status="resolved", winner="e9", resolution="x"), False),
    (conflict(status="resolved", resolution="x"), False),
    (conflict(status="resolved", winner="e1"), False),
    (conflict(status="resolved", winner="e1", resolution=""), False),
    (conflict(note="n"), True),
])
def test_conflict(data, ok):
    (accepts if ok else rejects)(Conflict, data)
