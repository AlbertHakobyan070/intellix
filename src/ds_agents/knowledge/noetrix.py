"""The Noetrix wrapper (docs/contracts/M6.md §5; M6-3 implements it).

``NoetrixGate`` is one per orchestrator process: the semaphore (4), the breaker and the per-run cache are process-wide, and every
call builds its client from the calling run's pinned engines snapshot through ``NoetrixClient.from_provider(prov, data_policy=...,
purpose="retrieval", timeout_s=...)``. A W0k-a stub: ``ground`` runs the engines' grounding exactly as the runtime's default does
(engine/runtime.py, ``_default_ground``), so replacing ``RuntimeDeps.ground`` with it changes nothing until M6-3 puts it inside
the semaphore and behind the breaker (§5.7). ``register`` (``noetrix.search``, ``noetrix.evidence_pack``, ``noetrix.chunk``) is a
no-op.
"""
from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from ds_agents.plan.ir import DataPolicy, Json

if TYPE_CHECKING:
    from psycopg_pool import AsyncConnectionPool

TOOLS: tuple[str, ...] = ("noetrix.search", "noetrix.evidence_pack", "noetrix.chunk")


class NoetrixGate:
    async def ground(self, *, spec: Any, query: str, data_policy: DataPolicy) -> Json:
        from ds_agents.engines.grounding import ground

        messages = [{"role": "user", "content": query}]
        msgs, info = await asyncio.to_thread(ground, messages, spec, data_policy=data_policy, query=query)
        block = next((m["content"] for m in msgs if m["role"] == "system"), "")
        return {"status": info.get("status"), "text": block, "info": {k: v for k, v in info.items() if k != "labels"}}


def register(*, gate: NoetrixGate | None = None, pool: AsyncConnectionPool | None = None) -> None:
    """Registers the three ``noetrix.*`` tools when missing (M6-3; §4). A no-op until then."""
