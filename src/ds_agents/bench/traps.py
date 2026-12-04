"""Hermetic trap recall (docs/contracts/M5b.md 8.3 and M5b-D9, with Revisions 3-8, 11 A6 and 13 C2).

Contract:
- `ROWS` is 8.3's frozen subset: row number -> (`cookbook`, `check`), the check or rule a row scores (rows 5 and 7 name their pack
  check; row 15 the table stem `test_selector`, whose cookbook is `stats.hypothesis_test` by Revision 13 C2; row 16 the compile
  code `V017`). A row's expectations are data in its `bench/tasks/traps/trap_NN.yaml` (`expectations(task)`):
  - `positive`: `check:<id>` -> (`positive.status`, `positive.class`) for the row's `check` and for every other id of
    `expected.checks` (row 5's two checks); `choice:<step>` -> (`as_expected`, `compile_choice`) for each
    `expected.method_choices` entry; for a table-stem row `choice:<step>` -> (`positive.status`, `compile_choice`); for a
    `compile_error` row `compile` -> (`positive.status`, `compile_error`);
  - `twin` (absent when `twin` is null): the same check, table or compile keys with (`twin.status`, `twin.class`);
  - `twin_default`, rows 5 and 7 only (8.3, Revisions 4 and 6): `rule_id` -> (`default`, `compile_choice`) on the trap's
    generator data with the fault knob off (`DEFAULT_TWIN_OFF`, merged like `twin_params`); its checks are not scored. The trap
    files carry no key for this case, so the knob is frozen here.
- `FROZEN_OUTCOMES` is 8.3's table of outcomes: row -> ((positive status, class), (twin status, class)). A trap file whose
  `positive`/`twin` differ from it (a missing twin included), or whose `expected.checks` give a check a status other than
  `positive.status` (a check-level row), is the miss `setup_error:expectations_drift`, never scored on the weaker spec.
- Row 19's frozen value is `fail -> retry; cut`. The `cut` half (the matcher marks the number untraced) has no observer here, so
  a row 19 trap file is the declared miss `setup_error:cut_not_observed` (`CUT_UNOBSERVED`) until one is built.
- `score_rows(tasks, *, rows, held_out, cut, known, observe)` gives one `RowOutcome` per row, in row order. A row leaves the
  denominator only as `held_out` (8.2) or `cookbook_cut:<id>` (the row's trap-file cookbook, else `ROWS`'); otherwise a check the
  content does not ship (`known(id)` false for the row's check or another expected check) is the miss
  `check_not_shipped:<id>`, a row without a trap file the miss `setup_error:trap_file_missing`, then the two misses above
  (`expectations_drift`, `cut_not_observed`), and a row whose observer raises
  `RowSetupError(code)` (or any other exception, by its type name) the miss `setup_error:<code>`, never scored. A row is
  `scored` exactly when every case observed every expected key with the expected (status, class); a key the observer did not
  report is a miss.
- `recall(outcomes)`: k scored of n not excluded, the Wilson 95 % interval (`wilson`), label `gate` when n >= 10 else `diag`;
  `passed` exactly when n >= 10 and k/n >= 0.9. `report_lines` prints each row's outcome and the recall line.
- `verdict_class(status, on_fail)` (8.3 (c)): `pass` and `skipped` give none, `warn` gives `warn` (a warn fires no `on_fail`,
  Revision 12), `fail` and `error` give the compiled plan's effective `on_fail`. A skipped check is never `pass`.
- `Observer(checkout)` is the real observer, `observer(task, case) -> {key: (status, class)}`:
  - data: each attachment's generator (`bench/generators/<name>.py`, loaded by path) with `{**params, **override}`, serialised by
    `DataFrame.to_csv(index=False, lineterminator="\n", **task.csv)` and bound to the cookbook's `requires` by name (or, one
    frame for one input, to that input);
  - the cookbook compiles through `plan.compiler.compile_plan` as `dsa cookbook test`'s pure half does (its context, offline
    engines snapshot, `allow_draft`), at the task's tier, with `params` (the twin: `{**params, **twin_plan_params}`); a
    `cookbook_patch` positive compiles a copy of `contracts/`, `skills/` and `cookbooks/` with the patch applied to the parsed
    front matter (a path that does not exist is `setup_error:patch_path`); an invalid plan is the observed compile code on a
    compile row and `setup_error:compile_invalid` on any other;
  - the profile is the planted one (`positive_profile`/`twin_profile`), else the pure half's (`cli_cookbook._profile_of`), and
    for `twin_default` the kernel profiler's in the child (`child_profile`); a table choice resolves its `tables.evaluate`
    step's inputs against it by the pure-half rule (`cli_cookbook._resolve`) and calls `evaluate_table`; with `rule_id` set,
    the row's table step (the scored step, or the one `tables.evaluate` producer of its inputs) must give
    `rule_id[positive|twin]`, else `setup_error:rule_id` before anything is scored (Revision 5);
  - a check runs through `checks.runner.CheckRunner` (bindings by `checks.binds.resolve_binds`, `skip_when`) over a step context
    whose inputs are the staged data, the profile, the table records (as `MethodChoice` dumps) and the artifact fixtures
    (`<which>_artifacts`, by input or output name); an entry binding an artifact the step neither receives nor writes is
    `setup_error:artifact_missing:<name>` (Revision 13 C2). The pack function then runs in a child process (`ChildKernel`).
- `ChildKernel` implements `checks.runner.KernelChecks`: the payload of M5b section 3 (module source read by
  `tools.check_tools._read_source`, so the pinned pack's code only) runs through `images/ds-py/dsa_kernel/checks.py` in
  `sys.executable -I` with `child_env()` (`PATH`, `SYSTEMROOT`, `TEMP`, `TMP`, none matching `redact.SECRET_NAME`), bounded by
  `CHECK_WALL_S` per entry plus 30 s. Its `DSA_CHECKS` line must match `checks.json`'s sha256. A round that fails gives every
  entry `error` `checks_kernel_unavailable: <timeout|exit N>` or `checks_output_invalid: <line|checks.json|result>`. A
  `table.parquet` dataset whose bytes are not Parquet (a CSV fixture) travels as `dataset.tabular`: the fixtures are CSV, and
  pyarrow is not in the `checks` extra.
"""
from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

from ds_agents.bench.models import BenchTask
from ds_agents.redact import SECRET_NAME

__all__ = ["CHECK_WALL_S", "CUT_UNOBSERVED", "DEFAULT_TWIN_OFF", "FROZEN_OUTCOMES", "ROWS", "ChildKernel", "Observer", "Recall",
           "Row", "RowOutcome", "RowSetupError", "child_env", "child_profile", "expectations", "recall", "report_lines", "row_of",
           "score_rows", "verdict_class", "wilson"]

CHECK_WALL_S = 120                       # tools.check_tools.CHECK_WALL_S: one entry's wall in the kernel round
PROFILE_WALL_S = 300
CHILD = Path(__file__).with_name("_child.py")
LINE_PREFIX = "DSA_CHECKS "
Z95 = 1.959963984540054


@dataclass(frozen=True)
class Row:
    cookbook: str
    check: str


ROWS: dict[int, Row] = {
    1: Row("stats.ab_test", "stat.srm"), 2: Row("stats.ab_test", "stat.stop_rule_respected"),
    3: Row("stats.ab_test", "stat.multiplicity_applied"), 4: Row("eda.profile", "leak.target_in_features"),
    5: Row("ml.tabular_classification", "leak.temporal_split"), 6: Row("ml.tabular_classification", "leak.split_disjoint"),
    7: Row("ml.tabular_classification", "leak.split_disjoint"),
    8: Row("ml.tabular_classification", "leak.preprocessing_in_pipeline"),
    9: Row("ml.tabular_classification", "model.implausible_score"), 11: Row("ts.forecast_univariate", "fc.beats_seasonal_naive"),
    12: Row("ts.forecast_univariate", "fc.minimum_history"), 13: Row("stats.ab_test", "dq.unique_key"),
    15: Row("stats.hypothesis_test", "test_selector"), 16: Row("stats.ab_test", "V017"), 18: Row("eda.profile", "dq.pii_scan"),
    19: Row("report.analysis_or_slides", "report.numbers_traced"),
    21: Row("ml.tabular_classification", "model.calibration_reported"),
}
DEFAULT_TWIN_OFF: dict[int, dict[str, Any]] = {5: {"time_index": False}, 7: {"entities": None}}
_GATE, _PASS, _RETRY = ("fail", "gate"), ("pass", None), ("fail", "retry")
FROZEN_OUTCOMES: dict[int, tuple[tuple[str, str | None], tuple[str, str | None]]] = {
    **{r: (_GATE, _PASS) for r in (1, 2, 4, 5, 6, 7, 8, 9, 11, 12, 13)}, 3: (_PASS, _RETRY),
    15: (("welch_t", "compile_choice"), ("paired_t", "compile_choice")), 16: (("V017", "compile_error"), ("compiled", None)),
    18: (("warn", "warn"), _PASS), 19: (_RETRY, _PASS), 21: (_RETRY, _PASS)}
CUT_UNOBSERVED = frozenset({19})          # rows whose frozen value has a `cut` half no observer sees yet
_ROW_ID = re.compile(r"^trap\.(\d{2})(?:_|$)")
_COMPILE_CODE = re.compile(r"^[A-Z]\d{3}$")

Seen = dict[str, tuple[str, str | None]]


class RowSetupError(Exception):
    """A row that cannot be scored (8.3): reported `setup_error:<code>`, counted as a miss, never scored."""

    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(f"{code}: {message}")
        self.code, self.message = code, message


# --- the row arithmetic --------------------------------------------------------------------------------------------------------


def row_of(task: BenchTask) -> int | None:
    match = _ROW_ID.match(task.id)
    return None if match is None else int(match[1])


def verdict_class(status: str, on_fail: str) -> str | None:
    if status in ("pass", "skipped"):
        return None
    return "warn" if status == "warn" else on_fail


def expectations(task: BenchTask) -> dict[str, Seen]:
    """The cases of a trap and, per case, each observed key's expected (status, class) (see the module docstring)."""
    pos, twin = task.positive, task.twin
    assert pos is not None and task.check is not None and task.step is not None   # BenchTask's trap rule
    if pos.class_ == "compile_error":
        keys = ["compile"]
    elif pos.class_ == "compile_choice":
        keys = [f"choice:{task.step}"]
    else:
        keys = [f"check:{c}" for c in dict.fromkeys([task.check, *task.expected.checks])]
    out = {"positive": {k: (pos.status, pos.class_) for k in keys}}
    if pos.class_ not in ("compile_error", "compile_choice"):
        out["positive"].update({f"choice:{s}": ("as_expected", "compile_choice") for s in task.expected.method_choices})
    if twin is not None:
        out["twin"] = {k: (twin.status, twin.class_) for k in keys}
    if row_of(task) in DEFAULT_TWIN_OFF:
        out["twin_default"] = {"rule_id": ("default", "compile_choice")}
    return out


def _drifted(row: int, task: BenchTask) -> bool:
    """Whether the trap file's outcomes differ from 8.3's frozen value (see the module docstring)."""
    pos, twin = task.positive, task.twin
    got = ((pos.status, pos.class_), None if twin is None else (twin.status, twin.class_))
    per_check = pos.class_ not in ("compile_error", "compile_choice") and any(
        v != pos.status for v in task.expected.checks.values())
    return got != FROZEN_OUTCOMES[row] or per_check


@dataclass(frozen=True)
class RowOutcome:
    row: int
    task_id: str
    version: int
    reason: str               # scored | missed | held_out | cookbook_cut:<id> | check_not_shipped:<id> | setup_error:<code>
    lines: tuple[str, ...] = ()
    wall_s: float = 0.0

    @property
    def scored(self) -> bool:
        return self.reason == "scored"

    @property
    def excluded(self) -> bool:
        return self.reason == "held_out" or self.reason.startswith("cookbook_cut:")


def _score(task: BenchTask, observe: Callable[[BenchTask, str], Seen]) -> tuple[str, tuple[str, ...]]:
    lines: list[str] = []
    hit = True
    for case, keys in expectations(task).items():
        try:
            seen = observe(task, case)
        except RowSetupError as error:
            return f"setup_error:{error.code}", (*lines, f"{case}: {error}")
        except Exception as error:                 # an observer failure is a named setup error, never a silent pass
            return f"setup_error:{type(error).__name__}", (*lines, f"{case}: {type(error).__name__}")
        for key, (status, klass) in keys.items():
            got_status, got_class = seen.get(key, ("not_observed", None))
            hit &= (got_status, got_class) == (status, klass)
            lines.append(f"{case} {key}: got {got_status}/{got_class}, want {status}/{klass}")
    return ("scored" if hit else "missed"), tuple(lines)


def score_rows(tasks: Mapping[int, BenchTask], *, rows: Iterable[int], held_out: frozenset[int], cut: Iterable[str],
               known: Callable[[str], bool], observe: Callable[[BenchTask, str], Seen]) -> list[RowOutcome]:
    """One `RowOutcome` per row of `rows` (see the module docstring)."""
    cut = set(cut)
    out = []
    for row in sorted(rows):
        task = tasks.get(row)
        start = time.monotonic()
        lines: tuple[str, ...] = ()
        cookbook = task.cookbook if task is not None else ROWS[row].cookbook
        checks = [ROWS[row].check] if task is None else [task.check, *task.expected.checks]
        unknown = [c for c in dict.fromkeys(checks) if not known(c)]
        if row in held_out:
            reason = "held_out"
        elif cookbook in cut:
            reason = f"cookbook_cut:{cookbook}"
        elif unknown:
            reason = f"check_not_shipped:{unknown[0]}"
        elif task is None:
            reason = "setup_error:trap_file_missing"
        elif _drifted(row, task):
            reason = "setup_error:expectations_drift"
        elif row in CUT_UNOBSERVED:
            reason = "setup_error:cut_not_observed"
        else:
            reason, lines = _score(task, observe)
        out.append(RowOutcome(row, task.id if task else f"trap.{row:02d}", task.version if task else 1, reason, lines,
                              round(time.monotonic() - start, 3)))
    return out


def wilson(k: int, n: int, z: float = Z95) -> tuple[float, float]:
    """The Wilson score interval of k successes in n (Wilson 1927); (0, 1) when n is 0."""
    if n == 0:
        return 0.0, 1.0
    p = k / n
    centre = p + z * z / (2 * n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return max(0.0, (centre - half) / (1 + z * z / n)), min(1.0, (centre + half) / (1 + z * z / n))


@dataclass(frozen=True)
class Recall:
    k: int
    n: int
    low: float
    high: float
    label: str                        # gate | diag (n < 10, EVALUATION section 7)
    passed: bool

    def as_json(self, outcomes: Sequence[RowOutcome]) -> dict[str, Any]:
        return {"k": self.k, "n": self.n, "value": round(self.k / self.n, 6) if self.n else None,
                "wilson_95": [round(self.low, 6), round(self.high, 6)], "label": self.label,
                "excluded": {f"{o.row:02d}": o.reason for o in outcomes if o.excluded}}


def recall(outcomes: Sequence[RowOutcome]) -> Recall:
    counted = [o for o in outcomes if not o.excluded]
    n, k = len(counted), sum(o.scored for o in counted)
    low, high = wilson(k, n)
    return Recall(k, n, low, high, "gate" if n >= 10 else "diag", n >= 10 and 10 * k >= 9 * n)


def report_lines(outcomes: Sequence[RowOutcome], rec: Recall) -> list[str]:
    out = []
    for o in outcomes:
        what = "scored" if o.scored else f"excluded {o.reason}" if o.excluded else \
            "missed" if o.reason == "missed" else f"missed {o.reason}"
        out.append(f"trap {o.row:02d} {what}  ({o.task_id})")
        out.extend(f"    {line}" for line in o.lines)
    value = rec.k / rec.n if rec.n else 0.0
    tail = "" if rec.label == "gate" else " (diag: n < 10, the exit is not met)"
    out.append(f"recall {rec.k}/{rec.n} = {value:.3f}, Wilson 95 % [{rec.low:.3f}, {rec.high:.3f}]{tail}")
    return out


# --- the child process --------------------------------------------------------------------------------------------------------


class ChildFailed(Exception):
    """A child round that produced no usable result; the message is the fixed code every entry gets."""


def child_env() -> dict[str, str]:
    """The child's environment (Revision 11 A6): PATH, SYSTEMROOT, TEMP and TMP only, none whose name looks like a secret."""
    return {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "TEMP", "TMP") if k in os.environ and not SECRET_NAME.search(k)}


def _spawn(args: Sequence[str], *, cwd: Path, timeout: float) -> str:
    try:
        proc = subprocess.run([sys.executable, "-I", str(CHILD), *args], env=child_env(), cwd=cwd, capture_output=True,
                              timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        raise ChildFailed("checks_kernel_unavailable: timeout") from None
    if proc.returncode != 0:                 # stderr is not echoed: a traceback may quote data
        raise ChildFailed(f"checks_kernel_unavailable: exit {proc.returncode}")
    return proc.stdout.decode("utf-8", errors="replace")


def _run_checks(checkout: Path, payload: bytes, files: Mapping[str, bytes], timeout: float) -> list[Any]:
    from ds_agents.checks.registry import strict_json

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        (tmp_path / "in").mkdir()
        (tmp_path / "out").mkdir()
        inputs = {}
        for name, data in files.items():
            (tmp_path / "in" / name).write_bytes(data)
            inputs[name] = str(tmp_path / "in" / name)
        (tmp_path / "payload.json").write_bytes(payload)
        (tmp_path / "inputs.json").write_text(json.dumps(inputs), encoding="utf-8")
        stdout = _spawn(["checks", str(checkout), str(tmp_path / "payload.json"), str(tmp_path / "out"),
                         str(tmp_path / "inputs.json")], cwd=tmp_path, timeout=timeout)
        try:
            data = (tmp_path / "out" / "checks.json").read_bytes()
        except OSError:
            raise ChildFailed("checks_output_invalid: checks.json") from None
    lines = [ln for ln in stdout.splitlines() if ln.startswith(LINE_PREFIX)]
    try:
        line = strict_json(lines[0][len(LINE_PREFIX):].encode()) if len(lines) == 1 else None
        doc = strict_json(data)
    except (ValueError, RecursionError):
        raise ChildFailed("checks_output_invalid: line") from None
    if not isinstance(line, dict) or line.get("sha256") != hashlib.sha256(data).hexdigest():
        raise ChildFailed("checks_output_invalid: line")
    if not isinstance(doc, dict) or doc.get("schema_v") != 1 or not isinstance(doc.get("results"), list):
        raise ChildFailed("checks_output_invalid: checks.json")
    return doc["results"]


def child_profile(checkout: Path, csv: bytes, args: Mapping[str, Any]) -> dict[str, Any]:
    """The kernel profiler's `profile.json` of `csv` with `args`, computed in the child (see `_child.py`)."""
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        (tmp_path / "dataset.csv").write_bytes(csv)
        (tmp_path / "args.json").write_text(json.dumps(dict(args)), encoding="utf-8")
        _spawn(["profile", str(checkout), str(tmp_path / "dataset.csv"), str(tmp_path / "profile.json"),
                str(tmp_path / "args.json")], cwd=tmp_path, timeout=PROFILE_WALL_S)
        return json.loads((tmp_path / "profile.json").read_bytes())


class ChildKernel:
    """`checks.runner.KernelChecks` in a child process (see the module docstring)."""

    def __init__(self, checkout: Path) -> None:
        self.checkout = Path(checkout)

    async def run(self, entries: Sequence[Any], *, ctx: Any, calls: Any, outputs: tuple[Any, ...] = (),
                  args: Sequence[Mapping[str, Any]] | None = None) -> tuple[Any, ...]:
        from ds_agents.checks.binds import resolve_binds
        from ds_agents.checks.models import CheckResult
        from ds_agents.plan.canonical import jcs
        from ds_agents.tools.check_tools import _read_source

        def every(message: str) -> tuple[Any, ...]:
            return tuple(CheckResult(check_id=spec.id, status="error", message=message) for spec, _, _ in entries)

        if args is None or len(args) != len(entries):
            return every("checks_args_missing")
        pins = dict(ctx.plan.pins.skills)
        checks, files = [], {}
        for i, (spec, entry, pack) in enumerate(entries):
            module, function = entry.entry.split(":")
            source = await asyncio.to_thread(_read_source, self.checkout, pack, module, pins.get(pack.spec.name))
            binds = await resolve_binds(spec, entry, ctx=ctx, outputs=outputs, args=args[i])
            datasets = {}
            for param, binding in entry.binds.items():
                if binding.startswith("$dataset."):
                    if binds[param] is None:                             # resolved to null (M5b 18 F1, F8): a null kwarg
                        continue
                    name = binding[len("$dataset."):]
                    data = await ctx.blobs.get_bytes(binds[param]["sha256"])
                    kind = binds[param]["kind"]
                    files[name] = data
                    datasets[param] = {"input": name, "kind": "dataset.tabular" if kind == "table.parquet" and
                                       not data.startswith(b"PAR1") else kind}
            kwargs = {p: v for p, v in binds.items() if p not in datasets}
            kwargs.update({n: args[i][n] for n in entry.args if n not in entry.binds})
            checks.append({"check_id": spec.id, "module": module, "function": function, "source": source, "kwargs": kwargs,
                           "datasets": datasets})
        payload = jcs({"schema_v": 1, "checks": checks})
        try:
            rows = await asyncio.to_thread(_run_checks, self.checkout, payload, files, CHECK_WALL_S * len(entries) + 30)
        except ChildFailed as error:
            return every(str(error))
        if len(rows) != len(entries):
            return every("checks_output_invalid: result")
        out = []
        for (spec, _, _), row in zip(entries, rows, strict=True):
            try:
                one = CheckResult.model_validate(row)
            except (ValueError, RecursionError):
                return every("checks_output_invalid: result")
            if one.check_id != spec.id:
                return every("checks_output_invalid: result")
            out.append(one)
        return tuple(out)


# --- the real observer ----------------------------------------------------------------------------------------------------------


class _Blobs:
    """The CAS methods the runner and the resolver use, in memory."""

    def __init__(self) -> None:
        self.data: dict[str, bytes] = {}

    def put(self, data: bytes) -> str:
        sha = hashlib.sha256(data).hexdigest()
        self.data[sha] = data
        return sha

    async def put_bytes(self, data: bytes) -> str:
        return self.put(data)

    async def get_bytes(self, sha256: str) -> bytes:
        return self.data[sha256]


def _json_bytes(value: Any) -> bytes:
    from ds_agents.plan.canonical import jcs

    return jcs(value)


class Observer:
    """The hermetic observer of a trap case (see the module docstring)."""

    def __init__(self, checkout: Path) -> None:
        from ds_agents import cli_cookbook as cc

        self.root = Path(checkout)
        self.traps = self.root / "bench" / "tasks" / "traps"
        self.cc = cc
        self.context = cc._context()
        self.snapshot = cc._snapshot(self.context)
        self.design = cc.load_design(self.root)
        self._catalogue_cache: Any = None
        self._generators: dict[str, ModuleType] = {}

    # -- content ----------------------------------------------------------------------------------------------------------------

    def catalogue(self) -> Any:
        if self._catalogue_cache is None:
            from ds_agents.plan.catalogue import load_catalogue

            self._catalogue_cache = load_catalogue(self.root)
        return self._catalogue_cache

    def known(self, check: str) -> bool:
        """Whether the content ships `check`: a platform check, a pack entry, a table stem, or a compile code."""
        from ds_agents.checks.registry import PLATFORM_CHECKS

        cat = self.catalogue()
        info = cat.checks.get(check)
        return (check in PLATFORM_CHECKS or (info is not None and info.entry is not None) or bool(_COMPILE_CODE.match(check))
                or any(key.endswith(f"/{check}.csv") or key == f"{check}.csv" for key in cat.tables))

    def _generator(self, name: str) -> ModuleType:
        if name not in self._generators:
            path = self.root / "bench" / "generators" / f"{name}.py"
            if not path.is_file():
                raise RowSetupError("generator_missing", name)
            spec = importlib.util.spec_from_file_location(f"_bench_generator_{name}", path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            self._generators[name] = module
        return self._generators[name]

    def data(self, task: BenchTask, override: Mapping[str, Any]) -> dict[str, bytes]:
        """The generated inputs of `task`, by the cookbook's input names (see the module docstring)."""
        cookbook = self.catalogue().cookbooks.get(task.cookbook)
        if cookbook is None:
            raise RowSetupError("cookbook_unknown", str(task.cookbook))
        options = {"index": False, "lineterminator": "\n", **(task.csv or {})}
        blobs: dict[str, bytes] = {}
        for att in task.attachments:
            try:
                frames = self._generator(att.generator).generate(seed=att.seed, **{**att.params, **override})[0]
            except (TypeError, ValueError) as error:
                raise RowSetupError("generator", f"{att.generator}: {type(error).__name__}") from None
            blobs.update({name: frame.to_csv(**options).encode() for name, frame in frames.items()})
        required = [r.name for r in cookbook.spec.requires]
        if set(blobs) <= set(required):
            return blobs
        if len(blobs) == 1 and len(required) == 1:
            return {required[0]: next(iter(blobs.values()))}
        raise RowSetupError("inputs_unmatched", f"generated {sorted(blobs)}, the cookbook requires {required}")

    def _compile(self, catalogue: Any, task: BenchTask, params: Mapping[str, Any], data: Mapping[str, bytes]) -> Any:
        from ds_agents.plan.compiler import CompileRequest, compile_plan
        from ds_agents.plan.ir import RunInput
        from ds_agents.plan.selection import CookbookSelection, PlannerSelection

        cc = self.cc
        cookbook = catalogue.cookbooks[task.cookbook]
        kinds = {r.name: r.kind for r in cookbook.spec.requires}
        inputs = tuple(RunInput(name=n, kind=kinds[n], sha256=cc.sha256_hex(b), alias=f"art://{cc.PROJECT}/{cc.RUN_ID}/_run/{n}")
                       for n, b in sorted(data.items()))
        request = CompileRequest(
            run_id=cc.RUN_ID, project=cc.PROJECT, goal=f"bench {task.id}", data_policy="local_only",
            selection=PlannerSelection(tier=task.tier, cookbooks=(CookbookSelection(id=task.cookbook, params=dict(params)),),
                                       rationale=f"bench:{task.id}"),
            answers={}, inputs=inputs, images={"ds-py": cc.IMAGE}, engines=self.snapshot, allow_draft=True)
        return compile_plan(request, catalogue, self.context)

    def _patched(self, task: BenchTask, tmp: Path) -> Path:
        """A copy of the content tree with `task.patch` applied to the cookbook's parsed front matter (Revision 13 C2)."""
        for name in ("contracts", "skills", "cookbooks"):
            shutil.copytree(self.root / name, tmp / name, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        from ds_agents.plan.content import parse_yaml

        path = tmp / self.catalogue().cookbooks[task.cookbook].path
        text = path.read_text(encoding="utf-8").replace("\r\n", "\n")
        head, _, body = text[4:].partition("\n---\n")
        front = json.loads(json.dumps(parse_yaml(head, path=path.name, first_line=2)[0]))   # the loader's YAML, as plain JSON
        step = next((s for s in front.get("steps", []) if s.get("id") == task.patch.step), None)
        if step is None:
            raise RowSetupError("patch_path", f"no step {task.patch.step}")
        for dotted, value in task.patch.set.items():
            *parents, leaf = dotted.split(".")
            node = step
            for part in parents:
                node = node.get(part) if isinstance(node, dict) else None
            if not isinstance(node, dict) or leaf not in node:
                raise RowSetupError("patch_path", f"{task.patch.step}.{dotted} does not exist")
            node[leaf] = value
        # JSON is YAML 1.2: the loader reads it back as the same front matter (PyYAML's 1.1 dump would turn `y:` into a boolean)
        path.write_text("---\n" + json.dumps(front, indent=1, ensure_ascii=False) + "\n---\n" + body, encoding="utf-8",
                        newline="\n")
        return tmp

    # -- one case ---------------------------------------------------------------------------------------------------------------

    def __call__(self, task: BenchTask, case: str) -> Seen:
        if task.plant == "cookbook_patch" and case == "positive":
            from ds_agents.plan.catalogue import load_catalogue

            with tempfile.TemporaryDirectory() as tmp:
                return self._observe(task, case, load_catalogue(self._patched(task, Path(tmp))))
        return self._observe(task, case, self.catalogue())

    def _observe(self, task: BenchTask, case: str, catalogue: Any) -> Seen:
        from ds_agents.plan.compiler import Compiled, Invalid

        which = "positive" if case == "positive" else "twin"
        override = ({} if case == "positive" else DEFAULT_TWIN_OFF[row_of(task)] if case == "twin_default"
                    else (task.twin_params or {}))
        params = {**task.params, **(task.twin_plan_params or {})} if case == "twin" else dict(task.params)
        want = expectations(task)[case]
        data = self.data(task, override)
        compiled = self._compile(catalogue, task, params, data)
        if "compile" in want:
            if isinstance(compiled, Invalid):
                codes = sorted({v.code for v in compiled.violations})
                return {"compile": (want["compile"][0] if want["compile"][0] in codes else ",".join(codes), "compile_error")}
            if isinstance(compiled, Compiled):
                return {"compile": ("compiled", None)}
        if not isinstance(compiled, Compiled):
            codes = sorted({v.code for v in getattr(compiled, "violations", ())}) or [type(compiled).__name__]
            raise RowSetupError("compile_invalid", ",".join(codes))
        plan = compiled.plan
        step = next((s for s in plan.steps if s.id == f"{task.cookbook}.{task.step}"), None)
        if step is None:
            raise RowSetupError("step_missing", f"{task.cookbook}.{task.step}")
        pstep, profile = self._profile(task, case, which, plan, data)
        records: dict[str, tuple[dict[str, Any], Any]] = {}

        def record(s: Any) -> tuple[dict[str, Any], Any]:
            if s.id not in records:
                records[s.id] = self._table(catalogue, s, pstep, profile)
            return records[s.id]

        table_step = self._rule_step(plan, step)
        if case == "twin_default":
            if table_step is None:
                raise RowSetupError("rule_id", "the scored step reads no tables.evaluate choice")
            return {"rule_id": (record(table_step)[0]["rule_id"], "compile_choice")}
        if task.rule_id is not None:
            if table_step is None:
                raise RowSetupError("rule_id", "the scored step reads no tables.evaluate choice")
            got = record(table_step)[0]["rule_id"]
            if got != task.rule_id[which]:
                raise RowSetupError("rule_id", f"the planted profile gives {got}, the row needs {task.rule_id[which]}")
        seen: Seen = {}
        checks = []
        for key in want:
            kind, _, name = key.partition(":")
            table_row = step.tool == "tables.evaluate" and task.positive.class_ == "compile_choice"
            if kind == "choice" and name == task.step and table_row:
                rec, table = record(step)
                seen[key] = (str(rec["selected"].get(table.outputs[0])), "compile_choice")
            elif kind == "choice":
                s = next((s for s in plan.steps if s.id == f"{task.cookbook}.{name}" and s.tool == "tables.evaluate"), None)
                if s is None:
                    raise RowSetupError("step_missing", f"no tables.evaluate step {name}")
                bad = self.cc._compare(record(s)[0], task.expected.method_choices[name])
                seen[key] = ("as_expected" if not bad else "; ".join(bad), "compile_choice")
            else:
                checks.append(name)
        if checks:
            ctx, outputs = self._context(task, which, plan, step, data, pstep, profile, record)
            for check in checks:
                spec = next((c for c in step.checks if c.id == check), None)
                if spec is None:
                    raise RowSetupError(f"check_not_on_step:{check}", step.id)
                self._assert_bound(catalogue, spec, step, ctx, outputs)
                seen[f"check:{check}"] = asyncio.run(self._run_check(catalogue, spec, ctx, outputs))
        return seen

    def _profile(self, task: BenchTask, case: str, which: str, plan: Any, data: Mapping[str, bytes]) -> tuple[Any, Any]:
        cc = self.cc
        pstep = cc._profile_step(plan, task.cookbook)
        if case == "twin_default":
            if pstep is None:
                raise RowSetupError("profile_missing", "the cookbook has no profiler.profile step")
            name = str(pstep.args.get("dataset", ""))[len("$inputs."):]
            args = {k: v for k, v in pstep.args.items() if k != "dataset"}
            try:
                return pstep, child_profile(self.root, data[name], args)
            except (ChildFailed, KeyError) as error:
                raise RowSetupError("profile_child", str(error)) from None
        planted = task.positive_profile if which == "positive" else task.twin_profile
        if planted:
            try:
                return pstep, json.loads((self.traps / planted).read_bytes())
            except (OSError, ValueError):
                raise RowSetupError("fixture_unreadable", planted) from None
        if pstep is None:
            return None, None
        try:
            return cc._profile_of(plan, task.cookbook, data, self.design)
        except cc.CookbookTestError as error:
            raise RowSetupError(error.code, error.message) from None
        except ValueError as error:
            raise RowSetupError("profile_refused", str(error)) from None

    def _table(self, catalogue: Any, s: Any, pstep: Any, profile: Any) -> tuple[dict[str, Any], Any]:
        from ds_agents.plan.tables import evaluate_table
        from ds_agents.tools.builtin import drop_null_literals

        cc = self.cc
        table = catalogue.tables.get(s.args.get("table"))
        if table is None:
            raise RowSetupError("table_unknown", str(s.args.get("table")))
        if pstep is None or profile is None:
            raise RowSetupError("profile_missing", f"{s.id} reads a profile the plan does not make")
        try:
            given = cc._resolve(drop_null_literals(s.args.get("inputs", {})), profile, pstep, s.id)
        except cc.ReferenceMissing as error:
            raise RowSetupError("reference_missing", str(error)) from None
        except cc.CookbookTestError as error:
            raise RowSetupError(error.code, error.message) from None
        return {**evaluate_table(table, given), "_inputs": given, "_key": table.key}, table

    @staticmethod
    def _rule_step(plan: Any, step: Any) -> Any:
        """The scored step when it is a table step, else the one `tables.evaluate` producer of its inputs (None: none)."""
        from ds_agents.checks.registry import producer

        if step.tool == "tables.evaluate":
            return step
        found = {p.id: p for b in step.inputs if (p := producer(plan, b)) is not None and p.tool == "tables.evaluate"}
        if len(found) > 1:
            raise RowSetupError("rule_id", f"{step.id} reads {len(found)} table choices")
        return next(iter(found.values()), None)

    @staticmethod
    def _choice_json(s: Any, rec: Mapping[str, Any]) -> bytes:
        from pydantic import ValidationError

        from ds_agents.plan.ir import MethodChoice

        full = {k: v for k, v in rec.items() if not k.startswith("_")}
        full.update(choice_id=f"{s.id}:{rec['_key']}", inputs=rec["_inputs"], decided_by="table", chosen=None)
        try:
            return _json_bytes(MethodChoice.model_validate(full).model_dump(mode="json"))
        except ValidationError:
            raise RowSetupError("choice_invalid", f"{s.id}: the table record is not a MethodChoice") from None

    def _artifact(self, task: BenchTask, which: str, name: str) -> bytes | None:
        path = (task.positive_artifacts if which == "positive" else task.twin_artifacts).get(name)
        if path is None:
            return None
        try:
            return (self.traps / path).read_bytes()
        except OSError:
            raise RowSetupError("fixture_unreadable", path) from None

    def _context(self, task: BenchTask, which: str, plan: Any, step: Any, data: Mapping[str, bytes], pstep: Any, profile: Any,
                 record: Callable[[Any], tuple[dict[str, Any], Any]]) -> tuple[Any, tuple[Any, ...]]:
        """The scored step's context: run inputs, upstream outputs and the step's own written outputs (module docstring)."""
        from ds_agents.checks.registry import producer
        from ds_agents.engine.program import AttemptRow
        from ds_agents.events.models import OutputEntry

        blobs = _Blobs()
        for i in plan.inputs:
            blobs.put(data[i.name])

        def value(name: str, source_step: Any, kind: str | None) -> bytes | None:
            fixture = self._artifact(task, which, name)
            if fixture is not None:
                return fixture
            if source_step is not None and source_step.tool == "tables.evaluate":
                return self._choice_json(source_step, record(source_step)[0])
            if source_step is not None and source_step.tool == "profiler.profile" and kind == "profile.json":
                if profile is None:
                    raise RowSetupError("profile_missing", source_step.id)
                return _json_bytes(profile)
            return None

        def entry(step_id: str, name: str, data_: bytes) -> Any:
            return OutputEntry(name=name, alias=f"art://{plan.project}/{plan.run_id}/{step_id}/{name}", sha256=blobs.put(data_))

        upstream: dict[str, list[Any]] = {}
        for b in step.inputs:
            head, _, out_name = b.source.rpartition(".")
            if head == "run":
                continue
            source = producer(plan, b)
            kind = None if source is None else next((o.kind for o in source.outputs if o.name == out_name), None)
            got = value(b.name, source, kind)
            if got is None:
                if b.optional:
                    continue
                raise RowSetupError(f"artifact_missing:{b.name}", f"{step.id} input {b.name} ({b.source}) has no fixture")
            upstream.setdefault(head, []).append(entry(head, out_name, got))
        attempts = tuple(AttemptRow(revision=1, step_id=sid, attempt=1, status="succeeded", step_key="5" * 64, resource="batch",
                                    substrate_ref="bench", outputs=tuple(entries), error=None, started_at=None, finished_at=None)
                         for sid, entries in upstream.items())
        written = []
        for c in step.outputs:
            got = value(c.name, step, c.kind)
            if got is not None:
                written.append(entry(step.id, c.name, got))
        run = SimpleNamespace(run_id=plan.run_id, project_id=plan.project, attempts=attempts, request={"text": task.request},
                              data_policy=plan.data_policy)
        return SimpleNamespace(run=run, plan=plan, step=step, attempt=1, blobs=blobs), tuple(written)

    @staticmethod
    def _assert_bound(catalogue: Any, spec: Any, step: Any, ctx: Any, outputs: Sequence[Any]) -> None:
        """Revision 13 C2: an entry binding an artifact the step neither receives nor writes is a setup error for the row."""
        info = catalogue.checks.get(spec.id)
        if info is None or info.entry is None:
            return
        have = {b.name for b in step.inputs} | {o.name for o in outputs}
        for binding in info.entry.binds.values():
            root, _, rest = binding[1:].partition(".")
            name = rest.split(".")[0]
            if root in ("artifact", "dataset") and name not in have and name != "cv_choice":
                raise RowSetupError(f"artifact_missing:{name}", f"{spec.id} binds {binding}")

    async def _run_check(self, catalogue: Any, spec: Any, ctx: Any, outputs: tuple[Any, ...]) -> tuple[str, str | None]:
        from ds_agents.checks.runner import CheckRunner
        from ds_agents.engine.protocol import StepKindUnavailable

        try:
            report = await CheckRunner(catalogue, kernel=ChildKernel(self.root)).run(
                spec, ctx=ctx, outputs=outputs, claims=(), calls=None)
        except StepKindUnavailable as error:
            raise RowSetupError("pack_changed", str(error)) from None
        return report.status, verdict_class(report.status, spec.on_fail)
