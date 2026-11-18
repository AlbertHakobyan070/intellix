"""The card follower (docs/contracts/M2a.md §8.4, §12) against the fake Bot API and a throwaway database, as dsa_gateway.

`tick()` is driven by hand with a fake monotonic clock: `mark()` stands for a `run_events` NOTIFY, and moving the clock past
`poll_s` makes the next tick compare `last_seq` with its cursors (the safety poll)."""
import logging

import psycopg
import pytest
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from ds_agents.gateway.cards import card_sha
from ds_agents.gateway.outbox_consumer import CardFollower, ChatGate
from tests.gateway.fakebot import OWNER_ID, STRANGER_ID, FakeBotApi, make_bot

RUN, OTHER = "run_01JF0000000000000000000001", "run_01JF0000000000000000000002"


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


async def _as_gateway(conn) -> None:
    await conn.execute("SET ROLE dsa_gateway")
    await conn.commit()


@pytest.fixture
async def pool(pg_dsn):
    pool = AsyncConnectionPool(pg_dsn, min_size=1, max_size=4, open=False, configure=_as_gateway)
    await pool.open(wait=True)
    yield pool
    await pool.close()


@pytest.fixture
def admin(pg_dsn):
    with psycopg.connect(pg_dsn, autocommit=True) as conn:
        yield conn


@pytest.fixture
def api():
    return FakeBotApi()


@pytest.fixture
async def bot(api):
    async with make_bot(api) as bot:
        yield bot


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def follower(pool, bot, clock):
    return CardFollower(pool, bot, owner_id=OWNER_ID, console_url=None, gate=ChatGate(clock), clock=clock)


def add_run(admin, run_id=RUN, *, status="created", chat=OWNER_ID, title="Churn model", policy="redacted"):
    request = {"text": "x", "actor": "telegram:4242", **({"reply_to": {"chat_id": chat, "message_id": 1}} if chat else {})}
    admin.execute("INSERT INTO core.runs (id, project_id, tier, status, title, request, origin, data_policy, engines_profile) "
                  "VALUES (%s, 'chat', 'T1', %s, %s, %s, 'telegram', %s, 'free-proxy')",
                  (run_id, status, title, Jsonb(request), policy))


def event(admin, kind, step_id=None, attempt=None, run_id=RUN, **data):
    admin.execute("SELECT core.append_event(%s, %s, 'system', %s, %s, %s)", (run_id, kind, Jsonb(data), step_id, attempt))


def status(admin, value, run_id=RUN):
    admin.execute("UPDATE core.runs SET status = %s WHERE id = %s", (value, run_id))


def card_row(admin, run_id=RUN):
    return admin.execute("SELECT message_id, last_render_sha256, gone_at IS NOT NULL FROM core.tg_messages "
                         "WHERE run_id = %s AND kind = 'progress'", (run_id,)).fetchone()


def edits(api):
    return api.calls_to("editMessageText")


async def shown_card(follower, admin, api):
    add_run(admin)
    event(admin, "run.created", tier="T1", origin="telegram", project_id="chat", title="Churn model", actor="telegram:4242")
    follower.mark(RUN)
    await follower.tick()
    assert len(api.calls_to("sendMessage")) == 1
    return card_row(admin)


async def test_the_first_fold_sends_one_card_recorded_as_progress_and_later_events_edit_it(follower, admin, api, clock):
    message_id, sha, gone = await shown_card(follower, admin, api)
    (sent,) = api.calls_to("sendMessage")
    assert sent["chat_id"] == OWNER_ID and sent["text"].startswith("⏳ Churn model\n…000001 · T1 · queued")
    assert sent["link_preview_options"] == {"is_disabled": True} and not gone
    clock.t += 3.1
    status(admin, "running")
    event(admin, "step.started", "profile", 1)
    follower.mark(RUN)
    await follower.tick()
    (edit,) = edits(api)
    assert edit["message_id"] == message_id and "🔄 profile" in edit["text"]
    assert card_row(admin)[1] != sha
    clock.t += 10
    follower.mark(RUN)
    await follower.tick()
    assert len(edits(api)) == 1                                   # nothing changed: no edit


async def test_updates_inside_the_window_are_coalesced_into_one_edit_with_the_latest_state(follower, admin, api, clock):
    await shown_card(follower, admin, api)
    status(admin, "running")
    for i, step in enumerate(("a", "b", "c")):
        clock.t += 0.5 + i * 0.3
        event(admin, "step.started", step, 1)
        follower.mark(RUN)
        await follower.tick()
    assert edits(api) == []
    clock.t += 3
    await follower.tick()
    (edit,) = edits(api)
    assert all(f"🔄 {s}" in edit["text"] for s in "abc")


async def test_an_event_that_changes_no_render_is_not_edited(follower, admin, api, clock):
    await shown_card(follower, admin, api)
    clock.t += 5
    event(admin, "step.progress")                                # no note: the card is the same
    follower.mark(RUN)
    await follower.tick()
    assert edits(api) == []


async def test_runs_without_the_owners_reply_to_get_no_card(follower, admin, api):
    add_run(admin, RUN, chat=None)
    add_run(admin, OTHER, chat=STRANGER_ID)
    for run_id in (RUN, OTHER):
        event(admin, "run.created", run_id=run_id)
        follower.mark(run_id)
    await follower.tick()
    assert api.calls_to("sendMessage") == []


async def test_retry_after_blocks_the_chat_and_the_card_is_edited_once_it_ends(follower, admin, api, clock):
    await shown_card(follower, admin, api)
    clock.t += 5
    status(admin, "running")
    api.fail("editMessageText", "retry_after", retry_after=30)
    follower.mark(RUN)
    await follower.tick()
    assert len(edits(api)) == 1
    for _ in range(3):
        clock.t += 9
        await follower.tick()
    assert len(edits(api)) == 1                                   # blocked for 30 s
    clock.t += 4
    await follower.tick()
    assert len(edits(api)) == 2 and "running" in edits(api)[-1]["text"]


async def test_a_network_failure_backs_off_per_card_and_the_card_is_sent_once_the_fake_recovers(follower, admin, api, clock):
    add_run(admin)
    event(admin, "run.created")
    api.fail("sendMessage", "network", times=2)
    follower.mark(RUN)
    await follower.tick()
    clock.t += 1
    await follower.tick()
    assert len(api.calls_to("sendMessage")) == 1                 # waits 5 s
    clock.t += 4.1
    await follower.tick()
    assert len(api.calls_to("sendMessage")) == 2 and card_row(admin) is None
    clock.t += 10
    await follower.tick()
    assert len(api.calls_to("sendMessage")) == 2                 # the second failure waits 15 s
    clock.t += 5.1
    await follower.tick()
    assert len(api.calls_to("sendMessage")) == 3 and card_row(admin) is not None


async def test_a_forbidden_error_drops_the_run_until_the_next_start_and_is_logged_once(follower, admin, api, clock, caplog):
    await shown_card(follower, admin, api)
    api.fail("editMessageText", "forbidden")
    with caplog.at_level(logging.ERROR, logger="ds_agents.gateway"):
        for step in ("a", "b", "c"):
            clock.t += 5
            event(admin, "step.started", step, 1)
            follower.mark(RUN)
            await follower.tick()
    assert len(edits(api)) == 1
    assert sum("dropped until the next start" in r.message for r in caplog.records) == 1


async def test_a_gone_card_gets_gone_at_is_logged_once_and_never_edited_again(follower, admin, api, clock, caplog):
    message_id, _, _ = await shown_card(follower, admin, api)
    api.forget_message(OWNER_ID, message_id)
    with caplog.at_level(logging.WARNING, logger="ds_agents.gateway"):
        for step in ("a", "b"):
            clock.t += 5
            event(admin, "step.started", step, 1)
            follower.mark(RUN)
            await follower.tick()
    assert len(edits(api)) == 1 and card_row(admin)[2] is True
    assert sum("is gone" in r.message for r in caplog.records) == 1
    assert len(api.calls_to("sendMessage")) == 1                 # no second card


async def test_a_terminal_run_is_no_longer_followed_once_its_terminal_render_is_shown(follower, admin, api, clock):
    await shown_card(follower, admin, api)
    clock.t += 5
    status(admin, "completed")
    event(admin, "run.completed", status="completed")
    follower.mark(RUN)
    await follower.tick()
    assert "✅ Churn model" in edits(api)[-1]["text"]
    assert RUN not in follower._cards
    clock.t += 600
    await follower.tick()
    assert len(edits(api)) == 1


async def test_a_lost_notify_delays_the_card_by_at_most_the_poll(follower, admin, api, clock):
    await shown_card(follower, admin, api)
    clock.t += 3.5
    status(admin, "running")
    event(admin, "step.started", "a", 1)                          # no mark(): the NOTIFY was lost
    await follower.tick()
    assert edits(api) == []
    clock.t += 5
    await follower.tick()
    assert len(edits(api)) == 1


async def test_a_card_dirty_before_a_sleep_is_edited_once_not_once_per_missed_window(follower, admin, api, clock):
    await shown_card(follower, admin, api)
    status(admin, "running")
    event(admin, "step.started", "a", 1)
    follower.mark(RUN)
    await follower.tick()                                         # inside the window: coalesced
    clock.t += 600                                                # the PC slept
    await follower.tick()
    await follower.tick()
    assert len(edits(api)) == 1


ERROR = "error: KeyError: 'ZQX-ERR-SENTINEL-4417' in column email"          # run.failed's reason quotes a data value
KEPT = "⚠️ The details stay on the PC under {policy}: open the run in the console or the logs."


@pytest.mark.parametrize("policy", ["local_only", "redacted", "cloud_ok"])
async def test_a_failed_runs_progress_card_shows_its_failure_message_only_under_cloud_ok(follower, admin, api, clock, policy):
    # round 4, ruling 3 (A3-4, B3-1): the progress card follows the problem card's rule
    add_run(admin, policy=policy)
    event(admin, "run.created")
    follower.mark(RUN)
    await follower.tick()
    clock.t += 5
    status(admin, "failed")
    event(admin, "run.failed", status="failed", reason=ERROR)
    follower.mark(RUN)
    await follower.tick()
    (edit,) = edits(api)
    shown = f"⚠️ {ERROR}" if policy == "cloud_ok" else KEPT.format(policy=policy)
    assert edit["text"].splitlines() == ["❌ Churn model", "…000001 · T1 · failed", shown]
    assert ("ZQX" in edit["text"]) == (policy == "cloud_ok")
    assert card_row(admin)[1] == card_sha(edit["text"], ())                     # the sha of the text actually shown


async def test_start_sends_missing_cards_edits_stale_ones_and_sends_none_for_a_terminal_run(follower, admin, api, bot, clock):
    add_run(admin, RUN, status="running")
    event(admin, "step.started", "a", 1)
    add_run(admin, OTHER, status="completed", title="Done before the start")
    event(admin, "run.completed", run_id=OTHER, status="completed")
    stale_run = "run_01JF0000000000000000000003"
    add_run(admin, stale_run, status="completed", title="Stale card")
    old = await bot.send_message(OWNER_ID, "an old render")
    admin.execute("INSERT INTO core.tg_messages (chat_id, message_id, kind, run_id, last_render_sha256) "
                  "VALUES (%s, %s, 'progress', %s, 'stale')", (OWNER_ID, old.message_id, stale_run))
    api.calls.clear()
    await follower.start()
    (sent,) = api.calls_to("sendMessage")
    assert "🔄 a" in sent["text"]                                 # the running run got its card
    (edit,) = edits(api)
    assert edit["message_id"] == old.message_id and edit["text"].startswith("✅ Stale card")
    clock.t += 5
    await follower.tick()                                         # the first poll does not send the terminal run a card
    assert len(api.calls_to("sendMessage")) == 1 and card_row(admin, OTHER) is None
