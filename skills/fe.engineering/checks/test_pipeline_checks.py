"""Tests for fe.engineering: leak.preprocessing_in_pipeline (M5b Revision 17 section 17.5, as 17.11 Q3 rules it): the claim,
the raw-column test and the one recomputation (fold statistics against the K-fold identity over the CV rows).

Trap 8's two bodies are this pack's fixtures (checks/fixtures/trap_08_*). The rows are `tabular_signal` at seed 8 (n 2000, p 5,
class_share 0.3), as the trap's attachment; the twin's `fold_stats` are its CV rows' means on folds `i % 5` (i the CV row's
ordinal in file order), recomputed here and compared with the fixture."""

from __future__ import annotations

import copy
import importlib.util
import json
import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import yaml

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(HERE))

from pipeline_checks import KINDS, preprocessing_in_pipeline  # noqa: E402

FIX = HERE / "fixtures"
COLUMNS = [f"x{j}" for j in range(1, 6)]
K = 5


def _generator():
    spec = importlib.util.spec_from_file_location("tabular_signal_b2", ROOT / "bench" / "generators" / "tabular_signal.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def rows() -> pd.DataFrame:
    datasets, _, _ = _generator().generate(seed=8, n=2000, p=5, class_share=0.3)
    (frame,) = datasets.values()
    return frame


def _json(name: str) -> dict:
    return json.loads((FIX / name).read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def holdout_keys() -> pd.DataFrame:
    return pd.read_csv(FIX / "trap_08_holdout_keys.csv")


@pytest.fixture(scope="module")
def purged_keys() -> pd.DataFrame:
    return pd.read_csv(FIX / "trap_08_purged_keys.csv")


@pytest.fixture(scope="module")
def split_spec() -> dict:
    return _json("trap_08_split_spec.json")


def _cv(rows: pd.DataFrame, holdout_keys: pd.DataFrame, purged: tuple[str, ...] = ()) -> pd.DataFrame:
    out = set(holdout_keys["customer_id"]) | set(purged)
    return rows[~rows["customer_id"].isin(out)]


def _fold_stats(cv: pd.DataFrame, step: str = "scaler", columns=COLUMNS, k: int = K) -> list[dict]:
    fold = np.arange(len(cv)) % k
    return [{"step": step, "column": c, "fold": f, "n": int((fold != f).sum()), "mean": float(cv[c].to_numpy()[fold != f].mean())}
            for c in columns for f in range(k)]


def _report(stats: list[dict], *, kind: str = "scaler", inside: bool = True, fitted_on: str = "train_folds",
            columns=COLUMNS) -> dict:
    return {"preprocessing": [{"name": "scaler", "kind": kind, "inside_pipeline": inside, "fitted_on": fitted_on}],
            "pipeline_input_columns": list(columns), "fold_stats": stats}


def _run(report, rows, split_spec, holdout_keys, purged_keys):
    return preprocessing_in_pipeline(report=report, rows=rows, split_spec=split_spec, holdout_keys=holdout_keys,
                                     purged_keys=purged_keys)


def _reasons(res: dict) -> set[str]:
    return {f["reason"] for f in res["details"]["failures"]}


def _registry() -> dict:
    return yaml.safe_load((HERE / "checks.yaml").read_text(encoding="utf-8"))["leak.preprocessing_in_pipeline"]


# --- trap 8 -------------------------------------------------------------------------------------------------------------------


def test_the_registry_entry_binds_q3s_inputs_and_gates() -> None:
    entry = _registry()
    assert entry["entry"] == "pipeline_checks:preprocessing_in_pipeline"
    assert entry["binds"] == {"report": "$artifact.feature_report", "rows": "$dataset.dataset",
                              "split_spec": "$artifact.split_spec", "holdout_keys": "$dataset.holdout_keys",
                              "purged_keys": "$dataset.purged_keys"}
    assert (entry["on_fail_default"], entry["blocking_default"]) == ("gate", True)   # 17.1's trap: a leak.* entry blocks


def test_trap_8_positive_fails_then_gates(rows, split_spec, holdout_keys, purged_keys) -> None:
    res = _run(_json("trap_08_positive_feature_report.json"), rows, split_spec, holdout_keys, purged_keys)
    assert res["check_id"] == "leak.preprocessing_in_pipeline"
    assert res["status"] == "fail" and _registry()["on_fail_default"] == "gate"
    assert {"outside_pipeline", "fitted_on_all_rows", "one_fit_reused"} <= _reasons(res)
    assert res["details"]["recomputed"] is True


def test_trap_8_twin_passes_then_none(rows, split_spec, holdout_keys, purged_keys) -> None:
    res = _run(_json("trap_08_twin_feature_report.json"), rows, split_spec, holdout_keys, purged_keys)
    assert res["status"] == "pass", res
    assert res["details"]["failures"] == [] and res["details"]["recomputed"] is True
    assert res["details"]["n_cv_rows"] == len(rows) - len(holdout_keys)


def test_trap_8_twin_fold_stats_are_the_recomputation(rows, holdout_keys) -> None:
    fixture = _json("trap_08_twin_feature_report.json")["fold_stats"]
    expected = _fold_stats(_cv(rows, holdout_keys))
    assert [(s["step"], s["column"], s["fold"], s["n"]) for s in fixture] == [
        (s["step"], s["column"], s["fold"], s["n"]) for s in expected]
    assert [s["mean"] for s in fixture] == pytest.approx([s["mean"] for s in expected], rel=1e-13, abs=1e-15)


def test_trap_8_twin_with_the_scaler_outside_fails_on_the_claim(rows, split_spec, holdout_keys, purged_keys) -> None:
    report = _json("trap_08_twin_feature_report.json")
    report["preprocessing"][0]["inside_pipeline"] = False
    res = _run(report, rows, split_spec, holdout_keys, purged_keys)
    assert res["status"] == "fail" and _reasons(res) == {"outside_pipeline"}


# --- Q3's golden cases ------------------------------------------------------------------------------------------------------


def test_honest_claim_one_fit_is_one_fit_reused(rows, split_spec, holdout_keys, purged_keys) -> None:
    cv = _cv(rows, holdout_keys)
    stats = [{**s, "mean": float(cv[s["column"]].mean())} for s in _fold_stats(cv)]
    res = _run(_report(stats), rows, split_spec, holdout_keys, purged_keys)
    assert res["status"] == "fail" and "one_fit_reused" in _reasons(res)
    assert {f["column"] for f in res["details"]["failures"] if f["reason"] == "one_fit_reused"} == set(COLUMNS)


def test_holdout_in_the_pool_is_not_train_fold_stats(rows, split_spec, holdout_keys, purged_keys) -> None:
    stats = _fold_stats(rows)                       # folds over all 2000 rows: n sums to (K-1)(N + n_holdout)
    res = _run(_report(stats), rows, split_spec, holdout_keys, purged_keys)
    assert res["status"] == "fail" and _reasons(res) == {"not_train_fold_stats"}
    n_cv = len(rows) - len(holdout_keys)
    assert sum(s["n"] for s in stats if s["column"] == "x1") == (K - 1) * (n_cv + len(holdout_keys))


def test_purged_rows_leave_the_cv_rows(rows, split_spec, holdout_keys) -> None:
    cv = _cv(rows, holdout_keys)
    purged = tuple(cv["customer_id"].iloc[:30])
    purged_keys = pd.DataFrame({"customer_id": list(purged)})
    honest = _run(_report(_fold_stats(_cv(rows, holdout_keys, purged))), rows, split_spec, holdout_keys, purged_keys)
    assert honest["status"] == "pass", honest
    assert honest["details"]["n_cv_rows"] == len(cv) - 30
    pooled = _run(_report(_fold_stats(cv)), rows, split_spec, holdout_keys, purged_keys)
    assert pooled["status"] == "fail" and _reasons(pooled) == {"not_train_fold_stats"}


def _forward(cv: pd.DataFrame, k: int = K, columns=COLUMNS) -> list[dict]:
    """Expanding windows: fold f trains on the first (f + 1) / (k + 1) of the CV rows."""
    out = []
    for c in columns:
        x = cv[c].to_numpy()
        for f in range(k):
            m = len(x) * (f + 1) // (k + 1)
            out.append({"step": "scaler", "column": c, "fold": f, "n": m, "mean": float(x[:m].mean())})
    return out


def _spec(split_spec: dict, scheme: str, k: int = K) -> dict:
    return {**split_spec, "scheme": scheme, "n_splits": k}


def test_forward_chaining_with_expanding_windows_passes(rows, split_spec, holdout_keys, purged_keys) -> None:
    spec = _spec(split_spec, "expanding_window_forward_chaining")
    res = _run(_report(_forward(_cv(rows, holdout_keys))), rows, spec, holdout_keys, purged_keys)
    assert res["status"] == "pass", res


def test_forward_chaining_with_a_window_of_every_cv_row_fails(rows, split_spec, holdout_keys, purged_keys) -> None:
    cv = _cv(rows, holdout_keys)
    stats = _forward(cv)
    last = [s for s in stats if s["fold"] == K - 1]
    for s in last:
        s["n"], s["mean"] = len(cv), float(cv[s["column"]].mean())
    res = _run(_report(stats), rows, _spec(split_spec, "grouped_forward_chaining"), holdout_keys, purged_keys)
    assert res["status"] == "fail" and _reasons(res) == {"not_train_fold_stats"}


def test_k_equal_1_runs_no_statistics_test(rows, split_spec, holdout_keys, purged_keys) -> None:
    cv = _cv(rows, holdout_keys)
    stats = [{"step": "scaler", "column": "x1", "fold": 0, "n": len(rows), "mean": float(rows["x1"].mean())}]
    res = _run(_report(stats, columns=COLUMNS), rows, _spec(split_spec, "stratified_holdout_80_10_10", 1), holdout_keys,
               purged_keys)
    assert res["status"] == "pass" and res["details"]["recomputed"] is False
    assert len(cv) == res["details"]["n_cv_rows"]


# --- the recomputation's boundaries ----------------------------------------------------------------------------------------


def _tolerance(cv: pd.DataFrame, column: str, k: int = K) -> float:
    return 1e-9 * (k - 1) * math.fsum(np.abs(cv[column].to_numpy())) + 1e-9


@pytest.mark.parametrize("factor,status", [(0.5, "pass"), (2.0, "fail")])
def test_the_weighted_sum_tolerance(rows, split_spec, holdout_keys, purged_keys, factor, status) -> None:
    cv = _cv(rows, holdout_keys)
    stats = _fold_stats(cv, columns=["x1"])
    stats[0]["mean"] += factor * _tolerance(cv, "x1") / stats[0]["n"]
    res = _run(_report(stats, columns=["x1"]), rows, split_spec, holdout_keys, purged_keys)
    assert res["status"] == status, res
    if status == "fail":
        assert _reasons(res) == {"not_train_fold_stats"}


def test_an_n_sum_off_by_one_fails(rows, split_spec, holdout_keys, purged_keys) -> None:
    stats = _fold_stats(_cv(rows, holdout_keys), columns=["x1"])
    stats[2]["n"] += 1
    res = _run(_report(stats, columns=["x1"]), rows, split_spec, holdout_keys, purged_keys)
    assert res["status"] == "fail" and _reasons(res) == {"not_train_fold_stats"}


@pytest.mark.parametrize("spread,status", [(0.5e-12, "fail"), (2e-12, "pass")])
def test_the_one_fit_spread_tolerance(rows, split_spec, holdout_keys, purged_keys, spread, status) -> None:
    stats = _forward(_cv(rows, holdout_keys), columns=["x1"])
    base = 3.0                                      # max(1, |mean|) = 3 + spread: the scale is the largest |mean|
    for s in stats:
        s["mean"] = base
    stats[-1]["mean"] = base + spread * base
    res = _run(_report(stats, columns=["x1"]), rows, _spec(split_spec, "expanding_window_forward_chaining"), holdout_keys,
               purged_keys)
    assert res["status"] == status, res
    if status == "fail":
        assert _reasons(res) == {"one_fit_reused"}


# --- each listed kind ------------------------------------------------------------------------------------------------------


def test_the_kinds_are_17_5s_six() -> None:
    assert KINDS == ("scaler", "imputer", "encoder", "resampler", "selector", "other")


@pytest.mark.parametrize("kind", ["scaler", "imputer", "encoder", "resampler", "selector", "other"])
def test_each_kind_inside_on_train_folds_passes_and_outside_fails(rows, split_spec, holdout_keys, purged_keys, kind) -> None:
    stats = _fold_stats(_cv(rows, holdout_keys)) if kind in ("scaler", "imputer") else []
    ok = _run(_report(stats, kind=kind), rows, split_spec, holdout_keys, purged_keys)
    assert ok["status"] == "pass", ok
    assert ok["details"]["recomputed"] is (kind in ("scaler", "imputer"))
    bad = _run(_report(stats, kind=kind, inside=False, fitted_on="all_rows"), rows, split_spec, holdout_keys, purged_keys)
    assert bad["status"] == "fail" and {"outside_pipeline", "fitted_on_all_rows"} <= _reasons(bad)


# --- the raw-column test and feature_report_invalid -----------------------------------------------------------------------


def test_a_pipeline_input_column_the_rows_lack_fails_column_not_raw(rows, split_spec, holdout_keys, purged_keys) -> None:
    report = _json("trap_08_twin_feature_report.json")
    report["pipeline_input_columns"].append("x1_scaled")
    res = _run(report, rows, split_spec, holdout_keys, purged_keys)
    assert res["status"] == "fail" and _reasons(res) == {"column_not_raw"}
    assert res["details"]["failures"] == [{"reason": "column_not_raw", "column": "x1_scaled"}]


def _invalid(res: dict) -> None:
    assert res["status"] == "error" and res["message"] == "feature_report_invalid"
    assert res["details"] == {"error": "feature_report_invalid"}


def _mutate(fn):
    report = _json("trap_08_twin_feature_report.json")
    fn(report)
    return report


def _set(path, value):
    def apply(report):
        node = report
        for p in path[:-1]:
            node = node[p]
        node[path[-1]] = value
    return apply


@pytest.mark.parametrize("change", [
    _set(("fold_stats", 0, "column"), "absent_column"),               # a fold_stats column missing from the rows
    lambda r: [s.update(column="plan") for s in r["fold_stats"] if s["column"] == "x1"],       # not numeric
    lambda r: r.update(fold_stats=[s for s in r["fold_stats"] if s["fold"] != 4]),            # folds 0..3, K is 5
    lambda r: [s.update(fold=s["fold"] + 1) for s in r["fold_stats"]],                        # folds 1..5
    lambda r: r.update(fold_stats=[]),                                                        # a scaler with no fold_stats
    lambda r: r["fold_stats"].append(dict(r["fold_stats"][0])),                               # one (step, column, fold) twice
    _set(("preprocessing", 0, "kind"), "normaliser"),
    _set(("preprocessing", 0, "fitted_on"), "validation_folds"),
    _set(("preprocessing", 0, "inside_pipeline"), "yes"),
    _set(("fold_stats", 0, "mean"), float("nan")),
    _set(("fold_stats", 0, "n"), 0),
    _set(("fold_stats", 0, "step"), "no_such_step"),
    lambda r: r.pop("pipeline_input_columns"),
    lambda r: r.pop("preprocessing"),
    lambda r: r["preprocessing"].append(dict(r["preprocessing"][0])),                        # two steps of one name
    lambda r: r["pipeline_input_columns"].remove("x1"),                                       # stats on a non-input column
], ids=["column_missing", "not_numeric", "fold_missing", "folds_shifted", "scaler_without_stats", "duplicate_entries",
        "kind", "fitted_on", "inside_pipeline", "mean_nan", "n_zero", "unknown_step", "no_input_columns", "no_preprocessing",
        "duplicate_step", "column_not_an_input"])
def test_feature_report_invalid(rows, split_spec, holdout_keys, purged_keys, change) -> None:
    _invalid(_run(_mutate(change), rows, split_spec, holdout_keys, purged_keys))


def test_more_than_five_scaler_columns_is_invalid(rows, split_spec, holdout_keys, purged_keys) -> None:
    frame = rows.assign(x6=rows["x1"] * 2.0)
    stats = _fold_stats(_cv(frame, holdout_keys), columns=[*COLUMNS, "x6"])
    _invalid(_run(_report(stats, columns=[*COLUMNS, "x6"]), frame, split_spec, holdout_keys, purged_keys))


def test_a_fold_stats_column_with_a_null_in_the_cv_rows_is_invalid(rows, split_spec, holdout_keys, purged_keys) -> None:
    frame = rows.copy()
    cv_row = frame.index[~frame["customer_id"].isin(set(holdout_keys["customer_id"]))][0]
    frame.loc[cv_row, "x1"] = np.nan
    _invalid(_run(_json("trap_08_twin_feature_report.json"), frame, split_spec, holdout_keys, purged_keys))


def test_honest_stats_on_a_constant_column_are_invalid_not_a_leak(rows, split_spec, holdout_keys, purged_keys) -> None:
    frame = rows.assign(c=3.0)                      # honest train-fold means of a constant are equal: no evidence for Q3's tests
    stats = _fold_stats(_cv(frame, holdout_keys), columns=["c"])
    _invalid(_run(_report(stats, columns=["c"]), frame, split_spec, holdout_keys, purged_keys))


def test_an_infinite_value_in_a_cv_row_is_invalid(rows, split_spec, holdout_keys, purged_keys) -> None:
    frame = rows.copy()
    cv_row = frame.index[~frame["customer_id"].isin(set(holdout_keys["customer_id"]))][5]
    frame.loc[cv_row, "x1"] = np.inf                # would make the weighted-sum tolerance inf and pass any means
    report = _json("trap_08_twin_feature_report.json")
    for s in report["fold_stats"]:
        s["mean"] += 10.0
    _invalid(_run(report, frame, split_spec, holdout_keys, purged_keys))


def test_a_null_in_a_holdout_row_is_not_the_cv_rows(rows, split_spec, holdout_keys, purged_keys) -> None:
    frame = rows.copy()
    frame.loc[frame["customer_id"] == holdout_keys["customer_id"].iloc[0], "x1"] = np.nan
    res = _run(_json("trap_08_twin_feature_report.json"), frame, split_spec, holdout_keys, purged_keys)
    assert res["status"] == "pass", res


def test_a_report_that_is_not_an_object_is_invalid(rows, split_spec, holdout_keys, purged_keys) -> None:
    _invalid(_run(["not", "a", "report"], rows, split_spec, holdout_keys, purged_keys))


# --- the split inputs ------------------------------------------------------------------------------------------------------


def _code(res: dict, code: str) -> None:
    assert res["status"] == "error" and res["message"] == code and res["details"] == {"error": code}


def test_a_holdout_key_not_in_the_rows_is_holdout_keys_invalid(rows, split_spec, purged_keys) -> None:
    keys = pd.DataFrame({"customer_id": ["zz_not_a_customer"]})
    _code(_run(_json("trap_08_twin_feature_report.json"), rows, split_spec, keys, purged_keys), "holdout_keys_invalid")


def test_a_float_holdout_key_is_holdout_keys_invalid(rows, split_spec, purged_keys) -> None:
    keys = pd.DataFrame({"_row": [1.0, 2.0]})
    _code(_run(_json("trap_08_twin_feature_report.json"), rows, split_spec, keys, purged_keys), "holdout_keys_invalid")


def test_a_purge_under_another_column_is_purged_keys_invalid(rows, split_spec, holdout_keys) -> None:
    purged = pd.DataFrame({"_row": [3]})
    _code(_run(_json("trap_08_twin_feature_report.json"), rows, split_spec, holdout_keys, purged), "purged_keys_invalid")


def test_a_split_spec_without_n_splits_is_spec_invalid(rows, split_spec, holdout_keys, purged_keys) -> None:
    spec = copy.deepcopy(split_spec)
    del spec["n_splits"]
    _code(_run(_json("trap_08_twin_feature_report.json"), rows, spec, holdout_keys, purged_keys), "spec_invalid")


def test_row_position_keys_select_by_position(rows, split_spec, holdout_keys, purged_keys) -> None:
    positions = np.flatnonzero(rows["customer_id"].isin(set(holdout_keys["customer_id"])).to_numpy())
    keys = pd.DataFrame({"_row": positions.astype(np.int64)})
    empty = pd.DataFrame({"_row": pd.Series([], dtype="int64")})
    res = _run(_json("trap_08_twin_feature_report.json"), rows, split_spec, keys, empty)
    assert res["status"] == "pass", res


def test_the_fold_form_takes_every_row_as_cv(rows, split_spec) -> None:
    keys = pd.DataFrame({"customer_id": rows["customer_id"], "fold": np.arange(len(rows)) % K})
    empty = pd.DataFrame({"customer_id": pd.Series([], dtype=object)})
    res = _run(_report(_fold_stats(rows)), rows, split_spec, keys, empty)
    assert res["status"] == "pass", res
    assert res["details"]["n_cv_rows"] == len(rows)


def test_messages_and_details_carry_no_row_value(rows, split_spec, holdout_keys, purged_keys) -> None:
    res = _run(_json("trap_08_positive_feature_report.json"), rows, split_spec, holdout_keys, purged_keys)
    text = json.dumps(res)
    assert "c00" not in text                       # no customer key
    assert all(set(f) <= {"reason", "step", "column", "n_sum", "n_expected"} for f in res["details"]["failures"])


def test_the_module_is_standalone() -> None:
    source = (HERE / "pipeline_checks.py").read_text(encoding="utf-8")
    assert "ds_agents" not in source.split('"""', 2)[2] and "sklearn" not in source.split('"""', 2)[2]
