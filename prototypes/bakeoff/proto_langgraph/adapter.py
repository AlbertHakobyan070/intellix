"""Prototype A adapter (contract §5.6): LangGraph 1.2.19 + AsyncPostgresSaver, durability="sync".

Runs, gate decisions and plan revisions are rows in schema `langgraph` (see kernel.py); the runner-side methods here only
write those rows and read status. Criteria 7-11 are DBOS-only, so `extra_criteria()` is empty.
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import Literal

from harness.digest import sha256_hex
from harness.fakes import artifact_bytes
from harness.plan import Plan
from harness.recorder import PgRecorder

from .kernel import DDL, SCHEMA, affected, connect, saver_url


class LangGraphAdapter:
    name: Literal["dbos", "langgraph"] = "langgraph"

    def __init__(self) -> None:
        self.url = ""
        self.rec: PgRecorder | None = None

    def setup(self, env: dict[str, str]) -> None:
        from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

        self.url = env["BAKEOFF_DB_URL"]
        self.rec = PgRecorder(self.url, Path(env["BAKEOFF_ART_DIR"]))
        with connect(self.url) as c:
            c.execute(DDL)

        async def create_checkpoint_tables() -> None:
            async with AsyncPostgresSaver.from_conn_string(saver_url(self.url)) as saver:
                await saver.setup()

        asyncio.run(create_checkpoint_tables())

    def worker_argv(self) -> list[str]:
        return [sys.executable, "-m", "proto_langgraph.worker"]

    def submit(self, run_id: str, plan: Plan) -> None:
        with connect(self.url) as c, c.transaction():
            # scenario hygiene: a new run supersedes unfinished ones, so a worker never drives a failed scenario's leftovers
            c.execute(f"UPDATE {SCHEMA}.runs SET status = 'cancelled' WHERE status IN ('running', 'waiting')")
            c.execute(f"INSERT INTO {SCHEMA}.runs (run_id, plan) VALUES (%s, %s::jsonb)", (run_id, plan.model_dump_json()))
        self.rec.commit_revision(run_id, 1, [s.id for s in plan.steps])

    def decide_gate(self, run_id: str, step_id: str, decision: Literal["approve", "reject"]) -> None:
        with connect(self.url) as c, c.transaction():
            c.execute(f"INSERT INTO {SCHEMA}.decisions VALUES (%s, %s, %s) "
                      "ON CONFLICT (run_id, step_id) DO UPDATE SET decision = EXCLUDED.decision", (run_id, step_id, decision))
            self._wake(c, run_id)

    def replan(self, run_id: str, plan: Plan) -> int:
        with connect(self.url) as c, c.transaction():  # FOR UPDATE waits out in-flight artifact writes (kernel fence)
            old, revision = c.execute(f"SELECT plan, revision FROM {SCHEMA}.runs WHERE run_id = %s FOR UPDATE",
                                      (run_id,)).fetchone()
            revision += 1
            c.execute(f"UPDATE {SCHEMA}.runs SET plan = %s::jsonb, revision = %s WHERE run_id = %s",
                      (plan.model_dump_json(), revision, run_id))
            c.execute(f"INSERT INTO {SCHEMA}.revisions VALUES (%s, %s, %s)",
                      (run_id, revision, affected(Plan.model_validate(old), plan)))
            # a decision made for the old revision must not approve the replanned gate
            stale = [sid for sid in affected(Plan.model_validate(old), plan) if plan.step(sid).gate]
            c.execute(f"DELETE FROM {SCHEMA}.decisions WHERE run_id = %s AND step_id = ANY(%s)", (run_id, stale))
            self._wake(c, run_id)
        self.rec.commit_revision(run_id, revision, affected(Plan.model_validate(old), plan))
        return revision

    @staticmethod
    def _wake(c, run_id: str) -> None:
        # every non-cancelled run (also failed/succeeded) is driven again, or the decision/replan would be silently lost
        c.execute(f"UPDATE {SCHEMA}.runs SET wake = wake + 1, "
                  "status = CASE WHEN status = 'cancelled' THEN status ELSE 'running' END WHERE run_id = %s", (run_id,))

    def status(self, run_id: str) -> Literal["running", "waiting", "succeeded", "failed", "cancelled"]:
        with connect(self.url) as c:
            row = c.execute(f"SELECT status FROM {SCHEMA}.runs WHERE run_id = %s", (run_id,)).fetchone()
        if row is None:
            raise LookupError(f"unknown run {run_id}")
        return row[0]

    def replay_offline(self, run_id: str, art_dir: Path) -> None:
        """Re-derive every artifact from the final checkpoint (responses + gate decisions); no driver, no sleeping."""
        from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

        async def final_state() -> dict:
            async with AsyncPostgresSaver.from_conn_string(saver_url(self.url)) as saver:
                tup = await saver.aget_tuple({"configurable": {"thread_id": run_id}})
            return tup.checkpoint["channel_values"]

        v = asyncio.run(final_state())
        digests: dict[str, str] = {}
        for s in Plan.model_validate(v["plan"]).steps:  # plan order is topological (Plan validates the DAG)
            if s.gate:
                digests[s.id] = sha256_hex(f"{s.id}:{v['gates'][s.id]}")
            elif s.calls:
                inputs = {n: digests[n] for n in s.needs}
                data = artifact_bytes(s.id, inputs, [v["results"][s.id][str(i)] for i in range(1, len(s.calls) + 1)])
                target = Path(art_dir) / run_id / f"{s.id}.json"
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
                digests[s.id] = sha256_hex(data)

    def extra_criteria(self) -> dict:
        return {}


ADAPTER = LangGraphAdapter()
