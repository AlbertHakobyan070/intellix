"""M5-10: the scheduler's deviation and report gates (docs/contracts/M5a.md sections 7.5, 10.3 and 10.4, Revisions 6, 7, 10, 11).

Expectations are written out by hand from the contract; slots use M1's canonical `digest` and 6.4's `gate_id`, never the
scheduler's own helpers. M3a's builders come from tests/engine/test_schedule.py. The golden contracts/golden/schedule_m5.v1.json
holds three of the cases (DSA_WRITE_SCHEMAS=1 rewrites it)."""
from __future__ import annotations

import json
import os
from datetime import timedelta
from pathlib import Path

import pytest
from pydantic import TypeAdapter, ValidationError

from ds_agents.checks.models import GroundingVerdict
from ds_agents.engine.actions import Action, ExpireGate, FailRun, LockPreregistration, OpenGate
from ds_agents.engine.schedule import schedule
from ds_agents.engine.state import SHOWN_ALPHAS, Fact, gate_id, lock_revision, prereg_diff, report_prompt, shown_under_local_only
from ds_agents.plan.canonical import digest
from ds_agents.plan.ir import DEFAULT_CAPACITY, GateDecision, GatePolicy, GateState, Hypothesis, Preregistration
from tests.engine.test_schedule import (
    NOW,
    RUN,
    att,
    done,
    drive,
    gate,
    key_of,
    lock_plan,
    mk_plan,
    mk_state,
    mk_step,
    outs,
    produced,
    rebuild,
    ref,
    report_gate,
    ss,
    start,
    verdict_fact,
)

GOLDEN = Path(__file__).resolve().parents[2] / "contracts" / "golden" / "schedule_m5.v1.json"
AUC, OTHER = Preregistration(primary_metric="auc"), Preregistration(primary_metric="other")
DIFF = 'primary_metric: "other" -> "auc"'                     # the full diff of OTHER (locked) against AUC (proposed)


def slot_of(diff: str) -> str:
    """Revision 10 (1): the run's slot of one full (unwithheld, uncapped) diff; no revision in it."""
    return f"_run:deviation:{digest(diff)[:16]}"


def dev_gate(diff: str, step: str | None, status="open", **kw):
    return gate(slot_of(diff), "deviation", step, status, **kw)


def opened(diff: str, step: str | None, prompt: str | None = None, revision=1) -> OpenGate:
    return OpenGate(gate_id=gate_id(RUN, slot_of(diff)), gate_kind="deviation", step_id=step, revision=revision,
                    attempt=None, when="run", default_action="reject", timeout_s=None, prompt=diff if prompt is None else prompt)


def literal_plan(prereg=AUC, *, lock_step=True):
    steps = [mk_step("t.a")] + ([mk_step("t.l", requires_lock=True, confirmatory=True)] if lock_step else [])
    return mk_plan(*steps, prereg=prereg)


# --- 10.3: the deviation gate at the lock step ---------------------------------------------------------------------------------


def lock_case():
    p = lock_plan()
    return p, produced(p, locked=OTHER), (opened(DIFF, "t.l"),)


def test_a_relock_with_other_values_opens_the_deviation_gate_with_the_diff_prompt():
    p, st, expected = lock_case()
    assert schedule(p, st) == expected


def test_while_the_gate_is_open_the_lock_step_waits_and_another_branch_starts():
    p = lock_plan(mk_step("t.x"))
    st = produced(p, locked=OTHER, gates=[dev_gate(DIFF, "t.l")])
    assert schedule(p, st) == (start(p, "t.x"),)
    lone = lock_plan()
    assert schedule(lone, produced(lone, locked=OTHER, gates=[dev_gate(DIFF, "t.l")])) == ()      # waiting, not stalled


def test_an_approved_deviation_locks_and_the_lock_revision_that_follows_finds_the_approved_slot():
    p = lock_plan()
    approved = produced(p, locked=OTHER, gates=[dev_gate(DIFF, "t.l", "approved")])
    actions, st = drive(p, approved)
    assert actions == (LockPreregistration(revision=1, step_id="t.l"),)
    assert st.revision == 2 and st.locked == OTHER                    # the first locked block stays: locked_at does not move
    locked = lock_revision(p, st.facts, revision=2)
    assert schedule(locked, st) == (start(locked, "t.l", inputs={"metric": digest_of("metric")}),)


def digest_of(name: str) -> str:
    return outs(name)[0].sha256


def test_a_rejected_or_expired_deviation_fails_the_run_lock_deviation():
    p = lock_plan()
    failed = (FailRun(revision=1, reason="lock_deviation:t.l", step_id="t.l"),)
    assert schedule(p, produced(p, locked=OTHER, gates=[dev_gate(DIFF, "t.l", "rejected")])) == failed
    expired = dev_gate(DIFF, "t.l", "expired", action="reject")
    assert schedule(p, produced(p, locked=OTHER, gates=[expired])) == failed


def test_a_changed_proposal_derives_another_slot_and_is_acknowledged_on_its_own():
    p = lock_plan()
    earlier = dev_gate(DIFF, "t.l", "approved")
    changed = {"name": "auc2", "fp": "f" * 64}
    st = produced(p, changed, locked=OTHER, gates=[earlier])
    assert schedule(p, st) == (opened('primary_metric: "other" -> "auc2"', "t.l"),)


# --- 10.3: without $steps ------------------------------------------------------------------------------------------------------


def test_without_steps_the_gate_holds_new_starts_while_open_and_live_attempts_go_on():
    p = literal_plan()
    locked = OTHER
    st = mk_state(locked=locked)
    assert schedule(p, st) == (opened(DIFF, "t.l"),)          # nothing starts
    live = mk_state(locked=locked, steps=[ss("t.a", att(1, 1, "running", key_of(p, "t.a")))], attached=[ref("t.a")])
    assert schedule(p, rebuild(live, gates=(dev_gate(DIFF, "t.l"),))) == ()
    assert schedule(p, rebuild(live)) == (opened(DIFF, "t.l"),)    # the live one goes on


def test_without_steps_an_approved_gate_goes_on_and_a_rejected_one_fails_the_run():
    p = literal_plan(lock_step=False)
    approved = mk_state(locked=OTHER, gates=[dev_gate(DIFF, None, "approved")])
    assert schedule(p, approved) == (start(p, "t.a"),)
    rejected = mk_state(locked=OTHER, gates=[dev_gate(DIFF, None, "rejected")])
    assert schedule(p, rejected) == (FailRun(revision=1, reason="lock_deviation:plan", step_id=None),)
    other = Preregistration(primary_metric="auc", alpha=0.01)           # another proposal, another slot
    q = literal_plan(other, lock_step=False)
    assert schedule(q, approved) == (opened("alpha: 0.05 -> 0.01\nprimary_metric: \"other\" -> \"auc\"", None),)


def test_the_deviation_gate_never_expires_by_itself():
    p = lock_plan()
    st = produced(p, locked=OTHER, gates=[dev_gate(DIFF, "t.l")], now=NOW + timedelta(days=400))
    assert schedule(p, st) == ()


# --- Revisions 6 and 7: local_only ---------------------------------------------------------------------------------------------


def local_only(plan):
    return plan.model_copy(update={"data_policy": "local_only"})


def test_under_local_only_the_prompt_holds_no_free_text_value_and_the_slot_equals_the_cloud_ok_twin():
    locked = Preregistration(primary_metric="m", cv_scheme="ZQX-SENTINEL-41", alpha=0.05)
    proposed = Preregistration(primary_metric="m", cv_scheme="kfold", alpha=0.0731986)
    p = literal_plan(proposed, lock_step=False)
    cloud = schedule(p, mk_state(locked=locked))[0]
    local = schedule(local_only(p), mk_state(locked=locked))[0]
    assert local.gate_id == cloud.gate_id == gate_id(RUN, slot_of(cloud.prompt))           # the full diff, real values
    assert local.prompt == "alpha: 0.05 -> withheld\ncv_scheme: withheld -> withheld"
    assert "ZQX-SENTINEL-41" not in local.prompt and "kfold" not in local.prompt
    assert cloud.prompt == 'alpha: 0.05 -> 0.0731986\ncv_scheme: "ZQX-SENTINEL-41" -> "kfold"'


def test_prereg_diff_withholds_by_the_type_rule_and_caps_at_the_limit():
    a = Preregistration(primary_metric="m", alpha=0.05, cv_scheme="ZQX")
    b = Preregistration(primary_metric="m", alpha=0.1, cv_scheme="kfold")
    assert prereg_diff(a, b, withhold=True) == "alpha: 0.05 -> 0.1\ncv_scheme: withheld -> withheld"
    c = Preregistration(primary_metric="m", alpha=0.0731986, cv_scheme="ZQX")
    assert prereg_diff(a, c, withhold=True) == "alpha: 0.05 -> withheld"
    many = Preregistration(primary_metric="m", locked={f"k{i:02d}": i for i in range(25)})
    base = Preregistration(primary_metric="m")
    capped = prereg_diff(base, many).split("\n")
    assert len(capped) == 21 and capped[0] == "locked.k00: null -> 0" and capped[-1] == "… 5 more"
    assert len(prereg_diff(base, many, limit=None).split("\n")) == 25
    assert prereg_diff(many, many) == ""


def test_prereg_diff_names_a_hypothesis_field_by_id_and_an_added_hypothesis_whole():
    h1 = Hypothesis(id="H1", claim="a", family="f", sided="one_greater")
    h1b = Hypothesis(id="H1", claim="b", family="f", sided="two")
    h2 = Hypothesis(id="H2", claim="c", family="f")
    a = Preregistration(primary_metric="m", hypotheses=(h1,))
    b = Preregistration(primary_metric="m", hypotheses=(h1b, h2))
    lines = prereg_diff(a, b).split("\n")
    assert lines[0] == 'hypotheses: ["H1"] -> ["H1","H2"]'                # the id sequence (Revision 11 (1))
    assert lines[1] == 'hypotheses.H1.claim: "a" -> "b"'
    assert lines[2] == 'hypotheses.H1.sided: "one_greater" -> "two"'
    assert lines[3].startswith("hypotheses.H2: null -> {") and len(lines) == 4
    assert prereg_diff(a, b, withhold=True).split("\n")[:3] == ['hypotheses: ["H1"] -> ["H1","H2"]',
                                                                "hypotheses.H1.claim: withheld -> withheld",
                                                                'hypotheses.H1.sided: "one_greater" -> "two"']


def test_a_reordered_hypothesis_tuple_is_a_deviation_with_a_visible_diff():
    h1 = Hypothesis(id="H1", claim="a", family="f")
    h2 = Hypothesis(id="H2", claim="c", family="f")
    a = Preregistration(primary_metric="m", hypotheses=(h1, h2))
    b = Preregistration(primary_metric="m", hypotheses=(h2, h1))
    assert prereg_diff(a, b, withhold=True) == 'hypotheses: ["H1","H2"] -> ["H2","H1"]'
    p = literal_plan(b, lock_step=False)
    (gate,) = schedule(p, mk_state(locked=a))
    assert gate.prompt == 'hypotheses: ["H1","H2"] -> ["H2","H1"]'


def test_a_preregistration_refuses_a_duplicate_hypothesis_id():
    h1 = Hypothesis(id="H1", claim="a", family="f")
    with pytest.raises(ValidationError, match="hypothesis ids repeat"):
        Preregistration(primary_metric="m", hypotheses=(h1, Hypothesis(id="H1", claim="b", family="f", sided="two")))
    with pytest.raises(ValidationError, match="hypothesis ids repeat"):
        Preregistration.model_validate({"primary_metric": "m", "hypotheses": [h1.model_dump(), h1.model_dump()]})
    Preregistration(primary_metric="m", hypotheses=(h1, Hypothesis(id="H2", claim="b", family="f")))


def test_only_the_owners_approval_acknowledges_a_deviation():
    p = lock_plan()
    failed = (FailRun(revision=1, reason="lock_deviation:t.l", step_id="t.l"),)
    for action in ("approve", "reject", "choose"):                  # an expired row fails the run whatever its stored action
        assert schedule(p, produced(p, locked=OTHER, gates=[dev_gate(DIFF, "t.l", "expired", action=action)])) == failed
    assert schedule(p, produced(p, locked=OTHER, gates=[dev_gate(DIFF, "t.l", "cancelled")])) == failed
    gid = gate_id(RUN, slot_of(DIFF))
    automatic = GateState(gate_id=gid, kind="deviation", step_id="t.l", status="approved", deadline_at=None,
                          decision=GateDecision(gate_id=gid, action="approve", decided_by="auto:policy",
                                                payload_sha256=digest({"gate_id": gid})))
    assert schedule(p, produced(p, locked=OTHER, gates=[automatic])) == failed
    owner = dev_gate(DIFF, "t.l", "approved")
    assert owner.decision.decided_by == "owner:1"
    assert schedule(p, produced(p, locked=OTHER, gates=[owner])) == (LockPreregistration(revision=1, step_id="t.l"),)


def test_an_approved_deviation_survives_a_replan_with_the_same_diff_and_a_different_diff_opens_a_new_gate():
    approved = dev_gate(DIFF, None, "approved")
    first = mk_plan(mk_step("t.a"), prereg=AUC)
    assert schedule(first, mk_state(locked=OTHER, gates=[approved])) == (start(first, "t.a"),)
    replan = mk_plan(mk_step("t.a"), revision=3, parent=1, reason="replan", prereg=AUC)
    assert schedule(replan, mk_state(revision=3, locked=OTHER, gates=[approved])) == (start(replan, "t.a"),)
    assert schedule(replan, mk_state(revision=3, locked=OTHER, gates=[dev_gate(DIFF, None)])) == ()   # still open: no 2nd gate
    changed = mk_plan(mk_step("t.a"), revision=3, parent=1, reason="replan", prereg=Preregistration(primary_metric="auc2"))
    assert schedule(changed, mk_state(revision=3, locked=OTHER, gates=[approved])) == (
        opened('primary_metric: "other" -> "auc2"', None, revision=3),)


def test_shown_under_local_only_is_the_type_rule_of_section_7_5():
    ids = {"H1", "H2"}                                               # the locked pre-registration's hypothesis ids

    def shown(field, value, locked_ids=ids):
        return shown_under_local_only(field, value, locked_ids=locked_ids)

    assert shown("hypotheses.H1.sided", "one_greater") and shown("multiplicity", "holm")
    assert shown("stop_rule", "fixed_horizon") and shown("exploratory_allowed", True)
    assert shown("outcome_blind_profile", False)
    for field, value in (("primary_metric", "auc"), ("locked.horizon", 7), ("hypotheses.H1.sided", "left"),
                         ("multiplicity", "ZQX"), ("exploratory_allowed", "true"), ("exploratory_allowed", 1),
                         ("cv_scheme", None), ("family", "f"), ("hypotheses.H1", {}), ("hypotheses", []), ("baselines", [])):
        assert not shown(field, value), (field, value)
    assert all(shown(f, v) for v in SHOWN_ALPHAS for f in ("alpha", "hypotheses.H1.alpha"))
    assert shown("alpha", None) and shown("hypotheses.H2.alpha", None)
    assert not shown("alpha", 0.0731986) and not shown("alpha", True)
    assert not shown("alpha", "0.05")
    for field, value in (("sided", "two"), ("hypotheses.ZQX-SENTINEL-41.alpha", 0.05), ("hypotheses.ZQX.sided", "two"),
                         ("hypotheses", ["ZQX"]), ("hypotheses", "H1")):
        assert not shown(field, value), (field, value)
    assert shown("hypotheses", ["H2", "H1"]) and shown("hypotheses", ["H9"], locked_ids=())    # ids alone hold no value
    for field, value in (("hypotheses.H3.sided", "two"), ("hypotheses.H3.alpha", 0.05)):       # an id the lock does not have
        assert not shown(field, value), (field, value)
        assert shown(field, value, locked_ids={"H3"}), (field, value)
    assert not shown("hypotheses.H1.sided", "two", locked_ids=())


def test_locked_ids_given_as_one_string_is_a_type_error():
    """Revision 11 (2): a str is a Collection[str], and `in` on it is a substring test ("H1" is in "H12,H3")."""
    with pytest.raises(TypeError):
        shown_under_local_only("hypotheses.H1.sided", "two", locked_ids="H12,H3")


def test_a_reorder_that_comes_with_an_added_hypothesis_is_in_the_diff():
    """Revision 11 (1): the id sequence is a path whenever the sequences differ, so these two proposals get different slots."""
    h1, h2, h3 = (Hypothesis(id=f"H{i}", claim="c", family="f") for i in (1, 2, 3))
    locked = Preregistration(primary_metric="m", hypotheses=(h1, h2))
    kept = Preregistration(primary_metric="m", hypotheses=(h1, h2, h3))
    swapped = Preregistration(primary_metric="m", hypotheses=(h2, h1, h3))
    assert prereg_diff(locked, kept, limit=None) != prereg_diff(locked, swapped, limit=None)
    assert 'hypotheses: ["H1","H2"] -> ["H2","H1","H3"]' in prereg_diff(locked, swapped, limit=None).splitlines()


def test_the_slot_covers_every_diff_line_so_one_approval_never_acknowledges_a_proposal_that_differs_past_the_card_cap():
    """Revision 11 (4): p1 and p2 differ only past the prompt's 20 lines, so their cards read the same."""
    locked = Preregistration(primary_metric="m", locked={f"k{i:02d}": 0 for i in range(25)})
    p1 = Preregistration(primary_metric="m", locked={f"k{i:02d}": 1 for i in range(25)})
    p2 = Preregistration(primary_metric="m", locked={**{f"k{i:02d}": 1 for i in range(24)}, "k24": 2})
    assert prereg_diff(locked, p1) == prereg_diff(locked, p2)
    approved = dev_gate(prereg_diff(locked, p1, limit=None), None, "approved")
    first = mk_plan(mk_step("t.a"), prereg=p1)
    assert schedule(first, mk_state(locked=locked, gates=[approved])) == (start(first, "t.a"),)
    second = mk_plan(mk_step("t.a"), prereg=p2)
    (action,) = schedule(second, mk_state(locked=locked, gates=[approved]))
    assert isinstance(action, OpenGate) and action.gate_kind == "deviation"
    assert action.gate_id == gate_id(RUN, slot_of(prereg_diff(locked, p2, limit=None))) != approved.gate_id


@pytest.mark.parametrize("status,action,decided_by", [("expired", "approve", "timeout"), ("approved", "approve", "auto:policy"),
                                                       ("expired", "choose", "timeout"), ("cancelled", None, None)])
def test_only_the_owner_acknowledges_a_deviation_without_a_lock_step_too(status, action, decided_by):
    """Revision 10 (2) on the path with no lock step: every outcome that is not the owner's fails lock_deviation:plan."""
    gid = gate_id(RUN, slot_of(DIFF))
    decision = None if action is None else GateDecision(gate_id=gid, action=action, decided_by=decided_by,
                                                        payload_sha256=digest({"gate_id": gid}),
                                                        option="x" if action == "choose" else None)
    row = GateState(gate_id=gid, kind="deviation", step_id=None, status=status, deadline_at=None, decision=decision)
    failed = (FailRun(revision=1, reason="lock_deviation:plan", step_id=None),)
    assert schedule(mk_plan(mk_step("t.a"), prereg=AUC), mk_state(locked=OTHER, gates=[row])) == failed


# --- 10.4: the report gate -----------------------------------------------------------------------------------------------------


def grounding_plan(window=0):
    p = mk_plan(mk_step("t.a"), mk_step("critic.grounding", kind="agent_task", deps=("t.a",)))
    return p.model_copy(update={"policy": GatePolicy(auto_approve_max_usd=0, report_auto_window_s=window)})


def grounded(p, *facts, **kw):
    return mk_state(steps=[done(p, "t.a", "out"), done(p, "critic.grounding", "grounding")], facts=facts, **kw)


def test_a_passing_fact_with_window_zero_opens_the_report_gate_to_expire_on_the_next_tick():
    p = grounding_plan()
    assert schedule(p, grounded(p, verdict_fact())) == (report_gate(timeout_s=0),)
    actions, st = drive(p, grounded(p, verdict_fact()))
    assert schedule(p, st) == (ExpireGate(gate_id=actions[0].gate_id, action="approve"),)


def test_the_window_is_the_plans_and_none_never_auto_approves():
    assert schedule(grounding_plan(60), grounded(grounding_plan(60), verdict_fact()))[0].timeout_s == 60
    p = grounding_plan(None)
    prompt = "Report: 0 numbers cut, 0 claims unsupported, 0 unjudged, 0 citations unresolved; status pass"
    assert schedule(p, grounded(p, verdict_fact())) == (report_gate(timeout_s=None, prompt=prompt),)


def test_attention_and_unreviewed_verdicts_get_no_timeout():
    p = grounding_plan(60)
    for status in ("attention", "unreviewed"):
        (opened_gate,) = schedule(p, grounded(p, verdict_fact(status)))
        assert opened_gate.timeout_s is None and opened_gate.prompt.endswith(f"status {status}")


def test_a_degraded_or_skipped_critic_or_an_unreadable_fact_gets_no_timeout_and_a_missing_fact_holds():
    p = grounding_plan(60)
    degraded = ss("critic.grounding", att(1, 1, "degraded", key_of(p, "critic.grounding"), outputs=outs("grounding"),
                                          degradation="ungrounded_report"))
    synthetic = {"degradation": "ungrounded_report", "step_id": "critic.grounding", "output": "grounding"}
    st = mk_state(steps=[done(p, "t.a", "out"), degraded], facts=[Fact(step_id="critic.grounding", output="grounding",
                                                                       value=synthetic)])
    (opened_gate,) = schedule(p, st)
    assert opened_gate.timeout_s is None and opened_gate.prompt == "Approve the report"
    assert schedule(p, grounded(p, verdict_fact()))[0].timeout_s == 60     # the control: succeeded, passing -> the window
    (late,) = schedule(p, mk_state(steps=[done(p, "t.a", "out"), degraded], facts=[verdict_fact()]))
    assert late.gate_kind == "report" and late.timeout_s is None   # the same passing verdict, degraded: only the status differs
    skipped = ss("critic.grounding", att(1, 1, "skipped", digest({"run_id": RUN, "revision": 1, "step_id": "critic.grounding",
                                                                  "status": "skipped"})))
    (opened_gate,) = schedule(p, mk_state(steps=[done(p, "t.a", "out"), skipped]))
    assert opened_gate.timeout_s is None
    unreadable = Fact(step_id="critic.grounding", output="grounding", value={"status": "pass"})
    (opened_gate,) = schedule(p, grounded(p, unreadable))
    assert opened_gate.timeout_s is None and opened_gate.prompt == "Approve the report"
    assert schedule(p, grounded(p)) == ()                                # the fact is not loaded: hold, no failure, no gate


def test_the_report_prompt_counts_every_report_of_the_verdict():
    row = {"report": "r", "untraced": ["1234"], "unknown_anchors": [], "false_claims": [],
           "citations_unresolved": ["x", "y", "z"],
           "unsupported": ["c1", "c2"], "partial": [], "unjudged": ["u"]}
    verdict = GroundingVerdict.model_validate({"schema_v": 1, "status": "attention", "reports": [row, row], "judge": None,
                                               "same_family": False})
    assert report_prompt(verdict) == ("Report: 2 numbers cut, 4 claims unsupported, 2 unjudged, 6 citations unresolved; "
                                      "status attention")


# --- the golden ----------------------------------------------------------------------------------------------------------------


def local_only_case():
    locked = Preregistration(primary_metric="m", cv_scheme="ZQX-SENTINEL-41", alpha=0.05)
    proposed = Preregistration(primary_metric="m", cv_scheme="kfold", alpha=0.0731986)
    p = local_only(literal_plan(proposed, lock_step=False))
    full = 'alpha: 0.05 -> 0.0731986\ncv_scheme: "ZQX-SENTINEL-41" -> "kfold"'
    return p, mk_state(locked=locked), (opened(full, None, "alpha: 0.05 -> withheld\ncv_scheme: withheld -> withheld"),)


def report_case():
    p = grounding_plan()
    return p, grounded(p, verdict_fact()), (report_gate(timeout_s=0),)


GOLDEN_CASES = {"deviation_lock_step": lock_case, "deviation_local_only": local_only_case, "report_gate_window_zero": report_case}


@pytest.mark.parametrize("name", GOLDEN_CASES)
def test_the_golden_cases_hold(name):
    p, st, expected = GOLDEN_CASES[name]()
    assert schedule(p, st, DEFAULT_CAPACITY) == expected


def golden_document() -> dict:
    adapter = TypeAdapter(Action)
    cases = []
    for name, make in GOLDEN_CASES.items():
        p, st, expected = make()
        cases.append({"name": name, "plan": p.model_dump(mode="json"), "state": st.model_dump(mode="json"),
                      "actions": [adapter.dump_python(a, mode="json") for a in expected]})
    return {"source": "docs/contracts/M5a.md sections 10.3 and 10.4. The expected actions are written out by hand in "
                      "tests/engine/test_schedule_m5.py, not produced by schedule(); slots come from M1's canonical.digest "
                      "and ids from M3a section 6.4.", "cases": cases}


def test_the_golden_holds_the_hand_written_cases():
    if os.environ.get("DSA_WRITE_SCHEMAS") == "1":
        GOLDEN.write_bytes((json.dumps(golden_document(), indent=1, sort_keys=True, ensure_ascii=True) + "\n").encode("ascii"))
    assert json.loads(GOLDEN.read_text(encoding="utf-8")) == golden_document()
