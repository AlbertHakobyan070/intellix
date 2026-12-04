"""Pack tests of the ml.evaluation checks and templates (docs/contracts/M5b.md Revision 17 sections 17.5-17.7 as amended by
section 17.11; ML-b WP b1).

Each check: pass, fail, its `error` code and its boundary. Each template against its golden fixtures (`fixtures/*.golden.json`:
the valid bodies, and one invalid body per required field plus named targeted cases, each with the one validator it breaks).
Trap 9's and trap 21's bodies (`fixtures/trap_*`) give the outcomes section 17.7 freezes.
"""
from __future__ import annotations

import ast
import copy
import json
import math
import statistics
import sys
from pathlib import Path

import pytest
import yaml
from jsonschema import Draft202012Validator

HERE = Path(__file__).resolve().parent
PACK = HERE.parent
FIXTURES = HERE / "fixtures"
sys.path.insert(0, str(HERE))

import evaluation_checks as ev  # noqa: E402


def _fx(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _model(name: str, primary: list[float], auc: list[float] | None = None, *, metric: str = "pr_auc",
           family: str = "hist_gradient_boosting", n_folds: int | None = None) -> dict:
    """One cv_metrics.v1 model whose folds carry `metric` and roc_auc, with a summary consistent with them. Entry i is fold
    `i % n_folds` of repeat `i // n_folds` (`n_folds` defaults to one repeat)."""
    auc = primary if auc is None else auc
    k = n_folds or len(primary)
    folds = [{"fold": i % k, "repeat": i // k, "train": {metric: p, "roc_auc": a}, "validation": {metric: p, "roc_auc": a}}
             for i, (p, a) in enumerate(zip(primary, auc, strict=True))]
    summary = {m: {"mean": statistics.fmean(v), "sd": statistics.stdev(v) if len(v) > 1 else 0.0, "n": len(v)}
               for m, v in {metric: primary, "roc_auc": auc}.items()}
    return {"name": name, "family": family, "params": {}, "folds": folds, "summary": summary}


def _cv(*models: dict, metric: str = "pr_auc", tuning: dict | None = None, n_folds: int = 5, repeats: int = 1) -> dict:
    return {"schema_version": 1, "primary_metric": metric, "greater_is_better": metric not in ("log_loss", "brier"),
            "n_folds": n_folds, "repeats": repeats, "seed": 7, "models": list(models), "tuning": tuning}


def _status(result: dict) -> tuple[str, str]:
    return result["status"], result["message"]


def _error(result: dict) -> None:
    assert (result["status"], result["message"], result["details"]["error"]) == ("error", "metrics_invalid", "metrics_invalid")


def _shape(result: dict, check_id: str) -> None:
    assert set(result) == {"check_id", "status", "message", "details", "citation"}
    assert result["check_id"] == check_id and result["citation"]


REQUIRED = ["dummy_most_frequent", "dummy_stratified", "logistic_regression_l2", "gradient_boosting_default"]


# --- the module: stdlib only, its constant, its error code ---------------------------------------------------------------------


def test_the_module_imports_no_sklearn_and_no_ds_agents() -> None:
    tree = ast.parse((HERE / "evaluation_checks.py").read_text(encoding="utf-8"))
    roots = {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    roots |= {n.module.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module}
    assert roots <= {"__future__", "math", "typing", "numpy", "pandas", "scipy"}, roots


def test_implausible_auc_is_the_ruled_constant_and_every_error_code_is_registered() -> None:
    assert ev.IMPLAUSIBLE_AUC == 0.95
    from ds_agents.checks.models import CHECK_ERROR_CODES

    assert "metrics_invalid" in CHECK_ERROR_CODES
    assert ":" not in "metrics_invalid"


# --- model.baselines_present ---------------------------------------------------------------------------------------------------


def test_baselines_present_passes_on_trap_9s_bodies() -> None:
    for name in ("trap_09_positive_baseline_metrics.json", "trap_09_twin_baseline_metrics.json"):
        r = ev.check_baselines_present(_fx(name), REQUIRED)
        _shape(r, "model.baselines_present")
        assert r["status"] == "pass", r["message"]
        assert r["details"]["missing"] == [] and r["details"]["too_few_folds"] == []


def test_baselines_present_fails_on_a_missing_required_model() -> None:
    m = _fx("trap_09_twin_baseline_metrics.json")
    m["models"] = [x for x in m["models"] if x["name"] != "dummy_stratified"]
    r = ev.check_baselines_present(m, REQUIRED)
    assert r["status"] == "fail" and r["details"]["missing"] == ["dummy_stratified"]
    assert "dummy_stratified" in r["message"]


def test_baselines_present_needs_two_folds_with_a_finite_primary_score() -> None:
    two = _cv(_model("a", [0.5, 0.6]), n_folds=2)
    assert ev.check_baselines_present(two, ["a"])["status"] == "pass"                    # boundary: exactly 2
    one = _cv(_model("a", [0.5, 0.6]), n_folds=2)
    one["models"][0]["folds"][1]["validation"].pop("pr_auc")
    r = ev.check_baselines_present(one, ["a"])
    assert r["status"] == "fail" and r["details"]["too_few_folds"] == ["a"]
    one["models"][0]["folds"] = one["models"][0]["folds"][:1]                              # a fold missing: not every fold
    _error(ev.check_baselines_present(one, ["a"]))
    nan = _cv(_model("a", [0.5, 0.6, 0.7]), n_folds=3)
    nan["models"][0]["folds"][0]["validation"]["pr_auc"] = float("nan")
    nan["models"][0]["folds"][1]["validation"].pop("pr_auc")
    assert ev.check_baselines_present(nan, ["a"])["details"]["too_few_folds"] == ["a"]


@pytest.mark.parametrize("metrics,required", [
    ("not an object", REQUIRED), ({"primary_metric": "pr_auc", "greater_is_better": True}, REQUIRED),
    (_cv(_model("a", [0.5, 0.6]), n_folds=2), "a"), (_cv(_model("a", [0.5, 0.6]), n_folds=2), []),
    (_cv(_model("a", [0.5, 0.6]), n_folds=2), [1]),
    ({**_cv(_model("a", [0.5, 0.6]), n_folds=2), "primary_metric": "accuracy"}, ["a"]),
    ({**_cv(_model("a", [0.5, 0.6]), n_folds=2), "greater_is_better": False}, ["a"]),       # pr_auc is greater-is-better
    (_cv(_model("a", [0.5, 0.6]), _model("a", [0.5, 0.6]), n_folds=2), ["a"]),              # one name twice
])
def test_baselines_present_errors(metrics, required) -> None:
    _error(ev.check_baselines_present(metrics, required))


# --- model.cv_fold_std_reported ------------------------------------------------------------------------------------------------


def test_cv_fold_std_reported_passes_on_trap_9s_bodies() -> None:
    for name in ("trap_09_positive_baseline_metrics.json", "trap_09_twin_baseline_metrics.json"):
        r = ev.check_cv_fold_std_reported(_fx(name))
        _shape(r, "model.cv_fold_std_reported")
        assert r["status"] == "pass", r["message"]
        assert r["details"]["n_models"] == 4 and r["details"]["mismatched"] == []


def test_cv_fold_std_reported_traces_mean_and_sample_sd() -> None:
    m = _cv(_model("a", [0.5, 0.6, 0.7]), n_folds=3)
    s = m["models"][0]["summary"]["pr_auc"]
    s["mean"] += 0.5e-9                                                                       # inside 1e-9 x max(1, |x|)
    assert ev.check_cv_fold_std_reported(m)["status"] == "pass"
    s["mean"] += 1e-6
    r = ev.check_cv_fold_std_reported(m)
    assert r["status"] == "fail" and r["details"]["mismatched"] == [{"model": "a", "fields": ["mean"]}]
    m = _cv(_model("a", [0.5, 0.6, 0.7]), n_folds=3)
    m["models"][0]["summary"]["pr_auc"]["sd"] = statistics.pstdev([0.5, 0.6, 0.7])          # ddof 0 is not the sample SD
    assert ev.check_cv_fold_std_reported(m)["details"]["mismatched"] == [{"model": "a", "fields": ["sd"]}]
    m["models"][0]["summary"]["pr_auc"]["n"] = 4
    assert ev.check_cv_fold_std_reported(m)["details"]["mismatched"] == [{"model": "a", "fields": ["sd", "n"]}]


def test_cv_fold_std_reported_fails_when_the_primary_summary_is_absent() -> None:
    m = _cv(_model("a", [0.5, 0.6, 0.7]), n_folds=3)
    del m["models"][0]["summary"]["pr_auc"]
    r = ev.check_cv_fold_std_reported(m)
    assert r["status"] == "fail" and r["details"]["not_reported"] == ["a"]


@pytest.mark.parametrize("change", [
    lambda m: m["models"][0]["folds"][0]["validation"].pop("pr_auc"),
    lambda m: m["models"][0]["folds"][0]["validation"].__setitem__("pr_auc", float("inf")),
    lambda m: m["models"][0]["folds"][0]["validation"].__setitem__("pr_auc", True),
    lambda m: m["models"][0].__setitem__("folds", m["models"][0]["folds"][:1]),
    lambda m: m.__setitem__("models", []),
    lambda m: m["models"][0].__setitem__("summary", []),
])
def test_cv_fold_std_reported_errors(change) -> None:
    m = _cv(_model("a", [0.5, 0.6, 0.7]), n_folds=3)
    change(m)
    _error(ev.check_cv_fold_std_reported(m))


# --- model.implausible_score (17.11 Q1) ----------------------------------------------------------------------------------------


def test_implausible_score_on_trap_9() -> None:
    r = ev.check_implausible_score(_fx("trap_09_positive_baseline_metrics.json"))
    _shape(r, "model.implausible_score")
    assert r["status"] == "fail"
    d = r["details"]
    assert set(d) == {"read", "threshold", "max_model", "max_mean_auc", "gini", "n_folds", "primary_metric", "primary_means"}
    assert (d["read"], d["threshold"], d["max_model"], d["n_folds"], d["primary_metric"]) == (
        "roc_auc", 0.95, "gradient_boosting_default", 5, "pr_auc")
    assert d["max_mean_auc"] == pytest.approx(0.995) and d["gini"] == pytest.approx(0.99)
    assert d["primary_means"]["gradient_boosting_default"] == pytest.approx(0.99)
    assert "0.995" in r["message"] and "0.95" in r["message"]                              # the message states the AUC
    t = ev.check_implausible_score(_fx("trap_09_twin_baseline_metrics.json"))
    assert t["status"] == "pass" and t["details"]["max_mean_auc"] == pytest.approx(0.80)


def test_implausible_score_boundary() -> None:
    assert ev.check_implausible_score(_cv(_model("m", [0.9501] * 5)))["status"] == "fail"
    assert ev.check_implausible_score(_cv(_model("m", [0.9499] * 5)))["status"] == "pass"
    exact = _cv(_model("m", [0.5, 0.5], [0.95, 0.95]), n_folds=2)                         # 0.95 + 0.95 halves to 0.95 exactly
    assert ev.check_implausible_score(exact)["details"]["max_mean_auc"] == 0.95
    assert ev.check_implausible_score(exact)["status"] == "fail"                          # at 0.95 it fires (>=)


def test_implausible_score_does_not_exempt_a_dummy() -> None:
    m = _cv(_model("dummy_stratified", [0.3, 0.3], [0.95, 0.95], family="dummy"), _model("lr", [0.5, 0.5], [0.7, 0.7]), n_folds=2)
    r = ev.check_implausible_score(m)
    assert r["status"] == "fail" and r["details"]["max_model"] == "dummy_stratified"


def test_implausible_score_reads_roc_auc_whatever_the_primary_metric() -> None:
    assert ev.check_implausible_score(_cv(_model("m", [0.99] * 5, [0.80] * 5)))["status"] == "pass"
    r = ev.check_implausible_score(_cv(_model("m", [0.09] * 5, [0.96] * 5, metric="log_loss"), metric="log_loss"))
    assert r["status"] == "fail" and r["details"]["primary_means"]["m"] == pytest.approx(0.09)


def test_implausible_score_recomputes_and_ignores_the_analysts_summary() -> None:
    m = _cv(_model("m", [0.99] * 5, [0.99] * 5))
    m["models"][0]["summary"]["roc_auc"] = {"mean": 0.5, "sd": 0.0, "n": 5}
    assert ev.check_implausible_score(m)["status"] == "fail"


def test_implausible_score_averages_every_fold_of_every_repeat() -> None:
    m = _cv(_model("m", [0.5] * 4, [0.96, 0.96, 0.93, 0.93], n_folds=2), n_folds=2, repeats=2)
    r = ev.check_implausible_score(m)
    assert (r["status"], r["details"]["n_folds"]) == ("pass", 4) and r["details"]["max_mean_auc"] == pytest.approx(0.945)


def _duplicated_fold_body() -> dict:
    """Trap 9's positive, every AUC capped at 0.9, gradient_boosting_default reporting fold (0, 0) twice at 0.94."""
    m = _fx("trap_09_positive_baseline_metrics.json")
    for model in m["models"]:
        for fold in model["folds"]:
            fold["validation"]["roc_auc"] = min(fold["validation"]["roc_auc"], 0.9)
    gb = m["models"][3]
    gb["folds"] = [copy.deepcopy(gb["folds"][0]) for _ in range(2)]
    for fold in gb["folds"]:
        fold["validation"]["roc_auc"] = 0.94
    return m


def test_implausible_score_refuses_a_duplicated_fold_its_schema_lets_through() -> None:
    m = _duplicated_fold_body()
    assert list(Draft202012Validator(_template("cv_metrics.v1")).iter_errors(m)) == []
    _error(ev.check_implausible_score(m))


@pytest.mark.parametrize("change", [
    lambda m: m["models"][1].__setitem__("folds", m["models"][1]["folds"][:2]),          # 2 of 5 folds
    lambda m: m["models"][1]["folds"][4].__setitem__("fold", 0),                         # (0, 0) twice, (4, 0) absent
    lambda m: m["models"][1]["folds"][4].__setitem__("repeat", 1),                       # a repeat the header does not have
    lambda m: m["models"][1]["folds"].append(copy.deepcopy(m["models"][1]["folds"][0])),
    lambda m: m.__setitem__("n_folds", 1), lambda m: m.__setitem__("n_folds", 5.0), lambda m: m.__setitem__("repeats", 0),
    lambda m: m.pop("repeats"),
])
@pytest.mark.parametrize("check", ["implausible", "cv_fold_std", "baselines", "tuning_nested"])
def test_every_cv_metrics_reader_needs_every_fold_of_every_repeat_once(change, check: str) -> None:
    m = _cv(_model("a", [0.5] * 5, [0.6] * 5), _model("b", [0.5] * 5, [0.7] * 5),
            tuning={"scheme": "nested", "inner_n_splits": 3, "search": "RandomizedSearchCV", "n_candidates": 20, "budget_s": 1.0})
    run = {"implausible": lambda: ev.check_implausible_score(m), "cv_fold_std": lambda: ev.check_cv_fold_std_reported(m),
           "baselines": lambda: ev.check_baselines_present(m, ["a", "b"]),
           "tuning_nested": lambda: ev.check_tuning_nested(m, {"tuning": "nested"})}[check]
    assert run()["status"] == "pass"
    change(m)
    _error(run())


@pytest.mark.parametrize("value", [-1.0, 1.2, 80.0, -0.0001, 1.0001])
def test_implausible_score_refuses_a_fold_auc_outside_0_1(value: float) -> None:
    m = _cv(_model("a", [0.5] * 5, [0.99, 0.99, 0.99, 0.99, value]))
    _error(ev.check_implausible_score(m))


def test_fold_scores_are_bounded_except_log_loss() -> None:
    ok = _cv(_model("a", [0.0, 1.0], [0.0, 1.0]), n_folds=2)                                 # boundary: the closed interval
    assert ev.check_cv_fold_std_reported(ok)["status"] == "pass"
    high = _cv(_model("a", [0.5, 1.2], [0.6, 0.6]), n_folds=2)
    _error(ev.check_cv_fold_std_reported(high))
    loss = _cv(_model("a", [0.3, 2.5], [0.6, 0.6], metric="log_loss"), metric="log_loss", n_folds=2)
    assert ev.check_cv_fold_std_reported(loss)["status"] == "pass"                           # log loss is unbounded above
    neg = _cv(_model("a", [0.3, -0.2], [0.6, 0.6], metric="log_loss"), metric="log_loss", n_folds=2)   # sklearn's neg_log_loss
    _error(ev.check_cv_fold_std_reported(neg))


def test_the_pack_states_the_multiclass_auc() -> None:
    for text in ((PACK / "SKILL.md").read_text(encoding="utf-8"), ev.__doc__):
        assert 'multi_class="ovr", average="macro"' in text and "Hand & Till 2001" in text


@pytest.mark.parametrize("change", [
    lambda m: m["models"][1]["folds"][0]["validation"].pop("roc_auc"),
    lambda m: m["models"][1]["folds"][2]["validation"].__setitem__("roc_auc", float("nan")),
    lambda m: m["models"][1]["folds"][2]["validation"].__setitem__("roc_auc", float("-inf")),
    lambda m: m["models"][1]["folds"][2]["validation"].__setitem__("roc_auc", "0.9"),
    lambda m: m["models"][1].__setitem__("folds", m["models"][1]["folds"][:1]),
    lambda m: m["models"][1].__setitem__("folds", "folds"),
    lambda m: m["models"][1]["folds"].__setitem__(0, None),
    lambda m: m.__setitem__("models", []),
    lambda m: m.__setitem__("models", None),
])
def test_implausible_score_errors(change) -> None:
    m = _cv(_model("a", [0.5] * 5, [0.6] * 5), _model("b", [0.5] * 5, [0.7] * 5))
    change(m)
    _error(ev.check_implausible_score(m))


# --- model.tuning_nested -------------------------------------------------------------------------------------------------------


def _tuning(scheme: str = "nested", inner: int = 3) -> dict:
    return _cv(_model("tuned", [0.5, 0.6, 0.7]), n_folds=3,
               tuning={"scheme": scheme, "inner_n_splits": inner, "search": "RandomizedSearchCV", "n_candidates": 20,
                       "budget_s": 480.0})


def test_tuning_nested_passes_on_the_golden_and_the_matching_scheme() -> None:
    golden = _fx("cv_metrics.v1.golden.json")["valid"][0]
    r = ev.check_tuning_nested(golden, {"tuning": "nested"})
    _shape(r, "model.tuning_nested")
    assert r["status"] == "pass", r["message"]
    assert ev.check_tuning_nested(_tuning("nested", 2), {"tuning": "nested"})["status"] == "pass"     # boundary: 2 inner splits


def test_tuning_nested_fails_on_another_scheme_or_one_inner_split() -> None:
    r = ev.check_tuning_nested(_tuning("nested"), {"tuning": "nested_forward_chaining"})
    assert r["status"] == "fail" and r["details"]["scheme_matches"] is False
    r = ev.check_tuning_nested(_tuning("nested", 1), {"tuning": "nested"})
    assert r["status"] == "fail" and r["details"]["inner_n_splits"] == 1
    assert ev.check_tuning_nested(_tuning("inner_validation_split", 1), {"tuning": "inner_validation_split"})["status"] == "pass"
    no_block = _tuning()
    no_block["tuning"] = None
    assert ev.check_tuning_nested(no_block, {"tuning": "nested"})["status"] == "fail"


@pytest.mark.parametrize("tuning,spec", [
    ("not an object", {"tuning": "nested"}), (_tuning(), None), (_tuning(), {"scheme": "kfold"}),
    ({**_tuning(), "tuning": {"scheme": "nested", "inner_n_splits": 3.0}}, {"tuning": "nested"}),
    ({**_tuning(), "tuning": {"scheme": "nested", "inner_n_splits": True}}, {"tuning": "nested"}),
    ({**_tuning(), "tuning": ["nested"]}, {"tuning": "nested"}),
])
def test_tuning_nested_errors(tuning, spec) -> None:
    _error(ev.check_tuning_nested(tuning, spec))


# --- model.beats_baseline_with_margin (17.11 finding 2: the paired Nadeau-Bengio corrected SE) ---------------------------------


def _pair(tuned: list[float], base: list[float], *, metric: str = "roc_auc", repeats: int = 1) -> tuple[dict, dict]:
    n = len(tuned)
    k = n // repeats
    return (_cv(_model("tuned", tuned, metric=metric, n_folds=k), metric=metric, n_folds=k, repeats=repeats),
            _cv(_model("gradient_boosting_default", base, metric=metric, n_folds=k),
                _model("dummy", [0.5] * n, metric=metric, n_folds=k), metric=metric, n_folds=k, repeats=repeats))


def test_beats_baseline_pairs_by_fold_and_repeat_not_by_position() -> None:
    tuning, base = _pair([0.80, 0.70, 0.85, 0.75, 0.90], [0.78, 0.68, 0.83, 0.73, 0.88])
    tuning["models"][0]["folds"].reverse()                                                  # listed 4..0, scores keyed by fold
    r = ev.check_beats_baseline_with_margin(tuning, base, "gradient_boosting_default", "corrected_se")
    assert r["status"] == "pass", r["message"]
    assert r["details"]["mean_diff"] == pytest.approx(0.02) and r["details"]["sd_diff"] == pytest.approx(0.0, abs=1e-12)


@pytest.mark.parametrize("shift,status", [(1e-6, "pass"), (-1e-6, "fail")])
def test_beats_baseline_j_pairs_over_k_folds(shift: float, status: str) -> None:
    """5 folds x 2 repeats: J = 10 pairs, K = 5, so the SE is sd(d) x sqrt(1/10 + 1/4)."""
    spread = [-0.02, -0.01, 0.0, 0.01, 0.02] * 2
    threshold = statistics.stdev(spread) * math.sqrt(1 / 10 + 1 / 4)
    base = [0.70 + 0.01 * i for i in range(10)]
    tuned = [b + s + threshold + shift for b, s in zip(base, spread, strict=True)]
    tuning, baselines = _pair(tuned, base, repeats=2)
    r = ev.check_beats_baseline_with_margin(tuning, baselines, "gradient_boosting_default", "corrected_se")
    assert r["status"] == status, r["message"]
    assert (r["details"]["n_pairs"], r["details"]["n_folds"]) == (10, 5)
    assert r["details"]["corrected_se"] == pytest.approx(threshold)


def test_beats_baseline_pairs_the_folds_finding_2s_case() -> None:
    tuning, base = _pair([0.80, 0.70, 0.85, 0.75, 0.90], [0.78, 0.68, 0.83, 0.73, 0.88])
    r = ev.check_beats_baseline_with_margin(tuning, base, "gradient_boosting_default", "corrected_se")
    _shape(r, "model.beats_baseline_with_margin")
    assert r["status"] == "pass", r["message"]
    assert r["details"]["n_pairs"] == 5 and r["details"]["mean_diff"] == pytest.approx(0.02)


def test_beats_baseline_fails_inside_the_corrected_se() -> None:
    tuning, base = _pair([0.85, 0.76, 0.83, 0.78, 0.81], [0.80, 0.80, 0.80, 0.80, 0.80])
    r = ev.check_beats_baseline_with_margin(tuning, base, "gradient_boosting_default", "corrected_se")
    assert r["status"] == "fail"
    d = [0.05, -0.04, 0.03, -0.02, 0.01]
    se = statistics.stdev(d) * math.sqrt(1 / 5 + 1 / 4)
    assert r["details"]["corrected_se"] == pytest.approx(se) and r["details"]["mean_diff"] == pytest.approx(0.006)


@pytest.mark.parametrize("shift,status", [(1e-6, "pass"), (-1e-6, "fail")])
def test_beats_baseline_boundary(shift: float, status: str) -> None:
    spread = [-0.02, -0.01, 0.0, 0.01, 0.02]
    threshold = statistics.stdev(spread) * math.sqrt(1 / 5 + 1 / 4)
    base = [0.70, 0.72, 0.74, 0.76, 0.78]
    tuned = [b + s + threshold + shift for b, s in zip(base, spread, strict=True)]
    tuning, baselines = _pair(tuned, base)
    assert ev.check_beats_baseline_with_margin(tuning, baselines, "gradient_boosting_default", "corrected_se")["status"] == status


def test_beats_baseline_with_zero_spread_needs_a_positive_mean() -> None:
    tuning, base = _pair([0.5, 0.5, 0.5], [0.5, 0.5, 0.5])
    assert ev.check_beats_baseline_with_margin(tuning, base, "gradient_boosting_default", "corrected_se")["status"] == "fail"
    tuning, base = _pair([0.75, 0.75, 0.75], [0.5, 0.5, 0.5])
    assert ev.check_beats_baseline_with_margin(tuning, base, "gradient_boosting_default", "corrected_se")["status"] == "pass"


def test_beats_baseline_follows_a_loss_direction() -> None:
    tuning, base = _pair([0.40, 0.41, 0.42], [0.50, 0.50, 0.53], metric="log_loss")
    assert ev.check_beats_baseline_with_margin(tuning, base, "gradient_boosting_default", "corrected_se")["status"] == "pass"
    tuning, base = _pair([0.50, 0.50, 0.53], [0.40, 0.41, 0.42], metric="log_loss")
    assert ev.check_beats_baseline_with_margin(tuning, base, "gradient_boosting_default", "corrected_se")["status"] == "fail"


def test_beats_baseline_takes_the_best_tuned_model() -> None:
    tuning, base = _pair([0.80, 0.70, 0.85, 0.75, 0.90], [0.78, 0.68, 0.83, 0.73, 0.88])
    tuning["models"].insert(0, _model("tuned_lr", [0.5] * 5, metric="roc_auc"))
    r = ev.check_beats_baseline_with_margin(tuning, base, "gradient_boosting_default", "corrected_se")
    assert r["status"] == "pass" and r["details"]["tuned_model"] == "tuned"


def _unpaired(t: dict, b: dict) -> None:
    b["models"][0]["folds"][0]["fold"] = 9


@pytest.mark.parametrize("change,baseline,margin", [
    (_unpaired, "gradient_boosting_default", "corrected_se"),
    (lambda t, b: None, "no_such_model", "corrected_se"),
    (lambda t, b: None, "gradient_boosting_default", "fold_std"),
    (lambda t, b: None, "gradient_boosting_default", None),
    (lambda t, b: b.__setitem__("primary_metric", "pr_auc"), "gradient_boosting_default", "corrected_se"),
    (lambda t, b: t["models"][0].__setitem__("folds", t["models"][0]["folds"][:1]), "gradient_boosting_default", "corrected_se"),
    (lambda t, b: t["models"][0]["folds"][1].__setitem__("fold", 0), "gradient_boosting_default", "corrected_se"),
    (lambda t, b: t.__setitem__("n_folds", 1), "gradient_boosting_default", "corrected_se"),
])
def test_beats_baseline_errors(change, baseline, margin) -> None:
    tuning, base = _pair([0.80, 0.70, 0.85, 0.75, 0.90], [0.78, 0.68, 0.83, 0.73, 0.88])
    change(tuning, base)
    _error(ev.check_beats_baseline_with_margin(tuning, base, baseline, margin))


# --- model.holdout_scored_once -------------------------------------------------------------------------------------------------


def test_holdout_scored_once() -> None:
    golden = _fx("classification_metrics.v1.golden.json")["valid"][0]
    r = ev.check_holdout_scored_once(golden)
    _shape(r, "model.holdout_scored_once")
    assert r["status"] == "pass" and r["details"]["n_scorings"] == 1
    for n in (0, 2):
        twice = copy.deepcopy(golden)
        twice["holdout"]["n_scorings"] = n
        assert ev.check_holdout_scored_once(twice)["status"] == "fail"


@pytest.mark.parametrize("change", [
    lambda m: m["holdout"].pop("n_scorings"), lambda m: m["holdout"].__setitem__("n_scorings", True),
    lambda m: m["holdout"].__setitem__("n_scorings", 1.0), lambda m: m.__setitem__("holdout", None), lambda m: m.clear(),
])
def test_holdout_scored_once_errors(change) -> None:
    m = copy.deepcopy(_fx("classification_metrics.v1.golden.json")["valid"][0])
    change(m)
    _error(ev.check_holdout_scored_once(m))
    _error(ev.check_holdout_scored_once("metrics"))


# --- model.calibration_reported (trap 21) --------------------------------------------------------------------------------------


def test_calibration_reported_on_trap_21() -> None:
    r = ev.check_calibration_reported(_fx("trap_21_positive_final_choice.json"))
    _shape(r, "model.calibration_reported")
    assert r["status"] == "fail" and r["details"]["failures"] == ["calibration_null"]
    assert ev.check_calibration_reported(_fx("trap_21_twin_final_choice.json"))["status"] == "pass"


def _calibrated(**change) -> dict:
    choice = _fx("trap_21_twin_final_choice.json")
    choice["calibration"].update(change)
    return choice


@pytest.mark.parametrize("change,status,failures", [
    ({"method": "sigmoid"}, "pass", []),
    ({"brier_before": 0.0, "brier_after": 1.0}, "pass", []),                       # boundary: the closed interval [0, 1]
    ({"n_bins": 2}, "pass", []),
    ({"method": "temperature"}, "fail", ["method"]),
    ({"fitted_on": "training_rows"}, "fail", ["fitted_on"]),
    ({"fitted_on": "holdout"}, "fail", ["fitted_on"]),
    ({"brier_after": 1.2}, "fail", ["brier_after"]),
    ({"brier_before": -0.01}, "fail", ["brier_before"]),
    ({"n_bins": 1}, "fail", ["n_bins"]),
    ({"method": "isotonic_on_train", "n_bins": 1}, "fail", ["method", "n_bins"]),
])
def test_calibration_reported_rules(change, status, failures) -> None:
    r = ev.check_calibration_reported(_calibrated(**change))
    assert (r["status"], r["details"]["failures"]) == (status, failures)


@pytest.mark.parametrize("choice", [
    "choice", {"schema_version": 1}, {**_fx("trap_21_twin_final_choice.json"), "calibration": ["isotonic"]},
    _calibrated(brier_after="0.17"), _calibrated(brier_after=float("nan")), _calibrated(n_bins=10.0), _calibrated(n_bins=True),
    _calibrated(method=None),
])
def test_calibration_reported_errors(choice) -> None:
    _error(ev.check_calibration_reported(choice))


RULE = "sigmoid_if_pooled_oof_rows_below_1000_else_isotonic"


@pytest.mark.parametrize("change,status,failures", [
    ({"method": "isotonic", "n_oof_rows": 960}, "fail", ["rule"]),        # live demo (c) run 5 (L-167)
    ({"method": "sigmoid", "n_oof_rows": 960}, "pass", []),
    ({"method": "sigmoid", "n_oof_rows": 999}, "pass", []),
    ({"method": "isotonic", "n_oof_rows": 1000}, "pass", []),               # boundary: 1000 rows is isotonic
    ({"method": "sigmoid", "n_oof_rows": 1000}, "fail", ["rule"]),
    ({"method": "isotonic", "n_oof_rows": None}, "fail", ["n_oof_rows"]),   # the count is required under a rule
    ({"method": "sigmoid", "n_oof_rows": 0}, "fail", ["n_oof_rows"]),
    ({"method": "temperature", "n_oof_rows": 1600}, "fail", ["method", "rule"]),
])
def test_calibration_reported_compares_the_method_with_the_preregistered_rule(change, status, failures) -> None:
    choice = _calibrated(**change)
    if change["n_oof_rows"] is None:
        del choice["calibration"]["n_oof_rows"]
    r = ev.check_calibration_reported(choice, rule=RULE)
    assert (r["status"], r["details"]["failures"]) == (status, failures)
    assert r["details"]["rule"] == RULE


def test_calibration_reported_without_a_rule_compares_no_method() -> None:
    r = ev.check_calibration_reported(_calibrated(method="isotonic", n_oof_rows=960))
    assert (r["status"], r["details"]["rule"], r["details"]["expected_method"]) == ("pass", None, None)


@pytest.mark.parametrize("choice,rule", [
    (_calibrated(n_oof_rows=960.0), RULE), (_calibrated(n_oof_rows=True), RULE), (_calibrated(n_oof_rows="960"), None),
    (_calibrated(n_oof_rows=1600), "isotonic_always"),
])
def test_calibration_reported_rule_errors(choice, rule) -> None:
    _error(ev.check_calibration_reported(choice, rule=rule))


# --- model.threshold_from_validation -------------------------------------------------------------------------------------------


def test_threshold_from_validation() -> None:
    r = ev.check_threshold_from_validation(_fx("trap_21_twin_final_choice.json"))
    _shape(r, "model.threshold_from_validation")
    assert r["status"] == "pass"
    for where in ("holdout", "training_rows", ""):
        choice = _fx("trap_21_twin_final_choice.json")
        choice["threshold"]["chosen_on"] = where
        assert ev.check_threshold_from_validation(choice)["status"] == "fail"


@pytest.mark.parametrize("change", [
    lambda c: c.pop("threshold"), lambda c: c.__setitem__("threshold", 0.5), lambda c: c["threshold"].pop("chosen_on"),
    lambda c: c["threshold"].__setitem__("chosen_on", 1),
])
def test_threshold_from_validation_errors(change) -> None:
    choice = _fx("trap_21_twin_final_choice.json")
    change(choice)
    _error(ev.check_threshold_from_validation(choice))


def test_threshold_rule_is_compared_with_the_preregistered_one() -> None:
    rules = ev.THRESHOLD_RULES
    assert ev.check_threshold_from_validation(_fx("trap_21_twin_final_choice.json"))["status"] == "pass"   # no rule: not compared
    for i, rule in enumerate(rules):
        choice = _fx("trap_21_twin_final_choice.json")
        choice["threshold"]["rule"], choice["threshold"]["cost_ratio"] = rule, 4.0
        assert ev.check_threshold_from_validation(choice, rule, 4.0 if rule == "cost" else None)["status"] == "pass"
        choice["threshold"]["rule"] = rules[(i + 1) % len(rules)]
        r = ev.check_threshold_from_validation(choice, rule, 4.0 if rule == "cost" else None)
        assert r["status"] == "fail" and r["details"]["rule_matches"] is False and rule in r["message"]


def test_threshold_cost_ratio_must_equal_the_locked_one() -> None:
    choice = _fx("trap_21_twin_final_choice.json")
    choice["threshold"]["rule"], choice["threshold"]["cost_ratio"] = "cost", 5.0
    assert ev.check_threshold_from_validation(choice, "cost", 5.0)["status"] == "pass"
    assert ev.check_threshold_from_validation(choice, "cost", 5)["status"] == "pass"            # 5 == 5.0
    r = ev.check_threshold_from_validation(choice, "cost", 4.0)
    assert r["status"] == "fail" and "5.0" in r["message"] and "4.0" in r["message"]
    choice["threshold"]["cost_ratio"] = None
    assert ev.check_threshold_from_validation(choice, "cost", 5.0)["status"] == "fail"


def test_threshold_cost_rule_needs_a_positive_locked_ratio_and_a_known_rule() -> None:
    choice = _fx("trap_21_twin_final_choice.json")
    choice["threshold"]["rule"], choice["threshold"]["cost_ratio"] = "cost", 5.0
    for locked in (None, 0, -1, "5:1", True):
        _error(ev.check_threshold_from_validation(choice, "cost", locked))
    _error(ev.check_threshold_from_validation(choice, "mystery"))
    choice["threshold"]["rule"] = 3
    _error(ev.check_threshold_from_validation(choice, "cost", 5.0))


# --- model.train_test_gap ------------------------------------------------------------------------------------------------------


def _gap(train: float, validation: float, metric: str = "pr_auc", reported: float = 0.0) -> dict:
    choice = _fx("trap_21_twin_final_choice.json")
    choice["primary_metric"] = metric
    choice["train_validation_gap"] = {"train": train, "validation": validation, "relative_gap": reported}
    return choice


def test_train_test_gap_recomputes_the_relative_gap() -> None:
    r = ev.check_train_test_gap(_fx("trap_21_twin_final_choice.json"), 0.15)
    _shape(r, "model.train_test_gap")
    assert r["status"] == "pass" and r["details"]["relative_gap"] == pytest.approx((0.61 - 0.55) / 0.61)
    assert ev.check_train_test_gap(_gap(0.5, 0.4375), 0.125)["status"] == "pass"          # boundary: exactly at the limit
    r = ev.check_train_test_gap(_gap(0.5, 0.4375, reported=0.0), 0.12)
    assert r["status"] == "fail" and r["details"]["reported_relative_gap"] == 0.0         # the analyst's number is not used
    assert ev.check_train_test_gap(_gap(0.5, 0.6), 0.0)["status"] == "pass"               # validation above train


@pytest.mark.parametrize("metric", ["log_loss", "brier"])
def test_train_test_gap_is_mirrored_for_losses(metric: str) -> None:
    r = ev.check_train_test_gap(_gap(0.4, 0.5, metric), 0.15)
    assert r["status"] == "fail" and r["details"]["relative_gap"] == pytest.approx(0.25)
    assert ev.check_train_test_gap(_gap(0.5, 0.4, metric), 0.15)["status"] == "pass"


@pytest.mark.parametrize("metric", ["log_loss", "brier"])
def test_train_test_gap_with_a_train_loss_of_zero(metric: str) -> None:
    r = ev.check_train_test_gap(_gap(0.0, 0.2, metric), 0.15)
    assert r["status"] == "fail" and r["details"]["relative_gap"] is None
    assert "train loss 0: the model interpolates the training folds" in r["message"]
    r = ev.check_train_test_gap(_gap(0.0, 0.0, metric), 0.15)
    assert r["status"] == "pass" and r["details"]["relative_gap"] is None


@pytest.mark.parametrize("choice,limit", [
    (_gap(0.0, 0.1), 0.15), (_gap(0.5, 0.4), None), (_gap(0.5, 0.4), -0.1), (_gap(0.5, 0.4), float("nan")),
    (_gap(0.5, 0.4, "accuracy"), 0.15), ({"primary_metric": "pr_auc"}, 0.15), (_gap(0.5, 0.4), True),
    ({**_gap(0.5, 0.4), "train_validation_gap": {"train": "0.5", "validation": 0.4}}, 0.15),
])
def test_train_test_gap_errors(choice, limit) -> None:
    _error(ev.check_train_test_gap(choice, limit))


# --- model.slice_metrics -------------------------------------------------------------------------------------------------------


def test_slice_metrics_with_no_columns_requested_passes_explicitly() -> None:
    golden = _fx("classification_metrics.v1.golden.json")["valid"][0]
    for columns in (None, []):
        r = ev.check_slice_metrics(golden, columns)
        _shape(r, "model.slice_metrics")
        assert (r["status"], r["message"], r["details"]["n_columns"]) == ("pass", "no fairness_columns requested", 0)


def test_slice_metrics_per_requested_column() -> None:
    golden = _fx("classification_metrics.v1.golden.json")["valid"][0]
    r = ev.check_slice_metrics(golden, ["region"])
    assert r["status"] == "pass" and r["details"]["n_columns"] == 1
    r = ev.check_slice_metrics(golden, ["region", "age_band"])
    assert r["status"] == "fail" and r["details"]["missing"] == ["age_band"]
    golden["slices"][1]["primary"] = None
    r = ev.check_slice_metrics(golden, ["region"])
    assert r["status"] == "fail" and r["details"]["incomplete"] == ["region"]
    for text in (r["message"], json.dumps(r["details"])):                              # a level is a value: never shown
        assert "north" not in text and "south" not in text


@pytest.mark.parametrize("metrics,columns", [
    ({"slices": "region"}, ["region"]), ({"slices": [["region", "north", 210, 0.55]]}, ["region"]),
    ("metrics", ["region"]), ({"slices": []}, "region"), ({"slices": []}, [None]),
])
def test_slice_metrics_errors(metrics, columns) -> None:
    _error(ev.check_slice_metrics(metrics, columns))


def test_slice_metrics_counts_a_slice_without_n_as_incomplete() -> None:
    golden = _fx("classification_metrics.v1.golden.json")["valid"][0]
    del golden["slices"][0]["n"]
    assert ev.check_slice_metrics(golden, ["region"])["details"]["incomplete"] == ["region"]


# --- the templates and their goldens -------------------------------------------------------------------------------------------


SCHEMAS = ("cv_metrics.v1", "classification_metrics.v1", "final_choice.v1")
TARGETED = {"cv_metrics.v1": {"fold_roc_auc_below_zero", "fold_roc_auc_above_one", "fold_log_loss_negative"},
            "final_choice.v1": {"carries_a_holdout_block", "nested_holdout_in_threshold", "nested_holdout_in_model"}}


def _template(schema_id: str) -> dict:
    return json.loads((PACK / "templates" / f"{schema_id}.schema.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("schema_id", SCHEMAS)
def test_each_template_and_its_goldens(schema_id: str) -> None:
    template = _template(schema_id)
    Draft202012Validator.check_schema(template)
    assert template["$id"] == f"art-contract:{schema_id}"
    golden = _fx(f"{schema_id}.golden.json")
    assert golden["schema"] == schema_id and golden["valid"]
    validator = Draft202012Validator(template)
    for body in golden["valid"]:
        assert list(validator.iter_errors(body)) == []
    names = {case["name"] for case in golden["invalid"]}
    assert {f"missing_{f}" for f in template["required"]} <= names                     # one invalid body per required field
    assert TARGETED.get(schema_id, set()) <= names
    for case in golden["invalid"]:
        errors = list(validator.iter_errors(case["instance"]))
        assert [e.validator for e in errors] == [case["validator"]], case["name"]


def test_cv_metrics_requires_roc_auc_on_every_fold_side() -> None:
    fold = _template("cv_metrics.v1")["$defs"]["fold"]
    assert fold["properties"]["train"]["required"] == ["roc_auc"] == fold["properties"]["validation"]["required"]


def test_classification_metrics_dropped_the_three_blocks_and_final_choice_holds_them() -> None:
    cm, fc = _template("classification_metrics.v1"), _template("final_choice.v1")
    assert cm["required"] == ["schema_version", "primary_metric", "positive_class", "model", "holdout", "slices"]
    assert not {"calibration", "threshold", "train_validation_gap"} & set(cm["properties"])
    assert fc["required"] == ["schema_version", "primary_metric", "positive_class", "model", "calibration", "threshold",
                              "train_validation_gap"]
    assert fc["additionalProperties"] is False and "holdout" not in fc["properties"]


def test_final_choice_has_no_holdout_field_at_any_depth() -> None:
    body = _fx("trap_21_twin_final_choice.json")
    body["threshold"]["holdout_f1"] = 0.71
    body["model"]["holdout_roc_auc"] = 0.83
    body["train_validation_gap"]["holdout"] = 0.52
    body["calibration"]["brier_holdout"] = 0.2
    errors = list(Draft202012Validator(_template("final_choice.v1")).iter_errors(body))
    assert sorted(e.path[0] for e in errors) == ["calibration", "model", "threshold", "train_validation_gap"]
    assert {e.validator for e in errors} == {"additionalProperties"}


@pytest.mark.parametrize("name,schema_id", [
    ("trap_09_positive_baseline_metrics.json", "cv_metrics.v1"), ("trap_09_twin_baseline_metrics.json", "cv_metrics.v1"),
    ("trap_21_positive_final_choice.json", "final_choice.v1"), ("trap_21_twin_final_choice.json", "final_choice.v1"),
])
def test_trap_bodies_validate_against_their_templates(name: str, schema_id: str) -> None:
    assert list(Draft202012Validator(_template(schema_id)).iter_errors(_fx(name))) == []


@pytest.mark.parametrize("which", ["positive", "twin"])
def test_trap_9_bodies_are_17_11s_table(which: str) -> None:
    body = _fx(f"trap_09_{which}_baseline_metrics.json")
    assert (body["primary_metric"], body["n_folds"], body["repeats"], body["seed"], body["tuning"]) == ("pr_auc", 5, 1, 9, None)
    assert [m["name"] for m in body["models"]] == REQUIRED
    gb = body["models"][3]
    means = {k: statistics.fmean(f["validation"][k] for f in gb["folds"]) for k in ("pr_auc", "roc_auc")}
    want = {"positive": {"pr_auc": 0.99, "roc_auc": 0.995}, "twin": {"pr_auc": 0.55, "roc_auc": 0.80}}[which]
    assert means == pytest.approx(want)
    for m in body["models"]:
        assert [(f["fold"], f["repeat"]) for f in m["folds"]] == [(i, 0) for i in range(5)]
        assert all(f["train"][k] >= f["validation"][k] for f in m["folds"] for k in ("pr_auc", "roc_auc"))


def test_trap_21_bodies_differ_only_in_calibration() -> None:
    pos, twin = _fx("trap_21_positive_final_choice.json"), _fx("trap_21_twin_final_choice.json")
    assert pos["calibration"] is None
    assert (twin["calibration"]["method"], twin["calibration"]["fitted_on"]) == ("isotonic", "validation_folds")
    assert {k: v for k, v in pos.items() if k != "calibration"} == {k: v for k, v in twin.items() if k != "calibration"}


# --- the registry and the pack -------------------------------------------------------------------------------------------------


REGISTRY = yaml.safe_load((HERE / "checks.yaml").read_text(encoding="utf-8"))
EXPECTED = {   # id -> (function, binds, on_fail_default, blocking_default)
    "model.baselines_present": ("check_baselines_present",
                                {"metrics": "$artifact.baseline_metrics", "required": "$args.required"}, "retry", True),
    "model.cv_fold_std_reported": ("check_cv_fold_std_reported", {"metrics": "$artifact.baseline_metrics"}, "retry", True),
    "model.implausible_score": ("check_implausible_score", {"metrics": "$artifact.baseline_metrics"}, "gate", True),
    "model.tuning_nested": ("check_tuning_nested",
                            {"tuning": "$artifact.tuning_metrics", "split_spec": "$artifact.split_spec"}, "retry", True),
    "model.beats_baseline_with_margin": ("check_beats_baseline_with_margin",
                                         {"tuning": "$artifact.tuning_metrics", "baselines": "$artifact.baseline_metrics",
                                          "baseline": "$args.baseline", "margin": "$args.margin"}, "warn", False),
    "model.holdout_scored_once": ("check_holdout_scored_once", {"metrics": "$artifact.metrics"}, "abort", True),
    "model.calibration_reported": ("check_calibration_reported", {"choice": "$artifact.final_choice", "rule": "$args.rule"},
                                   "retry", True),
    "model.threshold_from_validation": ("check_threshold_from_validation",
                                        {"choice": "$artifact.final_choice", "rule": "$args.rule",
                                         "cost_ratio": "$args.cost_ratio"},
                                        "retry", True),
    "model.train_test_gap": ("check_train_test_gap",
                             {"choice": "$artifact.final_choice", "max_relative_gap": "$args.max_relative_gap"}, "warn", False),
    "model.slice_metrics": ("check_slice_metrics", {"metrics": "$artifact.metrics", "columns": "$args.columns"}, "warn", False),
}


def test_the_registry_is_17_5_as_amended() -> None:
    assert set(REGISTRY) == set(EXPECTED)
    for cid, (func, binds, on_fail, blocking) in EXPECTED.items():
        entry = REGISTRY[cid]
        assert entry["entry"] == f"evaluation_checks:{func}", cid
        assert (entry["binds"], entry["on_fail_default"], entry["blocking_default"]) == (binds, on_fail, blocking), cid
        assert entry["citation"] == getattr(ev, func)(None, *([None] * (len(binds) - 1)))["citation"], cid
    assert "args" not in REGISTRY["model.implausible_score"]                               # 17.11 Q1 (b): no argument
    assert REGISTRY["model.beats_baseline_with_margin"]["args"] == {"margin": "corrected_se"}
    assert REGISTRY["model.threshold_from_validation"]["args"] == {"rule": None, "cost_ratio": None}      # omitted: not compared
    assert all(REGISTRY[c]["blocking_default"] is True for c in REGISTRY if c.startswith(("leak.", "model.holdout_")))


def test_the_pack_loads_with_its_three_schema_ids() -> None:
    from ds_agents.plan.skills import load_pack

    loaded = load_pack(PACK, root=PACK.parents[1])
    assert loaded.spec.name == "ml.evaluation"
    assert loaded.schema_ids == ("classification_metrics.v1", "cv_metrics.v1", "final_choice.v1")
    assert {c.id for c in loaded.checks} == set(EXPECTED)
