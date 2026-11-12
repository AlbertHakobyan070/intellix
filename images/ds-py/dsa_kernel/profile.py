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
- ``numeric`` and ``n_unique`` are null, and ``role`` is the fixed "numeric", for the wide layout's value columns (each would be a
  per-arm statistic, M4b-D18); ``numeric`` is also null for a column with an infinite or
  overflowing statistic. ``std`` is null below two values.
- ``ValueError("profile_too_wide: <n> columns")`` above ``PROFILE_MAX_COLUMNS``; ``ValueError("profile_unreadable: <type>")``
  for a file pandas cannot parse; ``design``'s refusals pass through unchanged.
"""
from __future__ import annotations

import datetime as _dt
import decimal
import hashlib
import json
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from dsa_kernel import design, pii

__version__ = "1.1.0"
PROFILER = f"dsa_kernel.profile {__version__}"
PROFILE_MAX_COLUMNS = 2000
_PARQUET_MAGIC = b"PAR1"
_TEXT_MEAN_CHARS = 40
_CHUNK = 1 << 20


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


def _columns(frame: pd.DataFrame, wide: set[str], sample_rows: int) -> list[dict[str, Any]]:
    flagged: dict[str, set[str]] = {}
    for hit in pii.scan(frame, sample_rows):
        flagged.setdefault(hit["column"], set()).add(hit["entity_type"])
    out = []
    for name in frame.columns:
        s = frame[name]
        family = _family(s)
        n, unique = int(s.notna().sum()), _n_unique(s)
        arm = name in wide                      # a wide value column is one arm's outcome: no summary, count or role from it
        numeric = family in ("int", "float") and not arm
        out.append({"name": str(name)[:256], "dtype": family, "role": "numeric" if arm else _role(family, s, n, unique),
                    "n_non_null": n, "n_null": int(len(s) - n), "n_unique": None if arm or unique is None else unique,
                    "numeric": _numeric_summary(s) if numeric else None, "pii": sorted(flagged.get(str(name), ()))})
    return out


def profile(path: Any, *, out: Any, sample_rows: int, args: dict[str, Any]) -> None:
    """Profile the file at ``path`` and write ``out`` (see the module docstring)."""
    args = dict(args)
    image_digest = args.pop("image_digest", None)
    if not isinstance(image_digest, str):
        raise ValueError("profile_args: image_digest missing")
    path = Path(path)
    design.check_layout(args)                                  # a bad layout fails before the file is read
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
    Path(out).write_bytes(json.dumps(result, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
                          .encode("utf-8"))
