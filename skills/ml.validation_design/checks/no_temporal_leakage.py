"""Split-leakage checks of the ``ml.validation_design`` pack (docs/contracts/M5b.md section 7, Revisions 3-8 and 14).

Pure functions (numpy and pandas only; no I/O, no ``ds_agents`` import, loadable standalone) that return the check-result
dict of COOKBOOKS section 6: ``{check_id, status, message, details, citation}``. The two floor checks read the staged rows
(``$dataset.dataset``) and the staged ``holdout_keys`` table, never ``split_spec``'s claims.

``holdout_keys`` (both floor checks) takes one of two forms. The one-holdout form is a table of exactly one column. Its name is
the row key: a column of ``rows``, whose values select the holdout rows, or ``_row``, whose values are 0-based row positions
(the dataset has no key column). Anything else, a null key, a key or position not in ``rows``, or a non-DataFrame is ``error``
``holdout_keys_invalid``; an empty holdout or an empty rest is ``error`` ``split_side_empty``. The fold form (Revision 14 T3;
the ``small`` row's ``nested_outer_folds_only``: outer folds, no separate holdout) is exactly two columns: the key (as above)
and ``fold``, of integer dtype with no null, where every row of ``rows`` is selected by exactly one fold (each ``_row``
position once; a key value in one fold only). Anything else is ``holdout_keys_invalid``; fewer than two distinct folds is
``split_side_empty``. It carries one outer assignment: under a repeated design, the first repeat's (labelled 0..K-1 by
convention; the check tests neither the labels nor which repeat it is). A fold-form check runs once per fold k, in ascending
order, with fold k as the holdout and every other row as the rest. Its status is the worst over the folds, the first fold
that cannot run gives the check's ``error``, and ``details`` gain
``holdout: "outer_folds"``, ``n_folds`` and ``worst_fold`` (the first fold with the worst status) beside that fold's
one-holdout details. The message names the fold form and the worst fold. A fold label is the analyst's integer.

``check_split_disjoint(rows, holdout_keys, profile, cv_choice, key)`` (``leak.split_disjoint``)
    The form: with a non-null ``cv_choice``, ``selected.holdout == nested_outer_folds_only`` requires the fold form (a
    one-column table, empty or not, is ``holdout_keys_invalid``) and any other holdout refuses it (``holdout_keys_invalid``);
    with ``cv_choice`` null, the table's shape decides.
    Content mode always runs. Each row's content is ``sha256(jcs([cells in column order]))``, the row-key column and every
    identifier column excluded (a column whose name fully matches section 7.1's ``^(?:id|.*_id|.*_key)$`` with no null and no
    repeat, whatever form the key takes; ``details.content.excluded_id_columns`` names them), the target included; a repeated
    id column stays in, so same-id copies hash equal. Cells are canonicalised by ``_cell`` in section 7's frozen order.
    ``log_support = sum_c H2(c)``, the collision entropy ``-ln sum_v p_c(v)^2`` of each hashed column (null is a value),
    computed once over all rows (as ``fail_at``) in the fold form too. A content that is in both the holdout and the rest is
    ``fail`` when ``log_support >= CONTENT_FAIL_FACTOR * ln(n_rows)``, else ``warn`` (natural repeats cannot be told from copies
    on a low-entropy table). At log_support = 2 ln n, a clean table with independent columns still shares a content with
    probability about 1 - exp(-n_h n_r / n^2): about 15 % for a 20 % holdout, and at most about 22 % (at a 50 % holdout). In
    the fold form every pair of rows in different folds is compared, so at log_support = 2 ln n a clean table shares a content
    across folds with probability about 1 - exp(-(1 - 1/K)/2): about 33 % at K = 5. The rate falls e-fold per unit of
    log_support above the bound. Entity mode runs when there is an entity key, ``key``, else ``profile.groups.column`` when
    ``profile.groups.present``, unless ``cv_choice.selected.holdout`` is ``last_time_block`` or
    ``last_time_block_per_entity``: an entity (non-null key value) on both sides is ``fail``. The status is the worse of the two
    modes. An entity key that is not a column is ``column_missing``; a cell outside the frozen list is ``unhashable_cell:<col>``.
``check_no_temporal_leakage(rows, holdout_keys, profile, time_column, embargo, purged_keys=None)`` (``leak.temporal_split``)
    It binds no ``cv_choice``, so the shape of ``holdout_keys`` decides its form. ``purged_keys`` (the one-column format, keyed
    by ``holdout_keys``' key column: its only column, or the fold form's first; ``_row`` only with ``_row``; the registry always
    binds it, and the analyst writes a zero-row table with that column when nothing is purged) are the rows the analyst purged
    before the holdout (Lopez de Prado 2018 ch. 7); they leave the rest, so rest := rows - holdout - purged, counted in
    ``details.n_purged``. A malformed table, a column other than ``holdout_keys``' key column (a zero-row table too), a key not
    in ``rows``, a purged holdout row, a non-empty ``purged_keys`` in the fold form (a per-fold purge has no format yet), or a
    purged row whose time is at or after the holdout's first time (a purge is the window before the holdout, so it cannot
    remove the late rows that make a leak fail) is ``error`` ``purged_keys_invalid``; ``None`` (direct calls only) is no purge
    (``n_purged`` 0).
    The time column is ``time_column``, else ``profile.time_index.column``, else ``error`` ``no_time_column``; not a column of
    ``rows``: ``column_missing``. It is a datetime column when its dtype is datetime64 (any timezone), when every non-null value
    is a ``datetime.date``/``datetime.datetime``, or when it is a string column whose every non-null value fully matches section
    7.1's ISO pattern (converted by ``pandas.to_datetime(utc=True)``; a naive value is UTC); a numeric (not bool) column is
    numeric; anything else, or a value the conversion rejects (an impossible date, one outside datetime64[ns]), is
    ``unparseable_time``. A null embargo is 0; a numeric column takes a number; a datetime column takes a
    ``datetime.timedelta``/``numpy.timedelta64``, or a string that fully matches, before ``pandas.Timedelta`` parses it, either
    an ISO 8601 duration with no year or month (``ISO_DURATION``; ``M`` after ``T`` is minutes) or an offset alias of fixed
    length (``FIXED_ALIAS``: W, D, h, min, s, ms, us, ns). Any other combination (a month, a year, ``P1M``, ``1MS``, ``1m``, a
    sign), or a ``ValueError`` from pandas, is ``embargo_unit_mismatch``. Null times are left out of max and min and counted in
    ``details.n_null_time``; a side with no non-null time is ``split_side_empty``. ``fail`` exactly when
    ``max(rest) + embargo >= min(holdout)`` (a shared boundary fails); otherwise ``warn`` when a time is null, else ``pass``. In
    the fold form every fold but the latest has later rows in its rest, so time-ordered data fails.
``check_features_not_after_label(feature_times, label_times, *, tolerance=None)`` (``leak.feature_after_label``)
    Unchanged: ``fail`` when a feature timestamp is later than its label timestamp plus ``tolerance`` (null means 0).

Messages and details of the two floor checks carry counts, shares, column names, fold labels and the embargo as given, never a
row value or a key value. An error's message is its code alone (``details.error`` repeats it), so it passes the data-policy
filter verbatim.

Residuals (section 7, Revision 14): positively dependent columns can make a clean table ``fail`` content mode; a table with
fewer than about two high-cardinality columns gives ``warn``, not ``fail``, on planted copies; a unique identifier whose name
does not match the id pattern stays in the content hash; a per-fold purge has no format; the fold form checks one repeat of a
repeated design (the analyst writes the first repeat's assignment); fold-level times stay a
``split_spec`` claim that no floor check reads; a numeric embargo is taken as given (no Wave 1 param is numeric).
"""
from __future__ import annotations

import base64
import datetime as _dt
import hashlib
import json
import math
import re
from collections import Counter
from decimal import Decimal
from typing import Any

import numpy as np
import pandas as pd

CHECK_TEMPORAL = "leak.temporal_split"
CHECK_DISJOINT = "leak.split_disjoint"
CHECK_FEATURE_TIME = "leak.feature_after_label"
CITATION = ("Bergmeir & Benitez 2012 Inf Sci 191:192; Hyndman & Athanasopoulos 2021 FPP3 section 5.10; "
            "Lopez de Prado 2018 Advances in Financial Machine Learning ch. 7; Kaufman, Rosset, Perlich & "
            "Stitelman 2012 ACM TKDD 6:15; Roberts et al. 2017 Ecography 40:913; Kapoor & Narayanan 2023 Patterns 4:100804")
CONTENT_FAIL_FACTOR = 2          # confirmed at M5-7 review (M5b Revision 14 T4)
ROW_POSITION = "_row"
FOLD = "fold"                                    # the fold form's second column (M5b Revision 14 T3)
TIME_BLOCK_HOLDOUTS = ("last_time_block", "last_time_block_per_entity")
NO_HOLDOUT = "nested_outer_folds_only"           # cv_scheme's small row: no separate holdout by design
ID_NAME = re.compile(r"^(?:id|.*_id|.*_key)$")   # section 7.1's group-detection name pattern
ISO_DURATION = re.compile(r"^P(?=\d|T\d)(?:\d+W)?(?:\d+D)?(?:T(?=\d)(?:\d+H)?(?:\d+M)?(?:\d+(?:\.\d+)?S)?)?$")  # Revision 14 T5
FIXED_ALIAS = re.compile(r"^\d*(?:W|D|h|min|s|ms|us|ns)$")                                              # Revision 14 T5
TIME_PATTERN = re.compile(       # M5b section 7.1's ISO pattern, as dsa_kernel.profile detects a time index
    r"^\d{4}-\d{2}-\d{2}([T ]\d{2}:\d{2}(:\d{2}(\.\d{1,9})?)?(Z|[+-]\d{2}:?\d{2})?)?$")
_MAX_SAFE_INT = 2**53 - 1
_RANK = {"pass": 0, "warn": 1, "fail": 2}


def _result(check_id: str, status: str, message: str, details: dict[str, Any]) -> dict[str, Any]:
    return {"check_id": check_id, "status": status, "message": message, "details": details, "citation": CITATION}


class CheckCodeError(Exception):
    """A check that cannot run: `code` is the fixed error code (never a value)."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class UnhashableCell(CheckCodeError):
    """A cell outside section 7's canonical list (the code names the column)."""


def _error(check_id: str, code: str) -> dict[str, Any]:
    return _result(check_id, "error", code, {"error": code})


# --- cells and jcs ---------------------------------------------------------------------------------------------------------


def _cell(v: Any) -> Any:
    """Section 7's cell canonicalisation, tested in its frozen order; raises `UnhashableCell("")` for any other value."""
    if v is None or v is pd.NA or v is pd.NaT:
        return None
    if isinstance(v, (float, np.floating)) and v != v:
        return None
    if isinstance(v, (np.datetime64, np.timedelta64)) and np.isnat(v):
        return None
    if isinstance(v, Decimal) and v.is_nan():
        return None
    if isinstance(v, (bool, np.bool_)):
        return bool(v)
    if isinstance(v, (_dt.datetime, np.datetime64)):          # a datetime is a date: tested first; pd.Timestamp is a datetime
        ts = pd.Timestamp(v)
        ts = ts.tz_localize("UTC") if ts.tzinfo is None else ts.tz_convert("UTC")
        return ts.tz_localize(None).isoformat() + "Z"
    if isinstance(v, _dt.date):
        return v.isoformat()
    if isinstance(v, _dt.time):
        return v.isoformat()
    if isinstance(v, (_dt.timedelta, np.timedelta64)):        # pd.Timedelta is a timedelta
        return int(pd.Timedelta(v).value)
    if isinstance(v, Decimal):
        return str(v.normalize())
    if isinstance(v, (bytes, bytearray)):
        return "b64:" + base64.b64encode(bytes(v)).decode("ascii")
    if isinstance(v, (float, np.floating)) and math.isinf(v):
        return "Infinity" if v > 0 else "-Infinity"
    if isinstance(v, np.generic):
        v = v.item()
    if isinstance(v, (str, int, float)):                      # bool and null were handled above
        return v
    raise UnhashableCell("")


def _number(x: float) -> str:
    """ECMAScript Number.prototype.toString (RFC 8785 section 3.2.2.3) for a finite float (copied from plan/canonical.py)."""
    if x == 0:
        return "0"
    sign = "-" if x < 0 else ""
    _, digits, exponent = Decimal(repr(abs(x))).as_tuple()
    digits = list(digits)
    while digits[-1] == 0:
        digits.pop()
        exponent += 1
    s = "".join(map(str, digits))
    k, n = len(s), len(s) + exponent
    if k <= n <= 21:
        return sign + s + "0" * (n - k)
    if 0 < n <= 21:
        return sign + s[:n] + "." + s[n:]
    if -6 < n <= 0:
        return sign + "0." + "0" * -n + s
    e = n - 1
    mantissa = s if k == 1 else s[0] + "." + s[1:]
    return f"{sign}{mantissa}e{'+' if e >= 0 else '-'}{abs(e)}"


def _jcs(c: Any) -> str:
    """RFC 8785 text of one canonical cell (null, bool, str, int, finite float); `UnhashableCell` outside I-JSON."""
    if c is None:
        return "null"
    if c is True or c is False:
        return "true" if c else "false"
    if isinstance(c, str):
        try:
            c.encode("utf-8")
        except UnicodeEncodeError:
            raise UnhashableCell("") from None
        return json.dumps(c, ensure_ascii=False)          # RFC 8785's escapes: \" \\ \b \t \n \f \r, other controls \u00xx
    if isinstance(c, int):
        if abs(c) > _MAX_SAFE_INT:
            raise UnhashableCell("")
        return str(c)
    return _number(c)


def _column_texts(rows: pd.DataFrame, i: int) -> list[str]:
    # ponytail: one Python call per cell; vectorise by dtype if a 1M-row table nears CHECK_WALL_S
    try:
        return [_jcs(_cell(v)) for v in rows.iloc[:, i].tolist()]
    except UnhashableCell:
        raise UnhashableCell(f"unhashable_cell:{rows.columns[i]}") from None


# --- the split ---------------------------------------------------------------------------------------------------------------


def _keys_mask(rows: pd.DataFrame, keys: Any, invalid: str) -> tuple[np.ndarray, str | None]:
    """(is_selected per row, the row-key column or None for `_row`) of a one-column key table; raises `CheckCodeError`."""
    if not isinstance(keys, pd.DataFrame) or keys.shape[1] != 1:
        raise CheckCodeError(invalid)
    name = str(keys.columns[0])
    values = keys.iloc[:, 0]
    n = len(rows)
    if name == ROW_POSITION:
        if len(values) and (not pd.api.types.is_integer_dtype(values.dtype) or values.isna().any()):
            raise CheckCodeError(invalid)
        pos = values.to_numpy()
        if len(pos) and (pos.min() < 0 or pos.max() >= n):
            raise CheckCodeError(invalid)
        mask = np.zeros(n, dtype=bool)
        mask[pos.astype(np.int64)] = True
        key = None
    else:
        if name not in rows.columns:
            raise CheckCodeError(invalid)
        index = list(rows.columns).index(name)
        try:
            wanted = {_jcs(_cell(v)) for v in values.tolist()}
        except UnhashableCell:
            raise CheckCodeError(invalid) from None
        texts = _column_texts(rows, index)
        if "null" in wanted or not wanted <= set(texts):
            raise CheckCodeError(invalid)
        mask = np.fromiter((t in wanted for t in texts), dtype=bool, count=n)
        key = name
    return mask, key


def _holdout_mask(rows: pd.DataFrame, holdout_keys: Any) -> tuple[np.ndarray, str | None]:
    """`_keys_mask` of holdout_keys; an empty holdout or an empty rest raises `CheckCodeError("split_side_empty")`."""
    mask, key = _keys_mask(rows, holdout_keys, "holdout_keys_invalid")
    if not mask.any() or mask.all():
        raise CheckCodeError("split_side_empty")
    return mask, key


def _holdouts(rows: pd.DataFrame, holdout_keys: Any,
              folds: bool | None) -> tuple[list[tuple[int | None, np.ndarray]], str | None]:
    """([(fold label or None, holdout mask)] in ascending fold order, the row key); `folds`: the fold form is required (True),
    refused (False) or decided by the table's shape (None). Raises `CheckCodeError`."""
    if not isinstance(holdout_keys, pd.DataFrame):
        raise CheckCodeError("holdout_keys_invalid")
    if not (holdout_keys.shape[1] != 1 if folds is None else folds):
        mask, key = _holdout_mask(rows, holdout_keys)
        return [(None, mask)], key
    if holdout_keys.shape[1] != 2 or str(holdout_keys.columns[1]) != FOLD:
        raise CheckCodeError("holdout_keys_invalid")
    first, fold = holdout_keys.iloc[:, [0]], holdout_keys.iloc[:, 1]
    if not pd.api.types.is_integer_dtype(fold.dtype) or fold.isna().any() \
            or (str(first.columns[0]) == ROW_POSITION and first.iloc[:, 0].duplicated().any()):
        raise CheckCodeError("holdout_keys_invalid")
    labels = fold.to_numpy()
    splits, key, counts = [], None, np.zeros(len(rows), dtype=np.int64)
    for k in sorted({int(v) for v in labels}):
        mask, key = _keys_mask(rows, first[labels == k], "holdout_keys_invalid")
        counts += mask
        splits.append((k, mask))
    if (counts != 1).any():                       # every row is selected by exactly one fold
        raise CheckCodeError("holdout_keys_invalid")
    if len(splits) < 2:
        raise CheckCodeError("split_side_empty")
    return splits, key


def _worst(runs: list[tuple]) -> tuple:
    """The first run, in fold order, with the worst status (each run is (label, status, ...))."""
    rank = max(_RANK[r[1]] for r in runs)
    return next(r for r in runs if _RANK[r[1]] == rank)


def _fold_form(label: int | None, n_folds: int, message: str, details: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    if label is None:
        return message, details
    return (f"fold form, {n_folds} outer folds, worst fold {label}: {message}",
            {"holdout": "outer_folds", "n_folds": n_folds, "worst_fold": label, **details})


def _get(node: Any, *path: str) -> Any:
    for part in path:
        node = node.get(part) if isinstance(node, dict) else None
    return node


# --- leak.split_disjoint -----------------------------------------------------------------------------------------------------


def _content_basis(rows: pd.DataFrame, key: str | None) -> tuple[list[str], dict[str, Any]]:
    """(each row's content hash, the fold-independent details: log_support, fail_at, the factor, the excluded id columns)."""
    n = len(rows)
    ids = sorted(str(c) for c in rows.columns if ID_NAME.fullmatch(str(c)) and rows[c].notna().all() and rows[c].is_unique)
    excluded = set(ids) | ({key} if key else set())
    columns = [i for i, c in enumerate(rows.columns) if str(c) not in excluded]
    texts = [_column_texts(rows, i) for i in columns]
    log_support = 0.0
    for col in texts:
        counts = np.fromiter(Counter(col).values(), dtype=float)
        log_support += -math.log(float(np.sum((counts / n) ** 2)))
    hashes = [hashlib.sha256(("[" + ",".join(cells) + "]").encode("utf-8")).hexdigest() for cells in zip(*texts, strict=True)] \
        if texts else ["[]"] * n
    return hashes, {"log_support": log_support, "fail_at": CONTENT_FAIL_FACTOR * math.log(n),
                    "content_fail_factor": CONTENT_FAIL_FACTOR, "excluded_id_columns": ids}


def _content(hashes: list[str], basis: dict[str, Any], mask: np.ndarray) -> dict[str, Any]:
    n = len(hashes)
    hold = [h for h, m in zip(hashes, mask, strict=True) if m]
    rest = {h for h, m in zip(hashes, mask, strict=True) if not m}
    shared = set(hold) & rest
    status = "pass" if not shared else "fail" if basis["log_support"] >= basis["fail_at"] else "warn"
    return {"status": status, "n_rows": n, "n_holdout": len(hold), "n_rest": n - len(hold), "n_shared_contents": len(shared),
            "shared_share": sum(h in shared for h in hold) / len(hold), **basis}


def _entity(rows: pd.DataFrame, mask: np.ndarray, column: str) -> dict[str, Any]:
    if column not in rows.columns:
        raise CheckCodeError("column_missing")
    texts = _column_texts(rows, list(rows.columns).index(column))
    hold = {t for t, m in zip(texts, mask, strict=True) if m and t != "null"}
    rest = {t for t, m in zip(texts, mask, strict=True) if not m and t != "null"}
    shared = hold & rest
    return {"status": "fail" if shared else "pass", "key": column, "n_holdout_entities": len(hold),
            "n_rest_entities": len(rest), "n_shared_entities": len(shared),
            "shared_share": len(shared) / len(hold) if hold else 0.0}


def check_split_disjoint(rows: pd.DataFrame, holdout_keys: pd.DataFrame, profile: Any = None, cv_choice: Any = None,
                         key: str | None = None) -> dict[str, Any]:
    """`leak.split_disjoint` over the staged rows (module docstring): content mode, and entity mode when there is a key;
    in the fold form, once per fold."""
    holdout = _get(cv_choice, "selected", "holdout")
    try:
        splits, row_key = _holdouts(rows, holdout_keys, None if cv_choice is None else holdout == NO_HOLDOUT)
        hashes, basis = _content_basis(rows, row_key)
        entity_key = key if key is not None else (
            _get(profile, "groups", "column") if _get(profile, "groups", "present") is True else None)
        runs = []
        for label, mask in splits:
            content = _content(hashes, basis, mask)
            if entity_key is None:
                entity = None
            elif holdout in TIME_BLOCK_HOLDOUTS:
                entity = {"key": entity_key, "skipped": "time_block_holdout"}
            else:
                entity = _entity(rows, mask, entity_key)
            modes = [content] + ([entity] if entity is not None and "status" in entity else [])
            runs.append((label, max((m["status"] for m in modes), key=_RANK.__getitem__), content, entity))
    except CheckCodeError as error:
        return _error(CHECK_DISJOINT, error.code)
    label, status, content, entity = _worst(runs)
    parts = []
    if content["status"] == "pass":
        parts.append("content mode: no row content is in both the holdout and the rest")
    else:
        parts.append(f"content mode: {content['n_shared_contents']} row contents are in both the holdout and the rest "
                     f"({content['shared_share']:.1%} of holdout rows; log_support {content['log_support']:.1f} "
                     f"{'>=' if content['status'] == 'fail' else '<'} {content['fail_at']:.1f})")
    if entity is None:
        parts.append("entity mode: no entity key")
    elif "skipped" in entity:
        parts.append(f"entity mode ({entity['key']}): skipped, the holdout is a time block")
    else:
        parts.append(f"entity mode ({entity['key']}): {entity['n_shared_entities']} entities are on both sides")
    message, details = _fold_form(label, len(runs), "; ".join(parts), {
        "content": {k: v for k, v in content.items() if k != "status"},
        "entity": entity and {k: v for k, v in entity.items() if k != "status"}})
    return _result(CHECK_DISJOINT, status, message, details)


# --- leak.temporal_split -----------------------------------------------------------------------------------------------------


def _time_values(s: pd.Series) -> tuple[pd.Series, str]:
    """(times, "datetime" | "numeric"), section 7.1's three branches; raises `CheckCodeError("unparseable_time")`."""
    if pd.api.types.is_bool_dtype(s.dtype):
        raise CheckCodeError("unparseable_time")
    if pd.api.types.is_numeric_dtype(s.dtype) and not pd.api.types.is_datetime64_any_dtype(s.dtype):
        return s, "numeric"
    try:                              # an ISO-shaped impossible date, or one outside datetime64[ns], is unparseable
        if pd.api.types.is_datetime64_any_dtype(s.dtype):
            return pd.to_datetime(s, utc=True).dt.as_unit("ns"), "datetime"
        if pd.api.types.is_object_dtype(s.dtype) or pd.api.types.is_string_dtype(s.dtype):
            values = s.dropna().tolist()
            if all(isinstance(v, _dt.date) for v in values):
                return pd.to_datetime(s, utc=True).dt.as_unit("ns"), "datetime"
            if all(isinstance(v, str) and TIME_PATTERN.fullmatch(v) for v in values):
                return pd.to_datetime(s, utc=True, format="ISO8601").dt.as_unit("ns"), "datetime"
    except (ValueError, OverflowError):
        raise CheckCodeError("unparseable_time") from None
    raise CheckCodeError("unparseable_time")


def _embargo(embargo: Any, kind: str) -> Any:
    if embargo is None:
        return pd.Timedelta(0) if kind == "datetime" else 0
    if kind == "datetime" and isinstance(embargo, str) \
            and not (ISO_DURATION.fullmatch(embargo) or FIXED_ALIAS.fullmatch(embargo)):
        raise CheckCodeError("embargo_unit_mismatch")      # decided before pandas, which reads "P1M" as a minute
    if kind == "datetime" and isinstance(embargo, (str, _dt.timedelta, np.timedelta64)):
        try:
            return pd.Timedelta(embargo)
        except ValueError:
            raise CheckCodeError("embargo_unit_mismatch") from None
    if kind == "numeric" and isinstance(embargo, (int, float, np.integer, np.floating)) and not isinstance(embargo, bool):
        return embargo
    raise CheckCodeError("embargo_unit_mismatch")


def check_no_temporal_leakage(rows: pd.DataFrame, holdout_keys: pd.DataFrame, profile: Any = None, time_column: str | None = None,
                              embargo: Any = None, purged_keys: pd.DataFrame | None = None) -> dict[str, Any]:
    """`leak.temporal_split` over the staged rows (module docstring): fail when max(rest) + embargo >= min(holdout);
    in the fold form, once per fold."""
    try:
        column = time_column if time_column is not None else _get(profile, "time_index", "column")
        if column is None:
            raise CheckCodeError("no_time_column")
        if column not in rows.columns:
            raise CheckCodeError("column_missing")
        splits, key = _holdouts(rows, holdout_keys, None)
        purged = np.zeros(len(rows), dtype=bool)
        if purged_keys is not None:
            purged, purged_key = _keys_mask(rows, purged_keys, "purged_keys_invalid")
            if purged_key != key:                       # T2b: keyed by holdout_keys' column (`_row` only with `_row`)
                raise CheckCodeError("purged_keys_invalid")
        if purged.any() and (splits[0][0] is not None or (purged & splits[0][1]).any()):
            raise CheckCodeError("purged_keys_invalid")     # a purged holdout row; or any purge in the fold form (no format yet)
        times, kind = _time_values(rows[column])
        emb = _embargo(embargo, kind)
        null = times.isna().to_numpy()
        if purged.any():   # a purge is the window before the holdout (Lopez de Prado 2018 ch. 7), never at or after its start
            start = times[splits[0][1] & ~null].min()
            if (times[purged & ~null] >= start).any():
                raise CheckCodeError("purged_keys_invalid")
        n_null = int(null.sum())
        runs = []
        for label, mask in splits:
            rest_mask = ~mask & ~purged
            hold, rest = times[mask & ~null], times[rest_mask & ~null]
            if hold.empty or rest.empty:
                raise CheckCodeError("split_side_empty")
            late = int((rest + emb >= hold.min()).sum())
            runs.append((label, "fail" if late else "warn" if n_null else "pass", mask, rest_mask, len(rest), late))
    except CheckCodeError as error:
        return _error(CHECK_TEMPORAL, error.code)
    label, status, mask, rest_mask, n_rest_times, late = _worst(runs)
    details = {"time_column": column, "kind": kind, "embargo": None if embargo is None else str(embargo),
               "n_holdout": int(mask.sum()), "n_rest": int(rest_mask.sum()), "n_purged": int(purged.sum()), "n_null_time": n_null,
               "n_rest_within_embargo_of_holdout_start": late}
    if status == "fail":
        message = (f"temporal leakage: {late} rest rows ({late / n_rest_times:.1%}) are at or after the holdout's start, "
                   f"less the embargo, on {column}")
    elif status == "warn":
        message = (f"the rest ends before the holdout on {column}, but {n_null} rows have no time and their order cannot be "
                   "checked")
    else:
        message = f"the rest ends before the holdout starts on {column}, embargo included"
    message, details = _fold_form(label, len(runs), message, details)
    return _result(CHECK_TEMPORAL, status, message, details)


# --- leak.feature_after_label (unchanged) ------------------------------------------------------------------------------------


def _times(values: Any) -> tuple[np.ndarray, bool]:
    """Timestamps as float64 (nanoseconds for datetimes); the flag says whether they were datetimes."""
    arr = np.asarray(values)
    if arr.dtype.kind == "M":
        dt = arr.astype("datetime64[ns]")
    elif arr.dtype.kind in ("O", "U", "S"):
        dt = pd.to_datetime(pd.Index(arr.ravel())).values.astype("datetime64[ns]")
    else:
        return arr.astype(float).ravel(), False
    out = dt.astype("int64").astype(float)
    out[np.isnat(dt)] = np.nan
    return out.ravel(), True


def _span(value: Any, is_datetime: bool) -> float | None:
    if value is None:
        return None
    if is_datetime:
        return float(pd.Timedelta(value).value)
    return float(value)


def _show_span(v: float, is_datetime: bool) -> str:
    return str(pd.Timedelta(int(v))) if is_datetime else f"{v:g}"


def check_features_not_after_label(feature_times: Any, label_times: Any, *, tolerance: Any = None) -> dict[str, Any]:
    """``fail`` when a feature timestamp is later than its label timestamp (plus ``tolerance``)."""
    ft, dt_f = _times(feature_times)
    lt, dt_l = _times(label_times)
    if ft.size == 0 or ft.size != lt.size:
        return _result(CHECK_FEATURE_TIME, "error", "feature and label timestamps must be non-empty and aligned",
                       {"n_features": int(ft.size), "n_labels": int(lt.size)})
    if dt_f != dt_l:
        return _result(CHECK_FEATURE_TIME, "error", "feature and label timestamps are of different kinds", {})
    if np.isnan(ft).any() or np.isnan(lt).any():
        return _result(CHECK_FEATURE_TIME, "error", "missing timestamps", {})
    tol = _span(tolerance, dt_f) or 0.0
    lead = ft - lt
    violations = lead > tol
    n_viol = int(violations.sum())
    details = {"n": int(ft.size), "n_violations": n_viol, "share_violations": n_viol / ft.size,
               "max_lead": _show_span(float(lead.max()), dt_f) if lead.max() > 0 else "0",
               "tolerance": _show_span(tol, dt_f)}
    if n_viol:
        return _result(CHECK_FEATURE_TIME, "fail",
                       f"look-ahead leakage: {n_viol} feature values ({n_viol / ft.size:.1%}) were observed after "
                       f"their label, by up to {details['max_lead']}", details)
    return _result(CHECK_FEATURE_TIME, "pass", "no feature value is observed after its label", details)


__all__ = ["CHECK_DISJOINT", "CHECK_FEATURE_TIME", "CHECK_TEMPORAL", "CONTENT_FAIL_FACTOR", "check_features_not_after_label",
           "check_no_temporal_leakage", "check_split_disjoint"]
