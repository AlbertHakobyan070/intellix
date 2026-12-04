"""The outbox consumer (docs/contracts/M2a.md §6.2-§6.4, §12) against the fake Bot API and a throwaway database.

Every statement the consumer runs goes through a pool whose connections `SET ROLE dsa_gateway` first. Time is simulated: a
"wait" moves `next_attempt_at` back to now (the database clock) and the chat gate's clock forward."""
import asyncio
import logging
import os
import stat
import subprocess

import psycopg
import pytest
from psycopg_pool import AsyncConnectionPool

from ds_agents.db.pool import connect
from ds_agents.gateway.cards import RunView, card_sha, problem_card, result_t1_card, t1_accepted_card
from ds_agents.gateway.config import GatewayConfigError
from ds_agents.gateway.outbox_consumer import ChatGate, OutboxConsumer, edit_text, markup, media_timeout_s, retry_delay_s
from ds_agents.outbox import enqueue_tg
from ds_agents.payloads import Button, TgDocument, TgEdit, TgSend, TgTarget, Track, short_ref
from tests.gateway.fakebot import OWNER_ID, STRANGER_ID, FakeBotApi, _ok, make_bot

RUN = "run_01JE0000000000000000000001"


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
        conn.execute("INSERT INTO core.runs (id, project_id, tier, status, title, request, origin, data_policy, engines_profile) "
                     "VALUES (%s, 'chat', 'T0', 'running', 'q', '{}', 'telegram', 'redacted', 'free-proxy')", (RUN,))
        yield conn


@pytest.fixture
async def enqueue(pg_dsn):
    conn = await connect(pg_dsn, autocommit=True)

    async def put(message, key, run_id=None):
        return await enqueue_tg(conn, message, dedupe_key=key, run_id=run_id)

    yield put
    await conn.close()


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
def consumer(pool, bot, clock):
    return OutboxConsumer(pool, bot, owner_id=OWNER_ID, gate=ChatGate(clock))


def state(admin, row_id):
    return admin.execute(
        "SELECT status, attempts, result, next_attempt_at = 'infinity', done_at IS NOT NULL, "
        "CASE WHEN next_attempt_at <> 'infinity' THEN round(extract(epoch FROM next_attempt_at - now()))::int END "
        "FROM core.outbox WHERE id = %s", (row_id,)).fetchone()


def make_due(admin):
    """Time passes: every row waiting to be retried or deferred is due now (dead rows stay dead)."""
    admin.execute("UPDATE core.outbox SET next_attempt_at = now() WHERE status IN ('pending', 'failed') "
                  "AND next_attempt_at <> 'infinity'")


def send(text="hello", **kw):
    return TgSend(chat_id=kw.pop("chat_id", OWNER_ID), text=text, **kw)


async def test_a_send_goes_to_the_owner_without_a_preview_and_settles_done(consumer, enqueue, admin, api):
    button = Button(text="⏹ Cancel", callback_data=f"run:cancel:{RUN}")
    row = await enqueue(send("hi", buttons=((button,),), reply_to_message_id=7), "cmd:1")
    assert await consumer.run_once() == 1
    (params,) = api.calls_to("sendMessage")
    assert params["chat_id"] == OWNER_ID and params["text"] == "hi"
    assert params["link_preview_options"] == {"is_disabled": True}
    assert params["reply_parameters"] == {"message_id": 7, "allow_sending_without_reply": True}
    assert params["reply_markup"] == {"inline_keyboard": [[{"text": "⏹ Cancel", "callback_data": f"run:cancel:{RUN}"}]]}
    ((_, message_id),) = api.messages
    assert state(admin, row)[:3] == ("done", 1, {"message_id": message_id})
    assert consumer.counters == {"outbox_sent": 1, "outbox_deferred": 0, "outbox_dead": 0}
    assert await consumer.run_once() == 0 and len(api.calls_to("sendMessage")) == 1


async def test_a_tracked_send_is_recorded_in_tg_messages_with_its_render_sha(consumer, enqueue, admin, api):
    await enqueue(send("result", track=Track(kind="result", run_id=RUN)), f"{RUN}:result:3", run_id=RUN)
    await consumer.run_once()
    ((_, message_id),) = api.messages
    row = admin.execute("SELECT kind, run_id, last_render_sha256, last_edit_at IS NOT NULL, gone_at FROM core.tg_messages "
                        "WHERE chat_id = %s AND message_id = %s", (OWNER_ID, message_id)).fetchone()
    assert row == ("result", RUN, card_sha("result", ()), True, None)


async def test_a_row_for_another_chat_is_refused_dead_and_never_sent(consumer, enqueue, admin, api, caplog):
    row = await enqueue(send(chat_id=STRANGER_ID), "cmd:2")
    edit = await enqueue(TgEdit(target=TgTarget(chat_id=STRANGER_ID, message_id=5), text="x"), "cmd:3")
    with caplog.at_level(logging.ERROR, logger="ds_agents.gateway"):
        await consumer.run_once()
    assert api.calls_to("sendMessage") == [] and api.calls_to("editMessageText") == []
    for row_id in (row, edit):
        status, _, result, never_again, done, _ = state(admin, row_id)
        assert (status, result, never_again, done) == ("failed", {"error": "refused: not the owner's chat"}, True, True)
    assert sum("refused" in r.message for r in caplog.records) == 2


@pytest.mark.parametrize(("kind", "description", "error_type"), [
    ("bad_request", "chat not found", "BadRequest"), ("bad_request", "message text is empty", "BadRequest"),
    ("forbidden", None, "Forbidden"), ("unauthorized", None, "InvalidToken")])
async def test_a_bad_request_forbidden_or_invalid_token_is_dead_and_never_retried(consumer, enqueue, admin, api, kind,
                                                                                  description, error_type):
    row = await enqueue(send(), "cmd:4")
    api.fail("sendMessage", kind, description=description)
    await consumer.run_once()
    status, _, result, never_again, done, _ = state(admin, row)
    assert (status, never_again, done, result["error"]["type"]) == ("failed", True, True, error_type)
    assert len(result["error"]["message"]) <= 300 and consumer.counters["outbox_dead"] == 1
    make_due(admin)
    assert await consumer.run_once() == 0 and len(api.calls_to("sendMessage")) == 1


@pytest.mark.parametrize("kind", ["network", "timeout"])
async def test_a_network_error_or_timeout_is_retried_with_backoff_and_then_sent(consumer, enqueue, admin, api, kind):
    row = await enqueue(send(), "cmd:5")
    api.fail("sendMessage", kind, times=2)
    await consumer.run_once()
    status, attempts, result, _, _, wait = state(admin, row)
    assert (status, attempts, wait) == ("failed", 1, retry_delay_s(1))
    assert result["error"]["type"] in ("NetworkError", "TimedOut")
    make_due(admin)
    await consumer.run_once()
    assert state(admin, row)[1] == 2 and state(admin, row)[5] == retry_delay_s(2) == 15
    make_due(admin)
    await consumer.run_once()
    assert state(admin, row)[0] == "done" and len(api.calls_to("sendMessage")) == 3


def test_the_retry_delay_grows_by_three_and_stops_at_five_minutes():
    assert [retry_delay_s(n) for n in range(1, 7)] == [5, 15, 45, 135, 300, 300]


async def test_retry_after_defers_uncounted_blocks_the_chat_and_a_jump_sends_each_row_once(consumer, enqueue, admin, api,
                                                                                           clock):
    first, second = await enqueue(send("one"), "cmd:6"), await enqueue(send("two"), "cmd:7")
    stranger = await enqueue(send("x", chat_id=STRANGER_ID), "cmd:8")
    api.fail("sendMessage", "retry_after", retry_after=30)
    await consumer.run_once()
    assert len(api.calls_to("sendMessage")) == 1                                  # the second row of the chat waits unsent
    for row_id in (first, second):
        status, attempts, _, _, _, wait = state(admin, row_id)
        assert (status, attempts) == ("pending", 0) and 29 <= wait <= 30
    assert state(admin, stranger)[0] == "failed"                                  # another chat is not held up
    assert consumer.counters["outbox_deferred"] == 2
    clock.t += 600                                                                # the PC slept through the window
    make_due(admin)
    await consumer.run_once()
    await consumer.run_once()
    assert api.texts(OWNER_ID) == ["one", "one", "two"]                           # the refused first try, then each once
    assert [state(admin, r)[0] for r in (first, second)] == ["done", "done"]


def test_the_chat_gate_blocks_only_its_chat():
    clock = Clock()
    gate = ChatGate(clock)
    gate.block(1, 10)
    assert gate.wait_s(1) == 10 and gate.wait_s(2) == 0
    clock.t += 11
    assert gate.wait_s(1) == 0


async def test_an_invalid_payload_or_an_unexpected_error_is_dead_and_logged(consumer, enqueue, admin, caplog):
    bad = admin.execute("INSERT INTO core.outbox (dedupe_key, kind, side_effect, consumer, payload) "
                        "VALUES ('cmd:9', 'tg.send', 'L1', 'gateway', %s) RETURNING id",
                        ('{"chat_id": 4242, "text": ""}',)).fetchone()[0]
    boom = await enqueue(send("boom"), "cmd:10")

    class Broken:
        async def send_message(self, *args, **kwargs):
            raise RuntimeError("a bug")

    consumer._bot = Broken()
    with caplog.at_level(logging.ERROR, logger="ds_agents.gateway"):
        await consumer.run_once()
    assert state(admin, bad)[2]["error"]["type"] == "ValidationError" and state(admin, bad)[3] is True
    assert state(admin, boom)[2] == {"error": {"type": "RuntimeError", "message": "a bug"}}
    assert any(r.exc_info for r in caplog.records if "unexpected error" in r.message)


async def test_an_edit_by_message_not_modified_is_a_success_and_a_gone_message_is_done_and_marked(consumer, enqueue, admin,
                                                                                                    api, bot):
    shown = await bot.send_message(OWNER_ID, "card")
    gone = await bot.send_message(OWNER_ID, "old")
    admin.execute("INSERT INTO core.tg_messages (chat_id, message_id, kind, run_id) VALUES (%s, %s, 'notice', %s), "
                  "(%s, %s, 'notice', %s)", (OWNER_ID, shown.message_id, RUN, OWNER_ID, gone.message_id, RUN))
    api.forget_message(OWNER_ID, gone.message_id)
    same = await enqueue(TgEdit(target=TgTarget(chat_id=OWNER_ID, message_id=shown.message_id), text="card"), "e:1")
    lost = await enqueue(TgEdit(target=TgTarget(chat_id=OWNER_ID, message_id=gone.message_id), text="new"), "e:2")
    await consumer.run_once()
    assert state(admin, same)[:3] == ("done", 1, {"message_id": shown.message_id})
    assert state(admin, lost)[:3] == ("done", 1, {"gone": True})
    rows = {m: (sha, gone) for m, sha, gone in admin.execute(
        "SELECT message_id, last_render_sha256, gone_at IS NOT NULL FROM core.tg_messages").fetchall()}
    assert rows[shown.message_id] == (card_sha("card", ()), False) and rows[gone.message_id][1] is True
    assert len(api.calls_to("editMessageText")) == 2


async def test_edit_text_sorts_telegrams_answers(api, bot):
    msg = await bot.send_message(OWNER_ID, "a")
    assert await edit_text(bot, OWNER_ID, msg.message_id, "b", ()) is True
    assert await edit_text(bot, OWNER_ID, msg.message_id, "b", ()) is True          # not modified
    api.lock_message(OWNER_ID, msg.message_id)
    assert await edit_text(bot, OWNER_ID, msg.message_id, "c", ()) is False         # can't be edited
    assert await edit_text(bot, OWNER_ID, 999999, "c", ()) is False                 # not found
    api.fail("editMessageText", "bad_request", description="message text is empty")
    with pytest.raises(Exception, match="empty"):
        await edit_text(bot, OWNER_ID, msg.message_id, "d", ())


async def test_an_edit_by_kind_waits_for_a_send_still_retrying_and_applies_once_it_succeeds(consumer, enqueue, admin, api):
    api.fail("sendMessage", "network", times=6)
    sent = await enqueue(send("draft", track=Track(kind="result", run_id=RUN)), f"{RUN}:result:1", run_id=RUN)
    edit = await enqueue(TgEdit(target=TgTarget(kind="result", run_id=RUN), text="final"), f"{RUN}:result:2", run_id=RUN)
    for _ in range(6):                          # 5 + 15 + 45 + 135 + 300 + 300 s of retries: far longer than 20 s
        await consumer.run_once()
        assert state(admin, edit)[:2] == ("pending", 0)
        make_due(admin)
    await consumer.run_once()                   # the send succeeds; the edit, after it in id order, finds its target
    assert state(admin, sent)[0] == "done" and state(admin, edit)[0] == "done"
    (params,) = api.calls_to("editMessageText")
    assert params["text"] == "final" and params["message_id"] == state(admin, sent)[2]["message_id"]


async def test_an_edit_whose_target_never_appears_is_dead_after_an_hour(consumer, enqueue, admin, api):
    edit = await enqueue(TgEdit(target=TgTarget(kind="problem", run_id=RUN), text="x"), "e:3")
    admin.execute("UPDATE core.outbox SET created_at = now() - interval '61 minutes' WHERE id = %s", (edit,))
    await consumer.run_once()
    assert state(admin, edit)[2:4] == ({"error": "edit target not found"}, True)
    assert api.calls_to("editMessageText") == []


async def test_recover_hands_back_rows_a_dead_gateway_left_in_flight(consumer, enqueue, admin, api):
    row = await enqueue(send("again"), "cmd:11")
    admin.execute("UPDATE core.outbox SET status = 'in_flight', attempts = 1, lease_until = now() + interval '2 minutes' "
                  "WHERE id = %s", (row,))
    assert await consumer.run_once() == 0
    assert await consumer.recover() == 1
    await consumer.run_once()
    assert state(admin, row)[:2] == ("done", 2) and api.texts() == ["again"]


async def test_a_track_the_database_refuses_still_settles_done_and_is_never_sent_again(consumer, enqueue, admin, api, caplog):
    ghost = "run_01JE0000000000000000000099"                 # no such run: the tg_messages foreign key refuses the track
    row = await enqueue(send("sent anyway", track=Track(kind="result", run_id=ghost)), "cmd:13")
    admin.execute("UPDATE core.outbox SET status = 'in_flight', attempts = 1 WHERE id = %s", (row,))   # a dead gateway's row
    assert await consumer.recover() == 1
    with caplog.at_level(logging.ERROR, logger="ds_agents.gateway"):
        await consumer.run_once()
    status, _, result, *_ = state(admin, row)
    assert status == "done" and set(result) == {"message_id", "track_error"}
    assert result["track_error"]["type"] == "ForeignKeyViolation"
    assert admin.execute("SELECT count(*) FROM core.tg_messages").fetchone()[0] == 0
    assert any("track could not be recorded" in r.message for r in caplog.records)
    assert await consumer.recover() == 0                     # nothing left in flight for the next start
    make_due(admin)
    assert await consumer.run_once() == 0 and api.texts() == ["sent anyway"]


@pytest.mark.parametrize("kind", ["tg.send", "tg.edit"])
async def test_a_payload_that_is_not_an_object_is_dead_and_the_rest_of_the_batch_is_sent(consumer, enqueue, admin, kind):
    bad = admin.execute("INSERT INTO core.outbox (dedupe_key, kind, side_effect, consumer, payload) "
                        "VALUES ('cmd:14', %s, 'L1', 'gateway', '[1, 2]') RETURNING id", (kind,)).fetchone()[0]
    good = await enqueue(send("after it"), "cmd:15")
    assert await consumer.run_once() == 2
    status, _, result, never_again, *_ = state(admin, bad)
    assert (status, result["error"]["type"], never_again) == ("failed", "ValidationError", True)
    assert state(admin, good)[0] == "done"


async def test_a_retry_after_longer_than_a_day_is_capped_at_a_day(pool, bot, enqueue, admin, api, clock):
    gate = ChatGate(clock)
    consumer = OutboxConsumer(pool, bot, owner_id=OWNER_ID, gate=gate)
    row = await enqueue(send(), "cmd:16")
    api.fail("sendMessage", "retry_after", retry_after=200_000)
    await consumer.run_once()
    status, attempts, _, _, _, wait = state(admin, row)
    assert (status, attempts) == ("pending", 0) and 86_390 <= wait <= 86_400
    assert gate.wait_s(OWNER_ID) == 86_400


async def test_the_consumer_wakes_on_wake_and_its_counters_feed_the_heartbeat(consumer, enqueue):
    consumer._poll_s = 60
    task = asyncio.create_task(consumer.run())
    try:
        await asyncio.sleep(0.2)
        await enqueue(send("woken"), "cmd:12")
        consumer.wake()
        for _ in range(100):
            if consumer.counters["outbox_sent"]:
                break
            await asyncio.sleep(0.05)
        assert consumer.counters["outbox_sent"] == 1
    finally:
        task.cancel()


# --- the problem card's details under local_only and redacted (the lead's security fix of 2026-11-17, ruling 2) -----------------

SENTINEL = "KeyError: 'ZQX-ERR-SENTINEL-4417' in column email"
CONSOLE = "https://console.example.com"


def policy_run(admin, n: int, policy: str) -> str:
    run = f"run_01JE00000000000000000000{n:02d}"
    admin.execute("INSERT INTO core.runs (id, project_id, tier, status, title, request, origin, data_policy, engines_profile) "
                  "VALUES (%s, 'chat', 'T1', 'failed', 'Sales model', '{}', 'telegram', %s, 'free-proxy')", (run, policy))
    return run


def details_kept(run: str, policy: str) -> str:
    return (f"❌ Sales model ({short_ref(run)}) failed.\n"
            f"The details stay on the PC under {policy}: open the run in the console or the logs.")


@pytest.mark.parametrize("policy", ["local_only", "redacted", "cloud_ok"])
async def test_a_failed_runs_problem_card_carries_its_error_text_only_under_cloud_ok(consumer, enqueue, admin, api, policy):
    run = policy_run(admin, 2, policy)
    card = problem_card(OWNER_ID, RunView(run, "Sales model", "T1", "failed"), kind="failed", detail=SENTINEL,
                        console_url=CONSOLE)
    row = await enqueue(card, f"{run}:problem:9", run_id=run)
    await consumer.run_once()
    (params,) = api.calls_to("sendMessage")
    shown = card.text if policy == "cloud_ok" else details_kept(run, policy)
    assert params["text"] == shown and ("ZQX" in shown, "4417" in shown) == ((policy == "cloud_ok"),) * 2
    assert params["reply_markup"] == markup(card.buttons).to_dict() and card.buttons      # the same buttons
    ((_, message_id),) = api.messages
    assert admin.execute("SELECT last_render_sha256 FROM core.tg_messages WHERE message_id = %s", (message_id,)).fetchone() == (
        card_sha(shown, card.buttons),)                                          # the sha of the text actually sent
    assert admin.execute("SELECT payload ->> 'text', dedupe_key FROM core.outbox WHERE id = %s", (row,)).fetchone() == (
        card.text, f"{run}:problem:9")                                           # the stored row is as enqueued
    admin.execute("UPDATE core.outbox SET status = 'in_flight', lease_until = now() + interval '2 minutes' WHERE id = %s", (row,))
    assert await consumer.recover() == 1
    await consumer.run_once()
    assert api.texts(OWNER_ID) == [shown, shown]                                 # a replay of the row sends the same text


async def test_a_paused_problem_card_is_sent_unchanged_under_redacted(consumer, enqueue, admin, api):
    run = policy_run(admin, 3, "redacted")
    card = problem_card(OWNER_ID, RunView(run, "Sales model", "T1", "paused_quota"), kind="paused_quota", detail=SENTINEL,
                        console_url=None)
    await enqueue(card, f"{run}:problem:4", run_id=run)
    await consumer.run_once()
    (params,) = api.calls_to("sendMessage")
    assert params["text"] == card.text and "\n" not in card.text and params["reply_markup"] == markup(card.buttons).to_dict()


MULTI_LINE = ("1 validation error for Row\nemail\n  Input should be a valid email [input_value='ZQX-ERR-SENTINEL-4417']\n"
              "  For further information visit https://errors.pydantic.dev/2/v/value_error")


@pytest.mark.parametrize("policy", ["local_only", "redacted", "cloud_ok"])
async def test_a_problem_card_whose_detail_has_several_lines_keeps_every_line_of_it_on_the_pc(consumer, enqueue, admin, api,
                                                                                               policy):
    # round 4, B3-4 (a): the sentinel sits on a middle line, so keeping all but the last line would send it
    run = policy_run(admin, 4, policy)
    card = problem_card(OWNER_ID, RunView(run, "Sales model", "T1", "failed"), kind="failed", detail=MULTI_LINE, console_url=None)
    await enqueue(card, f"{run}:problem:5", run_id=run)
    await consumer.run_once()
    assert api.texts(OWNER_ID) == [card.text if policy == "cloud_ok" else details_kept(run, policy)]


@pytest.mark.parametrize("policy", ["local_only", "redacted"])
async def test_other_tracked_cards_of_several_lines_are_sent_as_enqueued(consumer, enqueue, admin, api, policy):
    # round 4, B3-4 (b) and A3-7: only a problem card is cut; a result or an accepted card of the same run is sent as it is
    run = policy_run(admin, 5, policy)
    result = result_t1_card(OWNER_ID, RunView(run, "Sales model", "T1", "completed"), text="Body.",
                            folder="workspace\\projects\\chat\\runs\\r\\", degradations=("not_reviewed",))
    accepted = t1_accepted_card(OWNER_ID, RunView(run, "Sales model", "T1", "running"), cookbook="stats.hypothesis_test",
                                budget_usd=1.0, eta_p50_s=60.0, eta_p80_s=120.0)
    await enqueue(result, f"{run}:result:t1", run_id=run)
    await enqueue(accepted, f"{run}:notice:1", run_id=run)
    await consumer.run_once()
    assert "\n" in result.text and "\n" in accepted.text
    assert api.texts(OWNER_ID) == [result.text, accepted.text]


async def test_a_problem_card_whose_run_has_no_row_keeps_its_details_on_the_pc_and_logs_an_error(consumer, enqueue, admin, api,
                                                                                                   caplog):
    ghost = "run_01JE0000000000000000000098"                                     # no such run: treated as local_only
    card = problem_card(OWNER_ID, RunView(ghost, "Sales model", "T1", "failed"), kind="failed", detail=SENTINEL, console_url=None)
    row = await enqueue(card, f"{ghost}:problem:2")
    with caplog.at_level(logging.ERROR, logger="ds_agents.gateway"):
        await consumer.run_once()
    assert api.texts(OWNER_ID) == [details_kept(ghost, "local_only")]
    assert state(admin, row)[0] == "done" and any(ghost in r.getMessage() and "no row" in r.getMessage() for r in caplog.records)


# --- tg.document (M4b §8; M4-9) -----------------------------------------------------------------------------------------------


class DocumentApi(FakeBotApi):
    """The fake Bot API does not know the upload methods: this one records each upload's raw multipart body and timeout."""

    def __init__(self) -> None:
        super().__init__()
        self.uploads: list[dict] = []

    async def _handle(self, request):
        await request.aread()
        method = request.url.path.rsplit("/", 1)[-1]
        if method in ("sendDocument", "sendPhoto"):
            self.uploads.append({"method": method, "body": request.content, "timeout": dict(request.extensions["timeout"])})
        return await super()._handle(request)

    async def _m_sendDocument(self, params):
        return self._upload_reply()

    async def _m_sendPhoto(self, params):
        return self._upload_reply()

    def _upload_reply(self):
        return _ok(self._message(OWNER_ID, "(upload)"))


@pytest.fixture
def doc_api():
    return DocumentApi()


@pytest.fixture
async def doc_bot(doc_api):
    async with make_bot(doc_api) as bot:
        yield bot


@pytest.fixture
def workspace(tmp_path):
    folder = tmp_path / "workspace"
    (folder / "projects" / "chat" / "runs" / RUN).mkdir(parents=True)
    return folder


def document(path="projects/chat/runs/" + RUN + "/report.md", **kw):
    return TgDocument(chat_id=kw.pop("chat_id", OWNER_ID), published_path=path, caption=kw.pop("caption", "the report"),
                      file_name=kw.pop("file_name", "report.md"), media_type=kw.pop("media_type", "text/markdown"), **kw)


def doc_consumer(pool, doc_bot, workspace, clock, **kw):
    return OutboxConsumer(pool, doc_bot, owner_id=OWNER_ID, gate=ChatGate(clock), workspace=workspace, **kw)


async def test_a_document_is_sent_from_its_path_with_the_media_timeout_and_tracked(pool, doc_bot, doc_api, workspace, clock,
                                                                                    enqueue, admin):
    consumer = doc_consumer(pool, doc_bot, workspace, clock, media_timeout_s=1800.0)
    (workspace / "projects" / "chat" / "runs" / RUN / "report.md").write_bytes(b"# Report\nB wins by 1.64")
    row = await enqueue(document(reply_to_message_id=7, track=Track(kind="result", run_id=RUN)), f"{RUN}:doc:aaaa", run_id=RUN)
    assert await consumer.run_once() == 1
    (upload,) = doc_api.uploads
    assert upload["method"] == "sendDocument" and b"# Report\nB wins by 1.64" in upload["body"]
    assert b'filename="report.md"' in upload["body"] and b"the report" in upload["body"]
    assert upload["timeout"]["write"] == 1800.0                          # the media timeout, not PTB's 20 s default
    status, _, result, *_ = state(admin, row)
    assert status == "done" and result["message_id"] > 0
    tracked = admin.execute("SELECT kind, run_id FROM core.tg_messages WHERE message_id = %s", (result["message_id"],)).fetchone()
    assert tracked == ("result", RUN) and consumer.counters["outbox_sent"] == 1


async def test_a_figure_goes_as_a_photo(pool, doc_bot, doc_api, workspace, clock, enqueue, admin):
    consumer = doc_consumer(pool, doc_bot, workspace, clock, media_timeout_s=30.0)
    (workspace / "projects" / "chat" / "runs" / RUN / "chart.png").write_bytes(b"\x89PNG-bytes")
    row = await enqueue(document("projects/chat/runs/" + RUN + "/chart.png", file_name="chart.png", media_type="image/png",
                                 as_photo=True, caption=""), f"{RUN}:doc:bbbb", run_id=RUN)
    await consumer.run_once()
    (upload,) = doc_api.uploads
    assert upload["method"] == "sendPhoto" and b"\x89PNG-bytes" in upload["body"] and upload["timeout"]["write"] == 30.0
    assert doc_api.calls_to("sendDocument") == [] and state(admin, row)[0] == "done"


async def test_a_missing_file_settles_failed_with_no_retry(pool, doc_bot, doc_api, workspace, clock, enqueue, admin):
    consumer = doc_consumer(pool, doc_bot, workspace, clock)
    row = await enqueue(document("projects/chat/runs/" + RUN + "/gone.md"), f"{RUN}:doc:cccc", run_id=RUN)
    await consumer.run_once()
    status, _, result, never_again, done, _ = state(admin, row)
    assert (status, never_again, done, result["error"]["type"]) == ("failed", True, True, "FileNotFoundError")
    assert doc_api.uploads == [] and consumer.counters["outbox_dead"] == 1
    make_due(admin)
    assert await consumer.run_once() == 0 and doc_api.uploads == []


async def test_a_document_for_another_chat_is_refused_and_a_bad_request_is_dead(pool, doc_bot, doc_api, workspace, clock, enqueue,
                                                                                 admin):
    consumer = doc_consumer(pool, doc_bot, workspace, clock)
    (workspace / "projects" / "chat" / "runs" / RUN / "report.md").write_bytes(b"x")
    stranger = await enqueue(document(chat_id=STRANGER_ID), f"{RUN}:doc:dddd", run_id=RUN)
    bad = await enqueue(document(), f"{RUN}:doc:eeee", run_id=RUN)
    doc_api.fail("sendDocument", "bad_request", description="wrong file identifier")
    await consumer.run_once()
    assert state(admin, stranger)[2] == {"error": "refused: not the owner's chat"}
    assert state(admin, bad)[0] == "failed" and state(admin, bad)[2]["error"]["type"] == "BadRequest"
    make_due(admin)
    assert await consumer.run_once() == 0 and len(doc_api.uploads) == 1


async def test_a_network_error_on_an_upload_is_retried_and_then_sent(pool, doc_bot, doc_api, workspace, clock, enqueue, admin):
    consumer = doc_consumer(pool, doc_bot, workspace, clock)
    (workspace / "projects" / "chat" / "runs" / RUN / "report.md").write_bytes(b"x")
    row = await enqueue(document(), f"{RUN}:doc:ffff", run_id=RUN)
    doc_api.fail("sendDocument", "timeout")
    await consumer.run_once()
    assert state(admin, row)[:2] == ("failed", 1) and state(admin, row)[2]["error"]["type"] in ("NetworkError", "TimedOut")
    make_due(admin)
    await consumer.run_once()
    assert state(admin, row)[0] == "done"


async def test_a_path_that_leaves_the_workspace_through_a_link_is_refused(pool, doc_bot, doc_api, workspace, clock, enqueue,
                                                                           admin, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_bytes(b"not for telegram")
    link = workspace / "projects" / "link"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except OSError:                                          # Windows without the privilege: a junction needs none
        if os.name != "nt":
            raise
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(outside)], check=True, capture_output=True)
    consumer = doc_consumer(pool, doc_bot, workspace, clock)
    row = await enqueue(document("projects/link/secret.txt", file_name="secret.txt"), f"{RUN}:doc:gggg", run_id=RUN)
    await consumer.run_once()
    assert state(admin, row)[0] == "failed" and doc_api.uploads == []
    assert "outside the workspace" in state(admin, row)[2]["error"]["message"]


def test_a_published_file_is_opened_without_following_a_link_or_blocking_and_only_if_regular(monkeypatch, tmp_path):
    from ds_agents.gateway import outbox_consumer as oc
    plain = tmp_path / "a.md"
    plain.write_bytes(b"x")
    wanted = getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    seen = []
    real_open = os.open
    monkeypatch.setattr(os, "open", lambda path, flags, *a: seen.append(flags) or real_open(path, flags, *a))
    with oc.open_published(str(plain)) as handle:
        assert handle.read() == b"x"
    assert seen[0] & wanted == wanted
    fds = []
    monkeypatch.setattr(os, "open", lambda path, flags, *a: fds.append(real_open(path, flags, *a)) or fds[-1])
    monkeypatch.setattr(os, "fstat", lambda fd: os.stat_result((stat.S_IFIFO | 0o600,) + (0,) * 9))
    with pytest.raises(oc.NotRegularFile):
        oc.open_published(str(plain))
    with pytest.raises(OSError):                                    # the descriptor was closed by the refusal
        os.close(fds[0])


def test_a_bad_media_timeout_stops_the_consumer_at_construction_not_at_the_first_send(monkeypatch):
    monkeypatch.setenv("DSA_TELEGRAM_MEDIA_TIMEOUT_S", "30min")
    with pytest.raises(GatewayConfigError, match="DSA_TELEGRAM_MEDIA_TIMEOUT_S"):
        OutboxConsumer(None, None, owner_id=OWNER_ID, gate=ChatGate())


def test_the_media_timeout_is_read_from_its_variable_and_a_bad_value_names_it():
    assert media_timeout_s({}) == 1800.0 and media_timeout_s({"DSA_TELEGRAM_MEDIA_TIMEOUT_S": "90"}) == 90.0
    for bad in ("0", "-5", "soon", "nan", "inf"):
        with pytest.raises(GatewayConfigError, match="DSA_TELEGRAM_MEDIA_TIMEOUT_S"):
            media_timeout_s({"DSA_TELEGRAM_MEDIA_TIMEOUT_S": bad})


# --- the form row (docs/contracts/M7.md §32.5, UX-2; ADR-0018 1.4) ---------------------------------------------------------

CONSOLE = "https://console.example.invalid"
GATE = "gate_01JE0000000000000000000002"
BATCH = "b_01JE0000000000000000000003"
OPTION = Button(text="✅ Use defaults", callback_data="q:default:01JE0000000000000000000003")


def linked(kind: str, buttons=((OPTION,),), console: str | None = CONSOLE, row_kind: str = "tg.send"):
    consumer = OutboxConsumer(None, None, owner_id=OWNER_ID, gate=ChatGate(), media_timeout_s=1.0, console_url=console)
    return consumer._linked({"id": 1, "kind": row_kind}, buttons, kind, RUN, GATE, BATCH, "fit.model")


@pytest.mark.parametrize(("kind", "name", "route"), [
    ("question", "Answer in the form", f"%2Frun%2F{RUN}%2Fgate%2F{BATCH}"),
    ("gate", "Review in the form", f"%2Frun%2F{RUN}%2Fgate%2F{GATE}"),
], ids=["question", "gate"])
def test_a_question_or_gate_card_gets_the_form_row_first_named_for_its_kind(kind, name, route):
    rows = linked(kind)
    assert [[(b.text, b.web_app_url) for b in row] for row in rows] == [[(name, f"{CONSOLE}/?r={route}")],
                                                                        [(OPTION.text, None)]]
    assert rows[1] == (OPTION,)                                              # the builder's rows follow, unchanged
    (only,) = linked(kind, buttons=())
    assert [b.text for b in only] == [name]


@pytest.mark.parametrize("kind", ["question", "gate"])
def test_a_closed_card_keeps_open_in_console_last_and_an_open_edit_keeps_the_form_row(kind):
    """An edit with no buttons left (settled, cancelled, hidden) has nothing to answer: the neutral row, last, as before §32.5.
    An edit that still has buttons (a partly settled batch, a restored gate) keeps the form row first."""
    (closed,) = linked(kind, buttons=(), row_kind="tg.edit")
    assert [b.text for b in closed] == ["Open in console"]
    still_open = linked(kind, row_kind="tg.edit")
    name = {"question": "Answer in the form", "gate": "Review in the form"}[kind]
    assert [b.text for b in still_open[0]] == [name] and still_open[1] == (OPTION,)


@pytest.mark.parametrize("kind", ["result", "problem"])
def test_a_result_or_problem_card_keeps_open_in_console_as_its_last_row(kind):
    rows = linked(kind)
    assert rows[0] == (OPTION,) and [b.text for b in rows[-1]] == ["Open in console"] and len(rows) == 2


@pytest.mark.parametrize("kind", ["question", "gate", "result", "problem", "notice", None])
def test_without_a_console_no_card_gets_a_row(kind):
    assert linked(kind, console=None) == ((OPTION,),)
