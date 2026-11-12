"""Result schema (contract §7), CONSENSUS D1 decision rule and JSON Schema export.

`python -m harness.results` rewrites prototypes/bakeoff/results/schema.json.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Literal

from pydantic import AwareDatetime, BaseModel, Field, model_validator

SCHEMA_PATH = Path(__file__).resolve().parent.parent / "results" / "schema.json"


class LocCount(BaseModel):
    path: str
    files: int
    loc: int


class CriterionResult(BaseModel):
    id: int = Field(ge=1, le=11)
    name: str
    status: Literal["pass", "fail", "n/a"]
    evidence: str
    measurements: dict[str, float | int | str] = {}
    log: str | None = None


class BakeoffResult(BaseModel):
    schema_version: Literal[1] = 1
    proto: Literal["dbos", "langgraph", "reconciler"]
    versions: dict[str, str]
    host: str
    time_scale: float
    started_at: AwareDatetime
    finished_at: AwareDatetime
    loc: LocCount
    criteria: list[CriterionResult]

    @model_validator(mode="after")
    def _ids_one_to_eleven(self) -> BakeoffResult:
        ids = [c.id for c in self.criteria]
        if ids != list(range(1, 12)):
            raise ValueError(f"criteria must be exactly ids 1..11 ascending, got {ids}")
        return self

    def passes(self, *ids: int) -> bool:
        by_id = {c.id: c.status for c in self.criteria}
        return all(by_id[i] == "pass" for i in ids)


def decide(dbos: BakeoffResult, langgraph: BakeoffResult) -> Literal["dbos", "langgraph", "reconciler", "undecided"]:
    """CONSENSUS D1: DBOS if it passes 1-8 and 10 (9, 11 may fail); else LangGraph if it passes 1-6 and
    its LOC <= 1.25 x DBOS's; else the reconciler if neither passes both 3 and 6; else undecided (adr-panel)."""
    if dbos.proto != "dbos" or langgraph.proto != "langgraph":
        raise ValueError(f"decide(dbos, langgraph) got protos {dbos.proto!r}, {langgraph.proto!r}")
    for r in (dbos, langgraph):
        if r.time_scale != 1.0:
            raise ValueError(f"only time_scale == 1.0 results count; {r.proto} has {r.time_scale}")
    if dbos.passes(1, 2, 3, 4, 5, 6, 7, 8, 10):
        return "dbos"
    if langgraph.passes(1, 2, 3, 4, 5, 6) and langgraph.loc.loc <= 1.25 * dbos.loc.loc:
        return "langgraph"
    if not (dbos.passes(3, 6) or langgraph.passes(3, 6)):
        return "reconciler"
    return "undecided"


def decide_reconciler(result: BakeoffResult) -> Literal["accepted", "rejected"]:
    """ADR-0001 confirming re-run: accepted only if the reconciler passes 1-9 and 11
    (10, DBOS system-database coexistence, is n/a)."""
    if result.proto != "reconciler":
        raise ValueError(f"decide_reconciler got proto {result.proto!r}, expected 'reconciler'")
    if result.time_scale != 1.0:
        raise ValueError(f"only time_scale == 1.0 results count; {result.proto} has {result.time_scale}")
    keys = ("postgres_image_digest", "runner_image_digest")
    unrecorded = [k for k in keys if result.versions.get(k, "unrecorded") == "unrecorded"]
    if unrecorded:  # ADR-0001: the confirming run is "on the PC at time_scale 1.0 with image digests"
        raise ValueError(f"the confirming run must record both image digests; {', '.join(unrecorded)} unrecorded")
    return "accepted" if result.passes(1, 2, 3, 4, 5, 6, 7, 8, 9, 11) else "rejected"


def export_schema() -> str:
    return json.dumps(BakeoffResult.model_json_schema(), indent=2, sort_keys=True) + "\n"


if __name__ == "__main__":
    SCHEMA_PATH.write_text(export_schema(), encoding="utf-8", newline="\n")
    print(f"wrote {SCHEMA_PATH}")
