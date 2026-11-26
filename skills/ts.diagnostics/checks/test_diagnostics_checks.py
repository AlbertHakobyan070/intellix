"""Pack tests of the ts.diagnostics checks and template (docs/contracts/M5b.md Revision 18 sections 18.3-18.5 and 18.10 row t1,
as amended by section 18.13 Q4-Q7 and C5; wave 30 WP t1).

The grid rule on daily data with a 1 % gap and on MS, ME, W-SUN, B, quarterly, yearly, hourly and 15-minute data; the owner's
refused aliases; a time off the owner's grid; the gap share at its boundary; duplicates (Q7); mismatched counts and season
lengths; a season outside the candidates or too long for the history (C8); log on a zero (Q4); fc.minimum_history at 14/36 and
36/36; fc.outlier_share (Q5) on a clean random walk (C5's failing case for the drafted Hampel rule) and on planted spikes of 6
sigma; the schema against its golden fixtures. Every series is built here from a fixed seed or read from `fixtures/`.
"""
from __future__ import annotations

import ast
import copy
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import yaml
from jsonschema import Draft202012Validator

HERE = Path(__file__).resolve().parent
PACK = HERE.parent
FIXTURES = HERE / "fixtures"
sys.path.insert(0, str(HERE))

import diagnostics_checks as dc  # noqa: E402

TS = "%Y-%m-%dT%H:%M:%SZ"


def _fx(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _golden_rows() -> pd.DataFrame:
    return pd.read_csv(FIXTURES / "golden_series.csv")


def _frame(times: pd.DatetimeIndex, values=None, fmt: str = "%Y-%m-%d %H:%M:%S") -> pd.DataFrame:
    """Rows as the checks kernel stages them from a CSV: the time column is text."""
    values = np.arange(1.0, len(times) + 1) if values is None else values
    return pd.DataFrame({"date": list(times.strftime(fmt)), "y": values})


def _diag(rows: pd.DataFrame, freq: str, m: int, *, freqstr: str | None = None, freq_source: str = "inferred",
          m_source: str = "inferred", **over) -> dict:
    """A ts_diagnostics.v1 body for `rows`, its counts computed here from the known `freq` (not by the module's inference)."""
    times = pd.to_datetime(rows["date"], utc=True)
    present = times[rows["y"].notna()]
    grid = pd.date_range(times.min(), times.max(), freq=freq)
    n_present = int(grid.isin(present).sum())
    body = copy.deepcopy(_fx("ts_diagnostics.v1.golden.json")["valid"][0])
    body.update(freq=freqstr or freq, freq_source=freq_source, season_length=m, season_length_source=m_source,
                n_obs=len(grid), n_present=n_present, n_missing=len(grid) - n_present,
                n_duplicated=int(times[times.duplicated(keep=False)].nunique()), gap_share=(len(grid) - n_present) / len(grid),
                time_start=grid[0].strftime(TS), time_end=grid[-1].strftime(TS))
    body.update(over)
    return body


def _rf(rows, diagnostics, *, freq=None, season_length=None, max_gap_share=0.02, transform="box_cox_auto", min_seasons=2,
        time_column="date", value_column="y") -> dict:
    return dc.check_regular_frequency(rows, diagnostics, time_column=time_column, value_column=value_column, freq=freq,
                                      season_length=season_length, max_gap_share=max_gap_share, transform=transform,
                                      min_seasons=min_seasons)


def _shape(result: dict, check_id: str) -> None:
    assert set(result) == {"check_id", "status", "message", "details", "citation"}
    assert result["check_id"] == check_id and result["citation"]


def _error(result: dict, code: str) -> None:
    assert (result["status"], result["message"], result["details"]["error"]) == ("error", code, code), result


def _no_series_values(result: dict, rows: pd.DataFrame) -> None:
    """Data policy (18.3): details hold names, counts and aggregates, never a row value or a timestamp of the series."""
    text = json.dumps(result["details"])
    for t in pd.to_datetime(rows["date"], utc=True).dropna().iloc[[0, -1]]:
        assert t.strftime("%Y-%m-%d") not in text
        assert t.strftime(TS) not in text


# --- the module: numpy, pandas and scipy only; its constants and error codes ---------------------------------------------------


def test_the_module_imports_numpy_pandas_scipy_only_and_no_ds_agents() -> None:
    tree = ast.parse((HERE / "diagnostics_checks.py").read_text(encoding="utf-8"))
    roots = {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    roots |= {n.module.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module}
    assert roots <= {"__future__", "math", "typing", "numpy", "pandas", "scipy"}, roots


def test_every_error_code_is_registered_and_the_constants_are_the_ruled_ones() -> None:
    from ds_agents.checks.models import CHECK_ERROR_CODES

    assert set(dc.ERROR_CODES) <= CHECK_ERROR_CODES
    assert set(dc.ERROR_CODES) == {"column_missing", "unparseable_time", "value_not_numeric", "freq_invalid",
                                   "diagnostics_invalid", "metric_undefined"}
    assert (dc.HAMPEL_T, dc.MAD_SCALE) == (3.0, 1.4826)


def test_regular_grid_is_self_contained_so_ts_forecasting_can_copy_it_byte_for_byte() -> None:
    """18.3: one helper, copied into ts.forecasting's module; t4 pins the two sources AST-equal, so it reads no module name."""
    tree = ast.parse((HERE / "diagnostics_checks.py").read_text(encoding="utf-8"))
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "regular_grid")
    assert [a.arg for a in fn.args.args] == ["times", "freq"]
    local = {a.arg for a in fn.args.args}
    local |= {n.id for n in ast.walk(fn) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)}
    local |= {n.target.id for n in ast.walk(fn) if isinstance(n, ast.comprehension) and isinstance(n.target, ast.Name)}
    loaded = {n.id for n in ast.walk(fn) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)}
    import builtins

    assert loaded - local - set(dir(builtins)) <= {"pd", "np"}, loaded - local - set(dir(builtins))


def test_the_registry_names_three_ids_with_the_frozen_binds_and_defaults() -> None:
    reg = yaml.safe_load((HERE / "checks.yaml").read_text(encoding="utf-8"))
    assert set(reg) == {"fc.regular_frequency", "fc.minimum_history", "fc.outlier_share"}     # 18.13 C5: no dq.outlier_share
    assert reg["fc.regular_frequency"]["binds"] == {
        "rows": "$dataset.series", "diagnostics": "$artifact.diagnostics", "time_column": "$args.time_column",
        "value_column": "$args.value_column", "freq": "$args.freq", "season_length": "$args.season_length",
        "max_gap_share": "$args.max_gap_share", "transform": "$args.transform", "min_seasons": "$args.min_seasons"}
    assert reg["fc.minimum_history"]["binds"] == {"rows": "$dataset.series", "diagnostics": "$artifact.diagnostics",
                                                  "min_seasons": "$args.min_seasons", "min_points": "$args.min_points"}
    assert reg["fc.outlier_share"]["binds"] == {"rows": "$dataset.series", "diagnostics": "$artifact.diagnostics",
                                                "max_share": "$args.max_share"}
    assert {k: v["on_fail_default"] for k, v in reg.items()} == {
        "fc.regular_frequency": "gate", "fc.minimum_history": "gate", "fc.outlier_share": "warn"}
    for cid, entry in reg.items():
        assert entry.get("blocking_default", True) is True and "args" not in entry, cid       # 18.3: no entry sets false
        module, function = entry["entry"].split(":")
        assert module == "diagnostics_checks" and callable(getattr(dc, function)), cid
        assert entry["citation"] == dc.CITATIONS[cid]


def test_the_pack_loads_through_the_platform_loader() -> None:
    from ds_agents.plan.skills import load_pack

    pack = load_pack(PACK, root=PACK.parents[1])
    assert pack.spec.name == "ts.diagnostics" and pack.spec.desk == "analyst.time_series"
    assert set(pack.spec.loads_for) == {"ts.forecast_univariate", "ts.diagnostics", "ts.anomaly_detection"}
    assert [c.id for c in pack.checks] == ["fc.minimum_history", "fc.outlier_share", "fc.regular_frequency"]
    assert pack.schema_ids == ("ts_diagnostics.v1",)


# --- the grid (18.3) -----------------------------------------------------------------------------------------------------------


GRIDS = [  # (pandas freq that builds the series, n points, the effective freqstr the rule writes, season candidates)
    ("MS", 48, "MS", (12,)), ("ME", 48, "ME", (12,)), ("W-SUN", 60, "W-SUN", (52,)), ("B", 80, "B", (5,)),
    ("QS-JAN", 20, "QS-JAN", (4,)), ("QE-DEC", 20, "QE-DEC", (4,)), ("YS-JAN", 10, "YS-JAN", ()), ("YE-JUN", 10, "YE-JUN", ()),
    ("h", 200, "h", (24, 168, 8760)), ("15min", 300, "15min", (4, 96, 672, 35040)),
    ("D", 100, "24h", (7, 365)),        # pandas 3.1: to_offset(Timedelta("1D")).freqstr is "24h"
]


@pytest.mark.parametrize("freq,n,freqstr,seasons", GRIDS)
def test_the_grid_is_inferred_and_the_diagnostics_pass(freq: str, n: int, freqstr: str, seasons: tuple) -> None:
    times = pd.date_range("2021-01-01", periods=n, freq=freq, tz="UTC")       # rolled forward to the first on-offset time
    rows = _frame(times)
    parsed, grid, got = dc.regular_grid(rows["date"], None)
    assert got == freqstr and len(grid) == n and grid[0] == times[0] and grid[-1] == times[-1]
    assert dc.seasonal_periods(freqstr) == seasons
    r = _rf(rows, _diag(rows, freq, 1, freqstr=freqstr))
    _shape(r, "fc.regular_frequency")
    assert r["status"] == "pass", r
    assert r["details"]["freq"] == freqstr and r["details"]["n_obs"] == n
    assert sorted(r["details"]["season_candidates"]) == sorted({1, *seasons})


def test_daily_data_with_a_one_percent_gap_passes_on_its_grid() -> None:
    times = pd.date_range("2024-01-01", periods=100, freq="D", tz="UTC").delete(37)
    rows = _frame(times, fmt="%Y-%m-%d")
    parsed, grid, freqstr = dc.regular_grid(rows["date"], None)
    assert (freqstr, len(grid)) == ("24h", 100)
    diag = _diag(rows, "D", 7, freqstr="24h")
    assert (diag["n_missing"], diag["gap_share"]) == (1, 0.01)
    r = _rf(rows, diag)
    assert r["status"] == "pass", r
    assert (r["details"]["n_missing"], r["details"]["gap_share"]) == (1, 0.01)
    _no_series_values(r, rows)


def test_a_null_value_is_a_gap_and_a_naive_time_is_read_as_utc() -> None:
    times = pd.date_range("2024-01-01", periods=100, freq="D", tz="UTC")
    values = np.arange(100.0)
    values[[10, 20]] = np.nan
    rows = _frame(times, values, fmt="%Y-%m-%d")
    r = _rf(rows, _diag(rows, "D", 7, freqstr="24h"))
    assert r["status"] == "pass" and (r["details"]["n_present"], r["details"]["n_missing"]) == (98, 2), r


def test_mixed_offsets_are_converted_to_utc() -> None:
    rows = pd.DataFrame({"date": ["2024-01-06T02:00:00+02:00", "2024-01-07T00:00:00Z", "2024-01-08T01:00:00+01:00"],
                         "y": [1.0, 2.0, 3.0]})
    assert dc.regular_grid(rows["date"], None)[2] == "24h"


def test_seasonal_periods_for_an_owner_alias_and_a_multiple() -> None:
    assert dc.seasonal_periods("D") == (7, 365)
    assert dc.seasonal_periods("2MS") == ()
    assert dc.seasonal_periods("30min") == (2, 48, 336, 17520)
    assert dc.seasonal_periods("168h") == ()                # weekly as a fixed step: 365 days is not a whole number of weeks


@pytest.mark.parametrize("alias", ["M", "Q", "Y", "A", "H", "T", "monthly", "", 12])
def test_an_owner_alias_pandas_3_refuses_is_freq_invalid(alias) -> None:
    rows = _frame(pd.date_range("2021-01-01", periods=24, freq="MS", tz="UTC"))
    with pytest.raises(ValueError, match="^freq_invalid$"):
        dc.regular_grid(rows["date"], alias)
    _error(_rf(rows, _diag(rows, "MS", 12), freq=alias), "freq_invalid")


def test_a_sub_second_step_is_freq_invalid() -> None:
    times = pd.date_range("2021-01-01", periods=10, freq="500ms", tz="UTC")
    rows = _frame(times, fmt="%Y-%m-%d %H:%M:%S.%f")
    with pytest.raises(ValueError, match="^freq_invalid$"):
        dc.regular_grid(rows["date"], None)
    with pytest.raises(ValueError, match="^freq_invalid$"):
        dc.regular_grid(rows["date"], "500ms")


def test_a_one_second_step_is_accepted() -> None:
    rows = _frame(pd.date_range("2021-01-01", periods=10, freq="s", tz="UTC"))
    assert dc.regular_grid(rows["date"], None)[2] == "s"
    assert dc.regular_grid(rows["date"], "s")[2] == "s"


def test_a_step_that_is_not_a_whole_number_of_seconds_is_freq_invalid() -> None:
    """The frozen stamp %Y-%m-%dT%H:%M:%SZ cannot write a grid point at 13.5 s: a grid rebuilt from the bounds would differ."""
    rows = _frame(pd.date_range("2024-01-01", periods=10, freq="1500ms", tz="UTC"), fmt="%Y-%m-%d %H:%M:%S.%f")
    for freq in (None, "1500ms"):
        with pytest.raises(ValueError, match="^freq_invalid$"):
            dc.regular_grid(rows["date"], freq)


def test_an_owner_freq_coarser_than_the_span_is_freq_invalid() -> None:
    """5 monthly points under the owner's YS give an empty grid: every check says freq_invalid, none raises."""
    rows = _frame(pd.date_range("2024-02-01", periods=5, freq="MS", tz="UTC"), fmt="%Y-%m-%d")
    with pytest.raises(ValueError, match="^freq_invalid$"):
        dc.regular_grid(rows["date"], "YS")
    diag = _diag(rows, "MS", 1, freq_source="owner")
    _error(_rf(rows, diag, freq="YS"), "freq_invalid")
    _error(_mh(rows, dict(diag, freq="YS"), min_points=1), "freq_invalid")
    _error(_os(rows, dict(diag, freq="YS")), "freq_invalid")


def test_the_stamping_hint_is_given_only_for_a_monthly_or_quarterly_step() -> None:
    """18.13 Q6's hint fits a mid-period monthly or quarterly stamp; an hourly series off its step or no time at all gets none."""
    times = pd.date_range("2024-01-01", periods=48, freq="h", tz="UTC")
    rows = _frame(times.delete(20).append(pd.DatetimeIndex([times[20] + pd.Timedelta(minutes=30)])).sort_values())
    r = _rf(rows, _diag(rows, "h", 1))
    _error(r, "freq_invalid")
    assert "hint" not in r["details"], r
    monthly = _frame(pd.date_range("2021-01-01", periods=36, freq="MS", tz="UTC"))
    r = _rf(monthly.assign(date=[None] * 36), _diag(monthly, "MS", 12))
    _error(r, "freq_invalid")
    assert "hint" not in r["details"], r
    quarterly = _frame(pd.date_range("2021-01-01", periods=12, freq="QS-JAN", tz="UTC") + pd.Timedelta(days=14), fmt="%Y-%m-%d")
    r = _rf(quarterly, _diag(quarterly, "QS-JAN", 4))
    _error(r, "freq_invalid")
    assert "start (MS/QS) or end (ME/QE)" in r["details"]["hint"]


def test_a_local_midnight_daily_series_across_a_dst_change_is_off_every_grid() -> None:
    """A limit of 18.3's UTC grid (SKILL.md section 1): the stamps shift by an hour at the change. No stamping hint."""
    local = pd.date_range("2024-03-01", periods=60, freq="D", tz="Europe/Berlin")
    rows = pd.DataFrame({"date": [t.isoformat() for t in local], "y": np.arange(60.0)})
    r = _rf(rows, _diag(rows, "D", 1, freqstr="24h"))
    _error(r, "freq_invalid")
    assert "hint" not in r["details"], r


def test_a_mid_month_stamp_is_freq_invalid_with_the_stamping_hint() -> None:
    """18.13 Q6: a monthly series stamped on the 15th has no round-trippable alias; the owner is told how to stamp it."""
    times = pd.date_range("2021-01-01", periods=24, freq="MS", tz="UTC") + pd.Timedelta(days=14)
    rows = _frame(times, fmt="%Y-%m-%d")
    r = _rf(rows, _diag(rows, "MS", 12))
    _error(r, "freq_invalid")
    assert "start (MS/QS) or end (ME/QE)" in r["details"]["hint"]


def test_a_time_off_the_owner_grid_fails() -> None:
    times = pd.date_range("2021-01-01", periods=36, freq="MS", tz="UTC")
    rows = _frame(times.delete(10).append(pd.DatetimeIndex([times[10] + pd.Timedelta(days=3)])).sort_values(), fmt="%Y-%m-%d")
    diag = _diag(rows, "MS", 12, freq_source="owner")
    r = _rf(rows, diag, freq="MS")
    assert r["status"] == "fail" and "off_grid" in r["details"]["failures"] and r["details"]["n_off_grid"] == 1, r
    on = _frame(times, fmt="%Y-%m-%d")
    assert _rf(on, _diag(on, "MS", 12, freq_source="owner"), freq="MS")["status"] == "pass"


def test_the_owner_alias_is_written_as_its_freqstr() -> None:
    times = pd.date_range("2021-03-31", periods=20, freq="QE-DEC", tz="UTC")
    rows = _frame(times, fmt="%Y-%m-%d")
    assert _rf(rows, _diag(rows, "QE-DEC", 4, freq_source="owner"), freq="QE")["status"] == "pass"
    r = _rf(rows, _diag(rows, "QE-DEC", 4, freqstr="QE", freq_source="owner"), freq="QE")
    assert r["status"] == "fail" and "freq" in r["details"]["failures"]


def test_the_freq_source_is_owner_exactly_when_freq_is_set() -> None:
    rows = _frame(pd.date_range("2021-01-01", periods=36, freq="MS", tz="UTC"))
    r = _rf(rows, _diag(rows, "MS", 12, freq_source="owner"))
    assert r["status"] == "fail" and r["details"]["failures"] == ["freq_source"]
    r = _rf(rows, _diag(rows, "MS", 12), freq="MS")
    assert r["status"] == "fail" and r["details"]["failures"] == ["freq_source"]


# --- gaps, duplicates, null times ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("n_gaps,status", [(2, "pass"), (3, "fail")])
def test_the_gap_share_boundary(n_gaps: int, status: str) -> None:
    times = pd.date_range("2024-01-01", periods=100, freq="D", tz="UTC")
    rows = _frame(times.delete(list(range(40, 40 + n_gaps))), fmt="%Y-%m-%d")
    r = _rf(rows, _diag(rows, "D", 7, freqstr="24h"))
    assert r["status"] == status and r["details"]["gap_share"] == n_gaps / 100, r
    assert ("gap_share" in r["details"]["failures"]) is (status == "fail")


def test_a_duplicated_time_fails_and_names_the_owner_choice() -> None:
    times = pd.date_range("2021-01-01", periods=36, freq="MS", tz="UTC")
    rows = _frame(times.append(pd.DatetimeIndex([times[5], times[9], times[9]])).sort_values(), fmt="%Y-%m-%d")
    r = _rf(rows, _diag(rows, "MS", 12))
    assert r["status"] == "fail" and r["details"]["failures"] == ["duplicated"], r
    assert (r["details"]["n_duplicated"], r["details"]["n_duplicate_rows"]) == (2, 5)
    assert "owner" in r["message"] and "sum" in r["message"]
    _no_series_values(r, rows)


def test_a_null_time_fails() -> None:
    rows = _frame(pd.date_range("2021-01-01", periods=36, freq="MS", tz="UTC"), fmt="%Y-%m-%d")
    rows.loc[len(rows)] = [None, 7.0]
    r = _rf(rows, _diag(rows.dropna(), "MS", 12))
    assert r["status"] == "fail" and r["details"]["failures"] == ["null_time"] and r["details"]["n_null_time"] == 1, r


# --- the diagnostics' own fields -----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("field,value", [("n_obs", 37), ("n_present", 35), ("n_missing", 1), ("n_duplicated", 1),
                                         ("gap_share", 0.01), ("time_start", "2021-02-01T00:00:00Z"),
                                         ("time_end", "2023-11-01T00:00:00Z")])
def test_a_mismatched_count_or_bound_fails_by_name_never_by_value(field: str, value) -> None:
    rows = _frame(pd.date_range("2021-01-01", periods=36, freq="MS", tz="UTC"), fmt="%Y-%m-%d")
    r = _rf(rows, _diag(rows, "MS", 12, **{field: value}))
    assert r["status"] == "fail" and r["details"]["mismatched"] == [field], r
    assert field in r["message"]
    _no_series_values(r, rows)


def test_the_column_names_must_be_the_args() -> None:
    rows = _frame(pd.date_range("2021-01-01", periods=36, freq="MS", tz="UTC"))
    r = _rf(rows, _diag(rows, "MS", 12, value_column="sales"))
    assert r["status"] == "fail" and r["details"]["failures"] == ["value_column"]


def test_an_owner_season_length_must_be_written_with_its_source() -> None:
    rows = _frame(pd.date_range("2021-01-01", periods=36, freq="MS", tz="UTC"))
    assert _rf(rows, _diag(rows, "MS", 12, m_source="owner"), season_length=12)["status"] == "pass"
    r = _rf(rows, _diag(rows, "MS", 4, m_source="owner"), season_length=12)
    assert r["status"] == "fail" and r["details"]["failures"] == ["season_length"]
    r = _rf(rows, _diag(rows, "MS", 12), season_length=12)
    assert r["status"] == "fail" and r["details"]["failures"] == ["season_length_source"]
    r = _rf(rows, _diag(rows, "MS", 3, m_source="owner"), season_length=3)       # the owner's m need not be a candidate
    assert r["status"] == "pass", r


def test_an_inferred_season_outside_the_candidates_fails() -> None:
    rows = _frame(pd.date_range("2024-01-01", periods=100, freq="D", tz="UTC"))
    assert _rf(rows, _diag(rows, "D", 7, freqstr="24h"))["status"] == "pass"
    assert _rf(rows, _diag(rows, "D", 1, freqstr="24h"))["status"] == "pass"
    r = _rf(rows, _diag(rows, "D", 12, freqstr="24h"))
    assert r["status"] == "fail" and r["details"]["failures"] == ["season_not_candidate"], r


def test_an_inferred_season_must_fit_the_history() -> None:
    """18.13 C8: 500 daily points with an inferred m of 365 fail (730 needed); m 7 fits. An owner's 365 is the owner's choice."""
    rows = _frame(pd.date_range("2022-01-01", periods=500, freq="D", tz="UTC"))
    r = _rf(rows, _diag(rows, "D", 365, freqstr="24h"))
    assert r["status"] == "fail" and r["details"]["failures"] == ["season_too_long"], r
    assert _rf(rows, _diag(rows, "D", 7, freqstr="24h"))["status"] == "pass"
    assert _rf(rows, _diag(rows, "D", 365, freqstr="24h", m_source="owner"), season_length=365)["status"] == "pass"
    rows30 = _frame(pd.date_range("2021-01-01", periods=30, freq="MS", tz="UTC"))
    assert _rf(rows30, _diag(rows30, "MS", 12))["status"] == "pass"                                    # 30 >= 2 x 12
    r = _rf(rows30, _diag(rows30, "MS", 12), min_seasons=3)                                           # 30 < 3 x 12
    assert r["status"] == "fail" and r["details"]["failures"] == ["season_too_long"], r
    full = _frame(pd.date_range("2022-01-01", periods=730, freq="D", tz="UTC"))
    assert _rf(full, _diag(full, "D", 365, freqstr="24h"))["status"] == "pass"                        # boundary: 730 = 2 x 365


@pytest.mark.parametrize("transform,status", [("log", "fail"), ("box_cox_auto", "pass"), ("none", "pass")])
def test_log_on_a_zero_fails_at_diagnostics(transform: str, status: str) -> None:
    rows = _frame(pd.date_range("2021-01-01", periods=36, freq="MS", tz="UTC"), np.r_[0.0, np.arange(1.0, 36)])
    r = _rf(rows, _diag(rows, "MS", 12), transform=transform)
    assert r["status"] == status, r
    if status == "fail":
        assert r["details"]["failures"] == ["log_non_positive"] and r["details"]["n_non_positive"] == 1


# --- fc.regular_frequency errors -----------------------------------------------------------------------------------------------


def test_regular_frequency_errors() -> None:
    rows = _frame(pd.date_range("2021-01-01", periods=36, freq="MS", tz="UTC"))
    diag = _diag(rows, "MS", 12)
    _error(_rf(rows, diag, time_column="when"), "column_missing")
    _error(_rf(rows, diag, value_column="sales"), "column_missing")
    _error(_rf(rows.assign(y=["a"] * 36), diag), "value_not_numeric")
    _error(_rf(rows.assign(y=[True] * 36), diag), "value_not_numeric")
    _error(_rf(rows.assign(y=np.r_[np.inf, np.arange(35.0)]), diag), "value_not_numeric")
    _error(_rf(rows.assign(date=["not a date"] * 36), diag), "unparseable_time")
    _error(_rf(rows.assign(date=[None] * 36), diag), "freq_invalid")                 # no time to build a grid from
    _error(_rf(rows, "diagnostics"), "diagnostics_invalid")
    for field in ("freq", "season_length", "n_obs", "time_start", "freq_source"):
        broken = copy.deepcopy(diag)
        broken.pop(field)
        _error(_rf(rows, broken), "diagnostics_invalid")
    for field, value in (("n_obs", 36.0), ("season_length", 0), ("n_present", True), ("gap_share", "0"), ("freq_source", "x")):
        _error(_rf(rows, dict(diag, **{field: value})), "diagnostics_invalid")
    for kwargs in ({"max_gap_share": 1.5}, {"max_gap_share": None}, {"transform": "sqrt"}, {"min_seasons": 0},
                   {"season_length": 0}, {"season_length": 12.0}):
        _error(_rf(rows, diag, **kwargs), "diagnostics_invalid")


# --- fc.minimum_history ---------------------------------------------------------------------------------------------------------


def _mh(rows, diagnostics, min_seasons=2, min_points=36) -> dict:
    return dc.check_minimum_history(rows, diagnostics, min_seasons=min_seasons, min_points=min_points)


@pytest.mark.parametrize("n,min_points,status,failures", [
    (14, 36, "fail", ["min_points", "min_seasons"]),     # trap 12: 14 < 36 (3 x horizon 12) and < 24 (2 x m 12)
    (36, 36, "pass", []),                                # 36/36, and 36 >= 2 x 12
    (20, 9, "fail", ["min_seasons"]),                    # enough points for 3 x horizon 3, not two seasons
    (24, 9, "pass", []),                                 # boundary: 24 = 2 x 12
])
def test_minimum_history(n: int, min_points: int, status: str, failures: list) -> None:
    rows = _frame(pd.date_range("2013-01-01", periods=n, freq="MS", tz="UTC"), fmt="%Y-%m-%d")
    r = _mh(rows, _diag(rows, "MS", 12), min_points=min_points)
    _shape(r, "fc.minimum_history")
    assert r["status"] == status and r["details"]["failures"] == failures, r
    assert (r["details"]["n_obs"], r["details"]["needed"]) == (n, max(min_points, 24))
    _no_series_values(r, rows)


def test_minimum_history_counts_the_grid_not_the_rows_and_ignores_seasons_at_m_1() -> None:
    times = pd.date_range("2024-01-01", periods=40, freq="D", tz="UTC")
    rows = _frame(times.delete([5, 6, 7]), fmt="%Y-%m-%d")                  # 37 rows on a 40-point grid
    r = _mh(rows, _diag(rows, "D", 1, freqstr="24h"), min_points=40)
    assert r["status"] == "pass" and r["details"]["n_obs"] == 40 and r["details"]["m"] == 1, r
    assert _mh(rows, _diag(rows, "D", 1, freqstr="24h"), min_points=41)["details"]["failures"] == ["min_points"]


def test_minimum_history_reads_the_golden_fixture() -> None:
    rows, diag = _golden_rows(), _fx("ts_diagnostics.v1.golden.json")["valid"][0]
    assert _mh(rows, diag)["status"] == "pass"
    assert _rf(rows, diag)["status"] == "pass"


def test_minimum_history_errors() -> None:
    rows = _frame(pd.date_range("2013-01-01", periods=36, freq="MS", tz="UTC"))
    diag = _diag(rows, "MS", 12)
    _error(_mh(rows, dict(diag, time_column="when")), "column_missing")
    _error(_mh(rows, dict(diag, freq="M")), "freq_invalid")
    _error(_mh(rows.assign(date=["x"] * 36), diag), "unparseable_time")
    _error(_mh(rows, dict(diag, season_length=None)), "diagnostics_invalid")
    _error(_mh(rows, None), "diagnostics_invalid")
    _error(_mh(rows, diag, min_points=0), "diagnostics_invalid")
    _error(_mh(rows, diag, min_seasons=2.0), "diagnostics_invalid")


# --- fc.outlier_share (18.13 Q5) ------------------------------------------------------------------------------------------------


def _os(rows, diagnostics, max_share=0.05) -> dict:
    return dc.check_outlier_share(rows, diagnostics, max_share=max_share)


def _random_walk(n: int, drift: float, seed: int) -> np.ndarray:
    return 100 + np.cumsum(drift + np.random.default_rng(seed).normal(0, 1, n))


def _plant(y: np.ndarray, share: float, size: float, seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    at = rng.choice(len(y), int(round(share * len(y))), replace=False)
    out = y.copy()
    out[at] += size * rng.choice([-1.0, 1.0], len(at))
    return out


def _drafted_hampel_share(y: np.ndarray, k: int) -> float:
    """18.3's drafted rule (centre included, half-window k, threshold 3): what 18.13 C5 replaces."""
    s = pd.Series(y)
    med = s.rolling(2 * k + 1, center=True).median()
    mad = (s - med).abs().rolling(2 * k + 1, center=True).median()
    ok = med.notna() & mad.notna()
    return float(((s - med).abs() > 3 * 1.4826 * mad)[ok].mean())


def test_a_clean_random_walk_passes_where_the_drafted_hampel_warned() -> None:
    """18.13 C5's failing case: trap 11's process (random walk, drift 0.5, sigma 1, n 120, m 1)."""
    y = _random_walk(120, 0.5, 11)
    assert _drafted_hampel_share(y, 3) > 0.05                       # the draft warns on this series
    rows = _frame(pd.date_range("2015-01-31", periods=120, freq="ME", tz="UTC"), y, fmt="%Y-%m-%d")
    r = _os(rows, _diag(rows, "ME", 1))
    _shape(r, "fc.outlier_share")
    assert r["status"] == "pass", r
    assert (r["details"]["m_scan"], r["details"]["w"], r["details"]["n_scored"]) == (1, 7, 114)
    assert r["details"]["n_flagged"] == 0                            # threshold 2.5 or a mean trend flag 2
    assert set(r["details"]) == {"n_scored", "n_flagged", "m_scan", "w", "share", "max_share", "n_duplicated"}
    _no_series_values(r, rows)


def test_clean_random_walks_rarely_warn() -> None:
    warned = 0
    for seed in range(40):
        y = _random_walk(120, 0.5, 1000 + seed)
        rows = _frame(pd.date_range("2015-01-31", periods=120, freq="ME", tz="UTC"), y, fmt="%Y-%m-%d")
        warned += _os(rows, _diag(rows, "ME", 1))["status"] == "fail"
    assert warned == 0                                               # 18.13 Q5 measured 0.00 over 300 seeds


def test_six_percent_spikes_of_six_sigma_on_a_daily_random_walk_warn() -> None:
    """Golden 3's process (daily random walk, n 400, m 7) with 6 % of the points shifted by 6 sigma."""
    y = _plant(_random_walk(400, 0.0, 3), 0.06, 6.0, 30)
    rows = _frame(pd.date_range("2022-01-01", periods=400, freq="D", tz="UTC"), y, fmt="%Y-%m-%d")
    clean = _frame(pd.date_range("2022-01-01", periods=400, freq="D", tz="UTC"), _random_walk(400, 0.0, 3), fmt="%Y-%m-%d")
    assert _os(clean, _diag(clean, "D", 7, freqstr="24h"))["status"] == "pass"
    r = _os(rows, _diag(rows, "D", 7, freqstr="24h"))
    assert r["status"] == "fail" and r["details"]["share"] > 0.05, r
    assert (r["details"]["m_scan"], r["details"]["w"]) == (7, 7)
    assert (r["details"]["n_flagged"], r["details"]["n_scored"]) == (27, 394)   # threshold 2.5 gives 30, a mean trend 24


def test_six_percent_spikes_of_six_sigma_on_the_seasonal_golden_warn() -> None:
    rows = _golden_rows()
    diag = _fx("ts_diagnostics.v1.golden.json")["valid"][0]
    r = _os(rows, diag)
    assert r["status"] == "pass" and (r["details"]["m_scan"], r["details"]["w"]) == (12, 13), r
    assert (r["details"]["n_flagged"], r["details"]["n_scored"]) == (0, 132)    # threshold 2.5 or a mean trend flag 2
    spiked = rows.assign(y=_plant(rows["y"].to_numpy(), 0.06, 6.0, 12))
    r = _os(spiked, diag)
    assert r["status"] == "fail", r
    assert (r["details"]["n_flagged"], r["details"]["n_scored"]) == (10, 132)   # a mean trend flags 9


def test_the_neighbour_medians_in_blocks_equal_the_whole_matrix(monkeypatch) -> None:
    """The trend is computed in blocks of centres to bound memory (m 8760 hourly); a tiny block gives the same counts."""
    rows, diag = _golden_rows(), _fx("ts_diagnostics.v1.golden.json")["valid"][0]
    spiked = rows.assign(y=_plant(rows["y"].to_numpy(), 0.06, 6.0, 12))
    g3 = _frame(pd.date_range("2022-01-01", periods=400, freq="D", tz="UTC"), _plant(_random_walk(400, 0.0, 3), 0.06, 6.0, 30),
                fmt="%Y-%m-%d")
    cases = [(rows, diag), (spiked, diag), (g3, _diag(g3, "D", 7, freqstr="24h"))]
    whole = [_os(r, d)["details"] for r, d in cases]
    monkeypatch.setattr(dc, "NEIGHBOUR_BLOCK", 50)                  # 50 cells: 4 centres of w 13 or 8 of w 7 per block
    assert [_os(r, d)["details"] for r, d in cases] == whole
    assert [(d["n_flagged"], d["n_scored"]) for d in whole] == [(0, 132), (10, 132), (27, 394)]


def test_the_share_boundary_passes_at_equality() -> None:
    """Q5 warns when the share exceeds max_share: 3 of 60 scored is 0.05 exactly, a pass."""
    y = np.random.default_rng(8).normal(0, 1, 66)
    y[[15, 30, 45]] += 20.0
    rows = _frame(pd.date_range("2024-01-01", periods=66, freq="D", tz="UTC"), y, fmt="%Y-%m-%d")
    r = _os(rows, _diag(rows, "D", 1, freqstr="24h"))
    assert r["status"] == "pass" and (r["details"]["n_flagged"], r["details"]["n_scored"]) == (3, 60), r


def test_the_scan_falls_back_to_m_1_on_a_short_seasonal_history() -> None:
    """m_scan = m only when n_obs - 2 floor(w/2) >= 3m: 40 monthly points with m 12 leave 28 < 36."""
    y = 100 + 10 * np.sin(2 * np.pi * np.arange(40) / 12) + np.random.default_rng(5).normal(0, 1, 40)
    rows = _frame(pd.date_range("2013-01-01", periods=40, freq="MS", tz="UTC"), y, fmt="%Y-%m-%d")
    r = _os(rows, _diag(rows, "MS", 12))
    assert (r["details"]["m_scan"], r["details"]["w"], r["details"]["n_scored"]) == (1, 7, 34), r
    rows48 = _frame(pd.date_range("2013-01-01", periods=48, freq="MS", tz="UTC"), np.r_[y, y[:8]], fmt="%Y-%m-%d")
    r = _os(rows48, _diag(rows48, "MS", 12))
    assert (r["details"]["m_scan"], r["details"]["w"], r["details"]["n_scored"]) == (12, 13, 36), r   # 48 - 12 = 36 >= 36


@pytest.mark.parametrize("gaps,n_scored", [
    ([10, 15, 16, 17], 20),     # 24 interior points less 4 gaps; points 13, 14 and 18 keep exactly 3 present neighbours
    ([12, 15, 16, 17], 19),     # point 14's neighbours 11-13 and 15-17 hold 2 present values: unscored
])
def test_a_point_needs_its_value_and_half_its_neighbours_to_be_scored(gaps: list, n_scored: int) -> None:
    """Leave-centre-out trend over w - 1 = 6 neighbours, at least 3 present; a gap is unscored, as are the 3 edge points."""
    y = np.random.default_rng(8).normal(0, 1, 30)
    y[gaps] = np.nan
    rows = _frame(pd.date_range("2024-01-01", periods=30, freq="D", tz="UTC"), y, fmt="%Y-%m-%d")
    r = _os(rows, _diag(rows, "D", 1, freqstr="24h"))
    assert r["details"]["n_scored"] == n_scored, r


def test_a_single_spike_is_flagged_with_the_centre_left_out() -> None:
    y = np.random.default_rng(4).normal(0, 1, 60)
    y[30] += 8.0
    rows = _frame(pd.date_range("2024-01-01", periods=60, freq="D", tz="UTC"), y, fmt="%Y-%m-%d")
    r = _os(rows, _diag(rows, "D", 1, freqstr="24h"))
    assert r["status"] == "pass" and r["details"]["n_flagged"] >= 1, r
    assert _os(rows, _diag(rows, "D", 1, freqstr="24h"), max_share=0.0)["status"] == "fail"


def test_outlier_share_errors() -> None:
    rows = _frame(pd.date_range("2024-01-01", periods=60, freq="D", tz="UTC"), np.full(60, 5.0))
    diag = _diag(rows, "D", 1, freqstr="24h")
    _error(_os(rows, diag), "metric_undefined")                                    # MAD 0
    short = _frame(pd.date_range("2024-01-01", periods=6, freq="D", tz="UTC"))
    _error(_os(short, _diag(short, "D", 1, freqstr="24h")), "metric_undefined")     # nothing scored
    _error(_os(rows, dict(diag, value_column="sales")), "column_missing")
    _error(_os(rows.assign(y=["a"] * 60), diag), "value_not_numeric")
    _error(_os(rows, dict(diag, freq="H")), "freq_invalid")
    _error(_os(rows.assign(date=["x"] * 60), diag), "unparseable_time")
    _error(_os(rows, dict(diag, season_length="7")), "diagnostics_invalid")
    _error(_os(rows, diag, max_share=-0.1), "diagnostics_invalid")


# --- the template and its golden fixtures (18.4, 18.13 Q5) ----------------------------------------------------------------------


def _template() -> dict:
    return json.loads((PACK / "templates" / "ts_diagnostics.v1.schema.json").read_text(encoding="utf-8"))


def test_the_template_and_its_goldens() -> None:
    template = _template()
    Draft202012Validator.check_schema(template)
    assert template["$id"] == "art-contract:ts_diagnostics.v1"
    golden = _fx("ts_diagnostics.v1.golden.json")
    assert golden["schema"] == "ts_diagnostics.v1" and golden["valid"]
    validator = Draft202012Validator(template)
    for body in golden["valid"]:
        assert list(validator.iter_errors(body)) == []
    names = {case["name"] for case in golden["invalid"]}
    assert {f"missing_{f}" for f in template["required"]} <= names
    assert {"outliers_method_hampel", "gap_fill_zero", "carries_a_row_value", "outliers_carry_positions"} <= names
    for case in golden["invalid"]:
        errors = list(validator.iter_errors(case["instance"]))
        assert [e.validator for e in errors] == [case["validator"]], case["name"]


def test_the_template_has_the_frozen_fields_and_no_prereg() -> None:
    t = _template()
    assert t["required"] == ["schema_version", "time_column", "value_column", "freq", "freq_source", "season_length",
                             "season_length_source", "n_obs", "n_present", "n_missing", "n_duplicated", "gap_share",
                             "time_start", "time_end", "gap_fill", "stl", "stationarity", "outliers", "box_cox_lambda"]
    assert "prereg" not in t["properties"] and t["additionalProperties"] is False
    assert t["properties"]["outliers"]["properties"]["method"] == {"const": "remainder_mad"}
    assert "zero" not in t["properties"]["gap_fill"]["properties"]["method"]["enum"]
