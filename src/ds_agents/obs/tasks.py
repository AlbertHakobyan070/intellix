"""The orchestrator's M8 tasks (docs/contracts/M8.md section 11, W0m-a and M8-3).

Contract: `m8_tasks(pool)` returns the coroutines `serve` runs beside the publisher: the ETA service always, the span
exporter when `DSA_OTEL_TRACES_URL` is non-empty (after a strip), the MLflow mirror when `DSA_MLFLOW_URL` is. They run until
`serve` cancels them: none takes a `stopping` argument and none returns by itself. `m8_probes` and `m8_counters` return
empty dicts until M8-3 fills them. The module reads those two variables and nothing else, and does no I/O at import."""
from __future__ import annotations

import os
from collections.abc import Coroutine
from typing import TYPE_CHECKING, Any

from ds_agents.eta import service
from ds_agents.obs import export
from ds_agents.payloads import ProbeResult
from ds_agents.services import mlflow_mirror

if TYPE_CHECKING:
    from psycopg_pool import AsyncConnectionPool


def m8_tasks(pool: AsyncConnectionPool) -> list[Coroutine[Any, Any, None]]:
    tasks = [service.run_service(pool)]
    if os.environ.get("DSA_OTEL_TRACES_URL", "").strip():
        tasks.append(export.run_exporter(pool))
    if os.environ.get("DSA_MLFLOW_URL", "").strip():
        tasks.append(mlflow_mirror.run_mirror(pool))
    return tasks


def m8_probes() -> dict[str, ProbeResult]:
    return {}


def m8_counters() -> dict[str, int]:
    return {}
