"""``dsa serve orchestrator``: the orchestrator process (docs/contracts/M2b.md §9; M2b-D4, D18).

Contract:
- ``OrchestratorConfig.from_env`` reads ``DSA_DB_URL`` (or libpq's ``PG*``, M1 §5.1), the CAS root ``paths().cas`` (the
  container view) and, last, ``DSA_TAG_KEY`` through ``tag_key.read_tag_key`` (docs/contracts/M7.md §8.4, §16 item 31): its 32
  bytes are ``tag_key``, required, with no default and kept out of the config's ``repr``, for the start's refusal and k_slot (item
  34). A missing or invalid setting raises ``OrchestratorConfigError``, which names the variable, never its value. The gate
  cards' k_chat does not travel through the config: ``gates.chat_key()`` reads it from the process environment on first use.
- ``production_deps(catalogue=..., acomplete=..., question_timeout_s=...)`` (M4b section 11, M4-7) is the one place the runtime's
  production dependencies are built: the real ``DataPolicyFilter`` as the egress filter, and the ``sandbox.exec`` and
  ``profiler.profile`` tools registered once per process, each behind the registry's own check (a second call registers
  nothing). It does no I/O and builds no ``SandboxClient`` (the tools build theirs lazily). No effect is registered: M4b ships no
  L3 or L4 write. M5 (docs/contracts/M5b.md §4, Revision 10 item 6; the signature unchanged) also sets, from ``root =
  paths().cookbooks.parent`` and ``charters = <the package's agents/charters>`` (``RuntimeDeps``' own default, whose
  ``content_root`` and ``charters_dir`` stay None): ``checks=CheckRunner(catalogue, kernel=SandboxChecks(root))``,
  ``critic=ResultsCritic(catalogue, content_root=root, charters_dir=charters)``, ``grounding=GroundingPass(charters_dir=
  charters)`` and ``method_select=functools.partial(select_method, timeout_s=14400)``, which ``_default_program`` rebinds.
- ``m5_settings(conn)`` (M5b §4, Revision 10 item 9) reads ``method_choice.timeout_s``, ``deviation.timeout_s``,
  ``check_gate.timeout_s`` and ``gates.auto_approve`` in one query: a missing key raises ``OrchestratorConfigError`` naming it
  (migration 0050 seeds them), a timeout must be an integer, and ``gates.auto_approve`` must be an object with exactly the keys
  ``max_usd``, ``max_level``, ``confirmatory`` and ``report_auto_window_s`` (a missing or unknown key is named, never a value),
  mapped to ``GatePolicy``'s ``auto_approve_max_usd``, ``auto_approve_max_level``, ``auto_approve_confirmatory`` and
  ``report_auto_window_s`` (``degrade_banner_after`` keeps its default; a ``GatePolicy`` ``ValidationError`` is a ``ValueError``).
  ``dsa replay --audit`` reads the same helper for a T2 intake that proposed no revision.
- ``t2_support(deps, t1, gate_policy, *, method_choice_timeout_s)`` builds intake's ``T2Support`` (production and ``dsa replay
  --audit``): ``method_select`` rebound to ``select_method`` with that timeout in ``runtime`` and as ``PlannerDeps.select``,
  ``PlannerDeps(charters_dir=<the package's charters>, gate_policy=..., images=_current_images, params_timeout_s=
  t1.params_timeout_s, rows_seen=t1.rows_seen)`` and ``policy=t1.policy``. ``serve``'s ``T1Support.rows_seen`` is M7 section
  32.9's ``artifacts.rows_viewed.rows_seen_before_lock`` on its own pool connection per read (``_rows_seen``). The T2 policy
  lives in ``PlannerDeps`` only: ``RuntimeDeps`` has no
  ``gate_policy`` field.
- ``serve`` loads the engines config, launches a ``ReconcilerSubstrate`` over a ``LocalCas`` (``SchemaNotReady`` exits 2), builds
  its program (``_default_program``: ``PlanProgram`` over ``production_deps``, with revisions of the intake step going to an
  ``IntakeProgram`` that carries the T1 wiring (``T1Support``: the catalogue, the policy context with the engines config's
  provider localities, the pin file's current image ids, and the settings ``questions.timeout_s`` and ``t1.none_timeout_s``)
  and the T2 wiring (``m5_settings`` read once: ``check_gate_timeout_s`` and ``deviation_timeout_s`` set with
  ``dataclasses.replace``, ``method_select`` rebound with ``method_choice.timeout_s``, and ``t2_support`` with
  ``gates.auto_approve``'s policy, both over ``knowledge.setup(deps, pool=pool)``'s deps (M6 section 13 W0k-b: every M6 tool
  and, with the pool, M6's command handlers registered, ``ground`` the Noetrix gate's; never inside ``production_deps``,
  which ``dsa replay`` also calls); content that does not load, and a missing or invalid setting, exit 2). When it builds the
  program it also registers the plan reviser (M4b section 3.5;
  ``production_deps`` has neither the CAS nor the policy) and runs the publisher (section 6.2). It calls ``ingest.register``
  (the ``ingest`` handler over the CAS) with the disk floor
  ``DSA_SANDBOX_DISK_FLOOR_GIB`` (default 10 GiB), before the pump runs, and gives the ``Worker`` ``effects.dispatch``
  (section 9) and ``replanner=PlanReplanner(context=_policy_context(), load_parent=planner.catalogue_loader(content_root=
  paths().cookbooks.parent, connect=pool.connection, blobs=<the CAS>))`` (M5b §4, Revision 10 item 8: one tier-blind replanner,
  deterministic and with no model call, built whether or not a program was injected; at T1 ``repair`` returns None, so the
  run fails ``replan_failed:<step>`` as with no replanner). It then runs the tasks until SIGTERM, SIGINT or Ctrl-C: the
  ``Worker`` (exactly one); the ``CommandPump`` (standby on
  ``PumpLockUnavailable``, retried every ``poll_s``); the publisher (an error of its loop is logged and the loop restarted
  after ``poll_s``; the third consecutive failed run also tells the owner, once per failing streak, as the host notice does; a
  lost database ends the process); the probes (``probe_noetrix``, ``probe_argus``, ``probe_provider`` in a
  thread every ``INTERVAL_S``, the latest results kept, so a probe never delays a beat); and the ``Heartbeater`` with the
  probes and counters (``HostNoticeHeartbeater``: it also enqueues the owner notice for a host-state change, M4a §8). When it
  built the program it also runs ``obs.tasks.m8_tasks(pool)``'s tasks (docs/contracts/M8.md section 11 W0m-b, 21.1: the ETA
  service always, the span exporter and the MLflow mirror only when their variable is non-blank), each named after its
  coroutine, and the heartbeat's counters merge ``obs.tasks.m8_counters()``; ``probe_all`` merges ``obs.tasks.m8_probes()``;
  and the librarian's ``services.librarian.sweep_loop(pool)`` (M6 section 8.4), a task named ``librarian`` (a failed pass is
  the sweep's own logged error; the task itself dying ends the process as any task does).
  Before it starts anything, a non-blank ``DSA_MLFLOW_URL`` that ``mlflow_mirror.check_url`` refuses exits 2 with a message
  that names the variable and holds no part of the URL (M8 22.1 item 1). A stop runs ``worker.stop(STOP_GRACE_S)``, stops the
  pump, closes everything and returns (exit 0); the M8 tasks and the sweep end cancelled.
- A task that dies stops the process: ``OrchestratorExit(70)`` for a lost database (``psycopg.OperationalError``) or a lost
  pump lock; anything else propagates with the note ``the <task> task died`` (exit 1, logged at critical by the CLI). The
  worker itself exits 70 through ``die`` on a lost lease or listener (§6.2).
"""
from __future__ import annotations

import asyncio
import dataclasses
import functools
import inspect
import logging
import os
import signal
import threading
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC
from importlib import metadata
from pathlib import Path
from typing import TYPE_CHECKING, NoReturn

import psycopg

from ds_agents import knowledge, llm
from ds_agents.budget.pg_ledger import PgLedger
from ds_agents.config import DEFAULT_HOME, Paths, PathUnavailable, paths
from ds_agents.db.pool import DbConfigError, conninfo_from_env, make_pool
from ds_agents.engine import (  # noqa: F401 - importing gates and questions registers the gate_decision and answer handlers
    commands,
    console_commands,
    effects,
    gates,
    ingest,
    plan_reviser,
    questions,
)
from ds_agents.engine.commands import CommandPump, PumpContext, PumpLockLost, PumpLockUnavailable
from ds_agents.engine.substrate import SchemaNotReady
from ds_agents.engine.substrate_reconciler import EXIT_LEASE_LOST, STOP_GRACE_S, ReconcilerSubstrate, Worker
from ds_agents.engines import registry
from ds_agents.health.heartbeats import INTERVAL_S, Heartbeater, beat
from ds_agents.health.probes import (
    argus_base_url,
    host_state_of,
    probe_argus,
    probe_noetrix,
    probe_provider,
    probe_sandboxd_and_host,
    sandboxd_url,
)
from ds_agents.obs import tasks as m8
from ds_agents.outbox import enqueue_tg
from ds_agents.payloads import HeartbeatDetail, ProbeResult, TgSend
from ds_agents.plan.ir import GatePolicy
from ds_agents.policy.data_policy import DataPolicyFilter
from ds_agents.services import librarian, mlflow_mirror
from ds_agents.tag_key import TagKeyError, read_tag_key

if TYPE_CHECKING:
    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool

    from ds_agents.agents.intake import T1Support, T2Support
    from ds_agents.artifacts.cas import BlobStore
    from ds_agents.engine.program import RunProgram
    from ds_agents.engine.runtime import RuntimeDeps
    from ds_agents.plan.catalogue import Catalogue
    from ds_agents.plan.policy import PolicyContext

__all__ = ["HostNoticeHeartbeater", "M5Settings", "OrchestratorConfig", "OrchestratorConfigError", "OrchestratorExit",
           "gate_policy_of", "m5_settings", "probe_all", "production_deps", "serve", "t1_support", "t2_support"]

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
    tag_key: bytes = field(repr=False)    # DSA_TAG_KEY's 32 bytes (M7 §16 item 31, C10-5): required, never in a repr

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
        try:                                       # read last (M7 §16 item 31, R11-2): every older refusal keeps its name
            key = read_tag_key(source)
        except TagKeyError as error:
            raise OrchestratorConfigError(str(error)) from None      # the helper's message names DSA_TAG_KEY, never the value
        return cls(conninfo=conninfo, cas_root=cas_root, tag_key=key)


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
    url, token = sandboxd_url(), os.environ.get("DSA_SANDBOXD_TOKEN", "")
    results["sandboxd"], results["host_snapshot"] = probe_sandboxd_and_host(url, token)   # M4a §8: one GET /v1/health for both
    for name in used:
        if _lists_models(cfg.providers[name]) and not _keyless(cfg.providers[name]):
            results[f"provider:{name}"] = probe_provider(cfg.providers[name])
    results.update(m8.m8_probes())                       # M8 W0m-b: tunnel, Phoenix, MLflow, each only when its variable is set
    return results


_PREVIOUS_BEAT = "SELECT detail FROM core.heartbeats WHERE service = 'orchestrator' ORDER BY beat_at DESC, instance LIMIT 1"
_BEAT_AT = "SELECT beat_at FROM core.heartbeats WHERE service = 'orchestrator' AND instance = %s"
_HOST_NOTICE = {
    "fresh": "Host snapshot: fresh again. New kernels can start.",
    "stale": "Host snapshot: stale (no new reading from the PC's snapshot task). New kernels wait (host_unknown); "
             "running kernels continue. Check the dsa-host-snapshot task.",
    "absent": "Host snapshot: absent (no usable snapshot). New kernels wait (host_unknown); running kernels continue.",
    "off": "Host snapshot: off (DSA_HOST_SNAPSHOT=off). Kernels on a Docker Desktop engine are refused (host_unpatched).",
    "unknown": "Host snapshot: unknown (sandboxd does not answer). No kernel can start until it does.",
}

# The owner, 2026-11-20: the chat filled with "unknown" / "fresh again" pairs a few minutes apart. A host state that is not
# fresh reaches the chat only once it has lasted this long, and "fresh again" only after such a notice; shorter flaps stay
# in the heartbeat row (the console's Health list and /ops) and the log (the lead's ruling, L-142).
HOST_NOTICE_AFTER_S = 600.0

PUBLISHER_FAILURES_BEFORE_NOTICE = 3
_PUBLISHER_NOTICE = ("The publisher (the task that writes finished files to the project folder) failed several times in a "
                     "row and keeps being restarted. Finished runs may not be published; check the orchestrator log.")


class HostNoticeHeartbeater(Heartbeater):
    """The orchestrator's heartbeat, plus the host-state notice (docs/contracts/M4a.md §8; ADR-0008 amendment A1).

    Each beat that carries the ``host_snapshot`` probe compares its state with the previous one. A change to a state other than
    ``fresh``, or back to ``fresh``, enqueues one owner notice (``enqueue_tg``, ``run_id`` null, dedupe key
    ``host_snapshot:<state>:<beat_at>``) in the beat's own transaction, so a beat and its notice commit together or not at all.
    No event is appended: a host state belongs to no run. Before this process's first beat the previous state is read once from
    the freshest ``orchestrator`` row of any instance (none, or one without the probe, counts as ``fresh``); afterwards it is the
    state of this process's last committed beat. A beat without the probe (the first, before the probe thread answers) leaves
    it. Every process that sees a change sends a notice (two orchestrators may send a duplicate, never zero: a gate on the pump
    holder would lose the change if the holder died before its next beat).

    L-142: a state other than ``fresh`` is told only once it has lasted ``notice_after_s`` (the problem's start is this
    process's clock; a restart that reads a stored non-fresh state counts it as told), and ``fresh`` only after a told
    problem, so a flap shorter than ``notice_after_s`` sends nothing; it is logged."""

    def __init__(self, pool: AsyncConnectionPool, *, detail: Callable[[], HeartbeatDetail], owner_chat_id: int | None,
                 instance: str | None = None, interval_s: float = INTERVAL_S,
                 notice_after_s: float = HOST_NOTICE_AFTER_S, clock: Callable[[], float] = time.monotonic) -> None:
        super().__init__(pool, "orchestrator", detail=detail, instance=instance, interval_s=interval_s)
        self._owner_chat_id = owner_chat_id
        self._notice_after_s = notice_after_s
        self._clock = clock
        self._told: str | None = None           # the last state told to the owner; None until the first beat
        self._since = 0.0                       # when the current run of non-fresh states began (this process's clock)
        self._seen: str | None = None           # the last committed state; None until this process's first beat commits
        self._last_probe: ProbeResult | None = None   # the last known host_snapshot probe (stored one first)

    async def beat_once(self) -> None:
        detail = self._detail()
        if inspect.isawaitable(detail):
            detail = await detail
        state = host_state_of(detail.probes.get("host_snapshot"))
        async with self._pool.connection() as conn:
            seen = self._seen
            if seen is None:
                row = await (await conn.execute(_PREVIOUS_BEAT)).fetchone()
                stored = None if row is None else _stored_probe(row[0])
                seen = host_state_of(stored) or "fresh"
                self._last_probe = stored
                self._told, self._since = seen, self._clock()
            if state is None and self._last_probe is not None:
                # a probe-less beat must not erase the known state from the row a restart will read (A1), however many there are
                detail = detail.model_copy(update={"probes": {**detail.probes, "host_snapshot": self._last_probe}})
            await beat(conn, self.service, self.instance, detail)
            if state is not None:
                if state != seen:
                    log.info("host snapshot: %s -> %s", seen, state)
                    if seen == "fresh":
                        self._since = self._clock()
                if state == "fresh":
                    if self._told != "fresh":
                        await self._notify(conn, state)
                        self._told = "fresh"
                elif state != self._told and self._clock() - self._since >= self._notice_after_s:
                    await self._notify(conn, state)
                    self._told = state
                seen = state
        self._seen = seen
        if state is not None:
            self._last_probe = detail.probes["host_snapshot"]

    async def _notify(self, conn: AsyncConnection, state: str) -> None:
        beat_at = (await (await conn.execute(_BEAT_AT, (self.instance,))).fetchone())[0]
        if self._owner_chat_id is None:
            log.warning("host snapshot is %s, but DSA_TELEGRAM_ALLOWED_USER_ID is not set: no owner notice is sent", state)
            return
        text = _HOST_NOTICE.get(state, f"Host snapshot: {state}.")
        key = f"host_snapshot:{state}:{beat_at.isoformat()}"
        await enqueue_tg(conn, TgSend(chat_id=self._owner_chat_id, text=text), dedupe_key=key)


def _stored_probe(raw: object) -> ProbeResult | None:
    """The ``host_snapshot`` probe in a stored heartbeat ``detail``; None if it has none or is invalid (read as fresh)."""
    try:
        return HeartbeatDetail.model_validate(raw).probes.get("host_snapshot")
    except ValueError:
        log.warning("the previous orchestrator heartbeat does not validate; its host state is read as fresh")
        return None


def _owner_chat_id(env: Mapping[str, str] | None = None) -> int | None:
    """``DSA_TELEGRAM_ALLOWED_USER_ID`` (the owner's private chat id, as the gateway reads it); None when unset."""
    raw = (os.environ if env is None else env).get("DSA_TELEGRAM_ALLOWED_USER_ID", "").strip()
    if not raw:
        return None
    if not raw.isdecimal() or int(raw) <= 0:
        raise OrchestratorExit(2, "DSA_TELEGRAM_ALLOWED_USER_ID must be a positive integer (or unset)")
    return int(raw)


def production_deps(*, catalogue: Catalogue, acomplete: Callable[..., Awaitable[llm.LLMResult]] = llm.acomplete,
                    question_timeout_s: int = 14400) -> RuntimeDeps:
    """The runtime's production dependencies (M4b section 11, M4-7): the real egress filter, and the tools registered once; and
    M5's runners (M5b Revision 10 item 6). No I/O: each runner only stores its paths."""
    from ds_agents.agents import reporter
    from ds_agents.agents.critic import GroundingPass, ResultsCritic
    from ds_agents.checks.runner import CheckRunner
    from ds_agents.engine.method_select import select_method
    from ds_agents.engine.runtime import RuntimeDeps
    from ds_agents.services import profiler
    from ds_agents.tools import registry as tool_registry
    from ds_agents.tools import sandbox_tools
    from ds_agents.tools.check_tools import SandboxChecks

    for name, register in (("sandbox.exec", sandbox_tools.register), ("profiler.profile", profiler.register),
                           ("report.render", reporter.register)):
        if tool_registry.implementation(name) is None:      # per tool: a registration that failed midway is retried, not doubled
            register()
    root, charters = paths().cookbooks.parent, _charters()
    return RuntimeDeps(catalogue=catalogue, acomplete=acomplete, egress_filter=DataPolicyFilter(),
                       question_timeout_s=question_timeout_s, checks=CheckRunner(catalogue, kernel=SandboxChecks(root)),
                       critic=ResultsCritic(catalogue, content_root=root, charters_dir=charters),
                       grounding=GroundingPass(charters_dir=charters),
                       method_select=functools.partial(select_method, timeout_s=14400))


def _charters() -> Path:
    """The package's ``agents/charters``: the folder ``RuntimeDeps`` reads when its ``charters_dir`` is None."""
    from ds_agents.engine import runtime

    return Path(runtime.__file__).resolve().parent.parent / "agents" / "charters"


_M5_TIMEOUTS = ("method_choice.timeout_s", "deviation.timeout_s", "check_gate.timeout_s")
_AUTO_APPROVE = "gates.auto_approve"
_GATE_POLICY_KEYS = {"max_usd": "auto_approve_max_usd", "max_level": "auto_approve_max_level",
                     "confirmatory": "auto_approve_confirmatory", "report_auto_window_s": "report_auto_window_s"}


@dataclass(frozen=True)
class M5Settings:
    method_choice_timeout_s: int
    deviation_timeout_s: int
    check_gate_timeout_s: int
    gate_policy: GatePolicy


def gate_policy_of(value: object) -> GatePolicy:
    """``gates.auto_approve`` as the T2 ``GatePolicy`` (M5b §4's key map); a missing or unknown key is named, never a value."""
    if not isinstance(value, dict):
        raise OrchestratorConfigError(f"core.settings {_AUTO_APPROVE} must be an object")
    for key in sorted(set(value) - set(_GATE_POLICY_KEYS)):
        raise OrchestratorConfigError(f"core.settings {_AUTO_APPROVE} has an unknown key {str(key)[:80]}")
    for key in _GATE_POLICY_KEYS:
        if key not in value:
            raise OrchestratorConfigError(f"core.settings {_AUTO_APPROVE} has no {key} (migration 0050 seeds it)")
    return GatePolicy(**{field: value[key] for key, field in _GATE_POLICY_KEYS.items()})


async def m5_settings(conn: AsyncConnection) -> M5Settings:
    """The four M5 settings ``serve()`` applies, read in one query (see the module docstring)."""
    keys = [*_M5_TIMEOUTS, _AUTO_APPROVE]
    found = dict(await (await conn.execute("SELECT key, value FROM core.settings WHERE key = ANY(%s)", (keys,))).fetchall())
    for key in keys:
        if key not in found:
            raise OrchestratorConfigError(f"core.settings has no {key} (migration 0050 seeds it)")
    for key in _M5_TIMEOUTS:
        if not isinstance(found[key], int) or isinstance(found[key], bool):
            raise OrchestratorConfigError(f"core.settings {key} must be an integer number of seconds")
    return M5Settings(method_choice_timeout_s=found["method_choice.timeout_s"], deviation_timeout_s=found["deviation.timeout_s"],
                      check_gate_timeout_s=found["check_gate.timeout_s"], gate_policy=gate_policy_of(found[_AUTO_APPROVE]))


def t2_support(deps: RuntimeDeps, t1: T1Support, gate_policy: GatePolicy, *,
               method_choice_timeout_s: int = 14400) -> T2Support:
    """Intake's T2 wiring (M5b Revision 10 items 6 and 9): production and ``dsa replay --audit`` both build it here."""
    from ds_agents.agents.intake import T2Support
    from ds_agents.agents.planner import PlannerDeps
    from ds_agents.engine.method_select import select_method

    select = functools.partial(select_method, timeout_s=method_choice_timeout_s)
    planner = PlannerDeps(charters_dir=_charters(), gate_policy=gate_policy, select=select, images=_current_images,
                          params_timeout_s=t1.params_timeout_s, rows_seen=t1.rows_seen)
    return T2Support(planner=planner, runtime=dataclasses.replace(deps, method_select=select), policy=t1.policy)


async def _setting_int(pool: AsyncConnectionPool, key: str) -> int | None:
    async with pool.connection() as conn:
        row = await (await conn.execute("SELECT value FROM core.settings WHERE key = %s", (key,))).fetchone()
    return None if row is None else int(row[0])


def _current_images() -> dict[str, str]:
    """The pin file's current image id of every image (read when a T1 compile starts, never at import)."""
    from ds_agents.sandboxd.contract import ImagePinFile
    from ds_agents.services.profiler import PIN_FILE

    pins = ImagePinFile.model_validate_json((paths().images / PIN_FILE).read_text(encoding="utf-8"))
    return {name: entry.current.id for name, entry in pins.images.items()}


def _policy_context() -> PolicyContext:
    """As ``cli_plan._context`` builds it, with the engines config's provider localities. ``gate_policy`` is the CLI's default
    (no USD ceiling): a T1 plan up to L1 is auto-approved by tier (``gates.auto_ok``); the setting ``gates.auto_approve`` is
    M5a's. ``no_retention`` is True for every T1 compile and for the reviser (V016, fail closed): a T1 plan never binds a
    model that needs retention. Reading the project's own flag needs it on the run snapshot and is deferred (known limit B-65)."""
    from ds_agents.budget.kinds import load_ledger_kinds
    from ds_agents.plan.ir import GatePolicy
    from ds_agents.plan.policy import PolicyContext, load_policy_defaults, load_tier_caps

    fields = load_policy_defaults()
    wall_caps = fields.pop("wall_caps")
    fields.update(no_retention=True, gate_policy=GatePolicy(auto_approve_max_usd=0),
                  caps=load_tier_caps(load_ledger_kinds(), wall_caps),
                  provider_locality={name: spec.locality for name, spec in registry.current_config().providers.items()})
    return PolicyContext(**fields)


def t1_support(catalogue: Catalogue, *, params_timeout_s: int | None = None, none_timeout_s: int | None = None) -> T1Support:
    """The T1 wiring (no database): production and ``dsa replay --audit`` both build it here. A ``None`` timeout leaves the
    field's default, the seeded value."""
    from ds_agents.agents.intake import T1Support

    more: dict[str, int] = {}
    if params_timeout_s is not None:
        more["params_timeout_s"] = params_timeout_s
    if none_timeout_s is not None:
        more["none_timeout_s"] = none_timeout_s
    return T1Support(catalogue=catalogue, policy=_policy_context(), images=_current_images, **more)


async def _t1_support(pool: AsyncConnectionPool, catalogue: Catalogue) -> T1Support:
    asked = await _setting_int(pool, "questions.timeout_s")
    none = await _setting_int(pool, "t1.none_timeout_s")
    return dataclasses.replace(t1_support(catalogue, params_timeout_s=asked, none_timeout_s=none), rows_seen=_rows_seen(pool))


def _rows_seen(pool: AsyncConnectionPool):
    """M7 section 32.9's fact for intake's and the T2 planner's compiles, read on its own connection right before each one."""
    from ds_agents.artifacts.rows_viewed import rows_seen_before_lock

    async def read(run_id, inputs):
        async with pool.connection() as conn:
            return await rows_seen_before_lock(conn, run_id=run_id, inputs=inputs)
    return read


async def _default_program(pool: AsyncConnectionPool, blobs: BlobStore | None = None) -> RunProgram:
    """M4b section 11's wiring: ``PlanProgram`` over ``production_deps``, its intake step the T1- and T2-aware ``IntakeProgram``
    (M5b §4: the M5 settings read once), over ``knowledge.setup(deps, pool=pool)`` (M6 section 13 W0k-b). With ``blobs`` (the
    CAS) it also registers the plan reviser (section 3.5). The
    ``Replanner`` is ``serve()``'s, on the ``Worker`` (M5b Revision 10 item 8; it replaces M4b-D24's none)."""
    from ds_agents.agents.intake import IntakeProgram
    from ds_agents.engine.plan_program import PlanProgram
    from ds_agents.plan import catalogue

    loaded = catalogue.load_catalogue(paths().cookbooks.parent)
    t1 = await _t1_support(pool, loaded)
    deps = production_deps(catalogue=loaded, question_timeout_s=t1.params_timeout_s)
    async with pool.connection() as conn:
        settings = await m5_settings(conn)
    deps = dataclasses.replace(deps, check_gate_timeout_s=settings.check_gate_timeout_s,
                               deviation_timeout_s=settings.deviation_timeout_s)
    deps = knowledge.setup(deps, pool=pool)            # M6 section 13 W0k-b: here, never in production_deps (dsa replay's)
    t2 = t2_support(deps, t1, settings.gate_policy, method_choice_timeout_s=settings.method_choice_timeout_s)
    if blobs is not None:
        gates.register_plan_reviser(plan_reviser.reviser(catalogue=loaded, policy=t1.policy, blobs=blobs))
    return PlanProgram(t2.runtime, intake=IntakeProgram(acomplete=deps.acomplete, t1=t1, t2=t2))


def _disk_floor_bytes(env: Mapping[str, str] | None = None) -> int:
    raw = (os.environ if env is None else env).get("DSA_SANDBOX_DISK_FLOOR_GIB", "").strip() or "10"
    try:
        gib = float(raw)
    except ValueError:
        gib = -1.0
    if not 0 <= gib < 1 << 30:
        raise OrchestratorExit(2, "DSA_SANDBOX_DISK_FLOOR_GIB must be a number of GiB, zero or more (or unset)")
    return int(gib * (1 << 30))


def _mlflow_url(env: Mapping[str, str] | None = None) -> str:
    """``DSA_MLFLOW_URL`` stripped: "" when blank, else the URL ``mlflow_mirror.check_url`` accepts (M8 22.1 item 1)."""
    url = (os.environ if env is None else env).get("DSA_MLFLOW_URL", "").strip()
    if not url:
        return ""
    try:
        return mlflow_mirror.check_url(url)
    except ValueError:
        raise OrchestratorExit(2, "DSA_MLFLOW_URL must be a plain http(s)://host[:port][/path] URL with no userinfo, query or "
                                  "fragment (or empty)") from None


async def serve(config: OrchestratorConfig, *, program: RunProgram | None = None, blobs: BlobStore | None = None,
                die: Callable[[int], NoReturn] = os._exit, pump_poll_s: float = 5.0, interval_s: float = INTERVAL_S,
                stop_grace_s: float = STOP_GRACE_S, probes: Callable[[], dict[str, ProbeResult]] = probe_all) -> None:
    """§9 steps 2-5; see the module docstring. Raises ``OrchestratorExit`` (2 or 70) or what killed a task."""
    from ds_agents.agents import planner
    from ds_agents.artifacts.cas import LocalCas
    from ds_agents.plan.content import ContentError

    owner_chat_id = _owner_chat_id()
    floor_bytes = _disk_floor_bytes()
    _mlflow_url()
    await registry.load_config()
    cas = blobs if blobs is not None else LocalCas(config.cas_root)
    substrate = ReconcilerSubstrate(config.conninfo, blobs=cas)
    try:
        await substrate.launch()
    except SchemaNotReady as error:
        await substrate.close()
        raise OrchestratorExit(2, str(error)) from error
    pool = make_pool(config.conninfo, name="dsa-orchestrator", max_size=2)
    await pool.open()
    try:
        chosen = program if program is not None else await _default_program(pool, cas)
        replanner = planner.PlanReplanner(context=_policy_context(), load_parent=planner.catalogue_loader(
            content_root=paths().cookbooks.parent, connect=pool.connection, blobs=cas))
    except (ContentError, TypeError, ValueError) as error:
        await pool.close()
        await substrate.close()
        raise OrchestratorExit(2, f"the program cannot start: {error}") from error
    ingest.register(cas, disk_floor_bytes=floor_bytes)      # before the pump runs: an ingest row waits for its handler
    worker = Worker(substrate, chosen, ledger=PgLedger(), die=die, effect=effects.dispatch, replanner=replanner)
    state: dict[str, object] = {"pump_active": 0, "probes": {}, "pump": None}
    async with pool.connection() as conn:
        started_at = (await (await conn.execute("SELECT now()")).fetchone())[0].astimezone(UTC).isoformat()

    async def pump() -> None:
        while True:                                     # D18: a second orchestrator's pump waits on standby
            each = CommandPump(PumpContext(config.conninfo, substrate,
                                           engines_profile=lambda: registry.current_config().active_profile), poll_s=pump_poll_s)
            try:
                state["pump_active"] = 1
                state["pump"] = each
                await each.run()
            except PumpLockUnavailable:
                state["pump_active"] = 0
                state["pump"] = None
                await asyncio.sleep(pump_poll_s)

    async def tell_owner_publisher_is_failing() -> None:
        """The host notice's path (``enqueue_tg``, ``run_id`` null), keyed by the database clock: one per failing streak."""
        if owner_chat_id is None:
            log.warning("the publisher keeps failing, but DSA_TELEGRAM_ALLOWED_USER_ID is not set: no owner notice is sent")
            return
        async with pool.connection() as conn:
            now = (await (await conn.execute("SELECT now()")).fetchone())[0]
            await enqueue_tg(conn, TgSend(chat_id=owner_chat_id, text=_PUBLISHER_NOTICE),
                             dedupe_key=f"publisher_failing:{now.isoformat()}")

    async def publish() -> None:
        """§6.2: the publisher's loop; an error of the loop itself is logged and the loop restarted, a lost database ends it.
        After ``PUBLISHER_FAILURES_BEFORE_NOTICE`` consecutive failed runs the owner is told once;
        a loop run that completed two passes before it broke resets the streak."""
        from ds_agents.artifacts.publisher import Publisher
        from ds_agents.artifacts.store import LocalStore

        publisher = Publisher(config.conninfo, store=LocalStore(cas, paths().projects), cas=cas,
                              tables=chosen.deps.catalogue.tables)
        failed = 0
        passes = 0
        run_once = publisher.run_once

        async def counted_run_once() -> int:
            nonlocal passes
            done = await run_once()
            passes += 1
            return done

        publisher.run_once = counted_run_once
        while True:
            passes = 0
            try:
                await publisher.serve(asyncio.Event())
            except psycopg.OperationalError:
                raise
            except Exception:  # noqa: BLE001 - the contract's supervisor: log the failed loop, wait, restart it
                # serve() reads its settings after the first run_once, so one pass proves nothing: a loop run is healthy
                # only when it got past its first iteration (two passes) before it broke
                if passes >= 2:
                    failed = 0
                failed += 1
                log.error("the publisher loop failed; restarting it", exc_info=True)
                if failed == PUBLISHER_FAILURES_BEFORE_NOTICE:
                    await tell_owner_publisher_is_failing()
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
                               counters={**worker.counters(), **(m8.m8_counters() if program is None else {}),
                                         "pump_active": int(state["pump_active"])})

    heart = HostNoticeHeartbeater(pool, detail=detail, owner_chat_id=owner_chat_id, interval_s=interval_s)
    stopping = asyncio.Event()
    restore = _on_signals(stopping)
    tasks = {asyncio.create_task(worker.run(), name="worker"), asyncio.create_task(pump(), name="pump"),
             asyncio.create_task(probe_loop(), name="probes"), asyncio.create_task(heart.run(), name="heartbeat")}
    if program is None:                                 # an injected program (a test's) has no catalogue to publish with
        tasks.add(asyncio.create_task(publish(), name="publisher"))
        tasks.update(asyncio.create_task(each, name=each.__name__) for each in m8.m8_tasks(pool))    # M8 W0m-b
        tasks.add(asyncio.create_task(librarian.sweep_loop(pool), name="librarian"))                # M6 section 8.4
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
            error.add_note(f"the {dead.get_name()} task died")     # the CLI's critical log names the task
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
