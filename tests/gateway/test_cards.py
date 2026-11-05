"""Cards (docs/contracts/M2a.md §8): the progress-card golden, the fold's tolerance, fitting to Telegram's limit and §8.5's cards.

`contracts/golden/progress_card.v1.json` was written by hand from §8.3 (its `source` says so); a failing case is a bug in
`cards.py` or in the contract, never a reason to edit the golden."""
import json
from decimal import Decimal
from pathlib import Path

import pytest

from ds_agents.gateway.cards import (
    MAX_STEPS,
    CardEvent,
    CardState,
    RunView,
    card_sha,
    fold,
    notice,
    problem_card,
    render_progress,
    result_t0_card,
)
from ds_agents.payloads import TG_LIMIT, Button, tg_len
from ds_agents.plan.canonical import digest

GOLDEN = json.loads((Path(__file__).resolve().parents[2] / "contracts" / "golden" / "progress_card.v1.json")
                    .read_text(encoding="utf-8"))["cases"]
RUN = "run_01JD0000000000000000000009"
CONSOLE = "https://console.example.com"


def folded(run_id, events):
    state = CardState.empty(run_id)
    for e in events:
        state = fold(state, CardEvent(e["seq"], e["kind"], e.get("step_id"), e.get("attempt"), e.get("data")))
    return state


def dump(buttons):
    return [[b.model_dump(mode="json", exclude_none=True) for b in row] for row in buttons]


@pytest.mark.parametrize("case", GOLDEN, ids=[c["name"] for c in GOLDEN])
def test_the_progress_card_golden(case):
    run = RunView(**case["run"])
    spend = None if case["spend_usd"] is None else Decimal(case["spend_usd"])
    card = render_progress(run, folded(run.id, case["events"]), spend, console_url=case["console_url"])
    assert card.text == case["text"]
    assert dump(card.buttons) == case["buttons"]
    assert card.sha256 == case["sha256"] == digest({"text": case["text"], "buttons": case["buttons"]})


def test_the_golden_holds_the_cases_the_contract_names():
    names = {c["name"] for c in GOLDEN}
    assert {"t0_created", "t0_answered", "three_steps_retry_degradation_gate_eta", "draining", "failed_reason_scrubbed",
            "twenty_five_steps", "unicode_title_cancelled_resumable"} <= names
    spends = {c["spend_usd"] for c in GOLDEN}
    assert {"0.004", "0.005", "0.165"} <= spends
    etas = {(e["data"]["p50_s"], e["data"]["p80_s"]) for c in GOLDEN for e in c["events"] if e["kind"] == "eta.updated"}
    assert {59.5, 150, 3570, 7170} <= {v for pair in etas for v in pair}


def test_the_fold_reads_the_events_seq_and_skips_what_it_does_not_know():
    state = folded(RUN, [{"seq": 4, "kind": "llm.call", "data": {"usd": 1}},
                         {"seq": 5, "kind": "step.progress", "data": {"note": 12}},           # a note of the wrong type
                         {"seq": 6, "kind": "eta.updated", "data": {"p50_s": "soon", "p80_s": 10}},
                         {"seq": 7, "kind": "eta.updated", "data": {"p50_s": True, "p80_s": 10}},
                         {"seq": 8, "kind": "run.cancelled", "data": {"resumable": "yes"}},
                         {"seq": 9, "kind": "step.started"},                                  # no step_id
                         {"seq": 10, "kind": "gate.decided", "step_id": "never_waited"}])
    assert state == CardState(run_id=RUN, seq=10)


def test_a_wait_that_ends_goes_back_to_the_state_before_it_and_a_wait_end_without_a_wait_changes_nothing():
    state = folded(RUN, [{"seq": 1, "kind": "step.queued", "step_id": "a"},
                         {"seq": 2, "kind": "gate.opened", "step_id": "a"},
                         {"seq": 3, "kind": "question.answered", "step_id": "a"},           # not a question wait
                         {"seq": 4, "kind": "gate.expired", "step_id": "a"}])
    assert dict(state.steps)["a"].state == "queued"
    card = render_progress(RunView(RUN, "t", "T1", "running"), state, None, console_url=None)
    assert "⏳ a (queued)" in card.text.splitlines()


def test_a_step_event_without_attempt_keeps_the_attempt_and_a_step_with_more_than_twenty_shows_the_newest_twenty():
    events = [{"seq": 1, "kind": "step.started", "step_id": "a", "attempt": 3},
              {"seq": 2, "kind": "step.completed", "step_id": "a"}]
    assert dict(folded(RUN, events).steps)["a"].attempt == 3
    many = [{"seq": i, "kind": "step.ready", "step_id": f"x{i}"} for i in range(1, MAX_STEPS + 3)]
    lines = render_progress(RunView(RUN, "t", "T1", "running"), folded(RUN, many), None, console_url=None).text.splitlines()
    assert lines[2] == "⏳ x3" and lines[-1] == "… and 2 more steps"


def test_a_card_too_long_for_telegram_is_cut_and_keeps_its_console_button():
    state = folded(RUN, [{"seq": i, "kind": "step.started", "step_id": "s" * 60 + f"{i:02d}", "attempt": 2,
                          "data": {"degradation": "😀" * 150}} for i in range(1, 25)])
    card = render_progress(RunView(RUN, "😀" * 200, "T2", "running"), state, None, console_url=CONSOLE)
    assert tg_len(card.text) <= TG_LIMIT and card.text.endswith("\n…(cut)")
    assert card.buttons[0][-1].web_app_url == f"{CONSOLE}/#/runs/{RUN}"
    assert card.sha256 == card_sha(card.text, card.buttons)


def test_the_title_and_the_note_are_cut_in_characters_and_a_terminal_run_shows_no_eta_or_note():
    state = folded(RUN, [{"seq": 1, "kind": "step.progress", "data": {"note": "n" * 200}},
                         {"seq": 2, "kind": "eta.updated", "data": {"p50_s": 10, "p80_s": 20, "basis": "history", "n": 4}}])
    running = render_progress(RunView(RUN, "t" * 100, "T1", "running"), state, Decimal("1.5"), console_url=None).text.splitlines()
    assert running[0] == "🔄 " + "t" * 79 + "…"
    assert running[-2] == "ETA 10 s–20 s (from 4 past runs) · spend $1.50" and running[-1] == "Last: " + "n" * 139 + "…"
    done = render_progress(RunView(RUN, "t", "T1", "completed"), state, Decimal("1.5"), console_url=None).text.splitlines()
    assert done[-1] == "spend $1.50" and not any(line.startswith(("ETA", "Last:")) for line in done)


def test_an_unknown_eta_basis_shows_no_parenthesis_and_a_paused_run_has_cancel_and_continue():
    state = folded(RUN, [{"seq": 1, "kind": "eta.updated", "data": {"p50_s": 10, "p80_s": 20, "basis": "guess"}}])
    card = render_progress(RunView(RUN, "t", "T1", "paused"), state, None, console_url=None)
    assert card.text.splitlines()[-1] == "ETA 10 s–20 s"
    assert [b.text for b in card.buttons[0]] == ["⏹ Cancel", "▶ Continue"]


def test_a_cancelled_run_that_cannot_resume_has_no_button_and_rendering_is_deterministic():
    state = folded(RUN, [{"seq": 1, "kind": "run.cancelled", "data": {"resumable": False}}])
    first = render_progress(RunView(RUN, "t", "T1", "cancelled"), state, None, console_url=None)
    assert first.buttons == () and first == render_progress(RunView(RUN, "t", "T1", "cancelled"), state, None, console_url=None)


def test_notice_is_scrubbed_and_cut():
    send = notice(42, "token Bearer " + "A" * 20 + " " + "x" * 5000, reply_to_message_id=7)
    assert "Bearer [redacted]" in send.text and tg_len(send.text) <= TG_LIMIT and send.reply_to_message_id == 7
    assert send.track is None


def test_problem_cards():
    run = RunView(RUN, "Sales model", "T2", "failed")
    failed = problem_card(42, run, kind="failed", detail="d" * 1200, console_url=CONSOLE)
    assert failed.text == "❌ Sales model (…000009) failed.\n" + "d" * 999 + "…"
    assert [b.text for b in failed.buttons[0]] == ["Open in console"]
    assert failed.track.kind == "problem" and failed.track.run_id == RUN
    quota = problem_card(42, run, kind="paused_quota", detail="ignored", console_url=None)
    assert quota.text == ("⏸ Sales model (…000009) is paused: every provider is out of quota. It resumes when quota returns.")
    assert quota.buttons == ((Button(text="▶ Continue", callback_data=f"run:continue:{RUN}"),),)


def test_the_t0_result_keeps_its_route_label_when_the_answer_is_cut():
    run = RunView(RUN, "q", "T0", "completed")
    card = result_t0_card(42, run, answer="😀" * 3000, route_label="cheap · gpt-small", console_url=CONSOLE,
                          reply_to_message_id=3)
    assert card.text.endswith("\n…(cut)\n\n— cheap · gpt-small") and tg_len(card.text) <= TG_LIMIT
    assert card.track.kind == "result" and card.reply_to_message_id == 3 and card.buttons[0][0].text == "Open in console"
    short = result_t0_card(42, run, answer="42.", route_label="local", console_url=None)
    assert short.text == "42.\n\n— local" and short.buttons == ()


def test_a_queued_step_runs_again_once_it_has_its_slot():                 # M2b §8.5: step.slot_acquired folds to running
    start = [{"seq": 1, "kind": "step.started", "step_id": "answer", "attempt": 1},
             {"seq": 2, "kind": "step.queued", "step_id": "answer", "attempt": 1, "data": {"reason": "global_slot"}}]
    queued = folded(RUN, start)
    acquired = folded(RUN, [*start, {"seq": 3, "kind": "step.slot_acquired", "step_id": "answer", "attempt": 1}])
    assert [c.state for _, c in queued.steps] == ["queued"]
    assert [c.state for _, c in acquired.steps] == ["running"]
