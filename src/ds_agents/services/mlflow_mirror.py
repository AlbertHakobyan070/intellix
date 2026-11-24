"""The MLflow mirror (docs/contracts/M8.md section 6.2; stub, W0m-a, to M8-4).

Contract: the signatures below are frozen; `run_mirror` never returns by itself and ends only by cancellation (section 2.8).
`MlflowRest` is an httpx client with `trust_env=False` and a 10 s timeout per request (M8-4)."""
from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

import httpx

if TYPE_CHECKING:
    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool

COUNTERS: dict[str, int] = {}


class MlflowRest:
    def __init__(self, base_url: str, *, transport: httpx.AsyncBaseTransport | None = None):
        raise NotImplementedError("M8-4")


async def enqueue_new(conn: AsyncConnection) -> int:
    """Outbox rows for records not yet queued; returns how many. M8-4 fills it."""
    raise NotImplementedError("M8-4: docs/contracts/M8.md §6.2")


async def mirror_one(conn: AsyncConnection, client: MlflowRest) -> bool:
    """Takes one due row, mirrors it, settles it. M8-4 fills it."""
    raise NotImplementedError("M8-4: docs/contracts/M8.md §6.2")


async def run_mirror(pool: AsyncConnectionPool) -> None:
    await asyncio.Event().wait()
