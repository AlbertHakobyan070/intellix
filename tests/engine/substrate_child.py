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

`FixtureProgram` (M3b §11.4) is `PlanProgram`, so `schedule()` over `RunState`, with no LLM: a gate-kind step goes through the
real runtime, any other step runs the calls of its `args` as durable `llm` or `tool` calls with the ledger's hooks, ends with one
`out` artifact and, with `args["publish"]`, one L3 `external_write`. `seven_plan` is the bake-off's plan
(prototypes/bakeoff/plan.yaml) as a `PlanRevision`: `s4` is a gate-kind step and `s7` has its L3 before-gate, which the outbox's
`outbox_l3_needs_gate` requires.

    python -m tests.engine.substrate_child <conninfo> <worker> --program seven [--scale X] [--gate-timeout-s S]
        [--kill-at STEP:N] [--effects FILE]

`--kill-at` ends the process with `os._exit(137)` once call N of STEP is durable; `--effects` appends one line per effect the
worker really runs, so a parent counts them across processes.

The child prints `ready` once its LISTEN is up, stops on SIGTERM/SIGINT (`Worker.stop`) and exits 0, or 70 on a lost lease.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import signal
import sys
from collections.abc import Sequence
from pathlib import Path

from ds_agents.artifacts import registry as artifacts
from ds_agents.artifacts.cas import LocalCas
from ds_agents.budget.pg_ledger import PgLedger
from ds_agents.engine.actions import CompleteRun, FailRun, StartStep
from ds_agents.engine.gates import GatePayload, L2Body
from ds_agents.engine.lifecycle import LIVE_ATTEMPT
from ds_agents.engine.plan_program import PlanProgram
from ds_agents.engine.program import (
    Bootstrap,
    ExternalWrite,
    GateRequest,
    QuestionBatch,
    QuestionItem,
    RunSnapshot,
    StepResult,
)
from ds_agents.engine.questions import batch_id
from ds_agents.engine.runtime import RuntimeDeps
from ds_agents.engine.state import gate_id, question_id
from ds_agents.engine.substrate import CallSpec
from ds_agents.engine.substrate_reconciler import ReconcilerSubstrate, Worker
from ds_agents.events.models import AttemptError, OutputEntry
from ds_agents.outbox import enqueue_tg
from ds_agents.payloads import TgSend
from ds_agents.plan.canonical import call_key, jcs, step_key
from ds_agents.plan.catalogue import Catalogue
from ds_agents.plan.ir import (
    DEFAULT_CAPACITY,
    ArtifactContract,
    Budget,
    GatePolicy,
    GateSpec,
    InputBinding,
    OwnerAsk,
    Pins,
    PlanRevision,
    RetryPolicy,
    Step,
)

STEP_ID = "test.work"
ENGINES = "e" * 64
NO_CONTENT = Catalogue(cookbooks={}, packs={}, tables={}, checks={}, schema_ids=frozenset(), issues=())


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


class LedgerHooks:
    """CallHooks that reserve one tool_call at issue, commit it at commit and release it on error."""

    def __init__(self, ledger: PgLedger | None = None) -> None:
        self.ledger = ledger or PgLedger()

    async def on_issue(self, conn, spec, issue):
        await self.ledger.reserve(conn, run_id=spec.run_id, step_id=spec.step_id, call_key=spec.call_key, issue=issue,
                                  estimate={"tool_calls": 1})

    async def on_reissue(self, conn, spec, prior_issue, uncommitted):
        await self.ledger.release(conn, call_key=spec.call_key, issue=prior_issue)

    async def on_commit(self, conn, spec, issue, result):
        await self.ledger.commit(conn, run_id=spec.run_id, step_id=spec.step_id, call_key=spec.call_key, issue=issue,
                                 actual={"tool_calls": 1})

    async def on_error(self, conn, spec, issue, exc):
        await self.ledger.release(conn, call_key=spec.call_key, issue=issue)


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


# --- the fixture plans (M3b section 11.4) ---------------------------------------------------------------------------------------

def task(sid: str, *, needs: Sequence[str] = (), calls: Sequence[tuple[str, float]] = (("tool", 1.0),), reads: Sequence[str] = (),
         resource: str = "batch", on_exhausted: str = "abort", retry: RetryPolicy | None = None, **more) -> Step:
    """A fixture step: `calls` of (kind, seconds), `reads` the steps whose `out` it binds, plus `gate_in` (an in-step approve_l2),
    `ask_in` (an in-step batch of these question names) or `publish` (one L3 external write) in its args."""
    args = {"calls": [list(c) for c in calls]}
    for name in ("gate_in", "ask_in", "publish", "fail_first"):
        if name in more:
            args[name] = more.pop(name)
    binds = tuple(InputBinding(name=r.rsplit(".", 1)[-1], source=f"{r}.out") for r in reads)
    return Step(id=sid, title=sid, kind="free", depends_on=tuple(dict.fromkeys((*needs, *reads))), inputs=binds, args=args,
                outputs=(ArtifactContract(name="out", kind="spec.json"),),
                budget=Budget(usd=0.01, tokens=0, wall_s=3600, tool_calls=20),
                retry=retry or RetryPolicy(max_attempts=1), on_exhausted=on_exhausted, resource=resource,
                side_effect_max="L3" if "gate" in more else "L1", **more)


def gate_step(sid: str, *, needs: Sequence[str] = (), timeout_s: int = 86_400, default: str = "reject") -> Step:
    return Step(id=sid, title=sid, kind="gate", depends_on=tuple(needs),
                ask=OwnerAsk(kind="approve", prompt="Go on?", default=default, timeout_s=timeout_s),
                budget=Budget(usd=0.0, tokens=0, wall_s=3600, tool_calls=0), retry=RetryPolicy(max_attempts=1),
                on_exhausted="abort")


def fixture_plan(run: str, steps: Sequence[Step], *, revision: int = 1, parent: int | None = None, reason: str = "fixture",
                 project: str = "demo") -> PlanRevision:
    return PlanRevision(run_id=run, project=project, revision=revision, parent_revision=parent, reason=reason, tier="T2",
                        goal="fixture", success_criteria=(), data_policy="cloud_ok",
                        pins=Pins(engines_snapshot=ENGINES, cookbooks=(), skills=(), tables=(), images=(), seed_root=1),
                        params={}, inputs=(), budgets=Budget(usd=1.0, tokens=0, wall_s=3600, tool_calls=100),
                        policy=GatePolicy(auto_approve_max_usd=1.0), preregistration=None, steps=tuple(steps))


def seven_plan(run: str, *, gate_timeout_s: int = 86_400) -> PlanRevision:
    """prototypes/bakeoff/plan.yaml, seconds as there; `FixtureProgram.scale` shortens them."""
    llm, tool = "llm", "tool"
    return fixture_plan(run, (
        task("fixture.s1", calls=((tool, 60),)),
        task("fixture.s2", calls=((tool, 900),)),
        task("fixture.s3", reads=("fixture.s1",), calls=((llm, 5), (tool, 5))),
        gate_step("fixture.s4", needs=("fixture.s2",), timeout_s=gate_timeout_s),
        task("fixture.s5", reads=("fixture.s3",), calls=((llm, 10), (tool, 10), (llm, 10), (tool, 10), (llm, 10))),
        task("fixture.s6", needs=("fixture.s4",), reads=("fixture.s5",), calls=((llm, 5), (llm, 5))),
        task("fixture.s7", reads=("fixture.s6",), calls=(), publish="publish",
             gate=GateSpec(when="before", kind="approve_l3", prompt="Publish?", default="reject", timeout_s=gate_timeout_s))))


LIVE_SCALE = 0.03                                       # M3b §13 L3's time scale; L6 leg 1 replays with the same


def live_seven_plan(run: str) -> PlanRevision:
    """M3b §13 L3's plan: `seven_plan` behind a plan gate that auto-approve never passes."""
    data = seven_plan(run).model_dump()
    data |= {"goal": "L3 kill -9 live check", "policy": GatePolicy(auto_approve_max_usd=0.0).model_dump()}
    return PlanRevision.model_validate(data)


def seven_program(deps: RuntimeDeps) -> FixtureProgram:
    """`dsa replay <L3's run> --audit --program tests.engine.substrate_child:seven_program` (M3b §13 L6 leg 1, B-47)."""
    return FixtureProgram(live_seven_plan, scale=LIVE_SCALE, deps=deps)


class FixtureProgram(PlanProgram):
    __test__ = False

    def __init__(self, plan_of, *, scale: float = 1.0, capacity=DEFAULT_CAPACITY, kill_after: tuple[str, int] | None = None,
                 on_call=None, deps: RuntimeDeps | None = None) -> None:
        super().__init__(deps if deps is not None else RuntimeDeps(catalogue=NO_CONTENT), capacity=capacity)
        self.plan_of, self.scale, self.kill_after, self.on_call = plan_of, scale, kill_after, on_call

    async def bootstrap(self, run: RunSnapshot, blobs) -> Bootstrap:
        return Bootstrap(self.plan_of(run.run_id), f"art://{run.project_id}/sha256/{ENGINES}")

    async def run_step(self, ctx) -> StepResult:
        if ctx.step.kind == "gate":
            return await super().run_step(ctx)
        return await self.script(ctx)

    async def script(self, ctx) -> StepResult:
        """What a re-drive does again: every request comes from the plan, so `ok` calls replay from the journal."""
        step, run, args, seq = ctx.step, ctx.run.run_id, ctx.step.args, 0
        body: dict = {"step": step.id, "calls": []}
        if args.get("gate_in"):
            seq += 1
            payload = GatePayload(kind="approve_l2", title=step.id, prompt="In step", run_id=run, revision=ctx.plan.revision,
                                  step_id=step.id, body=L2Body(target=step.id, purpose="test", usd=0.0))
            decision = await ctx.gate(GateRequest(gate_id(run, f"{step.id}:{ctx.attempt}:{seq}:approve_l2"), "approve_l2",
                                                  payload, "reject", args["gate_in"] if args["gate_in"] is not True else None))
            body["decision"] = decision.action
        if args.get("ask_in"):
            seq += 1
            slot = f"{step.id}:{ctx.attempt}:{seq}:ask_owner"
            items = tuple(QuestionItem(question_id(run, f"{slot}:{i}"), f"{name}: why?",
                                       default_option=name if "default" in name else None)
                          for i, name in enumerate(args["ask_in"]))
            answers = await ctx.questions(QuestionBatch(batch_id(run, slot), items, 3600))
            body["answers"] = [[a.status, a.option, a.value] for a in answers]
        hooks = LedgerHooks(ctx.ledger)
        for kind, seconds in args["calls"]:
            seq += 1
            spec = CallSpec(run_id=run, revision=ctx.plan.revision, step_id=step.id, attempt=ctx.attempt, call_seq=seq,
                            step_key=ctx.step_key, kind=kind, name="fixture.call", side_effect="L0",
                            request={"step": step.id, "seq": seq})

            async def thunk(seq=seq, seconds=seconds):
                if self.on_call is not None:
                    await self.on_call(step.id, seq, ctx.attempt)
                await asyncio.sleep(seconds * self.scale)
                return {"step": step.id, "seq": seq}

            body["calls"].append(await ctx.durable_call(spec, thunk, hooks=hooks))
            if self.kill_after == (step.id, seq):
                os._exit(137)                           # once the call is durable: `ok` in the journal
        if args.get("publish"):
            seq += 1
            key = call_key(run_id=run, step_key=ctx.step_key, attempt=ctx.attempt, call_seq=seq)
            gid = gate_id(run, f"{step.id}:{ctx.step_key}:before:approve_l3")
            write = ExternalWrite(key, args["publish"], "L3", gid, {"effect": f"publish:{run}"})
            body["written"] = await ctx.external_write(write)
        if args.get("fail_first") and ctx.attempt == 1:
            return StepResult("failed", error=AttemptError(failure=args["fail_first"], message="planted"))
        data = jcs(body)
        sha = await ctx.blobs.put_bytes(data)
        out = OutputEntry(name="out", alias=f"art://{ctx.plan.project}/{run}/{step.id}/out", sha256=sha)

        async def finish(conn, _seq: int) -> None:
            await artifacts.register(conn, alias=out.alias, sha256=sha, kind="spec.json", media_type="application/json",
                                     size_bytes=len(data), revision=ctx.plan.revision, attempt=ctx.attempt, storage="cas",
                                     location=f"sha256/{sha[:2]}/{sha[2:4]}/{sha}", actor="system")

        return StepResult("succeeded", outputs=(out,), finish=finish)


def file_effect(path: Path):
    """The effect of an L3 write: one line in `path`, so a parent counts what really ran across processes."""
    async def effect(write: ExternalWrite):
        with path.open("a", encoding="utf-8") as out:
            out.write(json.dumps({"key": write.call_key, "kind": write.kind}) + "\n")
            out.flush()
            os.fsync(out.fileno())
        return {"written": True, "kind": write.kind}
    return effect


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
    parser.add_argument("--program", choices=("test", "seven"), default="test")
    parser.add_argument("--scale", type=float, default=1.0)
    parser.add_argument("--gate-timeout-s", type=int, default=86_400)
    parser.add_argument("--kill-at", default=None)
    parser.add_argument("--effects", default=None)
    args = parser.parse_args(argv)
    blobs = LocalCas(Path(args.blobs)) if args.blobs else Blobs()
    sub = ReconcilerSubstrate(args.conninfo, blobs=blobs, worker=args.worker)
    await sub.launch()
    if args.program == "seven":
        kill = (args.kill_at.split(":")[0], int(args.kill_at.split(":")[1])) if args.kill_at else None
        program = FixtureProgram(lambda run: seven_plan(run, gate_timeout_s=args.gate_timeout_s), scale=args.scale,
                                 kill_after=kill)
    else:
        program = TestProgram(calls=args.calls, call_s=args.call_s, kill_after=args.kill_after, resource=args.resource,
                              hold=Path(args.hold) if args.hold else None)
    worker = Worker(sub, program, ledger=PgLedger(), probe_s=args.probe_s, claim_poll_s=0.2, drive_poll_s=1.0,
                    effect=file_effect(Path(args.effects)) if args.effects else None)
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
