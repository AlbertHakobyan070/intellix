"""Prompt names, digests and the token cap (docs/contracts/M5a.md section 4.1, Revision 12 M5-1 rulings 5, 8, 9 and 11).

Contract:
- `prompt_digests(charters_dir)` reads every `*.md` directly in the folder: `<a>.md` is `charter:<a>`, `<a>.<d>.md` is
  `desk:<a>.<d>`, and `critic.plan|results|grounding.md` also give `critic:<stage>` with the same digest. `protocol` is
  `plan.canonical.digest([PROTOCOL_TEXT, NATIVE_PROTOCOL_TEXT])`. Each file's digest is `content_sha256` of its bytes with NFC
  required, so a CRLF copy digests equal and a lone CR raises `ContentError`. A file that gives no `PROMPT_NAME` raises
  `ValueError`.
- `step_prompts(step)` and `used_prompts(plan)` are pure and sorted: the names a step (and a plan) pins.
- `DESK_TOKEN_CAP` bounds `est_tokens` of a charter plus its desk, measured on normalised text (callers use `engine.runtime`'s
  `est_tokens`; this module never imports `engine.runtime`).

Reads files only."""
from __future__ import annotations

import re
from pathlib import Path

from ds_agents.engine import protocol
from ds_agents.plan import canonical
from ds_agents.plan.content import content_sha256
from ds_agents.plan.ir import PROMPT_NAME, PlanRevision, Step

__all__ = ["DESK_TOKEN_CAP", "prompt_digests", "step_prompts", "used_prompts"]

DESK_TOKEN_CAP = 6000
_CRITIC_STAGES = ("plan", "results", "grounding")
_RUN_KINDS = ("agent_task", "free", "map", "reduce")


def _names(file: str) -> tuple[str, ...]:
    parts = file[:-3].split(".")
    names: tuple[str, ...] = ()
    if len(parts) == 1:
        names = (f"charter:{parts[0]}",)
    elif len(parts) == 2:
        names = (f"desk:{parts[0]}.{parts[1]}",)
        if parts[0] == "critic" and parts[1] in _CRITIC_STAGES:
            names += (f"critic:{parts[1]}",)
    if not names or not all(re.fullmatch(PROMPT_NAME, n) for n in names):
        raise ValueError(f"{file}: not a charter or desk file name (<agent>.md or <agent>.<desk>.md)")
    return names


def prompt_digests(charters_dir: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for path in sorted(charters_dir.glob("*.md")):
        names = _names(path.name)               # a bad name raises before the file is read
        digest = content_sha256(path.read_bytes(), path=f"agents/charters/{path.name}", require_nfc=True)
        for name in names:
            out[name] = digest
    out["protocol"] = canonical.digest([protocol.PROTOCOL_TEXT, protocol.NATIVE_PROTOCOL_TEXT])
    return out


def step_prompts(step: Step) -> tuple[str, ...]:
    if step.id == "critic.grounding":
        return ("critic:grounding",)
    if step.kind in _RUN_KINDS and step.agent is not None:
        names = {f"charter:{step.agent}", "protocol"}
        if step.desk is not None:
            names.add(f"desk:{step.desk}")
        if step.critic is not None:
            names.add("critic:results")
        return tuple(sorted(names))
    return ()


def used_prompts(plan: PlanRevision) -> tuple[str, ...]:
    return tuple(sorted({n for step in plan.steps for n in step_prompts(step)}))
