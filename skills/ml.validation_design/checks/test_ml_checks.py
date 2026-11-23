"""Pack tests of the ml.validation_design leakage checks (docs/contracts/M5b.md section 7 with Revisions 3-8).

`leak.split_disjoint` and `leak.temporal_split` read the staged rows and `holdout_keys` (never `split_spec`), the
platform-built profile and, for entity mode, the platform-built `cv_choice`. Each case below is one of section 7's pack tests.
"""
from __future__ import annotations

import datetime as dt
import json
import math
import sys
from decimal import Decimal
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import no_temporal_leakage as ntl  # noqa: E402
from no_temporal_leakage import (  # noqa: E402
    check_features_not_after_label,
    check_no_temporal_leakage,
    check_split_disjoint,
)

NO_ML = {"time_index": {"present": False, "column": None}, "groups": {"present": False, "column": None}}
GROUP_CHOICE = {"rule_id": "group", "selected": {"scheme": "group_kfold", "holdout": "grouped_random_20pct"}}
PANEL_CHOICE = {"rule_id": "panel_time", "selected": {"scheme": "grouped_forward_chaining", "holdout": "last_time_block"}}


def _random_holdout(n: int, seed: int, share: float = 0.2) -> np.ndarray:
    return np.sort(np.random.default_rng(seed).choice(n, size=round(share * n), replace=False))


def _rows_keys(positions) -> pd.DataFrame:
    return pd.DataFrame({"_row": np.asarray(positions, dtype="int64")})


def _continuous(n: int, seed: int, share: float = 0.0, *, p: int = 3) -> pd.DataFrame:
    """n rows of p continuous features and a binary target with an `id` key; `share`·n copies appended under new ids."""
    rng = np.random.default_rng(seed)
    frame = pd.DataFrame({f"x{j}": rng.standard_normal(n) for j in range(p)})
    frame["y"] = (rng.random(n) < 0.3).astype(int)
    k = round(share * n)
    if k:
        frame = pd.concat([frame, frame.iloc[rng.choice(n, size=k, replace=False)]], ignore_index=True)
    frame.insert(0, "id", [f"r{i:06d}" for i in range(len(frame))])
    return frame


def _id_keys(frame: pd.DataFrame, seed: int) -> pd.DataFrame:
    return pd.DataFrame({"id": frame["id"].to_numpy()[_random_holdout(len(frame), seed)]})


# --- leak.split_disjoint: content mode --------------------------------------------------------------------------------------


def test_content_fail_factor_is_the_named_constant() -> None:
    """Revision 14 T4: 2 is confirmed, and the module states its boundary rate."""
    assert ntl.CONTENT_FAIL_FACTOR == 2
    doc = " ".join(ntl.__doc__.split())
    assert "1 - exp(-n_h n_r / n^2)" in doc
    assert "1 - exp(-(1 - 1/K)/2): about 33 % at K = 5" in doc              # re-review finding 3: the fold form's rate


@pytest.mark.parametrize("share", [0.05, 0.12, 0.30])
def test_planted_copies_under_new_ids_fail_and_the_same_data_without_them_passes(share: float) -> None:
    frame = _continuous(2000, seed=1, share=share)
    r = check_split_disjoint(frame, _id_keys(frame, 2), NO_ML, None, None)
    assert r["status"] == "fail" and r["check_id"] == "leak.split_disjoint"
    c = r["details"]["content"]
    assert c["n_shared_contents"] > 0 and c["log_support"] >= c["fail_at"] == pytest.approx(2 * math.log(len(frame)))
    clean = _continuous(2000, seed=1)
    assert check_split_disjoint(clean, _id_keys(clean, 2), NO_ML, None, None)["status"] == "pass"


@pytest.mark.parametrize("share", [0.05, 0.12, 0.30])
def test_new_id_copies_fail_when_the_holdout_is_given_by_position(share: float) -> None:
    """Review finding 1: a unique id column is left out of the content hash whatever form holdout_keys takes."""
    frame = _continuous(2000, seed=1, share=share)
    r = check_split_disjoint(frame, _rows_keys(_random_holdout(len(frame), 2)), NO_ML, None, None)
    assert r["status"] == "fail" and r["details"]["content"]["excluded_id_columns"] == ["id"]
    clean = _continuous(2000, seed=1)
    assert check_split_disjoint(clean, _rows_keys(_random_holdout(len(clean), 2)), NO_ML, None, None)["status"] == "pass"


def test_a_repeated_or_null_id_column_stays_in_the_hash() -> None:
    frame = _customers()
    frame.loc[3, "customer_id"] = None
    r = check_split_disjoint(frame, _rows_keys(_random_holdout(len(frame), 22)), NO_ML, None, None)
    assert r["status"] == "pass" and r["details"]["content"]["excluded_id_columns"] == []


def test_one_nan_cell_and_no_copies_pass() -> None:
    frame = _continuous(2000, seed=3)
    frame.loc[17, "x1"] = np.nan
    assert check_split_disjoint(frame, _id_keys(frame, 4), NO_ML, None, None)["status"] == "pass"


def test_an_int64_column_with_one_na_and_no_copies_passes() -> None:
    frame = _continuous(2000, seed=5)
    frame["count"] = pd.array(np.arange(2000), dtype="Int64")
    frame.loc[9, "count"] = pd.NA
    assert check_split_disjoint(frame, _id_keys(frame, 6), NO_ML, None, None)["status"] == "pass"


def _zero_inflated(seed: int, n: int = 2000) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    cols = {f"z{j}": np.where(rng.random(n) < 0.9, 0.0, np.round(rng.lognormal(size=n), 2)) for j in range(3)}
    return pd.DataFrame({**cols, "y": (rng.random(n) < 0.3).astype(int)})


def _likert(seed: int, n: int = 150) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    cols = {f"q{j}": rng.choice(5, size=n, p=(0.02, 0.03, 0.10, 0.35, 0.50)) + 1 for j in range(6)}
    return pd.DataFrame({**cols, "y": (rng.random(n) < 0.3).astype(int)})


@pytest.mark.parametrize("make", [_zero_inflated, _likert], ids=["zero_inflated", "likert"])
def test_clean_low_entropy_tables_warn_or_pass_and_never_fail_on_20_seeds(make) -> None:
    for seed in range(20):
        frame = make(seed)
        r = check_split_disjoint(frame, _rows_keys(_random_holdout(len(frame), 100 + seed)), NO_ML, None, None)
        assert r["status"] in ("warn", "pass"), (make.__name__, seed)


def test_the_narrow_table_residual_warns_on_planted_copies() -> None:
    """Revision 7: one 6-decimal normal column and 3 categoricals (30, 3, 2 levels): the copies give warn, not fail."""
    n, rng = 2000, np.random.default_rng(11)
    frame = pd.DataFrame({"x": np.round(rng.standard_normal(n), 6), "a": rng.integers(0, 30, n), "b": rng.integers(0, 3, n),
                          "c": rng.integers(0, 2, n), "y": (rng.random(n) < 0.3).astype(int)})
    frame = pd.concat([frame, frame.iloc[rng.choice(n, size=100, replace=False)]], ignore_index=True)
    r = check_split_disjoint(frame, _rows_keys(_random_holdout(len(frame), 12)), NO_ML, None, None)
    assert r["status"] == "warn" and r["details"]["content"]["log_support"] < r["details"]["content"]["fail_at"]


def test_three_binary_features_at_n_10000_warn() -> None:
    rng = np.random.default_rng(13)
    frame = pd.DataFrame({f"b{j}": rng.integers(0, 2, 10_000) for j in range(3)} | {"y": rng.integers(0, 2, 10_000)})
    r = check_split_disjoint(frame, _rows_keys(_random_holdout(10_000, 14)), NO_ML, None, None)
    assert r["status"] == "warn"
    assert r["details"]["content"]["shared_share"] > 0.99 and r["details"]["content"]["log_support"] <= math.log(16) + 1e-9


def _dates_and_decimals(seed: int, share: float) -> pd.DataFrame:
    """What pyarrow's `to_pandas` gives for a date32 and a decimal column (objects, `date_as_object=True`)."""
    rng = np.random.default_rng(seed)
    n = 2000
    frame = pd.DataFrame({
        "day": [dt.date(2024, 1, 1) + dt.timedelta(days=int(d)) for d in rng.integers(0, 365, n)],
        "amount": [Decimal(int(c)) / Decimal(100) for c in rng.integers(0, 10**7, n)],
        "x": rng.standard_normal(n), "y": (rng.random(n) < 0.3).astype(int)})
    k = round(share * n)
    if k:
        frame = pd.concat([frame, frame.iloc[rng.choice(n, size=k, replace=False)]], ignore_index=True)
    return frame


def test_date_and_decimal_objects_pass_clean_and_fail_with_copies() -> None:
    clean = _dates_and_decimals(15, 0.0)
    assert check_split_disjoint(clean, _rows_keys(_random_holdout(len(clean), 16)), NO_ML, None, None)["status"] == "pass"
    leaky = _dates_and_decimals(15, 0.05)
    assert check_split_disjoint(leaky, _rows_keys(_random_holdout(len(leaky), 16)), NO_ML, None, None)["status"] == "fail"


def test_a_parquet_round_trip_with_date32_and_decimal(tmp_path: Path) -> None:
    pa = pytest.importorskip("pyarrow")
    pq = pytest.importorskip("pyarrow.parquet")
    for share, want in ((0.0, "pass"), (0.05, "fail")):
        frame = _dates_and_decimals(15, share)
        table = pa.Table.from_pandas(frame, schema=pa.schema([("day", pa.date32()), ("amount", pa.decimal128(12, 2)),
                                                              ("x", pa.float64()), ("y", pa.int64())]), preserve_index=False)
        pq.write_table(table, tmp_path / "d.parquet")
        rows = pq.read_table(tmp_path / "d.parquet").to_pandas()
        assert check_split_disjoint(rows, _rows_keys(_random_holdout(len(rows), 16)), NO_ML, None, None)["status"] == want


# --- leak.split_disjoint: entity mode ---------------------------------------------------------------------------------------


def _customers(seed: int = 21, n_entities: int = 300, per: int = 5) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    n = n_entities * per
    ids = rng.permutation(np.repeat([f"c{i:05d}" for i in range(n_entities)], per))
    return pd.DataFrame({"customer_id": ids, "x1": rng.standard_normal(n), "x2": rng.standard_normal(n),
                         "x3": rng.standard_normal(n), "y": (rng.random(n) < 0.3).astype(int)})


GROUPS = {"time_index": {"present": False, "column": None}, "groups": {"present": True, "column": "customer_id"}}


def _group_disjoint(frame: pd.DataFrame, seed: int) -> pd.DataFrame:
    ids = np.sort(frame["customer_id"].unique())
    held = set(np.random.default_rng(seed).choice(ids, size=len(ids) // 5, replace=False))
    return _rows_keys(np.flatnonzero(frame["customer_id"].isin(held)))


def test_repeated_entities_detected_by_the_profile_fail_a_row_random_holdout_and_pass_a_group_disjoint_one() -> None:
    frame = _customers()
    r = check_split_disjoint(frame, _rows_keys(_random_holdout(len(frame), 22)), GROUPS, GROUP_CHOICE, None)
    assert r["status"] == "fail" and r["details"]["content"]["n_shared_contents"] == 0
    assert r["details"]["entity"]["key"] == "customer_id" and r["details"]["entity"]["n_shared_entities"] > 0
    ok = check_split_disjoint(frame, _group_disjoint(frame, 23), GROUPS, GROUP_CHOICE, None)
    assert ok["status"] == "pass" and ok["details"]["entity"]["n_shared_entities"] == 0


def test_args_key_wins_over_the_profile_and_a_null_cv_choice_runs_entity_mode() -> None:
    frame = _customers()
    keys = _rows_keys(_random_holdout(len(frame), 22))
    assert check_split_disjoint(frame, keys, NO_ML, None, "customer_id")["status"] == "fail"
    assert check_split_disjoint(frame, keys, NO_ML, None, None)["details"]["entity"] is None


@pytest.mark.parametrize("holdout", ["last_time_block", "last_time_block_per_entity"])
def test_a_time_block_holdout_skips_entity_mode(holdout: str) -> None:
    frame = _customers()
    choice = {"rule_id": "panel_time", "selected": {"holdout": holdout}}
    r = check_split_disjoint(frame, _rows_keys(_random_holdout(len(frame), 22)), GROUPS, choice, None)
    assert r["status"] == "pass" and r["details"]["entity"] == {"key": "customer_id", "skipped": "time_block_holdout"}


def test_an_entity_key_that_is_not_a_column_is_column_missing() -> None:
    frame = _customers()
    r = check_split_disjoint(frame, _group_disjoint(frame, 23), NO_ML, None, "account_id")
    assert (r["status"], r["message"], r["details"]["error"]) == ("error", "column_missing", "column_missing")


# --- the panel golden (both floor checks) ------------------------------------------------------------------------------------


def _panel() -> pd.DataFrame:
    rng = np.random.default_rng(31)
    months = [f"2024-{m:02d}-01" for m in range(1, 11)]
    frame = pd.DataFrame({"customer_id": np.repeat([f"c{i:04d}" for i in range(200)], 10), "month": months * 200})
    frame["spend"] = np.round(rng.lognormal(3, 1, len(frame)), 2)
    frame["visits"] = rng.poisson(4, len(frame))
    frame["y"] = (rng.random(len(frame)) < 0.3).astype(int)
    return frame


PANEL = {"time_index": {"present": True, "column": "month"}, "groups": {"present": True, "column": "customer_id"}}


def test_the_panel_golden_passes_both_floor_checks_and_a_row_random_holdout_fails_the_temporal_one() -> None:
    frame = _panel()
    last_two = _rows_keys(np.flatnonzero(frame["month"] >= "2024-09-01"))
    assert check_split_disjoint(frame, last_two, PANEL, PANEL_CHOICE, None)["status"] == "pass"
    assert check_no_temporal_leakage(frame, last_two, PANEL, None, None)["status"] == "pass"
    random = _rows_keys(_random_holdout(len(frame), 32))
    assert check_no_temporal_leakage(frame, random, PANEL, None, None)["status"] == "fail"


# --- holdout_keys and the cells ------------------------------------------------------------------------------------------------


def test_holdout_keys_must_be_one_column_of_known_keys_or_positions() -> None:
    frame = _continuous(200, seed=41)
    bad = [pd.DataFrame({"id": ["r000001"], "x": [1]}), pd.DataFrame({"id": ["nope"]}), pd.DataFrame({"acct": ["r000001"]}),
           _rows_keys([0, 200]), pd.DataFrame({"_row": [1.5]}), pd.DataFrame({"id": [None]}), "r000001"]
    for keys in bad:
        for fn in (lambda k: check_split_disjoint(frame, k, NO_ML, None, None),
                   lambda k: check_no_temporal_leakage(frame, k, NO_ML, "x0", None)):
            r = fn(keys)
            assert (r["status"], r["message"]) == ("error", "holdout_keys_invalid"), keys


SMALL_CHOICE = {"rule_id": "small",
                "selected": {"scheme": "repeated_stratified_or_plain_kfold", "holdout": "nested_outer_folds_only"}}


DEFAULT_CHOICE = {"rule_id": "default",
                  "selected": {"scheme": "stratified_kfold_if_classification_else_kfold",
                               "holdout": "random_or_stratified_20pct"}}


def _folds(first: str, values, fold) -> pd.DataFrame:
    return pd.DataFrame({first: values, "fold": np.asarray(fold, dtype="int64")})


def _row_folds(n: int, seed: int | None = None, k: int = 5) -> pd.DataFrame:
    fold = np.arange(n) % k
    return _folds("_row", np.arange(n), fold if seed is None else np.random.default_rng(seed).permutation(fold))


def test_the_small_row_outer_folds_golden_passes() -> None:
    """Review finding 3 (Revision 14 T3): the small row's outer folds are checked fold by fold; the reviewer's golden passes."""
    frame = _continuous(600, seed=3)
    r = check_split_disjoint(frame, _row_folds(600), NO_ML, SMALL_CHOICE, None)
    assert r["status"] == "pass" and r["details"]["holdout"] == "outer_folds" and r["details"]["n_folds"] == 5
    assert r["details"]["worst_fold"] == 0 and r["details"]["content"]["n_holdout"] == 120 and r["details"]["entity"] is None
    assert "outer folds" in r["message"] and "fold 0" in r["message"]


def test_planted_copies_across_random_folds_fail() -> None:
    leaky = _continuous(600, seed=3, share=0.1)
    r = check_split_disjoint(leaky, _row_folds(len(leaky), seed=4), NO_ML, SMALL_CHOICE, None)
    assert r["status"] == "fail" and r["details"]["content"]["n_shared_contents"] > 0
    assert r["details"]["content"]["excluded_id_columns"] == ["id"] and r["details"]["worst_fold"] in range(5)


def test_repeated_entities_fail_row_random_folds_and_pass_group_disjoint_folds() -> None:
    frame = _customers()
    r = check_split_disjoint(frame, _row_folds(len(frame), seed=22), GROUPS, SMALL_CHOICE, None)
    assert r["status"] == "fail" and r["details"]["entity"]["n_shared_entities"] > 0
    entity = {c: i % 5 for i, c in enumerate(np.sort(frame["customer_id"].unique()))}
    grouped = _folds("_row", np.arange(len(frame)), frame["customer_id"].map(entity))
    ok = check_split_disjoint(frame, grouped, GROUPS, SMALL_CHOICE, None)
    assert ok["status"] == "pass" and ok["details"]["n_folds"] == 5 and ok["details"]["entity"]["n_shared_entities"] == 0


def test_a_malformed_fold_table_is_holdout_keys_invalid() -> None:
    frame = _continuous(200, seed=41)
    ids, fold = frame["id"].to_numpy(), np.arange(200) % 5
    bad = {"key in two folds": _folds("id", np.append(ids, ids[0]), np.append(fold, 1)),
           "row in no fold": _folds("_row", np.arange(199), fold[:199]),
           "position twice in one fold": _folds("_row", np.append(np.arange(200), 5), np.append(fold, 0)),
           "null fold": pd.DataFrame({"_row": np.arange(200), "fold": pd.array([*fold[:199], None], dtype="Int64")}),
           "float fold": pd.DataFrame({"_row": np.arange(200), "fold": fold.astype(float)}),
           "three columns": _folds("_row", np.arange(200), fold).assign(extra=1),
           "second column not fold": pd.DataFrame({"_row": np.arange(200), "split": fold})}
    for why, keys in bad.items():
        for r in (check_split_disjoint(frame, keys, NO_ML, SMALL_CHOICE, None),
                  check_split_disjoint(frame, keys, NO_ML, None, None),
                  check_no_temporal_leakage(frame, keys, NO_ML, "x0", None)):
            assert (r["status"], r["message"]) == ("error", "holdout_keys_invalid"), why


def test_one_distinct_fold_is_split_side_empty() -> None:
    frame = _continuous(200, seed=41)
    one = _folds("_row", np.arange(200), np.zeros(200))
    assert check_split_disjoint(frame, one, NO_ML, SMALL_CHOICE, None)["message"] == "split_side_empty"
    assert check_no_temporal_leakage(frame, one, NO_ML, "x0", None)["message"] == "split_side_empty"


def test_the_choice_decides_the_form_when_there_is_one() -> None:
    frame = _continuous(600, seed=3)
    for keys in (_rows_keys([]), _rows_keys(_random_holdout(600, 4))):          # the small row registered no holdout
        r = check_split_disjoint(frame, keys, NO_ML, SMALL_CHOICE, None)
        assert (r["status"], r["message"]) == ("error", "holdout_keys_invalid")
    r = check_split_disjoint(frame, _row_folds(600), NO_ML, DEFAULT_CHOICE, None)  # any other holdout rejects the fold form
    assert (r["status"], r["message"]) == ("error", "holdout_keys_invalid")
    r = check_split_disjoint(frame, _row_folds(600), NO_ML, None, None)          # no choice: the shape decides
    assert r["status"] == "pass" and r["details"]["holdout"] == "outer_folds"
    keyed = check_split_disjoint(frame, _folds("id", frame["id"], np.arange(600) % 5), NO_ML, SMALL_CHOICE, None)
    assert keyed["status"] == "pass" and keyed["details"]["n_folds"] == 5


def test_contiguous_time_folds_fail_the_temporal_check_at_fold_0() -> None:
    days = pd.DataFrame({"d": pd.date_range("2024-01-01", periods=365, freq="D"), "y": 0})
    folds = _folds("_row", np.arange(365), np.arange(365) * 5 // 365)
    r = check_no_temporal_leakage(days, folds, None, "d", None)
    assert r["status"] == "fail" and r["details"]["worst_fold"] == 0 and r["details"]["n_folds"] == 5
    assert r["details"]["holdout"] == "outer_folds" and r["details"]["n_purged"] == 0 and "fold 0" in r["message"]
    assert check_no_temporal_leakage(days, folds, None, "d", None, _rows_keys([]))["status"] == "fail"
    r = check_no_temporal_leakage(days, folds, None, "d", None, _rows_keys([10]))
    assert (r["status"], r["message"]) == ("error", "purged_keys_invalid")


def test_an_empty_side_is_split_side_empty() -> None:
    frame = _continuous(200, seed=42)
    for keys in (pd.DataFrame({"id": pd.Series([], dtype=object)}), pd.DataFrame({"id": frame["id"]})):
        assert check_split_disjoint(frame, keys, NO_ML, None, None)["message"] == "split_side_empty"
        assert check_no_temporal_leakage(frame, keys, NO_ML, "x0", None)["message"] == "split_side_empty"


def test_cell_canonicalisation_in_its_frozen_order() -> None:
    cell = ntl._cell
    for null in (None, float("nan"), np.float64("nan"), pd.NaT, np.datetime64("NaT", "ns"), np.timedelta64("NaT", "ns"), pd.NA,
                 Decimal("NaN")):
        assert cell(null) is None, null
    assert cell(np.bool_(True)) is True and cell(False) is False
    assert cell(dt.datetime(2024, 3, 1, 12, 30)) == "2024-03-01T12:30:00Z"
    assert cell(pd.Timestamp("2024-03-01 12:30", tz="Europe/Berlin")) == "2024-03-01T11:30:00Z"
    assert cell(np.datetime64("2024-03-01T00:00:00.000000001")) == "2024-03-01T00:00:00.000000001Z"
    assert cell(dt.date(2024, 3, 1)) == "2024-03-01" and cell(dt.time(7, 5, 3, 120)) == "07:05:03.000120"
    assert cell(dt.timedelta(seconds=1)) == cell(pd.Timedelta("1s")) == cell(np.timedelta64(1, "s")) == 10**9
    assert cell(Decimal("1.500")) == "1.5" and cell(Decimal("100")) == "1E+2"
    assert cell(b"\x00\xff") == "b64:AP8=" and cell(float("inf")) == "Infinity" and cell(np.float32("-inf")) == "-Infinity"
    assert cell(np.int64(3)) == 3 and type(cell(np.float32(0.5))) is float and cell("é") == "é"
    assert ntl._jcs(1.0) == "1" and ntl._jcs(1e21) == "1e+21" and ntl._jcs(1e-7) == "1e-7" and ntl._jcs("a\nb") == '"a\\nb"'
    with pytest.raises(ntl.UnhashableCell):
        cell(object())


def test_an_unhashable_cell_names_its_column() -> None:
    frame = _continuous(50, seed=43)
    frame["blob"] = [object()] * 50
    r = check_split_disjoint(frame, _id_keys(frame, 44), NO_ML, None, None)
    assert (r["status"], r["message"]) == ("error", "unhashable_cell:blob")


def test_results_carry_no_row_or_key_value() -> None:
    frame = _customers()
    keys = _rows_keys(_random_holdout(len(frame), 22))
    copies = _continuous(2000, 1, 0.05)
    text = json.dumps([check_split_disjoint(frame, keys, GROUPS, GROUP_CHOICE, None),
                       check_split_disjoint(copies, _id_keys(copies, 2), NO_ML, None, None),
                       check_no_temporal_leakage(_panel(), _rows_keys(_random_holdout(2000, 32)), PANEL, None, "7D")])
    assert "c0" not in text and "r0" not in text and "2024-" not in text and "sample_overlap" not in text


# --- leak.temporal_split -----------------------------------------------------------------------------------------------------


def _daily(n: int = 1000, *, null_share: float = 0.0, seed: int = 51) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    days = pd.date_range("2023-01-01", periods=n, freq="D").strftime("%Y-%m-%d").astype(object)
    frame = pd.DataFrame({"id": [f"r{i:06d}" for i in range(n)], "event_date": days, "x": rng.standard_normal(n)})
    if null_share:
        frame.loc[rng.choice(n, size=round(null_share * n), replace=False), "event_date"] = None
    return frame


TIME = {"time_index": {"present": True, "column": "event_date"}, "groups": {"present": False, "column": None}}


def _last_block(frame: pd.DataFrame, share: float = 0.2) -> pd.DataFrame:
    return _rows_keys(np.arange(len(frame) - round(share * len(frame)), len(frame)))


def test_a_row_random_holdout_fails_and_a_last_block_passes() -> None:
    frame = _daily()
    r = check_no_temporal_leakage(frame, _rows_keys(_random_holdout(len(frame), 52)), TIME, None, None)
    assert r["status"] == "fail" and r["check_id"] == "leak.temporal_split" and r["details"]["time_column"] == "event_date"
    ok = check_no_temporal_leakage(frame, _last_block(frame), TIME, None, None)
    assert ok["status"] == "pass" and ok["details"]["kind"] == "datetime"


def test_the_signature_reads_rows_never_split_spec() -> None:
    import inspect

    for fn in (check_no_temporal_leakage, check_split_disjoint):
        assert not {"split_spec", "train_times", "test_times", "train_keys", "test_keys"} & set(inspect.signature(fn).parameters)


def test_null_times_give_warn_never_error() -> None:
    frame = _daily(5000, null_share=0.01)
    r = check_no_temporal_leakage(frame, _last_block(frame), TIME, None, None)
    assert r["status"] == "warn" and r["details"]["n_null_time"] == 50


def test_a_shared_boundary_fails_and_a_gap_equal_to_the_embargo_fails() -> None:
    frame = pd.DataFrame({"t": [1.0, 2.0, 3.0, 3.0, 4.0]})
    assert check_no_temporal_leakage(frame, _rows_keys([3, 4]), None, "t", None)["status"] == "fail"
    days = pd.DataFrame({"d": ["2024-01-01", "2024-01-02", "2024-01-09", "2024-01-10"]})
    assert check_no_temporal_leakage(days, _rows_keys([2, 3]), None, "d", "7D")["status"] == "fail"
    assert check_no_temporal_leakage(days, _rows_keys([2, 3]), None, "d", "6D")["status"] == "pass"
    assert check_no_temporal_leakage(days, _rows_keys([2, 3]), None, "d", "P6D")["status"] == "pass"
    assert check_no_temporal_leakage(frame, _rows_keys([4]), None, "t", 1)["status"] == "fail"
    assert check_no_temporal_leakage(frame, _rows_keys([4]), None, "t", 0.5)["status"] == "pass"


def test_a_purged_embargo_window_passes() -> None:
    """Review finding 2: rows the analyst purged (purged_keys) leave the rest; a shared boundary still fails."""
    days = pd.DataFrame({"d": pd.date_range("2024-01-01", periods=365, freq="D"), "y": 0})
    hold, purged = _rows_keys(np.arange(335, 365)), _rows_keys(np.arange(328, 335))
    assert check_no_temporal_leakage(days, hold, None, "d", "7D")["status"] == "fail"
    r = check_no_temporal_leakage(days, hold, None, "d", "7D", purged)
    assert r["status"] == "pass" and r["details"]["n_purged"] == 7
    assert check_no_temporal_leakage(days, hold, None, "d", "7D", _rows_keys(np.arange(329, 335)))["status"] == "fail"
    assert check_no_temporal_leakage(days, hold, None, "d", "7D", None)["details"]["n_purged"] == 0
    for bad in (pd.DataFrame({"x": [1]}), _rows_keys([400]), "rows"):
        r = check_no_temporal_leakage(days, hold, None, "d", "7D", bad)
        assert (r["status"], r["message"]) == ("error", "purged_keys_invalid"), bad
    r = check_no_temporal_leakage(days, hold, None, "d", "7D", _rows_keys(np.arange(0, 335)))
    assert r["message"] == "split_side_empty"


def test_a_purge_at_or_after_the_holdout_start_is_purged_keys_invalid() -> None:
    """Methodologist re-review finding 1: a purge is the window before the holdout (Lopez de Prado 2018 ch. 7), so it cannot
    remove the late rows that make a row-random holdout fail (golden G1); the T2 golden (G2) still passes."""
    days = pd.DataFrame({"d": pd.date_range("2024-01-01", periods=365, freq="D"), "y": 0})
    held = np.sort(np.random.default_rng(5).choice(np.arange(10, 365), size=73, replace=False))
    rest_late = np.setdiff1d(np.arange(held[0] - 7, 365), held)                     # G1: every rest row from 7 days before
    assert check_no_temporal_leakage(days, _rows_keys(held), None, "d", "7D", _rows_keys([]))["status"] == "fail"
    r = check_no_temporal_leakage(days, _rows_keys(held), None, "d", "7D", _rows_keys(rest_late))
    assert (r["status"], r["message"]) == ("error", "purged_keys_invalid")
    hold = _rows_keys(np.arange(335, 365))                                           # G2: the T2 golden
    for emb in ("7D", "P7D"):
        assert check_no_temporal_leakage(days, hold, None, "d", emb, _rows_keys(np.arange(328, 335)))["status"] == "pass"
    boundary = pd.DataFrame({"d": ["2024-01-01", "2024-01-02", "2024-01-03", "2024-01-03", "2024-01-04"]})
    r = check_no_temporal_leakage(boundary, _rows_keys([3, 4]), None, "d", None, _rows_keys([2]))   # the holdout's first day
    assert (r["status"], r["message"]) == ("error", "purged_keys_invalid")
    numeric = pd.DataFrame({"t": [1.0, 2.0, 3.0, 4.0, 5.0]})
    r = check_no_temporal_leakage(numeric, _rows_keys([1, 3]), None, "t", None, _rows_keys([4]))
    assert (r["status"], r["message"]) == ("error", "purged_keys_invalid")


def test_the_ruled_purged_keys_invalid_cases() -> None:
    """Revision 14 T2's list: a purged holdout row, a two-column table, a null key."""
    days = pd.DataFrame({"d": pd.date_range("2024-01-01", periods=365, freq="D"), "y": 0})
    hold = _rows_keys(np.arange(335, 365))
    for bad in (_rows_keys([330, 340]), pd.DataFrame({"_row": [330], "x": [1]}),
                pd.DataFrame({"_row": pd.array([330, None], dtype="Int64")})):
        r = check_no_temporal_leakage(days, hold, None, "d", "7D", bad)
        assert (r["status"], r["message"]) == ("error", "purged_keys_invalid"), bad


def test_a_purge_keyed_by_another_column_is_purged_keys_invalid() -> None:
    """Revision 14 amendment T2b: purged_keys is keyed by holdout_keys' key column (`_row` only with `_row`), a zero-row table
    too; a feature-keyed purge of the same rows (probe G3) is refused; holdout_keys' own errors come first."""
    days = pd.DataFrame({"id": [f"r{i:03d}" for i in range(365)], "d": pd.date_range("2024-01-01", periods=365, freq="D"),
                         "f": np.random.default_rng(7).standard_normal(365)})
    held, cut = np.arange(335, 365), np.arange(328, 335)
    by_row, by_id = _rows_keys(held), pd.DataFrame({"id": days["id"].to_numpy()[held]})
    row_purge, id_purge = _rows_keys(cut), pd.DataFrame({"id": days["id"].to_numpy()[cut]})
    f_purge = pd.DataFrame({"f": days["f"].to_numpy()[cut]})
    no_id, no_row = pd.DataFrame({"id": pd.Series([], dtype=object)}), _rows_keys([])
    for hold, purge in ((by_row, row_purge), (by_id, id_purge)):
        r = check_no_temporal_leakage(days, hold, None, "d", "7D", purge)
        assert r["status"] == "pass" and r["details"]["n_purged"] == 7
    for hold, purge in ((by_row, id_purge), (by_id, row_purge), (by_row, f_purge), (by_row, no_id), (by_id, no_row)):
        r = check_no_temporal_leakage(days, hold, None, "d", "7D", purge)
        assert (r["status"], r["message"]) == ("error", "purged_keys_invalid"), list(purge.columns)
    folds = _folds("_row", np.arange(365), np.arange(365) * 5 // 365)
    r = check_no_temporal_leakage(days, folds, None, "d", None, no_id)
    assert (r["status"], r["message"]) == ("error", "purged_keys_invalid")
    assert check_no_temporal_leakage(days, folds, None, "d", None, no_row)["status"] == "fail"
    r = check_no_temporal_leakage(days, pd.DataFrame({"zz": [1]}), None, "d", "7D", f_purge)
    assert (r["status"], r["message"]) == ("error", "holdout_keys_invalid")


def test_concatenated_repeats_are_holdout_keys_invalid_and_the_docstring_names_one_repeat() -> None:
    """Re-review finding 2: the fold form carries one repeat; writing all repeats puts a row in several folds."""
    frame = _continuous(600, seed=3)
    keys = _folds("_row", np.tile(np.arange(600), 5), np.repeat(np.arange(5), 600) * 5 + np.tile(np.arange(600) % 5, 5))
    r = check_split_disjoint(frame, keys, NO_ML, SMALL_CHOICE, None)
    assert (r["status"], r["message"]) == ("error", "holdout_keys_invalid")
    assert "the fold form checks one repeat of a repeated design" in " ".join(ntl.__doc__.split())
    skill = " ".join((Path(__file__).resolve().parents[1] / "SKILL.md").read_text(encoding="utf-8").split())
    assert "write the first repeat's assignment (fold 0..K-1)" in skill
    assert "belong to `holdout_keys` (the time block), not to `purged_keys`" in skill


def test_fold_labels_outside_0_to_k_minus_1_run_and_the_docstring_does_not_call_them_invalid() -> None:
    """Re-review round 3: the 0..K-1 convention is not enforced, so the docstring must not put it under holdout_keys_invalid."""
    frame = pd.DataFrame({"t": np.arange(100.0)})
    purge = pd.DataFrame({"_row": pd.Series([], dtype="int64")})
    for labels, worst in (([1, 2, 3, 4, 5], 1), ([0, 10, 20, 30, 40], 0)):
        keys = _folds("_row", np.arange(100), np.repeat(labels, 20))
        r = check_no_temporal_leakage(frame, keys, None, "t", None, purge)
        assert (r["status"], r["details"]["n_folds"], r["details"]["worst_fold"]) == ("fail", 5, worst), labels
    doc = " ".join(ntl.__doc__.split())
    assert "(folds 0..K-1). Anything else is ``holdout_keys_invalid``" not in doc
    assert ("is ``split_side_empty``. It carries one outer assignment: under a repeated design, the first repeat's"
            " (labelled 0..K-1 by convention; the check tests neither the labels nor which repeat it is).") in doc


def test_embargo_units_must_match_the_time_column() -> None:
    numeric = pd.DataFrame({"t": [1.0, 2.0, 3.0, 4.0]})
    days = pd.DataFrame({"d": ["2024-01-01", "2024-01-02", "2024-01-09", "2024-01-10"]})
    for frame, col, emb in ((numeric, "t", "7D"), (days, "d", 7), (days, "d", "1M"), (numeric, "t", True)):
        r = check_no_temporal_leakage(frame, _rows_keys([3]), None, col, emb)
        assert (r["status"], r["message"]) == ("error", "embargo_unit_mismatch"), (col, emb)


def test_a_duration_with_no_fixed_length_or_a_sign_is_embargo_unit_mismatch() -> None:
    """Revision 14 T5: pandas reads "P1M" as a minute and "1MS" as a millisecond; the allow-list decides before it parses."""
    days = pd.DataFrame({"d": ["2024-01-01", "2024-01-02", "2024-01-09", "2024-01-10"]})
    for emb in ("P1M", "P1MT1M", "1MS", "1m", "1M", "P1Y", "-7D"):
        r = check_no_temporal_leakage(days, _rows_keys([2, 3]), None, "d", emb)
        assert (r["status"], r["message"]) == ("error", "embargo_unit_mismatch"), emb
    for emb in ("7D", "P7D", "P1W", "PT12H", "P1DT2H"):
        assert check_no_temporal_leakage(days, _rows_keys([2, 3]), None, "d", emb)["status"] in ("pass", "fail"), emb
    year = pd.DataFrame({"d": pd.date_range("2024-01-01", periods=365, freq="D")})
    r = check_no_temporal_leakage(year, _rows_keys(np.arange(335, 365)), None, "d", "P7D", _rows_keys(np.arange(328, 335)))
    assert r["status"] == "pass" and r["details"]["embargo"] == "P7D"


def test_no_time_column_and_unparseable_time() -> None:
    frame = _daily(100)
    for profile in (None, {}, NO_ML, {"time_index": None}):
        assert check_no_temporal_leakage(frame, _last_block(frame), profile, None, None)["message"] == "no_time_column"
    assert check_no_temporal_leakage(frame, _last_block(frame), NO_ML, "nope", None)["message"] == "column_missing"
    for values in (["20240101", "20240102", "x", "y"], ["2024-W05"] * 4, [True, False, True, False],
                   ["2024-01-01", "2024-13-45", "2024-01-03", "2024-01-04"],
                   [dt.date(1, 1, 1), dt.date(2020, 1, 1), dt.date(2021, 1, 1), dt.date(2022, 1, 1)]):
        bad = pd.DataFrame({"t": values})
        assert check_no_temporal_leakage(bad, _rows_keys([3]), None, "t", None)["message"] == "unparseable_time", values


def test_datetime_kinds_detected_as_section_7_1_detects_them() -> None:
    utc = pd.DataFrame({"t": pd.date_range("2024-01-01", periods=10, freq="h", tz="Asia/Yerevan")})
    assert check_no_temporal_leakage(utc, _rows_keys([8, 9]), None, "t", "1h")["status"] == "fail"
    assert check_no_temporal_leakage(utc, _rows_keys([8, 9]), None, "t", "30min")["status"] == "pass"
    mixed = pd.DataFrame({"t": ["2024-01-01", "2024-01-02T10:00", "2024-01-03T00:00:00Z", "2024-01-04 00:00:00+04:00"]})
    assert check_no_temporal_leakage(mixed, _rows_keys([3]), None, "t", None)["status"] == "pass"


def test_date32_objects_from_parquet_pass_a_calendar_cut_and_fail_a_row_random_twin() -> None:
    """Revision 7: 365 daily `datetime.date` values (pyarrow's date32 default), 5 rows a day, held out from 2024-11-01."""
    days = [dt.date(2024, 1, 1) + dt.timedelta(days=d) for d in range(365) for _ in range(5)]
    frame = pd.DataFrame({"event_date": days, "x": np.random.default_rng(61).standard_normal(len(days))})
    profile = {"time_index": {"present": True, "column": "event_date"}}
    cut = _rows_keys(np.flatnonzero([d >= dt.date(2024, 11, 1) for d in days]))
    assert check_no_temporal_leakage(frame, cut, profile, None, None)["status"] == "pass"
    assert check_no_temporal_leakage(frame, _rows_keys(_random_holdout(len(frame), 62)), profile, None, None)["status"] == "fail"


def test_a_side_with_no_time_at_all_is_split_side_empty() -> None:
    frame = pd.DataFrame({"t": [1.0, 2.0, np.nan, np.nan]})
    assert check_no_temporal_leakage(frame, _rows_keys([2, 3]), None, "t", None)["message"] == "split_side_empty"


def test_keys_by_a_key_column() -> None:
    frame = _daily()
    keys = pd.DataFrame({"id": frame["id"].iloc[-200:].to_numpy()})
    assert check_no_temporal_leakage(frame, keys, TIME, None, None)["status"] == "pass"
    assert check_split_disjoint(frame, keys, TIME, None, None)["status"] == "pass"


# --- leak.feature_after_label (unchanged) -------------------------------------------------------------------------------------


def test_features_not_after_label():
    labels = pd.date_range("2025-03-01", periods=5, freq="D")
    assert check_features_not_after_label(labels - pd.Timedelta(days=1), labels)["status"] == "pass"
    feats = labels.to_series().copy()
    feats.iloc[2] = feats.iloc[2] + pd.Timedelta(hours=30)
    r = check_features_not_after_label(feats.values, labels)
    assert r["status"] == "fail" and r["details"]["n_violations"] == 1
    assert check_features_not_after_label(feats.values, labels, tolerance="2D")["status"] == "pass"
    assert check_features_not_after_label(feats.values, labels, tolerance=None)["status"] == "fail"
    assert check_features_not_after_label([1.0, 2.0], [1.0])["status"] == "error"
