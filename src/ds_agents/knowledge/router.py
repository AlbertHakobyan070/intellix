"""Question kinds, routes and the route table (docs/contracts/M6.md §2.1, §2.2, §2.5; M6-1 implements the functions).

W0k-a freezes the data: ``RouteRule``, ``SubQuestion`` and ``RouteDecision`` (schemas ``route_rule``, ``sub_question``,
``route_decision``), ``ROUTE_TABLE`` (the TRD's nine rows, M6-D7; ``literature`` vault first, ADR-0020) and
``ARGUS_FALLBACK``. M6-1 adds the pure functions (``KEYWORDS``, ``features``, ``data_guard``, ``rules_route`` over
rules_routing.csv, ``next_routes``); ADR-0020 adds ``VAULT_MIN_CITABLE`` and ``vault_gap``; no clock, no network, no LLM.
``register`` (``knowledge.ask``, §4.1) stays a no-op until the researcher lane.
"""
from __future__ import annotations

import functools
import re
from collections.abc import Collection
from pathlib import PurePath
from types import MappingProxyType
from typing import TYPE_CHECKING, Annotated, Literal

from pydantic import Field

from ds_agents import config
from ds_agents.plan.ir import Frozen, NameStr
from ds_agents.plan.tables import DecisionTable, evaluate_table, load_table

if TYPE_CHECKING:
    from psycopg_pool import AsyncConnectionPool

    from ds_agents.knowledge.noetrix import NoetrixGate

QuestionKind = Literal["empirical", "method", "procedure", "definition", "current_fact", "literature",
                       "owner_context", "derivation", "tooling"]                       # CONSENSUS D9, in its order
Route = Literal["compute", "noetrix", "light_web", "argus", "ask_owner", "memory", "model"]
NoetrixPreset = Literal["concept", "code", "synthesis"]

TOOLS: tuple[str, ...] = ("knowledge.ask",)
MAX_SUB_QUESTIONS = 4                                      # per knowledge step (§12.3)


class RouteRule(Frozen):                     # route_rule.v1.json
    kind: QuestionKind
    primary: Route
    then: tuple[Route, ...]                  # tried in order after a gap; may be empty
    never: tuple[Route, ...]                 # refused for this kind even as a fallback
    preset: NoetrixPreset | None = None      # the preset when a route of this rule is "noetrix"
    then_when: Literal["always", "decision_critical"] = "always"


class SubQuestion(Frozen):                   # sub_question.v1.json
    id: Annotated[NameStr, Field(max_length=40)]             # unique within the step; `evidence_<id>` must satisfy NAME (§2.3)
    text: Annotated[str, Field(min_length=3, max_length=400)]
    kind: QuestionKind | None = None         # None: knowledge.route classifies it
    scope_words: Annotated[str, Field(max_length=120)] = ""    # course, domain or library names (Noetrix's scope router)
    decision_critical: bool = False
    default: str | None = None               # owner_context: the default offered with the question


class RouteDecision(Frozen):                 # route_decision.v1.json; the data of knowledge.route_decided
    sub_question: NameStr
    kind: QuestionKind
    route: Route
    reason: Annotated[str, Field(max_length=200)]
    classified_by: Literal["data_guard", "declared", "knowledge.route", "rules_routing"]
    attempt_index: Annotated[int, Field(ge=0)]               # 0 for the primary route, then 1, 2, ...


ROUTE_TABLE: dict[QuestionKind, RouteRule] = {rule.kind: rule for rule in (
    RouteRule(kind="empirical", primary="compute", then=(), never=("model", "noetrix", "light_web", "argus")),
    RouteRule(kind="method", primary="noetrix", then=("model",), never=(), preset="concept"),
    RouteRule(kind="procedure", primary="noetrix", then=("light_web",), never=(), preset="code"),
    RouteRule(kind="definition", primary="noetrix", then=("model",), never=(), preset="concept"),
    RouteRule(kind="current_fact", primary="light_web", then=("argus",), never=("model",), then_when="decision_critical"),
    RouteRule(kind="literature", primary="noetrix", then=("argus",), never=(), preset="synthesis"),   # ADR-0020: vault first
    RouteRule(kind="owner_context", primary="ask_owner", then=("memory",), never=("model",)),
    RouteRule(kind="derivation", primary="compute", then=("noetrix",), never=("model",), preset="concept"),
    RouteRule(kind="tooling", primary="light_web", then=("noetrix",), never=(), preset="code"),
)}

ARGUS_FALLBACK: tuple[Route, ...] = ("light_web", "noetrix", "model")      # ARGUS_INTEGRATION.md:76
VAULT_MIN_CITABLE = 2                     # ADR-0020: fewer citable vault items is a gap that the rule's `argus` route tops up


def vault_gap(kind: QuestionKind, n_citable: int) -> str | None:
    """ADR-0020: the route reason when a vault answer of ``kind`` holding ``n_citable`` citable items (``evidence.citable``) is a
    gap, else None. Only a rule whose primary is ``noetrix`` and whose ``then`` holds ``argus`` tops up (``literature``). It
    counts verified quotes, never scores, and only decides whether ARGUS is asked; coverage is still judged by reading."""
    rule = ROUTE_TABLE[kind]
    if rule.primary != "noetrix" or "argus" not in rule.then or n_citable >= VAULT_MIN_CITABLE:
        return None
    return f"vault gap: {n_citable} citable item{'' if n_citable == 1 else 's'} < {VAULT_MIN_CITABLE}"


KEYWORDS: MappingProxyType[str, tuple[str, ...]] = MappingProxyType({            # §2.5; the table's inputs are these booleans
    "derivation_words": ("derive", "prove", "show that", "closed form"),
    "owner_words": ("should we", "do you want", "which do you prefer", "business", "stakeholder"),
    "current_words": ("latest", "current", "version", "price", "release", "as of"),
    "literature_words": ("state of the art", "literature", "papers", "survey"),
    "procedure_words": ("how did i", "how do i", "how to"),
    "tooling_words": ("api", "signature", "parameter", "install"),
    "definition_words": ("what is", "define", "definition", "meaning of"),
})
_DATA_PHRASES = ("this data", "my data", "our data", "the dataset", "the data")
_MIN_COLUMN = 4
_SEP = re.compile(r"[\W_]+")


def _has(text: str, phrase: str) -> bool:
    """Whole-word, case-folded, any run of whitespace between the phrase's words."""
    words = r"\s+".join(re.escape(word) for word in phrase.casefold().split())
    return re.search(rf"(?<!\w){words}(?!\w)", text) is not None


def features(text: str, *, input_names: Collection[str], column_names: Collection[str]) -> dict[str, bool]:
    """One boolean per ``KEYWORDS`` entry plus ``names_data`` (§2.5): a data phrase, an input name with or without its extension,
    or a column name of at least four characters (counted on the raw name). For ``names_data`` every run of ``_``, ``-``, ``.``
    or other non-word characters reads as a space, in the names and in the text, so ``order_value`` matches "order value".
    ponytail: whole names only; an input stem like ``churn_2024`` does not match "churn rate" (a part match needs a ruling)."""
    folded = text.casefold()
    out = {name: any(_has(folded, phrase) for phrase in phrases) for name, phrases in KEYWORDS.items()}
    spaced = " ".join(_SEP.split(folded))
    raw = [*(n for name in input_names for n in (name, PurePath(name).stem) if n),
           *(c for c in column_names if len(c) >= _MIN_COLUMN)]
    names = [*_DATA_PHRASES, *(" ".join(_SEP.split(n.casefold())).strip() for n in raw)]
    out["names_data"] = any(_has(spaced, n) for n in names if n)
    return out


def data_guard(text: str, *, input_names: Collection[str], column_names: Collection[str]) -> bool:
    """The ``names_data`` feature; it runs first (M6-D33), so a question about the project's data is never
answered from a model."""
    return features(text, input_names=input_names, column_names=column_names)["names_data"]


@functools.cache
def _rules_table() -> DecisionTable:
    root = config.paths().skills.parent
    return load_table(root / "skills/knowledge.navigator/tables/rules_routing.csv", root=root, pack="knowledge.navigator")


def rules_route(text: str, *, input_names: Collection[str] = (), column_names: Collection[str] = ()) -> QuestionKind:
    """First matching row of rules_routing.csv over ``{"q": features}``; the default row gives ``method``."""
    record = evaluate_table(_rules_table(), {"q": features(text, input_names=input_names, column_names=column_names)})
    return record["selected"]["kind"]


def next_routes(kind: QuestionKind, tried: Collection[Route], *, decision_critical: bool,
                argus_failed: bool = False) -> tuple[Route, ...]:
    """The routes still open for a sub-question, in order: the rule's ``then`` (dropping it when ``then_when`` is
    ``decision_critical`` and the question is not), then, when ARGUS could not serve, ARGUS_FALLBACK; duplicates dropped (order
    kept), then ``tried``, then the kind's ``never``.

    Reading: ``current_fact``, decision-critical, tried {light_web, argus}, argus_failed gives ``("noetrix",)`` and never
    ``model``; section 2.2's "ends gap" holds once that vault route also gaps. ``args.argus`` closing the route is the
    researcher's filter, not this function's."""
    rule = ROUTE_TABLE[kind]
    chain = (rule.then if rule.then_when == "always" or decision_critical else ()) + (ARGUS_FALLBACK if argus_failed else ())
    return tuple(r for i, r in enumerate(chain) if r not in chain[:i] and r not in tried and r not in rule.never)


def register(*, gate: NoetrixGate | None = None, pool: AsyncConnectionPool | None = None) -> None:
    """Registers ``knowledge.ask`` when it is missing (M6-1; §4.1). A no-op until then."""
