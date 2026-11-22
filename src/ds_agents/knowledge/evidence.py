"""Evidence items, bundles, warning codes and banners (docs/contracts/M6.md §3.1, §3.2, §3.5, §9.2; W0k-a freezes the models).

Real here, with every validator of §3.1 and §3.5: ``EvidenceItem`` (schema ``evidence_item``), ``EvidenceBundle``
(``evidence_bundle``), ``WarningCode`` (the closed Literal of §9.2's names) and ``BANNERS`` (one frozen mapping, so chat, the
report and the console say the same words). The string ``generated`` is not constructible as a provenance: an item whose Noetrix
provenance is ``generated`` is dropped before the model is built and counted in ``dropped_generated`` (the type-level form of
"Noetrix generated text is never evidence"). ``citable`` is ``quote_verified``: nothing else is ever cited.

Stubs (M6-2 implements them): ``QuoteIndex`` and ``quote_verified`` (§3.9), ``resolve`` (§3.4), ``run_bundles``,
``conflicts_hidden``, ``banners_unstated`` (§3.4) and ``register`` (``evidence.write`` and ``evidence.lookup``, §3.7).
"""
from __future__ import annotations

import re
from collections.abc import Collection, Sequence
from types import MappingProxyType
from typing import TYPE_CHECKING, Annotated, Literal

from pydantic import AwareDatetime, Field, model_validator

from ds_agents.knowledge import NotBuilt
from ds_agents.knowledge.router import QuestionKind, Route, RouteDecision
from ds_agents.plan.canonical import digest
from ds_agents.plan.ir import (
    Conflict,
    Credibility,
    Frozen,
    Json,
    NonNegFloat,
    NonNegInt,
    RunIdStr,
    Sha256Str,
    StepIdStr,
)

if TYPE_CHECKING:
    from psycopg_pool import AsyncConnectionPool

    from ds_agents.engine.program import RunSnapshot
    from ds_agents.knowledge.noetrix import NoetrixGate

SourceKind = Literal["noetrix_chunk", "argus_finding", "web_page", "artifact", "computation", "owner", "model"]
Provenance = Literal["authored", "source", "web", "computed", "owner", "model"]   # "generated" is not a member
ItemFlag = Literal["unjudged", "stale", "undated", "conflict"]
Authority = Literal["owner", "official", "book_paper", "blog", "forum"]           # a document's class; §3.3
ITEM_ID = r"^(nx|ar|wb|af|cp|ow|mk)[0-9]{3}$"      # noetrix_chunk, argus_finding, web_page, artifact, computation, owner, model
BUNDLE_ID = r"^eb_[0-9a-f]{26}$"
HTTP_URL = r"^https?://\S{1,2040}$"                 # every url, final_url and canonical_url of a locator
QUOTE_MAX = 1200
TITLE_MAX = 300
MAX_ITEMS = 20

TOOLS: tuple[str, ...] = ("evidence.write", "evidence.lookup")

_PREFIX: dict[str, str] = {"noetrix_chunk": "nx", "argus_finding": "ar", "web_page": "wb", "artifact": "af", "computation": "cp",
                           "owner": "ow", "model": "mk"}
_PROVENANCES: dict[str, tuple[str, ...]] = {
    "noetrix_chunk": ("authored", "source"), "argus_finding": ("web",), "web_page": ("web",), "artifact": ("computed",),
    "computation": ("computed",), "owner": ("owner",), "model": ("model",)}
_DOCUMENTS = ("noetrix_chunk", "argus_finding", "web_page")                         # the kinds with an authority and a time
_NO_QUOTE = ("artifact", "computation")                                              # no project value in evidence text (§10.4)
LOCATOR_KEYS: dict[str, tuple[str, ...]] = {                                         # §3.2: all required; null where none
    "noetrix_chunk": ("id", "origin_id", "source_file", "pages", "heading", "vault"),
    "argus_finding": ("argus_run_id", "finding_ids", "source_id", "url", "canonical_url", "title", "published"),
    "web_page": ("url", "final_url", "canonical_url", "title", "published"),
    "artifact": ("alias", "sha256", "pointer", "cell_id"),
    "computation": ("alias", "sha256", "pointer", "cell_id"),
    "owner": ("question_id", "answered_by"),
    "model": ("role", "call_seq"),
}
_URL_KEYS = ("url", "final_url", "canonical_url")


class EvidenceItem(Frozen):                  # evidence_item.v1.json
    id: Annotated[str, Field(pattern=ITEM_ID)]
    source_kind: SourceKind
    locator: dict[str, Json]                 # by source_kind, §3.2; validated there
    provenance: Provenance
    quote: Annotated[str, Field(min_length=1, max_length=QUOTE_MAX)] | None
    quote_verified: bool
    authority: Authority | None = None       # set for noetrix_chunk, web_page and argus_finding; null otherwise
    credibility: Credibility
    retrieved_at: AwareDatetime | None       # from the producing tool call's journaled body (§2.3); null when none produced it
    content_sha256: Sha256Str                # of the text the quote was read from (§3.1)
    flags: tuple[ItemFlag, ...] = ()         # sorted, unique

    @model_validator(mode="after")
    def _consistent(self) -> EvidenceItem:
        kind = self.source_kind
        if not self.id.startswith(_PREFIX[kind]):
            raise ValueError(f"id {self.id!r}: the prefix of a {kind} item is {_PREFIX[kind]!r}")
        if self.provenance not in _PROVENANCES[kind]:
            raise ValueError(f"a {kind} item has provenance {' or '.join(_PROVENANCES[kind])}, not {self.provenance!r}")
        if kind in _NO_QUOTE and self.quote is not None:
            raise ValueError(f"a {kind} item has no quote (evidence text carries no project value)")
        if kind in ("owner", "model") and self.quote is None:
            raise ValueError(f"a {kind} item needs its quote")
        if self.quote_verified and self.quote is None:
            raise ValueError("quote_verified needs a quote")
        if kind in ("model", *_NO_QUOTE) and self.quote_verified:
            raise ValueError(f"a {kind} item is never quote_verified")
        if kind == "owner" and not self.quote_verified:
            raise ValueError("an owner item is always quote_verified (the answer is copied from the question's record)")
        if kind in _DOCUMENTS and self.retrieved_at is None:
            raise ValueError(f"a {kind} item needs retrieved_at")
        if (self.authority is not None) != (kind in _DOCUMENTS):
            raise ValueError("authority is set exactly for noetrix_chunk, web_page and argus_finding")
        if tuple(sorted(set(self.flags))) != self.flags:
            raise ValueError("flags are sorted and unique")
        self._check_locator()
        return self

    def _check_locator(self) -> None:
        keys = LOCATOR_KEYS[self.source_kind]
        if set(self.locator) != set(keys):
            raise ValueError(f"the locator of a {self.source_kind} item has exactly the keys {', '.join(keys)}")
        for key in _URL_KEYS:
            value = self.locator.get(key)
            bad = not isinstance(value, str) or re.fullmatch(HTTP_URL, value) is None
            if key in self.locator and value is not None and bad:
                raise ValueError(f"locator {key} is not an http(s) URL")
        title = self.locator.get("title")
        if title is not None and (not isinstance(title, str) or len(title) > TITLE_MAX):
            raise ValueError(f"locator title is a string of at most {TITLE_MAX} characters")


def citable(item: EvidenceItem) -> bool:
    """Nothing but a re-read quote is ever cited (§3.1, M6-D32)."""
    return item.quote_verified


WarningCode = Literal[                                                              # §9.2's names, closed
    "rules_routing", "coverage_unjudged", "conflicts_unjudged", "needs_compute",
    "route_needs_step:light_web", "route_needs_step:argus", "route_needs_step:ask_owner", "route_needs_step:model",
    "not_in_vault", "model_knowledge",
    "noetrix_unavailable", "noetrix_loading", "noetrix_timeout", "noetrix_host_refused", "noetrix_refused_policy",
    "noetrix_pre_033", "quote_unverified", "web_source_skipped", "web_parse_limit", "url_not_from_results",
    "source_url_refused", "items_truncated", "web_refused_policy", "argus_refused_policy", "query_blocked",
    "argus_off", "argus_down", "argus_busy_timeout", "argus_quota", "argus_failed", "argus_degraded", "argus_unjudged",
    "argus_relay_mode", "owner_defaulted", "memory_structured_only",
]

_NOT_JUDGED = "Coverage and disagreements were not checked"
_VAULT_DOWN = "The vault was not reachable; other routes were used"
_ARGUS_DOWN = "ARGUS could not run; lighter sources were used"
_SKIPPED = "Some web sources were skipped"
_LEFT_OUT = "Some sources were left out"
BANNERS: MappingProxyType[str, str | None] = MappingProxyType({                  # §9.2's banner column; None: no banner
    "rules_routing": "Routes were chosen by keyword rules, not the classifier",
    "coverage_unjudged": _NOT_JUDGED, "conflicts_unjudged": _NOT_JUDGED,
    "needs_compute": "This needs a computation on the data; no source can answer it",
    "route_needs_step:light_web": "This needs a research step", "route_needs_step:argus": "This needs a research step",
    "route_needs_step:ask_owner": "This needs a research step", "route_needs_step:model": "This needs a research step",
    "not_in_vault": "Not in the vault",
    "model_knowledge": "From model knowledge, not from a source",
    "noetrix_unavailable": _VAULT_DOWN, "noetrix_loading": _VAULT_DOWN, "noetrix_timeout": _VAULT_DOWN,
    "noetrix_host_refused": _VAULT_DOWN,
    "noetrix_refused_policy": "The vault is not used under this project's data policy",
    "noetrix_pre_033": "The vault runs an older Noetrix",
    "quote_unverified": "Some sources could not be re-read and are not cited",
    "web_source_skipped": _SKIPPED, "web_parse_limit": _SKIPPED,
    "url_not_from_results": "A page was not fetched: its address came from no search result",
    "source_url_refused": _LEFT_OUT, "items_truncated": _LEFT_OUT,
    "web_refused_policy": "The web is not used under this project's data policy",
    "argus_refused_policy": "ARGUS is not used under this project's data policy",
    "query_blocked": "A search was withheld by the data policy",
    "argus_off": _ARGUS_DOWN, "argus_down": _ARGUS_DOWN, "argus_busy_timeout": _ARGUS_DOWN, "argus_quota": _ARGUS_DOWN,
    "argus_failed": _ARGUS_DOWN,
    "argus_degraded": "ARGUS's findings were not all fact-checked; their weight is capped",
    "argus_unjudged": "ARGUS's findings were not all fact-checked; their weight is capped",
    "argus_relay_mode": "ARGUS was run by hand and its evidence imported",
    "owner_defaulted": "An owner question took its default; it is not owner evidence",
    "memory_structured_only": None,
})


class EvidenceBundle(Frozen):                # evidence_bundle.v1.json
    schema_v: Literal[1] = 1
    id: Annotated[str, Field(pattern=BUNDLE_ID)]       # "eb_" + sha256(jcs([run_id, step_id, sub_question id]))[:26]
    run_id: RunIdStr
    step_id: StepIdStr
    sub_question: Annotated[str, Field(max_length=400)]
    kind: QuestionKind
    route: Route                             # the route that produced the items; the last one tried when coverage is "gap"
    route_reason: Annotated[str, Field(max_length=200)]
    routes_tried: Annotated[tuple[RouteDecision, ...], Field(min_length=1)]    # in order
    coverage: Literal["covered", "partial", "gap"]
    confidence: Literal["high", "medium", "low"]       # derived by the platform, never stated by a model (§3.5)
    items: Annotated[tuple[EvidenceItem, ...], Field(max_length=MAX_ITEMS)]    # ids unique
    conflicts: tuple[Conflict, ...]          # ids unique; every member of .items is an item id of this bundle
    warnings: tuple[WarningCode, ...]        # sorted, unique; §9.2's codes
    dropped_generated: NonNegInt = 0
    vault: str | None = None                 # the Noetrix vault's name when the noetrix route ran
    cost: dict[str, NonNegFloat]             # ledger kinds spent (argus_usd among them); sorted keys at canonicalisation

    @model_validator(mode="after")
    def _consistent(self) -> EvidenceBundle:
        ids = [item.id for item in self.items]
        if len(set(ids)) != len(ids):
            raise ValueError("item ids are unique within a bundle")
        conflict_ids = [conflict.id for conflict in self.conflicts]
        if len(set(conflict_ids)) != len(conflict_ids):
            raise ValueError("conflict ids are unique within a bundle")
        for conflict in self.conflicts:
            missing = [i for i in conflict.items if i not in ids]
            if missing:
                raise ValueError(f"conflict {conflict.id}: {', '.join(missing)} is not an item of this bundle")
        if tuple(sorted(set(self.warnings))) != self.warnings:
            raise ValueError("warnings are sorted and unique")
        return self


def bundle_id(run_id: str, step_id: str, sub_question_id: str) -> str:
    """``"eb_" + sha256(jcs([run_id, step_id, sub_question id]))[:26]`` (§3.5)."""
    return "eb_" + digest([run_id, step_id, sub_question_id])[:26]


def bundle_sha256(bundle: EvidenceBundle) -> str:
    """The bundle's identity: sha256 of its canonical JSON (RFC 8785); a claim cites ``evidence:<sha256>:<item id>``."""
    return digest(bundle.model_dump(mode="json"))


# --- stubs: M6-2 --------------------------------------------------------------------------------------------------------------


class QuoteIndex:
    """ARGUS's quote index (§3.9), ported by M6-2."""

    def __init__(self, text: str) -> None:
        raise NotBuilt("evidence.QuoteIndex", "M6-2")


def quote_verified(quote: str | None, idx: QuoteIndex) -> bool | None:
    raise NotBuilt("evidence.quote_verified", "M6-2")


def resolve(conflict: Conflict, items: Sequence[EvidenceItem]) -> Conflict:
    raise NotBuilt("evidence.resolve", "M6-2")


def run_bundles(run: RunSnapshot, revisions: Collection[int]) -> tuple[Sha256Str, ...]:
    raise NotBuilt("evidence.run_bundles", "M6-2")


def conflicts_hidden(report_md: str, claims: Sequence[object], open_conflicts: Sequence[tuple[str, Conflict]]) -> tuple[str, ...]:
    raise NotBuilt("evidence.conflicts_hidden", "M6-2")


def banners_unstated(report_md: str, bundles: Sequence[EvidenceBundle]) -> tuple[WarningCode, ...]:
    raise NotBuilt("evidence.banners_unstated", "M6-2")


def register(*, gate: NoetrixGate | None = None, pool: AsyncConnectionPool | None = None) -> None:
    """Registers ``evidence.write`` and ``evidence.lookup`` when missing (M6-2; §3.7). A no-op until then."""
