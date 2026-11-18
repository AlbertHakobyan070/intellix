"""Cards (docs/contracts/M2a.md §8): the progress-card golden, the fold's tolerance, fitting to Telegram's limit and §8.5's cards.

`contracts/golden/progress_card.v1.json` was written by hand from §8.3 (its `source` says so); a failing case is a bug in
`cards.py` or in the contract, never a reason to edit the golden."""
import json
import os
import re
from decimal import Decimal
from pathlib import Path

import pytest

from ds_agents.gateway.cards import (
    MAX_STEPS,
    CardEvent,
    CardState,
    RunView,
    card_sha,
    cut_text,
    fold,
    notice,
    problem_card,
    render_progress,
    result_t0_card,
    result_t1_card,
    t1_accepted_card,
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


# --- T1 cards (M4b §8; M4-9) ------------------------------------------------------------------------------------------------

GOLDEN_T1 = Path(__file__).resolve().parents[2] / "contracts" / "golden" / "result_t1_card.v1.json"
RUN_A = "run_01JD0000000000000000QX7Q2K"
RUN_B = "run_01JD0000000000000000AB9ZZZ"
REPORT_NOTE = "… (full report in Files)"
BANNERS = ("checks_not_run:repro.seeded,stat.effect_ci_present", "numbers_untraced:1")


def _report(n: int) -> str:
    """A report of about n characters in sentences of known length, each ending `. `."""
    sentence = "The mean difference B minus A is 1.64 with a 95 % CI of 0.31 to 2.97. "
    return (sentence * (n // len(sentence) + 1))[:n]


def t1_cases() -> list[dict]:
    done = RunView(RUN_A, "Is the mean of A different from B", "T1", "completed")
    folder = f"workspace\\projects\\chat\\runs\\{RUN_A}\\"
    out = []
    for name, kwargs in (
            ("with_report_folder_and_banners", dict(text="Result: B is higher by 1.64 (p = 0.027).", folder=folder,
                                                    degradations=BANNERS)),
            ("local_only_no_text", dict(text=None, folder=folder, degradations=("not_reviewed",))),
            ("not_published_yet", dict(text="Result: see below.", folder=None, degradations=("publish_failing",)))):
        card = result_t1_card(42, done, reply_to_message_id=9, **kwargs)
        out.append({"name": name, "run": {"id": done.id, "title": done.title, "tier": done.tier, "status": done.status},
                    "args": kwargs | {"degradations": list(kwargs["degradations"])}, "text": card.text,
                    "track": card.track.model_dump(mode="json", exclude_none=True)})
    run = RunView(RUN_A, "Is the mean of A different from B", "T1", "running")
    card = t1_accepted_card(42, run, cookbook="stats.hypothesis_test", budget_usd=0.25, eta_p50_s=120, eta_p80_s=300,
                            reply_to_message_id=9)
    out.append({"name": "accepted", "run": {"id": run.id, "title": run.title, "tier": run.tier, "status": run.status},
                "args": {"cookbook": "stats.hypothesis_test", "budget_usd": 0.25, "eta_p50_s": 120, "eta_p80_s": 300},
                "text": card.text, "track": card.track.model_dump(mode="json", exclude_none=True)})
    return out


def test_the_t1_card_golden_is_the_builders_output():
    if os.environ.get("DSA_WRITE_SCHEMAS") == "1":
        GOLDEN_T1.write_bytes((json.dumps({
            "source": "docs/contracts/M4b.md section 8. The result card of a T1 run (report text, folder, banners; local_only "
                      "without text; not yet published) and the accepted notice. Written by DSA_WRITE_SCHEMAS=1 from "
                      "gateway/cards.py and read through against section 8.", "cases": t1_cases()},
                                         indent=1, ensure_ascii=True) + "\n").encode("ascii"))
    assert json.loads(GOLDEN_T1.read_text(encoding="utf-8"))["cases"] == json.loads(json.dumps(t1_cases()))


def test_the_t1_golden_cards_have_the_layout_of_section_8():
    cases = {c["name"]: c for c in json.loads(GOLDEN_T1.read_text(encoding="utf-8"))["cases"]}
    full = cases["with_report_folder_and_banners"]["text"].splitlines()
    assert full[0] == "#QX7Q2K · rev 2" and full[1] == "✅ Is the mean of A different from B · T1 · done"
    assert full[3] == "Result: B is higher by 1.64 (p = 0.027)."
    assert full[5].startswith("Files: workspace\\projects\\chat\\runs\\") and full[5].endswith("\\")
    assert full[6:] == [f"⚠️ {b}" for b in BANNERS]
    assert cases["accepted"]["text"].splitlines() == [
        "#QX7Q2K · rev 2", "🔄 Is the mean of A different from B", "Quick task: stats.hypothesis_test",
        "ETA ~2 min–5 min (rough estimate, cookbook prior)", "Budget cap $0.25"]


def test_the_headers_of_two_runs_with_the_same_goal_differ_on_every_t1_card():
    for make in (lambda run: result_t1_card(42, run, text="t", folder=None, degradations=()),
                 lambda run: t1_accepted_card(42, run, cookbook="c", budget_usd=0.25, eta_p50_s=None, eta_p80_s=None)):
        first = make(RunView(RUN_A, "same goal", "T1", "running")).text.splitlines()
        second = make(RunView(RUN_B, "same goal", "T1", "running")).text.splitlines()
        assert first[0] != second[0] and first[1:] == second[1:]
        assert first[0].startswith("#QX7Q2K") and second[0].startswith("#AB9ZZZ")


def test_the_accepted_notice_says_eta_unknown_without_a_prior_and_shows_the_budget_as_a_cap():
    run = RunView(RUN_A, "t", "T1", "running")
    for p50, p80 in ((None, None), (None, 5.0), (3.0, None)):
        text = t1_accepted_card(42, run, cookbook="viz.chart", budget_usd=0.25, eta_p50_s=p50, eta_p80_s=p80).text
        assert "ETA unknown" in text and "rough estimate" not in text and text.endswith("Budget cap $0.25")
    card = t1_accepted_card(42, run, cookbook="viz.chart", budget_usd=1.5, eta_p50_s=59.5, eta_p80_s=3570, reply_to_message_id=4)
    assert "ETA ~1 min–1 h" in card.text and card.text.endswith("Budget cap $1.50")
    assert card.track.kind == "notice" and card.track.run_id == RUN_A and card.reply_to_message_id == 4


def test_cut_text_keeps_a_short_text_whole_and_marks_a_cut():
    assert cut_text("a short report.", 1500) == "a short report."
    assert cut_text("x" * 1500, 1500) == "x" * 1500
    out = cut_text(_report(1600), 1500)
    assert out.endswith("\n" + REPORT_NOTE) and out != _report(1600)


def test_cut_text_never_splits_a_p_value_whose_digits_straddle_the_limit():
    prefix = "Sentence one is complete. " * 57                                 # 1,482 characters of whole sentences
    text = (prefix + "We found p = 0.0412 in total. " + "Tail words follow here. " * 20)[:1600]
    start = text.index("0.0412")
    assert len(text) == 1600 and start < 1500 <= start + len("0.0412")           # character 1,500 is inside the number
    out = cut_text(text, 1500).removesuffix("\n" + REPORT_NOTE)
    assert "0.0412" in out or ("0.04" not in out and not out.endswith(("0.", "p =", "p")))    # whole, or its sentence is gone
    assert out == prefix.rstrip()                                              # here its sentence is dropped, never half of it
    kept = cut_text(text, start + 40).removesuffix("\n" + REPORT_NOTE)         # a limit past the sentence keeps the number whole
    assert "p = 0.0412 in total." in kept


def test_cut_text_prefers_the_last_paragraph_or_sentence_boundary_before_the_limit():
    text = "First paragraph, one sentence.\n\nSecond paragraph starts here and runs on and on without any stop at all"
    out = cut_text(text, 70)
    assert out == "First paragraph, one sentence.\n" + REPORT_NOTE
    two = "One. Two. Three is longer than the rest of this text so it runs on"
    assert cut_text(two, 25) == "One. Two.\n" + REPORT_NOTE


def test_cut_text_without_a_boundary_cuts_at_the_last_whitespace_before_the_limit():
    text = " ".join(f"w{i:03d}" for i in range(400))                               # 1,999 characters, no sentence boundary
    assert len(text) > 1600
    out = cut_text(text[:1600], 1500)
    body = out.removesuffix("\n" + REPORT_NOTE)
    assert out.endswith(REPORT_NOTE) and len(body) <= 1500 and body == text[: len(body)]
    assert text[len(body)] == " " and body.split()[-1] == f"w{len(body.split()) - 1:03d}"      # the last word is whole
    assert len(body) >= 1500 - 5


def test_cut_text_never_cuts_inside_a_token_even_when_no_whitespace_fits():
    assert cut_text("x" * 2000, 1500) == REPORT_NOTE
    assert cut_text("word " + "y" * 2000, 100) == "word\n" + REPORT_NOTE


def test_the_result_card_puts_the_banners_after_the_cut_and_not_in_its_count():
    text = cut_text(_report(1600), 1500)
    card = result_t1_card(42, RunView(RUN_A, "t", "T1", "completed"), text=text, folder="workspace\\projects\\p\\runs\\r\\",
                          degradations=BANNERS)
    assert card.text.index(REPORT_NOTE) < card.text.index("Files:") < card.text.index(BANNERS[0])
    for banner in BANNERS:
        assert card.text.count(banner) == 1
    assert card.text.endswith(f"⚠️ {BANNERS[1]}") and tg_len(card.text) <= TG_LIMIT
    assert len(text.removesuffix("\n" + REPORT_NOTE)) <= 1500


def test_the_result_card_lists_each_banner_once_even_if_the_caller_repeats_it_and_holds_no_limitations_block():
    card = result_t1_card(42, RunView(RUN_A, "t", "T1", "completed"), text="Body.", folder=None,
                          degradations=("not_reviewed", "not_reviewed", "disk_low"))
    assert card.text.count("not_reviewed") == 1 and card.text.count("disk_low") == 1
    assert "Files: not published yet" in card.text          # the §6.4 block's exclusion is the publisher's job (blocker B5)


def test_a_trim_forced_by_the_banners_never_cuts_inside_a_number():
    report = "Arm B mean was 12.3456 and arm A mean was 10.7014; Welch t gave p = 0.0412 with Hedges g = 0.6912. " * 20
    banners = tuple(f"method_tie:{'x' * 130}_{i}" for i in range(22)) + ("a_banner",)
    card = result_t1_card(42, RunView(RUN_A, "t", "T1", "completed"), text=cut_text(report, 1500), folder="workspace\\p\\",
                          degradations=banners)
    assert tg_len(card.text) <= TG_LIMIT and all(f"⚠️ {b}" in card.text for b in banners)
    numbers = set(re.findall(r"\d+\.\d+", report))
    for token in re.findall(r"\d+\.\d+", card.text.split("Files:")[0].split("\n", 2)[2]):
        assert token in numbers


def test_a_local_only_card_has_no_report_text_only_header_status_banners_and_folder():
    card = result_t1_card(42, RunView(RUN_A, "t", "T1", "completed"), text=None, folder="workspace\\projects\\p\\runs\\r\\",
                          degradations=("not_reviewed",))
    assert card.text.splitlines() == ["#QX7Q2K · rev 2", "✅ t · T1 · done", "", "Files: workspace\\projects\\p\\runs\\r\\",
                                      "⚠️ not_reviewed"]
    assert card.track.kind == "result" and card.track.run_id == RUN_A


def test_the_files_line_names_the_published_files_kept_on_the_pc_under_redacted():
    # the lead's security fix of 2026-11-17 (round 4, ruling 2): under redacted the publisher sends no file; the card counts them
    run, folder = RunView(RUN_A, "t", "T1", "completed"), "workspace\\projects\\p\\runs\\r\\"
    lines = result_t1_card(42, run, text="Body.", folder=folder, degradations=("not_reviewed",), kept=5).text.splitlines()
    assert lines[-2:] == ["Files: workspace\\projects\\p\\runs\\r\\ (kept on the PC under redacted: 5 files)", "⚠️ not_reviewed"]
    one = result_t1_card(42, run, text=None, folder=folder, degradations=(), kept=1).text
    assert one.endswith("Files: workspace\\projects\\p\\runs\\r\\ (kept on the PC under redacted: 1 file)")
    plain = result_t1_card(42, run, text="Body.", folder=folder, degradations=())
    assert result_t1_card(42, run, text="Body.", folder=folder, degradations=(), kept=0) == plain
    assert plain.text.endswith(f"Files: {folder}")


def test_a_huge_text_gives_way_but_the_folder_and_every_banner_stay():
    banners = tuple(f"method_tie:choice_{i}" for i in range(30))
    card = result_t1_card(42, RunView(RUN_A, "t", "T1", "completed"), text="word " * 4000, folder="workspace\\p\\",
                          degradations=banners)
    assert tg_len(card.text) <= TG_LIMIT and REPORT_NOTE in card.text          # re-cut at a token boundary, with the report note
    assert all(f"⚠️ {b}" in card.text for b in banners) and "Files: workspace\\p\\" in card.text


def test_a_very_long_text_is_trimmed_in_linear_time_to_the_same_cut():
    import time
    banners = tuple(f"method_tie:choice_{i}" for i in range(30))
    start = time.monotonic()
    card = result_t1_card(42, RunView(RUN_A, "t", "T1", "completed"), text="word " * 100_000, folder="workspace\\p\\",
                          degradations=banners)
    assert time.monotonic() - start < 5
    assert tg_len(card.text) <= TG_LIMIT and REPORT_NOTE in card.text and all(f"⚠️ {b}" in card.text for b in banners)


def test_cut_text_never_ends_on_a_bare_list_number():
    text = "Result\n\nIntro line here\n1. Mean difference 1.64 with CI 0.31 to 2.97 and more words"
    out = cut_text(text, 30)
    assert out == "Result\n\nIntro line here\n" + REPORT_NOTE
    assert cut_text("Intro line\n2. Next item continues here and on", 14) == "Intro line\n" + REPORT_NOTE
    assert cut_text("1. Item text goes on and on and on", 3) == REPORT_NOTE
    assert cut_text("A sentence. And one more, longer than the limit", 20) == "A sentence.\n" + REPORT_NOTE


def test_the_result_card_scrubs_secret_shaped_text():
    secret = "sk-ant-api03-abcdefghijklmnopqrstuvwxyz0123456789"
    card = result_t1_card(42, RunView(RUN_A, "t", "T1", "completed"), text=f"key {secret}", folder=None, degradations=())
    assert secret not in card.text


def test_a_queued_step_runs_again_once_it_has_its_slot():                 # M2b §8.5: step.slot_acquired folds to running
    start = [{"seq": 1, "kind": "step.started", "step_id": "answer", "attempt": 1},
             {"seq": 2, "kind": "step.queued", "step_id": "answer", "attempt": 1, "data": {"reason": "global_slot"}}]
    queued = folded(RUN, start)
    acquired = folded(RUN, [*start, {"seq": 3, "kind": "step.slot_acquired", "step_id": "answer", "attempt": 1}])
    assert [c.state for _, c in queued.steps] == ["queued"]
    assert [c.state for _, c in acquired.steps] == ["running"]
