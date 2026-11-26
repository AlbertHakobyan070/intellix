"""M6-5 live check (NOT run by the suite; O3 and O6: only after the owner's go to deploy M6, with ARGUS running, after M6-6).

Usage: python scripts/live_check_argus.py <out.json> [quick|busy|down]

- ``quick``: a ``quick`` ARGUS run started through the client (``ArgusLink``, the token from ``ARGUS_LINK_TOKEN``, the URL from
  ``ARGUS_API_URL``), followed and imported; a degraded run shows ``argus_degraded`` and its count.
- ``busy``: the same while the owner's own ARGUS research runs: shows the ``queued`` progress, then the start or
  ``argus_busy_timeout`` (``wait_busy_s`` 60 here).
- ``down``: with ARGUS stopped: shows ``argus_down`` and the breaker's ``service.degraded``.
The owner starts it by hand, so the plan is auto-approved (the owner's go stands in for M6-D19's owner-decided plan gate).
Prints and saves only modes, ids, stages, codes and counts: never the token, a quote or report text. Exit 1 on a named failure.
"""
from __future__ import annotations

import asyncio
import json
import sys
from datetime import UTC, datetime

from ds_agents.knowledge.argus_client import (
    ArgusCallError,
    ArgusLink,
    ImportContext,
    _Knobs,
    _retrieved_at,
    imported,
    start_body,
)
from ds_agents.plan.canonical import digest

TOPIC = "When is a linear mixed model preferred over pooled ordinary least squares?"


async def main(out_path: str, scenario: str) -> int:
    report: dict = {"scenario": scenario, "progress": []}

    async def emit(data: dict) -> None:
        report["progress"].append({k: data[k] for k in ("stage", "status", "seq", "eta_s")})
        print(f"progress: {data['stage']} {data['status']}")

    async def eta() -> float | None:
        return None

    ref = digest(["live-m6-5", scenario, datetime.now(UTC).isoformat()])
    body = start_body(topic=TOPIC, recency=None, knobs=_Knobs(length="short", depth="quick"), tier="T2", ref=ref,
                      auto_approve_plan=True)
    try:
        out = await ArgusLink().research(body=body, wait_busy_s=60, wall_s=1800, emit=emit, eta=eta)
    except ArgusCallError as e:
        report.update(error=e.code, events=[{"kind": k, **d} for k, d, _ in e.events])
        print(f"failed: {e.code}; events: {[k for k, _, _ in e.events]}")
        json.dump(report, open(out_path, "w", encoding="utf-8"), indent=2)
        return 1
    report.update(mode=out.mode, status=out.status, argus_run_id=out.argus_run_id, exa_usd=out.exa_usd)
    if out.status == "done" and out.evidence is not None:
        imp = imported(json.loads(out.evidence), retrieved_at=_retrieved_at(out.date),
                       context=ImportContext(run_id="run_" + "0" * 26, step_id="live.argus", sub_question="live", topic=TOPIC))
        b = imp.bundle
        report.update(items=len(b.items), item_ids=[i.id for i in b.items], warnings=list(b.warnings), dropped=imp.dropped,
                      coverage=b.coverage, confidence=b.confidence, report_bytes=len(out.report or b""))
        print(f"imported {len(b.items)} items; warnings {list(b.warnings)}; dropped {imp.dropped}")
    json.dump(report, open(out_path, "w", encoding="utf-8"), indent=2)
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else "quick")))
