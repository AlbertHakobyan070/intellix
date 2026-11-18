"""The menu button, `/logout` and `/upload` (docs/contracts/M7.md sections 8.5, 8.7, 2.5, 6.3; M7-7's acceptance, section 13).

Every test drives the fake Bot API (`tests/gateway/fakebot.py`): no Bot API request, no real token, no network. `MenuBotApi`
adds the one method the fake lacks, `setChatMenuButton`. The `pg` tests run as `dsa_gateway` (`DSA_DB_URL` carries the role, as
tests/gateway/test_app.py does), the sign-ins of the red-team go through `tests/api/support.py`, and every date is read from the
database's `now()`, which a test cannot move."""
from __future__ import annotations

import asyncio
import json
import logging
import re
import signal
from dataclasses import replace
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlsplit

import httpx
import psycopg
import pytest
from telegram import Update
from telegram.error import InvalidToken
from telegram.ext import Application

from ds_agents.api import auth
from ds_agents.gateway import app as gateway_app
from ds_agents.gateway import menu
from ds_agents.gateway.handlers import COMMANDS, Deps, register
from tests.api.support import client_for, init_fields, pg_deps, sign_init_data
from tests.gateway.fakebot import OWNER_ID, STRANGER_ID, TOKEN, FakeBotApi, command_update, make_bot
from tests.gateway.test_app import config, start, started, stop, until  # config(): a fresh random tag key per call

URL = "https://console.example.invalid"
OTHER_USER = 7
LIVE = "SELECT count(*) FROM core.sessions WHERE user_id = %s AND NOT revoked AND expires_at > now()"
WAITERS = ("SELECT count(*) FROM pg_locks l JOIN pg_database d ON d.oid = l.database "
           "WHERE d.datname = current_database() AND l.locktype = 'advisory' AND NOT l.granted")


class MenuBotApi(FakeBotApi):
    """The fake Bot API with `setChatMenuButton`; `buttons` holds each call's chat and decoded button."""

    def __init__(self) -> None:
        super().__init__()
        self.buttons: list[tuple[int, dict]] = []

    async def _m_setChatMenuButton(self, params):
        self.buttons.append((params["chat_id"], json.loads(params["menu_button"])))
        return httpx.Response(200, json={"ok": True, "result": True})


async def direct(step) -> bool:
    """The outage wrapper's shape (`_Outage.run` with its stop event bound) without its waits: one try."""
    await step()
    return True


# --- the menu button (section 8.5) ------------------------------------------------------------------------------------


async def test_with_a_console_url_the_owners_chat_gets_the_web_app_button():
    api, counters = MenuBotApi(), {}
    assert await menu.install(make_bot(api), OWNER_ID, URL, direct, counters) is True
    assert api.buttons == [(OWNER_ID, {"type": "web_app", "text": "DS Agents", "web_app": {"url": URL + "/"}})]
    assert counters == {} and not api.calls_to("sendMessage")


async def test_without_a_console_url_the_owners_chat_gets_the_default_button_which_clears_a_stale_one():
    api, counters = MenuBotApi(), {}
    assert await menu.install(make_bot(api), OWNER_ID, None, direct, counters) is True
    assert api.buttons == [(OWNER_ID, {"type": "default"})]                # per chat, never global: the chat id is sent
    assert counters == {} and not api.calls_to("sendMessage")


async def test_a_failure_is_one_warning_one_dm_and_one_count_and_the_reason_holds_no_token_and_no_url(caplog):
    caplog.set_level(logging.DEBUG)
    api, counters = MenuBotApi(), {}
    api.fail("setChatMenuButton", "bad_request", description=f"web app {URL}/ refused for bot{TOKEN}")
    assert await menu.install(make_bot(api), OWNER_ID, URL, direct, counters) is True       # the gateway starts anyway
    (text,) = api.texts(OWNER_ID)
    assert text.startswith("Could not set the console button: BadRequest")
    assert counters == {"menu_button_failed": 1}
    warnings = [r for r in caplog.records if r.name == "ds_agents.gateway" and r.levelno == logging.WARNING]
    assert len(warnings) == 1 and "console button" in warnings[0].getMessage()
    for told in (text, *(r.getMessage() for r in caplog.records if r.name.startswith("ds_agents"))):
        assert TOKEN not in told and "console.example.invalid" not in told


def told_by_ds_agents(api: FakeBotApi, caplog) -> list[str]:
    """Every DM and every `ds_agents` log line, lower-cased: PTB capitalizes a BadRequest's text, which lower-cases the
    rest, so a token or a URL that slipped through is only found without regard to case."""
    return [t.lower() for t in (*api.texts(), *(r.getMessage() for r in caplog.records if r.name.startswith("ds_agents")))]


MIXED = "https://Console.Example.invalid/App"                              # a console URL configured with capitals
REDACTED = "[redacted:DSA_TELEGRAM_BOT_TOKEN]"


@pytest.mark.parametrize("kind", ["bad_request", "forbidden"])
@pytest.mark.parametrize(("description", "shown"), [
    (f"web app {MIXED}/ refused for bot{TOKEN} at {MIXED.upper()}", (f"refused for bot{REDACTED}", "[console url]")),
    (f"refused for /bot{TOKEN.replace(':', '%3A')}/setChatMenuButton", (REDACTED,)),   # the path, its colon percent-encoded
    (f"refused for {TOKEN.partition(':')[2]}", (REDACTED,)),                          # the token's secret half alone
    ("web app host Console.Example.invalid is not allowed", ("[console url]",)),       # the host without its scheme
    ("http://Console.Example.invalid/ must be https", ("[console url]",)),             # the host under another scheme
], ids=["whole", "colon-encoded", "secret-half", "host", "http-host"])
async def test_the_reason_holds_no_token_and_no_url_whatever_case_telegrams_text_arrives_in(caplog, kind, description, shown):
    caplog.set_level(logging.DEBUG)
    api, counters = MenuBotApi(), {}
    api.fail("setChatMenuButton", kind, description=description)
    assert await menu.install(make_bot(api), OWNER_ID, MIXED, direct, counters) is True
    (text,) = api.texts(OWNER_ID)
    assert all(part in text for part in shown)
    told = told_by_ds_agents(api, caplog)
    assert len(told) >= 2                                                   # the DM and the warning at least
    for line in told:
        assert TOKEN.lower() not in line and TOKEN.split(":")[1].lower() not in line
        assert "console.example.invalid" not in line


async def test_a_console_url_that_urlsplit_refuses_still_gets_a_redacted_reason():
    odd = "https://[odd.example.invalid"                                    # config.py:71 accepts it; urlsplit raises on it
    api, counters = MenuBotApi(), {}
    api.fail("setChatMenuButton", "bad_request", description="web app host [odd.example.invalid is not allowed")
    assert await menu.install(make_bot(api), OWNER_ID, odd, direct, counters) is True
    (text,) = api.texts(OWNER_ID)
    assert "[console url]" in text and "odd.example.invalid" not in text.lower() and counters == {"menu_button_failed": 1}


async def test_a_failure_whose_dm_fails_too_is_still_counted_and_logged(caplog):
    caplog.set_level(logging.DEBUG)
    api, counters = MenuBotApi(), {}
    api.fail("setChatMenuButton", "forbidden")
    api.fail("sendMessage", "forbidden", description=f"refused for bot{TOKEN} with a detail-of-telegrams")
    assert await menu.install(make_bot(api), OWNER_ID, URL, direct, counters) is True
    assert counters == {"menu_button_failed": 1} and len(api.calls_to("sendMessage")) == 1
    assert "could not send the console button's failure: Forbidden" in caplog.text
    for line in (r.getMessage().lower() for r in caplog.records if r.name.startswith("ds_agents")):
        assert "detail-of-telegrams" not in line                           # the class only: Telegram's text is not logged
        assert TOKEN.split(":")[1].lower() not in line


async def test_the_call_runs_under_the_outage_wrapper_a_transient_failure_is_retried_and_is_not_a_failure(monkeypatch):
    monkeypatch.setattr(gateway_app, "retry_delay_s", lambda n: 0.01)
    api, counters, outage, stopping = MenuBotApi(), {}, gateway_app._Outage(), asyncio.Event()
    api.fail("setChatMenuButton", "network", times=2)
    assert await menu.install(make_bot(api), OWNER_ID, URL, lambda step: outage.run(step, stopping), counters) is True
    assert len(api.calls_to("setChatMenuButton")) == 3 and len(api.buttons) == 1
    assert counters == {} and not api.calls_to("sendMessage")


async def test_a_stop_while_the_wrapper_waits_ends_the_start_and_a_refused_token_is_not_swallowed():
    async def stopped(step) -> bool:
        return False

    api, counters = MenuBotApi(), {}
    assert await menu.install(make_bot(api), OWNER_ID, URL, stopped, counters) is False
    api.fail("setChatMenuButton", "unauthorized")
    with pytest.raises(InvalidToken):                                      # serve() turns it into exit 2, as for the others
        await menu.install(make_bot(api), OWNER_ID, URL, direct, counters)
    assert counters == {} and not api.calls_to("sendMessage")


@pytest.fixture
def admin(pg_dsn, monkeypatch):
    monkeypatch.setenv("DSA_DB_URL", pg_dsn + " options='-c role=dsa_gateway'")
    with psycopg.connect(pg_dsn, autocommit=True) as conn:
        yield conn


async def heartbeat(admin) -> dict:
    """The gateway's first beat's detail (it is written once the tasks run, after "started")."""
    sql = "SELECT detail FROM core.heartbeats WHERE service = 'gateway'"
    await until(lambda: admin.execute(sql).fetchone() is not None)
    return admin.execute(sql).fetchone()[0]


async def test_serve_sets_the_button_at_every_start_right_after_the_commands(admin, tmp_path):
    api = MenuBotApi()
    task = start(api, replace(config(tmp_path), console_url=URL))
    try:
        await started(api, task)
        names = [name for name, _ in api.calls]
        assert names.index("setChatMenuButton") == names.index("setMyCommands") + 1
        assert api.buttons == [(OWNER_ID, {"type": "web_app", "text": "DS Agents", "web_app": {"url": URL + "/"}})]
        beat = await heartbeat(admin)
        assert "menu_button_failed" not in beat["counters"]
    finally:
        await stop(task)
    task.result()


async def test_serve_without_a_url_sets_the_default_button_and_a_failure_is_in_the_heartbeats_counters(admin, tmp_path):
    api = MenuBotApi()
    api.fail("setChatMenuButton", "bad_request", description="chat not found")
    task = start(api, config(tmp_path))
    try:
        await started(api, task)
        assert json.loads(api.calls_to("setChatMenuButton")[0]["menu_button"]) == {"type": "default"}
        assert [t for t in api.texts(OWNER_ID) if "console button" in t] == [
            "Could not set the console button: BadRequest: Chat not found"]
        beat = await heartbeat(admin)
        assert beat["counters"]["menu_button_failed"] == 1
        assert set(beat["counters"]) == {"menu_button_failed", "outbox_sent", "outbox_deferred", "outbox_dead"}
    finally:
        await stop(task)
    task.result()


async def test_serve_waits_a_telegram_incident_out_at_the_button_call_and_counts_no_failure(admin, tmp_path, monkeypatch):
    """Section 8.5's "under the same outage wrapper", at the place it is wired: a network error is retried, not a refusal."""
    monkeypatch.setattr(gateway_app, "retry_delay_s", lambda n: 0.01)
    api = MenuBotApi()
    api.fail("setChatMenuButton", "network", times=2)
    task = start(api, replace(config(tmp_path), console_url=URL))
    try:
        await started(api, task)
        assert len(api.calls_to("setChatMenuButton")) == 3 and len(api.buttons) == 1
        assert not [t for t in api.texts() if "console button" in t]
        beat = await heartbeat(admin)
        assert "menu_button_failed" not in beat["counters"]
    finally:
        await stop(task)
    task.result()


async def test_a_stop_while_serve_waits_at_the_button_call_ends_the_start(admin, tmp_path, monkeypatch, caplog):
    """The wrapper is serve()'s own, with serve()'s stop event: a SIGINT during the wait ends the start at once."""
    caplog.set_level(logging.INFO, logger="ds_agents.gateway")
    monkeypatch.setattr(gateway_app, "retry_delay_s", lambda n: 20)
    api = MenuBotApi()
    api.fail("setChatMenuButton", "network", times=1000)
    task = start(api, replace(config(tmp_path), console_url=URL))
    try:
        await until(lambda: api.calls_to("setChatMenuButton") or task.done())
        await asyncio.sleep(0.2)                                            # the wrapper is in its wait
        assert not task.done()
        signal.raise_signal(signal.SIGINT)
        await asyncio.wait([task], timeout=5)
        assert task.done(), "the stop did not end the wait at the menu-button call"
        task.result()                                                       # a clean return, no error
        assert len(api.calls_to("setChatMenuButton")) == 1 and not api.calls_to("getUpdates")
        assert not api.calls_to("sendMessage")
        assert "gateway started" not in caplog.text                         # the start ended there: no recovery, no tasks
    finally:
        if not task.done():
            task.cancel()
            await asyncio.wait([task], timeout=30)


async def test_setup_mode_has_no_owner_chat_and_sets_no_button(admin, tmp_path):
    api = MenuBotApi()
    task = start(api, replace(config(tmp_path, owner=None), console_url=URL))
    try:
        await started(api, task)
        assert not api.calls_to("setChatMenuButton")
    finally:
        await stop(task)
    task.result()


# --- the chat commands: a real PTB Application over the fake, the real registration ----------------------------------------


@pytest.fixture
async def chat(tmp_path):
    made = []

    async def make(console_url: str | None = URL, owner_id: int | None = OWNER_ID) -> tuple[FakeBotApi, Application]:
        api = FakeBotApi()
        cfg = replace(config(tmp_path, owner=owner_id), console_url=console_url)
        app = Application.builder().bot(make_bot(api)).updater(None).build()
        register(app, Deps(config=cfg, store=None, status=None))           # neither command reads the store
        await app.initialize()
        api.calls.clear()
        made.append(app)
        return api, app

    yield make
    for app in made:
        await app.shutdown()


async def feed(app: Application, update: dict) -> None:
    await app.process_update(Update.de_json(update, app.bot))


def test_both_commands_are_in_the_list_with_a_handler_each():
    names = [c.command for c in COMMANDS]
    assert "logout" in names and "upload" in names
    assert [name for name, _ in menu.commands(config(None, owner=1))] == [
        "logout", "upload"]                                                # M4b-D16: the guide lists no command without one


def test_the_deep_link_builder_is_section_6_3s():
    assert menu.deep_link(URL, "/upload?project=chat") == URL + "/?r=%2Fupload%3Fproject%3Dchat"
    assert menu.deep_link(URL, "/run/run_01/gate/g 1") == URL + "/?r=%2Frun%2Frun_01%2Fgate%2Fg%201"


# --- /upload (section 8.7; F2-11) -------------------------------------------------------------------------------------


async def test_upload_without_a_console_url_says_so_and_reads_no_database(chat):
    api, app = await chat(console_url=None)                                # DSA_DB_URL is unset: a read would raise
    await feed(app, command_update("upload"))
    (sent,) = api.calls_to("sendMessage")
    assert sent["text"] == "The console is not set up (DS_WEBAPP_PUBLIC_URL)." and "reply_markup" not in sent
    assert sent["chat_id"] == OWNER_ID


async def test_upload_with_a_console_url_sends_a_web_app_button_to_the_default_projects_upload_route(chat, admin):
    api, app = await chat()
    await feed(app, command_update("upload"))
    (sent,) = api.calls_to("sendMessage")
    assert sent["text"] == "Send a large file through the console (its size limit is shown there):"
    assert not re.search(r"[0-9]", sent["text"])                           # F2-11: the reply names no number
    ((button,),) = sent["reply_markup"]["inline_keyboard"]
    assert set(button) == {"text", "web_app"} and not re.search(r"[0-9]", button["text"])
    url = button["web_app"]["url"]
    assert url == URL + "/?r=%2Fupload%3Fproject%3Dchat"                   # 0012 seeds projects.default as "chat"
    assert parse_qs(urlsplit(url).query) == {"r": ["/upload?project=chat"]}


async def test_upload_reads_the_default_project_at_each_call(chat, admin):
    admin.execute("UPDATE core.settings SET value = '\"thesis-2\"'::jsonb WHERE key = 'projects.default'")
    api, app = await chat()
    await feed(app, command_update("upload"))
    url = api.calls_to("sendMessage")[0]["reply_markup"]["inline_keyboard"][0][0]["web_app"]["url"]
    assert parse_qs(urlsplit(url).query) == {"r": ["/upload?project=thesis-2"]}


async def test_upload_quotes_the_project_id_so_it_stays_one_parameter_of_one_route(chat, admin):
    """core.settings is free jsonb: an id with reserved characters must not become a second parameter or a fragment."""
    admin.execute("UPDATE core.settings SET value = %s::jsonb WHERE key = 'projects.default'", (json.dumps("a&b=c#d e"),))
    api, app = await chat()
    await feed(app, command_update("upload"))
    url = api.calls_to("sendMessage")[0]["reply_markup"]["inline_keyboard"][0][0]["web_app"]["url"]
    assert url == URL + "/?r=%2Fupload%3Fproject%3Da%2526b%253Dc%2523d%2520e"
    assert urlsplit(url).fragment == ""
    assert parse_qs(urlsplit(url).query) == {"r": ["/upload?project=a%26b%3Dc%23d%20e"]}      # one key, r
    route = urlsplit(parse_qs(urlsplit(url).query)["r"][0])                 # as the console reads the route
    assert route.path == "/upload" and route.fragment == "" and parse_qs(route.query) == {"project": ["a&b=c#d e"]}


async def test_upload_with_no_default_project_says_so_and_sends_no_button(chat, admin):
    admin.execute("DELETE FROM core.settings WHERE key = 'projects.default'")
    api, app = await chat()
    await feed(app, command_update("upload"))
    (sent,) = api.calls_to("sendMessage")
    assert sent["text"] == "⚠️ The setting projects.default is not set to a project id." and "reply_markup" not in sent


async def test_a_strangers_upload_and_logout_are_dropped(chat, admin):
    admin.execute("INSERT INTO core.sessions (token_sha256, user_id, expires_at) VALUES ('a', %s, now() + interval '1 hour'), "
                  "('b', %s, now() + interval '1 hour')", (OWNER_ID, STRANGER_ID))
    api, app = await chat()
    for name in ("upload", "logout"):
        await feed(app, command_update(name, user_id=STRANGER_ID))
    assert not api.calls
    assert admin.execute("SELECT count(*) FROM core.sessions WHERE revoked OR revoked_at IS NOT NULL").fetchone() == (0,)


# --- /logout (sections 8.7, 2.5; FC-7, S2-5, C3-3) --------------------------------------------------------------------


def db_epoch(conn: psycopg.Connection) -> int:
    """The database clock in whole Unix seconds (the host's clock plays no part)."""
    return conn.execute("SELECT floor(extract(epoch FROM now()))::bigint").fetchone()[0]


def add_session(conn: psycopg.Connection, name: str, *, user: int = OWNER_ID, life_s: int = 3600, revoked: bool = False,
                age_s: int = 0) -> None:
    conn.execute("INSERT INTO core.sessions (token_sha256, user_id, created_at, expires_at, revoked) "
                 "VALUES (%s, %s, now() - %s * interval '1 second', now() + %s * interval '1 second', %s)",
                 (name, user, age_s, life_s, revoked))


def sessions(conn: psycopg.Connection) -> dict[str, tuple[bool, datetime | None]]:
    return {name: (revoked, at) for name, revoked, at in
            conn.execute("SELECT token_sha256, revoked, revoked_at FROM core.sessions").fetchall()}


def test_the_lock_is_the_sign_ins_own_statement_and_the_updates_are_section_2_5s():
    assert menu.SQL_LOCK == auth.SQL_LOCK == "SELECT pg_advisory_xact_lock(hashtextextended('dsa:sessions', 0))"
    set_ = "UPDATE core.sessions SET revoked = true, revoked_at = greatest(now(), to_timestamp(%(date)s)) "
    assert menu.SQL_LOGOUT_LIVE == set_ + "WHERE user_id = %(owner)s AND NOT revoked AND expires_at > now()"
    assert menu.SQL_LOGOUT_MARK == set_ + ("WHERE user_id = %(owner)s AND created_at = "
                                           "(SELECT max(created_at) FROM core.sessions WHERE user_id = %(owner)s)")


async def test_logout_revokes_live_sessions_only_and_replies_their_count(chat, admin):
    add_session(admin, "live-1")
    add_session(admin, "live-2", age_s=50)
    add_session(admin, "expired", life_s=-1)
    add_session(admin, "revoked-before", revoked=True)
    add_session(admin, "another-users", user=OTHER_USER)
    before = admin.execute("SELECT now()").fetchone()[0]
    api, app = await chat()
    await feed(app, command_update("logout", date=db_epoch(admin) - 500))   # Telegram's clock behind the database's
    assert api.texts(OWNER_ID) == ["Signed out of 2 console sessions."]
    got = sessions(admin)
    after = admin.execute("SELECT now()").fetchone()[0]
    for name in ("live-1", "live-2"):
        revoked, at = got[name]
        assert revoked is True and before <= at <= after                    # the later of the two is now()
    assert got["expired"] == (False, None) and got["revoked-before"] == (True, None)
    assert got["another-users"] == (False, None)
    assert admin.execute(LIVE, (OWNER_ID,)).fetchone() == (0,) and admin.execute(LIVE, (OTHER_USER,)).fetchone() == (1,)


async def test_logout_sets_revoked_at_to_the_messages_date_when_that_is_later_than_now(chat, admin):
    add_session(admin, "live-1")
    add_session(admin, "live-2")
    add_session(admin, "expired", life_s=-1)
    date = db_epoch(admin) + 120                                            # Telegram's clock 120 s ahead
    api, app = await chat()
    await feed(app, command_update("logout", date=date))
    assert api.texts(OWNER_ID) == ["Signed out of 2 console sessions."]
    got = sessions(admin)
    assert got["live-1"] == got["live-2"] == (True, datetime.fromtimestamp(date, UTC))
    assert got["expired"] == (False, None)                                  # a live one was revoked: no second statement


async def test_logout_with_no_live_session_still_marks_the_owners_newest_row(chat, admin):
    add_session(admin, "old", life_s=-1, age_s=900)
    add_session(admin, "newest", life_s=-1, age_s=10)
    add_session(admin, "another-users-newer", user=OTHER_USER, life_s=-1)
    date = db_epoch(admin) + 120
    api, app = await chat()
    await feed(app, command_update("logout", date=date))
    assert api.texts(OWNER_ID) == ["Signed out of 0 console sessions."]     # n is the first statement's row count
    assert sessions(admin) == {"old": (False, None), "newest": (True, datetime.fromtimestamp(date, UTC)),
                               "another-users-newer": (False, None)}       # S2-5: the mark lands


async def test_logout_before_any_sign_in_marks_nothing_and_still_answers(chat, admin):
    add_session(admin, "another-users", user=OTHER_USER)
    api, app = await chat()
    await feed(app, command_update("logout", date=db_epoch(admin)))
    assert api.texts(OWNER_ID) == ["Signed out of 0 console sessions."]
    assert sessions(admin) == {"another-users": (False, None)}


async def test_logout_takes_the_sign_ins_lock_before_it_updates_anything(chat, admin, pg_dsn):
    """FC-7: while another transaction holds section 2.4 step 5's lock, `/logout` waits and has revoked nothing."""
    add_session(admin, "live")
    api, app = await chat()
    with psycopg.connect(pg_dsn) as holder:                                # the sign-in's transaction, lock first
        holder.execute(auth.SQL_LOCK)
        task = asyncio.create_task(feed(app, command_update("logout", date=db_epoch(admin))))
        for _ in range(200):
            if admin.execute(WAITERS).fetchone() == (1,):
                break
            await asyncio.sleep(0.05)
        else:
            raise AssertionError("/logout never came to wait for the sessions lock")
        assert sessions(admin) == {"live": (False, None)} and not api.calls and not task.done()
        add_session(holder, "minted-meanwhile")                            # step 8's insert, committed with the lock's release
    await asyncio.wait_for(task, 30)
    assert api.texts(OWNER_ID) == ["Signed out of 2 console sessions."]     # it revokes that session too
    assert admin.execute(LIVE, (OWNER_ID,)).fetchone() == (0,)


LOGOUT_BACKEND = ("SELECT pid, wait_event_type FROM pg_stat_activity "
                  "WHERE datname = current_database() AND application_name = 'dsa-gateway-logout'")
ADVISORY_HELD = "SELECT count(*) FROM pg_locks WHERE pid = %s AND locktype = 'advisory' AND granted"


async def test_logout_holds_the_lock_until_its_updates_commit_one_transaction(chat, admin, pg_dsn):
    """FC-7's other half: the lock and the updates are one transaction. While `/logout`'s first UPDATE waits for a row
    another transaction holds, its advisory lock is still granted, so no sign-in can read the mark and insert between the
    lock and the commit; on an autocommit connection the lock would be gone as soon as its own statement ended."""
    add_session(admin, "live")
    api, app = await chat()
    with psycopg.connect(pg_dsn) as holder:
        holder.execute("SELECT 1 FROM core.sessions WHERE token_sha256 = 'live' FOR UPDATE")
        task = asyncio.create_task(feed(app, command_update("logout", date=db_epoch(admin))))
        for _ in range(200):
            backend = admin.execute(LOGOUT_BACKEND).fetchone()
            if backend is not None and backend[1] == "Lock":               # the UPDATE waits for the held row
                break
            await asyncio.sleep(0.05)
        else:
            raise AssertionError("/logout never came to wait for the held session row")
        assert admin.execute(ADVISORY_HELD, (backend[0],)).fetchone() == (1,)     # still held: not yet committed
        assert sessions(admin) == {"live": (False, None)} and not api.calls and not task.done()
    await asyncio.wait_for(task, 30)
    assert api.texts(OWNER_ID) == ["Signed out of 1 console sessions."]
    assert admin.execute(LIVE, (OWNER_ID,)).fetchone() == (0,)


async def test_logout_mark_uses_telegram_date(chat, admin, pg_dsn):
    """Red-team (C3-3): Telegram's clock is 120 s ahead of the database's. After `/logout` with the message dated
    `now() + 120 s`, an initData dated 30 s before the message is 401 `expired` and one dated 2 s after it is 201; with
    the mark at the database's `now()` the first would mint a session again."""
    api, app = await chat()

    async def sign_in(client, auth_date: int) -> tuple[int, str | None]:
        r = await client.post("/api/session", headers={"Authorization": "tma " + sign_init_data(init_fields(auth_date))})
        body = await r.json()
        return r.status, None if r.status == 201 else body["error"]["code"]

    async with pg_deps(pg_dsn) as deps, client_for(deps) as client:
        date = db_epoch(admin) + 120
        assert await sign_in(client, date - 30) == (201, None)              # before /logout that initData is good
        await feed(app, command_update("logout", date=date))
        assert api.texts(OWNER_ID) == ["Signed out of 1 console sessions."]
        assert await sign_in(client, date - 30) == (401, "expired")
        assert await sign_in(client, date) == (401, "expired")              # not later than the mark
        assert await sign_in(client, date + 2) == (201, None)
        assert admin.execute(LIVE, (OWNER_ID,)).fetchone() == (1,)
