"""The ETA service (docs/contracts/M8.md section 2.8; stub, W0m-a).

Contract: `run_service` never returns by itself and ends only by cancellation (`serve` treats any other finished task as
dead, engine/orchestrator.py:489-504); the stub awaits a never-set Event. `tick` and `work_time` are M8-1's. `COUNTERS`
feeds the orchestrator's heartbeat counters through `obs/tasks.py`."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import TYPE_CHECKING

from ds_agents.eta.models import WorkTime

if TYPE_CHECKING:
    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool

COUNTERS: dict[str, int] = {}


@dataclass(frozen=True)
class TickReport:
    predicted: int
    settled: int
    computed: int
    emitted: int


async def run_service(pool: AsyncConnectionPool) -> None:
    await asyncio.Event().wait()


async def tick(conn: AsyncConnection, *, now_limit: int = 500) -> TickReport:
    raise NotImplementedError("M8-1: docs/contracts/M8.md §2.8")


async def work_time(conn: AsyncConnection, run_id: str, revision: int, step_id: str, attempt: int) -> WorkTime:
    raise NotImplementedError("M8-1: docs/contracts/M8.md §2.8")
