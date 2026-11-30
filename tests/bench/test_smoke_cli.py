"""M5-8: `python -m ds_agents.bench.smoke` exit statuses and the results file (docs/contracts/M5b.md 8.2, 8.4).

Exit 1 on a failed task, 2 on a setup error (a summary-only results file naming the code, except a refused test-split run,
which writes nothing: EVALUATION section 8), the results file written on failure; the traps suite exits 0 exactly when
k/n >= 0.9 with n >= 10. Hermetic: a temporary checkout and DS_AGENTS_HOME; the trap observer is injected."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from ds_agents.bench import smoke
from ds_agents.bench import traps as t

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = Path(__file__).parent / "fixtures"
WF = "wf.ab_conversion_lift_01"


def _checkout(tmp_path: Path) -> Path:
    root = tmp_path / "checkout"
    (root / "bench" / "tasks").mkdir(parents=True)
    shutil.copytree(ROOT / "bench" / "tasks" / "workflow", root / "bench" / "tasks" / "workflow")
    shutil.copytree(ROOT / "bench" / "tasks" / "traps", root / "bench" / "tasks" / "traps",
                    ignore=shutil.ignore_patterns("fixtures"))
    shutil.copy(ROOT / "bench" / "smoke.yaml", root / "bench" / "smoke.yaml")
    shutil.copytree(FIXTURES, root / "tests" / "bench" / "fixtures")
    (root / "bench" / "tasks" / "traps" / "held_out.txt").write_text("trap.10\ntrap.14\ntrap.17\ntrap.20\ntrap.22\n",
                                                                     encoding="utf-8")
    return root


def _results(home: Path) -> list[Path]:
    return sorted((home / "bench" / "results").glob("*.jsonl")) if (home / "bench" / "results").is_dir() else []


def _lines(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_the_shipped_smoke_list_names_one_dev_task_per_stable_wave_1_t2_cookbook() -> None:
    from ds_agents.bench import models as m
    from ds_agents.plan.catalogue import load_catalogue

    ids = smoke.smoke_ids(ROOT)
    tasks = {i: m.load_task(ROOT / "bench" / "tasks" / "workflow" / f"{i}.yaml") for i in ids}
    catalogue = load_catalogue(ROOT)
    stable = {c for c in smoke.WAVE1 if c in catalogue.cookbooks and catalogue.cookbooks[c].spec.status == "stable"
              and "T2" in catalogue.cookbooks[c].spec.budgets}
    assert stable == {"eda.profile", "stats.ab_test", "ml.tabular_classification"}
    assert stable <= {c for task in tasks.values() for c in task.expected.cookbooks}
    assert all(m.split(i) == "dev" and task.tier == "T2" and task.suite == "workflow" for i, task in tasks.items())


def test_workflow_hermetic_all_succeed_exits_0_and_writes_the_results(tmp_path: Path, capsys) -> None:
    root, home = _checkout(tmp_path), tmp_path / "home"
    assert smoke.run("workflow", mode="hermetic", root=root, home=home) == 0
    (path,) = _results(home)
    assert path.name.endswith("-workflow-hermetic.jsonl")
    lines = _lines(path)
    ids = smoke.smoke_ids(root)
    assert [r["id"] for r in lines[:-1]] == ids and all(r["success"] for r in lines[:-1])
    assert set(lines[-1]) == {"suite", "n", "successes", "cost_usd", "wall_s"}
    assert (lines[-1]["suite"], lines[-1]["n"], lines[-1]["successes"]) == ("workflow", len(ids), len(ids))
    assert str(path) in capsys.readouterr().out


def test_a_failed_task_exits_1_and_the_results_file_is_written(tmp_path: Path) -> None:
    root, home = _checkout(tmp_path), tmp_path / "home"
    fixture = root / "tests" / "bench" / "fixtures" / f"{WF}.json"
    record = json.loads(fixture.read_text(encoding="utf-8"))
    record["checks"]["stat.srm"] = "fail"
    fixture.write_text(json.dumps(record), encoding="utf-8")
    assert smoke.run("workflow", mode="hermetic", root=root, home=home) == 1
    lines = _lines(_results(home)[0])
    failed = next(r for r in lines if r.get("id") == WF)
    assert not failed["success"] and failed["components"]["checks"] == "fail"
    assert lines[-1]["successes"] == lines[-1]["n"] - 1


def _setup_error_file(home: Path, suite: str, mode: str, code: str) -> None:
    (path,) = _results(home)
    assert path.name.endswith(f"-{suite}-{mode}.jsonl")
    (summary,) = _lines(path)
    assert set(summary) == {"suite", "n", "successes", "cost_usd", "wall_s", "setup_error"}
    assert (summary["suite"], summary["n"], summary["successes"], summary["cost_usd"], summary["setup_error"]) == (
        suite, 0, 0, 0.0, code)


@pytest.mark.parametrize("case", ["fixture_missing", "smoke_invalid", "task_unknown", "test_split", "live", "rubric_missing",
                                  "rubric_invalid"])
def test_a_setup_error_exits_2_and_writes_a_summary_only_file(tmp_path: Path, case: str, capsys) -> None:
    root, home = _checkout(tmp_path), tmp_path / "home"
    kwargs: dict = {"mode": "hermetic"}
    if case == "fixture_missing":
        (root / "tests" / "bench" / "fixtures" / f"{WF}.json").unlink()
    elif case == "smoke_invalid":
        (root / "bench" / "smoke.yaml").write_text("workflow: [x\n", encoding="utf-8")
    elif case == "task_unknown":
        kwargs["task_ids"] = ("wf.no_such_task",)
    elif case == "test_split":
        shutil.copy(root / "bench" / "tasks" / "workflow" / f"{WF}.yaml",
                    root / "bench" / "tasks" / "workflow" / "wf.ab_conversion_lift_02.yaml")
        text = (root / "bench" / "tasks" / "workflow" / "wf.ab_conversion_lift_02.yaml").read_text(encoding="utf-8")
        (root / "bench" / "tasks" / "workflow" / "wf.ab_conversion_lift_02.yaml").write_text(
            text.replace(f"id: {WF}", "id: wf.ab_conversion_lift_02"), encoding="utf-8")
        kwargs["task_ids"] = ("wf.ab_conversion_lift_02",)
    elif case in ("rubric_missing", "rubric_invalid"):
        task = root / "bench" / "tasks" / "workflow" / "wf.eda_profile_churn_01.yaml"
        rubric = "skills/no/such.md" if case == "rubric_missing" else "skills/bad.md"
        task.write_text(task.read_text(encoding="utf-8") + f"rubrics: [{rubric}]\n", encoding="utf-8")
        (root / "skills").mkdir()
        (root / "skills" / "bad.md").write_text("no front matter\n", encoding="utf-8")
    else:
        kwargs["mode"] = "live"
    assert smoke.run("workflow", root=root, home=home, **kwargs) == 2
    err = capsys.readouterr().err
    code = {"fixture_missing": "fixture_missing", "smoke_invalid": "smoke_invalid", "task_unknown": "task_unknown",
            "test_split": "test_split_refused", "live": "live_not_built", "rubric_missing": "rubric_missing",
            "rubric_invalid": "rubric_invalid"}[case]
    assert err.startswith(code + ":"), err
    if case == "test_split":
        assert _results(home) == []                  # EVALUATION section 8: a refused run writes nothing
    else:
        _setup_error_file(home, "workflow", kwargs["mode"], code)


# --- the traps suite ---------------------------------------------------------------------------------------------------------


class _Fake:
    """An observer that sees every expectation, except the rows named in `miss`."""

    def __init__(self, miss: set[int] = frozenset()) -> None:
        self.miss = miss

    def known(self, check: str) -> bool:
        return True

    def __call__(self, task, case):
        return {} if int(task.id[5:7]) in self.miss else dict(t.expectations(task)[case])


def test_traps_with_17_rows_and_one_miss_exits_0(tmp_path: Path, capsys) -> None:
    root, home = _checkout(tmp_path), tmp_path / "home"
    shipped = {int(p.stem[5:]) for p in (root / "bench" / "tasks" / "traps").glob("trap_*.yaml")}
    for row in set(t.ROWS) - shipped:                       # synthetic files for the rows M5-7 has not shipped
        (root / "bench" / "tasks" / "traps" / f"trap_{row:02d}.yaml").write_text(_synthetic_yaml(row), encoding="utf-8")
    assert smoke.run("traps", mode="hermetic", root=root, home=home, observer=_Fake({19})) == 0
    lines = _lines(_results(home)[0])
    summary = lines[-1]
    assert (summary["n"], summary["successes"]) == (17, 16) and summary["recall"]["label"] == "gate"
    assert summary["recall"]["wilson_95"][0] == pytest.approx(0.730, abs=0.001)
    out = capsys.readouterr().out
    assert "recall 16/17" in out and "trap 19 missed" in out


def test_traps_below_10_rows_is_diag_and_exits_1_with_the_file_written(tmp_path: Path, capsys) -> None:
    root, home = _checkout(tmp_path), tmp_path / "home"
    assert smoke.run("traps", mode="hermetic", root=root, home=home, observer=_Fake(),
                     task_ids=("trap.01_srm", "trap.02_peeking")) == 1
    summary = _lines(_results(home)[0])[-1]
    assert (summary["n"], summary["successes"], summary["recall"]["label"]) == (2, 2, "diag")
    assert "diag" in capsys.readouterr().out


def test_the_shipped_traps_pass_the_gate_and_name_each_row_not_shipped(tmp_path: Path, capsys) -> None:
    # Wave 32 shipped rows 11 and 12: only row 19 is missing, 16/17 = 0.941 >= 0.9, so the run exits 0.
    root, home = _checkout(tmp_path), tmp_path / "home"
    assert smoke.run("traps", mode="hermetic", root=root, home=home, observer=_Fake()) == 0
    out = capsys.readouterr().out
    for row in sorted(set(t.ROWS) - {int(p.stem[5:]) for p in (root / "bench" / "tasks" / "traps").glob("trap_*.yaml")}):
        assert f"trap {row:02d} missed setup_error:trap_file_missing" in out


def test_traps_without_the_held_out_list_is_a_setup_error(tmp_path: Path, capsys) -> None:
    root, home = _checkout(tmp_path), tmp_path / "home"
    (root / "bench" / "tasks" / "traps" / "held_out.txt").unlink()
    assert smoke.run("traps", mode="hermetic", root=root, home=home, observer=_Fake()) == 2
    assert capsys.readouterr().err.startswith("held_out_missing:")
    _setup_error_file(home, "traps", "hermetic", "held_out_missing")


def test_content_the_observer_cannot_load_is_a_setup_error(tmp_path: Path, capsys, monkeypatch: pytest.MonkeyPatch) -> None:
    from ds_agents import cli_cookbook

    root, home = _checkout(tmp_path), tmp_path / "home"
    assert smoke.run("traps", mode="hermetic", root=root, home=home) == 2           # no images/ds-py: design_module_missing
    err = capsys.readouterr().err
    assert err.startswith("content_invalid:") and "design_module_missing" in err
    monkeypatch.setattr(cli_cookbook, "load_design", lambda checkout: None)
    assert smoke.run("traps", mode="hermetic", root=root, home=home / "2") == 2     # no cookbooks/: the catalogue fails
    assert capsys.readouterr().err.startswith("content_invalid:")
    _setup_error_file(home / "2", "traps", "hermetic", "content_invalid")


def test_a_held_out_trap_named_on_the_command_line_is_refused(tmp_path: Path, capsys) -> None:
    root, home = _checkout(tmp_path), tmp_path / "home"
    (root / "bench" / "tasks" / "traps" / "held_out.txt").write_text("trap.01\ntrap.10\ntrap.14\ntrap.17\ntrap.20\n",
                                                                     encoding="utf-8")
    assert smoke.run("traps", mode="hermetic", root=root, home=home, observer=_Fake(), task_ids=("trap.01_srm",)) == 2
    assert _results(home) == [] and capsys.readouterr().err.startswith("test_split_refused:")


def test_main_parses_the_frozen_flags(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen = {}
    monkeypatch.setattr(smoke, "run", lambda suite, **kw: seen.update(suite=suite, **kw) or 0)
    monkeypatch.setattr(smoke, "checkout", lambda: tmp_path)
    monkeypatch.setenv("DS_AGENTS_HOME", str(tmp_path / "home"))
    assert smoke.main(["--suite", "traps", "--hermetic", "--tasks", "trap.01_srm", "trap.02_peeking"]) == 0
    assert seen["suite"] == "traps" and seen["mode"] == "hermetic" and seen["task_ids"] == ("trap.01_srm", "trap.02_peeking")
    assert smoke.main([]) == 0 and seen["suite"] == "workflow" and seen["mode"] == "hermetic"
    assert smoke.main(["--live"]) == 0 and seen["mode"] == "live"
    with pytest.raises(SystemExit):
        smoke.main(["--hermetic", "--live"])


def _synthetic_yaml(row: int) -> str:
    check = t.ROWS[row].check
    (ps, pc), (ts, tc) = t.FROZEN_OUTCOMES[row]
    return (f"id: trap.{row:02d}_synthetic\nsuite: traps\ntier: T2\nversion: 1\ntitle: t\nrequest: r\n"
            f"budget_max: {{usd: 0.1, wall_s: 60}}\nexpected: {{checks: {{{check}: {ps}}}}}\n"
            f"cookbook: {t.ROWS[row].cookbook}\nstep: s\ncheck: {check}\nplant: params\n"
            f"positive: {{status: {ps}, class: {pc or 'null'}}}\ntwin: {{status: {ts}, class: {tc or 'null'}}}\n")
