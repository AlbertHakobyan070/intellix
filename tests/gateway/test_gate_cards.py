"""Gate and question cards, callbacks and the reply route (docs/contracts/M3b.md §10; M3-6 acceptance: Cards, Binding).

The builders are pure, so their goldens (`contracts/golden/gate_card.v1.json`, `question_card.v1.json`) are exact.
DSA_WRITE_SCHEMAS=1
rewrites them from the builders; the cases were then read through by eye against §10.1 (the goldens are not independent of the
code, which is the only difference from M2a's hand-written progress goldens). The callbacks and replies run on a real PTB
`Application` over the fake Bot API with a fake store; the SQL reads run under `SET ROLE dsa_gateway`.

The buttons' keyed tag (docs/contracts/M7.md §16 item 31): the gate golden is written under one fixed test k_chat, `K_CHAT`,
which it records as its top-level "k_chat" (R8-7); every other key here is random per test session and never written down."""
import dataclasses
import hashlib
import hmac
import inspect
import json
import os
import re
import secrets
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import get_args

import pytest
from psycopg_pool import AsyncConnectionPool
from pydantic import TypeAdapter
from telegram import Update
from telegram.ext import Application

from ds_agents import tag_key
from ds_agents.engine import schedule
from ds_agents.engine.gates import (
    ChoiceBody,
    ChoiceOption,
    DeviationBody,
    GatePayload,
    L2Body,
    L3Body,
    L4Body,
    PhaseBody,
    PlanBody,
    PlanStepLine,
    ReportBody,
    ReviewBody,
    WriteLine,
    payload_sha256,
)
from ds_agents.engine.program import Explain, ParamAsk, QuestionAnswer, QuestionAsk, QuestionItem, StepFailedAsk
from ds_agents.engine.state import Failure, gate_id, question_id
from ds_agents.gateway import gate_cards, handlers
from ds_agents.gateway.config import GatewayConfig, GatewayConfigError
from ds_agents.gateway.gate_cards import (
    FAILURE_WORDS,
    AssignmentSyntax,
    GateCardRow,
    QuestionCardRow,
    TrackedCard,
    chat_tag,
    console_configured,
    failure_sentence,
    gate_card,
    gate_restored_edit,
    gate_settled_edit,
    option_label,
    parse_assignments,
    question_card,
    question_hidden_edit,
    question_settled_edit,
    run_header,
)
from ds_agents.gateway.handlers import Deps, register
from ds_agents.payloads import CALLBACK_DATA, TG_LIMIT, cut_chars, tg_len
from tests.gateway.fakebot import OWNER_ID, TOKEN, FakeBotApi, callback_update, make_bot, message_update

ROOT = Path(__file__).resolve().parents[2]
GOLDEN_GATES = ROOT / "contracts" / "golden" / "gate_card.v1.json"
GOLDEN_QUESTIONS = ROOT / "contracts" / "golden" / "question_card.v1.json"
RUN = "run_01JCX8Z4M6Q9R2T5V7W0Y3A1BD"
CHAT = 4242
DEADLINE = datetime(2026, 11, 8, 12, 0, tzinfo=UTC)
K_CHAT = bytes(range(32))               # the gate golden's one fixed test k_chat, recorded as its "k_chat" (M7 §16.31, R8-7)
TAG_KEY = secrets.token_bytes(32)       # the `bot` fixture's DSA_TAG_KEY bytes: random per session, never written down


def _base(kind: str, body, *, step_id="stats.ab_test.fit", title="Fit the model") -> GatePayload:
    return GatePayload(kind=kind, title=title, prompt=f"Prompt of the {kind} gate", run_id=RUN, revision=2, step_id=step_id,
                       body=body)


def samples() -> dict[str, tuple[GatePayload, str]]:
    """One payload per kind, with the default action its card states."""
    plan = PlanBody(steps=(PlanStepLine(id="stats.ab_test.profile", title="Profile", level="L1", usd=0.05, eta_s=120.0),
                           PlanStepLine(id="stats.ab_test.fit", title="Fit", level="L2", usd=1.5)),
                    side_effects=("L2 stats.ab_test.fit: sandbox.exec",), budget_usd=2.0, eta_s=600.0,
                    critic_notes=("alpha is unusually loose",), diff=("param stats.ab_test.alpha: 0.05 -> 0.01",),
                    cookbooks=("stats.ab_test",))
    return {
        "plan": (_base("plan", plan, step_id=None, title="Plan: compare the arms"), "reject"),
        "approve_l2": (_base("approve_l2", L2Body(target="Noetrix lookup", purpose="Fetch two sources", usd=0.2)), "reject"),
        "approve_l3": (_base("approve_l3", L3Body(writes=(WriteLine(target="warehouse.sales", rows=1200, files=None),
                                                         WriteLine(target="reports/q3.md", files=1)))), "reject"),
        "confirm_l4": (_base("confirm_l4", L4Body(objects=("DROP TABLE warehouse.sales_2025", "TRUNCATE staging.events"))),
                       "reject"),
        "review": (_base("review", ReviewBody()), "approve"),
        "deviation": (_base("deviation", DeviationBody(locked={"alpha": 0.05}, proposed={"alpha": 0.1}, reason="power too low")),
                      "reject"),
        "method_choice": (_base("method_choice", ChoiceBody(
            options=(ChoiceOption(id="welch", label="Welch t-test", why_not=""),
                     ChoiceOption(id="mann_whitney", label="Mann-Whitney U", why_not="ties are frequent")),
            default_option="welch")), "choose_default"),
        "report": (_base("report", ReportBody(preview="Arm B wins by 3.1 points", cut_numbers=("a p-value with no source",),
                                              conflicts=()), step_id=None, title="Report"), "approve"),
        "phase": (_base("phase", PhaseBody(summary="Exploration is done", next_phase="confirmatory analysis")), "approve"),
    }


def _gid(kind: str) -> str:
    return gate_id(RUN, f"card:{kind}")


def dump(buttons) -> list:
    return [[b.model_dump(mode="json", exclude_none=True) for b in row] for row in buttons]


def gate_case(kind: str) -> dict:
    payload, default = samples()[kind]
    sha = payload_sha256(payload)
    deadline = None if kind in ("plan", "phase", "report") else DEADLINE
    card = gate_card(CHAT, _gid(kind), payload, sha, chat_key=K_CHAT, default_action=default, deadline_at=deadline,
                     reply_to_message_id=7, console=False)
    settled = gate_settled_edit(_gid(kind), payload, "approved", "owner:4242", console=False)
    shown = gate_card(CHAT, _gid(kind), payload, sha, chat_key=K_CHAT, default_action=default, deadline_at=deadline,
                      reply_to_message_id=7, console=True)
    shown_settled = gate_settled_edit(_gid(kind), payload, "approved", "owner:4242", console=True)
    return {"name": kind, "gate_id": _gid(kind), "payload": payload.model_dump(mode="json"), "payload_sha256": sha,
            "default_action": default, "deadline_at": None if deadline is None else deadline.isoformat(), "text": card.text,
            "buttons": dump(card.buttons), "track": card.track.model_dump(mode="json", exclude_none=True),
            "settled": {"text": settled.text, "target": settled.target.model_dump(mode="json", exclude_none=True)},
            "console": {"text": shown.text, "buttons": dump(shown.buttons), "settled": {"text": shown_settled.text}}}


def question_items() -> dict[str, tuple[QuestionItem, ...]]:
    def q(slot): return question_id(RUN, slot)
    return {
        "ask_owner": (QuestionItem(q("s:1:ask_owner"), "Step stats.ab_test.fit failed (budget). Retry, skip or abort?",
                                   ("retry", "skip", "abort"), "abort", "Default: abort"),),
        "params": (QuestionItem(q("p1"), "stats.ab_test.metric: Which metric?", ("auc", "f1"), "auc", "Default: auc"),
                   QuestionItem(q("p2"), "stats.ab_test.alpha: Significance level", (), "0.05", "Default: 0.05"),
                   QuestionItem(q("p3"), "stats.ab_test.holdout: Holdout column")),
    }


def question_cases() -> list[dict]:
    out = []
    for name, items in question_items().items():
        batch = "b_" + items[0].question_id[2:]
        card = question_card(CHAT, batch, sorted(items, key=lambda i: i.question_id), deadline_at=DEADLINE, reply_to_message_id=7,
                             run_id=RUN, revision=2, step_id="stats.ab_test.fit", console=False)
        answers = [QuestionAnswer(items[0].question_id, "defaulted", items[0].default_option, items[0].default_option)]
        edit = question_settled_edit(batch, sorted(items, key=lambda i: i.question_id), answers, run_id=RUN, revision=2,
                                     step_id="stats.ab_test.fit", console=False)
        dumped = [{k: v for k, v in i.__dict__.items() if k != "ask"} | {"options": list(i.options)} for i in items]
        assert all(i.ask is None for i in items)                    # the golden's items have no ask: their cards are today's
        out.append({"name": name, "batch_id": batch, "items": dumped,
                    "deadline_at": DEADLINE.isoformat(), "text": card.text, "buttons": dump(card.buttons),
                    "track": card.track.model_dump(mode="json", exclude_none=True),
                    "settled": {"answered": answers[0].question_id, "text": edit.text, "buttons": dump(edit.buttons)}})
    return out


def _write(path: Path, source: str, cases: list[dict], **top: str) -> None:
    document = {"source": source, **top, "cases": cases}
    path.write_bytes((json.dumps(document, indent=1, ensure_ascii=True) + "\n").encode("ascii"))


GATE_SOURCE = ("docs/contracts/M3b.md section 10. One case per gate kind: the card of an open gate and the edit of a "
               "settled one. "
               "Written by DSA_WRITE_SCHEMAS=1 from gateway/gate_cards.py and read through against section 10.1; a card's text "
               "names the instant a default applies, because the builder has no clock. Each button carries "
               "chat_tag(k_chat, payload_sha256) under the fixed test k_chat recorded here (docs/contracts/M7.md section 16 "
               "item 31). The top-level text, buttons and settled are the card without a console (console=False, the run header "
               "first); \"console\" holds the same card with the console configured (docs/contracts/M7.md section 32.5: the "
               "header last, no Edit button, no reply hint).")
QUESTION_SOURCE = ("docs/contracts/M3b.md section 10. An AskOwner batch (options, a default) and a parameter batch (options, a "
                   "free-text default, no default), each with the edit after its first question was defaulted. Written by "
                   "DSA_WRITE_SCHEMAS=1 from gateway/gate_cards.py and read through against section 10.1.")


def test_the_goldens_are_the_builders_output():
    if os.environ.get("DSA_WRITE_SCHEMAS") == "1":
        _write(GOLDEN_GATES, GATE_SOURCE, [gate_case(k) for k in samples()], k_chat=K_CHAT.hex())
        _write(GOLDEN_QUESTIONS, QUESTION_SOURCE, question_cases())
    gates = json.loads(GOLDEN_GATES.read_text(encoding="utf-8"))
    assert gates["k_chat"] == K_CHAT.hex() and gates["cases"] == json.loads(json.dumps([gate_case(k) for k in samples()]))
    assert json.loads(GOLDEN_QUESTIONS.read_text(encoding="utf-8"))["cases"] == json.loads(json.dumps(question_cases()))


def test_the_gate_golden_holds_one_case_per_kind():
    golden = json.loads(GOLDEN_GATES.read_text(encoding="utf-8"))["cases"]
    assert [c["name"] for c in golden] == list(samples())
    assert {c["payload"]["kind"] for c in golden} == {"plan", "approve_l2", "approve_l3", "confirm_l4", "review", "deviation",
                                                       "method_choice", "report", "phase"}


@pytest.mark.parametrize("kind", list(samples()))
def test_a_gate_card_matches_its_golden_case(kind):
    document = json.loads(GOLDEN_GATES.read_text(encoding="utf-8"))
    golden = next(c for c in document["cases"] if c["name"] == kind)
    payload = GatePayload.model_validate(golden["payload"])
    assert payload_sha256(payload) == golden["payload_sha256"]
    deadline = None if golden["deadline_at"] is None else datetime.fromisoformat(golden["deadline_at"])
    card = gate_card(CHAT, golden["gate_id"], payload, golden["payload_sha256"], chat_key=bytes.fromhex(document["k_chat"]),
                     default_action=golden["default_action"], deadline_at=deadline, reply_to_message_id=7, console=False)
    assert card.text == golden["text"] and dump(card.buttons) == golden["buttons"]
    assert card.track.model_dump(mode="json", exclude_none=True) == golden["track"] and card.reply_to_message_id == 7


def test_the_gate_golden_records_its_k_chat_and_no_button_holds_a_prefix_of_the_plain_digest():
    """M7 §16.31 (C8-2, R8-7): every golden button carries chat_tag under the recorded k_chat where the plain prefix sat."""
    document = json.loads(GOLDEN_GATES.read_text(encoding="utf-8"))
    assert re.fullmatch(r"[0-9a-f]{64}", document["k_chat"]) and list(document) == ["source", "k_chat", "cases"]
    k_chat = bytes.fromhex(document["k_chat"])
    for case in document["cases"]:
        sha = case["payload_sha256"]
        data = [b["callback_data"] for row in case["buttons"] for b in row]
        assert data
        for one in data:
            found = re.fullmatch(r"gate:[a-z]+:([0-9A-Z]{26})-([0-9a-f]{8})(-[0-9]{1,3})?", one)
            assert found and found.group(2) == chat_tag(k_chat, sha) and sha[:8] not in one


def test_a_gate_card_is_tracked_by_gate_run_step_and_revision():
    payload, default = samples()["approve_l2"]
    card = gate_card(CHAT, _gid("approve_l2"), payload, payload_sha256(payload), chat_key=K_CHAT,
                     default_action=default, deadline_at=DEADLINE, console=False)
    track = card.track
    assert (track.kind, track.run_id, track.gate_id, track.step_id, track.revision) == (
        "gate", RUN, _gid("approve_l2"), "stats.ab_test.fit", 2)
    plan, _ = samples()["plan"]
    plan_card = gate_card(CHAT, _gid("plan"), plan, payload_sha256(plan), chat_key=K_CHAT,
                          default_action="reject", deadline_at=None, console=False)
    assert plan_card.track.step_id is None


def test_every_button_fits_the_callback_grammar_and_53_bytes():
    seen = []
    for kind, (payload, default) in samples().items():
        sha = payload_sha256(payload)
        for row in gate_card(CHAT, _gid(kind), payload, sha, chat_key=K_CHAT,
                             default_action=default, deadline_at=DEADLINE, console=False).buttons:
            seen += [b.callback_data for b in row]
    for items in question_items().values():
        for row in question_card(CHAT, "b_" + items[0].question_id[2:], items, deadline_at=DEADLINE, console=False).buttons:
            seen += [b.callback_data for b in row]
    assert seen and all(CALLBACK_DATA.fullmatch(data) and len(data.encode()) <= 53 for data in seen)


def test_the_buttons_of_each_kind():
    def actions(kind):
        payload, default = samples()[kind]
        card = gate_card(CHAT, _gid(kind), payload, payload_sha256(payload), chat_key=K_CHAT,
                         default_action=default, deadline_at=DEADLINE, console=False)
        return [b.callback_data.split(":")[1] for row in card.buttons for b in row]

    assert actions("plan") == ["approve", "edit", "reject"]                  # only a plan can be edited
    assert actions("method_choice") == ["choose", "choose", "choose", "reject"]      # B6.2: options, Use default, Stop
    assert actions("deviation") == ["approve", "reject"]   # B6.3
    for kind in ("approve_l2", "approve_l3", "confirm_l4", "review", "report", "phase"):
        assert actions(kind) == ["approve", "reject"]
    plan, _ = samples()["method_choice"]
    sha = payload_sha256(plan)
    card = gate_card(CHAT, _gid("method_choice"), plan, sha, chat_key=K_CHAT,
                     default_action="choose_default", deadline_at=DEADLINE, console=False)
    arg = _gid("method_choice").removeprefix("gate_") + "-" + chat_tag(K_CHAT, sha)       # the keyed tag (M7 §16.31)
    assert [b.callback_data for row in card.buttons for b in row] == [f"gate:choose:{arg}-0", f"gate:choose:{arg}-1",
                                                                     f"gate:choose:{arg}-0", f"gate:reject:{arg}"]


# --- the keyed tag (docs/contracts/M7.md §16 item 31) -------------------------------------------------------------------------


def test_chat_tag_is_the_frozen_hmac_prefix():
    """C11-4: the formula is pinned by `hmac` here, not by `chat_tag` or a golden it wrote."""
    k, sha = secrets.token_bytes(32), hashlib.sha256(secrets.token_bytes(16)).hexdigest()
    assert chat_tag(k, sha) == hmac.new(k, sha.encode("ascii"), "sha256").hexdigest()[:8]
    assert re.fullmatch(r"[0-9a-f]{8}", chat_tag(k, sha)) and chat_tag(k, sha) != sha[:8]


@pytest.mark.parametrize("kind", ["empty", "31", "33", "str", "bytearray"])
def test_chat_tag_refuses_a_key_that_is_not_32_bytes_and_never_names_it(kind):
    raw = secrets.token_bytes(33)
    key = {"empty": b"", "31": raw[:31], "33": raw, "str": raw[:16].hex(), "bytearray": bytearray(raw[:32])}[kind]
    with pytest.raises(ValueError) as refused:
        chat_tag(key, "a" * 64)
    shown = str(refused.value)
    assert raw.hex()[:8] not in shown and "\\x" not in shown and "b'" not in shown and 'b"' not in shown


def test_the_builders_take_chat_key_as_a_required_keyword_with_no_default():
    payload, default = samples()["approve_l2"]
    for builder in (gate_card, gate_restored_edit):
        param = inspect.signature(builder).parameters["chat_key"]
        assert param.kind is inspect.Parameter.KEYWORD_ONLY and param.default is inspect.Parameter.empty
    with pytest.raises(TypeError):
        gate_card(CHAT, _gid("approve_l2"), payload, payload_sha256(payload), default_action=default, deadline_at=DEADLINE,
                  console=False)
    with pytest.raises(TypeError):
        gate_restored_edit(_gid("approve_l2"), payload, payload_sha256(payload), default_action=default, deadline_at=DEADLINE,
                           console=False)


def test_a_restored_card_carries_the_same_keyed_buttons_as_the_card():
    payload, default = samples()["plan"]
    sha = payload_sha256(payload)
    card = gate_card(CHAT, _gid("plan"), payload, sha, chat_key=K_CHAT, default_action=default, deadline_at=None, console=False)
    restored = gate_restored_edit(_gid("plan"), payload, sha, chat_key=K_CHAT, default_action=default, deadline_at=None,
                                  console=False)
    assert restored.buttons == card.buttons and all(chat_tag(K_CHAT, sha) in b.callback_data for row in card.buttons for b in row)


def test_a_card_states_the_consequence_of_a_timeout():
    text = {k: gate_case(k)["text"] for k in samples()}
    assert "Default at 2026-11-08 12:00 UTC: reject." in text["approve_l2"]
    assert "Default at 2026-11-08 12:00 UTC: approve." in text["review"]
    assert "If you do not answer by 2026-11-08 12:00 UTC, Welch t-test is used and flagged." in text["method_choice"]
    assert "No deadline" in text["plan"] and "No deadline" in text["phase"]


def test_the_report_card_has_no_countdown_and_no_default_line():
    payload, _ = samples()["report"]
    for deadline in (None, DEADLINE):                  # even if a deadline were passed, L-36
        text = gate_card(CHAT, _gid("report"), payload, payload_sha256(payload), chat_key=K_CHAT, default_action="approve",
                         deadline_at=deadline, console=False).text
        assert "Default" not in text and "default" not in text and "UTC" not in text and "deadline" not in text
        assert "Arm B wins by 3.1 points" in text


def test_the_l4_card_lists_every_object_verbatim_and_has_no_default_beyond_reject():
    payload, _ = samples()["confirm_l4"]
    text = gate_card(CHAT, _gid("confirm_l4"), payload, payload_sha256(payload), chat_key=K_CHAT, default_action="reject",
                     deadline_at=DEADLINE, console=False).text
    assert "DROP TABLE warehouse.sales_2025" in text and "TRUNCATE staging.events" in text
    assert "Reject if unanswered." in text and "Default at" not in text and "approve" not in text.lower().replace("approved", "")


def test_a_card_scrubs_secrets_and_stays_within_telegrams_limit():
    payload, default = samples()["approve_l2"]
    leaky = payload.model_copy(update={"prompt": "use key sk-ant-api03-abcdefghijklmnopqrstuvwxyz0123456789 " + "x" * 6000})
    card = gate_card(CHAT, _gid("approve_l2"), leaky, "a" * 64, chat_key=K_CHAT, default_action=default, deadline_at=DEADLINE,
                     console=False)
    assert "sk-ant-api03-abcdefghijklmnopqrstuvwxyz0123456789" not in card.text
    assert tg_len(card.text) <= TG_LIMIT and card.text.endswith("(cut)")


def test_a_deviation_card_prints_a_sides_marker_as_it_is_and_still_scrubs_a_secret_shaped_side():
    """B-89: the runtime scrubs both sides with the environment's secret values before it builds the payload, so a side holds
    `[redacted:<NAME>]`, never the value; the card keeps its own pattern scrub and reads no environment."""
    key = "sk-ant-api03-abcdefghijklmnopqrstuvwxyz0123456789"
    body = DeviationBody(locked={"note": "rate from [redacted:DSA_TEST_TOKEN]"}, proposed={"note": f"use {key}"}, reason="r",
                         field="locked.note")
    payload = _base("deviation", body)
    text = gate_card(CHAT, _gid("deviation"), payload, payload_sha256(payload), chat_key=K_CHAT, default_action="reject",
                     deadline_at=DEADLINE, console=False).text
    assert 'Locked: {"note": "rate from [redacted:DSA_TEST_TOKEN]"}' in text
    assert key not in text and 'Proposed: {"note": "use [redacted:sk]"}' in text


def test_a_settled_gate_edit_has_the_outcome_and_no_buttons():
    payload, _ = samples()["plan"]
    edit = gate_settled_edit(_gid("plan"), payload, "rejected", "owner:4242", console=False)
    assert edit.buttons == () and "Rejected by owner:4242" in edit.text
    assert (edit.target.kind, edit.target.gate_id) == ("gate", _gid("plan"))
    hidden = gate_settled_edit(_gid("plan"), payload, "hidden", "", note="", console=False)
    assert "No longer needed: the plan changed" in hidden.text and hidden.buttons == ()
    with pytest.raises(ValueError):
        gate_settled_edit(_gid("plan"), payload, "open", "", console=False)


def test_the_question_card_has_a_button_per_option_use_defaults_and_names_what_has_no_default():
    items = question_items()["params"]
    card = question_card(CHAT, "b_" + items[0].question_id[2:], sorted(items, key=lambda i: i.question_id), deadline_at=DEADLINE,
                         run_id=RUN, step_id=None, console=False)
    assert "No default: waiting for you." in card.text and "name=value" in card.text
    flat = [b for row in card.buttons for b in row]
    assert [b.callback_data.split(":")[1] for b in flat].count("opt") == 2 and flat[-1].callback_data.startswith("q:default:")
    assert card.track.kind == "question" and card.track.batch_id.startswith("b_") and card.track.run_id == RUN
    ask = question_items()["ask_owner"]
    plain = question_card(CHAT, "b_" + ask[0].question_id[2:], ask, deadline_at=None, console=False)
    assert [b.text for b in plain.buttons[0]] == ["retry", "skip", "abort"] and len(plain.buttons) == 2


@pytest.mark.parametrize("console", [False, True])
def test_the_deadline_line_says_how_long_after_the_ask_it_is_and_only_when_something_defaults(console):
    """F2 (2026-11-26): "Defaults apply at 04:46" was read as Yerevan time; it was 04:46 UTC, 4 h after the ask."""
    items = question_items()["params"]
    card = question_card(CHAT, "b_x", items, deadline_at=DEADLINE, timeout_s=14400, console=console)
    assert "Defaults apply at 2026-11-08 12:00 UTC (4 h 0 min after it was asked)." in card.text.splitlines()
    nothing = (QuestionItem(question_id(RUN, "nd"), "holdout: Holdout column"),)
    for timeout_s in (None, 60):
        assert "Defaults apply" not in question_card(CHAT, "b_y", nothing, deadline_at=DEADLINE, timeout_s=timeout_s,
                                                     console=console).text


def _actions(buttons):
    return [b.callback_data.split(":")[1] for row in buttons for b in row]


def test_a_question_card_with_more_options_than_fit_has_no_option_buttons_and_names_the_reply_route():
    many = QuestionItem(question_id(RUN, "many"), "Pick one", tuple(f"o{i}" for i in range(40)), "o1")
    card = question_card(CHAT, "b_x", [many], deadline_at=None, console=False)
    assert _actions(card.buttons) == ["default"] and "name=value" in card.text
    edit = question_settled_edit("b_x", [many], [], console=False)
    assert _actions(edit.buttons) == ["default"] and "name=value" in edit.text


def test_five_questions_of_four_options_open_a_card_without_option_buttons():
    items = [QuestionItem(question_id(RUN, f"s{n}"), f"q{n}: Pick", tuple(f"o{i}" for i in range(4))) for n in range(5)]
    card = question_card(CHAT, "b_x", items, deadline_at=None, console=False)
    assert "opt" not in _actions(card.buttons) and "name=value" in card.text


def test_a_method_choice_with_too_many_options_still_has_a_card_with_reject():
    payload, _ = samples()["method_choice"]
    body = payload.body.model_copy(update={"options": tuple(ChoiceOption(id=f"m{i}", label=f"Method {i}") for i in range(40))})
    body = body.model_copy(update={"default_option": "m3"})
    big = payload.model_copy(update={"body": body})
    card = gate_card(CHAT, _gid("method_choice"), big, payload_sha256(big), chat_key=K_CHAT,
                     default_action="choose_default", deadline_at=DEADLINE, console=False)
    assert _actions(card.buttons) == ["choose", "reject"] and "Method 39" in card.text        # Use default / Stop only
    assert card.buttons[-1][0].text == "✅ Use default (Method 3)" and card.buttons[-1][1].text == "⏹ Stop"


def test_l4_card_lists_every_object_or_offers_no_confirm():
    payload, _ = samples()["confirm_l4"]
    objects = tuple(f"DROP TABLE warehouse.table_number_{n:04d}_with_a_long_name_x" for n in range(200))
    big = payload.model_copy(update={"body": payload.body.model_copy(update={"objects": objects})})
    card = gate_card(CHAT, _gid("confirm_l4"), big, payload_sha256(big), chat_key=K_CHAT,
                     default_action="reject", deadline_at=DEADLINE, console=False)
    assert tg_len(card.text) <= TG_LIMIT and not all(o in card.text for o in objects)      # 200 objects do not fit
    assert _actions(card.buttons) == ["reject"] and "too long" in card.text


def test_question_edits_show_answers_and_keep_buttons_only_for_what_is_open():
    items = sorted(question_items()["params"], key=lambda i: i.question_id)
    first = QuestionAnswer(items[0].question_id, "answered", "auc", "auc")
    edit = question_settled_edit("b_x", items, [first], console=False)
    assert "→ auc (answered)" in edit.text and "Settled" not in edit.text
    assert (edit.target.kind, edit.target.batch_id) == ("question", "b_x")
    done = question_settled_edit("b_x", items, [QuestionAnswer(i.question_id, "defaulted", i.default_option, i.default_option)
                                                for i in items], console=False)
    assert "Settled" in done.text and done.buttons == ()
    hidden = question_hidden_edit("b_x", items, console=False)
    assert "No longer needed: the plan changed" in hidden.text and hidden.buttons == ()


def test_question_edits_keep_the_run_header_when_given_the_run():
    items = sorted(question_items()["params"], key=lambda i: i.question_id)
    run = "run_01JD0000000000000000000009"
    settled = question_settled_edit("b_x", items, [], run_id=run, revision=2, step_id="s1", console=False)
    hidden = question_hidden_edit("b_x", items, run_id=run, revision=2, step_id="s1", console=False)
    head = gate_cards.run_header(run, 2, "s1")
    assert settled.text.startswith(head + "\n") and hidden.text.startswith(head + "\n")
    assert not question_settled_edit("b_x", items, [], console=False).text.startswith("#")


def test_item_names_come_from_a_leading_name_and_colon():
    assert gate_cards.item_name(QuestionItem("q_x", "alpha: Level")) == "alpha"
    assert gate_cards.item_name(QuestionItem("q_x", "stats.ab_test.alpha: Level")) == "stats.ab_test.alpha"
    assert gate_cards.item_name(QuestionItem("q_x", "Step failed. Retry?")) is None


# --- parsing replies --------


def test_parse_assignments_decodes_json_values_and_keeps_other_text():
    parsed = parse_assignments('alpha=0.05\n  n = 12 \nflag=true\nmetric="auc"\nname=plain words\n\nobj={"a": [1, 2]}\nnone=null')
    assert parsed == {"alpha": 0.05, "n": 12, "flag": True, "metric": "auc", "name": "plain words", "obj": {"a": [1, 2]},
                      "none": None}
    assert isinstance(parsed["n"], int)


@pytest.mark.parametrize("text", ["", "   \n  ", "no equals", "=value", "name=", "bad name=1", "a=1\nnope", "1x=2"])
def test_parse_assignments_refuses_bad_syntax_with_an_example(text):
    with pytest.raises(AssignmentSyntax) as caught:
        parse_assignments(text)
    assert "alpha=0.05" in str(caught.value)


VIZ = ("viz.chart.x_column", "viz.chart.y_column", "viz.chart.filter")


@pytest.mark.parametrize("text", [
    "viz.chart.x_column=order_date\nviz.chart.y_column=amount",          # two lines, as pasted
    "viz.chart.x_column=order_date viz.chart.y_column=amount",           # the owner's 2026-11-26 reply: Telegram joined them
    "viz.chart.x_column=order_date  \t viz.chart.y_column=amount\n",
])
def test_each_name_value_pair_of_the_card_is_its_own_item_on_one_line_or_two(text):
    assert parse_assignments(text, VIZ) == {"viz.chart.x_column": "order_date", "viz.chart.y_column": "amount"}


def test_a_joined_line_splits_only_before_a_name_of_the_card_and_keeps_json_strings():
    names = ("title", "x", "2", "note", "metric", "obj", "n", "expr")
    assert parse_assignments("title=Sales by month x=order_date 2=12", names) == {"title": "Sales by month", "x": "order_date",
                                                                                  "2": 12}
    assert parse_assignments('note="a b=c" metric="auc"', names) == {"note": "a b=c", "metric": "auc"}
    assert parse_assignments('obj={"k": "v w=1"} n=3', names) == {"obj": {"k": "v w=1"}, "n": 3}
    assert parse_assignments("expr=x >= 3 and n == 2", names) == {"expr": "x >= 3 and n == 2"}       # `n ==` is not `n=`
    assert parse_assignments("expr=a n==2", names) == {"expr": "a n==2"}                             # nor is `n==`


@pytest.mark.parametrize(("text", "names", "parsed"), [            # the review of 2026-11-26: a value's own ` word=` stays in it
    ("query=SELECT * FROM t WHERE x=1", ("query",), {"query": "SELECT * FROM t WHERE x=1"}),
    ("note=use y=x+1", ("note",), {"note": "use y=x+1"}),
    ("filter=amount>0 and x==1", ("filter", "x"), {"filter": "amount>0 and x==1"}),
    ("note=see 2=3", ("note", "1"), {"note": "see 2=3"}),
    ("viz.chart.x_column=order_date viz.chart.y_column=amount", (),     # no names (a gate reply): one item per line
     {"viz.chart.x_column": "order_date viz.chart.y_column=amount"}),
])
def test_a_value_keeps_a_word_equals_that_names_no_item_of_the_card(text, names, parsed):
    assert parse_assignments(text, names) == parsed


def test_parse_assignments_does_not_decode_nan_or_infinity():
    assert parse_assignments("a=NaN\nb=Infinity") == {"a": "NaN", "b": "Infinity"}
    assert parse_assignments("a=1e999\nb=-1e999") == {"a": "1e999", "b": "-1e999"}      # overflow is not a number either


# --- callbacks and replies on a real Application --------


@dataclass
class FakeStore:
    rows: list[dict] = field(default_factory=list)
    keys: set = field(default_factory=set)
    gates: dict = field(default_factory=dict)
    questions: dict = field(default_factory=dict)
    cards: dict = field(default_factory=dict)
    ages: dict = field(default_factory=lambda: {"orchestrator": 5.0})

    async def insert_command(self, kind, payload, *, actor, run_id, dedupe_key):
        if dedupe_key in self.keys:
            return False
        self.keys.add(dedupe_key)
        self.rows.append({"kind": kind, "payload": payload, "actor": actor, "run_id": run_id, "dedupe_key": dedupe_key})
        return True

    async def heartbeat_age(self, service):
        return self.ages.get(service)

    async def gate_row(self, gid):
        return self.gates.get(gid)

    async def question_row(self, qid):
        return self.questions.get(qid)

    async def tracked_card(self, chat_id, message_id):
        return self.cards.get((chat_id, message_id))


@pytest.fixture
async def start_bot(monkeypatch):
    """Start a gateway `Application` over the fake Bot API with a fake store, under the `GatewayConfig` it is given."""
    monkeypatch.setattr(handlers, "CALLBACKS", dict(handlers.CALLBACKS))
    started = []

    async def start(config: GatewayConfig):
        api, store = FakeBotApi(), FakeStore()
        deps = Deps(config=config, store=store, status=lambda: None)
        app = Application.builder().bot(make_bot(api)).updater(None).build()
        register(app, deps)
        gate_cards.register()
        await app.initialize()
        api.calls.clear()
        started.append(app)

        class Bot:
            async def feed(self, update):
                await app.process_update(Update.de_json(update, app.bot))

        out = Bot()
        out.api, out.store, out.deps = api, store, deps
        return out

    yield start
    for app in started:
        await app.shutdown()


@pytest.fixture
async def bot(tmp_path, start_bot):
    return await start_bot(GatewayConfig(bot_token=TOKEN, owner_id=OWNER_ID, console_url=None, inbox=tmp_path / "inbox",
                                         tag_key=TAG_KEY))


def seed_gate(store, kind="approve_l2") -> tuple[str, str, GatePayload]:
    payload, _ = samples()[kind]
    gid, sha = _gid(kind), payload_sha256(payload)
    store.gates[gid] = GateCardRow(gid, RUN, sha, "open", payload.model_dump(mode="json"))
    return gid, sha, payload


def arg_of(gid, sha, key=TAG_KEY):
    """A button's argument as the orchestrator builds it for a gateway holding `key` (k_chat = derive(key, CHAT))."""
    return gid.removeprefix("gate_") + "-" + chat_tag(tag_key.derive(key, tag_key.CHAT), sha)


def answer_text(bot) -> str:
    return bot.api.calls_to("answerCallbackQuery")[-1]["text"]


def test_register_adds_the_gate_and_q_namespaces(monkeypatch):
    monkeypatch.setattr(handlers, "CALLBACKS", {"run": handlers._run_button})
    gate_cards.register()
    gate_cards.register()
    assert set(handlers.CALLBACKS) == {"run", "gate", "q"}


async def test_approve_and_reject_write_a_command_with_the_full_sha(bot):
    gid, sha, _ = seed_gate(bot.store)
    await bot.feed(callback_update(f"gate:approve:{arg_of(gid, sha)}", query_id="a1", message_id=55))
    await bot.feed(callback_update(f"gate:reject:{arg_of(gid, sha)}", query_id="a2"))
    (approve, reject) = bot.store.rows
    assert (approve["kind"], approve["actor"], approve["dedupe_key"], approve["run_id"]) == (
        "gate_decision", f"telegram:{OWNER_ID}", "cb:a1", RUN)
    assert approve["payload"]["payload_sha256"] == sha and len(sha) == 64 and approve["payload"]["action"] == "approve"
    assert approve["payload"]["reply_to"] == {"chat_id": OWNER_ID, "message_id": 55} and reject["payload"]["action"] == "reject"
    assert answer_text(bot) == "Reject requested"


async def test_a_redelivered_press_writes_one_command(bot):
    gid, sha, _ = seed_gate(bot.store)
    for _ in range(2):
        await bot.feed(callback_update(f"gate:approve:{arg_of(gid, sha)}", query_id="same"))
    assert len(bot.store.rows) == 1


async def test_a_stale_tag_writes_no_command_and_says_so(bot):
    gid, sha, _ = seed_gate(bot.store)
    tag = arg_of(gid, sha)[-8:]
    stale = gid.removeprefix("gate_") + "-" + ("0" if tag[0] != "0" else "1") + tag[1:]
    await bot.feed(callback_update(f"gate:approve:{stale}"))
    assert bot.store.rows == [] and answer_text(bot) == "This card is out of date"


async def test_a_button_built_under_another_key_is_out_of_date_and_never_holds_the_plain_prefix(bot):
    """M7 §16.31 (C8-2): a card built under a second random key, under the raw DSA_TAG_KEY bytes, or under the right key with
    another label fails the gateway's check: "This card is out of date", no command; no callback data holds the plain prefix."""
    gid, sha, payload = seed_gate(bot.store)
    for chat_key in (tag_key.derive(secrets.token_bytes(32), tag_key.CHAT), TAG_KEY, tag_key.derive(TAG_KEY, tag_key.GATE)):
        card = gate_card(CHAT, gid, payload, sha, chat_key=chat_key, default_action="reject", deadline_at=DEADLINE, console=False)
        for data in [b.callback_data for row in card.buttons for b in row]:
            assert sha[:8] not in data
            await bot.feed(callback_update(data))
            assert answer_text(bot) == "This card is out of date"
    plain = f"gate:approve:{gid.removeprefix('gate_')}-{sha[:8]}"                   # a card sent before the keyed tag
    await bot.feed(callback_update(plain))
    assert answer_text(bot) == "This card is out of date" and bot.store.rows == []


@pytest.mark.parametrize("same_key", [True, False], ids=["the_key", "a_second_key"])
async def test_a_press_is_checked_under_the_key_the_gateway_reads_from_its_environment(start_bot, tmp_path, monkeypatch,
                                                                                         same_key):
    """C10-4: a button built with chat_key=derive(key, CHAT) is accepted by a gateway whose config is `from_env` of a mapping
    holding `key` (one gate_decision with the row's full digest); under a second random key it is out of date and writes none."""
    monkeypatch.setenv("DS_AGENTS_HOME", str(tmp_path))
    key = secrets.token_bytes(32)
    held = key if same_key else secrets.token_bytes(32)
    config = GatewayConfig.from_env({"DSA_TELEGRAM_BOT_TOKEN": TOKEN, "DSA_TELEGRAM_ALLOWED_USER_ID": str(OWNER_ID),
                                     "DSA_TAG_KEY": held.hex()})
    started = await start_bot(config)
    gid, sha, payload = seed_gate(started.store)
    card = gate_card(CHAT, gid, payload, sha, chat_key=tag_key.derive(key, tag_key.CHAT), default_action="reject",
                     deadline_at=DEADLINE, console=False)
    approve = card.buttons[0][0].callback_data
    assert approve.startswith("gate:approve:") and sha[:8] not in approve
    await started.feed(callback_update(approve, query_id="k1", message_id=56))
    if same_key:
        (row,) = started.store.rows
        assert (row["kind"], row["payload"]["action"], row["payload"]["payload_sha256"]) == ("gate_decision", "approve", sha)
        assert answer_text(started) == "Approve requested"
    else:
        assert started.store.rows == [] and answer_text(started) == "This card is out of date"


def test_the_gateway_config_holds_its_key_out_of_its_repr(tmp_path, monkeypatch):
    """C10-5: `tag_key` is a required field before the defaulted ones, and `repr` shows no key, as hex or as a bytes repr."""
    monkeypatch.setenv("DS_AGENTS_HOME", str(tmp_path))
    key = secrets.token_bytes(32)
    config = GatewayConfig.from_env({"DSA_TELEGRAM_BOT_TOKEN": "tok:en", "DSA_TAG_KEY": key.hex()})
    assert config.tag_key == key
    shown = repr(config)
    for secret in (key, tag_key.derive(key, tag_key.CHAT)):
        assert secret.hex() not in shown and secret.hex().upper() not in shown and repr(secret) not in shown
    assert "tag_key" not in shown and "\\x" not in shown
    names = [f.name for f in dataclasses.fields(GatewayConfig)]
    assert names.index("inbox") < names.index("tag_key") < names.index("inbox_max_bytes")
    with pytest.raises(TypeError):
        GatewayConfig(bot_token="tok:en", owner_id=None, console_url=None, inbox=tmp_path)    # no key, no default


_BAD_KEYS = ["unset", "empty", "uppercase", "63", "65", "padded", "line_end"]


@pytest.mark.parametrize("kind", _BAD_KEYS)
def test_the_gateway_refuses_a_missing_or_malformed_tag_key_by_name_never_by_value(kind, tmp_path, monkeypatch):
    monkeypatch.setenv("DS_AGENTS_HOME", str(tmp_path))
    good = secrets.token_hex(32)
    value = {"unset": None, "empty": "", "uppercase": good.upper(), "63": good[:63], "65": good + "0", "padded": f" {good}",
             "line_end": good + "\n"}[kind]
    env = {"DSA_TELEGRAM_BOT_TOKEN": "tok:en"} | ({} if value is None else {"DSA_TAG_KEY": value})
    with pytest.raises(GatewayConfigError) as refused:
        GatewayConfig.from_env(env)
    shown = str(refused.value)
    assert "DSA_TAG_KEY" in shown
    assert not any(good[i:i + 8] in shown.lower() for i in range(len(good) - 7))      # no 8 characters of the value


@pytest.mark.parametrize("env,older", [({}, "DSA_TELEGRAM_BOT_TOKEN"),
                                       ({"DSA_TELEGRAM_BOT_TOKEN": "t", "DSA_TELEGRAM_WIDGETS": "all"}, "DSA_TELEGRAM_WIDGETS"),
                                       ({"DSA_TELEGRAM_BOT_TOKEN": "t", "DSA_INBOX_MAX_BYTES": "0"}, "DSA_INBOX_MAX_BYTES"),
                                       ({"DSA_TELEGRAM_BOT_TOKEN": "t", "DSA_INBOX_SETTLE_S": "x"}, "DSA_INBOX_SETTLE_S")])
def test_the_gateway_reads_dsa_tag_key_last(env, older, tmp_path, monkeypatch):
    """R11-2: a mapping that fails an older check and lacks the key is refused by the older name."""
    monkeypatch.setenv("DS_AGENTS_HOME", str(tmp_path))
    with pytest.raises(GatewayConfigError) as refused:
        GatewayConfig.from_env(env)
    assert older in str(refused.value) and "DSA_TAG_KEY" not in str(refused.value)


@pytest.mark.parametrize("arg", ["x", "01JC-12345678", "A" * 26 + "-nothex00", "A" * 26])
async def test_a_malformed_gate_argument_is_no_longer_valid(bot, arg):
    await bot.feed(callback_update(f"gate:approve:{arg}"))
    assert bot.store.rows == [] and answer_text(bot) == "This button is no longer valid."


async def test_a_button_for_an_unknown_gate_is_no_longer_valid(bot):
    payload, _ = samples()["review"]
    await bot.feed(callback_update(f"gate:approve:{arg_of(_gid('review'), payload_sha256(payload))}"))
    assert bot.store.rows == [] and answer_text(bot) == "This button is no longer valid."


async def test_edit_writes_no_command_and_asks_for_a_reply(bot):
    gid, sha, _ = seed_gate(bot.store, "plan")
    await bot.feed(callback_update(f"gate:edit:{arg_of(gid, sha)}"))
    assert bot.store.rows == [] and answer_text(bot) == "Reply to this card with `name=value` lines"


async def test_choose_sends_the_option_at_its_index(bot):
    gid, sha, _ = seed_gate(bot.store, "method_choice")
    await bot.feed(callback_update(f"gate:choose:{arg_of(gid, sha)}-1", query_id="c1"))
    await bot.feed(callback_update(f"gate:choose:{arg_of(gid, sha)}-9", query_id="c2"))
    await bot.feed(callback_update(f"gate:choose:{arg_of(gid, sha)}", query_id="c3"))
    assert [r["payload"]["option"] for r in bot.store.rows] == ["mann_whitney"]
    assert bot.store.rows[0]["payload"]["action"] == "choose"


async def test_a_question_option_and_use_defaults_write_answer_commands(bot):
    qid = question_id(RUN, "opt")
    bot.store.questions[qid] = QuestionCardRow(qid, "b_BATCH", RUN, ("retry", "skip", "abort"))
    await bot.feed(callback_update(f"q:opt:{qid.removeprefix('q_')}-2", query_id="o1"))
    await bot.feed(callback_update(f"q:opt:{qid.removeprefix('q_')}-7", query_id="o2"))
    await bot.feed(callback_update("q:default:" + "A" * 26, query_id="d1"))
    first, second = bot.store.rows
    assert first["kind"] == "answer" and first["payload"]["option"] == "abort" and first["payload"]["question_id"] == qid
    assert first["payload"]["batch_id"] == "b_BATCH" and first["run_id"] == RUN
    assert second["payload"] == {"batch_id": "b_" + "A" * 26, "use_defaults": True, "reply_to": {
        "chat_id": OWNER_ID, "message_id": second["payload"]["reply_to"]["message_id"]}}
    assert second["dedupe_key"] == "cb:d1" and answer_text(bot) == "Defaults requested"


def reply_update(text, card_message_id, **kw):
    reply = {"message_id": card_message_id, "date": 1, "chat": {"id": OWNER_ID, "type": "private", "first_name": "U"},
             "from": {"id": 777, "is_bot": True, "first_name": "Bot"}, "text": "card"}
    return message_update(text, reply_to_message=reply, **kw)


async def test_a_reply_to_a_plan_card_with_one_cookbook_edits_its_params(bot):
    gid, sha, _ = seed_gate(bot.store, "plan")
    bot.store.cards[(OWNER_ID, 60)] = TrackedCard("gate", RUN, gid, None)
    await bot.feed(reply_update("alpha=0.01\nmetric=\"f1\"", 60, message_id=61))
    (row,) = bot.store.rows
    assert row["kind"] == "gate_decision" and row["dedupe_key"] == f"tg:{OWNER_ID}:61" and row["run_id"] == RUN
    assert row["payload"]["action"] == "edit" and row["payload"]["payload_sha256"] == sha
    assert row["payload"]["changes"] == {"params": {"stats.ab_test": {"alpha": 0.01, "metric": "f1"}}}


async def test_with_several_cookbooks_a_reply_names_them(bot):
    gid, sha, payload = seed_gate(bot.store, "plan")
    two = payload.model_copy(update={"body": payload.body.model_copy(update={"cookbooks": ("a.one", "b.two")})})
    bot.store.gates[gid] = GateCardRow(gid, RUN, sha, "open", two.model_dump(mode="json"))
    bot.store.cards[(OWNER_ID, 60)] = TrackedCard("gate", RUN, gid, None)
    await bot.feed(reply_update("a.one.alpha=1\nb.two.k=2", 60, message_id=61))
    assert bot.store.rows[0]["payload"]["changes"] == {"params": {"a.one": {"alpha": 1}, "b.two": {"k": 2}}}
    await bot.feed(reply_update("alpha=1", 60, message_id=62))
    assert len(bot.store.rows) == 1 and "cookbook.param=value" in bot.api.texts()[-1]


async def test_a_reply_to_a_question_card_sends_values(bot):
    bot.store.cards[(OWNER_ID, 70)] = TrackedCard("question", RUN, None, "b_BATCH")
    await bot.feed(reply_update("stats.ab_test.alpha=0.1\n2=7", 70, message_id=71))
    (row,) = bot.store.rows
    assert row["kind"] == "answer" and row["payload"]["batch_id"] == "b_BATCH"
    assert row["payload"]["values"] == {"stats.ab_test.alpha": 0.1, "2": 7} and row["run_id"] == RUN


async def test_a_joined_reply_to_a_question_card_splits_at_the_batchs_names(bot):
    """F3 (2026-11-26): the card's reply names (`TrackedCard.names`) are where a joined line splits; another ` word=` stays."""
    bot.store.cards[(OWNER_ID, 70)] = TrackedCard("question", RUN, None, "b_BATCH", VIZ)
    await bot.feed(reply_update("viz.chart.x_column=order_date viz.chart.y_column=amount", 70, message_id=71))
    await bot.feed(reply_update("viz.chart.filter=amount>0 and x=1", 70, message_id=72))
    assert [r["payload"]["values"] for r in bot.store.rows] == [
        {"viz.chart.x_column": "order_date", "viz.chart.y_column": "amount"}, {"viz.chart.filter": "amount>0 and x=1"}]


async def test_a_bad_reply_gets_an_example_and_writes_nothing(bot):
    gid, _, _ = seed_gate(bot.store, "plan")
    bot.store.cards[(OWNER_ID, 60)] = TrackedCard("gate", RUN, gid, None)
    await bot.feed(reply_update("please make it faster", 60, message_id=61))
    assert bot.store.rows == [] and "alpha=0.05" in bot.api.texts()[-1]


async def test_a_reply_to_any_other_message_is_ordinary_text(bot):
    await bot.feed(reply_update("what is a p-value", 80, message_id=81))
    (row,) = bot.store.rows
    assert row["kind"] == "start_run" and row["payload"]["text"] == "what is a p-value"


async def test_a_message_that_is_not_a_reply_never_reads_the_cards(bot):
    async def boom(*_):
        raise AssertionError("tracked_card read")

    bot.store.tracked_card = boom
    await bot.feed(message_update("hello there", message_id=90))
    assert bot.store.rows[0]["kind"] == "start_run"


# --- the SQL of the reads, as dsa_gateway --------


async def _as_gateway(conn) -> None:
    await conn.execute("SET ROLE dsa_gateway")
    await conn.commit()


async def test_the_card_reads_run_as_dsa_gateway(pg_dsn):
    import psycopg
    from psycopg.types.json import Jsonb

    payload, _ = samples()["approve_l2"]
    sha, gid, qid = payload_sha256(payload), _gid("approve_l2"), question_id(RUN, "sql")
    with psycopg.connect(pg_dsn, autocommit=True) as admin:
        admin.execute("INSERT INTO core.runs (id, project_id, tier, status, title, request, origin, data_policy, "
                      "engines_profile) VALUES (%s, 'chat', 'T2', 'running', 't', '{}', 'telegram', 'redacted', 'p')", (RUN,))
        admin.execute("INSERT INTO core.gates (id, run_id, revision, step_id, kind, payload, payload_sha256, default_action) "
                      "VALUES (%s, %s, 2, 'stats.ab_test.fit', 'approve_l2', %s, %s, 'reject')",
                      (gid, RUN, Jsonb(payload.model_dump(mode="json")), sha))
        admin.execute("INSERT INTO core.questions (id, batch_id, run_id, question, options) VALUES (%s, 'b_X', %s, 'q?', %s)",
                      (qid, RUN, Jsonb([{"id": "a", "label": "a"}, {"id": "b", "label": "b"}])))
        admin.execute("INSERT INTO core.tg_messages (chat_id, message_id, kind, run_id, gate_id) VALUES (42, 5, 'gate', %s, %s)",
                      (RUN, gid))
        admin.execute("INSERT INTO core.tg_messages (chat_id, message_id, kind, run_id) VALUES (42, 6, 'result', %s)", (RUN,))
        named = question_id(RUN, "named")
        admin.execute("INSERT INTO core.questions (id, batch_id, run_id, question, options) VALUES (%s, 'b_X', %s, %s, '[]')",
                      (named, RUN, "alpha: Significance level"))
        admin.execute("INSERT INTO core.tg_messages (chat_id, message_id, kind, run_id, batch_id) "
                      "VALUES (42, 8, 'question', %s, 'b_X')", (RUN,))
        admin.execute("INSERT INTO core.tg_messages (chat_id, message_id, kind, run_id, gate_id, gone_at) "
                      "VALUES (42, 7, 'gate', %s, %s, now())", (RUN, gid))
    pool = AsyncConnectionPool(pg_dsn, min_size=1, max_size=1, open=False, configure=_as_gateway)
    await pool.open(wait=True)
    try:
        async with pool.connection() as conn:
            row = await gate_cards.read_gate_row(conn, gid)
            assert (row.gate_id, row.run_id, row.payload_sha256, row.status) == (gid, RUN, sha, "open")
            assert GatePayload.model_validate(row.payload) == payload
            assert await gate_cards.read_gate_row(conn, "gate_" + "0" * 26) is None
            assert await gate_cards.read_question_row(conn, qid) == QuestionCardRow(qid, "b_X", RUN, ("a", "b"))
            assert await gate_cards.read_tracked_card(conn, 42, 5) == TrackedCard("gate", RUN, gid, None)
            assert await gate_cards.read_tracked_card(conn, 42, 6) is None            # a result card is not a gate or question
            assert await gate_cards.read_tracked_card(conn, 42, 7) is None            # gone
            names = tuple("alpha" if q == named else str(n) for n, q in enumerate(sorted((qid, named)), 1))
            assert await gate_cards.read_tracked_card(conn, 42, 8) == TrackedCard("question", RUN, None, "b_X", names)
    finally:
        await pool.close()


def test_no_secret_shaped_text_in_the_goldens():
    text = GOLDEN_GATES.read_text(encoding="utf-8") + GOLDEN_QUESTIONS.read_text(encoding="utf-8")
    assert not re.search(r"sk-[A-Za-z0-9_-]{10,}|AAF_|[0-9]{8,10}:[A-Za-z0-9_-]{30,}", text)


def _big_choice():
    payload, _ = samples()["method_choice"]
    options = tuple(ChoiceOption(id=f"m{i}", label=f"Method {i}") for i in range(40))
    body = payload.body.model_copy(update={"options": options, "default_option": None})
    return payload.model_copy(update={"body": body})


def test_a_method_choice_card_without_option_buttons_names_the_choice_reply():
    big = _big_choice()
    card = gate_card(CHAT, _gid("method_choice"), big, payload_sha256(big), chat_key=K_CHAT,
                     default_action="choose_default", deadline_at=DEADLINE, console=False)
    assert "choice=<option id>" in card.text


async def test_a_reply_to_a_method_choice_card_chooses_the_named_option(bot):
    big = _big_choice()
    gid, sha = _gid("method_choice"), payload_sha256(big)
    bot.store.gates[gid] = GateCardRow(gid, RUN, sha, "open", big.model_dump(mode="json"))
    bot.store.cards[(OWNER_ID, 60)] = TrackedCard("gate", RUN, gid, None)
    await bot.feed(reply_update("choice=m39", 60, message_id=61))
    (row,) = bot.store.rows
    assert row["kind"] == "gate_decision" and row["payload"]["action"] == "choose" and row["payload"]["option"] == "m39"
    assert row["payload"]["payload_sha256"] == sha
    for text in ("choice=nope", "x=1"):                                  # not an option, not the route: nothing is written
        await bot.feed(reply_update(text, 60, message_id=62))
    assert len(bot.store.rows) == 1 and "choice=<option id>" in bot.api.texts()[-1]


# --- the header (M4b-D17, B-49) ---------------------------------------------------------------------------------------------


def test_run_header_is_the_last_six_characters_of_the_run_id_its_revision_and_its_step():
    assert run_header(RUN, 2, "viz.chart.plot") == "#Y3A1BD · rev 2 · viz.chart.plot"
    assert run_header(RUN, 2) == "#Y3A1BD · rev 2"
    assert run_header(RUN, None, "viz.chart.plot") == "#Y3A1BD · viz.chart.plot"
    assert run_header(RUN, None) == "#Y3A1BD"


@pytest.mark.parametrize("kind", list(samples()))
def test_every_gate_card_kind_opens_with_the_run_header(kind):
    payload, default = samples()[kind]
    want = run_header(RUN, payload.revision, payload.step_id)
    assert want.startswith("#Y3A1BD · rev 2")
    card = gate_card(CHAT, _gid(kind), payload, payload_sha256(payload), chat_key=K_CHAT,
                     default_action=default, deadline_at=DEADLINE, console=False)
    assert card.text.splitlines()[0] == want
    settled = gate_settled_edit(_gid(kind), payload, "approved", "owner:4242", console=False)
    assert settled.text.splitlines()[0] == want
    restored = gate_restored_edit(_gid(kind), payload, payload_sha256(payload), chat_key=K_CHAT,
                                  default_action=default, deadline_at=DEADLINE, console=False)
    assert restored.text.splitlines()[0] == want and restored.text == card.text


def test_two_runs_with_the_same_goal_get_different_headers_on_their_cards():
    """B-49: the plan cards of two runs that carry the same title and prompt are told apart by their first line."""
    payload, default = samples()["plan"]
    other_run = "run_01JCX8Z4M6Q9R2T5V7W0Y3A2QK"
    other = payload.model_copy(update={"run_id": other_run})
    first = gate_card(CHAT, _gid("plan"), payload, payload_sha256(payload), chat_key=K_CHAT,
                      default_action=default, deadline_at=None, console=False)
    second = gate_card(CHAT, gate_id(other_run, "card:plan"), other, payload_sha256(other), chat_key=K_CHAT,
                       default_action=default, deadline_at=None, console=False)
    assert first.text.splitlines()[0] == "#Y3A1BD · rev 2" and second.text.splitlines()[0] == "#Y3A2QK · rev 2"
    assert first.text.splitlines()[1:] == second.text.splitlines()[1:]


def test_a_question_card_with_a_run_opens_with_the_header_and_one_without_has_none():
    items = question_items()["ask_owner"]
    with_run = question_card(CHAT, "b_x", items, deadline_at=None, run_id=RUN, step_id="stats.ab_test.fit", console=False)
    assert with_run.text.splitlines()[0] == run_header(RUN, None, "stats.ab_test.fit") == "#Y3A1BD · stats.ab_test.fit"
    revised = question_card(CHAT, "b_x", items, deadline_at=None, run_id=RUN, revision=2, console=False)
    assert revised.text.splitlines()[0] == "#Y3A1BD · rev 2"
    assert with_run.text.splitlines()[1].startswith("❓")
    assert question_card(CHAT, "b_x", items, deadline_at=None, console=False).text.startswith("❓")


def test_a_header_is_never_cut_off_by_a_long_card():
    payload, default = samples()["approve_l2"]
    long = payload.model_copy(update={"prompt": "x" * 6000})
    card = gate_card(CHAT, _gid("approve_l2"), long, "a" * 64, chat_key=K_CHAT, default_action=default, deadline_at=DEADLINE,
                     console=False)
    assert card.text.splitlines()[0] == "#Y3A1BD · rev 2 · stats.ab_test.fit" and tg_len(card.text) <= TG_LIMIT


# --- plain cards (docs/contracts/M7.md §32.5, UX-2; ADR-0018 1.4, 1.5) ------------------------------------------------------

ASK_SCHEMA = ROOT / "contracts" / "schemas" / "question_ask.v1.json"
DIGEST = "c" * 64
STOP_LABEL = "I don't know: stop the run here"
INTAKE_HEADER = run_header(RUN, 2, "intake.t0")


def _ask(param: str, type_: str, **kw) -> ParamAsk:
    return ParamAsk(cookbook="stats.ab_test", version="1.2.0", cookbook_digest=DIGEST, param=param, type=type_, **kw)


def asked_items() -> tuple[QuestionItem, ...]:
    """A params batch as UX-3's `_item` builds it: an enum with the sentinel default, a free-text default, a bool, and a draft
    param with no label and no default."""
    def q(slot): return question_id(RUN, slot)
    items = (
        QuestionItem(q("x1"), "stats.ab_test.metric: Which metric?", ("auc", "f1", "not_sure"), "not_sure",
                     "The run stops here; nothing more is spent. Start again when you know.",
                     ask=_ask("metric", "enum", values=("auc", "f1"),
                              value_labels={"auc": "Area under the curve", "f1": "F1 score"}, label="Success metric",
                              explain=Explain(plain="What counts as a win.", technical="The metric."))),
        QuestionItem(q("x2"), "stats.ab_test.alpha: Significance level", (), "0.05", "Default: 0.05",
                     ask=_ask("alpha", "float", min=0.0, max=0.5, label="How sure you want to be")),
        QuestionItem(q("x3"), "stats.ab_test.paired: Paired?", ("true", "false"), "false", "Default: false",
                     ask=_ask("paired", "bool", values=("true", "false"), value_labels={"true": "Yes", "false": "No"},
                              label="Same people in both arms")),
        QuestionItem(q("x4"), "stats.ab_test.holdout: Holdout column", ask=_ask("holdout", "column_ref")),
    )
    return tuple(sorted(items, key=lambda i: i.question_id))


def failed_item(failure: str = "budget", short_of: tuple[str, ...] = ("llm_usd",)) -> QuestionItem:
    return QuestionItem(question_id(RUN, "s:1:ask_owner"), "Step stats.ab_test.fit cannot start: it needs more model spend than "
                        "the run has left. Retry, skip or abort?", ("retry", "skip", "abort"), "abort", "Default: abort",
                        ask=StepFailedAsk(step_id="stats.ab_test.fit", step_title="Fit the model", failure=failure,
                                          short_of=short_of))


def texts(buttons) -> list[list[str]]:
    return [[b.text for b in row] for row in buttons]


def data(buttons) -> list[list[str]]:
    return [[b.callback_data for b in row] for row in buttons]


def test_a_question_card_from_param_asks_with_the_console_is_plain_and_ends_with_the_header():
    items = asked_items()
    card = question_card(CHAT, "b_x", items, deadline_at=DEADLINE, run_id=RUN, revision=2, step_id="intake.t0", console=True)
    lines = card.text.splitlines()
    assert lines[0] == "The crew needs 4 answers to plan your run."
    assert lines[-2:] == ["Defaults apply at 2026-11-08 12:00 UTC.", INTAKE_HEADER]
    expected = {"Success metric": f"   Default: {STOP_LABEL}", "How sure you want to be": "   Default: 0.05",
                "Same people in both arms": "   Default: No", "holdout": "   No default: waiting for you."}
    for n, item in enumerate(items, 1):
        label = item.ask.label or item.ask.param
        assert lines[lines.index(f"{n}. {label}") + 1] == expected[label]
    assert len(lines) == 1 + 2 * len(items) + 2
    for banned in ("stats.ab_test", "not_sure", "=", "Options:", "Reply to this card"):
        assert banned not in card.text, banned
    labels = {"auc": "Area under the curve", "f1": "F1 score", "not_sure": STOP_LABEL, "true": "Yes", "false": "No"}
    want: list[list[str]] = []
    for n, item in enumerate(items, 1):
        row = [cut_chars(f"{n}. {labels[o]}", 40) for o in item.options]
        want += [row[i:i + 3] for i in range(0, len(row), 3)]
    assert texts(card.buttons) == [*want, ["✅ Use defaults"]]
    plain = question_card(CHAT, "b_x", items, deadline_at=DEADLINE, run_id=RUN, revision=2, step_id="intake.t0", console=False)
    assert data(card.buttons) == data(plain.buttons)                        # the callbacks are unchanged: q:opt:<qid>-<i>
    assert card.track == plain.track


def test_without_the_console_a_card_ignores_the_ask_and_is_todays():
    """§32.5 `console` false: every card as today (the goldens pin today's text), the header first and the name=value hint."""
    items = asked_items()
    bare = tuple(dataclasses.replace(i, ask=None) for i in items)
    kw = {"run_id": RUN, "revision": 2, "step_id": "intake.t0", "console": False}
    card = question_card(CHAT, "b_x", items, deadline_at=DEADLINE, **kw)
    assert card == question_card(CHAT, "b_x", bare, deadline_at=DEADLINE, **kw)
    assert card.text.splitlines()[0] == INTAKE_HEADER and "name=value" in card.text and "not_sure" in card.text
    metric = next(i for i in items if i.ask.param == "metric")
    answers = [QuestionAnswer(metric.question_id, "answered", "auc", "auc")]
    assert question_settled_edit("b_x", items, answers, **kw) == question_settled_edit("b_x", bare, answers, **kw)
    assert question_hidden_edit("b_x", items, **kw) == question_hidden_edit("b_x", bare, **kw)


def test_an_item_without_an_ask_shows_its_text_as_today_with_the_console():
    (item,) = question_items()["ask_owner"]
    card = question_card(CHAT, "b_x", [item], deadline_at=None, run_id=RUN, revision=2, step_id="stats.ab_test.fit", console=True)
    assert card.text.splitlines() == ['The crew needs 1 answer for "stats.ab_test.fit".', f"1. {item.text}", "   Default: abort",
                                      run_header(RUN, 2, "stats.ab_test.fit")]
    assert texts(card.buttons) == [["retry", "skip", "abort"], ["✅ Use defaults"]]
    params = sorted(question_items()["params"], key=lambda i: i.question_id)
    old = question_card(CHAT, "b_x", params, deadline_at=None, run_id=RUN, revision=2, console=True)
    lines = old.text.splitlines()
    assert lines[0] == "The crew needs 3 answers to plan your run." and lines[-1] == run_header(RUN, 2)
    assert [line for line in lines if line[0].isdigit()] == [f"{n}. {i.text}" for n, i in enumerate(params, 1)]
    assert "name=value" not in old.text and "Options:" not in old.text


def test_a_step_batch_opens_with_the_step_title_when_the_caller_gives_it():
    """§32.5 item 1: `for "<step title>"`; the step id names the step only when the caller holds no title."""
    (item,) = question_items()["ask_owner"]
    kw = {"run_id": RUN, "revision": 2, "step_id": "stats.ab_test.fit", "step_title": "Fit the model", "console": True}
    card = question_card(CHAT, "b_x", [item, dataclasses.replace(item, question_id=item.question_id[:-1] + "Z")],
                         deadline_at=None, **kw)
    assert card.text.splitlines()[0] == 'The crew needs 2 answers for "Fit the model".'
    assert card.text.splitlines()[-1] == run_header(RUN, 2, "stats.ab_test.fit")          # the header keeps the step id
    edit = question_settled_edit("b_x", [item], [], **kw)
    assert edit.text.splitlines()[0] == 'The crew needs 1 answer for "Fit the model".'
    off = {**kw, "console": False}
    assert question_card(CHAT, "b_x", [item], deadline_at=None, **off) == question_card(
        CHAT, "b_x", [item], deadline_at=None, **{k: v for k, v in off.items() if k != "step_title"})


def test_a_failed_step_card_says_why_in_words_and_labels_its_three_answers():
    item = failed_item()
    card = question_card(CHAT, "b_x", [item], deadline_at=DEADLINE, run_id=RUN, revision=2, step_id="stats.ab_test.fit",
                         console=True)
    assert card.text.splitlines() == ['"Fit the model" stopped: It needs more model spend than the run has left.',
                                      "1. Fit the model", "   Default: Stop the run here",
                                      "Defaults apply at 2026-11-08 12:00 UTC.", run_header(RUN, 2, "stats.ab_test.fit")]
    # §32.14.2 ruling 2.8: with the console the three answers go one per row (three per row clip on a phone)
    assert texts(card.buttons) == [["Try the step again"], ["Skip this step and go on without it"], ["Stop the run here"],
                                   ["✅ Use defaults"]]
    edit = question_settled_edit("b_x", [item], [], run_id=RUN, step_id="stats.ab_test.fit", console=True)
    assert texts(edit.buttons) == texts(card.buttons)
    plain = question_card(CHAT, "b_x", [item], deadline_at=DEADLINE, run_id=RUN, console=False)
    assert texts(plain.buttons) == [["retry", "skip", "abort"], ["✅ Use defaults"]]          # console off: unchanged
    assert sum(data(plain.buttons), []) == sum(data(card.buttons), [])                     # the same callbacks
    assert "retry" not in card.text and "budget" not in card.text
    oom = question_card(CHAT, "b_x", [failed_item("oom", ())], deadline_at=None, console=True)
    assert oom.text.splitlines()[0] == '"Fit the model" stopped: It ran out of memory.'


def test_with_the_console_options_that_do_not_fit_as_buttons_are_listed_by_label_and_no_reply_is_advertised():
    many = QuestionItem(question_id(RUN, "many"), "Pick one", (*(f"o{i}" for i in range(40)), "not_sure"), "o1")
    card = question_card(CHAT, "b_x", [many], deadline_at=None, run_id=RUN, console=True)
    assert _actions(card.buttons) == ["default"] and "name=value" not in card.text
    assert any(line.startswith("   Options: o0, o1, ") and line.endswith(f", o39, {STOP_LABEL}")
               for line in card.text.splitlines())
    edit = question_settled_edit("b_x", [many], [], run_id=RUN, console=True)
    assert _actions(edit.buttons) == ["default"] and "name=value" not in edit.text


def test_with_the_console_the_settled_and_hidden_edits_are_plain_and_end_with_the_header():
    items = asked_items()
    metric = next(i for i in items if i.ask.param == "metric")
    kw = {"run_id": RUN, "revision": 2, "step_id": "intake.t0", "console": True}
    edit = question_settled_edit("b_x", items, [QuestionAnswer(metric.question_id, "defaulted", "not_sure", "not_sure")], **kw)
    lines = edit.text.splitlines()
    assert lines[0] == "The crew needs 3 answers to plan your run." and lines[-1] == INTAKE_HEADER
    assert f"   → {STOP_LABEL} (defaulted)" in lines and "not_sure" not in edit.text and "stats.ab_test" not in edit.text
    assert "opt" in _actions(edit.buttons)
    every = [QuestionAnswer(i.question_id, "defaulted", i.default_option, i.default_option) for i in items if i.default_option]
    every.append(QuestionAnswer(next(i for i in items if i.default_option is None).question_id, "answered", None, "arm"))
    done = question_settled_edit("b_x", items, every, **kw)
    assert done.text.splitlines()[0] == "✅ Settled." and done.text.splitlines()[-1] == INTAKE_HEADER and done.buttons == ()
    assert '   → "arm" (answered)' in done.text.splitlines() and "   → No (defaulted)" in done.text.splitlines()
    hidden = question_hidden_edit("b_x", items, note="Cancelled: run ended", **kw)
    assert hidden.text.splitlines() == ["❓ " + " / ".join(i.ask.label or i.ask.param for i in items), "➖ Cancelled: run ended",
                                        INTAKE_HEADER]


@pytest.mark.parametrize("kind", list(samples()))
def test_with_the_console_every_gate_card_and_its_edits_end_with_the_run_header(kind):
    payload, default = samples()[kind]
    want = run_header(RUN, payload.revision, payload.step_id)
    sha = payload_sha256(payload)
    kw = {"chat_key": K_CHAT, "default_action": default, "deadline_at": DEADLINE}
    card = gate_card(CHAT, _gid(kind), payload, sha, **kw, console=True)
    plain = gate_card(CHAT, _gid(kind), payload, sha, **kw, console=False)
    lines = card.text.splitlines()
    assert lines[0] == f"{gate_cards._GLYPH[kind]} {payload.title}" and lines[-1] == want
    assert lines[:-1] == plain.text.splitlines()[1:]                                # the header moved, nothing else
    settled = gate_settled_edit(_gid(kind), payload, "approved", "owner:4242", console=True)
    assert settled.text.splitlines() == [*gate_settled_edit(_gid(kind), payload, "approved", "owner:4242",
                                                            console=False).text.splitlines()[1:], want]
    restored = gate_restored_edit(_gid(kind), payload, sha, **kw, console=True)
    assert (restored.text, restored.buttons) == (card.text, card.buttons)
    if kind != "plan":
        assert card.buttons == plain.buttons


def test_with_the_console_the_plan_card_has_no_edit_button_and_keeps_approve_and_reject():
    payload, default = samples()["plan"]
    card = gate_card(CHAT, _gid("plan"), payload, payload_sha256(payload), chat_key=K_CHAT, default_action=default,
                     deadline_at=None, console=True)
    assert _actions(card.buttons) == ["approve", "reject"] and texts(card.buttons) == [["✅ Approve", "❌ Reject"]]
    assert "name=value" not in card.text and "Reply" not in card.text


def test_with_the_console_a_method_choice_without_option_buttons_does_not_advertise_the_reply():
    big = _big_choice()
    card = gate_card(CHAT, _gid("method_choice"), big, payload_sha256(big), chat_key=K_CHAT, default_action="choose_default",
                     deadline_at=DEADLINE, console=True)
    assert "choice=<option id>" not in card.text and "Method 39" in card.text and _actions(card.buttons) == ["reject"]


def test_with_the_console_a_long_card_keeps_its_header_as_the_last_line():
    payload, default = samples()["approve_l2"]
    long = payload.model_copy(update={"prompt": "x" * 6000})
    card = gate_card(CHAT, _gid("approve_l2"), long, "a" * 64, chat_key=K_CHAT, default_action=default, deadline_at=DEADLINE,
                     console=True)
    lines = card.text.splitlines()
    assert lines[-1] == "#Y3A1BD · rev 2 · stats.ab_test.fit" and lines[-2] == "…(cut)" and tg_len(card.text) <= TG_LIMIT
    l4, _ = samples()["confirm_l4"]
    objects = tuple(f"DROP TABLE warehouse.table_number_{n:04d}_with_a_long_name_x" for n in range(200))
    big = l4.model_copy(update={"body": l4.body.model_copy(update={"objects": objects})})
    card = gate_card(CHAT, _gid("confirm_l4"), big, payload_sha256(big), chat_key=K_CHAT, default_action="reject",
                     deadline_at=DEADLINE, console=True)
    assert _actions(card.buttons) == ["reject"] and "too long" in card.text and tg_len(card.text) <= TG_LIMIT
    assert card.text.splitlines()[-1] == "#Y3A1BD · rev 2 · stats.ab_test.fit"


def test_every_builder_takes_console_as_a_required_keyword_with_no_default():
    for builder in (gate_card, gate_restored_edit, gate_settled_edit, question_card, question_settled_edit,
                    question_hidden_edit):
        param = inspect.signature(builder).parameters["console"]
        assert param.kind is inspect.Parameter.KEYWORD_ONLY and param.default is inspect.Parameter.empty, builder.__name__
    with pytest.raises(TypeError):
        question_card(CHAT, "b_x", asked_items(), deadline_at=None)


def test_the_gate_golden_holds_the_console_form_of_every_case():
    for case in json.loads(GOLDEN_GATES.read_text(encoding="utf-8"))["cases"]:
        header = run_header(RUN, 2, case["payload"]["step_id"])
        assert case["text"].splitlines()[0] == header and case["console"]["text"].splitlines()[-1] == header
        assert case["settled"]["text"].splitlines()[0] == header and case["console"]["settled"]["text"].splitlines()[-1] == header


@pytest.mark.parametrize(("value", "expected"), [(None, False), ("", False), ("   ", False),
                                                 ("https://console.example.invalid", True)])
def test_console_configured_reads_the_console_url_by_the_gateways_rule(monkeypatch, value, expected):
    if value is None:
        monkeypatch.delenv("DS_WEBAPP_PUBLIC_URL", raising=False)
    else:
        monkeypatch.setenv("DS_WEBAPP_PUBLIC_URL", value)
    assert console_configured() is expected


@pytest.mark.parametrize("value", ["http://console.example.invalid", "https://console.example.invalid/", "console"])
def test_a_console_url_the_gateway_refuses_is_refused_by_name(monkeypatch, value):
    monkeypatch.setenv("DS_WEBAPP_PUBLIC_URL", value)
    with pytest.raises(ValueError, match="DS_WEBAPP_PUBLIC_URL must be an https:// URL"):
        console_configured()


def test_failure_words_cover_every_failure_and_the_kind_words_are_the_schedulers():
    assert set(FAILURE_WORDS) == set(get_args(Failure))
    assert gate_cards._KIND_WORDS == schedule._KIND_WORDS                         # copied, with this parity test
    assert failure_sentence("budget", ("llm_usd", "sandbox_seconds")) == (
        "It needs more model spend and sandbox CPU time than the run has left.")
    assert failure_sentence("transient", ()) == "A temporary problem stopped it several times."
    for stopped in ("drained", "superseded", "cancelled", "rejected"):
        assert failure_sentence(stopped, ()) == "It was stopped."


def test_option_labels_follow_the_table_of_section_32_2():
    items = {i.ask.param: i for i in asked_items()}
    assert option_label(items["metric"], "not_sure") == STOP_LABEL
    assert (option_label(items["metric"], "auc"), option_label(items["metric"], "f1")) == ("Area under the curve", "F1 score")
    assert (option_label(items["paired"], "true"), option_label(items["paired"], "false")) == ("Yes", "No")
    unlabelled = dataclasses.replace(items["paired"], ask=items["paired"].ask.model_copy(update={"value_labels": {}}))
    assert (option_label(unlabelled, "true"), option_label(unlabelled, "false")) == ("Yes", "No")
    failed = failed_item()
    assert [option_label(failed, o) for o in failed.options] == [
        "Try the step again", "Skip this step and go on without it", "Stop the run here"]
    bare = QuestionItem("q_x", "Pick", ("retry", "a", "not_sure"))
    assert [option_label(bare, o) for o in bare.options] == ["retry", "a", STOP_LABEL]
    assert option_label(items["alpha"], "0.05") == "0.05"                    # anything else: the id


def test_the_question_ask_schema_is_the_generated_one():
    expected = (json.dumps(TypeAdapter(QuestionAsk).json_schema(), indent=2, sort_keys=True, ensure_ascii=True) + "\n").encode()
    if os.environ.get("DSA_WRITE_SCHEMAS") == "1":
        ASK_SCHEMA.write_bytes(expected)
    assert ASK_SCHEMA.read_bytes().replace(b"\r\n", b"\n") == expected


@pytest.mark.parametrize("member", ["param", "step_failed"])
def test_each_question_ask_golden_validates_and_dumps_back_equal(member):
    raw = json.loads((ROOT / "contracts" / "golden" / f"question_ask_{member}.v1.json").read_text(encoding="utf-8"))
    ask = TypeAdapter(QuestionAsk).validate_python(raw)
    assert ask.kind == member and ask.model_dump(mode="json") == raw
    assert set(raw) == set(type(ask).model_fields)                           # every field written out
