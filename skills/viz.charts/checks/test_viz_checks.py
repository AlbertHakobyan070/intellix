"""The viz.charts checks: pure functions over the rows and numbers the executor writes to result.json.

Each trap golden under cookbooks/viz/goldens is reported ``unprovable_until:M5-2`` by ``dsa cookbook test``, so the traps are
proved here: the check functions run on the golden-shaped inputs an executor would write, and the failing shapes must fail.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))

import viz_checks as v  # noqa: E402

MONTHS = [f"2025-{m:02d}" for m in range(1, 13)]
SALES = [100.0 * m for m in range(1, 13)]


def _gaps(x, values, observed, grain="month", result_grain="month", **kw):
    return v.check_gaps_kept(x, grain, values, observed, result_grain, **kw)


# --- bar baseline (defect 3) ---------------------------------------------------------------------------------------------

def test_bar_baseline_zero_passes_fails_and_skips_lines():
    assert v.check_bar_baseline("bar", 0.0, 9480.0)["status"] == "pass"
    assert v.check_bar_baseline("hbar", 0, 150)["status"] == "pass"
    bad = v.check_bar_baseline("bar", 8000.0, 9500.0)
    assert bad["status"] == "fail" and bad["details"]["value_axis_min"] == 8000.0
    assert v.check_bar_baseline("line", 8000.0, 9500.0)["status"] == "pass"       # a line may fit the data
    assert v.check_bar_baseline("pie", None, None)["status"] == "pass"            # a known chart with no value axis
    assert v.check_bar_baseline("bar", None, 10.0)["status"] == "error"


def test_bar_baseline_unknown_or_missing_chart_is_an_error_not_a_pass():
    assert v.check_bar_baseline(None, 9000.0, 9500.0)["status"] == "error"       # the binding key the executor never wrote
    assert v.check_bar_baseline("bra", 9000.0, 9500.0)["status"] == "error"      # a typo


def test_bar_baseline_all_negative_series():
    assert v.check_bar_baseline("bar", -9500.0, -9000.0)["status"] == "fail"     # zero is off the axis (truncated at the top)
    assert v.check_bar_baseline("bar", -9500.0, 0.0)["status"] == "pass"         # set_ylim(top=0): zero on the axis
    assert v.check_bar_baseline("hbar", 0.0, 9480.0)["status"] == "pass"


# --- chronology (defect 5) -----------------------------------------------------------------------------------------------

def test_chronological_order_alphabetical_month_labels_fail():
    assert v.check_chronological(["2025-01", "2025-02", "2025-12"], "month", "month")["status"] == "pass"
    alphabetical = ["2025-04", "2025-08", "2025-12", "2025-01"]               # Apr, Aug, Dec, Jan: the string-sort trap
    bad = v.check_chronological(alphabetical, "month", "month")
    assert bad["status"] == "fail" and bad["details"]["inversions"] == 1
    assert v.check_chronological(["2025-01", "x"], "month", "month")["status"] == "error"


def test_chronological_never_reads_the_clock_for_month_names():
    for names in (["Jan", "Feb", "Mar"], ["Nov", "Dec", "Jan"]):
        assert v.check_chronological(names, "month", "month")["status"] == "error"
        assert v.check_chronological(names, "month", "ordinal")["status"] == "error"
    assert v.check_chronological(["2025Q1", "2025Q2"], "quarter", "quarter")["status"] == "pass"
    assert v.check_chronological(["2025-01-06", "2025-01-13"], "week", "week")["status"] == "pass"


def test_chronological_null_grain_is_an_error_not_a_skip():
    assert v.check_chronological(["Apr", "Aug", "Dec"], "month", None)["status"] == "error"   # month_labels_alphabetical trap
    assert v.check_chronological([1, 2, 3], "month", None)["status"] == "error"


def test_ordinal_month_keys_only_for_a_month_grain():
    assert v.check_chronological([1, 2, 3, 12], "month", "ordinal")["status"] == "pass"
    assert v.check_chronological([4, 8, 12, 2, 1], "month", "ordinal")["status"] == "fail"   # Apr, Aug, Dec, Feb, Jan: text order
    assert v.check_chronological([1, 2, 3], "day", "ordinal")["status"] == "error"
    assert v.check_chronological([1, 2, 3], "month", "month")["status"] == "error"          # ints without 'ordinal'


# --- gaps (defects 4, 9, 10) ---------------------------------------------------------------------------------------------

def test_gaps_kept_and_missing_period():
    full = ["2025-01", "2025-02", "2025-03"]
    assert _gaps(full, [1.0, None, 3.0], [1.0, 3.0])["status"] == "pass"
    missing = _gaps(["2025-01", "2025-03"], [1.0, 3.0], [1.0, 3.0])         # February dropped: the series hides its gap
    assert missing["status"] == "fail" and missing["details"]["missing"] == ["2025-02"]


def test_gaps_forward_fill_and_zero_fill_fail():
    observed = [100.0, 200.0, 300.0, 400.0, 500.0, 600.0, 800.0, 900.0, 1000.0, 1100.0, 1200.0]   # missing_month_gap: no July
    assert _gaps(MONTHS, [100, 200, 300, 400, 500, 600, None, 800, 900, 1000, 1100, 1200][:12], observed[:11])["status"] == "pass"
    ffill = [100, 200, 300, 400, 500, 600, 600, 800, 900, 1000, 1100, 1200]
    assert _gaps(MONTHS, ffill, observed)["status"] == "fail"                # June's value copied into July
    mean_fill = [100, 200, 300, 400, 500, 600, 700, 800, 900, 1000, 1100, 1200]
    assert _gaps(MONTHS, mean_fill, observed)["status"] == "fail"
    with_zero = [0.0, 200.0, 300.0, 400.0, 500.0, 600.0, 0.0, 800.0, 900.0, 1000.0, 1100.0, 1200.0]
    assert _gaps(MONTHS, with_zero, [0.0] + observed[1:])["status"] == "fail"   # a real 0 in January hides the zero fill


def test_gaps_values_and_observed_are_required_and_aligned():
    full = ["2025-01", "2025-02", "2025-03"]
    assert _gaps(full, None, [1.0])["status"] == "error"
    assert _gaps(full, [1.0, 2.0, 3.0], None)["status"] == "error"
    assert _gaps(full, [1.0, 2.0], [1.0, 2.0, 3.0])["status"] == "error"


def test_gaps_rows_must_equal_periods_without_data():
    full = ["2025-01", "2025-02", "2025-03"]
    assert _gaps(full, [1.0, None, None], [1.0, 3.0])["status"] == "fail"     # a real value dropped
    assert _gaps(full, [1.0, 3.0, 3.0], [1.0, 3.0])["status"] == "fail"       # duplicated


def test_gaps_null_or_mismatched_result_grain_is_an_error():
    full = ["2025-01", "2025-02"]
    assert _gaps(full, [1.0, 2.0], [1.0, 2.0], result_grain=None)["status"] == "error"     # no silent skip
    assert _gaps(full, [1.0, 2.0], [1.0, 2.0], result_grain="day")["status"] == "error"
    assert _gaps([1, 2], [1.0, 2.0], [1.0, 2.0], grain="day", result_grain="ordinal")["status"] == "error"


def test_ordinal_gaps():
    assert _gaps([1, 2, 4], [1.0, 2.0, 4.0], [1.0, 2.0, 4.0], result_grain="ordinal")["details"]["missing"] == ["3"]
    assert _gaps([1, 2, 3], [1.0, 2.0, 3.0], [1.0, 2.0, 3.0], result_grain="ordinal")["status"] == "pass"


def test_trailing_and_leading_month_missing_with_an_owner_range():
    jan_nov = MONTHS[:11]
    vals = SALES[:11]
    assert _gaps(jan_nov, vals, vals)["status"] == "pass"                      # without a range, the series is just shorter
    kw = {"period_start": "2025-01-01", "period_end": "2025-12-31"}
    trailing = _gaps(jan_nov, vals, vals, **kw)
    assert trailing["status"] == "fail" and trailing["details"]["missing"] == ["2025-12"]
    assert _gaps(jan_nov + [MONTHS[11]], vals + [None], vals, **kw)["status"] == "pass"        # Dec shown as a gap row
    leading = _gaps(MONTHS[1:], SALES[1:], SALES[1:], **kw)
    assert leading["status"] == "fail" and leading["details"]["missing"] == ["2025-01"]
    outside = _gaps(MONTHS, SALES, SALES, period_start="2025-02-01", period_end="2025-12-31")
    assert outside["status"] == "fail"


def test_empty_period_zero_accepts_a_zero_fill_only_when_set():
    full = ["2025-01", "2025-02", "2025-03"]
    zero_filled = [4.0, 0.0, 5.0]
    assert _gaps(full, zero_filled, [4.0, 5.0], empty_period="zero")["status"] == "pass"          # event counts: a true 0
    assert _gaps(full, zero_filled, [4.0, 5.0])["status"] == "fail"                                # default 'gap'
    assert _gaps(full, [4.0, None, 5.0], [4.0, 5.0], empty_period="zero")["status"] == "fail"     # the zero was owed
    assert _gaps(full, [4.0, None, 5.0], [4.0, 5.0], empty_period="blank")["status"] == "error"


# --- chart matches the choice (defect 6) ---------------------------------------------------------------------------------

def test_chart_matches_choice():
    assert v.check_chart_matches_choice("hbar", "hbar")["status"] == "pass"
    drawn_pie = v.check_chart_matches_choice("pie", "hbar")                  # pie_15_categories: 15-slice pie drawn
    assert drawn_pie["status"] == "fail"
    assert v.check_chart_matches_choice(None, "line")["status"] == "fail"


def test_chart_matches_choice_applies_the_30_row_cut_to_non_missing_x():
    few = pd.DataFrame({"v": [1.0] * 12 + [None] * 388})                    # 400 rows, 12 with x
    many = pd.DataFrame({"v": [1.0] * 400})
    assert v.check_chart_matches_choice("strip", "histogram", data=few, x="v")["status"] == "pass"
    assert v.check_chart_matches_choice("histogram", "histogram", data=few, x="v")["status"] == "fail"
    assert v.check_chart_matches_choice("histogram", "histogram", data=many, x="v")["status"] == "pass"


# --- alt text ------------------------------------------------------------------------------------------------------------

def test_alt_text_needs_a_real_sentence():
    assert v.check_alt_text("# R\n\nAlt text: Line chart of monthly sales rising from January to December.\n")["status"] == "pass"
    assert v.check_alt_text("# R\n\nAlt text:\n")["status"] == "fail"
    assert v.check_alt_text("# R\n\nno alt\n")["status"] == "fail"


# --- data recomputed from the source (defect 7) --------------------------------------------------------------------------

def _orders() -> pd.DataFrame:
    dates = [f"2025-{m:02d}-{d:02d}" for m in range(1, 13) for d in (5, 20)]
    amounts = [650, 450, 700, 500, 750, 550, 800, 600, 850, 650, 900, 700, 950, 750, 1000, 800, 1050, 850, 1100, 900, 1150, 950,
               1200, 1000]
    return pd.DataFrame({"order_date": dates, "amount": amounts})


def _chart_data(values, n_rows=2, keys=MONTHS):
    return pd.DataFrame({"key": keys, "label": keys, "value": values, "n_rows": n_rows})


def _match(data, cd, agg="sum", grain="month", x="order_date", y="amount", **kw):
    return v.check_chart_data_matches_source(data, cd, x, y, agg, grain, result_grain=grain, **kw)


def test_chart_data_matches_source_known_truth():
    cd = _chart_data([1100.0 + 100 * m for m in range(12)])
    assert _match(_orders(), cd, n_excluded=0)["status"] == "pass"


def test_chart_data_with_a_row_silently_dropped_as_an_outlier_fails():
    data = _orders().iloc[:-1]                                                # the executor works on 23 rows ...
    cd = _chart_data([1100.0 + 100 * m for m in range(11)] + [1200.0])         # ... Dec = 1200 and observed = 1200
    assert _match(_orders(), cd, n_excluded=0)["status"] == "fail"            # the source says Dec = 2200
    cd_counts = cd.assign(n_rows=[2] * 11 + [1])
    assert _match(_orders(), cd_counts, n_excluded=1)["status"] == "fail"     # n_excluded claims a row the source still has
    assert _match(data, cd_counts, n_excluded=0)["status"] == "pass"          # consistent only if the source itself lacks the row


def test_chart_data_row_accounting_and_missing_values():
    data = _orders()
    data.loc[3, "amount"] = None                                             # a row with a missing value is a declared exclusion
    cd = _chart_data([1100.0 + 100 * m for m in range(12)])
    cd.loc[1, "value"] = 700.0
    cd.loc[1, "n_rows"] = 1
    assert _match(data, cd, n_excluded=1)["status"] == "pass"
    assert _match(data, cd, n_excluded=0)["status"] == "fail"


def test_chart_data_gap_rows_and_invented_values():
    data = _orders()
    data = data[~data["order_date"].str.startswith("2025-07")]               # July absent
    vals = [1100.0 + 100 * m for m in range(12)]
    gap = _chart_data([None if m == 6 else x for m, x in enumerate(vals)], n_rows=[2] * 6 + [0] + [2] * 5)
    assert _match(data, gap)["status"] == "pass"
    assert _match(data, gap.assign(value=vals))["status"] == "fail"           # a July value invented
    assert _match(data, gap.drop(index=6))["status"] == "pass"                # a dropped empty period is the gaps check's job
    cnt = _chart_data([2.0] * 6 + [0.0] + [2.0] * 5, n_rows=[2] * 6 + [0] + [2] * 5)
    assert _match(data, cnt, agg="count", empty_period="zero")["status"] == "pass"
    assert _match(data, cnt, agg="count")["status"] == "fail"


def test_chart_data_ordinal_month_names_repeated_across_years_fail():
    names = pd.DataFrame({"month": ["Jan", "Feb", "Jan", "Feb"], "sales": [1, 2, 3, 4]})
    cd = pd.DataFrame({"key": [1, 2], "label": ["Jan", "Feb"], "value": [4.0, 6.0], "n_rows": [2, 2]})
    bad = v.check_chart_data_matches_source(names, cd, "month", "sales", "sum", "month", result_grain="ordinal")
    assert bad["status"] == "fail" and "repeat" in bad["message"]
    once = names.iloc[:2]
    cd_once = cd.assign(value=[1.0, 2.0], n_rows=[1, 1])
    ok = v.check_chart_data_matches_source(once, cd_once, "month", "sales", "sum", "month", result_grain="ordinal")
    assert ok["status"] == "pass"


def test_chart_data_categories_with_an_other_bucket():
    ids = [f"C{i:02d}" for i in range(1, 36)]
    data = pd.DataFrame({"customer_id": ids, "amount": [10.0 * i for i in range(1, 36)]})
    top = list(reversed(ids))[:29]
    labels = top + ["Other (6 categories)"]
    values = [10.0 * int(c[1:]) for c in top] + [210.0]
    cd = pd.DataFrame({"key": labels, "label": labels, "value": values, "n_rows": [1] * 29 + [6]})
    assert v.check_chart_data_matches_source(data, cd, "customer_id", "amount", "sum", None)["status"] == "pass"
    assert v.check_chart_data_matches_source(data, cd.assign(value=values[:-1] + [211.0]), "customer_id", "amount", "sum", None)[
        "status"] == "fail"
    assert v.check_chart_data_matches_source(data, cd, "customer_id", "amount", "mean", None)["status"] == "fail"
    assert v.check_chart_data_matches_source(data, cd.iloc[:29], "customer_id", "amount", "sum", None)["status"] == "fail"


# --- composition and readable marks (defect 10) --------------------------------------------------------------------------

def test_composition_nonnegative():
    cd = pd.DataFrame({"key": list("abc"), "value": [100.0, -20.0, 50.0]})
    assert v.check_composition_nonnegative(cd, "composition")["status"] == "fail"
    assert v.check_composition_nonnegative(cd.assign(value=[100.0, 20.0, 50.0]), "composition")["status"] == "pass"
    assert v.check_composition_nonnegative(cd, "comparison")["status"] == "pass"


def test_marks_readable():
    def cd(n, last=None):
        labels = [f"c{i}" for i in range(n)]
        if last:
            labels[-1] = last
        return pd.DataFrame({"key": labels, "label": labels, "value": 1.0, "n_rows": 1})
    assert v.check_marks_readable("hbar", cd(3000))["status"] == "fail"                    # comparison_high_cardinality trap
    assert v.check_marks_readable("hbar", cd(31, "Other (3000 categories)"))["status"] == "fail"
    assert v.check_marks_readable("hbar", cd(30, "Other (2971 categories)"))["status"] == "pass"
    assert v.check_marks_readable("bar", cd(30))["status"] == "pass"
    assert v.check_marks_readable("line", cd(3000))["status"] == "pass"


# --- histogram bins (defect 8) -------------------------------------------------------------------------------------------

def test_fd_bins_iqr_zero_and_heavy_tail():
    zero_inflated = np.array([0.0] * 800 + list(range(1, 201)))
    assert np.histogram_bin_edges(zero_inflated, bins="fd").size == 2                      # numpy: one bin
    assert v.fd_bins(zero_inflated) == (int(np.ceil(np.log2(1000) + 1)), "sturges_iqr0")
    rng = np.random.default_rng(0)
    heavy = np.append(rng.standard_normal(10000), 1e7)
    n, rule = v.fd_bins(heavy)
    assert (n, rule) == (100, "fd_capped")                  # numpy would allocate ~79 million edges
    n, rule = v.fd_bins(rng.standard_normal(1000))
    assert rule == "fd" and 5 < n < 100
    assert v.fd_bins(np.array([3.0, 3.0, np.nan])) == (1, "constant")
    assert v.fd_bins(np.array([1.0, 2.0, np.inf, np.nan, 4.0, 9.0]))[1] in {"fd", "sturges_iqr0"}   # non-finite values ignored


# --- review round 2: result.json tied to chart_data, histogram, pie, order, zero+sum, ordinal range, keys, limitations ----------

def _cd(keys, values, n_rows=1, labels=None):
    keys = list(keys)
    return pd.DataFrame({"key": keys, "label": labels or [str(k) for k in keys], "value": values, "n_rows": n_rows})


def test_result_matches_chart_data_row_for_row():
    x = ["2025-01", "2025-02", "2025-03"]
    cd = _cd(x, [1.0, None, 3.0])
    assert v.check_result_matches_chart_data(x, [1.0, None, 3.0], cd)["status"] == "pass"
    dropped = cd.drop(index=1)                                           # missing_month_gap: the empty period left out of the csv
    assert v.check_result_matches_chart_data(x, [1.0, None, 3.0], dropped)["status"] == "fail"
    reversed_ = cd.iloc[::-1].reset_index(drop=True)                     # months drawn in another order than result.json says
    assert v.check_result_matches_chart_data(x, [1.0, None, 3.0], reversed_)["status"] == "fail"
    assert v.check_result_matches_chart_data(x, [1.0, 2.0, 3.0], cd)["status"] == "fail"
    assert v.check_result_matches_chart_data(x, [1.0, None, 4.0], cd)["status"] == "fail"
    assert v.check_result_matches_chart_data([1, 2], [1.0, 2.0], _cd([1.0, 2.0], [1.0, 2.0]))["status"] == "pass"   # 1 vs 1.0
    assert v.check_result_matches_chart_data(["a"], [1.0], pd.DataFrame({"key": ["a"]}))["status"] == "error"


def test_reversed_chart_data_is_caught_through_result_json():
    months = MONTHS[:3]
    cd = _cd(months[::-1], [3.0, 2.0, 1.0])
    assert v.check_chronological(months, "month", "month")["status"] == "pass"                    # what result.json claims
    assert v.check_result_matches_chart_data(months, [1.0, 2.0, 3.0], cd)["status"] == "fail"     # the tie exposes the lie


def _hist_data(n_zero=70, top=10):
    return pd.DataFrame({"value": [0.0] * n_zero + [float(i) for i in range(1, top + 1)]})


def _hist_cd(df, edges):
    counts, _ = np.histogram(df["value"], bins=edges)
    names = [f"b{i}" for i in range(len(counts))]
    return pd.DataFrame({"key": names, "label": names, "value": counts, "bin_left": edges[:-1], "bin_right": edges[1:],
                         "n_rows": counts})


def test_histogram_matches_source():
    df = _hist_data()
    ok = _hist_cd(df, np.linspace(0, 10, 9))
    assert v.check_histogram_matches_source(df, "value", ok, 0)["status"] == "pass"
    short = _hist_cd(df, np.linspace(0, 8, 9))                            # 9 and 10 fall outside the edges, n_excluded says 0
    bad = v.check_histogram_matches_source(df, "value", short, 0)
    assert bad["status"] == "fail" and "78 of 80" in bad["message"]
    assert v.check_histogram_matches_source(df, "value", ok.assign(n_rows=ok["n_rows"] + 1), 0)["status"] == "fail"
    gap = ok.copy()
    gap.loc[3, "bin_left"] += 0.1                                         # bins must be contiguous
    assert v.check_histogram_matches_source(df, "value", gap, 0)["status"] == "fail"
    assert v.check_histogram_matches_source(df, "value", ok.drop(columns="bin_left"), 0)["status"] == "error"
    with_nan = pd.concat([df, pd.DataFrame({"value": [None, None]})], ignore_index=True)
    assert v.check_histogram_matches_source(with_nan, "value", ok, 2)["status"] == "pass"
    assert v.check_histogram_matches_source(with_nan, "value", ok, 0)["status"] == "fail"


def test_strip_rows_plus_exclusions_equal_the_dataset():
    df = pd.DataFrame({"value": [3.0, 1.0, 2.0, None]})
    cd = _cd(range(3), [1.0, 2.0, 3.0])
    assert v.check_histogram_matches_source(df, "value", cd, 1)["status"] == "pass"
    assert v.check_histogram_matches_source(df, "value", cd.iloc[:2], 1)["status"] == "fail"       # a value dropped
    assert v.check_histogram_matches_source(df, "value", cd, 0)["status"] == "fail"


def test_n_x_nonmissing_comes_from_the_dataset_not_result_json():
    df = pd.DataFrame({"value": [float(i) for i in range(25)] + [None] * 55})                       # 80 rows, 25 with x
    assert v.check_chart_matches_choice("histogram", "histogram", data=df, x="value")["status"] == "fail"
    assert v.check_chart_matches_choice("strip", "histogram", data=df, x="value")["status"] == "pass"
    wide = pd.DataFrame({"value": [float(i) for i in range(80)]})
    assert v.check_chart_matches_choice("histogram", "histogram", data=wide, x="value")["status"] == "pass"
    assert v.check_chart_matches_choice("hbar", "hbar", data=df, x="value")["status"] == "pass"
    assert v.check_chart_matches_choice("strip", "strip")["status"] == "error"                      # cannot recompute the cut


def test_pie_needs_two_to_five_slices():
    def cd(n):
        return _cd([f"r{i}" for i in range(n)], 1.0)
    assert v.check_marks_readable("pie", cd(8))["status"] == "fail"
    assert v.check_marks_readable("pie", cd(1))["status"] == "fail"
    assert v.check_marks_readable("pie", cd(4))["status"] == "pass"
    assert v.check_marks_readable("pie", cd(5))["status"] == "pass"


def test_order_matches_choice():
    desc = _cd(["a", "b", "c"], [3.0, 2.0, 1.0])
    assert v.check_order_matches_choice(desc, "value_desc")["status"] == "pass"
    alpha = _cd(["a", "b", "c"], [1.0, 3.0, 2.0])
    assert v.check_order_matches_choice(alpha, "value_desc")["status"] == "fail"
    other = _cd(["a", "b", "o"], [3.0, 2.0, 9.0], labels=["a", "b", "Other (4 categories)"])
    assert v.check_order_matches_choice(other, "value_desc")["status"] == "pass"                  # Other is last, not ranked
    middle = _cd(["a", "o", "b"], [3.0, 9.0, 2.0], labels=["a", "Other (4 categories)", "b"])
    assert v.check_order_matches_choice(middle, "value_desc")["status"] == "fail"
    assert v.check_order_matches_choice(_cd(range(3), [1.0, 2.0, 2.0]), "value_asc")["status"] == "pass"
    assert v.check_order_matches_choice(_cd(range(3), [2.0, 1.0, 3.0]), "value_asc")["status"] == "fail"
    assert v.check_order_matches_choice(alpha, "chronological")["status"] == "pass"              # x_chronological's job
    assert v.check_order_matches_choice(alpha, "sideways")["status"] == "error"


def test_empty_period_zero_with_sum_is_consistent_across_both_checks():
    data = _orders()
    data = data[~data["order_date"].str.startswith("2025-07")]
    vals = [1100.0 + 100 * m for m in range(12)]
    cd = _chart_data([0.0 if m == 6 else x for m, x in enumerate(vals)], n_rows=[2] * 6 + [0] + [2] * 5)
    assert _match(data, cd, empty_period="zero")["status"] == "pass"
    assert _match(data, cd)["status"] == "fail"                                                  # default gap: a 0 is invented
    obs = [x for m, x in enumerate(vals) if m != 6]
    zeroed = [0.0 if m == 6 else x for m, x in enumerate(vals)]
    assert _gaps(MONTHS, zeroed, obs, empty_period="zero", agg="sum")["status"] == "pass"
    for agg in ("mean", "median"):                          # the mean of no rows is undefined, not 0
        assert _gaps(MONTHS, zeroed, obs, empty_period="zero", agg=agg)["status"] == "error"
        assert _match(data, cd, agg=agg, empty_period="zero")["status"] == "error"


def test_ordinal_month_names_use_the_owner_range():
    x = list(range(1, 12))                                                                       # Jan..Nov written as names
    vals = [float(i) for i in x]
    kw = {"result_grain": "ordinal", "period_start": "2025-01-01", "period_end": "2025-12-31"}
    bad = _gaps(x, vals, vals, **kw)
    assert bad["status"] == "fail" and bad["details"]["missing"] == ["12"]
    assert _gaps(x + [12], vals + [None], vals, **kw)["status"] == "pass"
    assert _gaps(x, vals, vals, result_grain="ordinal")["status"] == "pass"                      # no range: first to last
    assert _gaps(x, vals, vals, **{**kw, "period_end": "2026-02-28"})["status"] == "error"        # crosses a year end
    assert _gaps(x, vals, vals, **{**kw, "period_start": "2024-12-01", "period_end": "2025-01-31"})["status"] == "error"
    assert _gaps(x, vals, vals, **{**kw, "period_start": "2025-03-01"})["status"] == "fail"       # Jan, Feb are outside the range


def test_composition_without_y_column_counts_rows():
    df = pd.DataFrame({"region": ["n", "n", "s", "e", "e", "e"]})
    cd = _cd(["e", "n", "s"], [3.0, 2.0, 1.0], n_rows=[3, 2, 1])
    assert v.check_chart_data_matches_source(df, cd, "region", None, "count", None)["status"] == "pass"
    assert v.check_chart_data_matches_source(df, cd, "region", None, "sum", None)["status"] == "error"   # sum needs a y column


def test_integer_keys_with_a_missing_value_still_match():
    df = pd.DataFrame({"store": [1.0, 2.0, None], "amt": [10, 20, 5]})                             # float: a blank
    cd = _cd([2, 1], [20.0, 10.0], n_rows=[1, 1])
    assert v.check_chart_data_matches_source(df, cd, "store", "amt", "sum", None, n_excluded=1)["status"] == "pass"
    assert v.check_chart_data_matches_source(df, cd.assign(key=[2.0, 1.0]), "store", "amt", "sum", None,
                                             n_excluded=1)["status"] == "pass"


def test_mean_with_many_categories_may_end_in_not_shown():
    ids = [f"C{i:02d}" for i in range(1, 36)]
    data = pd.DataFrame({"customer_id": ids, "amount": [10.0 * i for i in range(1, 36)]})
    top = list(reversed(ids))[:29]
    labels = top + ["Not shown (6 categories)"]
    cd = pd.DataFrame({"key": labels, "label": labels, "value": [10.0 * int(c[1:]) for c in top] + [None],
                       "n_rows": [1] * 29 + [6]})

    def run(frame, agg="mean"):
        return v.check_chart_data_matches_source(data, frame, "customer_id", "amount", agg, None)["status"]
    assert run(cd) == "pass"
    assert run(cd, "sum") == "fail"
    assert run(cd.assign(n_rows=[1] * 29 + [5])) == "fail"
    shown = cd.copy()
    shown.loc[29, "value"] = 5.0                                                                  # never shown
    assert run(shown) == "fail"
    assert v.check_marks_readable("hbar", cd)["status"] == "pass"


GOOD_REPORT = """# R

Alt text: x

## Assumptions and limitations

Unit of analysis: order.

- Rows used 80 of 80; excluded 0: none.
- Each mark is the sum of 2 to 2 rows; the chart does not show spread within a mark.
- Periods with no data: none; partial periods: none; the figure covers 2025-01 to 2025-12.
- Bins: not a histogram.
- Descriptive only: no test was run and the chart shows no cause.
"""


def test_limitations_present():
    assert v.check_limitations_present(GOOD_REPORT)["status"] == "pass"
    assert v.check_limitations_present("# R\n\nAlt text: a b c d e f\n")["status"] == "fail"
    assert v.check_limitations_present(GOOD_REPORT.replace("- Bins: not a histogram.\n", ""))["status"] == "pass"     # 4 bullets
    assert v.check_limitations_present(GOOD_REPORT.replace("excluded 0: none.", "excluded 0: ."))["status"] == "fail"
    assert v.check_limitations_present(GOOD_REPORT.replace("- Bins: not a histogram.", "-  "))["status"] == "fail"
    assert v.check_limitations_present(GOOD_REPORT.replace("Descriptive only", "Nothing more"))["status"] == "fail"
    three = "\n".join(line for line in GOOD_REPORT.splitlines() if "Bins" not in line and "Periods" not in line)
    assert v.check_limitations_present(three)["status"] == "fail"


def test_limitations_present_matches_the_publishers_rule():
    """M4b Revision 31 F9 item 3: the publisher wants exactly `## Assumptions and limitations` and, after a profile step, a
    `Unit of analysis:` line in that section (artifacts/publisher.py), so the check fails what the publisher would flag."""
    assert v.check_limitations_present(GOOD_REPORT.replace("## Assumptions", "### Assumptions"))["status"] == "fail"
    assert v.check_limitations_present(GOOD_REPORT.replace("## Assumptions and", "## assumptions and"))["status"] == "fail"
    no_unit = GOOD_REPORT.replace("Unit of analysis: order.\n", "")
    assert v.check_limitations_present(no_unit)["status"] == "fail"
    elsewhere = no_unit.replace("Alt text: x\n", "Alt text: x\n\nUnit of analysis: order.\n")      # outside the section
    assert v.check_limitations_present(elsewhere)["status"] == "fail"
    assert v.check_limitations_present(GOOD_REPORT.replace("Unit of analysis:", "   Unit of analysis:"))["status"] == "pass"
    assert v.check_limitations_present(GOOD_REPORT + "\n### Notes\n\nnone\n")["status"] == "pass"


def test_the_templates_own_rendering_passes_the_limitations_check():
    template = (Path(__file__).resolve().parents[1] / "templates" / "figure_caption.md").read_text(encoding="utf-8")
    rendered = re.sub(r"\{\{\w+\}\}", "none", template.split("---\n", 2)[2])
    assert v.check_limitations_present(rendered)["status"] == "pass", v.check_limitations_present(rendered)


def test_a_pie_request_without_category_count_asks_one_int_question_at_t1():
    """F9 item 2: a pie for a comparison or a composition needs the count the table reads;
    a trend pie and a composition by mean or median do not."""
    from ds_agents import cli_cookbook as cc
    from ds_agents.plan.catalogue import load_catalogue
    from ds_agents.plan.compiler import NeedsAnswers, compile_plan

    root = Path(__file__).resolve().parents[3]
    cat = load_catalogue(root)
    context = cc._context()
    snapshot = cc._snapshot(context)
    cookbook, goldens = cc.load_goldens(root, cat, "viz.chart")
    by_name = {g.golden.split("/")[-1]: g for g in goldens}

    def compile_with(name: str, **params):
        golden = by_name[name]
        merged = {**golden.params, **params}
        golden = golden.model_copy(update={"params": {k: val for k, val in merged.items() if val is not None}})
        return compile_plan(cc._request(cookbook, golden, cc._input_bytes(golden, root), snapshot), cat, context)

    for kind in ("composition", "comparison"):
        asked = compile_with("pie_four_slices", question_kind=kind, category_count=None)
        assert cookbook.spec.tier_min == "T1" and isinstance(asked, NeedsAnswers), (kind, asked)
        assert [(q.param, q.type) for q in asked.questions] == [("category_count", "int")], kind
    assert compile_with("pie_four_slices").status == "compiled"
    assert compile_with("trend_pie_request").status == "compiled"                       # a trend pie never reads the count
    for agg in ("mean", "median"):                                                      # composition_needs_total wins first
        assert compile_with("composition_by_mean", agg=agg, category_count=None).status == "compiled", agg
    for agg in ("sum", "count", None):                                                  # None: the default sum still asks
        asked = compile_with("composition_by_mean", agg=agg, category_count=None)
        assert [(q.param, q.type) for q in asked.questions] == [("category_count", "int")], agg
    assert compile_with("pie_four_slices", requested_chart="none", category_count=None).status == "compiled"


def test_fd_bins_cap_depends_on_n():
    x = np.r_[np.zeros(60), np.arange(1, 21)]                                      # IQR 0.25: fd wants far too many bins
    assert v.fd_bins(x) == (80, "fd_capped")                                       # never more bins than values
    corrected = np.r_[np.zeros(70), np.arange(1, 11)]
    assert v.fd_bins(corrected) == (8, "sturges_iqr0")                             # the corrected golden
    assert np.histogram_bin_edges(corrected, bins="fd").size == 2


def test_registry_binds_match_the_function_parameters_and_goldens_name_real_checks():
    import inspect
    import re

    import yaml

    here = Path(__file__).resolve()
    registry = yaml.safe_load((here.parent / "checks.yaml").read_text(encoding="utf-8"))
    for check_id, spec in registry.items():
        params = set(inspect.signature(getattr(v, spec["entry"].split(":")[1])).parameters)
        assert set(spec["binds"]) <= params, (check_id, set(spec["binds"]) - params)
    chart_md = (here.parents[3] / "cookbooks" / "viz" / "chart.md").read_text(encoding="utf-8")
    accepted = set(re.findall(r"check: (viz\.\w+)", chart_md))
    assert accepted == set(registry)                                   # every check is in the cookbook's acceptance, none unknown
    for golden in (here.parents[3] / "cookbooks" / "viz" / "goldens").glob("*.yaml"):
        for name in yaml.safe_load(golden.read_text(encoding="utf-8"))["expect"]["checks"]:
            assert name in registry or name == "report.numbers_traced", (golden.name, name)


# --- review round 3 (M4b Revision 16): partial periods, pairs, bin rule, deviation, finite count, small groups --------------

def _daily(end):
    days = pd.date_range("2025-01-01", end, freq="D")
    return pd.DataFrame({"day": [d.strftime("%Y-%m-%d") for d in days], "v": 10.0})


def test_partial_last_month_must_be_listed_and_named_in_the_report():
    df = _daily("2025-12-15")

    def run(got, rep, frame=df, grain="month", result_grain="month"):
        return v.check_partial_periods(frame, "day", grain, result_grain, got, rep)["status"]

    assert run([], "partial periods: none") == "fail"                                                      # the old blind spot
    assert run(["2025-12"], "partial periods: 2025-12") == "pass"
    assert run(["2025-12"], "partial periods: none") == "fail"                                             # listed, not marked
    assert run([], "none", _daily("2025-12-31")) == "pass"
    assert run([], "x", pd.DataFrame({"day": ["2025-01", "2025-02"], "v": [1.0, 2.0]})) == "pass"  # month keys: no partial
    days = pd.date_range("2025-01-10", "2025-02-28", freq="D")
    leading = pd.DataFrame({"day": [d.strftime("%Y-%m-%d") for d in days], "v": 1.0})
    assert run(["2025-01"], "2025-01", leading) == "pass"
    assert run([], "x", result_grain="ordinal") == "pass"  # ordinal names: no dates
    assert run([], "x", grain="week") == "error"                                                           # grain mismatch


def _pairs(n=20):
    return pd.DataFrame({"h": np.arange(n, dtype=float), "w": np.arange(n, dtype=float) * 2})


def test_pairs_match_source_catches_dropped_outliers_and_bad_exclusion_counts():
    df = pd.concat([_pairs(), pd.DataFrame({"h": [300.0], "w": [20.0]})], ignore_index=True)
    full = _cd(df["h"], df["w"])

    def run(cd, n_excl=0, chart="scatter", frame=df):
        return v.check_pairs_match_source(frame, "h", "w", chart, cd, n_excl)["status"]

    assert run(full) == "pass"
    assert run(full.iloc[:3]) == "fail"                                                       # cut to 3 of 21 pairs
    assert run(full.iloc[:-1]) == "fail"                                                      # only the outlier dropped
    assert run(full, 1) == "fail"                                                             # n_excluded disagrees
    holey = pd.concat([df, pd.DataFrame({"h": [None], "w": [5.0]})], ignore_index=True)
    assert run(full, 1, frame=holey) == "pass"
    hexbin = _cd(["b0", "b1"], [11.0, 10.0], n_rows=[11, 10])
    assert run(hexbin, 0, "hexbin") == "pass"
    assert run(hexbin.assign(n_rows=[11, 9]), 0, "hexbin") == "fail"


def test_histogram_bin_rule_is_enforced():
    df = _hist_data()
    assert v.check_histogram_matches_source(df, "value", _hist_cd(df, np.linspace(0, 10, 9)), 0)["status"] == "pass"   # 8 bins
    two = v.check_histogram_matches_source(df, "value", _hist_cd(df, np.linspace(0, 10, 3)), 0)
    assert two["status"] == "fail" and "sturges_iqr0" in two["message"]                      # 2 equal bins hide the shape
    wide = v.check_histogram_matches_source(df, "value", _hist_cd(df, np.linspace(-100, 100, 9)), 0)
    assert wide["status"] == "fail"  # right count, edges far past the data
    rng = np.random.default_rng(1)
    bimodal = pd.DataFrame({"value": np.r_[rng.normal(0, 1, 100), rng.normal(6, 1, 100)]})
    n, _rule = v.fd_bins(bimodal["value"])
    edges = np.linspace(bimodal["value"].min(), bimodal["value"].max(), n + 1)
    assert v.check_histogram_matches_source(bimodal, "value", _hist_cd(bimodal, edges), 0)["status"] == "pass"
    two_bins = np.linspace(bimodal["value"].min(), bimodal["value"].max(), 3)
    assert v.check_histogram_matches_source(bimodal, "value", _hist_cd(bimodal, two_bins), 0)["status"] == "fail"
    const = pd.DataFrame({"value": [4.0] * 40})
    one = pd.DataFrame({"key": ["b0"], "label": ["b0"], "value": [40], "bin_left": [3.5], "bin_right": [4.5], "n_rows": [40]})
    assert v.check_histogram_matches_source(const, "value", one, 0)["status"] == "pass"


def test_finite_count_drives_the_30_value_cut():
    df = pd.DataFrame({"value": [float(i) for i in range(1, 26)] + [float("inf")] * 5})                  # 30 non-null, 25 finite
    assert v.check_chart_matches_choice("strip", "histogram", data=df, x="value")["status"] == "pass"
    assert v.check_chart_matches_choice("histogram", "histogram", data=df, x="value")["status"] == "fail"
    text = pd.DataFrame({"value": [str(i) for i in range(1, 26)] + ["n/a"] * 5})
    assert v.check_chart_matches_choice("strip", "histogram", data=text, x="value")["status"] == "pass"
    cd = _cd(range(25), [float(i) for i in range(1, 26)])
    assert v.check_histogram_matches_source(df, "value", cd, 5)["status"] == "pass"                      # the strip path


def test_cut_deviation_is_reported_and_must_be_named_in_the_limitations():
    df = pd.DataFrame({"value": [float(i) for i in range(25)] + [None] * 15})                            # n_rows 40, 25 usable
    ok = v.check_chart_matches_choice("strip", "histogram", data=df, x="value")
    assert ok["status"] == "pass" and ok["details"]["deviation"] == "strip_below_30_nonmissing"
    assert "deviation" not in v.check_chart_matches_choice("histogram", "histogram", data=df.fillna(1.0), x="value")["details"]
    named = GOOD_REPORT.replace("- Bins: not a histogram.", "- Deviation: strip_below_30_nonmissing (25 usable values).")
    kw = {"chosen": "histogram", "data": df, "x": "value"}
    assert v.check_limitations_present(GOOD_REPORT, **kw)["status"] == "fail"
    assert v.check_limitations_present(named, **kw)["status"] == "pass"
    assert v.check_limitations_present(GOOD_REPORT)["status"] == "pass"                                  # no deviation to name


def test_a_mean_chart_states_its_smallest_group():
    cd = _cd(["a", "b", "c"], [150.0, 100.0, 99.0], n_rows=[1, 50, 50])
    kw = {"question_kind": "comparison", "agg": "mean", "chart_data": cd}
    assert v.check_limitations_present(GOOD_REPORT, **kw)["status"] == "fail"
    said = GOOD_REPORT.replace("2 to 2 rows", "1 to 50 rows (smallest group n = 1)")
    assert v.check_limitations_present(said, **kw)["status"] == "pass"
    assert v.check_limitations_present(said.replace("n = 1", "n = 11"), **kw)["status"] == "fail"       # \b: not a prefix match
    assert v.check_limitations_present(GOOD_REPORT, **{**kw, "agg": "sum"})["status"] == "pass"         # only means and medians
    gap = _cd(["a", "b"], [1.0, None], n_rows=[3, 0])
    gap_kw = {"question_kind": "trend", "agg": "mean", "chart_data": gap}
    assert v.check_limitations_present(GOOD_REPORT.replace("2 to 2 rows", "n = 3"), **gap_kw)["status"] == "pass"


# --- round 2 fixes: sampling-aware partial periods, equal-width edges, heights tied to counts ---------------------------------

def test_partial_periods_measured_against_the_sampling_interval():
    def run(frame, grain, got=(), col="d"):
        return v.check_partial_periods(frame, col, grain, grain, list(got), " ".join(got))["status"]

    def stamps(*days):
        return pd.DataFrame({"d": list(days), "v": 1.0})

    sparse = stamps("2025-01-03", "2025-01-20", "2025-02-05", "2025-02-27")       # sparse events, correct: no partial period
    assert run(sparse, "month") == "pass"
    monthly = stamps(*[f"2025-{m:02d}-01" for m in range(1, 13)])               # monthly stamps at quarter and year grain
    assert run(monthly, "quarter") == "pass" and run(monthly, "year") == "pass"
    assert run(_daily("2025-12-15"), "month", ["2025-12"], "day") == "pass"
    assert run(_daily("2025-12-15"), "month", col="day") == "fail"
    bdays = stamps(*[d.strftime("%Y-%m-%d") for d in pd.bdate_range("2025-02-03", "2025-11-28")])   # a weekend at the edge
    assert run(bdays, "month") == "pass"
    payroll = stamps(*[f"2025-{m:02d}-{d:02d}" for m in range(1, 13) for d in (1, 15)])           # 1st and 15th
    assert run(payroll, "month") == "pass"
    mondays = stamps(*[d.strftime("%Y-%m-%d") for d in pd.date_range("2025-10-06", "2025-12-15", freq="W-MON")])
    assert run(mondays, "month") == "fail"                                                       # December is partial, unlisted
    assert run(mondays, "month", ["2025-12"]) == "pass"


def test_partial_periods_is_one_public_helper():
    days = pd.date_range("2025-10-06", "2025-12-15", freq="W-MON")
    frame = pd.DataFrame({"d": [d.strftime("%Y-%m-%d") for d in days]})
    assert v.partial_periods(frame, "d", "month") == ["2025-12"]
    assert v.partial_periods(_daily("2025-12-31"), "day", "month") == []


def test_histogram_edges_must_be_equal_width():
    df = _hist_data()
    want = np.histogram_bin_edges(df["value"], bins=8)
    assert v.check_histogram_matches_source(df, "value", _hist_cd(df, want), 0)["status"] == "pass"
    uneven = np.array([0.0, 1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 8.0, 10.0])           # right count, outer edges, unequal widths
    assert v.check_histogram_matches_source(df, "value", _hist_cd(df, uneven), 0)["status"] == "fail"


def test_drawn_heights_must_equal_the_recounted_counts():
    df = _hist_data()
    cd = _hist_cd(df, np.histogram_bin_edges(df["value"], bins=8))
    assert v.check_histogram_matches_source(df, "value", cd.assign(value=cd["value"] * 2), 0)["status"] == "fail"
    assert v.check_histogram_matches_source(df, "value", cd.drop(columns="value"), 0)["status"] == "fail"
    pts = pd.concat([_pairs(), pd.DataFrame({"h": [300.0], "w": [20.0]})], ignore_index=True)
    hexbin = _cd(["b0", "b1"], [11.0, 10.0], n_rows=[11, 10])
    # Documented blind spot (SKILL section 2): per-cell counts are not recounted, so these made-up bins b0 = 11 and b1 = 10
    # pass; only the total of complete pairs and value = n_rows are checked. The limitations bullet says so.
    assert v.check_pairs_match_source(pts, "h", "w", "hexbin", hexbin, 0)["status"] == "pass"
    taller = hexbin.assign(value=[11.0, 20.0])
    assert v.check_pairs_match_source(pts, "h", "w", "hexbin", taller, 0)["status"] == "fail"


def test_unreadable_histogram_cells_are_an_error_not_a_raise():
    df = _hist_data()
    cd = _hist_cd(df, np.histogram_bin_edges(df["value"], bins=8)).astype({"value": object})
    cd.loc[0, "value"] = "n/a"
    assert v.check_histogram_matches_source(df, "value", cd, 0)["status"] == "error"
    blank_n = cd.assign(value=cd["n_rows"], n_rows=["x"] * len(cd))
    assert v.check_histogram_matches_source(df, "value", blank_n, 0)["status"] == "error"


def test_hexbin_counts_are_whole_non_negative_and_readable():
    pts = pd.concat([_pairs(), pd.DataFrame({"h": [300.0], "w": [20.0]})], ignore_index=True)      # 21 complete pairs
    run = lambda cd: v.check_pairs_match_source(pts, "h", "w", "hexbin", cd, 0)                      # noqa: E731
    assert run(_cd(["b0", "b1"], [25.0, -4.0], n_rows=[25, -4]))["status"] == "fail"               # sums to 21, one is negative
    assert run(_cd(["b0", "b1"], [10.5, 10.5], n_rows=[10.5, 10.5]))["status"] == "fail"           # not whole numbers
    blank = _cd(["b0", "b1"], [21.0, None], n_rows=[21, None])
    assert run(blank)["status"] == "error"                                                          # unreadable, not a fail
    assert run(blank.assign(value=["x", "y"]))["status"] == "error"
    ok = run(_cd(["b0", "b1"], [11.0, 10.0], n_rows=[11, 10]))
    assert ok["status"] == "pass" and "not recounted" in ok["message"] and "every complete pair" not in ok["message"]


def test_partial_periods_single_business_week_is_a_documented_limitation():
    week = pd.DataFrame({"d": ["2025-12-01", "2025-12-02", "2025-12-03", "2025-12-04", "2025-12-05"]})
    # Documented limitation (SKILL section 2 step 4): a series too short to show its calendar flags its own complete week,
    # because the q95 of the gaps can never exceed the largest gap seen. Two weeks or more are resolved correctly.
    assert v.partial_periods(week, "d", "week") == ["2025-12-01"]
    two = pd.DataFrame({"d": ["2025-12-01", "2025-12-02", "2025-12-03", "2025-12-04", "2025-12-05",
                              "2025-12-08", "2025-12-09", "2025-12-10", "2025-12-11", "2025-12-12"]})
    assert v.partial_periods(two, "d", "week") == []


def test_mixed_utc_offsets_are_readable():
    mixed = pd.DataFrame({"d": ["2025-03-01T00:00:00-05:00", "2025-03-20T00:00:00-04:00", "2025-04-01T00:00:00-04:00"]})
    out = v.check_partial_periods(mixed, "d", "month", "month", [], "")
    assert out["status"] != "error"          # offsets are dropped (local dates are read), so mixed offsets are readable


# --- round 2: timezone-aware timestamps, hexbin limitation, thousands separators ---------------------------------------------

def test_tz_aware_timestamps_use_local_wall_clock_dates():
    z = pd.DataFrame({"d": [f"2025-01-{i:02d}T00:00:00Z" for i in range(1, 32)]})
    one = pd.DataFrame({"d": [f"2025-01-{i:02d}T00:00:00-05:00" for i in range(1, 32)]})
    dst = pd.DataFrame({"d": [f"2025-03-{i:02d}T00:00:00-05:00" for i in range(1, 9)]
                        + [f"2025-03-{i:02d}T00:00:00-04:00" for i in range(9, 32)]})
    for frame in (z, one):
        assert v.partial_periods(frame, "d", "month") == []
    assert v.partial_periods(dst, "d", "month") == []
    assert v.check_partial_periods(dst, "d", "month", "month", [], "")["status"] == "pass"
    key = v._agg_key(pd.Series(["2025-01-01T00:30:00+03:00", "2025-03-09T01:00:00-04:00"]), "month")
    assert list(key) == ["2025-01", "2025-03"]                                    # local date, not shifted to UTC 2024-12-31
    assert list(v._agg_key(pd.Series(["2025-01-05"]), "month")) == ["2025-01"]
    try:
        v.partial_periods(pd.DataFrame({"d": ["Jan", "Feb"]}), "d", "month")
    except ValueError:
        pass
    else:
        raise AssertionError("a month name must be rejected")


def test_hour_only_offset_and_lowercase_z_are_dropped_and_a_date_is_never_cut():
    hour = [f"2025-01-{i:02d}T00:30:00+03" for i in range(1, 32)]
    lower = [f"2025-01-{i:02d}T00:30:00z" for i in range(1, 32)]
    for vals in (hour, lower):
        assert v.partial_periods(pd.DataFrame({"d": vals}), "d", "month") == []
        assert list(v._agg_key(pd.Series(vals[:2]), "month")) == ["2025-01", "2025-01"]
    # a date-only value ends in -MM-DD: its day must not be read as an hour offset
    assert list(v._agg_key(pd.Series(["2025-01-15", "2025-12-31"]), "month")) == ["2025-01", "2025-12"]
    assert list(v._agg_key(pd.Series(["2025-01-15", "2025-12-31"]), "day")) == ["2025-01-15", "2025-12-31"]


HEX = {"chosen": "hexbin"}


def test_a_hexbin_must_state_the_per_cell_limitation():
    assert v.check_limitations_present(GOOD_REPORT, **HEX)["status"] == "fail"
    said = GOOD_REPORT.replace(
        "- Bins: not a histogram.",
        "- Hexbin: per-cell counts are not recounted; only the total of complete pairs and value = n_rows are checked.")
    assert v.check_limitations_present(said, **HEX)["status"] == "pass"


def test_smallest_group_with_thousands_separator():
    kw = {"question_kind": "comparison", "agg": "mean"}
    big = _cd(["a", "b"], [1.0, 2.0], n_rows=[1500, 2000])
    ok = GOOD_REPORT.replace("2 to 2 rows", "smallest group n = 1,500")
    assert v.check_limitations_present(ok, chart_data=big, **kw)["status"] == "pass"
    one = _cd(["a", "b"], [1.0, 2.0], n_rows=[1, 1500])
    assert v.check_limitations_present(ok, chart_data=one, **kw)["status"] == "fail"      # '1' of '1,500' is not n = 1
    assert v.check_limitations_present(GOOD_REPORT.replace("2 to 2 rows", "n = 1."), chart_data=one, **kw)["status"] == "pass"
    assert v.check_limitations_present(GOOD_REPORT.replace("2 to 2 rows", "n = 1.5"), chart_data=one, **kw)["status"] == "fail"


# --- the SKILL's copyable OFFSET line is the reference rule ----------------------------------------------------------------

def test_skill_offset_line_matches_reference():
    import re
    skill = (Path(__file__).resolve().parents[1] / "SKILL.md").read_text(encoding="utf-8")
    literal = re.search(r'^\s*OFFSET = r"(.*)"$', skill, re.M).group(1)
    assert literal == v._OFFSET.pattern
    ours = re.compile(literal)
    for kept in ("2025-07", "2025-07-14", "2025-07-14T10:30:00", "2025-W03"):          # no time-of-day offset: unchanged
        assert ours.sub("", kept) == kept
    for given, local in (("2025-07-14T10:30:00Z", "2025-07-14T10:30:00"), ("2025-07-14T10:30:00-05:00", "2025-07-14T10:30:00"),
                         ("2025-07-14T10:30:00+0100", "2025-07-14T10:30:00"), ("2025-07-14T10:30:00+01", "2025-07-14T10:30:00")):
        assert ours.sub("", given) == local
    assert pd.to_datetime(pd.Series(["2025-07", "2025-07-14"]), format="ISO8601").tolist() == [
        pd.Timestamp("2025-07-01"), pd.Timestamp("2025-07-14")]


def test_skill_fd_bins_block_matches_reference():
    import re
    import textwrap
    skill = (Path(__file__).resolve().parents[1] / "SKILL.md").read_text(encoding="utf-8")
    block = textwrap.dedent(re.search(r"```python\n(\s+def fd_bins\(.*?)```", skill, re.S).group(1))
    ns: dict = {"np": np}
    exec(block, ns)                                                                    # noqa: S102 (our own pack text)
    rng = np.random.default_rng(1)
    cases = [np.append(np.linspace(0, 1, 28), [40.0, 41.0]),                          # heavy tail, small n: the cap is n
             np.full(10, 3.0), np.array([0.0] * 25 + [1, 2, 3, 4, 5]), rng.standard_normal(1000),
             np.append(rng.standard_normal(10000), 1e7)]
    for x in cases:
        assert ns["fd_bins"](x) == v.fd_bins(x)
    assert v.fd_bins(cases[0]) == (30, "fd_capped")
