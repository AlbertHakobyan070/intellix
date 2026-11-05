"""Heartbeats: each service writes one row of ``core.heartbeats`` per instance every ``INTERVAL_S`` (docs/contracts/M2a.md §10.1).

Contract:
- ``beat`` upserts the instance's row with the database clock (``now()``) and the service's detail; it runs on the caller's
  connection and commits nothing itself (a pool connection commits when its block ends).
- ``Heartbeater.run`` beats at once, then every ``interval_s``. A failed beat (the detail callable or the database) is logged,
  at warning for the first and at error from the second in a row, and retried at the next tick; it never stops the loop. A beat
  never waits on the work the detail reports (the orchestrator hands over the latest probe results, §10.5).
- ``instance`` is ``<hostname>:<pid>``: a restarted service has a new pid, and readers look at the freshest instance only.
"""
from __future__ import annotations

import asyncio
import inspect
import logging
import os
import socket
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

from psycopg.types.json import Jsonb

from ds_agents.payloads import STALE_AFTER_S, HeartbeatDetail

if TYPE_CHECKING:
    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool

__all__ = ["INTERVAL_S", "SERVICES", "STALE_AFTER_S", "Heartbeater", "beat", "raise_if_cancelling"]

log = logging.getLogger("ds_agents.health")

INTERVAL_S = 15
SERVICES = ("gateway", "orchestrator", "api", "sandboxd")
_BEAT = ("INSERT INTO core.heartbeats (service, instance, beat_at, detail) VALUES (%s, %s, now(), %s) "
         "ON CONFLICT (service, instance) DO UPDATE SET beat_at = now(), detail = EXCLUDED.detail")


def raise_if_cancelling() -> None:
    """Re-raise a cancel request that became an ordinary exception: psycopg raises ``OperationalError`` instead of
    ``CancelledError`` when a query is cancelled on a connection whose backend is gone (an outage). A loop that logs a failure
    and goes on calls this first, so its task still stops when it is cancelled (the gateway's shutdown waits for it)."""
    task = asyncio.current_task()
    if task is not None and task.cancelling():
        raise asyncio.CancelledError


async def beat(conn: AsyncConnection, service: str, instance: str, detail: HeartbeatDetail) -> None:
    """Write (or refresh) the heartbeat row of ``service``'s ``instance``, in the caller's transaction."""
    await conn.execute(_BEAT, (service, instance, Jsonb(detail.model_dump(mode="json", exclude_none=True))))


class Heartbeater:
    def __init__(self, pool: AsyncConnectionPool, service: str, *,
                 detail: Callable[[], HeartbeatDetail | Awaitable[HeartbeatDetail]], instance: str | None = None,
                 interval_s: float = INTERVAL_S) -> None:
        if service not in SERVICES:
            raise ValueError(f"service {service!r} is not one of {', '.join(SERVICES)}")
        self._pool, self.service, self._detail, self._interval_s = pool, service, detail, interval_s
        self.instance = instance or f"{socket.gethostname()}:{os.getpid()}"

    async def beat_once(self) -> None:
        """One beat; raises what the detail callable or the database raises."""
        detail = self._detail()
        if inspect.isawaitable(detail):
            detail = await detail
        async with self._pool.connection() as conn:
            await beat(conn, self.service, self.instance, detail)

    async def run(self) -> None:
        failures = 0
        while True:
            try:
                await self.beat_once()
                failures = 0
            except Exception:  # noqa: BLE001 - logged, retried at the next tick
                raise_if_cancelling()
                failures += 1
                log.log(logging.WARNING if failures == 1 else logging.ERROR, "heartbeat of %s failed (%d in a row)",
                        self.service, failures, exc_info=True)
            await asyncio.sleep(self._interval_s)
