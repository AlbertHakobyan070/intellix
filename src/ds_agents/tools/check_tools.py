"""`SandboxChecks`: pack checks in the kernel (docs/contracts/M5b.md section 3 as Revision 11 Part A amends it; M5-2k part 2).

Contract:
- `SandboxChecks(content_root).run(entries, *, ctx, calls, outputs=(), args=None)` implements `checks.runner.KernelChecks` for one
  round: the entries it is given run in one kernel call. `args` holds one composed argument mapping per entry (A1); with `None` or
  another length every check is `error` `checks_args_missing` and nothing is called.
- Assembly. Per entry the module source `<content_root>/<pack.path>/checks/<module>.py` is read twice around a reload of the
  pack's digest, which must equal the plan's pin (M5b-D3); any difference, or a read failure, raises
  `StepKindUnavailable("pack_changed:<pack>")` before any call. Bindings come from `resolve_binds` (`BindError` and `RefTooLarge`
  propagate to the runner). Each `$dataset.<name>` bind travels as an `ExecuteRequest.inputs` entry `(<name>, <sha256>)` and as
  `{"input": <name>, "kind": <kind>}` in the payload; the other binds, plus the entry's arguments it does not bind, are the
  entry's `kwargs` (A3). `dsa_checks_payload` is reserved for the payload itself (a `$dataset` of that name is `BindError`).
- The payload (`jcs`) is a CAS blob listed in `inputs`; above `CHECKS_PAYLOAD_MAX_BYTES` every check is `error`
  `checks_payload_too_large` and nothing is called.
- One `sandbox.kernel` call (`prepare_kernel`), then one `checks.kernel` call (kind `sandbox`, never `sandbox.exec`) per round, on
  the session `<run>:<step>:<attempt>:checks`, with `sandbox_tools.exec_hooks` (so the round reserves and commits `sandbox_cpu_s`
  and inserts its `core.sandbox_executions` row). The journaled request holds identifiers and hashes only. No `after_exec` runs.
- Mapping. A `ToolAttemptEnd` or a `skip` from `prepare_kernel`, a refused body, and a response `timeout`, `oom` or `lost`: every
  check `error` `checks_kernel_unavailable` (the attempt goes on, no step-up). Status `error` or `interrupted`, a missing or
  repeated `DSA_CHECKS` line, a line that disagrees with `checks.json`, or an unreadable file: every check `error`
  `checks_output_invalid`. Messages and details reach the caller only from the CAS blob `checks.json`.
"""
from __future__ import annotations

import asyncio
import dataclasses
import json
from collections.abc import Awaitable, Callable, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any

from pydantic import Field, ValidationError

from ds_agents.checks.binds import BindError, resolve_binds
from ds_agents.checks.models import CheckResult
from ds_agents.checks.registry import strict_json
from ds_agents.engine import runtime
from ds_agents.engine.protocol import StepKindUnavailable
from ds_agents.plan import canonical
from ds_agents.plan.canonical import step_seed
from ds_agents.plan.ir import Frozen, Json
from ds_agents.plan.skills import ContentError, load_pack
from ds_agents.sandboxd.contract import (
    CollectItem,
    ExecuteRequest,
    ExecuteResponse,
    Profile,
    SandboxRefused,
    SandboxUnavailable,
)
from ds_agents.tools import registry as tools
from ds_agents.tools import sandbox_tools

if TYPE_CHECKING:
    from ds_agents.engine.program import StepContext
    from ds_agents.engine.runtime import AttemptCalls
    from ds_agents.events.models import OutputEntry
    from ds_agents.plan.ir import CheckSpec
    from ds_agents.plan.skills import CheckEntry, LoadedPack

__all__ = ["CHECKS_BOOTSTRAP", "CHECKS_PAYLOAD_MAX_BYTES", "CHECK_WALL_S", "PAYLOAD_INPUT", "SandboxChecks"]

CHECK_WALL_S = 120
CHECKS_PAYLOAD_MAX_BYTES = 67_108_864
PAYLOAD_INPUT = "dsa_checks_payload"
CHECKS_BOOTSTRAP = "import dsa_kernel.checks as _c; _c.run_input('dsa_checks_payload')"
_PREFIX = "DSA_CHECKS "
_RESULTS = "checks.json"
_UNAVAILABLE = ("timeout", "oom", "lost")


class _ChecksArgs(Frozen):
    """What the exec hooks read of a round's call (`profile` and `timeout_s`); `SandboxExecArgs`' 3,600 cap is not used."""

    profile: Profile = "small"
    timeout_s: Annotated[int, Field(ge=1, le=86_400)]


class _Prep:
    """`tools.Prepare` over the attempt's `calls.sandbox`, so `prepare_kernel` journals its `sandbox.kernel` call there."""

    def __init__(self, calls: AttemptCalls) -> None:
        self.calls = calls

    async def call(self, name: str, request: Json, thunk: Callable[[], Awaitable[Json]], hooks: Any) -> Json:
        return await self.calls.sandbox(name, request, thunk, hooks)


class _Hooks:
    """`exec_hooks` that also records the call's key, which is the execute's `cell_id` (M4a-D19)."""

    def __init__(self, inner: Any) -> None:
        self.inner, self.call_key = inner, ""

    async def on_issue(self, conn: Any, spec: Any, issue: int) -> None:
        self.call_key = spec.call_key
        await self.inner.on_issue(conn, spec, issue)

    async def on_reissue(self, conn: Any, spec: Any, prior_issue: int, uncommitted: bool) -> None:
        await self.inner.on_reissue(conn, spec, prior_issue, uncommitted)

    async def on_error(self, conn: Any, spec: Any, issue: int, exc: Exception) -> None:
        await self.inner.on_error(conn, spec, issue, exc)

    async def on_commit(self, conn: Any, spec: Any, issue: int, result: Json) -> None:
        await self.inner.on_commit(conn, spec, issue, result)


def _all(entries: Sequence[Any], message: str) -> tuple[CheckResult, ...]:
    return tuple(CheckResult(check_id=spec.id, status="error", message=message) for spec, _, _ in entries)


def _read_source(content_root: Path, pack: LoadedPack, module: str, pin: str | None) -> str:
    """The module's source, read around a reload of the pack's digest (see the module docstring); blocking."""
    path = content_root / pack.path / "checks" / f"{module}.py"
    try:
        first = path.read_bytes()
        live = load_pack(content_root / pack.path, root=content_root).digest
        second = path.read_bytes()
        text = first.decode("utf-8")
    except (ContentError, OSError, UnicodeDecodeError):
        raise StepKindUnavailable(f"pack_changed:{pack.spec.name}") from None
    if pin is None or live != pin or first != second:
        raise StepKindUnavailable(f"pack_changed:{pack.spec.name}")
    return text


def _text(outputs: Sequence[Mapping[str, Any]]) -> str:
    parts = []
    for out in outputs:
        if out.get("output_type") == "stream" and out.get("name") == "stdout":
            text = out.get("text", "")
            parts.append("".join(map(str, text)) if isinstance(text, list) else str(text))
    return "".join(parts)


class SandboxChecks:
    """`KernelChecks` over the sandbox (see the module docstring)."""

    def __init__(self, content_root: Path) -> None:
        self.content_root = Path(content_root)

    async def run(self, entries: Sequence[tuple[CheckSpec, CheckEntry, LoadedPack]], *, ctx: StepContext,
                  calls: AttemptCalls, outputs: tuple[OutputEntry, ...] = (),
                  args: Sequence[Mapping[str, Json]] | None = None) -> tuple[CheckResult, ...]:
        if args is None or len(args) != len(entries):
            return _all(entries, "checks_args_missing")
        pins = dict(ctx.plan.pins.skills)
        checks: list[Json] = []
        sha_of: dict[str, str] = {}
        for i, (spec, entry, pack) in enumerate(entries):
            module, function = entry.entry.split(":")
            source = await asyncio.to_thread(_read_source, self.content_root, pack, module, pins.get(pack.spec.name))
            binds = await resolve_binds(spec, entry, ctx=ctx, outputs=outputs, args=args[i])
            datasets: dict[str, Json] = {}
            for param, binding in entry.binds.items():
                if not binding.startswith("$dataset."):
                    continue
                name = binding[len("$dataset."):]
                if name == PAYLOAD_INPUT:
                    raise BindError(param, binding, "reserved name")
                sha = binds[param]["sha256"]                                    # type: ignore[index]
                if sha_of.setdefault(name, sha) != sha:
                    raise ValueError(f"input {name} names two artifacts in one round")
                datasets[param] = {"input": name, "kind": binds[param]["kind"]}  # type: ignore[index]
            kwargs = {p: v for p, v in binds.items() if p not in datasets}
            kwargs.update({n: args[i][n] for n in entry.args if n not in entry.binds})
            checks.append({"check_id": spec.id, "module": module, "function": function, "source": source,
                           "kwargs": kwargs, "datasets": datasets})
        data = canonical.jcs({"schema_v": 1, "checks": checks})
        if len(data) > CHECKS_PAYLOAD_MAX_BYTES:
            return _all(entries, "checks_payload_too_large")
        sha = await ctx.blobs.put_bytes(data)
        inputs = ((PAYLOAD_INPUT, sha), *sorted(sha_of.items()))
        timeout = min(86_400, CHECK_WALL_S * len(entries) + 30)
        call = tools.ToolCall(ctx=ctx, args=_ChecksArgs(timeout_s=timeout), call_seq=0, inputs=inputs,
                              show=await runtime.producer_view(ctx, ctx.step.id))
        try:
            body = await sandbox_tools.prepare_kernel(call, _Prep(calls))
        except tools.ToolAttemptEnd:
            return _all(entries, "checks_kernel_unavailable")
        if "skip" in body:
            return _all(entries, "checks_kernel_unavailable")
        call = dataclasses.replace(call, prepared=body)
        inner = sandbox_tools.exec_hooks(call)
        hooks = _Hooks(inner)
        session = f"{ctx.run.run_id}:{ctx.step.id}:{ctx.attempt}:checks"
        seed = step_seed(ctx.plan.pins.seed_root, ctx.step.id)
        mask = ctx.run.data_policy != "local_only"
        request: Json = {"session": session, "code": CHECKS_BOOTSTRAP, "inputs": [list(i) for i in inputs],
                         "timeout_s": timeout, "seed": seed, "mask_pii": mask}

        async def thunk() -> Json:
            client = sandbox_tools._client()
            kernel_id = str(body["kernel"]["kernel_id"])
            try:
                staged = await client.stage(ctx.run.project_id, [s for _, s in inputs])
                if any("size_bytes" not in item for item in staged):
                    raise sandbox_tools.SandboxProtocolError()
                inner.input_bytes = sum(int(item["size_bytes"]) for item in staged)
                execute = ExecuteRequest(
                    session=session, cell_id=hooks.call_key, code=CHECKS_BOOTSTRAP, timeout_s=inner.t, seed=seed,
                    inputs=inputs, mask_pii=mask, show=call.show,  # type: ignore[arg-type]
                    run_id=ctx.run.run_id, step_id=ctx.step.id, attempt=ctx.attempt,
                    collect=(CollectItem(path=_RESULTS, max_bytes=sandbox_tools.COLLECT_ASK_BYTES),))
                inner.execute_sent = True
                response = await client.execute(kernel_id, execute, read_timeout_s=max(inner.wall_left, 0) + 30)
            except SandboxUnavailable as error:
                return {"data": {"refused": "unavailable", "sent": error.sent and inner.execute_sent}}
            except SandboxRefused as error:
                return {"data": {"refused": error.body.code}}
            return {"data": {"response": response.model_dump(mode="json"), "kernel_id": kernel_id}}

        result = await calls.sandbox("checks.kernel", request, thunk, hooks)
        return await self._parse(entries, result, ctx)

    async def _parse(self, entries: Sequence[Any], result: Json, ctx: StepContext) -> tuple[CheckResult, ...]:
        data = result.get("data") if isinstance(result, dict) else None
        raw = data.get("response") if isinstance(data, dict) else None
        if raw is None:
            return _all(entries, "checks_kernel_unavailable")
        try:
            response = ExecuteResponse.model_validate(raw)
        except ValidationError:
            return _all(entries, "checks_output_invalid")
        if response.status in _UNAVAILABLE:
            return _all(entries, "checks_kernel_unavailable")
        if response.status != "ok":
            return _all(entries, "checks_output_invalid")
        try:
            lines = [ln for ln in _text(response.outputs).split("\n") if ln.startswith(_PREFIX)]
            if len(lines) != 1 or len(response.collected) != 1 or response.collected[0].error is not None:
                raise ValueError("line or collected item")
            line = strict_json(lines[0][len(_PREFIX):].encode("utf-8"))
            sha = response.collected[0].sha256
            if not isinstance(line, dict) or set(line) != {"results", "sha256"} or line["sha256"] != sha:
                raise ValueError("line")
            doc = strict_json(await ctx.blobs.get_bytes(sha))                      # type: ignore[arg-type]
            if not isinstance(doc, dict) or set(doc) != {"schema_v", "results"} or doc["schema_v"] != 1:
                raise ValueError("checks.json")
            rows, shown = doc["results"], line["results"]
            if not isinstance(rows, list) or not isinstance(shown, list) or not len(rows) == len(shown) == len(entries):
                raise ValueError("results")
            out = []
            for (spec, _, _), row, head in zip(entries, rows, shown, strict=True):
                one = CheckResult.model_validate(row)
                if one.check_id != spec.id or head != {"check_id": spec.id, "status": one.status}:
                    raise ValueError("result")
                out.append(one)
            return tuple(out)
        except (ValueError, LookupError, RuntimeError, ValidationError, RecursionError, json.JSONDecodeError):
            # BlobNotFound is a LookupError, BlobCorrupt a RuntimeError: any failure to read the output is one named error
            return _all(entries, "checks_output_invalid")
