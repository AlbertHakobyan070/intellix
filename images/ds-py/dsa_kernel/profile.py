"""`dsa_kernel.profile`: the outcome-blind DataProfile of one staged input, written inside the kernel (docs/contracts/M4b.md
section 7).

Contract:
- ``profile(path, *, out, sample_rows, args)`` reads the CSV or Parquet file at ``path`` (Parquet by its ``PAR1`` magic, else
  CSV), writes the profile as canonical JSON (sorted keys, no spaces) to ``out`` and returns None (the fixed cell ends with this
  call, so a returned dict would be echoed into the notebook). Equal bytes in, equal bytes out.
- ``args`` is the ``ProfileArgs`` JSON (its field names) plus ``image_digest``, the step's pinned image: the kernel cannot know
  its own digest, so the tool passes it here and checks it again against sandboxd's ``ExecuteResponse.image_digest`` (M4b
  Revision 13). ``input`` is ``args["dataset"]``, ``sha256`` the hash
  of the file's bytes and ``profiler`` is ``PROFILER`` below. The tool compares all four with what it sent.
- ``dtype`` is a ``DtypeFamily`` from the pandas dtype and, for object columns, the type of the first non-null value (the host
  venv has no pyarrow; a pyarrow-typed Parquet column arrives as the same pandas dtypes). ``pii`` is ``pii.scan``'s entity types
  per column, sorted, read from the first ``sample_rows`` non-null strings; never a value.
- A phone number stored as a number (M7 section 32.15's audit, UX-9): the string scan never reads a numeric column, so an
  ``int`` or ``float`` column (not a wide value column) whose name holds ``phone``, ``mobile``, ``msisdn`` or ``whatsapp``, or
  the whole word ``tel``, ``cell`` or ``fax`` (``PHONE_NAME``, on the lower-cased name), and at least ``PHONE_SHARE`` (90%)
  of whose non-null values are whole numbers of 7 to 15 digits (E.164's longest; ``PHONE_DIGITS``), gets ``PHONE_NUMBER`` in
  ``pii`` and ``numeric`` null (its quantiles would be phone numbers). A share, not every value, so a sentinel (0, -1, 999)
  in an export does not unflag it. A ``string`` column gets the same rule, a value phone-shaped when it is 7 to 15 digits
  once spaces, ``+``, ``-`` and parentheses are dropped, so one text sentinel (``unknown``, ``-``) that makes a phone column
  text does not unflag it either (the string scan may not read bare national digits as a phone). Both are needed: a name
  alone (``phone_calls`` counts, ``phone_model``) or a shape alone (epoch seconds, IDs) flags nothing. Limit: a phone column
  with no phone-like name is still only found by the preview's emitted-cell scan; one with more than 10% short, fractional
  or non-digit values is not flagged. Version 1.2.0 is the first with this rule.
- A date is not personal data by itself (the owner's session of 2026-11-26, F5): presidio reads an ISO date, and spaCy a
  bare year-like number (an amount of 1000), as ``DATE_TIME``. So a column's ``DATE_TIME`` hits are dropped, in the profile
  and in the preview's emitted scan alike, when every non-null value of the column scanned is a string that fully matches
  ``TIME_PATTERN`` or ``PLAIN_NUMBER``, unless its lower-cased name matches ``BIRTH_NAME`` (``birth``, ``born``, ``bday``
  or the whole word ``dob`` or ``yob``): a birth-date or birth-year column is still flagged by its name, and a date inside
  free text, or beside one other text value in the column, is still flagged. Every other entity type is kept. The rule
  holds under every data policy (the profile's ``pii`` is policy-free): ``redacted`` names such a column unaliased.
  Limit: a birth date or year in plain form under an unrelated name (``d1``) is no longer flagged. Version 1.3.0 is the
  first with this rule.
- ``numeric`` and ``n_unique`` are null, and ``role`` is the fixed "numeric", for the wide layout's value columns (each would be a
  per-arm statistic, M4b-D18); ``numeric`` is also null for a column with an infinite or
  overflowing statistic. ``std`` is null below two values.
- The ``none`` layout (M5b section 7.1; ``design.check_layout``) gives ``outcome`` and ``arms`` null and adds six keys,
  computed by ``ml_fields``: ``n_features``, ``target`` (only when ``args["target"]`` names a column:
  ``{column, type, class_min_share}``, a
  pooled statistic; no non-null value raises ``outcome_constant``), ``time_index`` and ``groups`` (``{present, column}``: the
  param's column, else the first detected one), ``categoricals`` (``high_cardinality``) and ``text`` (``count``). Wide and long
  profiles carry none of the six, so their bytes, and ``PROFILER``, are unchanged. Time detection never uses
  ``pandas.to_datetime`` or ``date.fromisoformat`` and never reads a numeric column.
- ``ValueError("profile_too_wide: <n> columns")`` above ``PROFILE_MAX_COLUMNS``; ``ValueError("profile_unreadable: <type>")``
  for a file pandas cannot parse; ``design``'s refusals pass through unchanged.
- ``preview_out`` (M7 section 32.8; M4b Revision 30 item 3), when given, is where the ``TablePreviewDoc`` of the same frame is
  written, canonical JSON as the profile is, after the profile: ``sha256``, ``columns`` (the profile's names), ``n_rows``,
  ``head`` (the first ``min(PREVIEW_HEAD, n_rows)`` rows) and ``tail`` (the last ``min(PREVIEW_TAIL, n_rows - len(head))``), each
  row ``{"n": <1-based row>, "cells": [...]}``. A cell is None when ``pandas.isna``, ``"true"``/``"false"`` for a bool,
  ``str(int(v))`` for an integer, ``repr(float(v))`` for a float, the string for a string, else ``str(v)``; then cut to
  ``PREVIEW_CELL_MAX`` characters. ``masked`` is, in column order, every column the profile flags and every column where
  ``pii.scan`` of the emitted cells only, read before the cut so an entity across it is still found (an all-``object``
  frame of those strings, so no numeric column is skipped,
  ``sample_rows`` = the number of emitted rows) has a hit that the date rule above keeps; every cell of a masked column, a
  missing one included, is ``"***"``.
  Without ``preview_out`` nothing else is written and the profile's bytes are unchanged.
"""
from __future__ import annotations

import datetime as _dt
import decimal
import hashlib
import json
import re
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from dsa_kernel import design, pii

__version__ = "1.3.0"
PROFILER = f"dsa_kernel.profile {__version__}"
PROFILE_MAX_COLUMNS = 2000
PREVIEW_HEAD = PREVIEW_TAIL = 10    # the owner's answer (M7 section 32.1); the model's cap is 25 and 25
PREVIEW_CELL_MAX = 64
MASK = "***"
_PARQUET_MAGIC = b"PAR1"
_TEXT_MEAN_CHARS = 40
_CHUNK = 1 << 20
# the thresholds below are set by the methodologist review (M5b section 7.1)
GROUP_DETECT_MAX_SHARE = 0.9        # methodologist review (M5b §7.1): max distinct share of n_rows
HIGH_CARDINALITY_LEVELS = 50        # methodologist review (M5b §7.1): high-cardinality levels
MULTICLASS_MAX_LEVELS = 20          # methodologist review (M5b §7.1): max multiclass levels
TIME_PATTERN = re.compile(          # methodologist review (M5b §7.1): an ISO 8601 date, or date and time, in full
    r"^\d{4}-\d{2}-\d{2}([T ]\d{2}:\d{2}(:\d{2}(\.\d{1,9})?)?(Z|[+-]\d{2}:?\d{2})?)?$")
_GROUP_NAME = re.compile(r"(?:id|.*_id|.*_key)")
PHONE_NAME = re.compile(r"phone|mobile|msisdn|whatsapp|(?<![a-z])(?:tel|cell|fax)(?![a-z])")    # UX-9, module docstring
PHONE_DIGITS = (7, 15)              # a whole number of 7 to 15 digits (E.164 allows at most 15)
PHONE_SHARE = 0.9                   # the share of non-null values that must be phone-shaped (a sentinel does not unflag)
PHONE_ENTITY = "PHONE_NUMBER"       # presidio's entity type
DATE_ENTITY = "DATE_TIME"           # presidio's entity type (spaCy's DATE and TIME)
PLAIN_NUMBER = re.compile(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?")    # str(int) and repr(float) cells, a CSV number
BIRTH_NAME = re.compile(r"birth|born|bday|(?<![a-z])(?:dob|yob)(?![a-z])")      # F5, module docstring


def _file_sha256(path: Path) -> tuple[str, bytes]:
    h, head = hashlib.sha256(), b""
    with path.open("rb") as f:
        while chunk := f.read(_CHUNK):
            head = head or chunk[:4]
            h.update(chunk)
    return h.hexdigest(), head


def _read(path: Path, head: bytes) -> tuple[pd.DataFrame, str]:
    try:
        if head == _PARQUET_MAGIC:
            return pd.read_parquet(path), "application/vnd.apache.parquet"
        return pd.read_csv(path), "text/csv"
    except Exception as exc:                                  # pandas/pyarrow parse errors: name the type, never the content
        raise ValueError(f"profile_unreadable: {type(exc).__name__}") from None


def _family(s: pd.Series) -> str:
    dt = s.dtype
    if pd.api.types.is_bool_dtype(dt):
        return "bool"
    if pd.api.types.is_integer_dtype(dt):
        return "int"
    if pd.api.types.is_float_dtype(dt):
        return "float"
    if isinstance(dt, pd.CategoricalDtype):
        return "dictionary"
    if getattr(dt, "kind", "") == "M":
        return "timestamp"
    if getattr(dt, "kind", "") == "m":
        return "duration"
    if pd.api.types.is_string_dtype(dt) and not pd.api.types.is_object_dtype(dt):
        return "string"
    first = s.dropna().iloc[:1].tolist()
    if not first:
        return "null"
    v = first[0]
    if pd.api.types.is_object_dtype(dt) and s.dropna().map(type).nunique() > 1:
        return "other"                          # mixed Python types (a CSV read in chunks): no single family, no summary
    kinds: tuple[tuple[type, str], ...] = (
        (str, "string"), (bool, "bool"), (decimal.Decimal, "decimal"), (_dt.datetime, "timestamp"), (_dt.date, "date"),
        (_dt.time, "time"), (_dt.timedelta, "duration"), (bytes, "binary"), (int, "int"), (float, "float"))
    return next((name for cls, name in kinds if isinstance(v, cls)), "other")


def _n_unique(s: pd.Series) -> int | None:
    """Distinct non-null values, None for a column whose values cannot be hashed (lists, dicts: Parquet lists and structs)."""
    try:
        return int(s.nunique())
    except TypeError:
        return None


def _numeric_summary(s: pd.Series) -> dict[str, Any] | None:
    v = s.dropna().astype(float)
    if v.empty:
        return None
    q25, q50, q75 = (float(x) for x in np.quantile(v.to_numpy(), [0.25, 0.5, 0.75]))
    out = {"q25": q25, "q50": q50, "q75": q75, "mean": float(v.mean()),
           "std": float(v.std(ddof=1)) if len(v) > 1 else None, "min": float(v.min()), "max": float(v.max())}
    return out if all(x is None or np.isfinite(x) for x in out.values()) else None


def _phone_like(name: str, family: str, s: pd.Series) -> bool:
    """A column named like a phone, ``PHONE_SHARE`` of whose non-null values are phone-shaped (``PHONE_DIGITS``; module
    docstring): a whole number, or a text of digits once spaces, ``+``, ``-`` and parentheses are dropped."""
    if PHONE_NAME.search(name.lower()) is None:
        return False
    low, high = PHONE_DIGITS
    if family == "string":
        digits = s.dropna().astype(str).str.replace(r"[\s+\-()]", "", regex=True)
        return bool(len(digits)) and bool(digits.str.fullmatch(rf"[0-9]{{{low},{high}}}").mean() >= PHONE_SHARE)
    v = s.dropna().astype(float)
    return bool(len(v)) and bool(((v % 1 == 0) & (v.abs() >= 10.0 ** (low - 1)) & (v.abs() < 10.0 ** high)).mean() >= PHONE_SHARE)


def _role(family: str, s: pd.Series, n: int, unique: int | None) -> str:
    if family == "bool":
        return "bool"
    if family in ("date", "time", "timestamp", "duration"):
        return "time"
    if family in ("int", "string") and n >= 2 and unique == n:
        return "id"
    if family in ("int", "float"):
        return "numeric"
    if family == "string":
        return "text" if s.dropna().astype(str).str.len().mean() > _TEXT_MEAN_CHARS else "categorical"
    return "categorical" if family == "dictionary" else "other"


def _plain(name: str, s: pd.Series) -> bool:
    """Every non-null value is an ISO date (or date and time) or a plain number, as text, and the name is no birth date's
    (F5, module docstring)."""
    if BIRTH_NAME.search(name.lower()):
        return False
    values = s.dropna().tolist()
    return all(isinstance(v, str) and (TIME_PATTERN.fullmatch(v) or PLAIN_NUMBER.fullmatch(v)) for v in values)


def _flags(frame: pd.DataFrame, sample_rows: int) -> dict[str, set[str]]:
    """``pii.scan``'s entity types per column name, without a ``DATE_TIME`` hit on a column of plain values (columns sharing a
    name are plain only when each one is)."""
    plain: dict[str, bool] = {}
    for i, c in enumerate(frame.columns):
        plain[str(c)] = plain.get(str(c), True) and _plain(str(c), frame.iloc[:, i])
    flagged: dict[str, set[str]] = {}
    for hit in pii.scan(frame, sample_rows):
        if not (hit["entity_type"] == DATE_ENTITY and plain[hit["column"]]):
            flagged.setdefault(hit["column"], set()).add(hit["entity_type"])
    return flagged


def _columns(frame: pd.DataFrame, wide: set[str], sample_rows: int) -> list[dict[str, Any]]:
    flagged = _flags(frame, sample_rows)
    out = []
    for name in frame.columns:
        s = frame[name]
        family = _family(s)
        n, unique = int(s.notna().sum()), _n_unique(s)
        arm = name in wide                      # a wide value column is one arm's outcome: no summary, count or role from it
        phone = family in ("int", "float", "string") and not arm and _phone_like(str(name), family, s)
        numeric = family in ("int", "float") and not arm and not phone
        entities = flagged.get(str(name), set()) | ({PHONE_ENTITY} if phone else set())
        out.append({"name": str(name)[:256], "dtype": family, "role": "numeric" if arm else _role(family, s, n, unique),
                    "n_non_null": n, "n_null": int(len(s) - n), "n_unique": None if arm or unique is None else unique,
                    "numeric": _numeric_summary(s) if numeric else None, "pii": sorted(entities)})
    return out


def _is_time(s: pd.Series) -> bool:
    """A datetime64 column (any tz), or non-null date/datetime objects, or strings that all fully match TIME_PATTERN; at least two
    distinct values; never a numeric column."""
    if _n_unique(s) is None or s.nunique() < 2:
        return False
    if pd.api.types.is_datetime64_any_dtype(s.dtype):
        return True
    textual = pd.api.types.is_object_dtype(s.dtype) or pd.api.types.is_string_dtype(s.dtype)
    if not textual or isinstance(s.dtype, pd.CategoricalDtype):
        return False
    values = s.dropna().tolist()
    return all(isinstance(v, _dt.date) for v in values) or all(isinstance(v, str) and TIME_PATTERN.fullmatch(v) for v in values)


def _target(s: pd.Series, name: str) -> dict[str, Any]:
    v = s.dropna()
    if v.empty:
        raise ValueError("outcome_constant: the target has no values")
    counts = v.value_counts()
    levels, share = len(counts), float(counts.min() / len(v))
    if pd.api.types.is_bool_dtype(s.dtype) or levels <= 2:
        return {"column": name, "type": "binary", "class_min_share": share if levels == 2 else 0.0}
    if pd.api.types.is_float_dtype(s.dtype) and bool((v % 1 != 0).any()):
        return {"column": name, "type": "continuous", "class_min_share": None}
    if pd.api.types.is_numeric_dtype(s.dtype) and levels > MULTICLASS_MAX_LEVELS:
        return {"column": name, "type": "continuous", "class_min_share": None}
    return {"column": name, "type": "multiclass", "class_min_share": share}


def ml_fields(frame: pd.DataFrame, columns: list[dict[str, Any]], args: dict[str, Any]) -> dict[str, Any]:
    """The six none-layout keys (module docstring) for ``frame``; ``columns`` is what ``_columns`` returned for it."""
    target, time_column, group_column = (args.get(k) for k in ("target", "time_column", "group_column"))
    for name in (target, time_column, group_column):
        if name is not None:
            design._need(frame, name)
    time_column = time_column or next((c for c in frame.columns if _is_time(frame[c])), None)
    unique = {c["name"]: c["n_unique"] for c in columns}
    n_rows = len(frame)
    group_column = group_column or next(
        (c for c in frame.columns if c != target and _GROUP_NAME.fullmatch(c) and unique[c[:256]] is not None
         and 2 <= unique[c[:256]] <= GROUP_DETECT_MAX_SHARE * n_rows), None)
    special = {c[:256] for c in (target, time_column, group_column) if c is not None}
    features = [c for c in columns if c["name"] not in special]
    return {"n_features": len(columns) - len(special), "target": None if target is None else _target(frame[target], target[:256]),
            "time_index": {"present": time_column is not None, "column": None if time_column is None else time_column[:256]},
            "groups": {"present": group_column is not None, "column": None if group_column is None else group_column[:256]},
            "categoricals": {"high_cardinality": any(c["role"] == "categorical" and (c["n_unique"] or 0) > HIGH_CARDINALITY_LEVELS
                                                      for c in features)},
            "text": {"count": sum(c["role"] == "text" for c in features)}}


def _cell(v: Any) -> str | None:
    """M7 section 32.8's cell rule before the cut (module docstring); a list or struct cell is not a missing value."""
    if pd.api.types.is_scalar(v) and bool(pd.isna(v)):
        return None
    if isinstance(v, (bool, np.bool_)):
        text = "true" if v else "false"
    elif isinstance(v, (int, np.integer)):
        text = str(int(v))
    elif isinstance(v, (float, np.floating)):
        text = repr(float(v))
    else:
        text = v if isinstance(v, str) else str(v)
    return text


def _preview(frame: pd.DataFrame, sha: str, columns: list[dict[str, Any]]) -> dict[str, Any]:
    """The TablePreviewDoc of ``frame`` (module docstring); ``columns`` is the profile's."""
    n = len(frame)
    n_head = min(PREVIEW_HEAD, n)
    rows = list(range(n_head)) + list(range(n - min(PREVIEW_TAIL, n - n_head), n))
    names = [c["name"] for c in columns]
    whole = [[_cell(v) for v in frame.iloc[rows, j].tolist()] for j in range(frame.shape[1])]   # by column: no dtype mixing
    emitted = pd.DataFrame(dict(enumerate(whole)), index=range(len(rows)), columns=range(len(whole)), dtype=object)  # uncut
    emitted.columns = names
    hits = set(_flags(emitted, len(rows)))
    masked = [name for c, name in zip(columns, names, strict=True) if c["pii"] or name in hits]
    hidden = set(masked)
    shown = [[MASK] * len(rows) if name in hidden else [None if t is None else t[:PREVIEW_CELL_MAX] for t in col]
             for name, col in zip(names, whole, strict=True)]
    out = [{"n": i + 1, "cells": [col[k] for col in shown]} for k, i in enumerate(rows)]
    return {"sha256": sha, "columns": names, "masked": masked, "n_rows": n, "head": out[:n_head], "tail": out[n_head:]}


def _write(out: Any, document: dict[str, Any]) -> None:
    Path(out).write_bytes(json.dumps(document, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
                          .encode("utf-8"))


def profile(path: Any, *, out: Any, sample_rows: int, args: dict[str, Any], preview_out: Any = None) -> None:
    """Profile the file at ``path`` and write ``out``, and the table preview to ``preview_out`` when given (module docstring)."""
    args = dict(args)
    image_digest = args.pop("image_digest", None)
    if not isinstance(image_digest, str):
        raise ValueError("profile_args: image_digest missing")
    path = Path(path)
    layout = design.check_layout(args)                         # a bad layout fails before the file is read
    sha, head = _file_sha256(path)
    frame, media_type = _read(path, head)
    if frame.shape[1] > PROFILE_MAX_COLUMNS:
        raise ValueError(f"profile_too_wide: {frame.shape[1]} columns")
    frame.columns = [str(c) for c in frame.columns]
    outcome, arms = design.outcome_and_arms(frame, args)
    wide = set(args.get("value_columns") or ())
    result = {"schema_v": 1, "input": args["dataset"], "sha256": sha, "media_type": media_type, "n_rows": int(len(frame)),
              "columns": _columns(frame, wide, int(sample_rows)), "outcome_blind": True, "outcome": outcome, "arms": arms,
              "profiler": PROFILER, "image_digest": image_digest}
    if layout == "none":
        result.update(ml_fields(frame, result["columns"], args))
    _write(out, result)
    if preview_out is not None:
        _write(preview_out, _preview(frame, sha, result["columns"]))
