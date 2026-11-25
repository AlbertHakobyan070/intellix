"""M5-8: the hermetic trap observer on the shipped trap files (docs/contracts/M5b.md 8.3 (a)-(c), Revision 5's rule_id
assertion, Revision 11 A6's child-process rule, Revision 13 C2's trap keys).

Each check-level case compiles the trap's cookbook, binds the step's inputs from the generator data, the planted profile and the
artifact fixtures, resolves the entry through `checks.runner.CheckRunner` (bindings, `skip_when`) and only then calls the pack
function in a child process. Needs the `checks` extra (pandas, numpy, scipy): skipped with that reason when it is missing."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

pytest.importorskip("pandas", reason="the hermetic trap suite needs the checks extra (pandas)")
pytest.importorskip("scipy", reason="the hermetic trap suite needs the checks extra (scipy)")

from ds_agents.bench import models as m  # noqa: E402
from ds_agents.bench import traps as t  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
TRAPS = ROOT / "bench" / "tasks" / "traps"
COMPILING = (1, 2, 3, 4, 13, 15, 16, 18)        # rows whose cookbook compiles today (ml.tabular_classification does not, ML-b)


@pytest.fixture(scope="module")
def observer() -> t.Observer:
    return t.Observer(ROOT)


def _task(row: int, **update) -> m.BenchTask:
    raw = m.read_yaml(TRAPS / f"trap_{row:02d}.yaml")
    return m.BenchTask.model_validate({**raw, **update})


@pytest.mark.parametrize("row", COMPILING)
def test_each_compiling_row_scores_on_the_shipped_tree(observer: t.Observer, row: int) -> None:
    (outcome,) = t.score_rows({row: _task(row)}, rows=[row], held_out=frozenset(), cut=frozenset(), known=observer.known,
                              observe=observer)
    assert outcome.scored, outcome.lines


def test_the_observed_statuses_come_from_the_plan_and_the_pack_function(observer: t.Observer) -> None:
    assert observer(_task(1), "positive") == {"check:stat.srm": ("fail", "gate")}
    assert observer(_task(1), "twin") == {"check:stat.srm": ("pass", None)}
    assert observer(_task(3), "twin") == {"check:stat.multiplicity_applied": ("fail", "retry")}       # on_fail from the plan
    assert observer(_task(18), "positive") == {"check:dq.pii_scan": ("warn", "warn")}
    assert observer(_task(16), "positive") == {"compile": ("V017", "compile_error")}
    assert observer(_task(15), "twin") == {"choice:select": ("paired_t", "compile_choice")}


@pytest.mark.xfail(strict=True, reason="ML-b b6 (M5b 17.9): with the ml packs merged the ML rows compile and row 5's "
                   "schema.scheme_matches_choice errors (its cv_choice fixture is not a tables.evaluate record); b6 makes rows "
                   "5-7 score and removes this marker")
def test_the_ml_rows_are_setup_errors_until_the_cookbook_compiles(observer: t.Observer) -> None:
    for row in (5, 6, 7):
        (outcome,) = t.score_rows({row: _task(row)}, rows=[row], held_out=frozenset(), cut=frozenset(), known=observer.known,
                                  observe=observer)
        assert outcome.scored or outcome.reason == "setup_error:compile_invalid", (row, outcome.reason)
        assert not outcome.excluded


def test_a_planted_profile_that_does_not_give_the_rows_rule_id_is_a_setup_error(observer: t.Observer) -> None:
    task = _task(15, rule_id={"positive": "cont2_paired", "twin": "cont2_paired"})
    with pytest.raises(t.RowSetupError, match="rule_id"):
        observer(task, "positive")
    (outcome,) = t.score_rows({15: task}, rows=[15], held_out=frozenset(), cut=frozenset(), known=observer.known,
                              observe=observer)
    assert outcome.reason == "setup_error:rule_id" and not outcome.scored


def test_an_executor_artifact_without_a_fixture_is_a_setup_error(observer: t.Observer) -> None:
    with pytest.raises(t.RowSetupError, match="artifact_missing:result"):
        observer(_task(3, positive_artifacts={}), "positive")


def test_a_patch_path_that_does_not_exist_is_a_setup_error(observer: t.Observer) -> None:
    with pytest.raises(t.RowSetupError, match="patch_path"):
        observer(_task(16, patch={"step": "profile", "set": {"args.no_such_key": False}}), "positive")
    with pytest.raises(t.RowSetupError, match="patch_path"):
        observer(_task(16, patch={"step": "no_such_step", "set": {"args.outcome_blind": False}}), "positive")


def test_a_skipped_check_is_observed_as_skipped(observer: t.Observer) -> None:
    # trap 18 compiles eda.profile with no target, so leak.target_in_features' skip_when holds on the same step
    task = _task(18, check="leak.target_in_features", expected={"checks": {"leak.target_in_features": "warn"}})
    assert observer(task, "positive") == {"check:leak.target_in_features": ("skipped", None)}


def test_the_child_sees_only_the_minimal_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in {"PATH": "p", "SYSTEMROOT": "s", "TEMP": "t", "TMP": "u", "HOME": "h", "OPENAI_API_KEY": "x" * 20,
                        "DSA_DB_URL": "postgres://u:pw@h/db", "DS_AGENTS_HOME": "A:/x"}.items():
        monkeypatch.setenv(name, value)
    env = t.child_env()
    assert set(env) <= {"PATH", "SYSTEMROOT", "TEMP", "TMP"} and env["PATH"] == "p"
    monkeypatch.setenv("TMP_TOKEN", "y" * 20)
    assert "TMP_TOKEN" not in t.child_env()


def test_the_child_profile_matches_the_trap_fixture_the_profiler_wrote(observer: t.Observer) -> None:
    """The default twin of rows 5 and 7 needs a profile the trap files do not carry; the child computes it with the kernel's
    profiler (pii.scan off, as the ML fixtures were made). On trap 7's positive data it gives the fixture byte for byte."""
    task = _task(7)
    csv = observer.data(task, {})["dataset"]
    args = {"target": "churned", "time_column": None, "group_column": None}
    got = t.child_profile(ROOT, csv, args)
    assert got == json.loads((TRAPS / task.positive_profile).read_bytes())
