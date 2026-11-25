"""A flagged column's real name never reaches the `plan.review` prompt under `redacted` (docs/contracts/M7.md §32.4, §32.15
B.3, §32.16 C.5; UX-9).

`plan_summary(plan, hidden=)` shows each string value equal to a name of `hidden` as `data_policy.column_alias(name)`,
wherever it stands (params, step args, the pre-registration), under `redacted` only; `cloud_ok` and `local_only` (a local
model) are unchanged. The stored plan keeps the real name. `hidden_columns(plan, catalogue)` is the fail-closed set read from no
profile, as the settled card's alias (§32.15 B.2): every string value of a param whose type takes columns, and every string
value of a param the catalogue does not know."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from ds_agents.agents.critic import hidden_columns, plan_summary
from ds_agents.plan.catalogue import load_catalogue
from ds_agents.plan.ir import Preregistration
from ds_agents.policy.data_policy import column_alias
from tests.engine.test_runtime import mk_step, plan_of

ROOT = Path(__file__).resolve().parents[2]
HYP = "stats.hypothesis_test"
ALIAS = column_alias("email")


def plan(policy: str):
    step = mk_step(args={"arm_column": "email", "nested": {"cols": ["email", "amount"]}})
    prereg = Preregistration(primary_metric="amount", locked={"arm_column": "email"})
    base = plan_of(step, data_policy=policy, prereg=prereg)
    return base.model_copy(update={"params": {HYP: {"arm_column": "email", "outcome_name": "revenue"}}})


def test_under_redacted_every_hidden_value_is_its_alias_and_the_plan_keeps_the_name():
    redacted = plan("redacted")
    text = plan_summary(redacted, hidden=frozenset({"email"})).decode()
    assert "email" not in text and text.count(ALIAS) == 4                  # params, two step args, the prereg
    summary = json.loads(text)
    assert summary["params"] == [[HYP, [["arm_column", ALIAS], ["outcome_name", "revenue"]]]]
    assert summary["preregistration"]["primary_metric"] == "amount" and "amount" in text      # an unhidden name stays
    assert redacted.params[HYP]["arm_column"] == "email"                                       # stored: the real name


@pytest.mark.parametrize("policy", ["cloud_ok", "local_only"])
def test_other_policies_and_an_empty_set_change_nothing(policy):
    assert plan_summary(plan(policy), hidden=frozenset({"email"})) == plan_summary(plan(policy))
    assert plan_summary(plan("redacted"), hidden=frozenset()) == plan_summary(plan("redacted"))
    assert b"email" in plan_summary(plan(policy), hidden=frozenset({"email"}))


def test_hidden_columns_reads_the_column_types_and_fails_closed_on_an_unknown_param():
    catalogue = load_catalogue(ROOT)
    spec = catalogue.cookbooks[HYP].spec.params
    assert spec["arm_column"].type == "column_ref" and spec["outcome_name"].type == "string"
    params = {HYP: {"arm_column": "email", "outcome_name": "revenue", "mystery": ["a", 1]}, "gone.cookbook": {"x": "phone"}}
    shown = plan("redacted").model_copy(update={"params": params})
    assert hidden_columns(shown, catalogue) == frozenset({"email", "a", "phone"})


def test_a_hidden_name_inside_a_longer_string_is_aliased_as_a_whole_word_only():
    # the compiler interpolates params into text (ab_test's H1: "treatment minus $params.control_arm on $params.metric ...")
    claim = {"id": "H1", "claim": "treatment minus control on email is not 0", "family": "f"}
    prereg = Preregistration(primary_metric="email", hypotheses=(claim,))
    shown = plan("redacted").model_copy(update={"preregistration": prereg, "goal": "emails per email_domain and email."})
    text = plan_summary(shown, hidden=frozenset({"email"})).decode()
    summary = json.loads(text)
    assert summary["preregistration"]["hypotheses"][0]["claim"] == f"treatment minus control on {ALIAS} is not 0"
    assert summary["goal"] == f"emails per email_domain and {ALIAS}."          # a longer word keeps its letters
    assert '"email"' not in text and " email " not in text


def test_the_critic_and_the_api_alias_alike():
    # one rule on both sides (the prompt and the api), so they cannot drift (§32.15 B.3)
    from ds_agents.agents import critic
    from ds_agents.api import policy
    hidden = frozenset({"email", "a.b", "e", ""})
    cases = ["email", "x email y", "email_x", "(email)", "a.b and axb", "e-mail", ["email", {"k": "on email"}], 3, None, ""]
    for case in cases:
        assert critic._aliased(case, hidden) == policy._aliased(case, hidden), case
    assert policy._aliased("a.b and axb", hidden) == f"{column_alias('a.b')} and axb"
    assert policy._aliased("e-mail", hidden) == f"{column_alias('e')}-mail"
