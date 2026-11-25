"""The holdout fingerprint of the ``ml.validation_design`` pack (docs/contracts/M5b.md Revision 17 section 17.4.1; L-33).

Pure functions (numpy and pandas only; no I/O, no ``ds_agents`` import, loadable standalone). The one place the bytes behind
``split_spec.holdout_fingerprint`` and ``$prereg.holdout_fingerprint`` are defined.

``basis(holdout_keys, purged_keys, *, repeats=None, fold_form="outer_folds")`` -> the basis object
    The form follows the table's shape, as in ``no_temporal_leakage.py``. One column: the one-holdout form
    ``{"v": 1, "form": "holdout", "key", "key_type", "holdout": [...], "purged": [...]}``. Two columns, the second named
    ``fold``: the fold form ``{"v": 1, "form": <fold_form>, "key", "key_type", "folds": [[key, label], ...], "purged": [],
    "repeat": 0, "repeats": <repeats>}`` (``fold_form`` is ``cv_folds`` for ``fold_assignment_digest``). Anything else is
    ``holdout_keys_invalid``.
    Keys are strings. An integer-dtype column (``_row`` included) renders each key base 10 (``key_type: "int"``); a column whose
    every value is a ``str`` renders as itself (``"str"``). Any other dtype (float, bool, datetime, mixed) or a null is
    ``holdout_keys_invalid`` (``purged_keys_invalid`` for the purge). Keys sort numerically (int) or by code point (str).
    The holdout must be non-empty with no duplicate key; the fold form needs an integer ``fold`` with no null and each key once.
    Fold labels are renumbered 0, 1, ... by first appearance in key order, so a relabelling keeps the fingerprint.
    ``purged_keys`` is a one-column table under the holdout's key column (any dtype when it has zero rows); its keys are
    sorted and de-duplicated. Another column, another key type, a key also in the holdout, a non-table, or (fold form) any row
    is ``purged_keys_invalid``. In the fold form ``repeats`` (``split_spec.repeats``) must be an int >= 1, else ``spec_invalid``.
``canonical(basis)`` -> bytes: ``json.dumps(basis, sort_keys=True, separators=(",", ":"), ensure_ascii=False)`` in UTF-8. The
    basis holds only strings, small integers and null with ASCII object keys, so this is its RFC 8785 (JCS) serialisation.
``fingerprint(basis)`` -> lowercase hex sha256 of ``canonical(basis)``.
``summary(basis)`` -> ``split_spec.holdout_fingerprint_basis``: ``{v, form, key, key_type, n_holdout, n_purged, n_folds, repeat,
    repeats}``, names and counts only. ``n_holdout`` counts the holdout keys (the fold table's rows in the fold form);
    ``n_folds``, ``repeat`` and ``repeats`` are null in the one-holdout form.
``check_fingerprint_match(holdout_keys, purged_keys, split_spec, expected=None, scored_keys=None, train_keys=None)``
    (``model.holdout_fingerprint_match``) returns COOKBOOKS section 6's ``{check_id, status, message, details, citation}``.
    - split (``expected`` null, no ``scored_keys``/``train_keys``): ``pass`` when ``summary(basis)`` equals
      ``split_spec.holdout_fingerprint_basis`` and ``fingerprint(basis)`` equals ``split_spec.holdout_fingerprint``; else
      ``fail``.
    - evaluate (``expected`` set; ``scored_keys`` and ``train_keys`` required): ``fail`` when the fingerprint differs from
      ``expected``; or when ``scored_keys``' key set differs from the holdout (one-holdout form), or does not list every row of
      the fold table exactly once (fold form); or when ``train_keys`` meets holdout or purge (one-holdout form), or has any row
      (fold form). ``scored_keys``/``train_keys`` take ``holdout_keys``' one-column format and key column; anything else, or
      one of them bound without ``expected`` or missing with it, is ``keys_invalid``.
    ``split_spec`` that is not an object is ``spec_invalid``. An error's message is its code alone (``details.error`` repeats
    it). Messages and details carry names, counts and booleans, never a key value or a hash.

Residual (17.4.1): ``train_keys`` is the analyst's statement of the rows it fitted on; the check cannot open the model.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any

import pandas as pd

CHECK_ID = "model.holdout_fingerprint_match"
CITATION = "Kapoor & Narayanan 2023 Patterns 4:100804; Cawley & Talbot 2010 JMLR 11:2079; RFC 8785 (JCS)"
FOLD = "fold"
SUMMARY_FIELDS = ("v", "form", "key", "key_type", "n_holdout", "n_purged", "n_folds", "repeat", "repeats")


class FingerprintError(Exception):
    """A key table or split_spec the fingerprint cannot be taken over: `code` is the fixed error code (never a value)."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _keys(column: pd.Series, code: str) -> tuple[list[str], str | None]:
    """(the keys rendered as strings in sort order, with repeats; "int" | "str" | None for a zero-row column)."""
    if column.empty:
        return [], None
    if column.isna().any():
        raise FingerprintError(code)
    if pd.api.types.is_integer_dtype(column.dtype) and not pd.api.types.is_bool_dtype(column.dtype):
        return [str(v) for v in sorted(int(v) for v in column.tolist())], "int"
    values = column.tolist()
    if not all(isinstance(v, str) for v in values):
        raise FingerprintError(code)
    try:
        for v in values:
            v.encode("utf-8")
    except UnicodeEncodeError:
        raise FingerprintError(code) from None
    return sorted(values), "str"


def _one_column(table: Any, key: str, key_type: str | None, code: str) -> list[str]:
    """The sorted keys (with repeats) of a one-column table under `key` whose type is `key_type` (when it has rows)."""
    if not isinstance(table, pd.DataFrame) or table.shape[1] != 1 or str(table.columns[0]) != key:
        raise FingerprintError(code)
    keys, kind = _keys(table.iloc[:, 0], code)
    if kind is not None and kind != key_type:
        raise FingerprintError(code)
    return keys


def basis(holdout_keys: pd.DataFrame, purged_keys: pd.DataFrame, *, repeats: Any = None,
          fold_form: str = "outer_folds") -> dict[str, Any]:
    """The basis object of section 17.4.1 (module docstring); raises `FingerprintError`."""
    if not isinstance(holdout_keys, pd.DataFrame) or holdout_keys.shape[1] not in (1, 2) \
            or (holdout_keys.shape[1] == 2 and str(holdout_keys.columns[1]) != FOLD):
        raise FingerprintError("holdout_keys_invalid")
    key = str(holdout_keys.columns[0])
    keys, key_type = _keys(holdout_keys.iloc[:, 0], "holdout_keys_invalid")
    folded = holdout_keys.shape[1] == 2
    fold = holdout_keys.iloc[:, -1]
    if key_type is None or len(set(keys)) != len(keys) or (folded and (
            not pd.api.types.is_integer_dtype(fold.dtype) or pd.api.types.is_bool_dtype(fold.dtype) or fold.isna().any())):
        raise FingerprintError("holdout_keys_invalid")
    purged = sorted(set(_one_column(purged_keys, key, key_type, "purged_keys_invalid")),
                    key=int if key_type == "int" else None)
    if not folded:
        if set(purged) & set(keys):
            raise FingerprintError("purged_keys_invalid")
        return {"v": 1, "form": "holdout", "key": key, "key_type": key_type, "holdout": keys, "purged": purged}
    if purged:
        raise FingerprintError("purged_keys_invalid")
    if not isinstance(repeats, int) or isinstance(repeats, bool) or repeats < 1:
        raise FingerprintError("spec_invalid")
    rendered = [str(int(v)) if key_type == "int" else v for v in holdout_keys.iloc[:, 0].tolist()]
    by_key = dict(zip(rendered, (int(v) for v in fold.tolist()), strict=True))
    labels: dict[int, int] = {}
    folds = [[k, labels.setdefault(by_key[k], len(labels))] for k in keys]
    return {"v": 1, "form": fold_form, "key": key, "key_type": key_type, "folds": folds, "purged": [], "repeat": 0,
            "repeats": repeats}


def canonical(value: dict[str, Any]) -> bytes:
    """The basis's RFC 8785 bytes (module docstring: the one-line recipe)."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def fingerprint(value: dict[str, Any]) -> str:
    """Lowercase hex sha256 of `canonical(value)`."""
    return hashlib.sha256(canonical(value)).hexdigest()


def summary(value: dict[str, Any]) -> dict[str, Any]:
    """`split_spec.holdout_fingerprint_basis`: names and counts only."""
    folded = value["form"] != "holdout"
    return {"v": value["v"], "form": value["form"], "key": value["key"], "key_type": value["key_type"],
            "n_holdout": len(value["folds"] if folded else value["holdout"]), "n_purged": len(value["purged"]),
            "n_folds": len({label for _, label in value["folds"]}) if folded else None,
            "repeat": value["repeat"] if folded else None, "repeats": value["repeats"] if folded else None}


def _result(status: str, message: str, details: dict[str, Any]) -> dict[str, Any]:
    return {"check_id": CHECK_ID, "status": status, "message": message, "details": details, "citation": CITATION}


def _evaluate(b: dict[str, Any], scored_keys: Any, train_keys: Any) -> dict[str, Any]:
    """The evaluate counts: scored rows against the holdout (or every fold row once), training rows against holdout and purge."""
    scored = _one_column(scored_keys, b["key"], b["key_type"], "keys_invalid")
    train = _one_column(train_keys, b["key"], b["key_type"], "keys_invalid")
    if b["form"] == "holdout":
        held, scored_set = set(b["holdout"]), set(scored)
        return {"n_scored_missing": len(held - scored_set), "n_scored_extra": len(scored_set - held), "n_scored_repeated": 0,
                "n_train_in_holdout_or_purged": len(set(train) & (held | set(b["purged"]))), "n_train": len(train)}
    every, scored_set = {k for k, _ in b["folds"]}, set(scored)
    return {"n_scored_missing": len(every - scored_set), "n_scored_extra": len(scored_set - every),
            "n_scored_repeated": len(scored) - len(scored_set), "n_train_in_holdout_or_purged": len(train), "n_train": len(train)}


def check_fingerprint_match(holdout_keys: pd.DataFrame, purged_keys: pd.DataFrame, split_spec: Any, expected: Any = None,
                            scored_keys: Any = None, train_keys: Any = None) -> dict[str, Any]:
    """`model.holdout_fingerprint_match` (module docstring): the split entry without `expected`, the evaluate entry with it."""
    try:
        evaluate = expected is not None
        if evaluate != (scored_keys is not None) or evaluate != (train_keys is not None):
            raise FingerprintError("keys_invalid")
        if not isinstance(split_spec, dict):
            raise FingerprintError("spec_invalid")
        b = basis(holdout_keys, purged_keys, repeats=split_spec.get("repeats"))
        counts = _evaluate(b, scored_keys, train_keys) if evaluate else {}
    except FingerprintError as error:
        return _result("error", error.code, {"error": error.code})
    got, shown = fingerprint(b), summary(b)
    if not evaluate:
        claimed = split_spec.get("holdout_fingerprint_basis")
        differ = sorted(f for f in SUMMARY_FIELDS if not isinstance(claimed, dict) or claimed.get(f, object()) != shown[f])
        same = got == split_spec.get("holdout_fingerprint")
        details = {"mode": "split", "basis": shown, "basis_matches": not differ, "fingerprint_matches": same,
                   "basis_fields_differing": differ}
        if differ or not same:
            parts = ([f"split_spec.holdout_fingerprint_basis differs on {', '.join(differ)}"] if differ else []) + (
                [] if same else ["split_spec.holdout_fingerprint is not the fingerprint of holdout_keys and purged_keys"])
            return _result("fail", "; ".join(parts), details)
        return _result("pass", f"the holdout fingerprint ({shown['form']} form, {shown['n_holdout']} keys under {shown['key']}, "
                               f"{shown['n_purged']} purged) matches split_spec", details)
    same = got == expected
    details = {"mode": "evaluate", "basis": shown, "fingerprint_matches": same, **counts}
    parts = [] if same else ["the holdout and purge are not the pre-registered ones (the fingerprint differs)"]
    if counts["n_scored_missing"] or counts["n_scored_extra"] or counts["n_scored_repeated"]:
        parts.append(f"scored_keys: {counts['n_scored_missing']} missing, {counts['n_scored_extra']} outside, "
                     f"{counts['n_scored_repeated']} repeated")
    if counts["n_train_in_holdout_or_purged"]:
        parts.append(f"train_keys: {counts['n_train_in_holdout_or_purged']} rows in "
                     f"{'the holdout or the purge' if b['form'] == 'holdout' else 'a fold-form fit (must be zero rows)'}")
    if parts:
        return _result("fail", "; ".join(parts), details)
    return _result("pass", "the scored rows are the pre-registered holdout and the training rows miss holdout and purge", details)


__all__ = ["CHECK_ID", "FingerprintError", "basis", "canonical", "check_fingerprint_match", "fingerprint", "summary"]
