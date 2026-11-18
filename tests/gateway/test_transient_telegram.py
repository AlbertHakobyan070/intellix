"""B-46: a transient Telegram error (RetryAfter, NetworkError, TimedOut) is waited out, never an exit of the gateway.

The polling loop and the startup retry run against fake PTB objects (no database, no network); the waits are patched.
One test drives ``serve()`` against the fake Bot API on the throwaway database."""
import asyncio
import logging
import secrets
import signal
from types import SimpleNamespace

import psycopg
import pytest
from telegram.error import BadRequest, Forbidden, InvalidToken, NetworkError, RetryAfter, TelegramError, TimedOut

from ds_agents.gateway import app as gateway_app
from ds_agents.gateway.app import ServeExit, _Outage, _poll, serve
from ds_agents.gateway.config import GatewayConfig
from tests.gateway.fakebot import OWNER_ID, TOKEN, FakeBotApi, make_request

LOG = "ds_agents.gateway"


@pytest.fixture
def waits(monkeypatch):
    """Patches ``_pause``: records the wait, returns at once."""
    seen: list[float] = []

    async def pause(_stopping, seconds):
        seen.append(seconds)
        await asyncio.sleep(0)

    monkeypatch.setattr(gateway_app, "_pause", pause)
    return seen


def flaky(*errors):
    """An async callable that raises each error once, then returns."""
    left, calls = list(errors), []

    async def step():
        calls.append(1)
        if left:
            raise left.pop(0)

    step.calls = calls
    return step


# --- the polling loop ---------------------------------------------------------------------------------------------------

async def test_a_poll_retry_after_pauses_exactly_that_long_and_confirms_the_update_once(waits, caplog):
    update = SimpleNamespace(update_id=7)
    calls, processed = [], []
    stopping = asyncio.Event()

    async def get_updates(offset=None, **_kw):
        calls.append(offset)
        if len(calls) == 1:
            raise RetryAfter(5)
        if len(calls) == 2:
            return [update]
        return []                                        # the confirming call after the stop

    async def process_update(u):
        processed.append(u)
        stopping.set()

    app = SimpleNamespace(bot=SimpleNamespace(get_updates=get_updates), process_update=process_update)
    with caplog.at_level(logging.WARNING, logger=LOG):
        await asyncio.wait_for(_poll(app, SimpleNamespace(fatal=None), stopping), 5)
    assert waits == [5] and processed == [update]
    assert calls == [None, None, 8]                      # the failed poll confirmed nothing; 8 confirmed once at the end
    assert any("RetryAfter" in r.message and "5" in r.message for r in caplog.records if r.levelno == logging.WARNING)


# --- the startup retry --------------------------------------------------------------------------------------------------

async def test_startup_errors_are_retried_with_the_right_waits(waits, caplog):
    step = flaky(RetryAfter(5), NetworkError("Bad Gateway"), NetworkError("Bad Gateway"), TimedOut())
    with caplog.at_level(logging.WARNING, logger=LOG):
        assert await _Outage().run(step, asyncio.Event()) is True
    assert len(step.calls) == 5
    assert waits == [5, 5, 15, 45]                       # RetryAfter as told, then min(300, 5 * 3^(n-1)) by the failure count
    warned = [r.message for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warned) == 4 and "RetryAfter" in warned[0] and "NetworkError" in warned[1] and "TimedOut" in warned[3]


async def test_an_invalid_token_and_other_errors_are_not_retried(waits):
    with pytest.raises(InvalidToken):
        await _Outage().run(flaky(InvalidToken("no")), asyncio.Event())
    with pytest.raises(RuntimeError):
        await _Outage().run(flaky(RuntimeError("bug")), asyncio.Event())
    assert waits == []


async def test_a_bad_request_at_startup_propagates_without_a_wait(waits):
    with pytest.raises(BadRequest):
        await _Outage().run(flaky(BadRequest("x")), asyncio.Event())
    assert waits == []


async def test_a_non_json_reply_is_a_transient_error_but_a_subclass_is_not(waits):
    """PTB raises a bare TelegramError('Invalid server response') for a 2xx body that is not JSON (captive portal, proxy)."""
    step = flaky(TelegramError("Invalid server response"))
    assert await _Outage().run(step, asyncio.Event()) is True and waits == [5]
    with pytest.raises(Forbidden):
        await _Outage().run(flaky(Forbidden("x")), asyncio.Event())
    update, calls, stopping = SimpleNamespace(update_id=7), [], asyncio.Event()

    async def get_updates(offset=None, **_kw):
        calls.append(offset)
        if len(calls) == 1:
            raise TelegramError("Invalid server response")
        stopping.set()
        return [update] if len(calls) == 2 else []

    async def process_update(_u):
        pass

    app = SimpleNamespace(bot=SimpleNamespace(get_updates=get_updates), process_update=process_update)
    await asyncio.wait_for(_poll(app, SimpleNamespace(fatal=None), stopping), 5)
    assert waits[1:] == [gateway_app.POLL_RETRY_S] and calls[0] is None


async def test_a_stop_during_a_startup_backoff_ends_promptly():
    stopping = asyncio.Event()
    step = flaky(NetworkError("Bad Gateway"))
    task = asyncio.create_task(_Outage().run(step, stopping))
    await asyncio.sleep(0.05)                            # inside the 5 s backoff
    stopping.set()
    assert await asyncio.wait_for(task, 1) is False and len(step.calls) == 1


async def test_after_fifteen_minutes_of_waiting_one_error_is_logged(waits, caplog):
    step = flaky(*[NetworkError("Bad Gateway")] * 12)    # 5 + 15 + 45 + 135 + 300 * 8 > 900 s
    with caplog.at_level(logging.WARNING, logger=LOG):
        assert await _Outage().run(step, asyncio.Event()) is True
    errors = [r.message for r in caplog.records if r.levelno == logging.ERROR]
    assert len(errors) == 1 and "Telegram unreachable since" in errors[0]


# --- serve() --------------------------------------------------------------------------------------------------------

@pytest.fixture
def serving(pg_dsn, monkeypatch):
    monkeypatch.setenv("DSA_DB_URL", pg_dsn + " options='-c role=dsa_gateway'")
    monkeypatch.setattr(gateway_app, "PROBE_S", 0.2)
    with psycopg.connect(pg_dsn, autocommit=True) as conn:
        yield conn


def cfg(tmp_path):
    return GatewayConfig(bot_token=TOKEN, owner_id=OWNER_ID, console_url=None, inbox=tmp_path,
                         tag_key=secrets.token_bytes(32))


async def test_serve_starts_after_a_telegram_incident_at_startup(serving, tmp_path, waits, caplog):
    api = FakeBotApi()
    api.fail("getMe", "retry_after", retry_after=5)
    api.fail("getMe", "network")
    api.fail("getMe", "timeout")
    api.fail("deleteWebhook", "network")
    api.fail("setMyCommands", "retry_after", retry_after=7)
    with caplog.at_level(logging.INFO, logger=LOG):
        task = asyncio.create_task(serve(cfg(tmp_path), make_request=lambda: make_request(api)))
        try:
            for _ in range(300):                         # the polling task is created right before "gateway started" is logged
                if api.calls_to("getUpdates") or task.done():
                    break
                await asyncio.sleep(0.05)
            assert not task.done(), task.result() if task.done() else None
            assert any("gateway started" in r.message for r in caplog.records)
        finally:
            if not task.done():                          # a finished serve() has no handler: the signal would hit the runner
                signal.raise_signal(signal.SIGINT)       # a failed assertion still stops serve()
            await asyncio.wait_for(asyncio.wait([task]), 30)
        task.result()
    assert waits[:5] == [5, 5, 15, 5, 7]                 # getMe: RetryAfter, then the backoff; then deleteWebhook; setMyCommands


async def test_close_also_shuts_the_bots_requests_down_when_initialize_never_finished():
    """PTB's Application.shutdown is a no-op before initialize finished; Bot.shutdown closes the httpx clients."""
    done = []

    async def mark(name):
        done.append(name)

    app = SimpleNamespace(shutdown=lambda: mark("app"), bot=SimpleNamespace(shutdown=lambda: mark("bot")))
    await gateway_app._close(app, False, None, ())
    assert done == ["app", "bot"]


async def test_serve_still_exits_2_for_a_refused_token(serving, tmp_path):
    other = FakeBotApi(token="1111111111:BBB_another-token_0123456789abcdefghij")
    with pytest.raises(ServeExit) as err:
        await serve(cfg(tmp_path), make_request=lambda: make_request(other))
    assert err.value.code == 2
