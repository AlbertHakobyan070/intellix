"""The gateway process (docs/contracts/M2a.md §9.2): ``serve(config)``, run by ``dsa serve gateway`` (``cli_serve.py``).

Contract:
- One gateway at a time: a dedicated autocommit connection holds ``pg_try_advisory_lock(hashtextextended('dsa:gateway', 0))``
  (refused: ``ServeExit(3)``) and is probed every 5 s; a failed probe is retried twice, 1 s apart, then the owner gets one
  direct message (the outbox lives in the lost database) and ``ServeExit(70)``. An unreachable database at start raises
  ``psycopg.OperationalError`` before any Bot API call (exit 1), so an outage sends that message once.
- Then a pool (4 connections) and one listener (``LISTEN run_events``, ``LISTEN outbox``); the PTB ``Application`` built with
  ``.updater(None)`` and two requests, the handlers registered (``handlers.register``), ``initialize``/``start``, the webhook
  deleted and the commands set. A refused token raises ``ServeExit(2)``.
- Owner mode reads its previous heartbeat before its own first beat: its ``announced_down`` seeds the health watcher, and a beat
  older than ``STALE_AFTER_S`` sends "back". It recovers the outbox and runs the consumer, the card follower, the heartbeat and
  the watcher; setup mode runs the heartbeat only. The polling loop confirms an update only after its handler returned; a
  handler's ``psycopg.OperationalError`` (``deps.fatal``) stops the gateway with that update unconfirmed.
- SIGINT or SIGTERM stop polling between updates and give the consumer's batch up to 10 s; every connection is closed on every
  path. A task that ends stops the gateway with its exception; a ``psycopg.OperationalError`` from any task (an outage drops
  every backend, so the listener or the pool may see it before the probe) is a lost database: the same one message, exit 70.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import signal
import threading
import time
from collections.abc import Awaitable, Callable
from datetime import UTC
from importlib import metadata
from typing import TYPE_CHECKING

import psycopg
from pydantic import ValidationError
from telegram import LinkPreviewOptions
from telegram.error import BadRequest, Conflict, InvalidToken, NetworkError, RetryAfter, TelegramError
from telegram.ext import ApplicationBuilder
from telegram.request import BaseRequest, HTTPXRequest

from ds_agents.db.pool import connect, conninfo_from_env, make_pool
from ds_agents.gateway import menu
from ds_agents.gateway.handlers import COMMANDS, Deps, register
from ds_agents.gateway.outbox_consumer import (
    CardFollower,
    ChatGate,
    OutboxConsumer,
    _retry_after_s,
    media_timeout_s,
    retry_delay_s,
)
from ds_agents.gateway.store import PgGatewayStore, outbox_dead_count
from ds_agents.health.heartbeats import Heartbeater
from ds_agents.health.status import read_health, render_status
from ds_agents.health.watcher import HealthWatcher
from ds_agents.payloads import STALE_AFTER_S, HeartbeatDetail, fmt_duration

if TYPE_CHECKING:
    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool
    from telegram import Bot
    from telegram.ext import Application

    from ds_agents.gateway.config import GatewayConfig

__all__ = ["LOST_DB", "ServeExit", "serve"]

log = logging.getLogger("ds_agents.gateway")

_LOCK = "SELECT pg_try_advisory_lock(hashtextextended('dsa:gateway', 0))"
PROBE_S, PROBE_RETRY_S, STOP_GRACE_S, POLL_TIMEOUT_S, POLL_RETRY_S = 5.0, 1.0, 10.0, 50, 5.0
UNREACHABLE_AFTER_S = 900                                # startup waited this long on Telegram: one ERROR (B-46)
LOST_DB = "🔴 The gateway lost its database connection; it restarts until postgres is reachable."
ALLOWED_UPDATES = ["message", "callback_query", "my_chat_member"]
_NO_PREVIEW = LinkPreviewOptions(is_disabled=True)
_REFUSED_TOKEN = "Telegram refused the bot token (DSA_TELEGRAM_BOT_TOKEN)"


class ServeExit(Exception):  # noqa: N818 - an exit, not an error: 2 a refused token, 3 another gateway, 70 a lost database
    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code


def _request() -> HTTPXRequest:
    return HTTPXRequest(connect_timeout=10, read_timeout=30, write_timeout=30, pool_timeout=10,
                        media_write_timeout=media_timeout_s())


def _on_signals(stopping: asyncio.Event) -> Callable[[], None]:
    """SIGINT (Ctrl-C) and SIGTERM set ``stopping``; returns the function that puts the previous handlers back."""
    if threading.current_thread() is not threading.main_thread():
        return lambda: None
    loop = asyncio.get_running_loop()

    def handler(_signum, _frame) -> None:
        loop.call_soon_threadsafe(stopping.set)

    previous = {sig: signal.signal(sig, handler) for sig in (signal.SIGINT, signal.SIGTERM)}

    def restore() -> None:
        for sig, old in previous.items():
            signal.signal(sig, old)

    return restore


async def _status(pool: AsyncConnectionPool) -> str:
    try:
        async with pool.connection() as conn:
            health, db_now = await read_health(conn)
            dead = await outbox_dead_count(conn)
    except psycopg.OperationalError as err:
        return render_status([], None, db_error=type(err).__name__)
    return render_status(health, db_now, outbox_dead=dead)


async def _lost_database(bot: Bot, owner_id: int | None, told: set[str]) -> ServeExit:
    """Tell the owner once, directly (the outbox lives in the lost database; M2a-D30), and return the exit 70."""
    if owner_id is not None and "lost" not in told:
        told.add("lost")                                 # before the await: a second caller does not send it again
        try:
            await bot.send_message(owner_id, LOST_DB, link_preview_options=_NO_PREVIEW)
        except TelegramError as err:
            log.error("could not tell the owner that the database is lost: %s", type(err).__name__)
    return ServeExit(70, "the gateway lost its database connection")


async def _probe(lock: AsyncConnection, bot: Bot, owner_id: int | None, told: set[str]) -> None:
    while True:
        await asyncio.sleep(PROBE_S)
        for attempt in range(3):
            try:
                await lock.execute("SELECT 1")
                break
            except psycopg.OperationalError:
                if attempt < 2:
                    await asyncio.sleep(PROBE_RETRY_S)
                    continue
                raise await _lost_database(bot, owner_id, told) from None


async def _listen(listener: AsyncConnection, consumer: OutboxConsumer, follower: CardFollower) -> None:
    async for note in listener.notifies():
        if note.channel == "outbox" and note.payload.startswith("gateway:"):
            consumer.wake()
        elif note.channel == "run_events":
            follower.mark(note.payload.partition(":")[0])


async def _pause(stopping: asyncio.Event, seconds: float) -> None:
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(stopping.wait(), seconds)


def _is_bare(err: TelegramError) -> bool:
    """PTB raises the bare base class for a 2xx reply that is not JSON (captive portal, proxy): transient, like a 502."""
    return type(err) is TelegramError


class _Outage:
    """B-46: runs one startup step, waiting out transient Telegram errors (no retry limit, a stop ends it).

    ``RetryAfter`` waits what Telegram says; ``NetworkError`` (``TimedOut`` included) waits ``min(300, 5 * 3^(n-1))`` s for
    its n-th failure in a row. Once the waits add up to ``UNREACHABLE_AFTER_S`` one ERROR says since when. A ``BadRequest`` is a
    permanent refusal, not an outage, and propagates like ``InvalidToken`` and every other error."""

    def __init__(self) -> None:
        self.failures, self.waited, self.since, self.reported = 0, 0.0, "", False

    async def run(self, step: Callable[[], Awaitable[object]], stopping: asyncio.Event) -> bool:
        """True when the step succeeded, False when a stop arrived while waiting."""
        while True:
            try:
                await step()
            except RetryAfter as err:
                wait, kind = _retry_after_s(err), "RetryAfter"
            except TelegramError as err:
                if isinstance(err, BadRequest) or not (isinstance(err, NetworkError) or _is_bare(err)):
                    raise
                self.failures += 1
                wait, kind = retry_delay_s(self.failures), type(err).__name__
            else:
                self.failures, self.waited, self.since, self.reported = 0, 0.0, "", False
                return True
            self.since = self.since or time.strftime("%H:%M:%SZ", time.gmtime())
            log.warning("Telegram startup call failed (%s); retried in %s s", kind, wait)
            await _pause(stopping, wait)
            if stopping.is_set():
                return False
            self.waited += wait
            if self.waited >= UNREACHABLE_AFTER_S and not self.reported:
                self.reported = True
                log.error("Telegram unreachable since %s (%s s of waiting)", self.since, int(self.waited))


async def _poll(app: Application, deps: Deps, stopping: asyncio.Event) -> None:
    """§9.2 step 4's loop: an update is confirmed (``offset``) only after its handler returned."""
    bot, offset = app.bot, None
    stop = asyncio.create_task(stopping.wait())
    try:
        while not stopping.is_set():
            fetch = asyncio.create_task(bot.get_updates(offset=offset, timeout=POLL_TIMEOUT_S, allowed_updates=ALLOWED_UPDATES))
            await asyncio.wait({fetch, stop}, return_when=asyncio.FIRST_COMPLETED)
            if not fetch.done():                         # stopping: what this poll would bring stays unconfirmed
                fetch.cancel()
                with contextlib.suppress(asyncio.CancelledError, TelegramError):
                    await fetch
                break
            try:
                updates = fetch.result()
            except Conflict:
                log.warning("another poller uses this bot token; getUpdates retried in %s s", POLL_RETRY_S)
                await _pause(stopping, POLL_RETRY_S)
                continue
            except InvalidToken as err:
                raise ServeExit(2, _REFUSED_TOKEN) from err
            except RetryAfter as err:                    # flood control: wait as told, confirm nothing
                wait = _retry_after_s(err)
                log.warning("getUpdates hit Telegram's flood control (RetryAfter); retried in %s s", wait)
                await _pause(stopping, wait)
                continue
            except TelegramError as err:                 # NetworkError (TimedOut included) and the bare non-JSON reply
                if not (isinstance(err, NetworkError) or _is_bare(err)):
                    raise
                log.warning("getUpdates failed (%s); retried in %s s", type(err).__name__, POLL_RETRY_S)
                await _pause(stopping, POLL_RETRY_S)
                continue
            for update in updates:
                await app.process_update(update)         # handlers run to the end: no concurrent updates
                if deps.fatal is not None:               # the database is gone before the command row: unconfirmed
                    raise deps.fatal
                offset = update.update_id + 1
                if stopping.is_set():
                    break
        if offset is not None:
            try:
                await bot.get_updates(offset=offset, timeout=0)       # confirm what was handled
            except TelegramError as err:
                log.warning("could not confirm the handled updates (%s); Telegram may deliver them again",
                            type(err).__name__)
    finally:
        stop.cancel()


async def _close(app: Application | None, started: bool, pool: AsyncConnectionPool | None,
                 conns: tuple[AsyncConnection | None, ...]) -> None:
    """Close everything, each step even when an earlier one failed (logged)."""
    steps = []
    if app is not None:
        if started:
            steps.append(("stop the bot", app.stop))
        steps.append(("shut the bot down", app.shutdown))
        steps.append(("shut the bot's requests down", app.bot.shutdown))   # app.shutdown is a no-op before initialize ended
    if pool is not None:
        steps.append(("close the pool", pool.close))
    steps += [("close a connection", conn.close) for conn in conns if conn is not None]
    for what, step in steps:
        try:
            await step()
        except Exception:  # noqa: BLE001 - shutdown goes on; logged
            log.error("could not %s", what, exc_info=True)


async def serve(config: GatewayConfig, *, make_request: Callable[[], BaseRequest] | None = None) -> None:
    conninfo = conninfo_from_env("DSA_DB_URL")
    make = make_request or _request
    stopping = asyncio.Event()
    restore = _on_signals(stopping)
    pool = listener = app = None
    started = False
    tasks: dict[str, asyncio.Task] = {}
    told: set[str] = set()                               # "lost": the owner was told the database is lost
    lock = None
    try:
        lock = await connect(conninfo, autocommit=True, application_name="dsa-gateway-lock")
        if not (await (await lock.execute(_LOCK)).fetchone())[0]:
            raise ServeExit(3, "another gateway is running")
        started_at = (await (await lock.execute("SELECT now()")).fetchone())[0].astimezone(UTC).isoformat()
        pool = make_pool(conninfo, name="gateway", max_size=4)
        await pool.open(wait=True)
        listener = await connect(conninfo, autocommit=True, application_name="dsa-gateway-listen")
        await listener.execute("LISTEN run_events")
        await listener.execute("LISTEN outbox")

        owner = config.owner_id
        store = PgGatewayStore(pool)
        consumer: OutboxConsumer | None = None
        watcher: HealthWatcher | None = None
        app = ApplicationBuilder().token(config.bot_token).updater(None).request(make()).get_updates_request(make()).build()
        deps = Deps(config=config, store=store, status=lambda: _status(pool),
                    announced_down=lambda: watcher.announced_down if watcher is not None else frozenset())
        register(app, deps)
        startup: dict[str, int] = {}                     # menu_button_failed (M7 §8.5)
        try:
            outage = _Outage()                           # each step runs until done: a retry never repeats an earlier one
            if not await outage.run(app.initialize, stopping):
                return
            if not await outage.run(app.start, stopping):
                return
            started = True
            if not await outage.run(lambda: app.bot.delete_webhook(drop_pending_updates=False), stopping):
                return
            if not await outage.run(lambda: app.bot.set_my_commands(COMMANDS), stopping):
                return
            # M7 §8.5: the owner's chat menu button, at every start; a refusal is a warning, one DM and a count
            if owner is not None and not await menu.install(app.bot, owner, config.console_url,
                                                            lambda step: outage.run(step, stopping), startup):
                return
        except InvalidToken as err:
            raise ServeExit(2, _REFUSED_TOKEN) from err

        def detail() -> HeartbeatDetail:
            return HeartbeatDetail(version=metadata.version("ds-agents"), pid=os.getpid(), started_at=started_at,
                                   mode="setup" if owner is None else "owner",
                                   announced_down=tuple(sorted(watcher.announced_down)) if watcher else (),
                                   counters=startup | (consumer.counters if consumer else {}))

        heartbeater = Heartbeater(pool, "gateway", detail=detail)
        if owner is not None:
            announced: tuple[str, ...] = ()
            previous = await store.freshest_heartbeat("gateway")     # read before this gateway's own first beat
            if previous is not None:
                age, raw = previous
                try:
                    announced = HeartbeatDetail.model_validate(raw).announced_down
                except ValidationError:
                    log.warning("the previous gateway heartbeat's detail does not validate; nothing is announced down")
                if age > STALE_AFTER_S:
                    try:
                        await app.bot.send_message(owner, f"🟢 The gateway is back (last heartbeat {fmt_duration(age)} ago).",
                                                   link_preview_options=_NO_PREVIEW)
                    except TelegramError as err:
                        log.error("could not send the 'back' message: %s", type(err).__name__)

            async def notify(text: str) -> None:
                await app.bot.send_message(owner, text, link_preview_options=_NO_PREVIEW)

            async def beat_now(_down: frozenset[str]) -> None:
                await heartbeater.beat_once()

            watcher = HealthWatcher(pool, notify, announced=announced, on_change=beat_now)
            gate = ChatGate()
            consumer = OutboxConsumer(pool, app.bot, owner_id=owner, console_url=config.console_url, gate=gate)
            follower = CardFollower(pool, app.bot, owner_id=owner, console_url=config.console_url, gate=gate,
                                    widgets="progress" in config.widgets)
            log.info("outbox: %s rows a previous gateway left in flight are sent again", await consumer.recover())
            tasks |= {"outbox consumer": asyncio.create_task(consumer.run(stopping)),
                      "card follower": asyncio.create_task(follower.run()),
                      "health watcher": asyncio.create_task(watcher.run()),
                      "listener": asyncio.create_task(_listen(listener, consumer, follower))}
        tasks["heartbeat"] = asyncio.create_task(heartbeater.run())
        tasks["lock probe"] = asyncio.create_task(_probe(lock, app.bot, owner, told))
        tasks["polling"] = asyncio.create_task(_poll(app, deps, stopping))
        log.info("gateway started in %s mode", "setup" if owner is None else "owner")

        stop = asyncio.create_task(stopping.wait())
        done, _ = await asyncio.wait({stop, *tasks.values()}, return_when=asyncio.FIRST_COMPLETED)
        stop.cancel()
        if stop not in done:                             # a task ended: nothing runs half
            ended = [(n, t) for n, t in tasks.items() if t in done]
            errors = [t.exception() for _, t in ended if t.exception() is not None]
            error = next((e for e in errors if isinstance(e, ServeExit)), errors[0] if errors else None)
            if isinstance(error, psycopg.OperationalError):    # an outage drops every backend: any task may see it first
                raise await _lost_database(app.bot, owner, told) from error
            raise error or RuntimeError(f"the gateway's {ended[0][0]} task ended")
        log.info("gateway stopping")
        if consumer is not None:
            consumer.wake()
        ending = [tasks[n] for n in ("polling", "outbox consumer") if n in tasks]
        await asyncio.wait(ending, timeout=STOP_GRACE_S)
        for task in ending:
            if task.done() and not task.cancelled() and (error := task.exception()) is not None:
                if isinstance(error, psycopg.OperationalError):
                    raise await _lost_database(app.bot, owner, told) from error
                raise error
    finally:
        stopping.set()
        for task in tasks.values():
            task.cancel()
        await asyncio.gather(*tasks.values(), return_exceptions=True)
        await _close(app, started, pool, (listener, lock))
        restore()
