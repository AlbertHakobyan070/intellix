"""The light-web tools (docs/contracts/M6.md §4, §6; M6-4 implements them): ``web.search`` and ``web.fetch`` over
``knowledge/light_web.py``. ``data.fetch_url`` and ``data.api_pull`` stay ``not_implemented``: they are the data engineer's
(M6-D45). A W0k-a stub; ``register`` is a no-op.
"""
from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from psycopg_pool import AsyncConnectionPool

    from ds_agents.knowledge.noetrix import NoetrixGate

TOOLS: tuple[str, ...] = ("web.search", "web.fetch")


def register(*, gate: NoetrixGate | None = None, pool: AsyncConnectionPool | None = None) -> None:
    """Registers ``web.search`` and ``web.fetch`` when missing (M6-4; §6). A no-op until then."""
