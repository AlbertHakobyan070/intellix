"""The researcher's knowledge program (docs/contracts/M6.md §2.3; M6-1 implements it): the ``KnowledgeRunner`` of
``engine/runtime.py`` (added by W0k-b), a fixed procedure per sub-question over ``AttemptCalls.tool``. A W0k-a stub.
"""
from __future__ import annotations

from typing import TYPE_CHECKING

from ds_agents.knowledge import NotBuilt

if TYPE_CHECKING:
    from ds_agents.engine.program import StepContext, StepResult
    from ds_agents.engine.runtime import AttemptCalls


class Researcher:
    async def run(self, *, ctx: StepContext, calls: AttemptCalls) -> StepResult:
        raise NotBuilt("researcher.Researcher.run", "M6-1")
