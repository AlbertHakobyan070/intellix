"""leak.target_in_features and leak.suspicious_correlation: a feature that (almost) determines the target is a leak candidate
(COOKBOOKS 6.2 result dict).

Contract: `target_in_features(rows, target)` is pure (numpy/pandas only, no I/O) and returns
`{check_id, status, message, details, citation}`. Rows whose target is null are left out (their count is not part of n).

- A categorical target (a text or bool target, or a numeric one with at most MAX_LEVELS distinct values; the profiler's rule:
  a text target is never continuous).
  With more than two classes every rule runs on the whole target and on each class against the rest
  (classes with at least MIN_LEVEL_ROWS rows on both sides; separation still needs MIN_ROWS_PER_LEVEL per class),
  the largest value counts: trap 4's "non-null only for one class".
  For every other column, in file order, the Goodman-Kruskal lambda of
  the target given the column's levels is computed, lambda = (sum over levels of the largest class count - largest class total) /
  (n - largest class total). A column with lambda >= MIN_LAMBDA is flagged (rule `levels`). Null is its own level. A numeric
  (not bool) or datetime column with more than MAX_LEVELS distinct values is cut into
  b = min(MAX_NUMERIC_BINS, n // MIN_ROWS_PER_LEVEL)
  quantile bins; a single value that fills a whole bin's share of the rows (a point mass such as the zeros of a zero-inflated
  amount) is its own level and only the rest is cut, since `qcut` would merge it with the next values. Any other column uses its
  own
  values as levels; a column with n / levels < MIN_ROWS_PER_LEVEL (ids, free text) is not assessed and is listed.
- `presence` (categorical target, runs first for every column with at least MIN_LEVEL_ROWS nulls and MIN_LEVEL_ROWS non-nulls,
  whatever its cardinality): lambda of the target given "is null" is at least MIN_LAMBDA. This is trap 4's definition (non-null
  only for one class); a text cancel date read from a CSV is caught here.
- `separation` (a two-class view of the target; a numeric or datetime column with more than MAX_LEVELS distinct values, or a
  string column whose
  non-null values all fully match the ISO time pattern of M5b 7.1, parsed first): the AUC (Mann-Whitney statistic, Hanley &
  McNeil 1982, Radiology 143:29) is at least MIN_AUC on the non-null rows, when both classes have at least MIN_ROWS_PER_LEVEL.
- Levels with fewer than MIN_LEVEL_ROWS rows are pooled into one level before lambda (singleton levels are not "pure").
- A continuous target (numeric, not bool, with more than MAX_LEVELS distinct values): the `copy` rule (a column equal to the
  target on at least MIN_LAMBDA
  of the n rows; a null counts as unequal) and the `rank_copy` rule (a numeric column with |Spearman rho| >= MIN_RANK_COPY on at
  least MIN_ROWS_PER_LEVEL pairwise non-null rows) run.
- `warn` (`details.reason == "too_few_rows"`): a categorical target with fewer than MIN_ROWS_PER_LEVEL rows per class on average,
  so not even a copy of the target is assessable. A flag still gives `fail`.
- `error` (typed code in `details.error`): `target_missing`, `target_empty`, `target_constant`, `columns_not_unique`,
  `unhashable_cell:<column>`.
- The message names columns, never a cell value. The thresholds are constants, not arguments, so no cookbook can weaken them.

- `warn` (`details.reason == "nothing_assessed"`): no flag and every feature column is not assessed.

`suspicious_correlation(rows, *, target)` (M5b Revision 17.5; pure, numpy/pandas only) runs `target_in_features` first. Its
errors are this check's errors (`target_missing`, `target_constant`, ...), and the columns it flags are listed in
`details.already_flagged` and not screened again (reported there, not twice). Every other numeric, bool or datetime column is
screened on the rows with a non-null target:
- a categorical target (the rule above): max(AUC, 1 - AUC), the Mann-Whitney statistic over average ranks on the column's
  non-null rows, on the two classes, or on each class against the rest when there are more than two (the largest counts; a view
  with fewer than MIN_ROWS_PER_LEVEL non-null rows on a side is not computed);
- a continuous target: |Spearman rho| on at least MIN_ROWS_PER_LEVEL pairwise non-null rows.
`fail` (a gate) when a column reaches the module constant MIN_ASSOC; `warn` (`details.reason == "nothing_assessed"`) when no
screened column could be assessed (text columns, too few rows per class, a constant column under a continuous target); else
`pass`. Details carry names and the rows' own aggregates (`max_assoc`, `max_assoc_column`), never a cell value.

Residuals of target_in_features (suspicious_correlation catches a numeric near-separator from AUC MIN_ASSOC and a monotone
transform of a continuous target from |rho| MIN_ASSOC): a non-monotone numeric leak that neither the bins nor the AUC
separate; high-cardinality text or id columns without nulls (not assessed); a continuous target's non-monotone transform; a
post-outcome date as text in a non-ISO format (e.g. 03/15/2024) with no nulls (not assessed); a coarsened copy of a continuous
target (quantile bands, numeric or text); a numeric copy stored as text ("$1,234.50") against a continuous target; a
near-separator with a few overlapping positives at low prevalence (AUC about 0.985); a sentinel value in place of
null ("-") with many distinct values for one class. The screen is not proof that no leak exists.
"""

from __future__ import annotations

import re
from typing import Any

import numpy as np
import pandas as pd

__all__ = [
    "MAX_LEVELS", "MAX_NUMERIC_BINS", "MIN_ASSOC", "MIN_AUC", "MIN_LAMBDA", "MIN_LEVEL_ROWS", "MIN_RANK_COPY",
    "MIN_ROWS_PER_LEVEL", "suspicious_correlation", "target_in_features",
]

MIN_LAMBDA = 0.95
MIN_AUC = 0.99
MIN_RANK_COPY = 0.999
MIN_LEVEL_ROWS = 5
# M5b 7.1's ISO time pattern
ISO_TIME = re.compile(r"^\d{4}-\d{2}-\d{2}([T ]\d{2}:\d{2}(:\d{2}(\.\d{1,9})?)?(Z|[+-]\d{2}:?\d{2})?)?$")
MIN_ROWS_PER_LEVEL = 20
MAX_LEVELS = 20
MAX_NUMERIC_BINS = 10

CHECK_ID = "leak.target_in_features"
CITATION = (
    "Goodman & Kruskal 1954, JASA 49:732 (lambda); Kaufman, Rosset, Perlich & Stitelman 2012, ACM TKDD 6(4):15 (leakage); "
    "Kapoor & Narayanan 2023, Patterns 4(9):100804"
)
MIN_ASSOC = 0.98   # leak.suspicious_correlation (M5b Revision 17.5): a constant, so no cookbook can weaken it
CORR_CHECK_ID = "leak.suspicious_correlation"
CORR_CITATION = (
    "Hanley & McNeil 1982, Radiology 143:29 (AUC as Mann-Whitney); Spearman 1904, Am J Psychol 15:72 (rank correlation); "
    "Kaufman, Rosset, Perlich & Stitelman 2012, ACM TKDD 6(4):15 (leakage)"
)
MAX_MESSAGE = 300
MAX_NAMED = 5
MAX_NAME = 40


def _result(status: str, message: str, details: dict[str, Any]) -> dict[str, Any]:
    return {"check_id": CHECK_ID, "status": status, "message": message[:MAX_MESSAGE], "details": details, "citation": CITATION}


def _error(code: str) -> dict[str, Any]:
    return _result("error", code, {"error": code})


def _name(column: Any) -> str:
    text = str(column)
    return text if len(text) <= MAX_NAME else text[: MAX_NAME - 3] + "..."


def _codes(series: pd.Series, n: int) -> np.ndarray | None:
    """Level codes of one column (null is its own level), or None when the column is not assessed."""
    is_num = pd.api.types.is_numeric_dtype(series) and not pd.api.types.is_bool_dtype(series)
    is_time = pd.api.types.is_datetime64_any_dtype(series)
    if (is_num or is_time) and series.nunique() > MAX_LEVELS:
        bins = min(MAX_NUMERIC_BINS, n // MIN_ROWS_PER_LEVEL)
        if bins < 2:
            return None
        if is_time:
            x = pd.Series(series.astype("int64").to_numpy(), index=series.index).where(series.notna())
        else:
            x = series.astype("float64")
        codes = np.full(n, -1, dtype=np.int64)
        mass = x.value_counts().head(1)
        point = mass.index[0] if len(mass) and mass.iloc[0] >= n / bins else None
        rest = x.notna() & (x != point) if point is not None else x.notna()
        if point is not None:
            codes[(x == point).to_numpy()] = 0
        if rest.any():
            parts = int(min(bins, rest.sum() // MIN_ROWS_PER_LEVEL))
            cut = pd.qcut(x[rest], q=parts, duplicates="drop", labels=False) if parts >= 2 else pd.Series(0, index=x[rest].index)
            codes[rest.to_numpy()] = cut.to_numpy(dtype=np.int64) + 1
        return codes
    codes, uniques = pd.factorize(series, use_na_sentinel=True)
    levels = len(uniques) + int((codes < 0).any())
    if n / levels < MIN_ROWS_PER_LEVEL:
        return None
    lv = np.where(codes < 0, len(uniques), codes)
    return np.where(np.bincount(lv)[lv] < MIN_LEVEL_ROWS, -2, lv)  # levels under MIN_LEVEL_ROWS rows pooled into one


def _lambda(levels: np.ndarray, classes: np.ndarray, k: int) -> float:
    n = len(classes)
    _, level_ids = np.unique(levels, return_inverse=True)
    table = np.bincount(level_ids * k + classes, minlength=(level_ids.max() + 1) * k).reshape(-1, k)
    top = int(table.sum(axis=0).max())
    return float((table.max(axis=1).sum() - top) / (n - top))


def _separation_x(series: pd.Series) -> pd.Series | None:
    """The column as floats for the AUC, or None when it is not a many-valued numeric, datetime or ISO-string column."""
    if series.nunique() <= MAX_LEVELS or pd.api.types.is_bool_dtype(series):
        return None
    if pd.api.types.is_numeric_dtype(series):
        return series.astype("float64")
    if pd.api.types.is_datetime64_any_dtype(series):
        return pd.Series(series.astype("int64").to_numpy(), index=series.index).where(series.notna()).astype("float64")
    values = series.dropna()
    if values.empty or not all(isinstance(v, str) and ISO_TIME.fullmatch(v) for v in values):
        return None
    parsed = pd.to_datetime(values, format="ISO8601", utc=True, errors="coerce")
    if parsed.isna().any():   # 0000-00-00, 2024-02-30: an ISO-shaped string that is not a date, so not a date column
        return None
    return pd.Series(parsed.astype("int64").to_numpy(), index=values.index).reindex(series.index).astype("float64")


def _auc(x: pd.Series, classes: np.ndarray, ranks: np.ndarray) -> float | None:
    """max(AUC, 1 - AUC) as the Mann-Whitney statistic on the non-null rows, or None when a class has too few of them."""
    ok = x.notna().to_numpy()
    yy = classes[ok]
    n1 = int((yy == 1).sum())
    n0 = len(yy) - n1
    if min(n1, n0) < MIN_ROWS_PER_LEVEL:
        return None
    r = ranks[ok]  # ranks over the non-null rows do not depend on the view
    auc = float((r[yy == 1].sum() - n1 * (n1 + 1) / 2) / (n1 * n0))
    return max(auc, 1 - auc)


def target_in_features(rows: pd.DataFrame, target: str) -> dict[str, Any]:
    if not isinstance(rows, pd.DataFrame) or target not in rows.columns:
        return _error("target_missing")
    if not rows.columns.is_unique:
        return _error("columns_not_unique")
    sub = rows.loc[rows[target].notna()]
    n = len(sub)
    if n == 0:
        return _error("target_empty")
    others = [c for c in sub.columns if c != target]
    for col in [target, *others]:
        try:
            sub[col].nunique()
        except TypeError:
            return _error(f"unhashable_cell:{col}")
    y = sub[target]
    numeric_y = pd.api.types.is_numeric_dtype(y) and not pd.api.types.is_bool_dtype(y)
    categorical = not numeric_y or y.nunique() <= MAX_LEVELS   # the profiler's rule: a text target is never continuous
    if categorical and y.nunique() < 2:
        return _error("target_constant")
    flagged: list[dict[str, Any]] = []
    not_assessed: list[str] = []
    too_few = False
    if categorical:
        classes, uniques = pd.factorize(y)
        too_few = n / len(uniques) < MIN_ROWS_PER_LEVEL  # not even a copy of the target is assessable
        counts = np.bincount(classes, minlength=len(uniques))
        # the whole target, then each class against the rest (trap 4 on a multiclass target: non-null only for one class)
        views = [(classes, len(uniques))] + [
            ((classes == c).astype(np.int64), 2) for c in range(len(uniques))
            if len(uniques) > 2 and min(counts[c], n - counts[c]) >= MIN_LEVEL_ROWS]  # _auc keeps its own MIN_ROWS_PER_LEVEL
        for col in others:
            s = sub[col].reset_index(drop=True)
            miss = s.isna().to_numpy()
            if MIN_LEVEL_ROWS <= miss.sum() <= n - MIN_LEVEL_ROWS:
                lam = max(_lambda(miss.astype(np.int64), v, k) for v, k in views)
                if lam >= MIN_LAMBDA:
                    flagged.append({"column": str(col), "rule": "presence", "lambda": lam})
                    continue
            x = _separation_x(s)
            ranks = None if x is None else x.rank().to_numpy()
            aucs = [] if x is None else [a for v, k in views if k == 2 for a in [_auc(x, v, ranks)] if a is not None]
            if aucs:
                auc = max(aucs)
                if auc is not None and auc >= MIN_AUC:
                    flagged.append({"column": str(col), "rule": "separation", "auc": auc})
                    continue
            levels = _codes(s, n)
            if levels is None:
                if not aucs:  # a many-valued date or number the AUC screened is assessed
                    not_assessed.append(str(col))
                continue
            lam = max(_lambda(levels, v, k) for v, k in views)
            if lam >= MIN_LAMBDA:
                flagged.append({"column": str(col), "rule": "levels", "lambda": lam})
    else:
        for col in others:
            share = float(sub[col].eq(y).fillna(False).astype(bool).sum() / n)
            if share >= MIN_LAMBDA:
                flagged.append({"column": str(col), "rule": "copy", "equal_share": share})
                continue
            if pd.api.types.is_numeric_dtype(sub[col]) and not pd.api.types.is_bool_dtype(sub[col]):
                pair = pd.DataFrame({"a": sub[col].astype("float64").to_numpy(), "b": y.astype("float64").to_numpy()}).dropna()
                rho = pair["a"].corr(pair["b"], method="spearman") if len(pair) >= MIN_ROWS_PER_LEVEL else float("nan")
                if abs(rho) >= MIN_RANK_COPY:
                    flagged.append({"column": str(col), "rule": "rank_copy", "rho": float(abs(rho))})
    details: dict[str, Any] = {
        "n": int(n),
        "target_kind": "categorical" if categorical else "continuous",
        "rules": ["presence", "levels", "separation"] if categorical else ["copy", "rank_copy"],
        "flagged": flagged,
        "not_assessed": not_assessed,
    }
    if too_few:
        details["reason"] = "too_few_rows"
    skipped = f"{len(not_assessed)} column(s) not assessed"
    if flagged:
        names = ", ".join(_name(f["column"]) for f in flagged[:MAX_NAMED])
        more = f" +{len(flagged) - MAX_NAMED} more" if len(flagged) > MAX_NAMED else ""
        return _result("fail", f"Columns that determine the target on {n} rows: {names}{more}; {skipped}", details)
    if too_few:
        return _result("warn", f"Too few rows to screen ({n} rows, {len(uniques)} classes); {skipped}", details)
    if others and len(not_assessed) == len(others):
        details["reason"] = "nothing_assessed"
        return _result("warn", f"No column could be assessed on {n} rows; {skipped}", details)
    return _result(
        "pass",
        f"No column met the screen (lambda >= {MIN_LAMBDA}, <= {MAX_NUMERIC_BINS} bins, AUC >= {MIN_AUC}) on {n} rows; "
        + skipped,
        details,
    )


def _numeric_x(series: pd.Series) -> pd.Series | None:
    """A numeric, bool or datetime column as floats (null as NaN), or None when the column is none of these."""
    if pd.api.types.is_datetime64_any_dtype(series):
        return pd.Series(series.astype("int64").to_numpy(), index=series.index).where(series.notna()).astype("float64")
    if pd.api.types.is_numeric_dtype(series) or pd.api.types.is_bool_dtype(series):
        return series.astype("float64")
    return None


def suspicious_correlation(rows: pd.DataFrame, *, target: str) -> dict[str, Any]:
    def result(status: str, message: str, details: dict[str, Any]) -> dict[str, Any]:
        return {"check_id": CORR_CHECK_ID, "status": status, "message": message[:MAX_MESSAGE], "details": details,
                "citation": CORR_CITATION}

    screened = target_in_features(rows, target)
    if screened["status"] == "error":
        code = screened["details"]["error"]
        return result("error", code, {"error": code})
    already = [f["column"] for f in screened["details"]["flagged"]]
    categorical = screened["details"]["target_kind"] == "categorical"
    sub = rows.loc[rows[target].notna()].reset_index(drop=True)
    n = len(sub)
    y = sub[target]
    if categorical:
        classes, uniques = pd.factorize(y)
        views = [classes] if len(uniques) == 2 else [(classes == c).astype(np.int64) for c in range(len(uniques))]
    candidates = [c for c in sub.columns if c != target and str(c) not in already]
    flagged: list[dict[str, Any]] = []
    not_assessed: list[str] = []
    best: tuple[float, str | None] = (0.0, None)
    for col in candidates:
        x = _numeric_x(sub[col])
        value: float | None = None
        if x is not None and categorical:
            ranks = x.rank().to_numpy()   # average ranks over the non-null rows (Mann-Whitney)
            aucs = [a for v in views for a in [_auc(x, v, ranks)] if a is not None]
            value = max(aucs) if aucs else None
        elif x is not None:
            pair = pd.DataFrame({"a": x.to_numpy(), "b": y.astype("float64").to_numpy()}).dropna()
            rho = pair["a"].corr(pair["b"], method="spearman") if len(pair) >= MIN_ROWS_PER_LEVEL else float("nan")
            value = None if np.isnan(rho) else abs(float(rho))
        if value is None:
            not_assessed.append(str(col))
            continue
        if best[1] is None or value > best[0]:
            best = (value, str(col))
        if value >= MIN_ASSOC:
            flagged.append({"column": str(col), "measure": "auc" if categorical else "rho", "value": value})
    measure = "single-feature AUC" if categorical else "|Spearman rho|"
    details: dict[str, Any] = {
        "n": int(n), "target_kind": "categorical" if categorical else "continuous", "min_assoc": MIN_ASSOC,
        "flagged": flagged, "already_flagged": already, "not_assessed": not_assessed,
        "max_assoc": best[0] if best[1] is not None else None, "max_assoc_column": best[1],
    }
    tail = f"{len(already)} column(s) reported by leak.target_in_features; {len(not_assessed)} column(s) not assessed"
    if flagged:
        names = ", ".join(_name(f["column"]) for f in flagged[:MAX_NAMED])
        more = f" +{len(flagged) - MAX_NAMED} more" if len(flagged) > MAX_NAMED else ""
        return result("fail", f"Columns with {measure} >= {MIN_ASSOC} on {n} rows: {names}{more}; {tail}", details)
    if candidates and len(not_assessed) == len(candidates):
        details["reason"] = "nothing_assessed"
        return result("warn", f"No column could be assessed on {n} rows; {tail}", details)
    return result("pass", f"No column reached {measure} >= {MIN_ASSOC} on {n} rows; {tail}", details)
