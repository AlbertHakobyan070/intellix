"""The ETA's models (docs/contracts/M8.md section 2.10; W0m-a).

Contract:
- The aliases and classes below are section 2.10's block, in its order. Every model is a `plan.ir.Frozen` (frozen,
  `extra="forbid"`). Each has `contracts/schemas/eta_<snake name>.v1.json` and a golden next to it (ADR-0007).
- The validators are the block's comments and nothing more: `Prediction.p80_s >= p50_s`, `SimStep.pred` is None exactly
  for a gate or a done step, and `RunEta.seed` is below 2**53 (JSON-safe). `EtaUpdated.seed` is written as the block has
  it (`NonNegInt`); the bound is the producer's (`RunEta`).
- W0m-b registers `EtaUpdated` for `eta.updated` in `events.models.EVENT_MODELS`.

Pure: no I/O."""
from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field, model_validator

from ds_agents.plan.ir import (
    Capacity,
    FiniteFloat,
    Frozen,
    NonNegFloat,
    NonNegInt,
    PosInt,
    ResourceClass,
    RunIdStr,
    StepIdStr,
    UnitFloat,
)

__all__ = [
    "Basis", "Bucket", "EtaMethod", "EtaUpdated", "Excluded", "HeldSlot", "Nig", "PosFloat", "Prediction", "PriorSource",
    "RunEta", "SimInput", "SimStep", "StepEta", "WorkTime"]

PriorSource = Literal["cookbook", "noetrix_stats", "argus", "default"]
Basis = Literal["history", "prior"]
EtaMethod = Literal["monte_carlo", "critical_path"]
Excluded = Literal["not_succeeded", "redriven", "quota_wait", "zero_work"]
Bucket = Annotated[str, Field(pattern=r"^(?:[0-9]|1[0-2]|\?)$")]
PosFloat = Annotated[float, Field(gt=0, allow_inf_nan=False)]


class Nig(Frozen):
    n: NonNegInt
    mu: FiniteFloat                      # on ln(seconds)
    kappa: PosFloat
    alpha: PosFloat
    beta: PosFloat


class Prediction(Frozen):                # what a core.eta_predictions row holds
    key: Annotated[str, Field(max_length=300)]
    family: str
    basis: Basis
    n: NonNegInt
    mu: FiniteFloat
    scale: PosFloat                      # c applied
    df: PosFloat                         # 2 * alpha
    c: PosFloat
    p50_s: NonNegFloat
    p80_s: NonNegFloat                   # >= p50_s (validator)
    prior_source: PriorSource
    llm_floor_s: NonNegFloat | None = None

    @model_validator(mode="after")
    def _ordered(self) -> Prediction:
        if self.p80_s < self.p50_s:
            raise ValueError("p80_s must be at least p50_s")
        return self


class WorkTime(Frozen):
    span_s: NonNegFloat
    waits_s: NonNegFloat
    kernel_queue_s: NonNegFloat
    work_s: NonNegFloat
    excluded: Excluded | None


class SimStep(Frozen):
    step_id: StepIdStr
    depends_on: tuple[StepIdStr, ...]    # dependencies as engine/schedule.py:105 computes them
    resource: ResourceClass
    gate: bool
    state: Literal["pending", "running", "done"]
    elapsed_s: NonNegFloat = 0.0
    pred: Prediction | None              # None exactly for gate and done steps (validator)
    kernel: str | None = None
    kernel_share: UnitFloat = 0.0
    priority_ms: NonNegInt = 0           # schedule()'s remaining critical-path length (section 2.6 step 2)

    @model_validator(mode="after")
    def _pred_exactly_when_it_is_drawn(self) -> SimStep:
        none_expected = self.gate or self.state == "done"
        if (self.pred is None) != none_expected:
            raise ValueError("pred is None exactly for a gate step or a done step")
        return self


class HeldSlot(Frozen):                  # another run's running attempt
    resource: ResourceClass
    pred: Prediction
    elapsed_s: NonNegFloat


class SimInput(Frozen):
    run_id: RunIdStr
    revision: PosInt                     # the seed's input (section 2.6)
    steps: tuple[SimStep, ...]           # plan order
    capacity: Capacity
    global_slots: dict[ResourceClass, NonNegInt]   # SLOT_CAPACITY
    held: tuple[HeldSlot, ...] = ()
    draws: PosInt = 1000


class StepEta(Frozen):
    step_id: StepIdStr
    p50_s: NonNegFloat
    p80_s: NonNegFloat


class RunEta(Frozen):
    method: EtaMethod
    p50_s: NonNegFloat                   # remaining work time; owner waits excluded
    p80_s: NonNegFloat
    mc_p50_s: NonNegFloat
    mc_p80_s: NonNegFloat
    cp_p50_s: NonNegFloat
    cp_p80_s: NonNegFloat
    step: StepEta | None
    queue_s: NonNegFloat                 # type 7 median over draws
    basis: Basis
    n: NonNegInt
    owner_wait: bool
    seed: Annotated[int, Field(ge=0, lt=2**53)]
    draws: PosInt


class EtaUpdated(Frozen):                # eta.updated data (M1's kind, TRD.md:1187, which it extends); event_eta_updated.v1.json
    revision: PosInt
    p50_s: NonNegFloat
    p80_s: NonNegFloat
    basis: Basis
    n: NonNegInt
    owner_wait: bool
    method: EtaMethod
    step: StepEta | None = None
    queue_s: NonNegFloat = 0.0
    seed: Annotated[int, Field(ge=0, lt=2**53)]
    draws: PosInt

    @model_validator(mode="after")
    def _ordered(self) -> EtaUpdated:
        if self.p80_s < self.p50_s:
            raise ValueError("p80_s must be at least p50_s")
        return self
