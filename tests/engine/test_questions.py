"""Questions (docs/contracts/M3b.md §9; M3-6 acceptance: Questions, Re-drive, Timeout, Branch-local).

Runs on M1's throwaway databases (the `pg` marker): the SQL entry points through a connection and `handle_answer` through the real
`CommandPump`, with the harness of `test_gates.py`."""
import functools
import json
from datetime import UTC, timedelta
from pathlib import Path

import pytest
from psycopg.types.json import Jsonb

from ds_agents.engine import questions
from ds_agents.engine.actions import AskOwner
from ds_agents.engine.program import Explain, ParamAsk, QuestionBatch, QuestionItem, StepFailedAsk
from ds_agents.engine.state import CROCKFORD, question_id
from ds_agents.plan.catalogue import load_catalogue
from ds_agents.plan.compiler import ParamQuestion
from ds_agents.policy.data_policy import column_alias
from tests.engine.support import run_id as support_run_id
from tests.engine.test_gates import RUN, Env

STEP = "stats.ab_test.fit"


@pytest.fixture
async def env(pg_dsn):
    e = Env(pg_dsn)
    e.add_run()
    try:
        yield e
    finally:
        for pump in e.pumps:
            await pump.close()


def qid(slot):
    return question_id(RUN, slot)


def retry_skip_abort(slot="1:t.a:1:ask_owner") -> QuestionBatch:
    item = QuestionItem(qid(slot), "Step t.a failed (error). Retry, skip or abort?", ("retry", "skip", "abort"), "abort",
                        "Default: abort")
    return QuestionBatch(questions.batch_id(RUN, slot), (item,), 3600)


def mixed(slot="mix") -> QuestionBatch:
    return QuestionBatch(questions.batch_id(RUN, f"{slot}:first"), (
        QuestionItem(qid(f"{slot}:metric"), "metric: Which metric?", ("auc", "f1"), "auc", "Default: auc"),
        QuestionItem(qid(f"{slot}:alpha"), "alpha: Significance level", (), json.dumps(0.05), "Default: 0.05"),
        QuestionItem(qid(f"{slot}:holdout"), "holdout: Holdout column")), 3600)


async def open_batch(env, batch, *, step_id=STEP, attempt=None):
    async with env.tx() as conn:
        return await questions.open_batch(conn, run_id=RUN, batch=batch, step_id=step_id, owner_attempt=attempt)


def rows(env):
    return env.sql("SELECT id, status, answer, answered_by, default_option FROM core.questions ORDER BY id")


def row_of(env, question):
    return next(r for r in rows(env) if r[0] == question)


async def ask(env, batch_id, *, actor="telegram:42", **payload):
    cid = env.command("answer", {"batch_id": batch_id, **payload}, actor=actor)
    await env.pump().run_once()
    return env.result(cid)[1]


def make_due(env):
    env.sql("UPDATE core.questions SET deadline_at = now() - interval '1 second'")


# --- ids --------------------------------------------------


def test_batch_ids_are_b_plus_a_slot_hash():
    first, again = questions.batch_id(RUN, "s:1:ask_owner"), questions.batch_id(RUN, "s:1:ask_owner")
    other = questions.batch_id(RUN, "x")
    assert first == again != other and first.startswith("b_") and len(first) == 28 and set(first[2:]) <= set(CROCKFORD)
    assert questions.batch_id(support_run_id(2), "s:1:ask_owner") != first


def test_an_ask_owner_is_a_one_question_batch_whose_id_hashes_the_same_slot():
    action = AskOwner(question_id=qid("1:t.a:1:ask_owner"), step_id="t.a", revision=1, attempt=1, failure="error",
                      prompt="Step t.a failed (error). Retry, skip or abort?", step_title="t.a")
    batch = questions.questions_for(action, 600)
    assert batch.batch_id == questions.batch_id(RUN, "1:t.a:1:ask_owner") and batch.timeout_s == 600
    (item,) = batch.items
    assert (item.question_id, item.options, item.default_option, item.text) == (
        action.question_id, ("retry", "skip", "abort"), "abort", action.prompt)


# --- opening and the card --------------------------------------------------


async def test_a_batch_is_one_card_and_one_event_per_question(env):
    batch = mixed()
    assert sorted(await open_batch(env, batch)) == sorted(i.question_id for i in batch.items)
    assert len(rows(env)) == 3 and len(env.events("question.asked")) == 3
    ((key, kind, payload),) = env.outbox()
    first = env.sql("SELECT min(seq) FROM core.events WHERE kind = 'question.asked'")[0][0]
    assert (key, kind) == (f"{RUN}:question:{first}", "tg.send") and payload["chat_id"] == 42
    assert payload["track"] == {"kind": "question", "run_id": RUN, "batch_id": batch.batch_id, "step_id": STEP}
    assert "No default: waiting for you." in payload["text"] and payload["reply_to_message_id"] == 9
    stored = env.sql("SELECT question, options, default_option, consequence, step_id, owner_attempt, deadline_at IS NOT NULL "
                     "FROM core.questions WHERE id = %s", (batch.items[0].question_id,))[0]
    assert stored == ("metric: Which metric?", [{"id": "auc", "label": "auc"}, {"id": "f1", "label": "f1"}], "auc",
                      "Default: auc", STEP, None, True)
    (_, actor, data), *_ = env.events("question.asked")
    assert actor == "service:orchestrator" and data["batch_id"] == batch.batch_id and data["owner_attempt"] is None


async def test_the_card_states_the_rows_deadline_and_how_long_after_the_ask_it_is(env):
    """F2 (2026-11-26): the intake params batch (14400 s) asked at 00:46Z said "Defaults apply at 04:46 UTC"; it was read as
    Yerevan time (UTC+4), so 00:46Z. The deadline is the row's, 4 h after the ask, and nothing is due before it."""
    batch = QuestionBatch(mixed("f2").batch_id, mixed("f2").items, 14400)
    await open_batch(env, batch)
    ((deadline, asked),) = set(env.sql("SELECT deadline_at, created_at FROM core.questions"))
    assert deadline - asked == timedelta(hours=4)
    text = env.outbox("tg.send")[0][2]["text"]
    assert f"Defaults apply at {deadline.astimezone(UTC):%Y-%m-%d %H:%M} UTC (4 h 0 min after it was asked)." in text.splitlines()
    async with env.tx() as conn:
        assert await questions.expire_due(conn, RUN) == 0                       # 4 minutes (or 3 h 59) in: not due


async def test_an_in_step_batch_records_its_owner_attempt(env):
    await open_batch(env, retry_skip_abort("ask"), attempt=2)
    assert env.one("SELECT owner_attempt FROM core.questions") == 2
    assert env.events("question.asked")[0][2]["owner_attempt"] == 2


async def test_a_redrive_adds_no_row_no_event_and_no_card(env):
    batch = mixed()
    await open_batch(env, batch)
    snapshot = (rows(env), env.counts())
    assert await open_batch(env, batch) == []
    assert (rows(env), env.counts()) == snapshot


async def test_a_run_with_no_chat_gets_no_card_and_a_degradation(env):
    other = "run_01JCX8Z4M6Q9R2T5V7W0Y3A1BE"
    env.add_run(chat=False, run=other)
    async with env.tx() as conn:
        await questions.open_batch(conn, run_id=other, batch=retry_skip_abort(), step_id=STEP, owner_attempt=None)
    assert env.outbox() == []
    ((_, _, data),) = env.events("service.degraded", run=other)
    assert data == {"service": "gateway_cards", "reason": "gate_card_no_chat"}


async def test_answers_of_waits_for_every_question(env):
    batch = retry_skip_abort()
    await open_batch(env, batch)
    async with env.tx() as conn:
        assert await questions.answers_of(conn, batch.batch_id) is None
    await ask(env, batch.batch_id, question_id=batch.items[0].question_id, option="skip")
    async with env.tx() as conn:
        got = await questions.answers_of(conn, batch.batch_id)
        assert await questions.answers_of(conn, "b_nothing") is None
    assert got[batch.items[0].question_id].status == "answered" and got[batch.items[0].question_id].option == "skip"


# --- answering --------------------------------------------------


async def test_an_option_answer_is_recorded_with_its_event_and_card_edit(env):
    batch = retry_skip_abort()
    await open_batch(env, batch)
    result = await ask(env, batch.batch_id, question_id=batch.items[0].question_id, option="retry")
    assert (result["ok"], result["code"]) == (True, "applied")
    (_, status, ans, by, _), = rows(env)
    assert (status, ans, by) == ("answered", {"option": "retry", "value": "retry"}, "owner:42")
    ((_, actor, data),) = env.events("question.answered")
    assert actor == "owner:42" and data == {"question_id": batch.items[0].question_id, "batch_id": batch.batch_id,
                                           "option": "retry", "answered_by": "owner:42"}
    seq = env.one("SELECT seq FROM core.events WHERE kind = 'question.answered'")
    ((edit_key, _, edit),) = env.outbox("tg.edit")
    assert edit_key == f"{RUN}:notice:{seq}" and edit["target"] == {"kind": "question", "batch_id": batch.batch_id}
    assert "→ retry (answered)" in edit["text"] and "Settled" in edit["text"]
    assert env.substrate.reconciled == [RUN]


async def test_each_answer_outcome(env):
    batch = retry_skip_abort()
    item = batch.items[0].question_id
    await open_batch(env, batch)
    assert (await ask(env, "b_nothing", question_id=item, option="retry"))["code"] == "not_found"
    assert (await ask(env, batch.batch_id, question_id=qid("else"), option="retry"))["code"] == "not_found"
    assert (await ask(env, batch.batch_id, question_id=item, option="maybe"))["code"] == "invalid_payload"
    assert (await ask(env, batch.batch_id, option="retry"))["code"] == "not_found"                    # no question named
    assert (await ask(env, batch.batch_id, question_id=item, option="skip", use_defaults=True))["code"] == "invalid_payload"
    assert (await ask(env, batch.batch_id))["code"] == "invalid_payload"
    for actor in ("cli", "system"):
        result = await ask(env, batch.batch_id, question_id=item, option="skip", actor=actor)
        assert result["code"] == "invalid_payload" and "owner" in result["message"]
    assert row_of(env, item)[1] == "open"
    assert (await ask(env, batch.batch_id, question_id=item, option="skip", actor="console:7"))["code"] == "applied"
    assert row_of(env, item)[3] == "owner:7"
    assert (await ask(env, batch.batch_id, question_id=item, option="skip"))["code"] == "already"
    other = await ask(env, batch.batch_id, question_id=item, option="abort")
    assert (other["code"], "answered" in other["message"]) == ("invalid_state", True)
    assert len(env.events("question.answered")) == 1


async def test_values_answer_named_and_numbered_fields_of_the_batch(env):
    batch = mixed()
    await open_batch(env, batch)
    by_name = {i.text.split(":")[0]: i.question_id for i in batch.items}
    unknown = await ask(env, batch.batch_id, values={"alpha": 0.1, "nope": 1})
    wrong_option = await ask(env, batch.batch_id, values={"metric": "rmse"})
    assert unknown["code"] == wrong_option["code"] == "invalid_payload"
    assert [r[1] for r in rows(env)] == ["open"] * 3                          # nothing was written
    assert (await ask(env, batch.batch_id, values={"1": "col_7"}))["code"] == "invalid_payload"      # a named item has no number
    result = await ask(env, batch.batch_id, values={"alpha": 0.1, "metric": "f1", "holdout": "col_7"})
    assert result["code"] == "applied"
    assert row_of(env, by_name["alpha"])[2] == {"option": None, "value": 0.1}
    assert row_of(env, by_name["metric"])[2] == {"option": "f1", "value": "f1"}
    assert row_of(env, by_name["holdout"])[2] == {"option": None, "value": "col_7"}
    assert len(env.events("question.answered")) == 3 and len(env.outbox("tg.edit")) == 1
    assert (await ask(env, batch.batch_id, values={"alpha": 0.1}))["code"] == "already"
    assert (await ask(env, batch.batch_id, values={"alpha": 0.2}))["code"] == "invalid_state"


async def test_a_value_that_reads_like_another_answer_of_the_batch_is_refused_by_name(env):
    """F3 (2026-11-26): `x_column=order_date y_column=amount` once stored one value; a value starting `<a name of the batch>=` is
    refused and nothing is written; a value with `=` that names no item, or with `name ==` / `name =`, is stored."""
    batch = mixed("f3")
    await open_batch(env, batch)
    refused = await ask(env, batch.batch_id, values={"holdout": "order_date alpha=0.1"})
    assert refused["code"] == "invalid_payload"
    assert refused["message"] == ("The answer to holdout reads like another answer (alpha=...): put each name=value on its own "
                                  "line.")
    assert (await ask(env, batch.batch_id, values={"holdout": "alpha=0.1"}))["code"] == "invalid_payload"
    assert [r[1] for r in rows(env)] == ["open"] * 3                          # nothing was written
    assert (await ask(env, batch.batch_id, values={"holdout": "y=x+1"}))["code"] == "applied"
    for n, value in enumerate(("alpha == 3", "ratio alpha = 2", "alpha==3")):     # the review of 2026-11-26: not `name=`
        other = mixed(f"f3:{n}")
        await open_batch(env, other)
        assert (await ask(env, other.batch_id, values={"holdout": value}))["code"] == "applied", value


async def test_an_item_with_no_name_is_answered_by_its_position(env):
    items = (QuestionItem(qid("n:b"), "Pick the column to hold out"), QuestionItem(qid("n:a"), "Pick the target column"))
    batch = QuestionBatch(questions.batch_id(RUN, "n:first"), items, 60)
    await open_batch(env, batch)
    first = sorted(i.question_id for i in items)[0]                          # by position among the ids, as the card numbers
    assert (await ask(env, batch.batch_id, values={"1": "y", "3": "z"}))["code"] == "invalid_payload"
    assert (await ask(env, batch.batch_id, values={"1": "y"}))["code"] == "applied"
    assert row_of(env, first)[2] == {"option": None, "value": "y"}


async def test_use_defaults_answers_every_open_question_that_has_one_as_the_owner(env):
    batch = mixed()
    await open_batch(env, batch)
    result = await ask(env, batch.batch_id, use_defaults=True)
    assert result["code"] == "applied"
    by_name = {i.text.split(":")[0]: i.question_id for i in batch.items}
    metric, alpha, holdout = (row_of(env, by_name[n]) for n in ("metric", "alpha", "holdout"))
    assert metric[1:4] == ("answered", {"option": "auc", "value": "auc"}, "owner:42")      # answered, since the owner chose it
    assert alpha[1:4] == ("answered", {"option": "0.05", "value": 0.05}, "owner:42")
    assert holdout[1] == "open"                                                          # no default: still waiting
    assert [k for k, _, _ in env.events() if k.startswith("question.") and k != "question.asked"] == ["question.answered"] * 2
    assert (await ask(env, batch.batch_id, use_defaults=True))["code"] == "invalid_state"
    await ask(env, batch.batch_id, values={"holdout": "c"})
    assert (await ask(env, batch.batch_id, use_defaults=True))["code"] == "invalid_state"    # holdout was answered, not defaulted


async def test_use_defaults_again_on_a_batch_settled_by_its_defaults_is_already(env):
    batch = retry_skip_abort()
    await open_batch(env, batch)
    assert (await ask(env, batch.batch_id, use_defaults=True))["code"] == "applied"
    assert (await ask(env, batch.batch_id, use_defaults=True))["code"] == "already"


async def test_an_answer_to_a_cancelled_question_is_invalid_state(env):
    batch = retry_skip_abort()
    await open_batch(env, batch)
    async with env.tx() as conn:
        assert await questions.cancel_where(conn, RUN, "run ended") == 1
    result = await ask(env, batch.batch_id, question_id=batch.items[0].question_id, option="skip")
    assert (result["code"], "cancelled" in result["message"]) == ("invalid_state", True)
    ((_, _, data),) = env.events("question.cancelled")
    # the env's run is redacted: its card names where the details are, never the reason (round 5, ruling 1); the event keeps it
    note = "Cancelled: The details stay on the PC under redacted: open the run in the console or the logs."
    assert data["reason"] == "run ended" and env.outbox("tg.edit")[0][2]["text"].splitlines()[-1] == f"➖ {note}"


# --- timeouts --------------------------------------------------


async def test_expire_due_defaults_what_is_due_and_names_what_has_no_default(env):
    batch = mixed()
    await open_batch(env, batch)
    async with env.tx() as conn:
        assert await questions.expire_due(conn, RUN) == 0                       # not due
    make_due(env)
    async with env.tx() as conn:
        assert await questions.expire_due(conn, RUN) == 2
        assert await questions.expire_due(conn, RUN) == 0                       # and only once
    by_name = {i.text.split(":")[0]: i.question_id for i in batch.items}
    assert row_of(env, by_name["metric"])[1:4] == ("defaulted", {"option": "auc", "value": "auc"}, None)
    assert row_of(env, by_name["alpha"])[2] == {"option": "0.05", "value": 0.05}
    assert row_of(env, by_name["holdout"])[1] == "open"                         # a question with no default stays open
    defaulted = env.events("question.defaulted")
    assert len(defaulted) == 2 and {e[1] for e in defaulted} == {"system"}
    assert {e[2]["option"] for e in defaulted} == {"auc", "0.05"}
    assert "No default: waiting for you." in env.outbox("tg.send")[0][2]["text"]
    assert "holdout" in env.outbox("tg.edit")[-1][2]["text"] and "metric" in env.outbox("tg.edit")[-1][2]["text"]
    assert (await ask(env, batch.batch_id, values={"holdout": "c"}))["code"] == "applied"      # answerable past its deadline


async def test_expire_due_only_touches_its_run(env):
    other = "run_01JCX8Z4M6Q9R2T5V7W0Y3A1BE"
    env.add_run(run=other)
    await open_batch(env, retry_skip_abort())
    make_due(env)
    async with env.tx() as conn:
        assert await questions.expire_due(conn, other) == 0
        assert await questions.expire_due(conn, RUN) == 1


def param(name, **kw):
    return ParamQuestion(cookbook="stats.ab_test", param=name, type=kw.pop("type", "float"), **kw)


async def test_parameter_questions_are_one_batch_and_expire_together(env):
    questions_ = [param("alpha", default=0.05, has_default=True), param("metric", type="enum", options=("auc", "f1"),
                  default="f1", has_default=True, prompt="Which metric?"), param("test", default="welch", has_default=True)]
    async with env.tx() as conn:
        asked = await questions.open_params(conn, RUN, questions_, revision=1, timeout_s=3600)
    assert sorted(asked) == sorted(qid(f"1:_run:params:stats.ab_test:{p}") for p in ("alpha", "metric", "test"))
    batches = env.sql("SELECT DISTINCT batch_id FROM core.questions")
    assert batches == [(questions.batch_id(RUN, "1:_run:params"),)]
    assert env.sql("SELECT DISTINCT step_id, owner_attempt FROM core.questions") == [(None, None)]
    texts = {r[0] for r in env.sql("SELECT question FROM core.questions")}
    assert "stats.ab_test.metric: Which metric?" in texts and "stats.ab_test.alpha: Value for alpha (float)" in texts
    assert len(env.outbox("tg.send")) == 1
    make_due(env)
    async with env.tx() as conn:
        assert await questions.expire_due(conn, RUN) == 3                           # the whole batch at once
    answers = {r[0]: r[2] for r in rows(env)}
    assert answers[qid("1:_run:params:stats.ab_test:alpha")] == {"option": "0.05", "value": 0.05}
    assert answers[qid("1:_run:params:stats.ab_test:metric")] == {"option": "f1", "value": "f1"}
    assert answers[qid("1:_run:params:stats.ab_test:test")] == {"option": '"welch"', "value": "welch"}
    assert {r[1] for r in rows(env)} == {"defaulted"}


async def test_a_parameter_batch_with_a_required_field_waits_whole(env):
    async with env.tx() as conn:
        await questions.open_params(conn, RUN, [param("alpha", default=0.05, has_default=True), param("holdout")], revision=1,
                                    timeout_s=60)
    make_due(env)
    async with env.tx() as conn:
        assert await questions.expire_due(conn, RUN) == 0
    assert {r[1] for r in rows(env)} == {"open"}
    batch = questions.batch_id(RUN, "1:_run:params")
    assert (await ask(env, batch, values={"stats.ab_test.holdout": "col", "stats.ab_test.alpha": 0.1}))["code"] == "applied"
    assert {r[1] for r in rows(env)} == {"answered"}


async def test_a_null_default_of_a_free_text_parameter_is_a_default(env):
    async with env.tx() as conn:
        await questions.open_params(conn, RUN, [param("holdout", default=None, has_default=True)], revision=1, timeout_s=60)
    assert env.sql("SELECT default_option FROM core.questions") == [("null",)]


async def test_a_parameter_question_does_not_look_like_an_ask_owner_row(env):
    await open_batch(env, retry_skip_abort(), step_id="t.a")
    async with env.tx() as conn:
        await questions.open_params(conn, RUN, [param("alpha")], revision=1, timeout_s=60)
    scheduler_rows = env.sql("SELECT id FROM core.questions WHERE owner_attempt IS NULL AND step_id IS NOT NULL")   # M3-7's
    assert scheduler_rows == [(qid("1:t.a:1:ask_owner"),)]


async def test_cancelled_questions_are_not_defaulted_and_settled_ones_are_left(env):
    batch = retry_skip_abort()
    await open_batch(env, batch)
    await ask(env, batch.batch_id, question_id=batch.items[0].question_id, option="skip")
    make_due(env)
    async with env.tx() as conn:
        assert await questions.expire_due(conn, RUN) == 0
        assert await questions.cancel_where(conn, RUN, "x") == 0
    assert env.sql("SELECT status FROM core.questions") == [("answered",)]


# --- review fixes --------------------------------------------------


def plain_text_batch() -> QuestionBatch:
    return QuestionBatch(questions.batch_id(RUN, "plain"), (QuestionItem(qid("plain"), "Anything to add?", (), "no preference"),),
                         3600)


async def test_expire_due_on_a_plain_text_default(env):
    await open_batch(env, plain_text_batch())
    make_due(env)
    async with env.tx() as conn:
        assert await questions.expire_due(conn, RUN) == 1
    assert row_of(env, qid("plain"))[1:3] == ("defaulted", {"option": "no preference", "value": "no preference"})


async def test_use_defaults_on_a_plain_text_default(env):
    batch = plain_text_batch()
    await open_batch(env, batch)
    result = await ask(env, batch.batch_id, use_defaults=True)
    assert result["code"] == "applied"
    assert row_of(env, qid("plain"))[1:3] == ("answered", {"option": "no preference", "value": "no preference"})


def test_a_default_is_json_when_it_decodes_else_the_text():
    assert questions.default_value((), "0.05") == 0.05 and questions.default_value((), '"welch"') == "welch"
    assert questions.default_value((), "1e999") == "1e999" and questions.default_value((), "NaN") == "NaN"
    assert questions.default_value(("a",), "a") == "a"


async def test_a_parameter_batch_of_eight_enums_opens(env):
    items = [param(f"p{n}", type="enum", options=("a", "b", "c"), default="a", has_default=True) for n in range(8)]
    async with env.tx() as conn:
        assert len(await questions.open_params(conn, RUN, items, revision=1, timeout_s=3600)) == 8
    assert len(env.outbox("tg.send")) == 1


async def test_five_questions_of_four_options_fit_the_tool_limits(env):
    batch = QuestionBatch(questions.batch_id(RUN, "five"), tuple(
        QuestionItem(qid(f"five:{n}"), f"q{n}: Pick one", ("a", "b", "c", "d")) for n in range(5)), 3600)
    assert len(await open_batch(env, batch)) == 5 and len(env.outbox("tg.send")) == 1


# --- structured asks (docs/contracts/M7.md §32.2; ADR-0018 1.1, 1.3; addendum A 2.6) --------------------------------------------

ROOT = Path(__file__).resolve().parents[2]
HYP = "stats.hypothesis_test"
CONSOLE = "https://console.example"


@functools.cache
def real_catalogue():
    return load_catalogue(ROOT)


def failed_ask(**over) -> AskOwner:
    return AskOwner(**{"question_id": qid("1:t.a:1:budget:ask_owner"), "step_id": "t.a", "revision": 1, "attempt": 1,
                       "failure": "budget", "prompt": "Step t.a cannot start: it needs more model spend than the run has left. "
                       "Retry, skip or abort?", "step_title": "Fit the model", "short_of": ("llm_usd",)} | over)


def test_an_ask_owner_batch_records_a_step_failed_ask_and_keeps_its_text():
    action = failed_ask()
    (item,) = questions.questions_for(action, 600).items
    assert item.ask == StepFailedAsk(step_id="t.a", step_title="Fit the model", failure="budget", short_of=("llm_usd",))
    assert (item.text, item.options, item.default_option) == (action.prompt, ("retry", "skip", "abort"), "abort")
    (plain,) = questions.questions_for(failed_ask(failure="error", short_of=()), 600).items
    assert plain.ask.short_of == () and plain.ask.failure == "error"


def test_a_param_ask_is_the_catalogues_spec_as_it_is_now():
    loaded = real_catalogue().cookbooks[HYP]
    layout = questions.param_ask(loaded, "layout")
    spec = loaded.spec.params["layout"]
    assert (layout.cookbook, layout.version, layout.cookbook_digest, layout.param, layout.type) == (
        HYP, loaded.spec.version, loaded.digest, "layout", "enum")
    assert layout.values == ("long", "wide") and layout.value_labels == spec.value_labels
    assert layout.label == spec.label and layout.explain == Explain(plain=spec.explain.plain, technical=spec.explain.technical)
    paired = questions.param_ask(loaded, "paired")
    assert (paired.type, paired.values, paired.value_labels) == ("bool", ("true", "false"), {"true": "Yes", "false": "No"})
    alpha = questions.param_ask(loaded, "alpha")
    assert (alpha.min, alpha.max, alpha.values, alpha.value_labels) == (0.001, 0.2, (), {})
    assert questions.param_ask(loaded, "arm_column").type == "column_ref"


def test_a_stored_ask_reads_back_as_it_was_written():
    ask_ = questions.param_ask(real_catalogue().cookbooks[HYP], "layout")
    assert questions.ask_of(ask_.model_dump(mode="json")) == ask_
    assert questions.ask_of(None) is None
    failed = StepFailedAsk(step_id="t.a", step_title="Fit", failure="oom")
    assert questions.ask_of(failed.model_dump(mode="json")) == failed


def test_option_labels_follow_the_table_of_32_2():
    loaded = real_catalogue().cookbooks[HYP]
    layout = QuestionItem(qid("l"), "x", ("long", "wide", "not_sure"), "not_sure", ask=questions.param_ask(loaded, "layout"))
    assert questions._options(layout) == [
        {"id": "long", "label": "One row per measurement, with a group column"}, {"id": "wide", "label": "One column per group"},
        {"id": "not_sure", "label": "I don't know: stop the run here"}]
    paired = QuestionItem(qid("p"), "x", ("true", "false", "not_sure"), "not_sure", ask=questions.param_ask(loaded, "paired"))
    assert [o["label"] for o in questions._options(paired)] == ["Yes", "No", "I don't know: stop the run here"]
    (failed,) = questions.questions_for(failed_ask(), 60).items
    assert [o["label"] for o in questions._options(failed)] == [
        "Try the step again", "Skip this step and go on without it", "Stop the run here"]
    plain = QuestionItem(qid("x"), "metric: Which metric?", ("auc", "f1"), "auc")
    assert questions._options(plain) == [{"id": "auc", "label": "auc"}, {"id": "f1", "label": "f1"}]       # anything else: the id


def test_the_planners_params_item_carries_its_ask_and_the_plain_not_sure_consequence():
    from ds_agents.agents.planner import _item
    cat = real_catalogue()
    item = _item(cat, RUN, "s:1:t2_params:0", ParamQuestion(cookbook=HYP, param="paired", type="bool"))
    assert item.ask == questions.param_ask(cat.cookbooks[HYP], "paired")
    assert (item.options, item.default_option) == (("true", "false", "not_sure"), "not_sure")
    assert item.consequence == "The run stops here; nothing more is spent. Start again when you know."
    assert questions.NOT_SURE_CONSEQUENCE == item.consequence
    alpha = _item(cat, RUN, "s:1:t2_params:0", ParamQuestion(cookbook=HYP, param="alpha", type="float", default=0.05,
                                                              has_default=True))
    assert alpha.ask.param == "alpha" and alpha.consequence == "Default: 0.05"


def asked_batch(slot="asks") -> QuestionBatch:
    loaded = real_catalogue().cookbooks[HYP]
    return QuestionBatch(questions.batch_id(RUN, slot), (
        QuestionItem(qid(f"{slot}:paired"), f"{HYP}.paired: same units?", ("true", "false", "not_sure"), "not_sure",
                     questions.NOT_SURE_CONSEQUENCE, questions.param_ask(loaded, "paired")),
        QuestionItem(qid(f"{slot}:alpha"), f"{HYP}.alpha: level", (), "0.05", "Default: 0.05",
                     questions.param_ask(loaded, "alpha"))), 3600)


async def test_open_batch_stores_the_ask_and_the_labels_once(env):
    batch = asked_batch()
    assert len(await open_batch(env, batch, step_id=None)) == 2
    paired = env.sql("SELECT ask, options FROM core.questions WHERE id = %s", (batch.items[0].question_id,))[0]
    assert paired == (batch.items[0].ask.model_dump(mode="json"), [
        {"id": "true", "label": "Yes"}, {"id": "false", "label": "No"},
        {"id": "not_sure", "label": "I don't know: stop the run here"}])
    snapshot = (rows(env), env.counts(), env.sql("SELECT ask, options FROM core.questions ORDER BY id"))
    assert await open_batch(env, batch, step_id=None) == []                                   # a replay inserts nothing twice
    assert (rows(env), env.counts(), env.sql("SELECT ask, options FROM core.questions ORDER BY id")) == snapshot
    legacy = mixed()
    await open_batch(env, legacy)
    assert env.one("SELECT ask FROM core.questions WHERE id = %s", (legacy.items[0].question_id,)) is None


async def test_a_settled_edit_renders_from_the_stored_ask(env, monkeypatch):
    monkeypatch.setenv("DS_WEBAPP_PUBLIC_URL", CONSOLE)
    batch = asked_batch()
    await open_batch(env, batch, step_id=None)
    assert (await ask(env, batch.batch_id, question_id=batch.items[0].question_id, option="true"))["code"] == "applied"
    ((_, _, edit),) = env.outbox("tg.edit")
    assert "→ Yes (answered)" in edit["text"] and "Same units measured in each group?" in edit["text"]
    assert "not_sure" not in edit["text"] and f"{HYP}.paired" not in edit["text"]


async def test_a_step_batchs_card_names_the_plans_step_title(env, monkeypatch):
    monkeypatch.setenv("DS_WEBAPP_PUBLIC_URL", CONSOLE)
    env.sql("INSERT INTO core.plan_revisions (run_id, revision, digest, ir, reason, status) VALUES (%s, 1, %s, %s, 'initial', "
            "'approved')", (RUN, "a" * 64, Jsonb({"steps": [{"id": STEP, "title": "Fit the test"}]})))
    env.sql("UPDATE core.runs SET current_revision = 1 WHERE id = %s", (RUN,))
    batch = QuestionBatch(questions.batch_id(RUN, "titled"), (QuestionItem(qid("titled:holdout"), "holdout: Holdout column"),
                                                               QuestionItem(qid("titled:target"), "target: Target column")),
                          3600)
    await open_batch(env, batch)
    ((_, _, card),) = env.outbox("tg.send")
    assert card["text"].splitlines()[0] == 'The crew needs 2 answers for "Fit the test".'
    await ask(env, batch.batch_id, values={"holdout": "c"})
    assert env.outbox("tg.edit")[0][2]["text"].splitlines()[0] == 'The crew needs 1 answer for "Fit the test".'
    async with env.tx() as conn:
        await questions.restore_card(conn, RUN, batch.batch_id, f"{RUN}:unhide:x:1")
    assert env.outbox("tg.edit")[-1][2]["text"].splitlines()[0] == 'The crew needs 1 answer for "Fit the test".'


async def test_a_hidden_scheduler_question_is_edited_from_its_stored_ask(env, monkeypatch):
    monkeypatch.setenv("DS_WEBAPP_PUBLIC_URL", CONSOLE)
    from ds_agents.engine import gates
    from tests.engine.test_schedule import mk_plan, mk_state, mk_step
    action = failed_ask(question_id=qid("1:t.a:1:ask_owner"), failure="error", short_of=())
    async with env.tx() as conn:
        await questions.open_batch(conn, run_id=RUN, batch=questions.questions_for(action, 3600), step_id="t.a",
                                   owner_attempt=None)
        assert await gates.hide_underived(conn, mk_plan(mk_step("t.b")), mk_state()) == (action.question_id,)
    hidden = env.outbox("tg.edit")[-1][2]["text"]
    assert hidden.startswith("❓ Fit the model\n➖ ") and action.prompt not in hidden


FLAGGED = "zqx_email_sentinel"


def column_batch(slot="cols") -> QuestionBatch:
    ask = ParamAsk(cookbook=HYP, version="1.9.1", cookbook_digest="d" * 64, param="arm_column", type="column_list",
                   label="Group column")
    return QuestionBatch(questions.batch_id(RUN, slot), (QuestionItem(qid(f"{slot}:arm"), "arm_column: Group column", (), None,
                                                                      "", ask),), 3600)


@pytest.mark.parametrize("policy", ["redacted", "local_only", "cloud_ok"])
async def test_a_column_answer_reaches_the_chat_as_its_alias_unless_the_run_is_cloud_ok(env, monkeypatch, policy):
    # §32.4, ADR-0018 1.2: the console posts an alias, the stored answer holds the real name; the chat never gets it
    monkeypatch.setenv("DS_WEBAPP_PUBLIC_URL", CONSOLE)
    env.sql("UPDATE core.runs SET data_policy = %s WHERE id = %s", (policy, RUN))
    batch = column_batch()
    await open_batch(env, batch, step_id=None)
    assert (await ask(env, batch.batch_id, values={"arm_column": ["arm", FLAGGED]}))["code"] == "applied"
    async with env.tx() as conn:
        await questions.restore_card(conn, RUN, batch.batch_id, f"{RUN}:unhide:x:1")
    edits = [payload["text"] for (_, _, payload) in env.outbox("tg.edit")]
    assert len(edits) == 2
    shown = json.dumps(["arm", FLAGGED] if policy == "cloud_ok" else [column_alias("arm"), column_alias(FLAGGED)])
    assert all(shown in text for text in edits), edits
    assert all((FLAGGED in text) == (policy == "cloud_ok") for text in edits)
    assert row_of(env, batch.items[0].question_id)[2] == {"option": None, "value": ["arm", FLAGGED]}   # stored as answered


# --- a resumable cancel keeps the question open and closes its card (M3a-D29; L-154, L-155) ----------------------------------


async def test_cancel_now_keeps_a_step_failure_question_for_continue_and_closes_its_card_once(env):
    batch = retry_skip_abort()
    await open_batch(env, batch)
    qid_ = batch.items[0].question_id
    cancel = env.command("cancel", {"run_ref": RUN, "mode": "now"})
    await env.pump().run_once()
    assert env.result(cancel)[1]["code"] == "applied"
    assert env.one("SELECT status FROM core.runs WHERE id = %s", (RUN,)) == "cancelled"
    assert row_of(env, qid_)[1] == "open" and env.events("question.cancelled") == []           # kept for /continue
    seq = env.one("SELECT max(seq) FROM core.events WHERE run_id = %s AND kind = 'run.cancelled'", (RUN,))
    (closed,) = [p for k, _, p in env.outbox("tg.edit") if k == f"{RUN}:hide:{qid_}:cancelled:{seq}"]
    assert not closed.get("buttons") and "/continue" in closed["text"]
    await env.pump().run_once()                                                                   # nothing more to send
    assert len([k for k, _, _ in env.outbox() if k.startswith(f"{RUN}:hide:")]) == 1
    resumed = env.command("continue", {"run_ref": RUN})
    await env.pump().run_once()
    assert env.result(resumed)[1]["code"] == "applied"
    seq = env.one("SELECT max(seq) FROM core.events WHERE run_id = %s AND kind = 'run.resumed'", (RUN,))
    (reopened,) = [p for k, _, p in env.outbox("tg.edit") if k == f"{RUN}:unhide:{qid_}:resumed:{seq}"]
    assert reopened["buttons"] and row_of(env, qid_)[1] == "open"
    assert (await ask(env, batch.batch_id, question_id=qid_, option="skip"))["code"] == "applied"   # the card answers again
