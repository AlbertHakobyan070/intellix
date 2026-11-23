"""The Monte Carlo's list scheduler equals `schedule()` (docs/contracts/M8.md M8-D10, section 2.6 step 2).

Hermetic. Six fixture plans with fixed durations are driven through `schedule()` + `apply_action` + `finish_attempt` (the
M3a driver pattern of tests/engine/test_schedule_props.py); the makespan must equal `montecarlo.schedule_draw` on the same
durations, and `priority_ms` must equal `_Call.critical_paths` on every fixture."""
import math

import pytest

from ds_agents.engine.actions import CompleteRun, StartStep
from ds_agents.engine.schedule import _Call, _dependencies, schedule
from ds_agents.engine.state import OutputRef, RunState, apply_action, finish_attempt
from ds_agents.eta.models import Prediction, SimInput, SimStep
from ds_agents.eta.montecarlo import priority_ms, schedule_draw
from ds_agents.plan.canonical import digest, substrate_ref
from ds_agents.plan.ir import DEFAULT_CAPACITY, Capacity, GateDecision, GateState, PlanRevision
from tests.engine.test_schedule import BUDGET_LEFT, NOW, RUN, mk_plan, mk_step, sha

LIVE = ("running", "waiting_gate")
BIG = {"interactive": 100, "batch": 100, "gpu": 100, "argus": 100}


def fixture(*specs, capacity=DEFAULT_CAPACITY, **plan_kw):
    """specs: (step, duration); a gate step has duration 0. The step's prior p50 is its duration."""
    return mk_plan(*(s for s, _ in specs), **plan_kw), {s.id: d for s, d in specs}, capacity


def step(sid, duration, **kw):
    return mk_step(sid, p50=duration, **kw), duration


def chain():
    return fixture(step("d.a", 10), step("d.b", 20, deps=("d.a",)), step("d.c", 5, deps=("d.b",)))


def diamond():
    return fixture(step("d.a", 10), step("d.b", 30, deps=("d.a",)), step("d.c", 20, deps=("d.a",)),
                   step("d.d", 5, deps=("d.b", "d.c")))


def five_parallel():
    return fixture(*(step(f"d.s{i}", d) for i, d in enumerate((10, 20, 30, 40, 50))))


def gated():
    return fixture(step("d.a", 10), (mk_step("g.ok", kind="gate", deps=("d.a",)), 0), step("d.b", 7, deps=("g.ok",)))


def mixed_classes():
    cap = Capacity(per_class={"interactive": 1, "batch": 2, "gpu": 1, "argus": 1}, max_parallel_steps=3)
    return fixture(step("d.i1", 15, resource="interactive"), step("d.i2", 15, resource="interactive"), step("d.b1", 25),
                   step("d.b2", 12), step("d.b3", 9), step("d.g", 11, resource="gpu"), capacity=cap)


def unequal_priors():
    cap = Capacity(per_class={"interactive": 1, "batch": 3, "gpu": 1, "argus": 1}, max_parallel_steps=3)
    return fixture(step("d.a", 10), step("d.b", 10), step("d.c", 10), step("d.d", 600), capacity=cap)


FIXTURES = {"chain": chain, "diamond": diamond, "five_parallel": five_parallel, "gate": gated, "mixed": mixed_classes,
            "unequal_priors": unequal_priors}


def outputs(plan: PlanRevision, sid: str) -> tuple[OutputRef, ...]:
    s = next(x for x in plan.steps if x.id == sid)
    return tuple(OutputRef(name=o.name, sha256=sha(f"{sid}:{o.name}")) for o in sorted(s.outputs, key=lambda o: o.name))


def approved(g: GateState) -> GateState:
    return GateState(gate_id=g.gate_id, kind=g.kind, step_id=g.step_id, deadline_at=g.deadline_at, status="approved",
                     decision=GateDecision(gate_id=g.gate_id, action="approve", decided_by="owner:1",
                                           payload_sha256=digest({"gate_id": g.gate_id})))


def drive(plan: PlanRevision, durations: dict[str, float], capacity: Capacity) -> float:
    """The makespan of `schedule()` with each started step ending `durations[step]` later (gate steps end at once)."""
    state = RunState(run_id=RUN, revision=1, now=NOW, budget_left=BUDGET_LEFT)
    t, ends = 0.0, {}
    for _ in range(200):
        while True:
            actions = schedule(plan, state, capacity)
            if any(isinstance(a, CompleteRun) for a in actions):
                return t
            started = [a for a in actions if isinstance(a, StartStep)]
            for a in actions:
                state = apply_action(plan, state, a)
            for a in started:
                ends[(a.step_id, a.attempt)] = t + durations[a.step_id]
            for s in state.steps:                                  # a gate step waits on the owner: approve it at once
                for a in s.attempts:
                    if a.status == "waiting_gate":
                        state = finish_attempt(state, s.step_id, a.attempt, status="succeeded", outputs=outputs(plan, s.step_id))
            state = RunState(**{**dict(state), "gates": tuple(approved(g) if g.status == "open" else g for g in state.gates),
                                "attached": tuple(sorted(substrate_ref(RUN, a.revision, s.step_id, a.attempt)
                                                         for s in state.steps for a in s.attempts if a.status in LIVE))})
            if not started:
                break
        live = {(s.step_id, a.attempt): ends[(s.step_id, a.attempt)] for s in state.steps for a in s.attempts
                if a.status == "running"}
        assert live, "nothing runs and the run is not complete: the driver is stuck"
        t = min(live.values())
        for (sid, number), end in sorted(live.items()):
            if end <= t:
                state = finish_attempt(state, sid, number, status="succeeded", outputs=outputs(plan, sid))
    raise AssertionError("the driver did not finish within 200 rounds")


def sim_of(plan: PlanRevision, capacity: Capacity) -> SimInput:
    ids = {s.id for s in plan.steps}
    priorities = priority_ms(plan)
    pred = Prediction(key="a.b|-|p/T2|?", family="a", basis="prior", n=0, mu=0.0, scale=1.0, df=4.0, c=1.0, p50_s=1.0, p80_s=2.0,
                      prior_source="default")
    steps = tuple(SimStep(step_id=s.id, depends_on=tuple(d for d in _dependencies(s) if d in ids), resource=s.resource,
                          gate=s.kind == "gate", state="pending", pred=None if s.kind == "gate" else pred,
                          priority_ms=priorities[s.id]) for s in plan.steps)
    return SimInput(run_id=RUN, revision=1, steps=steps, capacity=capacity, global_slots=dict(BIG))


@pytest.mark.parametrize("name", FIXTURES)
def test_the_makespan_equals_schedule_driven_with_fixed_durations(name):
    plan, durations, capacity = FIXTURES[name]()
    sim = sim_of(plan, capacity)
    gates = {s.id for s in plan.steps if s.kind == "gate"}
    modelled = schedule_draw(sim, {sid: d for sid, d in durations.items() if sid not in gates}, ())
    assert modelled.makespan == pytest.approx(drive(plan, durations, capacity), abs=1e-9)


def test_the_unequal_priors_fixture_starts_the_longest_path_first():
    plan, durations, capacity = unequal_priors()
    assert drive(plan, durations, capacity) == 600.0        # plan order (A, B, C, then D at 10 s) would give 610


@pytest.mark.parametrize("name", FIXTURES)
def test_priority_ms_equals_the_schedulers_critical_paths(name):
    plan, _, capacity = FIXTURES[name]()
    call = _Call(plan, RunState(run_id=RUN, revision=1, now=NOW, budget_left=BUDGET_LEFT), capacity)
    call.candidates = [s.id for s in plan.steps]
    assert priority_ms(plan) == call.critical_paths()
    assert math.isfinite(sum(priority_ms(plan).values()))
