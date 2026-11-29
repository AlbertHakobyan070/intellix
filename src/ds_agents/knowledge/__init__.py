"""Knowledge routing, evidence, the Noetrix wrapper, light web, the ARGUS link (docs/contracts/M6.md; W0k-a, the freeze package).

Contract (§13, W0k-a):
- ``setup(deps, *, pool)`` registers every M6 tool and returns the deps with ``ground`` replaced by the Noetrix gate's. A tool is
  registered per name and only when ``tools.registry.implementation(name)`` is None, as ``production_deps`` does
  (engine/orchestrator.py:296-299), so calling it twice, or after a test registered a fake, doubles nothing. With a pool it also
  registers M6's command handlers; with ``pool=None`` (``dsa replay``, §2.3: a replay serves every call from the journal and runs
  no thunk) it registers none, and a thunk that needs the pool calls ``require_pool``, which raises ``SetupError``.
- ``setup`` starts no task: the librarian's sweep is started by ``serve`` (§8.4).
- A module that registers tools has ``TOOLS`` (their names) and ``register(*, gate, pool)``, which registers each name of
  ``TOOLS`` not yet registered; ``setup`` calls it only while one of them is missing.
- Every module below is a stub until its package fills it: the frozen names and signatures are here, behaviour raises
  ``NotBuilt`` (a ``NotImplementedError``, never a silent fallback) and ``register`` registers nothing.
- The returned deps also carry ``knowledge=Researcher()`` (W0k-b item 5): the researcher's knowledge program runs every
  ``knowledge`` step, in ``serve`` and in ``dsa replay`` alike.
"""
from __future__ import annotations

import dataclasses
from typing import TYPE_CHECKING

from ds_agents.tools import registry as tool_registry

if TYPE_CHECKING:
    from psycopg_pool import AsyncConnectionPool

    from ds_agents.engine.runtime import RuntimeDeps

__all__ = ["NotBuilt", "SetupError", "require_pool", "setup"]


class NotBuilt(NotImplementedError):
    """A frozen M6 name whose implementation belongs to a later package (§13); the message names the package."""

    def __init__(self, what: str, package: str) -> None:
        super().__init__(f"{what} is a W0k-a stub; {package} implements it (docs/contracts/M6.md section 13)")
        self.what, self.package = what, package


class SetupError(RuntimeError):
    """A knowledge tool or handler needed the database pool and ``knowledge.setup`` was given none (a replay)."""


def require_pool(pool: AsyncConnectionPool | None) -> AsyncConnectionPool:
    if pool is None:
        raise SetupError(
            "knowledge.setup was called with pool=None (a replay): this tool needs the database, a replay runs no thunk")
    return pool


def setup(deps: RuntimeDeps, *, pool: AsyncConnectionPool | None) -> RuntimeDeps:
    from ds_agents.agents.researcher import Researcher
    from ds_agents.services import librarian
    from ds_agents.tools import data_tools

    from . import argus_client, commands, evidence, noetrix, router

    gate = noetrix.NoetrixGate()
    for module in (noetrix, data_tools, argus_client, evidence, router, librarian):
        if any(tool_registry.implementation(name) is None for name in module.TOOLS):
            module.register(gate=gate, pool=pool)
    if pool is not None:
        commands.register(pool=pool)
        librarian.register_commands(pool=pool)
    return dataclasses.replace(deps, ground=gate.ground, knowledge=Researcher(question_timeout_s=deps.question_timeout_s))
