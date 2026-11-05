"""The JSONL mirror of a run's events (docs/contracts/M1.md §8.4; TRD "Events").

Contract:
- ``write_jsonl(conn, run_id, dest)`` writes every event of the run, in ``seq`` order, as one line each:
  ``json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":"))`` over the row's columns, ``ts`` as ISO 8601
  in UTC. An offloaded event is mirrored as the stub the table holds. It returns the number of events.
- The file is written to ``<dest>.tmp-<random>`` beside ``dest``, flushed and ``fsync``-ed, then swapped in with
  ``os.replace``, so a reader sees the old file or the whole new one; on a failure the temporary file is removed and ``dest``
  is as it was. The folder of ``dest`` must exist (creating it is the publisher's job).
- A ``dest`` inside a synced folder is refused (``SyncedFolderError``) before anything is read or written: nothing is stored
  there.
- Publishing the file to ``workspace\\projects\\<slug>\\runs\\<run_id>\\events.jsonl`` is the publisher's job (M4-5).
"""
from __future__ import annotations

import asyncio
import json
import os
import secrets
from datetime import UTC
from pathlib import Path
from typing import TYPE_CHECKING

from ds_agents.artifacts.cas import SyncedFolderError, synced_folder
from ds_agents.events.listen import read_events

if TYPE_CHECKING:
    from psycopg import AsyncConnection

__all__ = ["write_jsonl"]


def _replace(dest: Path, data: bytes) -> None:
    tmp = dest.with_name(f"{dest.name}.tmp-{secrets.token_hex(8)}")
    try:
        with open(tmp, "xb") as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, dest)
    finally:
        tmp.unlink(missing_ok=True)


async def write_jsonl(conn: AsyncConnection, run_id: str, dest: Path) -> int:
    """Write every event of ``run_id`` to ``dest``, one JSON line each; returns how many."""
    provider = synced_folder(dest)
    if provider is not None:
        raise SyncedFolderError(dest, provider)
    rows = await read_events(conn, run_id)
    lines = []
    for row in rows:
        line = row.model_dump()
        line["ts"] = line["ts"].astimezone(UTC).isoformat()
        lines.append(json.dumps(line, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n")
    await asyncio.to_thread(_replace, Path(dest), "".join(lines).encode("utf-8"))
    return len(rows)
