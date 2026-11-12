"""Worker process: `python -m proto_reconciler.worker`. One `kernel.Worker` on Postgres (ADR-0001 items 1-10).

Env (contract §5): BAKEOFF_DB_URL, BAKEOFF_WORKER_ID, BAKEOFF_TIME_SCALE, BAKEOFF_KILL_AT, BAKEOFF_ART_DIR; and
RECONCILER_PROBE_S, the lease probe interval (default 5 s, ADR-0001 item 1), which only c6's lease-kill "fence" leg raises.
A lost lease ends the process with os._exit(70) once its in-flight tasks are cancelled (kernel.Worker._recover).
"""
from __future__ import annotations

import asyncio
import os

from harness.recorder import PgRecorder

from .kernel import Worker
from .store import PgLease, PgStore


def main() -> None:
    url, wid = os.environ["BAKEOFF_DB_URL"], os.environ["BAKEOFF_WORKER_ID"]
    rec = PgRecorder.from_env()
    worker = Worker(PgStore(url, rec, wid), PgLease(url, wid), rec, wid, scale=float(os.environ["BAKEOFF_TIME_SCALE"]),
                    probe_s=float(os.environ.get("RECONCILER_PROBE_S", "5")))
    asyncio.run(worker.run())


if __name__ == "__main__":
    main()
