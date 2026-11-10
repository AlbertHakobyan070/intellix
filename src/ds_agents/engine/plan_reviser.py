"""The plan reviser: an owner's `edit` of a gated T1 plan, recompiled (docs/contracts/M4b.md §3.5; M3b §8.6; M4b-D24).

Contract:
- `revise(conn, run_id, parent, changes, *, catalogue, policy, blobs)` compiles the parent's recorded `selection` (the intake
  step's output, found by its alias) at `parent.revision + 1`, with `answers = {c: {**parent.params[c], **changes["params"][c]}}`
  for each cookbook `c` of the parent, so the owner's earlier answers survive an edit. The engines snapshot, the images and the
  inputs are the parent's own pins; the reason is `edit`. It is pure besides the two reads (the artifact row, the CAS), so
  compiling twice gives one digest.
- The catalogue must hold the cookbooks, skill packs and decision tables at the digests the parent pinned: when one differs,
  `CataloguePinChanged` is raised and nothing is compiled (a recompile from other bytes would not be an edit of that plan).
- `reviser(catalogue=..., policy=..., blobs=...)` is the `gates.PlanReviser` that `serve()` registers with
  `gates.register_plan_reviser`. There is no `Replanner` (M4b-D24).
"""
from __future__ import annotations

import functools
import json
from typing import TYPE_CHECKING

from ds_agents.engine.gates import PlanReviserError
from ds_agents.engines.schema import EnginesSnapshot
from ds_agents.plan.compiler import CompileRequest, CompileResult, compile_plan
from ds_agents.plan.selection import PlannerSelection

if TYPE_CHECKING:
    from collections.abc import Mapping

    from psycopg import AsyncConnection

    from ds_agents.artifacts.cas import BlobStore
    from ds_agents.engine.gates import PlanReviser
    from ds_agents.plan.catalogue import Catalogue
    from ds_agents.plan.ir import Json, PlanRevision
    from ds_agents.plan.policy import PolicyContext

__all__ = ["CataloguePinChanged", "NoRecordedSelection", "revise", "reviser"]

STEP_ID = "intake.t0"                    # the step whose `selection` output a T1 plan is recompiled from (agents/intake.py)


class NoRecordedSelection(PlanReviserError):
    """The run has no `selection` artifact: it is not a T1 run, so there is nothing to recompile."""


class CataloguePinChanged(PlanReviserError):
    """A cookbook, skill pack or decision table the parent pinned is absent from the catalogue or has other bytes there."""


async def revise(conn: AsyncConnection, run_id: str, parent: PlanRevision, changes: Mapping[str, Json], *,
                 catalogue: Catalogue, policy: PolicyContext, blobs: BlobStore) -> CompileResult:
    for cookbook, version, sha in parent.pins.cookbooks:
        loaded = catalogue.cookbooks.get(cookbook)
        if loaded is None or loaded.digest != sha or loaded.spec.version != version:
            raise CataloguePinChanged(f"{cookbook} {version} ({sha[:12]}) is not in the catalogue as the plan pinned it")
    for kind, pins, held in (("skill pack", parent.pins.skills, catalogue.packs),
                             ("decision table", parent.pins.tables, catalogue.tables)):
        for name, sha in pins:
            if name not in held or held[name].digest != sha:
                raise CataloguePinChanged(f"{kind} {name} ({sha[:12]}) is not in the catalogue as the plan pinned it")
    alias = f"art://{parent.project}/{run_id}/{STEP_ID}/selection"
    row = await (await conn.execute("SELECT sha256 FROM core.artifacts WHERE alias = %s", (alias,))).fetchone()
    if row is None:
        raise NoRecordedSelection(f"run {run_id} has no {alias}")
    selection = PlannerSelection.model_validate_json(await blobs.get_bytes(row[0]))
    pinned = json.loads(await blobs.get_bytes(parent.pins.engines_snapshot))
    engines = EnginesSnapshot.model_validate({**pinned, "resolved_at": ""})
    edits = changes.get("params") or {}
    answers = {cookbook: {**values, **edits.get(cookbook, {})} for cookbook, values in parent.params.items()}
    request = CompileRequest(
        run_id=parent.run_id, project=parent.project, revision=parent.revision + 1, parent_revision=parent.revision,
        reason="edit", goal=parent.goal, success_criteria=parent.success_criteria, data_policy=parent.data_policy,
        selection=selection, answers=answers, inputs=parent.inputs, images=dict(parent.pins.images), engines=engines)
    return compile_plan(request, catalogue, policy)


def reviser(*, catalogue: Catalogue, policy: PolicyContext, blobs: BlobStore) -> PlanReviser:
    """The function `gates.register_plan_reviser` takes."""
    return functools.partial(revise, catalogue=catalogue, policy=policy, blobs=blobs)
