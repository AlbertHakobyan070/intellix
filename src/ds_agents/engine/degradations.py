"""The named degradations a step may end in (docs/contracts/M3b.md section 6.9; M3a section 6.4).

Contract:
- `register_degradation(name, fn)` adds one (twice raises ValueError); `degradation(name)` finds it (unknown raises
  `UnknownDegradation`). A degradation takes the plan revision, the step and the blob store and returns the step's outputs.
- Shipped: `ungrounded_report`, `baselines_only` and `use_best_baseline`. Each writes M3a section 6.4's marker body
  `{"degradation": n, "step_id": S, "output": o}` for every non-optional output of the step, as canonical JSON, and returns its
  `OutputEntry`. ponytail: a marker, not behaviour; M5 and M6 replace them. A consumer that needs real content then fails its
  own check, by name.
"""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

from ds_agents.events.models import OutputEntry
from ds_agents.plan.canonical import jcs

if TYPE_CHECKING:
    from ds_agents.artifacts.cas import BlobStore
    from ds_agents.plan.ir import PlanRevision, Step

__all__ = ["Degradation", "UnknownDegradation", "degradation", "register_degradation"]

Degradation = Callable[["PlanRevision", "Step", "BlobStore"], Awaitable[tuple[OutputEntry, ...]]]


class UnknownDegradation(LookupError):
    """No degradation is registered under the name."""


_REGISTRY: dict[str, Degradation] = {}


def register_degradation(name: str, fn: Degradation) -> None:
    if name in _REGISTRY:
        raise ValueError(f"degradation {name} is already registered")
    _REGISTRY[name] = fn


def degradation(name: str) -> Degradation:
    try:
        return _REGISTRY[name]
    except KeyError:
        raise UnknownDegradation(f"no degradation named {name!r} (known: {', '.join(sorted(_REGISTRY)) or 'none'})") from None


def _marker(name: str) -> Degradation:
    async def run(plan: PlanRevision, step: Step, blobs: BlobStore) -> tuple[OutputEntry, ...]:
        entries = []
        for output in step.outputs:
            if output.optional:
                continue
            sha = await blobs.put_bytes(jcs({"degradation": name, "step_id": step.id, "output": output.name}))
            entries.append(OutputEntry(name=output.name, alias=f"art://{plan.project}/{plan.run_id}/{step.id}/{output.name}",
                                       sha256=sha))
        return tuple(entries)
    return run


for _name in ("ungrounded_report", "baselines_only", "use_best_baseline"):
    register_degradation(_name, _marker(_name))
