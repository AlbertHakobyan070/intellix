"""``dsa serve orchestrator``: the orchestrator process (docs/contracts/M2b.md §9; M2b-D4, D18).

Contract:
- ``OrchestratorConfig.from_env`` reads ``DSA_DB_URL`` (or libpq's ``PG*``, M1 §5.1) and the CAS root ``paths().cas`` (the
  container view). A missing or invalid setting raises ``OrchestratorConfigError``, which names the variable, never its value.
- ``serve`` loads the engines config, launches a ``ReconcilerSubstrate`` over a ``LocalCas`` (``SchemaNotReady`` exits 2), builds
  its program (``_default_program``: ``PlanProgram`` over the catalogue, with T0 revisions going to ``IntakeProgram``, and the
  setting ``questions.timeout_s`` in its ``RuntimeDeps``; content that does not load exits 2), then runs four tasks until SIGTERM,
  SIGINT or Ctrl-C: the ``Worker``; the ``CommandPump`` (standby on ``PumpLockUnavailable``,
  retried every ``poll_s``); the probes (``probe_noetrix``, ``probe_argus``, ``probe_provider`` in a thread every
  ``INTERVAL_S``, the latest results kept, so a probe never delays a beat); and the ``Heartbeater`` with the probes and
  counters. A stop runs ``worker.stop(STOP_GRACE_S)``, stops the pump, closes everything and returns (exit 0).
- A task that dies stops the process: ``OrchestratorExit(70)`` for a lost database (``psycopg.OperationalError``) or a lost
  pump lock; anything else propagates (exit 1, logged at critical by the CLI). The worker itself exits 70 through ``die`` on
  a lost lease or listener (§6.2).
"""
from __future__ import annotations

import asyncio
import logging
import os
import signal
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC
from importlib import metadata
from pathlib import Path
from typing import TYPE_CHECKING, NoReturn

import psycopg

from ds_agents.budget.pg_ledger import PgLedger
from ds_agents.config import DEFAULT_HOME, Paths, PathUnavailable, paths
from ds_agents.db.pool import DbConfigError, conninfo_from_env, make_pool
from ds_agents.engine import gates, questions  # noqa: F401 - importing them registers the gate_decision and answer handlers
from ds_agents.engine.commands import CommandPump, PumpContext, PumpLockLost, PumpLockUnavailable
from ds_agents.engine.substrate import SchemaNotReady
from ds_agents.engine.substrate_reconciler import EXIT_LEASE_LOST, STOP_GRACE_S, ReconcilerSubstrate, Worker
from ds_agents.engines import registry
from ds_agents.health.heartbeats import INTERVAL_S, Heartbeater
from ds_agents.health.probes import argus_base_url, probe_argus, probe_noetrix, probe_provider
from ds_agents.payloads import HeartbeatDetail, ProbeResult

if TYPE_CHECKING:
    from psycopg_pool import AsyncConnectionPool

    from ds_agents.artifacts.cas import BlobStore
    from ds_agents.engine.program import RunProgram

__all__ = ["OrchestratorConfig", "OrchestratorConfigError", "OrchestratorExit", "probe_all", "serve"]

log = logging.getLogger("ds_agents.engine")


class OrchestratorConfigError(ValueError):
    """A setting is missing or invalid; the message names the variable, never its value."""


class OrchestratorExit(Exception):  # noqa: N818 - an exit, not an error: 2 config or schema, 70 a lost database or pump lock
    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class OrchestratorConfig:
    conninfo: str                 # conninfo_from_env("DSA_DB_URL"); "" when PGHOST is set (M1 §5.1)
    cas_root: Path                # paths().cas (container view)

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> OrchestratorConfig:
        source = os.environ if env is None else env
        try:
            conninfo = conninfo_from_env("DSA_DB_URL", source)
        except DbConfigError as error:
            raise OrchestratorConfigError("no database configured: set DSA_DB_URL, or PGHOST with the other PG* variables") \
                from error
        try:
            where = paths() if env is None else Paths(home=Path(source.get("DS_AGENTS_HOME") or DEFAULT_HOME),
                                                      view=source.get("DSA_PATHS_VIEW", "host"))
            cas_root = where.cas
        except PathUnavailable as error:
            raise OrchestratorConfigError("DSA_PATHS_VIEW must be container: the CAS is a container volume") from error
        except ValueError as error:
            raise OrchestratorConfigError("DSA_PATHS_VIEW must be host or container") from error
        return cls(conninfo=conninfo, cas_root=cas_root)


def _on_signals(stopping: asyncio.Event) -> Callable[[], None]:
    """SIGINT (Ctrl-C) and SIGTERM set ``stopping``; returns the function that puts the previous handlers back."""
    if threading.current_thread() is not threading.main_thread():
        return lambda: None
    loop = asyncio.get_running_loop()

    def handler(_signum, _frame) -> None:
        loop.call_soon_threadsafe(stopping.set)

    previous = {sig: signal.signal(sig, handler) for sig in (signal.SIGINT, signal.SIGTERM)}

    def restore() -> None:
        for sig, old in previous.items():
            signal.signal(sig, old)

    return restore


def probe_all() -> dict[str, ProbeResult]:
    """The orchestrator's probes (M2a §10.5) over the active profile: its Noetrix providers, ARGUS and its model providers."""
    from ds_agents.engines.registry import _keyless, _lists_models, bindings

    cfg = registry.current_config()
    bound = [b for _tier, b in bindings(cfg, cfg.active_profile).values()]
    noetrix = sorted({b.grounding.provider for b in bound if b.grounding is not None and b.grounding.provider in cfg.providers
                      and cfg.providers[b.grounding.provider].kind == "noetrix"})
    used = sorted({spec.provider for b in bound for spec in (b.primary, *b.fallbacks)})
    results = {("noetrix" if len(noetrix) == 1 else f"noetrix:{n}"): probe_noetrix(cfg.providers[n]) for n in noetrix}
    results["argus"] = probe_argus(argus_base_url())
    for name in used:
        if _lists_models(cfg.providers[name]) and not _keyless(cfg.providers[name]):
            results[f"provider:{name}"] = probe_provider(cfg.providers[name])
    return results


async def _default_program(pool: AsyncConnectionPool) -> RunProgram:
    """M3b §11.1's wiring: no `Replanner` (M3b-D32), no effect for L3+ writes (no such tool ships in M3b)."""
    from ds_agents.agents.intake import IntakeProgram
    from ds_agents.engine.plan_program import PlanProgram
    from ds_agents.engine.runtime import RuntimeDeps
    from ds_agents.plan import catalogue

    async with pool.connection() as conn:
        row = await (await conn.execute("SELECT value FROM core.settings WHERE key = 'questions.timeout_s'")).fetchone()
    timeout = {} if row is None else {"question_timeout_s": int(row[0])}       # the field's default is the seeded 14400
    deps = RuntimeDeps(catalogue=catalogue.load_catalogue(paths().cookbooks.parent), **timeout)
    return PlanProgram(deps, intake=IntakeProgram())


async def serve(config: OrchestratorConfig, *, program: RunProgram | None = None, blobs: BlobStore | None = None,
                die: Callable[[int], NoReturn] = os._exit, pump_poll_s: float = 5.0, interval_s: float = INTERVAL_S,
                stop_grace_s: float = STOP_GRACE_S, probes: Callable[[], dict[str, ProbeResult]] = probe_all) -> None:
    """§9 steps 2-5; see the module docstring. Raises ``OrchestratorExit`` (2 or 70) or what killed a task."""
    from ds_agents.artifacts.cas import LocalCas
    from ds_agents.plan.content import ContentError

    await registry.load_config()
    substrate = ReconcilerSubstrate(config.conninfo, blobs=blobs if blobs is not None else LocalCas(config.cas_root))
    try:
        await substrate.launch()
    except SchemaNotReady as error:
        await substrate.close()
        raise OrchestratorExit(2, str(error)) from error
    pool = make_pool(config.conninfo, name="dsa-orchestrator", max_size=2)
    await pool.open()
    try:
        chosen = program if program is not None else await _default_program(pool)
    except (ContentError, TypeError, ValueError) as error:
        await pool.close()
        await substrate.close()
        raise OrchestratorExit(2, f"the program cannot start: {error}") from error
    worker = Worker(substrate, chosen, ledger=PgLedger(), die=die)
    state: dict[str, object] = {"pump_active": 0, "probes": {}}
    async with pool.connection() as conn:
        started_at = (await (await conn.execute("SELECT now()")).fetchone())[0].astimezone(UTC).isoformat()

    async def pump() -> None:
        while True:                                     # D18: a second orchestrator's pump waits on standby
            each = CommandPump(PumpContext(config.conninfo, substrate,
                                           engines_profile=lambda: registry.current_config().active_profile), poll_s=pump_poll_s)
            try:
                state["pump_active"] = 1
                await each.run()
            except PumpLockUnavailable:
                state["pump_active"] = 0
                await asyncio.sleep(pump_poll_s)

    async def probe_loop() -> None:
        while True:
            try:
                state["probes"] = await asyncio.to_thread(probes)
            except Exception:  # noqa: BLE001 - a probe never stops the process; the next tick retries
                log.warning("the probes failed", exc_info=True)
            await asyncio.sleep(interval_s)

    def detail() -> HeartbeatDetail:
        return HeartbeatDetail(version=metadata.version("ds-agents"), pid=os.getpid(), started_at=started_at,
                               probes=dict(state["probes"]),
                               counters={**worker.counters(), "pump_active": int(state["pump_active"])})

    heart = Heartbeater(pool, "orchestrator", detail=detail, interval_s=interval_s)
    stopping = asyncio.Event()
    restore = _on_signals(stopping)
    tasks = {asyncio.create_task(worker.run(), name="worker"), asyncio.create_task(pump(), name="pump"),
             asyncio.create_task(probe_loop(), name="probes"), asyncio.create_task(heart.run(), name="heartbeat")}
    stop = asyncio.create_task(stopping.wait())
    try:
        done, _ = await asyncio.wait({*tasks, stop}, return_when=asyncio.FIRST_COMPLETED)
        dead = next((t for t in done if t is not stop), None)
        if dead is None:
            await worker.stop(stop_grace_s)
            return
        error = dead.exception() if not dead.cancelled() else None
        if isinstance(error, PumpLockLost | psycopg.OperationalError):
            raise OrchestratorExit(EXIT_LEASE_LOST, f"{dead.get_name()}: {type(error).__name__}") from error
        if error is not None:
            raise error
        raise RuntimeError(f"the {dead.get_name()} task ended")
    finally:
        restore()
        stop.cancel()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, stop, return_exceptions=True)
        await substrate.close()
        await pool.close()
