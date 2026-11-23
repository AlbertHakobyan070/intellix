"""M6-3 live check (NOT run by the suite): the gate against the configured Noetrix provider.

Usage: python scripts/live_check_noetrix_m6.py docs/notes/M6-evidence/noetrix_live.json
Exit 2 when ``GET /schema`` lists no ``profiles`` (handoff section 0). Prints only names, ids and counts, never a token.
"""
from __future__ import annotations

import asyncio
import json
import re
import sys

from ds_agents.engines import registry
from ds_agents.knowledge.noetrix import CHUNK_ID, NoetrixCallError, NoetrixGate

RUN = "live-m6-3"


async def main(out_path: str) -> int:
    gate = NoetrixGate()
    prov = registry.provider("noetrix")
    base = {"run_id": RUN, "provider": "noetrix", "vault": "DS_AUA_Toolkit", "data_policy": "cloud_ok"}
    first = await gate.search(**base, q="when to use a mixed-effects model", preset="concept")
    has_profiles = first.data["warnings"] == []
    print(f"schema lists profiles: {has_profiles}")
    report: dict = {"provider": prov.name, "has_profiles": has_profiles, "searches": [], "chunks": [], "ids": []}
    if not has_profiles:
        json.dump(report, open(out_path, "w", encoding="utf-8"), indent=2)
        return 2
    searches = [("concept", first), ("code", await gate.search(**base, q="how to fit a linear mixed model in statsmodels",
                                                                preset="code"))]
    for preset, reply in searches:
        ids = [h["id"] for h in reply.data["items"]]
        report["searches"].append({"preset": preset, "rung": reply.data["rung"], "sent": reply.sent, "ids": ids})
        print(f"{preset}: rung {reply.data['rung']}, {len(ids)} items, sent {reply.sent}")
        report["ids"] += ids                                    # ids are recorded before any chunk is read
        for h in [h for h in reply.data["items"] if h.get("lookup_available")][:3]:
            try:
                chunk = await gate.chunk(**base, chunk_id=h["id"])
            except NoetrixCallError as e:
                report["chunks"].append({"id": h["id"], "error": e.code})
                continue
            report["chunks"].append({"id": h["id"], "provenance": chunk.data["provenance"],
                                     "lookup_available": chunk.data["lookup_available"], "chars": len(chunk.data["text"])})
    report["id_shapes_ok"] = all(re.fullmatch(CHUNK_ID, i) and ".." not in i for i in report["ids"])
    print(f"chunk id pattern holds for all {len(report['ids'])} ids: {report['id_shapes_ok']}")
    json.dump(report, open(out_path, "w", encoding="utf-8"), indent=2)
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1])))
