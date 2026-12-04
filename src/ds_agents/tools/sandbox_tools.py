"""`sandbox.exec` and the sandbox seam the profiler shares (docs/contracts/M4b.md section 5; ADR-0008 section 1.4; M4-5).

Contract:
- `SandboxExecArgs` / `Collect` are section 5.1's models (`COLLECT_PATH` and `COLLECT_ASK_BYTES` are this module's).
  `sandbox.exec` refuses a collect under a step output of a `PROFILER_ONLY_KINDS` kind (M7 section 32.8): only
  profiler.profile's fixed cell writes `profile.json` and `table_preview.json`.
  `SANDBOX_EXEC` is the `ToolImpl`; `register()` adds it (M4-7's `production_deps` calls it behind its once-guard: importing
  registers nothing).
- **`prepare`** (`prepare_kernel`): one durable `sandbox.kernel` call per round, repeated until `ready`, `refused` or the step's
  wall budget (the runtime's wall rule runs before each call). Its thunk returns, at the first of ready, refused, a first `202`
  (`queued`, `waited_s` 0), or the poll bound spent while queued (`min(sandbox.queued_notice_s, wall_s - call_seconds)`,
  computed at
  issue); `SandboxUnavailable` on a create or poll is "not yet": wait `sandbox.poll_s`, create again, then `{"refused":
  "unavailable"}` past the bound. A body is the thunk's own JSON: `{"state": "ready"|"queued", "kernel": KernelState, ...}` or
  `{"refused": code, "message", "oom_retry": bool}`. `oom_retry` (the attempt has a profile floor) is this module's addition to
  the journaled body, so the refusal table of section 5.2 maps the same live and on a re-drive without reading the database.
- **Hooks** (`kernel_hooks`, `exec_hooks`): the floor, the clamped `t`, the `sandbox_seconds` reservation and its settlement
  (`on_reissue` releases a lost issue, `on_error` releases or commits the whole reservation `estimated`, `on_commit` commits
  `cpu_s` plus an own-run `cpu_s_between`), the `core.sandbox_executions` row and the admission, OOM, timeout, measurement, CPU
  and degradation events. All SQL and the outbox notice sit behind `Store` (`PgStore` here; tests inject a fake). A
  `checks.kernel` call (by `spec.name`, in each hook) is charged to the run only: `t` clamped by the run's remainder, reserved and
  committed with `step_id=None` and no step caps, `CapExceeded` scope `run` (M5b Revision 15 ruling 2); its row keeps the step.
- **The body of an execute** is the runtime's wrapper of the `ToolOutput`: `data = {"response": ExecuteResponse JSON,
  "kernel_id", "lineage", ["meta": {name: {media_type, size}}, "media_type", "size"]}`. For `profiler.profile`
  (`run_cell(..., profiler=True)`) a lost or refused execute is `data = {"refused": "unavailable"|"disk_low"|"not_found",
  ["sent": bool]}` with the text `sandbox_error <code>`: the runtime journals `{text, data, ...}`, so section 5.2's
  `{"refused": ...}` body lives in `data`. `after_exec` maps it to `transient`. A stage that answers 404 (a CAS blob is
  missing) is `data = {"refused": "input_missing"}` for both tools, and `after_exec` ends the attempt `error` (the kernel's
  own 404 stays `not_found`). A non-200 answer to the execute releases the reservation; it is committed `estimated` only for
  a lost answer or a 200 that failed the model check (`SandboxProtocolError.status`, Revision 11).
- `ExecuteRequest.show` is `ToolCall.show`, the limits the runtime computed once for the step attempt from its bound profiles
  (M4a Revision 17), the same object it passes to the egress filter; `run_cell` without them raises `RuntimeError`.
- The model sees `sandbox_error <code>` for every refusal (the client's own `str()`), the blocks of section 5.2 for a cell.
- No secret is read except `DSA_SANDBOXD_TOKEN`, once, to build the lazy client; it is never logged or put in an error.
"""
from __future__ import annotations

import asyncio
import os
import re
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Annotated, Any, Literal, Protocol

from psycopg.types.json import Jsonb
from pydantic import Field, field_validator, model_validator

from ds_agents.budget.reservation import CapExceeded
from ds_agents.events.append import append_event
from ds_agents.events.models import OutputEntry
from ds_agents.plan.canonical import jcs, step_seed
from ds_agents.plan.ir import PROFILER_ONLY_KINDS, Frozen, Json, NameStr
from ds_agents.policy.data_policy import AGG_MIME
from ds_agents.sandboxd.client import SandboxClient
from ds_agents.sandboxd.contract import (
    PROFILES,
    CollectItem,
    ExecuteRequest,
    ExecuteResponse,
    KernelCreate,
    KernelState,
    Profile,
    SandboxProtocolError,
    SandboxRefused,
    SandboxUnavailable,
)
from ds_agents.tools import registry as tools
from ds_agents.tools.builtin import SCRATCH_PREFIX, ToolError

__all__ = ["COLLECT_ASK_BYTES", "COLLECT_PATH", "Collect", "SANDBOX_EXEC", "SandboxConfigError", "SandboxExecArgs", "Store",
           "PgStore", "after_exec", "build_text", "configure", "exec_hooks", "floor_of", "kernel_hooks", "prepare_exec",
           "prepare_kernel", "prepare_profiler", "register", "reset", "run_cell"]

COLLECT_ASK_BYTES = 268_435_456
_C = r"(?:[^/.\x00][^/\x00]*|\.[^/.\x00][^/\x00]*|\.\.[^/\x00]+)"
COLLECT_PATH = rf"^{_C}(?:/{_C})*$"
IMAGE = "ds-py"
DEFAULT_TIMEOUT_S = 120                 # SandboxExecArgs's default, for a tool whose args have no `timeout_s`
_ORDER: tuple[Profile, ...] = ("small", "medium", "large", "gpu")
_LEDGER = "sandbox_seconds"
_FRESH_NOTE = "fresh namespace: variables and DSA_OUT files from earlier cells are gone; recompute from DSA_INPUTS"
_RNG_NOTE = "unseeded generator: use DSA_RNG"
_RNG_CALL = re.compile(r"default_rng\(\s*\)")
_DISK_ENAMES = ("DiskLow", "DiskQuotaExceeded")
_HOST_REASONS = ("host_commit", "host_unknown")
_MIME_DROPPED = "[mime dropped]"
INPUT_MISSING = "input_missing: an input blob is not in sandboxd's store; no retry can fix it"


class SandboxConfigError(RuntimeError):
    """`DSA_SANDBOXD_URL` or `DSA_SANDBOXD_TOKEN` is not set where the first sandbox call needs it."""


# --- arguments (section 5.1) ---------------------------------------------------------------------------------------------------


# M5a Revision 9 (the lead): a collected file's kinds are ArtifactKind as M4 shipped it. report.html and report.pdf are written
# only by the renderer (M5-D18), and a closed list keeps sandbox.exec's model-visible schema (TOOL_DEFS_SHA256) unchanged.
CollectKind = Literal[
    "dataset.tabular", "table.parquet", "result.json", "spec.json", "profile.json", "method_choice.json", "report.md",
    "figure.png", "model.sklearn", "model.sklearn_pipeline", "notebook.ipynb", "evidence.json", "ddl.sql",
    "engines_snapshot.json", "file.blob",
]
# M7 section 32.8: plan.ir's PROFILER_ONLY_KINDS are written only by profiler.profile's fixed cell. Collect refuses them as its
# own kind, and sandbox.exec refuses a collect under a step output declared with one (whatever the Collect's kind); the runtime's
# submit refuses binding one (32.14.3 ruling 5.2).


class Collect(Frozen):
    name: NameStr
    path: Annotated[str, Field(min_length=1, max_length=255, pattern=COLLECT_PATH)]
    kind: CollectKind
    media_type: str

    @field_validator("kind")
    @classmethod
    def _never_a_profile(cls, kind: str) -> str:
        if kind == "profile.json":
            raise ValueError("profile.json is written only by profiler.profile's fixed cell")
        return kind


class SandboxExecArgs(Frozen):
    code: Annotated[str, Field(min_length=1, max_length=100_000)]
    profile: Profile = "small"
    timeout_s: Annotated[int, Field(ge=1, le=3600)] = DEFAULT_TIMEOUT_S
    collect: Annotated[tuple[Collect, ...], Field(max_length=16)] = ()

    @model_validator(mode="after")
    def _unique_collect_names(self) -> SandboxExecArgs:
        names = [c.name for c in self.collect]
        if len(set(names)) != len(names):
            raise ValueError("duplicate collect name: each collected artifact needs its own name")
        return self


# --- wiring: the client, the store, the clock ---------------------------------------------------------------------------------


class Store(Protocol):
    """Everything the hooks read from or write to the database (all inside the phase's connection)."""

    async def settings(self, conn: Any) -> Mapping[str, int | float]: ...
    async def oom_rows(self, conn: Any, run_id: str, step_id: str, attempt: int) -> Sequence[tuple[str, str | None]]: ...
    async def latest_admission(self, conn: Any, run_id: str, step_id: str, attempt: int) -> str | None: ...
    async def had_ok_execute(self, conn: Any, run_id: str, step_id: str, attempt: int) -> bool: ...
    async def last_execute_name(self, conn: Any, run_id: str, step_id: str, attempt: int) -> str | None: ...
    async def insert_execution(self, conn: Any, row: Mapping[str, Any]) -> None: ...
    async def notice(self, conn: Any, run_id: str, text: str, dedupe_key: str) -> None: ...


class PgStore:
    """`Store` over the orchestrator's connection."""

    async def settings(self, conn: Any) -> Mapping[str, int | float]:
        cur = await conn.execute(
            "SELECT key, value FROM core.settings WHERE key IN ('sandbox.poll_s', 'sandbox.queued_notice_s')")
        found = dict(await cur.fetchall())
        missing = {"sandbox.poll_s", "sandbox.queued_notice_s"} - set(found)
        if missing:
            raise LookupError(f"settings {sorted(missing)} are missing (migration 0046 seeds them)")
        return found

    async def oom_rows(self, conn: Any, run_id: str, step_id: str, attempt: int) -> Sequence[tuple[str, str | None]]:
        cur = await conn.execute(
            "SELECT attempt, status, error ->> 'failure' FROM core.step_attempts WHERE run_id = %s AND step_id = %s "
            "AND attempt < %s ORDER BY attempt DESC LIMIT 1", (run_id, step_id, attempt))
        prior = await cur.fetchone()
        if prior is None or prior[1] != "failed" or prior[2] != "oom":
            return ()
        cur = await conn.execute("SELECT profile, oom_cause FROM core.sandbox_executions WHERE run_id = %s AND step_id = %s "
                                 "AND attempt = %s AND oom_killed ORDER BY measured_at", (run_id, step_id, prior[0]))
        return [(p, c) for p, c in await cur.fetchall()]

    async def latest_admission(self, conn: Any, run_id: str, step_id: str, attempt: int) -> str | None:
        cur = await conn.execute(
            "SELECT kind FROM core.events WHERE run_id = %s AND step_id = %s AND attempt = %s "
            "AND kind IN ('sandbox.queued', 'sandbox.kernel_started') ORDER BY seq DESC LIMIT 1", (run_id, step_id, attempt))
        row = await cur.fetchone()
        return None if row is None else row[0]

    async def had_ok_execute(self, conn: Any, run_id: str, step_id: str, attempt: int) -> bool:
        cur = await conn.execute("SELECT 1 FROM core.sandbox_executions WHERE run_id = %s AND step_id = %s AND attempt = %s "
                                 "AND status = 'ok' LIMIT 1", (run_id, step_id, attempt))
        return await cur.fetchone() is not None

    async def last_execute_name(self, conn: Any, run_id: str, step_id: str, attempt: int) -> str | None:
        cur = await conn.execute(
            "SELECT j.name FROM core.sandbox_executions e JOIN core.journal j ON j.call_key = e.call_key "
            "WHERE e.run_id = %s AND e.step_id = %s AND e.attempt = %s ORDER BY j.call_seq DESC LIMIT 1",
            (run_id, step_id, attempt))
        row = await cur.fetchone()
        return None if row is None else row[0]

    async def insert_execution(self, conn: Any, row: Mapping[str, Any]) -> None:
        names = list(row)
        marks = ", ".join(["%s"] * len(names))
        values = [Jsonb(v) if k in ("inputs", "prev_execute") and v is not None else v for k, v in row.items()]
        await conn.execute(f"INSERT INTO core.sandbox_executions ({', '.join(names)}) VALUES ({marks})", values)

    async def notice(self, conn: Any, run_id: str, text: str, dedupe_key: str) -> None:
        from ds_agents.engine.questions import chat_of
        from ds_agents.gateway.cards import notice
        from ds_agents.outbox import enqueue_tg
        chat = await chat_of(conn, run_id)
        if chat is not None:
            await enqueue_tg(conn, notice(chat.chat_id, text), dedupe_key=dedupe_key, run_id=run_id)


@dataclass
class _Wiring:
    client: SandboxClient | None = None
    store: Store | None = None
    clock: Callable[[], float] = time.monotonic
    sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep


_W = _Wiring()


def configure(*, client: SandboxClient | None = None, store: Store | None = None, clock: Callable[[], float] | None = None,
              sleep: Callable[[float], Awaitable[Any]] | None = None) -> None:
    """Inject a client, a store, a clock or a sleep (tests; `serve()` may pass its own client)."""
    if client is not None:
        _W.client = client
    if store is not None:
        _W.store = store
    if clock is not None:
        _W.clock = clock
    if sleep is not None:
        _W.sleep = sleep


def reset() -> None:
    global _W
    _W = _Wiring()


def _client() -> SandboxClient:
    if _W.client is None:
        url, token = os.environ.get("DSA_SANDBOXD_URL"), os.environ.get("DSA_SANDBOXD_TOKEN")
        if not url or not token:
            raise SandboxConfigError("DSA_SANDBOXD_URL and DSA_SANDBOXD_TOKEN must be set to run a sandbox tool")
        _W.client = SandboxClient(url, token)
    return _W.client


def _store() -> Store:
    if _W.store is None:
        _W.store = PgStore()
    return _W.store


# --- the floor (ADR-0008 section 1.4, M4b section 5.4) -----------------------------------------------------------------------


def _larger(profile: Profile) -> Profile | None:
    """The profile after `profile` (small, medium, large); None after `large` and for `gpu`."""
    i = _ORDER.index(profile)
    return _ORDER[i + 1] if i < 2 else None


def floor_of(rows: Sequence[tuple[str, str | None]]) -> tuple[Profile | None, bool]:
    """(the floor, whether it lies above `large`) from the previous attempt's OOM rows `(profile, oom_cause)`: for each row the
    profile after its own when `oom_cause` is `limit` or `unknown`, its own when `vm`; the largest over the rows."""
    floor: Profile | None = None
    above = False
    for profile, cause in rows:
        candidate = profile if cause == "vm" else _larger(profile)         # type: ignore[arg-type]
        if candidate is None:
            above = True
        elif floor is None or _ORDER.index(candidate) > _ORDER.index(floor):    # type: ignore[arg-type]
            floor = candidate                                              # type: ignore[assignment]
    return floor, above


def _agent_actor(ctx: Any) -> str:
    return f"agent:{ctx.step.agent}" if ctx.step.agent else "system"


async def _emit(conn: Any, ctx: Any, spec: Any, kind: str, data: dict[str, Json], level: str = "info") -> None:
    await append_event(conn, spec.run_id, kind, actor=_agent_actor(ctx), data=data, step_id=spec.step_id,
                       attempt=spec.attempt, call_seq=spec.call_seq, level=level)  # type: ignore[arg-type]


async def _wall_left(ctx: Any, call_seq: int) -> float:
    return ctx.step.budget.wall_s - await ctx.call_seconds(call_seq)


# --- sandbox.kernel hooks ----------------------------------------------------------------------------------------------------


class _KernelHooks:
    def __init__(self, call: tools.ToolCall) -> None:
        self.call = call
        self.requested: Profile = getattr(call.args, "profile", "small")
        self.profile: Profile = self.requested
        self.oom_retry = False
        self.no_profile = False
        self.poll_s: float = 2
        self.queued_notice_s: float = 600
        self.bound: float = 0

    async def on_issue(self, conn: Any, spec: Any, issue: int) -> None:
        ctx = self.call.ctx
        cfg = await _store().settings(conn)
        self.poll_s, self.queued_notice_s = cfg["sandbox.poll_s"], cfg["sandbox.queued_notice_s"]
        self.bound = min(self.queued_notice_s, await _wall_left(ctx, spec.call_seq))
        rows: Sequence[tuple[str, str | None]] = ()
        if ctx.step.retry.larger_profile_on_oom:
            rows = await _store().oom_rows(conn, spec.run_id, spec.step_id, spec.attempt)
        floor, above = floor_of(rows)
        self.oom_retry = bool(rows)
        self.no_profile = above
        if floor is not None and _ORDER.index(floor) > _ORDER.index(self.requested):
            self.profile = floor

    async def on_reissue(self, conn: Any, spec: Any, prior_issue: int, uncommitted: bool) -> None:
        return None

    async def on_error(self, conn: Any, spec: Any, issue: int, exc: Exception) -> None:
        return None

    async def on_commit(self, conn: Any, spec: Any, issue: int, result: Json) -> None:
        ctx, body = self.call.ctx, result
        assert isinstance(body, dict)
        if body.get("refused") == "disk_low":
            await _emit(conn, ctx, spec, "service.degraded", {"service": "sandbox", "reason": "disk_low"}, "warn")
            return
        kernel = body.get("kernel")
        if not isinstance(kernel, dict):
            return
        latest = await _store().latest_admission(conn, spec.run_id, spec.step_id, spec.attempt)
        profile, mem = kernel["profile"], PROFILES[kernel["profile"]].mem_bytes
        if body.get("state") == "queued":
            reason = kernel["queue_reason"]
            if latest != "sandbox.queued":
                await _emit(conn, ctx, spec, "sandbox.queued",
                            {"kernel_id": kernel["kernel_id"], "profile": profile, "mem": mem, "reason": reason})
                await _emit(conn, ctx, spec, "step.progress",
                            {"revision": spec.revision, "attempt": spec.attempt,
                             "note": f"waiting for a sandbox kernel ({reason})"})
            if body.get("waited_s", 0) >= self.queued_notice_s and reason in _HOST_REASONS:
                await _store().notice(
                    conn, spec.run_id,
                    f"The sandbox has waited {int(self.queued_notice_s // 60)} min for a kernel ({reason}): the host has no "
                    "memory to give. The step continues when it frees up.",
                    f"{spec.run_id}:{spec.step_id}:{spec.attempt}:sandbox_wait")
        elif body.get("state") == "ready" and latest == "sandbox.queued":
            await _emit(conn, ctx, spec, "sandbox.kernel_started",
                        {"kernel_id": kernel["kernel_id"], "profile": profile, "mem": mem})


def kernel_hooks(call: tools.ToolCall) -> _KernelHooks:
    return _KernelHooks(call)


# --- prepare: the kernel ------------------------------------------------------------------------------------------------------


def _refused(hooks: _KernelHooks, code: str, message: str = "") -> Json:
    return {"refused": code, "message": message, "oom_retry": hooks.oom_retry}


def _ready(hooks: _KernelHooks, state: KernelState) -> Json:
    return {"state": "ready", "kernel": state.model_dump(mode="json"), "oom_retry": hooks.oom_retry}


async def _kernel_thunk(call: tools.ToolCall, hooks: _KernelHooks, request: KernelCreate, previous_queued: bool) -> Json:
    if hooks.no_profile:
        return _refused(hooks, "no_larger_profile")
    client, start, clock = _client(), _W.clock(), _W.clock
    request = request.model_copy(update={"profile": hooks.profile})
    polling: KernelState | None = None
    while True:
        try:
            if polling is None:
                state = await client.create_kernel(request)
                created = True
            else:
                state = await client.get_kernel(polling.kernel_id)
                created = False
        except SandboxUnavailable:
            polling = None
            if clock() - start >= hooks.bound:
                return _refused(hooks, "unavailable")
            await _W.sleep(hooks.poll_s)
            continue
        except SandboxRefused as error:
            if polling is not None and error.body.code == "not_found":      # sandboxd dropped the entry: create again
                polling = None
                continue
            return _refused(hooks, error.body.code, error.body.message)
        if state.state in ("stopped", "lost") and not created:
            polling = None
            continue
        if state.state != "queued":
            return _ready(hooks, state)
        if state.queue_reason is None:
            raise SandboxProtocolError()                                           # a queued kernel always names its reason
        if created and not previous_queued:
            return {"state": "queued", "kernel": state.model_dump(mode="json"), "waited_s": 0, "oom_retry": hooks.oom_retry}
        elapsed = clock() - start
        if elapsed >= hooks.bound:
            return {"state": "queued", "kernel": state.model_dump(mode="json"), "waited_s": int(elapsed),
                    "oom_retry": hooks.oom_retry}
        polling = state
        await _W.sleep(hooks.poll_s)


def _end_for_refusal(body: Mapping[str, Any], *, profiler: bool) -> Json:
    """Section 5.2's table: raises `ToolAttemptEnd` or returns the model-repairable `skip`."""
    code, message, retry = body["refused"], body.get("message", ""), bool(body.get("oom_retry"))
    if code == "no_larger_profile":
        raise tools.ToolAttemptEnd("oom", "no larger profile")
    if code in ("profile_exceeds_budget", "profile_unavailable"):
        if retry:
            raise tools.ToolAttemptEnd("oom", f"sandbox_error {code}: no larger profile can run")
        if profiler:
            raise tools.ToolAttemptEnd("error", f"sandbox_error {code}")
        return {"skip": {"text": f"sandbox_error {code}", "status": "error"}}
    if code == "disk_low":
        raise tools.ToolAttemptEnd("transient", "disk_low")
    if code == "unavailable":
        raise tools.ToolAttemptEnd("transient", "sandbox_error unavailable")
    raise tools.ToolAttemptEnd("error", f"{code}: {message}"[:300])


async def prepare_kernel(call: tools.ToolCall, prep: tools.Prepare, *, profiler: bool = False) -> Json:
    """`ToolImpl.prepare` of the sandbox tools: `sandbox.kernel` until ready. Returns the ready body, a `skip`, or raises
    `ToolAttemptEnd` (section 5.2). `profiler=True` never returns a skip."""
    ctx = call.ctx
    digest = dict(ctx.plan.pins.images).get(IMAGE)
    if digest is None:
        raise tools.ToolAttemptEnd("error", f"the plan pins no {IMAGE} image")
    requested: Profile = getattr(call.args, "profile", "small")
    request: Json = {"image": IMAGE, "image_digest": digest, "profile": requested}
    create = KernelCreate(project=ctx.run.project_id, language="py", image=IMAGE, image_digest=digest, profile=requested)
    previous_queued = False
    while True:
        hooks = _KernelHooks(call)

        async def thunk(hooks: _KernelHooks = hooks, queued: bool = previous_queued) -> Json:
            return await _kernel_thunk(call, hooks, create, queued)
        body = await prep.call("sandbox.kernel", request, thunk, hooks)
        if body.get("state") == "ready":
            return body
        if "refused" in body:
            return _end_for_refusal(body, profiler=profiler)
        previous_queued = True


async def prepare_exec(call: tools.ToolCall, prep: tools.Prepare) -> Json:
    return await prepare_kernel(call, prep)


async def prepare_profiler(call: tools.ToolCall, prep: tools.Prepare) -> Json:
    return await prepare_kernel(call, prep, profiler=True)


# --- the execute's hooks ------------------------------------------------------------------------------------------------------


def _timeout_of(call: tools.ToolCall) -> int:
    return getattr(call.args, "timeout_s", DEFAULT_TIMEOUT_S)


def _run_scoped(spec: Any) -> bool:
    """A `checks.kernel` round is charged to the run, not to the step's `sandbox_cpu_s` (M5b Revision 15 ruling 2)."""
    return spec.name == "checks.kernel"


def _ledger_step(spec: Any) -> str | None:
    return None if _run_scoped(spec) else spec.step_id


class _ExecHooks:
    def __init__(self, call: tools.ToolCall) -> None:
        self.call = call
        self.t = 0
        self.reserved = Decimal(0)
        self.wall_left = 0.0
        self.prior_ok = False
        self.after_checks = False                         # the attempt's latest execute was a `checks.kernel` round (M5b A5)
        self.input_bytes = 0
        self.execute_sent = False                         # set just before `client.execute`: only then can a cell have run

    def _kernel(self) -> dict[str, Any]:
        prepared = self.call.prepared
        if not isinstance(prepared, dict) or not isinstance(prepared.get("kernel"), dict):
            raise RuntimeError("sandbox execute without a prepared kernel")
        return prepared["kernel"]

    async def on_issue(self, conn: Any, spec: Any, issue: int) -> None:
        ctx, ledger = self.call.ctx, self.call.ctx.ledger
        cpus = PROFILES[self._kernel()["profile"]].cpus
        if cpus is None:
            raise ValueError("the kernel's profile has no CPU count (gpu: M9-3)")
        cap = Decimal(ctx.step.budget.sandbox_cpu_s)
        run_left = (await ledger.remaining(conn, spec.run_id))[_LEDGER]
        if _run_scoped(spec):                             # a checks round: the run's remainder only (M5b Revision 15 ruling 2)
            left = step_left = run_left
        else:
            step_left = (await ledger.step_remaining(conn, spec.run_id, spec.step_id, spec.attempt, {_LEDGER: cap}))[_LEDGER]
            left = min(run_left, step_left)
        self.t = min(_timeout_of(self.call), int(left // cpus))
        if self.t < 1:
            scope = "run" if _run_scoped(spec) or step_left > run_left else "step"
            limit = cap if scope == "step" else (await ledger.caps(conn, spec.run_id))[_LEDGER]
            raise CapExceeded(_LEDGER, limit, limit - left, Decimal(cpus), scope)
        self.reserved = Decimal(self.t * cpus)
        await ledger.reserve(conn, run_id=spec.run_id, step_id=_ledger_step(spec), call_key=spec.call_key, issue=issue,
                             estimate={_LEDGER: self.reserved}, step_caps={} if _run_scoped(spec) else {_LEDGER: cap})
        self.wall_left = await _wall_left(ctx, spec.call_seq)
        self.prior_ok = await _store().had_ok_execute(conn, spec.run_id, spec.step_id, spec.attempt)
        self.after_checks = await _store().last_execute_name(
            conn, spec.run_id, spec.step_id, spec.attempt) == "checks.kernel"

    async def on_reissue(self, conn: Any, spec: Any, prior_issue: int, uncommitted: bool) -> None:
        if uncommitted:                                   # the lost issue's CPU goes uncharged (ADR-0008 section 1.4)
            await self.call.ctx.ledger.release(conn, call_key=spec.call_key, issue=prior_issue)

    async def _settle_estimated_or_release(self, conn: Any, spec: Any, issue: int, *, estimated: bool) -> None:
        ledger = self.call.ctx.ledger
        if estimated:
            await ledger.commit(conn, run_id=spec.run_id, step_id=_ledger_step(spec), call_key=spec.call_key, issue=issue,
                                actual={_LEDGER: self.reserved}, estimated=True)
        else:
            await ledger.release(conn, call_key=spec.call_key, issue=issue)

    async def on_error(self, conn: Any, spec: Any, issue: int, exc: Exception) -> None:
        # the cell may have run when the execute was sent and no answer arrived, or a 200 answer failed the model check (the
        # tool's own length check has no status either); any other non-200 answer and any failure before the execute releases
        # (ADR-0008 section 1.4; M4b Revision 11)
        ran = (isinstance(exc, SandboxUnavailable) and exc.sent) or (
            isinstance(exc, SandboxProtocolError) and self.execute_sent and exc.status in (None, 200))
        await self._settle_estimated_or_release(conn, spec, issue, estimated=ran)
        if isinstance(exc, SandboxRefused) and exc.body.code == "disk_low":
            await _emit(conn, self.call.ctx, spec, "service.degraded", {"service": "sandbox", "reason": "disk_low"}, "warn")

    async def on_commit(self, conn: Any, spec: Any, issue: int, result: Json) -> None:
        ctx = self.call.ctx
        data = result.get("data") if isinstance(result, dict) else None
        data = data if isinstance(data, dict) else {}
        raw = data.get("response")
        if raw is None:                                   # a profiler's refused body: no row, nothing measured (Revision 6)
            refused = data.get("refused")
            lost = refused == "unavailable" and data.get("sent") is True
            await self._settle_estimated_or_release(conn, spec, issue, estimated=lost)
            if refused == "disk_low":
                await _emit(conn, ctx, spec, "service.degraded", {"service": "sandbox", "reason": "disk_low"}, "warn")
            return
        r = ExecuteResponse.model_validate(raw)
        kernel_id = str(data["kernel_id"])
        own_run = r.prev_execute is None or r.prev_execute.run_id == spec.run_id
        between = r.cpu_s_between or 0.0
        if r.cpu_s is None:
            await self._settle_estimated_or_release(conn, spec, issue, estimated=True)
        else:
            charge = Decimal(repr(r.cpu_s)) + (Decimal(repr(between)) if own_run else 0)
            await ctx.ledger.commit(conn, run_id=spec.run_id, step_id=_ledger_step(spec), call_key=spec.call_key, issue=issue,
                                    actual={_LEDGER: charge})
        await _store().insert_execution(conn, {
            "call_key": spec.call_key, "run_id": spec.run_id, "revision": spec.revision, "step_id": spec.step_id,
            "attempt": spec.attempt, "kernel_id": kernel_id, "profile": r.profile, "image_digest": r.image_digest,
            "status": r.status, "duration_ms": r.duration_ms, "queued_ms": r.queued_ms, "cpu_s": r.cpu_s,
            "cpu_s_between": r.cpu_s_between, "cpu_contended": r.cpu_contended, "mem_peak": r.mem_peak,
            "mem_need_peak": r.mem_need_peak, "mem_need_start": r.mem_need_start, "oom_killed": r.oom_killed,
            "oom_cause": r.oom_cause, "disk_write_bytes": r.disk_write_bytes,
            "disk_write_bytes_between": r.disk_write_bytes_between,
            "prev_execute": r.prev_execute.model_dump(mode="json") if r.prev_execute else None, "kernel_seq": r.kernel_seq,
            "input_bytes": self.input_bytes, "inputs": [list(i) for i in sorted(self.call.inputs)]})
        mem = PROFILES[r.profile].mem_bytes
        if r.invalid:
            await _emit(conn, ctx, spec, "sandbox.measurement_invalid",
                        {"kernel_id": kernel_id, "invalid": [i.model_dump(mode="json") for i in r.invalid]}, "warn")
        if r.status == "oom":
            nxt = r.profile if r.oom_cause == "vm" else _larger(r.profile)
            await _emit(conn, ctx, spec, "sandbox.oom",
                        {"kernel_id": kernel_id, "profile": r.profile, "mem": mem, "mem_peak": r.mem_peak,
                         "oom_cause": r.oom_cause, "next_profile": nxt}, "warn")
        if r.status == "timeout":
            await _emit(conn, ctx, spec, "sandbox.timeout",
                        {"kernel_id": kernel_id, "profile": r.profile, "timeout_s_used": r.timeout_s_used}, "warn")
        if not own_run and between > 0:
            await _emit(conn, ctx, spec, "sandbox.cpu_unattributed",
                        {"kernel_id": kernel_id, "cpu_s_between": between,
                         "prev_execute": r.prev_execute.model_dump(mode="json")})
        if (r.kernel_seq == 0 and self.prior_ok and spec.name != "checks.kernel"
                and not (self.after_checks and r.prev_execute is not None
                         and (r.prev_execute.run_id, r.prev_execute.step_id, r.prev_execute.attempt)
                         == (spec.run_id, spec.step_id, spec.attempt))):
            await _emit(conn, ctx, spec, "service.degraded", {"service": "sandbox", "reason": "kernel_recreated"}, "warn")
        if r.status == "interrupted" and (r.error or {}).get("ename") in _DISK_ENAMES:
            await _emit(conn, ctx, spec, "service.degraded", {"service": "sandbox", "reason": "disk_low"}, "warn")


def exec_hooks(call: tools.ToolCall) -> _ExecHooks:
    return _ExecHooks(call)


def after_exec(body: Json) -> None:
    """M4b-D8, pure, on the committed body (recorded or fresh): `timeout`, `oom` and `lost` end the attempt; a profiler's refused
    body that a retry can fix is `transient`."""
    data = body.get("data") if isinstance(body, dict) else None
    if not isinstance(data, dict):
        return
    response = data.get("response")
    if isinstance(response, dict):
        status = response.get("status")
        if status == "timeout":
            raise tools.ToolAttemptEnd("timeout", f"the cell exceeded its {response.get('timeout_s_used')} s timeout")
        if status == "oom":
            raise tools.ToolAttemptEnd("oom", "the kernel was killed for memory")
        if status == "lost":
            raise tools.ToolAttemptEnd("transient", "the kernel was lost during the cell")
    elif data.get("refused") == "input_missing":
        raise tools.ToolAttemptEnd("error", INPUT_MISSING)
    elif data.get("refused") in ("unavailable", "disk_low", "not_found"):
        raise tools.ToolAttemptEnd("transient", f"sandbox_error {data['refused']}")


# --- the execute --------------------------------------------------------------------------------------------------------------


def _esc(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _joined(value: Any) -> str:
    return "".join(str(v) for v in value) if isinstance(value, list) else str(value)


def _human(n: int | None) -> str:
    if n is None:
        return "unknown"
    for unit, size in (("GiB", 2**30), ("MiB", 2**20), ("KiB", 2**10)):
        if n >= size:
            return f"{n / size:.1f} {unit}"
    return f"{n} B"


def _error_body(error: Mapping[str, Any]) -> str:
    trace = error.get("traceback", error.get("traceback_tail", ""))
    tail = _joined(trace)
    return f"{error.get('ename', '')}: {error.get('evalue', '')}" + (f"\n{tail}" if tail else "")


def build_text(response: ExecuteResponse, *, code: str, collect: Sequence[Collect], recreated: bool) -> str:
    """Section 5.2's blocks: the header, one block per kept output, `<written>`/`<collect_failed>` per item, the notes."""
    failed = [(c, i) for c, i in zip(collect, response.collected, strict=True) if i.error is not None]
    status = "error" if response.status == "ok" and failed else response.status
    seq = "unknown" if response.kernel_seq is None else response.kernel_seq     # 0 means a fresh kernel (M4b Revision 12)
    lines = [f'<exec status="{status}" count="{response.execution_count or 0}" kernel_seq="{seq}" '
             f'duration_ms="{response.duration_ms}" mem_peak="{_human(response.mem_peak)}"/>']
    n = 0

    def block(kind: str, mime: str, body: str) -> None:
        nonlocal n
        n += 1
        escaped = _esc(body)
        lines.append(f'<output n="{n}" kind="{kind}" mime="{mime}" chars="{len(escaped)}">{escaped}</output>')
    has_error = False
    for out in response.outputs:
        kind = out.get("output_type")
        if kind == "stream":
            block("stream", "text/plain", _joined(out.get("text", "")))
        elif kind in ("display_data", "execute_result"):
            shown = "display" if kind == "display_data" else "result"
            bundle = out.get("data")
            for key in sorted(bundle) if isinstance(bundle, dict) else ():
                value = bundle[key]
                if key == "text/plain":
                    block(shown, "text/plain", _joined(value))
                elif key == AGG_MIME:
                    block(shown, AGG_MIME, value if isinstance(value, str) else jcs(value).decode("utf-8"))
                elif key == "image/png":
                    block(shown, "image/png", "[figure]")
                else:
                    block(shown, "text/plain", _MIME_DROPPED)
        elif kind == "error":
            has_error = True
            block("error", "text/plain", _error_body(out))
        else:
            block("stream", "text/plain", "[output dropped]")
    if response.error and not has_error:
        block("error", "text/plain", _error_body(response.error))
    for item_def, item in zip(collect, response.collected, strict=True):
        if item.error is None:
            lines.append(f'<written name="{item_def.name}" sha256="{item.sha256}" size="{item.size_bytes}"/>')
        else:
            lines.append(f'<collect_failed name="{item_def.name}" code="{item.error}"/>')
    if recreated and response.kernel_seq == 0:
        lines.append(f"<note>{_FRESH_NOTE}</note>")
    if _RNG_CALL.search(code):
        lines.append(f"<note>{_RNG_NOTE}</note>")
    return "\n".join(lines)


async def run_cell(call: tools.ToolCall, *, code: str, collect: Sequence[Collect] = (),
                   profiler: bool = False) -> tools.ToolOutput:
    """The thunk of an execute (section 5.2, steps 1-4); `profiler.profile` calls it with `profiler=True`, which turns a lost or
    refused execute that a retry can fix into a `refused` body instead of an exception."""
    hooks = call.hooks
    if not isinstance(hooks, _ExecHooks):
        raise RuntimeError("run_cell needs the hooks of exec_hooks")
    if call.show is None:
        raise RuntimeError("run_cell needs the step attempt's show limits (the runtime sets ToolCall.show)")
    ctx, client = call.ctx, _client()
    kernel_id = str(call.prepared["kernel"]["kernel_id"])                     # type: ignore[index]
    policy = ctx.run.data_policy
    seed = step_seed(ctx.plan.pins.seed_root, ctx.step.id)
    image_digest = dict(ctx.plan.pins.images)[IMAGE]
    try:
        try:
            staged = await client.stage(ctx.run.project_id, [sha for _, sha in call.inputs])
        except SandboxUnavailable:
            raise SandboxUnavailable(sent=False) from None                    # no execute was sent: no cell can have run
        except SandboxRefused as error:
            if error.body.code != "not_found":                                # (a stage's disk_low is handled below)
                raise
            # a missing CAS blob: no retry and no model repair can fix it, unlike the kernel's 404; `after_exec` ends the
            # attempt `error` (the model-visible text of a failure is only `sandbox_error <code>`, which has no such code)
            return tools.ToolOutput(text=INPUT_MISSING, data={"refused": "input_missing"})
        if any("size_bytes" not in item for item in staged):
            raise SandboxProtocolError()                                   # a staged item without its size: no execute yet
        hooks.input_bytes = sum(int(item["size_bytes"]) for item in staged)
        request = ExecuteRequest(
            session=f"{ctx.run.run_id}:{ctx.step.id}:{ctx.attempt}", cell_id=call.call_key, code=code, timeout_s=hooks.t,
            seed=seed, inputs=call.inputs, mask_pii=policy != "local_only", show=call.show,  # type: ignore[arg-type]
            run_id=ctx.run.run_id, step_id=ctx.step.id, attempt=ctx.attempt,
            collect=tuple(CollectItem(path=c.path, max_bytes=COLLECT_ASK_BYTES) for c in collect))
        hooks.execute_sent = True
        response = await client.execute(kernel_id, request, read_timeout_s=max(hooks.wall_left, 0) + 30)
        if len(response.collected) != len(collect):                                # a 200 answer that fails the model check
            raise SandboxProtocolError()
    except SandboxUnavailable as error:
        if not profiler:
            raise
        return tools.ToolOutput(text=str(error), data={"refused": "unavailable", "sent": error.sent})
    except SandboxRefused as error:
        if profiler and error.body.code in ("disk_low", "not_found"):
            return tools.ToolOutput(text=str(error), data={"refused": error.body.code})
        raise
    recreated = hooks.prior_ok
    written: list[OutputEntry] = []
    lineage: dict[str, Json] = {}
    if response.status == "ok":
        for item_def, item in zip(collect, response.collected, strict=True):
            if item.error is None:
                alias = f"art://{ctx.run.project_id}/{ctx.run.run_id}/{ctx.step.id}/{item_def.name}"
                written.append(OutputEntry(name=item_def.name, alias=alias, sha256=item.sha256))   # type: ignore[arg-type]
                lineage[item_def.name] = {"cells": [call.call_key], "image": image_digest, "seed": seed,
                                          "inputs": [list(i) for i in call.inputs]}
    data: dict[str, Json] = {"response": response.model_dump(mode="json"), "kernel_id": kernel_id, "lineage": lineage}
    if written:                                           # per written name (Revision 11); the pair stays for a single reader
        meta = {c.name: {"media_type": c.media_type, "size": i.size_bytes}
                for c, i in zip(collect, response.collected, strict=True) if i.error is None}
        data["meta"] = meta                               # type: ignore[assignment]
        first = next(iter(meta.values()))
        data["media_type"], data["size"] = first["media_type"], first["size"]
    return tools.ToolOutput(text=build_text(response, code=code, collect=collect, recreated=recreated), data=data,
                            written=tuple(written))


async def _run_exec(call: tools.ToolCall) -> tools.ToolOutput:
    args = call.args
    assert isinstance(args, SandboxExecArgs)
    kinds = {o.name: o.kind for o in call.ctx.step.outputs}
    for c in args.collect:                                                        # artifact.write's rule (M3b section 5.2)
        if c.name not in kinds and not c.name.startswith(SCRATCH_PREFIX):
            raise ToolError(f"collect name {c.name!r} is not an output of step {call.ctx.step.id} "
                            f"({', '.join(sorted(kinds)) or 'none'}) and not a scratch name ({SCRATCH_PREFIX}...)")
        if kinds.get(c.name) in PROFILER_ONLY_KINDS:            # the runtime registers the declared kind, not the Collect's
            raise ToolError(f"collect name {c.name!r} is an output of kind {kinds[c.name]}, "
                            "written only by profiler.profile's fixed cell")
    return await run_cell(call, code=args.code, collect=args.collect)


SANDBOX_EXEC = tools.ToolImpl("sandbox.exec", SandboxExecArgs, _run_exec, hooks=exec_hooks, after=after_exec,
                               prepare=prepare_exec)


def register() -> None:
    tools.register(SANDBOX_EXEC)

