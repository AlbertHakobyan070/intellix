"""The ARGUS link: the client, relay mode and the importer (docs/contracts/M6.md §7; M6-5 implements it).

A W0k-a stub; ``register`` (``argus.research``) is a no-op.
"""
from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from psycopg_pool import AsyncConnectionPool

    from ds_agents.knowledge.noetrix import NoetrixGate

TOOLS: tuple[str, ...] = ("argus.research",)


def register(*, gate: NoetrixGate | None = None, pool: AsyncConnectionPool | None = None) -> None:
    """Registers ``argus.research`` when missing (M6-5; §4). A no-op until then."""
