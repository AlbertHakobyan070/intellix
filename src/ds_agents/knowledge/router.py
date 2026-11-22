"""Question kinds, routes and the route table (docs/contracts/M6.md §2.1, §2.2, §2.5; M6-1 implements the functions).

W0k-a freezes the data: ``RouteRule``, ``SubQuestion`` and ``RouteDecision`` (schemas ``route_rule``, ``sub_question``,
``route_decision``), ``ROUTE_TABLE`` (the TRD's nine rows, M6-D7) and ``ARGUS_FALLBACK``. The functions (``features``,
``data_guard``, ``rules_route``, ``next_routes``) and ``register`` (``knowledge.ask``, §4.1) are stubs that raise ``NotBuilt``.
"""
from __future__ import annotations

from collections.abc import Collection
from typing import TYPE_CHECKING, Annotated, Literal

from pydantic import Field

from ds_agents.knowledge import NotBuilt
from ds_agents.plan.ir import Frozen, NameStr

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
    RouteRule(kind="literature", primary="argus", then=("noetrix",), never=(), preset="synthesis"),
    RouteRule(kind="owner_context", primary="ask_owner", then=("memory",), never=("model",)),
    RouteRule(kind="derivation", primary="compute", then=("noetrix",), never=("model",), preset="concept"),
    RouteRule(kind="tooling", primary="light_web", then=("noetrix",), never=(), preset="code"),
)}

ARGUS_FALLBACK: tuple[Route, ...] = ("light_web", "noetrix", "model")      # ARGUS_INTEGRATION.md:76


def features(text: str, *, input_names: Collection[str], column_names: Collection[str]) -> dict[str, bool]:
    raise NotBuilt("router.features", "M6-1")


def data_guard(text: str, *, input_names: Collection[str], column_names: Collection[str]) -> bool:
    raise NotBuilt("router.data_guard", "M6-1")


def rules_route(text: str, *, input_names: Collection[str] = (), column_names: Collection[str] = ()) -> QuestionKind:
    raise NotBuilt("router.rules_route", "M6-1")


def next_routes(kind: QuestionKind, tried: Collection[Route], *, decision_critical: bool,
                argus_failed: bool = False) -> tuple[Route, ...]:
    """The routes still open for a sub-question, in order: the rule's ``then`` (dropping a ``decision_critical``-only route when
    the question is not), then, when ARGUS could not serve, ARGUS_FALLBACK; minus ``tried``, minus the kind's ``never``."""
    raise NotBuilt("router.next_routes", "M6-1")


def register(*, gate: NoetrixGate | None = None, pool: AsyncConnectionPool | None = None) -> None:
    """Registers ``knowledge.ask`` when it is missing (M6-1; §4.1). A no-op until then."""
