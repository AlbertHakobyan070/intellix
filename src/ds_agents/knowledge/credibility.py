"""Credibility rules (docs/contracts/M6.md §3.3; pure; M6-2 implements): ``credibility(item_facts, question_kind)`` returns M1's
``Credibility`` with ``score = min(1, cap, base * freshness * corroboration * verdict)``. A W0k-a stub."""
from __future__ import annotations

from collections.abc import Mapping

from ds_agents.knowledge import NotBuilt
from ds_agents.knowledge.router import QuestionKind
from ds_agents.plan.ir import Credibility, Json


def credibility(item_facts: Mapping[str, Json], question_kind: QuestionKind) -> Credibility:
    raise NotBuilt("credibility.credibility", "M6-2")
