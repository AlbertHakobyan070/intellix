"""`profiler.profile` and `DataProfile` (docs/contracts/M4b.md section 7; M4-7p).

Contract:
- The models are section 7's, field for field: `ProfileArgs`, `NumericSummary`, `ColumnProfile`, `OutcomeProfile`,
  `ArmsProfile`, `DataProfile`, plus M5b section 7.1's `TargetProfile` and `PresenceProfile` and the six defaulted `DataProfile`
  fields and three `ProfileArgs` fields (`target`, `time_column`, `group_column`) that the `none` layout carries. Those three are
  left out of the cell's args when null, so an M4 profiler cell is byte-identical to before. `ColumnName`, not `NameStr`, types
  every column field (a column name is free text). `DataProfile.model_json_schema()` is `contracts/schemas/data_profile.v1.json`.
- `PROFILE` is the `ToolImpl`; `register()` adds it (M4-7's `production_deps` calls it behind its once-guard: importing
  registers nothing). It runs `sandbox_tools`' machinery: `prepare_profiler` (the kernel), `_ExecHooks` (floor, reservation,
  execution row, events) and `run_cell(..., profiler=True)`.
- **`prepare`** first checks, deterministically from the plan and the pin file (a certain failure never touches the kernel):
  `dataset` names an input of the step (a plan reference arrives resolved to the input's alias, which is mapped back to its
  name), the step declares a `profile.json` output, and the pin file's `allowed` entry for the step's pinned image has a
  `profiler_version` (else `ToolAttemptEnd("error", "profiler_unavailable")`); then it acquires the kernel. The expected
  `profiler` is `dsa_kernel.profile <that version>`.
- **The cell** is the fixed call of section 7 with `sample_rows` read from `profile.pii_sample_rows` at issue. The args enter it
  only as `json.loads(<repr of their JCS text>)`, never as code. The JCS dict is `ProfileArgs` with `dataset` replaced by the
  input's name, plus `image_digest` (the step's pin), because the kernel cannot know its own digest.
- **The body** has the profile JSON as `text`, `written` = the collected `profile.json` under the step's `profile.json` output
  name, and `data` = `run_cell`'s plus `code` (the exact cell) and `expected` (`input`, `sha256`, `image_digest`, `profiler`,
  from the tool, never from the cell).
- **`after`** (pure, on the body): `sandbox_tools.after_exec`'s endings, then a failed cell ends the attempt `error` named by
  the cell's own refusal code (`profile_args`, `clustered_units`, `outcome_type_mismatch`, `outcome_constant`,
  `profile_too_wide`, `profile_unreadable`; the text a cell can set is cut at the code's message), a profile that fails
  `DataProfile` or whose `input`, `sha256`, `image_digest` or `profiler` differs from `expected` (or whose ExecuteResponse
  `image_digest` differs from the pin) ends the attempt `error`.
- A collected profile that cannot be read after a 200 (BlobNotFound/BlobCorrupt) raises `SandboxProtocolError(200)`: the
  reservation is committed estimated and the execution row written (M4b Revision 13, section 5.4).
- `configure(sample_rows=..., pins=...)` injects the setting reader and the pin-file reader (tests); `reset()` undoes it.
"""
from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from typing import Annotated, Any, Literal

from pydantic import Field, ValidationError

from ds_agents.artifacts.cas import BlobCorrupt, BlobNotFound
from ds_agents.config import paths
from ds_agents.plan.canonical import jcs
from ds_agents.plan.ir import (
    ARTIFACT_REF,
    NAME,
    FiniteFloat,
    Frozen,
    ImageDigestStr,
    Json,
    NameStr,
    NonNegInt,
    PosInt,
    Sha256Str,
    UnitFloat,
)
from ds_agents.sandboxd.contract import ImagePinFile, SandboxProtocolError
from ds_agents.tools import registry as tools
from ds_agents.tools import sandbox_tools as st

__all__ = ["ArmsProfile", "ColumnName", "ColumnProfile", "DataProfile", "DtypeFamily", "NumericSummary", "OutcomeProfile",
           "PROFILE", "PROFILE_MAX_COLUMNS", "PresenceProfile", "ProfileArgs", "TargetProfile", "cell_source", "configure",
           "register", "reset"]

PROFILE_MAX_COLUMNS = 2000
TOOL = "profiler.profile"
PIN_FILE = "images.v1.json"
ColumnName = Annotated[str, Field(min_length=1, max_length=256)]
# M4b section 7 says NameStr; a plan reference `$inputs.<name>` reaches the tool as the input's alias (resolve_refs), so an
# alias is accepted too and mapped back to the name in `prepare` (M4b Revision 13)
DatasetRef = Annotated[str, Field(pattern=rf"{NAME}|{ARTIFACT_REF}")]
DtypeFamily = Literal["bool", "int", "float", "decimal", "string", "binary", "date", "time", "timestamp", "duration",
                      "dictionary", "null", "other"]


class ProfileArgs(Frozen):
    dataset: DatasetRef
    outcome_blind: Literal[True] = True
    arm_column: ColumnName | None = None
    unit_column: ColumnName | None = None
    outcome_column: ColumnName | None = None
    value_columns: tuple[ColumnName, ...] | None = None
    declared_outcome_type: Literal["continuous", "ordinal", "binary", "count"] | None = None
    paired: bool | None = None
    target: ColumnName | None = None
    time_column: ColumnName | None = None
    group_column: ColumnName | None = None


class NumericSummary(Frozen):
    q25: FiniteFloat
    q50: FiniteFloat
    q75: FiniteFloat
    mean: FiniteFloat
    std: FiniteFloat | None
    min: FiniteFloat | None = None
    max: FiniteFloat | None = None


class ColumnProfile(Frozen):
    name: Annotated[str, Field(max_length=256)]
    dtype: DtypeFamily
    role: Literal["id", "time", "numeric", "categorical", "text", "bool", "other"]
    n_non_null: NonNegInt
    n_null: NonNegInt
    n_unique: NonNegInt | None
    numeric: NumericSummary | None
    pii: tuple[str, ...] = ()


class OutcomeProfile(Frozen):
    column: ColumnName
    type: Literal["continuous", "ordinal", "binary", "count", "time_to_event"] | None
    skew_severe: bool | None
    min_expected_count: FiniteFloat | None


class ArmsProfile(Frozen):
    column: ColumnName
    k: PosInt
    counts: Annotated[dict[Annotated[str, Field(max_length=64)], NonNegInt], Field(max_length=20)]
    n_min: NonNegInt


class TargetProfile(Frozen):
    column: ColumnName
    type: Literal["binary", "multiclass", "continuous"]
    class_min_share: UnitFloat | None


class PresenceProfile(Frozen):
    present: bool
    column: ColumnName | None


class DataProfile(Frozen):
    schema_v: Literal[1] = 1
    input: NameStr
    sha256: Sha256Str
    media_type: Annotated[str, Field(pattern=r"^[a-z0-9.+-]{1,63}/[a-z0-9.+-]{1,63}$")]
    n_rows: NonNegInt
    columns: Annotated[tuple[ColumnProfile, ...], Field(max_length=PROFILE_MAX_COLUMNS)]
    outcome_blind: Literal[True] = True
    outcome: OutcomeProfile | None = None
    arms: ArmsProfile | None = None
    profiler: Annotated[str, Field(pattern=r"^dsa_kernel\.profile \d+\.\d+\.\d+$")]
    image_digest: ImageDigestStr
    n_features: NonNegInt | None = None
    target: TargetProfile | None = None
    time_index: PresenceProfile | None = None
    groups: PresenceProfile | None = None
    categoricals: dict[Literal["high_cardinality"], bool] | None = None
    text: dict[Literal["count"], NonNegInt] | None = None


# --- wiring -----------------------------------------------------------------------------------------------------------------


async def _pg_sample_rows(conn: Any) -> int:
    cur = await conn.execute("SELECT value FROM core.settings WHERE key = 'profile.pii_sample_rows'")
    row = await cur.fetchone()
    if row is None:
        raise LookupError("setting profile.pii_sample_rows is missing (migration 0046 seeds it)")
    return int(row[0])


def _file_pins() -> ImagePinFile:
    return ImagePinFile.model_validate_json((paths().images / PIN_FILE).read_text(encoding="utf-8"))


_SAMPLE_ROWS: Callable[[Any], Awaitable[int]] = _pg_sample_rows
_PINS: Callable[[], ImagePinFile] = _file_pins


def configure(*, sample_rows: Callable[[Any], Awaitable[int]] | None = None,
              pins: Callable[[], ImagePinFile] | None = None) -> None:
    """Inject the `profile.pii_sample_rows` reader and the pin-file reader (tests)."""
    global _SAMPLE_ROWS, _PINS
    _SAMPLE_ROWS = sample_rows or _SAMPLE_ROWS
    _PINS = pins or _PINS


def reset() -> None:
    global _SAMPLE_ROWS, _PINS
    _SAMPLE_ROWS, _PINS = _pg_sample_rows, _file_pins


# --- the fixed cell ---------------------------------------------------------------------------------------------------------


def cell_source(dataset: str, cell_args: dict[str, Json], sample_rows: int) -> str:
    """Section 7's cell. `dataset` is an input name (NAME-shaped) and `sample_rows` an int, so only the args are free text, and
    they enter as the `repr` of a str literal that `json.loads` parses."""
    if re.fullmatch(NAME, dataset) is None:
        raise ValueError("cell_source: dataset must be an input name")
    return ("from dsa_kernel.profile import profile\nimport json\n"
            f"profile(DSA_INPUTS[{dataset!r}], out=DSA_OUT / \"profile.json\", sample_rows={int(sample_rows)}, "
            f"args=json.loads({jcs(cell_args).decode('utf-8')!r}))")


# --- prepare ----------------------------------------------------------------------------------------------------------------


def _dataset_name(call: tools.ToolCall) -> str:
    dataset = call.args.dataset                                               # type: ignore[attr-defined]
    names = dict(call.inputs)
    if dataset in names:
        return dataset
    if re.fullmatch(ARTIFACT_REF, dataset):
        from ds_agents.engine.runtime import resolve_inputs
        bound = resolve_inputs(call.ctx)
        for binding in call.ctx.step.inputs:
            hit = bound.get(binding.source)
            if hit is not None and hit.alias == dataset and binding.name in names:
                return binding.name
    raise tools.ToolAttemptEnd("error", "bad_args: profiler.profile: dataset is not an input of the step")


def _profiler_version(image_id: str) -> str | None:
    try:
        entry = _PINS().images.get(st.IMAGE)
    except (OSError, ValueError):
        raise tools.ToolAttemptEnd("error", "profiler_unavailable: the image pin file is unreadable") from None
    hit = next((a for a in entry.allowed if a.id == image_id), None) if entry is not None else None
    return None if hit is None else hit.profiler_version


async def _prepare(call: tools.ToolCall, prep: tools.Prepare) -> Json:
    ctx = call.ctx
    name = _dataset_name(call)                                    # deterministic refusals first: no kernel for a certain failure
    outputs = [o.name for o in ctx.step.outputs if o.kind == "profile.json"]
    if not outputs:
        raise tools.ToolAttemptEnd("error", "profile_args: the step declares no profile.json output")
    version = _profiler_version(dict(ctx.plan.pins.images)[st.IMAGE])
    if version is None:
        raise tools.ToolAttemptEnd("error", "profiler_unavailable")
    ready = await st.prepare_profiler(call, prep)                 # never a skip: a tool step has no model to repair it
    assert isinstance(ready, dict)
    return {**ready, "dataset": name, "output": outputs[0], "profiler": f"dsa_kernel.profile {version}"}


# --- the execute ------------------------------------------------------------------------------------------------------------


class _ProfilerHooks(st._ExecHooks):
    """`_ExecHooks` that also reads `profile.pii_sample_rows` at issue."""

    def __init__(self, call: tools.ToolCall) -> None:
        super().__init__(call)
        self.sample_rows = 0
        self.ran: Json | None = None                                          # a 200's body whose profile file was unreadable

    async def on_issue(self, conn: Any, spec: Any, issue: int) -> None:
        self.sample_rows = await _SAMPLE_ROWS(conn)                           # before the reservation: a failure leaks nothing
        await super().on_issue(conn, spec, issue)

    async def on_error(self, conn: Any, spec: Any, issue: int, exc: Exception) -> None:
        await super().on_error(conn, spec, issue, exc)                        # commits the reservation estimated after a 200
        if self.ran is None or not isinstance(exc, SandboxProtocolError):
            return
        r = st.ExecuteResponse.model_validate(self.ran["response"])           # the execution row a 200 owes (Revision 13)
        await st._store().insert_execution(conn, {
            "call_key": spec.call_key, "run_id": spec.run_id, "revision": spec.revision, "step_id": spec.step_id,
            "attempt": spec.attempt, "kernel_id": str(self.ran["kernel_id"]), "profile": r.profile,
            "image_digest": r.image_digest, "status": r.status, "duration_ms": r.duration_ms, "queued_ms": r.queued_ms,
            "cpu_s": r.cpu_s, "cpu_s_between": r.cpu_s_between, "cpu_contended": r.cpu_contended, "mem_peak": r.mem_peak,
            "mem_need_peak": r.mem_need_peak, "mem_need_start": r.mem_need_start, "oom_killed": r.oom_killed,
            "oom_cause": r.oom_cause, "disk_write_bytes": r.disk_write_bytes,
            "disk_write_bytes_between": r.disk_write_bytes_between,
            "prev_execute": r.prev_execute.model_dump(mode="json") if r.prev_execute else None, "kernel_seq": r.kernel_seq,
            "input_bytes": self.input_bytes, "inputs": [list(i) for i in sorted(self.call.inputs)]})


def _hooks(call: tools.ToolCall) -> _ProfilerHooks:
    return _ProfilerHooks(call)


async def _run(call: tools.ToolCall) -> tools.ToolOutput:
    hooks, ctx, prepared = call.hooks, call.ctx, call.prepared
    if not isinstance(hooks, _ProfilerHooks) or not isinstance(prepared, dict):
        raise RuntimeError("profiler.profile runs after its own prepare and hooks")
    name, output = str(prepared["dataset"]), str(prepared["output"])
    pin = dict(ctx.plan.pins.images)[st.IMAGE]
    dumped = call.args.model_dump(mode="json")                                                    # type: ignore[attr-defined]
    ml = ("target", "time_column", "group_column")                    # M5-7p: absent when null, M4 cells stay byte-identical
    cell_args = {**{k: v for k, v in dumped.items() if k not in ml or v is not None}, "dataset": name, "image_digest": pin}
    code = cell_source(name, cell_args, hooks.sample_rows)
    # the one caller allowed to collect this kind (Collect refuses it by validation)
    collect = (st.Collect.model_construct(name=output, path="profile.json", kind="profile.json", media_type="application/json"),)
    out = await st.run_cell(call, code=code, collect=collect, profiler=True)
    if not isinstance(out.data, dict) or "response" not in out.data:
        return out                                                            # a refused body; `after` maps it
    text = out.text
    if out.written:
        try:
            raw = await ctx.blobs.get_bytes(out.written[0].sha256)
        except (BlobNotFound, BlobCorrupt):
            # the cell ran (a 200 collected the file) but its result is unreadable: settle like a 200 that failed the model
            # check, the reservation committed estimated (M4b Revision 13, section 5.4)
            hooks.ran = out.data
            raise SandboxProtocolError(200) from None
        text = raw.decode("utf-8", errors="replace")
    expected = {"input": name, "sha256": dict(call.inputs)[name], "image_digest": pin, "profiler": str(prepared["profiler"])}
    return tools.ToolOutput(text=text, data={**out.data, "code": code, "expected": expected}, written=out.written)


_CELL_CODES = re.compile(
    r"^(profile_args|clustered_units|outcome_type_mismatch|outcome_constant|profile_too_wide|profile_unreadable)\b")


def _after(body: Json) -> None:
    st.after_exec(body)                                                       # timeout, oom, lost, refused, input_missing
    data = body.get("data") if isinstance(body, dict) else None
    response = data.get("response") if isinstance(data, dict) else None
    if not isinstance(data, dict) or not isinstance(response, dict):
        return
    status = response.get("status")
    if status != "ok":
        evalue = str((response.get("error") or {}).get("evalue", ""))
        code = _CELL_CODES.match(evalue)
        if code is None:
            raise tools.ToolAttemptEnd("error", f"profile_cell_{status}")
        named = code.group(1)
        raise tools.ToolAttemptEnd("error", named if named == "profile_too_wide" else evalue.splitlines()[0][:300])
    expected = data["expected"]
    if response.get("image_digest") != expected["image_digest"]:
        raise tools.ToolAttemptEnd("error", "profile_provenance: image_digest")
    if not body.get("written"):
        raise tools.ToolAttemptEnd("error", "profile_missing: profile.json was not collected")
    try:
        profile = DataProfile.model_validate_json(str(body["text"]))
    except ValidationError as error:
        first = error.errors()[0]
        where = ".".join(str(part) for part in first["loc"])
        raise tools.ToolAttemptEnd("error", f"profile_invalid: {where}: {first['type']}"[:300]) from None
    for field in ("input", "sha256", "image_digest", "profiler"):
        if getattr(profile, field) != expected[field]:
            raise tools.ToolAttemptEnd("error", f"profile_provenance: {field}")


PROFILE = tools.ToolImpl(TOOL, ProfileArgs, _run, hooks=_hooks, after=_after, prepare=_prepare)


def register() -> None:
    tools.register(PROFILE)
