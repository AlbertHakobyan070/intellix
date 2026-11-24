"""Card deep links (docs/contracts/M7.md §8.6, §6.3, M7-D11): the outbox consumer's `[Open in console]` row.

Every test drives the fake Bot API (`tests/gateway/fakebot.py`) and a throwaway database whose pool runs as `dsa_gateway`, as
tests/gateway/test_outbox_consumer.py does. The decoration is the gateway's alone: each test that sends a card also holds the
stored outbox row (payload, dedupe key) and the recorded render sha equal to what their builders made."""
from __future__ import annotations

import json
import logging
from dataclasses import replace
from urllib.parse import parse_qs, urlsplit

import psycopg
import pytest
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from ds_agents.db.pool import connect
from ds_agents.engine.questions import batch_id as make_batch_id
from ds_agents.gateway.cards import card_sha, console_link
from ds_agents.gateway.outbox_consumer import ChatGate, OutboxConsumer, console_route
from ds_agents.outbox import enqueue_tg
from ds_agents.payloads import Button, TgEdit, TgSend, TgTarget, Track
from tests.gateway.fakebot import OWNER_ID, FakeBotApi, make_bot
from tests.gateway.test_app import config, start, started, stop, until

URL = "https://console.example.invalid"
RUN = "run_01JM0000000000000000000001"
GATE = "gate_01JM0000000000000000000002"
BATCH = make_batch_id(RUN, "slot")
PREFIX = URL + "/?r="
CANCEL = Button(text="⏹ Cancel", callback_data=f"run:cancel:{RUN}")
CANCEL_JSON = {"text": "⏹ Cancel", "callback_data": f"run:cancel:{RUN}"}
STORED = "SELECT dedupe_key, kind, payload::text, run_id, gate_id FROM core.outbox WHERE id = %s"


async def _as_gateway(conn) -> None:
    await conn.execute("SET ROLE dsa_gateway")
    await conn.commit()


@pytest.fixture
async def pool(pg_dsn):
    pool = AsyncConnectionPool(pg_dsn, min_size=1, max_size=4, open=False, configure=_as_gateway)
    await pool.open(wait=True)
    yield pool
    await pool.close()


def _seed(conn) -> None:
    conn.execute("INSERT INTO core.runs (id, project_id, tier, status, title, request, origin, data_policy, engines_profile) "
                 "VALUES (%s, 'chat', 'T1', 'running', 'q', '{}', 'telegram', 'redacted', 'free-proxy')", (RUN,))
    conn.execute("INSERT INTO core.gates (id, run_id, revision, kind, payload, payload_sha256, default_action) "
                 "VALUES (%s, %s, 1, 'plan', '{}', %s, 'approve')", (GATE, RUN, "0" * 64))


@pytest.fixture
def admin(pg_dsn):
    with psycopg.connect(pg_dsn, autocommit=True) as conn:
        _seed(conn)
        yield conn


@pytest.fixture
async def enqueue(pg_dsn):
    conn = await connect(pg_dsn, autocommit=True)

    async def put(message, key):
        return await enqueue_tg(conn, message, dedupe_key=key)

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
def consumer(pool, bot):
    return OutboxConsumer(pool, bot, owner_id=OWNER_ID, gate=ChatGate(), console_url=URL)


def send(text="card", **kw) -> TgSend:
    return TgSend(chat_id=OWNER_ID, text=text, **kw)


def link(route_quoted: str) -> list[dict]:
    """The last keyboard row the consumer adds, as the Bot API receives it."""
    return [{"text": "Open in console", "web_app": {"url": PREFIX + route_quoted}}]


FORM = {"gate": "Review in the form", "question": "Answer in the form"}       # M7 §32.5: the first row, named per kind


def linked(kind: str, route_quoted: str) -> list[list[dict]]:
    """The keyboard of a card with the one CANCEL row: a gate or question card's form row first (M7 §32.5), else the
    `[Open in console]` row last."""
    if kind in FORM:
        return [[{"text": FORM[kind], "web_app": {"url": PREFIX + route_quoted}}], [CANCEL_JSON]]
    return [[CANCEL_JSON], link(route_quoted)]


def keyboard(params: dict) -> list[list[dict]]:
    return (params.get("reply_markup") or {}).get("inline_keyboard", [])


def tracked_sha(admin, message_id: int) -> str:
    return admin.execute("SELECT last_render_sha256 FROM core.tg_messages WHERE chat_id = %s AND message_id = %s",
                         (OWNER_ID, message_id)).fetchone()[0]


SENDS = [
    (Track(kind="gate", run_id=RUN, gate_id=GATE), f"%2Frun%2F{RUN}%2Fgate%2F{GATE}"),
    (Track(kind="question", run_id=RUN, batch_id=BATCH), f"%2Frun%2F{RUN}%2Fgate%2F{BATCH}"),
    (Track(kind="result", run_id=RUN), f"%2Frun%2F{RUN}"),
    (Track(kind="problem", run_id=RUN, step_id="fit.model"), f"%2Frun%2F{RUN}%2Fstep%2Ffit.model"),
    (Track(kind="problem", run_id=RUN), f"%2Frun%2F{RUN}"),
]


# --- tg.send ----------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(("track", "route"), SENDS, ids=["gate", "question", "result", "problem-step", "problem"])
async def test_a_tracked_send_gets_one_last_web_app_row_and_its_stored_row_and_sha_are_unchanged(consumer, enqueue, admin, api,
                                                                                                 track, route):
    message = send(buttons=((CANCEL,),), track=track)
    row = await enqueue(message, "card:1")
    before = admin.execute(STORED, (row,)).fetchone()
    assert await consumer.run_once() == 1
    (params,) = api.calls_to("sendMessage")
    assert keyboard(params) == linked(track.kind, route)                     # the one row: first for a gate or question card
    assert admin.execute(STORED, (row,)).fetchone() == before                # payload bytes and the dedupe key (M7-D11)
    assert json.loads(before[2]) == message.model_dump(mode="json", exclude_none=True)
    ((_, message_id),) = api.messages
    assert tracked_sha(admin, message_id) == card_sha(message.text, message.buttons)       # the builder's sha, undecorated
    assert admin.execute("SELECT status FROM core.outbox WHERE id = %s", (row,)).fetchone()[0] == "done"


async def test_a_card_without_buttons_gets_the_row_as_its_only_one(consumer, enqueue, admin, api):
    await enqueue(send(track=Track(kind="result", run_id=RUN)), "card:2")
    await consumer.run_once()
    assert keyboard(api.calls_to("sendMessage")[0]) == [link(f"%2Frun%2F{RUN}")]


async def test_a_notice_and_an_untracked_send_get_no_link(consumer, enqueue, admin, api):
    await enqueue(send("notice", buttons=((CANCEL,),), track=Track(kind="notice", run_id=RUN)), "card:3")
    await enqueue(send("plain"), "card:4")
    assert await consumer.run_once() == 2
    notice, plain = api.calls_to("sendMessage")
    assert keyboard(notice) == [[CANCEL_JSON]] and "reply_markup" not in plain


async def test_no_row_is_added_when_the_card_already_has_a_web_app_button(consumer, enqueue, admin, api):
    old = console_link(URL, RUN)                                              # M2a's link, `#/runs/<id>`: kept as it is
    await enqueue(send(buttons=((CANCEL, old),), track=Track(kind="result", run_id=RUN)), "card:5")
    await consumer.run_once()
    assert keyboard(api.calls_to("sendMessage")[0]) == [
        [CANCEL_JSON, {"text": "Open in console", "web_app": {"url": f"{URL}/#/runs/{RUN}"}}]]


async def test_without_a_console_url_no_row_is_added_and_no_tracked_row_is_read(pool, bot, enqueue, admin, api):
    plain = OutboxConsumer(pool, bot, owner_id=OWNER_ID, gate=ChatGate())      # the default: no console
    await enqueue(send(buttons=((CANCEL,),), track=Track(kind="gate", run_id=RUN, gate_id=GATE)), "card:6")
    await enqueue(TgEdit(target=TgTarget(kind="gate", gate_id=GATE), text="decided"), "card:7")
    await plain.run_once()
    await plain.run_once()
    assert keyboard(api.calls_to("sendMessage")[0]) == [[CANCEL_JSON]]
    assert "reply_markup" not in api.calls_to("editMessageText")[0]
    assert OutboxConsumer(pool, bot, owner_id=OWNER_ID, gate=ChatGate(), console_url=None)._console is None


async def test_a_redelivery_after_a_crash_builds_the_same_keyboard_from_the_same_stored_row(consumer, enqueue, admin, api):
    row = await enqueue(send(buttons=((CANCEL,),), track=Track(kind="question", run_id=RUN, batch_id=BATCH)), "card:8")
    before = admin.execute(STORED, (row,)).fetchone()
    api.fail("sendMessage", "network")                                       # Telegram may have it; the gateway dies here
    await consumer.run_once()
    admin.execute("UPDATE core.outbox SET status = 'in_flight', lease_until = now() + interval '2 minutes' WHERE id = %s", (row,))
    assert admin.execute(STORED, (row,)).fetchone() == before
    assert await consumer.recover() == 1
    await consumer.run_once()
    first, second = api.calls_to("sendMessage")
    assert keyboard(first) == keyboard(second) == linked("question", f"%2Frun%2F{RUN}%2Fgate%2F{BATCH}")
    assert admin.execute(STORED, (row,)).fetchone() == before


# --- tg.edit ----------------------------------------------------------------------------------------------------------------


EDITS = [
    (Track(kind="gate", run_id=RUN, gate_id=GATE), TgTarget(kind="gate", gate_id=GATE), f"%2Frun%2F{RUN}%2Fgate%2F{GATE}"),
    (Track(kind="question", run_id=RUN, batch_id=BATCH), TgTarget(kind="question", batch_id=BATCH),
     f"%2Frun%2F{RUN}%2Fgate%2F{BATCH}"),
    (Track(kind="result", run_id=RUN), TgTarget(kind="result", run_id=RUN), f"%2Frun%2F{RUN}"),
    (Track(kind="problem", run_id=RUN, step_id="fit.model"), TgTarget(kind="problem", run_id=RUN),
     f"%2Frun%2F{RUN}%2Fstep%2Ffit.model"),
    (Track(kind="problem", run_id=RUN), None, f"%2Frun%2F{RUN}"),             # None: the edit names the chat and the message
    (Track(kind="gate", run_id=RUN, gate_id=GATE), None, f"%2Frun%2F{RUN}%2Fgate%2F{GATE}"),
]


@pytest.mark.parametrize(("track", "target", "route"), EDITS,
                         ids=["gate", "question", "result", "problem-step", "problem-by-message", "gate-by-message"])
async def test_an_edit_of_a_tracked_card_gets_the_row_with_the_run_and_step_of_its_tg_messages_row(
        pool, bot, enqueue, admin, api, track, target, route):
    await enqueue(send("first", track=track), "card:10")
    await OutboxConsumer(pool, bot, owner_id=OWNER_ID, gate=ChatGate()).run_once()     # sent before the console was set
    ((_, message_id),) = api.messages
    edit = TgEdit(target=target or TgTarget(chat_id=OWNER_ID, message_id=message_id), text="second", buttons=((CANCEL,),))
    row = await enqueue(edit, "card:11")
    before = admin.execute(STORED, (row,)).fetchone()
    consumer = OutboxConsumer(pool, bot, owner_id=OWNER_ID, gate=ChatGate(), console_url=URL)
    await consumer.run_once()
    (params,) = api.calls_to("editMessageText")
    assert keyboard(params) == linked(track.kind, route)
    assert admin.execute(STORED, (row,)).fetchone() == before
    assert tracked_sha(admin, message_id) == card_sha("second", ((CANCEL,),))  # the edit's own sha, undecorated
    admin.execute("UPDATE core.outbox SET status = 'in_flight', lease_until = now() + interval '2 minutes' WHERE id = %s", (row,))
    assert await consumer.recover() == 1                                     # the same edit again: the same keyboard
    await consumer.run_once()
    assert [keyboard(p) for p in api.calls_to("editMessageText")] == [linked(track.kind, route)] * 2


async def test_an_edit_of_a_notice_a_progress_card_or_an_untracked_message_gets_no_link(consumer, pool, bot, enqueue, admin,
                                                                                        api):
    await enqueue(send("notice", track=Track(kind="notice", run_id=RUN)), "card:12")
    await enqueue(send("progress"), "card:13")
    await enqueue(send("plain"), "card:14")
    await consumer.run_once()
    notice, progress, plain = sorted(message_id for _, message_id in api.messages)
    admin.execute("INSERT INTO core.tg_messages (chat_id, message_id, kind, run_id) VALUES (%s, %s, 'progress', %s)",
                  (OWNER_ID, progress, RUN))                                 # the follower's card: M2a's link stays its own
    for n, message_id in enumerate((notice, progress, plain)):
        await enqueue(TgEdit(target=TgTarget(chat_id=OWNER_ID, message_id=message_id), text="edited"), f"card:2{n}")
    await consumer.run_once()
    edits = api.calls_to("editMessageText")
    assert len(edits) == 3 and all("reply_markup" not in params for params in edits)


async def test_an_edit_that_already_has_a_web_app_button_is_left_alone(consumer, enqueue, admin, api):
    await enqueue(send(track=Track(kind="result", run_id=RUN)), "card:15")
    await consumer.run_once()
    await enqueue(TgEdit(target=TgTarget(kind="result", run_id=RUN), text="x", buttons=((console_link(URL, RUN),),)), "card:16")
    await consumer.run_once()
    assert keyboard(api.calls_to("editMessageText")[0]) == [[{"text": "Open in console",
                                                              "web_app": {"url": f"{URL}/#/runs/{RUN}"}}]]


# --- quoting, and ids that do not fit ---------------------------------------------------------------------------------------


async def test_a_step_id_with_characters_outside_the_url_safe_set_is_quoted_as_one_segment(consumer, enqueue, admin, api):
    await enqueue(send(track=Track(kind="problem", run_id=RUN, step_id="fit/x y?z#é")), "card:30")
    await consumer.run_once()
    ((button,),) = keyboard(api.calls_to("sendMessage")[0])
    url = button["web_app"]["url"]
    assert url == f"{PREFIX}%2Frun%2F{RUN}%2Fstep%2Ffit%252Fx%2520y%253Fz%2523%25C3%25A9"
    assert set(url[len(PREFIX):]) <= set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_.-~%")
    # what the console reads from `r` (§6.3): four segments, the step one still quoted
    assert parse_qs(urlsplit(url).query)["r"] == [f"/run/{RUN}/step/fit%2Fx%20y%3Fz%23%C3%A9"]


@pytest.mark.parametrize("track", [
    Track(kind="question", run_id=RUN, batch_id="b/1"),                      # not a batch id: no link, never a broken one
    Track(kind="question", run_id=RUN, batch_id="b_" + "0" * 25),
    Track(kind="gate", gate_id=GATE),                                        # no run id, and a send has no tracked row yet
    Track(kind="question", batch_id=BATCH),
], ids=["batch-slash", "batch-short", "gate-no-run", "question-no-run"])
async def test_an_id_that_does_not_fit_or_a_missing_run_gets_no_link_and_one_warning(consumer, enqueue, admin, api, caplog,
                                                                                    track):
    row = await enqueue(send(buttons=((CANCEL,),), track=track), "card:31")
    with caplog.at_level(logging.WARNING, logger="ds_agents.gateway"):
        await consumer.run_once()
    assert keyboard(api.calls_to("sendMessage")[0]) == [[CANCEL_JSON]]       # the card is sent as its builder made it
    assert admin.execute("SELECT status FROM core.outbox WHERE id = %s", (row,)).fetchone()[0] == "done"
    assert [r.message for r in caplog.records if "no console link" in r.message] == [
        f"outbox row {row} gets no console link: its {track.kind} card has no run id or an id that does not fit its pattern"]


def test_the_route_table_is_section_8_6s_and_every_id_is_checked():
    assert console_route("gate", RUN, gate_id=GATE) == f"/run/{RUN}/gate/{GATE}"
    assert console_route("question", RUN, batch_id=BATCH) == f"/run/{RUN}/gate/{BATCH}"
    assert console_route("result", RUN, gate_id=GATE, batch_id=BATCH, step_id="a.b") == f"/run/{RUN}"
    assert console_route("problem", RUN, step_id="a.b") == f"/run/{RUN}/step/a.b"
    assert console_route("problem", RUN) == console_route("problem", RUN, step_id="") == f"/run/{RUN}"
    for kind in ("notice", "progress", None):
        assert console_route(kind, RUN, gate_id=GATE, batch_id=BATCH, step_id="a.b") is None
    for run in (None, "", "run_1", RUN + "/x", RUN + "\n", RUN.lower(), "../" + RUN):
        assert console_route("result", run) is None
    for gate in (None, "", "gate_1", GATE + "?x", BATCH):
        assert console_route("gate", RUN, gate_id=gate) is None
    for batch in (None, "", "b_1", BATCH + "/..", GATE):
        assert console_route("question", RUN, batch_id=batch) is None


# --- gateway/app.py's wiring ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(("console_url", "expected"), [(URL, [link(f"%2Frun%2F{RUN}")]), (None, None)],
                         ids=["with-console-url", "without"])
async def test_serve_gives_its_outbox_consumer_the_configs_console_url(pg_dsn, monkeypatch, tmp_path, console_url, expected):
    monkeypatch.setenv("DSA_DB_URL", pg_dsn + " options='-c role=dsa_gateway'")
    api = FakeBotApi()
    with psycopg.connect(pg_dsn, autocommit=True) as admin:
        _seed(admin)
        payload = send("a result", track=Track(kind="result", run_id=RUN)).model_dump(mode="json", exclude_none=True)
        task = start(api, replace(config(tmp_path), console_url=console_url))      # config(): a fresh random tag key
        try:
            await started(api, task)
            admin.execute("INSERT INTO core.outbox (dedupe_key, kind, side_effect, consumer, payload) "
                          "VALUES ('card:40', 'tg.send', 'L1', 'gateway', %s)", (Jsonb(payload),))
            await until(lambda: "a result" in api.texts(OWNER_ID))
            (params,) = [p for p in api.calls_to("sendMessage") if p["text"] == "a result"]
            assert (keyboard(params) or None) == expected
        finally:
            await stop(task)
        task.result()
