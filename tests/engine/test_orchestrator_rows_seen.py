"""The orchestrator wires M7 section 32.9's fact into intake's T1 and T2 compiles (UX-9; the lead's patch).

Hermetic: `_t1_support` over a fake pool gives a `T1Support` whose `rows_seen` reads `rows_seen_before_lock` on a connection of
that pool, and `t2_support` hands the same reader to `PlannerDeps`."""
from __future__ import annotations

import contextlib
from dataclasses import dataclass
from types import SimpleNamespace

from ds_agents.engine import orchestrator
from ds_agents.plan.ir import RunInput

RUN = "run_01JCX8Z4M6Q9R2T5V7W0Y3A1BE"
SHA = "b" * 64


@dataclass(frozen=True)
class Deps:                       # what t2_support replaces in RuntimeDeps
    method_select: object = None


class Pool:
    def __init__(self) -> None:
        self.opened = 0

    @contextlib.asynccontextmanager
    async def connection(self):
        self.opened += 1
        yield "conn"


async def test_t1_and_t2_support_carry_a_reader_on_the_pool(monkeypatch):
    from ds_agents.artifacts import rows_viewed
    seen: list = []

    async def fact(conn, *, run_id, inputs):
        seen.append((conn, run_id, tuple(i.name for i in inputs)))
        return ("data",)

    async def setting(pool, key):
        return None
    monkeypatch.setattr(rows_viewed, "rows_seen_before_lock", fact)
    monkeypatch.setattr(orchestrator, "_setting_int", setting)
    monkeypatch.setattr(orchestrator, "_policy_context", lambda: SimpleNamespace(gate_policy=None))   # no engines config
    pool = Pool()
    t1 = await orchestrator._t1_support(pool, catalogue=None)
    inputs = (RunInput(name="data", kind="dataset.tabular", sha256=SHA, alias=f"art://demo/{RUN}/_run/data"),)
    assert await t1.rows_seen(RUN, inputs) == ("data",)
    assert seen == [("conn", RUN, ("data",))] and pool.opened == 1
    t2 = orchestrator.t2_support(Deps(), t1, None)
    assert t2.planner.rows_seen is t1.rows_seen
