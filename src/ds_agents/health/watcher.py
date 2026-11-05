"""The health watcher: tells the owner when a service goes down and when it is back (docs/contracts/M2a.md §10.4; M2a-D18).

Contract:
- Watches every service ``read_health`` lists except ``gateway`` itself.
- Down: a service not yet announced that is ``down`` on consecutive ticks spanning at least ``2 × interval_s`` of ``clock``
  (three ticks at the normal cadence) is announced ``🔴 {service} is down: no heartbeat for {age}.`` A shorter run of stale
  observations never announces: after a PC sleep every heartbeat is old for a moment. An ``up`` or ``absent`` observation
  ends the run; a failed read does not (it changes nothing).
- Back: an announced service that is ``up`` is announced ``🟢 {service} is back.`` ``absent`` services are never announced.
- A service joins or leaves ``announced_down`` only after ``notify`` returned; a ``notify`` that raises is logged at warning
  and the next tick that still sees the transition announces it. After each change ``on_change(announced_down)`` is awaited
  (the gateway writes its heartbeat at once). ``tick()`` never raises.
"""
from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable, Iterable
from typing import TYPE_CHECKING

from ds_agents.health.heartbeats import INTERVAL_S, raise_if_cancelling
from ds_agents.health.status import read_health
from ds_agents.payloads import fmt_duration

if TYPE_CHECKING:
    from psycopg_pool import AsyncConnectionPool

__all__ = ["HealthWatcher"]

log = logging.getLogger("ds_agents.health")


class HealthWatcher:
    def __init__(self, pool: AsyncConnectionPool, notify: Callable[[str], Awaitable[None]], *, announced: Iterable[str] = (),
                 on_change: Callable[[frozenset[str]], Awaitable[None]] | None = None,
                 interval_s: float = INTERVAL_S, clock: Callable[[], float] = time.monotonic) -> None:
        self._pool, self._notify, self._on_change = pool, notify, on_change
        self._interval_s, self._clock = interval_s, clock
        self.announced_down: frozenset[str] = frozenset(announced)
        self._stale_since: dict[str, float] = {}        # service -> clock of the first stale tick of the current run

    async def _say(self, text: str) -> bool:
        try:
            await self._notify(text)
        except Exception:  # noqa: BLE001 - any Bot API error: announced at the next tick that still sees it
            raise_if_cancelling()
            log.warning("health notice not delivered, retried at the next tick: %s", text, exc_info=True)
            return False
        return True

    async def _observe(self) -> None:
        try:
            async with self._pool.connection() as conn:
                health, _ = await read_health(conn)
        except Exception:  # noqa: BLE001 - the database is down: nothing changes
            raise_if_cancelling()                       # an outage can turn the gateway's shutdown cancel into this error
            log.warning("health read failed; nothing changes", exc_info=True)
            return
        now = self._clock()
        before = self.announced_down
        seen: set[str] = set()
        for c in health:
            if c.service == "gateway":
                continue
            seen.add(c.service)
            if c.state == "down":
                since = self._stale_since.setdefault(c.service, now)
                if c.service not in self.announced_down and now - since >= 2 * self._interval_s:
                    if await self._say(f"🔴 {c.service} is down: no heartbeat for {fmt_duration(max(c.age_s, 0.0))}."):
                        self.announced_down = self.announced_down | {c.service}
                continue
            self._stale_since.pop(c.service, None)
            if c.state == "up" and c.service in self.announced_down and await self._say(f"🟢 {c.service} is back."):
                self.announced_down = self.announced_down - {c.service}
        for gone in set(self._stale_since) - seen:
            del self._stale_since[gone]
        if self.announced_down != before and self._on_change is not None:
            await self._on_change(self.announced_down)

    async def tick(self) -> None:
        """One observation; never raises."""
        try:
            await self._observe()
        except Exception:  # noqa: BLE001 - the watcher must outlive any one failure (§9.2 step 6 would stop the gateway)
            raise_if_cancelling()
            log.error("health watcher tick failed", exc_info=True)

    async def run(self) -> None:
        while True:
            await self.tick()
            await asyncio.sleep(self._interval_s)
