"""The run estimate (docs/contracts/M8.md section 2.6; stub, W0m-a).

Contract: `seed_for` gives 53 bits by (run, revision); `simulate` draws `sim.draws` times with `random.Random(seed)`;
`critical_path` and `typical` are the deterministic counterparts. Pure. M8-1 fills the bodies."""
from __future__ import annotations

from collections.abc import Mapping

from ds_agents.eta.models import Basis, Bucket, EtaMethod, Nig, RunEta, SimInput
from ds_agents.plan.ir import PlanRevision, Tier


def seed_for(run_id: str, revision: int) -> int:
    raise NotImplementedError("M8-1: docs/contracts/M8.md §2.6")


def simulate(sim: SimInput, *, method: EtaMethod) -> RunEta:
    raise NotImplementedError("M8-1: docs/contracts/M8.md §2.6")


def critical_path(sim: SimInput) -> tuple[float, float]:
    raise NotImplementedError("M8-1: docs/contracts/M8.md §2.6")


def typical(plan: PlanRevision, stats: Mapping[str, Nig], *, profile: str, tier: Tier,
            bucket: Bucket) -> tuple[float, float, Basis, int]:
    raise NotImplementedError("M8-1: docs/contracts/M8.md §2.6")
