"""Handler tests (docs/contracts/M2a.md §9.1, §9.3-§9.6): a real PTB `Application` over the fake Bot API, a fake store."""
import hashlib
import logging
from dataclasses import dataclass
from decimal import Decimal

import psycopg
import pytest
from telegram import BotCommand, Update
from telegram.ext import Application

from ds_agents.gateway import handlers
from ds_agents.gateway.config import GatewayConfig, GatewayConfigError
from ds_agents.gateway.handlers import COMMANDS, Deps, register
from ds_agents.gateway.store import RunLine
from tests.gateway.fakebot import (
    OWNER_ID,
    STRANGER_ID,
    FakeBotApi,
    callback_update,
    command_update,
    document_update,
    make_bot,
    member_update,
    message_update,
    photo_update,
    sticker_update,
    voice_update,
)

RUN1 = "run_01JC0000000000000000K7Q2ZX"
RUN2 = "run_01JC0000000000000000AAAAAA"
SETUP_WHOAMI = (f"Your Telegram user id is {STRANGER_ID}. Set DSA_TELEGRAM_ALLOWED_USER_ID={STRANGER_ID} in .env and restart "
                "the gateway.")
QUEUED_NEVER = "⏳ Queued. The orchestrator is not running (no heartbeat yet), so nothing happens until it is back."
GUIDE = """/start — Introduction and the command guide
/help — The command guide
/ask — Ask a quick question (an answer with its source)
/status — Health of every component
/runs — Recent runs with status and spend
/cancel — Cancel a run: running steps finish, state is kept
/continue — Resume a cancelled or paused run
/whoami — Your Telegram user id"""


class FakeStore:
    def __init__(self):
        self.rows: list[dict] = []
        self.keys: set[str] = set()
        self.runs: list[RunLine] = []
        self.ages: dict[str, float | None] = {"orchestrator": 5.0}
        self.error: BaseException | None = None

    async def insert_command(self, kind, payload, *, actor, run_id, dedupe_key):
        if self.error is not None:
            raise self.error
        if dedupe_key in self.keys:
            return False
        self.keys.add(dedupe_key)
        self.rows.append({"kind": kind, "payload": payload, "actor": actor, "run_id": run_id, "dedupe_key": dedupe_key})
        return True

    async def recent_runs(self, limit=10):
        return self.runs[:limit]

    async def heartbeat_age(self, service):
        return self.ages.get(service)


@dataclass
class Harness:
    api: FakeBotApi
    app: Application
    deps: Deps
    store: FakeStore

    async def feed(self, update: dict) -> None:
        await self.app.process_update(Update.de_json(update, self.app.bot))

    def reply_texts(self) -> list[str]:
        return self.api.texts()


@pytest.fixture
async def make_harness(tmp_path):
    started = []

    async def make(*, owner_id: int | None = OWNER_ID, announced=frozenset(), console_url=None) -> Harness:
        api, store = FakeBotApi(), FakeStore()
        config = GatewayConfig(bot_token=api.token, owner_id=owner_id, console_url=console_url, inbox=tmp_path / "inbox")
        deps = Deps(config=config, store=store, status=_status, announced_down=lambda: announced)
        app = Application.builder().bot(make_bot(api)).updater(None).build()
        register(app, deps)
        await app.initialize()
        api.calls.clear()                                  # initialize() asked getMe; tests assert on what the handlers call
        started.append(app)
        return Harness(api, app, deps, store)

    yield make
    for app in started:
        await app.shutdown()


async def _status() -> str:
    return "DS Agents status (fake)"


@pytest.fixture
async def h(make_harness) -> Harness:
    return await make_harness()


# --- configuration (§9.1) ---------------------------------------------------------------------------------------------------


def test_config_reads_the_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("DS_AGENTS_HOME", str(tmp_path))
    config = GatewayConfig.from_env({"DSA_TELEGRAM_BOT_TOKEN": " tok:en ", "DSA_TELEGRAM_ALLOWED_USER_ID": "42",
                                     "DS_WEBAPP_PUBLIC_URL": "https://console.example.org"})
    assert (config.bot_token, config.owner_id, config.console_url) == ("tok:en", 42, "https://console.example.org")
    assert config.inbox == tmp_path / "workspace" / "inbox"


@pytest.mark.parametrize("owner", [None, "", "  "])
def test_config_without_an_owner_is_setup_mode(owner, monkeypatch):
    env = {"DSA_TELEGRAM_BOT_TOKEN": "tok"} | ({"DSA_TELEGRAM_ALLOWED_USER_ID": owner} if owner is not None else {})
    config = GatewayConfig.from_env(env)
    assert config.owner_id is None and config.console_url is None


@pytest.mark.parametrize("env,variable", [
    ({}, "DSA_TELEGRAM_BOT_TOKEN"),
    ({"DSA_TELEGRAM_BOT_TOKEN": "  "}, "DSA_TELEGRAM_BOT_TOKEN"),
    ({"DSA_TELEGRAM_BOT_TOKEN": "t", "DSA_TELEGRAM_ALLOWED_USER_ID": "abc123x"}, "DSA_TELEGRAM_ALLOWED_USER_ID"),
    ({"DSA_TELEGRAM_BOT_TOKEN": "t", "DSA_TELEGRAM_ALLOWED_USER_ID": "0"}, "DSA_TELEGRAM_ALLOWED_USER_ID"),
    ({"DSA_TELEGRAM_BOT_TOKEN": "t", "DSA_TELEGRAM_ALLOWED_USER_ID": "-5"}, "DSA_TELEGRAM_ALLOWED_USER_ID"),
    ({"DSA_TELEGRAM_BOT_TOKEN": "t", "DSA_TELEGRAM_ALLOWED_USER_ID": "12.5"}, "DSA_TELEGRAM_ALLOWED_USER_ID"),
    ({"DSA_TELEGRAM_BOT_TOKEN": "t", "DS_WEBAPP_PUBLIC_URL": "http://console.example.org"}, "DS_WEBAPP_PUBLIC_URL"),
    ({"DSA_TELEGRAM_BOT_TOKEN": "t", "DS_WEBAPP_PUBLIC_URL": "https://console.example.org/"}, "DS_WEBAPP_PUBLIC_URL"),
    ({"DSA_TELEGRAM_BOT_TOKEN": "t", "DS_WEBAPP_PUBLIC_URL": "console.example.org"}, "DS_WEBAPP_PUBLIC_URL"),
])
def test_config_errors_name_the_variable_and_never_its_value(env, variable):
    with pytest.raises(GatewayConfigError) as caught:
        GatewayConfig.from_env(env)
    assert variable in str(caught.value)
    for value in env.values():
        if len(value.strip()) > 2:
            assert value.strip() not in str(caught.value)


# --- access (§9.3) ----------------------------------------------------------------------------------------------------------


async def test_a_stranger_is_dropped_and_logged_by_id_only(h, caplog):
    caplog.set_level(logging.INFO)
    update = message_update("my secret question about payroll", user_id=STRANGER_ID, update_id=77)
    await h.feed(update)
    assert not h.api.calls_to("sendMessage") and not h.store.rows
    assert f"dropped update 77 from user {STRANGER_ID}" in caplog.text
    assert "payroll" not in caplog.text


async def test_a_strangers_callback_is_never_answered(h):
    await h.feed(callback_update(f"run:cancel:{RUN1}", user_id=STRANGER_ID))
    assert not h.api.calls_to("answerCallbackQuery") and not h.store.rows


async def test_a_strangers_whoami_is_dropped_in_owner_mode(h):
    await h.feed(command_update("whoami", user_id=STRANGER_ID))
    assert not h.api.calls


async def test_the_owner_may_ask_who_they_are(h):
    await h.feed(command_update("whoami"))
    assert h.api.texts() == [f"Your Telegram user id is {OWNER_ID} (allowed)."]


async def test_setup_mode_answers_only_whoami(make_harness):
    h = await make_harness(owner_id=None)
    await h.feed(command_update("whoami", user_id=STRANGER_ID))
    assert h.api.texts(STRANGER_ID) == [SETUP_WHOAMI]
    for update in (command_update("start", user_id=STRANGER_ID), command_update("help"), message_update("hello"),
                   command_update("ask", "q", user_id=STRANGER_ID), callback_update(f"run:cancel:{RUN1}", user_id=STRANGER_ID),
                   document_update("a.csv", "f1", size=10, user_id=STRANGER_ID)):
        await h.feed(update)
    assert len(h.api.calls_to("sendMessage")) == 1 and not h.store.rows and not h.api.calls_to("answerCallbackQuery")


async def test_the_bot_leaves_a_group_it_is_added_to_and_on_any_later_update_from_it(h, caplog):
    caplog.set_level(logging.INFO)
    await h.feed(member_update(chat_id=-1001, chat_type="group", user_id=STRANGER_ID))
    await h.feed(message_update("hi all", user_id=STRANGER_ID, chat_id=-1001, chat_type="supergroup"))
    await h.feed(command_update("whoami", user_id=OWNER_ID, chat_id=-1002, chat_type="group"))
    assert h.api.calls_to("leaveChat") == [{"chat_id": -1001}, {"chat_id": -1001}, {"chat_id": -1002}]
    assert not h.api.calls_to("sendMessage") and not h.store.rows
    assert "-1001" in caplog.text and str(STRANGER_ID) in caplog.text and "hi all" not in caplog.text


async def test_the_bot_leaves_a_group_in_setup_mode_too(make_harness):
    h = await make_harness(owner_id=None)
    await h.feed(command_update("whoami", user_id=STRANGER_ID, chat_id=-1005, chat_type="group"))
    assert h.api.calls_to("leaveChat") == [{"chat_id": -1005}] and not h.api.calls_to("sendMessage")


async def test_a_failing_leave_is_logged_and_does_not_stop_the_update_pipeline(h, caplog):
    h.api.fail("leaveChat", "forbidden")
    await h.feed(member_update(chat_id=-1001))
    assert "leave_chat -1001 failed" in caplog.text


# --- texts (§9.4) -----------------------------------------------------------------------------------------------------------


def test_the_command_list_is_ready_for_setmycommands():
    assert all(isinstance(c, BotCommand) for c in COMMANDS)
    assert [c.command for c in COMMANDS] == ["start", "help", "ask", "status", "runs", "cancel", "continue", "whoami"]
    assert all(1 <= len(c.description) <= 256 for c in COMMANDS)


async def test_the_command_list_is_accepted_by_the_bot_api(h):
    await h.app.bot.set_my_commands(COMMANDS)
    assert [c["command"] for c in h.api.commands] == [c.command for c in COMMANDS]


async def test_start_and_help(h):
    await h.feed(command_update("start"))
    await h.feed(command_update("help"))
    assert h.api.texts() == [
        "DS Agents: your data-science team.\nSend a question or a request as a message, or use a command:\n" + GUIDE, GUIDE]


async def test_a_command_addressed_to_this_bot_works(h):
    await h.feed(command_update("help@ds_test_bot"))
    await h.feed(command_update("ask@ds_test_bot", "a question"))
    assert h.api.texts() == [GUIDE]
    assert h.store.rows[0]["payload"]["text"] == "a question" and h.store.rows[0]["payload"]["tier"] == "T0"


async def test_unknown_commands_and_unsupported_messages(h):
    await h.feed(command_update("frobnicate"))
    await h.feed(sticker_update())
    await h.feed(voice_update())
    assert h.api.texts() == ["Unknown command. /help lists the commands.",
                             "I understand text messages, documents and photos for now.",
                             "I understand text messages, documents and photos for now."]


async def test_ask_without_text_shows_usage(h):
    await h.feed(command_update("ask"))
    await h.feed(command_update("ask", "   "))
    assert h.api.texts() == ["Usage: /ask <question>"] * 2 and not h.store.rows


async def test_status_replies_with_the_status_text(h):
    await h.feed(command_update("status"))
    assert h.api.texts() == ["DS Agents status (fake)"]


async def test_runs_lists_the_newest_with_status_and_spend(h):
    await h.feed(command_update("runs"))
    h.store.runs = [
        RunLine(RUN1, "T0", "running", "Compare the two models", Decimal("0.165")),
        RunLine(RUN2, "T2", "completed", "x" * 60, None),
        RunLine("run_01JC0000000000000000BBBBBB", "T1", "failed", "Armenian Հայերեն _*[ title", Decimal("0.004"))]
    await h.feed(command_update("runs"))
    assert h.api.texts() == [
        "No runs yet. Send a question to start one.",
        "Recent runs:\n🔄 …K7Q2ZX T0 running — Compare the two models · $0.17\n"
        f"✅ …AAAAAA T2 done — {'x' * 39}…\n"
        "❌ …BBBBBB T1 failed — Armenian Հայերեն _*[ title · <$0.01"]


# --- command rows (§4.1) ----------------------------------------------------------------------------------------------------


async def test_a_text_message_starts_a_run(h):
    await h.feed(message_update("What drives churn?", chat_id=OWNER_ID, message_id=31))
    [row] = h.store.rows
    assert row["kind"] == "start_run" and row["actor"] == f"telegram:{OWNER_ID}" and row["run_id"] is None
    assert row["dedupe_key"] == f"tg:{OWNER_ID}:31"
    assert row["payload"] == {"reply_to": {"chat_id": OWNER_ID, "message_id": 31}, "text": "What drives churn?", "tier": None,
                              "project_id": None, "attachments": []}
    assert not h.api.calls                     # the orchestrator is up: the progress card is the answer


async def test_ask_forces_tier_t0_and_keeps_the_whole_question(h):
    await h.feed(command_update("ask", "line one\nline  two", message_id=32))
    [row] = h.store.rows
    assert row["payload"]["text"] == "line one\nline  two" and row["payload"]["tier"] == "T0"
    assert row["dedupe_key"] == f"tg:{OWNER_ID}:32" and not h.api.calls


@pytest.mark.parametrize("args,ref,mode", [
    ("", None, "drain"), ("now", None, "now"), ("NOW", None, "now"), ("K7Q2ZX", "K7Q2ZX", "drain"),
    ("…K7Q2ZX", "…K7Q2ZX", "drain"), ("K7Q2ZX now", "K7Q2ZX", "now"), ("Now K7Q2ZX", "K7Q2ZX", "now")])
async def test_cancel_rows(h, args, ref, mode):
    await h.feed(command_update("cancel", args, message_id=40))
    [row] = h.store.rows
    assert row["kind"] == "cancel" and row["run_id"] is None and row["dedupe_key"] == f"tg:{OWNER_ID}:40"
    assert row["payload"] == {"reply_to": {"chat_id": OWNER_ID, "message_id": 40}, "run_ref": ref, "mode": mode}


async def test_cancel_with_too_many_tokens_shows_usage(h):
    await h.feed(command_update("cancel", "AAAAAA BBBBBB"))
    await h.feed(command_update("cancel", "AAAAAA now now"))
    assert h.api.texts() == ["Usage: /cancel [run] [now]"] * 2 and not h.store.rows


async def test_continue_rows_and_usage(h):
    await h.feed(command_update("continue", message_id=50))
    await h.feed(command_update("continue", "K7Q2ZX", message_id=51))
    await h.feed(command_update("continue", "a b", message_id=52))
    assert [(r["kind"], r["payload"]["run_ref"]) for r in h.store.rows] == [("continue", None), ("continue", "K7Q2ZX")]
    assert h.api.texts() == ["Usage: /continue [run]"]


async def test_a_redelivered_update_inserts_and_replies_nothing(h):
    h.store.ages["orchestrator"] = None
    update = message_update("again please", message_id=60)
    await h.feed(update)
    await h.feed(update)
    assert len(h.store.rows) == 1 and h.api.texts() == [QUEUED_NEVER]


# --- callbacks (§9.5) -------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("action,kind,mode,answer", [
    ("cancel", "cancel", "drain", "Cancel requested"), ("stop", "cancel", "now", "Stop requested"),
    ("continue", "continue", None, "Resume requested")])
async def test_run_buttons(h, action, kind, mode, answer):
    await h.feed(callback_update(f"run:{action}:{RUN1}", chat_id=OWNER_ID, message_id=70, query_id="cbq1"))
    [row] = h.store.rows
    assert (row["kind"], row["run_id"], row["dedupe_key"], row["actor"]) == (kind, RUN1, "cb:cbq1", f"telegram:{OWNER_ID}")
    want = {"reply_to": {"chat_id": OWNER_ID, "message_id": 70}, "run_ref": RUN1}
    assert row["payload"] == want | ({"mode": mode} if mode else {})
    assert h.api.calls_to("answerCallbackQuery")[0]["text"] == answer and not h.api.calls_to("sendMessage")


@pytest.mark.parametrize("data", [f"run:explode:{RUN1}", "run:cancel:not-a-run", "gate:approve:x", "garbage", "", "run:cancel",
                                  f"run:cancel:{RUN1}x", "x" * 80])
async def test_a_stale_or_malformed_button_is_answered_not_valid(h, data):
    await h.feed(callback_update(data))
    [answer] = h.api.calls_to("answerCallbackQuery")
    assert answer["text"] == "This button is no longer valid." and not h.store.rows


async def test_a_redelivered_button_is_still_answered_and_inserts_once(h):
    update = callback_update(f"run:cancel:{RUN1}", query_id="same")
    await h.feed(update)
    await h.feed(update)
    assert len(h.store.rows) == 1 and len(h.api.calls_to("answerCallbackQuery")) == 2


async def test_a_button_pressed_while_the_orchestrator_is_down_warns_in_the_chat(h):
    h.store.ages["orchestrator"] = None
    await h.feed(callback_update(f"run:cancel:{RUN1}", chat_id=OWNER_ID))
    assert h.api.calls_to("answerCallbackQuery")[0]["text"] == "Cancel requested" and h.api.texts() == [QUEUED_NEVER]


async def test_callback_handlers_are_registered_by_namespace():
    assert set(handlers.CALLBACKS) == {"run", "gate", "q"}


# --- the stale-orchestrator reply (§9.5) ------------------------------------------------------------------------------------


async def test_no_warning_while_the_orchestrator_beats(h):
    await h.feed(message_update("hello"))
    assert not h.api.calls


async def test_an_orchestrator_that_never_beat_is_warned_about(h):
    h.store.ages["orchestrator"] = None
    await h.feed(message_update("hello"))
    assert h.api.texts() == [QUEUED_NEVER] and len(h.store.rows) == 1


async def test_a_ten_minute_old_heartbeat_that_is_not_announced_down_gives_no_warning(h):
    h.store.ages["orchestrator"] = 600.0
    await h.feed(message_update("hello"))
    assert len(h.store.rows) == 1 and not h.api.calls


async def test_an_orchestrator_announced_down_is_warned_about_with_the_age(make_harness):
    h = await make_harness(announced=frozenset({"orchestrator"}))
    h.store.ages["orchestrator"] = 600.0
    await h.feed(message_update("hello"))
    assert h.api.texts() == ["⏳ Queued. The orchestrator is not running (last heartbeat 10 min ago), so nothing happens "
                             "until it is back."]


async def test_another_service_announced_down_does_not_warn(make_harness):
    h = await make_harness(announced=frozenset({"api"}))
    await h.feed(message_update("hello"))
    assert not h.api.calls


# --- attachments (§9.6) -----------------------------------------------------------------------------------------------------

GUIDANCE = "the bot can receive at most 20 MB. Put it in the workspace\\inbox folder on the PC instead."


async def test_a_25_mb_file_is_refused_with_guidance_and_not_downloaded(h):
    await h.feed(document_update("big.parquet", "big1", size=25 * 1024 * 1024))
    assert h.api.texts() == [f"This file is 25.0 MB; {GUIDANCE}"]
    assert not h.api.calls_to("getFile") and not h.store.rows


async def test_a_file_the_bot_api_calls_too_big_is_refused_with_guidance(h):
    h.api.fail("getFile", "bad_request", description="file is too big")
    h.api.add_file("big2", b"x")
    await h.feed(document_update("big.bin", "big2", size=None))
    assert h.api.texts() == [f"This file is too big; {GUIDANCE}"] and not h.store.rows


async def test_a_download_over_the_limit_is_refused_even_if_the_size_was_not_declared(h):
    h.api.add_file("big3", b"x" * (21 * 1024 * 1024))
    await h.feed(document_update("big.bin", "big3", size=None))
    assert h.api.texts() == [f"This file is 21.0 MB; {GUIDANCE}"] and not h.store.rows


async def test_a_1_mb_file_is_saved_with_its_sha256_and_an_ingest_row(h, tmp_path):
    data = bytes(range(256)) * 4096
    h.api.add_file("doc1", data)
    await h.feed(document_update("data.csv", "doc1", size=len(data), caption="the churn export", message_id=81))
    sha = hashlib.sha256(data).hexdigest()
    saved = tmp_path / "inbox" / "2026-11-04" / "81_data.csv"
    assert saved.read_bytes() == data and [p.name for p in saved.parent.iterdir()] == ["81_data.csv"]
    [row] = h.store.rows
    assert (row["kind"], row["run_id"], row["dedupe_key"]) == ("ingest", None, f"tg:{OWNER_ID}:81")
    assert row["payload"] == {
        "reply_to": {"chat_id": OWNER_ID, "message_id": 81}, "inbox_path": "2026-11-04/81_data.csv", "file_name": "data.csv",
        "size_bytes": len(data), "sha256": sha, "media_type": "text/csv", "source": "telegram", "tg_file_unique_id": "u-doc1",
        "caption": "the churn export", "drop_mtime_ns": None}
    assert h.api.texts() == [f"📥 Saved to the inbox: 2026-11-04/81_data.csv (1.0 MB, sha256 {sha[:12]}…). Attaching inbox "
                             "files to a project is not built yet; the file waits in the inbox."]


async def test_a_hostile_file_name_is_made_safe(h, tmp_path):
    h.api.add_file("doc2", b"x")
    await h.feed(document_update("..\\..\\CON.txt", "doc2", size=1, message_id=82))
    assert (tmp_path / "inbox" / "2026-11-04" / "82__CON.txt").read_bytes() == b"x"
    assert h.store.rows[0]["payload"]["file_name"] == "..\\..\\CON.txt"


async def test_a_photo_is_saved_from_its_largest_size(h, tmp_path):
    h.api.add_file("pic1", b"jpegbytes")
    await h.feed(photo_update("pic1", size=9, message_id=83))
    assert (tmp_path / "inbox" / "2026-11-04" / "83_photo_u-pic1.jpg").read_bytes() == b"jpegbytes"
    payload = h.store.rows[0]["payload"]
    assert payload["file_name"] == "photo_u-pic1.jpg" and payload["media_type"] == "image/jpeg" and payload["caption"] == ""


async def test_a_redelivered_attachment_saves_once_and_replies_nothing_more(h, tmp_path):
    h.api.add_file("doc3", b"same")
    update = document_update("a.csv", "doc3", size=4, message_id=84)
    await h.feed(update)
    await h.feed(update)
    assert len(h.store.rows) == 1 and len(h.api.texts()) == 1
    assert len(list((tmp_path / "inbox" / "2026-11-04").iterdir())) == 1


async def test_a_different_file_under_the_same_name_is_reported_and_not_recorded(h, tmp_path):
    folder = tmp_path / "inbox" / "2026-11-04"
    folder.mkdir(parents=True)
    (folder / "85_a.csv").write_bytes(b"older")
    h.api.add_file("doc4", b"newer")
    await h.feed(document_update("a.csv", "doc4", size=5, message_id=85))
    assert (folder / "85_a.csv").read_bytes() == b"older" and not h.store.rows
    assert h.api.texts() == ["⚠️ Could not save the file (a different file is already saved as 2026-11-04/85_a.csv)."]


async def test_the_stale_orchestrator_line_follows_the_saved_reply(h):
    h.store.ages["orchestrator"] = None
    h.api.add_file("doc5", b"x")
    await h.feed(document_update("a.csv", "doc5", size=1, message_id=86))
    [text] = h.api.texts()
    assert text.startswith("📥 Saved to the inbox: ") and text.endswith("\n" + QUEUED_NEVER)


# --- errors -----------------------------------------------------------------------------------------------------------------


async def test_a_database_error_is_kept_for_the_polling_loop(h, caplog):
    h.store.error = psycopg.OperationalError("connection lost")
    await h.feed(message_update("hello"))
    assert isinstance(h.deps.fatal, psycopg.OperationalError) and "handler error" in caplog.text
    assert not h.api.calls


async def test_any_other_handler_error_is_logged_and_not_fatal(h, caplog):
    h.store.error = RuntimeError("boom")
    await h.feed(message_update("hello"))
    assert h.deps.fatal is None and "handler error" in caplog.text and "RuntimeError" in caplog.text


async def test_a_failing_reply_does_not_undo_the_command_row(h, caplog):
    h.store.ages["orchestrator"] = None
    h.api.fail("sendMessage", "network")
    await h.feed(message_update("hello"))
    assert len(h.store.rows) == 1 and h.deps.fatal is None and "handler error" in caplog.text


async def test_the_real_store_has_the_card_reads_the_text_handler_calls(pg_dsn):
    """`FakeStore` stands in for `PgGatewayStore` everywhere else: a renamed method would pass and break `handlers.text`."""
    from psycopg_pool import AsyncConnectionPool

    async def as_gateway(conn) -> None:
        await conn.execute("SET ROLE dsa_gateway")
        await conn.commit()

    from ds_agents.gateway.store import PgGatewayStore

    pool = AsyncConnectionPool(pg_dsn, min_size=1, max_size=1, open=False, configure=as_gateway)
    await pool.open(wait=True)
    try:
        store = PgGatewayStore(pool)
        assert await store.tracked_card(1, 1) is None
        assert await store.gate_row("gate_none") is None
        assert await store.question_row("q_none") is None
    finally:
        await pool.close()
