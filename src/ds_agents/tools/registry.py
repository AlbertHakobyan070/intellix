"""Tool declarations, implementations and the grant check (docs/contracts/M3b.md section 5; M3b-D4 to D6).

Contract:
- `DECLARED` is every tool of `plan/policy.v1.json`'s `tool_levels`, in its order (first match wins), with its level, kind, reach
  (`forwards_to`, required: "none", "cloud", "shared_vault" or "provider:<id>") and `data_derived` (its result can carry project
  rows, so the egress filter applies). `declaration(tool)` is the first row whose fnmatchcase pattern matches. A test keeps
  `policy_rows()` and the JSON equal.
- `register(impl)` adds an implementation (twice raises ValueError); `implementation(tool)` finds it by TOOL_NAME. A declared tool
  with no implementation answers `not_implemented` until its milestone registers one.
- M4b (docs/contracts/M4b.md section 4) adds the seam the sandbox tools use: `ToolImpl.hooks`, `.after` and `.prepare`, the
  `Prepare` protocol, the extra `ToolCall` fields (`inputs`, `hooks`, `prepared`, `call_key`, and `show`, the step attempt's
  `ShowLimits` that the runtime computes once, M4a Revision 17) and `ToolAttemptEnd`, which `after` or `prepare` raises to end
  the attempt with a failure. The runtime (M4-5a) chains them; nothing here calls them.
- `check_call` is pure apart from reading the environment's secret values for the bad_args message (B-89): it returns the
  declaration, the implementation and the validated arguments, or the first `Refusal` (section 5.3). The reach of
  `provider:<p>` is decided from the run's pinned engines snapshot (`engines.providers`), never a live registry (L-34): a
  provider that is absent there counts as cloud. Under `local_only` that reach reads the provider's `retrieval_locality` (else its
  `locality`), because a retrieval request is not a prompt (M6 §10.2, M6-D12); `_provider_is_local`, which generation uses, is
  unchanged. `ToolCall.results` (M6 §3.7) is the read-only map of the attempt's earlier ok tool bodies, by call_seq, as journaled.
"""
from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from typing import TYPE_CHECKING, Any, Literal, Protocol

from pydantic import BaseModel, ValidationError

from ds_agents.plan.ir import TOOL_NAME, SideEffect
from ds_agents.redact import scrub_text

if TYPE_CHECKING:
    from ds_agents.engine.program import StepContext
    from ds_agents.engine.protocol import Call
    from ds_agents.engine.substrate import CallHooks
    from ds_agents.events.models import OutputEntry
    from ds_agents.plan.catalogue import Catalogue
    from ds_agents.plan.ir import DataPolicy, Json, Step
    from ds_agents.sandboxd.contract import ShowLimits

__all__ = ["DECLARED", "Prepare", "Reach", "Refusal", "ToolAttemptEnd", "ToolCall", "ToolDecl", "ToolImpl", "ToolOutput",
           "check_call", "declaration", "implementation", "policy_rows", "register"]

Reach = str  # "none" | "cloud" | "shared_vault" | "provider:<id>"; required (M3b-D6)
_LEVELS = ("L0", "L1", "L2", "L3", "L4")


@dataclass(frozen=True)
class ToolDecl:
    pattern: str                # a fnmatchcase pattern, as policy.v1.json's rows: "sandbox.exec.*"
    level: SideEffect
    kind: Literal["tool", "sandbox", "knowledge"]
    forwards_to: Reach
    data_derived: bool          # its result can carry project rows: the egress filter applies (M3b-D7)


@dataclass(frozen=True)
class ToolCall:
    ctx: StepContext
    args: BaseModel
    call_seq: int
    catalogue: Catalogue | None = None      # the run's content, for `tables.evaluate` (additive to the contract's three fields)
    inputs: tuple[tuple[str, str], ...] = ()    # (input name, sha256) the step's inputs resolve to (M3b section 6.1)
    hooks: CallHooks | None = None          # the object `ToolImpl.hooks` returned, so the thunk reads what its hooks learned
    prepared: Json | None = None            # what `prepare` returned
    call_key: str = ""                      # the tool's own durable call's key (ADR-0011), 64 hex
    show: ShowLimits | None = None          # the step attempt's limits (M4a Revision 17); every execute sends exactly these
    results: Mapping[int, Json] = field(default_factory=dict)   # the bodies of this attempt's ok tool calls by call_seq, as
                                                                # journaled (M6 §3.7); a read-only view of the earlier calls


@dataclass(frozen=True)
class ToolOutput:
    text: str                   # what the model reads, before filter and digest
    data: Json = None           # optional structured result, journaled with the text
    written: tuple[OutputEntry, ...] = ()   # artifact.write's
    warnings: tuple[tuple[str, str], ...] = ()   # (check_id, detail): the runtime appends each as a named check.warn


class Prepare(Protocol):
    async def call(self, name: str, request: Json, thunk: Callable[[], Awaitable[Json]], hooks: CallHooks | None) -> Json:
        """One durable call of kind "sandbox", L1, at the step's next call_seq: journaled, re-driven, replayed like any call."""
        ...


class ToolAttemptEnd(Exception):
    """Ends the attempt: `StepResult("failed", AttemptError(failure, message))`. Raised by `ToolImpl.after`, or by `prepare` after
    one of its calls returned (recorded or fresh), so a re-drive reaches the same outcome."""

    def __init__(self, failure: Literal["timeout", "oom", "transient", "error"], message: str) -> None:
        super().__init__(message)
        self.failure = failure
        self.message = message


@dataclass(frozen=True)
class ToolImpl:
    name: str                   # TOOL_NAME
    args_model: type[BaseModel] # extra="forbid"
    run: Callable[[ToolCall], Awaitable[ToolOutput]]
    hooks: Callable[[ToolCall], CallHooks] | None = None    # chained inside the runtime's `_Hooks` (its `inner` chain)
    after: Callable[[Json], None] | None = None             # pure; may raise ToolAttemptEnd; runs on the body after durable_call
    prepare: Callable[[ToolCall, Prepare], Awaitable[Json]] | None = None   # before the tool's own call (M4b section 5.2)


def _d(pattern: str, level: SideEffect, *, kind: Literal["tool", "sandbox", "knowledge"] = "tool", reach: Reach = "none",
       rows: bool = False) -> ToolDecl:
    return ToolDecl(pattern, level, kind, reach, rows)


DECLARED: tuple[ToolDecl, ...] = (                    # policy.v1.json's tool_levels, in its order; reaches are M3a section 4.2's
    _d("artifact.read", "L0", rows=True),
    _d("catalog.search", "L0"),
    _d("noetrix.search", "L0", kind="knowledge", reach="provider:noetrix"),
    _d("noetrix.evidence_pack", "L0", kind="knowledge", reach="provider:noetrix"),
    _d("noetrix.chunk", "L0", kind="knowledge", reach="provider:noetrix"),
    _d("checks.run", "L0"),
    _d("math.verify", "L0"),
    _d("method.choose", "L0"),
    _d("memory.search", "L0"),
    _d("ask_owner", "L0"),
    _d("knowledge.ask", "L0", kind="knowledge"),
    _d("evidence.lookup", "L0", rows=True),
    _d("prereg.deviate", "L0"),
    _d("sandbox.exec", "L1", kind="sandbox", rows=True),
    _d("sandbox.exec.*", "L1", kind="sandbox", rows=True),
    _d("artifact.write", "L1"),
    _d("lake.write_table", "L1"),
    _d("report.render", "L1"),
    _d("mlflow.mirror", "L1"),
    _d("evidence.write", "L1"),
    _d("profiler.profile", "L1", rows=True),
    _d("tables.evaluate", "L1"),
    _d("web.search", "L2", reach="cloud"),               # D17: the internet is cloud
    _d("web.fetch", "L2", reach="cloud"),
    _d("data.fetch_url", "L2", reach="cloud", rows=True),
    _d("data.api_pull", "L2", reach="cloud", rows=True),
    _d("data.sql_read", "L2", rows=True),
    _d("argus.research", "L2", reach="cloud"),
    _d("image.build", "L2"),
    _d("data.sql_write", "L3"),
    _d("vault.ingest", "L3", reach="shared_vault"),
    _d("git.push", "L3"),
    _d("dashboard.publish", "L3"),
    _d("artifact.delete", "L4"),
    _d("lake.drop", "L4"),
    _d("data.sql_ddl_drop", "L4"),
)

_IMPLS: dict[str, ToolImpl] = {}


def declaration(tool: str) -> ToolDecl | None:
    return next((d for d in DECLARED if fnmatchcase(tool, d.pattern)), None)


def register(impl: ToolImpl) -> None:
    if re.fullmatch(TOOL_NAME, impl.name) is None:
        raise ValueError(f"{impl.name!r} is not a TOOL_NAME")
    if impl.name in _IMPLS:
        raise ValueError(f"tool {impl.name} is already registered")
    _IMPLS[impl.name] = impl


def implementation(tool: str) -> ToolImpl | None:
    return _IMPLS.get(tool)


def policy_rows() -> tuple[tuple[tuple[str, SideEffect], ...], tuple[tuple[str, str], ...]]:
    """(tool_levels, tool_forwards_to): what `PolicyContext` would hold."""
    return (tuple((d.pattern, d.level) for d in DECLARED),
            tuple((d.pattern, d.forwards_to) for d in DECLARED if d.forwards_to != "none"))


@dataclass(frozen=True)
class Refusal:
    code: str     # ToolRefusedEvent.code
    message: str  # names the tool and the rule, no secrets


def _provider_is_local(engines: Any, provider: str) -> bool:
    providers: Mapping[str, Any] = getattr(engines, "providers", None) or {}
    spec = providers.get(provider)
    return spec is not None and getattr(spec, "locality", None) == "local"


def _retrieval_is_local(engines: Any, provider: str) -> bool:
    """M6 §10.2: a retrieval request's locality; `retrieval_locality` when the spec sets it, else `locality`. Absent is cloud."""
    providers: Mapping[str, Any] = getattr(engines, "providers", None) or {}
    spec = providers.get(provider)
    return spec is not None and (getattr(spec, "retrieval_locality", None) or getattr(spec, "locality", None)) == "local"


def check_call(call: Call, step: Step, engines: Any, data_policy: DataPolicy) -> tuple[ToolDecl, ToolImpl, BaseModel] | Refusal:
    """First failure wins (section 5.3): unknown_tool, not_implemented, not_granted, level_above_grant, level_above_step,
    local_only, bad_args."""
    tool = call.tool
    decl = declaration(tool)
    if decl is None:
        return Refusal("unknown_tool", f"tool {tool}: no declaration")
    impl = implementation(tool)
    if impl is None:
        return Refusal("not_implemented", f"tool {tool}: not implemented until its milestone registers it")
    grant = next((g for g in step.tools if fnmatchcase(tool, g.name)), None)
    if grant is None:
        return Refusal("not_granted", f"tool {tool}: step {step.id} has no grant for it")
    if _LEVELS.index(decl.level) > _LEVELS.index(grant.level):
        return Refusal("level_above_grant", f"tool {tool}: level {decl.level} is above its grant {grant.level}")
    if _LEVELS.index(decl.level) > _LEVELS.index(step.side_effect_max):
        return Refusal("level_above_step", f"tool {tool}: level {decl.level} is above the step's {step.side_effect_max}")
    if data_policy == "local_only":
        reach = decl.forwards_to
        provider = reach.removeprefix("provider:") if reach.startswith("provider:") else None
        if reach in ("cloud", "shared_vault") or (provider is not None and not _retrieval_is_local(engines, provider)):
            return Refusal("local_only", f"tool {tool}: reaches {reach}, which data_policy local_only refuses")
    try:
        args = impl.args_model.model_validate(call.args)
    except ValidationError as error:
        first = error.errors()[0]
        where = ".".join(str(part) for part in first["loc"]) or "args"
        # B-89: `loc` can name a key the model wrote, a secret among them, so the message is scrubbed (the environment's secret
        # values and the patterns) before it is cut to 300: no secret is left half-matched, and `tool.refused` holds none
        return Refusal("bad_args", scrub_text(f"tool {tool}: {where}: {first['msg']}")[:300])
    return decl, impl, args
