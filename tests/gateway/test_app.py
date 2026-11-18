"""The gateway assembly (docs/contracts/M2a.md §9.2, §12): ``serve()`` against the fake Bot API and a throwaway database.

``DSA_DB_URL`` carries ``options='-c role=dsa_gateway'``, so every statement the process runs (the advisory lock, LISTEN, the
pool's work) runs as the gateway role. A clean stop is a real SIGINT (``signal.raise_signal``) once the gateway has started."""
import asyncio
import logging
import secrets
import signal

import psycopg
import pytest
from psycopg.types.json import Jsonb

from ds_agents import cli
from ds_agents.gateway import app as gateway_app
from ds_agents.gateway.app import LOST_DB, ServeExit, serve
from ds_agents.gateway.config import GatewayConfig
from ds_agents.gateway.store import PgGatewayStore
from tests.gateway.fakebot import OWNER_ID, STRANGER_ID, TOKEN, FakeBotApi, command_update, make_request, message_update

RUN = "run_01JG0000000000000000000001"
APPS = ["gateway", "dsa-gateway-lock", "dsa-gateway-listen"]


@pytest.fixture
def admin(pg_dsn, monkeypatch):
    monkeypatch.setenv("DSA_DB_URL", pg_dsn + " options='-c role=dsa_gateway'")
    monkeypatch.setattr(gateway_app, "PROBE_S", 0.2)
    monkeypatch.setattr(gateway_app, "PROBE_RETRY_S", 0.05)
    monkeypatch.setattr(gateway_app, "POLL_RETRY_S", 0.05)
    with psycopg.connect(pg_dsn, autocommit=True) as conn:
        yield conn


@pytest.fixture
def api():
    return FakeBotApi()


def config(tmp_path, owner=OWNER_ID):
    return GatewayConfig(bot_token=TOKEN, owner_id=owner, console_url=None, inbox=tmp_path,
                         tag_key=secrets.token_bytes(32))


def test_the_gateway_http_client_has_the_media_write_timeout(monkeypatch):
    monkeypatch.setenv("DSA_TELEGRAM_MEDIA_TIMEOUT_S", "123")
    request = gateway_app._request()
    assert request._client_kwargs["timeout"].write == 30           # the ordinary write timeout stays
    assert request._media_write_timeout == 123.0


async def until(condition, timeout=15.0):
    for _ in range(int(timeout / 0.05)):
        if condition():
            return
        await asyncio.sleep(0.05)
    raise AssertionError("the condition never held")


def start(api, cfg):
    return asyncio.create_task(serve(cfg, make_request=lambda: make_request(api)))


async def started(api, task):
    # the polling task is created right before "gateway started" is logged, after the outbox recovery: setMyCommands is too early
    await until(lambda: api.calls_to("getUpdates") or task.done())
    if task.done():
        task.result()


async def stop(task):
    """Idempotent and safe in a ``finally``: signals only a running serve() (a finished one has no handler), never raises."""
    if not task.done():
        signal.raise_signal(signal.SIGINT)
    await asyncio.wait_for(asyncio.wait([task]), 30)


def connections(admin):
    return admin.execute("SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
                         "AND application_name = ANY(%s)", (APPS,)).fetchone()[0]


def commands_with(admin, key):
    return admin.execute("SELECT count(*) FROM core.commands WHERE dedupe_key = %s", (key,)).fetchone()[0]


async def test_end_to_end_a_text_becomes_a_command_a_run_gets_a_card_an_outbox_row_is_sent_and_the_stop_is_clean(
        admin, api, tmp_path):
    task = start(api, config(tmp_path))
    try:
        await started(api, task)
        assert api.calls_to("deleteWebhook") == [{"drop_pending_updates": "false"}]          # a form value, as PTB posts it
        assert [c["command"] for c in api.commands][:2] == ["start", "help"]
        update = message_update("How many rows?", message_id=31)
        api.push(update)
        await until(lambda: commands_with(admin, f"tg:{OWNER_ID}:31") == 1)
        admin.execute("INSERT INTO core.runs (id, project_id, tier, status, title, request, origin, data_policy, "
                      "engines_profile) "
                      "VALUES (%s, 'chat', 'T0', 'created', 'How many rows?', %s, 'telegram', 'redacted', 'free-proxy')",
                      (RUN, Jsonb({"text": "How many rows?", "reply_to": {"chat_id": OWNER_ID, "message_id": 31},
                                   "actor": f"telegram:{OWNER_ID}"})))
        admin.execute("SELECT core.append_event(%s, 'run.created', 'system', %s)", (RUN, Jsonb({"tier": "T0"})))
        await until(lambda: any(t.startswith("⏳ How many rows?") for t in api.texts(OWNER_ID)))
        admin.execute("INSERT INTO core.outbox (dedupe_key, kind, side_effect, consumer, payload) "
                      "VALUES ('cmd:77', 'tg.send', 'L1', 'gateway', %s)", (Jsonb({"chat_id": OWNER_ID, "text": "a notice"}),))
        await until(lambda: "a notice" in api.texts(OWNER_ID))
        beat = admin.execute("SELECT detail FROM core.heartbeats WHERE service = 'gateway'").fetchone()[0]
        assert beat["mode"] == "owner" and set(beat["counters"]) == {"outbox_sent", "outbox_deferred", "outbox_dead"}
    finally:
        await stop(task)
    assert task.result() is None
    confirm = api.calls_to("getUpdates")[-1]
    assert (confirm["offset"], confirm["timeout"]) == (update["update_id"] + 1, 0)
    await until(lambda: connections(admin) == 0, timeout=5)


async def test_started_means_the_polling_loop_runs_even_when_the_outbox_recovery_is_slow(admin, api, tmp_path, monkeypatch):
    """The race behind the flaky tests: setMyCommands is answered BEFORE the outbox recovery and the polling task start."""
    from ds_agents.gateway.outbox_consumer import OutboxConsumer

    real, recovered = OutboxConsumer.recover, []

    async def slow(self):
        await asyncio.sleep(0.5)
        recovered.append(1)
        return await real(self)

    monkeypatch.setattr(OutboxConsumer, "recover", slow)
    task = start(api, config(tmp_path))
    try:
        await started(api, task)
        assert recovered == [1] and api.calls_to("getUpdates")
    finally:
        await stop(task)
    task.result()


async def test_another_gateway_holding_the_lock_exits_3_before_any_bot_api_call(admin, api, tmp_path, pg_dsn):
    with psycopg.connect(pg_dsn, autocommit=True) as holder:
        holder.execute("SELECT pg_advisory_lock(hashtextextended('dsa:gateway', 0))")
        with pytest.raises(ServeExit) as err:
            await serve(config(tmp_path), make_request=lambda: make_request(api))
    assert err.value.code == 3 and api.calls == []
    await until(lambda: connections(admin) == 0, timeout=5)


async def test_a_lost_database_sends_the_owner_one_direct_message_and_exits_70(admin, api, tmp_path):
    task = start(api, config(tmp_path))
    await started(api, task)
    admin.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE application_name = 'dsa-gateway-lock'")
    with pytest.raises(ServeExit) as err:
        await asyncio.wait_for(task, 30)
    assert err.value.code == 70 and api.texts(OWNER_ID).count(LOST_DB) == 1
    await until(lambda: connections(admin) == 0, timeout=5)


async def test_an_outage_that_drops_every_backend_tells_the_owner_once_and_exits_70(admin, api, tmp_path, monkeypatch):
    monkeypatch.setattr(gateway_app, "PROBE_S", 60)          # the probe is not what notices: another task dies first
    task = start(api, config(tmp_path))
    await started(api, task)
    admin.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE application_name = ANY(%s)", (APPS,))
    with pytest.raises(ServeExit) as err:
        await asyncio.wait_for(task, 30)
    assert err.value.code == 70 and api.texts(OWNER_ID).count(LOST_DB) == 1
    await until(lambda: connections(admin) == 0, timeout=5)


async def test_while_postgres_is_down_a_start_fails_before_any_bot_api_call(api, tmp_path, monkeypatch):
    monkeypatch.setenv("DSA_DB_URL", "host=127.0.0.1 port=1 dbname=dsa user=nobody connect_timeout=2")
    with pytest.raises(psycopg.OperationalError):
        await serve(config(tmp_path), make_request=lambda: make_request(api))
    assert api.calls == []                                       # so the lost-database message goes out once per outage


async def test_a_refused_token_exits_2(admin, tmp_path):
    other = FakeBotApi(token="1111111111:BBB_another-token_0123456789abcdefghij")
    with pytest.raises(ServeExit) as err:
        await serve(config(tmp_path), make_request=lambda: make_request(other))
    assert err.value.code == 2 and "DSA_TELEGRAM_BOT_TOKEN" in str(err.value) and TOKEN not in str(err.value)
    await until(lambda: connections(admin) == 0, timeout=5)


async def test_a_stale_previous_heartbeat_sends_back_and_its_announcements_carry_over(admin, api, tmp_path):
    detail = {"version": "0", "pid": 1, "started_at": "2026-11-05T00:00:00+00:00", "mode": "owner",
              "announced_down": ["orchestrator"]}
    admin.execute("INSERT INTO core.heartbeats (service, instance, beat_at, detail) "
                  "VALUES ('gateway', 'old:1', now() - interval '10 minutes', %s)", (Jsonb(detail),))
    task = start(api, config(tmp_path))
    try:
        await started(api, task)
        assert "🟢 The gateway is back (last heartbeat 10 min ago)." in api.texts(OWNER_ID)
        await until(lambda: admin.execute("SELECT count(*) FROM core.heartbeats WHERE service = 'gateway'").fetchone()[0] == 2)
        new = admin.execute("SELECT detail FROM core.heartbeats WHERE service = 'gateway' AND instance <> 'old:1'").fetchone()[0]
        assert new["announced_down"] == ["orchestrator"]
    finally:
        await stop(task)
    task.result()


async def test_setup_mode_answers_whoami_starts_no_consumer_and_beats_as_setup(admin, api, tmp_path):
    admin.execute("INSERT INTO core.outbox (dedupe_key, kind, side_effect, consumer, payload) "
                  "VALUES ('cmd:1', 'tg.send', 'L1', 'gateway', %s)", (Jsonb({"chat_id": OWNER_ID, "text": "never"}),))
    task = start(api, config(tmp_path, owner=None))
    try:
        await started(api, task)
        api.push(command_update("whoami", user_id=STRANGER_ID))
        await until(lambda: api.texts(STRANGER_ID))
        assert api.texts(STRANGER_ID)[0].startswith(f"Your Telegram user id is {STRANGER_ID}. Set DSA_TELEGRAM_ALLOWED_USER_ID")
        await asyncio.sleep(0.5)
        assert admin.execute("SELECT status FROM core.outbox").fetchone()[0] == "pending" and "never" not in api.texts()
        assert admin.execute("SELECT detail->>'mode' FROM core.heartbeats WHERE service = 'gateway'").fetchone()[0] == "setup"
    finally:
        await stop(task)
    task.result()


async def test_an_update_whose_handler_loses_the_database_stays_unconfirmed_and_the_next_gateway_records_it_once(
        admin, api, tmp_path, monkeypatch):
    real = PgGatewayStore.insert_command
    calls = {"n": 0}

    async def flaky(self, *args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise psycopg.OperationalError("server closed the connection unexpectedly")
        return await real(self, *args, **kwargs)

    monkeypatch.setattr(PgGatewayStore, "insert_command", flaky)
    update = message_update("lost once", message_id=41)
    api.push(update)
    task = start(api, config(tmp_path))
    with pytest.raises(ServeExit) as err:                    # a handler's lost database is a lost database: exit 70
        await asyncio.wait_for(task, 30)
    assert err.value.code == 70 and api.texts(OWNER_ID).count(LOST_DB) == 1
    assert all(c.get("offset") is None or c["offset"] <= update["update_id"] for c in api.calls_to("getUpdates"))
    second = start(api, config(tmp_path))
    key = f"tg:{OWNER_ID}:41"
    try:
        await started(api, second)
        await until(lambda: commands_with(admin, key) == 1)
    finally:
        await stop(second)
    second.result()
    assert commands_with(admin, key) == 1


async def test_another_handler_error_advances_the_offset_and_a_conflict_is_a_warning(admin, api, tmp_path, monkeypatch,
                                                                                    caplog):
    async def broken(self, *args, **kwargs):
        raise RuntimeError("a bug in the handler")

    monkeypatch.setattr(PgGatewayStore, "insert_command", broken)
    api.fail("getUpdates", "conflict")
    update = message_update("poison", message_id=51)
    api.push(update)
    with caplog.at_level(logging.WARNING, logger="ds_agents.gateway"):
        task = start(api, config(tmp_path))
        try:
            await started(api, task)
            await until(lambda: any(c.get("offset") == update["update_id"] + 1 for c in api.calls_to("getUpdates")))
            assert not task.done()
        finally:
            await stop(task)
        task.result()
    assert any("another poller uses this bot token" in r.message for r in caplog.records)
    assert any(r.levelno == logging.ERROR and "handler error" in r.message for r in caplog.records)


@pytest.mark.parametrize(("raised", "code"), [(ServeExit(3, "another gateway is running"), 3),
                                              (ServeExit(70, "the gateway lost its database connection"), 70),
                                              (RuntimeError("boom"), 1)])
def test_dsa_serve_gateway_maps_the_exits(monkeypatch, capsys, raised, code):
    import ds_agents.cli_serve as cli_serve

    async def fake_serve(_config):
        raise raised

    monkeypatch.setattr(cli_serve, "setup_logging", lambda service: None)
    monkeypatch.setattr(cli_serve, "serve", fake_serve)
    monkeypatch.setenv("DSA_TELEGRAM_BOT_TOKEN", TOKEN)
    assert cli.main(["serve", "gateway"]) == code
    if code != 1:
        assert str(raised) in capsys.readouterr().err


def test_dsa_serve_gateway_exits_2_without_a_token_naming_the_variable(monkeypatch, capsys):
    import ds_agents.cli_serve as cli_serve
    monkeypatch.setattr(cli_serve, "setup_logging", lambda service: None)
    monkeypatch.delenv("DSA_TELEGRAM_BOT_TOKEN", raising=False)
    assert cli.main(["serve", "gateway"]) == 2
    assert "DSA_TELEGRAM_BOT_TOKEN" in capsys.readouterr().err
