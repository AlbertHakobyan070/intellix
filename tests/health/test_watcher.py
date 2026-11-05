"""The health watcher (docs/contracts/M2a.md §10.4, §12 sleep tests): `read_health` scripted, the clock a fake, no database.

A PC sleep looks like this to the watcher: the database clock jumps, so every heartbeat is suddenly minutes old (`down`), while
the monotonic clock did not move across the suspend. The services beat again within an interval or so; only a service still
stale after `2 × interval_s` of ticks is announced."""
import asyncio
import contextlib

import psycopg
import pytest

from ds_agents.health import watcher as watcher_module
from ds_agents.health.status import ComponentHealth
from ds_agents.health.watcher import HealthWatcher
from tests.health.fakes import NOW, FakeConn, FakePool

DOWN = "🔴 orchestrator is down: no heartbeat for 10 min."
BACK = "🟢 orchestrator is back."


def _c(service: str, state: str, age: float | None = None) -> ComponentHealth:
    return ComponentHealth(service, state, age, None if state == "absent" else f"{service}:1", None)


class World:
    """What `read_health` returns at each tick, the watcher's clock, the messages sent and the `on_change` calls."""

    def __init__(self, monkeypatch, *, announced=(), notify_fails: int = 0) -> None:
        self.health: list[ComponentHealth] = []
        self.read_error: Exception | None = None
        self.now = 0.0
        self.sent: list[str] = []
        self.changes: list[frozenset[str]] = []
        self.notify_fails = notify_fails

        async def read(conn):
            if self.read_error is not None:
                raise self.read_error
            return list(self.health), NOW

        async def notify(text):
            if self.notify_fails:
                self.notify_fails -= 1
                raise ConnectionError("Bot API unreachable")
            self.sent.append(text)

        async def on_change(down):
            self.changes.append(down)

        monkeypatch.setattr(watcher_module, "read_health", read)
        self.watcher = HealthWatcher(FakePool(FakeConn()), notify, announced=announced, on_change=on_change,
                                     interval_s=15, clock=lambda: self.now)

    async def tick(self, at: float, *health: ComponentHealth) -> None:
        self.now = at
        self.health = list(health)
        await self.watcher.tick()


def orch(state: str, age: float = 600.0) -> ComponentHealth:
    return _c("orchestrator", state, age if state != "absent" else None)


async def test_stale_only_once_its_ticks_span_two_intervals(monkeypatch):
    w = World(monkeypatch)
    await w.tick(0, orch("down"))
    await w.tick(15, orch("down"))
    assert w.sent == [] and w.watcher.announced_down == frozenset()
    await w.tick(30, orch("down"))
    assert w.sent == [DOWN] and w.watcher.announced_down == {"orchestrator"}
    assert w.changes == [frozenset({"orchestrator"})]


async def test_after_a_sleep_a_service_that_beats_again_within_two_intervals_is_never_announced(monkeypatch):
    w = World(monkeypatch)
    await w.tick(0, orch("down"))            # just after the wake: the heartbeat is 10 minutes old
    await w.tick(15, orch("down"))           # its first beat after the wake arrives at 15 + ε, after this tick
    await w.tick(30, orch("up", 14.0))
    await w.tick(45, orch("up", 3.0))
    assert w.sent == [] and w.changes == []


async def test_one_message_per_transition_and_back_once(monkeypatch):
    w = World(monkeypatch)
    for at in range(0, 120, 15):
        await w.tick(at, orch("down"))
    assert w.sent == [DOWN]
    await w.tick(120, orch("up", 2.0))
    await w.tick(135, orch("up", 2.0))
    assert w.sent == [DOWN, BACK] and w.watcher.announced_down == frozenset()
    assert w.changes == [frozenset({"orchestrator"}), frozenset()]


async def test_an_up_observation_ends_the_stale_run(monkeypatch):
    w = World(monkeypatch)
    await w.tick(0, orch("down"))
    await w.tick(15, orch("up", 1.0))
    await w.tick(30, orch("down"))
    await w.tick(45, orch("down"))
    assert w.sent == []
    await w.tick(60, orch("down"))
    assert w.sent == [DOWN]


async def test_two_ticks_far_enough_apart_are_enough(monkeypatch):
    w = World(monkeypatch)
    await w.tick(0, orch("down"))
    await w.tick(29.9, orch("down"))
    assert w.sent == []
    await w.tick(31, orch("down"))
    assert w.sent == [DOWN]


async def test_a_failing_notify_changes_nothing_and_the_next_tick_announces(monkeypatch, caplog):
    w = World(monkeypatch, notify_fails=1)
    for at in (0, 15, 30):
        await w.tick(at, orch("down"))
    assert w.sent == [] and w.watcher.announced_down == frozenset() and w.changes == []
    assert "not delivered" in caplog.text
    await w.tick(45, orch("down"))
    assert w.sent == [DOWN] and w.watcher.announced_down == {"orchestrator"}


async def test_a_failing_back_notice_keeps_the_service_announced(monkeypatch):
    w = World(monkeypatch, announced={"orchestrator"}, notify_fails=1)
    await w.tick(0, orch("up", 1.0))
    assert w.sent == [] and w.watcher.announced_down == {"orchestrator"}
    await w.tick(15, orch("up", 1.0))
    assert w.sent == [BACK] and w.watcher.announced_down == frozenset()


async def test_a_restart_keeps_what_was_announced(monkeypatch):
    still_down = World(monkeypatch, announced=["orchestrator"])
    for at in (0, 15, 30, 45):
        await still_down.tick(at, orch("down"))
    assert still_down.sent == []                               # announced before the restart: not repeated
    back = World(monkeypatch, announced=["orchestrator"])
    await back.tick(0, orch("up", 1.0))
    assert back.sent == [BACK]                                  # nor forgotten


async def test_a_failed_read_changes_nothing_and_keeps_the_stale_run(monkeypatch, caplog):
    w = World(monkeypatch)
    await w.tick(0, orch("down"))
    w.read_error = psycopg.OperationalError("connection refused")
    w.now = 15
    await w.watcher.tick()
    assert w.sent == [] and "health read failed" in caplog.text
    w.read_error = None
    await w.tick(30, orch("down"))
    assert w.sent == [DOWN]


async def test_absent_services_and_the_gateway_are_never_announced(monkeypatch):
    w = World(monkeypatch)
    for at in range(0, 90, 15):
        await w.tick(at, _c("gateway", "down", 600.0), orch("absent"), _c("api", "down", 900.0))
    assert w.sent == ["🔴 api is down: no heartbeat for 15 min."]


async def test_tick_never_raises(monkeypatch, caplog):
    w = World(monkeypatch)

    async def broken(down):
        raise RuntimeError("heartbeat write failed")

    w.watcher._on_change = broken
    for at in (0, 15, 30):
        await w.tick(at, orch("down"))
    assert w.sent == [DOWN] and w.watcher.announced_down == {"orchestrator"}
    assert "health watcher tick failed" in caplog.text


async def test_run_ticks_every_interval(monkeypatch):
    w = World(monkeypatch)
    w.health = [orch("down")]
    slept: list[float] = []

    async def sleep(s):
        slept.append(s)
        w.now += s
        if len(slept) == 3:
            raise asyncio.CancelledError

    monkeypatch.setattr(watcher_module.asyncio, "sleep", sleep)
    with pytest.raises(asyncio.CancelledError):
        await w.watcher.run()
    assert slept == [15, 15, 15] and w.sent == [DOWN]


class CancelBecomesOperationalError:
    """A pool whose connection waits forever and, when its task is cancelled, raises what psycopg raises when the backend is
    gone (an outage): an ``OperationalError`` instead of the ``CancelledError``."""

    @contextlib.asynccontextmanager
    async def connection(self):
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            raise psycopg.OperationalError("consuming input failed: server closed the connection unexpectedly") from None
        yield


async def test_a_cancel_that_psycopg_turns_into_a_database_error_still_stops_the_watcher():
    async def notify(text):
        pass

    task = asyncio.create_task(HealthWatcher(CancelBecomesOperationalError(), notify, interval_s=60).run())
    await asyncio.sleep(0.05)
    task.cancel()                                   # the gateway's shutdown; before the fix the loop slept on
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 2)
