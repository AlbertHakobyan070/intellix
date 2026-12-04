"""M7 section 32.15 B.3 in Telegram (UX-9, wave 25b): a plan gate card of a run that is not `cloud_ok` prints a column-typed
param's diff line as `param <cookbook>.<param> changed`, with no values, and withholds the plan review's notes
(one line says how many); `cloud_ok` keeps today's lines.

`gate_cards.chat_payload(payload, data_policy)` is the payload the card renders; it reads no profile and no catalogue, so a
line either side of which holds a string (every column type's value) is masked, and a number or bool line keeps its values."""
from __future__ import annotations

import pytest

from ds_agents.engine.gates import GatePayload, L2Body, PlanBody, PlanStepLine
from ds_agents.gateway.gate_cards import chat_payload, gate_card, gate_restored_edit

RUN = "run_01JCX8Z4M6Q9R2T5V7W0Y3A1BD"
K_CHAT = bytes(range(32))
GATE = "gate_01JCX8Z4M6Q9R2T5V7W0Y3A1BD"
SENTINEL = "zz_sentinel_email_col"
OTHER = "qq_sentinel_phone_col"
DIFF = ("step stats.ab_test.fit changed",
        "param stats.ab_test.alpha: 0.05 -> 0.01",
        f'param stats.ab_test.target: "{OTHER}" -> "{SENTINEL}"',
        f'param stats.ab_test.covariates: null -> ["{SENTINEL}", "age"]',
        f'param eda.profile: null -> {{"columns": ["{SENTINEL}"]}}')
MASKED = ("step stats.ab_test.fit changed",
          "param stats.ab_test.alpha: 0.05 -> 0.01",
          "param stats.ab_test.target changed",
          "param stats.ab_test.covariates changed",
          "param eda.profile changed")


def plan_payload(diff=DIFF) -> GatePayload:
    body = PlanBody(steps=(PlanStepLine(id="stats.ab_test.fit", title="Fit", level="L2", usd=1.5),), side_effects=(),
                    budget_usd=2.0, diff=diff, cookbooks=("stats.ab_test",))
    return GatePayload(kind="plan", title="Plan: compare the arms", prompt="Revision 2 awaits", run_id=RUN, revision=2,
                       step_id=None, body=body)


def card(payload: GatePayload, *, console: bool = False) -> str:
    return gate_card(1, GATE, payload, "a" * 64, chat_key=K_CHAT, default_action="reject", deadline_at=None,
                     console=console).text


def test_cloud_ok_keeps_todays_lines():
    payload = plan_payload()
    assert chat_payload(payload, "cloud_ok") is payload
    assert SENTINEL in card(chat_payload(payload, "cloud_ok"))


@pytest.mark.parametrize("policy", ["redacted", "local_only"])
@pytest.mark.parametrize("console", [False, True])
def test_a_run_that_is_not_cloud_ok_shows_a_column_lines_name_and_no_value(policy, console):
    shown = chat_payload(plan_payload(), policy)
    assert shown.body.diff == MASKED
    text = card(shown, console=console)
    assert SENTINEL not in text and OTHER not in text
    assert "param stats.ab_test.target changed" in text and "param stats.ab_test.alpha: 0.05 -> 0.01" in text
    restored = gate_restored_edit(GATE, shown, "a" * 64, chat_key=K_CHAT, default_action="reject", deadline_at=None,
                                  console=console)
    assert SENTINEL not in restored.text


@pytest.mark.parametrize("policy", ["redacted", "local_only"])
def test_a_line_that_does_not_parse_is_masked(policy):
    line = f'param stats.ab_test.target: "{SENTINEL} -> 1'
    assert chat_payload(plan_payload((line,)), policy).body.diff == ("param stats.ab_test.target changed",)


def test_only_a_plan_body_changes_and_an_unknown_policy_is_refused():
    other = GatePayload(kind="approve_l2", title="T", prompt="P", run_id=RUN, revision=2, step_id="stats.fit",
                        body=L2Body(target=SENTINEL, purpose="p", usd=0.1))
    assert chat_payload(other, "redacted") is other
    with pytest.raises(ValueError, match="unknown data_policy"):
        chat_payload(plan_payload(), "public")


# --- the plan review's notes (wave 25b review): a judge's finding quotes what it read, real column names included -------------

NOTES = (f'Dimension `target`: the outcome "{SENTINEL}" is a proxy', f"covariate {OTHER} leaks the arm")


def noted(status: str | None) -> GatePayload:
    payload = plan_payload(())
    return payload.model_copy(update={"body": payload.body.model_copy(update={"critic_notes": NOTES,
                                                                             "critic_status": status})})


@pytest.mark.parametrize("status", [None, "revise"])
def test_cloud_ok_keeps_the_review_notes(status):
    text = card(chat_payload(noted(status), "cloud_ok"))
    assert SENTINEL in text and OTHER in text


@pytest.mark.parametrize("policy", ["redacted", "local_only"])
@pytest.mark.parametrize("status", [None, "revise"])
def test_a_run_that_is_not_cloud_ok_withholds_the_review_notes_and_says_so(policy, status):
    shown = chat_payload(noted(status), policy)
    assert shown.body.critic_notes == (f"2 review notes withheld: data_policy {policy}",)
    assert shown.body.critic_status == status
    text = card(shown)
    assert SENTINEL not in text and OTHER not in text and f"2 review notes withheld: data_policy {policy}" in text
    if status is not None:
        assert "Plan review: revise" in text


@pytest.mark.parametrize("policy", ["redacted", "local_only"])
def test_no_notes_adds_no_line(policy):
    assert chat_payload(plan_payload(()), policy).body.critic_notes == ()
