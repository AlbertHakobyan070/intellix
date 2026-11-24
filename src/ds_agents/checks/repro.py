"""`repro.seeded` (docs/contracts/M5a.md 6.4; Revision 16's M5-2 ruling 15): the attempt's `sandbox.exec` results hold no
unseeded-generator note.

Contract:
- On a step of kind `tool`, `error` with the fixed message `repro.seeded: a tool step has no attempt tool results`, whatever
  `tool_results` holds (a tool step's own call is not one of them).
- `tool_results` None (not wired): `error` with the fixed message `repro.seeded: the attempt's tool results are not available`;
  every shipped use is `on_fail: warn`, so it warns.
- Otherwise each result of a tool matching `sandbox.exec*` (the runtime's grant pattern) whose stored text holds `NOTE`
  (tools/sandbox_tools.py's note, M4b 5.2) counts: any gives `warn` with a fixed template and the count, `details.sha256` listing
  those texts' sha256 in call order; none (or `()`: no ok tool call) gives `pass`. The check never quotes tool text and decodes
  none: it looks for the note's bytes.
"""
from __future__ import annotations

from fnmatch import fnmatchcase
from typing import TYPE_CHECKING

from ds_agents.checks.registry import CheckError, platform, result

if TYPE_CHECKING:
    from ds_agents.checks.models import CheckResult
    from ds_agents.checks.registry import PlatformInputs

__all__ = ["NOTE", "seeded"]

NOTE = b"<note>unseeded generator: use DSA_RNG</note>"       # tools/sandbox_tools.py's _RNG_NOTE, as the tool writes it
_ID = "repro.seeded"


@platform(_ID)
async def seeded(inputs: PlatformInputs) -> CheckResult:
    if inputs.ctx.step.kind == "tool":
        raise CheckError("repro.seeded: a tool step has no attempt tool results", "tool_step")
    if inputs.tool_results is None:
        raise CheckError("repro.seeded: the attempt's tool results are not available", "tool_results_unavailable")
    noted = [sha for tool, sha in inputs.tool_results
             if fnmatchcase(tool, "sandbox.exec*") and NOTE in await inputs.ctx.blobs.get_bytes(sha)]
    if not noted:
        return result(_ID, "pass", "no sandbox.exec result holds the unseeded-generator note")
    return result(_ID, "warn", f"{len(noted)} sandbox.exec results hold the unseeded-generator note: seed every generator with "
                  "DSA_RNG", sha256=noted)
