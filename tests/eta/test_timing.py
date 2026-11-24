"""The Monte Carlo's time budget (docs/contracts/M8.md section 2.6, Performance): a 30-step plan with 3 running steps, 2 held
slots and 1,000 draws takes at most 500 ms on the PC. Marked `slow`; it runs only in M8-1's live row (DSA_ETA_TIMING=1)."""
import math
import os
import time

import pytest

from ds_agents.eta.models import HeldSlot, Prediction, SimInput, SimStep
from ds_agents.eta.montecarlo import simulate
from ds_agents.plan.ir import DEFAULT_CAPACITY

pytestmark = [pytest.mark.slow, pytest.mark.skipif(os.environ.get("DSA_ETA_TIMING") != "1",
                                                   reason="timing: M8-1 live row on the PC (DSA_ETA_TIMING=1)")]

RUN = "run_01JC000000000000000000000A"


def pred(mu: float, n: int = 5) -> Prediction:
    return Prediction(key="a.b|-|p/T2|?", family="a", basis="history", n=n, mu=mu, scale=0.4, df=10.0, c=1.0,
                      p50_s=math.exp(mu), p80_s=math.exp(mu + 0.4), prior_source="default")


def test_a_30_step_plan_with_3_running_steps_and_2_held_slots_takes_at_most_half_a_second():
    steps = []
    for i in range(30):
        state = "running" if i < 3 else "pending"
        deps = () if i < 3 else (f"d.s{i - 3}",)
        steps.append(SimStep(step_id=f"d.s{i}", depends_on=deps, resource="batch", gate=False, state=state,
                             elapsed_s=30.0 if state == "running" else 0.0, pred=pred(4.0 + (i % 5) * 0.3),
                             priority_ms=(30 - i) * 1000))
    held = tuple(HeldSlot(resource="gpu", pred=pred(5.0), elapsed_s=20.0) for _ in range(2))
    sim = SimInput(run_id=RUN, revision=1, steps=tuple(steps), capacity=DEFAULT_CAPACITY,
                   global_slots={"interactive": 4, "batch": 3, "gpu": 2, "argus": 1}, held=held, draws=1000)
    started = time.perf_counter()
    simulate(sim, method="monte_carlo")
    elapsed = time.perf_counter() - started
    print(f"simulate: {elapsed:.3f} s")
    assert elapsed <= 0.5
