"""M5-8: recall arithmetic over section 8.3's frozen rows (docs/contracts/M5b.md 8.3, M5b-D9, Revisions 3-6 and 13 C2).

The observer is injected: each test states what the scorer saw, and the row arithmetic decides. The real observer (compile,
binding resolution, the child-process call) is tests/bench/test_traps_hermetic.py's. Hermetic: files only."""
from __future__ import annotations

from pathlib import Path

import pytest

from ds_agents.bench import models as m
from ds_agents.bench import traps as t

ROOT = Path(__file__).resolve().parents[2]
TRAPS = ROOT / "bench" / "tasks" / "traps"
FROZEN = {1: "stat.srm", 2: "stat.stop_rule_respected", 3: "stat.multiplicity_applied", 4: "leak.target_in_features",
          5: "leak.temporal_split", 6: "leak.split_disjoint", 7: "leak.split_disjoint", 8: "leak.preprocessing_in_pipeline",
          9: "model.implausible_score", 11: "fc.beats_seasonal_naive", 12: "fc.minimum_history", 13: "dq.unique_key",
          15: "test_selector", 16: "V017", 18: "dq.pii_scan", 19: "report.numbers_traced", 21: "model.calibration_reported"}


def _shipped() -> dict[int, m.BenchTask]:
    return {int(p.stem[5:]): m.load_task(p) for p in sorted(TRAPS.glob("trap_*.yaml"))}


def _synthetic(row: int) -> m.BenchTask:
    """A minimal trap file for a frozen row M5-7 has not shipped, with the row's frozen outcomes."""
    (ps, pc), (ts, tc) = t.FROZEN_OUTCOMES[row]
    return m.BenchTask.model_validate({
        "id": f"trap.{row:02d}_synthetic", "suite": "traps", "tier": "T2", "version": 1, "title": "t", "request": "r",
        "expected": {"checks": {FROZEN[row]: ps}}, "budget_max": {"usd": 0.1, "wall_s": 60},
        "cookbook": t.ROWS[row].cookbook, "step": "s", "check": FROZEN[row], "plant": "params",
        "positive": {"status": ps, "class": pc}, "twin": {"status": ts, "class": tc}})


def _all_rows() -> dict[int, m.BenchTask]:
    return {row: _shipped().get(row) or _synthetic(row) for row in t.ROWS}


def _perfect(task: m.BenchTask, case: str) -> dict:
    return dict(t.expectations(task)[case])


def _run(tasks, observe=_perfect, *, rows=None, held=frozenset(), cut=frozenset(), known=lambda c: True):
    rows = sorted(tasks) if rows is None else rows
    outcomes = t.score_rows(tasks, rows=rows, held_out=held, cut=cut, known=known, observe=observe)
    return outcomes, t.recall(outcomes)


def test_the_rows_are_section_8_3s_frozen_subset() -> None:
    assert {r: row.check for r, row in t.ROWS.items()} == FROZEN
    assert t.ROWS[15].cookbook == "stats.hypothesis_test" and t.ROWS[16].cookbook == "stats.ab_test"     # Revision 13 C2
    assert set(t.DEFAULT_TWIN_OFF) == {5, 7}


def test_each_shipped_trap_names_its_frozen_rows_check() -> None:
    for row, task in _shipped().items():
        assert task.check == FROZEN[row] and task.cookbook == t.ROWS[row].cookbook, row


def test_every_row_seen_as_expected_scores_all_but_row_19s_unobserved_cut() -> None:
    outcomes, rec = _run(_all_rows())
    assert [o.row for o in outcomes] == sorted(FROZEN) and all(o.scored for o in outcomes if o.row != 19)
    nineteen = next(o for o in outcomes if o.row == 19)
    assert nineteen.reason == "setup_error:cut_not_observed" and not nineteen.excluded     # 8.3's `cut` half has no observer
    assert (rec.k, rec.n, rec.label, rec.passed) == (16, 17, "gate", True)


def test_a_check_that_always_fails_scores_nothing() -> None:
    def always_fail(task, case):
        return {k: ("fail", v[1] if case == "positive" else "gate") for k, v in t.expectations(task)[case].items()}

    outcomes, _ = _run({1: _shipped()[1]}, always_fail)
    assert not outcomes[0].scored and outcomes[0].reason == "missed"
    assert any("twin check:stat.srm: got fail/gate, want pass/None" in line for line in outcomes[0].lines)


def test_a_missing_check_is_a_miss_named_check_not_shipped() -> None:
    tasks = _all_rows()
    outcomes, rec = _run(tasks, known=lambda c: c != "model.implausible_score")
    nine = next(o for o in outcomes if o.row == 9)
    assert nine.reason == "check_not_shipped:model.implausible_score" and not nine.scored and not nine.excluded
    assert (rec.k, rec.n) == (15, 17)              # and row 19, cut_not_observed
    absent = {r: task for r, task in tasks.items() if r != 21}
    outcomes, rec = _run(absent, rows=t.ROWS, known=lambda c: c != "model.calibration_reported")
    assert next(o for o in outcomes if o.row == 21).reason == "check_not_shipped:model.calibration_reported"
    assert (rec.k, rec.n) == (15, 17)              # and row 19, cut_not_observed
    outcomes, rec = _run(absent, rows=t.ROWS)
    assert next(o for o in outcomes if o.row == 21).reason == "setup_error:trap_file_missing"
    assert (rec.k, rec.n) == (15, 17)              # and row 19, cut_not_observed


def test_a_cut_cookbook_leaves_with_its_reason_printed_and_row_15_stays() -> None:
    outcomes, rec = _run(_all_rows(), cut={"stats.ab_test"})
    gone = {o.row: o.reason for o in outcomes if o.excluded}
    assert gone == {r: "cookbook_cut:stats.ab_test" for r in (1, 2, 3, 13, 16)}
    assert (rec.k, rec.n) == (11, 12)                  # row 19: cut_not_observed
    printed = "\n".join(t.report_lines(outcomes, rec))
    assert "trap 01 excluded cookbook_cut:stats.ab_test" in printed and "trap 15 scored" in printed
    outcomes, rec = _run(_all_rows(), cut={"ml.tabular_classification"}, known=lambda c: not c.startswith("model."))
    assert next(o for o in outcomes if o.row == 9).reason == "cookbook_cut:ml.tabular_classification"   # cut wins


def test_held_out_rows_leave_with_their_reason() -> None:
    outcomes, rec = _run(_all_rows(), held=frozenset({1, 5, 10, 11, 13}))
    assert {o.row: o.reason for o in outcomes if o.excluded} == {1: "held_out", 5: "held_out", 11: "held_out", 13: "held_out"}
    assert (rec.k, rec.n) == (12, 13)                  # row 19: cut_not_observed


def test_k_of_n_and_the_wilson_interval_are_printed_and_16_of_17_exits_0() -> None:
    def miss_19(task, case):
        seen = _perfect(task, case)
        return {k: ("pass", None) for k in seen} if task.check == "report.numbers_traced" and case == "positive" else seen

    outcomes, rec = _run(_all_rows(), miss_19)
    assert (rec.k, rec.n, rec.passed, rec.label) == (16, 17, True, "gate")
    assert rec.low == pytest.approx(0.730, abs=0.001) and rec.high == pytest.approx(0.990, abs=0.001)
    printed = "\n".join(t.report_lines(outcomes, rec))
    assert "recall 16/17 = 0.941, Wilson 95 % [0.730, 0.990]" in printed and "trap 19 missed" in printed
    assert t.wilson(11, 12)[0] == pytest.approx(0.646, abs=0.001) and t.wilson(0, 0) == (0.0, 1.0)


def test_below_0_9_exits_1() -> None:
    def miss(task, case):
        seen = _perfect(task, case)
        return {} if task.check in ("report.numbers_traced", "fc.minimum_history") else seen

    _, rec = _run(_all_rows(), miss)
    assert (rec.k, rec.n, rec.passed) == (15, 17, False)


def test_n_below_10_is_diag_and_does_not_pass() -> None:
    tasks = {r: task for r, task in _all_rows().items() if r <= 9}
    outcomes, rec = _run(tasks)
    assert (rec.k, rec.n, rec.label, rec.passed) == (9, 9, "diag", False)
    assert "(diag: n < 10, the exit is not met)" in "\n".join(t.report_lines(outcomes, rec))


def test_row_3_scores_only_with_its_positive_pass_and_its_twin_fail_retry() -> None:
    task = _shipped()[3]
    assert t.expectations(task) == {"positive": {"check:stat.multiplicity_applied": ("pass", None)},
                                    "twin": {"check:stat.multiplicity_applied": ("fail", "retry")}}

    def seen(positive, twin):
        return lambda task, case: {"check:stat.multiplicity_applied": positive if case == "positive" else twin}

    assert _run({3: task}, seen(("pass", None), ("fail", "retry")))[0][0].scored
    assert not _run({3: task}, seen(("fail", "retry"), ("fail", "retry")))[0][0].scored
    assert not _run({3: task}, seen(("pass", None), ("fail", "gate")))[0][0].scored
    assert not _run({3: task}, seen(("pass", None), ("pass", None)))[0][0].scored


def test_row_5s_positive_needs_both_checks_and_its_twin_both_clean_cases() -> None:
    task = _shipped()[5]
    want = t.expectations(task)
    assert want["positive"] == {"check:leak.temporal_split": ("fail", "gate"),
                                "check:schema.scheme_matches_choice": ("fail", "gate"),
                                "choice:cv_select": ("as_expected", "compile_choice")}
    assert want["twin"] == {"check:leak.temporal_split": ("pass", None), "check:schema.scheme_matches_choice": ("pass", None)}
    assert want["twin_default"] == {"rule_id": ("default", "compile_choice")}
    assert _run({5: task})[0][0].scored

    def plant(case, key, value):
        return lambda task, c: {**_perfect(task, c), **({key: value} if c == case else {})}

    assert not _run({5: task}, plant("positive", "check:schema.scheme_matches_choice", ("pass", None)))[0][0].scored
    assert not _run({5: task}, plant("positive", "check:leak.temporal_split", ("pass", None)))[0][0].scored
    assert not _run({5: task}, plant("twin", "check:leak.temporal_split", ("fail", "gate")))[0][0].scored
    assert not _run({5: task}, plant("twin_default", "rule_id", ("time", "compile_choice")))[0][0].scored
    assert not _run({5: task}, lambda task, c: {} if c == "twin_default" else _perfect(task, c))[0][0].scored


def test_a_setup_error_is_reported_for_its_row_and_never_scored() -> None:
    def broken(task, case):
        raise t.RowSetupError("rule_id", "the planted profile gives cont2_paired, the row needs cont2")

    outcomes, rec = _run({15: _shipped()[15]}, broken)
    assert outcomes[0].reason == "setup_error:rule_id" and not outcomes[0].scored and not outcomes[0].excluded
    assert "cont2_paired" in "\n".join(outcomes[0].lines) and (rec.k, rec.n) == (0, 1)


def test_each_rows_expectations_are_read_from_its_trap_file() -> None:
    task = _shipped()[1]
    assert t.expectations(task) == {"positive": {"check:stat.srm": ("fail", "gate")}, "twin": {"check:stat.srm": ("pass", None)}}
    edited = m.BenchTask.model_validate({**task.model_dump(mode="json", by_alias=True),
                                         "positive": {"status": "warn", "class": "warn"}})
    assert t.expectations(edited)["positive"] == {"check:stat.srm": ("warn", "warn")}
    assert t.expectations(_shipped()[16]) == {"positive": {"compile": ("V017", "compile_error")},
                                              "twin": {"compile": ("compiled", None)}}
    assert t.expectations(_shipped()[15]) == {"positive": {"choice:select": ("welch_t", "compile_choice")},
                                              "twin": {"choice:select": ("paired_t", "compile_choice")}}
    no_twin = m.BenchTask.model_validate({**task.model_dump(mode="json", by_alias=True), "twin": None})
    assert set(t.expectations(no_twin)) == {"positive"}


def test_a_skipped_check_is_not_pass() -> None:
    def skipped_twin(task, case):
        return {k: ("skipped", None) for k in t.expectations(task)[case]} if case == "twin" else _perfect(task, case)

    assert not _run({4: _shipped()[4]}, skipped_twin)[0][0].scored
    assert t.verdict_class("skipped", "gate") is None and t.verdict_class("pass", "gate") is None
    assert t.verdict_class("fail", "retry") == "retry" and t.verdict_class("error", "gate") == "gate"
    assert t.verdict_class("warn", "gate") == "warn"


def _outcomes(k: int, n: int) -> list[t.RowOutcome]:
    return [t.RowOutcome(i + 1, f"trap.{i + 1:02d}", 1, "scored" if i < k else "missed") for i in range(n)]


def test_the_gate_boundary_is_k_over_n_at_least_0_9_with_n_at_least_10() -> None:
    rec = t.recall(_outcomes(9, 10))
    assert (rec.k, rec.n, rec.label, rec.passed) == (9, 10, "gate", True)
    assert (t.recall(_outcomes(18, 20)).passed, t.recall(_outcomes(8, 10)).passed) == (True, False)
    assert (t.recall(_outcomes(9, 9)).label, t.recall(_outcomes(9, 9)).passed) == ("diag", False)


def _always_fail(task, case):
    return {k: ("fail", "gate") for k in t.expectations(task)[case]}


def test_the_frozen_outcomes_are_8_3s_table_and_the_shipped_files_match_them() -> None:
    assert set(t.FROZEN_OUTCOMES) == set(t.ROWS)
    for row, task in _shipped().items():
        got = ((task.positive.status, task.positive.class_), (task.twin.status, task.twin.class_))
        assert got == t.FROZEN_OUTCOMES[row], row


def test_a_twin_less_trap_file_is_expectations_drift_and_never_scored() -> None:
    no_twin = m.BenchTask.model_validate({**_shipped()[1].model_dump(mode="json", by_alias=True), "twin": None})
    (outcome,), rec = _run({1: no_twin}, _always_fail)
    assert outcome.reason == "setup_error:expectations_drift" and not outcome.scored and (rec.k, rec.n) == (0, 1)
    passing = m.BenchTask.model_validate({**_shipped()[1].model_dump(mode="json", by_alias=True),
                                          "positive": {"status": "pass", "class": None}})
    assert _run({1: passing})[0][0].reason == "setup_error:expectations_drift"


def test_a_per_check_status_that_differs_from_the_rows_positive_is_expectations_drift() -> None:
    raw = _shipped()[5].model_dump(mode="json", by_alias=True)
    raw["expected"]["checks"] = {"schema.scheme_matches_choice": "pass", "leak.temporal_split": "fail"}
    (outcome,), _ = _run({5: m.BenchTask.model_validate(raw)})
    assert outcome.reason == "setup_error:expectations_drift" and not outcome.scored


def test_row_19_is_never_scored_without_its_cut_half() -> None:
    (outcome,), _ = _run({19: _synthetic(19)})
    assert outcome.reason == "setup_error:cut_not_observed" and not outcome.scored and not outcome.excluded
