"""Bench task and result models (docs/contracts/M5b.md 8.1 with Revision 13 C2; docs/EVALUATION.md sections 1, 2 and 8).

Contract:
- `BenchTask` is EVALUATION section 2's YAML, field for field, plus Revision 13 C2's trap keys (`cookbook`, `step`, `check`,
  `params`, `plant`, `twin_params`, `twin_plan_params`, `positive_profile`, `twin_profile`, `positive_artifacts`,
  `twin_artifacts`, `patch`, `rule_id`, `csv`, `positive`, `twin`). `extra="forbid"`. When `suite == "traps"`, `cookbook`,
  `step`, `check`, `plant` and `positive` are required, `patch` is set exactly when `plant == "cookbook_patch"`, and `rule_id`
  is required when `plant == "profile"` and the positive class is `compile_choice`; outside `traps` every trap key is unset.
  `BenchTask.model_json_schema()` is contracts/schemas/bench_task.v1.json (tests/bench/test_models.py compares the bytes).
- `TaskResult` is one line of the results file (8.4); `success` is every component `pass` or `n/a`.
- `split(task_id)` is 8.2's frozen dev/test function. `held_out(path)` reads `bench/tasks/traps/held_out.txt`: one trap per line
  (`trap.NN` or a full trap id, `#` comments and blank lines ignored), exactly five distinct trap numbers in 1..22, else
  `BenchSetupError("held_out_invalid")`; a missing file is `held_out_missing` (the lead names them, 8.2 and section 13 item 10).
- `load_task(path)` / `load_tasks(tasks_dir)` read task files (`<suite>/*.yaml`, `held_out.txt` and other non-YAML files
  ignored); an unreadable or invalid file, or an id used twice, is `BenchSetupError("task_invalid")`.
"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import Field, ValidationError, model_validator

from ds_agents.plan.ir import Frozen, Json, NameStr, PosInt, Tier

__all__ = ["EVALUATION_KEYS", "TRAP_KEYS", "Attachment", "BenchSetupError", "BenchTask", "BudgetMax", "Expected", "TaskResult",
           "TrapOutcome", "TrapPatch", "held_out", "load_task", "load_tasks", "read_yaml", "split"]

Suite = Literal["quick-qa", "single-step", "workflow", "project", "traps", "external"]
Component = Literal["checks", "truth", "must_not", "deliverables", "budget", "rubric", "tier", "cookbooks", "method_choices"]
Status = Literal["pass", "fail", "warn"]
_HELD_OUT = re.compile(r"^trap\.(\d{2})(?:_[a-z0-9_]+)?$")


class BenchSetupError(Exception):
    """A setup error (exit 2): a stable `code` and a human `message`."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code, self.message = code, message


class Attachment(Frozen):
    name: str
    generator: NameStr
    seed: int
    params: dict[str, Json] = {}


class Expected(Frozen):
    tier: Tier | None = None
    cookbooks: tuple[str, ...] = ()
    method_choices: dict[str, dict[str, Json]] = {}
    checks: dict[str, Status] = {}
    truth: dict[str, Json] = {}
    deliverables: tuple[str, ...] = ()
    must_not: tuple[dict[str, Json], ...] = ()
    compile: str | None = None                          # Revision 13 C2: a compile code; scored by the hermetic trap suite only

    @model_validator(mode="after")
    def _typed_truth(self) -> Expected:
        """COOKBOOKS 8.1's truth shape, by `cli_cookbook.Expect`'s own validator (one rule for goldens and tasks)."""
        if self.truth:
            from ds_agents.cli_cookbook import Expect

            try:
                Expect(truth=self.truth)
            except ValidationError as error:
                raise ValueError(error.errors()[0]["msg"]) from None
        return self


class BudgetMax(Frozen):
    usd: float = Field(ge=0)
    wall_s: float = Field(ge=0)
    questions: int | None = Field(default=None, ge=0)


class TrapOutcome(Frozen):
    status: str                     # a check status, the selected value (compile_choice), a compile code, or "compiled"
    class_: Literal["gate", "retry", "warn", "compile_choice", "compile_error", "cut"] | None = Field(alias="class")


class TrapPatch(Frozen):
    step: NameStr                   # a step id of the trap's cookbook
    set: dict[str, Json]            # a dotted path under that step -> its new value; every path must already exist


TRAP_KEYS = ("cookbook", "step", "check", "params", "plant", "twin_params", "twin_plan_params", "positive_profile",
             "twin_profile",
             "positive_artifacts", "twin_artifacts", "patch", "rule_id", "csv", "positive", "twin")
EVALUATION_KEYS = ("id", "suite", "tier", "version", "title", "request", "attachments", "owner_answers", "gates", "expected",
                   "rubrics", "budget_max", "tags")


class BenchTask(Frozen):
    id: str
    suite: Suite
    tier: Tier
    version: PosInt
    title: str
    request: str
    attachments: tuple[Attachment, ...] = ()
    owner_answers: dict[str, Json] = {}
    gates: Literal["auto_approve", "approve_all", "reject_l3"] = "auto_approve"
    expected: Expected
    rubrics: tuple[str, ...] = ()
    budget_max: BudgetMax
    tags: tuple[str, ...] = ()
    # Revision 13 C2: each is None or empty outside suite "traps"
    cookbook: str | None = None
    step: NameStr | None = None
    check: str | None = None
    params: dict[str, Json] = {}
    plant: Literal["params", "profile", "cookbook_patch"] | None = None
    twin_params: dict[str, Json] | None = None
    twin_plan_params: dict[str, Json] | None = None
    positive_profile: str | None = None
    twin_profile: str | None = None
    positive_artifacts: dict[NameStr, str] = {}
    twin_artifacts: dict[NameStr, str] = {}
    patch: TrapPatch | None = None
    rule_id: dict[Literal["positive", "twin"], str] | None = None
    csv: dict[Literal["lineterminator", "index"], Json] | None = None
    positive: TrapOutcome | None = None
    twin: TrapOutcome | None = None

    @model_validator(mode="after")
    def _trap_keys(self) -> BenchTask:
        if self.suite != "traps":
            given = [k for k in TRAP_KEYS if getattr(self, k) not in (None, {})]
            if given:
                raise ValueError(f"{', '.join(given)} belong to suite traps only")
            return self
        missing = [k for k in ("cookbook", "step", "check", "plant", "positive") if getattr(self, k) is None]
        if missing:
            raise ValueError(f"a trap needs {', '.join(missing)}")
        if (self.plant == "cookbook_patch") != (self.patch is not None):
            raise ValueError("patch is set exactly when plant is cookbook_patch")
        if self.plant == "profile" and self.positive.class_ == "compile_choice" and self.rule_id is None:
            raise ValueError("rule_id is required when plant is profile and the check is a table choice")
        return self


class TaskResult(Frozen):
    id: str
    version: PosInt
    run_id: str | None
    components: dict[Component, Literal["pass", "fail", "n/a"]]
    success: bool
    cost_usd: float
    wall_s: float
    notes: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _success_rule(self) -> TaskResult:
        if self.success != all(v in ("pass", "n/a") for v in self.components.values()):
            raise ValueError("success is every component pass or n/a (EVALUATION section 2)")
        return self


def split(task_id: str) -> Literal["dev", "test"]:
    """8.2's frozen split: `test` when sha256("dsa-split-v1:" + id) mod 10 < 3."""
    return "test" if int(hashlib.sha256(b"dsa-split-v1:" + task_id.encode()).hexdigest(), 16) % 10 < 3 else "dev"


def read_yaml(path: Path) -> Any:
    """A YAML file's value; `BenchSetupError("task_invalid")` naming the file when it cannot be read or parsed."""
    try:
        return yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as error:
        raise BenchSetupError("task_invalid", f"{Path(path).name}: cannot be read: {type(error).__name__}") from None


def load_task(path: Path) -> BenchTask:
    data = read_yaml(path)
    try:
        return BenchTask.model_validate(data)
    except ValidationError as error:
        first = error.errors()[0]
        where = ".".join(str(p) for p in first["loc"]) or "task"
        raise BenchSetupError("task_invalid", f"{Path(path).name}: {where}: {first['msg']}") from None


def load_tasks(tasks_dir: Path) -> dict[str, BenchTask]:
    """Every `<suite>/*.yaml` under `tasks_dir`, by task id."""
    out: dict[str, BenchTask] = {}
    for path in sorted(Path(tasks_dir).glob("*/*.yaml")):
        task = load_task(path)
        if task.id in out:
            raise BenchSetupError("task_invalid", f"{path.name}: task id {task.id} is used twice")
        out[task.id] = task
    return out


def held_out(path: Path) -> frozenset[int]:
    """The five held-out trap numbers named in `path` (see the module docstring)."""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except FileNotFoundError:
        raise BenchSetupError("held_out_missing", f"{Path(path).as_posix()} is absent: the lead names the five held-out traps "
                                                  "(M5b section 13 item 10)") from None
    numbers: list[int] = []
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        match = _HELD_OUT.fullmatch(line)
        if match is None or not 1 <= int(match[1]) <= 22:
            raise BenchSetupError("held_out_invalid", f"{line[:40]!r} is not a trap id trap.01 .. trap.22")
        numbers.append(int(match[1]))
    if len(numbers) != 5 or len(set(numbers)) != 5:
        raise BenchSetupError("held_out_invalid",
                              f"held_out.txt names {len(numbers)} traps ({len(set(numbers))} distinct), not 5")
    return frozenset(numbers)
