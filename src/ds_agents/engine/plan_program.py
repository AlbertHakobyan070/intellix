"""PlanProgram: the `RunProgram` of a compiled plan (docs/contracts/M3b.md section 11.1; M3a section 6.5; M3a-D25, D47).

Contract:
- `schedule` is M3a's `schedule()` over the `RunState` that `load_state` built, in the driver's read transaction, from M3a section
  6.5's sources (database clock). `run_step` is `runtime.run_step`. Neither reads anything else.
- Two hooks beside the `RunProgram` protocol, which the driver calls when a program has them: `load_state(conn, run, ledger,
  blobs)` returns a `PlanSnapshot` (the run with its `state`), and `check_resume(run, plan, action)` rebuilds the inputs of a
  re-driven attempt from its own revision and raises `StepKeyMismatch` when they do not give its step key.
- For an intake revision `load_state` also sets `PlanSnapshot.proposal` (M4b §3.3): `gated` or `rejected` when the run's
  highest-numbered revision above the intake one has that status, else `none`.
- `state.replan_pending` is the applier's record: a revision proposed on this one (`parent_revision`) that is still `draft` or
  `gated`.
- `state.owner_resolved` is the (bundle_sha256, conflict_id) pairs of the run's `knowledge.conflict` events with status `resolved`
  by an `owner:` actor (M6 §3.4), read by `_OWNER_RESOLVED` beside the gates and questions.
- `_refs` copies each attempt row's `producer` onto its `OutputRef` (M6 §3.6); a row written before that field has none (null).
- A revision with the reason `intake` (M2b section 8.1) belongs to `intake`, the T0 program, when one is given: bootstrap,
  schedule and step all go to it. A run with no approved revision and no `intake` has no source of plans, and bootstrap raises
  `NoPlanSource`.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, fields
from typing import TYPE_CHECKING, Literal

from ds_agents.engine import runtime
from ds_agents.engine.schedule import _dependencies, schedule
from ds_agents.engine.state import (
    BUDGET_KINDS,
    LOCK_REASON,
    Attempt,
    Fact,
    MemoEntry,
    OutputRef,
    QuestionState,
    RunState,
    StepState,
    _steps_refs,
    late_bound_reads,
    step_image,
)
from ds_agents.engine.substrate import SubstrateError
from ds_agents.plan.canonical import step_key
from ds_agents.plan.ir import DEFAULT_CAPACITY, Capacity, GateDecision, GateState, PlanRevision, Preregistration

from .program import Bootstrap, RunSnapshot

if TYPE_CHECKING:
    from psycopg import AsyncConnection

    from ds_agents.artifacts.cas import BlobStore
    from ds_agents.budget.pg_ledger import PgLedger
    from ds_agents.engine.actions import Action, StartStep
    from ds_agents.engine.program import RunProgram, StepContext, StepResult

__all__ = ["NoPlanSource", "PlanProgram", "PlanSnapshot", "StepKeyMismatch"]

_ATTEMPTS = ("SELECT step_id, revision, attempt, status, step_key, resource, outputs, error, degradation "
             "FROM core.step_attempts WHERE run_id = %s AND status <> 'ready'")
_GATES = "SELECT id, kind, step_id, status, deadline_at, decision FROM core.gates WHERE run_id = %s"
_QUESTIONS = ("SELECT id, status, answer->>'option' FROM core.questions WHERE run_id = %s AND owner_attempt IS NULL "
              "AND step_id IS NOT NULL")
_OWNER_RESOLVED = ("SELECT DISTINCT data->>'bundle_sha256', data->>'conflict_id' FROM core.events WHERE run_id = %s "
                   "AND kind = 'knowledge.conflict' AND data->>'status' = 'resolved' AND actor LIKE %s")    # %s: 'owner:%'
_LOCKED = ("SELECT ir->'preregistration' FROM core.plan_revisions WHERE run_id = %s AND locked_at IS NOT NULL "
           "AND ir->'preregistration' <> 'null'::jsonb ORDER BY revision")
_REPLAN_PENDING = ("SELECT EXISTS (SELECT 1 FROM core.plan_revisions WHERE run_id = %s AND parent_revision = %s "
                   "AND status IN ('draft', 'gated') AND reason <> %s)")
_QUESTIONS_DUE = ("SELECT EXISTS (SELECT 1 FROM core.questions WHERE run_id = %s AND status = 'open' "
                  "AND default_option IS NOT NULL AND deadline_at <= now())")
_FORK_OF = "SELECT fork_of FROM core.runs WHERE id = %s"
_PROPOSAL = ("SELECT status FROM core.plan_revisions WHERE run_id = %s AND revision > %s ORDER BY revision DESC LIMIT 1")
_SUCCEEDED = ("SELECT step_id, attempt, step_key, outputs, substrate_ref FROM core.step_attempts "
              "WHERE run_id = %s AND status = 'succeeded'")


class StepKeyMismatch(SubstrateError):
    """A re-driven attempt's inputs, rebuilt from its own revision, do not give its step key (M3a section 6.5)."""


class NoPlanSource(SubstrateError):
    """A run with no approved revision reached a program that has nothing to bootstrap it with."""


@dataclass(frozen=True)
class PlanSnapshot(RunSnapshot):
    state: RunState | None = None        # None for a run with no approved revision, or a T0 revision
    questions_due: bool = False          # an open question with a default is past its deadline (M3b-D26)
    proposal: Literal["none", "gated", "rejected"] = "none"
        # an intake revision only (M4b §3.3): the status of the run's highest-numbered revision above it, `gated` or `rejected`


def _base(plan: PlanRevision) -> int:
    return plan.parent_revision if plan.reason == LOCK_REASON else plan.revision


def _refs(outputs: list[dict]) -> tuple[OutputRef, ...]:
    return tuple(sorted((OutputRef(name=o["name"], sha256=o["sha256"], producer=o.get("producer")) for o in outputs),
                        key=lambda r: r.name))


def _descendants(plan: PlanRevision, root: str) -> set[str]:
    """`root` and every plan step that depends on it, directly or transitively; empty when the plan has no such step."""
    if not any(s.id == root for s in plan.steps):
        return set()
    found = {root}
    grew = True
    while grew:
        grew = False
        for step in plan.steps:
            if step.id not in found and found.intersection(_dependencies(step)):
                found.add(step.id)
                grew = True
    return found


async def _memo(conn: AsyncConnection, run_id: str, plan: PlanRevision) -> tuple[MemoEntry, ...]:
    """M3a section 6.1: the nearest run first, the first succeeded attempt within a run; a fork's ancestors lose `at_step` and its
    descendants in the revision being scheduled."""
    entries: dict[str, MemoEntry] = {}
    excluded: set[str] = set()
    current: str | None = run_id
    while current is not None:
        cur = await conn.execute(_SUCCEEDED, (current,))
        for step_id, _attempt, key, outputs, ref in sorted(await cur.fetchall(), key=lambda row: (row[0], row[1])):
            if step_id not in excluded and key not in entries:
                entries[key] = MemoEntry(step_key=key, source_ref=ref, outputs=_refs(outputs))
        row = await (await conn.execute(_FORK_OF, (current,))).fetchone()
        fork_of = None if row is None else row[0]
        if fork_of is None:
            break
        excluded |= _descendants(plan, fork_of["at_step"])
        current = fork_of["run"]
    return tuple(entries[key] for key in sorted(entries))


async def _facts(plan: PlanRevision, steps: dict[str, list[Attempt]], blobs: BlobStore) -> tuple[Fact, ...]:
    """Each late-bound read of a step whose `latest` (revision R or base) succeeded or degraded and has that output, from the
    bytes, with the sha256 checked."""
    revisions = (plan.revision, _base(plan))
    facts = []
    for step_id, output in late_bound_reads(plan):
        cur = [a for a in steps.get(step_id, ()) if a.revision in revisions]
        if not cur or cur[-1].status not in ("succeeded", "degraded"):
            continue
        sha = next((o.sha256 for o in cur[-1].outputs if o.name == output), None)
        if sha is None:
            continue
        body = await blobs.get_bytes(sha)
        if hashlib.sha256(body).hexdigest() != sha:
            raise SubstrateError(f"the bytes of {step_id}.{output} do not hash to {sha}")
        facts.append(Fact(step_id=step_id, output=output, value=json.loads(body)))
    return tuple(facts)


class PlanProgram:
    def __init__(self, deps: runtime.RuntimeDeps, *, capacity: Capacity = DEFAULT_CAPACITY,
                 intake: RunProgram | None = None) -> None:
        self.deps, self.capacity, self.intake = deps, capacity, intake

    def _t0(self, plan: PlanRevision | None) -> bool:
        return self.intake is not None and plan is not None and plan.reason == "intake"

    async def bootstrap(self, run: RunSnapshot, blobs: BlobStore) -> Bootstrap:
        if self.intake is None:
            raise NoPlanSource(f"run {run.run_id} has no approved revision and nothing here plans it")
        return await self.intake.bootstrap(run, blobs)

    def schedule(self, run: RunSnapshot) -> tuple[Action, ...]:
        if run.revision is None:
            return ()
        if self._t0(run.revision):
            return self.intake.schedule(run)
        return schedule(run.revision, run.state, self.capacity)

    async def run_step(self, ctx: StepContext) -> StepResult:
        if self._t0(ctx.plan):
            return await self.intake.run_step(ctx)
        return await runtime.run_step(ctx, self.deps)

    def check_resume(self, run: RunSnapshot, plan: PlanRevision, action: StartStep) -> None:
        """M3a section 6.5: `step_key` over the inputs as section 6.3 builds them for the attempt's own revision."""
        if self._t0(plan):
            return
        step = next(s for s in plan.steps if s.id == action.step_id)
        revisions = (plan.revision, _base(plan))
        inputs: dict[str, str] = {}
        for binding in step.inputs:
            source, _, name = binding.source.rpartition(".")
            sha = None
            if source == "run":
                sha = next((i.sha256 for i in plan.inputs if i.name == name), None)
            else:
                cur = sorted((a for a in run.attempts if a.step_id == source and a.revision in revisions),
                             key=lambda a: a.attempt)
                if cur and cur[-1].status in ("succeeded", "degraded"):
                    sha = next((o.sha256 for o in cur[-1].outputs if o.name == name), None)
            if sha is not None:
                inputs[binding.name] = sha
        key = step_key(plan=plan, step_id=step.id, inputs=inputs, image=step_image(plan, step))
        if key != action.step_key:
            raise StepKeyMismatch(f"attempt {action.attempt} of {step.id}: its inputs give {key[:12]}, its row says "
                                  f"{action.step_key[:12]}")

    async def load_state(self, conn: AsyncConnection, run: RunSnapshot, ledger: PgLedger, blobs: BlobStore) -> PlanSnapshot:
        """The run as `PlanSnapshot`; in the driver's read transaction (repeatable read)."""
        base = {f.name: getattr(run, f.name) for f in fields(RunSnapshot)}
        plan = run.revision
        if plan is None:
            return PlanSnapshot(**base)
        if self._t0(plan):
            row = await (await conn.execute(_PROPOSAL, (run.run_id, plan.revision))).fetchone()
            return PlanSnapshot(**base, proposal=row[0] if row is not None and row[0] in ("gated", "rejected") else "none")
        steps: dict[str, list[Attempt]] = {}
        rows = await (await conn.execute(_ATTEMPTS, (run.run_id,))).fetchall()
        rows.sort(key=lambda r: (r[0], r[2]))
        for step_id, revision, attempt, status, key, resource, outputs, error, degradation in rows:
            steps.setdefault(step_id, []).append(Attempt(
                revision=revision, attempt=attempt, status=status, step_key=key, resource=resource,
                outputs=_refs(outputs) if status in ("succeeded", "degraded") else (),
                failure=(error or {}).get("failure") if status in ("failed", "cancelled") else None,
                degradation=degradation if status == "degraded" else None))
        gate_rows = await (await conn.execute(_GATES, (run.run_id,))).fetchall()
        question_rows = await (await conn.execute(_QUESTIONS, (run.run_id,))).fetchall()
        owner_rows = await (await conn.execute(_OWNER_RESOLVED, (run.run_id, "owner:%"))).fetchall()
        locked_rows = await (await conn.execute(_LOCKED, (run.run_id,))).fetchall()
        locked = next((p for p in (Preregistration.model_validate(r[0]) for r in locked_rows) if not _steps_refs(p)), None)
        remaining = await ledger.remaining(conn, run.run_id)
        state = RunState(
            run_id=run.run_id, revision=plan.revision, now=run.now, draining=run.drain_requested,
            replan_pending=(await (await conn.execute(_REPLAN_PENDING, (run.run_id, plan.revision, LOCK_REASON))).fetchone())[0],
            steps=tuple(StepState(step_id=sid, attempts=tuple(steps[sid])) for sid in sorted(steps)),
            gates=tuple(sorted((GateState(gate_id=gid, kind=kind, step_id=sid, status=status, deadline_at=deadline,
                                          decision=None if decision is None else GateDecision.model_validate(decision))
                                for gid, kind, sid, status, deadline, decision in gate_rows), key=lambda g: g.gate_id)),
            questions=tuple(sorted((QuestionState(question_id=qid, status=status,
                                                  option=option if status in ("answered", "defaulted") else None)
                                    for qid, status, option in question_rows), key=lambda q: q.question_id)),
            budget_left={kind: float(remaining[kind]) for kind in BUDGET_KINDS},
            memo=await _memo(conn, run.run_id, plan),
            facts=await _facts(plan, steps, blobs),
            attached=tuple(sorted(run.attached)),
            locked=locked, owner_resolved=tuple(sorted((b, c) for b, c in owner_rows)))
        due = (await (await conn.execute(_QUESTIONS_DUE, (run.run_id,))).fetchone())[0]
        return PlanSnapshot(**base, state=state, questions_due=due)
