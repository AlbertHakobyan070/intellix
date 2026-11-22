"""Text extraction from fetched bytes, in a child process (docs/contracts/M6.md §6.3; M6-D30; M6-4 implements it).

``extract_text(body, kind)`` will start ``python -m ds_agents.knowledge._extract`` with an empty environment (``extract_env()``),
the bytes on stdin and the text on stdout. A W0k-a stub: nothing is parsed in the orchestrator, and nothing here runs.
"""
from __future__ import annotations

from collections.abc import Mapping

from ds_agents.knowledge import NotBuilt

EXTRACT_WALL_S = 20
EXTRACT_MEM_BYTES = 536_870_912
EXTRACT_CPU_S = 15


def extract_env() -> Mapping[str, str]:
    raise NotBuilt("_extract.extract_env", "M6-4")


async def extract_text(body: bytes, kind: str) -> str:
    raise NotBuilt("_extract.extract_text", "M6-4")
