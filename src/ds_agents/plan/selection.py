"""Intake's classification and the planner's selection (docs/contracts/M3a.md section 3; M3-1).

Contract:
- `Classification` is intake's output (M2-5 produces it). `PlannerSelection` is plan.draft's output at T2 and T3, and
  `t1_selection` builds it at T1; a producer records it as a spec.json artifact with schema id `planner_selection.v1`.
  `Classification.model_json_schema()` is contracts/schemas/classification.v1.json and `PlannerSelection.model_json_schema()` is
  contracts/schemas/planner_selection.v1.json.
- Candidates are in the classification's order, best first, with unique ids. A selection has at least one cookbook, with unique
  ids, in link order; its free steps are steps of kind `free` and nothing else (the compiler checks them as C011).
- `t1_selection` takes the first candidate, in the classification's order, that is in the catalogue with status `stable` and
  `tier_min` T1, and returns a one-cookbook T1 selection with `rationale="t1:<id>"` and the classification's params for that
  cookbook. With no such candidate it returns None: the caller asks the owner, and the tier never escalates silently. It reads
  nothing else of the classification (not its tier, confidence or flags: the caller decides to ask for a T1 selection).

Pure: no I/O, no clock, no randomness."""
from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field, model_validator

from .catalogue import Catalogue
from .cookbooks import StepSpec
from .ir import Frozen, Json, NameStr, Tier, UnitFloat

__all__ = ["Classification", "CookbookCandidate", "CookbookSelection", "PlannerSelection", "t1_selection"]


def _unique(ids: list[str], what: str) -> None:
    repeated = sorted({i for i in ids if ids.count(i) > 1})
    if repeated:
        raise ValueError(f"{what} must be unique, repeated: {', '.join(repeated)}")


class CookbookCandidate(Frozen):
    id: str                            # cookbook id
    score: UnitFloat                   # 0 <= score <= 1


class Classification(Frozen):          # intake's output (M2-5 produces it; intake.classify is a JSON role)
    schema_v: Literal[1] = 1
    tier: Tier
    confidence: UnitFloat              # 0 <= confidence <= 1
    cookbook_candidates: tuple[CookbookCandidate, ...] = ()     # best first; ids unique
    params: dict[str, dict[str, Json]] = {}                     # cookbook id -> extracted param values
    missing_params: tuple[str, ...] = ()                        # "<cookbook id>.<param>"
    risk_flags: tuple[NameStr, ...] = ()                        # vocabulary frozen by M2b (the producer)
    route_hints: tuple[NameStr, ...] = ()                       # vocabulary frozen by M2b
    signals: dict[str, Json] = {}                               # the features the decision used (run.classified data)
    forced: bool = False                                        # an owner flag (/ask /task /plan /project) set the tier
    degraded: bool = False                                      # rules_classification produced it

    @model_validator(mode="after")
    def _candidates_are_unique(self) -> Classification:
        _unique([candidate.id for candidate in self.cookbook_candidates], "the ids of cookbook_candidates")
        return self


class CookbookSelection(Frozen):
    id: str
    params: dict[str, Json] = {}       # by the cookbook's own param names


class PlannerSelection(Frozen):        # plan.draft's output (T2, T3) or t1_selection()'s (T1); spec.json "planner_selection.v1"
    schema_v: Literal[1] = 1
    tier: Literal["T1", "T2", "T3"]
    cookbooks: Annotated[tuple[CookbookSelection, ...], Field(min_length=1)]    # ids unique; order is the link order
    free_steps: tuple[StepSpec, ...] = ()                                       # kind "free" only
    rationale: str = ""

    @model_validator(mode="after")
    def _the_rules(self) -> PlannerSelection:
        _unique([selection.id for selection in self.cookbooks], "the ids of cookbooks")
        others = [step.id for step in self.free_steps if step.kind != "free"]
        if others:
            raise ValueError(f"free_steps hold steps of kind free only; not kind free: {', '.join(others)}")
        return self


def t1_selection(classification: Classification, catalogue: Catalogue) -> PlannerSelection | None:
    """The first candidate that is stable and T1 in `catalogue`, as a one-cookbook selection; None when there is none."""
    for candidate in classification.cookbook_candidates:
        cookbook = catalogue.cookbooks.get(candidate.id)
        if cookbook is not None and cookbook.spec.status == "stable" and cookbook.spec.tier_min == "T1":
            return PlannerSelection(
                tier="T1", cookbooks=(CookbookSelection(id=candidate.id, params=classification.params.get(candidate.id, {})),),
                rationale=f"t1:{candidate.id}",
            )
    return None
