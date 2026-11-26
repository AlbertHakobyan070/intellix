"""M5-12's cards (docs/contracts/M5b.md §5): `t2_none_card`, `T2_BANNERS` and `result_t1_card` at T2.

The golden `contracts/golden/cards_m5.v1.json` is keyed by case name; the gate-card lane appends its own cases (M5b Revision 11
B6, B9: `gate_card` under one fixed test k_chat, as test_gate_cards.py does)."""
import json
import os
from datetime import UTC, datetime
from pathlib import Path

import pytest

from ds_agents.engine.gates import (
    ChoiceBody,
    ChoiceOption,
    DeviationBody,
    GatePayload,
    PlanBody,
    PlanStepLine,
    ReportBody,
    ReviewBody,
    payload_sha256,
)
from ds_agents.engine.state import gate_id
from ds_agents.gateway.cards import T2_BANNERS, RunView, result_t1_card, t2_none_card
from ds_agents.gateway.gate_cards import UNREVIEWED_PLAN, gate_card
from ds_agents.payloads import TG_LIMIT, tg_len
from ds_agents.plan.ir import Hypothesis, Preregistration

GOLDEN = Path(__file__).resolve().parents[2] / "contracts" / "golden" / "cards_m5.v1.json"
RUN = "run_01JD0000000000000000QX7Q2K"
TITLE = "Is the mean of A different from B"
FOLDER = f"workspace\\projects\\chat\\runs\\{RUN}\\"
NAMES = {"unreviewed_plan", "not_reviewed", "same_family", "check_overridden", "ungrounded_report", "pdf_unavailable",
         "figure_unavailable", "verify_invalid", "report_unclean", "timeout_default", "method_replanned", "deviations",
         "injection_suspect", "figure_invalid", "secret_suspect"}
PARAMETRIC = {"timeout_default": "cv_choice", "method_replanned": "model_family", "deviations": "2", "injection_suspect": "1",
              "figure_invalid": "fit.roc", "secret_suspect": "report.report"}
SENTINEL = "ZQX-SENTINEL-41"
K_CHAT = bytes(range(32))
GRUN = "run_01JCX8Z4M6Q9R2T5V7W0Y3A1BD"
DEADLINE = datetime(2026, 11, 8, 12, 0, tzinfo=UTC)
EVERY = tuple(f"{n}:{PARAMETRIC[n]}" if n in PARAMETRIC else n for n in sorted(NAMES)) + ("checks_not_run:repro.seeded",)


def _view(tier="T2", status="completed") -> RunView:
    return RunView(RUN, TITLE, tier, status)


def _prereg(**kw) -> dict:
    base = dict(primary_metric="auc", hypotheses=(Hypothesis(id="H1", claim="B beats A", family="f1"),
                                                  Hypothesis(id="H2", claim="C beats A", family="f1", sided="one_greater",
                                                             alpha=0.01)))
    return Preregistration(**(base | kw)).model_dump(mode="json")


def _plan_body(**kw) -> PlanBody:
    steps = (PlanStepLine(id="ml.tabular_classification", title="Model", level="L1", usd=0.5),
             PlanStepLine(id="ml.tabular_classification.split", title="Split", level="L1", usd=0.1))
    return PlanBody(**(dict(steps=steps, side_effects=(), budget_usd=1.0) | kw))


def _gate(name: str, kind: str, body, *, default_action="reject", deadline=None, prompt=None, step_id=None):
    payload = GatePayload(kind=kind, title=f"T {name}", prompt=prompt or f"Prompt of {name}", run_id=GRUN, revision=3,
                          step_id=step_id, body=body)
    card = gate_card(42, gate_id(GRUN, f"m5:{name}"), payload, payload_sha256(payload), chat_key=K_CHAT,
                     default_action=default_action, deadline_at=deadline, console=False)
    return payload, card


def _buttons(card) -> list[list[tuple[str, str]]]:
    return [[(b.text, b.callback_data.split(":")[1]) for b in row] for row in card.buttons]


def _choice(**kw) -> ChoiceBody:
    return ChoiceBody(options=(ChoiceOption(id="welch", label="Welch t-test"),
                               ChoiceOption(id="mw", label="Mann-Whitney U", why_not="ties are frequent")), **kw)


def _gate_specs() -> list[tuple]:
    notes = ("n1", "n2", "n3", "n4")
    sentinel = _prereg(primary_metric=SENTINEL, alpha=0.0731986,
                       hypotheses=(Hypothesis(id="H1", claim=SENTINEL, family="f1"),))
    deferred = _prereg(cv_scheme="$steps.ml.tabular_classification.split.split_spec.scheme")
    return [
        ("plan_prereg_no_steps_value", "plan", _plan_body(preregistration=_prereg()), {}),
        ("plan_prereg_locks_after", "plan", _plan_body(preregistration=deferred), {}),
        ("plan_prereg_local_only_shaped", "plan", _plan_body(preregistration=sentinel), {}),
        ("plan_critic_pass_four_notes", "plan", _plan_body(critic_status="pass", critic_notes=notes), {}),
        ("plan_critic_unreviewed", "plan", _plan_body(critic_status="unreviewed"),
         dict(default_action="approve", deadline=DEADLINE)),
        ("plan_critic_none", "plan", _plan_body(critic_notes=("alpha is loose",)), {}),
        ("method_choice_default", "method_choice", _choice(default_option="mw"),
         dict(default_action="choose_default", deadline=DEADLINE)),
        ("deviation_proposed_withheld", "deviation",
         DeviationBody(locked={"alpha": 0.05}, proposed=f"{SENTINEL} alice@example.com", reason="r", field="stop_rule",
                       proposed_withheld=True), {}),
        ("deviation_alpha", "deviation", DeviationBody(locked=0.05, proposed=0.1, reason="power too low", field="alpha"), {}),
        ("deviation_locked_withheld", "deviation",
         DeviationBody(locked=SENTINEL, proposed=None, reason="r", field="primary_metric", locked_withheld=True), {}),
        ("deviation_scheduler", "deviation",
         DeviationBody(locked=None, proposed=None, reason="Pre-registration diff: alpha 0.05 -> 0.1"),
         dict(prompt="Pre-registration diff: alpha 0.05 -> 0.1")),
        ("review_findings", "review", ReviewBody(findings=("C012 failed: leakage", "V003 failed")), {}),
        ("review_no_findings", "review", ReviewBody(), dict(default_action="approve", deadline=DEADLINE)),
        ("report_preview_equals_prompt", "report", ReportBody(preview="Report ready"), dict(prompt="Report ready")),
    ]


def _gate_cases() -> list[dict]:
    out = []
    for name, kind, body, kw in _gate_specs():
        payload, card = _gate(name, kind, body, **kw)
        out.append({"name": name, "card": "gate_card", "payload": payload.model_dump(mode="json"),
                    "args": {"default_action": kw.get("default_action", "reject"),
                             "deadline_at": kw["deadline"].isoformat() if kw.get("deadline") else None,
                             "k_chat": K_CHAT.hex()},
                    "text": card.text, "buttons": [[b.model_dump(mode="json", exclude_none=True) for b in row]
                                                   for row in card.buttons],
                    "track": card.track.model_dump(mode="json", exclude_none=True)})
    return out


def _by_name(name: str):
    for n, kind, body, kw in _gate_specs():
        if n == name:
            return _gate(n, kind, body, **kw)[1]
    raise KeyError(name)


def _cases() -> list[dict]:
    out = []
    for name, rejections in (
            ("t2_none_four_rejections", ("stats.ab_test:C012", "ml.tabular_classification:V003",
                                         "stats.hypothesis_test.alpha:not_sure", "viz.chart:C001")),
            ("t2_none_no_rejections", ())):
        run = _view(status="cancelled")
        card = t2_none_card(42, run, request="compare arms A and B", rejections=rejections, reply_to_message_id=9)
        out.append({"name": name, "card": "t2_none_card",
                    "run": {"id": run.id, "title": run.title, "tier": run.tier, "status": run.status},
                    "args": {"request": "compare arms A and B", "rejections": list(rejections)}, "text": card.text,
                    "buttons": [], "track": card.track.model_dump(mode="json", exclude_none=True)})
    done = _view()
    for name, kwargs in (
            ("t2_result_every_banner", dict(text="Result: B is higher by 1.64 (p = 0.027).", folder=FOLDER, degradations=EVERY)),
            ("t2_result_local_only_no_text", dict(text=None, folder=FOLDER, degradations=("not_reviewed", "deviations:2")))):
        card = result_t1_card(42, done, reply_to_message_id=9, **kwargs)
        out.append({"name": name, "card": "result_t1_card",
                    "run": {"id": done.id, "title": done.title, "tier": done.tier, "status": done.status},
                    "args": kwargs | {"degradations": list(kwargs["degradations"])}, "text": card.text, "buttons": [],
                    "track": card.track.model_dump(mode="json", exclude_none=True)})
    return out + _gate_cases()


def test_the_m5_card_golden_is_the_builders_output():
    if os.environ.get("DSA_WRITE_SCHEMAS") == "1":
        GOLDEN.write_bytes((json.dumps({
            "source": "docs/contracts/M5b.md section 5. The t2_none card and the T2 result card (every banner; local_only "
                      "without text). Written by DSA_WRITE_SCHEMAS=1 from gateway/cards.py", "cases": _cases()},
                                       indent=1, ensure_ascii=True) + "\n").encode("ascii"))
    assert json.loads(GOLDEN.read_text(encoding="utf-8"))["cases"] == json.loads(json.dumps(_cases()))


def test_t2_none_card_layout():
    card = t2_none_card(42, _view(status="cancelled"), request="  compare arms A and B ", reply_to_message_id=5,
                        rejections=("stats.ab_test:C012", "ml.tabular_classification:V003",
                                    "stats.hypothesis_test.alpha:not_sure", "viz.chart:C001"))
    lines = card.text.split("\n")
    assert lines[0] == "#QX7Q2K"
    assert lines[1].startswith("🚫 " + TITLE + " · T2 · ")
    assert lines[2:] == ["No workflow fits this request yet", " • stats.ab_test: C012", " • ml.tabular_classification: V003",
                         " • stats.hypothesis_test.alpha: not_sure", "Try a quick task: /task compare arms A and B",
                         "Or rephrase the request and send it again."]
    assert card.buttons == () and card.reply_to_message_id == 5
    assert card.track.kind == "result" and card.track.run_id == RUN


def test_an_unwritten_json_param_replaces_the_task_hint():                         # W33 F1b: /task would fail the same way
    card = t2_none_card(42, _view(), request="verify d/dx x^2", rejections=("math.derive_verify:t2_param_unwritten:claims",))
    hint = "The planner could not write claims; rephrase the request with the expressions to check."
    assert card.text.split("\n")[-2:] == [" • math.derive_verify: t2_param_unwritten:claims", hint]
    assert "/task" not in card.text


def test_a_rejection_without_a_colon_raises():
    with pytest.raises(ValueError, match="rejection 1 is not <cookbook>:<reason>"):
        t2_none_card(42, _view(), request="x", rejections=("a:b", "nocolon"))


def test_t2_banner_table_is_the_contracts_list():
    assert set(T2_BANNERS) == NAMES
    assert all(text != name for name, text in T2_BANNERS.items())


def test_injection_suspect_banner_text():
    card = result_t1_card(42, _view(), text="r", folder=FOLDER, degradations=("injection_suspect:3",))
    assert card.text.endswith("⚠️ Suspected prompt injection in this run's inputs or tool output: 3 (treat its text with care)")


def test_t2_card_has_the_tier_line_and_t1_is_unchanged():
    t2 = result_t1_card(42, _view(), text="r", folder=FOLDER, degradations=("not_reviewed", "deviations:2"))
    assert t2.text.split("\n")[2] == "T2 workflow"
    t1 = result_t1_card(42, _view("T1"), text="r", folder=FOLDER, degradations=("not_reviewed", "deviations:2"))
    assert "T2 workflow" not in t1.text and "⚠️ not_reviewed" in t1.text and "⚠️ deviations:2" in t1.text
    raw = result_t1_card(42, _view(), text="r", folder=FOLDER, degradations=("mystery_code", "deviations", "checks_not_run:x"))
    assert all(f"⚠️ {c}" in raw.text for c in ("mystery_code", "deviations", "checks_not_run:x"))


def test_t2_banners_are_never_cut():
    card = result_t1_card(42, _view(), text="word " * 4000, folder=FOLDER, degradations=EVERY)
    assert tg_len(card.text) <= TG_LIMIT
    lines = card.text.split("\n")
    assert lines.count("T2 workflow") == 1
    assert sum(line.startswith("⚠️ ") for line in lines) == len(EVERY)
    assert "⚠️ Part of the report text could not be made safe and was left out" in lines


def test_the_emitted_same_family_reason_gets_its_banner_and_t2_prints_no_fixed_revision():
    card = result_t1_card(42, _view(), text="r", folder=FOLDER, degradations=("same_family",))
    assert card.text.endswith("⚠️ The critic is from the analyst's model family, so its review is weaker")
    assert card.text.split("\n")[0] == "#QX7Q2K"                      # T2: no "rev 2" (a replanned T2 plan is revision 3+)
    assert "rev 2" in result_t1_card(42, _view("T1"), text="r", folder=FOLDER, degradations=()).text.split("\n")[0]


def test_t2_card_header_takes_the_revision_and_t1_keeps_its_own():
    def head(run, **kw):
        return result_t1_card(42, run, text="r", folder=FOLDER, degradations=(), **kw).text.split("\n")[0]

    assert head(_view(), revision=5) == "#QX7Q2K · rev 5"
    assert head(_view(), revision=None) == "#QX7Q2K" and head(_view()) == "#QX7Q2K"
    assert head(_view("T1"), revision=5) == "#QX7Q2K · rev 2"


def test_the_unreviewed_banner_text_is_the_gate_cards_constant():
    assert T2_BANNERS["unreviewed_plan"] is UNREVIEWED_PLAN
    assert UNREVIEWED_PLAN == "Plan not reviewed: the plan critic could not run, so the plan waited for your approval"


def test_plan_prereg_without_steps_value_locks_on_approve():
    lines = _by_name("plan_prereg_no_steps_value").text.split("\n")
    i = lines.index("Pre-registration:")
    assert lines[i - 1].startswith("Budget ")
    assert lines[i + 1:i + 6] == [" • H1: two, α 0.05", " • H2: one_greater, α 0.01",
                                  " • α 0.05 · multiplicity holm · stop rule fixed_horizon",
                                  " • Primary metric and hypothesis texts: on the PC (not sent to Telegram)",
                                  "Locks when you approve."]


def test_plan_prereg_names_the_longest_producer():
    text = _by_name("plan_prereg_locks_after").text
    assert "Locks after ml.tabular_classification.split." in text and "Locks when you approve" not in text


def test_plan_prereg_local_only_shape_prints_no_sentinel_and_withholds_alpha():
    text = _by_name("plan_prereg_local_only_shaped").text
    assert SENTINEL not in text and "0.0731986" not in text and " • H1: two, α withheld" in text
    assert " • α withheld · multiplicity holm · stop rule fixed_horizon" in text


def test_a_prereg_that_does_not_validate_raises_value_error():
    with pytest.raises(ValueError):
        _gate("bad", "plan", _plan_body(preregistration={"primary_metric": 3}))


def test_plan_prereg_producer_must_be_a_step():
    with pytest.raises(ValueError, match="names no step"):
        _gate("orphan", "plan", _plan_body(preregistration=_prereg(cv_scheme="$steps.nope.x.y")))


def test_plan_critic_lines():
    lines = _by_name("plan_critic_pass_four_notes").text.split("\n")
    i = lines.index("Plan review: pass")
    assert lines[i + 1:i + 4] == [" • n1", " • n2", " • n3"] and " • n4" not in lines and "Critic notes:" not in lines
    text = _by_name("plan_critic_unreviewed").text
    assert "⚠️ " + UNREVIEWED_PLAN in text and "Default at" not in text
    assert "Critic notes:" in _by_name("plan_critic_none").text


def test_method_choice_default_card():
    card = _by_name("method_choice_default")
    assert "If you do not answer by 2026-11-08 12:00 UTC, Mann-Whitney U is used and flagged." in card.text
    assert "   ties are frequent" in card.text.split("\n") and " • Welch t-test" in card.text
    assert [[t for t, _ in row] for row in _buttons(card)] == [["Welch t-test", "Mann-Whitney U"],
                                                              ["✅ Use default (Mann-Whitney U)", "⏹ Stop"]]
    assert [a for row in _buttons(card) for _, a in row] == ["choose", "choose", "choose", "reject"]
    assert card.buttons[1][0].callback_data.endswith("-1") and card.buttons[0][0].callback_data.endswith("-0")


def test_the_withheld_deviation_cases():
    text = _by_name("deviation_proposed_withheld").text
    assert "proposed withheld: data_policy local_only" in text and SENTINEL not in text and "alice@example.com" not in text
    assert "Field: stop_rule" in text
    alpha = _by_name("deviation_alpha").text.split("\n")
    assert alpha[3:7] == ["Field: alpha", "Locked: 0.05", "Proposed: 0.1", "Reason: power too low"]
    text = _by_name("deviation_locked_withheld").text
    assert "locked withheld: data_policy local_only" in text and SENTINEL not in text


def test_a_scheduler_deviation_prints_its_diff_once():
    card = _by_name("deviation_scheduler")
    assert card.text.count("Pre-registration diff") == 1 and "Locked: null" not in card.text and "Reason:" not in card.text
    assert [(t, a) for row in _buttons(card) for t, a in row] == [("✅ Acknowledge deviation", "approve"),
                                                                  ("↩️ Keep the plan", "reject")]


def test_review_findings_and_no_findings_buttons():
    card = _by_name("review_findings")
    assert "Findings:" in card.text and " • C012 failed: leakage" in card.text
    pressed = [(t, a) for row in _buttons(card) for t, a in row]
    assert pressed == [("▶️ Continue anyway", "approve"), ("⏹ Stop this step", "reject")]
    assert [t for row in _buttons(_by_name("review_no_findings")) for t, _ in row] == ["✅ Approve", "❌ Reject"]


def test_a_report_whose_preview_equals_its_prompt_prints_it_once():
    assert _by_name("report_preview_equals_prompt").text.count("Report ready") == 1


def test_gate_cards_import_engine_state_without_a_cycle():
    import subprocess
    import sys

    done = subprocess.run([sys.executable, "-c", "import ds_agents.gateway.gate_cards, ds_agents.engine.state"],
                          capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr
