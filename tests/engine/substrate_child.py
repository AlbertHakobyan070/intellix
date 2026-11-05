"""The test program of the substrate tests (docs/contracts/M2b.md §11) and the child process that runs a real `Worker` with it.

`TestProgram` is one `batch` step (`test.work`) of `calls` durable calls (kind `tool`, L0), each `call_s` long, that ends with one
L1 outbox enqueue in its finish transaction: the "effect", deduplicated by the key `<run>:effect`. Its `schedule` follows
M2b §8.2's table (start, resume, complete, fail, next attempt after a cancel). With `kill_after = n` the process dies with
`os._exit(137)` after call n returns and before its commit. With `hold = PATH` a call returns only once that file exists (after
its `call_s`): the lease-kill legs open it when they choose, so no timing on a loaded PC decides which leg ran (B-14).

    python -m tests.engine.substrate_child <conninfo> <worker> [--call-s S] [--calls N] [--kill-after N] [--probe-s S]
        [--resource CLASS] [--blobs DIR] [--hold FILE]

`--blobs DIR` stores the journal's bodies in a `LocalCas` at DIR, so a restarted child replays the `ok` calls of a killed one;
without it they live in memory, for the process only.

The child prints `ready` once its LISTEN is up, stops on SIGTERM/SIGINT (`Worker.stop`) and exits 0, or 70 on a lost lease.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import os
import signal
import sys
from pathlib import Path

from ds_agents.artifacts.cas import LocalCas
from ds_agents.budget.pg_ledger import PgLedger
from ds_agents.engine.actions import CompleteRun, FailRun, StartStep
from ds_agents.engine.lifecycle import LIVE_ATTEMPT
from ds_agents.engine.program import Bootstrap, RunSnapshot, StepResult
from ds_agents.engine.substrate import CallSpec
from ds_agents.engine.substrate_reconciler import ReconcilerSubstrate, Worker
from ds_agents.outbox import enqueue_tg
from ds_agents.payloads import TgSend
from ds_agents.plan.canonical import step_key
from ds_agents.plan.ir import Budget, GatePolicy, Pins, PlanRevision, RetryPolicy, Step

STEP_ID = "test.work"
ENGINES = "e" * 64


class Blobs:
    """An in-memory BlobStore (put_bytes, get_bytes): the journal's bodies live for the process only, as the test needs."""

    def __init__(self) -> None:
        self.blobs: dict[str, bytes] = {}

    async def put_bytes(self, data: bytes) -> str:
        sha = hashlib.sha256(data).hexdigest()
        self.blobs.setdefault(sha, data)
        return sha

    async def get_bytes(self, sha256: str) -> bytes:
        return self.blobs[sha256]


class TestProgram:
    __test__ = False                                    # not a pytest class

    def __init__(self, *, calls: int = 5, call_s: float = 0.0, kill_after: int | None = None, resource: str = "batch",
                 on_call=None, hold: Path | None = None) -> None:
        self.calls, self.call_s, self.kill_after, self.resource, self.on_call = calls, call_s, kill_after, resource, on_call
        self.hold = hold

    def plan(self, run: RunSnapshot) -> PlanRevision:
        step = Step(id=STEP_ID, title="Test work", kind="free", resource=self.resource,
                    budget=Budget(usd=1.0, tokens=0, wall_s=3600, tool_calls=self.calls),
                    retry=RetryPolicy(max_attempts=1), on_exhausted="abort", side_effect_max="L1")
        return PlanRevision(run_id=run.run_id, project=run.project_id, revision=1, parent_revision=None, reason="intake",
                            tier="T0", goal="test", success_criteria=(), data_policy=run.data_policy,
                            pins=Pins(engines_snapshot=ENGINES, cookbooks=(), skills=(), tables=(), images=(), seed_root=1),
                            params={}, inputs=(), budgets=Budget(usd=1.0, tokens=0, wall_s=3600, tool_calls=self.calls),
                            policy=GatePolicy(auto_approve_max_usd=1.0), preregistration=None, steps=(step,))

    async def bootstrap(self, run: RunSnapshot, blobs) -> Bootstrap:
        return Bootstrap(self.plan(run), f"art://{run.project_id}/sha256/{ENGINES}")

    def schedule(self, run: RunSnapshot) -> tuple:
        rev = run.revision
        if rev is None:
            return ()
        key = step_key(plan=rev, step_id=STEP_ID, inputs={}, image=None)
        mine = [a for a in run.attempts if a.step_id == STEP_ID]
        new = StartStep(step_id=STEP_ID, revision=1, attempt=len(mine) + 1, resource=self.resource, step_key=key, inputs=(),
                        image=None)
        if not mine:
            return (new,)
        a = mine[-1]
        if a.status in LIVE_ATTEMPT:
            if a.substrate_ref in run.attached:
                return ()
            return (StartStep(step_id=STEP_ID, revision=a.revision, attempt=a.attempt, resource=a.resource, step_key=a.step_key,
                              inputs=(), image=None, resume=True),)
        if a.status == "succeeded":
            return (CompleteRun(revision=1, status="completed", reason="answered"),)
        if a.status == "failed":
            return (FailRun(revision=1, reason=f"abort:{STEP_ID}:{a.error.failure if a.error else 'error'}", step_id=STEP_ID),)
        if a.status == "cancelled" and not run.drain_requested:
            return (new,)
        return ()

    async def run_step(self, ctx) -> StepResult:
        for i in range(1, self.calls + 1):
            spec = CallSpec(run_id=ctx.run.run_id, revision=ctx.plan.revision, step_id=STEP_ID, attempt=ctx.attempt, call_seq=i,
                            step_key=ctx.step_key, kind="tool", name="test.sleep", side_effect="L0", request={"i": i})

            async def thunk(i=i):
                if self.on_call is not None:
                    await self.on_call(i)
                await asyncio.sleep(self.call_s)
                while self.hold is not None and not self.hold.exists():    # held until the parent opens it
                    await asyncio.sleep(0.1)
                if self.kill_after == i:
                    os._exit(137)                       # after call i returns, before its commit
                return {"i": i}

            await ctx.durable_call(spec, thunk)
        run_id = ctx.run.run_id

        async def finish(conn, seq: int) -> None:
            await enqueue_tg(conn, TgSend(chat_id=1, text=f"effect of {run_id}"), dedupe_key=f"{run_id}:effect", run_id=run_id)

        return StepResult("succeeded", finish=finish)


async def main(argv: list[str]) -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("conninfo")
    parser.add_argument("worker")
    parser.add_argument("--call-s", type=float, default=0.0)
    parser.add_argument("--calls", type=int, default=5)
    parser.add_argument("--kill-after", type=int, default=None)
    parser.add_argument("--probe-s", type=float, default=5.0)
    parser.add_argument("--resource", default="batch")
    parser.add_argument("--blobs", default=None)
    parser.add_argument("--hold", default=None)
    args = parser.parse_args(argv)
    blobs = LocalCas(Path(args.blobs)) if args.blobs else Blobs()
    sub = ReconcilerSubstrate(args.conninfo, blobs=blobs, worker=args.worker)
    await sub.launch()
    program = TestProgram(calls=args.calls, call_s=args.call_s, kill_after=args.kill_after, resource=args.resource,
                          hold=Path(args.hold) if args.hold else None)
    worker = Worker(sub, program, ledger=PgLedger(), probe_s=args.probe_s, claim_poll_s=0.2, drive_poll_s=1.0)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, stop.set)
        except (NotImplementedError, AttributeError, ValueError):   # win32: signal.signal instead
            signal.signal(sig, lambda *_: loop.call_soon_threadsafe(stop.set))
    task = asyncio.create_task(worker.run())
    await worker.listening.wait()
    print("ready", flush=True)
    stopper = asyncio.ensure_future(stop.wait())
    await asyncio.wait({task, stopper}, return_when=asyncio.FIRST_COMPLETED)
    if not task.done():
        await worker.stop(10.0)
        await task
    await sub.close()


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1:]), loop_factory=asyncio.SelectorEventLoop if sys.platform == "win32" else None)
