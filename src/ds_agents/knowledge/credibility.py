"""Credibility rules (docs/contracts/M6.md §3.3; pure; M6-2): ``credibility(item_facts, question_kind)`` returns M1's
``Credibility`` with ``score = min(1, cap, base * freshness * corroboration * verdict)``, and ``assess`` also returns the item's
authority class and its flags (``stale``, ``undated``, ``unjudged``).

``item_facts`` is validated by ``CredibilityFacts`` (extra or missing facts raise ``ValidationError``; so does a web_page or
argus_finding with a ``registrable_domain`` but no ``host``, or a host that is not that domain or a lower-case subdomain of it
without a trailing dot: it fails closed, never scoring by domain alone, the lead's L1).
Web and ARGUS authority comes
from ``skills/knowledge.navigator/tables/web_authority.csv`` by registrable domain and host label (any label or hyphen part
left of the registrable domain is a candidate and the weakest class wins: a forum, mailing-list, blog, issue-tracker or wiki
host such as forum.posit.co, en.forum.posit.co, dev-discuss.pytorch.org, bugs.python.org or wiki.python.org scores as a forum,
the owner's ruling 2 of 2026-11-23; default row: forum 0.35). Known limit: classification is by host only; a forum, archive or
tracker under a path of an official host (www.postgresql.org/message-id/, bz.apache.org/bugzilla/) scores as its host. An
ARGUS item keeps its
``credibility_score`` in ``base`` (0.8 times it; a null score is base 0.8 with verdict 0.5, M6-D42), and an
unjudged import is capped at
0.5 exactly. A computed item scores 1.0: the snapshot carries no check outcomes (M6-D48). Freshness applies to the three document
kinds under ``current_fact`` and ``tooling``; such an item without ``retrieved_at`` raises ``ValueError``. No clock, no network.
"""
from __future__ import annotations

import functools
import re
from collections.abc import Mapping
from typing import Annotated, NamedTuple

from pydantic import AwareDatetime, Field, model_validator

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
    host: str | None = None                  # the URL's lower-case host without "www." (light_web.domain)
    published: str | None = None
    retrieved_at: AwareDatetime | None = None
    argus_score: Annotated[float, Field(ge=0, le=1)] | None = None
    argus_domains: NonNegInt = 0
    argus_judged: bool = True

    @model_validator(mode="after")
    def _host_with_domain(self) -> CredibilityFacts:
        d, h = self.registrable_domain, self.host
        if self.source_kind in ("web_page", "argus_finding") and d is not None:
            if h is None:
                raise ValueError("host is required with registrable_domain (light_web.domain(url)): "
                                 "a forum host must not score as its site")
            if not (h == d or h.endswith("." + d)):
                raise ValueError("host must be registrable_domain or a subdomain of it (light_web.domain(url))")
        if h is not None and h != h.lower().rstrip("."):
            raise ValueError("host must be lower-case without a trailing dot (light_web.domain(url))")
        return self


class Assessment(NamedTuple):
    credibility: Credibility
    authority: Authority | None
    flags: tuple[ItemFlag, ...]


@functools.cache
def _authority_table() -> DecisionTable:
    root = config.paths().skills.parent
    return load_table(root / "skills/knowledge.navigator/tables/web_authority.csv", root=root, pack="knowledge.navigator")


def _web_class(domain: str | None, host: str | None) -> tuple[Authority, float]:
    sub = host[: -len(domain) - 1] if host and domain and host.endswith("." + domain) else ""
    outs = []
    for label in (None, *re.split(r"[.-]", sub)) if sub else (None,):   # "dev-discuss", "en.forum": every part is a candidate
        source = {k: v for k, v in (("registrable_domain", domain), ("host_label", label)) if v}
        inputs: dict[str, Json] = {"source": source} if source else {}
        outs.append(evaluate_table(_authority_table(), inputs)["selected"])
    out = min(outs, key=lambda o: float(o["base"]))                     # the weakest class wins: ruling 2 fails closed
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
        authority, base = _web_class(f.registrable_domain, f.host)
    elif f.source_kind == "argus_finding":
        authority, _ = _web_class(f.registrable_domain, f.host)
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
