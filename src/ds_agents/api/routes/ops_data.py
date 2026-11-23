"""The data behind `GET /api/ops` (docs/contracts/M8.md section 4.3; stub, W0m-a, to M8-2).

Not a route module: it is not in `routes.MODULES`. M8-2 fills `ops_metrics` (one read-only transaction over section 4.1's
views); a failed query raises, never a partial `OpsMetrics`."""
from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

from ds_agents.api.models import HealthItem, OpsMetrics

if TYPE_CHECKING:
    from psycopg import AsyncConnection


async def ops_metrics(conn: AsyncConnection, *, days: int, health: Sequence[HealthItem]) -> OpsMetrics:
    raise NotImplementedError("M8-2")
