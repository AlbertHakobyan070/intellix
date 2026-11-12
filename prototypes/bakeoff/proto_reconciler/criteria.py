"""Reconciler criteria for the ADR-0001 confirming re-run, on the same Ctx, workers, recorder and detectors as 1-6.

* 6 is the harness's shared c6, run unchanged, plus ADR-0001's adversarial lease-kill scenario; it passes only if both do.
* 7, 8, 9 and 11 are proto_dbos/criteria.py ported to a substrate-neutral form: they read recorder rows, the Adapter
  protocol and four adapter hooks (fork, gate_outcome, events, terminate_lease), never a substrate's own tables.
* 10 (DBOS system-database coexistence) is n/a: harness.run.NOT_APPLICABLE.
Scenarios on their own small plans fix every call's wall-clock seconds at any time_scale; the seconds are REAL_S so the
hermetic tests can shorten them. ADR-0001 needs 1-9 and 11 to pass at time_scale 1.0 (harness.results.decide_reconciler).
"""
from __future__ import annotations

import os
import time
from collections.abc import Callable
from typing import Any

from harness.adapter import CriterionTimeout, Ctx
from harness.criteria import SHARED, _criterion
from harness.detect import double_charges, duplicate_effects, overlapping_drivers, reissued_calls
from harness.digest import digest_tree
from harness.fakes import call_key
from harness.plan import CallSpec, EffectSpec, Plan, StepSpec

KILLED = -9
LEASE_LOST = 70            # kernel.EXIT_LEASE_LOST
SHORT_TIMER_S = 30         # contract §6
REAL_S = {"gate_call": 0.3, "dead_approve": 5.0, "dead_timeout": 10.0, "fork_call": 0.5, "recovery_call": 0.5,
          "dag_slow": 6.0, "dag_fast": 1.0, "lease_call": 3.0, "cut_call": 20.0, "exit": 60.0}
_Outcome = tuple[bool, str, dict[str, Any]]


def _fixed(plan: Plan, ctx: Ctx, real_s: float) -> Plan:
    lat = real_s / ctx.time_scale
    return plan.model_copy(update={"steps": [s.model_copy(update={"calls": [c.model_copy(update={"latency_s": lat})
                                                                            for c in s.calls]}) for s in plan.steps]})


def _wait(ctx: Ctx, pred: Callable[[], bool], real_s: float, what: str, poll_s: float | None = None) -> None:
    """ctx.wait_until in wall-clock seconds; `poll_s` slows the polling of long waits (a 24 h gate)."""
    keep = ctx.poll_s
    ctx.poll_s = poll_s or keep
    try:
        ctx.wait_until(pred, real_s / ctx.time_scale, what)
    finally:
        ctx.poll_s = keep


def _events(ctx: Ctx, rid: str, event: str, step: str | None = None) -> list:
    return [e for e in ctx.recorder.snapshot(rid).events if e.event == event and step in (None, e.step_id)]


def _worker_of(ident: str) -> str:
    """worker@host:pid:epoch -> worker (the runner's worker id)."""
    return ident.split("@", 1)[0]


def _complete(ctx: Ctx, rid: str, real_s: float = 120) -> None:
    """Approve s4 when it waits, then wait for success (a worker must already be running)."""
    ad = ctx.adapter
    _wait(ctx, lambda: ad.status(rid) in ("waiting", "succeeded"), real_s, f"{rid}: gate waiting or success")
    if ad.status(rid) == "waiting":
        ad.decide_gate(rid, "s4", "approve")
    _wait(ctx, lambda: ad.status(rid) == "succeeded", real_s, f"{rid} to succeed")


# ---- 6: shared c6 + lease-kill
def _lease_plan(ctx: Ctx, tag: str) -> Plan:
    """k1 (two calls) -> k2 (one call) -> k3 (the L3 outbox effect); the lease is cut during k1's first call, which
    outlasts the criterion's detection of it, the successor's claim and (probe leg) the 5 s probe."""
    first = REAL_S["cut_call"]

    def calls(*specs: tuple[str, float]) -> list[CallSpec]:
        return [CallSpec(kind=k, latency_s=s / ctx.time_scale) for k, s in specs]

    effect = EffectSpec(kind="outbox", level="L3", effect_key="publish:{run_id}")
    return Plan(plan_id=f"c6-{tag}", gate_timeout_s=ctx.plan.gate_timeout_s, steps=[
        StepSpec(id="k1", name="k1", needs=[], calls=calls(("tool", first), ("llm", REAL_S["lease_call"]))),
        StepSpec(id="k2", name="k2", needs=["k1"], calls=calls(("llm", REAL_S["lease_call"]))),
        StepSpec(id="k3", name="k3", needs=["k2"], effect=effect)])


def _lease_kill(ctx: Ctx, tag: str) -> _Outcome:
    """ADR-0001's c6 scenario: pg_terminate_backend on the leasing worker's lease connection while k1's first call is in
    the air. "fence": probes are slower than the call (RECONCILER_PROBE_S=3600), so the old driver's next write meets
    the new epoch and is Fenced; it then fails on its dead lease and exits 70. "probe": the default 5 s probe sees the
    dead lease first, cancels the call and exits 70 without a write. Both: the other worker re-issues only the `issued`
    call, with call.reissued_uncommitted; 0 double charges, 1 effect, 0 overlapping worker@host:pid:epoch drive spans."""
    for w in ctx.workers:
        w.terminate()
    ad, rid, k1 = ctx.adapter, f"{ctx.run_id}-{tag}", call_key(f"{ctx.run_id}-{tag}", "k1", 1)
    keep = os.environ.get("RECONCILER_PROBE_S")
    try:
        if tag == "fence":
            os.environ["RECONCILER_PROBE_S"] = "3600"   # inherited by the two workers spawned below
        ad.submit(rid, _lease_plan(ctx, tag))
        workers = [ctx.start_worker(), ctx.start_worker()]
    finally:
        if keep is None:
            os.environ.pop("RECONCILER_PROBE_S", None)
        else:
            os.environ["RECONCILER_PROBE_S"] = keep

    def leaser() -> str | None:  # the drive identity that issued k1's first call and still holds an open span
        rows = ctx.recorder.snapshot(rid)
        spans = [d.worker_id for d in rows.drives if d.ended_at is None]
        issued = [c.worker_id for c in rows.calls if c.call_key == k1]
        return spans[0] if len(spans) == 1 and issued == spans else None

    try:
        _wait(ctx, lambda: leaser() is not None, 60, f"{tag}: k1's first call issued under one open drive span")
        ident = leaser()
        old = next(w for w in workers if w.worker_id == _worker_of(ident))
        other = next(w for w in workers if w is not old)
        killed, cut_at = ad.terminate_lease(old.worker_id)
        t0 = time.monotonic()
        rc = old.wait(REAL_S["exit"])
        exit_s = time.monotonic() - t0
        _wait(ctx, lambda: ad.status(rid) in ("succeeded", "failed", "cancelled"), 120, f"{tag}: run to end on {other.worker_id}")
    except CriterionTimeout as e:
        return False, f"lease-kill {tag}: {e}", {}
    status = ad.status(rid)
    rows, evs = ctx.recorder.snapshot(rid), ad.events(rid)
    late = sorted({type(r).__name__ for r in (*rows.calls, *rows.ledger, *rows.writes, *rows.effects)
                   if _worker_of(r.worker_id) == old.worker_id and r.at > cut_at})
    fenced = [e for e in evs if e["kind"] == "run.fenced" and e["actor"] == ident]
    ops = [e["detail"].get("op") for e in fenced]
    reissued = reissued_calls(rows.calls)
    flagged = sorted({e["detail"]["call_key"] for e in evs if e["kind"] == "call.reissued_uncommitted"})
    dc, dup, overlaps = double_charges(rows.ledger), duplicate_effects(rows.effects), overlapping_drivers(rows.drives)
    took = sorted({d.worker_id for d in rows.drives if _worker_of(d.worker_id) == other.worker_id})
    # fence leg, ADR-0001: its next write, k1's call_commit, is Fenced; a "load" fence is Driver.run's re-read, not a write
    write_was_fenced = ops[:1] == ["call_commit"] if tag == "fence" else not fenced
    ok = (killed == 1 and rc == LEASE_LOST and status == "succeeded" and not late and reissued == flagged == [k1]
          and write_was_fenced and not dc and not dup and len(rows.effects) == 1 and not overlaps and bool(took))
    text = (f"lease-kill {tag}: run {status}; terminated {killed} lease connection of {ident}; it exited {rc!r} "
            f"{exit_s:.1f}s later "
            f"(want {LEASE_LOST}); its writes after the cut {late or 'none'}; run.fenced by it "
            f"{ops} (want {'call_commit first' if tag == 'fence' else 'none'}); taken over by {took}; "
            f"re-issued {reissued}, flagged call.reissued_uncommitted {flagged} (want [{k1}]); double charges {dc}; "
            f"duplicate effects {dup}; effects {len(rows.effects)}; overlapping drive pairs {len(overlaps)}")
    return ok, text, {f"{tag}_exit_s": round(exit_s, 2), f"{tag}_overlaps": len(overlaps), f"{tag}_reissued": len(reissued)}


@_criterion(6, "single_driver")
def c6_single_driver(ctx: Ctx) -> _Outcome:
    shared = SHARED[6](ctx)   # the harness criterion, unchanged; it stops its own workers
    legs = [_lease_kill(ctx, "fence"), _lease_kill(ctx, "probe")]
    meas = {**shared.measurements, **{k: v for _, _, m in legs for k, v in m.items()}}
    ok = shared.status == "pass" and all(ok for ok, _, _ in legs)
    return ok, " | ".join([f"shared c6 {shared.status}: {shared.evidence}", *(t for _, t, _ in legs)]), meas


# ---- 7: durable gate
def _gate_plan(ctx: Ctx, timeout_s: int) -> Plan:
    """s4 gate (no upstream), then s6 and the s7 effect: the gate is the only thing the scenario waits for."""
    p = _fixed(ctx.plan, ctx, REAL_S["gate_call"])
    steps = [p.step("s4").model_copy(update={"needs": []}), p.step("s6").model_copy(update={"needs": ["s4"]}), p.step("s7")]
    return p.model_copy(update={"gate_timeout_s": timeout_s, "steps": steps})


def _gate_leg(ctx: Ctx, tag: str, timeout_s: int, approve: bool) -> _Outcome:
    """kill -9 the worker while the gate waits (KILL_AT=gate.waiting:1), leave the run dead a while, recover on a new worker."""
    for w in ctx.workers:  # a live worker of the previous leg would take this gate before the doomed one
        w.terminate()
    ad, rid, plan = ctx.adapter, f"{ctx.run_id}-{tag}", _gate_plan(ctx, timeout_s)
    ad.submit(rid, plan)
    rc = ctx.start_worker("gate.waiting:1").wait(ctx.slack_s)
    waiting = len(_events(ctx, rid, "gate_waiting"))
    if rc != KILLED or waiting != 1:
        return False, f"{tag}: worker exit {rc!r} (want SIGKILL) / gate_waiting events {waiting}", {}
    time.sleep(REAL_S["dead_approve" if approve else "dead_timeout"])  # nobody alive: a non-durable timer restarts below
    w2 = ctx.start_worker()
    if approve:
        _wait(ctx, lambda: any(_worker_of(d.worker_id) == w2.worker_id for d in ctx.recorder.snapshot(rid).drives), 60,
              f"{w2.worker_id} to take the run over")
        ad.decide_gate(rid, "s4", "approve")
        _wait(ctx, lambda: ad.status(rid) == "succeeded", 60, "run to succeed after approve")
        n = len(ctx.recorder.snapshot(rid).effects)
        return n == 1, f"{tag}: gate survived SIGKILL, re-driven by {w2.worker_id}, approve applied, effects {n}", \
            {f"{tag}_effects": n}
    _wait(ctx, lambda: _events(ctx, rid, "gate_resolved") or w2.poll() is not None, timeout_s + 15,
          "the durable timeout to resolve the gate", 1.0)
    if not _events(ctx, rid, "gate_resolved"):   # fail fast: the only live worker exited while the gate waited
        return False, f"{tag}: {w2.worker_id} exited {w2.poll()!r} while the gate waited", {}
    _wait(ctx, lambda: ad.status(rid) in ("succeeded", "failed", "cancelled"), 30, "the run to end after the timeout")
    waited, resolved = _events(ctx, rid, "gate_waiting")[0].at, _events(ctx, rid, "gate_resolved")[0].at
    elapsed = (resolved - waited).total_seconds()
    took = min(d.started_at for d in ctx.recorder.snapshot(rid).drives if _worker_of(d.worker_id) == w2.worker_id)
    dead = (took - waited).total_seconds()   # database clock: w1 announced the gate and died; w2 claimed the run
    outcome, default = ad.gate_outcome(rid, "s4"), plan.step("s4").gate.default_on_timeout
    status, s6 = ad.status(rid), _events(ctx, rid, "started", "s6")
    ok = 0.9 * timeout_s <= elapsed <= timeout_s + 10 and outcome == (default, "timeout") and status == "cancelled" and not s6
    return ok, (f"{tag}: gate resolved {elapsed:.1f}s after it began waiting (timer {timeout_s}s, no live worker for "
                f"{dead:.1f}s of it); outcome {outcome} (want ({default!r}, 'timeout')); run {status}; s6 started {len(s6)}"), \
        {f"{tag}_elapsed_s": round(elapsed, 2), f"{tag}_dead_s": round(dead, 2), f"{tag}_decision": str(outcome)}


@_criterion(7, "gate_survives_kill_and_24h_timeout")
def c7_gate_durable(ctx: Ctx) -> _Outcome:
    full, short = ctx.plan.gate_timeout_s, SHORT_TIMER_S
    real = round(full * ctx.time_scale)
    legs = [_gate_leg(ctx, "approve", short, True), _gate_leg(ctx, "short", short, False),
            _gate_leg(ctx, "real", real, False)]
    meas = {k: v for _, _, m in legs for k, v in m.items()}
    meas["timer_shortened"] = f"shortened {full}→{short}"
    meas["timer"] = f"real {full}" if real == full else f"shortened {full}→{short}"   # contract §6 values, exactly
    if real != full:
        meas["timer_scaled"] = f"scaled {full}x{ctx.time_scale:g}={real}"
    # contract §6: pass only with the real full-length leg; a scaled timer cannot pass
    return all(ok for ok, _, _ in legs) and real == full, " | ".join(t for _, t, _ in legs), meas


# ---- 8: dynamic DAG
def _dag_plan(ctx: Ctx) -> Plan:
    def step(i: str, needs: list[str], secs: float) -> StepSpec:
        return StepSpec(id=i, name=i, needs=needs, calls=[CallSpec(kind="tool", latency_s=secs / ctx.time_scale)])

    slow, fast = REAL_S["dag_slow"], REAL_S["dag_fast"]
    return Plan(plan_id="c8", gate_timeout_s=30,
                steps=[step("a", [], slow), step("b", [], fast), step("after_a", ["a"], fast), step("after_b", ["b"], fast)])


def _run_dag(ctx: Ctx, rid: str, kill_at: str) -> tuple[list[str], list[str]]:
    """Completion order (recorder `finished` events) and the worker of each completion."""
    ctx.adapter.submit(rid, _dag_plan(ctx))
    w = ctx.start_worker(kill_at)
    if kill_at:
        if w.wait(120) != KILLED:
            raise RuntimeError(f"{w.worker_id} was not killed at {kill_at}")
        ctx.start_worker()
    _wait(ctx, lambda: ctx.adapter.status(rid) == "succeeded", 120, f"{rid} to succeed")
    done = _events(ctx, rid, "finished")
    return [e.step_id for e in done], [_worker_of(e.worker_id) for e in done]


@_criterion(8, "dynamic_dag_replays_after_kill")
def c8_dynamic_dag(ctx: Ctx) -> _Outcome:
    """b (fast) and its follower finish before a (slow) and its follower: the driver schedules each dependent the moment
    its input exists. Killed at a's commit (call.committed:3), the run re-driven by another worker completes in the same
    order with the same artifacts, and the offline replay re-derives them byte for byte."""
    base, _ = _run_dag(ctx, f"{ctx.run_id}-base", "")
    ctx.workers[-1].terminate()
    killed, by = _run_dag(ctx, f"{ctx.run_id}-kill", "call.committed:3")
    trees = {t: digest_tree(ctx.art_dir / f"{ctx.run_id}-{t}") for t in ("base", "kill")}
    ctx.adapter.replay_offline(f"{ctx.run_id}-kill", ctx.art_dir / "_replay")
    replay = digest_tree(ctx.art_dir / "_replay" / f"{ctx.run_id}-kill")
    want = ["b", "after_b", "a", "after_a"]
    ok = base == killed == want and len(set(by)) == 2 and trees["base"] == trees["kill"] == replay and len(replay) == 4
    return ok, (f"completion order without a crash {base}; after kill -9 at call.committed:3 and recovery {killed} "
                f"(want {want}), completed by {sorted(set(by))}; artifacts equal (base, killed, replay of killed): "
                f"{trees['base'] == trees['kill'] == replay} ({len(replay)} files)"), {"workers": len(set(by)),
                                                                                         "artifacts": len(replay)}


# ---- 9: fork
@_criterion(9, "fork_reuses_by_hash")
def c9_fork(ctx: Ctx) -> _Outcome:
    ad, plan = ctx.adapter, _fixed(ctx.plan, ctx, REAL_S["fork_call"])
    ad.submit(ctx.run_id, plan)
    ctx.start_worker()
    _complete(ctx, ctx.run_id)
    fork = f"{ctx.run_id}-fork"
    reused = ad.fork(ctx.run_id, fork, "s5")
    _complete(ctx, fork)
    rows = ctx.recorder.snapshot(fork)
    called, written = {c.step_id for c in rows.calls}, {w.step_id for w in rows.writes}
    upstream = {s for s in reused if plan.step(s).calls}
    same = digest_tree(ctx.art_dir / ctx.run_id) == digest_tree(ctx.art_dir / fork)
    ok = bool(upstream) and not called & upstream and not written & upstream and {"s5", "s6"} <= called and same
    return ok, (f"fork from s5 reused {sorted(reused)} by sha256 (calls rows for them: {sorted(called & upstream)}, writes: "
                f"{sorted(written & upstream)}); re-ran {sorted(called)}; artifact trees identical: {same}"), \
        {"reused_steps": len(reused), "rerun_steps": len(called)}


# ---- 11: recovery by another worker
@_criterion(11, "recovery_by_another_worker")
def c11_other_worker(ctx: Ctx) -> _Outcome:
    ad, plan = ctx.adapter, _fixed(ctx.plan, ctx, REAL_S["recovery_call"])
    ad.submit(ctx.run_id, plan)
    w1 = ctx.start_worker("call.committed:2")
    if w1.wait(120) != KILLED:
        return False, f"{w1.worker_id} was not killed", {}
    ev = ctx.rows().events
    began = {e.step_id for e in ev if e.event == "started" and _worker_of(e.worker_id) == w1.worker_id}
    pending = sorted(began - {e.step_id for e in ev if e.event == "finished"})   # in flight when w1 died
    w2 = ctx.start_worker()   # a different worker id; w1's lease died with its process
    _complete(ctx, ctx.run_id)
    rows, evs = ctx.rows(), ad.events(ctx.run_id)
    moved = sorted(s for s in pending if any(e.step_id == s and e.event == "finished" and _worker_of(e.worker_id) ==
                                             w2.worker_id for e in rows.events))
    dc, reissued = double_charges(rows.ledger), reissued_calls(rows.calls)
    flagged = sorted({e["detail"]["call_key"] for e in evs if e["kind"] == "call.reissued_uncommitted"})
    ok = bool(pending) and moved == pending and not dc and set(reissued) <= set(flagged)
    return ok, (f"{w1.worker_id} killed at call.committed:2 with steps {pending} in flight; {w2.worker_id} (another "
                f"worker id) completed {moved}; double charges {dc}; re-issued {reissued}, each flagged "
                f"call.reissued_uncommitted {flagged}"), {"inflight": len(pending), "recovered": len(moved)}


EXTRA = {6: c6_single_driver, 7: c7_gate_durable, 8: c8_dynamic_dag, 9: c9_fork, 11: c11_other_worker}
