"""Handler tests (docs/contracts/M2a.md §9.1, §9.3-§9.6): a real PTB `Application` over the fake Bot API, a fake store."""
import hashlib
import json
import logging
import os
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import psycopg
import pytest
from telegram import BotCommand, Update
from telegram.ext import Application

from ds_agents.artifacts.cas import UnsafeSource
from ds_agents.gateway import handlers
from ds_agents.gateway import inbox as inbox_module
from ds_agents.gateway.config import GatewayConfig, GatewayConfigError
from ds_agents.gateway.handlers import COMMANDS, Deps, register
from ds_agents.gateway.inbox import drop_ref, fmt_bytes
from ds_agents.gateway.store import RunLine
from ds_agents.payloads import Ingest, tg_len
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

ROOT = Path(__file__).resolve().parents[2]
RUN1 = "run_01JC0000000000000000K7Q2ZX"
RUN2 = "run_01JC0000000000000000AAAAAA"
SETUP_WHOAMI = (f"Your Telegram user id is {STRANGER_ID}. Set DSA_TELEGRAM_ALLOWED_USER_ID={STRANGER_ID} in .env and restart "
                "the gateway.")
QUEUED_NEVER = "⏳ Queued. The orchestrator is not running (no heartbeat yet), so nothing happens until it is back."
GUIDE = """/start — Introduction and the command guide
/help — The command guide
/ask — Ask a quick question (an answer with its source)
/task — Run a quick data task and get its result with its files
/plan — Run a multi-step workflow: you approve its plan first
/inbox — Files you dropped into workspace\\inbox\\drop on the PC
/upload — Send a large file through the console
/status — Health of every component
/runs — Recent runs with status and spend
/team — What each agent is doing now
/cancel — Cancel a run: running steps finish, state is kept
/continue — Resume a cancelled or paused run
/whoami — Your Telegram user id
/logout — Sign out of every console session"""


class FakeStore:
    def __init__(self):
        self.rows: list[dict] = []
        self.keys: set[str] = set()
        self.runs: list[RunLine] = []
        self.ages: dict[str, float | None] = {"orchestrator": 5.0}
        self.error: BaseException | None = None
        self.used: set[tuple[str, int, int]] = set()
        self.used_queries: list[list[str]] = []

    async def command_seen(self, dedupe_key):
        return dedupe_key in self.keys

    async def used_drop_files(self, paths):
        self.used_queries.append(list(paths))
        return {t for t in self.used if t[0] in paths}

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

    async def tracked_card(self, chat_id, message_id):
        return None                                        # no gate or question card in these tests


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

    async def make(*, owner_id: int | None = OWNER_ID, announced=frozenset(), console_url=None, **inbox_settings) -> Harness:
        api, store = FakeBotApi(), FakeStore()
        config = GatewayConfig(bot_token=api.token, owner_id=owner_id, console_url=console_url, inbox=tmp_path / "inbox",
                               tag_key=secrets.token_bytes(32), **inbox_settings)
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
                                     "DS_WEBAPP_PUBLIC_URL": "https://console.example.org", "DSA_TAG_KEY": secrets.token_hex(32)})
    assert (config.bot_token, config.owner_id, config.console_url) == ("tok:en", 42, "https://console.example.org")
    assert config.inbox == tmp_path / "workspace" / "inbox"


def test_the_inbox_settings_default_to_4_gib_and_5_seconds_and_read_their_variables():
    base = {"DSA_TELEGRAM_BOT_TOKEN": "tok", "DSA_TAG_KEY": secrets.token_hex(32)}
    config = GatewayConfig.from_env(base)
    assert (config.inbox_max_bytes, config.inbox_settle_s) == (4294967296, 5)
    config = GatewayConfig.from_env(base | {"DSA_INBOX_MAX_BYTES": " 1000 ", "DSA_INBOX_SETTLE_S": "2"})
    assert (config.inbox_max_bytes, config.inbox_settle_s) == (1000, 2)
    config = GatewayConfig.from_env(base | {"DSA_INBOX_MAX_BYTES": "", "DSA_INBOX_SETTLE_S": " "})
    assert (config.inbox_max_bytes, config.inbox_settle_s) == (4294967296, 5)


@pytest.mark.parametrize("owner", [None, "", "  "])
def test_config_without_an_owner_is_setup_mode(owner, monkeypatch):
    env = {"DSA_TELEGRAM_BOT_TOKEN": "tok", "DSA_TAG_KEY": secrets.token_hex(32)} | (
        {"DSA_TELEGRAM_ALLOWED_USER_ID": owner} if owner is not None else {})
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
    ({"DSA_TELEGRAM_BOT_TOKEN": "t", "DSA_INBOX_MAX_BYTES": "0"}, "DSA_INBOX_MAX_BYTES"),
    ({"DSA_TELEGRAM_BOT_TOKEN": "t", "DSA_INBOX_MAX_BYTES": "-4"}, "DSA_INBOX_MAX_BYTES"),
    ({"DSA_TELEGRAM_BOT_TOKEN": "t", "DSA_INBOX_MAX_BYTES": "4GiB"}, "DSA_INBOX_MAX_BYTES"),
    ({"DSA_TELEGRAM_BOT_TOKEN": "t", "DSA_INBOX_SETTLE_S": "x"}, "DSA_INBOX_SETTLE_S"),
    ({"DSA_TELEGRAM_BOT_TOKEN": "t", "DSA_INBOX_SETTLE_S": "0"}, "DSA_INBOX_SETTLE_S"),
    ({"DSA_TELEGRAM_BOT_TOKEN": "t", "DSA_INBOX_SETTLE_S": "1.5"}, "DSA_INBOX_SETTLE_S"),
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
    assert [c.command for c in COMMANDS] == ["start", "help", "ask", "task", "plan", "inbox", "upload", "status", "runs", "team",
                                             "cancel", "continue", "whoami", "logout"]
    assert all(1 <= len(c.description) <= 256 for c in COMMANDS)
    inbox = [c.description for c in COMMANDS if c.command == "inbox"]
    assert inbox == ["Files you dropped into workspace\\inbox\\drop on the PC"]
    assert all(f"/{c.command} — {c.description}" in GUIDE for c in COMMANDS)          # /task and /inbox are in the guide
    for not_built in ("project", "budget"):                                    # M4b-D16: no command without a handler
        assert not_built not in [c.command for c in COMMANDS]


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


async def test_task_writes_start_run_with_tier_t1_and_keeps_the_whole_request(h):
    await h.feed(command_update("task", "plot sales\nby month", message_id=33))
    [row] = h.store.rows
    assert row["kind"] == "start_run" and row["run_id"] is None and row["dedupe_key"] == f"tg:{OWNER_ID}:33"
    assert row["actor"] == f"telegram:{OWNER_ID}"
    assert row["payload"] == {"reply_to": {"chat_id": OWNER_ID, "message_id": 33}, "text": "plot sales\nby month", "tier": "T1",
                              "project_id": None, "attachments": []}
    assert not h.api.calls


async def test_task_without_a_request_shows_usage_and_a_task_before_the_orchestrator_beats_is_warned_about(h):
    await h.feed(command_update("task"))
    await h.feed(command_update("task", "   "))
    assert h.api.texts() == ["Usage: /task <request>"] * 2 and not h.store.rows
    h.store.ages["orchestrator"] = None
    await h.feed(command_update("task@ds_test_bot", "derive x^2 sin x", message_id=34))
    assert h.api.texts()[-1] == QUEUED_NEVER and h.store.rows[0]["payload"]["tier"] == "T1"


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

GUIDANCE = ("the bot can receive at most 20 MB. Drop it into workspace\\inbox\\drop on the PC (LocalSend or a Google Drive for "
            "desktop folder), then send /inbox.")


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
        "caption": "the churn export", "drop_mtime_ns": None, "project_id": None}
    assert h.api.texts() == [f"📥 Saved to the inbox: 2026-11-04/81_data.csv (1.0 MB, sha256 {sha[:12]}…)."]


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


def _carried(update: dict) -> dict:
    return update["message"]


async def test_a_text_reply_to_a_file_message_binds_that_file_as_its_caption_would(h, tmp_path):
    """F8 (2026-11-26, the lead's ruling): a file and its request sent as two messages (run ...F2R had files []). The reply is
    the file's `ingest` with the reply as its caption, under the reply's own key and reply_to."""
    h.api.add_file("doc9", b"a,b\n1,2\n")
    file_msg = document_update("sales.csv", "doc9", size=8, message_id=91)
    await h.feed(file_msg)
    await h.feed(message_update("chart amount by order_date", message_id=92, reply_to_message=_carried(file_msg)))
    first, second = h.store.rows
    assert (second["kind"], second["dedupe_key"], second["run_id"]) == ("ingest", f"tg:{OWNER_ID}:92", None)
    assert second["payload"] == {**first["payload"], "caption": "chart amount by order_date",
                                 "reply_to": {"chat_id": OWNER_ID, "message_id": 92}}
    assert first["payload"]["caption"] == ""
    assert [p.name for p in (tmp_path / "inbox" / "2026-11-04").iterdir()] == ["91_sales.csv"]       # saved once: the same file
    assert Ingest.model_validate(second["payload"]).caption == "chart amount by order_date"


async def test_a_text_reply_to_a_photo_binds_it_too(h, tmp_path):
    h.api.add_file("pic9", b"jpeg")
    photo = photo_update("pic9", size=4, message_id=93)
    await h.feed(message_update("what is in this picture?", message_id=94, reply_to_message=_carried(photo)))
    [row] = h.store.rows
    assert row["kind"] == "ingest" and row["payload"]["file_name"] == "photo_u-pic9.jpg"
    assert row["payload"]["caption"] == "what is in this picture?" and row["dedupe_key"] == f"tg:{OWNER_ID}:94"


async def test_a_text_reply_to_no_file_binds_nothing_as_today(h):
    plain = message_update("an earlier thought", message_id=95)
    await h.feed(message_update("What drives churn?", message_id=96, reply_to_message=_carried(plain)))
    bot_doc = document_update("result.html", "bot1", size=4, message_id=97)
    bot_doc["message"]["from"] = {"id": 777, "is_bot": True, "first_name": "Bot"}      # a file the bot sent is not the owner's
    await h.feed(message_update("and this?", message_id=98, reply_to_message=_carried(bot_doc)))
    assert [r["kind"] for r in h.store.rows] == ["start_run", "start_run"] and not h.api.calls_to("getFile")
    assert "files" not in h.store.rows[0]["payload"]


async def test_a_request_too_long_for_a_caption_is_refused_with_its_length_and_records_nothing(h):
    h.api.add_file("doc10", b"x")
    file_msg = document_update("a.csv", "doc10", size=1, message_id=99)
    await h.feed(message_update("x" * 1025, message_id=100, reply_to_message=_carried(file_msg)))
    assert not h.store.rows and not h.api.calls_to("getFile")
    assert h.api.texts() == ["A request about a file is at most 1024 characters; this one has 1025. Shorten it, or send it "
                             "without replying to the file."]


async def test_the_stale_orchestrator_line_follows_the_saved_reply(h):
    h.store.ages["orchestrator"] = None
    h.api.add_file("doc5", b"x")
    await h.feed(document_update("a.csv", "doc5", size=1, message_id=86))
    [text] = h.api.texts()
    assert text.startswith("📥 Saved to the inbox: ") and text.endswith("\n" + QUEUED_NEVER)


# --- /inbox (M4b §8.1) ------------------------------------------------------------------------------------------------------

NOON = int(datetime(2026, 11, 4, 12, 0, tzinfo=UTC).timestamp()) * 10**9          # whole seconds: every file system keeps them
HALF_PAST_ELEVEN = NOON - 30 * 60 * 10**9


def drop_file(tmp_path, rel, data=b"a,b\n1,2\n", mtime_ns=NOON):
    path = tmp_path / "inbox" / "drop" / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    os.utime(path, ns=(mtime_ns, mtime_ns))
    return path


@pytest.fixture
def no_wait(monkeypatch):
    """The settle pause does nothing; a test that wants something to happen during it replaces `handlers._settle_wait`."""
    waits = []

    async def wait(seconds):
        waits.append(seconds)

    monkeypatch.setattr(handlers, "_settle_wait", wait)
    return waits


async def test_inbox_without_a_drop_folder_says_to_create_it_and_creates_nothing(h, tmp_path, no_wait):
    await h.feed(command_update("inbox"))
    assert h.api.texts() == ["Create the folder workspace\\inbox\\drop on the PC first."]
    assert not (tmp_path / "inbox").exists() and not h.store.rows


async def test_inbox_with_an_empty_folder_says_so_and_names_the_two_ways_to_put_a_file_there(h, tmp_path, no_wait):
    (tmp_path / "inbox" / "drop").mkdir(parents=True)
    await h.feed(command_update("inbox"))
    assert h.api.texts() == ["📂 workspace\\inbox\\drop has no file ready. Put one there with LocalSend or a Google Drive for "
                             "desktop folder, then send /inbox."]
    assert no_wait == []                                                           # nothing to read twice


async def test_inbox_lists_the_files_newest_first_with_their_refs_and_waits_the_settle_time(h, tmp_path, no_wait):
    older = drop_file(tmp_path, "drive/Sales 2026.csv", b"x" * 1024, HALF_PAST_ELEVEN)
    newer = drop_file(tmp_path, "local/data.parquet", b"y" * 2048, NOON)
    await h.feed(command_update("inbox"))
    r_new = drop_ref("drop/local/data.parquet", 2048, NOON)
    r_old = drop_ref("drop/drive/Sales 2026.csv", 1024, HALF_PAST_ELEVEN)
    assert h.api.texts() == [
        "📂 workspace\\inbox\\drop: 2 file(s) ready\n"
        f"1. {r_new}  local/data.parquet  2.0 KB  2026-11-04 12:00 UTC\n"
        f"2. {r_old}  drive/Sales 2026.csv  1.0 KB  2026-11-04 11:30 UTC\n"
        "To use one: /inbox use <ref> <what to do with it>"]
    assert no_wait == [5] and not h.store.rows and older.exists() and newer.exists()      # DSA_INBOX_SETTLE_S, 5 by default
    assert h.store.used_queries == [["drop/local/data.parquet", "drop/drive/Sales 2026.csv"]]    # one query, the candidates


async def test_inbox_shows_only_the_nonzero_parts_of_its_not_listed_line(h, tmp_path, no_wait):
    drop_file(tmp_path, "a.csv")
    drop_file(tmp_path, "x.tmp")
    drop_file(tmp_path, ".hidden.csv")
    drop_file(tmp_path, "empty.csv", b"")
    await h.feed(command_update("inbox"))
    [text] = h.api.texts()
    assert text.splitlines()[-1] == "Not listed: 2 temporary or hidden, 1 empty" and "1 file(s) ready" in text
    assert "arriving" not in text and "used" not in text and "cap" not in text


async def test_inbox_without_a_ready_file_still_shows_the_not_listed_line(h, tmp_path, no_wait):
    drop_file(tmp_path, "empty.csv", b"")
    await h.feed(command_update("inbox"))
    assert h.api.texts()[0].splitlines() == [
        "📂 workspace\\inbox\\drop has no file ready. Put one there with LocalSend or a Google Drive for desktop folder, then "
        "send /inbox.", "Not listed: 1 empty"]


async def test_inbox_does_not_list_a_file_still_growing_nor_one_rewritten_with_the_same_size(h, tmp_path, monkeypatch):
    growing = drop_file(tmp_path, "growing.csv", b"a" * 10)
    rewritten = drop_file(tmp_path, "rewritten.csv", b"b" * 10, HALF_PAST_ELEVEN)
    steady = drop_file(tmp_path, "steady.csv", b"c" * 10)

    async def during_the_wait(seconds):                                            # the transfer goes on while /inbox waits
        with open(growing, "ab") as f:
            f.write(b"more bytes")
        rewritten.write_bytes(b"B" * 10)                                           # equal size
        os.utime(rewritten, ns=(NOON + 10**9, NOON + 10**9))                       # a new mtime

    monkeypatch.setattr(handlers, "_settle_wait", during_the_wait)
    await h.feed(command_update("inbox"))
    [text] = h.api.texts()
    assert "1 file(s) ready" in text and "steady.csv" in text and "growing.csv" not in text and "rewritten.csv" not in text
    assert text.splitlines()[-1] == "Not listed: 2 still arriving" and steady.exists()


async def test_inbox_does_not_list_a_file_that_vanished_during_the_wait(h, tmp_path, monkeypatch):
    gone = drop_file(tmp_path, "gone.csv")
    drop_file(tmp_path, "kept.csv")

    async def during_the_wait(seconds):
        gone.unlink()

    monkeypatch.setattr(handlers, "_settle_wait", during_the_wait)
    await h.feed(command_update("inbox"))
    assert "gone.csv" not in h.api.texts()[0] and "1 still arriving" in h.api.texts()[0]


async def test_inbox_leaves_out_a_file_over_the_cap_and_names_the_cap(make_harness, tmp_path, no_wait):
    h = await make_harness(inbox_max_bytes=1000)
    drop_file(tmp_path, "exact.csv", b"x" * 1000)
    over = drop_file(tmp_path, "over.csv", b"x" * 1001)
    await h.feed(command_update("inbox"))
    [text] = h.api.texts()
    assert "exact.csv" in text and "over.csv" not in text and text.splitlines()[-1] == "Not listed: 1 over the 1000 B cap"
    ref = drop_ref("drop/over.csv", 1001, over.stat().st_mtime_ns)
    await h.feed(command_update("inbox", f"use {ref} look at it", message_id=300))
    assert h.api.texts()[-1].startswith(f"No ready file {ref} in workspace") and not h.store.rows


async def test_inbox_does_not_list_a_file_that_was_used_until_it_is_rewritten(h, tmp_path, no_wait):
    path = drop_file(tmp_path, "used.csv", b"x" * 10)
    h.store.used.add(("drop/used.csv", 10, NOON))
    await h.feed(command_update("inbox"))
    assert h.api.texts()[-1].splitlines() == [
        "📂 workspace\\inbox\\drop has no file ready. Put one there with LocalSend or a Google Drive for desktop folder, then "
        "send /inbox.", "Not listed: 1 already used"]
    os.utime(path, ns=(NOON + 10**9, NOON + 10**9))                                 # rewritten: a new mtime
    await h.feed(command_update("inbox"))
    assert "1 file(s) ready" in h.api.texts()[-1] and "used.csv" in h.api.texts()[-1]


async def test_inbox_lists_twenty_files_and_counts_the_rest(h, tmp_path, no_wait):
    for i in range(25):
        drop_file(tmp_path, f"f{i:02d}.csv", b"x", NOON + i * 10**9)
    await h.feed(command_update("inbox"))
    lines = h.api.texts()[0].splitlines()
    assert lines[0] == "📂 workspace\\inbox\\drop: 25 file(s) ready" and lines[1].split("  ")[1] == "f24.csv"
    assert lines[20].startswith("20. ") and lines[21] == "… and 5 more" and len(lines) == 23
    assert tg_len(h.api.texts()[0]) <= 4096


async def test_inbox_card_with_long_names_and_many_skips_stays_within_telegrams_limit(h, tmp_path, no_wait):
    for i in range(20):
        drop_file(tmp_path, f"{'😀' * 60}{i}.csv", b"x", NOON + i * 10**9)
    for i in range(500):
        drop_file(tmp_path, f"tmp/x{i}.tmp", b"x")
    await h.feed(command_update("inbox"))
    assert 0 < tg_len(h.api.texts()[0]) <= 4096


@pytest.mark.parametrize("args", ["use", "use abcdef", "use abcdef   ", "use ABCDEF do it", "use abc123x do it",
                                  "use 12345 do it", "use xyzxyz do it", "frobnicate", "abcdef", "use abcdef " + "q" * 1025])
async def test_inbox_use_without_a_valid_ref_and_request_shows_usage_and_writes_nothing(h, tmp_path, no_wait, args):
    drop_file(tmp_path, "a.csv")
    await h.feed(command_update("inbox", args))
    assert h.api.texts() == ["Usage: /inbox use <ref> <what to do with it>"] and not h.store.rows


async def test_inbox_use_accepts_a_request_of_1024_characters_and_keeps_its_lines(h, tmp_path, no_wait):
    path = drop_file(tmp_path, "a.csv")
    ref = drop_ref("drop/a.csv", path.stat().st_size, NOON)
    request = "first line\nsecond line " + "q" * 1001
    assert len(request) == 1024
    await h.feed(command_update("inbox", f"use {ref} {request}", message_id=301))
    assert h.store.rows[0]["payload"]["caption"] == request


async def test_inbox_use_with_the_wrong_ref_answers_no_ready_file_and_writes_nothing(h, tmp_path, no_wait):
    drop_file(tmp_path, "a.csv")
    await h.feed(command_update("inbox", "use 000000 is A different from B", message_id=302))
    assert h.api.texts() == ["No ready file 000000 in workspace\\inbox\\drop: it changed, was used, or is still arriving. "
                             "Send /inbox again."] and not h.store.rows


async def test_inbox_use_with_a_ref_two_files_share_is_ambiguous_and_never_a_guess(h, tmp_path, no_wait, monkeypatch):
    drop_file(tmp_path, "a.csv")
    drop_file(tmp_path, "b.csv", b"other")
    monkeypatch.setattr(inbox_module, "drop_ref", lambda *args: "abcdef")
    await h.feed(command_update("inbox", "use abcdef do it", message_id=303))
    assert h.api.texts() == ["Two files share abcdef; send /inbox again."] and not h.store.rows


async def test_inbox_use_writes_one_drop_ingest_row_shaped_like_the_golden_and_answers_before_and_after(h, tmp_path, no_wait):
    data = bytes(range(256)) * 400
    path = drop_file(tmp_path, "drive/sales 2026.CSV", data)
    ref = drop_ref("drop/drive/sales 2026.CSV", len(data), NOON)
    await h.feed(command_update("inbox", f"use {ref} is the mean of A different from B", message_id=304))
    sha = hashlib.sha256(data).hexdigest()
    [row] = h.store.rows
    assert (row["kind"], row["run_id"], row["actor"], row["dedupe_key"]) == (
        "ingest", None, f"telegram:{OWNER_ID}", f"tg:{OWNER_ID}:304")
    golden = json.loads((ROOT / "contracts" / "golden" / "command_ingest_drop.v1.json").read_text(encoding="utf-8"))
    assert set(row["payload"]) == set(golden)
    assert row["payload"] == {
        "reply_to": {"chat_id": OWNER_ID, "message_id": 304}, "inbox_path": "drop/drive/sales 2026.CSV",
        "file_name": "sales 2026.CSV", "size_bytes": len(data), "sha256": sha, "media_type": "text/csv", "source": "drop",
        "tg_file_unique_id": None, "drop_mtime_ns": NOON, "project_id": None,
        "caption": "is the mean of A different from B"}
    Ingest.model_validate(row["payload"])
    assert h.api.texts() == [f"📥 Reading drop/drive/sales 2026.CSV ({fmt_bytes(len(data))})…",
                             f"📥 Using drop/drive/sales 2026.CSV ({fmt_bytes(len(data))})."]     # no hash prefix (M7 §16.31)
    assert not any(sha[:6] in text for text in h.api.texts())
    assert path.read_bytes() == data and no_wait == []                                  # `use` does not wait


@pytest.mark.parametrize("name,media", [("a.xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
                                         ("a.parquet", "application/vnd.apache.parquet"), ("a.tsv", "text/tab-separated-values"),
                                         ("a.bin", "application/octet-stream"), ("noext", "application/octet-stream")])
async def test_inbox_use_gives_the_media_type_of_the_suffix(h, tmp_path, no_wait, name, media):
    drop_file(tmp_path, name, b"x")
    await h.feed(command_update("inbox", f"use {drop_ref(f'drop/{name}', 1, NOON)} go", message_id=305))
    assert h.store.rows[0]["payload"]["media_type"] == media


async def test_inbox_use_adds_the_queued_warning_while_the_orchestrator_is_down(h, tmp_path, no_wait):
    h.store.ages["orchestrator"] = None
    drop_file(tmp_path, "a.csv", b"x")
    await h.feed(command_update("inbox", f"use {drop_ref('drop/a.csv', 1, NOON)} go", message_id=306))
    assert h.api.texts()[-1].endswith(f" ({fmt_bytes(1)}).\n" + QUEUED_NEVER)


async def test_inbox_use_of_a_file_changed_after_the_card_no_longer_matches_its_ref(h, tmp_path, no_wait):
    path = drop_file(tmp_path, "a.csv", b"x" * 10)
    old_ref = drop_ref("drop/a.csv", 10, NOON)
    path.write_bytes(b"y" * 10)                                                          # same size, new mtime
    os.utime(path, ns=(NOON + 5 * 10**9, NOON + 5 * 10**9))
    await h.feed(command_update("inbox", f"use {old_ref} go", message_id=307))
    assert h.api.texts() == [f"No ready file {old_ref} in workspace\\inbox\\drop: it changed, was used, or is still arriving. "
                             "Send /inbox again."] and not h.store.rows


async def test_inbox_use_of_a_file_changed_during_the_hash_writes_no_command(h, tmp_path, no_wait, monkeypatch):
    path = drop_file(tmp_path, "a.csv", b"x" * 100)
    real = inbox_module.hash_stream

    def grow_while_hashing(source):
        digest = real(source)
        with open(path, "ab") as f:
            f.write(b"late bytes")
        return digest

    monkeypatch.setattr(inbox_module, "hash_stream", grow_while_hashing)
    await h.feed(command_update("inbox", f"use {drop_ref('drop/a.csv', 100, NOON)} go", message_id=308))
    assert h.api.texts() == ["📥 Reading drop/a.csv (100 B)…", "drop/a.csv changed while it was read; send /inbox again."]
    assert not h.store.rows


async def test_inbox_use_never_hashes_through_a_link_that_replaced_the_file(h, tmp_path, no_wait, monkeypatch):
    drop_file(tmp_path, "a.csv", b"x" * 10)
    ref = drop_ref("drop/a.csv", 10, NOON)

    def refuse(path):
        raise UnsafeSource(path, "it is a link or lies under one")

    monkeypatch.setattr(inbox_module, "open_source", refuse)
    await h.feed(command_update("inbox", f"use {ref} go", message_id=309))
    assert h.api.texts()[-1] == "⚠️ Could not read drop/a.csv (it is a link, lies under one, or is not a regular file)."
    assert str(tmp_path) not in h.api.texts()[-1] and not h.store.rows


async def test_a_redelivered_inbox_use_inserts_one_row_and_sends_nothing_more(h, tmp_path, no_wait):
    drop_file(tmp_path, "a.csv", b"x" * 10)
    update = command_update("inbox", f"use {drop_ref('drop/a.csv', 10, NOON)} go", message_id=310)
    await h.feed(update)
    first = list(h.api.texts())
    h.store.used.add(("drop/a.csv", 10, NOON))                                          # what the real store now reports
    await h.feed(update)
    assert len(h.store.rows) == 1 and h.api.texts() == first and len(first) == 2


async def test_a_redelivery_that_reaches_the_insert_sends_no_using_reply(h, tmp_path, no_wait, monkeypatch):
    drop_file(tmp_path, "a.csv", b"x" * 10)

    async def never_seen(key):                                                          # the insert itself reports the repeat
        return False

    monkeypatch.setattr(h.store, "command_seen", never_seen)
    update = command_update("inbox", f"use {drop_ref('drop/a.csv', 10, NOON)} go", message_id=311)
    await h.feed(update)
    await h.feed(update)
    assert len(h.store.rows) == 1 and len([t for t in h.api.texts() if t.startswith("📥 Using")]) == 1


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
