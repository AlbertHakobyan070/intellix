"""The policy context of a compile and of the validator (docs/contracts/M3a.md section 4.2; M3a-D20, M3a-D46).

Contract:
- `PolicyContext` carries everything the compiler and `validate_plan` take from outside the plan: the gate policy, the tier caps,
  provider locality, the agent tool profiles, tool levels and reach, and which engine roles a step can call. Its schema is
  contracts/schemas/policy_context.v1.json.
- `provider_locality` follows L-50: "local" means this PC. A provider on any other host, one on the home network included,
  is "cloud".
- `tool_levels` and `tool_forwards_to` are ordered `(fnmatchcase pattern, value)` pairs: the first match wins. A reach is
  "cloud", "shared_vault" or "provider:<name>" with a non-empty name; the model refuses anything else.
- `load_policy_defaults()` returns a fresh dict from the packaged policy.v1.json (TRD Security's profiles and levels). It
  holds the `PolicyContext` fields that do not depend on the deployment, plus `wall_caps`, which feeds `load_tier_caps`
  and is not a `PolicyContext` field: a caller pops it. `gate_policy`, `caps`, `provider_locality` and `no_retention` come
  from settings, the ledger kinds, the engines config and the project.
- `load_tier_caps` turns the ledger kinds (`ds_agents.budget.kinds.load_ledger_kinds()`) and the wall caps into `TierCaps`.

Reads only the packaged policy.v1.json; otherwise pure."""
from __future__ import annotations

import json
from collections.abc import Mapping
from importlib import resources
from typing import TYPE_CHECKING, Literal

from pydantic import field_validator

from .ir import AgentId, Budget, Frozen, GatePolicy, Json, SideEffect, StepKind

if TYPE_CHECKING:  # ds_agents.budget imports pg_ledger (psycopg)
    from ds_agents.budget.kinds import LedgerKind

__all__ = ["PolicyContext", "StepRoles", "TierCaps", "load_policy_defaults", "load_tier_caps"]


class TierCaps(Frozen):
    usd: float                                  # llm_usd tier cap
    tool_calls: int                             # tool_calls tier cap
    sandbox_cpu_s: int                          # sandbox_seconds tier cap
    wall_s: int | None                          # D8: T1 300, T2 3600, T3 None (no wall cap)


class StepRoles(Frozen):                        # V015: the engine roles a step can call
    agents: dict[AgentId, tuple[str, ...]]
    tools: dict[str, tuple[str, ...]]           # a tool name -> roles: a tool step's service, or a granted tool
    kinds: dict[StepKind, tuple[str, ...]]      # roles every step of that kind can call
    critic_spec: tuple[str, ...]                # added when Step.critic is set
    critic_grounding: tuple[str, ...]           # the inserted critic.grounding step


class PolicyContext(Frozen):
    no_retention: bool = False                  # core.projects.no_retention (V016)
    gate_policy: GatePolicy                     # becomes PlanRevision.policy (settings gates.auto_approve)
    caps: dict[Literal["T1", "T2", "T3"], TierCaps]
    provider_locality: dict[str, Literal["local", "cloud"]]   # "local" means this PC (L-50)
    agent_tools: dict[AgentId, tuple[str, ...]]               # fnmatchcase patterns (V005)
    l4_agents: tuple[AgentId, ...] = ()         # profiles that admit every L4 tool behind confirm gates
    tool_levels: tuple[tuple[str, SideEffect], ...]           # (fnmatchcase pattern, level); first match wins
    tool_forwards_to: tuple[tuple[str, str], ...] = ()        # (fnmatchcase pattern, reach); first match wins (V020)
    step_roles: StepRoles
    tool_wall_s: int = 120                      # wall_s of a tool step without one
    grounding_budget: Budget                    # critic.grounding's budget
    grounding_tools: tuple[str, ...] = ("artifact.read", "evidence.lookup")

    @field_validator("tool_forwards_to")
    @classmethod
    def _reach_is_known(cls, value: tuple[tuple[str, str], ...]) -> tuple[tuple[str, str], ...]:
        for pattern, reach in value:
            named = reach.startswith("provider:") and len(reach) > len("provider:")
            if reach not in ("cloud", "shared_vault") and not named:
                raise ValueError(f"{pattern!r}: a reach is 'cloud', 'shared_vault' or 'provider:<name>', not {reach!r}")
        return value


def load_policy_defaults() -> dict[str, Json]:
    """The packaged policy.v1.json, parsed afresh on every call (the caller may edit the dict)."""
    return json.loads((resources.files("ds_agents.plan") / "policy.v1.json").read_text(encoding="utf-8"))


def load_tier_caps(kinds: Mapping[str, LedgerKind], wall_caps: Mapping[str, int | None]) -> dict[str, TierCaps]:
    return {
        tier: TierCaps(
            usd=float(kinds["llm_usd"].caps[tier]), tool_calls=int(kinds["tool_calls"].caps[tier]),
            sandbox_cpu_s=int(kinds["sandbox_seconds"].caps[tier]), wall_s=wall_caps[tier])
        for tier in ("T1", "T2", "T3")
    }
