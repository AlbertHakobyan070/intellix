"""The ``ml.evaluation`` checks (docs/contracts/M5b.md Revision 17 section 17.5 as amended by section 17.11; ML-b WP b1).

Pure functions over the decoded JSON artifacts (``$artifact`` reads ``*.json`` only, so no check opens a model). Standard library
only: no scikit-learn, pyarrow, joblib or ``ds_agents`` import; loadable standalone. Each returns COOKBOOKS section 6's
``{check_id, status, message, details, citation}``. Messages and details carry model, column and field names, counts and the
artifact's own aggregate numbers, never a row value or a slice level.

Shared reading rules. A number is a finite ``int`` or ``float`` (never a ``bool``). A ``cv_metrics.v1`` body must be an
object whose ``primary_metric`` is one of the six (``pr_auc``, ``roc_auc``, ``log_loss``, ``brier``, ``f1``,
``balanced_accuracy``), whose ``greater_is_better`` is false exactly for ``log_loss`` and ``brier``, whose ``n_folds`` (>= 2)
and ``repeats`` (>= 1) are integers, and whose ``models`` is a non-empty list of objects with distinct non-empty string names and
a list of object ``folds`` (each with integer ``fold`` and ``repeat`` and object ``train`` and ``validation``) whose
``(fold, repeat)`` pairs are every pair of ``range(n_folds) x range(repeats)`` exactly once (17.11 Q1 (c)). A fold score that a
check reads is finite and in [0, 1] (``log_loss``: in [0, inf)). Anything else, and every input problem named below, is
``error`` ``metrics_invalid``; the message is the code alone and ``details.error`` repeats it.

- ``check_baselines_present(metrics, required)`` (``model.baselines_present``, retry): ``required`` is a non-empty list of
  strings. ``fail`` when a required name is not a model (``details.missing``) or its folds carry fewer than 2 finite primary
  validation scores (``details.too_few_folds``).
- ``check_cv_fold_std_reported(metrics)`` (``model.cv_fold_std_reported``, retry): every model needs at least 2 folds, each with a
  finite primary validation score, and an object ``summary``. ``fail`` when ``summary[primary]`` is absent or not an object
  (``details.not_reported``), or its ``mean``, ``sd`` (sample SD, ddof 1) or ``n`` differ from the recomputation over every fold
  (``details.mismatched``; numbers within ``1e-9 * max(1, |recomputed|)``).
- ``check_implausible_score(metrics)`` (``model.implausible_score``, gate; 17.11 Q1): reads cross-validated ROC AUC whatever the
  primary metric is. ``fail`` when any model, dummies included, has a mean over every fold's ``validation.roc_auc`` (every fold
  of every repeat, recomputed; the analyst's ``summary`` is not read) of at least ``IMPLAUSIBLE_AUC`` (0.95, Gini 0.90).
  ``metrics_invalid`` when a fold has no ``validation.roc_auc`` in [0, 1]. For a multiclass target, ``roc_auc`` is the macro
  one-vs-rest AUC (``roc_auc_score(y, proba, multi_class="ovr", average="macro")``); chance is still 0.5 (Hand & Till 2001).
  ``details``: ``{read, threshold, max_model, max_mean_auc, gini, n_folds, primary_metric, primary_means}`` (``primary_means``
  is reported only, null for a model whose primary scores are not all finite).
- ``check_tuning_nested(tuning, split_spec)`` (``model.tuning_nested``, retry): ``fail`` when ``tuning.tuning`` is null, its
  ``scheme`` is not ``split_spec.tuning``, or ``inner_n_splits < 2`` with a scheme other than ``inner_validation_split``.
  ``tuning.tuning`` that is not an object or null, a non-string ``scheme``, a non-integer ``inner_n_splits``, or a
  ``split_spec`` without a string ``tuning`` is ``metrics_invalid``.
- ``check_beats_baseline_with_margin(tuning, baselines, baseline, margin)`` (``model.beats_baseline_with_margin``, warn; 17.11
  finding 2): ``margin`` must be ``corrected_se``. The tuned model is the tuning artifact's model with the best mean primary
  validation score in the metric's direction. Its folds pair with the named baseline's by ``(fold, repeat)``; the two sets must
  be equal with no repeat, J >= 2 pairs, both artifacts share ``primary_metric`` and ``greater_is_better``, and K =
  ``tuning.n_folds`` >= 2. With d the direction-aware differences, ``pass`` when ``mean(d) > sd(d) * sqrt(1/J + 1/(K-1))``
  (Nadeau-Bengio's corrected standard error), or, when ``sd(d)`` is 0, when ``mean(d) > 0``.
- ``check_holdout_scored_once(metrics)`` (``model.holdout_scored_once``, abort): ``fail`` unless ``holdout.n_scorings == 1``
  (an integer; the analyst's count).
- ``check_calibration_reported(choice)`` (``model.calibration_reported``, retry; binds ``final_choice``): ``fail`` when
  ``calibration`` is null (``calibration_null``), or any of ``method`` not isotonic or sigmoid, ``fitted_on`` not
  ``validation_folds``, ``brier_before`` or ``brier_after`` outside [0, 1], ``n_bins < 2`` (``details.failures`` names the
  fields). An absent ``calibration`` key, a non-object block, non-string text fields, non-finite Brier scores or a non-integer
  ``n_bins`` is ``metrics_invalid``. With the pre-registered ``rule`` (a key of ``CALIBRATION_RULES``; else ``metrics_invalid``)
  it also ``fail``s when ``n_oof_rows`` (the pooled out-of-fold rows the calibrator was fitted on) is absent or below 1
  (``n_oof_rows``), or when ``method`` is not the rule's (``rule``: sigmoid under the rule's row count, else isotonic); a
  non-integer ``n_oof_rows`` is ``metrics_invalid``. ``rule`` None compares nothing, as before (live demo (c) run 5 fitted
  isotonic on 960 rows under the locked rule, L-167).
- ``check_threshold_from_validation(choice, rule=None, cost_ratio=None)`` (``model.threshold_from_validation``, retry):
  ``fail`` unless
  ``threshold.chosen_on == "validation_folds"`` (a string; else ``metrics_invalid``). With the pre-registered ``rule`` (one of
  ``THRESHOLD_RULES``; else ``metrics_invalid``) it also ``fail``s when ``threshold.rule`` differs from it. For ``cost`` the
  pre-registered ``cost_ratio`` must be a positive number (else ``metrics_invalid``) and ``threshold.cost_ratio`` must equal it
  exactly (else ``fail``). ``rule`` None compares nothing (the message says so).
- ``check_train_test_gap(choice, max_relative_gap)`` (``model.train_test_gap``, warn): the gap is recomputed from
  ``train_validation_gap.train`` and ``.validation``: ``(train - validation) / |train|``, mirrored for ``log_loss`` and
  ``brier``; ``fail`` when it exceeds ``max_relative_gap`` (a number >= 0). The analyst's ``relative_gap`` is reported, not used.
  ``train`` 0 is ``metrics_invalid`` for a greater-is-better metric; for a loss it is ``fail`` when ``validation > 0`` (the model
  interpolates the training folds; ``details.relative_gap`` null), else ``pass``.
- ``check_slice_metrics(metrics, columns)`` (``model.slice_metrics``, warn): ``metrics.slices`` is a list of objects with a string
  ``column``. With ``columns`` null or empty: ``pass``, ``details.n_columns`` 0, message "no fairness_columns requested". Else
  (a list of strings) ``fail`` when a requested column has no slice (``details.missing``) or a slice without a positive integer
  ``n`` or a finite ``primary`` (``details.incomplete``).

Residuals (named): every number here is the analyst's statement, traced for internal consistency (folds against summaries, the
gap against its parts); no check can open the model or see the predictions. ``n_scorings`` counts within one attempt;
17.11 Q2's finalize/score split is what keeps a retry from looking at the holdout twice.
"""
from __future__ import annotations

import math
from typing import Any

IMPLAUSIBLE_AUC = 0.95                    # 17.11 Q1 (c): Gini 0.90; a module constant no cookbook argument can weaken
METRICS = ("pr_auc", "roc_auc", "log_loss", "brier", "f1", "balanced_accuracy")
LOSSES = ("log_loss", "brier")
CALIBRATORS = ("isotonic", "sigmoid")
# the cookbook's `calibration_method_rule` values -> the pooled out-of-fold row count below which the rule asks for sigmoid
CALIBRATION_RULES = {"sigmoid_if_pooled_oof_rows_below_1000_else_isotonic": 1000}
VALIDATION_FOLDS = "validation_folds"
THRESHOLD_RULES = ("f1_max", "youden", "cost")      # the cookbook's `threshold_rule` values (ml.tabular_classification 1.5.0)
SUMMARY_RTOL = 1e-9

CITATIONS = {
    "model.baselines_present": "Kapoor & Narayanan 2023, Patterns 4(9):100804; Hastie, Tibshirani & Friedman 2009, ch. 7",
    "model.cv_fold_std_reported": "Bengio & Grandvalet 2004, JMLR 5:1089; Bouckaert & Frank 2004, PAKDD",
    "model.implausible_score": "Kapoor & Narayanan 2023, Patterns 4(9):100804; Kaufman et al. 2012, ACM TKDD 6(4):15; "
                               "Hand & Till 2001, Machine Learning 45:171",
    "model.tuning_nested": "Cawley & Talbot 2010, JMLR 11:2079; Varma & Simon 2006, BMC Bioinformatics 7:91",
    "model.beats_baseline_with_margin": "Nadeau & Bengio 2003, Machine Learning 52:239; Bouckaert & Frank 2004, PAKDD",
    "model.holdout_scored_once": "Hastie, Tibshirani & Friedman 2009, section 7.2; Dwork et al. 2015, Science 349:636",
    "model.calibration_reported": "Niculescu-Mizil & Caruana 2005, ICML; Zadrozny & Elkan 2002, KDD",
    "model.threshold_from_validation": "Cawley & Talbot 2010, JMLR 11:2079; Hastie, Tibshirani & Friedman 2009, section 7.2",
    "model.train_test_gap": "Hastie, Tibshirani & Friedman 2009, section 7.4",
    "model.slice_metrics": "Mitchell et al. 2019, FAT* (Model Cards for Model Reporting)",
}


class MetricsInvalid(Exception):
    """An input the check cannot read (`error` `metrics_invalid`)."""


def _result(check_id: str, status: str, message: str, details: dict[str, Any]) -> dict[str, Any]:
    return {"check_id": check_id, "status": status, "message": message, "details": details, "citation": CITATIONS[check_id]}


def _error(check_id: str) -> dict[str, Any]:
    return _result(check_id, "error", "metrics_invalid", {"error": "metrics_invalid"})


def _require(ok: bool) -> None:
    if not ok:
        raise MetricsInvalid


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _number(value: Any) -> float:
    _require(_is_number(value))
    return float(value)


def _mean(values: list[float]) -> float:
    return math.fsum(values) / len(values)


def _sd(values: list[float]) -> float:
    m = _mean(values)
    return math.sqrt(math.fsum((v - m) ** 2 for v in values) / (len(values) - 1))


def _header(metrics: Any) -> tuple[str, bool, list[dict[str, Any]]]:
    """(primary metric, greater_is_better, models) of a cv_metrics.v1 body, under the module's shared reading rules."""
    _require(isinstance(metrics, dict))
    primary, greater, models = metrics.get("primary_metric"), metrics.get("greater_is_better"), metrics.get("models")
    _require(primary in METRICS and greater is (primary not in LOSSES))
    n_folds, repeats = metrics.get("n_folds"), metrics.get("repeats")
    _require(_is_int(n_folds) and n_folds >= 2 and _is_int(repeats) and repeats >= 1)
    grid = [(k, r) for k in range(n_folds) for r in range(repeats)]
    _require(isinstance(models, list) and len(models) > 0)
    names = []
    for model in models:
        _require(isinstance(model, dict) and isinstance(model.get("name"), str) and model["name"] != "")
        folds = model.get("folds")
        _require(isinstance(folds, list))
        for fold in folds:
            _require(isinstance(fold, dict) and _is_int(fold.get("fold")) and _is_int(fold.get("repeat"))
                     and isinstance(fold.get("train"), dict) and isinstance(fold.get("validation"), dict))
        _require(sorted((f["fold"], f["repeat"]) for f in folds) == grid)       # 17.11 Q1 (c): every fold of every repeat, once
        names.append(model["name"])
    _require(len(set(names)) == len(names))
    return primary, greater, models


def _score(value: Any, metric: str) -> float:
    """A fold score: finite, in [0, 1], or in [0, inf) for log_loss; else `metrics_invalid`."""
    v = _number(value)
    _require(v >= 0 and (metric == "log_loss" or v <= 1))
    return v


def _scores(model: dict[str, Any], metric: str) -> list[float]:
    """Every fold's validation `metric` (at least 2 folds, by `_header`), each a `_score`."""
    return [_score(fold["validation"].get(metric), metric) for fold in model["folds"]]


def _close(reported: Any, recomputed: float) -> bool:
    return _is_number(reported) and abs(reported - recomputed) <= SUMMARY_RTOL * max(1.0, abs(recomputed))


# --- the baselines step --------------------------------------------------------------------------------------------------------


def check_baselines_present(metrics: Any, required: Any) -> dict[str, Any]:
    """`model.baselines_present` (module docstring)."""
    cid = "model.baselines_present"
    try:
        primary, _, models = _header(metrics)
        _require(isinstance(required, list) and len(required) > 0 and all(isinstance(r, str) for r in required))
    except MetricsInvalid:
        return _error(cid)
    by_name = {m["name"]: m for m in models}
    missing = [r for r in required if r not in by_name]
    few = [r for r in required if r in by_name
           and sum(_is_number(f["validation"].get(primary)) for f in by_name[r]["folds"]) < 2]
    details = {"primary_metric": primary, "required": list(required), "missing": missing, "too_few_folds": few}
    if missing or few:
        parts = ([f"missing: {', '.join(missing)}"] if missing else []) + (
            [f"fewer than 2 folds with a finite validation {primary}: {', '.join(few)}"] if few else [])
        return _result(cid, "fail", "required baselines " + "; ".join(parts), details)
    return _result(cid, "pass", f"all {len(required)} required baselines carry at least 2 folds of validation {primary}", details)


def check_cv_fold_std_reported(metrics: Any) -> dict[str, Any]:
    """`model.cv_fold_std_reported` (module docstring)."""
    cid = "model.cv_fold_std_reported"
    try:
        primary, _, models = _header(metrics)
        folds = {m["name"]: _scores(m, primary) for m in models}
        for m in models:
            _require(isinstance(m.get("summary"), dict))
    except MetricsInvalid:
        return _error(cid)
    not_reported, mismatched = [], []
    for m in models:
        s, values = m["summary"].get(primary), folds[m["name"]]
        if not isinstance(s, dict):
            not_reported.append(m["name"])
            continue
        fields = [f for f, ok in (("mean", _close(s.get("mean"), _mean(values))), ("sd", _close(s.get("sd"), _sd(values))),
                                  ("n", _is_int(s.get("n")) and s["n"] == len(values))) if not ok]
        if fields:
            mismatched.append({"model": m["name"], "fields": fields})
    details = {"primary_metric": primary, "n_models": len(models), "not_reported": not_reported, "mismatched": mismatched}
    if not_reported or mismatched:
        parts = ([f"no summary.{primary}: {', '.join(not_reported)}"] if not_reported else []) + (
            [f"summary.{primary} differs from the folds: " + ", ".join(f"{x['model']} ({'/'.join(x['fields'])})"
                                                               for x in mismatched)] if mismatched else [])
        return _result(cid, "fail", "; ".join(parts), details)
    return _result(cid, "pass", f"every model's summary.{primary} mean, sample SD and n equal the recomputation from its folds",
                   details)


def check_implausible_score(metrics: Any) -> dict[str, Any]:
    """`model.implausible_score` (module docstring; 17.11 Q1)."""
    cid = "model.implausible_score"
    try:
        primary, _, models = _header(metrics)
        aucs = {m["name"]: _scores(m, "roc_auc") for m in models}
    except MetricsInvalid:
        return _error(cid)
    means = {name: _mean(values) for name, values in aucs.items()}
    top = max(means, key=lambda name: means[name])
    primary_means = {}
    for m in models:
        values = [f["validation"].get(primary) for f in m["folds"]]
        primary_means[m["name"]] = _mean([float(v) for v in values]) if all(_is_number(v) for v in values) else None
    details = {"read": "roc_auc", "threshold": IMPLAUSIBLE_AUC, "max_model": top, "max_mean_auc": means[top],
               "gini": 2 * means[top] - 1, "n_folds": len(aucs[top]), "primary_metric": primary, "primary_means": primary_means}
    if means[top] >= IMPLAUSIBLE_AUC:
        gini = 2 * means[top] - 1
        return _result(cid, "fail", f"{top} has a cross-validated mean ROC AUC of {means[top]:.4f} (Gini {gini:.4f}) "
                                    f"over {len(aucs[top])} folds, at or above {IMPLAUSIBLE_AUC}: a leakage symptom until the "
                                    f"owner confirms a near-separable domain (the gate reads ROC AUC whatever the primary "
                                    f"metric, here {primary})", details)
    return _result(cid, "pass", f"the highest cross-validated mean ROC AUC is {means[top]:.4f} ({top}), below {IMPLAUSIBLE_AUC}",
                   details)


# --- the tune step -------------------------------------------------------------------------------------------------------------


def check_tuning_nested(tuning: Any, split_spec: Any) -> dict[str, Any]:
    """`model.tuning_nested` (module docstring)."""
    cid = "model.tuning_nested"
    try:
        _header(tuning)
        block = tuning.get("tuning")
        _require(block is None or isinstance(block, dict))
        _require(isinstance(split_spec, dict) and isinstance(split_spec.get("tuning"), str))
        if block is not None:
            _require(isinstance(block.get("scheme"), str) and _is_int(block.get("inner_n_splits")))
    except MetricsInvalid:
        return _error(cid)
    want = split_spec["tuning"]
    if block is None:
        return _result(cid, "fail", f"tuning_metrics has no tuning block (split_spec.tuning is {want})",
                       {"expected_scheme": want, "scheme": None, "scheme_matches": False, "inner_n_splits": None})
    scheme, inner = block["scheme"], block["inner_n_splits"]
    details = {"expected_scheme": want, "scheme": scheme, "scheme_matches": scheme == want, "inner_n_splits": inner}
    parts = [] if scheme == want else [f"the tuning scheme is {scheme}, not split_spec.tuning {want}"]
    if scheme != "inner_validation_split" and inner < 2:
        parts.append(f"inner_n_splits is {inner}; a nested search needs at least 2 inner splits")
    if parts:
        return _result(cid, "fail", "; ".join(parts), details)
    return _result(cid, "pass", f"the search is {scheme} as split_spec says, with {inner} inner splits", details)


def _paired(model: dict[str, Any], metric: str) -> dict[tuple[int, int], float]:
    """(fold, repeat) -> validation `metric`; `metrics_invalid` on a repeated pair or a non-finite score."""
    pairs = {(f["fold"], f["repeat"]): _score(f["validation"].get(metric), metric) for f in model["folds"]}
    _require(len(pairs) == len(model["folds"]))
    return pairs


def check_beats_baseline_with_margin(tuning: Any, baselines: Any, baseline: Any, margin: Any) -> dict[str, Any]:
    """`model.beats_baseline_with_margin` (module docstring; 17.11 finding 2)."""
    cid = "model.beats_baseline_with_margin"
    try:
        primary, greater, tuned_models = _header(tuning)
        b_primary, b_greater, base_models = _header(baselines)
        _require(margin == "corrected_se" and isinstance(baseline, str))
        _require((b_primary, b_greater) == (primary, greater))
        k = tuning["n_folds"]                                                    # an integer >= 2, by _header
        base = next((m for m in base_models if m["name"] == baseline), None)
        _require(base is not None)
        sign = 1.0 if greater else -1.0
        tuned = max(tuned_models, key=lambda m: sign * _mean(_scores(m, primary)))
        t_pairs, b_pairs = _paired(tuned, primary), _paired(base, primary)
        _require(set(t_pairs) == set(b_pairs) and len(t_pairs) >= 2)
    except MetricsInvalid:
        return _error(cid)
    d = [sign * (t_pairs[key] - b_pairs[key]) for key in sorted(t_pairs)]
    j, mean_d, sd_d = len(d), _mean(d), _sd(d)
    se = sd_d * math.sqrt(1 / j + 1 / (k - 1))
    beats = mean_d > se if sd_d > 0 else mean_d > 0
    details = {"primary_metric": primary, "greater_is_better": greater, "tuned_model": tuned["name"], "baseline": baseline,
               "n_pairs": j, "n_folds": k, "mean_diff": mean_d, "sd_diff": sd_d, "corrected_se": se, "beats": beats}
    words = (f"{tuned['name']} against {baseline} over {j} paired folds: mean {primary} difference {mean_d:.4f} "
             f"(in the metric's direction), corrected SE {se:.4f}")
    if beats:
        return _result(cid, "pass", f"{words}: beaten by more than one corrected standard error", details)
    return _result(cid, "fail", f"{words}: not beaten by more than one corrected standard error", details)


# --- the finalize and score steps ----------------------------------------------------------------------------------------------


def check_holdout_scored_once(metrics: Any) -> dict[str, Any]:
    """`model.holdout_scored_once` (module docstring)."""
    cid = "model.holdout_scored_once"
    try:
        _require(isinstance(metrics, dict) and isinstance(metrics.get("holdout"), dict))
        n = metrics["holdout"].get("n_scorings")
        _require(_is_int(n))
    except MetricsInvalid:
        return _error(cid)
    if n != 1:
        return _result(cid, "fail", f"the holdout was scored {n} times, not once", {"n_scorings": n})
    return _result(cid, "pass", "the holdout was scored once", {"n_scorings": n})


def check_calibration_reported(choice: Any, rule: Any = None) -> dict[str, Any]:
    """`model.calibration_reported` (module docstring; binds final_choice, 17.11 Q2)."""
    cid = "model.calibration_reported"
    try:
        _require(isinstance(choice, dict) and "calibration" in choice)
        _require(rule is None or rule in CALIBRATION_RULES)
        cal = choice["calibration"]
        _require(cal is None or isinstance(cal, dict))
        if cal is not None:
            _require(isinstance(cal.get("method"), str) and isinstance(cal.get("fitted_on"), str))
            before, after = _number(cal.get("brier_before")), _number(cal.get("brier_after"))
            _require(_is_int(cal.get("n_bins")))
            n_oof = cal.get("n_oof_rows")
            _require(n_oof is None or _is_int(n_oof))
    except MetricsInvalid:
        return _error(cid)
    if cal is None:
        return _result(cid, "fail", "no calibrator was reported (calibration is null)", {"failures": ["calibration_null"]})
    rules = [("method", cal["method"] in CALIBRATORS), ("fitted_on", cal["fitted_on"] == VALIDATION_FOLDS),
             ("brier_before", 0.0 <= before <= 1.0), ("brier_after", 0.0 <= after <= 1.0), ("n_bins", cal["n_bins"] >= 2)]
    expected = None
    if rule is not None:
        counted = n_oof is not None and n_oof >= 1
        expected = None if not counted else "sigmoid" if n_oof < CALIBRATION_RULES[rule] else "isotonic"
        rules += [("n_oof_rows", counted), ("rule", not counted or cal["method"] == expected)]
    failures = [field for field, ok in rules if not ok]
    details = {"failures": failures, "method": cal["method"] if cal["method"] in CALIBRATORS else None,
               "fitted_on_validation_folds": cal["fitted_on"] == VALIDATION_FOLDS, "brier_before": before, "brier_after": after,
               "n_bins": cal["n_bins"], "rule": rule, "n_oof_rows": n_oof, "expected_method": expected}
    if failures:
        return _result(cid, "fail", "the calibration block fails on " + ", ".join(failures) + " (method isotonic or sigmoid, "
                                    "fitted on validation_folds, Brier scores in [0, 1], n_bins at least 2"
                                    + (f"; under {rule}, n_oof_rows at least 1 and the method it names" if rule else "") + ")",
                       details)
    return _result(cid, "pass", f"{cal['method']} calibration fitted on validation folds; Brier {before:.4f} before, "
                                f"{after:.4f} after, {cal['n_bins']} bins", details)


def check_threshold_from_validation(choice: Any, rule: Any = None, cost_ratio: Any = None) -> dict[str, Any]:
    """`model.threshold_from_validation` (module docstring)."""
    cid = "model.threshold_from_validation"
    try:
        _require(isinstance(choice, dict) and isinstance(choice.get("threshold"), dict))
        where = choice["threshold"].get("chosen_on")
        _require(isinstance(where, str))
        _require(rule is None or rule in THRESHOLD_RULES)
        reported = choice["threshold"].get("rule")
        _require(rule is None or isinstance(reported, str))
        ratio = choice["threshold"].get("cost_ratio")
        _require(rule != "cost" or (_is_number(cost_ratio) and cost_ratio > 0))     # the locked ratio of a cost rule
        _require(rule != "cost" or reported != "cost" or ratio is None or _is_number(ratio))
    except MetricsInvalid:
        return _error(cid)
    ok = where == VALIDATION_FOLDS
    details = {"chosen_on_validation_folds": ok, "rule": rule, "reported_rule": reported if rule is not None else None,
               "rule_matches": None if rule is None else reported == rule,
               "cost_ratio": cost_ratio if rule == "cost" else None, "reported_cost_ratio": ratio if rule == "cost" else None}
    if not ok:
        return _result(cid, "fail", "the threshold was not chosen on validation_folds", details)
    if rule is None:
        return _result(cid, "pass", "the threshold was chosen on validation folds (no pre-registered rule to compare)", details)
    if reported != rule:
        return _result(cid, "fail", f"the threshold rule reported is {reported}, the pre-registered rule is {rule}", details)
    if rule == "cost" and ratio != cost_ratio:
        message = f"the threshold cost_ratio reported is {ratio}, the pre-registered cost_ratio is {cost_ratio}"
        return _result(cid, "fail", message,
                       details)
    return _result(cid, "pass", f"the threshold was chosen on validation folds by the pre-registered rule {rule}", details)


def check_train_test_gap(choice: Any, max_relative_gap: Any) -> dict[str, Any]:
    """`model.train_test_gap` (module docstring)."""
    cid = "model.train_test_gap"
    try:
        _require(isinstance(choice, dict) and choice.get("primary_metric") in METRICS)
        gap = choice.get("train_validation_gap")
        _require(isinstance(gap, dict))
        train, validation, limit = _number(gap.get("train")), _number(gap.get("validation")), _number(max_relative_gap)
        primary = choice["primary_metric"]
        loss = primary in LOSSES
        _require((train != 0 or loss) and limit >= 0)
    except MetricsInvalid:
        return _error(cid)
    relative = None if train == 0 else ((validation - train) if loss else (train - validation)) / abs(train)
    reported = gap.get("relative_gap")
    details = {"primary_metric": primary, "greater_is_better": not loss, "train": train, "validation": validation,
               "relative_gap": relative, "reported_relative_gap": reported if _is_number(reported) else None,
               "max_relative_gap": limit}
    if relative is None:                                                         # a loss of 0 on the training folds
        words = f"train {primary} 0, validation {validation:.4f}"
        if validation > train:
            return _result(cid, "fail", f"{words}; train loss 0: the model interpolates the training folds", details)
        return _result(cid, "pass", f"{words}: no gap", details)
    words = f"train {primary} {train:.4f}, validation {validation:.4f}: relative gap {relative:.4f} (limit {limit})"
    if relative > limit:
        return _result(cid, "fail", f"{words}; the model fits the training folds markedly better than it validates", details)
    return _result(cid, "pass", words, details)


def check_slice_metrics(metrics: Any, columns: Any) -> dict[str, Any]:
    """`model.slice_metrics` (module docstring)."""
    cid = "model.slice_metrics"
    try:
        _require(isinstance(metrics, dict) and isinstance(metrics.get("slices"), list))
        slices = metrics["slices"]
        _require(all(isinstance(s, dict) and isinstance(s.get("column"), str) for s in slices))
        _require(columns is None or (isinstance(columns, list) and all(isinstance(c, str) for c in columns)))
    except MetricsInvalid:
        return _error(cid)
    if not columns:
        return _result(cid, "pass", "no fairness_columns requested", {"n_columns": 0, "missing": [], "incomplete": []})
    by_column: dict[str, list[dict[str, Any]]] = {}
    for s in slices:
        by_column.setdefault(s["column"], []).append(s)
    missing = [c for c in columns if c not in by_column]
    incomplete = [c for c in columns if c in by_column and not all(
        _is_int(s.get("n")) and s["n"] > 0 and _is_number(s.get("primary")) for s in by_column[c])]
    details = {"n_columns": len(columns), "missing": missing, "incomplete": incomplete,
               "n_slices": {c: len(by_column.get(c, [])) for c in columns}}
    if missing or incomplete:
        parts = ([f"no slices for {', '.join(missing)}"] if missing else []) + (
            [f"slices without n or the primary metric for {', '.join(incomplete)}"] if incomplete else [])
        return _result(cid, "fail", "; ".join(parts), details)
    return _result(cid, "pass", f"every requested column ({len(columns)}) has slices with n and the primary metric", details)


__all__ = ["IMPLAUSIBLE_AUC", "MetricsInvalid", "check_baselines_present", "check_beats_baseline_with_margin",
           "check_calibration_reported", "check_cv_fold_std_reported", "check_holdout_scored_once", "check_implausible_score",
           "check_slice_metrics", "check_threshold_from_validation", "check_train_test_gap", "check_tuning_nested"]
