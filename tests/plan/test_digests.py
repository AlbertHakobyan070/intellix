"""Plan digest, payload, exclusions and keys against contracts/golden/digests.v1.json (docs/contracts/M1.md 2.4, 2.5).

The fixture's payloads, canonical texts, digests and keys were derived from the contract's rules and an independent
RFC 8785 implementation, not from ds_agents; a failure here is a bug in the code or a contract question, never a
reason to edit the fixture."""
from __future__ import annotations

import hashlib
import json

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import ValidationError

from ds_agents.plan.canonical import (
    DIGEST_FIELDS,
    STEP_KEY_EXCLUDE,
    call_key,
    digest,
    jcs,
    plan_digest,
    plan_payload,
    step_key,
    step_seed,
    substrate_ref,
)
from ds_agents.plan.ir import PlanRevision, Step

from .golden import apply_patch, load, reverse_members, yaml_like

G = load("digests.v1.json")
BASE = G["plan"]


def build(plan_json: dict) -> PlanRevision:
    return PlanRevision.model_validate(plan_json)


def variant(case: dict) -> PlanRevision:
    """The plan of a permutation or change case: a text transform of the base plan, or the base plan patched."""
    transform = case.get("transform")
    if transform == "reverse_members":
        return build(reverse_members(BASE))
    if transform == "yaml_like_whitespace":
        return PlanRevision.model_validate_json(yaml_like(BASE))
    return build(apply_patch(BASE, case.get("patch", [])))


# --- the plan digest ---------------------------------------------------------------------------------------------------

def test_the_fixture_is_self_consistent():
    assert hashlib.sha256(G["jcs"].encode("utf-8")).hexdigest() == G["digest"]
    assert jcs(G["payload"]).decode("utf-8") == G["jcs"]
    assert digest(G["payload"]) == G["digest"]


def test_payload_is_the_hand_written_one():
    plan = build(BASE)
    assert plan_payload(plan) == G["payload"]


def test_digest_is_the_expected_one():
    plan = build(BASE)
    assert jcs(plan_payload(plan)).decode("utf-8") == G["jcs"]
    assert plan_digest(plan) == G["digest"]


def test_payload_excludes_what_must_not_reach_the_digest():
    payload = plan_payload(build(BASE))
    assert set(payload) <= DIGEST_FIELDS
    assert DIGEST_FIELDS == {"schema_v", "tier", "data_policy", "pins", "params", "inputs", "budgets", "policy",
                             "preregistration", "choices", "steps", "selection"}      # selection: M7 §32.6
    text = json.dumps(payload)
    for excluded in (BASE["run_id"], BASE["project"], BASE["reason"], BASE["goal"], BASE["success_criteria"][0],
                     BASE["inputs"][0]["alias"], "parent_revision", '"revision"', "run_id", '"alias"'):
        assert excluded not in text
    assert all("alias" not in item for item in payload["inputs"])


def test_schema_v_is_always_in_the_payload_although_it_equals_its_default():
    plan = build(BASE)
    assert plan.schema_v == 1 and plan_payload(plan)["schema_v"] == 1


def test_preregistration_has_no_default_so_none_stays_in_the_payload():
    case = next(c for c in G["changes"] if c["name"] == "no_preregistration")
    payload = plan_payload(variant(case))
    assert "preregistration" in payload and payload["preregistration"] is None
    assert '"preregistration":null' in case["jcs"]


def test_empty_choices_are_the_default_and_leave_the_payload():
    case = next(c for c in G["changes"] if c["name"] == "choices_removed")
    assert "choices" not in plan_payload(variant(case))
    assert '"choices"' not in case["jcs"]


@pytest.mark.parametrize("case", G["permutations"], ids=lambda c: c["name"])
def test_permutations_keep_the_digest(case):
    assert case["digest"] == G["digest"]
    assert plan_digest(variant(case)) == G["digest"]


@pytest.mark.parametrize("case", G["changes"], ids=lambda c: c["name"])
def test_changes_change_the_digest_to_the_expected_one(case):
    plan = variant(case)
    assert case["digest"] != G["digest"]
    assert plan_digest(plan) == case["digest"]
    if "jcs" in case:
        assert jcs(plan_payload(plan)).decode("utf-8") == case["jcs"]


def test_floats_are_not_rounded_in_the_digest_and_follow_ecmascript_notation():
    tiny = {c["name"]: c for c in G["changes"]}
    assert '"alpha":1e-7' in tiny["tiny_alpha_1e-7"]["jcs"] and '"alpha":2e-7' in tiny["tiny_alpha_2e-7"]["jcs"]
    assert tiny["tiny_alpha_1e-7"]["digest"] != tiny["tiny_alpha_2e-7"]["digest"]


def test_the_digest_follows_the_content_not_the_python_object():
    a, b = build(BASE), build(reverse_members(BASE))
    assert a == b and plan_digest(a) == plan_digest(b)
    c = build(BASE)
    assert c is not a and plan_digest(c) == plan_digest(a)


# --- what is stored is what is hashed ------------------------------------------------------------------------------------

def _with_params_key(key: str) -> dict:
    return {**BASE, "params": {**BASE["params"], key: 1}}


def _with_first_step_arg_key(key: str) -> dict:
    steps = [dict(s) for s in BASE["steps"]]
    steps[0] = {**steps[0], "args": {key: 1}}
    return {**BASE, "steps": steps}


@pytest.mark.parametrize("one, other", [("\udc80", "\udfff"), ("\ud800", "\udbff"), ("k\ud83d", "k\ud83e")])
@pytest.mark.parametrize("variant_of_plan", [_with_params_key, _with_first_step_arg_key], ids=["params", "step_args"])
def test_plans_that_differ_only_in_a_lone_surrogate_key_are_refused_not_hashed_alike(variant_of_plan, one, other):
    """pydantic dumps a lone surrogate in a dict key as U+FFFD before jcs sees it. Before the IR refused such keys, these plans
    were unequal and yet had one plan digest and one step key, and a JSON round trip changed the plan but not its digest."""
    for key in (one, other):
        with pytest.raises(ValidationError, match="surrogate"):
            build(variant_of_plan(key))


def test_a_json_round_trip_keeps_the_plan_and_so_its_digest():
    plan = build(_with_params_key("k\U0001f600"))
    again = PlanRevision.model_validate_json(plan.model_dump_json())
    assert again == plan and plan_digest(again) == plan_digest(plan)
    assert plan_digest(plan) != G["digest"]


def test_a_set_cannot_reach_a_digest_so_the_digest_cannot_depend_on_the_hash_seed():
    steps = [dict(s) for s in BASE["steps"]]
    steps[1] = {**steps[1], "skills": {"stats.power", "stats.test_selection"}}
    with pytest.raises(ValidationError, match="set"):
        build({**BASE, "steps": steps})
    steps[1] = {**steps[1], "skills": ["stats.power", "stats.test_selection"]}                 # the list keeps its order
    plan = build({**BASE, "steps": steps})
    assert plan.steps[1].skills == ("stats.power", "stats.test_selection")
    assert plan_digest(plan) == plan_digest(build({**BASE, "steps": steps})) != G["digest"]


# --- exclude_defaults stability ------------------------------------------------------------------------------------------

class _FutureStep(Step):
    """A step as a later milestone might extend it: a new field with a default (ADR-0008's resource fields)."""

    future_hint: str = "none"


class _FuturePlan(PlanRevision):
    steps: tuple[_FutureStep, ...]


def test_a_field_added_later_with_its_default_does_not_change_existing_digests():
    old = build(BASE)
    new = _FuturePlan.model_validate(BASE)
    assert new.steps[0].future_hint == "none"
    assert plan_digest(new) == plan_digest(old) == G["digest"]
    assert [step_key(plan=new, step_id=s.id, inputs={"events": "0" * 64}, image=None) for s in new.steps] == [
        step_key(plan=old, step_id=s.id, inputs={"events": "0" * 64}, image=None) for s in old.steps]


def test_a_field_added_later_changes_the_digest_once_a_plan_uses_it():
    old = build(BASE)
    used = _FuturePlan.model_validate(apply_patch(BASE, [{"op": "add", "path": "/steps/0/future_hint", "value": "gpu"}]))
    assert plan_digest(used) != plan_digest(old)
    assert '"future_hint":"gpu"' in jcs(plan_payload(used)).decode()


# --- step_seed -----------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("case", G["step_seed"], ids=lambda c: f"{c['seed_root']}:{c['step_id']}")
def test_step_seed_vectors(case):
    assert step_seed(case["seed_root"], case["step_id"]) == case["seed"]


@settings(deadline=None)
@given(st.integers(min_value=0, max_value=2**53 - 1),
       st.from_regex(r"[a-z][a-z0-9_]{0,10}(\.[a-z0-9_]{1,10}){1,3}", fullmatch=True))
def test_step_seed_fits_scikit_learn_random_state(seed_root, step_id):
    seed = step_seed(seed_root, step_id)
    assert 0 <= seed <= 2**32 - 1 and isinstance(seed, int)
    assert step_seed(seed_root, step_id) == seed


# --- step_key --------------------------------------------------------------------------------------------------------------

STEP_INPUTS = {c["step_id"]: (c["inputs"], c["image"]) for c in G["step_key"]}
BASE_KEYS = {c["step_id"]: c["key"] for c in G["step_key"]}


@pytest.mark.parametrize("case", G["step_key"], ids=lambda c: c["step_id"])
def test_step_key_vectors(case):
    assert jcs(case["payload"]).decode("utf-8") == case["jcs"] and digest(case["payload"]) == case["key"]
    plan = build(BASE)
    assert step_key(plan=plan, step_id=case["step_id"], inputs=case["inputs"], image=case["image"]) == case["key"]


@pytest.mark.parametrize("case", G["step_key_variants"], ids=lambda c: c["name"])
def test_step_key_follows_what_the_outputs_depend_on(case):
    plan = build(apply_patch(BASE, case["patch"]))
    keys = {sid: step_key(plan=plan, step_id=sid, inputs=ins, image=img) for sid, (ins, img) in STEP_INPUTS.items()}
    assert keys == case["keys"]
    assert sorted(sid for sid, k in keys.items() if k != BASE_KEYS[sid]) == sorted(case["changed"])


def test_the_carry_over_case_a_revision_touching_one_step_leaves_the_others_keys_alone():
    case = next(c for c in G["step_key_variants"] if c["name"] == "another_steps_budget_changes")
    assert case["changed"] == ["stats.ab_test.analyze"]


@pytest.mark.parametrize("case", G["step_key_arguments"], ids=lambda c: c["name"])
def test_step_key_follows_its_inputs_and_image(case):
    key = step_key(plan=build(BASE), step_id=case["step_id"], inputs=case["inputs"], image=case["image"])
    assert key == case["key"] and (key == BASE_KEYS[case["step_id"]]) is case["same_as_base"]


def test_step_key_refuses_an_unknown_step():
    with pytest.raises(ValueError, match="stats.ab_test.nope"):
        step_key(plan=build(BASE), step_id="stats.ab_test.nope", inputs={}, image=None)


def test_step_key_exclude_names_presentation_and_scheduling_only():
    assert STEP_KEY_EXCLUDE == {"title", "eta_prior", "resource"}


def test_step_key_takes_only_the_choices_whose_id_starts_with_the_step_id_and_a_colon():
    choice = BASE["choices"][0]
    sibling = {**choice, "choice_id": "stats.ab_test.analyze_more:" + choice["choice_id"].split(":", 1)[1]}
    other = {**choice, "choice_id": "stats.ab_test.analyze:other_table.csv"}
    ins, img = STEP_INPUTS["stats.ab_test.analyze"]
    plan_sibling = build({**BASE, "choices": [choice, sibling]})                   # sorted by choice id: ":" < "_"
    plan_other = build({**BASE, "choices": [other, choice]})                       # sorted by choice id: "o" < "s"
    assert step_key(plan=plan_sibling, step_id="stats.ab_test.analyze", inputs=ins, image=img) \
        == BASE_KEYS["stats.ab_test.analyze"]
    assert step_key(plan=plan_other, step_id="stats.ab_test.analyze", inputs=ins, image=img) != BASE_KEYS["stats.ab_test.analyze"]


def test_step_key_ignores_the_preregistration_unless_the_step_is_confirmatory():
    plan = build(apply_patch(BASE, [{"op": "replace", "path": "/preregistration", "value": None}]))
    assert step_key(plan=plan, step_id="stats.ab_test.profile", inputs=STEP_INPUTS["stats.ab_test.profile"][0], image=None) \
        == BASE_KEYS["stats.ab_test.profile"]
    ins, img = STEP_INPUTS["stats.ab_test.analyze"]
    assert step_key(plan=plan, step_id="stats.ab_test.analyze", inputs=ins, image=img) != BASE_KEYS["stats.ab_test.analyze"]


# --- call_key and substrate_ref ---------------------------------------------------------------------------------------------

RUN = G["call_key"][0]["run_id"]
OTHER_RUN = G["call_key"][-1]["run_id"]
STEP = "a" * 64


def ck(*, run_id: str = RUN, step_key: str = STEP, attempt: int = 1, call_seq: int = 1) -> str:
    return call_key(run_id=run_id, step_key=step_key, attempt=attempt, call_seq=call_seq)


def case_id(c: dict) -> str:
    return f"{c['run_id'][-6:]}:{c['step_key'][:6]}:{c['attempt']}:{c['call_seq']}"


@pytest.mark.parametrize("case", G["call_key"], ids=case_id)
def test_call_key_vectors(case):
    assert ck(**{k: case[k] for k in ("run_id", "step_key", "attempt", "call_seq")}) == case["call_key"]


def test_call_key_is_sha256_of_the_colon_joined_quadruple():
    assert ck() == hashlib.sha256(f"{RUN}:{STEP}:1:1".encode("ascii")).hexdigest()


def test_two_runs_of_one_plan_get_different_call_keys_and_one_run_always_the_same():
    """ADR-0011 / acceptance 15: the same step key, attempt and call_seq under two run ids never share a journal row."""
    pairs = [c for c in G["call_key"] if (c["step_key"], c["attempt"], c["call_seq"]) == (G["call_key"][0]["step_key"], 1, 1)]
    assert {c["run_id"] for c in pairs} == {RUN, OTHER_RUN}
    assert len({c["call_key"] for c in pairs}) == 2
    assert ck(run_id=RUN) != ck(run_id=OTHER_RUN)
    assert ck(run_id=RUN) == ck(run_id=RUN)


def test_call_key_separators_make_attempt_and_sequence_unambiguous():
    assert ck(attempt=11, call_seq=1) != ck(attempt=1, call_seq=11)
    assert ck(call_seq=1) != ck(call_seq=2) and ck(attempt=1) != ck(attempt=2)


def test_call_key_arguments_are_keyword_only():
    with pytest.raises(TypeError):
        call_key(RUN, STEP, 1, 1)


@pytest.mark.parametrize("run_id", [
    "", "run_", RUN[:-1], RUN + "0", RUN.lower(), "RUN_" + RUN[4:], "x" + RUN, RUN + "\n",
    "run_" + "I" * 26, "run_" + "L" * 26, "run_" + "O" * 26, "run_" + "U" * 26, RUN[:-1] + ":", RUN[:-1] + "\u0663",
    RUN.replace("run_", "run:"),
])
def test_call_key_refuses_a_run_id_that_is_not_a_run_id(run_id):
    with pytest.raises(ValueError, match="run_id"):
        ck(run_id=run_id)


@pytest.mark.parametrize("step_key", [
    "", "a" * 63, "a" * 65, "A" * 64, "a" * 63 + "g", "a" * 64 + "\n", "sha256:" + "a" * 64, "a" * 63 + "\u0663",
])
def test_call_key_refuses_a_step_key_that_is_not_a_sha256(step_key):
    with pytest.raises(ValueError, match="step_key"):
        ck(step_key=step_key)


@pytest.mark.parametrize("attempt, call_seq", [(0, 1), (1, 0), (-1, 1), (1, -3)])
def test_call_key_needs_positive_counters(attempt, call_seq):
    with pytest.raises(ValueError, match="attempt and call_seq"):
        ck(attempt=attempt, call_seq=call_seq)


@pytest.mark.parametrize("case", G["substrate_ref"], ids=lambda c: c["ref"])
def test_substrate_ref_vectors(case):
    assert substrate_ref(case["run_id"], case["revision"], case["step_id"], case["attempt"]) == case["ref"]
