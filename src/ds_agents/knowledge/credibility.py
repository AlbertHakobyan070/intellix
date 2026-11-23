"""Credibility rules (docs/contracts/M6.md §3.3; pure; M6-2): ``credibility(item_facts, question_kind)`` returns M1's
``Credibility`` with ``score = min(1, cap, base * freshness * corroboration * verdict)``, and ``assess`` also returns the item's
authority class and its flags (``stale``, ``undated``, ``unjudged``).

``item_facts`` is validated by ``CredibilityFacts`` (extra or missing facts raise ``ValidationError``). Web and
ARGUS authority comes
from ``skills/knowledge.navigator/tables/web_authority.csv`` by registrable domain (default row: forum 0.35). An
ARGUS item keeps its
``credibility_score`` in ``base`` (0.8 times it; a null score is base 0.8 with verdict 0.5, M6-D42), and an
unjudged import is capped at
0.5 exactly. A computed item scores 1.0: the snapshot carries no check outcomes (M6-D48). Freshness applies to the three document
kinds under ``current_fact`` and ``tooling``; such an item without ``retrieved_at`` raises ``ValueError``. No clock, no network.
"""
from __future__ import annotations

import functools
from collections.abc import Mapping
from typing import Annotated, NamedTuple

from pydantic import AwareDatetime, Field

from ds_agents import config
from ds_agents.knowledge.evidence import Authority, ItemFlag, Provenance, SourceKind, published_date
from ds_agents.knowledge.router import QuestionKind
from ds_agents.plan.ir import Credibility, Frozen, Json, NonNegInt
from ds_agents.plan.tables import DecisionTable, evaluate_table, load_table

_DOCUMENTS = ("noetrix_chunk", "web_page", "argus_finding")
_TIME_SENSITIVE = ("current_fact", "tooling")
_UNJUDGED_CAP = 0.5
_BASE = {"owner": 0.9, "model": 0.3, "artifact": 1.0, "computation": 1.0}


class CredibilityFacts(Frozen):
    source_kind: SourceKind
    provenance: Provenance
    registrable_domain: str | None = None
    published: str | None = None
    retrieved_at: AwareDatetime | None = None
    argus_score: Annotated[float, Field(ge=0, le=1)] | None = None
    argus_domains: NonNegInt = 0
    argus_judged: bool = True


class Assessment(NamedTuple):
    credibility: Credibility
    authority: Authority | None
    flags: tuple[ItemFlag, ...]


@functools.cache
def _authority_table() -> DecisionTable:
    root = config.paths().skills.parent
    return load_table(root / "skills/knowledge.navigator/tables/web_authority.csv", root=root, pack="knowledge.navigator")


def _web_class(domain: str | None) -> tuple[Authority, float]:
    inputs: dict[str, Json] = {} if domain is None else {"source": {"registrable_domain": domain}}
    out = evaluate_table(_authority_table(), inputs)["selected"]
    return out["authority"], float(out["base"])


def _freshness(f: CredibilityFacts, question_kind: QuestionKind) -> tuple[float, tuple[ItemFlag, ...]]:
    if question_kind not in _TIME_SENSITIVE or f.source_kind not in _DOCUMENTS:
        return 1.0, ()
    if f.retrieved_at is None:
        raise ValueError(f"a {f.source_kind} item needs retrieved_at to be aged under {question_kind}")
    published = published_date(f.published)
    if published is None:
        return 0.6, ("undated",)
    age = (f.retrieved_at.date() - published).days
    if age <= 365:
        return 1.0, ()
    return (0.8, ("stale",)) if age <= 1095 else (0.6, ("stale",))


def assess(item_facts: Mapping[str, Json], question_kind: QuestionKind) -> Assessment:
    f = CredibilityFacts.model_validate(dict(item_facts))
    authority: Authority | None = None
    verdict = 1.0
    if f.source_kind == "noetrix_chunk":
        authority, base = ("owner", 0.9) if f.provenance == "authored" else ("book_paper", 0.85)
    elif f.source_kind == "web_page":
        authority, base = _web_class(f.registrable_domain)
    elif f.source_kind == "argus_finding":
        authority, _ = _web_class(f.registrable_domain)
        base, verdict = (0.8, 0.5) if f.argus_score is None else (0.8 * f.argus_score, 1.0)
    else:
        base = _BASE[f.source_kind]
    freshness, flags = _freshness(f, question_kind)
    corroboration = 1.1 if f.source_kind == "argus_finding" and f.argus_domains >= 2 else 1.0
    cap = _UNJUDGED_CAP if f.source_kind == "argus_finding" and not f.argus_judged else None
    if cap is not None:
        flags = (*flags, "unjudged")
    score = min(1.0, 1.0 if cap is None else cap, base * freshness * corroboration * verdict)
    cred = Credibility.model_validate({"base": base, "freshness": freshness, "corroboration": corroboration, "verdict": verdict,
                                       "cap": cap, "score": score})
    return Assessment(cred, authority, tuple(sorted(flags)))


def credibility(item_facts: Mapping[str, Json], question_kind: QuestionKind) -> Credibility:
    return assess(item_facts, question_kind).credibility
