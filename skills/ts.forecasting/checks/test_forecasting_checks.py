"""Pack tests of the ts.forecasting checks, templates and rubric (docs/contracts/M5b.md Revision 18 sections 18.3-18.5 and 18.10
row t2, as amended by section 18.13).

Each check: pass, fail, each `error` code and the boundary. The scores, the Guerrero grid, the conformal bounds and the Ljung-Box
statistic are recomputed here by plain-Python loops written apart from the module (or from hand-computed numbers), so a test
does not grade the module with itself. Each template against its golden fixtures (`fixtures/*.golden.json`). Trap 11's bodies
(`fixtures/trap_11_*`, kept here for t4) give the outcomes section 18.8 freezes, with 18.13 C1's two standard errors.
"""
from __future__ import annotations

import ast
import copy
import importlib.util
import json
import math
import statistics
import sys
from fractions import Fraction
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import yaml
from jsonschema import Draft202012Validator
from pandas.tseries.frequencies import to_offset
from scipy import stats

HERE = Path(__file__).resolve().parent
PACK = HERE.parent
ROOT = PACK.parents[1]
FIXTURES = HERE / "fixtures"
sys.path.insert(0, str(HERE))

import forecasting_checks as fc  # noqa: E402

TS = "%Y-%m-%dT%H:%M:%SZ"
ORDER = ["naive", "seasonal_naive", "drift", "ets_auto", "arima_auto", "theta", "mstl_ets", "ensemble_mean", "chronos2",
         "timesfm"]
REQUIRED = ["naive", "seasonal_naive", "drift", "ets_auto", "arima_auto"]


def _fx(name: str):
    path = FIXTURES / name
    return pd.read_csv(path) if name.endswith(".csv") else json.loads(path.read_text(encoding="utf-8"))


def _shape(result: dict, check_id: str) -> None:
    assert set(result) == {"check_id", "status", "message", "details", "citation"}
    assert result["check_id"] == check_id and result["citation"]
    json.dumps(result, allow_nan=False)                                  # strict JSON: the kernel writes checks.json canonically


def _error(result: dict, code: str) -> None:
    assert (result["status"], result["message"], result["details"]["error"]) == ("error", code, code), result


# --- builders, written apart from the module ------------------------------------------------------------------------------------


def _grid(n: int, freq: str = "MS", start: str = "2013-01-01") -> pd.DatetimeIndex:
    return pd.date_range(pd.Timestamp(start, tz="UTC"), periods=n, freq=freq)


def _series(n: int = 48, seed: int = 0) -> list[float]:
    rng = np.random.default_rng(seed)
    return [round(100 + 0.5 * t + 10 * math.sin(2 * math.pi * t / 12) + float(rng.normal()), 6) for t in range(n)]


def _rows(y: list[float], freq: str = "MS", start: str = "2013-01-01", absent: tuple[int, ...] = ()) -> pd.DataFrame:
    g = _grid(len(y), freq, start)
    keep = [i for i in range(len(y)) if i not in absent]
    return pd.DataFrame({"date": [g[i].strftime("%Y-%m-%d") for i in keep], "y": [y[i] for i in keep]})


def _diag(n: int, m: int, freq: str = "MS", start: str = "2013-01-01") -> dict:
    g = _grid(n, freq, start)
    return {"schema_version": 1, "time_column": "date", "value_column": "y", "freq": to_offset(freq).freqstr,
            "freq_source": "inferred", "season_length": m, "season_length_source": "inferred", "n_obs": n,
            "time_start": g[0].strftime(TS), "time_end": g[-1].strftime(TS)}


def _spec(n: int, h: int, m: int, w: int, *, freq: str = "MS", start: str = "2013-01-01", requested: int | None = None) -> dict:
    """The hand formula of 18.3: e_j = n - (W - j + 1) * step, step = h."""
    g = _grid(n, freq, start)
    origins = []
    for j in range(1, w + 1):
        e = n - (w - j + 1) * h
        origins.append({"index": j, "train_start": g[0].strftime(TS), "train_end": g[e - 1].strftime(TS),
                        "test_start": g[e].strftime(TS), "test_end": g[e + h - 1].strftime(TS), "n_train": e})
    return {"schema_version": 1, "scheme": "rolling_origin_expanding", "horizon": h, "step": h, "n": n,
            "freq": to_offset(freq).freqstr, "season_length": m, "n_windows": w, "n_windows_requested": requested,
            "n_windows_rule": fc.N_WINDOWS_RULE, "min": 3, "time_column": "date", "value_column": "y", "origins": origins}


def _py_scale(y: list[float], e: int, m: int, metric: str) -> float | None:
    if metric not in ("mase", "rmsse"):
        return None
    d = [y[t] - y[t - m] for t in range(m, e) if not (math.isnan(y[t]) or math.isnan(y[t - m]))]
    return statistics.fmean(abs(v) for v in d) if metric == "mase" else math.sqrt(statistics.fmean(v * v for v in d))


def _py_score(y: list[float], e: int, points: list[float], metric: str, scale: float | None) -> float:
    pairs = [(y[e + k], p) for k, p in enumerate(points) if not math.isnan(y[e + k])]
    err = [a - p for a, p in pairs]
    if metric == "mase":
        return statistics.fmean(abs(v) for v in err) / scale
    if metric == "rmsse":
        return math.sqrt(statistics.fmean(v * v for v in err)) / scale
    if metric == "mae":
        return statistics.fmean(abs(v) for v in err)
    if metric == "rmse":
        return math.sqrt(statistics.fmean(v * v for v in err))
    return statistics.fmean(0.0 if a == p == 0 else 200 * abs(a - p) / (abs(a) + abs(p)) for a, p in pairs)


def _benchmarks(y: list[float], e: int, h: int, m: int) -> dict[str, list[float]]:
    drift = (y[e - 1] - y[0]) / (e - 1)
    return {"naive": [y[e - 1]] * h, "seasonal_naive": [y[e - m + (k % m)] for k in range(h)],
            "drift": [y[e - 1] + (k + 1) * drift for k in range(h)]}


def _prereg(metric: str = "mase", transform: str = "none", m: int = 12, h: int = 12) -> dict:
    return {"primary_metric": metric, "baselines": REQUIRED,
            "locked": {"horizon": h, "season_length": m, "transform": transform, "complexity_order": ORDER,
                       "interval_levels": [0.8, 0.95], "selection_rule": "lowest mean backtest metric; within one SE the simpler",
                       "backtest": {"scheme": "rolling_origin_expanding", "step": h, "n_windows_requested": None,
                                    "n_windows_default": fc.N_WINDOWS_RULE, "min": 3}}}


def _model(name: str, y: list[float], spec: dict, points: list[list[float]], metric: str, *, status: str = "ok",
           members: list[str] | None = None) -> dict:
    per, scores = [], []
    for o, pts in zip(spec["origins"], points, strict=True):
        scale = _py_scale(y, o["n_train"], spec["season_length"], metric)
        s = _py_score(y, o["n_train"], pts, metric, scale)
        per.append({"index": o["index"], "point": pts, "intervals": None, "scale": scale, "score": s})
        scores.append(s)
    return {"name": name, "family": f"test model {name}", "status": status, "failure": None if status == "ok" else "fit failed",
            "members": members, "per_origin": per,
            "summary": {"mean": statistics.fmean(scores), "sd": statistics.stdev(scores), "n": len(scores)}}


def _transforms(y: list[float], spec: dict, transform: str) -> list[dict]:
    out = []
    for o in spec["origins"]:
        if transform == "box_cox_auto":
            out.append(fc.guerrero(y[:o["n_train"]], spec["season_length"]))
        else:
            out.append({"kind": transform, "lambda": None, "fallback": None})
    return out


def _backtest(y: list[float], spec: dict, models: dict[str, list[list[float]]], *, metric: str = "mase",
              transform: str = "none") -> dict:
    origins = [dict(o, transform=t) for o, t in zip(spec["origins"], _transforms(y, spec, transform), strict=True)]
    return {"schema_version": 1, "prereg": _prereg(metric, transform, spec["season_length"], spec["horizon"]), "metric": metric,
            "horizon": spec["horizon"], "season_length": spec["season_length"], "transform": transform, "origins": origins,
            "models": [_model(n, y, spec, p, metric) for n, p in models.items()], "seed": 7}


def _baseline_points(y: list[float], spec: dict) -> dict[str, list[list[float]]]:
    h, m = spec["horizon"], spec["season_length"]
    per = [_benchmarks(y, o["n_train"], h, m) for o in spec["origins"]]
    out = {k: [p[k] for p in per] for k in ("naive", "seasonal_naive", "drift")}
    out["ets_auto"] = [[v + 0.25 for v in p["seasonal_naive"]] for p in per]
    out["arima_auto"] = [[a + (b - c) for a, b, c in zip(p["seasonal_naive"], p["drift"], p["naive"], strict=True)] for p in per]
    return out


def _case(n: int = 48, h: int = 6, m: int = 12, w: int = 4, metric: str = "mase", transform: str = "none", seed: int = 0):
    y = _series(n, seed)
    spec = _spec(n, h, m, w)
    return y, _rows(y), _diag(n, m), spec, _backtest(y, spec, _baseline_points(y, spec), metric=metric, transform=transform)


def _scored(name: str, scores: list[float], *, status: str = "ok", members: list[str] | None = None) -> dict:
    """A ts_backtest.v1 model given its per-origin scores only (what the selection checks read)."""
    return {"name": name, "family": "scores only", "status": status, "failure": None, "members": members,
            "per_origin": [{"index": i + 1, "point": [0.0], "intervals": None, "scale": 1.0, "score": s}
                           for i, s in enumerate(scores)],
            "summary": {"mean": statistics.fmean(scores), "sd": statistics.stdev(scores), "n": len(scores)}}


def _scores_bt(models: list[dict], metric: str = "mase") -> dict:
    w = len(models[0]["per_origin"])
    origins = [{"index": i + 1, "n_train": 24 + i, "transform": {"kind": "none", "lambda": None, "fallback": None}}
               for i in range(w)]
    return {"schema_version": 1, "prereg": _prereg(metric), "metric": metric, "horizon": 1, "season_length": 12,
            "transform": "none", "origins": origins, "models": models, "seed": 7}


# --- the module: its imports, its constants, its error codes --------------------------------------------------------------------


def test_the_module_imports_numpy_pandas_scipy_and_the_standard_library_only() -> None:
    tree = ast.parse((HERE / "forecasting_checks.py").read_text(encoding="utf-8"))
    roots = {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    roots |= {n.module.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module}
    assert roots <= {"__future__", "math", "typing", "fractions", "functools", "numpy", "pandas", "scipy"}, roots


def test_the_ruled_constants() -> None:
    assert (fc.BEAT_SE, fc.Z_BAND) == (2.0, 1.645)                                           # 18.13 Q1, Q2 (C1, C4)
    assert fc.BENCHMARKS == ("naive", "seasonal_naive", "drift")
    assert fc.ENSEMBLE_MEMBERS == ("ets_auto", "arima_auto", "theta")                         # C9
    assert fc.LAMBDA_GRID[0] == -0.9 and fc.LAMBDA_GRID[-1] == 2.0 and len(fc.LAMBDA_GRID) == 291   # Q4
    assert fc.N_WINDOWS_RULE == _template("ts_backtest_spec.v1")["properties"]["n_windows_rule"]["const"]


def test_every_error_code_the_module_raises_is_registered() -> None:
    from ds_agents.checks.models import CHECK_ERROR_CODES

    tree = ast.parse((HERE / "forecasting_checks.py").read_text(encoding="utf-8"))
    codes = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            at = {"CheckError": 0, "_need": 1}.get(node.func.id)
            if at is not None and len(node.args) > at and isinstance(node.args[at], ast.Constant):
                codes.add(node.args[at].value)
    assert codes and codes <= CHECK_ERROR_CODES, codes - CHECK_ERROR_CODES
    assert {"backtest_invalid", "metric_undefined", "lags_too_few", "forecast_checks_invalid", "spec_invalid"} <= codes


# --- the grid helper (18.3; the copy t4 pins against ts.diagnostics') -----------------------------------------------------------


@pytest.mark.parametrize("freq,n", [("MS", 30), ("ME", 30), ("W-SUN", 30), ("B", 30), ("15min", 50), ("QS-JAN", 12)])
def test_regular_grid_infers_the_frequency(freq: str, n: int) -> None:
    g = pd.date_range(pd.Timestamp("2020-01-01", tz="UTC"), periods=n, freq=freq)
    times = pd.Series(g.strftime(TS)).drop(index=[3, 7])                                 # two gaps
    _, grid, freqstr = fc.regular_grid(times, None)
    assert freqstr == to_offset(freq).freqstr and len(grid) == n


def test_regular_grid_refuses_the_old_aliases_and_a_sub_second_step() -> None:
    times = pd.Series(["2020-01-31", "2020-02-29"])
    for old in ("M", "Q", "Y", "A", "H", "T"):
        with pytest.raises(ValueError, match="^freq_invalid$"):
            fc.regular_grid(times, old)
    with pytest.raises(ValueError, match="^freq_invalid$"):
        fc.regular_grid(pd.Series(["2020-01-01T00:00:00.000", "2020-01-01T00:00:00.500"]), None)
    with pytest.raises(ValueError, match="^unparseable_time$"):
        fc.regular_grid(pd.Series(["not a time", "2020-01-01"]), None)


# --- fc.backtest_windows_min ----------------------------------------------------------------------------------------------------


def test_backtest_windows_min_passes_at_the_boundary_e_min() -> None:
    # m 12, h 4: e_min = max(4, 24, 20) = 24; n 40 with W 4 leaves e_1 = 24 (18.13 C7's failing case, now fitting)
    r = fc.check_backtest_windows_min(_spec(40, 4, 12, 4), _diag(40, 12), 3)
    _shape(r, "fc.backtest_windows_min")
    assert r["status"] == "pass", r
    assert (r["details"]["e_min"], r["details"]["n_train_first"]) == (24, 24)


def test_backtest_windows_min_fails_below_e_min_and_states_the_history_needed() -> None:
    r = fc.check_backtest_windows_min(_spec(40, 4, 12, 5, requested=5), _diag(40, 12), 3)     # e_1 = 20 < 24
    assert r["status"] == "fail" and r["details"]["history_needed"] == 24 + 5 * 4
    assert "44" in r["message"]
    m1 = fc.check_backtest_windows_min(_spec(30, 6, 1, 3), _diag(30, 1), 3)                   # m 1: e_min = max(6, 2, 9) = 9
    assert m1["status"] == "pass" and m1["details"]["e_min"] == 9


def test_backtest_windows_min_fails_under_min_windows() -> None:
    r = fc.check_backtest_windows_min(_spec(60, 12, 12, 2), _diag(60, 12), 3)
    assert r["status"] == "fail" and r["details"]["n_windows"] == 2
    assert r["details"]["history_needed"] == 24 + 3 * 12


def test_backtest_windows_min_no_window_fails_with_the_history_needed() -> None:
    # n 24, m 12, h 1: e_min = 24, so W = min(8, 12, (24 - 24) // 1) = 0; the owner sees the history needed, not spec_invalid
    assert fc.expected_windows(24, 1, 12, None, 8) == 0
    r = fc.check_backtest_windows_min(_spec(24, 1, 12, 0), _diag(24, 12), 3)
    _shape(r, "fc.backtest_windows_min")
    assert r["status"] == "fail", r
    assert (r["details"]["n_windows"], r["details"]["n_train_first"], r["details"]["history_needed"]) == (0, None, 24 + 3 * 1)
    assert "a history of 27 points; the series has 24" in r["message"]


def test_backtest_windows_min_spec_invalid() -> None:
    spec = _spec(40, 4, 12, 4)
    _error(fc.check_backtest_windows_min({k: v for k, v in spec.items() if k != "n_windows"}, _diag(40, 12), 3), "spec_invalid")
    spec["origins"].pop()
    _error(fc.check_backtest_windows_min(spec, _diag(40, 12), 3), "spec_invalid")
    _error(fc.check_backtest_windows_min(_spec(40, 4, 12, 4), {"freq": "MS"}, 3), "diagnostics_invalid")


# --- fc.backtest_spec_matches ---------------------------------------------------------------------------------------------------


def _matches(spec: dict, diag: dict, requested: int | None = None, h: int | None = None) -> dict:
    h = spec["horizon"] if h is None else h
    return fc.check_backtest_spec_matches(spec, diag, "rolling_origin_expanding", h, h, requested, 8, 3)


@pytest.mark.parametrize("n,h,m,w", [(144, 12, 12, 6), (400, 14, 7, 8), (120, 12, 12, 5), (40, 4, 12, 4), (72, 12, 12, 3)])
def test_backtest_spec_matches_the_default_windows_formula(n: int, h: int, m: int, w: int) -> None:
    # 18.13 Q6: W = min(8, n // (2h), (n - e_min) // h); the goldens' W unchanged (6, 8, 5), C7's n 40 case 4, not 5
    r = _matches(_spec(n, h, m, w), _diag(n, m))
    _shape(r, "fc.backtest_spec_matches")
    assert r["status"] == "pass", r
    assert r["details"]["n_windows"] == w


@pytest.mark.parametrize("w", [3, 6, 8])
def test_backtest_spec_matches_an_owner_w_and_the_origin_formula(w: int) -> None:
    n, h, m = 200, 10, 12
    spec = _spec(n, h, m, w, requested=w)
    assert _matches(spec, _diag(n, m), requested=w)["status"] == "pass"
    assert [o["n_train"] for o in spec["origins"]] == [n - (w - j + 1) * h for j in range(1, w + 1)]
    moved = copy.deepcopy(spec)
    moved["origins"][0]["test_start"] = moved["origins"][1]["test_start"]
    r = _matches(moved, _diag(n, m), requested=w)
    assert r["status"] == "fail" and "origins" in r["details"]["mismatched"]


def test_backtest_spec_matches_fails_each_field_by_name() -> None:
    base = _spec(144, 12, 12, 6)
    for field, value in [("scheme", "rolling_origin_sliding"), ("n", 143), ("freq", "ME"), ("season_length", 1),
                         ("n_windows", 5), ("min", 2), ("n_windows_rule", "min(8, floor(n / (2 * horizon)))")]:
        spec = dict(base, **{field: value})
        r = _matches(spec, _diag(144, 12))
        assert r["status"] == "fail" and field in r["details"]["mismatched"], field
    assert _matches(base, _diag(144, 12), h=6)["status"] == "fail"                          # horizon arg differs


def test_backtest_spec_matches_diagnostics_invalid_and_spec_invalid() -> None:
    diag = _diag(144, 12)
    diag["n_obs"] = 140                                                                    # the rebuilt grid has 144 points
    _error(_matches(_spec(144, 12, 12, 6), diag), "diagnostics_invalid")
    spec = _spec(144, 12, 12, 6)
    spec["origins"][2] = "x"
    _error(_matches(spec, _diag(144, 12)), "spec_invalid")


# --- scores, scales and the Guerrero grid ---------------------------------------------------------------------------------------


def test_the_scores_recompute_with_a_gap_in_a_test_window() -> None:
    y = [10.0, 12.0, 11.0, 13.0, 12.0, 14.0, float("nan"), 15.0, 14.0, 16.0]
    arr = np.array(y)
    # MASE scale, lag 2 over the 6-point training window: |11-10|, |13-12|, |12-11|, |14-13| -> 1
    assert fc.scale(arr, 6, 2, "mase") == 1.0
    assert fc.scale(arr, 6, 2, "rmsse") == 1.0
    pts = [14.0, 14.0, 14.0, 14.0]                                                          # test 6..9, position 6 a gap
    assert fc.score(arr, 6, pts, "mase", 1.0)[0] == pytest.approx((1 + 0 + 2) / 3, rel=1e-12)
    assert fc.score(arr, 6, pts, "rmse", None)[0] == pytest.approx(math.sqrt(5 / 3), rel=1e-12)
    assert fc.score(arr, 6, pts, "smape", None)[0] == pytest.approx(
        statistics.fmean([200 / 29, 0.0, 400 / 30]), rel=1e-12)
    assert fc.score(np.array([0.0, 0.0]), 1, [0.0], "smape", None) == (0.0, 1)              # Q8: 0 when y = y_hat = 0, counted


def test_a_zero_scale_and_an_empty_test_window_are_metric_undefined() -> None:
    with pytest.raises(fc.CheckError) as info:
        fc.scale(np.array([5.0, 5.0, 5.0, 5.0, 6.0]), 4, 1, "mase")
    assert info.value.code == "metric_undefined"
    with pytest.raises(fc.CheckError) as info:
        fc.score(np.array([1.0, 2.0, float("nan")]), 2, [3.0], "mae", None)
    assert info.value.code == "metric_undefined"


def _py_guerrero(window: list[float], m: int) -> float:
    """forecast::BoxCox.lambda's guer.cv as 18.13 Q4 rules it, in plain Python over the 291-point grid."""
    r = max(m, 2)
    k = len(window) // r
    tail = window[len(window) - k * r:]
    subs = [[v for v in tail[i * r:(i + 1) * r] if not math.isnan(v)] for i in range(k)]
    subs = [s for s in subs if len(s) >= 2]
    best, best_cv = None, math.inf
    for j in range(-90, 201):
        lam = j / 100
        rat = [statistics.stdev(s) / statistics.fmean(s) ** (1 - lam) for s in subs]
        cv = statistics.stdev(rat) / statistics.fmean(rat)
        if cv < best_cv * (1 - 1e-12):
            best, best_cv = lam, cv
    return best


def test_guerrero_is_end_aligned_and_exact_on_a_proportional_window() -> None:
    # subseries (1, 3), (2, 6), (4, 12) counted back from the end: sd / mean is constant, so CV(0) = 0 and lambda is 0; a
    # start-aligned split would read (99, 1), (3, 2), (6, 4) instead
    rec = fc.guerrero([99.0, 1.0, 3.0, 2.0, 6.0, 4.0, 12.0], 2)
    assert rec == {"kind": "box_cox", "lambda": 0.0, "fallback": None}


@pytest.mark.parametrize("seed", [0, 1, 2])
def test_guerrero_matches_a_plain_python_grid(seed: int) -> None:
    rng = np.random.default_rng(seed)
    t = np.arange(60)
    window = list(np.round((50 + t) * np.exp(rng.normal(0, 0.05 + 0.002 * t)), 6))
    window[17] = float("nan")
    rec = fc.guerrero(window, 12)
    assert rec["kind"] == "box_cox" and rec["lambda"] == pytest.approx(_py_guerrero(window, 12), abs=1e-12)


def test_guerrero_fallbacks() -> None:
    assert fc.guerrero([1.0, 2.0, 0.0, 4.0, 5.0, 6.0], 2) == {"kind": "none", "lambda": None, "fallback": "non_positive_values"}
    assert fc.guerrero([1.0, 2.0, 3.0, 4.0, 5.0], 4) == {"kind": "none", "lambda": None, "fallback": "too_few_subseries"}
    # a subseries with fewer than 2 present values is dropped: (nan, nan) leaves one subseries
    nan = float("nan")
    assert fc.guerrero([nan, nan, 3.0, 4.0], 2)["fallback"] == "too_few_subseries"


def test_guerrero_acceptance_is_tolerant_within_one_part_in_1e9() -> None:
    cvs = np.full(len(fc.LAMBDA_GRID), 2.0)
    cvs[100], cvs[150], cvs[200] = 1.0, 1.0 + 5e-10, 1.0 + 1e-8
    assert fc._lambda_accepted(float(fc.LAMBDA_GRID[100]), cvs)
    assert fc._lambda_accepted(float(fc.LAMBDA_GRID[150]), cvs)                             # a near tie: accepted
    assert not fc._lambda_accepted(float(fc.LAMBDA_GRID[200]), cvs)
    assert not fc._lambda_accepted(0.105, cvs)                                              # not a grid value


# --- fc.baselines_present -------------------------------------------------------------------------------------------------------


def _present(bt: dict, spec: dict, rows: pd.DataFrame, diag: dict) -> dict:
    return fc.check_baselines_present(bt, spec, rows, diag, REQUIRED)


@pytest.mark.parametrize("metric", ["mase", "rmsse", "smape", "mae", "rmse"])
def test_baselines_present_passes_when_every_score_recomputes(metric: str) -> None:
    _, rows, diag, spec, bt = _case(metric=metric)
    r = _present(bt, spec, rows, diag)
    _shape(r, "fc.baselines_present")
    assert r["status"] == "pass", r
    assert r["details"]["missing"] == r["details"]["mismatched"] == []


def test_baselines_present_traces_the_box_cox_lambda_per_origin() -> None:
    y, rows, diag, spec, bt = _case(transform="box_cox_auto")
    assert _present(bt, spec, rows, diag)["status"] == "pass"
    assert {o["transform"]["kind"] for o in bt["origins"]} == {"box_cox"}
    whole = fc.guerrero(y, 12)                                                               # a whole-series lambda: a leak
    for o in bt["origins"]:
        o["transform"] = dict(whole)
    if any(fc.guerrero(y[:o["n_train"]], 12) != whole for o in spec["origins"]):
        r = _present(bt, spec, rows, diag)
        assert r["status"] == "fail" and r["details"]["transform_mismatch"]


def test_baselines_present_fails_a_missing_or_failed_required_model() -> None:
    _, rows, diag, spec, bt = _case()
    gone = copy.deepcopy(bt)
    gone["models"] = [m for m in gone["models"] if m["name"] != "arima_auto"]
    r = _present(gone, spec, rows, diag)
    assert r["status"] == "fail" and r["details"]["missing"] == ["arima_auto"] and "arima_auto" in r["message"]
    failed = copy.deepcopy(bt)
    failed["models"][3].update(status="failed", failure="every fit failed", per_origin=[], summary=None)
    r = _present(failed, spec, rows, diag)
    assert r["status"] == "fail" and r["details"]["not_ok"] == ["ets_auto"]


def test_baselines_present_fails_a_misreported_score_scale_or_summary() -> None:
    _, rows, diag, spec, bt = _case()
    for path in (("per_origin", 1, "score"), ("per_origin", 0, "scale"), ("summary", "mean"), ("summary", "sd")):
        body = copy.deepcopy(bt)
        node = body["models"][2]
        for key in path[:-1]:
            node = node[key]
        node[path[-1]] *= 1 + 1e-6
        r = _present(body, spec, rows, diag)
        assert r["status"] == "fail" and r["details"]["mismatched"][0]["model"] == "drift", path
    exact = copy.deepcopy(bt)
    exact["models"][2]["per_origin"][1]["score"] *= 1 + 5e-10                                # inside 1e-9 * max(1, |x|)
    assert _present(exact, spec, rows, diag)["status"] == "pass"


def test_baselines_present_scores_leave_a_test_gap_out() -> None:
    y = _series(48)
    y[40] = float("nan")
    spec = _spec(48, 6, 12, 4)
    bt = _backtest(y, spec, _baseline_points(y, spec))
    assert _present(bt, spec, _rows(y, absent=(40,)), _diag(48, 12))["status"] == "pass"
    filled = copy.deepcopy(bt)                                                                # scored against a filled value
    y2 = list(y)
    y2[40] = 120.0
    filled["models"] = [_model(m["name"], y2, spec, [p["point"] for p in m["per_origin"]], "mase") for m in bt["models"]]
    assert _present(filled, spec, _rows(y, absent=(40,)), _diag(48, 12))["status"] == "fail"


def test_baselines_present_fails_an_incomplete_model_and_a_metric_not_the_prereg() -> None:
    _, rows, diag, spec, bt = _case()
    short = copy.deepcopy(bt)
    short["models"][0]["per_origin"][0]["point"].pop()
    r = _present(short, spec, rows, diag)
    assert r["status"] == "fail" and r["details"]["incomplete"] == ["naive"]
    other = copy.deepcopy(bt)
    other["prereg"]["primary_metric"] = "rmse"
    r = _present(other, spec, rows, diag)
    assert r["status"] == "fail" and r["details"]["metric_matches_prereg"] is False


def test_baselines_present_fails_a_transform_not_the_locked_one() -> None:
    # review w31 p5: box_cox_auto locked, the backtest run under none, the prereg echo kept as locked
    rows, diag = _fx("trap_11_twin_series.csv"), _fx("trap_11_twin_diagnostics.json")
    spec = _fx("trap_11_twin_backtest_spec.json")
    base = copy.deepcopy(TRAP["twin"]["baseline_backtest"])
    assert base["prereg"]["locked"]["transform"] == "box_cox_auto"
    assert _present(base, spec, rows, diag)["details"]["transform_matches_prereg"] is True
    base["transform"] = "none"
    for o in base["origins"]:
        o["transform"] = {"kind": "none", "lambda": None, "fallback": None}
    r = _present(base, spec, rows, diag)
    assert r["status"] == "fail" and r["details"]["transform_matches_prereg"] is False
    assert r["details"]["transform_mismatch"] == []                                          # each origin agrees with `none`


def test_baselines_present_errors() -> None:
    y, rows, diag, spec, bt = _case()
    _error(_present({"models": "x"}, spec, rows, diag), "backtest_invalid")
    _error(_present(bt, spec, rows.rename(columns={"y": "sales"}), diag), "column_missing")
    _error(_present(bt, spec, rows.assign(y="n/a"), diag), "value_not_numeric")
    _error(_present(bt, spec, rows.assign(date="soon"), diag), "unparseable_time")
    flat = list(y)
    flat[:24] = [100.0] * 24
    flat_spec = _spec(48, 6, 12, 4)
    flat_bt = copy.deepcopy(bt)
    for mdl in flat_bt["models"]:
        mdl["per_origin"][0]["scale"] = 0.0
    _error(_present(flat_bt, flat_spec, _rows(flat), diag), "metric_undefined")             # origin 1's MASE scale is 0
    shifted = _diag(48, 12)
    shifted["time_start"] = _grid(48, "MS", "2013-02-01")[0].strftime(TS)
    _error(_present(bt, spec, rows, shifted), "diagnostics_invalid")


# --- fc.rolling_origin_used (baselines only, 18.13 Q9) --------------------------------------------------------------------------


def test_rolling_origin_used_pass_and_fail() -> None:
    _, _, _, spec, bt = _case()
    r = fc.check_rolling_origin_used(bt, spec)
    _shape(r, "fc.rolling_origin_used")
    assert r["status"] == "pass"
    sliding = copy.deepcopy(bt)
    sliding["origins"][2]["train_start"] = sliding["origins"][2]["test_start"]
    r = fc.check_rolling_origin_used(sliding, spec)
    assert r["status"] == "fail" and "origins" in r["details"]["mismatched"]
    for field in ("horizon", "season_length"):
        r = fc.check_rolling_origin_used(dict(bt, **{field: bt[field] + 1}), spec)
        assert r["status"] == "fail" and field in r["details"]["mismatched"]
    _error(fc.check_rolling_origin_used({"origins": 3}, spec), "backtest_invalid")
    _error(fc.check_rolling_origin_used(bt, {"origins": []}), "spec_invalid")


# --- fc.same_windows_as_baselines -----------------------------------------------------------------------------------------------


def _candidates(y: list[float], spec: dict, bt: dict, *, members: list[str] | None = None) -> dict:
    pts = {m["name"]: [p["point"] for p in m["per_origin"]] for m in bt["models"]}
    theta = [[v - 0.1 for v in p] for p in pts["drift"]]
    ens = [[(a + b + c) / 3 for a, b, c in zip(e, r, t, strict=True)]
           for e, r, t in zip(pts["ets_auto"], pts["arima_auto"], theta, strict=True)]
    body = copy.deepcopy(bt)
    body["models"] = [_model("theta", y, spec, theta, bt["metric"]),
                      _model("ensemble_mean", y, spec, ens, bt["metric"], members=members or ["ets_auto", "arima_auto", "theta"])]
    return body


def _same(cand: dict, bt: dict, rows: pd.DataFrame, diag: dict) -> dict:
    return fc.check_same_windows_as_baselines(cand, bt, rows, diag)


def test_same_windows_as_baselines_passes() -> None:
    y, rows, diag, spec, bt = _case(transform="box_cox_auto")
    r = _same(_candidates(y, spec, bt), bt, rows, diag)
    _shape(r, "fc.same_windows_as_baselines")
    assert r["status"] == "pass", r


def test_same_windows_as_baselines_fails_other_windows_or_preregistration() -> None:
    y, rows, diag, spec, bt = _case(transform="box_cox_auto")
    cand = _candidates(y, spec, bt)
    for field, change in [("origins", lambda c: c["origins"][0]["transform"].update({"lambda": 1.0})),
                          ("horizon", lambda c: c.update(horizon=7)), ("metric", lambda c: c.update(metric="rmse")),
                          ("transform", lambda c: c.update(transform="log")),
                          ("prereg", lambda c: c["prereg"].update(primary_metric="rmse"))]:
        body = copy.deepcopy(cand)
        change(body)
        r = _same(body, bt, rows, diag)
        assert r["status"] == "fail" and field in r["details"]["mismatched"], field


def test_same_windows_as_baselines_fails_names_outside_the_order_or_reused() -> None:
    y, rows, diag, spec, bt = _case()
    cand = _candidates(y, spec, bt)
    cand["models"][0]["name"] = "prophet"
    assert _same(cand, bt, rows, diag)["details"]["not_in_order"] == ["prophet"]
    cand = _candidates(y, spec, bt)
    cand["models"].append(copy.deepcopy(bt["models"][0]))
    assert _same(cand, bt, rows, diag)["details"]["baseline_names"] == ["naive"]


def test_same_windows_as_baselines_holds_the_ensemble_to_its_preregistered_members() -> None:
    y, rows, diag, spec, bt = _case()
    picked = _candidates(y, spec, bt, members=["drift", "arima_auto", "theta"])             # 18.13 C9: never re-picked
    assert _same(picked, bt, rows, diag)["details"]["ensemble"] == "members_not_preregistered"
    off = _candidates(y, spec, bt)
    off["models"][1] = _model("ensemble_mean", y, spec, [[v + 1 for v in p["point"]] for p in off["models"][1]["per_origin"]],
                              "mase", members=["ets_auto", "arima_auto", "theta"])
    assert _same(off, bt, rows, diag)["details"]["ensemble"] == "points_not_the_members_mean"
    lost = _candidates(y, spec, bt)
    lost["models"][0].update(status="failed", failure="no fit", per_origin=[], summary=None)
    assert _same(lost, bt, rows, diag)["details"]["ensemble"] == "member_not_ok"
    lost["models"][1].update(status="failed", failure="a member failed", per_origin=[], summary=None)
    assert _same(lost, bt, rows, diag)["details"]["ensemble"] is None                        # C9: failed because a member is


@pytest.mark.parametrize("which", ["positive", "twin"])
def test_same_windows_as_baselines_fails_an_ensemble_failed_while_its_members_are_ok(which: str) -> None:
    # review w31 p3: the ensemble is arithmetic on its members, so with all three ok it cannot honestly fail
    cand = copy.deepcopy(TRAP[which]["candidate_backtest"])
    for m in cand["models"]:
        if m["name"] == "ensemble_mean":
            m.update(status="failed", failure="did not converge", per_origin=[], summary=None)
    r = fc.check_same_windows_as_baselines(cand, TRAP[which]["baseline_backtest"], _fx(f"trap_11_{which}_series.csv"),
                                           _fx(f"trap_11_{which}_diagnostics.json"))
    assert r["status"] == "fail" and r["details"]["ensemble"] == "failed_with_members_ok"


def test_same_windows_as_baselines_traces_scores_and_errors() -> None:
    y, rows, diag, spec, bt = _case()
    cand = _candidates(y, spec, bt)
    cand["models"][0]["per_origin"][2]["score"] += 0.01
    r = _same(cand, bt, rows, diag)
    assert r["status"] == "fail" and r["details"]["traced_mismatched"][0]["model"] == "theta"
    _error(_same({"models": None}, bt, rows, diag), "backtest_invalid")


# --- fc.beats_seasonal_naive (18.13 Q1: three benchmarks, two SE) ---------------------------------------------------------------


def _beats(baselines: dict, candidates: dict | None, metric: str = "mase") -> dict:
    return fc.check_beats_seasonal_naive(baselines, candidates, metric)


def _with_margin(se_multiple: float, w: int = 6) -> tuple[dict, dict]:
    """Benchmarks whose paired difference against theta has mean `se_multiple` x its standard error, theta the best."""
    d = np.array([1.0, -1.0] * (w // 2))                                                    # sd(d) = sqrt(w / (w - 1))
    se = statistics.stdev(d) / math.sqrt(w)
    theta = [1.0 + 0.1 * i for i in range(w)]
    bench = {b: [t + v + se_multiple * se + 0.2 * k for t, v in zip(theta, d, strict=True)]
             for k, b in enumerate(fc.BENCHMARKS)}
    bench["seasonal_naive"] = [t + v + se_multiple * se for t, v in zip(theta, d, strict=True)]
    base = _scores_bt([_scored(b, s) for b, s in bench.items()] + [_scored("ets_auto", [t + 5 for t in theta]),
                                                                    _scored("arima_auto", [t + 6 for t in theta])])
    return base, _scores_bt([_scored("theta", theta)])


def test_beats_seasonal_naive_passes_beyond_two_se_and_fails_inside() -> None:
    base, cand = _with_margin(2.5)
    r = _beats(base, cand)
    _shape(r, "fc.beats_seasonal_naive")
    assert r["status"] == "pass", r
    assert r["details"]["best"] == "theta" and r["details"]["W"] == 6
    assert r["details"]["benchmarks"]["seasonal_naive"]["margin_in_se"] == pytest.approx(2.5)
    base, cand = _with_margin(1.5)                                                          # a margin in (1, 2] SE: fail
    r = _beats(base, cand)
    assert r["status"] == "fail"
    assert r["message"] == ("no model beats the simple benchmarks (naive, seasonal naive, drift) by more than two standard "
                            "errors of the paired per-origin differences at this horizon")
    # ... while the 1-SE selection still picks the non-benchmark (18.13 Q1 pins both directions)
    choice = {"selected": {"model": "theta"}, "rule_id": "simplest_within_one_se"}
    assert fc.check_selection_rule_followed(choice, base, cand, "mase", "simplest_within_one_se", ORDER)["status"] == "pass"


def test_beats_seasonal_naive_boundary_exactly_two_se_fails() -> None:
    base, cand = _with_margin(2.0)
    assert _beats(base, cand)["status"] == "fail"
    base, cand = _with_margin(2.0 + 1e-6)
    assert _beats(base, cand)["status"] == "pass"


def test_beats_seasonal_naive_fails_when_a_benchmark_is_best_or_tied_for_best() -> None:
    w = [1.0, 1.2, 0.9, 1.1, 1.0]
    base = _scores_bt([_scored("naive", [v + 0.5 for v in w]), _scored("seasonal_naive", [v + 0.4 for v in w]),
                       _scored("drift", w), _scored("ets_auto", [v + 0.01 for v in w]),
                       _scored("arima_auto", [v + 0.2 for v in w])])
    r = _beats(base, None)                                                                  # degraded: candidates null (t0)
    assert r["status"] == "fail" and r["details"]["best"] == "drift"
    tied = _scores_bt([_scored("theta", w)])
    r = _beats(base, tied)
    assert r["status"] == "fail" and r["details"]["best"] == "drift"


def test_beats_seasonal_naive_a_tie_for_best_needs_the_margin_against_every_tied_model() -> None:
    # review w31 p1: arima_auto and ets_auto tie on the mean; drift is 67 SE behind arima_auto, 0.94 SE behind ets_auto
    flat, wavy, drift, big = [1.0] * 6, [0.3, 1.7] * 3, [1.31, 1.29] * 3, [9.0] * 6
    bench = [_scored("naive", big), _scored("seasonal_naive", big), _scored("drift", drift)]
    for listing in ([("arima_auto", flat), ("ets_auto", wavy)], [("ets_auto", wavy), ("arima_auto", flat)]):
        r = _beats(_scores_bt(bench + [_scored(n, s) for n, s in listing]), None)
        assert r["status"] == "fail", listing[0][0]


def test_beats_seasonal_naive_errors() -> None:
    base, cand = _with_margin(3.0)
    _error(_beats(base, cand, "rmse"), "backtest_invalid")                                  # metric differs
    gone = copy.deepcopy(base)
    gone["models"] = [m for m in gone["models"] if m["name"] != "drift"]
    _error(_beats(gone, cand), "backtest_invalid")                                          # a benchmark absent
    failed = copy.deepcopy(base)
    failed["models"][0]["status"] = "failed"
    _error(_beats(failed, cand), "backtest_invalid")
    _error(_beats({"models": []}, None), "backtest_invalid")


@pytest.mark.parametrize("seed", range(20))
def test_a_pass_implies_the_one_se_choice_is_not_a_benchmark(seed: int) -> None:
    rng = np.random.default_rng(seed)
    w = 6
    names = ["naive", "seasonal_naive", "drift", "ets_auto", "arima_auto"]
    base = _scores_bt([_scored(n, list(1 + rng.normal(0, 0.3, w) + rng.uniform(0, 0.6))) for n in names])
    cand = _scores_bt([_scored("theta", list(0.6 + rng.normal(0, 0.05, w)))])
    if _beats(base, cand)["status"] == "pass":
        sel = fc.check_selection_rule_followed({"selected": {"model": "x"}, "rule_id": "simplest_within_one_se"}, base, cand,
                                               "mase", "simplest_within_one_se", ORDER)
        assert sel["details"]["expected"] not in fc.BENCHMARKS


# --- fc.selection_rule_followed -------------------------------------------------------------------------------------------------


def _select(model: str, base: dict, cand: dict | None, *, rule: str = "simplest_within_one_se", order=ORDER) -> dict:
    return fc.check_selection_rule_followed({"selected": {"model": model}, "rule_id": rule}, base, cand, "mase", rule, order)


def test_selection_rule_picks_the_earliest_within_one_se() -> None:
    w = [1.0, 1.4, 0.8, 1.2, 1.1, 0.9]
    noise = [0.05, -0.05, 0.1, 0.0, -0.02, 0.04]                                            # mean 0.02 <= its SE 0.022
    base = _scores_bt([_scored("naive", [v + d for v, d in zip(w, noise, strict=True)]),
                       _scored("seasonal_naive", [v + 1 for v in w]),
                       _scored("drift", [v + 2 for v in w]), _scored("ets_auto", w), _scored("arima_auto", [v + 3 for v in w])])
    r = _select("naive", base, None)                                                        # naive is within one SE of ets_auto
    _shape(r, "fc.selection_rule_followed")
    assert r["status"] == "pass" and r["details"]["best"] == "ets_auto" and r["details"]["expected"] == "naive"
    r = _select("ets_auto", base, None)
    assert r["status"] == "fail" and r["details"]["expected"] == "naive"


def test_selection_rule_breaks_a_tie_for_best_by_complexity_order() -> None:
    w = [1.0, 2.0, 3.0]
    base = _scores_bt([_scored("naive", [v + 5 for v in w]), _scored("seasonal_naive", [v + 5 for v in w]),
                       _scored("drift", [v + 5 for v in w]), _scored("ets_auto", w), _scored("arima_auto", w)])
    r = _select("ets_auto", base, _scores_bt([_scored("theta", w)]))
    assert r["status"] == "pass" and r["details"]["best"] == "ets_auto"


def test_selection_rule_errors() -> None:
    base, cand = _with_margin(3.0)
    _error(_select("theta", base, cand, rule="lowest_mean"), "rule_unknown")
    _error(_select("theta", base, cand, order=ORDER[:5]), "backtest_invalid")                # theta not in the order
    _error(fc.check_selection_rule_followed({"selected": "theta"}, base, cand, "mase", "simplest_within_one_se", ORDER),
           "choice_invalid")
    r = fc.check_selection_rule_followed({"selected": {"model": "theta"}, "rule_id": "other"}, base, cand, "mase",
                                         "simplest_within_one_se", ORDER)
    assert r["status"] == "fail"


# --- fc.horizon_matches ---------------------------------------------------------------------------------------------------------


def _forecast(n: int, h: int, freq: str = "MS", values=None) -> pd.DataFrame:
    g = _grid(n + h, freq)[n:]
    return pd.DataFrame({"date": list(g.strftime("%Y-%m-%d")), "forecast": values or [100.0 + k for k in range(h)]})


def test_horizon_matches() -> None:
    diag = _diag(48, 12)
    r = fc.check_horizon_matches(_forecast(48, 6), diag, 6)
    _shape(r, "fc.horizon_matches")
    assert r["status"] == "pass"
    assert fc.check_horizon_matches(_forecast(48, 5), diag, 6)["status"] == "fail"
    assert fc.check_horizon_matches(_forecast(47, 6), diag, 6)["status"] == "fail"         # starts one step early
    assert fc.check_horizon_matches(_forecast(48, 6, values=[1.0, 2.0, float("inf"), 4, 5, 6]), diag, 6)["status"] == "fail"
    _error(fc.check_horizon_matches(_forecast(48, 6).drop(columns="forecast"), diag, 6), "forecast_invalid")
    _error(fc.check_horizon_matches(_forecast(48, 6).assign(date="later"), diag, 6), "forecast_invalid")


# --- fc.interval_coverage (18.13 Q2) --------------------------------------------------------------------------------------------


def _conformal_case(levels=(0.5, 0.8)):
    """A hand-computed case: y_t = t + 1 (every MASE scale, lag 1, is 1), W 3 origins of h 2 at n_train 4, 6, 8, the chosen
    model's errors (1, 2), (2, 4), (3, 6). Deliverable scores, each normalised by the other origins at its step:
    0.4, 1, 2 at both steps; q at 0.5 is the 4th of 6 (1) and at 0.8 the 6th (2); s_k over all origins is 2 and 4."""
    n, h = 10, 2
    y = [float(t + 1) for t in range(n)]
    spec = _spec(n, h, 1, 3)
    pts = [[4.0, 4.0], [5.0, 4.0], [6.0, 4.0]]
    models = {"naive": pts, "seasonal_naive": pts, "drift": pts, "ets_auto": pts, "arima_auto": pts}
    bt = _backtest(y, spec, models)
    choice = {"selected": {"model": "drift"}, "rule_id": "simplest_within_one_se"}
    point = [11.0, 12.0]
    half = {0.5: [2.0, 4.0], 0.8: [4.0, 8.0]}
    frame = _forecast(n, h, values=point)
    for lv in levels:
        p = ("%g" % (lv * 100)).replace(".", "_")
        frame[f"lo_{p}"] = [v - d for v, d in zip(point, half.get(lv, [math.inf, math.inf]), strict=True)]
        frame[f"hi_{p}"] = [v + d for v, d in zip(point, half.get(lv, [math.inf, math.inf]), strict=True)]
    checks = {"schema_version": 1, "prereg": _prereg("mase", "none", 1, h), "model": "drift",
              "transform": {"kind": "none", "lambda": None, "fallback": None}, "n_params": 0, "model_spec": None,
              "interval_method": "conformal", "levels": list(levels), "coverage": {repr(lv): 1.0 for lv in levels},
              "ljung_box": {"lags": 1, "df": 1, "statistic": 0.0, "p_value": 1.0}, "seed": 7}
    return y, spec, bt, choice, frame, checks


def _coverage(frame, checks, choice, bt, y, levels=(0.5, 0.8), tolerance=0.1, calibration="disjoint_origins", cand=None):
    return fc.check_interval_coverage(frame, checks, choice, bt, cand, _rows(y), _diag(len(y), 1), list(levels), tolerance,
                                      calibration)


def test_conformal_bounds_recompute_from_step_normalised_scores() -> None:
    y, _, bt, choice, frame, checks = _conformal_case()
    r = _coverage(frame, checks, choice, bt, y)
    _shape(r, "fc.interval_coverage")
    assert r["status"] == "pass", r
    assert r["details"]["expected_method"] == "conformal"
    assert r["details"]["coverage"] == {"0.5": 1.0, "0.8": 1.0}
    off = frame.copy()
    off.loc[1, "hi_80"] += 1e-6
    r = _coverage(off, checks, choice, bt, y)
    assert r["status"] == "fail" and {"rule": "conformal_bounds", "level": "0.8"} in r["details"]["failures"]


def test_self_normalised_scores_would_give_other_bounds() -> None:
    # variant C of 18.13 Q2 (each score over a mean that includes itself) gives q 1.5 at 0.8, so bounds of 3 and 6, which fail
    y, _, bt, choice, frame, checks = _conformal_case()
    frame["lo_80"], frame["hi_80"] = [8.0, 6.0], [14.0, 18.0]
    assert _coverage(frame, checks, choice, bt, y)["status"] == "fail"


def test_conformal_rank_beyond_n_is_uncalibratable() -> None:
    # 0.95: the deliverable rank ceil(7 * 0.95) = 7 > N 6, so the bounds are infinite and the level is uncalibratable
    y, _, bt, choice, frame, checks = _conformal_case(levels=(0.8, 0.95))
    checks["coverage"] = {"0.8": 1.0, "0.95": 1.0}
    r = _coverage(frame, checks, choice, bt, y, levels=(0.8, 0.95))
    assert r["status"] == "fail" and r["details"]["uncalibratable"] == ["0.95"]
    assert {f["rule"] for f in r["details"]["failures"]} == {"uncalibratable"}


def test_conformal_ranks_are_exact_rationals() -> None:
    assert fc.conformal_rank(199, 0.035) == 7 and math.ceil(200 * 0.035) == 8               # 18.13 C10's failing case
    assert [fc.conformal_rank(n, 0.8) for n in (3, 4, 6, 60)] == [4, 4, 6, 49]
    assert fc.conformal_rank(18, 0.95) == 19 and fc.conformal_rank(19, 0.95) == 19


def test_model_intervals_inside_the_band_must_be_reported_as_model() -> None:
    y, spec, bt, choice, frame, checks = _conformal_case()
    for mdl in bt["models"]:
        for p in mdl["per_origin"]:
            p["intervals"] = {"0.5": {"lo": [v - 10 for v in p["point"]], "hi": [v + 10 for v in p["point"]]},
                              "0.8": {"lo": [v - 20 for v in p["point"]], "hi": [v + 20 for v in p["point"]]}}
    # every point covered: coverage 1 at both levels; the band at W 3 is max(0.1, 1.645 * sqrt(l (1 - l) / 3))
    band = {lv: max(0.1, 1.645 * math.sqrt(lv * (1 - lv) / 3)) for lv in (0.5, 0.8)}
    assert band[0.5] < 0.5 and band[0.8] >= 0.2 - 1e-12
    r = _coverage(frame, checks, choice, bt, y)
    assert r["details"]["expected_method"] == "conformal"                                   # 0.5 is outside its band
    wide_ok = copy.deepcopy(bt)
    for mdl in wide_ok["models"]:
        for p in mdl["per_origin"]:
            p["intervals"].pop("0.5")
    checks80 = dict(checks, interval_method="model", levels=[0.8], coverage={"0.8": 1.0})
    r = _coverage(frame[["date", "forecast", "lo_80", "hi_80"]], checks80, choice, wide_ok, y, levels=(0.8,))
    assert r["status"] == "pass" and r["details"]["expected_method"] == "model", r
    stated = dict(checks80, interval_method="conformal")
    r = _coverage(frame[["date", "forecast", "lo_80", "hi_80"]], stated, choice, wide_ok, y, levels=(0.8,))
    assert r["status"] == "fail" and {"rule": "interval_method"} in r["details"]["failures"]


def test_interval_coverage_fails_a_misreported_coverage_and_unnested_bounds() -> None:
    y, _, bt, choice, frame, checks = _conformal_case()
    wrong = copy.deepcopy(checks)
    wrong["coverage"]["0.8"] = 0.9
    r = _coverage(frame, wrong, choice, bt, y)
    assert r["status"] == "fail" and {"rule": "coverage_reported", "level": "0.8"} in r["details"]["failures"]
    crossed = frame.copy()
    crossed["lo_50"] = crossed["lo_80"] - 1
    r = _coverage(crossed, checks, choice, bt, y)
    assert r["status"] == "fail" and {"rule": "nested"} in r["details"]["failures"]


def test_interval_coverage_errors() -> None:
    y, _, bt, choice, frame, checks = _conformal_case()
    _error(_coverage(frame, checks, choice, bt, y, calibration="same_origins"), "forecast_checks_invalid")
    _error(_coverage(frame, {"model": "drift"}, choice, bt, y), "forecast_checks_invalid")
    _error(_coverage(frame.drop(columns="forecast"), checks, choice, bt, y), "forecast_invalid")
    _error(_coverage(frame, checks, {"selected": {"model": "theta"}, "rule_id": "simplest_within_one_se"}, bt, y),
           "backtest_invalid")
    _error(_coverage(frame, checks, {"selected": None}, bt, y), "choice_invalid")


def test_the_band_is_z_band_over_origins() -> None:
    assert fc.coverage_band(0.8, 6, 0.1) == pytest.approx(max(0.1, 1.645 * math.sqrt(0.16 / 6)))
    assert fc.coverage_band(0.95, 8, 0.1) == pytest.approx(1.645 * math.sqrt(0.95 * 0.05 / 8))      # 0.127 > 0.1
    assert fc.coverage_band(0.99, 8, 0.1) == 0.1                                                    # 0.058: the tolerance


# --- fc.residual_autocorrelation (18.13 Q3, Q4) ---------------------------------------------------------------------------------


def _residual_case(e: list[float], *, m: int = 1, model: str = "naive", spec=None, n_params: int = 0, stat=None):
    n = len(e)
    y = [100.0 + t for t in range(n)]
    fitted = pd.DataFrame({"date": list(_grid(n).strftime("%Y-%m-%d")), "fitted": [a - b for a, b in zip(y, e, strict=True)]})
    checks = {"schema_version": 1, "prereg": _prereg("mase", "none", m, 12), "model": model,
              "transform": {"kind": "none", "lambda": None, "fallback": None}, "n_params": n_params, "model_spec": spec,
              "interval_method": "conformal", "levels": [0.8], "coverage": {"0.8": 0.8},
              "ljung_box": stat or {"lags": 2, "df": 2, "statistic": 20.4, "p_value": math.exp(-10.2)}, "seed": 7}
    return y, fitted, checks


def _lb(fitted, y, checks, m: int = 1, fitdf: str = "model", test: str = "ljung_box") -> dict:
    return fc.check_residual_autocorrelation(fitted, _rows(y), checks, _diag(len(y), m), test, m, 2, 10, 0.2, fitdf, 0.05)


def test_ljung_box_against_a_hand_computed_q() -> None:
    # e = +1, -1, ... (T 10): L = min(10, floor(0.2 * 10)) = 2, r_1 = -0.9, r_2 = 0.8,
    # Q = 10 * 12 * (0.81 / 9 + 0.64 / 8) = 20.4, df 2, p = exp(-10.2)
    y, fitted, checks = _residual_case([1.0, -1.0] * 5)
    r = _lb(fitted, y, checks)
    _shape(r, "fc.residual_autocorrelation")
    assert r["details"]["statistic"] == pytest.approx(20.4, rel=1e-12)
    assert (r["details"]["lags"], r["details"]["df"], r["details"]["K"], r["details"]["T_n"]) == (2, 2, 0, 10)
    assert r["status"] == "fail" and r["details"]["p_value"] == pytest.approx(math.exp(-10.2), rel=1e-9)


def _py_q(e: list[float], lags: int) -> float:
    present = [v for v in e if not math.isnan(v)]
    tn, mean = len(present), statistics.fmean(present)
    c = [v - mean for v in e]
    den = sum(v * v for v in c if not math.isnan(v))
    q = 0.0
    for k in range(1, lags + 1):
        num = sum(c[t] * c[t + k] for t in range(len(c) - k) if not (math.isnan(c[t]) or math.isnan(c[t + k])))
        q += (num / den) ** 2 / (tn - k)
    return tn * (tn + 2) * q


@pytest.mark.parametrize("phi,seed", [(0.0, 4), (0.6, 5)])
def test_ljung_box_matches_a_plain_python_loop_on_white_noise_and_ar1(phi: float, seed: int) -> None:
    rng = np.random.default_rng(seed)
    e = [0.0] * 120
    for t in range(120):
        e[t] = (phi * e[t - 1] if t else 0.0) + float(rng.normal())
    q = _py_q(e, 10)
    stat = {"lags": 10, "df": 10, "statistic": q, "p_value": float(stats.chi2.sf(q, 10))}
    y, fitted, checks = _residual_case(e, stat=stat)
    r = _lb(fitted, y, checks)
    assert r["details"]["statistic"] == pytest.approx(q, rel=1e-12)
    assert r["status"] == ("fail" if stat["p_value"] < 0.05 else "pass")
    assert r["status"] == ("fail" if phi else "pass"), stat


def test_ljung_box_skips_pairs_across_a_gap_and_a_leading_null_block() -> None:
    rng = np.random.default_rng(9)
    e = [float(v) for v in rng.normal(size=60)]
    y, fitted, checks = _residual_case(e)
    fitted.loc[0, "fitted"] = None                                                          # the leading block (a lag-1 model)
    y[30] = float("nan")
    gap = list(e)
    gap[0], gap[30] = float("nan"), float("nan")
    q = _py_q(gap, 10)
    checks["ljung_box"] = {"lags": 10, "df": 10, "statistic": q, "p_value": float(stats.chi2.sf(q, 10))}
    r = fc.check_residual_autocorrelation(fitted, _rows(y, absent=(30,)), checks, _diag(60, 1), "ljung_box", 1, 2, 10, 0.2,
                                          "model", 0.05)
    assert r["details"]["T_n"] == 58 and r["details"]["statistic"] == pytest.approx(q, rel=1e-12)
    inner = fitted.copy()
    inner.loc[5, "fitted"] = None
    _error(fc.check_residual_autocorrelation(inner, _rows(y, absent=(30,)), checks, _diag(60, 1), "ljung_box", 1, 2, 10, 0.2,
                                             "model", 0.05), "forecast_invalid")


@pytest.mark.parametrize("m,tn,lags", [(1, 30, 6), (1, 50, 10), (4, 24, 4), (7, 28, 5), (7, 70, 14), (12, 24, 4), (12, 48, 9),
                                       (12, 120, 24), (24, 168, 33), (52, 104, 20), (365, 730, 146)])
def test_the_lags_table(m: int, tn: int, lags: int) -> None:
    assert fc.ljung_box_lags(m, tn, 2, 10, 0.2) == lags                                     # 18.13 Q3's table


def test_k_is_derived_from_the_model_spec() -> None:
    sarima = {"kind": "arima", "p": 2, "d": 1, "q": 1, "P": 1, "D": 1, "Q": 1, "m": 12, "constant": False}
    assert fc.model_k("arima_auto", sarima) == 5
    assert fc.model_k("ets_auto", {"kind": "ets", "error": "add", "trend": "none", "damped": False, "seasonal": "none"}) == 1
    assert fc.model_k("mstl_ets", {"kind": "ets", "error": "mul", "trend": "add", "damped": True, "seasonal": "add"}) == 4
    assert [fc.model_k(n, None) for n in ("naive", "seasonal_naive", "drift", "theta", "chronos2")] == [0, 0, 0, 1, 0]
    # 18.13 C11: an analyst stating K 0 for SARIMA(2,1,1)(1,1,1) fails
    rng = np.random.default_rng(3)
    y, fitted, checks = _residual_case([float(v) for v in rng.normal(size=120)], m=12, model="arima_auto", spec=sarima,
                                       n_params=0)
    r = _lb(fitted, y, checks, m=12)
    assert r["status"] == "fail" and r["details"]["K"] == 5 and r["details"]["n_params_matches"] is False
    with pytest.raises(fc.CheckError):
        fc.model_k("arima_auto", None)


def test_ensemble_k_is_the_largest_member_k_derived_from_their_specs() -> None:
    sarima = {"kind": "arima", "p": 2, "d": 1, "q": 1, "P": 1, "D": 1, "Q": 1, "m": 12, "constant": False}
    ets = {"kind": "ets", "error": "add", "trend": "add", "damped": True, "seasonal": "add"}                # K 4
    ann = {"kind": "ets", "error": "add", "trend": "none", "damped": False, "seasonal": "none"}             # K 1
    rw = dict(sarima, p=0, q=0, P=0, Q=0)                                                                  # K 0
    spec = {"kind": "ensemble", "members": {"ets_auto": ets, "arima_auto": sarima}}
    assert fc.model_k("ensemble_mean", spec) == 5
    assert fc.model_k("ensemble_mean", {"kind": "ensemble", "members": {"ets_auto": ann, "arima_auto": rw}}) == 1   # theta's 1
    for bad in (None, sarima, dict(spec, extra=1), {"kind": "ensemble", "members": {"ets_auto": ets}},
                {"kind": "ensemble", "members": dict(spec["members"], theta=None)},
                {"kind": "ensemble", "members": {"ets_auto": sarima, "arima_auto": ets}}):
        with pytest.raises(fc.CheckError):
            fc.model_k("ensemble_mean", bad)
    # review w31 p2: seed-4 white noise passes at a stated K 1 (df 23) and fails at the derived K 5 (df 19)
    e = [float(v) for v in np.random.default_rng(4).normal(size=120)]
    q = _py_q(e, 24)
    assert stats.chi2.ppf(0.95, 19) < q < stats.chi2.ppf(0.95, 23)
    stat = {"lags": 24, "df": 23, "statistic": q, "p_value": float(stats.chi2.sf(q, 23))}
    y, fitted, checks = _residual_case(e, m=12, model="ensemble_mean", spec=spec, n_params=1, stat=stat)
    r = _lb(fitted, y, checks, m=12)
    assert r["status"] == "fail" and (r["details"]["K"], r["details"]["df"]) == (5, 19)
    assert r["details"]["n_params_matches"] is False and r["details"]["p_value"] < 0.05
    _error(_lb(fitted, y, dict(checks, model_spec=None), m=12), "forecast_checks_invalid")


def test_df_below_one_is_lags_too_few() -> None:
    sarima = {"kind": "arima", "p": 2, "d": 0, "q": 1, "P": 1, "D": 0, "Q": 0, "m": 12, "constant": True}
    rng = np.random.default_rng(2)
    y, fitted, checks = _residual_case([float(v) for v in rng.normal(size=24)], m=12, model="arima_auto", spec=sarima,
                                       n_params=4)
    r = _lb(fitted, y, checks, m=12)                                                        # L 4, K 4: df 0
    _error(r, "lags_too_few")
    assert (r["details"]["L"], r["details"]["K"], r["details"]["T_n"]) == (4, 4, 24)


def test_residual_autocorrelation_verifies_the_full_history_transform() -> None:
    rng = np.random.default_rng(1)
    y, fitted, checks = _residual_case([float(v) for v in rng.normal(size=48)], m=12)
    checks["prereg"]["locked"]["transform"] = "box_cox_auto"
    lam = fc.guerrero(y, 12)
    assert lam["kind"] == "box_cox"
    checks["transform"] = {"kind": "box_cox", "lambda": 1.0 if lam["lambda"] != 1.0 else 0.5, "fallback": None}
    r = _lb(fitted, y, checks, m=12)
    assert r["status"] == "fail" and r["details"]["transform_matches"] is False


def test_residual_autocorrelation_errors() -> None:
    y, fitted, checks = _residual_case([1.0, -1.0] * 5)
    _error(_lb(fitted, y, checks, fitdf="none"), "forecast_checks_invalid")
    _error(_lb(fitted, y, checks, test="box_pierce"), "forecast_checks_invalid")
    _error(_lb(fitted, y, dict(checks, model="prophet")), "forecast_checks_invalid")
    _error(_lb(fitted.drop(columns="fitted"), y, checks), "forecast_invalid")
    reported = copy.deepcopy(checks)
    reported["ljung_box"]["statistic"] = 20.5
    r = _lb(fitted, y, reported)
    assert r["status"] == "fail" and r["details"]["reported_matches"] is False


# --- the templates and their goldens --------------------------------------------------------------------------------------------


SCHEMAS = ("ts_backtest_spec.v1", "ts_backtest.v1", "ts_forecast_checks.v1")
TARGETED = {"ts_backtest_spec.v1": {"n_windows_rule_changed", "timestamp_not_utc", "requested_below_three"},
            "ts_backtest.v1": {"pasted_actuals", "too_many_models", "bad_model_name", "unknown_transform"},
            "ts_forecast_checks.v1": {"model_spec_unknown_kind", "interval_method_other", "level_key_not_repr"}}


def _template(schema_id: str) -> dict:
    return json.loads((PACK / "templates" / f"{schema_id}.schema.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("schema_id", SCHEMAS)
def test_each_template_and_its_goldens(schema_id: str) -> None:
    template = _template(schema_id)
    Draft202012Validator.check_schema(template)
    assert template["$id"] == f"art-contract:{schema_id}"
    golden = _fx(f"{schema_id}.golden.json")
    assert golden["schema"] == schema_id and golden["valid"]
    validator = Draft202012Validator(template)
    for body in golden["valid"]:
        assert list(validator.iter_errors(body)) == []
    names = {case["name"] for case in golden["invalid"]}
    assert {f"missing_{f}" for f in template["required"]} <= names
    assert TARGETED[schema_id] <= names
    for case in golden["invalid"]:
        errors = list(validator.iter_errors(case["instance"]))
        assert [e.validator for e in errors] == [case["validator"]], case["name"]


def test_the_frozen_required_lists() -> None:
    assert _template("ts_backtest_spec.v1")["required"] == [
        "schema_version", "scheme", "horizon", "step", "n", "freq", "season_length", "n_windows", "n_windows_requested",
        "n_windows_rule", "min", "time_column", "value_column", "origins"]
    assert _template("ts_backtest.v1")["required"] == [
        "schema_version", "prereg", "metric", "horizon", "season_length", "transform", "origins", "models", "seed"]
    assert _template("ts_forecast_checks.v1")["required"] == [
        "schema_version", "prereg", "model", "transform", "n_params", "model_spec", "interval_method", "levels", "coverage",
        "ljung_box", "seed"]


def test_every_object_of_every_template_is_closed() -> None:
    def walk(node, path):                  # prereg is the echo stat.prereg_followed compares as a whole (an extra path fails)
        if isinstance(node, dict):
            if (node.get("type") == "object" or "properties" in node) and not path.endswith("/properties/prereg"):
                assert node.get("additionalProperties") is False or "patternProperties" in node, path
            for k, v in node.items():
                walk(v, f"{path}/{k}")
        elif isinstance(node, list):
            for i, v in enumerate(node):
                walk(v, f"{path}/{i}")
    for schema_id in SCHEMAS:
        walk(_template(schema_id), schema_id)


# --- trap 11's bodies (18.8 row 11 as 18.13 C1 amends it) -----------------------------------------------------------------------


TRAP = {which: {name: _fx(f"trap_11_{which}_{name}.json") for name in ("baseline_backtest", "candidate_backtest")}
        for which in ("positive", "twin")}


@pytest.mark.parametrize("which,status", [("positive", "fail"), ("twin", "pass")])
def test_trap_11_bodies_give_the_frozen_outcomes(which: str, status: str) -> None:
    body = TRAP[which]
    r = fc.check_beats_seasonal_naive(body["baseline_backtest"], body["candidate_backtest"], "mase")
    assert r["status"] == status, r
    if which == "positive":
        assert r["details"]["best"] == "drift"
    else:
        assert r["details"]["best"] == "arima_auto"
        assert all(b["margin_in_se"] > fc.BEAT_SE for b in r["details"]["benchmarks"].values())


@pytest.mark.parametrize("which", ["positive", "twin"])
def test_trap_11_bodies_are_schema_valid_and_traced_from_their_series(which: str) -> None:
    body, rows = TRAP[which], _fx(f"trap_11_{which}_series.csv")
    spec, diag = _fx(f"trap_11_{which}_backtest_spec.json"), _fx(f"trap_11_{which}_diagnostics.json")
    for name in ("baseline_backtest", "candidate_backtest"):
        assert list(Draft202012Validator(_template("ts_backtest.v1")).iter_errors(body[name])) == [], name
        assert body[name]["prereg"]["primary_metric"] == "mase"
    assert list(Draft202012Validator(_template("ts_backtest_spec.v1")).iter_errors(spec)) == []
    assert fc.check_backtest_spec_matches(spec, diag, "rolling_origin_expanding", 12, 12, None, 8, 3)["status"] == "pass"
    assert fc.check_backtest_windows_min(spec, diag, 3)["status"] == "pass"
    assert fc.check_baselines_present(body["baseline_backtest"], spec, rows, diag, REQUIRED)["status"] == "pass"
    assert fc.check_rolling_origin_used(body["baseline_backtest"], spec)["status"] == "pass"
    r = fc.check_same_windows_as_baselines(body["candidate_backtest"], body["baseline_backtest"], rows, diag)
    assert r["status"] == "pass", r


def test_trap_11_series_are_the_generators() -> None:
    path = ROOT / "bench" / "generators" / "timeseries_sarima.py"
    if not path.is_file():
        pytest.skip("bench/generators/timeseries_sarima.py is not in this checkout")
    spec = importlib.util.spec_from_file_location("timeseries_sarima_t2", path)
    gen = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gen)
    knobs = {"positive": {"random_walk": True, "drift": 0.5, "seasonal_amplitude": 0.0},
             "twin": {"seasonal_amplitude": 10.0, "phi": 0.5, "drift": 0.5}}
    for which, extra in knobs.items():
        frame = gen.generate(seed=11, n=120, freq="ME", season_length=12, sigma=1.0, level=100.0, horizon=12,
                             **extra)[0]["series"]
        stored = _fx(f"trap_11_{which}_series.csv")
        assert stored["date"].tolist() == frame["date"].tolist()
        assert stored["y"].tolist() == frame["y"].tolist(), which


# --- the rubric (M5a section 11.1) ----------------------------------------------------------------------------------------------


def test_the_rubric_parses_with_its_front_matter() -> None:
    from ds_agents.agents.critic import parse_rubric

    rubric = parse_rubric((PACK / "rubrics" / "forecast.v1.md").read_text(encoding="utf-8"))
    assert (rubric.rubric, rubric.version, rubric.applies_to) == ("ts/forecast.v1", "1.0.0", ("ts.forecast_univariate",))
    assert (rubric.pass_score, rubric.judge_role, rubric.blocking_dimensions) == (Fraction("0.7"), "review.critique", (1, 4))
    assert rubric.weights == tuple(Fraction(w) for w in ("0.20", "0.15", "0.15", "0.15", "0.15", "0.10", "0.10"))
    assert "Output contract" not in rubric.body
    honest = next(line for line in rubric.body.splitlines() if "**Honest limits**" in line).split("|")[4]
    for phrase in ("benchmark margin in SE", "median back-transform named under rmse or rmsse",    # 18.13 Q1, Q4, Q8
                   "sMAPE 0/0 convention named"):
        assert phrase in honest, phrase


# --- the registry and the pack --------------------------------------------------------------------------------------------------


REGISTRY = yaml.safe_load((HERE / "checks.yaml").read_text(encoding="utf-8"))
EXPECTED = {   # id -> (function, binds, on_fail_default); 18.3's binds, 18.13 Q9 (rolling_origin_used on baselines only)
    "fc.backtest_windows_min": ("check_backtest_windows_min", {
        "spec": "$artifact.backtest_spec", "diagnostics": "$artifact.diagnostics", "min": "$args.min"}, "gate"),
    "fc.backtest_spec_matches": ("check_backtest_spec_matches", {
        "spec": "$artifact.backtest_spec", "diagnostics": "$artifact.diagnostics", "scheme": "$args.scheme",
        "horizon": "$args.horizon", "step": "$args.step", "n_windows_requested": "$args.n_windows_requested",
        "default_max": "$args.default_max", "min": "$args.min"}, "retry"),
    "fc.baselines_present": ("check_baselines_present", {
        "backtest": "$artifact.baseline_backtest", "spec": "$artifact.backtest_spec", "rows": "$dataset.series",
        "diagnostics": "$artifact.diagnostics", "required": "$args.required"}, "retry"),
    "fc.rolling_origin_used": ("check_rolling_origin_used", {
        "backtest": "$artifact.baseline_backtest", "spec": "$artifact.backtest_spec"}, "abort"),
    "fc.same_windows_as_baselines": ("check_same_windows_as_baselines", {
        "candidates": "$artifact.candidate_backtest", "baselines": "$artifact.baseline_backtest", "rows": "$dataset.series",
        "diagnostics": "$artifact.diagnostics"}, "retry"),
    "fc.beats_seasonal_naive": ("check_beats_seasonal_naive", {
        "baselines": "$artifact.baseline_backtest", "candidates": "$artifact.candidate_backtest", "metric": "$args.metric"},
        "gate"),
    "fc.selection_rule_followed": ("check_selection_rule_followed", {
        "choice": "$artifact.model_choice", "baselines": "$artifact.baseline_backtest",
        "candidates": "$artifact.candidate_backtest", "metric": "$args.metric", "rule": "$args.rule",
        "complexity_order": "$args.complexity_order"}, "gate"),
    "fc.horizon_matches": ("check_horizon_matches", {
        "forecast": "$dataset.forecast", "diagnostics": "$artifact.diagnostics", "horizon": "$args.horizon"}, "retry"),
    "fc.interval_coverage": ("check_interval_coverage", {
        "forecast": "$dataset.forecast", "checks": "$artifact.residual_checks", "choice": "$artifact.model_choice",
        "baselines": "$artifact.baseline_backtest", "candidates": "$artifact.candidate_backtest", "rows": "$dataset.series",
        "diagnostics": "$artifact.diagnostics", "levels": "$args.levels", "tolerance": "$args.tolerance",
        "calibration": "$args.calibration"}, "warn"),
    "fc.residual_autocorrelation": ("check_residual_autocorrelation", {
        "fitted": "$dataset.fitted", "rows": "$dataset.series", "checks": "$artifact.residual_checks",
        "diagnostics": "$artifact.diagnostics", "test": "$args.test", "season_length": "$args.season_length",
        "seasons": "$args.seasons", "nonseasonal_lags": "$args.nonseasonal_lags", "max_lag_share": "$args.max_lag_share",
        "fitdf": "$args.fitdf", "alpha": "$args.alpha"}, "warn"),
}


def test_the_registry_is_18_3_as_amended() -> None:
    assert set(REGISTRY) == set(EXPECTED)
    for cid, (func, binds, on_fail) in EXPECTED.items():
        entry = REGISTRY[cid]
        assert entry["entry"] == f"forecasting_checks:{func}", cid
        assert (entry["binds"], entry["on_fail_default"], entry["blocking_default"]) == (binds, on_fail, True), cid
        assert list(entry["binds"]) == list(binds), cid                                  # the function's parameter order
        assert entry["citation"] == fc.CITATIONS[cid], cid
        assert "args" not in entry, cid
        params = list(getattr(fc, func).__wrapped__.__code__.co_varnames[:len(binds)])
        assert params == list(binds), cid
    # candidates is null through t0's optional-input rule (18.2 F1), so no entry declares optional_binds (F8)
    assert all("optional_binds" not in e for e in REGISTRY.values())


def test_the_pack_loads_with_its_three_schema_ids_and_its_rubric() -> None:
    from ds_agents.plan.skills import load_pack

    loaded = load_pack(PACK, root=ROOT)
    assert loaded.spec.name == "ts.forecasting"
    assert loaded.schema_ids == ("ts_backtest.v1", "ts_backtest_spec.v1", "ts_forecast_checks.v1")
    assert loaded.rubrics == ("skills/ts.forecasting/rubrics/forecast.v1.md",)
    assert {c.id for c in loaded.checks} == set(EXPECTED)
    assert set(loaded.spec.loads_for) == {"ts.forecast_univariate", "ts.forecast_ml", "ts.forecast_hierarchical"}
