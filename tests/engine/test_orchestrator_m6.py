"""W0k-b item 5's orchestrator half (docs/contracts/M6.md section 13 W0k-b, 18 item 8.5, 8.4; ADR-0019 C1 item 1).

`_default_program(pool, blobs)` builds its deps through `knowledge.setup(deps, pool=pool)` (never inside `production_deps`), so
`web.*`, `argus.research`, `noetrix.*`, `memory.search` and the `pin_memory` handler are registered and the deps' `ground` is
the Noetrix gate's; `serve` starts `services.librarian.sweep_loop(pool)` beside the publisher only when it built the default
program, cancels it at a stop, and a sweep that dies ends the process like any task, its task named on the error.

Hermetic: `pg` tests over a throwaway database (`pg_dsn`). The serve tests reuse tests/engine/test_orchestrator_m8.py's
fixtures (a test program, a waiting publisher, the M8 bodies faked) and fake the sweep, so nothing touches the network."""
from __future__ import annotations

import asyncio
import signal
from types import SimpleNamespace

import pytest

from ds_agents import knowledge
from ds_agents.db.pool import make_pool
from ds_agents.engine import commands, orchestrator
from ds_agents.knowledge import argus_client, noetrix
from ds_agents.knowledge.noetrix import NoetrixGate
from ds_agents.services import librarian
from ds_agents.tools import data_tools
from ds_agents.tools import registry as tool_registry
from tests.agents.test_planner import CATALOGUE
from tests.engine.test_orchestrator import engines, registrations_put_back  # noqa: F401 - fixtures
from tests.engine.test_orchestrator_m8 import FakeBodies, blank, default_program, running, server, until  # noqa: F401


class FakeSweep:
    """`librarian.sweep_loop` as a fake: records the pool it was given, and its cancellation (or raises)."""

    def __init__(self, monkeypatch, *, raises: bool = False) -> None:
        self.pools: list[object] = []
        self.cancelled = 0

        async def sweep_loop(pool) -> None:
            self.pools.append(pool)
            if raises:
                raise RuntimeError("the sweep broke")
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                self.cancelled += 1
                raise
        monkeypatch.setattr(librarian, "sweep_loop", sweep_loop)


# --- _default_program: knowledge.setup with the pool --------------------------------------------------------------------------


async def test_the_default_program_is_built_over_knowledge_setup_with_its_pool(pg_dsn, monkeypatch):
    monkeypatch.setattr(commands, "_HANDLERS", {k: v for k, v in commands._HANDLERS.items() if k != "pin_memory"})
    live = (*data_tools.TOOLS, *argus_client.TOOLS, *noetrix.TOOLS, *librarian.TOOLS)     # the TRD's "Wired" list
    monkeypatch.setattr(tool_registry, "_IMPLS", {k: v for k, v in tool_registry._IMPLS.items() if k not in live})
    monkeypatch.setattr(orchestrator.registry, "current_config", lambda: SimpleNamespace(providers={}))
    monkeypatch.setattr("ds_agents.plan.catalogue.load_catalogue", lambda root: CATALOGUE)
    seen: list[object] = []
    real = knowledge.setup

    def spy(deps, *, pool):
        seen.append(pool)
        return real(deps, pool=pool)
    monkeypatch.setattr(knowledge, "setup", spy)
    pool = make_pool(pg_dsn, name="t", max_size=1)
    await pool.open()
    try:
        program = await orchestrator._default_program(pool)
    finally:
        await pool.close()
    assert seen == [pool]                                              # once, with the serve pool (never None)
    assert [name for name in live if tool_registry.implementation(name) is None] == []
    assert commands.handler_for("pin_memory") is not None
    ground = program.deps.ground
    assert isinstance(getattr(ground, "__self__", None), NoetrixGate) and ground.__name__ == "ground"
    assert program.intake._t2.runtime is program.deps                  # the T2 intake runs over the same deps


def test_production_deps_does_not_call_knowledge_setup(monkeypatch):
    monkeypatch.setattr(tool_registry, "_IMPLS", dict(tool_registry._IMPLS))
    monkeypatch.setattr(knowledge, "setup", lambda deps, *, pool: pytest.fail("production_deps called knowledge.setup"))
    assert orchestrator.production_deps(catalogue=CATALOGUE).ground is None      # dsa replay calls it too (section 13)


# --- serve: the librarian's sweep -------------------------------------------------------------------------------------------


async def test_serve_starts_the_sweep_with_its_pool_and_a_stop_cancels_it(server, default_program, blank):  # noqa: F811
    FakeBodies(blank)
    sweep = FakeSweep(blank)
    task = server.start(program=None)
    await server.heartbeat()
    await until(lambda: sweep.pools, "the sweep to start")
    assert running("librarian") == 1 and len(sweep.pools) == 1
    assert sweep.pools[0].name == "dsa-orchestrator"                   # serve's own pool
    signal.raise_signal(signal.SIGTERM)
    assert await asyncio.wait_for(task, 60) is None
    assert sweep.cancelled == 1 and server.died == []


async def test_an_injected_program_starts_no_sweep(server, blank):  # noqa: F811
    FakeBodies(blank)
    sweep = FakeSweep(blank)
    server.start()
    await server.heartbeat()
    assert sweep.pools == [] and running("librarian") == 0


async def test_a_sweep_that_dies_ends_the_process_and_names_its_task(server, default_program, blank):  # noqa: F811
    FakeBodies(blank)
    FakeSweep(blank, raises=True)
    task = server.start(program=None)
    with pytest.raises(RuntimeError, match="the sweep broke") as caught:
        await asyncio.wait_for(task, 60)
    assert "the librarian task died" in getattr(caught.value, "__notes__", [])
