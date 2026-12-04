"""Tests for ml.explainability: model.explanation_on_validation_data (17.11 finding 3: `computed_on == "validation_folds"`
only) and model.correlated_features_caveat (|Spearman rho| over the explained numeric features against CAVEAT_RHO; 17.5)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from explain_checks import CAVEAT_RHO, MIN_PAIR_ROWS, correlated_features_caveat, explanation_on_validation_data  # noqa: E402


def _registry() -> dict:
    return yaml.safe_load((HERE / "checks.yaml").read_text(encoding="utf-8"))


def _explanations(computed_on="validation_folds", features=("x1", "x2", "x3"), caveats=()) -> dict:
    return {"computed_on": computed_on, "method": "permutation_importance",
            "features": [{"name": f, "importance": 0.1} for f in features], "caveats": [dict(c) for c in caveats]}


def _invalid(res: dict) -> None:
    assert res["status"] == "error" and res["message"] == "explanations_invalid"
    assert res["details"] == {"error": "explanations_invalid"}


def test_the_registry_entries() -> None:
    reg = _registry()
    on_val = reg["model.explanation_on_validation_data"]
    assert on_val["entry"] == "explain_checks:explanation_on_validation_data"
    assert on_val["binds"] == {"explanations": "$artifact.explanations"}
    assert on_val["on_fail_default"] == "retry"
    caveat = reg["model.correlated_features_caveat"]
    assert caveat["entry"] == "explain_checks:correlated_features_caveat"
    assert caveat["binds"] == {"explanations": "$artifact.explanations", "rows": "$dataset.dataset"}
    assert caveat["on_fail_default"] == "warn"


# --- model.explanation_on_validation_data ---------------------------------------------------------------------------------


def test_validation_folds_passes() -> None:
    res = explanation_on_validation_data(explanations=_explanations())
    assert res["check_id"] == "model.explanation_on_validation_data"
    assert res["status"] == "pass" and res["details"] == {"computed_on": "validation_folds"}


@pytest.mark.parametrize("where", ["holdout", "training_rows", "all_rows", "Validation_Folds"])
def test_anything_but_validation_folds_fails(where: str) -> None:   # 17.11 finding 3: the holdout is read in score only
    res = explanation_on_validation_data(explanations=_explanations(computed_on=where))
    assert res["status"] == "fail" and res["details"] == {"computed_on": where}


@pytest.mark.parametrize("body", [None, [], "validation_folds", {"method": "permutation_importance"}, {"computed_on": 1},
                                  {"computed_on": None}])
def test_no_computed_on_string_is_explanations_invalid(body) -> None:
    _invalid(explanation_on_validation_data(explanations=body))


# --- model.correlated_features_caveat -------------------------------------------------------------------------------------


def _rows(r: float, n: int = 4000, seed: int = 0) -> pd.DataFrame:
    """x2 tracks x1 with Pearson r (Spearman about (6/pi) asin(r/2)); x3 is independent; plan is text."""
    rng = np.random.default_rng(seed)
    x1, e, x3 = rng.standard_normal((3, n))
    return pd.DataFrame({"x1": x1, "x2": r * x1 + np.sqrt(1 - r * r) * e, "x3": x3,
                         "plan": rng.choice(["basic", "pro"], size=n)})


def test_the_constants() -> None:
    assert CAVEAT_RHO == 0.7
    assert MIN_PAIR_ROWS == 20                         # 17.11 finding 4's MIN_ROWS_PER_LEVEL floor


def test_an_uncaveated_correlated_pair_fails_and_is_named() -> None:
    rows = _rows(0.95)
    res = correlated_features_caveat(explanations=_explanations(), rows=rows)
    assert res["status"] == "fail"
    (pair,) = res["details"]["uncovered"]
    assert pair["features"] == ["x1", "x2"] and abs(pair["rho"]) > 0.9
    assert "x1" in res["message"] and "x2" in res["message"]


@pytest.mark.parametrize("caveat", [{"features": ["x1", "x2"]}, {"features": ["x2", "x1", "x9"], "text": "cluster"}])
def test_a_caveat_naming_the_pair_or_its_cluster_passes(caveat) -> None:
    res = correlated_features_caveat(explanations=_explanations(caveats=[caveat]), rows=_rows(0.95))
    assert res["status"] == "pass", res
    assert res["details"]["n_pairs_over"] == 1 and res["details"]["uncovered"] == []


def test_a_caveat_that_names_only_one_of_the_pair_fails() -> None:
    res = correlated_features_caveat(explanations=_explanations(caveats=[{"features": ["x1", "x3"]}]), rows=_rows(0.95))
    assert res["status"] == "fail" and [p["features"] for p in res["details"]["uncovered"]] == [["x1", "x2"]]


@pytest.mark.parametrize("r,status", [(0.66, "pass"), (0.80, "fail")])   # Spearman about 0.64 and 0.79 around 0.7
def test_the_rho_threshold(r: float, status: str) -> None:
    res = correlated_features_caveat(explanations=_explanations(), rows=_rows(r))
    assert res["status"] == status, res


def test_text_and_absent_features_are_not_assessed_and_listed() -> None:
    expl = _explanations(features=("x1", "x3", "plan", "plan_basic"))
    res = correlated_features_caveat(explanations=expl, rows=_rows(0.95))
    assert res["status"] == "pass"
    assert res["details"]["not_assessed"] == {"plan": "not_numeric", "plan_basic": "not_in_rows"}
    assert res["details"]["n_assessed"] == 2
    assert "2 explained features not assessed" in res["message"]


@pytest.mark.parametrize("shared", [2, 3, MIN_PAIR_ROWS - 1])
def test_a_pair_with_too_few_shared_rows_is_listed_not_uncovered(shared: int) -> None:
    rows = _rows(0.0)
    rows["a"], rows["b"] = np.nan, np.nan
    rows.loc[: shared - 1, "a"] = np.arange(shared, dtype=float)
    rows.loc[: shared - 1, "b"] = np.arange(shared, dtype=float)        # |rho| 1 on the shared rows: noise at this size
    res = correlated_features_caveat(explanations=_explanations(features=("a", "b")), rows=rows)
    assert res["status"] == "pass", res
    assert res["details"]["uncovered"] == []
    assert res["details"]["pairs_not_assessed"] == [{"features": ["a", "b"], "reason": "too_few_rows"}]
    assert "1 feature pairs not assessed" in res["message"]


def test_a_pair_constant_on_its_shared_rows_is_listed_with_that_reason() -> None:
    rows = _rows(0.0)
    rows["a"] = np.where(np.arange(len(rows)) < 50, rows["x1"], np.nan)
    rows["b"] = np.where(np.arange(len(rows)) < 50, 1.0, rows["x3"])      # varies overall, constant where a is present
    res = correlated_features_caveat(explanations=_explanations(features=("a", "b")), rows=rows)
    assert res["details"]["pairs_not_assessed"] == [{"features": ["a", "b"], "reason": "constant_on_shared_rows"}]


def test_a_pair_with_the_minimum_shared_rows_is_assessed() -> None:
    rows = _rows(0.0)
    rows["a"], rows["b"] = np.nan, np.nan
    rows.loc[: MIN_PAIR_ROWS - 1, "a"] = np.arange(MIN_PAIR_ROWS, dtype=float)
    rows.loc[: MIN_PAIR_ROWS - 1, "b"] = np.arange(MIN_PAIR_ROWS, dtype=float)
    res = correlated_features_caveat(explanations=_explanations(features=("a", "b")), rows=rows)
    assert res["status"] == "fail" and res["details"]["pairs_not_assessed"] == []


@pytest.mark.parametrize("value", [1.0, np.nan])
def test_a_constant_or_empty_feature_is_not_assessed(value: float) -> None:
    rows = _rows(0.0).assign(z=value)
    res = correlated_features_caveat(explanations=_explanations(features=("x1", "x3", "z")), rows=rows)
    assert res["status"] == "pass"
    assert res["details"]["not_assessed"] == {"z": "constant"} and res["details"]["n_assessed"] == 2
    assert "1 explained features not assessed" in res["message"]


def test_an_identical_bool_pair_without_a_caveat_fails() -> None:
    rows = _rows(0.0)
    rows["a"] = np.random.default_rng(13).random(len(rows)) < 0.4
    rows["b"] = rows["a"]
    res = correlated_features_caveat(explanations=_explanations(features=("a", "b", "x1")), rows=rows)
    assert res["status"] == "fail" and res["details"]["not_assessed"] == {}
    assert [p["features"] for p in res["details"]["uncovered"]] == [["a", "b"]]


def test_nothing_correlated_passes_with_counts() -> None:
    res = correlated_features_caveat(explanations=_explanations(features=("x1", "x3")), rows=_rows(0.0))
    assert res["status"] == "pass" and res["details"]["n_pairs_over"] == 0 and res["details"]["n_features"] == 2


@pytest.mark.parametrize("body", [
    None, [],
    {"computed_on": "validation_folds", "caveats": []},                                   # no features
    _explanations(features=()),                                                           # an empty explanation
    {**_explanations(), "features": [{"importance": 0.2}]},                               # a feature with no name
    {**_explanations(), "features": ["x1", "x2"]},                                        # names not objects
    {k: v for k, v in _explanations().items() if k != "caveats"},                         # no caveats list
    {**_explanations(), "caveats": [{"features": "x1,x2"}]},
    {**_explanations(), "caveats": [{"text": "correlated"}]},
    {**_explanations(), "features": [{"name": "x1"}, {"name": "x1"}]},                    # a feature twice
])
def test_explanations_invalid(body) -> None:
    _invalid(correlated_features_caveat(explanations=body, rows=_rows(0.95)))


def test_no_row_value_in_the_result() -> None:
    rows = _rows(0.95)
    res = correlated_features_caveat(explanations=_explanations(), rows=rows)
    text = json.dumps(res)
    assert repr(float(rows["x1"].iloc[0]))[:8] not in text


def test_the_module_is_standalone() -> None:
    body = (HERE / "explain_checks.py").read_text(encoding="utf-8").split('"""', 2)[2]
    assert "ds_agents" not in body and "sklearn" not in body
