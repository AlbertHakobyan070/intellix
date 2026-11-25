"""Pack tests of the holdout fingerprint (docs/contracts/M5b.md Revision 17 section 17.4.1, ML-b WP b5).

The goldens (`fixtures/fingerprint_golden.json`) are language-neutral: the key tables as `[column, values]` pairs, the basis, its
names-and-counts form and the hex, which was written by plain `hashlib` + `json`, not by `fingerprint.py`.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))

import fingerprint as fp  # noqa: E402

GOLDEN = json.loads((Path(__file__).resolve().parent / "fixtures" / "fingerprint_golden.json").read_text(encoding="utf-8"))
CASES = {c["name"]: c for c in GOLDEN["cases"]}
HEX = "0123456789abcdef"


def _table(pairs: list) -> pd.DataFrame:
    return pd.DataFrame({name: values for name, values in pairs})


def _keys(case: dict) -> tuple[pd.DataFrame, pd.DataFrame]:
    return _table(case["holdout_keys"]), _table(case["purged_keys"])


def _spec(case: dict, **change) -> dict:
    return {"repeats": case["repeats"], "holdout_fingerprint": case["fingerprint"],
            "holdout_fingerprint_basis": case["holdout_fingerprint_basis"], **change}


# --- the basis and the bytes ---------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", sorted(CASES))
def test_the_golden_basis_summary_and_hex(name: str) -> None:
    case = CASES[name]
    held, purged = _keys(case)
    basis = fp.basis(held, purged, repeats=case["repeats"])
    assert basis == case["basis"]
    assert fp.summary(basis) == case["holdout_fingerprint_basis"]
    assert fp.fingerprint(basis) == case["fingerprint"]
    assert len(case["fingerprint"]) == 64 and set(case["fingerprint"]) <= set(HEX)


def test_the_goldens_cover_the_three_forms() -> None:
    assert {c["basis"]["form"] for c in GOLDEN["cases"]} == {"holdout", "outer_folds"}
    assert {(c["basis"]["key"] == "_row", c["basis"]["key_type"]) for c in GOLDEN["cases"]} == {
        (True, "int"), (False, "str"), (False, "int")}
    assert len(_table(CASES["row_holdout"]["holdout_keys"])) == 5


def test_row_order_and_int_width_do_not_change_the_hex() -> None:
    case = CASES["row_holdout"]
    held, purged = _keys(case)
    shuffled = held.iloc[::-1].reset_index(drop=True).astype("int32")
    assert fp.fingerprint(fp.basis(shuffled, purged.astype("Int64"))) == case["fingerprint"]


def test_relabelled_folds_give_the_same_hex_and_a_moved_row_another() -> None:
    case = CASES["outer_folds"]
    held, purged = _keys(case)
    want = case["fingerprint"]
    relabelled = held.assign(fold=held["fold"].map({7: 0, 4: 1, 9: 2}))
    assert fp.fingerprint(fp.basis(relabelled, purged, repeats=3)) == want
    reordered = held.sample(frac=1, random_state=3).reset_index(drop=True)
    assert fp.fingerprint(fp.basis(reordered, purged, repeats=3)) == want
    moved = held.assign(fold=[7, 4, 4, 4, 9, 9])                       # row id 3 moves to id 1's fold: another partition
    assert fp.fingerprint(fp.basis(moved, purged, repeats=3)) != want
    assert fp.fingerprint(fp.basis(held, purged, repeats=2)) != want
    assert fp.basis(held, purged, repeats=3, fold_form="cv_folds")["form"] == "cv_folds"


def test_a_changed_purge_changes_the_hex() -> None:
    case = CASES["row_holdout"]
    held, purged = _keys(case)
    base = fp.fingerprint(fp.basis(held, purged))
    assert fp.fingerprint(fp.basis(held, _table([["_row", [1, 3]]]))) != base
    assert fp.fingerprint(fp.basis(held, _table([["_row", []]]))) != base
    assert fp.fingerprint(fp.basis(held, _table([["_row", [1, 1]]]))) == base         # sorted and de-duplicated


def test_the_bytes_are_the_one_line_recipe() -> None:
    basis = CASES["keyed_holdout"]["basis"]
    assert fp.canonical(basis) == json.dumps(basis, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    assert "é1".encode() in fp.canonical(basis) and b"\\t" in fp.canonical(basis)


# --- key dtypes -----------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("values", [
    [0.5, 1.5], [1.0, 2.0], [True, False], [1, None], ["a", None], ["a", 1],
    list(pd.to_datetime(["2026-01-01", "2026-01-02"])),
])
def test_a_float_bool_datetime_mixed_or_null_key_is_invalid(values: list) -> None:
    held = pd.DataFrame({"k": values})
    purged = pd.DataFrame({"k": pd.Series([], dtype=object)})
    with pytest.raises(fp.FingerprintError, match="^holdout_keys_invalid$"):
        fp.basis(held, purged)
    with pytest.raises(fp.FingerprintError, match="^purged_keys_invalid$"):
        fp.basis(pd.DataFrame({"k": ["z"]}) if isinstance(values[0], str) else pd.DataFrame({"k": [99]}),
                 pd.DataFrame({"k": values}))


def test_a_nullable_int_key_with_a_missing_value_is_invalid() -> None:
    nullable = pd.DataFrame({"k": pd.Series([1, None], dtype="Int64")})           # stays Int64: only the null guard refuses it
    with pytest.raises(fp.FingerprintError, match="^holdout_keys_invalid$"):
        fp.basis(nullable, pd.DataFrame({"k": pd.Series([], dtype="Int64")}))
    with pytest.raises(fp.FingerprintError, match="^purged_keys_invalid$"):
        fp.basis(pd.DataFrame({"k": [7]}), nullable)


@pytest.mark.parametrize("held", [
    pd.DataFrame({"k": ["a", "a"]}),                                         # a duplicate key
    pd.DataFrame({"k": pd.Series([], dtype="int64")}),                        # an empty holdout
    pd.DataFrame({"a": [1], "b": [2]}),                                       # two columns, the second not `fold`
    pd.DataFrame({"a": [1], "fold": [0], "c": [1]}),
    pd.DataFrame({"k": [1, 2], "fold": [0.0, 1.0]}),                          # a float fold
    pd.DataFrame({"k": [1, 1], "fold": [0, 1]}),                              # a key in two folds
    pd.DataFrame({"_row": pd.Series([0, 1], dtype="Int64"), "fold": pd.Series([0, None], dtype="Int64")}),
    "not a table",
])
def test_malformed_holdout_keys_are_invalid(held) -> None:
    with pytest.raises(fp.FingerprintError, match="^holdout_keys_invalid$"):
        fp.basis(held, pd.DataFrame({"k": pd.Series([], dtype=object)}))


def test_a_purge_under_another_column_in_the_holdout_or_in_the_fold_form_is_invalid() -> None:
    held = pd.DataFrame({"k": [1, 2]})
    for purged in (pd.DataFrame({"j": pd.Series([], dtype=object)}), pd.DataFrame({"k": [2]}), pd.DataFrame({"k": ["3"]}),
                   pd.DataFrame({"k": [3], "x": [1]}), None):
        with pytest.raises(fp.FingerprintError, match="^purged_keys_invalid$"):
            fp.basis(held, purged)
    folds = pd.DataFrame({"k": [1, 2], "fold": [0, 1]})
    with pytest.raises(fp.FingerprintError, match="^purged_keys_invalid$"):
        fp.basis(folds, pd.DataFrame({"k": [3]}))
    assert fp.basis(folds, pd.DataFrame({"k": pd.Series([], dtype=object)}), repeats=1)["purged"] == []


def test_a_fold_form_needs_integer_repeats() -> None:
    held, purged = _keys(CASES["outer_folds"])
    for repeats in (None, 0, 1.0, True):
        with pytest.raises(fp.FingerprintError, match="^spec_invalid$"):
            fp.basis(held, purged, repeats=repeats)


# --- model.holdout_fingerprint_match: the split entry ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", sorted(CASES))
def test_split_passes_when_basis_and_hex_match(name: str) -> None:
    case = CASES[name]
    got = fp.check_fingerprint_match(*_keys(case), _spec(case))
    assert (got["check_id"], got["status"]) == ("model.holdout_fingerprint_match", "pass"), got["message"]
    assert got["details"]["mode"] == "split" and got["details"]["basis"] == case["holdout_fingerprint_basis"]
    assert set(got) == {"check_id", "status", "message", "details", "citation"}


def test_split_fails_on_a_wrong_hex_a_wrong_basis_or_an_old_prefixed_hex() -> None:
    case = CASES["row_holdout"]
    keys = _keys(case)
    wrong = fp.check_fingerprint_match(*keys, _spec(case, holdout_fingerprint="0" * 64))
    assert wrong["status"] == "fail" and wrong["details"]["fingerprint_matches"] is False
    prefixed = fp.check_fingerprint_match(*keys, _spec(case, holdout_fingerprint="sha256:" + case["fingerprint"]))
    assert prefixed["status"] == "fail"
    counts = {**case["holdout_fingerprint_basis"], "n_purged": 0}
    off = fp.check_fingerprint_match(*keys, _spec(case, holdout_fingerprint_basis=counts))
    assert off["status"] == "fail" and off["details"]["basis_matches"] is False and "n_purged" in off["message"]
    missing = fp.check_fingerprint_match(*keys, {"repeats": 1})
    assert missing["status"] == "fail"
    folds = CASES["outer_folds"]
    for spec in ("not a spec", _spec(folds, repeats=None)):
        got = fp.check_fingerprint_match(*_keys(folds), spec)
        assert (got["status"], got["message"]) == ("error", "spec_invalid")


def test_split_fails_when_the_purge_changed_after_the_spec_was_written() -> None:
    case = CASES["row_holdout"]
    held, _ = _keys(case)
    got = fp.check_fingerprint_match(held, _table([["_row", [3]]]), _spec(case))
    assert got["status"] == "fail" and got["details"]["fingerprint_matches"] is False


def test_errors_carry_the_code_alone() -> None:
    case = CASES["row_holdout"]
    got = fp.check_fingerprint_match(pd.DataFrame({"_row": [0.5]}), _keys(case)[1], _spec(case))
    assert (got["status"], got["message"], got["details"]) == ("error", "holdout_keys_invalid", {"error": "holdout_keys_invalid"})
    got = fp.check_fingerprint_match(_keys(case)[0], pd.DataFrame({"_row": [None]}), _spec(case))
    assert got["message"] == "purged_keys_invalid"


def test_no_key_value_reaches_a_message_or_details() -> None:
    held = pd.DataFrame({"customer_id": ["ZQX-SENTINEL-41", "alice@example.com"]})
    purged = pd.DataFrame({"customer_id": ["bob@example.com"]})
    for spec in ({"repeats": 1}, {"repeats": 1, "holdout_fingerprint": "0" * 64}):
        got = fp.check_fingerprint_match(held, purged, spec)
        text = json.dumps(got)
        assert not any(s in text for s in ("ZQX", "alice", "bob")), text


# --- model.holdout_fingerprint_match: the evaluate entry ------------------------------------------------------------------------


def _evaluate(case: dict, scored, train, expected: str | None = None) -> dict:
    return fp.check_fingerprint_match(*_keys(case), _spec(case), expected=expected or case["fingerprint"], scored_keys=scored,
                                      train_keys=train)


def test_evaluate_passes_on_the_holdout_scored_and_training_rows_that_miss_holdout_and_purge() -> None:
    case = CASES["row_holdout"]
    got = _evaluate(case, _table([["_row", [10, 7, 5, 2, 0]]]), _table([["_row", [3, 4, 6, 8, 9]]]))
    assert got["status"] == "pass" and got["details"]["mode"] == "evaluate", got["message"]
    keyed = CASES["keyed_holdout"]
    got = _evaluate(keyed, _table(keyed["holdout_keys"]), _table([["customer_id", ["c3", "c4"]]]))
    assert got["status"] == "pass", got["message"]


def test_evaluate_fails_on_another_fingerprint() -> None:
    case = CASES["row_holdout"]
    got = _evaluate(case, _table([["_row", [0, 2, 5, 7, 10]]]), _table([["_row", [3]]]), expected="f" * 64)
    assert got["status"] == "fail" and got["details"]["fingerprint_matches"] is False


@pytest.mark.parametrize("scored,train,count", [
    ([0, 2, 5, 7], [3], "n_scored_missing"),                     # a holdout row not scored
    ([0, 2, 5, 7, 10, 4], [3], "n_scored_extra"),                # a row outside the holdout scored
    ([0, 2, 5, 7, 10], [3, 7], "n_train_in_holdout_or_purged"),  # a holdout row fitted on
    ([0, 2, 5, 7, 10], [1, 3], "n_train_in_holdout_or_purged"),  # a purged row fitted on
])
def test_evaluate_fails_when_scored_or_training_rows_cross_the_split(scored, train, count) -> None:
    case = CASES["row_holdout"]
    got = _evaluate(case, _table([["_row", scored]]), _table([["_row", train]]))
    assert got["status"] == "fail" and got["details"][count] > 0, got["message"]
    assert got["details"]["fingerprint_matches"] is True


def test_evaluate_in_the_fold_form_scores_every_row_once_and_fits_on_none() -> None:
    case = CASES["outer_folds"]
    ids = case["holdout_keys"][0][1]
    every = _table([["id", ids]])
    empty = _table([["id", []]])
    assert _evaluate(case, every, empty)["status"] == "pass"
    twice = _table([["id", [*ids, 5]]])
    assert _evaluate(case, twice, empty)["status"] == "fail"
    short = _table([["id", ids[:-1]]])
    assert _evaluate(case, short, empty)["status"] == "fail"
    assert _evaluate(case, every, _table([["id", [3]]]))["status"] == "fail"


@pytest.mark.parametrize("scored,train", [
    (pd.DataFrame({"other": [0]}), pd.DataFrame({"_row": [3]})),                   # another column
    (pd.DataFrame({"_row": [0.0]}), pd.DataFrame({"_row": [3]})),                  # a float key
    (pd.DataFrame({"_row": [0]}), pd.DataFrame({"_row": [3], "x": [1]})),          # two columns
    (pd.DataFrame({"_row": [0]}), None),                                           # train_keys missing on evaluate
    (None, pd.DataFrame({"_row": [3]})),
])
def test_evaluate_keys_in_another_format_are_keys_invalid(scored, train) -> None:
    case = CASES["row_holdout"]
    got = fp.check_fingerprint_match(*_keys(case), _spec(case), expected=case["fingerprint"], scored_keys=scored,
                                     train_keys=train)
    assert (got["status"], got["message"]) == ("error", "keys_invalid")


def test_scored_or_train_keys_without_expected_are_keys_invalid_not_a_split_pass() -> None:
    case = CASES["row_holdout"]
    got = fp.check_fingerprint_match(*_keys(case), _spec(case), scored_keys=_table([["_row", [0]]]),
                                     train_keys=_table([["_row", [3]]]))
    assert (got["status"], got["message"]) == ("error", "keys_invalid")


@pytest.mark.parametrize("name", sorted(CASES))
def test_split_with_null_scored_and_train_keys_passes_and_fails_on_the_fingerprint_alone(name: str) -> None:
    # Revision 18 F8: the split step neither takes nor writes scored_keys or train_keys, so the entry marks both optional and
    # the kernel passes them as null keyword arguments
    reg = yaml.safe_load((Path(__file__).resolve().parent / "checks.yaml").read_text(encoding="utf-8"))
    assert reg["model.holdout_fingerprint_match"]["optional_binds"] == ["scored_keys", "train_keys"]
    case = CASES[name]
    nulls = {"expected": None, "scored_keys": None, "train_keys": None}
    assert fp.check_fingerprint_match(*_keys(case), _spec(case), **nulls)["status"] == "pass"
    wrong = fp.check_fingerprint_match(*_keys(case), _spec(case, holdout_fingerprint="0" * 64), **nulls)
    assert (wrong["status"], wrong["details"]["fingerprint_matches"], wrong["details"]["basis_matches"]) == ("fail", False, True)


def test_the_module_imports_no_ds_agents_and_no_sklearn() -> None:
    text = (Path(__file__).resolve().parent / "fingerprint.py").read_text(encoding="utf-8")
    assert "ds_agents" not in text.split('"""', 2)[2] and "sklearn" not in text and "pyarrow" not in text
    assert np.__name__ == "numpy"
