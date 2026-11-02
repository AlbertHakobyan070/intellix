"""Worker process: `python -m proto_langgraph.worker`. Claims running runs and drives each with the kernel graph.

LangGraph has no lease, so single-driver is ours: a session-level Postgres advisory lock per run, held on its own
connection (released by the server when this process dies) around the drive. Needs the BAKEOFF_* env of contract §5.
"""
from __future__ import annotations

import asyncio
import sys
import traceback

from harness.recorder import PgRecorder

from .kernel import SCHEMA, Fenced, Kernel, connect, env_worker, saver_url

POLL_S = 0.2


async def _claimed(k: Kernel, graph, run_id: str, wake: int) -> None:
    with connect(k.url) as lock:
        if not lock.execute("SELECT pg_try_advisory_lock(hashtextextended(%s, 0))", (run_id,)).fetchone()[0]:
            return  # another worker drives this run
        try:
            # the lock connection can drop silently: every call/charge/write/effect re-checks this epoch (kernel._fence)
            k.epochs[run_id] = lock.execute(f"UPDATE {SCHEMA}.runs SET driver_epoch = driver_epoch + 1 WHERE run_id = %s "
                                            "RETURNING driver_epoch", (run_id,)).fetchone()[0]
            with k.rec.drive(run_id, k.wid):
                try:
                    status = await k.drive(graph, run_id)
                except Fenced:
                    traceback.print_exc()
                    return  # another worker owns the run now: leave its status alone
                except Exception:
                    traceback.print_exc()
                    status = "failed"
            # a decision/replan that arrived during the drive bumped `wake`: leave the run running so it is driven again
            lock.execute(f"UPDATE {SCHEMA}.runs SET status = %s WHERE run_id = %s AND wake = %s", (status, run_id, wake))
        finally:
            lock.execute("SELECT pg_advisory_unlock_all()")


async def main() -> None:
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

    url, wid, scale = env_worker()
    k = Kernel(url, PgRecorder.from_env(), wid, scale)
    async with AsyncPostgresSaver.from_conn_string(saver_url(url)) as saver:
        graph = k.build(saver)
        busy: dict[str, asyncio.Task] = {}
        while True:
            with connect(url) as c:
                runs = c.execute(f"SELECT run_id, wake FROM {SCHEMA}.runs WHERE status = 'running'").fetchall()
            for run_id, wake in runs:
                if run_id not in busy or busy[run_id].done():
                    busy[run_id] = asyncio.create_task(_claimed(k, graph, run_id, wake))
            await asyncio.sleep(POLL_S)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        sys.exit(0)
