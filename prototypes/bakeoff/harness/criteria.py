"""The six shared criteria (contract §5.6), written once and run unchanged against both prototypes.

Everything prototype-specific lives behind `Adapter` (submit/decide_gate/replan/status/replay_offline) and
`Ctx.start_worker`; nothing here may branch on which prototype is under test.
"""
from __future__ import annotations

import functools
from collections.abc import Callable
from typing import Any

from .adapter import CriterionTimeout, Ctx
from .detect import double_charges, duplicate_effects, overlapping_drivers, reissued_calls, stale_writes, start_lag
from .digest import compare, digest_tree
from .fakes import call_key
from .plan import Plan
from .results import CriterionResult

SIGKILL_RC = -9  # subprocess return code of a SIGKILLed child
_Outcome = tuple[bool, str, dict[str, Any]]


def _criterion(cid: int, name: str) -> Callable[[Callable[[Ctx], _Outcome]], Callable[[Ctx], CriterionResult]]:
    """Turn a scenario returning (ok, evidence, measurements) into a CriterionResult; always stops the workers."""
    def deco(fn: Callable[[Ctx], _Outcome]) -> Callable[[Ctx], CriterionResult]:
        @functools.wraps(fn)
        def run(ctx: Ctx) -> CriterionResult:
            try:
                ok, evidence, meas = fn(ctx)
            except CriterionTimeout as e:
                ok, evidence, meas = False, str(e), {}
            finally:
                ctx.close()
            return CriterionResult(id=cid, name=name, status="pass" if ok else "fail", evidence=evidence, measurements=meas)
        return run
    return deco


def _nominal(plan: Plan) -> float:
    """Upper bound (nominal seconds) of any wait in a scenario: every call latency added up."""
    return sum(c.latency_s for s in plan.steps for c in s.calls) + 1


def _has(ctx: Ctx, step: str, event: str) -> bool:
    return any(e.step_id == step and e.event == event for e in ctx.rows().events)


def _succeeded(ctx: Ctx) -> bool:
    return ctx.adapter.status(ctx.run_id) == "succeeded"


def _run_to_completion(ctx: Ctx) -> None:
    """Submit the plan, approve the s4 gate when it waits, wait for success."""
    n = _nominal(ctx.plan)
    ctx.adapter.submit(ctx.run_id, ctx.plan)
    ctx.start_worker()
    ctx.wait_until(lambda: _has(ctx, "s4", "gate_waiting"), n, "s4 gate_waiting")
    ctx.adapter.decide_gate(ctx.run_id, "s4", "approve")
    ctx.wait_until(lambda: _succeeded(ctx), n, "run succeeded")


@_criterion(1, "dependent_starts")
def c1_dependent_starts(ctx: Ctx) -> _Outcome:
    ctx.adapter.submit(ctx.run_id, ctx.plan)
    ctx.start_worker()
    ctx.wait_until(lambda: _has(ctx, "s3", "started"), _nominal(ctx.plan), "s3 started")
    ev = ctx.rows().events
    lag = start_lag(ev, "s3", after="s1")
    s3_start = min(e.at for e in ev if e.step_id == "s3" and e.event == "started")
    s2_finished_before = [e for e in ev if e.step_id == "s2" and e.event == "finished" and e.at <= s3_start]
    ok = lag <= 5.0 and not s2_finished_before
    # leave no pending work: a recovering worker would otherwise pick this run up during later criteria
    ctx.wait_until(lambda: _has(ctx, "s4", "gate_waiting"), _nominal(ctx.plan), "s4 gate_waiting")
    ctx.adapter.decide_gate(ctx.run_id, "s4", "approve")
    ctx.wait_until(lambda: _succeeded(ctx), _nominal(ctx.plan), "run succeeded")
    return ok, (f"s3 started {lag:.3f}s after s1 finished (limit 5s); "
                f"s2 {'was already finished' if s2_finished_before else 'was still running'} at that moment"), {"lag_s": lag}


@_criterion(2, "branch_independent")
def c2_branch_independent(ctx: Ctx) -> _Outcome:
    n = _nominal(ctx.plan)
    ctx.adapter.submit(ctx.run_id, ctx.plan)
    ctx.start_worker()
    ctx.wait_until(lambda: _has(ctx, "s4", "gate_waiting"), n, "s4 gate_waiting")
    s5_done, s6_started = _has(ctx, "s5", "finished"), _has(ctx, "s6", "started")
    if not s5_done or s6_started:
        return False, f"with the s4 gate waiting: s5 finished={s5_done}, s6 started={s6_started} (want True, False)", {}
    ctx.adapter.decide_gate(ctx.run_id, "s4", "approve")
    ctx.wait_until(lambda: _succeeded(ctx), n, "run succeeded after approve")
    ev = ctx.rows().events
    starts = {s: sum(e.step_id == s and e.event == "started" for e in ev) for s in ("s1", "s3", "s5")}
    ok = all(v == 1 for v in starts.values())
    return ok, f"s5 finished while the s4 gate waited; started counts after approve {starts} (want 1 each)", \
        {f"{s}_starts": v for s, v in starts.items()}


def _ancestors(plan: Plan, step_id: str) -> set[str]:
    out: set[str] = set()
    todo = list(plan.step(step_id).needs)
    while todo:
        sid = todo.pop()
        if sid not in out:
            out.add(sid)
            todo += plan.step(sid).needs
    return out


@_criterion(3, "kill_after_call_3")
def c3_kill_after_call_3(ctx: Ctx) -> _Outcome:
    """Kill inside s5 of the shared plan, right after s5's 3rd call is durable (contract §5.6).

    call.committed counts per process, so the n-th point is s5's 3rd call only after s5's upstream calls (s1, s3)
    committed; s2's single call is far longer than that whole path, so it cannot commit first."""
    n = _nominal(ctx.plan)
    s5 = ctx.plan.step("s5")
    upstream = _ancestors(ctx.plan, "s5")
    kill_n = sum(len(ctx.plan.step(s).calls) for s in upstream) + 3
    in_flight = {call_key(ctx.run_id, s.id, q) for s in ctx.plan.steps if s.id not in upstream | {"s5"}
                 for q in range(1, len(s.calls) + 1)}   # steps killed mid-call may legitimately re-issue their call
    ctx.adapter.submit(ctx.run_id, ctx.plan)
    killed = ctx.start_worker(kill_at=f"call.committed:{kill_n}")
    rc = killed.wait(n * ctx.time_scale + ctx.slack_s)
    if rc != SIGKILL_RC:
        return False, f"worker with KILL_AT=call.committed:{kill_n} exited with {rc!r}, expected SIGKILL ({SIGKILL_RC})", {}
    ctx.start_worker()
    ctx.wait_until(lambda: _has(ctx, "s4", "gate_waiting"), n, "s4 gate_waiting after restart")
    ctx.adapter.decide_gate(ctx.run_id, "s4", "approve")
    ctx.wait_until(lambda: _succeeded(ctx), n, "run to succeed after restart")
    rows = ctx.rows()
    issued = {seq: sum(c.seq == seq and c.step_id == "s5" for c in rows.calls) for seq in range(1, len(s5.calls) + 1)}
    dc, re = double_charges(rows.ledger), reissued_calls(rows.calls, in_flight)
    ok = all(v == 1 for v in issued.values()) and not dc and not re
    return ok, (f"issue counts per s5 call after kill+restart {issued} (want 1 each); "
                f"double charges {dc}; reissued {re}"), {"double_charges": len(dc), "reissued": len(re)}


def _replanned(plan: Plan) -> Plan:
    """Revision 2: s5 shrinks to its first 2 calls, s6 to its first call; s7 stays."""
    s5, s6 = plan.step("s5"), plan.step("s6")
    new = {"s5": s5.model_copy(update={"calls": s5.calls[:2]}), "s6": s6.model_copy(update={"calls": s6.calls[:1]})}
    return plan.model_copy(update={"steps": [new.get(s.id, s) for s in plan.steps]})


@_criterion(4, "replan_no_stale")
def c4_replan_no_stale(ctx: Ctx) -> _Outcome:
    n = _nominal(ctx.plan)
    ctx.adapter.submit(ctx.run_id, ctx.plan)
    ctx.start_worker()
    ctx.wait_until(lambda: _has(ctx, "s5", "started"), n, "s5 started")
    if _has(ctx, "s5", "finished"):
        return False, "s5 had already finished when the replan was issued; the scenario needs a replan during s5", {}
    new_plan = _replanned(ctx.plan)
    changed = {s.id for s, o in zip(new_plan.steps, ctx.plan.steps, strict=True) if s != o}
    revision = ctx.adapter.replan(ctx.run_id, new_plan)
    ctx.wait_until(lambda: _has(ctx, "s4", "gate_waiting"), n, "s4 gate_waiting")
    ctx.adapter.decide_gate(ctx.run_id, "s4", "approve")
    ctx.wait_until(lambda: _succeeded(ctx), n, "run succeeded after replan")
    rows = ctx.rows()
    stale = stale_writes(rows.writes, rows.revisions)
    rev2_writes = sum(w.revision == 2 for w in rows.writes)
    reported = {s for r in rows.revisions if r.revision == 2 for s in r.steps}  # the prototype's own changed-step set
    missing = sorted(changed - reported)   # an under-reported set would hide stale writes from the detector
    ok = revision == 2 and not stale and not missing and rev2_writes > 0 and any(r.revision == 2 for r in rows.revisions)
    return ok, (f"replan returned revision {revision} (want 2); stale writes {[(w.step_id, w.revision) for w in stale]}; "
                f"revision-2 writes {rev2_writes}; changed steps missing from revision 2 {missing}"), \
        {"stale_writes": len(stale), "revision_2_writes": rev2_writes}


@_criterion(5, "offline_replay")
def c5_offline_replay(ctx: Ctx) -> _Outcome:
    _run_to_completion(ctx)
    original = digest_tree(ctx.art_dir / ctx.run_id)
    replay_root = ctx.art_dir / "_replay"
    ctx.adapter.replay_offline(ctx.run_id, replay_root)
    diff = compare(original, digest_tree(replay_root / ctx.run_id))
    ok = diff.equal and bool(original)
    return ok, (f"{len(original)} artifacts; only in run {diff.only_a}, only in replay {diff.only_b}, differing {diff.differ}"), \
        {"artifacts": len(original)}


@_criterion(6, "single_driver")
def c6_single_driver(ctx: Ctx) -> _Outcome:
    n = _nominal(ctx.plan)
    ctx.adapter.submit(ctx.run_id, ctx.plan)
    ctx.start_worker()
    ctx.start_worker()
    ctx.wait_until(lambda: _has(ctx, "s4", "gate_waiting"), n, "s4 gate_waiting")
    ctx.adapter.decide_gate(ctx.run_id, "s4", "approve")
    ctx.wait_until(lambda: _succeeded(ctx), n, "run succeeded")
    rows = ctx.rows()
    overlaps, dups = overlapping_drivers(rows.drives), duplicate_effects(rows.effects)
    ok = not overlaps and not dups and len(rows.effects) == 1
    return ok, (f"overlapping driver pairs {len(overlaps)}; duplicate effects {dups}; "
                f"effects applied {len(rows.effects)} (want 1)"), {"overlaps": len(overlaps), "effects": len(rows.effects)}


SHARED = {1: c1_dependent_starts, 2: c2_branch_independent, 3: c3_kill_after_call_3,
          4: c4_replan_no_stale, 5: c5_offline_replay, 6: c6_single_driver}
