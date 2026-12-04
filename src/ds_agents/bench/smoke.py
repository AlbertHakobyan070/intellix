"""``python -m ds_agents.bench.smoke [--suite workflow|traps] [--hermetic | --live] [--tasks <id>...]`` (docs/contracts/M5b.md
8.2-8.4; docs/EVALUATION.md sections 1, 2, 7 and 8). Run from a checkout (`checkout()` is `Path(ds_agents.__file__).parents[2]`,
as `dsa cookbook test` finds `images/`); the defaults are `--suite workflow --hermetic`.

Contract (kept stable for IMPLEMENTATION_PLAN M8-5, which may extend this package):
- `bench/smoke.yaml` is `{workflow: [<task id>...], traps: {cookbook_cut: [<cookbook id>...]}}`: the workflow smoke ids (at
  least one per stable Wave 1 T2 cookbook, each a `bench/tasks/workflow/<id>.yaml` in the dev split) and the cookbooks cut
  from the trap subset (listed in the close note; empty unless the lead cuts one).
- The split is `models.split` (8.2, frozen). A named or listed task in the test split is refused (`test_split_refused`, exit 2):
  EVALUATION section 8's `--unseal-test` does not exist in M5. For `--suite traps` the test split is the five traps of
  `bench/tasks/traps/held_out.txt`: a full run excludes them (`held_out`), and naming one in `--tasks` is refused.
- `--suite workflow --hermetic` scores each task's recorded run `tests/bench/fixtures/<task id>.json` (`scorer.RunRecord`) with
  `scorer.score_task`. `--suite traps --hermetic` scores section 8.3's frozen rows (`traps.score_rows` with `traps.Observer`);
  `--tasks` takes trap ids (`trap.NN...`) and restricts the rows.
- `--live` is not built in M5-8 (8.2's live runner: generate the attachments, CAS, `start_run`, cards and gates, score from the
  run's events, artifacts and ledger); it is refused `live_not_built` (exit 2).
- Exit status: 2 on a setup error (`<code>: <message>` on stderr), including a rubric that is missing or does not parse
  (`rubric_missing`, `rubric_invalid`) and trap content the observer cannot load (`content_invalid`); else for `workflow` 0
  when every task succeeds and 1 when any fails; for `traps` 0 exactly when k/n >= 0.9 with n >= 10 (`traps.recall`), else 1
  (one missed trap does not fail the suite on its own; n < 10 is `diag`).
- The results file is `<DS_AGENTS_HOME>/bench/results/<UTC %Y%m%dT%H%M%S%fZ>-<suite>-<hermetic|live>.jsonl`, created new
  (never overwritten) and written in every case (8.2) but one: a `test_split_refused` run writes nothing (EVALUATION section 8).
  A setup error (exit 2) writes the summary line alone, `{suite, n: 0, successes: 0, cost_usd: 0.0, wall_s, setup_error:
  <code>}`. Otherwise (exit 0 or 1) it holds one `TaskResult` per line (sorted-key JSON; for
  `traps` one per row not excluded, `components.checks` pass when the row scored, every other component `n/a`, `notes` the
  row's reason and observations), then one summary line `{suite, n, successes, recall?, cost_usd, wall_s}`; `recall` (traps
  only) is `{k, n, value, wilson_95: [low, high], label: gate|diag, excluded: {"NN": reason}}`. Its path is printed last on
  stdout, after one line per task (workflow) or `traps.report_lines` (traps).
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import ds_agents
from ds_agents.bench import traps as t
from ds_agents.bench.models import BenchSetupError, BenchTask, TaskResult, held_out, load_task, load_tasks, read_yaml, split

__all__ = ["WAVE1", "checkout", "main", "run", "smoke_config", "smoke_ids"]

WAVE1 = ("eda.profile", "stats.ab_test", "ml.tabular_classification", "ts.forecast_univariate", "db.erd_normalized",
         "data.ingest_files", "report.analysis_or_slides", "knowledge.vault_answer")      # COOKBOOKS section 10's Wave 1
_TRAP_FILE = re.compile(r"^trap_(\d{2})$")
_TRAP_ARG = re.compile(r"^trap\.(\d{2})(?:_[a-z0-9_]+)?$")


def checkout() -> Path:
    return Path(ds_agents.__file__).resolve().parents[2]


def smoke_config(root: Path) -> dict[str, Any]:
    try:
        data = read_yaml(root / "bench" / "smoke.yaml") if (root / "bench" / "smoke.yaml").is_file() else None
    except BenchSetupError as error:
        raise BenchSetupError("smoke_invalid", error.message) from None
    workflow = data.get("workflow") if isinstance(data, dict) else None
    traps = data.get("traps", {}) if isinstance(data, dict) else None
    cut = traps.get("cookbook_cut", []) if isinstance(traps, dict) else None
    if (not isinstance(workflow, list) or not all(isinstance(i, str) for i in workflow) or not isinstance(cut, list)
            or not all(isinstance(c, str) for c in cut) or set(data) - {"workflow", "traps"}):
        raise BenchSetupError("smoke_invalid", "bench/smoke.yaml is {workflow: [<task id>...], traps: {cookbook_cut: [...]}}")
    return {"workflow": workflow, "cookbook_cut": cut}


def smoke_ids(root: Path) -> list[str]:
    return smoke_config(root)["workflow"]


def _refuse_test(ids: Sequence[str]) -> None:
    sealed = [i for i in ids if split(i) == "test"]
    if sealed:
        raise BenchSetupError("test_split_refused", f"{', '.join(sealed)} in the sealed test split (EVALUATION section 8)")


def _workflow(root: Path, task_ids: Sequence[str]) -> tuple[list[TaskResult], dict[str, Any], bool]:
    from ds_agents.bench.scorer import RunRecord, score_task

    ids = list(task_ids) or smoke_ids(root)
    tasks = {i: task for i, task in load_tasks(root / "bench" / "tasks").items() if task.suite == "workflow"}
    unknown = [i for i in ids if i not in tasks]
    if unknown:
        raise BenchSetupError("task_unknown", f"no workflow task {', '.join(unknown)} under bench/tasks/workflow")
    _refuse_test(ids)
    records = {}
    for i in ids:
        path = root / "tests" / "bench" / "fixtures" / f"{i}.json"
        if not path.is_file():
            raise BenchSetupError("fixture_missing", f"{i}: no recorded run tests/bench/fixtures/{i}.json")
        try:
            records[i] = RunRecord.model_validate(json.loads(path.read_text(encoding="utf-8")))
        except ValueError as error:                  # JSONDecodeError and pydantic's ValidationError
            raise BenchSetupError("fixture_invalid", f"{i}: {type(error).__name__}") from None
    results = [score_task(tasks[i], records[i], root=root) for i in ids]
    for r in results:
        print(f"{r.id} {'success' if r.success else 'fail'}" + "".join(f"\n    {n}" for n in r.notes))
    summary = {"suite": "workflow", "n": len(results), "successes": sum(r.success for r in results),
               "cost_usd": round(sum(r.cost_usd for r in results), 6), "wall_s": round(sum(r.wall_s for r in results), 3)}
    return results, summary, all(r.success for r in results)


def _trap_tasks(traps_dir: Path) -> dict[int, BenchTask]:
    tasks: dict[int, BenchTask] = {}
    for path in sorted(traps_dir.glob("trap_*.yaml")):
        match = _TRAP_FILE.fullmatch(path.stem)
        task = load_task(path)
        if match is None or t.row_of(task) != int(match[1]) or task.suite != "traps":
            raise BenchSetupError("task_invalid", f"{path.name}: a trap file trap_NN.yaml holds the suite traps task trap.NN_...")
        if int(match[1]) in t.ROWS:
            tasks[int(match[1])] = task
    return tasks


def _traps(root: Path, task_ids: Sequence[str], observer: Any) -> tuple[list[TaskResult], dict[str, Any], bool]:
    cut = smoke_config(root)["cookbook_cut"]
    traps_dir = root / "bench" / "tasks" / "traps"
    held = held_out(traps_dir / "held_out.txt")
    tasks = _trap_tasks(traps_dir)
    rows: set[int] = set(t.ROWS)
    if task_ids:
        matches = {i: _TRAP_ARG.fullmatch(i) for i in task_ids}
        unknown = [i for i, mt in matches.items() if mt is None or int(mt[1]) not in t.ROWS]
        if unknown:
            raise BenchSetupError("task_unknown", f"{', '.join(unknown)} names no row of M5b section 8.3")
        rows = {int(mt[1]) for mt in matches.values()}
        sealed = sorted(rows & held)
        if sealed:
            raise BenchSetupError("test_split_refused", f"trap {', '.join(f'{r:02d}' for r in sealed)} is held out (test split)")
    if observer is None:
        from ds_agents.cli_cookbook import CookbookTestError
        from ds_agents.plan.content import ContentError

        try:
            observer = t.Observer(root)
            observer.catalogue()                       # eager: `known` inside `score_rows` then cannot fail on loading
        except (CookbookTestError, ContentError) as error:
            raise BenchSetupError("content_invalid", str(error)) from None
    start = time.monotonic()
    outcomes = t.score_rows(tasks, rows=rows, held_out=held, cut=cut, known=observer.known, observe=observer)
    rec = t.recall(outcomes)
    for line in t.report_lines(outcomes, rec):
        print(line)
    results = [TaskResult(id=o.task_id, version=o.version, run_id=None,
                          components={"checks": "pass" if o.scored else "fail", **{c: "n/a" for c in (
                              "truth", "must_not", "deliverables", "budget", "rubric", "tier", "cookbooks", "method_choices")}},
                          success=o.scored, cost_usd=0.0, wall_s=o.wall_s, notes=(o.reason, *o.lines))
               for o in outcomes if not o.excluded]
    summary = {"suite": "traps", "n": rec.n, "successes": rec.k, "recall": rec.as_json(outcomes), "cost_usd": 0.0,
               "wall_s": round(time.monotonic() - start, 3)}
    return results, summary, rec.passed


def _write(home: Path, suite: str, mode: str, results: Sequence[TaskResult], summary: dict[str, Any]) -> Path:
    directory = Path(home) / "bench" / "results"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{dt.datetime.now(dt.UTC):%Y%m%dT%H%M%S%fZ}-{suite}-{mode}.jsonl"
    lines = [json.dumps(r.model_dump(mode="json"), sort_keys=True) for r in results] + [json.dumps(summary, sort_keys=True)]
    with open(path, "x", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines) + "\n")
    return path


def run(suite: str, *, mode: str, task_ids: Sequence[str] = (), root: Path, home: Path, observer: Any = None) -> int:
    """One bench run (see the module docstring); returns the exit status."""
    start = time.monotonic()
    try:
        if mode == "live":
            raise BenchSetupError("live_not_built", "the live bench runner (M5b 8.2) is not built in M5-8; use --hermetic")
        if suite == "workflow":
            results, summary, ok = _workflow(Path(root), task_ids)
        else:
            results, summary, ok = _traps(Path(root), task_ids, observer)
    except BenchSetupError as error:
        print(f"{error.code}: {error.message}", file=sys.stderr)
        if error.code != "test_split_refused":     # EVALUATION section 8: a refused run writes nothing
            print(_write(home, suite, mode, (), {"suite": suite, "n": 0, "successes": 0, "cost_usd": 0.0,
                                                 "wall_s": round(time.monotonic() - start, 3), "setup_error": error.code}))
        return 2
    print(_write(home, suite, mode, results, summary))
    return 0 if ok else 1


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m ds_agents.bench.smoke", description="The bench smoke (M5b section 8).")
    parser.add_argument("--suite", choices=("workflow", "traps"), default="workflow")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--hermetic", action="store_true", help="score recorded fixtures (workflow) or section 8.3 (traps)")
    mode.add_argument("--live", action="store_true", help="run each task on the stack (not built in M5-8)")
    parser.add_argument("--tasks", nargs="+", default=[], metavar="ID")
    args = parser.parse_args(argv)
    from ds_agents.config import paths

    return run(args.suite, mode="live" if args.live else "hermetic", task_ids=tuple(args.tasks), root=checkout(),
               home=paths().home)


if __name__ == "__main__":
    sys.exit(main())
