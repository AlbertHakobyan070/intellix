"""sandboxd: the aiohttp application that owns the Docker socket (docs/contracts/M4a.md §3; M4a-D2 to D8, D13, D14, D16 to D19).

Contract (the sections below are the definitions; this docstring lists where each lives):
- §3.1 auth and startup: every route needs ``Authorization: Bearer <DSA_SANDBOXD_TOKEN>`` (``hmac.compare_digest``; a miss is
  ``401`` with no body); ``Sandboxd.startup`` makes the refusals of §3.1 in order, each a ``SandboxdStartupError`` naming its
  ``cause`` (exit 2), and then the §3.5 restart cleanup of this stack's kernels and networks (M4a-D7).
- Revision 12: with an ``EgressBackend``, ``egress.startup()`` runs after the refusals and before that cleanup; if it raises,
  sandboxd logs a fixed ``egress_startup_failed`` ERROR and refuses to start (``egress_unavailable``: a backend that could not
  revoke may still be attached to a project network), after ending this stack's kernels.
  Shutdown runs ``egress.aclose()`` once, before the clients close, and only
  if startup reached the egress step; with no backend both are skipped.
- §3.2 and §3.3: the kernel container and its routes. Every create body is ``kernel_create_body``; the project network is
  ``project_network_body``, inspected after creation and refused with ``500 network_not_isolated`` unless internal and
  ``isolated``.
- §3.4 admission, lifecycle and executes: ADR-0008 §1.3 d (``admission.compute_room``), one kernel per project (``project_busy``),
  a strict FIFO queue completed by polling, an in-place raise by one ``ContainerUpdate``; one execute at a time per kernel; **at
  most once per ``(session, cell_id)`` within one process (M4a-D19), the key check first**; a deadline, a bounded streamed answer,
  ``setup_code`` recomputed, ``kernel_seq`` counted here; collection inside the execute's FIFO slot (§3.7).
  Every end of a kernel is a kill and a forced remove (``DockerOps.end_container``), never a Docker stop.
- The agent's raw answer goes through ``check_execute_response`` (ADR-0008 §1.3 b, "checks at the source") before it is validated
  as ``AgentResult`` (Revision 8), so a surrogate, a NaN or a negative measurement is replaced and listed, never a lost answer.
- sandboxd holds no database and appends no event (M4a-D2); the token, a kernel's token and an environment are never logged.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import math
import re
import secrets
import signal
import time
from collections import OrderedDict, deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

import httpx
from aiohttp import web
from pydantic import ValidationError

from ds_agents.artifacts.cas import LocalCas
from ds_agents.config import paths
from ds_agents.kernel_agent.setup import setup_code as expected_setup_code
from ds_agents.sandboxd import contract as c
from ds_agents.sandboxd.admission import HostGate, Live, Room, UsageWindow, compute_room, version_tuple, vm_cap
from ds_agents.sandboxd.disk import DiskState, OsLayer, RealOs, disk_pass
from ds_agents.sandboxd.docker_ops import (
    ISOLATED_OPTION,
    DockerError,
    DockerOps,
    kernel_create_body,
    kernel_id_for,
    project_network_body,
    seccomp_profile_json,
)
from ds_agents.sandboxd.reaper import reap_pass
from ds_agents.sandboxd.staging import StageError, StageRequest, collect_all, stage_inputs

__all__ = ["ApiError", "CallerGone", "EgressBackend", "Sandboxd", "SandboxdConfig", "SandboxdStartupError", "bind_address", "run",
"serve"]

log = logging.getLogger("ds_agents.sandboxd")

EXECUTE_KEEP_KEYS = 1_000_000                 # §3.4: accepted keys kept per process, oldest dropped first
EXECUTE_KEEP_BYTES = 64 * 2**20               # §3.4: stored response bodies, oldest session's first
AGENT_ANSWER_SLACK_BYTES = 2**20              # §3.4: added to DSA_SANDBOX_RESULT_BYTES for the agent's answer read limit
AGENT_PORT = 8800
AGENT_CALL_S = 5.0                            # bound of every agent call but /execute (which has its deadline)
AGENT_READY_S = 30.0                          # how long a create waits for a started kernel's agent
_STACK = re.compile(r"^[a-z][a-z0-9-]{0,30}$")
_DESKTOP = re.compile(r"^Docker Desktop (\d+)\.(\d+)\.(\d+)( |$)")
_PROJECT = re.compile(r"^[a-z0-9][a-z0-9-]{1,39}$")
_INT_MEASURES = ("mem_peak", "mem_need_peak", "mem_need_start", "agent_duration_ms")
_ORDER = {"small": 0, "medium": 1, "large": 2, "gpu": 3}


# --- configuration and errors -----------------------------------------------------------------------------------------------


class SandboxdStartupError(Exception):
    """A refusal to start (M4a §3.1); ``cause`` names it; the process exits 2."""

    def __init__(self, cause: str, message: str) -> None:
        super().__init__(f"{cause}: {message}")
        self.cause, self.message = cause, message


class ApiError(Exception):
    """An answer with a ``SandboxError`` body (M4a §3.3)."""

    def __init__(self, status: int, code: str, message: str, detail: dict[str, Any] | None = None) -> None:
        super().__init__(f"{status} {code}")
        self.status, self.code, self.message, self.detail = status, code, message[:300], detail or {}


class CallerGone(Exception):
    """A queued execute was dropped because its caller disconnected before it reached the kernel (M4a-D19)."""


@dataclass(frozen=True)
class SandboxdConfig:
    """§9's settings (environment variables; defaults are today's values) plus the paths of the container view."""

    token: str
    stack: str | None
    projects_volume: str | None
    mem_budget_gb: int | None
    wsl_verified: str | None
    projects_dir: Path
    cas_dir: Path
    host_dir: Path
    images_dir: Path
    hostname: str = ""
    docker_socket: str = "/var/run/docker.sock"
    port: int = 8791
    host_commit_floor_gb: int = 2
    host_snapshot: str = "required"
    host_snapshot_read_s: float = 5.0
    host_snapshot_fresh_s: float = 180.0
    docker_desktop_min: str = "4.98.0"
    wsl_min: str = "3.0.3"
    idle_reap_s: float = 1200.0
    reap_every_s: float = 60.0
    idle_cpu_rate: float = 0.1
    session_idle_s: int = 900
    output_bytes: int = 65536
    image_bytes: int = 2097152
    result_bytes: int = 8388608
    collect_max_bytes: int = 268435456
    timeout_grace_s: float = 30.0
    agent_slack_s: float = 30.0
    queue_poll_ttl_s: float = 60.0
    work_quota_bytes: int = 21474836480
    work_quota_files: int = 1000000
    disk_floor_gib: float = 10.0
    inode_floor_pct: float = 5.0
    disk_check_s: float = 5.0
    egress_max_ttl_s: int = 3600
    egress_log_lines: int = 500

    @classmethod
    def from_env(cls, env: dict[str, str]) -> SandboxdConfig:
        token = env.get("DSA_SANDBOXD_TOKEN", "")
        if not token:
            raise SandboxdStartupError("config", "DSA_SANDBOXD_TOKEN is required")
        p = paths()
        if p.view != "container":
            raise SandboxdStartupError("config", "sandboxd runs in the container view (DSA_PATHS_VIEW=container)")

        def num(name: str, default: float, kind: type = float) -> Any:
            raw = env.get(name)
            if raw is None or raw == "":
                return default
            try:
                return kind(raw)
            except ValueError:
                raise SandboxdStartupError("config", f"{name} is not a number") from None

        budget = env.get("DSA_SANDBOX_MEM_BUDGET_GB")
        try:
            budget_gb = int(budget) if budget else None
        except ValueError:
            raise SandboxdStartupError("mem_budget", "DSA_SANDBOX_MEM_BUDGET_GB is not an integer") from None
        mode = env.get("DSA_HOST_SNAPSHOT", "required")
        if mode not in ("required", "off"):
            raise SandboxdStartupError("config", "DSA_HOST_SNAPSHOT must be required or off")
        grace = num("DSA_SANDBOX_TIMEOUT_GRACE_S", 30.0)
        if not (math.isfinite(grace) and 1 <= grace <= 3600):
            raise SandboxdStartupError("config", "DSA_SANDBOX_TIMEOUT_GRACE_S must be a number in 1..3600")
        return cls(
            token=token, stack=env.get("DSA_STACK") or None, projects_volume=env.get("DSA_PROJECTS_VOLUME") or None,
            mem_budget_gb=budget_gb, wsl_verified=env.get("DSA_WSL_VERIFIED") or None, projects_dir=p.projects, cas_dir=p.cas,
            host_dir=p.host, images_dir=p.images, hostname=env.get("HOSTNAME", ""), port=num("DSA_SANDBOXD_PORT", 8791, int),
            host_commit_floor_gb=num("DSA_HOST_COMMIT_FLOOR_GB", 2, int), host_snapshot=mode,
            host_snapshot_read_s=num("DSA_HOST_SNAPSHOT_READ_S", 5.0), host_snapshot_fresh_s=num("DSA_HOST_SNAPSHOT_FRESH_S",
            180.0),
            docker_desktop_min=env.get("DSA_DOCKER_DESKTOP_MIN", "4.98.0"), wsl_min=env.get("DSA_WSL_MIN", "3.0.3"),
            idle_reap_s=num("DSA_SANDBOX_IDLE_REAP_S", 1200.0), reap_every_s=num("DSA_SANDBOX_REAP_EVERY_S", 60.0),
            idle_cpu_rate=num("DSA_SANDBOX_IDLE_CPU_RATE", 0.1), session_idle_s=num("DSA_SANDBOX_SESSION_IDLE_S", 900, int),
            output_bytes=num("DSA_SANDBOX_OUTPUT_BYTES", 65536, int), image_bytes=num("DSA_SANDBOX_IMAGE_BYTES", 2097152, int),
            result_bytes=num("DSA_SANDBOX_RESULT_BYTES", 8388608, int),
            collect_max_bytes=num("DSA_SANDBOX_COLLECT_MAX_BYTES", 268435456, int),
            timeout_grace_s=grace, agent_slack_s=num("DSA_SANDBOX_AGENT_SLACK_S", 30.0),
            queue_poll_ttl_s=num("DSA_SANDBOX_QUEUE_POLL_TTL_S", 60.0),
            work_quota_bytes=num("DSA_SANDBOX_WORK_QUOTA_BYTES", 21474836480, int),
            work_quota_files=num("DSA_SANDBOX_WORK_QUOTA_FILES", 1000000, int),
            disk_floor_gib=num("DSA_SANDBOX_DISK_FLOOR_GIB", 10.0), inode_floor_pct=num("DSA_SANDBOX_INODE_FLOOR_PCT", 5.0),
            disk_check_s=num("DSA_SANDBOX_DISK_CHECK_S", 5.0), egress_max_ttl_s=num("DSA_EGRESS_MAX_TTL_S", 3600, int),
            egress_log_lines=num("DSA_EGRESS_LOG_LINES", 500, int))


class EgressBackend(Protocol):
    """M4-4's seam (M4a §3.6). Without one, every grant answers ``409 egress_unavailable``."""

    async def grant(self, project: str, request: c.EgressGrantRequest) -> c.EgressGrant: ...
    async def revoke(self, grant_id: str) -> dict[str, Any]: ...
    async def startup(self) -> None: ...      # revokes every grant file, disconnects egress from every project network
    async def aclose(self) -> None: ...       # revokes every live grant


def bind_address(self_inspect: dict[str, Any], stack: str) -> str:
    """sandboxd's address on the ``<stack>_dsa_core`` network, the only address it listens on (M4a-D16)."""
    network = ((self_inspect.get("NetworkSettings") or {}).get("Networks") or {}).get(f"{stack}_dsa_core") or {}
    address = network.get("IPAddress")
    if not address:
        raise SandboxdStartupError("bind_address", f"sandboxd's container has no address on {stack}_dsa_core")
    return str(address)


# --- state ------------------------------------------------------------------------------------------------------------------


class AnswerTooLarge(Exception):
    pass


class AgentHttpError(Exception):
    pass


@dataclass
class Stat:
    cpu_ns: int
    disk: int
    mem: int
    at: float = 0.0


@dataclass(eq=False)
class ExecEntry:
    kernel_id: str
    req: c.ExecuteRequest
    key: bytes
    expected_setup: str
    enqueued: float
    fut: asyncio.Future[c.ExecuteResponse]
    callers: list[Callable[[], bool]]
    task: asyncio.Task[bytes] | None = None
    interrupt_reason: str | None = None
    contended: bool = False


@dataclass(eq=False)
class Kernel:
    kernel_id: str
    project: str
    language: str
    image: str
    image_digest: str
    profile: str
    container_id: str
    token: str
    created: float
    last_activity: float
    state: str = "starting"
    session: str | None = None
    seq: int = 0
    prev_execute: c.PrevExecute | None = None
    session_out_dir: tuple[str, ...] | None = None
    queue: deque[ExecEntry] = field(default_factory=deque)
    wake: asyncio.Event = field(default_factory=asyncio.Event)
    current: ExecEntry | None = None
    worker: asyncio.Task[None] | None = None
    ready_task: asyncio.Task[None] | None = None
    ended: bool = False
    # the second read of the previous execute (or at ready): cpu_s_between's start
    last_read: Stat | None = None
    idle_mark: Stat | None = None                    # the reaper's own reads; never moves last_read
    interrupted_pass: int | None = None
    pinned: bool = True                              # not evictable until a caller has seen it ready (create's answer, or a poll)

    @property
    def mem_limit(self) -> int:
        return c.PROFILES[self.profile].mem_bytes or 0       # type: ignore[index]


@dataclass(eq=False)
class QueueEntry:
    kernel_id: str
    req: c.KernelCreate
    reason: str
    last_poll: float
    error: ApiError | None = None


@dataclass(slots=True)
class KeyRec:
    session: str
    profile: str
    image_digest: str
    timeout_s: int
    entry: ExecEntry | None
    seq: int = 0


def _vt(text: str | None) -> tuple[int, ...] | None:
    if text is None or not re.fullmatch(r"\d+(\.\d+)*", text):
        return None
    return tuple(int(x) for x in text.split("."))


class Sandboxd:
    """All of sandboxd's state. The aiohttp handlers are thin: they parse, call a method here and map ``ApiError``."""

    def __init__(self, cfg: SandboxdConfig, *, ops: DockerOps, agent_transport: httpx.AsyncBaseTransport | None = None,
                 clock: Callable[[], float] | None = None, os_layer: OsLayer | None = None, cas: Any = None,
                 egress: EgressBackend | None = None) -> None:
        self.cfg, self.ops = cfg, ops
        self.clock = clock or time.monotonic
        self.os: OsLayer = os_layer or RealOs()
        self.cas = cas
        self.egress = egress
        self._egress_owned: EgressBackend | None = None  # set by _egress_startup only: a refused start never touches a backend
        self.agent = httpx.AsyncClient(transport=agent_transport, timeout=None)
        self.boot_id = secrets.token_hex(8)                          # not a secret (M4a §4.2): keeps out_dirs of processes apart
        self.kernels: dict[str, Kernel] = {}
        self.fifo: list[QueueEntry] = []
        self.busy_entries: list[QueueEntry] = []
        self.refused: dict[str, tuple[ApiError, float]] = {}      # a popped entry's error, answered once to its own poller
        self.keys: OrderedDict[bytes, KeyRec] = OrderedDict()
        self.bodies: OrderedDict[tuple[str, str], tuple[bytes, str]] = OrderedDict()
        self.stored_bytes = 0
        self.admission_lock = asyncio.Lock()
        self.collect_lock = asyncio.Lock()
        self.disk_lock = asyncio.Lock()
        self.disk = DiskState()
        self.usage = UsageWindow()
        self.gate: HostGate | None = None
        self.info: dict[str, Any] = {}
        self.platform = ""
        self.self_id = ""
        self.self_inspect: dict[str, Any] = {}
        self._oom: dict[str, int] = {}
        self._oom_seen: set[tuple[str, Any]] = set()
        self._cursor = 0
        self._inflight: set[ExecEntry] = set()
        self._tasks: list[asyncio.Task[None]] = []
        self._unended: set[str] = set()                 # containers whose end failed: retried until they are gone

    # --- startup (§3.1, §3.5) --------------------------------------------------------------------------------------------------

    async def startup(self) -> None:
        cfg = self.cfg
        if not cfg.stack or not _STACK.fullmatch(cfg.stack) or not cfg.projects_volume:
            raise SandboxdStartupError("stack_config", "DSA_STACK (^[a-z][a-z0-9-]{0,30}$) and DSA_PROJECTS_VOLUME are required")
        try:
            self.self_inspect = await self.ops.inspect(cfg.hostname)
        except DockerError:
            raise SandboxdStartupError("stack_mismatch", "sandboxd cannot inspect its own container") from None
        self.self_id = self.self_inspect["Id"]
        label = (self.self_inspect.get("Config", {}).get("Labels") or {}).get("com.docker.compose.project")
        if label != cfg.stack or cfg.projects_volume != f"{cfg.stack}_projects":
            raise SandboxdStartupError("stack_mismatch",
            "DSA_STACK or DSA_PROJECTS_VOLUME disagrees with sandboxd's compose project")
        try:
            version, info = await self.ops.version(), await self.ops.info()
        except DockerError as error:
            raise SandboxdStartupError("engine_unreachable", f"the Engine did not answer ({error.status})") from None
        self.info = info
        if cfg.mem_budget_gb is None or cfg.mem_budget_gb * 2**30 > int(info.get("MemTotal", 0)) - 2**30:
            raise SandboxdStartupError("mem_budget", "DSA_SANDBOX_MEM_BUDGET_GB is unset or above MemTotal - 1 GiB (ADR-0006)")
        if str(info.get("CgroupVersion")) != "2":
            raise SandboxdStartupError("cgroup_version", "every measurement of ADR-0008 §1.3 b is defined on cgroup v2")
        if not any(str(o).startswith("name=seccomp") for o in info.get("SecurityOptions") or ()):
            raise SandboxdStartupError("no_seccomp", "the engine does not list seccomp in SecurityOptions (M4a-D13)")
        if (_vt(version.get("Version")) or (0,)) < (28, 0) or (_vt(version.get("ApiVersion")) or (0,)) < (1, 48):
            raise SandboxdStartupError("engine_floor", "Engine 28.0 / API 1.48 or newer is required (M4a §3.1)")
        self.platform = str((version.get("Platform") or {}).get("Name", ""))
        self._check_host_patch()
        if not await self.ops.volume_exists(cfg.projects_volume):
            raise SandboxdStartupError("volume_missing", f"the projects volume {cfg.projects_volume} does not exist")
        self._read_pins()                                              # raises pin_file; a missing file is fine
        try:
            seccomp_profile_json()
        except (OSError, ValueError):
            raise SandboxdStartupError("seccomp_profile",
            "contracts/golden/seccomp_kernel.v1.json cannot be read (M4a-D13)") from None
        await self._egress_startup()
        await self._cleanup()
        self.gate = HostGate(mode=cfg.host_snapshot, fresh_s=cfg.host_snapshot_fresh_s, wsl_min=version_tuple(cfg.wsl_min,
        strict=True),
                             wsl_verified=version_tuple(cfg.wsl_verified, strict=True),             # type: ignore[arg-type]
                             vm_kernel=version_tuple(str(info.get("KernelVersion", ""))))
        log.info("sandboxd_started stack=%s boot=%s platform=%s", cfg.stack, self.boot_id, self.platform)

    async def _egress_startup(self) -> None:
        """Revision 12: the backend revokes every grant before cleanup removes networks. A failure fails closed: a backend
        that could not revoke may still be attached to a project network with a stale allow-list, so sandboxd refuses to
        start (``egress_unavailable``) after ending this stack's kernels (their grant timers died with the old process);
        shutdown still calls ``aclose`` because ``_egress_owned`` is already set."""
        self._egress_owned = self.egress
        if self.egress is None:
            return
        try:
            await self.egress.startup()
        except Exception:  # noqa: BLE001 - fail closed with a fixed message; the cause may carry paths
            log.error("egress_startup_failed: egress could not revoke every grant, so sandboxd does not start")
            try:                           # their grant timers died with the old process: no kernel may outlive a refused start
                await self._end_kernels()
            except DockerError as docker_error:
                log.warning("egress_refusal_cleanup kernels not all ended status=%s", docker_error.status)
            raise SandboxdStartupError("egress_unavailable",
                                       "the egress backend could not revoke every grant at startup") from None

    def _check_host_patch(self) -> None:
        """M4a-D14 (a): Docker Desktop at or above the minimum and an owner acknowledgement of the WSL version."""
        cfg = self.cfg
        m = _DESKTOP.match(self.platform)
        desktop_min = _vt(cfg.docker_desktop_min)
        if m is None or desktop_min is None or tuple(int(g) for g in m.groups()[:3]) < desktop_min:
            raise SandboxdStartupError("host_unpatched", "the engine is not a Docker Desktop at or above DSA_DOCKER_DESKTOP_MIN")
        verified, minimum = version_tuple(cfg.wsl_verified, strict=True), version_tuple(cfg.wsl_min, strict=True)
        if verified is None or minimum is None or verified < minimum:
            raise SandboxdStartupError("host_unpatched", "DSA_WSL_VERIFIED is absent, unparseable or below DSA_WSL_MIN")

    def _read_pins(self) -> c.ImagePinFile | None:
        path = self.cfg.images_dir / "images.v1.json"
        try:
            text = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        except OSError:
            raise SandboxdStartupError("pin_file", "the image pin file cannot be read") from None
        try:
            return c.ImagePinFile.model_validate_json(text)
        except ValidationError:
            raise SandboxdStartupError("pin_file", "the image pin file fails images.v1") from None

    async def _end_kernels(self) -> None:
        """The kernel half of §3.5: end every kernel container of this stack. A DockerError is logged (status only)."""
        for item in await self.ops.list_containers(["dsa.kernel=1", f"dsa.stack={self.cfg.stack}"], all=True):
            log.info("startup_cleanup removed kernel=%s", (item.get("Names") or ["?"])[0].lstrip("/"))
            await self.ops.end_container(item["Id"])

    async def _cleanup(self) -> None:
        """§3.5: stop and remove this stack's kernels, then its project networks (after disconnecting itself). Names only."""
        stack = self.cfg.stack
        await self._end_kernels()
        for net in await self.ops.networks([f"dsa.stack={stack}", "dsa.project"]):
            if self.self_id in (net.get("Containers") or {}):
                await self.ops.network_disconnect(net["Name"], self.self_id)
            try:
                await self.ops.network_remove(net["Name"])
            except DockerError as error:
                log.warning("startup_cleanup network=%s not removed status=%s", net["Name"], error.status)

    # --- the host (M4a-D14 b) ---------------------------------------------------------------------------------------------------

    def _read_snapshot(self) -> c.HostSnapshot | None:
        try:
            return c.HostSnapshot.model_validate_json((self.cfg.host_dir / "host_snapshot.json").read_text(encoding="utf-8"))
        except (OSError, ValidationError):
            return None                                               # absent: a named host_state, shown by /v1/health

    async def refresh_host(self) -> None:
        """One 5 s tick: read the snapshot, sample live containers' usage, roll the window on a new ``taken_at``."""
        assert self.gate is not None
        now = self.clock()
        changed, newly_unpatched = self.gate.update(self._read_snapshot(), now)
        try:
            self.usage.sample({x.id: x.usage for x in await self._live()})
        except DockerError as error:
            log.warning("usage_sample_failed status=%s", error.status)
        if changed:
            self.usage.roll()
        await self._reconcile_lost()
        if newly_unpatched:
            log.error("host_unpatched: every kernel of the stack is stopped")
            for kernel in list(self.kernels.values()):
                await self.end_kernel(kernel, "host_unpatched", drain=False)
        await self.drain_queue()

    async def _reconcile_lost(self) -> None:
        """§3.4: a kernel whose container is no longer running (exited outside sandboxd's own end) becomes ``lost`` and is
        removed."""
        # taken before the listing: a kernel created meanwhile is not judged
        held = list(self.kernels.values())
        try:
            running = {x["Id"] for x in await self.ops.list_containers(["dsa.kernel=1", f"dsa.stack={self.cfg.stack}"])}
        except DockerError as error:
            log.warning("kernel_listing_failed status=%s", error.status)
            return
        for k in held:
            if not k.ended and k.current is None and k.container_id not in running:
                await self.end_kernel(k, "lost", drain=False)         # an in-flight execute resolves itself (connection failure)

    async def retry_ends(self) -> None:
        """Containers whose kill or remove failed stay tracked here and are ended again (the reaper's pass calls this)."""
        for cid in list(self._unended):
            try:
                await self.ops.end_container(cid)
            except DockerError as error:
                log.error("kernel_end_retry_failed container=%s status=%s", cid[:12], error.status)
            else:
                self._unended.discard(cid)

    def _require_admitting(self) -> None:
        assert self.gate is not None
        if self.gate.unpatched:
            raise ApiError(409, "host_unpatched", "the host's Docker Desktop and WSL are not at a corroborated patched version")
        if self.disk.low:
            raise ApiError(409, "disk_low", "the Docker data filesystem is below its free-space or inode floor")

    # --- Docker reads -----------------------------------------------------------------------------------------------------------

    async def _live(self) -> list[Live]:
        out: list[Live] = []
        for item in await self.ops.list_containers():
            cid = item["Id"]
            try:
                info, stats = await self.ops.inspect(cid), await self.ops.stats(cid)
            except DockerError:
                continue                                              # exited between the list and the read: not live
            labels = (info.get("Config") or {}).get("Labels") or {}
            out.append(Live(id=cid, name=(item.get("Names") or [cid[:12]])[0].lstrip("/"),
                            limit=int((info.get("HostConfig") or {}).get("Memory") or 0),
                            usage=int((stats.get("memory_stats") or {}).get("usage") or 0),
                            kernel=labels.get("dsa.kernel") == "1" and labels.get("dsa.stack") == self.cfg.stack))
        return out

    async def _room(self, live: list[Live] | None = None) -> Room:
        assert self.gate is not None
        now = self.clock()
        return compute_room(budget=self._budget(), vm_mem_total=int(self.info.get("MemTotal", 0)), snapshot=self.gate.snapshot,
                            host_ok=self.gate.ok(now), host_mode=self.cfg.host_snapshot,
                            floor=self.cfg.host_commit_floor_gb * 2**30,
                            live=live if live is not None else await self._live(), s=self.usage.s)

    def _budget(self) -> int:
        return (self.cfg.mem_budget_gb or 0) * 2**30

    async def _stats(self, kernel: Kernel) -> Stat | None:
        try:
            data = await self.ops.stats(kernel.container_id)
        except DockerError:
            return None
        write = sum(int(e.get("value", 0)) for e in (data.get("blkio_stats") or {}).get("io_service_bytes_recursive") or []
                    if str(e.get("op", "")).lower() == "write")
        mem = data.get("memory_stats") or {}
        cache = mem.get("stats") or {}
        return Stat(cpu_ns=int(((data.get("cpu_stats") or {}).get("cpu_usage") or {}).get("total_usage", 0)),
                    disk=write + int(cache.get("file_dirty", 0)) + int(cache.get("file_writeback", 0)),
                    mem=int(mem.get("usage", 0)), at=self.clock())

    async def refresh_events(self) -> None:
        """Container ``oom`` events since the last read (M4a §3.4, OOM); counted once per ``(container, time)``."""
        try:
            events = await self.ops.events(self._cursor, [f"dsa.stack={self.cfg.stack}", "dsa.kernel=1"])
        except DockerError as error:
            log.warning("events_read_failed status=%s", error.status)
            return
        for event in events:
            stamp = event.get("timeNano") or event.get("time") or 0
            self._cursor = max(self._cursor, int(event.get("time") or 0))
            cid = (event.get("Actor") or {}).get("ID")
            if event.get("Type") == "container" and event.get("Action") == "oom" and cid and (cid, stamp) not in self._oom_seen:
                self._oom_seen.add((cid, stamp))
                self._oom[cid] = self._oom.get(cid, 0) + 1

    # --- creates (§3.3, §3.4, ADR-0008 §1.3 d) ----------------------------------------------------------------------------------

    def _allowed(self, create: c.KernelCreate) -> bool:
        try:
            pins = self._read_pins()
        except SandboxdStartupError:
            return False                                              # a pin file that turned invalid: nothing is allowed
        entry = pins.images.get(create.image) if pins else None
        return entry is not None and any(a.id == create.image_digest for a in entry.allowed)

    async def _ensure_project(self, project: str) -> None:
        for sub in ("work", "inputs"):
            (self.cfg.projects_dir / project / sub).mkdir(parents=True, exist_ok=True)
        name = f"{self.cfg.stack}_sbx_{project}"
        net = await self.ops.network_inspect(name)
        if net is None:
            await self.ops.network_create(project_network_body(self.cfg.stack, project))       # type: ignore[arg-type]
            net = await self.ops.network_inspect(name)
        if net is None or not net.get("Internal") or (net.get("Options") or {}).get(ISOLATED_OPTION) != "isolated":
            log.error("network_not_isolated network=%s", name)
            raise ApiError(500, "network_not_isolated", "the project network is not internal with an isolated gateway")
        if self.self_id not in (net.get("Containers") or {}):
            await self.ops.network_connect(name, self.self_id)

    def _find_entry(self, kernel_id: str) -> QueueEntry | None:
        return next((e for e in [*self.fifo, *self.busy_entries] if e.kernel_id == kernel_id), None)

    @property
    def queue_length(self) -> int:
        return len(self.fifo) + len(self.busy_entries)

    def _queued_state(self, e: QueueEntry) -> c.KernelState:
        return c.KernelState(kernel_id=e.kernel_id, state="queued", queue_reason=e.reason,                # type: ignore[arg-type]
                             profile=e.req.profile, image_digest=e.req.image_digest)

    def _state(self, k: Kernel, mem_used: int | None = None) -> c.KernelState:
        idle = None if k.current or k.queue else max(0.0, self.clock() - k.last_activity)
        return c.KernelState(kernel_id=k.kernel_id, state=k.state, profile=k.profile, image_digest=k.image_digest,      # type: ignore[arg-type]
                             mem_used=mem_used, mem_limit=k.mem_limit, idle_s=idle, sessions=1 if k.session else 0)

    async def create_kernel(self, req: c.KernelCreate) -> tuple[int, c.KernelState]:
        self._require_admitting()
        if not self._allowed(req):
            raise ApiError(409, "image_not_allowed", "the image is not in the pin file's allowed list for that name")
        spec = c.PROFILES[req.profile]
        if spec.mem_bytes is None:
            raise ApiError(409, "profile_unavailable", f"profile {req.profile} is not available yet")
        if spec.mem_bytes > self._budget():
            raise ApiError(409, "profile_exceeds_budget", "the profile is larger than the sandbox memory budget",
                           {"profile": req.profile, "mem_bytes": spec.mem_bytes, "budget_bytes": self._budget()})
        await self._ensure_project(req.project)
        kernel_id = kernel_id_for(self.cfg.stack, req.project, req.language, req.image_digest)       # type: ignore[arg-type]
        async with self.admission_lock:
            self.refused.pop(kernel_id, None)                          # a new create supersedes an unread refusal
            outcome = await self._decide(req, kernel_id)
        if isinstance(outcome, QueueEntry):
            return 202, self._queued_state(outcome)
        await self._await_ready(outcome)
        outcome.pinned = False
        return 200, self._state(outcome)

    async def _decide(self, req: c.KernelCreate, kernel_id: str) -> Kernel | QueueEntry:
        """Under the admission lock: an existing kernel (raised in place if asked for more), or a started one, or a queue
        entry."""
        now = self.clock()
        existing = self.kernels.get(kernel_id)
        if existing is not None and _ORDER[req.profile] <= _ORDER[existing.profile]:
            return existing                                           # idempotent; a smaller request keeps the larger
        queued = self._find_entry(kernel_id)
        if queued is not None:
            queued.last_poll = now
            if _ORDER[req.profile] > _ORDER[queued.req.profile]:
                queued.req = req
            return queued
        others = [k for k in self.kernels.values() if k.project == req.project and k.kernel_id != kernel_id]
        if self._project_blocked(req.project, kernel_id):
            entry = QueueEntry(kernel_id, req, "project_busy", now)                 # outside the FIFO: never holds its head
            self.busy_entries.append(entry)
            return entry
        for k in others:
            await self.end_kernel(k, "project_busy", drain=False)                  # idle: stopped before our container starts
        entry = QueueEntry(kernel_id, req, self.fifo[0].reason if self.fifo else "sandbox_budget", now)
        if self.fifo:
            self.fifo.append(entry)                                   # strict FIFO: behind what is already waiting
            return entry
        admitted = await self._admit(entry)
        if admitted is not None:
            return admitted
        self.fifo.append(entry)
        return entry

    def _project_blocked(self, project: str, kernel_id: str) -> bool:
        """M4a-D3: another digest of the project is running a cell or already waiting in the FIFO (it would start first)."""
        return any(k.project == project and k.kernel_id != kernel_id and (k.current or k.queue) for k in self.kernels.values()) \
            or any(e.req.project == project and e.kernel_id != kernel_id for e in self.fifo)

    async def _make_room(self, need: int, keep: Kernel | None) -> Room:
        """The room for ``need`` bytes, stopping idle kernels least-recently-used first while that can help (§1.3 d)."""
        room = await self._room()
        while room.room < need and room.reason != "host_unknown":
            idle = [k for k in self.kernels.values()
                    if k is not keep and k.state == "ready" and not k.pinned and not k.current and not k.queue]
            if not idle:
                break
            await self.end_kernel(min(idle, key=lambda k: k.last_activity), "evicted", drain=False)
            room = await self._room()
        return room

    async def _admit(self, entry: QueueEntry) -> Kernel | None:
        """Try to admit one create (or one in-place raise) now; None (with ``entry.reason`` set) when it does not fit."""
        req, existing = entry.req, self.kernels.get(entry.kernel_id)
        wanted = c.PROFILES[req.profile]
        need = (wanted.mem_bytes or 0) - (existing.mem_limit if existing else 0)
        room = await self._make_room(need, existing)
        if room.room < need:
            entry.reason = room.reason
            return None
        if existing is not None:
            await self.ops.update(existing.container_id, {"Memory": wanted.mem_bytes, "MemorySwap": wanted.mem_bytes,
                                                          "NanoCpus": (wanted.cpus or 0) * 10**9})
            existing.profile = req.profile
            return existing
        return await self._start(req, entry.kernel_id)

    async def _start(self, req: c.KernelCreate, kernel_id: str) -> Kernel:
        token = secrets.token_hex(32)
        body = kernel_create_body(self.cfg.stack, self.cfg.projects_volume, req.project, req.language, req.image_digest,   # type: ignore[arg-type]
                                  req.profile, token)
        try:
            try:
                cid = await self.ops.create(kernel_id, body)
            except DockerError as error:
                if error.status != 409:
                    raise
                log.warning("kernel_name_conflict kernel=%s: removing the leftover container", kernel_id)
                await self.ops.end_container(kernel_id)
                cid = await self.ops.create(kernel_id, body)
            await self.ops.start(cid)
        except DockerError as error:
            log.error("kernel_start_failed kernel=%s status=%s", kernel_id, error.status)
            raise ApiError(409, "kernel_not_ready", "the kernel container could not be started") from None
        now = self.clock()
        k = Kernel(kernel_id=kernel_id, project=req.project, language=req.language, image=req.image,
        image_digest=req.image_digest,
                   profile=req.profile, container_id=cid, token=token, created=now, last_activity=now)
        self.kernels[kernel_id] = k
        k.worker = asyncio.create_task(self._worker(k))
        k.ready_task = asyncio.create_task(self._probe_ready(k))
        # retrieved: awaited via shield
        k.ready_task.add_done_callback(lambda t: None if t.cancelled() else t.exception())
        log.info("kernel_started kernel=%s profile=%s", kernel_id, req.profile)
        return k

    async def _probe_ready(self, k: Kernel) -> None:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + AGENT_READY_S
        while not k.ended:
            try:
                await self._agent_request(k, "GET", "/status", None, 65536)
                break
            except (httpx.HTTPError, AgentHttpError):
                if loop.time() > deadline:
                    log.error("kernel_not_ready kernel=%s", k.kernel_id)
                    await self.end_kernel(k, "agent_not_ready")
                    raise ApiError(409, "kernel_not_ready", "the kernel agent did not answer") from None
                await asyncio.sleep(0.05)
        if k.ended:
            raise ApiError(409, "kernel_not_ready", "the kernel ended while starting")
        k.last_read = await self._stats(k)
        k.last_activity = self.clock()
        k.state = "ready"

    async def _await_ready(self, k: Kernel) -> None:
        if k.ready_task is not None:
            await asyncio.shield(k.ready_task)

    def _expire_entries(self) -> None:
        now = self.clock()
        for kid in [kid for kid, (_, at) in self.refused.items() if now - at > self.cfg.queue_poll_ttl_s]:
            del self.refused[kid]
        for entry in [e for e in (*self.fifo, *self.busy_entries) if now - e.last_poll > self.cfg.queue_poll_ttl_s]:
            log.info("queue_entry_dropped kernel=%s: not polled within the TTL", entry.kernel_id)
            self._drop_entry(entry)

    def _refuse(self, entry: QueueEntry, error: ApiError) -> None:
        entry.error = error
        self.refused[entry.kernel_id] = (error, self.clock())

    def _drop_entry(self, entry: QueueEntry) -> None:
        for queue in (self.fifo, self.busy_entries):
            if entry in queue:
                queue.remove(entry)

    async def drain_queue(self) -> None:
        """Admit what can be admitted: project_busy entries whose old kernel is idle join the FIFO; then the FIFO's head, in
        order."""
        async with self.admission_lock:
            self._expire_entries()
            for entry in list(self.busy_entries):
                if self._project_blocked(entry.req.project, entry.kernel_id):
                    continue
                for k in [k for k in self.kernels.values() if k.project == entry.req.project and k.kernel_id != entry.kernel_id]:
                    await self.end_kernel(k, "project_busy", drain=False)
                self.busy_entries.remove(entry)
                self.fifo.append(entry)
            while self.fifo:
                head = self.fifo[0]
                assert self.gate is not None
                if self.gate.unpatched or self.disk.low:
                    self._refuse(self.fifo.pop(0), ApiError(409, "host_unpatched" if self.gate.unpatched else "disk_low",
                                                            "the create can no longer be admitted"))
                    continue
                try:
                    admitted = await self._admit(head)
                except ApiError as error:                      # the head's own answer; never wedges the queue
                    self._refuse(self.fifo.pop(0), error)
                    continue
                except DockerError as error:
                    log.error("queue_head_failed kernel=%s status=%s", head.kernel_id, error.status)
                    self._refuse(self.fifo.pop(0), ApiError(409, "kernel_not_ready", "the Engine did not answer"))
                    continue
                if admitted is None:
                    break
                self.fifo.pop(0)

    async def get_kernel(self, kernel_id: str) -> c.KernelState:
        self._expire_entries()
        if kernel_id in self.refused:
            raise self.refused.pop(kernel_id)[0]
        entry = self._find_entry(kernel_id)
        if entry is not None:
            entry.last_poll = self.clock()
            await self.drain_queue()
            if entry.error is not None:
                self.refused.pop(kernel_id, None)
                raise entry.error
            if self._find_entry(kernel_id) is not None:
                return self._queued_state(entry)
        k = self.kernels.get(kernel_id)
        if k is None:
            raise ApiError(404, "not_found", "no such kernel")
        if k.state == "starting":
            await self._await_ready(k)
        k.pinned = False
        stats = await self._stats(k)
        return self._state(k, stats.mem if stats else None)

    async def delete_kernel(self, kernel_id: str) -> None:
        k = self.kernels.get(kernel_id)
        entry = self._find_entry(kernel_id)
        if k is None and entry is None:
            raise ApiError(404, "not_found", "no such kernel")
        if entry is not None:
            self._drop_entry(entry)
        if k is not None:
            await self.end_kernel(k, "delete")

    async def end_kernel(self, k: Kernel, why: str, *, drain: bool = True) -> None:
        """Every end of a kernel: kill, forced remove. Queued executes are removed unsent and answer 404; the one in flight is
        cancelled and answers ``lost`` (§3.4,
        Revision 7). Idempotent. ``drain=False`` when the caller holds the admission lock."""
        if k.ended:
            return
        k.ended, k.state = True, "lost" if why == "lost" else "stopped"
        if self.kernels.get(k.kernel_id) is k:
            del self.kernels[k.kernel_id]
        while k.queue:
            entry = k.queue.popleft()
            self.keys.pop(entry.key, None)
            entry.fut.set_exception(ApiError(404, "not_found", "the kernel ended before this cell ran"))
        if k.current is not None and k.current.task is not None and not k.current.task.done():
            k.current.task.cancel()
        k.wake.set()
        log.info("kernel_ended kernel=%s why=%s", k.kernel_id, why)
        try:
            await self.ops.end_container(k.container_id)
        except DockerError as error:
            log.error("kernel_end_failed kernel=%s status=%s", k.kernel_id, error.status)
            self._unended.add(k.container_id)
        if drain:
            await self.drain_queue()

    # --- executes (§3.4) --------------------------------------------------------------------------------------------------------

    @staticmethod
    def _key(kernel_id: str, session: str, cell_id: str) -> bytes:
        return hashlib.blake2b(f"{kernel_id}\0{session}\0{cell_id}".encode(), digest_size=16).digest()

    def _remember(self, key: bytes, rec: KeyRec) -> None:
        self.keys[key] = rec
        while len(self.keys) > EXECUTE_KEEP_KEYS:
            self.keys.popitem(last=False)

    def _store(self, kernel_id: str, session: str, key: bytes, response: c.ExecuteResponse) -> None:
        text = json.dumps(response.model_dump(mode="json"), separators=(",", ":"))
        slot = (kernel_id, session)
        if slot in self.bodies:
            self.stored_bytes -= len(self.bodies.pop(slot)[1])
        self.bodies[slot] = (key, text)
        self.stored_bytes += len(text)
        while self.stored_bytes > EXECUTE_KEEP_BYTES and self.bodies:
            self.stored_bytes -= len(self.bodies.popitem(last=False)[1][1])

    def _synthetic(self, req: c.ExecuteRequest, *, status: str, profile: str, image_digest: str, timeout_s: int,
                   kernel_seq: int | None = None, oom: str | bool = False) -> c.ExecuteResponse:
        """A response that no agent produced (``lost``, ``oom``): no output, every measurement null, each item ``not_run``."""
        return c.check_execute_response({
            "status": status, "outputs": [], "error": None, "execution_count": None, "session": req.session,
            "image_digest": image_digest,
            "setup_code": None, "collected": [{"path": i.path, "error": "not_run"} for i in req.collect], "duration_ms": 0,
            "agent_duration_ms": None, "queued_ms": 0, "timeout_s_used": timeout_s, "mem_peak": None, "mem_need_peak": None,
            "mem_need_start": None, "oom_killed": bool(oom), "oom_cause": oom or None, "cpu_s": None, "disk_write_bytes": None,
            "cpu_contended": False, "cpu_s_between": None, "disk_write_bytes_between": None, "prev_execute": None,
            "kernel_seq": kernel_seq, "profile": profile, "invalid": []})

    async def submit_execute(self, kernel_id: str, req: c.ExecuteRequest, connected: Callable[[], bool]) -> c.ExecuteResponse:
        try:
            expected = expected_setup_code(req.seed, list(req.inputs), f"/work/out/{self.boot_id}/{req.run_id}/{req.step_id}/"
                                           f"{req.attempt}/{req.cell_id}", req.show.model_dump())
        except ValueError:
            raise ApiError(422, "bad_request", "the request cannot make a setup cell") from None
        key = self._key(kernel_id, req.session, req.cell_id)
        rec = self.keys.get(key)
        if rec is not None:                                           # the key check comes first (Revision 6)
            log.info("execute_deduplicated session=%s cell=%s", req.session, req.cell_id)
            if rec.entry is not None and not rec.entry.fut.done():
                rec.entry.callers.append(connected)
                return await asyncio.shield(rec.entry.fut)
            stored = self.bodies.get((kernel_id, req.session))
            if stored is not None and stored[0] == key:
                return c.ExecuteResponse.model_validate_json(stored[1])
            return self._synthetic(req, status="lost", profile=rec.profile, image_digest=rec.image_digest,
            timeout_s=rec.timeout_s,
                               kernel_seq=rec.seq)
        k = self.kernels.get(kernel_id)
        if k is None:
            if self._find_entry(kernel_id) is not None:
                raise ApiError(409, "kernel_not_ready", "the kernel is still queued")
            raise ApiError(404, "not_found", "no such kernel")
        self._require_admitting()
        if k.state not in ("ready", "busy"):
            raise ApiError(409, "kernel_not_ready", "the kernel is not ready")
        k.pinned = False                                              # first use: no longer a not-yet-seen kernel (Revision 11)
        entry = ExecEntry(kernel_id=kernel_id, req=req, key=key, expected_setup=expected, enqueued=self.clock(),
                          fut=asyncio.get_running_loop().create_future(), callers=[connected])
        # retrieved: no "never retrieved" noise
        entry.fut.add_done_callback(lambda f: None if f.cancelled() else f.exception())
        self._remember(key, KeyRec(req.session, k.profile, k.image_digest, req.timeout_s, entry))
        k.queue.append(entry)
        k.wake.set()
        return await asyncio.shield(entry.fut)

    async def _worker(self, k: Kernel) -> None:
        while True:
            while not k.queue:
                if k.ended:
                    return
                k.wake.clear()
                await k.wake.wait()
            entry = k.queue.popleft()
            try:
                await self._run(k, entry)
            except Exception as error:  # noqa: BLE001 - an internal fault: the entry's caller gets it, the kernel is ended
                log.exception("execute_internal_error kernel=%s", k.kernel_id)
                if entry.task is None:
                    self.keys.pop(entry.key, None)                 # never sent: the key may be re-issued
                    if not entry.fut.done():
                        entry.fut.set_exception(error)
                # sent (M4a-D19): the key stays; the answer is a synthetic lost
                elif not entry.fut.done():
                    rec = self.keys.get(entry.key)
                    seq = rec.seq if rec is not None else 0
                    response = self._synthetic(entry.req, status="lost", profile=k.profile, image_digest=k.image_digest,
                                               timeout_s=entry.req.timeout_s, kernel_seq=seq)
                    if rec is not None:
                        rec.entry = None
                    self._store(k.kernel_id, entry.req.session, entry.key, response)
                    entry.fut.set_result(response)
                await self.end_kernel(k, "internal_error")
            if k.ended:
                return

    def _mark_contention(self, entry: ExecEntry, k: Kernel) -> None:
        self._inflight.add(entry)
        running = sum(c.PROFILES[e_k.profile].cpus or 0 for e_k in self.kernels.values() if e_k.current is not None)
        if running > int(self.info.get("NCPU", 0)):
            for e in self._inflight:
                e.contended = True

    async def _run(self, k: Kernel, entry: ExecEntry) -> None:
        req = entry.req
        if not any(caller() for caller in entry.callers):             # the dequeue check: nobody is waiting for this cell
            self.keys.pop(entry.key, None)
            entry.fut.set_exception(CallerGone())
            return
        try:
            self._require_admitting()                                  # a cell queued before a floor/gate trip is not sent
        except ApiError as refusal:
            self.keys.pop(entry.key, None)                             # never sent: the key may be re-issued
            entry.fut.set_exception(refusal)
            return
        started_at = self.clock()
        k.current, k.state = entry, "busy"
        queued_ms = int((started_at - entry.enqueued) * 1000)
        switched = k.session != req.session or req.session.endswith(":checks")
        if switched:                                                   # the agent shuts the old session down (M4a-D3)
            k.session, k.seq, k.session_out_dir = req.session, 0, None
        seq_before, prev = k.seq, k.prev_execute
        rec = self.keys.get(entry.key)
        if rec is not None:
            rec.seq = seq_before
        first = await self._stats(k)
        await self.refresh_events()
        oom_before = self._oom.get(k.container_id, 0)
        self._mark_contention(entry, k)
        if k.ended:                                                    # ended during the awaits above: the cell is never sent
            k.current = None
            self._inflight.discard(entry)
            self.keys.pop(entry.key, None)
            entry.fut.set_exception(ApiError(404, "not_found", "the kernel ended before this cell ran"))
            return
        t0 = self.clock()
        answer, failure = await self._call_agent(k, entry)
        t1 = self.clock()
        second = await self._stats(k)
        await self.refresh_events()
        oom_events = self._oom.get(k.container_id, 0) - oom_before
        self._inflight.discard(entry)
        data: dict[str, Any] | None = None
        if failure is None:
            data, failure = self._parse(answer)                        # type: ignore[arg-type]
            if failure is None and switched and not data["started"]:   # type: ignore[index]
                # §3.4: a switch always starts the session; else §3.7 breaks
                failure = "protocol"
        measure: dict[str, Any] = {
            "duration_ms": int((t1 - t0) * 1000), "queued_ms": queued_ms, "timeout_s_used": req.timeout_s,
            "cpu_s": (second.cpu_ns - first.cpu_ns) / 1e9 if first and second else None,
            "disk_write_bytes": max(0, second.disk - first.disk) if first and second else None,
            "cpu_contended": entry.contended,
            "cpu_s_between": (first.cpu_ns - k.last_read.cpu_ns) / 1e9 if first and k.last_read else None,
            "disk_write_bytes_between": max(0, first.disk - k.last_read.disk) if first and k.last_read else None,
            "prev_execute": prev.model_dump() if prev else None, "profile": k.profile, "invalid": []}
        if failure is not None:
            response = await self._failed(k, entry, failure, measure, seq_before, oom_events)
        else:
            assert data is not None
            response = await self._succeeded(k, entry, data, measure, seq_before, oom_events)
            k.seq = 1 if data["started"] else seq_before + 1
            k.prev_execute = c.PrevExecute(run_id=req.run_id, step_id=req.step_id, attempt=req.attempt)
            k.last_read, k.last_activity = second, t1
            k.current, k.state = None, "ready"
            k.interrupted_pass = None
        if rec is not None:
            rec.entry = None
        self._store(k.kernel_id, req.session, entry.key, response)
        entry.fut.set_result(response)

    @staticmethod
    def _parse(answer: bytes) -> tuple[dict[str, Any] | None, str | None]:
        """The agent's raw JSON object, or the failure name ``protocol`` when it is not one with a valid ``status`` and
        ``started``."""
        try:
            data = json.loads(answer)
        except ValueError:
            return None, "protocol"
        if not isinstance(data, dict) or data.get("status") not in ("ok", "error", "timeout", "interrupted") \
                or not isinstance(data.get("started"), bool):
            return None, "protocol"
        return data, None

    async def _call_agent(self, k: Kernel, entry: ExecEntry) -> tuple[bytes | None, str | None]:
        cfg, req = self.cfg, entry.req
        payload = {
            "session": req.session, "cell_id": req.cell_id, "code": req.code, "timeout_s": req.timeout_s, "seed": req.seed,
            "inputs": [[n, s] for n, s in req.inputs],
            "out_root": f"/work/out/{self.boot_id}/{req.run_id}/{req.step_id}/{req.attempt}",
            "mask_pii": req.mask_pii, "show": req.show.model_dump(), "run_id": req.run_id, "step_id": req.step_id,
            "attempt": req.attempt, "image_digest": k.image_digest, "session_idle_s": cfg.session_idle_s,
            "output_bytes": cfg.output_bytes, "image_bytes": cfg.image_bytes, "result_bytes": cfg.result_bytes,
            "timeout_grace_s": int(cfg.timeout_grace_s)}                    # Revision 9: int 1..3600 (checked at config)
        deadline = req.timeout_s + cfg.timeout_grace_s + cfg.agent_slack_s
        task = asyncio.create_task(self._agent_request(k, "POST", "/execute", payload,
        cfg.result_bytes + AGENT_ANSWER_SLACK_BYTES))
        entry.task = task
        done, _ = await asyncio.wait({task}, timeout=deadline)
        if not done:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            return None, "deadline"
        if task.cancelled():
            return None, "killed"
        error = task.exception()
        if error is None:
            return task.result(), None
        if isinstance(error, AnswerTooLarge):
            return None, "too_large"
        if isinstance(error, (httpx.HTTPError, AgentHttpError)):
            return None, "connection"
        raise error

    async def _agent_request(self, k: Kernel, method: str, path: str, payload: Any, limit: int) -> bytes:
        """One call to the kernel's agent; the answer is streamed and never buffered past ``limit`` (§3.4, bounded answer)."""
        if path == "/execute":
            return await self._agent_call(k, method, path, payload, limit)
        try:
            return await asyncio.wait_for(self._agent_call(k, method, path, payload, limit), AGENT_CALL_S)
        except TimeoutError:
            raise AgentHttpError("timeout") from None                  # a wedged agent never holds a pass or a create

    async def _agent_call(self, k: Kernel, method: str, path: str, payload: Any, limit: int) -> bytes:
        url = f"http://{k.kernel_id}:{AGENT_PORT}{path}"
        headers = {"Authorization": f"Bearer {k.token}", "Accept-Encoding": "identity"}      # a decoder has no output bound
        async with self.agent.stream(method, url, json=payload, headers=headers) as response:
            if response.status_code != 200:
                raise AgentHttpError(str(response.status_code))
            if response.headers.get("content-encoding", "identity").lower() != "identity":
                raise AgentHttpError("content-encoding")
            buf = bytearray()
            async for chunk in response.aiter_bytes():                # identity only, so httpx installs no decoder
                buf += chunk
                if len(buf) > limit:
                    raise AnswerTooLarge
            return bytes(buf)

    async def _failed(self, k: Kernel, entry: ExecEntry, failure: str, measure: dict[str, Any], seq_before: int,
                      oom_events: int) -> c.ExecuteResponse:
        """The cell did not get an answer: stop the container (unless it already ended) and answer ``lost`` or ``oom``."""
        req = entry.req
        oom = oom_events > 0
        if not oom and failure in ("connection", "killed"):
            try:
                oom = bool((await self.ops.inspect(k.container_id)).get("State", {}).get("OOMKilled"))
            except DockerError:
                oom = False
        log.error("execute_failed kernel=%s session=%s cell=%s why=%s oom=%s", k.kernel_id, req.session, req.cell_id, failure,
        oom)
        if failure != "killed":
            await self.end_kernel(k, failure)
        k.current = None
        return c.check_execute_response({
            **measure, "status": "oom" if oom else "lost", "outputs": [], "error": None, "execution_count": None,
            "session": req.session, "image_digest": k.image_digest, "setup_code": None,
            "collected": [{"path": i.path, "error": "not_run"} for i in req.collect], "agent_duration_ms": None, "mem_peak": None,
            "mem_need_peak": None, "mem_need_start": None, "oom_killed": oom, "oom_cause": "unknown" if oom else None,
            "kernel_seq": seq_before})

    async def _succeeded(self, k: Kernel, entry: ExecEntry, data: dict[str, Any], measure: dict[str, Any], seq_before: int,
                         oom_events: int) -> c.ExecuteResponse:
        req = entry.req
        started = data["started"]
        candidate: dict[str, Any] = {
            **measure, "session": req.session, "image_digest": k.image_digest, "collected": [], "oom_killed": False,
            "oom_cause": None,
            "status": data["status"], "outputs": data.get("outputs"), "error": data.get("error"),
            "execution_count": data.get("execution_count"), "agent_duration_ms": data.get("agent_duration_ms"),
            "mem_peak": data.get("mem_peak"), "mem_need_peak": data.get("mem_need_peak"),
            "mem_need_start": data.get("mem_need_start"),
            "setup_code": data.get("setup_code") if started else None, "kernel_seq": 0 if started else seq_before}
        try:
            # Revision 8: the source checks run on the agent's raw answer before AgentResult validates it, so a surrogate, a NaN
            # bundle or a negative measurement is replaced and listed in `invalid`. check_execute_response is that source check;
            # AgentResult then validates the cleaned fields together with `started` and `setup_code` as the agent sent them.
            checked = c.check_execute_response(candidate)
            agent = c.AgentResult.model_validate({
                "status": data["status"], "outputs": checked.outputs, "error": checked.error,
                "execution_count": checked.execution_count,
                "started": started, "setup_code": data.get("setup_code")})
        except (c.SandboxProtocolError, ValidationError):
            return await self._failed(k, entry, "protocol", measure, seq_before, oom_events)
        if started and agent.setup_code != entry.expected_setup:
            log.error("setup_code_mismatch kernel=%s session=%s", k.kernel_id, req.session)
            return await self._failed(k, entry, "setup_code_mismatch", measure, seq_before, oom_events)
        bad_readings: list[dict[str, str]] = []
        before = self._memory_events(data, "memory_events_before", bad_readings)
        after = self._memory_events(data, "memory_events_after", bad_readings)
        rose = {name: before is not None and after is not None and after.get(name, 0) - before.get(name, 0) > 0
                for name in ("oom", "oom_kill")}
        oom_killed = oom_events > 0 or rose["oom_kill"]
        oom_cause = None if not oom_killed else (
            "limit" if rose["oom_kill"] and rose["oom"] else "vm" if rose["oom_kill"] else "unknown")
        final = checked.model_dump(mode="json")
        final["invalid"] = [*final["invalid"], *bad_readings]
        if agent.status == "interrupted" and entry.interrupt_reason:
            final["error"] = {"ename": entry.interrupt_reason, "evalue": "the cell was interrupted by sandboxd's disk watcher",
                              "traceback_tail": []}
        if started:
            k.session_out_dir = ("out", self.boot_id, req.run_id, req.step_id, str(req.attempt), req.cell_id)
        collected: list[Any] = []
        if req.collect:
            if agent.status == "ok" and k.session_out_dir is not None:
                collected = [i.model_dump(mode="json") for i in await collect_all(
                    self.os, str(self.cfg.projects_dir / k.project / "work"), k.session_out_dir, req.collect,
                    self.cas or LocalCas(self.cfg.cas_dir), self.collect_lock, self.cfg.collect_max_bytes)]
            else:
                collected = [{"path": i.path, "error": "not_run"} for i in req.collect]
        final.update(status="oom" if oom_killed and agent.status != "ok" else agent.status, oom_killed=oom_killed,
        oom_cause=oom_cause,
                     collected=collected)
        return c.check_execute_response(final)

    @staticmethod
    def _memory_events(data: dict[str, Any], name: str, invalid: list[dict[str, str]]) -> dict[str, int] | None:
        """ADR-0008 §1.3 b: a ``dict[str, NonNegInt]`` or None; a malformed reading is listed in ``invalid`` and counts as no
        reading."""
        raw = data.get(name)
        if raw is None:
            return None
        if isinstance(raw, dict) and all(isinstance(v, int) and not isinstance(v,
        bool) and 0 <= v <= c.MAX_SAFE_INT for v in raw.values()):
            return raw
        invalid.append({"field": name, "value": ascii(raw)[:64]})
        return None

    async def interrupt_current(self, k: Kernel, reason: str) -> None:
        entry = k.current
        if entry is None:
            return
        entry.interrupt_reason = reason
        try:
            await self._agent_request(k, "POST", "/interrupt", {"session": entry.req.session}, 65536)
        except (httpx.HTTPError, AgentHttpError, AnswerTooLarge) as error:
            log.warning("interrupt_failed kernel=%s why=%s: %s", k.kernel_id, reason, type(error).__name__)

    async def interrupt(self, kernel_id: str, session: str) -> bool:
        k = self.kernels.get(kernel_id)
        if k is None:
            raise ApiError(404, "not_found", "no such kernel")
        try:
            data = json.loads(await self._agent_request(k, "POST", "/interrupt", {"session": session}, 65536))
        except (httpx.HTTPError, AgentHttpError, AnswerTooLarge, ValueError):
            raise ApiError(409, "kernel_not_ready", "the kernel agent did not answer") from None
        return bool(isinstance(data, dict) and data.get("interrupted") is True)

    # --- stage, disk, reaper, health --------------------------------------------------------------------------------------------

    async def stage(self, project: str, hashes: list[str]) -> list[dict[str, Any]]:
        try:
            return await stage_inputs(LocalCas(self.cfg.cas_dir), self.cfg.projects_dir, project, hashes)
        except StageError as error:
            raise ApiError(404 if error.code == "not_found" else 422, error.code, error.message) from None

    async def disk_pass(self) -> None:
        await disk_pass(self)

    async def reap_pass(self) -> None:
        await reap_pass(self)

    async def health(self) -> c.Health:
        assert self.gate is not None
        now = self.clock()
        docker, live = True, []
        try:
            self.info = await self.ops.info()
            live = await self._live()
        except DockerError:
            docker = False
        room = await self._room(live)
        snap = self.gate.snapshot
        wsl = snap.wslconfig if snap else None
        mismatch = False
        if snap is not None and self.gate.state(now) == "fresh":
            cap, total = vm_cap(snap), int(self.info.get("MemTotal", 0))
            mismatch = (wsl is not None and wsl.memory is not None and cap is None) or (
                cap is not None and (total > cap or total < cap - 2**30))
        kernel_live = [x for x in live if x.kernel]
        return c.Health(
            docker=docker, kernels=len(kernel_live) if docker else len(self.kernels), mem_budget_gb=self._budget() / 2**30,
            mem_reserved_gb=sum(x.limit for x in kernel_live) / 2**30, host=snap, host_state=self.gate.state(now),
            host_age_s=self.gate.age_s(now), vm_mem_total_bytes=int(self.info.get("MemTotal", 0)), vm_cpus=max(1,
            int(self.info.get("NCPU", 1))),
            vm_cap_mismatch=mismatch, unlimited_containers=room.unlimited, room_bytes=room.room, room_max_bytes=room.room_max,
            room_reason=room.reason, vm_disk_free_bytes=self.disk.free_bytes,
            security_options=tuple(self.info.get("SecurityOptions") or ()),
            platform=self.platform, wsl_verified=self.cfg.wsl_verified or "", wsl_snapshot=snap.wsl_version if snap else None,
            vm_kernel=str(self.info.get("KernelVersion", "")), wsl_kernel_snapshot=snap.wsl_kernel_version if snap else None,
            host_unpatched=self.gate.unpatched, stack=self.cfg.stack or "", work_quota_bytes=self.cfg.work_quota_bytes,
            work_quota_files=self.cfg.work_quota_files, work_used_bytes=dict(self.disk.used_bytes),
            work_used_files=dict(self.disk.used_files),
            inodes_free_pct=self.disk.inodes_free_pct, disk_low=self.disk.low,
            egress="available" if self.egress else "unavailable")

    # --- background loops and shutdown ------------------------------------------------------------------------------------------

    def start_background(self) -> None:
        cfg = self.cfg
        for name, interval, fn in (("host", cfg.host_snapshot_read_s, self.refresh_host), ("disk", cfg.disk_check_s,
        self.disk_pass),
                                   ("reaper", cfg.reap_every_s, self.reap_pass), ("events", 2.0, self.refresh_events),
                                   ("queue", 1.0, self.drain_queue)):
            self._tasks.append(asyncio.create_task(self._loop(name, interval, fn)))

    @staticmethod
    async def _loop(name: str, interval: float, fn: Callable[[], Awaitable[None]]) -> None:
        while True:
            try:
                await fn()
            except Exception:  # noqa: BLE001 - a loop must outlive one failed pass; the failure is logged at error
                log.exception("background_pass_failed loop=%s", name)
            await asyncio.sleep(interval)

    async def aclose(self) -> None:
        tasks = [*self._tasks, *[t for k in self.kernels.values() for t in (k.worker, k.ready_task) if t is not None]]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        egress, self._egress_owned = self._egress_owned, None          # once, even if aclose is called twice
        try:
            if egress is not None:
                await egress.aclose()                                  # first: a backend shares self.ops to revoke
        finally:
            await self.agent.aclose()
            await self.ops.aclose()

    # --- HTTP -------------------------------------------------------------------------------------------------------------------

    def make_app(self) -> web.Application:
        token = f"Bearer {self.cfg.token}".encode()

        @web.middleware
        async def guard(request: web.Request, handler: Callable[[web.Request],
        Awaitable[web.StreamResponse]]) -> web.StreamResponse:
            if not hmac.compare_digest(request.headers.get("Authorization", "").encode(), token):
                return web.Response(status=401)
            try:
                return await handler(request)
            except ApiError as error:
                return _error(error)
            except (ValidationError, ValueError) as error:
                fields = sorted({".".join(str(p) for p in e["loc"]) for e in error.errors()}) if isinstance(error,
                ValidationError) else []
                return _error(ApiError(422, "bad_request",
                "the request failed validation" + (f": {', '.join(fields)}"[:200] if fields else "")))
            except CallerGone:
                return web.Response(status=499)
            except DockerError as error:                              # §3.1: an edge error is {code, message}; no Engine text
                log.error("engine_error path=%s status=%s", request.path, error.status)
                return _error(ApiError(409, "kernel_not_ready", "the Engine did not answer"))

        app = web.Application(middlewares=[guard], client_max_size=4 * 2**20)
        r = app.router
        r.add_post("/v1/kernels", self._h_create)
        r.add_get("/v1/kernels/{kernel_id}", self._h_get)
        r.add_delete("/v1/kernels/{kernel_id}", self._h_delete)
        r.add_post("/v1/kernels/{kernel_id}/execute", self._h_execute)
        r.add_post("/v1/kernels/{kernel_id}/interrupt", self._h_interrupt)
        r.add_post("/v1/projects/{project}/stage", self._h_stage)
        r.add_post("/v1/egress/{project}", self._h_egress_grant)
        r.add_delete("/v1/egress/{grant_id}", self._h_egress_revoke)
        r.add_post("/v1/images/build", self._h_images_build)
        r.add_get("/v1/health", self._h_health)
        return app

    async def _h_create(self, request: web.Request) -> web.Response:
        status, state = await self.create_kernel(c.KernelCreate.model_validate_json(await request.read()))
        return web.json_response(state.model_dump(mode="json"), status=status)

    async def _h_get(self, request: web.Request) -> web.Response:
        return web.json_response((await self.get_kernel(request.match_info["kernel_id"])).model_dump(mode="json"))

    async def _h_delete(self, request: web.Request) -> web.Response:
        await self.delete_kernel(request.match_info["kernel_id"])
        return web.Response(status=204)

    async def _h_execute(self, request: web.Request) -> web.Response:
        req = c.ExecuteRequest.model_validate_json(await request.read())

        def connected() -> bool:
            return request.transport is not None and not request.transport.is_closing()

        response = await self.submit_execute(request.match_info["kernel_id"], req, connected)
        return web.json_response(response.model_dump(mode="json"))

    async def _h_interrupt(self, request: web.Request) -> web.Response:
        body = await request.json()
        session = body.get("session") if isinstance(body, dict) else None
        if not isinstance(session, str) or not re.fullmatch(
                r"^run_[0-9A-HJKMNP-TV-Z]{26}:[a-z][a-z0-9_.]*:[1-9][0-9]*(?::checks)?$",  # M5b §13.1, Revision 6
                session):
            raise ApiError(422, "bad_request", "session is required")
        return web.json_response({"interrupted": await self.interrupt(request.match_info["kernel_id"], session)})

    async def _h_stage(self, request: web.Request) -> web.Response:
        project = request.match_info["project"]
        if not _PROJECT.fullmatch(project):
            raise ApiError(422, "bad_request", "not a project id")
        body = StageRequest.model_validate_json(await request.read())
        return web.json_response({"staged": await self.stage(project, list(body.inputs))})

    async def _h_egress_grant(self, request: web.Request) -> web.Response:
        project = request.match_info["project"]
        if not _PROJECT.fullmatch(project):
            raise ApiError(422, "bad_request", "not a project id")
        body = c.EgressGrantRequest.model_validate_json(await request.read())
        if body.data_policy == "local_only":
            raise ApiError(409, "egress_local_only", "nothing leaves the PC under local_only (M4a-D12)")
        if body.ttl_s > self.cfg.egress_max_ttl_s:
            raise ApiError(422, "bad_request", "ttl_s is above DSA_EGRESS_MAX_TTL_S")
        if self.egress is None:
            raise ApiError(409, "egress_unavailable", "no egress service is configured")
        return web.json_response((await self.egress.grant(project, body)).model_dump(mode="json"))

    async def _h_egress_revoke(self, request: web.Request) -> web.Response:
        if self.egress is None:
            raise ApiError(404, "not_found", "no such grant")
        return web.json_response(await self.egress.revoke(request.match_info["grant_id"]))

    async def _h_images_build(self, request: web.Request) -> web.Response:
        raise ApiError(501, "not_implemented", "agent-requested image builds arrive with M9 (M4a-D6)")

    async def _h_health(self, request: web.Request) -> web.Response:
        return web.json_response((await self.health()).model_dump(mode="json"))


def _error(error: ApiError) -> web.Response:
    return web.json_response(c.SandboxError(code=error.code, message=error.message, detail=error.detail).model_dump(mode="json"),     # type: ignore[arg-type]
                             status=error.status)


# --- process --------------------------------------------------------------------------------------------------------------------


async def serve(cfg: SandboxdConfig) -> None:
    """Start, bind to the ``dsa_core`` address only (M4a-D16), run until SIGTERM or SIGINT."""
    sd = Sandboxd(cfg, ops=DockerOps(socket=cfg.docker_socket))
    try:
        await sd.startup()
        host = bind_address(sd.self_inspect, cfg.stack or "")
        # aiohttp does not cancel a handler on disconnect
        runner = web.AppRunner(sd.make_app(), handler_cancellation=False)
        await runner.setup()
        await web.TCPSite(runner, host=host, port=cfg.port).start()
        sd.start_background()
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, stop.set)
        log.info("sandboxd_listening port=%s", cfg.port)
        await stop.wait()
        await runner.cleanup()
    finally:
        await sd.aclose()


def run() -> int:
    """``dsa serve sandboxd``: exit 0 after a clean stop, 2 on a refusal (``SandboxdStartupError``)."""
    import os
    import sys
    try:
        asyncio.run(serve(SandboxdConfig.from_env(dict(os.environ))))
    except SandboxdStartupError as error:
        print(f"dsa serve sandboxd: {error}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 0
    return 0
