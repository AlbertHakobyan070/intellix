"""The bake-off plan (contract §4): pydantic models and a DAG-validating loader."""
from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, model_validator

DEFAULT_PLAN = Path(__file__).resolve().parent.parent / "plan.yaml"


class CallSpec(BaseModel):
    kind: Literal["llm", "tool"]
    latency_s: float
    external: bool = False


class GateSpec(BaseModel):
    kind: Literal["approve_l3"]
    branch: str
    default_on_timeout: Literal["approve", "reject"]


class EffectSpec(BaseModel):
    kind: Literal["outbox"]
    level: Literal["L3"]
    effect_key: str


class StepSpec(BaseModel):
    id: str
    name: str
    needs: list[str]
    calls: list[CallSpec] = []
    gate: GateSpec | None = None
    effect: EffectSpec | None = None

    @model_validator(mode="after")
    def _exactly_one_body(self) -> StepSpec:
        n = bool(self.calls) + (self.gate is not None) + (self.effect is not None)
        if n != 1:
            raise ValueError(f"step {self.id}: exactly one of calls/gate/effect is required, got {n}")
        return self


class Plan(BaseModel):
    plan_id: str
    gate_timeout_s: int
    steps: list[StepSpec]

    @model_validator(mode="after")
    def _is_a_dag(self) -> Plan:
        ids = [s.id for s in self.steps]
        if len(set(ids)) != len(ids):
            raise ValueError("duplicate step ids")
        known = set(ids)
        for s in self.steps:
            missing = [n for n in s.needs if n not in known]
            if missing:
                raise ValueError(f"step {s.id} needs unknown steps {missing}")
        pending = {s.id: set(s.needs) for s in self.steps}
        done: set[str] = set()
        while pending:  # Kahn: peel steps whose needs are all done
            ready = [i for i, n in pending.items() if n <= done]
            if not ready:
                raise ValueError(f"dependency cycle among {sorted(pending)}")
            for i in ready:
                done.add(i)
                del pending[i]
        return self

    def step(self, step_id: str) -> StepSpec:
        for s in self.steps:
            if s.id == step_id:
                return s
        raise KeyError(step_id)


def load_plan(path: Path | None = None) -> Plan:
    """Load and validate a plan; default `prototypes/bakeoff/plan.yaml`."""
    return Plan.model_validate(yaml.safe_load(Path(path or DEFAULT_PLAN).read_text(encoding="utf-8")))
