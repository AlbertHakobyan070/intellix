"""Gate and question cards, callbacks and the reply route (docs/contracts/M3b.md §10; M3-6 acceptance: Cards, Binding).

The builders are pure, so their goldens (`contracts/golden/gate_card.v1.json`, `question_card.v1.json`) are exact.
DSA_WRITE_SCHEMAS=1
rewrites them from the builders; the cases were then read through by eye against §10.1 (the goldens are not independent of the
code, which is the only difference from M2a's hand-written progress goldens). The callbacks and replies run on a real PTB
`Application` over the fake Bot API with a fake store; the SQL reads run under `SET ROLE dsa_gateway`."""
import json
import os
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import pytest
from psycopg_pool import AsyncConnectionPool
from telegram import Update
from telegram.ext import Application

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
from ds_agents.engine.program import QuestionAnswer, QuestionItem
from ds_agents.engine.state import gate_id, question_id
from ds_agents.gateway import gate_cards, handlers
from ds_agents.gateway.config import GatewayConfig
from ds_agents.gateway.gate_cards import (
    AssignmentSyntax,
    GateCardRow,
    QuestionCardRow,
    TrackedCard,
    gate_card,
    gate_restored_edit,
    gate_settled_edit,
    parse_assignments,
    question_card,
    question_hidden_edit,
    question_settled_edit,
    run_header,
)
from ds_agents.gateway.handlers import Deps, register
from ds_agents.payloads import CALLBACK_DATA, TG_LIMIT, tg_len
from tests.gateway.fakebot import OWNER_ID, FakeBotApi, callback_update, make_bot, message_update

ROOT = Path(__file__).resolve().parents[2]
GOLDEN_GATES = ROOT / "contracts" / "golden" / "gate_card.v1.json"
GOLDEN_QUESTIONS = ROOT / "contracts" / "golden" / "question_card.v1.json"
RUN = "run_01JCX8Z4M6Q9R2T5V7W0Y3A1BD"
CHAT = 4242
DEADLINE = datetime(2026, 11, 8, 12, 0, tzinfo=UTC)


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
    card = gate_card(CHAT, _gid(kind), payload, sha, default_action=default, deadline_at=deadline, reply_to_message_id=7)
    settled = gate_settled_edit(_gid(kind), payload, "approved", "owner:4242")
    return {"name": kind, "gate_id": _gid(kind), "payload": payload.model_dump(mode="json"), "payload_sha256": sha,
            "default_action": default, "deadline_at": None if deadline is None else deadline.isoformat(), "text": card.text,
            "buttons": dump(card.buttons), "track": card.track.model_dump(mode="json", exclude_none=True),
            "settled": {"text": settled.text, "target": settled.target.model_dump(mode="json", exclude_none=True)}}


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
                             run_id=RUN, revision=2, step_id="stats.ab_test.fit")
        answers = [QuestionAnswer(items[0].question_id, "defaulted", items[0].default_option, items[0].default_option)]
        edit = question_settled_edit(batch, sorted(items, key=lambda i: i.question_id), answers, run_id=RUN, revision=2,
                                     step_id="stats.ab_test.fit")
        out.append({"name": name, "batch_id": batch, "items": [i.__dict__ | {"options": list(i.options)} for i in items],
                    "deadline_at": DEADLINE.isoformat(), "text": card.text, "buttons": dump(card.buttons),
                    "track": card.track.model_dump(mode="json", exclude_none=True),
                    "settled": {"answered": answers[0].question_id, "text": edit.text, "buttons": dump(edit.buttons)}})
    return out


def _write(path: Path, source: str, cases: list[dict]) -> None:
    path.write_bytes((json.dumps({"source": source, "cases": cases}, indent=1, ensure_ascii=True) + "\n").encode("ascii"))


GATE_SOURCE = ("docs/contracts/M3b.md section 10. One case per gate kind: the card of an open gate and the edit of a "
               "settled one. "
               "Written by DSA_WRITE_SCHEMAS=1 from gateway/gate_cards.py and read through against section 10.1; a card's text "
               "names the instant a default applies, because the builder has no clock.")
QUESTION_SOURCE = ("docs/contracts/M3b.md section 10. An AskOwner batch (options, a default) and a parameter batch (options, a "
                   "free-text default, no default), each with the edit after its first question was defaulted. Written by "
                   "DSA_WRITE_SCHEMAS=1 from gateway/gate_cards.py and read through against section 10.1.")


def test_the_goldens_are_the_builders_output():
    if os.environ.get("DSA_WRITE_SCHEMAS") == "1":
        _write(GOLDEN_GATES, GATE_SOURCE, [gate_case(k) for k in samples()])
        _write(GOLDEN_QUESTIONS, QUESTION_SOURCE, question_cases())
    assert json.loads(GOLDEN_GATES.read_text(encoding="utf-8"))["cases"] == json.loads(
        json.dumps([gate_case(k) for k in samples()]))
    assert json.loads(GOLDEN_QUESTIONS.read_text(encoding="utf-8"))["cases"] == json.loads(json.dumps(question_cases()))


def test_the_gate_golden_holds_one_case_per_kind():
    golden = json.loads(GOLDEN_GATES.read_text(encoding="utf-8"))["cases"]
    assert [c["name"] for c in golden] == list(samples())
    assert {c["payload"]["kind"] for c in golden} == {"plan", "approve_l2", "approve_l3", "confirm_l4", "review", "deviation",
                                                       "method_choice", "report", "phase"}


@pytest.mark.parametrize("kind", list(samples()))
def test_a_gate_card_matches_its_golden_case(kind):
    golden = next(c for c in json.loads(GOLDEN_GATES.read_text(encoding="utf-8"))["cases"] if c["name"] == kind)
    payload = GatePayload.model_validate(golden["payload"])
    assert payload_sha256(payload) == golden["payload_sha256"]
    deadline = None if golden["deadline_at"] is None else datetime.fromisoformat(golden["deadline_at"])
    card = gate_card(CHAT, golden["gate_id"], payload, golden["payload_sha256"], default_action=golden["default_action"],
                     deadline_at=deadline, reply_to_message_id=7)
    assert card.text == golden["text"] and dump(card.buttons) == golden["buttons"]
    assert card.track.model_dump(mode="json", exclude_none=True) == golden["track"] and card.reply_to_message_id == 7


def test_a_gate_card_is_tracked_by_gate_run_step_and_revision():
    payload, default = samples()["approve_l2"]
    card = gate_card(CHAT, _gid("approve_l2"), payload, payload_sha256(payload), default_action=default, deadline_at=DEADLINE)
    track = card.track
    assert (track.kind, track.run_id, track.gate_id, track.step_id, track.revision) == (
        "gate", RUN, _gid("approve_l2"), "stats.ab_test.fit", 2)
    plan, _ = samples()["plan"]
    plan_card = gate_card(CHAT, _gid("plan"), plan, payload_sha256(plan), default_action="reject", deadline_at=None)
    assert plan_card.track.step_id is None


def test_every_button_fits_the_callback_grammar_and_53_bytes():
    seen = []
    for kind, (payload, default) in samples().items():
        sha = payload_sha256(payload)
        for row in gate_card(CHAT, _gid(kind), payload, sha, default_action=default, deadline_at=DEADLINE).buttons:
            seen += [b.callback_data for b in row]
    for items in question_items().values():
        for row in question_card(CHAT, "b_" + items[0].question_id[2:], items, deadline_at=DEADLINE).buttons:
            seen += [b.callback_data for b in row]
    assert seen and all(CALLBACK_DATA.fullmatch(data) and len(data.encode()) <= 53 for data in seen)


def test_the_buttons_of_each_kind():
    def actions(kind):
        payload, default = samples()[kind]
        card = gate_card(CHAT, _gid(kind), payload, payload_sha256(payload), default_action=default, deadline_at=DEADLINE)
        return [b.callback_data.split(":")[1] for row in card.buttons for b in row]

    assert actions("plan") == ["approve", "edit", "reject"]                  # only a plan can be edited
    assert actions("method_choice") == ["choose", "choose", "reject"]
    for kind in ("approve_l2", "approve_l3", "confirm_l4", "review", "deviation", "report", "phase"):
        assert actions(kind) == ["approve", "reject"]
    plan, _ = samples()["method_choice"]
    sha = payload_sha256(plan)
    card = gate_card(CHAT, _gid("method_choice"), plan, sha, default_action="choose_default", deadline_at=DEADLINE)
    arg = _gid("method_choice").removeprefix("gate_") + "-" + sha[:8]
    assert [b.callback_data for row in card.buttons for b in row] == [f"gate:choose:{arg}-0", f"gate:choose:{arg}-1",
                                                                     f"gate:reject:{arg}"]


def test_a_card_states_the_consequence_of_a_timeout():
    text = {k: gate_case(k)["text"] for k in samples()}
    assert "Default at 2026-11-08 12:00 UTC: reject." in text["approve_l2"]
    assert "Default at 2026-11-08 12:00 UTC: approve." in text["review"]
    assert "choose welch" in text["method_choice"]
    assert "No deadline" in text["plan"] and "No deadline" in text["phase"]


def test_the_report_card_has_no_countdown_and_no_default_line():
    payload, _ = samples()["report"]
    for deadline in (None, DEADLINE):                  # even if a deadline were passed, L-36
        text = gate_card(CHAT, _gid("report"), payload, payload_sha256(payload), default_action="approve",
                         deadline_at=deadline).text
        assert "Default" not in text and "default" not in text and "UTC" not in text and "deadline" not in text
        assert "Arm B wins by 3.1 points" in text


def test_the_l4_card_lists_every_object_verbatim_and_has_no_default_beyond_reject():
    payload, _ = samples()["confirm_l4"]
    text = gate_card(CHAT, _gid("confirm_l4"), payload, payload_sha256(payload), default_action="reject",
                     deadline_at=DEADLINE).text
    assert "DROP TABLE warehouse.sales_2025" in text and "TRUNCATE staging.events" in text
    assert "Reject if unanswered." in text and "Default at" not in text and "approve" not in text.lower().replace("approved", "")


def test_a_card_scrubs_secrets_and_stays_within_telegrams_limit():
    payload, default = samples()["approve_l2"]
    leaky = payload.model_copy(update={"prompt": "use key sk-ant-api03-abcdefghijklmnopqrstuvwxyz0123456789 " + "x" * 6000})
    card = gate_card(CHAT, _gid("approve_l2"), leaky, "a" * 64, default_action=default, deadline_at=DEADLINE)
    assert "sk-ant-api03-abcdefghijklmnopqrstuvwxyz0123456789" not in card.text
    assert tg_len(card.text) <= TG_LIMIT and card.text.endswith("(cut)")


def test_a_deviation_card_prints_a_sides_marker_as_it_is_and_still_scrubs_a_secret_shaped_side():
    """B-89: the runtime scrubs both sides with the environment's secret values before it builds the payload, so a side holds
    `[redacted:<NAME>]`, never the value; the card keeps its own pattern scrub and reads no environment."""
    key = "sk-ant-api03-abcdefghijklmnopqrstuvwxyz0123456789"
    body = DeviationBody(locked={"note": "rate from [redacted:DSA_TEST_TOKEN]"}, proposed={"note": f"use {key}"}, reason="r",
                         field="locked.note")
    payload = _base("deviation", body)
    text = gate_card(CHAT, _gid("deviation"), payload, payload_sha256(payload), default_action="reject",
                     deadline_at=DEADLINE).text
    assert 'Locked: {"note": "rate from [redacted:DSA_TEST_TOKEN]"}' in text
    assert key not in text and 'Proposed: {"note": "use [redacted:sk]"}' in text


def test_a_settled_gate_edit_has_the_outcome_and_no_buttons():
    payload, _ = samples()["plan"]
    edit = gate_settled_edit(_gid("plan"), payload, "rejected", "owner:4242")
    assert edit.buttons == () and "Rejected by owner:4242" in edit.text
    assert (edit.target.kind, edit.target.gate_id) == ("gate", _gid("plan"))
    hidden = gate_settled_edit(_gid("plan"), payload, "hidden", "", note="")
    assert "No longer needed: the plan changed" in hidden.text and hidden.buttons == ()
    with pytest.raises(ValueError):
        gate_settled_edit(_gid("plan"), payload, "open", "")


def test_the_question_card_has_a_button_per_option_use_defaults_and_names_what_has_no_default():
    items = question_items()["params"]
    card = question_card(CHAT, "b_" + items[0].question_id[2:], sorted(items, key=lambda i: i.question_id), deadline_at=DEADLINE,
                         run_id=RUN, step_id=None)
    assert "No default: waiting for you." in card.text and "name=value" in card.text
    flat = [b for row in card.buttons for b in row]
    assert [b.callback_data.split(":")[1] for b in flat].count("opt") == 2 and flat[-1].callback_data.startswith("q:default:")
    assert card.track.kind == "question" and card.track.batch_id.startswith("b_") and card.track.run_id == RUN
    ask = question_items()["ask_owner"]
    plain = question_card(CHAT, "b_" + ask[0].question_id[2:], ask, deadline_at=None)
    assert [b.text for b in plain.buttons[0]] == ["retry", "skip", "abort"] and len(plain.buttons) == 2


def _actions(buttons):
    return [b.callback_data.split(":")[1] for row in buttons for b in row]


def test_a_question_card_with_more_options_than_fit_has_no_option_buttons_and_names_the_reply_route():
    many = QuestionItem(question_id(RUN, "many"), "Pick one", tuple(f"o{i}" for i in range(40)), "o1")
    card = question_card(CHAT, "b_x", [many], deadline_at=None)
    assert _actions(card.buttons) == ["default"] and "name=value" in card.text
    edit = question_settled_edit("b_x", [many], [])
    assert _actions(edit.buttons) == ["default"] and "name=value" in edit.text


def test_five_questions_of_four_options_open_a_card_without_option_buttons():
    items = [QuestionItem(question_id(RUN, f"s{n}"), f"q{n}: Pick", tuple(f"o{i}" for i in range(4))) for n in range(5)]
    card = question_card(CHAT, "b_x", items, deadline_at=None)
    assert "opt" not in _actions(card.buttons) and "name=value" in card.text


def test_a_method_choice_with_too_many_options_still_has_a_card_with_reject():
    payload, _ = samples()["method_choice"]
    body = payload.body.model_copy(update={"options": tuple(ChoiceOption(id=f"m{i}", label=f"Method {i}") for i in range(40))})
    big = payload.model_copy(update={"body": body})
    card = gate_card(CHAT, _gid("method_choice"), big, payload_sha256(big), default_action="choose_default", deadline_at=DEADLINE)
    assert _actions(card.buttons) == ["reject"] and "Method 39" in card.text


def test_l4_card_lists_every_object_or_offers_no_confirm():
    payload, _ = samples()["confirm_l4"]
    objects = tuple(f"DROP TABLE warehouse.table_number_{n:04d}_with_a_long_name_x" for n in range(200))
    big = payload.model_copy(update={"body": payload.body.model_copy(update={"objects": objects})})
    card = gate_card(CHAT, _gid("confirm_l4"), big, payload_sha256(big), default_action="reject", deadline_at=DEADLINE)
    assert tg_len(card.text) <= TG_LIMIT and not all(o in card.text for o in objects)      # 200 objects do not fit
    assert _actions(card.buttons) == ["reject"] and "too long" in card.text


def test_question_edits_show_answers_and_keep_buttons_only_for_what_is_open():
    items = sorted(question_items()["params"], key=lambda i: i.question_id)
    first = QuestionAnswer(items[0].question_id, "answered", "auc", "auc")
    edit = question_settled_edit("b_x", items, [first])
    assert "→ auc (answered)" in edit.text and "Settled" not in edit.text
    assert (edit.target.kind, edit.target.batch_id) == ("question", "b_x")
    done = question_settled_edit("b_x", items, [QuestionAnswer(i.question_id, "defaulted", i.default_option, i.default_option)
                                                for i in items])
    assert "Settled" in done.text and done.buttons == ()
    hidden = question_hidden_edit("b_x", items)
    assert "No longer needed: the plan changed" in hidden.text and hidden.buttons == ()


def test_question_edits_keep_the_run_header_when_given_the_run():
    items = sorted(question_items()["params"], key=lambda i: i.question_id)
    run = "run_01JD0000000000000000000009"
    settled = question_settled_edit("b_x", items, [], run_id=run, revision=2, step_id="s1")
    hidden = question_hidden_edit("b_x", items, run_id=run, revision=2, step_id="s1")
    head = gate_cards.run_header(run, 2, "s1")
    assert settled.text.startswith(head + "\n") and hidden.text.startswith(head + "\n")
    assert not question_settled_edit("b_x", items, []).text.startswith("#")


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
async def bot(tmp_path, monkeypatch):
    monkeypatch.setattr(handlers, "CALLBACKS", dict(handlers.CALLBACKS))
    api, store = FakeBotApi(), FakeStore()
    deps = Deps(config=GatewayConfig(bot_token=api.token, owner_id=OWNER_ID, console_url=None, inbox=tmp_path / "inbox"),
                store=store, status=lambda: None)
    app = Application.builder().bot(make_bot(api)).updater(None).build()
    register(app, deps)
    gate_cards.register()
    await app.initialize()
    api.calls.clear()

    class Bot:
        async def feed(self, update):
            await app.process_update(Update.de_json(update, app.bot))

    out = Bot()
    out.api, out.store, out.deps = api, store, deps
    yield out
    await app.shutdown()


def seed_gate(store, kind="approve_l2") -> tuple[str, str, GatePayload]:
    payload, _ = samples()[kind]
    gid, sha = _gid(kind), payload_sha256(payload)
    store.gates[gid] = GateCardRow(gid, RUN, sha, "open", payload.model_dump(mode="json"))
    return gid, sha, payload


def arg_of(gid, sha):
    return gid.removeprefix("gate_") + "-" + sha[:8]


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


async def test_a_stale_sha8_writes_no_command_and_says_so(bot):
    gid, sha, _ = seed_gate(bot.store)
    stale = gid.removeprefix("gate_") + "-" + ("0" if sha[0] != "0" else "1") + sha[1:8]
    await bot.feed(callback_update(f"gate:approve:{stale}"))
    assert bot.store.rows == [] and answer_text(bot) == "This card is out of date"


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
    card = gate_card(CHAT, _gid("method_choice"), big, payload_sha256(big), default_action="choose_default", deadline_at=DEADLINE)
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
    card = gate_card(CHAT, _gid(kind), payload, payload_sha256(payload), default_action=default, deadline_at=DEADLINE)
    assert card.text.splitlines()[0] == want
    settled = gate_settled_edit(_gid(kind), payload, "approved", "owner:4242")
    assert settled.text.splitlines()[0] == want
    restored = gate_restored_edit(_gid(kind), payload, payload_sha256(payload), default_action=default, deadline_at=DEADLINE)
    assert restored.text.splitlines()[0] == want and restored.text == card.text


def test_two_runs_with_the_same_goal_get_different_headers_on_their_cards():
    """B-49: the plan cards of two runs that carry the same title and prompt are told apart by their first line."""
    payload, default = samples()["plan"]
    other_run = "run_01JCX8Z4M6Q9R2T5V7W0Y3A2QK"
    other = payload.model_copy(update={"run_id": other_run})
    first = gate_card(CHAT, _gid("plan"), payload, payload_sha256(payload), default_action=default, deadline_at=None)
    second = gate_card(CHAT, gate_id(other_run, "card:plan"), other, payload_sha256(other), default_action=default,
                       deadline_at=None)
    assert first.text.splitlines()[0] == "#Y3A1BD · rev 2" and second.text.splitlines()[0] == "#Y3A2QK · rev 2"
    assert first.text.splitlines()[1:] == second.text.splitlines()[1:]


def test_a_question_card_with_a_run_opens_with_the_header_and_one_without_has_none():
    items = question_items()["ask_owner"]
    with_run = question_card(CHAT, "b_x", items, deadline_at=None, run_id=RUN, step_id="stats.ab_test.fit")
    assert with_run.text.splitlines()[0] == run_header(RUN, None, "stats.ab_test.fit") == "#Y3A1BD · stats.ab_test.fit"
    revised = question_card(CHAT, "b_x", items, deadline_at=None, run_id=RUN, revision=2)
    assert revised.text.splitlines()[0] == "#Y3A1BD · rev 2"
    assert with_run.text.splitlines()[1].startswith("❓")
    assert question_card(CHAT, "b_x", items, deadline_at=None).text.startswith("❓")


def test_a_header_is_never_cut_off_by_a_long_card():
    payload, default = samples()["approve_l2"]
    long = payload.model_copy(update={"prompt": "x" * 6000})
    card = gate_card(CHAT, _gid("approve_l2"), long, "a" * 64, default_action=default, deadline_at=DEADLINE)
    assert card.text.splitlines()[0] == "#Y3A1BD · rev 2 · stats.ab_test.fit" and tg_len(card.text) <= TG_LIMIT
