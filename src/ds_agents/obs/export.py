"""The span exporter (docs/contracts/M8.md section 5.4; stub, W0m-a, to M8-3).

Contract: `export_once` and `run_exporter` have the frozen signatures below; `run_exporter` never returns by itself and ends
only by cancellation (section 2.8). `SpanRecord` and `ExportReport` are M8-3's; `SpanSink` is the exporter's seam."""
from __future__ import annotations

import asyncio
from collections.abc import Sequence
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from psycopg_pool import AsyncConnectionPool

COUNTERS: dict[str, int] = {}


class SpanRecord:
    """M8-3 defines (§5.4)."""


class ExportReport:
    """M8-3 defines (§5.4)."""


class SpanSink(Protocol):
    def export(self, spans: Sequence[SpanRecord]) -> bool:
        """True when the endpoint accepted the whole batch."""
        ...


async def export_once(pool: AsyncConnectionPool, exporter: SpanSink, *, batch: int = 500) -> ExportReport:
    raise NotImplementedError("M8-3: docs/contracts/M8.md §5.4")


async def run_exporter(pool: AsyncConnectionPool) -> None:
    await asyncio.Event().wait()
