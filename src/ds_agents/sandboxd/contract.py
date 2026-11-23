"""The frozen models of sandboxd (docs/contracts/M4a.md §7; ADR-0008 §1.3 a, b, c, e, f; M4a §3.3, §3.6, §5; W0a).

Contract:
- Every model is a ``Frozen`` pydantic model (``extra="forbid"``) with a JSON Schema under ``contracts/schemas/``
  (``sandbox_*.v1.json``, ``host_snapshot.v1.json``, ``images.v1.json``; ADR-0007) that a test regenerates and compares
  byte for byte. sandboxd, its tests and M4b's sandbox tool import this module; the kernel agent does not (M4a-D9).
- ``PROFILES`` is ADR-0008 §1.3 a, verbatim (golden ``contracts/golden/profiles.v1.json``). ``gpu`` is reserved: M9-3 sizes
  it, so its ``cpus`` and ``mem_bytes`` are ``None`` here and nothing can mistake it for a limit of 0.
- ``check_execute_response`` is ADR-0008 §1.3 b's "checks at the source", applied by sandboxd to every answer and again by
  M4b's thunk (idempotent): it replaces what the journal's canonicalisation would refuse, lists each replacement in
  ``invalid``, then validates the response against ``ExecuteResponse``. A response that fails raises
  ``SandboxProtocolError``.
- The client errors are ``OSError`` s, so the runtime's ``_TOOL_ERRORS`` catch them. Each one's ``str()`` is exactly
  ``sandbox_error <code>`` and never holds server text, a URL or a body (M4a §6.3, client failures).
"""
from __future__ import annotations

import math
import re
from collections.abc import Mapping
from types import MappingProxyType
from typing import Annotated, Any, Literal

from pydantic import Field, ValidationError, field_validator, model_validator

from ds_agents.plan.canonical import MAX_SAFE_INT, CanonicalizationError, jcs
from ds_agents.plan.ir import (
    DataPolicy,
    Frozen,
    GateIdStr,
    ImageDigestStr,
    Json,
    NameStr,
    NonNegFloat,
    NonNegInt,
    PosInt,
    ProjectIdStr,
    RunIdStr,
    Sha256Str,
    StepIdStr,
)

__all__ = [
    "AgentResult", "CollectItem", "CollectedItem", "EgressGrant", "EgressGrantRequest", "EgressLogLine", "ExecuteRequest",
    "ExecuteResponse", "Health", "HostSnapshot", "ImageAllowed", "ImageCurrent", "ImageEntry", "ImagePinFile", "InvalidEntry",
    "KernelCreate", "KernelState", "Language", "PROFILES", "PrevExecute", "Profile", "ProfileSpec", "SandboxClientError",
    "SandboxError", "SandboxProtocolError", "SandboxRefused", "SandboxUnavailable", "ShowLimits", "check_execute_response"]

Profile = Literal["small", "medium", "large", "gpu"]
Language = Literal["py"]                         # "r" arrives with ds-r (M9); anything else is 422

SafeInt = Annotated[int, Field(ge=0, le=MAX_SAFE_INT)]                     # a measurement the journal can canonicalise
SafeFloat = Annotated[float, Field(ge=0, lt=1e10, allow_inf_nan=False)]    # and the columns' numeric(16, 6)
# An image name: "ds-py", "ds-py-ml", "ds-r". The contract types `image` as NameStr and gives "ds-py", which NameStr (no hyphen)
# refuses; this is the narrowest pattern that accepts every name the contract uses.
ImageNameStr = Annotated[str, Field(pattern=r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$")]


# --- profiles (ADR-0008 §1.3 a) ---------------------------------------------------------------------------------------------


class ProfileSpec(Frozen):
    cpus: PosInt | None                          # None: reserved (gpu), sized by M9-3
    mem_bytes: PosInt | None
    gpus: NonNegInt


_GIB = 2**30
PROFILES: Mapping[Profile, ProfileSpec] = MappingProxyType({
    "small": ProfileSpec(cpus=2, mem_bytes=4 * _GIB, gpus=0),
    "medium": ProfileSpec(cpus=4, mem_bytes=8 * _GIB, gpus=0),
    "large": ProfileSpec(cpus=6, mem_bytes=16 * _GIB, gpus=0),
    "gpu": ProfileSpec(cpus=None, mem_bytes=None, gpus=1),
})


# --- the kernel API (M4a §3.3) ----------------------------------------------------------------------------------------------


class KernelCreate(Frozen):
    project: ProjectIdStr
    language: Language
    image: ImageNameStr                          # "ds-py"
    image_digest: ImageDigestStr                 # must be in the pin file's `allowed` for `image` (M4a-D5)
    profile: Profile = "small"


class KernelState(Frozen):
    kernel_id: str                               # "<stack>-k-<project>-<language>-<image id hex[:12]>"; the container name
    state: Literal["queued", "starting", "ready", "busy", "stopped", "lost"]
    queue_reason: Literal["sandbox_budget", "host_commit", "host_unknown", "gpu", "project_busy"] | None = None   # M4a-D3
    profile: Profile
    image_digest: ImageDigestStr
    mem_used: NonNegInt | None = None            # bytes (ADR-0008 row 13)
    mem_limit: NonNegInt | None = None           # bytes
    idle_s: NonNegFloat | None = None
    sessions: Annotated[int, Field(ge=0, le=1)] = 0


class SandboxError(Frozen):                      # every non-2xx body
    code: Literal["profile_exceeds_budget", "profile_unavailable", "image_not_allowed", "kernel_not_ready", "disk_low",
                  "network_not_isolated", "host_unpatched", "egress_unavailable", "egress_local_only", "not_implemented",
                  "not_found", "bad_request"]
    message: Annotated[str, Field(max_length=300)]
    detail: dict[str, Json] = {}                 # profile_exceeds_budget: {profile, mem_bytes, budget_bytes}


class ShowLimits(Frozen):                        # M4b fills it with show_limits() (M4a §6.1)
    small_cell_n: NonNegInt
    cell_chars: PosInt
    max_rows: PosInt
    max_n: NonNegInt | None                      # the step's unit bound (M4a Revision 17); null only when small_cell_n is 0

    @model_validator(mode="after")
    def _bounded_when_small_cells_count(self) -> ShowLimits:
        if self.max_n is None and self.small_cell_n > 0:
            raise ValueError("max_n is null only when small_cell_n is 0")
        return self


class CollectItem(Frozen):
    path: Annotated[str, Field(min_length=1, max_length=255)]   # relative to the session's out_dir; M4a §3.7's checks
    max_bytes: PosInt


class CollectedItem(Frozen):                     # one per CollectItem, in order
    path: str
    sha256: Sha256Str | None = None              # set exactly when error is None
    size_bytes: NonNegInt | None = None          # set exactly when sha256 is
    error: Literal["not_found", "not_regular", "too_large", "outside_work", "unreadable", "not_run"] | None = None
                                                 # M4a §3.7's fixed errno mapping (Revision 7)

    @model_validator(mode="after")
    def _hash_xor_error(self) -> CollectedItem:
        if (self.sha256 is None) != (self.error is not None) or (self.sha256 is None) != (self.size_bytes is None):
            raise ValueError("sha256 and size_bytes are set exactly when error is None")
        return self


class ExecuteRequest(Frozen):
    session: Annotated[str, Field(
        pattern=r"^run_[0-9A-HJKMNP-TV-Z]{26}:[a-z][a-z0-9_.]*:[1-9][0-9]*(?::checks)?$")]  # M5b §13.1, Revision 6
    cell_id: Annotated[str, Field(pattern=r"^[a-z0-9_-]{1,64}$")]   # M4b: the call's call_key (64 hex), M4a-D19
    code: Annotated[str, Field(min_length=1, max_length=100_000)]
    timeout_s: Annotated[int, Field(ge=1, le=86_400)]       # M4b sends the clamped t (ADR-0008 §1.4)
    seed: Annotated[int, Field(ge=0, le=2**32 - 1)]
    inputs: tuple[tuple[NameStr, Sha256Str], ...] = ()     # staged before (M4a §3.7)
    mask_pii: bool
    show: ShowLimits
    run_id: RunIdStr
    step_id: StepIdStr
    attempt: PosInt
    collect: Annotated[tuple[CollectItem, ...], Field(max_length=16)] = ()   # read inside the execute (M4a §3.7)

    @field_validator("inputs")
    @classmethod
    def _unique_names(cls, inputs: tuple[tuple[str, str], ...]) -> tuple[tuple[str, str], ...]:
        if len({name for name, _ in inputs}) != len(inputs):
            raise ValueError("input names must be unique")      # setup_code cannot embed two inputs of one name
        return inputs


class AgentResult(Frozen):
    """What the agent answers; sandboxd checks it, then builds ``ExecuteResponse``. The optional fields are the agent's
    ADR-0008 §1.3 b measurements (names as in the ADR; the two ``memory.events`` readings are named here, additively)."""

    status: Literal["ok", "error", "timeout", "interrupted"]
    outputs: tuple[dict[str, Json], ...]
    error: dict[str, Json] | None = None
    execution_count: NonNegInt | None
    started: bool                                # the agent started the session process for this execute
    setup_code: str | None = None                # set exactly when started; sandboxd compares it with its own (M4a §3.4)
    mem_peak: NonNegInt | None = None
    mem_need_peak: NonNegInt | None = None
    mem_need_start: NonNegInt | None = None
    agent_duration_ms: NonNegInt | None = None
    memory_events_before: dict[str, NonNegInt] | None = None     # cgroup memory.events, before the cell
    memory_events_after: dict[str, NonNegInt] | None = None      # and after it

    @model_validator(mode="after")
    def _setup_code_iff_started(self) -> AgentResult:
        if (self.setup_code is not None) != self.started:
            raise ValueError("setup_code is set exactly when started")
        return self


class InvalidEntry(Frozen):                      # ADR-0008 §1.3 b: a value that a check replaced
    field: Annotated[str, Field(max_length=200)]
    value: Annotated[str, Field(pattern=r"^[ -~]{0,64}$")]       # the raw value as ASCII text cut to 64 characters


class PrevExecute(Frozen):                       # the attempt that sent the kernel's previous execute
    run_id: RunIdStr
    step_id: StepIdStr
    attempt: PosInt


class ExecuteResponse(Frozen):
    """ADR-0008 §1.3 b, every field, plus ``session``, ``image_digest``, ``setup_code`` and ``collected``."""

    status: Literal["ok", "error", "timeout", "oom", "interrupted", "lost"]
    outputs: tuple[dict[str, Json], ...]         # nbformat v4 output dicts, checked and masked
    error: dict[str, Json] | None = None         # {ename, evalue, traceback_tail} (masked) when status is error or interrupted
    execution_count: Annotated[int, Field(ge=0, le=MAX_SAFE_INT)] | None
    session: str
    image_digest: ImageDigestStr
    setup_code: str | None = None                # the setup cell's source, exactly when kernel_seq == 0 (M4a §4.2)
    collected: tuple[CollectedItem, ...] = ()    # one per ExecuteRequest.collect item, in order (M4a §3.7)
    duration_ms: SafeInt
    agent_duration_ms: SafeInt | None
    queued_ms: SafeInt
    timeout_s_used: SafeInt
    mem_peak: SafeInt | None
    mem_need_peak: SafeInt | None
    mem_need_start: SafeInt | None
    oom_killed: bool
    oom_cause: Literal["limit", "vm", "unknown"] | None
    cpu_s: SafeFloat | None
    disk_write_bytes: SafeInt | None
    cpu_contended: bool
    cpu_s_between: SafeFloat | None
    disk_write_bytes_between: SafeInt | None
    prev_execute: PrevExecute | None
    kernel_seq: SafeInt | None
    profile: Profile
    invalid: tuple[InvalidEntry, ...] = ()

    @model_validator(mode="after")
    def _checks_of_the_table(self) -> ExecuteResponse:
        # ADR-0008 §1.3 c's CHECK: oom_cause is null exactly when oom_killed is false
        if (self.oom_cause is None) == self.oom_killed:
            raise ValueError("oom_cause is null exactly when oom_killed is false")
        # M4a §4.2: the setup cell's source rides only on a fresh namespace
        if self.setup_code is not None and self.kernel_seq != 0:
            raise ValueError("setup_code is set only when kernel_seq is 0")
        return self


# --- egress (M4a §3.6; M4-4 may add fields with defaults) --------------------------------------------------------------------

_HOST = re.compile(r"^[a-z0-9.-]{1,253}$")


class EgressGrantRequest(Frozen):
    allow_hosts: Annotated[tuple[str, ...], Field(min_length=1)]
    ttl_s: PosInt                                # at most DSA_EGRESS_MAX_TTL_S, which sandboxd enforces (M4a §9)
    gate_id: GateIdStr
    run_id: RunIdStr
    step_id: StepIdStr
    attempt: PosInt
    data_policy: DataPolicy

    @field_validator("allow_hosts")
    @classmethod
    def _dns_names(cls, hosts: tuple[str, ...]) -> tuple[str, ...]:
        for host in hosts:
            labels = host.split(".")
            if not _HOST.fullmatch(host) or len(labels) < 2 or any(not label for label in labels):
                raise ValueError(f"{host!r} is not a DNS name with at least one dot (no wildcard)")
            # inet_aton reads decimal, octal and 0x-hex parts, so a host of only such labels is an address
            if all(re.fullmatch(r"[0-9]+|0x[0-9a-f]*", label) for label in labels):
                raise ValueError(f"{host!r} is an IP literal")
        return hosts


class EgressGrant(Frozen):
    grant_id: str
    expires_in_s: PosInt                         # sandboxd's monotonic clock; no wall-clock comparison across hosts


class EgressLogLine(Frozen):                     # one line per request, from Squid's access log (M4a §3.6)
    ts: NonNegFloat                              # Unix seconds, as Squid logs them
    host: str
    method: str
    status: NonNegInt
    bytes: NonNegInt


# --- the host snapshot (ADR-0008 §1.3 f and A4) -----------------------------------------------------------------------------


class WslConfig(Frozen):                         # the raw [wsl2] values; a key is None when absent
    memory: str | None
    swap: str | None
    processors: str | None


class DiskInfo(Frozen):
    name: str                                    # "A:"
    total_bytes: NonNegInt | None
    free_bytes: NonNegInt | None


class GpuInfo(Frozen):
    index: NonNegInt
    name: str
    vram_total_bytes: NonNegInt
    vram_used_bytes: NonNegInt
    compute_cap: str                             # "6.1"
    driver: str


class HostSnapshot(Frozen):
    """ADR-0008 §1.3 f verbatim, plus the two additive fields of its 2026-11-09 amendment (A4). A field is null when its
    source is named in ``errors``."""

    schema_v: Literal[1]
    taken_at: str                                # ISO-8601 UTC, host clock; for display and change detection only
    writer_sha256: Sha256Str
    cpu_model: str | None
    logical_processors: NonNegInt | None
    ram_total_bytes: NonNegInt | None
    ram_available_bytes: NonNegInt | None
    commit_limit_bytes: NonNegInt | None
    commit_used_bytes: NonNegInt | None
    kernel_paged_bytes: NonNegInt | None
    handles: NonNegInt | None
    vm_private_bytes: NonNegInt | None
    wslconfig: WslConfig | None
    disks: tuple[DiskInfo, ...]
    gpus: tuple[GpuInfo, ...] | None
    errors: tuple[str, ...]
    wsl_version: str | None = None               # `wsl --version`'s "WSL version" line; null with "wsl" in errors (M4a-D14 b)
    wsl_kernel_version: str | None = None        # the same command's "Kernel version" line, verbatim (e.g. "6.18.54.1-1")


# --- health (M4a §7; ADR-0008 §1.3 e) ---------------------------------------------------------------------------------------


class Health(Frozen):
    """The TRD's ``{docker, kernels, mem_budget_gb, mem_reserved_gb}`` plus ADR-0008 §1.3 e's fields plus M4a §7's.

    The TRD names the first four without types; read here as: ``docker`` the engine answers, ``kernels`` the number of live
    kernels, and the two budgets in GiB (B and K of ADR-0008 §1.3 d)."""

    docker: bool
    kernels: NonNegInt
    mem_budget_gb: NonNegFloat
    mem_reserved_gb: NonNegFloat
    host: HostSnapshot | None
    host_state: Literal["fresh", "stale", "absent", "off"]
    host_age_s: NonNegInt | None
    vm_mem_total_bytes: NonNegInt
    vm_cpus: PosInt
    vm_cap_mismatch: bool
    unlimited_containers: tuple[str, ...]
    room_bytes: int                              # min(room_budget, room_host); negative when the budget is overcommitted
    room_max_bytes: int
    room_reason: Literal["sandbox_budget", "host_commit", "host_unknown"]
    vm_disk_free_bytes: NonNegInt | None
    security_options: tuple[str, ...]            # /info SecurityOptions, verbatim
    platform: str                                # /version Platform.Name, as checked at startup (M4a-D14)
    wsl_verified: str                            # DSA_WSL_VERIFIED, as checked at startup
    wsl_snapshot: str | None                     # the last snapshot reading's wsl_version (M4a-D14 b)
    vm_kernel: str                               # /info KernelVersion, as read at startup (M4a-D14 b)
    wsl_kernel_snapshot: str | None              # the last snapshot reading's wsl_kernel_version (M4a-D14 b)
    host_unpatched: bool                         # M4a §3.4's host corroboration rule is failing
    stack: str                                   # DSA_STACK
    work_quota_bytes: PosInt                     # DSA_SANDBOX_WORK_QUOTA_BYTES
    work_quota_files: PosInt                     # DSA_SANDBOX_WORK_QUOTA_FILES
    work_used_bytes: dict[str, NonNegInt]        # project -> the last watcher reading, for projects with a live kernel
    work_used_files: dict[str, NonNegInt]        # project -> entries counted by the last walk (stops past the quota)
    inodes_free_pct: NonNegFloat                 # 100 * f_favail / f_files at the last reading (M4a-D17)
    disk_low: bool
    egress: Literal["available", "unavailable"]


# --- the image pin file (M4a §5, D5) ----------------------------------------------------------------------------------------

ProfilerVersion = Annotated[str, Field(pattern=r"^[0-9]+\.[0-9]+\.[0-9]+$")] | None


class ImageCurrent(Frozen):
    id: ImageDigestStr                           # the local image id: a locally built image has no registry digest
    tag: Annotated[str, Field(pattern=r"^dsa/[a-z][a-z0-9_-]*:[0-9a-f]{12}$")]
    lock_sha256: Sha256Str
    dockerfile_sha256: Sha256Str
    built_at: str                                # ISO UTC, host clock, display only
    build_s: NonNegFloat
    profiler_version: ProfilerVersion


class ImageAllowed(Frozen):
    id: ImageDigestStr
    tag: str
    lock_sha256: Sha256Str
    built_at: str
    profiler_version: ProfilerVersion


class ImageEntry(Frozen):
    current: ImageCurrent
    allowed: Annotated[tuple[ImageAllowed, ...], Field(min_length=1)]    # append-only: no entry is ever removed

    @model_validator(mode="after")
    def _current_is_allowed(self) -> ImageEntry:
        if self.current.id not in {a.id for a in self.allowed}:
            raise ValueError("current.id is always in allowed")
        return self


class ImagePinFile(Frozen):                      # images.v1.json: <home>/runtime/images/images.v1.json
    schema_v: Literal[1]
    images: dict[ImageNameStr, ImageEntry]


# --- the client's errors (M4a §7) -------------------------------------------------------------------------------------------


class SandboxClientError(OSError):
    """Base of the client's errors. ``OSError`` so the runtime's ``_TOOL_ERRORS`` catch them. ``str()`` is
    ``sandbox_error <code>`` and nothing else."""

    def __init__(self, code: str) -> None:
        super().__init__(f"sandbox_error {code}")


class SandboxUnavailable(SandboxClientError):
    """A connect failure, or a read timeout or reset after the request was sent. ``sent`` is False for ``ConnectError``,
    ``ConnectTimeout`` and ``PoolTimeout`` (nothing reached sandboxd) and True for a write, read or protocol error, after which
    the cell may have run (ADR-0008 §1.4's ``on_error``; M4b §5.3)."""

    def __init__(self, sent: bool) -> None:
        super().__init__("unavailable")
        self.sent = sent


class SandboxProtocolError(SandboxClientError):
    """An answer that fails its model, ``check_execute_response`` included. ``status`` is the HTTP status when an answer
    arrived (the client sets it) and None when none did or the check ran outside a client (M4b Revision 11)."""

    def __init__(self, status: int | None = None) -> None:
        super().__init__("protocol")
        self.status = status


class SandboxRefused(SandboxClientError):
    """A non-2xx answer with a ``SandboxError`` body, kept on ``body`` for the caller's mapping (M4b §5.2)."""

    def __init__(self, body: SandboxError) -> None:
        super().__init__(body.code)
        self.body = body


# --- check_execute_response (ADR-0008 §1.3 b, "checks at the source") --------------------------------------------------------

_INT_MEASURES = ("agent_duration_ms", "mem_peak", "mem_need_peak", "mem_need_start", "disk_write_bytes",
                 "disk_write_bytes_between", "kernel_seq")
_FLOAT_MEASURES = ("cpu_s", "cpu_s_between")
_MEMORY_READINGS = ("mem_peak", "mem_need_peak", "mem_need_start")
_SURROGATE = re.compile("[\ud800-\udfff]")


def _entry(field: str, value: Any) -> dict[str, str]:
    return {"field": field[:200], "value": ascii(value)[:64]}


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _measure_ok(v: Any, *, is_float: bool) -> bool:
    if isinstance(v, bool):
        return False
    if is_float:
        return isinstance(v, (int, float)) and math.isfinite(v) and 0 <= v < 1e10
    return _is_int(v) and 0 <= v <= MAX_SAFE_INT


def _scrub(value: Any, path: str, invalid: list[dict[str, str]], numbers: bool = True) -> Any:
    """A copy of ``value`` with every lone surrogate in a string (key or value) replaced by U+FFFD and, when ``numbers``, every
    non-finite float or int beyond +-(2**53 - 1) replaced by None; each replacement is listed. A JSON MIME bundle keeps them
    (see ``numbers``): ``check_execute_response`` swaps the whole bundle when ``jcs`` refuses it."""
    if isinstance(value, str):
        if _SURROGATE.search(value):
            invalid.append(_entry(path, value))
            return _SURROGATE.sub("\ufffd", value)
        return value
    if numbers and not isinstance(value, bool) and (
            (isinstance(value, float) and not math.isfinite(value)) or (isinstance(value, int) and abs(value) > MAX_SAFE_INT)):
        invalid.append(_entry(path, value))
        return None
    if isinstance(value, (list, tuple)):
        return [_scrub(v, f"{path}[{i}]", invalid, numbers) for i, v in enumerate(value)]
    if isinstance(value, Mapping):
        out: dict[Any, Any] = {}
        for k, v in value.items():
            nk = _scrub(k, f"{path}.<key>", invalid) if isinstance(k, str) else k
            json_bundle = isinstance(k, str) and (k == "application/json" or k.endswith("+json")) and path.endswith(".data")
            out[nk] = _scrub(v, f"{path}.{nk}", invalid, numbers and not json_bundle)
        return out
    return value


def _plain_text(bundle: Mapping[str, Any]) -> str | None:
    plain = bundle.get("text/plain")
    if isinstance(plain, str):
        return plain
    if isinstance(plain, (list, tuple)) and all(isinstance(p, str) for p in plain):
        return "".join(plain)
    return None


def check_execute_response(raw: Mapping[str, Json]) -> ExecuteResponse:
    """ADR-0008 §1.3 b's checks at the source, then model validation; idempotent (an ``invalid`` list already present is kept).

    - a measurement (``agent_duration_ms``, ``mem_*``, ``cpu_s``, ``disk_write_bytes``, their ``_between`` forms and
      ``kernel_seq``) becomes null unless it is a number of its field's type with ``0 <= x <= 2**53 - 1`` (a float also below
      ``1e10``); the three memory readings must also be at most the response's ``profile`` memory;
    - in ``outputs`` and ``error`` a lone surrogate becomes U+FFFD; a JSON MIME bundle (``application/json``, ``*+json``) that
      ``jcs`` refuses is replaced by the bundle's ``text/plain`` text (removed when it has none); an ``execution_count``
      (the response's and each output's) outside ``0 .. 2**53 - 1`` becomes null;
    - each replacement is appended to ``invalid`` as ``{field, value}``; a ``duration_ms``, ``queued_ms`` or ``timeout_s_used``
      that is out of range has no null to become and fails the model.

    Raises ``SandboxProtocolError`` when the result fails ``ExecuteResponse`` (version skew, a missing field, a bad value).
    """
    if not isinstance(raw, Mapping):
        raise SandboxProtocolError
    data: dict[str, Any] = dict(raw)
    invalid: list[dict[str, str]] = []

    for key in ("outputs", "error"):
        if key in data:
            data[key] = _scrub(data[key], key, invalid)

    outputs = data.get("outputs")
    if isinstance(outputs, list):
        for i, out in enumerate(outputs):
            if not isinstance(out, dict):
                continue
            count = out.get("execution_count")
            if count is not None and not _measure_ok(count, is_float=False):
                invalid.append(_entry(f"outputs[{i}].execution_count", count))
                out["execution_count"] = None
            bundle = out.get("data")
            if isinstance(bundle, dict):
                for mime in [m for m in bundle if m == "application/json" or m.endswith("+json")]:
                    try:
                        jcs(bundle[mime])
                    except CanonicalizationError:
                        invalid.append(_entry(f"outputs[{i}].data.{mime}", bundle[mime]))
                        text = _plain_text(bundle)
                        if text is None:
                            del bundle[mime]
                        else:
                            bundle[mime] = text

    count = data.get("execution_count")
    if count is not None and not _measure_ok(count, is_float=False):
        invalid.append(_entry("execution_count", count))
        data["execution_count"] = None

    profile = data.get("profile")
    limit = PROFILES[profile].mem_bytes if isinstance(profile, str) and profile in PROFILES else None
    for key in (*_INT_MEASURES, *_FLOAT_MEASURES):
        value = data.get(key)
        if value is None:
            continue
        bad = not _measure_ok(value, is_float=key in _FLOAT_MEASURES)
        if not bad and key in _MEMORY_READINGS and limit is not None and value > limit:
            bad = True
        if bad:
            invalid.append(_entry(key, value))
            data[key] = None

    existing = data.get("invalid", [])
    if invalid and isinstance(existing, (list, tuple)):      # anything else is left for the model to refuse
        data["invalid"] = [*existing, *invalid]

    try:
        return ExecuteResponse.model_validate(data)
    except ValidationError:
        raise SandboxProtocolError from None
