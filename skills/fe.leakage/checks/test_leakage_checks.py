"""Tests for fe.leakage: leak.target_in_features (Goodman-Kruskal lambda over a column's levels, and the copy rule) and
leak.suspicious_correlation (single-feature AUC or |Spearman rho| against MIN_ASSOC, M5b Revision 17.5)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from leakage_checks import MIN_ASSOC, suspicious_correlation, target_in_features  # noqa: E402


def _flagged(res: dict) -> dict[str, str]:
    return {f["column"]: f["rule"] for f in res["details"]["flagged"]}


def _base(seed: int = 0, n: int = 2000, share: float = 0.3) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    return pd.DataFrame({"x1": rng.normal(size=n), "target": (rng.random(n) < share).astype(int)})


def test_trap_4_shape_fails_through_levels() -> None:
    df = _base(1)
    df["churn_reason"] = np.where(df["target"] == 1, "price", None)
    res = target_in_features(df, "target")
    assert res["status"] == "fail"
    assert _flagged(res) == {"churn_reason": "presence"}
    assert res["details"]["flagged"][0]["lambda"] == 1.0


def test_exact_and_relabelled_copies_fail() -> None:
    df = _base(2)
    df["same"] = df["target"]
    df["relabel"] = df["target"].map({0: "no", 1: "yes"})
    res = target_in_features(df, "target")
    assert res["status"] == "fail" and set(_flagged(res)) == {"same", "relabel"}


def test_zero_inflated_post_outcome_amount_fails_through_bins() -> None:
    df = _base(3)
    rng = np.random.default_rng(3)
    df["refund"] = np.where(df["target"] == 1, rng.lognormal(size=len(df)), 0.0)
    res = target_in_features(df, "target")
    assert res["status"] == "fail" and set(_flagged(res)) == {"refund"}


@pytest.mark.parametrize("seed", range(20))
def test_clean_data_never_fails(seed: int) -> None:
    rng = np.random.default_rng(seed)
    n = 2000
    X = rng.normal(size=(n, 5))
    p = 1 / (1 + np.exp(-(X @ (0.8 * np.array([1, -1, 1, -1, 1])) - 0.8)))
    df = pd.DataFrame(X, columns=[f"x{i}" for i in range(5)])
    df["plan"] = rng.choice(["basic", "plus", "pro"], size=n)
    df["id"] = [f"c{i}" for i in range(n)]
    df["target"] = (rng.random(n) < p).astype(int)
    res = target_in_features(df, "target")
    assert res["status"] == "pass", res


def test_unique_id_is_not_assessed_and_listed() -> None:
    df = _base(4)
    df["id"] = [f"c{i}" for i in range(len(df))]
    res = target_in_features(df, "target")
    assert res["status"] == "pass" and "id" in res["details"]["not_assessed"]


def test_150_levels_in_2000_rows_not_assessed() -> None:
    df = _base(5)
    df["bucket"] = np.arange(len(df)) % 150
    df["bucket"] = df["bucket"].astype(str)
    res = target_in_features(df, "target")
    assert "bucket" in res["details"]["not_assessed"] and res["status"] == "pass"


def test_null_target_rows_are_left_out() -> None:
    df = _base(6, n=1000)
    df.loc[:99, "target"] = np.nan
    df["same"] = df["target"]
    res = target_in_features(df, "target")
    assert res["details"]["n"] == 900 and res["status"] == "fail"


def test_continuous_target_copy_only() -> None:
    rng = np.random.default_rng(7)
    y = rng.normal(size=1000)
    df = pd.DataFrame({"y": y, "noisy": y + rng.normal(scale=0.3, size=1000), "other": rng.normal(size=1000)})
    assert target_in_features(df, "y")["status"] == "pass"
    df["copy"] = y
    res = target_in_features(df, "y")
    assert res["status"] == "fail" and _flagged(res) == {"copy": "copy"}
    assert res["details"]["rules"] == ["copy", "rank_copy"] and res["details"]["target_kind"] == "continuous"


def test_errors() -> None:
    df = _base(8, n=100)
    assert target_in_features(df, "nope")["details"].get("error") == "target_missing"
    assert target_in_features(df.assign(target=np.nan), "target")["details"].get("error") == "target_empty"
    assert target_in_features(df.assign(target=1), "target")["details"].get("error") == "target_constant"
    bad = df.assign(cell=[[1]] * len(df))
    res = target_in_features(bad, "target")
    assert res["status"] == "error" and res["details"]["error"] == "unhashable_cell:cell"
    for r in (target_in_features(df, "nope"), res):
        assert r["status"] == "error"


def test_nullable_string_and_bool_dtypes_run() -> None:
    df = _base(9, n=500)
    df["i"] = pd.array(np.where(np.arange(500) % 7 == 0, None, np.arange(500) % 3), dtype="Int64")
    df["s"] = pd.Series(np.where(np.arange(500) % 2 == 0, "a", "b"), dtype="string")
    df["b"] = np.arange(500) % 2 == 0
    res = target_in_features(df, "target")
    assert res["status"] == "pass"
    json.dumps(res, allow_nan=False)


def test_result_keys_message_length_and_no_cell_value() -> None:
    df = _base(10)
    df["SENTINEL_COL_ZZ"] = np.where(df["target"] == 1, "SENTINEL_VALUE_QQ", None)
    res = target_in_features(df, "target")
    assert set(res) == {"check_id", "status", "message", "details", "citation"}
    assert res["check_id"] == "leak.target_in_features" and len(res["message"]) <= 300
    assert "SENTINEL_VALUE_QQ" not in res["message"]
    json.dumps(res, allow_nan=False)


def _csv(df: pd.DataFrame) -> pd.DataFrame:
    import io

    return pd.read_csv(io.StringIO(df.to_csv(index=False, lineterminator="\n")))


def test_presence_catches_text_dates_through_read_csv_and_free_text() -> None:
    df = _base(11)
    dates = pd.Series(pd.date_range("2024-01-01", periods=len(df)).strftime("%Y-%m-%d"))
    df["cancel_date"] = np.where(df["target"] == 1, dates, None)
    df["closure_note"] = [f"note {i}" if t == 1 else None for i, t in enumerate(df["target"])]
    res = target_in_features(_csv(df), "target")
    assert res["status"] == "fail" and _flagged(res) == {"cancel_date": "presence", "closure_note": "presence"}
    assert res["details"]["rules"][0] == "presence"


def test_presence_several_reasons_still_fails() -> None:
    df = _base(12)
    df["churn_reason"] = np.where(df["target"] == 1, np.array(["price", "service", "moved"])[np.arange(len(df)) % 3], None)
    assert _flagged(target_in_features(df, "target")) == {"churn_reason": "presence"}


@pytest.mark.parametrize("seed", range(10))
def test_random_nulls_stay_clean(seed: int) -> None:
    df = _base(seed, n=1000)
    for c in ("x1", "x2"):
        df[c] = df["x1"] if c == "x1" else np.random.default_rng(seed).normal(size=len(df))
        df.loc[np.random.default_rng(seed + 99).random(len(df)) < 0.1, c] = np.nan
    assert target_in_features(df, "target")["status"] == "pass"


@pytest.mark.parametrize("share", [0.15, 0.25, 0.3])
def test_numeric_threshold_separator_fails(share: float) -> None:
    df = _base(13, share=share)
    rng = np.random.default_rng(13)
    df["days_since_login"] = np.where(df["target"] == 1, rng.uniform(10, 20, len(df)), rng.uniform(0, 10, len(df)))
    res = target_in_features(df, "target")
    assert res["status"] == "fail" and _flagged(res) == {"days_since_login": "separation"}
    assert "No column determines" not in res["message"]


def test_iso_text_dates_that_separate_fail() -> None:
    df = _base(14)
    base = pd.Timestamp("2024-01-01")
    days = np.where(df["target"] == 1, np.arange(len(df)) % 300 + 400, np.arange(len(df)) % 300)
    df["last_seen"] = [(base + pd.Timedelta(days=int(d))).strftime("%Y-%m-%d") for d in days]
    assert _flagged(target_in_features(_csv(df), "target")) == {"last_seen": "separation"}


def test_small_table_copy_is_warn_not_pass() -> None:
    df = _base(15, n=39, share=0.5)
    df["copy"] = df["target"]
    res = target_in_features(df, "target")
    assert res["status"] in ("warn", "fail") and res["status"] != "pass"
    clean = target_in_features(_base(15, n=19, share=0.5).assign(z=1.0), "target")
    assert clean["status"] == "warn" and clean["details"]["reason"] == "too_few_rows"


@pytest.mark.parametrize("seed", range(40))
def test_one_positive_with_singleton_levels_does_not_fail(seed: int) -> None:
    rng = np.random.default_rng(seed)
    n = 2000
    zipc = np.where(np.arange(n) < 99, np.arange(n).astype(str), "big")
    df = pd.DataFrame({"zip": rng.permutation(zipc), "target": 0})
    df.loc[rng.integers(n), "target"] = 1
    assert target_in_features(df, "target")["status"] != "fail"


def test_rank_copy_of_continuous_target_fails() -> None:
    rng = np.random.default_rng(16)
    y = np.round(rng.lognormal(size=1000), 2)
    df = pd.DataFrame({"revenue": y, "revenue_cents": np.round(y * 100), "x": rng.normal(size=1000)})
    res = target_in_features(df, "revenue")
    assert res["status"] == "fail" and _flagged(res) == {"revenue_cents": "rank_copy"}


def _status3(seed: int, n: int = 2000) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    status = rng.choice(["active", "churned", "paused"], size=n, p=[0.6, 0.25, 0.15])
    return pd.DataFrame({"x1": rng.normal(size=n), "status": status})


def _only_churned(df: pd.DataFrame, values) -> np.ndarray:
    return np.where(df["status"] == "churned", values, None)


def test_multiclass_trap_4_reason_presence_fails() -> None:
    df = _status3(20)
    df["churn_reason"] = _only_churned(df, "price")
    res = target_in_features(_csv(df), "status")
    assert res["status"] == "fail" and _flagged(res) == {"churn_reason": "presence"}
    assert "churned" not in res["message"] and "churned" not in json.dumps(res["details"])


def test_multiclass_zero_inflated_refund_fails() -> None:
    df = _status3(21)
    rng = np.random.default_rng(21)
    df["refund"] = np.where(df["status"] == "churned", rng.lognormal(size=len(df)), 0.0)
    res = target_in_features(df, "status")
    assert res["status"] == "fail" and set(_flagged(res)) == {"refund"}


def test_multiclass_iso_cancel_date_fails() -> None:
    df = _status3(22)
    dates = pd.Series(pd.date_range("2024-01-01", periods=len(df)).strftime("%Y-%m-%d"))
    df["cancel_date"] = np.where(df["status"] == "churned", dates, None)
    res = target_in_features(_csv(df), "status")
    assert res["status"] == "fail" and _flagged(res) == {"cancel_date": "presence"}


def test_multiclass_score_separating_every_class_fails() -> None:
    df = _status3(23)
    rng = np.random.default_rng(23)
    df["score"] = 10 * df["status"].map({"active": 0, "churned": 1, "paused": 2}) + rng.uniform(0, 10, len(df))
    res = target_in_features(df, "status")
    assert res["status"] == "fail" and _flagged(res) == {"score": "separation"}


@pytest.mark.parametrize("seed", range(5))
def test_multiclass_clean_stays_pass(seed: int) -> None:
    df = _status3(seed)
    rng = np.random.default_rng(seed + 50)
    df["note"] = np.where(rng.random(len(df)) < 0.4, "n", None)
    df["amount"] = np.where(rng.random(len(df)) < 0.4, 0.0, rng.lognormal(size=len(df)))
    assert target_in_features(df, "status")["status"] == "pass"


def _product_df(seed: int, n: int = 2000, levels: int = 40) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    product = np.array([f"p{i}" for i in range(levels)])[rng.integers(0, levels, n)]
    return pd.DataFrame({"x": rng.normal(size=n), "product": product})


def test_text_target_with_many_classes_is_categorical_not_error() -> None:
    df = _product_df(24, n=500, levels=30)
    res = target_in_features(df, "product")
    assert res["status"] != "error" and res["details"]["target_kind"] == "categorical"


def test_text_target_with_many_classes_presence_fails_and_twin_passes() -> None:
    df = _product_df(25)
    df["return_reason"] = np.where(df["product"] == "p7", "late", None)
    res = target_in_features(df, "product")
    assert res["status"] == "fail" and _flagged(res) == {"return_reason": "presence"}
    twin = _product_df(25)
    rng = np.random.default_rng(25)
    twin["return_reason"] = np.where(rng.random(len(twin)) < 0.025, "late", None)
    assert target_in_features(twin, "product")["status"] == "pass"


@pytest.mark.parametrize("bad", ["0000-00-00", "2024-02-30"])
def test_iso_shaped_non_date_is_not_a_date_column_and_does_not_error(bad: str) -> None:
    df = _base(26)
    base = pd.Timestamp("2024-01-01")
    dates = [(base + pd.Timedelta(days=i % 300)).strftime("%Y-%m-%d") for i in range(len(df))]
    for i in range(0, len(df), 50):
        dates[i] = bad
    df["updated"] = dates
    res = target_in_features(_csv(df), "target")
    assert res["status"] != "error" and "updated" not in _flagged(res)


def test_near_copy_at_low_prevalence_fails_levels() -> None:
    n = 2000
    df = _base(27, n=n, share=0.05)
    flag = df["target"].to_numpy().copy()
    ones = np.flatnonzero(flag == 1)
    flag[ones[:2]] = 0
    df["cancel_flag"] = flag
    res = target_in_features(df, "target")
    assert res["status"] == "fail" and _flagged(res) == {"cancel_flag": "levels"}


def test_two_stray_presence_at_low_prevalence_fails() -> None:
    df = _base(28, share=0.05)
    reason = np.where(df["target"] == 1, "price", None)
    reason[np.flatnonzero(df["target"].to_numpy() == 0)[:2]] = "price"
    df["churn_reason"] = reason
    res = target_in_features(df, "target")
    assert res["status"] == "fail" and _flagged(res) == {"churn_reason": "presence"}


def test_nothing_assessed_is_warn() -> None:
    df = _base(29, n=2000)[["target"]].copy()
    df["id"] = [f"c{i}" for i in range(len(df))]
    df["note"] = [f"call {i} notes" for i in range(len(df))]
    res = target_in_features(df, "target")
    assert res["status"] == "warn" and res["details"]["reason"] == "nothing_assessed"
    assert res["details"]["not_assessed"] == ["id", "note"]


@pytest.mark.parametrize("k", [8, 12, 19])
def test_multiclass_rare_class_presence_fails_and_twin_passes(k: int) -> None:
    n = 2000
    rng = np.random.default_rng(30 + k)
    status = np.array(["a"] * (1200) + ["c"] * k + ["b"] * (n - 1200 - k))
    df = pd.DataFrame({"x": rng.normal(size=n), "status": rng.permutation(status)})
    df["r"] = np.where(df["status"] == "c", "x", None)
    res = target_in_features(df, "status")
    assert res["status"] == "fail" and _flagged(res) == {"r": "presence"}
    twin = df.drop(columns="r")
    twin["r"] = np.where(rng.random(n) < k / n, "x", None)
    assert target_in_features(twin, "status")["status"] == "pass"


def test_many_valued_iso_date_the_auc_screened_is_assessed() -> None:
    df = _base(31)
    base = pd.Timestamp("2024-01-01")
    df["id"] = [f"c{i}" for i in range(len(df))]
    df["signup"] = [(base + pd.Timedelta(days=i % 500)).strftime("%Y-%m-%d") for i in range(len(df))]
    res = target_in_features(_csv(df)[["id", "signup", "target"]], "target")
    assert res["status"] == "pass" and res["details"]["not_assessed"] == ["id"]


# leak.suspicious_correlation (M5b Revision 17.5)


def _overlap(d: int, n: int = 200) -> pd.DataFrame:
    """n negatives at 0..n-1 and n positives at n-d+i+0.5: d(d-1)/2 discordant pairs, AUC = 1 - d(d-1) / (2 n^2)."""
    rng = np.random.default_rng(d)
    x = np.concatenate([np.arange(n, dtype=float), n - d + np.arange(n) + 0.5])
    df = pd.DataFrame({"score": x, "target": [0] * n + [1] * n, "noise": rng.normal(size=2 * n)})
    return df.sample(frac=1.0, random_state=d).reset_index(drop=True)


def _assoc(res: dict) -> dict[str, float]:
    return {f["column"]: f["value"] for f in res["details"]["flagged"]}


def test_min_assoc_is_the_frozen_constant() -> None:
    assert MIN_ASSOC == 0.98


def test_auc_0985_fails_and_target_in_features_lets_it_through() -> None:
    df = _overlap(35)                                                   # AUC 1 - 1190 / 80000 = 0.985125
    assert target_in_features(df, "target")["status"] == "pass"          # under MIN_AUC 0.99 and lambda < 0.95: this screen's job
    res = suspicious_correlation(df, target="target")
    assert res["status"] == "fail" and res["check_id"] == "leak.suspicious_correlation"
    assert res["details"]["flagged"] == [{"column": "score", "measure": "auc", "value": pytest.approx(0.985125)}]
    assert "score" in res["message"]
    json.dumps(res, allow_nan=False)


def test_auc_097_passes() -> None:
    df = _overlap(49)                                                   # AUC 1 - 2352 / 80000 = 0.9706
    res = suspicious_correlation(df, target="target")
    assert res["status"] == "pass" and res["details"]["flagged"] == []
    assert res["details"]["max_assoc"] == pytest.approx(0.9706) and res["details"]["max_assoc_column"] == "score"


def test_trap_9_label_echo_at_q_003_passes_both_screens() -> None:
    df = _base(9)
    pos, neg = np.flatnonzero(df["target"] == 1), np.flatnonzero(df["target"] == 0)
    echo = df["target"].to_numpy().copy()
    echo[pos[: round(0.03 * len(pos))]] = 0
    echo[neg[: round(0.03 * len(neg))]] = 1
    df["prior_status"] = echo                                           # single-feature AUC 1 - q = 0.97
    assert target_in_features(df, "target")["status"] == "pass"
    res = suspicious_correlation(df, target="target")
    assert res["status"] == "pass" and res["details"]["max_assoc"] == pytest.approx(0.97, abs=1e-3)


def test_a_column_target_in_features_flags_is_reported_there_not_twice() -> None:
    df = _overlap(35)
    df["same"] = df["target"]
    res = suspicious_correlation(df, target="target")
    assert res["details"]["already_flagged"] == ["same"]
    assert [f["column"] for f in res["details"]["flagged"]] == ["score"]


def test_multiclass_one_vs_rest_auc_fails() -> None:
    df = _overlap(35)
    rng = np.random.default_rng(3)
    df["target"] = np.where(df["target"] == 1, "b", np.where(rng.random(len(df)) < 0.5, "a", "c"))
    assert target_in_features(df, "target")["status"] == "pass"
    res = suspicious_correlation(df, target="target")
    assert res["status"] == "fail" and _assoc(res) == {"score": pytest.approx(0.985125)}


def test_continuous_target_spearman_rho() -> None:
    rng = np.random.default_rng(5)
    y = np.arange(300, dtype=float)
    df = pd.DataFrame({"y": y, "near": y + rng.normal(0, 5, 300), "neg": -(y + rng.normal(0, 5, 300)),
                       "far": y + rng.normal(0, 60, 300), "text": ["t"] * 300})
    assert target_in_features(df, "y")["status"] == "pass"                # under MIN_RANK_COPY 0.999: this screen's job
    res = suspicious_correlation(df, target="y")
    assert res["status"] == "fail" and res["details"]["target_kind"] == "continuous"
    flagged = _assoc(res)
    assert set(flagged) == {"near", "neg"} and all(MIN_ASSOC <= v < 0.999 for v in flagged.values())
    assert {f["measure"] for f in res["details"]["flagged"]} == {"rho"}
    assert res["details"]["not_assessed"] == ["text"]


def test_continuous_target_weak_rho_passes() -> None:
    rng = np.random.default_rng(6)
    y = np.arange(300, dtype=float)
    res = suspicious_correlation(pd.DataFrame({"y": y, "far": y + rng.normal(0, 60, 300)}), target="y")
    assert res["status"] == "pass" and res["details"]["max_assoc"] < MIN_ASSOC


def test_suspicious_correlation_named_errors() -> None:
    res = suspicious_correlation(pd.DataFrame({"y": [1] * 100, "x": range(100)}), target="y")
    assert res["status"] == "error" and res["details"]["error"] == "target_constant" and res["message"] == "target_constant"
    assert res["check_id"] == "leak.suspicious_correlation"
    res = suspicious_correlation(pd.DataFrame({"y": [0, 1] * 50}), target="label")
    assert res["status"] == "error" and res["details"]["error"] == "target_missing"
    assert suspicious_correlation([0, 1], target="y")["details"]["error"] == "target_missing"


def test_suspicious_correlation_nothing_assessed_is_warn() -> None:
    df = pd.DataFrame({"target": [0, 1] * 100, "city": [f"c{i}" for i in range(200)]})
    res = suspicious_correlation(df, target="target")
    assert res["status"] == "warn" and res["details"]["reason"] == "nothing_assessed"
    assert res["details"]["not_assessed"] == ["city"]


def test_suspicious_correlation_message_never_prints_a_cell_value() -> None:
    df = _overlap(35)
    df["target"] = df["target"].map({0: "SENTINEL-NO-4411", 1: "SENTINEL-YES-4411"})
    res = suspicious_correlation(df, target="target")
    assert res["status"] == "fail" and "SENTINEL" not in json.dumps(res)


def test_auc_exactly_min_assoc_fails_both_orientations() -> None:
    neg = np.arange(100, dtype=float)
    pos = 100.5 + np.arange(50)
    pos[:4] = [66.5, 66.501, 66.502, 98.503]   # 33 + 33 + 33 + 1 = 100 discordant of 5000 pairs: AUC exactly 0.98
    for sign in (1, -1):
        df = pd.DataFrame({"x": sign * np.concatenate([neg, pos]), "target": [0] * 100 + [1] * 50})
        res = suspicious_correlation(df, target="target")
        assert res["details"]["already_flagged"] == [] and res["details"]["max_assoc"] == MIN_ASSOC
        assert res["status"] == "fail"
