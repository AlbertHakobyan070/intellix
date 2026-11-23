"""Evidence items, bundles, warning codes and banners (docs/contracts/M6.md §3.1, §3.2, §3.5, §9.2; W0k-a freezes the models).

Real here, with every validator of §3.1 and §3.5: ``EvidenceItem`` (schema ``evidence_item``), ``EvidenceBundle``
(``evidence_bundle``), ``WarningCode`` (the closed Literal of §9.2's names) and ``BANNERS`` (one frozen mapping, so chat, the
report and the console say the same words). The string ``generated`` is not constructible as a provenance: an item whose Noetrix
provenance is ``generated`` is dropped before the model is built and counted in ``dropped_generated`` (the type-level form of
"Noetrix generated text is never evidence"). ``citable`` is ``quote_verified``: nothing else is ever cited.

M6-2 adds the pure cores: ``QuoteIndex`` and ``quote_verified`` (§3.9), ``published_date``, ``conflict_between``, ``resolve`` and
``flag_conflicts`` (§3.4), ``confidence`` (§3.5), ``open_conflicts``, ``conflicts_hidden`` and ``banners_unstated`` (the grounding
pass's checks) and the evidence_index writer (``index_rows``, ``write_index``, §3.8). Still stubs: ``run_bundles``
and ``register``
(``evidence.write`` and ``evidence.lookup``, §3.7). This module never imports credibility.py (which imports ``published_date``).
"""
from __future__ import annotations

import bisect
import datetime
import re
import unicodedata
from collections.abc import Collection, Mapping, Sequence
from types import MappingProxyType
from typing import TYPE_CHECKING, Annotated, Literal

from psycopg.types.json import Jsonb
from pydantic import AwareDatetime, Field, model_validator

from ds_agents.knowledge import NotBuilt
from ds_agents.knowledge.router import QuestionKind, Route, RouteDecision
from ds_agents.plan.canonical import digest
from ds_agents.plan.ir import (
    Claim,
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
    import psycopg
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


# --- quote verification (§3.9) -----------------------------------------------------------------------------------------------


def published_date(value: Json) -> datetime.date | None:
    """The date in an ISO-8601 string's first ten characters ("2024-05-01", "2024-05-01T10:00:00Z"); None for anything else."""
    if not isinstance(value, str):
        return None
    try:
        return datetime.date.fromisoformat(value[:10])
    except ValueError:
        return None


_QUOTE_FOLD = {**{ord(c): "'" for c in "‘’‚‛ʼ`´′"}, **{ord(c): '"' for c in "“”„‟"},
               **{ord(c): "-" for c in "‐‑‒–—−"}, ord("×"): " x ", ord("⩽"): "≤", ord("⩾"): "≥"}
_TOKEN = re.compile(                         # a comparator is a token; a number is ONE token with its sign: "-0.5%", "-.30"
    r"[<>≤≥=≠]|(?:(?<![\w.])-)?[$€£]?(?:\d+(?:[.,]\d+)*|(?<![\w.])\.\d+)(?:e-?\d+)?%?[^\W\d_]*|[^\W\d_]+(?:'[^\W\d_]+)*")
_EXP_PLUS = re.compile(r"(?<=\de)\+(?=\d)")    # "2.3e+5" is "2.3e5"
_NEGATORS = frozenset({"not", "no", "never", "neither", "nor", "without", "cannot", "non", "none",
                       "fail", "fails", "failed", "lack", "lacks", "lacked"})
_SCALES = frozenset({"thousand", "million", "billion", "trillion", "percent", "bn", "mn", "x", "hundred", "mln"})
_DIGRAPHS = (("<=", "≤"), (">=", "≥"), ("!=", "≠"))
_SPACED_PCT = re.compile(r"(?<=\d)\s+(?:%|per\s+cent\b)")   # "50 %" is "50%"; "50 per cent" is "50 percent"
_BARE_POINT = re.compile(r"^(-?[$€£]?)\.")                  # ".30" is "0.30"; "-.30" is "-0.30"
_ELLIPSIS = re.compile(r"\.\.\.|…")
_SEGMENT_GAP = 3000          # ARGUS: chars of the token text from one segment's end to the next one's first character
_MAX_SEGMENTS = 8            # ARGUS: a quote with more ellipsis segments never verifies (bounds the occurrence scan)


def _words(text: str) -> list[str]:
    """Folded before NFKC too: NFKC splits U+00B4 into a space and a combining accent, which would cut "doesn´t" in two."""
    for digraph, symbol in _DIGRAPHS:
        text = text.replace(digraph, symbol)
    folded = unicodedata.normalize("NFKC", text.translate(_QUOTE_FOLD)).casefold().translate(_QUOTE_FOLD)
    folded = _SPACED_PCT.sub(lambda m: "%" if m.group().endswith("%") else " percent", folded)
    return [_BARE_POINT.sub(r"\g<1>0.", t) for t in _TOKEN.findall(_EXP_PLUS.sub("", folded))]


def _negator(token: str) -> bool:
    return token in _NEGATORS or token.endswith("n't")


class QuoteIndex:
    """The folded token stream of a text (§3.9). A port of ARGUS graph/research.py:436-497, written from section 3.9.

    Stricter than ARGUS 44f7076, keeping each of its intents (the deviation to diff against it): a comparator (< > ≤ ≥ = ≠) is a
    token, and "<=", ">=", "!=", "⩽", "⩾" are "≤", "≥", "≠", "≤", "≥" ("x = 0" is not "x != 0"); a number keeps a leading minus
    unless a word character or a period precedes it ("-0.3" is not "0.3"; "2020-2021" stays two numbers), while a leading "+" is
    not part of it ("+3%" is "3%"); a number takes a leading decimal point when no word character or period precedes it, read
    with a leading zero, and a signed exponent (".30" is "0.30"; "-.30" is not ".30" nor "30"; "2.3e-5" is not "2.3e+5", which
    is "2.3e5"; "Fig.3" stays a word and a number); a percent set off by spaces, or "per cent", belongs to its number ("50 %" is
    "50%", "50 per cent" is "50 percent"); (e) a segment does not match when a negator is one of the two tokens before it, the
    negators taking "neither", "non", "none" and the verbs "fail" and "lack" ("significant" is refused in "not statistically
    significant", "reduce mortality" in "failed to reduce mortality"); and a segment ending in a number does not match before a
    spelled magnitude or a times sign ("$50" is not "$50 million"; "2.3" is not "2.3 × 10^-5", "×" reading as "x").
    Known limits: a negator three or more tokens back ("None of the models converged" still yields "models converged"); a
    zero-width space (U+200B) inside a signed number. Known fail-closed costs: "A but B" in "not only A but B", a quote cut
    before " x 3" in "3 x 3 table", and "jobs were retried" in "the failed jobs were retried" are refused.
    Adopted from ARGUS, where it was the stricter (Erratum 2 item 4's diff, its tests ported): a quote of more than eight
    ellipsis segments never verifies, and each segment's first character lies at most 3 000 chars of the token text (one space
    before each token and after the last) after the end of an occurrence of the previous segment.
    Not yet recorded in the contract (an open erratum item): markdown is not normalised. ARGUS reads a link or image as its text
    and drops footnote markers ("[12]") and ordered-list and blockquote markers at line starts; here a link's URL, a footnote's
    number, a list marker's number and a line-start ">" stay tokens, so a quote running across one is refused (fail closed).
    A quote with no tokens returns False where ARGUS returns None; both are "not verified" to every caller (``is True``)."""

    def __init__(self, text: str) -> None:
        self.tokens = _words(text)
        self.starts: dict[str, list[int]] = {}
        self.offsets = [0]          # offsets[k]: the chars of " t0 t1 … t(k-1)", token k's leading space (ARGUS's idx.words)
        for i, token in enumerate(self.tokens):
            self.starts.setdefault(token, []).append(i)
            self.offsets.append(self.offsets[-1] + len(token) + 1)

    def occurrences(self, segment: list[str]) -> list[int]:
        """The start of every occurrence of ``segment``, ascending, with no negator among the two tokens before it and, when it
        ends in a number, no spelled magnitude or times sign after it."""
        n = len(segment)
        cut_number = segment[-1][-1:].isdigit()
        out = []
        for p in self.starts.get(segment[0], ()):
            nxt = self.tokens[p + n] if p + n < len(self.tokens) else ""
            if (self.tokens[p:p + n] == segment and not any(_negator(t) for t in self.tokens[max(0, p - 2):p])
                    and not (cut_number and nxt in _SCALES)):
                out.append(p)
        return out


def quote_verified(quote: str | None, idx: QuoteIndex) -> bool | None:
    """True when every segment of the quote (split at an ellipsis, at most ``_MAX_SEGMENTS``) occurs contiguously in ``idx``, in
    order and without overlap, no negator among the two tokens before a segment, each segment's first character at most
    ``_SEGMENT_GAP`` chars of the token text after the end of an occurrence of the previous one; None for no quote; False for a
    quote with no tokens."""
    if quote is None:
        return None
    segments = [s for s in (_words(part) for part in _ELLIPSIS.split(unicodedata.normalize("NFKC", quote))) if s]
    if not segments or len(segments) > _MAX_SEGMENTS:
        return False
    ends: list[int] | None = None
    for segment in segments:
        starts = idx.occurrences(segment)
        if ends is not None:                 # after the latest previous end at or before it, within the gap
            starts = [p for p in starts if (i := bisect.bisect_right(ends, p))
                      and idx.offsets[p] + 1 - idx.offsets[ends[i - 1]] <= _SEGMENT_GAP]
        if not starts:
            return False
        ends = [p + len(segment) for p in starts]
    return True


# --- conflicts (§3.4) ---------------------------------------------------------------------------------------------------------

_NOTE_MAX = 200


def conflict_between(conflict_id: str, a: EvidenceItem, b: EvidenceItem, kind: QuestionKind, note: str = "") -> Conflict:
    """An open conflict of a pair; its rule from the items and the question kind (§3.4's Detection)."""
    if a.source_kind in _NO_QUOTE or b.source_kind in _NO_QUOTE:
        rule = "data"
    elif kind in ("current_fact", "tooling"):
        rule = "time_sensitive"
    else:
        rule = "notation" if kind == "definition" else "method"
    return Conflict(id=conflict_id, items=(a.id, b.id), rule=rule, status="open", note=note[:_NOTE_MAX])


def resolve(conflict: Conflict, items: Sequence[EvidenceItem]) -> Conflict:
    """§3.4's table. ``data`` is always open (M6-D48); ``time_sensitive`` and ``notation`` resolve by rule; ``method`` stays open
    with ``default`` the best-scored citable item (ties: the lowest id), null when no member is citable (Erratum 2 item 1).
    Every result is built through M1's validator."""
    if conflict.status != "open":
        return conflict
    by_id = {i.id: i for i in items}
    missing = [i for i in conflict.items if i not in by_id]
    if missing:
        raise ValueError(f"conflict {conflict.id}: no item {', '.join(missing)} was passed")
    members = [by_id[i] for i in conflict.items]
    won: EvidenceItem | None = None
    if conflict.rule == "time_sensitive":
        dated = [(d, m) for m in members if m.authority in ("official", "book_paper")
                 and (d := published_date(m.locator.get("published"))) is not None]
        if dated:
            latest = max(d for d, _ in dated)
            top = [m for d, m in dated if d == latest]
            won = top[0] if len(top) == 1 else None
    elif conflict.rule == "notation":
        authored = [m for m in members if m.provenance == "authored"]
        won = authored[0] if len(authored) == 1 else None
    elif conflict.rule == "method":
        cands = [m for m in members if citable(m)]
        best = min(cands, key=lambda m: (-m.credibility.score, m.id)) if cands else None
        return Conflict.model_validate({**conflict.model_dump(), "default": best and best.id})
    if won is None:
        return conflict
    return Conflict.model_validate({**conflict.model_dump(), "status": "resolved", "winner": won.id,
                                    "resolution": f"rule:{conflict.rule}"})


def flag_conflicts(items: Sequence[EvidenceItem], conflicts: Sequence[Conflict]) -> tuple[EvidenceItem, ...]:
    """Every item named by a conflict gains the flag ``conflict`` (sorted, unique)."""
    named = {i for c in conflicts for i in c.items}
    return tuple(EvidenceItem.model_validate({**i.model_dump(), "flags": tuple(sorted({*i.flags, "conflict"}))})
                 if i.id in named else i for i in items)


def confidence(coverage: str, items: Sequence[EvidenceItem], conflicts: Sequence[Conflict]) -> Literal["high", "medium", "low"]:
    """§3.5: derived, never stated by a model."""
    scores = [i.credibility.score for i in items if citable(i)]
    if coverage == "gap" or any(c.status == "open" for c in conflicts) or not scores or max(scores) <= 0.5:
        return "low"
    if coverage == "covered" and not any(i.flags for i in items) and max(scores) >= 0.85:
        return "high"
    return "medium"


def open_conflicts(bundles: Mapping[str, EvidenceBundle],
                   owner_resolved: Collection[tuple[str, str]]) -> tuple[tuple[str, Conflict], ...]:
    """Every open conflict of every bundle (keyed by sha256), less the owner-resolved pairs; sorted by (sha256, conflict id)."""
    return tuple(sorted(((sha, c) for sha, b in bundles.items() for c in b.conflicts
                         if c.status == "open" and (sha, c.id) not in owner_resolved), key=lambda p: (p[0], p[1].id)))


# --- the report checks (§3.4, §9.2) -------------------------------------------------------------------------------------------

_DISAGREE = re.compile(r"^## Where sources disagree\s*$")
_LIMITS = re.compile(r"^## Assumptions and limitations\s*$")
_ANY_H1_H2 = re.compile(r"^#{1,2} ")
_EVIDENCE_REF = re.compile(r"^evidence:([0-9a-f]{64}):(.+)$")


def _section(markdown: str, heading: re.Pattern[str]) -> str:
    """The lines from the heading to the next H1 or H2. ponytail: line-based, so a '## ' inside a code fence ends the section;
    use a markdown parser if a report ever needs one."""
    out: list[str] | None = None
    for line in markdown.splitlines():
        if out is None:
            if heading.match(line):
                out = []
        elif _ANY_H1_H2.match(line):
            break
        else:
            out.append(line)
    return "" if out is None else "\n".join(out)


def conflicts_hidden(report_md: str, claims: Sequence[Claim], open_conflicts: Sequence[tuple[str, Conflict]]) -> tuple[str, ...]:
    """The ids of the open conflicts no sentence under "## Where sources disagree" shows: a conflict is shown when one sentence
    carries anchors whose claims together cite every item of it (in its bundle)."""
    from ds_agents.checks.claims import anchor_entries

    by_claim = {c.id: c for c in claims}
    sentences: dict[tuple[bool, int], set[str]] = {}       # one group per sentence or table row (Erratum 2 item 2)
    for e in anchor_entries(_section(report_md, _DISAGREE), figures=()):
        sentences.setdefault((e.is_row, e.index), set()).add(e.aid)
    cited: list[set[tuple[str, str]]] = []
    for anchors in sentences.values():
        refs = (_EVIDENCE_REF.match(s) for a in anchors if a in by_claim for s in by_claim[a].sources)
        cited.append({(m.group(1), m.group(2)) for m in refs if m})
    return tuple(c.id for sha, c in open_conflicts if not any(all((sha, i) in pairs for i in c.items) for pairs in cited))


def _fold(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text.translate(_QUOTE_FOLD)).casefold().translate(_QUOTE_FOLD).split())


def banners_unstated(report_md: str, bundles: Sequence[EvidenceBundle]) -> tuple[WarningCode, ...]:
    """The warning codes of the run's bundles whose banner (§9.2) is not a substring of the "## Assumptions and limitations"
    section, compared case-folded with whitespace collapsed; a code without a banner is never returned. Sorted."""
    section = _fold(_section(report_md, _LIMITS))
    codes = {code for b in bundles for code in b.warnings if BANNERS[code] is not None}
    return tuple(sorted(code for code in codes if _fold(BANNERS[code] or "") not in section))


# --- the evidence_index writer (§3.8) -----------------------------------------------------------------------------------------

INDEX_INSERT = ("INSERT INTO core.evidence_index (bundle_sha256, item_id, project_id, run_id, step_id, source_kind, provenance, "
                "credibility, quote_verified, conflict_group, conflict_status, locator) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (bundle_sha256, item_id) DO NOTHING")


def index_rows(bundle: EvidenceBundle, sha256: str, *, project_id: str) -> list[tuple]:
    """One row per item, in ``INDEX_INSERT``'s column order. ponytail: one conflict group per row (the first open one naming the
    item, else the first one naming it); an item in two conflicts shows one of them."""
    rows = []
    for item in bundle.items:
        named = [c for c in bundle.conflicts if item.id in c.items]
        pick = next((c for c in named if c.status == "open"), named[0] if named else None)
        rows.append((sha256, item.id, project_id, bundle.run_id, bundle.step_id, item.source_kind, item.provenance,
                     item.credibility.score, item.quote_verified, pick and pick.id, pick and pick.status, Jsonb(item.locator)))
    return rows


async def write_index(conn: psycopg.AsyncConnection, bundle: EvidenceBundle, sha256: str, *, project_id: str) -> None:
    """Inserts the bundle's index rows (content-addressed: a repeat does nothing). No commit: the caller's fenced transaction
    (StepResult.finish, engine/program.py) owns it."""
    async with conn.cursor() as cur:
        await cur.executemany(INDEX_INSERT, index_rows(bundle, sha256, project_id=project_id))


# --- stubs: M6-2, later -------------------------------------------------------------------------------------------------------


def run_bundles(run: RunSnapshot, revisions: Collection[int]) -> tuple[Sha256Str, ...]:
    raise NotBuilt("evidence.run_bundles", "M6-2")


def register(*, gate: NoetrixGate | None = None, pool: AsyncConnectionPool | None = None) -> None:
    """Registers ``evidence.write`` and ``evidence.lookup`` when missing (M6-2; §3.7). A no-op until then."""
