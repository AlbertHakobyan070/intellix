"""Section 6.6's invariants by Hypothesis (docs/contracts/M3a.md; M3-3).

Random DAGs are hand-built PlanRevisions with gates, late conditions, retries, every on_exhausted, a lock step and
critic.grounding, under random capacities and budgets. A seeded environment plays the runtime and the owner: it finishes running
attempts in a random order with random outcomes, decides gates, answers questions, loads facts (but not those of a row that
MarkDegraded wrote: apply_action records them), attaches tasks, drains and lets time pass. Every round applies schedule()'s
actions with apply_action and the environment's results with finish_attempt.

Checked on every call: determinism (equal inputs, equal outputs), the output order, no early starts, at most one live attempt per
step, capacity and gate isolation; at the end of every run, the fixpoint. With an environment that answers only the runtime and
the gates, every run reaches a terminal action or a wait on an external input within steps x (max_attempts + 3) rounds. The
golden replays in two subprocesses with different PYTHONHASHSEED values."""
from __future__ import annotations

import os
import random
import subprocess
import sys
from collections import Counter
from datetime import timedelta

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from ds_agents.engine.actions import (
    AskOwner,
    CancelAttempt,
    CompleteRun,
    ExpireGate,
    FailRun,
    LockPreregistration,
    MarkDegraded,
    MarkSkipped,
    MarkSucceeded,
    OpenGate,
    ReadyStep,
    RequestReplan,
    StartStep,
)
from ds_agents.engine.schedule import schedule
from ds_agents.engine.state import (
    Attempt,
    Fact,
    OutputRef,
    QuestionState,
    RunState,
    StepState,
    apply_action,
    finish_attempt,
    gate_id,
    late_bound_reads,
    lock_revision,
)
from ds_agents.plan.canonical import digest, substrate_ref
from ds_agents.plan.ir import Capacity, GateDecision, GateState, PlanRevision, Preregistration, RetryPolicy
from tests.engine.test_schedule import GOLDEN, NOW, RUN, after, before, mk_plan, mk_step, rebuild, sha

RESOURCES = ("interactive", "batch", "gpu", "argus")
EXHAUSTED = ("replan", "skip", "ask_owner", "abort", "degrade:fallback")
FAILURES = ("transient", "acceptance_failed", "timeout", "oom", "budget", "error")
RETRYABLE = ("transient", "acceptance_failed", "timeout", "oom")
LIVE = ("running", "waiting_gate")
GROUPS = (ExpireGate, CancelAttempt, MarkSkipped, MarkSucceeded, MarkDegraded, AskOwner, RequestReplan, OpenGate,
          LockPreregistration)
PROPS = settings(max_examples=150, deadline=None, suppress_health_check=[HealthCheck.too_slow])

# --- random plans ---------------------------------------------------------------------------------------------------------------


@st.composite
def scenarios(draw):
    n = draw(st.integers(1, 6))
    ids = [f"t.s{i}" for i in range(n)]
    deps = {sid: draw(st.lists(st.sampled_from(ids[:i]), unique=True, max_size=3)) if i else [] for i, sid in enumerate(ids)}
    with_deps = [sid for sid in ids if deps[sid]]
    lock = draw(st.sampled_from([None, *with_deps])) if with_deps else None
    below: set[str] = set()
    frontier = {lock} if lock else set()
    while frontier:
        frontier = {sid for sid in ids if set(deps[sid]) & frontier} - below
        below |= frontier
    steps = []
    for sid in ids:
        kind = "agent_task" if sid == lock else draw(st.sampled_from(("tool", "agent_task", "gate")))
        inputs = []
        for d in deps[sid]:
            if draw(st.booleans()):
                inputs.append((f"in_{d.split('.')[1]}", f"{d}.out", draw(st.booleans())))
        when = None
        if deps[sid] and draw(st.integers(0, 3)) == 0:
            d = draw(st.sampled_from(deps[sid]))
            when = draw(st.sampled_from((f"steps.{d}.out.v == 1", f"steps.{d}.extra exists", f"not steps.{d}.out.v == 1")))
        spec = None
        where = draw(st.sampled_from((None, None, "before", "after")))
        if where:
            spec = (before if where == "before" else after)(default=draw(st.sampled_from(("approve", "reject"))),
                                                            timeout_s=draw(st.sampled_from((60, 86_400))))
        retry = RetryPolicy(max_attempts=draw(st.integers(1, 3)),
                            on=tuple(draw(st.lists(st.sampled_from(RETRYABLE), unique=True))),
                            fresh_context=draw(st.booleans()), larger_profile_on_oom=draw(st.booleans()))
        steps.append(mk_step(
            sid, deps=tuple(deps[sid]), inputs=tuple(inputs), optional=("extra",) if draw(st.booleans()) else (), kind=kind,
            gate=spec, when=when, retry=retry, on_exhausted=draw(st.sampled_from(EXHAUSTED)),
            resource=None if kind == "gate" else draw(st.sampled_from(RESOURCES)),
            usd=draw(st.sampled_from((0.0, 0.5, 1.0, 2.5))),
            tool_calls=draw(st.integers(0, 3)), sandbox_cpu_s=draw(st.integers(0, 5)),
            p50=draw(st.sampled_from((None, 0.0, 1.0, 2.5, 10.0))), confirmatory=sid == lock or sid in below,
            requires_lock=sid == lock))
    if draw(st.booleans()):
        last = ids[-1]
        steps.append(mk_step("critic.grounding", kind="agent_task", deps=(last,), outputs=("grounding",),
                             retry=RetryPolicy(max_attempts=2, on=("transient",)), on_exhausted="degrade:ungrounded_report",
                             confirmatory=last == lock or last in below))
    prereg = None
    if lock:
        producer = draw(st.sampled_from(deps[lock]))
        prereg = Preregistration(primary_metric=f"$steps.{producer}.out.metric",
                                 locked={"v": f"$steps.{producer}.out.v"} if draw(st.booleans()) else {})
    capacity = Capacity(per_class={c: draw(st.sampled_from((0, 1, 1, 2, 2, 3))) for c in RESOURCES},
                        max_parallel_steps=draw(st.integers(1, 3)))
    budget = {"llm_usd": draw(st.sampled_from((-1.0, 0.5, 3.0, 50.0, 50.0))),
              "tool_calls": draw(st.sampled_from((0.0, 2.0, 100.0, 100.0))),
              "sandbox_seconds": draw(st.sampled_from((0.0, 5.0, 1000.0, 1000.0)))}
    return mk_plan(*steps, prereg=prereg), capacity, budget, draw(st.integers(0, 2**32 - 1))


# --- the environment: runtime and owner -----------------------------------------------------------------------------------------


def produce(plan: PlanRevision, sid: str, status: str, rnd: random.Random) -> tuple[OutputRef, ...]:
    step = next(s for s in plan.steps if s.id == sid)
    names = [o.name for o in step.outputs if not o.optional or (status == "succeeded" and rnd.random() < 0.5)]
    return tuple(OutputRef(name=n, sha256=sha(f"{sid}:{n}:{rnd.random()}")) for n in sorted(names))


def decided(g: GateState, action: str) -> GateState:
    return GateState(gate_id=g.gate_id, kind=g.kind, step_id=g.step_id, deadline_at=g.deadline_at,
                     status="approved" if action == "approve" else "rejected",
                     decision=GateDecision(gate_id=g.gate_id, action=action, decided_by="owner:1",
                                           payload_sha256=digest({"gate_id": g.gate_id})))


def env_round(plan: PlanRevision, state: RunState, rnd: random.Random, *, strict: bool) -> RunState:
    """One round of the world outside schedule(). `strict` finishes every live attempt and decides every open gate, and never
    answers a question, drains or lets time pass: the termination property counts rounds against it."""
    in_plan = {s.id for s in plan.steps}
    for step_state in state.steps:                     # a snapshot: `state` is rebound below
        sid = step_state.step_id
        for a in step_state.attempts:
            if a.status not in LIVE or sid not in in_plan or (not strict and rnd.random() < 0.3):
                continue
            r = rnd.random()
            if a.status == "waiting_gate":
                state = (finish_attempt(state, sid, a.attempt, status="succeeded", outputs=produce(plan, sid, "succeeded", rnd))
                         if r < 0.7 else finish_attempt(state, sid, a.attempt, status="cancelled", failure="rejected"))
            elif r < 0.65:
                state = finish_attempt(state, sid, a.attempt, status="succeeded", outputs=produce(plan, sid, "succeeded", rnd))
            elif r < 0.75:
                state = finish_attempt(state, sid, a.attempt, status="degraded", outputs=produce(plan, sid, "degraded", rnd),
                                       degradation="env_fallback")
            else:
                state = finish_attempt(state, sid, a.attempt, status="failed", failure=rnd.choice(FAILURES))
    # M3-7 loads the facts of late reads from done attempts: here those the runtime or a memo hit wrote. apply_action records
    # those of a row MarkDegraded wrote itself (section 6.4), so the environment leaves them to it
    reads, have, facts = set(late_bound_reads(plan)), {(f.step_id, f.output) for f in state.facts}, list(state.facts)
    for step_state in state.steps:
        newest = next((a for a in reversed(step_state.attempts) if a.status in ("succeeded", "degraded")), None)
        if newest is None or (newest.status == "degraded" and newest.degradation != "env_fallback"):
            continue
        for o in newest.outputs:
            if (step_state.step_id, o.name) in reads and (step_state.step_id, o.name) not in have:
                value = {"v": rnd.choice((0, 1)), "metric": "auc"}
                if not strict and rnd.random() < 0.1:
                    del value["metric"]                  # a lock that cannot resolve: lock_failed
                facts.append(Fact(step_id=step_state.step_id, output=o.name, value=value))
    gates = []
    for g in state.gates:
        if g.status == "open":
            r = rnd.random()
            if strict or r < 0.5:
                g = decided(g, "approve" if rnd.random() < 0.7 else "reject")
            elif r < 0.55:
                g = GateState(gate_id=g.gate_id, kind=g.kind, step_id=g.step_id, status="cancelled", deadline_at=g.deadline_at)
        gates.append(g)
    questions = [QuestionState(question_id=q.question_id, status="answered", option=rnd.choice(("retry", "skip", "abort")))
                 if q.status == "open" and not strict and rnd.random() < 0.6 else q for q in state.questions]
    live = [substrate_ref(RUN, a.revision, s.step_id, a.attempt) for s in state.steps for a in s.attempts if a.status in LIVE]
    return rebuild(state, gates=tuple(gates), questions=tuple(questions),
                   facts=tuple(sorted(facts, key=lambda f: (f.step_id, f.output))),
                   attached=tuple(sorted(r for r in live if strict or rnd.random() < 0.85)),
                   now=state.now if strict or rnd.random() < 0.75 else state.now + timedelta(days=2),
                   draining=state.draining or (not strict and rnd.random() < 0.04))


def apply_all(plan: PlanRevision, state: RunState, actions) -> tuple[PlanRevision, RunState]:
    """Section 6.4: after LockPreregistration the caller schedules lock_revision(plan, state.facts, revision=R + 1)."""
    next_plan = plan
    for action in actions:
        if isinstance(action, LockPreregistration):
            next_plan = lock_revision(plan, state.facts, revision=action.revision + 1)
        state = apply_action(plan, state, action)
    return next_plan, state


def simulate(plan, capacity, budget, seed, *, strict: bool, rounds: int, check=None):
    rnd = random.Random(seed)
    state = RunState(run_id=RUN, revision=1, now=NOW, budget_left=budget)
    for count in range(1, rounds + 1):
        actions = schedule(plan, state, capacity)
        if check is not None:
            check(plan, state, capacity, actions)
        ending = next((a for a in actions if isinstance(a, CompleteRun | FailRun)), None)
        if ending is not None:
            if isinstance(ending, CompleteRun) and ending.resumable:      # a drain ended: the owner sends /continue
                state = rebuild(state, draining=False)
                continue
            return plan, state, count, "terminal"
        nothing_outside = not any(a.status in LIVE for s in state.steps for a in s.attempts) and all(
            g.status != "open" for g in state.gates)
        if strict and all(isinstance(a, ReadyStep) for a in actions) and nothing_outside:
            return plan, state, count, "external"
        plan, state = apply_all(plan, state, actions)
        if state.replan_pending:
            if strict or rnd.random() < 0.3:                  # the replan waits on the planner and the owner
                return plan, state, count, "replan"
            plan = replanned(plan, rnd)
            state = rebuild(state, revision=plan.revision, replan_pending=False)
            continue                                          # the other branches are still running when the revision lands
        state = env_round(plan, state, rnd, strict=strict)
    return plan, state, rounds, "rounds"


def replanned(plan: PlanRevision, rnd: random.Random) -> PlanRevision:
    """The planner's next revision (reason "replan"): some steps change, so their keys and their readers' keys do, and a sink
    step may be gone, so live attempts of earlier revisions are kept, superseded or carried over by the memo."""
    read = {d for s in plan.steps for d in dependencies(s)}
    sinks = sorted(s.id for s in plan.steps if s.id not in read)
    gone = rnd.choice(sinks) if len(plan.steps) > 1 and rnd.random() < 0.3 else None
    steps = [s.model_dump() for s in plan.steps if s.id != gone]
    for step in steps:
        if rnd.random() < 0.4:
            step["budget"]["usd"] = 0.0 if step["budget"]["usd"] else 0.25
    return PlanRevision.model_validate({**plan.model_dump(), "revision": plan.revision + 1, "parent_revision": plan.revision,
                                        "reason": "replan", "steps": steps})


# --- the invariants -------------------------------------------------------------------------------------------------------------


def group(action) -> int:
    if isinstance(action, StartStep):
        return 9 if action.resume else 10
    if isinstance(action, ReadyStep):
        return 11
    if isinstance(action, CompleteRun | FailRun):
        return 12
    return GROUPS.index(type(action))


def dependencies(step) -> set[str]:
    return set(step.depends_on) | {b.source.rpartition(".")[0] for b in step.inputs if not b.source.startswith("run.")}


def descendants(plan: PlanRevision, sid: str) -> set[str]:
    found, frontier = set(), {sid}
    while frontier:
        frontier = {s.id for s in plan.steps if dependencies(s) & frontier} - found
        found |= frontier
    return found


def equal_inputs(plan: PlanRevision, state: RunState, capacity: Capacity):
    """Copies equal to the inputs, rebuilt from JSON and with every dict in another insertion order."""
    p = PlanRevision.model_validate_json(plan.model_dump_json())
    s = RunState.model_validate_json(state.model_dump_json())
    s = rebuild(s, budget_left=dict(reversed(list(s.budget_left.items()))))
    c = Capacity(per_class=dict(reversed(list(capacity.per_class.items()))), max_parallel_steps=capacity.max_parallel_steps)
    assert (p, s, c) == (plan, state, capacity)
    return p, s, c


def check_no_early_start(plan: PlanRevision, state: RunState, actions) -> None:
    """An oracle written from section 6.3's state table: a dependency is satisfied when its latest attempt of the current or
    base revision succeeded or degraded (and its after-gate, if any, approved), or skipped where the reader may do without it."""
    steps = {s.id: s for s in plan.steps}
    base = plan.parent_revision if plan.reason == "preregistration locked" else plan.revision
    gates = {g.gate_id: g for g in state.gates}
    attempts = {s.step_id: s.attempts for s in state.steps}

    def satisfied(reader: str, dep: str) -> bool:
        cur = [a for a in attempts.get(dep, ()) if a.revision in (plan.revision, base)]
        if not cur:
            return False
        last, step = cur[-1], steps[dep]
        if last.status in ("succeeded", "degraded"):
            if step.gate is None or step.gate.when != "after":
                return True
            g = gates.get(gate_id(RUN, f"{dep}:{last.step_key}:after:{step.gate.kind}"))
            return g is not None and (g.status == "approved" or (g.status == "expired" and g.decision.action == "approve"))
        return last.status == "skipped" and not step.requires_lock and all(
            b.optional for b in steps[reader].inputs if b.source.rpartition(".")[0] == dep)

    for action in actions:
        if isinstance(action, StartStep) and not action.resume:
            assert all(satisfied(action.step_id, d) for d in steps[action.step_id].depends_on), action


def check_capacity(plan: PlanRevision, state: RunState, capacity: Capacity, actions) -> None:
    steps = {s.id: s for s in plan.steps}
    running = Counter(a.resource for s in state.steps for a in s.attempts
                      if a.status == "running" and (s.step_id not in steps or steps[s.step_id].kind != "gate"))
    started = [steps[a.step_id] for a in actions if isinstance(a, StartStep) and not a.resume and steps[a.step_id].kind != "gate"]
    for cls in {s.resource for s in started}:
        assert running[cls] + sum(s.resource == cls for s in started) <= capacity.per_class[cls], (cls, actions)
    if started:
        assert sum(running.values()) + len(started) <= capacity.max_parallel_steps, actions


def names(action, state: RunState) -> set[str]:
    if isinstance(action, ExpireGate):
        return {g.step_id for g in state.gates if g.gate_id == action.gate_id and g.step_id is not None}
    if isinstance(action, RequestReplan):
        return {f.step_id for f in action.failures}
    sid = getattr(action, "step_id", None)
    return {sid} if sid else set()


def check_isolation(plan: PlanRevision, state: RunState, capacity: Capacity, actions) -> None:
    """Section 6.6: for a step A whose gate is open (a before- or after-gate, or A's own live attempt in waiting_gate, which for
    a step that is not of kind gate must be in cur(A)), the actions naming the other steps (B: neither A nor below A) equal
    those of the same state in which A is rejected instead: that gate rejected, or that attempt cancelled with failure
    rejected."""
    in_plan = {s.id for s in plan.steps}
    gate_kind = {s.id for s in plan.steps if s.kind == "gate"}
    cur = {plan.revision, plan.parent_revision if plan.reason == "preregistration locked" else plan.revision}
    held = [("gate", g.step_id, g.gate_id) for g in state.gates if g.status == "open" and g.step_id in in_plan]
    held += [("attempt", s.step_id, a.attempt) for s in state.steps if s.step_id in in_plan for a in s.attempts
             if a.status == "waiting_gate" and (s.step_id in gate_kind or a.revision in cur)]
    for kind, a_step, ident in held:
        if kind == "gate":
            other = rebuild(state, gates=tuple(decided(g, "reject") if g.gate_id == ident else g for g in state.gates))
        else:
            other = rebuild(state, steps=tuple(StepState(step_id=s.step_id, attempts=tuple(
                Attempt(**{**dict(a), "status": "cancelled", "failure": "rejected"}) if (s.step_id, a.attempt) == (a_step, ident)
                else a for a in s.attempts)) for s in state.steps))
        b = in_plan - {a_step} - descendants(plan, a_step)
        mine = [x for x in actions if names(x, state) & b]
        theirs = [x for x in schedule(plan, other, capacity) if names(x, other) & b]
        assert mine == theirs, (a_step, mine, theirs)


def check_call(plan: PlanRevision, state: RunState, capacity: Capacity, actions) -> None:
    assert schedule(plan, state, capacity) == actions                   # determinism, and nothing was mutated
    assert schedule(*equal_inputs(plan, state, capacity)) == actions
    assert [group(a) for a in actions] == sorted(group(a) for a in actions)
    assert all(sum(a.status in LIVE for a in s.attempts) <= 1 for s in state.steps)
    check_no_early_start(plan, state, actions)
    check_capacity(plan, state, capacity, actions)
    check_isolation(plan, state, capacity, actions)


def check_fixpoint(plan: PlanRevision, state: RunState, capacity: Capacity) -> None:
    """Section 6.6's fixpoint, with no input from outside: applying the actions and rescheduling reaches a (plan, state) S* with
    apply_all(S*, schedule(S*)) == S*. A terminal action does not stop the sequence: the actions of a run failure included,
    rescheduling must settle."""
    for _ in range(4 * len(plan.steps) + 8):
        next_plan, next_state = apply_all(plan, state, schedule(plan, state, capacity))
        if (next_plan, next_state) == (plan, state):
            return
        plan, state = next_plan, next_state
    raise AssertionError("applying the actions never reached a fixpoint")


@PROPS
@given(scenarios())
def test_every_call_is_deterministic_ordered_early_start_free_within_capacity_and_isolated_and_reaches_a_fixpoint(scenario):
    plan, capacity, budget, seed = scenario
    plan, state, _, _ = simulate(plan, capacity, budget, seed, strict=False, rounds=25, check=check_call)
    check_fixpoint(plan, state, capacity)


@PROPS
@given(scenarios())
def test_a_run_reaches_a_terminal_action_or_a_wait_on_an_external_input_within_the_round_bound(scenario):
    plan, capacity, budget, seed = scenario
    bound = len(plan.steps) * (max(s.retry.max_attempts for s in plan.steps) + 3)
    _, state, count, how = simulate(plan, capacity, budget, seed, strict=True, rounds=bound + 1)
    assert how != "rounds" and count <= bound, (how, count, bound)
    if how == "external":                               # a wait has something to wait on: here only the owner's answer
        assert any(q.status == "open" for q in state.questions)


GOLDEN_REPLAY = """
import json, sys
from pydantic import TypeAdapter
from ds_agents.engine.actions import Action
from ds_agents.engine.schedule import schedule
from ds_agents.engine.state import RunState
from ds_agents.plan.ir import Capacity, PlanRevision
adapter = TypeAdapter(Action)
golden = json.loads(open(sys.argv[1], encoding="utf-8").read())
for case in golden["cases"]:
    got = schedule(PlanRevision.model_validate(case["plan"]), RunState.model_validate(case["state"]),
                   Capacity.model_validate(case["capacity"]))
    if [adapter.dump_python(a, mode="json") for a in got] != case["actions"]:
        sys.exit("mismatch in " + case["name"])
print("ok", len(golden["cases"]))
"""


def test_the_golden_gives_its_actions_in_subprocesses_with_two_hash_seeds():
    for seed in ("0", "4242"):
        done = subprocess.run([sys.executable, "-c", GOLDEN_REPLAY, str(GOLDEN)], env={**os.environ, "PYTHONHASHSEED": seed},
                              capture_output=True, text=True, timeout=180)
        assert done.returncode == 0 and done.stdout.strip() == "ok 3", (seed, done.stdout, done.stderr)
