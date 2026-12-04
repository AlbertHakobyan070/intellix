"""M4b Revision 31 F1 (the lead's ruling R1, 2026-11-26): a plan gate card prints one line per `PlanBody.notes` entry, before
the steps, with and without the console, under every data policy (a note is platform text); no notes, no line."""
from __future__ import annotations

import pytest

from ds_agents.engine.gates import GatePayload, PlanBody, PlanStepLine
from ds_agents.gateway.gate_cards import chat_payload, gate_card

RUN = "run_01JCX8Z4M6Q9R2T5V7W0Y3A1BD"
GATE = "gate_01JCX8Z4M6Q9R2T5V7W0Y3A1BD"
K_CHAT = bytes(range(32))
NOTE = "Planned (T2): this request needs claims written by the planner"


def payload(notes=()) -> GatePayload:
    body = PlanBody(steps=(PlanStepLine(id="math.derive_verify.verify", title="Verify", level="L1", usd=0.5),), side_effects=(),
                    budget_usd=0.8, cookbooks=("math.derive_verify",), notes=notes)
    return GatePayload(kind="plan", title="Plan: derive and verify", prompt="Revision 2 awaits", run_id=RUN, revision=2,
                       step_id=None, body=body)


def card(p: GatePayload, *, console: bool) -> list[str]:
    return gate_card(1, GATE, p, "a" * 64, chat_key=K_CHAT, default_action="reject", deadline_at=None, console=console
                     ).text.splitlines()


@pytest.mark.parametrize("console", [False, True])
@pytest.mark.parametrize("policy", ["cloud_ok", "redacted", "local_only"])
def test_each_note_is_one_line_before_the_steps(console, policy):
    lines = card(chat_payload(payload((NOTE, "second note")), policy), console=console)
    assert lines.count(NOTE) == 1 and lines.count("second note") == 1
    assert lines.index(NOTE) < lines.index("second note") < lines.index("Steps:")


DIFF = 'param math.derive_verify: null -> {"claims": [{"id": "c1", "kind": "derivative", "expr": "sin(x)", "claimed": "cos(x)"}]}'
POINTER = "Changed values: on the PC (not sent to Telegram), data_policy {}"


@pytest.mark.parametrize("policy", ["redacted", "local_only"])
def test_a_masked_diff_under_notes_says_where_the_values_are(policy):     # review finding (gate_cards.py:329)
    p = payload((NOTE,))
    lines = card(chat_payload(p.model_copy(update={"body": p.body.model_copy(update={"diff": (DIFF,)})}), policy), console=True)
    assert " • param math.derive_verify changed" in lines and "sin(x)" not in "\n".join(lines)
    assert lines.index(NOTE) < lines.index(POINTER.format(policy)) < lines.index("Steps:")


@pytest.mark.parametrize(("policy", "notes", "diff", "pointer"), [
    ("redacted", (), (DIFF,), True),            # M4b Rev 32 F1b.2: a masked line points at the PC, whatever the notes
    ("local_only", (), (DIFF,), True),
    ("redacted", (NOTE,), (), False),           # nothing masked
    ("cloud_ok", (NOTE,), (DIFF,), False)])     # cloud_ok cards are unchanged
def test_the_pointer_follows_a_masked_line_only(policy, notes, diff, pointer):
    p = payload(notes)
    p = p.model_copy(update={"body": p.body.model_copy(update={"diff": diff})})
    lines = card(chat_payload(p, policy), console=True)
    assert (POINTER.format(policy) in lines) is pointer
    assert pointer or not [line for line in lines if line.startswith("Changed values:")]


@pytest.mark.parametrize("console", [False, True])
def test_no_notes_no_line(console):                 # the gate_card golden pins the rest of a card without notes
    assert NOTE not in "\n".join(card(payload(), console=console))
