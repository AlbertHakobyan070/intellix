"""viz.charts checks (COOKBOOKS section 6.2): pure functions, no I/O, no clock; pandas and numpy only.

Each returns ``{check_id, status, message, details, citation}``; status is ``pass``, ``fail`` or ``error`` (an input the check
cannot read is an error, never a pass). The executor writes the inputs to ``result.json``: ``chart_used``, ``value_axis_min``,
``value_axis_max``, ``x_values`` (ISO period labels, as in ``chart_data.csv``), ``grain``, ``values``, ``observed_values``,
and ``n_excluded``. ``chart_data.csv`` has the columns ``key``, ``label``, ``value`` and ``n_rows`` (a histogram adds
``bin_left`` and ``bin_right``). ``viz.result_matches_chart_data`` ties ``x_values`` and ``values`` to ``chart_data.csv`` row for
row, so the trend checks that read result.json read the file the figure is drawn from.
The ``grain`` and the chosen chart come from the cookbook's args, never from result.json alone.
"""
from __future__ import annotations

import math
import re
from collections import Counter
from typing import Any

import numpy as np
import pandas as pd

BAR_LIKE = {"bar", "hbar", "histogram"}
KNOWN = {"line", "bar", "hbar", "pie", "histogram", "strip", "scatter", "hexbin", "tie"}   # tie: nothing is drawn
MAX_BAR_MARKS = 30                                                                         # top 29 + Other (Few 2012)
_FREQ = {"day": "D", "week": "W", "month": "M", "quarter": "Q", "year": "Y"}
_LABEL = {"day": "%Y-%m-%d", "week": "%Y-%m-%d", "month": "%Y-%m", "quarter": "%YQ%q", "year": "%Y"}
_ISO = re.compile(r"^(\d{4})(?:-(\d{2})(?:-(\d{2}))?|Q([1-4]))?$")
_OTHER = re.compile(r"^Other \((\d+) categories\)$")
_NOT_SHOWN = re.compile(r"^Not shown \((\d+) categories\)$")
_MONTHS = {m: i for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1)}


def _res(check_id: str, status: str, message: str, details: dict[str, Any], citation: str) -> dict[str, Any]:
    return {"check_id": check_id, "status": status, "message": message, "details": details, "citation": citation}


def _k(x: Any) -> str:
    """A category key as text: 2.0 (an integer column read as float because of a blank) and 2 are the same key."""
    return str(int(x)) if isinstance(x, float) and x.is_integer() else str(x)


def _num(x: Any) -> bool:
    return isinstance(x, int | float) and not isinstance(x, bool) and math.isfinite(x)


def _grain_error(grain: Any, result_grain: Any) -> str | None:
    """Why the args grain and the executor's result grain cannot be used together, or None."""
    if grain not in _FREQ:
        return f"args grain {grain!r} is not one of {sorted(_FREQ)}"
    if result_grain is None:
        return "result.json has grain null for a trend; the executor must write the grain"
    if result_grain == "ordinal" and grain != "month":
        return "grain 'ordinal' (month names without a year) is accepted only when the time grain is month"
    if result_grain not in (grain, "ordinal"):
        return f"result.json grain {result_grain!r} differs from the time grain {grain!r}"
    return None


def check_bar_baseline(chart: str | None, value_axis_min: float | None, value_axis_max: float | None) -> dict[str, Any]:
    """Bar length encodes the value, so a bar-like chart's value axis must include zero (below it for an all-negative series)."""
    cid, cite = "viz.bar_baseline_zero", "Cleveland 1985 The Elements of Graphing Data; Huff 1954 How to Lie with Statistics"
    if chart not in KNOWN:
        return _res(cid, "error", f"chart_used {chart!r} is not a known chart", {"chart": chart}, cite)
    if chart not in BAR_LIKE:
        return _res(cid, "pass", f"{chart} may fit its axis to the data", {"chart": chart}, cite)
    if not (_num(value_axis_min) and _num(value_axis_max)):
        return _res(cid, "error", "value_axis_min and value_axis_max are missing for a bar-like chart", {"chart": chart}, cite)
    details = {"chart": chart, "value_axis_min": value_axis_min, "value_axis_max": value_axis_max}
    if not value_axis_min <= 0 <= value_axis_max:
        return _res(cid, "fail", f"the value axis [{value_axis_min}, {value_axis_max}] does not include zero", details, cite)
    return _res(cid, "pass", "the value axis includes zero", details, cite)


def _iso_key(x: Any) -> tuple[int, int, int] | None:
    m = _ISO.match(x) if isinstance(x, str) else None
    if not m:
        return None
    year, month, day, quarter = m.groups()
    mo, d = (3 * int(quarter) - 2, 1) if quarter else (int(month or 1), int(day or 1))
    return (int(year), mo, d) if 1 <= mo <= 12 and 1 <= d <= 31 else None


def check_chronological(x_values: list[Any], grain: str, result_grain: str | None) -> dict[str, Any]:
    """A time axis is in calendar order, never in the alphabetical order of the labels.

    Accepts only ISO period labels (YYYY, YYYY-MM, YYYY-MM-DD, YYYYQn) or, for ``ordinal`` month keys, whole numbers; any other
    label is an error, never parsed (a month name would be given today's year by a lenient parser).
    """
    cid, cite = "viz.x_chronological", "Tufte 1983 The Visual Display of Quantitative Information; Few 2012 Show Me the Numbers"
    problem = _grain_error(grain, result_grain)
    if problem or not x_values:
        return _res(cid, "error", problem or "x_values is empty", {"grain": grain, "result_grain": result_grain}, cite)
    ints = [isinstance(x, int) and not isinstance(x, bool) for x in x_values]
    if all(ints):
        if result_grain != "ordinal" and grain != "year":
            return _res(cid, "error", "whole-number x labels are accepted only as ordinal month keys or years", {}, cite)
        stamps: list[Any] = list(x_values)
    elif any(ints):
        return _res(cid, "error", "x labels mix numbers and text", {}, cite)
    else:
        stamps = [_iso_key(x) for x in x_values]
        if None in stamps or result_grain == "ordinal":
            return _res(cid, "error", "x labels are not ISO period labels (YYYY, YYYY-MM, YYYY-MM-DD, YYYYQn)", {}, cite)
    inversions = sum(1 for a, b in zip(stamps, stamps[1:], strict=False) if b <= a)
    if inversions:
        message = f"{inversions} adjacent x labels are out of chronological order"
        return _res(cid, "fail", message, {"inversions": inversions}, cite)
    return _res(cid, "pass", "x labels are strictly chronological", {"inversions": 0}, cite)


def _label(p: pd.Period, grain: str) -> str:
    return (p.start_time if grain == "week" else p).strftime(_LABEL[grain])


def check_gaps_kept(x_values: list[Any], grain: str, values: list[float | None] | None, observed: list[float] | None,
                    result_grain: str | None, period_start: str | None = None, period_end: str | None = None,
                    empty_period: str = "gap", agg: str = "sum") -> dict[str, Any]:
    """A missing period stays a visible row with an empty value; the plotted values are exactly the observed aggregates.

    ``period_start`` / ``period_end`` (the owner's range, ISO dates) make the expected range [start, end]; without them it is
    the first to the last period of the series. ``empty_period`` is ``gap`` (an empty row) or ``zero`` (a true 0 for an event
    count or a sum, set by the owner); a zero is accepted only under ``zero``, which needs ``agg`` sum or count (the mean or
    median of no rows is undefined, not 0). For month names without a year (``ordinal``) the range months are those of
    ``period_start`` to ``period_end``, within one calendar year.
    """
    cid, cite = "viz.gaps_shown", "matplotlib documentation (NaN breaks a line); Few 2012 Show Me the Numbers"
    problem = _grain_error(grain, result_grain)
    if problem is None and empty_period not in ("gap", "zero"):
        problem = f"empty_period {empty_period!r} is not gap or zero"
    if problem is None and empty_period == "zero" and agg not in ("sum", "count"):
        problem = f"empty_period zero needs agg sum or count, not {agg!r}: the {agg} of no rows is undefined"
    if problem is None and (not x_values or values is None or observed is None or len(values) != len(x_values)):
        problem = "x_values must be non-empty; values must align 1:1 with it and observed_values must list the real aggregates"
    try:
        if problem is None:
            real = Counter(round(float(o), 9) for o in observed or [])
            plotted = Counter(round(float(x), 9) for x in values or [] if x is not None)
            missing = _missing_periods(x_values, grain, result_grain, period_start, period_end)
    except (ValueError, TypeError) as error:
        problem = f"unreadable input: {error}"
    if problem:
        return _res(cid, "error", problem, {"grain": grain, "result_grain": result_grain}, cite)
    assert values is not None and observed is not None
    n_empty = len(x_values) - len(observed)
    gap_rows = sum(v is None for v in values)
    details = {"missing": missing, "gap_rows": gap_rows, "periods_without_data": n_empty}
    if missing:
        return _res(cid, "fail", f"{len(missing)} periods are absent from the series instead of shown as gaps", details, cite)
    expect = real + Counter({0.0: n_empty}) if empty_period == "zero" else real
    if plotted != expect:
        message = "plotted values are not exactly the observed aggregates (filled, dropped or duplicated)"
        return _res(cid, "fail", message, details, cite)
    if gap_rows != (0 if empty_period == "zero" else n_empty):
        return _res(cid, "fail", "gap rows do not equal the periods without data", details, cite)
    return _res(cid, "pass", "every period is present; gaps are empty rows", details, cite)


def _missing_periods(x_values: list[Any], grain: str, result_grain: str, start: str | None, end: str | None) -> list[str]:
    if result_grain == "ordinal":                                  # month-of-year keys: whole numbers
        lo_m, hi_m = int(min(x_values)), int(max(x_values))
        if start or end:
            lo_p = pd.Period(start, freq="M") if start else None
            hi_p = pd.Period(end, freq="M") if end else None
            if lo_p is not None and hi_p is not None and (lo_p.year != hi_p.year or hi_p < lo_p):
                raise ValueError("month names carry no year: the range must lie within one calendar year")
            lo_m, hi_m = lo_p.month if lo_p is not None else lo_m, hi_p.month if hi_p is not None else hi_m
        have = {int(k) for k in x_values}
        outside = [f"outside range: {k}" for k in sorted(have) if not lo_m <= k <= hi_m]
        return [str(k) for k in range(lo_m, hi_m + 1) if k not in have] + outside
    freq = _FREQ[grain]
    periods = sorted(pd.Period(x, freq=freq) for x in x_values)
    lo = pd.Period(start, freq=freq) if start else periods[0]
    hi = pd.Period(end, freq=freq) if end else periods[-1]
    have = set(periods)
    expected = pd.period_range(lo, hi, freq=freq)
    outside = [_label(p, grain) for p in have - set(expected)]
    return [_label(p, grain) for p in expected if p not in have] + [f"outside range: {o}" for o in sorted(outside)]


def check_alt_text(report_md: str) -> dict[str, Any]:
    """report.md carries an `Alt text:` line of at least one real sentence (WCAG 2.1 SC 1.1.1)."""
    cid, cite = "viz.alt_text_present", "W3C WCAG 2.1 SC 1.1.1 Non-text Content"
    m = re.search(r"(?im)^alt text:\s*(.+)$", report_md)
    words = len(m.group(1).split()) if m else 0
    if words < 6:
        return _res(cid, "fail", "report.md has no `Alt text:` line of at least six words", {"words": words}, cite)
    return _res(cid, "pass", "alt text present", {"words": words}, cite)


def _n_finite(data: Any, x: str | None) -> int:
    """Usable x values: numeric and finite (a text such as 'n/a' coerces to NaN and an inf is not a value to bin)."""
    return int(np.isfinite(pd.to_numeric(pd.DataFrame(data)[x], errors="coerce")).sum())


def _cut_deviation(chosen: str, data: Any, x: str | None) -> str | None:
    """``strip_below_30_nonmissing`` when the table chose a histogram on ``profile.n_rows`` but under 30 values are usable."""
    if chosen not in ("histogram", "strip"):
        return None
    expected = "strip" if _n_finite(data, x) < 30 else "histogram"
    if expected == chosen:
        return None
    return f"{expected}_{'below' if expected == 'strip' else 'from'}_30_nonmissing"


def check_chart_matches_choice(chart_used: str | None, chosen: str, data: Any = None, x: str | None = None) -> dict[str, Any]:
    """The drawn chart is the one the decision table chose.

    For a distribution the table cuts at 30 rows of ``profile.n_rows``, which counts rows with a missing x; the cut is applied to
    the finite x counted here from the dataset (strip below 30, histogram from 30), never to a number the executor reports.
    When that departs from the chosen chart the result is still a pass, with ``details["deviation"]``;
    ``viz.limitations_present`` then requires a bullet that names the deviation.
    """
    cid, cite = "viz.chart_matches_choice", "decision table skills/viz.charts/tables/chart_choice.csv (MethodChoice out.chart)"
    expected = chosen
    if chosen in ("histogram", "strip"):
        try:
            n_x = _n_finite(data, x)
        except (ValueError, TypeError, KeyError):
            return _res(cid, "error", "the dataset and x column are needed to apply the 30-row cut of a distribution", {}, cite)
        expected = "strip" if n_x < 30 else "histogram"
    details: dict[str, Any] = {"chart_used": chart_used, "chosen": chosen, "expected": expected}
    if chosen in ("histogram", "strip") and expected != chosen:     # the table decided on profile.n_rows: record the departure
        details["deviation"] = _cut_deviation(chosen, data, x)
    if chart_used != expected:
        return _res(cid, "fail", f"the figure is a {chart_used!r} but the table chose {expected!r}", details, cite)
    return _res(cid, "pass", "the drawn chart is the chosen chart", details, cite)


_OFFSET = re.compile(r"(?:[Zz]|(?<=:\d\d)[+-]\d{2}|[+-]\d{2}:?\d{2})$")


def _local_dates(col: pd.Series) -> pd.Series:
    """Strict ISO8601; a trailing offset (Z, +hh:mm) is dropped and the local wall-clock time it was written in is kept."""
    return pd.to_datetime(col.astype(str).str.strip().str.replace(_OFFSET, "", regex=True), format="ISO8601")


def _agg_key(series: pd.Series, grain: str | None) -> pd.Series:
    if grain == "ordinal":                                         # month names without a year -> month number
        def one(x: Any) -> int:
            if isinstance(x, int | float) and not isinstance(x, bool):
                return int(x)
            return _MONTHS[str(x).strip().lower()[:3]]
        return series.map(one)
    if grain is None:
        return series.map(_k)
    return _local_dates(series).dt.to_period(_FREQ[grain]).map(lambda p: _label(p, grain))


def _isclose(a: float, b: float) -> bool:
    return math.isclose(float(a), float(b), rel_tol=1e-9, abs_tol=1e-9)


def check_chart_data_matches_source(data: Any, chart_data: Any, x: str, y: str | None, agg: str, grain: str | None,
                                    n_excluded: int = 0, empty_period: str = "gap",
                                    result_grain: str | None = None) -> dict[str, Any]:
    """Recompute the plotted aggregates from the dataset and require chart_data to equal them (to 1e-9).

    Only rows with a missing x (or a missing y, unless ``agg`` is count) may be excluded, and ``n_excluded`` must say how many.
    ``grain`` is the args time grain (None for categories) and ``result_grain`` the executor's (``ordinal`` for month names).
    ``chart_data`` keeps one row per period or category (empty periods as null values); a last row ``Other (k categories)`` may
    hold the sum or count of the k categories not listed, all of them no larger than the smallest listed one.
    """
    cid, cite = "viz.chart_data_matches_source", "every number in a deliverable traces to a cell (SPEC); pandas.DataFrame.groupby"
    try:
        df, cd = pd.DataFrame(data), pd.DataFrame(chart_data)
        if grain is not None:                                      # a trend: the args grain and the executor's must agree
            problem = _grain_error(grain, result_grain)
            if problem:
                raise ValueError(problem)
            grain = "ordinal" if result_grain == "ordinal" else grain
        if agg not in ("sum", "mean", "median", "count") or empty_period not in ("gap", "zero"):
            raise ValueError(f"agg {agg!r} or empty_period {empty_period!r} is not allowed")
        if empty_period == "zero" and agg not in ("sum", "count"):
            raise ValueError(f"empty_period zero needs agg sum or count: the {agg} of no rows is undefined")
        if not {"key", "value", "n_rows"} <= set(cd.columns):
            raise ValueError("chart_data needs the columns key, value and n_rows")
        if x not in df.columns or (agg != "count" and y not in df.columns):
            raise ValueError("the dataset lacks the x or y column (a y column is needed unless agg is count)")
        used = df[df[x].notna()]
        if agg != "count":
            used = used[used[y].notna()]
        keys = _agg_key(used[x], grain)
        groups = used.groupby(keys)
        sizes = groups.size()
        agged = sizes if agg == "count" else groups[y].agg(agg)
    except (ValueError, TypeError, KeyError) as error:
        return _res(cid, "error", f"unreadable input: {error}", {}, cite)
    expected = {str(k): (float(agged[k]), int(sizes[k])) for k in agged.index}
    problems: list[str] = []
    excluded = len(df) - len(used)
    if n_excluded != excluded:
        problems.append(f"result says {n_excluded} rows were excluded but {excluded} have a missing x or y; no other exclusion")
    if grain == "ordinal" and any(n > 1 for _, n in expected.values()):
        problems.append("month names repeat across years (several rows per month name): ask the owner for the year")
    other, shown = None, None
    label = cd.iloc[-1].get("label") if len(cd) else None
    if isinstance(label, str) and (_OTHER.match(label) or _NOT_SHOWN.match(label)):
        other, cd = cd.iloc[-1], cd.iloc[:-1]
        shown = _NOT_SHOWN.match(label)
    cd_keys = [_k(k) for k in cd["key"]]
    if len(set(cd_keys)) != len(cd_keys):
        problems.append("a key appears twice in chart_data")
    for k, value, n in zip(cd_keys, cd["value"], cd["n_rows"], strict=True):
        if k in expected:
            if pd.isna(value) or not _isclose(value, expected[k][0]):
                problems.append(f"{k}: chart_data {value} != recomputed {expected[k][0]}")
            elif pd.isna(n) or int(n) != expected[k][1]:
                problems.append(f"{k}: n_rows {n} != {expected[k][1]}")
        elif not (pd.isna(value) or (empty_period == "zero" and agg in ("sum", "count") and value == 0)):
            problems.append(f"{k}: a value {value} for a period or category with no data")
    rest = {k: expected[k] for k in expected if k not in set(cd_keys)}
    if other is None and rest:
        problems.append(f"{len(rest)} categories or periods with data are missing from chart_data, e.g. {sorted(rest)[:3]}")
    if other is not None:
        listed = [expected[k][0] for k in cd_keys if k in expected]
        k_other = int((shown or _OTHER.match(other["label"])).group(1))
        name = "Not shown" if shown else "Other"
        if (agg in ("mean", "median")) != (shown is not None) or len(rest) != k_other or not rest:
            problems.append(f"{name} needs agg {'mean or median' if shown else 'sum or count'} and exactly the {len(rest)} "
                            "unlisted categories")
        elif int(other["n_rows"]) != sum(n for _, n in rest.values()) or (
                pd.notna(other["value"]) if shown else not _isclose(other["value"], sum(v for v, _ in rest.values()))):
            problems.append(f"the {name} row is not " + ("a null value with the rows of the unlisted categories" if shown
                                                         else "the total of the unlisted categories"))
        elif listed and max(v for v, _ in rest.values()) > min(listed):
            problems.append("a category left out is larger than a listed one")
    n_used = int(pd.to_numeric(pd.concat([cd["n_rows"], pd.Series([other["n_rows"]] if other is not None else [], dtype=float)]),
                                errors="coerce").fillna(0).sum())
    if n_used + n_excluded != len(df):
        problems.append(f"rows used {n_used} + excluded {n_excluded} != dataset rows {len(df)}")
    details = {"problems": problems[:10], "n_problems": len(problems)}
    if problems:
        return _res(cid, "fail", f"chart_data does not match the dataset: {problems[0]}", details, cite)
    return _res(cid, "pass", "chart_data equals the aggregates recomputed from the dataset", details, cite)


def check_composition_nonnegative(chart_data: Any, question_kind: str) -> dict[str, Any]:
    """A composition (shares of a whole) has no negative part."""
    cid, cite = "viz.composition_nonnegative", "Wilke 2019 Fundamentals of Data Visualization ch. 10"
    if question_kind != "composition":
        return _res(cid, "pass", "not a composition", {"question_kind": question_kind}, cite)
    negative = [str(k) for k, val in zip(pd.DataFrame(chart_data)["key"], pd.DataFrame(chart_data)["value"], strict=True)
                if pd.notna(val) and val < 0]
    if negative:
        return _res(cid, "fail", f"{len(negative)} negative parts in a composition", {"negative": negative[:10]}, cite)
    return _res(cid, "pass", "no negative part", {"negative": []}, cite)


def check_marks_readable(chart_used: str | None, chart_data: Any) -> dict[str, Any]:
    """A bar chart has at most 30 marks (top 29 plus an `Other` or `Not shown (k categories)` row); a pie has 2 to 5 slices."""
    cid, cite = "viz.marks_readable", "Few 2012 Show Me the Numbers (top N plus Other); Wilke 2019 ch. 6"
    n = len(pd.DataFrame(chart_data))
    if chart_used in ("bar", "hbar") and n > MAX_BAR_MARKS:
        return _res(cid, "fail", f"{n} bars are unreadable: keep the top 29 and add an Other bucket", {"n_points": n}, cite)
    if chart_used == "pie" and not 2 <= n <= 5:
        return _res(cid, "fail", f"a pie of {n} slices: the table keeps a pie only for 2 to 5", {"n_points": n},
                    "Cleveland & McGill 1984 JASA 79(387):531-554")
    return _res(cid, "pass", "the marks are few enough to read", {"n_points": n}, cite)


def fd_bins(x: Any, cap: int = 100) -> tuple[int, str]:
    """Histogram bin count and the rule used: ``fd``, ``sturges_iqr0`` (IQR is 0), ``fd_capped`` or ``constant``.

    Computed before any edges are built: numpy's ``bins='fd'`` gives one bin when the IQR is 0 and tens of millions when a
    heavy tail meets a small IQR. Freedman & Diaconis 1981; Wand 1997 Am. Stat. 51(1):59-64.
    """
    x = np.asarray(x, dtype=float)
    x = x[np.isfinite(x)]
    if x.size == 0:
        raise ValueError("no finite values to bin")
    cap = min(cap, x.size)                                         # never more bins than values
    rng = float(x.max() - x.min())
    if rng == 0:
        return 1, "constant"
    iqr = float(np.subtract(*np.percentile(x, [75, 25])))
    if iqr == 0:
        return int(np.ceil(np.log2(x.size) + 1)), "sturges_iqr0"
    bins = math.ceil(rng / (2 * iqr * x.size ** (-1 / 3)))
    return (cap, "fd_capped") if bins > cap else (bins, "fd")


def check_result_matches_chart_data(x_values: list[Any], values: list[Any], chart_data: Any) -> dict[str, Any]:
    """``result.json`` ``x_values`` and ``values`` equal ``chart_data.csv`` ``key`` and ``value``, row for row and in order.

    The trend checks read result.json; this ties it to the file the figure is drawn from, so a dropped empty period or a
    reordered month cannot hide behind a correct result.json. Null equals an empty value; numbers match to 1e-9.
    """
    cid, cite = "viz.result_matches_chart_data", "every number in a deliverable traces to a cell (SPEC)"
    try:
        cd = pd.DataFrame(chart_data)
        if not {"key", "value"} <= set(cd.columns) or x_values is None or values is None:
            raise ValueError("chart_data needs key and value, and result.json x_values and values")
        keys, want = [_k(k) for k in cd["key"]], [_k(x) for x in x_values]
    except (ValueError, TypeError) as error:
        return _res(cid, "error", f"unreadable input: {error}", {}, cite)
    if keys != want:
        return _res(cid, "fail", "result.json x_values differ from chart_data.csv keys (rows or order)",
                    {"chart_data_keys": keys[:12], "x_values": want[:12]}, cite)
    if len(values) != len(keys):
        return _res(cid, "fail", f"result.json has {len(values)} values for {len(keys)} chart_data rows", {}, cite)
    def differs(a: Any, b: Any) -> bool:
        b_null = b is None or (isinstance(b, float) and math.isnan(b))
        return bool(pd.isna(a)) != b_null or (not b_null and not _isclose(a, b))
    bad = [k for k, a, b in zip(keys, cd["value"], values, strict=True) if differs(a, b)]
    if bad:
        return _res(cid, "fail", f"{len(bad)} values differ between result.json and chart_data.csv, e.g. {bad[:3]}",
                    {"differ": bad[:10]}, cite)
    return _res(cid, "pass", "result.json x_values and values equal chart_data.csv row for row", {"rows": len(keys)}, cite)


def check_histogram_matches_source(data: Any, x: str, chart_data: Any, n_excluded: int = 0) -> dict[str, Any]:
    """A distribution's chart_data recounted from the dataset: no value is dropped or double counted.

    With 30 or more non-missing x, ``chart_data`` is a histogram: the columns ``bin_left`` and ``bin_right`` give contiguous bins
    (the last one closed on the right, as numpy does), ``n_rows`` equals the recounted rows of each bin, and the bin count and
    the edges are those of ``fd_bins`` over [min, max] (Freedman & Diaconis 1981; numpy.histogram_bin_edges). Below 30 it is a
    strip: ``value`` holds the sorted values, one row each. Only rows with a missing or non-finite x may be excluded, and
    ``n_excluded`` says how many.
    """
    cid, cite = "viz.histogram_matches_source", "every number in a deliverable traces to a cell (SPEC); numpy.histogram"
    try:
        df, cd = pd.DataFrame(data), pd.DataFrame(chart_data)
        if x not in df.columns or "n_rows" not in cd.columns:
            raise ValueError("the dataset lacks the x column, or chart_data lacks n_rows")
        vals = pd.to_numeric(df[x], errors="coerce")
        used = vals[np.isfinite(vals)]
        strip = _n_finite(df, x) < 30
        if not strip and not {"bin_left", "bin_right"} <= set(cd.columns):
            raise ValueError("a histogram's chart_data needs the columns bin_left and bin_right")
        num = {c: pd.to_numeric(cd[c], errors="coerce") for c in ("n_rows", "bin_left", "bin_right", "value")
               if c in cd.columns and (c in ("n_rows", "value") or not strip)}
        bad = [c for c, col in num.items() if col.isna().any()]
        if bad:
            raise ValueError(f"chart_data has a blank or non-numeric cell in {bad}")
        n_rows = num["n_rows"]
    except (ValueError, TypeError, KeyError) as error:
        return _res(cid, "error", f"unreadable input: {error}", {}, cite)
    problems: list[str] = []
    if len(df) - len(used) != n_excluded:
        problems.append(f"result says {n_excluded} rows were excluded but {len(df) - len(used)} have a missing or non-finite x")
    if strip:
        if int(n_rows.sum()) + n_excluded != len(df):
            problems.append(f"strip rows {int(n_rows.sum())} + excluded {n_excluded} != dataset rows {len(df)}")
        elif "value" in cd.columns:
            got, want = np.sort(num["value"].to_numpy()), np.sort(used.to_numpy())
            if got.shape != want.shape or not np.allclose(got, want):
                problems.append("the strip values are not the dataset's values")
    else:
        left, right = num["bin_left"], num["bin_right"]
        if len(cd) == 0 or not (np.all(np.diff(left.to_numpy()) > 0) and np.allclose(left.to_numpy()[1:], right.to_numpy()[:-1])
                                and np.all(right.to_numpy() > left.to_numpy())):
            problems.append("the bins are not contiguous and increasing")
        else:
            counts, _ = np.histogram(used, bins=np.r_[left.to_numpy(), right.iloc[-1]])
            if counts.sum() != len(used):
                problems.append(f"the bins cover {int(counts.sum())} of {len(used)} values")
            elif list(counts) != [int(n) for n in n_rows]:
                problems.append("a bin's n_rows differs from the rows recounted from the dataset")
            n_bins, rule = fd_bins(used.to_numpy())                # the bin rule (SKILL section 2): count, edges over [min, max]
            lo, hi = float(used.min()), float(used.max())
            edges = np.r_[left.to_numpy(), right.iloc[-1]]
            if rule == "constant":
                edges_ok = left.iloc[0] <= lo and right.iloc[-1] >= hi
            else:                                                  # equal-width edges over [min, max], not only the outer two
                want = np.histogram_bin_edges(used.to_numpy(), bins=n_bins)
                edges_ok = edges.size == want.size and np.allclose(edges, want, rtol=1e-9, atol=1e-9)
            if "value" not in cd.columns or not np.allclose(num["value"].to_numpy(float), n_rows.to_numpy(float)):
                problems.append("a bin's value (the plotted height) differs from its n_rows (the recounted count)")
            if len(cd) != n_bins or not edges_ok:
                problems.append(f"{len(cd)} bins on [{left.iloc[0]}, {right.iloc[-1]}]; {rule} gives {n_bins} on [{lo}, {hi}]")
    if problems:
        return _res(cid, "fail", problems[0], {"problems": problems[:10]}, cite)
    return _res(cid, "pass", "chart_data equals the distribution recounted from the dataset", {"n_values": len(used)}, cite)


def partial_periods(data: Any, x: str, grain: str) -> list[str]:
    """The first or last period that the data's min and max date do not fully cover, as sorted period labels.

    The reference implementation: the M5 check applies it to the collected chart_data; the executor re-implements the rule in its
    cell with numpy and pandas (SKILL section 2 step 4). Timestamps are normalised to dates;
    an offset
    (Z, +hh, +hh:mm) is dropped and the local wall-clock date is used (never shifted to UTC), so a DST change is harmless.
    Only a series finer than its grain (some period holds more than one distinct date) can be partial. A period is partial when
    its uncovered days at that end are at least the 95th percentile of the gaps between the data's distinct dates. House
    heuristic, not a published rule: for Poisson arrivals the time from the last event to a complete period's end is exponential
    (memorylessness; Ross, Introduction to Probability Models, ch. 5), so a median threshold flags half of all complete periods;
    the q95 threshold does about 5% per end. Business-day and payroll calendars stay clear.
    Limitations: very sparse data (mean gap
    about a week or more), or a series too short to show its calendar (one week of business days), cannot be resolved; a real
    cut may go unflagged, or a complete edge period may be flagged. Formats other than strict ISO8601 raise ValueError.
    Raises ValueError, TypeError or KeyError on an unreadable input.
    """
    s = _local_dates(pd.DataFrame(data)[x].dropna())
    if s.empty:
        raise ValueError("no dated rows")
    p = s.dt.to_period(_FREQ[grain])
    s = s.dt.normalize()
    if s.groupby(p).nunique().max() <= 1:
        return []
    gaps = np.diff(np.unique(s.to_numpy())).astype("timedelta64[D]").astype(int)
    step = float(np.percentile(gaps, 95))
    lo, hi = p.min(), p.max()
    out = []
    if (s.min() - lo.start_time).days >= step:                     # the previous observation would have fallen inside the period
        out.append(_label(lo, grain))
    if (hi.end_time.normalize() - s.max()).days >= step:
        out.append(_label(hi, grain))
    return sorted(set(out))


_expected_partial = partial_periods


def check_partial_periods(data: Any, x: str, grain: str, result_grain: str | None, partial_periods: list[str] | None,
                          report_md: str) -> dict[str, Any]:
    """A first or last period that the data's min and max timestamp do not fully cover is listed and marked in the report.

    Recomputed from the dataset: only a series finer than its grain (some period holds more than one distinct date) can be
    partial. Month names without a year (``ordinal``) carry no dates, so nothing is recomputed.
    """
    cid, cite = "viz.partial_periods_marked", "skills/viz.charts/SKILL.md section 2 step 4 (a partial period plots as a drop)"
    problem = _grain_error(grain, result_grain)
    if problem:
        return _res(cid, "error", problem, {"grain": grain, "result_grain": result_grain}, cite)
    if result_grain == "ordinal":
        return _res(cid, "pass", "month names carry no dates", {}, cite)
    try:
        want = _expected_partial(data, x, grain)      # the parameter below shadows the public name
    except (ValueError, TypeError, KeyError) as error:
        return _res(cid, "error", f"unreadable input: {error}", {}, cite)
    got = sorted(set(partial_periods or []))
    if got != want:
        return _res(cid, "fail", f"partial periods {got} != recomputed {want}", {"expected": want}, cite)
    if any(e not in report_md for e in want):
        return _res(cid, "fail", "report.md does not name the partial period", {"expected": want}, cite)
    return _res(cid, "pass", "partial periods recomputed and marked", {"expected": want}, cite)


def check_pairs_match_source(data: Any, x: str, y: str, chart_used: str | None, chart_data: Any,
                             n_excluded: int = 0) -> dict[str, Any]:
    """A scatter's chart_data holds every complete (x, y) pair of the dataset: none dropped, added or altered.

    Layout: a ``scatter`` has one row per pair (``key`` = x, ``value`` = y, ``n_rows`` 1); a ``hexbin`` one row per bin
    (``key`` = bin id, ``value`` = ``n_rows`` = the count). For a hexbin only the total of the counts (equal to the complete
    pairs), whole non-negative counts and ``value`` = ``n_rows`` are checked; per-cell counts are NOT recounted. A blank or
    non-numeric hexbin count is an error. Only rows with a missing or non-finite x or y may be excluded.
    """
    cid, cite = "viz.pairs_match_source", "every number traces to a cell (SPEC); Weissgerber et al. 2015 PLoS Biol 13(4):e1002128"
    try:
        df, cd = pd.DataFrame(data), pd.DataFrame(chart_data)
        xy = df[[x, y]].apply(pd.to_numeric, errors="coerce")
        ok = xy[np.isfinite(xy).all(axis=1)]
        if chart_used not in ("scatter", "hexbin"):
            raise ValueError(f"chart_used {chart_used!r} is not a scatter or a hexbin")
        if chart_used == "scatter":
            got = Counter(zip(np.round(cd["key"].astype(float), 9), np.round(cd["value"].astype(float), 9), strict=True))
        else:
            n = pd.to_numeric(cd["n_rows"], errors="coerce")
            val = pd.to_numeric(cd["value"], errors="coerce") if "value" in cd.columns else None
            if n.isna().any() or (val is not None and val.isna().any()):
                raise ValueError("a hexbin count is blank or non-numeric")
            n_bin = int(n.sum())
            height_ok = val is not None and np.allclose(val.to_numpy(float), n.to_numpy(float))
    except (ValueError, TypeError, KeyError) as error:
        return _res(cid, "error", f"unreadable input: {error}", {}, cite)
    problems: list[str] = []
    if len(df) - len(ok) != n_excluded:
        problems.append(f"n_excluded {n_excluded} != {len(df) - len(ok)} rows with a missing or non-finite x or y")
    if chart_used == "scatter":
        if got != Counter(zip(np.round(ok[x], 9), np.round(ok[y], 9), strict=True)):
            problems.append("the plotted pairs are not the dataset's complete pairs (dropped, added or altered)")
    elif (n < 0).any() or not np.allclose(n, np.round(n)):
        problems.append("a hexbin count is negative or not a whole number")
    elif n_bin != len(ok):
        problems.append(f"hexbin counts {n_bin} != {len(ok)} complete pairs")
    elif not height_ok:
        problems.append("a hexbin's value (the plotted count) differs from its n_rows")
    if problems:
        return _res(cid, "fail", problems[0], {"problems": problems}, cite)
    if chart_used == "hexbin":
        return _res(cid, "pass", "complete-pair total and value = n_rows match; per-cell counts are not recounted",
                    {"n": len(ok)}, cite)
    return _res(cid, "pass", "every complete pair is plotted", {"n": len(ok)}, cite)


_ORDERS = ("chronological", "value_desc", "value_asc", "bins_fd", "none")


def check_order_matches_choice(chart_data: Any, order: str) -> dict[str, Any]:
    """The marks are in the order the table chose: ``value_desc`` or ``value_asc`` for sorted marks.

    A last ``Other (k categories)`` or ``Not shown (k categories)`` row is not ranked and must be last; empty values are skipped.
    Chronological order is ``viz.x_chronological``'s (through ``viz.result_matches_chart_data``); the other orders pass.
    """
    cid, cite = "viz.order_matches_choice", "decision table out.order; Wilke 2019 Fundamentals of Data Visualization ch. 6"
    if order not in _ORDERS:
        return _res(cid, "error", f"order {order!r} is not one of {list(_ORDERS)}", {"order": order}, cite)
    if order not in ("value_desc", "value_asc"):
        return _res(cid, "pass", f"order {order} is not a value order", {"order": order}, cite)
    try:
        cd = pd.DataFrame(chart_data)
        labels = [str(label) for label in cd["label"]] if "label" in cd.columns else [str(k) for k in cd["key"]]
        vals = pd.to_numeric(cd["value"], errors="coerce").to_list()
    except (ValueError, TypeError, KeyError) as error:
        return _res(cid, "error", f"unreadable input: {error}", {}, cite)
    rest = [bool(_OTHER.match(s) or _NOT_SHOWN.match(s)) for s in labels]
    if any(rest[:-1]):
        return _res(cid, "fail", "an Other or Not shown row is not the last row", {"order": order}, cite)
    ranked = [val for val, r in zip(vals, rest, strict=True) if not r and not pd.isna(val)]
    wrong = sum(1 for a, b in zip(ranked, ranked[1:], strict=False) if (b > a if order == "value_desc" else b < a))
    if wrong:
        return _res(cid, "fail", f"{wrong} adjacent marks are out of {order} order", {"order": order, "violations": wrong}, cite)
    return _res(cid, "pass", f"the marks are in {order} order", {"order": order, "violations": 0}, cite)


def check_limitations_present(report_md: str, chosen: str | None = None, data: Any = None, x: str | None = None,
                              question_kind: str | None = None, agg: str | None = None,
                              chart_data: Any = None) -> dict[str, Any]:
    """report.md has an "Assumptions and limitations" section of at least four filled bullets, one of them `Descriptive only`.

    The section is the publisher's (M4b Revision 31 F9 item 3, artifacts/publisher.py): a line that is exactly
    ``## Assumptions and limitations``, and a line starting ``Unit of analysis:`` before the next level-2 heading (every viz.chart
    plan has a profile step, so the publisher always wants it). The bullets are read up to the next heading of any level.

    Three more bullets are required when they apply. A ``deviation`` of the drawn chart from the table's choice (the 30-value cut
    on the finite x, see ``check_chart_matches_choice``) must be named. A mean or median chart of a trend, comparison or
    composition must state its smallest group, ``n = <min n_rows>`` or ``smallest group ... <n>`` (Weissgerber et al. 2015);
    digit-group separators are ignored. A ``hexbin`` must say that per-cell counts are not recounted.
    """
    cid = "viz.limitations_present"
    cite = "skills/viz.charts/SKILL.md section 2 step 7 (limitations are rendered from result.json, never empty)"
    m = re.search(r"(?ms)^## Assumptions and limitations[ 	]*$(.*?)(?=^#{1,6}\s|\Z)", report_md)
    if not m:
        return _res(cid, "fail", "report.md has no line that is exactly '## Assumptions and limitations'", {}, cite)
    section = re.split(r"(?m)^## ", report_md[m.start(1):], maxsplit=1)[0]
    if not re.search(r"(?m)^[ 	]*Unit of analysis:", section):
        return _res(cid, "fail", "the limitations section has no 'Unit of analysis:' line", {}, cite)
    bullets = [b.strip() for b in re.findall(r"(?m)^[ 	]*[-*][ 	]*(.*)$", m.group(1))]
    empty = [b for b in bullets if not re.search(r"[A-Za-z0-9]", b) or re.search(r":\s*([.;]|$)", b) or "{{" in b]
    details = {"bullets": len(bullets), "empty": empty[:5]}
    if len(bullets) < 4:
        return _res(cid, "fail", f"the limitations section has {len(bullets)} bullets, at least 4 are needed", details, cite)
    if empty:
        return _res(cid, "fail", f"{len(empty)} limitation bullets are empty (write `none` for an empty list)", details, cite)
    if "descriptive only" not in m.group(1).lower():
        return _res(cid, "fail", "no bullet says 'Descriptive only'", details, cite)
    try:
        deviation = _cut_deviation(chosen, data, x) if chosen and data is not None else None
        n_min = None
        if agg in ("mean", "median") and question_kind in ("trend", "comparison", "composition"):
            cd = pd.DataFrame(chart_data)
            n_min = int(pd.to_numeric(cd.loc[cd["value"].notna(), "n_rows"], errors="coerce").min())
    except (ValueError, TypeError, KeyError) as error:
        return _res(cid, "error", f"unreadable input: {error}", details, cite)
    if deviation and deviation not in m.group(1):
        return _res(cid, "fail", f"a bullet must name the deviation from the table's choice: {deviation}", details, cite)
    if chosen == "hexbin" and "per-cell" not in m.group(1).lower():
        return _res(cid, "fail", "a hexbin must state that per-cell counts are not recounted", details, cite)
    text = re.sub(r"(?<=\d)[,   ](?=\d{3}\b)", "", m.group(1))
    tail = r"(?!\d|[.,]\d)"
    if n_min is not None and not re.search(rf"\bn\s*=\s*{n_min}{tail}|smallest group[^\n]*\b{n_min}{tail}", text, re.I):
        return _res(cid, "fail", f"a mean or median chart must state the smallest group size (n = {n_min})", details, cite)
    return _res(cid, "pass", "the limitations are present and filled", details, cite)
