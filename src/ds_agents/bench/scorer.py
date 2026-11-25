"""The task scorer (docs/contracts/M5b.md 8.1, 8.2; docs/EVALUATION.md section 2's success rule).

Contract:
- `RunRecord` is what a finished run left behind, in the form the scorer reads: the terminal `status`, the run `tier`, the
  `cookbooks` its plan used, its `method_choices` (`MethodChoice` dumps by short `tables.evaluate` step id), each check's final
  `checks` status, `result` (the executor's `result.json`), `report` (the report text), the `deliverables` names,
  `rubric_scores` (rubric path -> score), `cost_usd`, `wall_s` and the owner `questions` asked. The hermetic suite reads one per
  workflow task from `tests/bench/fixtures/<task id>.json`; the live runner (8.2, not built in M5-8) builds the same record
  from a run's events, artifacts and ledger.
- `score_task(task, record, *, root)` returns one `TaskResult` with every component of `COMPONENTS` (each `pass`, `fail` or
  `n/a` when the task expects nothing of it) and one note per failed component, `<component>: <why>`:
  - `checks`: every `expected.checks` status equals the record's (a check that never ran is a miss);
  - `truth`: every truth key within its tolerance of `result[key]`, and `result.ci` covers the one truth value when
    `ci_covers_truth` (COOKBOOKS 8.1's shape);
  - `must_not`: no `method_used` equal to `result.method_used` (what the run used, as `dsa cookbook test --live` reads it),
    and no `claim_matches` regex found in `report`; an unknown entry fails;
  - `deliverables`: every expected name was delivered;
  - `budget`: `cost_usd <= budget_max.usd`, `wall_s <= budget_max.wall_s` and, when capped, `questions <= budget_max.questions`
    (always applicable);
  - `rubric`: every listed rubric (a path below `root`) was scored at or above its `pass_score` (`agents.critic.parse_rubric`);
    a listed rubric that cannot be read is `BenchSetupError("rubric_missing")`, one that does not parse `rubric_invalid`;
  - `tier`: `expected.tier` equals the run's;
  - `cookbooks`: the set of `expected.cookbooks` equals the run's;
  - `method_choices`: each expected step's record matches by `cli_cookbook._compare` (one rule for goldens and tasks).
  `expected.compile` is not a component: only the hermetic trap suite scores it (Revision 13 C2), so it adds the note
  `compile: n/a (hermetic trap suite only)`.
"""
from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Any

from ds_agents.bench.models import BenchSetupError, BenchTask, TaskResult
from ds_agents.plan.ir import Frozen, Json, Tier

__all__ = ["COMPONENTS", "RunRecord", "score_task"]

COMPONENTS = ("checks", "truth", "must_not", "deliverables", "budget", "rubric", "tier", "cookbooks", "method_choices")


class RunRecord(Frozen):
    run_id: str | None = None
    status: str
    tier: Tier | None = None
    cookbooks: tuple[str, ...] = ()
    method_choices: dict[str, dict[str, Json]] = {}
    checks: dict[str, str] = {}
    result: dict[str, Json] | None = None
    report: str | None = None
    deliverables: tuple[str, ...] = ()
    rubric_scores: dict[str, float] = {}
    cost_usd: float
    wall_s: float
    questions: int = 0


def _number(v: Any) -> bool:
    return isinstance(v, int | float) and not isinstance(v, bool) and math.isfinite(v)


def _checks(task: BenchTask, record: RunRecord) -> list[str]:
    return [f"{c} is {record.checks.get(c, 'not run')}, expected {want}" for c, want in task.expected.checks.items()
            if record.checks.get(c) != want]


def _truth(task: BenchTask, record: RunRecord) -> list[str]:
    truth, result = task.expected.truth, record.result or {}
    keys = [k for k in truth if k not in ("tolerance", "ci_covers_truth")]
    bad = [f"{k} = {result.get(k)!r}, truth {truth[k]} within {truth['tolerance'][k]}" for k in keys
           if not (_number(result.get(k)) and abs(result[k] - truth[k]) <= truth["tolerance"][k])]
    if truth.get("ci_covers_truth"):
        ci = result.get("ci")
        pair = isinstance(ci, list | tuple) and len(ci) == 2 and all(_number(v) for v in ci)
        if not (pair and ci[0] <= truth[keys[0]] <= ci[1]):
            bad.append(f"ci {ci!r} does not cover {truth[keys[0]]}")
    return bad


def _must_not(task: BenchTask, record: RunRecord) -> list[str]:
    used = (record.result or {}).get("method_used")
    bad = []
    for item in task.expected.must_not:
        ((key, value),) = item.items() if len(item) == 1 else ((None, None),)
        if key == "method_used":
            if value == used:
                bad.append(f"method_used {value}")
        elif key == "claim_matches":
            if record.report is not None and re.search(str(value), record.report):
                bad.append(f"the report matches {value!r}")
        else:
            bad.append(f"unknown must_not entry {item}")
    return bad


def _budget(task: BenchTask, record: RunRecord) -> list[str]:
    cap = task.budget_max
    spent = (("usd", record.cost_usd, cap.usd), ("wall_s", record.wall_s, cap.wall_s))
    bad = [f"{name} {got} > {limit}" for name, got, limit in spent if got > limit]
    if cap.questions is not None and record.questions > cap.questions:
        bad.append(f"questions {record.questions} > {cap.questions}")
    return bad


def _rubric(task: BenchTask, record: RunRecord, root: Path) -> list[str]:
    from ds_agents.agents.critic import parse_rubric

    bad = []
    for rubric in task.rubrics:
        try:
            text = (root / rubric).read_text(encoding="utf-8")
        except OSError:
            raise BenchSetupError("rubric_missing", f"{task.id}: {rubric}") from None
        try:
            need = parse_rubric(text).pass_score
        except ValueError as error:
            raise BenchSetupError("rubric_invalid", f"{task.id}: {rubric}: {error}") from None
        got = record.rubric_scores.get(rubric)
        if got is None or got < need:
            bad.append(f"{rubric} scored {got}, pass_score {float(need)}")
    return bad


def _method_choices(task: BenchTask, record: RunRecord) -> list[str]:
    from ds_agents.cli_cookbook import _compare

    bad = []
    for step, expected in task.expected.method_choices.items():
        got = record.method_choices.get(step)
        if got is None:
            bad.append(f"no table choice for {step}")
            continue
        full = {"rule_id": None, "tie": None, "options": [], "missing_inputs": [], "selected": {}, **got}
        bad += [f"{step}: {why}" for why in _compare(full, expected)]
    return bad


def score_task(task: BenchTask, record: RunRecord, *, root: Path) -> TaskResult:
    """One `TaskResult` (see the module docstring)."""
    e = task.expected
    found: dict[str, list[str] | None] = {   # None: nothing expected (n/a)
        "checks": _checks(task, record) if e.checks else None,
        "truth": _truth(task, record) if [k for k in e.truth if k not in ("tolerance", "ci_covers_truth")] else None,
        "must_not": _must_not(task, record) if e.must_not else None,
        "deliverables": [f"missing {n}" for n in e.deliverables if n not in record.deliverables] if e.deliverables else None,
        "budget": _budget(task, record),
        "rubric": _rubric(task, record, root) if task.rubrics else None,
        "tier": ([] if record.tier == e.tier else [f"tier {record.tier}, expected {e.tier}"]) if e.tier else None,
        "cookbooks": ([] if set(record.cookbooks) == set(e.cookbooks)
                      else [f"{sorted(record.cookbooks)}, expected {sorted(e.cookbooks)}"]) if e.cookbooks else None,
        "method_choices": _method_choices(task, record) if e.method_choices else None,
    }
    components = {c: "n/a" if found[c] is None else "fail" if found[c] else "pass" for c in COMPONENTS}
    notes = [f"{c}: {'; '.join(found[c])}" for c in COMPONENTS if found[c]]
    if e.compile is not None:
        notes.append("compile: n/a (hermetic trap suite only)")
    return TaskResult(id=task.id, version=task.version, run_id=record.run_id, components=components,
                      success=all(v != "fail" for v in components.values()), cost_usd=record.cost_usd, wall_s=record.wall_s,
                      notes=tuple(notes))
