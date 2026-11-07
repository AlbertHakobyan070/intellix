"""The tool registry (docs/contracts/M3b.md section 5): `registry` declares every tool a plan may grant, with its level, kind,
reach and egress flag, and holds the implementations that milestones register; `builtin` implements the four M3b ships.
Nothing is imported here: `ds_agents.engine.runtime` imports `builtin`, which registers its tools, so the plan validator can
import `registry` without loading the rest."""
