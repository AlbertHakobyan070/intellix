"""The cancel note of a gate's and a question's card edit (the lead's security fix of 2026-11-17, round 5, ruling 1; finding
A4-1): under `local_only` and `redacted` the edit carries a fixed sentence, never the cancel reason, which is a failed run's
`<reason>: <message>` or an attempt's `error.message` and can quote a data value. `cloud_ok` shows the reason; the events keep
it for the console under every policy. Runs on the `pg` harness of `test_gates.py`."""
import pytest

from ds_agents.engine import gates, questions
from ds_agents.engine.program import QuestionBatch, QuestionItem
from ds_agents.engine.state import question_id
from tests.engine.test_gates import RUN, Env, open_sample

FULL = "error: KeyError: 'ZQX-ERR-SENTINEL-4417' in column email"      # fail()'s cut_chars(f"{reason}: {message}", 500)
KEPT = "The details stay on the PC under {policy}: open the run in the console or the logs."


@pytest.fixture
async def env(pg_dsn):
    e = Env(pg_dsn)
    e.add_run()
    try:
        yield e
    finally:
        for pump in e.pumps:
            await pump.close()


async def open_both(env, policy):
    """A review gate and a question, both owned by attempt 3 of one step, on a run of `policy`; the step's id."""
    env.sql("UPDATE core.runs SET data_policy = %s WHERE id = %s", (policy, RUN))
    gate = await open_sample(env, "review", "own", attempt=3)
    item = QuestionItem(question_id(RUN, "own:q"), "alpha: level", (), "0.05")
    async with env.tx() as conn:
        await questions.open_batch(conn, run_id=RUN, batch=QuestionBatch(questions.batch_id(RUN, "own:q"), (item,), 60),
                                   step_id=gate.payload.step_id, owner_attempt=3)
    return gate.payload.step_id


def notes(env):
    """The last line of each enqueued card edit (the outcome line of a gate, the note line of a question), sorted."""
    return sorted(payload["text"].splitlines()[-1] for _, _, payload in env.outbox("tg.edit"))


def event_reasons(env):
    return {data["reason"] for kind in ("gate.cancelled", "question.cancelled") for _, _, data in env.events(kind)}


@pytest.mark.parametrize("policy", ["local_only", "redacted"])
@pytest.mark.parametrize("owned", [False, True], ids=["cancel_all", "cancel_owned"])
async def test_a_cancelled_card_shows_no_reason_when_the_details_stay_on_the_pc(env, policy, owned):
    step = await open_both(env, policy)
    async with env.tx() as conn:
        cancel = gates.cancel_owned(conn, RUN, step, 3, FULL) if owned else gates.cancel_all(conn, RUN, FULL)
        assert await cancel == 2
    texts = [payload["text"] for _, _, payload in env.outbox("tg.edit")]
    assert len(texts) == 2 and not any("ZQX" in text or "KeyError" in text for text in texts)
    sentence = KEPT.format(policy=policy)
    assert notes(env) == sorted([f"🚫 Cancelled. {sentence}", f"➖ Cancelled: {sentence}"])
    assert event_reasons(env) == {FULL}                                    # the console keeps the reason


async def test_a_cancelled_card_shows_the_reason_under_cloud_ok(env):
    await open_both(env, "cloud_ok")
    async with env.tx() as conn:
        assert await gates.cancel_all(conn, RUN, FULL) == 2
    assert notes(env) == sorted([f"🚫 Cancelled. {FULL}", f"➖ Cancelled: {FULL}"]) and event_reasons(env) == {FULL}


async def test_the_note_is_cut_to_100_characters_and_the_event_to_140(env):
    await open_both(env, "cloud_ok")
    async with env.tx() as conn:
        assert await gates.cancel_all(conn, RUN, "r" * 200) == 2
    assert notes(env) == sorted(["🚫 Cancelled. " + "r" * 100, "➖ Cancelled: " + "r" * 100])
    assert event_reasons(env) == {"r" * 140}


@pytest.mark.parametrize(("policy", "shown"), [
    ("cloud_ok", FULL), ("redacted", KEPT.format(policy="redacted")), ("local_only", KEPT.format(policy="local_only"))],
    ids=["cloud_ok", "redacted", "local_only"])
async def test_shown_reason_follows_the_runs_data_policy(env, policy, shown):
    env.sql("UPDATE core.runs SET data_policy = %s WHERE id = %s", (policy, RUN))
    async with env.tx() as conn:
        assert await questions.shown_reason(conn, RUN, FULL) == shown


async def test_shown_reason_of_a_missing_run_fails_closed_as_local_only(env):
    async with env.tx() as conn:
        assert await questions.shown_reason(conn, "01JZZZZZZZZZZZZZZZZZZZZZZZ", FULL) == KEPT.format(policy="local_only")
    assert all(len(KEPT.format(policy=p)) <= 100 for p in ("local_only", "redacted"))      # the sentence survives the note's cut
