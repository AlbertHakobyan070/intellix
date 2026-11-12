"""Agent profiles (docs/contracts/M5a.md section 5, Revision 12 M5-1 ruling 10): which tools, L4 grants and desks each agent has.

Contract:
- `AgentProfile` is `agent_profile.v1.json`; `tools` and `desks` are sorted and unique, `tools` are exact names (no wildcard),
  `charter` is `<agent>.md`.
- `load_agent_profiles(directory)` reads `<directory>/<agent>.yaml` for every `AgentId`, exactly once, through
  `normalise_text(..., require_nfc=True)` and the M3a YAML subset. Any other file, a missing agent, a file whose `agent` is not
  its name, or a bad profile raises `ValueError` naming the file.
- `policy_rows` gives `policy.v1.json`'s `agent_tools` (keyed in `AgentId` order) and `l4_agents` (ordered by `AgentId`).

Pure but for reading the files."""
from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Annotated, Literal, get_args

from pydantic import Field, field_validator, model_validator

from .content import load_yaml, normalise_text
from .ir import AgentId, Frozen, Json, NameStr

__all__ = ["AgentProfile", "load_agent_profiles", "policy_rows"]

_ORDER: tuple[str, ...] = get_args(AgentId)


class AgentProfile(Frozen):
    schema_v: Literal[1] = 1
    agent: AgentId
    tools: tuple[Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]*(?:\.[a-z0-9_]+)*$")], ...]
    l4: bool = False
    desks: tuple[NameStr, ...] = ()
    charter: Annotated[str, Field(pattern=r"^[a-z_]+\.md$")]

    @field_validator("tools", "desks")
    @classmethod
    def _sorted_and_unique(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if list(value) != sorted(set(value)):
            raise ValueError("must be sorted and unique")
        return value

    @model_validator(mode="after")
    def _the_charter_is_the_agents(self) -> AgentProfile:
        if self.charter != f"{self.agent}.md":
            raise ValueError(f"charter must be {self.agent}.md (the runtime reads only that file)")
        return self


def load_agent_profiles(directory: Path) -> dict[AgentId, AgentProfile]:
    for path in sorted(directory.glob("*.yaml")):
        if path.stem not in _ORDER:
            raise ValueError(f"{path.name}: not the file of an agent (expected <agent>.yaml for each of {', '.join(_ORDER)})")
    found: dict[AgentId, AgentProfile] = {}
    for agent in _ORDER:
        path = directory / f"{agent}.yaml"
        if not path.is_file():
            raise ValueError(f"{agent}.yaml: missing")
        try:                                    # ValidationError and ContentError are both ValueErrors
            raw = normalise_text(path.read_bytes(), path=path.name, require_nfc=True)
            data, _ = load_yaml(raw, path=path.name, first_line=1)
            profile = AgentProfile.model_validate(data)
        except ValueError as error:
            raise ValueError(f"{path.name}: {error}") from None
        if profile.agent != agent:
            raise ValueError(f"{path.name}: agent is {profile.agent!r}, not {agent!r}")
        found[profile.agent] = profile
    return found


def policy_rows(profiles: Mapping[AgentId, AgentProfile]) -> dict[str, Json]:
    return {
        "agent_tools": {a: list(profiles[a].tools) for a in _ORDER},
        "l4_agents": [a for a in _ORDER if profiles[a].l4],
    }
