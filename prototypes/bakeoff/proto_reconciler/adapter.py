"""Runner-side `Adapter` (contract §5.6) for the reconciler prototype (ADR-0001, plan A).

Runs, gate decisions and replans are rows in schema `reconciler` plus a NOTIFY (store.py); the worker processes
(`proto_reconciler.worker`) drive them. psycopg is imported lazily, so this module imports without the bakeoff extra.
`fork`, `events`, `gate_outcome` and `terminate_lease` are the hooks criteria.py adds to the protocol (c9, c7, c6, c11).
"""
from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from harness.digest import sha256_hex
from harness.fakes import artifact_bytes, call_key
from harness.plan import Plan
from harness.recorder import PgRecorder

from .kernel import call_digest, gate_digest


class ReconcilerAdapter:
    name: Literal["dbos", "langgraph", "reconciler"] = "reconciler"

    def __init__(self, store: Any = None, art_dir: Path | None = None) -> None:
        self.store, self.art_dir = store, art_dir   # injected by the hermetic tests; set by setup() otherwise

    def setup(self, env: dict[str, str]) -> None:
        from .store import PgStore

        self.art_dir = Path(env["BAKEOFF_ART_DIR"])
        self.store = PgStore(env["BAKEOFF_DB_URL"], PgRecorder(env["BAKEOFF_DB_URL"], self.art_dir), "runner")
        self.store.migrate()

    def worker_argv(self) -> list[str]:
        return [sys.executable, "-m", "proto_reconciler.worker"]

    def submit(self, run_id: str, plan: Plan) -> None:
        self.store.create_run(run_id, plan)

    def decide_gate(self, run_id: str, step_id: str, decision: Literal["approve", "reject"]) -> None:
        self.store.decide(run_id, step_id, decision)

    def replan(self, run_id: str, plan: Plan) -> int:
        return self.store.replan(run_id, plan)[0]

    def status(self, run_id: str) -> Literal["running", "waiting", "succeeded", "failed", "cancelled"]:
        return self.store.run_status(run_id)

    def replay_offline(self, run_id: str, art_dir: Path) -> None:
        """Re-derive every artifact from the journal's `ok` responses and the gate decisions: no driver, no sleeping."""
        view, gates, journal = self.store.replay_rows(run_id)
        digests: dict[str, str] = {}
        for s in view.plan.steps:  # plan order is topological (Plan validates the DAG)
            if s.gate and s.id in gates:
                digests[s.id] = gate_digest(s.id, gates[s.id])
            elif s.calls and view.steps[s.id].status == "done":
                inputs = {n: digests[n] for n in s.needs}
                responses = [journal[(call_key(run_id, s.id, q), call_digest(inputs, c))] for q, c in enumerate(s.calls, 1)]
                data = artifact_bytes(s.id, inputs, responses)
                target = Path(art_dir) / run_id / f"{s.id}.json"
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
                digests[s.id] = sha256_hex(data)

    def extra_criteria(self) -> dict:
        from .criteria import EXTRA

        return EXTRA

    # ---- hooks of criteria.py
    def fork(self, run_id: str, new_run_id: str, from_step: str) -> dict[str, str]:
        """c9: a new run reusing, by artifact hash, every done step outside `from_step` and its dependents."""
        view = self.store.load(run_id)
        redo = {from_step}
        for s in view.plan.steps:  # topological
            if redo & set(s.needs):
                redo.add(s.id)
        reuse = {sid: row.sha for sid, row in view.steps.items() if row.status == "done" and sid not in redo}
        for sid, sha in reuse.items():
            if view.plan.step(sid).calls:  # gates and effects have no file
                data = (self.art_dir / run_id / f"{sid}.json").read_bytes()
                if sha256_hex(data) != sha:
                    raise RuntimeError(f"artifact {run_id}/{sid}.json does not match its recorded sha256")
                (self.art_dir / new_run_id).mkdir(parents=True, exist_ok=True)
                (self.art_dir / new_run_id / f"{sid}.json").write_bytes(data)
        self.store.create_run(new_run_id, view.plan, reuse)
        return reuse

    def events(self, run_id: str) -> list[dict]:
        """The run's named events (run.claimed, run.fenced, call.reissued_uncommitted, step.queued, gate.decided, ...)."""
        return self.store.events(run_id)

    def gate_outcome(self, run_id: str, step_id: str) -> tuple[str, str] | None:
        """(decision, reason) of the step's latest resolved gate, reason `owner` or `timeout`."""
        return self.store.gate_outcome(run_id, step_id)

    def terminate_lease(self, worker_id: str) -> tuple[int, datetime]:
        """pg_terminate_backend on the worker's lease connection: (connections ended, database time after)."""
        return self.store.terminate_lease(worker_id)


ADAPTER = ReconcilerAdapter()
