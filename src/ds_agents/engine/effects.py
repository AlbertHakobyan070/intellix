"""The effect table of L3 and L4 writes (docs/contracts/M4b.md section 9; B-48, M4b-D13).

Contract:
- `register_effect(kind, fn)` adds the function that performs the external write of tool `kind` (the outbox kind is the tool's
  name); registering a kind twice raises `ValueError`. `has(kind)` says whether one is registered. `dispatch(write)` runs the
  registered function and returns its result; a kind with none raises `ExternalWriteRefused`.
- `serve()` hands `dispatch` to the `Worker` as its `effect`. The runtime's `external` first asks `has(call.tool)`: without an
  effect the call is a journaled refusal `not_implemented` and never reaches `ctx.external_write`. A test keeps the registered
  L3/L4 tool implementations and this table's kinds equal. Today both are empty.
- An effect never calls a provider SDK, and runs inside the orchestrator with its own credentials only.
"""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ds_agents.engine.program import ExternalWrite
    from ds_agents.plan.ir import Json

__all__ = ["Effect", "dispatch", "has", "register_effect"]

Effect = Callable[["ExternalWrite"], Awaitable["Json"]]
_EFFECTS: dict[str, Effect] = {}


def register_effect(kind: str, fn: Effect) -> None:
    if kind in _EFFECTS:
        raise ValueError(f"an effect for {kind} is already registered")
    _EFFECTS[kind] = fn


def has(kind: str) -> bool:
    return kind in _EFFECTS


async def dispatch(write: ExternalWrite) -> Json:
    fn = _EFFECTS.get(write.kind)
    if fn is None:
        # the exception is the substrate's (frozen); imported here so registering an effect never loads the reconciler
        from ds_agents.engine.substrate_reconciler import ExternalWriteRefused

        raise ExternalWriteRefused(f"external write {write.call_key[:12]}: no effect is registered for {write.kind}")
    return await fn(write)
