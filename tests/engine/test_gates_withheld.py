"""W0c-g (docs/contracts/M5a.md §7.5, §10.3, Revisions 6-8): the payload fields and the deviation card under `local_only`.

Hermetic: `gate_card` and `scheduler_payload` are pure."""
from datetime import UTC, datetime

from ds_agents.engine import gates
from ds_agents.engine.actions import OpenGate
from ds_agents.engine.gates import DeviationBody, GatePayload, PlanBody, ReviewBody, payload_sha256
from ds_agents.engine.state import gate_id
from ds_agents.gateway.gate_cards import gate_card
from ds_agents.plan.ir import Hypothesis, Preregistration
from tests.engine.test_schedule import RUN, mk_plan, mk_step

SENTINEL = "ZQX-SENTINEL-41"
WITHHELD_P = "proposed withheld: data_policy local_only"
WITHHELD_L = "locked withheld: data_policy local_only"


def card_text(payload: GatePayload) -> str:
    card = gate_card(42, gate_id(RUN, "d"), payload, payload_sha256(payload), chat_key=bytes(32), default_action="reject",
                     deadline_at=datetime(2026, 11, 8, 12, tzinfo=UTC), console=False)
    return card.text


def payload_of(**flags) -> GatePayload:
    body = DeviationBody(locked="cust_00123 ZQX-SENTINEL-41", proposed="ZQX-SENTINEL-41 alice@example.com",
                         reason="reason withheld: data_policy local_only", **flags)
    return GatePayload(kind="deviation", title="Deviation: cv_scheme", prompt="Step s asks to change cv_scheme.", run_id=RUN,
                       revision=1, step_id="t.a", body=body)


def test_new_fields_are_defaulted_so_a_stored_payload_without_them_validates():
    assert DeviationBody(locked=1, proposed=2, reason="r").model_dump(mode="json") == {
        "kind": "deviation", "locked": 1, "proposed": 2, "reason": "r", "field": "*",
        "proposed_withheld": False, "locked_withheld": False}
    assert ReviewBody().findings == () and PlanBody(steps=(), side_effects=(), budget_usd=0).critic_status is None
    old = {"kind": "deviation", "locked": 1, "proposed": 2, "reason": "r"}
    assert DeviationBody.model_validate(old).field == "*"


def test_withheld_flags_keep_the_real_values_in_the_payload_and_hide_them_on_the_card():
    payload = payload_of(proposed_withheld=True, locked_withheld=True)
    assert payload.body.proposed == "ZQX-SENTINEL-41 alice@example.com"           # the journal keeps the value
    text = card_text(payload)
    assert WITHHELD_P in text and WITHHELD_L in text
    assert SENTINEL not in text and "alice@" not in text and "cust_00123" not in text


def test_one_flag_hides_one_side_and_no_flag_prints_both():
    only_p = card_text(payload_of(proposed_withheld=True))
    assert WITHHELD_P in only_p and WITHHELD_L not in only_p and "cust_00123" in only_p and "alice@" not in only_p
    plain = card_text(payload_of())
    assert WITHHELD_P not in plain and WITHHELD_L not in plain and "cust_00123" in plain and "alice@example.com" in plain


def test_scheduler_deviation_payload_carries_no_preregistration():
    hyp = Hypothesis(id="H1", claim=SENTINEL, family="welch_t")
    prereg = Preregistration(primary_metric="m", hypotheses=(hyp,), cv_scheme=SENTINEL)
    plan = mk_plan(mk_step("t.a"), prereg=prereg).model_copy(update={"data_policy": "local_only"})
    prompt = "cv_scheme: withheld -> withheld"
    action = OpenGate(gate_id=gate_id(RUN, "dev"), gate_kind="deviation", step_id="t.a", revision=1, attempt=None, when="before",
                      default_action="reject", timeout_s=None, prompt=prompt)
    payload = gates.scheduler_payload(action, plan)
    assert payload.body.locked is None and payload.body.proposed is None and payload.body.reason == prompt
    assert SENTINEL not in card_text(payload) and SENTINEL not in payload.model_dump_json()


def test_scheduler_deviation_reason_is_cut_to_500():
    plan = mk_plan(mk_step("t.a"))
    action = OpenGate(gate_id=gate_id(RUN, "dev"), gate_kind="deviation", step_id="t.a", revision=1, attempt=None, when="before",
                      default_action="reject", timeout_s=None, prompt="x" * 900)
    assert gates.scheduler_payload(action, plan).body.reason == "x" * 500


def test_a_scheduler_deviation_gate_has_a_fixed_title_with_or_without_a_lock_step():
    """Revision 11 (3): a deviation gate without a lock step was titled `Report`, the report gate's title."""
    plan = mk_plan(mk_step("t.a"))

    def payload(kind, step):
        action = OpenGate(gate_id=gate_id(RUN, kind), gate_kind=kind, step_id=step, revision=1, attempt=None, when="run",
                          default_action="reject", timeout_s=None, prompt="p")
        return gates.scheduler_payload(action, plan)

    assert payload("deviation", None).title == payload("deviation", "t.a").title == "Deviation from the locked pre-registration"
    assert payload("report", None).title == "Report"
