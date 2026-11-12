"""Adapter protocol (contract §5.6) and the scenario context handed to every criterion.

The criteria never know which prototype they drive: everything prototype-specific is behind `Adapter`, and
process management is behind `Ctx.spawn` (real subprocesses in run.py, in-process fakes in self-tests).
"""
from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol

from .plan import Plan
from .results import CriterionResult
from .rows import Rows


class Worker(Protocol):
    worker_id: str

    def poll(self) -> int | None: ...                       # None while alive; -9 after SIGKILL
    def wait(self, timeout_s: float) -> int | None: ...     # None on timeout
    def terminate(self) -> None: ...


class Adapter(Protocol):
    name: Literal["dbos", "langgraph", "reconciler"]

    def setup(self, env: dict[str, str]) -> None: ...
    def worker_argv(self) -> list[str]: ...
    def submit(self, run_id: str, plan: Plan) -> None: ...
    def decide_gate(self, run_id: str, step_id: str, decision: Literal["approve", "reject"]) -> None: ...
    def replan(self, run_id: str, plan: Plan) -> int: ...
    def status(self, run_id: str) -> Literal["running", "waiting", "succeeded", "failed", "cancelled"]: ...
    def replay_offline(self, run_id: str, art_dir: Path) -> None: ...
    def extra_criteria(self) -> dict[int, Callable[[Ctx], CriterionResult]]: ...


class CriterionTimeout(TimeoutError):
    """A scenario never reached the state the criterion waits for."""


@dataclass
class Ctx:
    adapter: Adapter
    plan: Plan
    run_id: str
    art_dir: Path                          # artifacts of this run land in art_dir/<run_id>/
    time_scale: float
    recorder: Any                          # needs snapshot(run_id) -> Rows
    spawn: Callable[[str], Worker]         # spawn(kill_at) -> a started worker process ("" = no kill)
    slack_s: float = 60.0                  # wall-clock slack added to every scaled wait
    poll_s: float = 0.05
    workers: list[Worker] = field(default_factory=list)

    def start_worker(self, kill_at: str = "") -> Worker:
        w = self.spawn(kill_at)
        self.workers.append(w)
        return w

    def rows(self) -> Rows:
        return self.recorder.snapshot(self.run_id)

    def wait_until(self, pred: Callable[[], bool], nominal_s: float, what: str) -> None:
        """Poll until pred() holds; the limit is nominal_s * time_scale + slack_s."""
        limit = nominal_s * self.time_scale + self.slack_s
        deadline = time.monotonic() + limit
        while not pred():
            if time.monotonic() > deadline:
                raise CriterionTimeout(f"timed out after {limit:.1f}s waiting for {what}")
            time.sleep(self.poll_s)

    def close(self) -> None:
        for w in self.workers:
            w.terminate()
