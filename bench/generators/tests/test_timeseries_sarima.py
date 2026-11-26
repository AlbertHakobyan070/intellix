"""Oracle tests of the timeseries_sarima generator (EVALUATION section 3; M5b Revision 18 section 18.8).

- The oracle: over 200 seeds at golden 1's params, the true conditional-mean forecast beats naive, seasonal naive and drift by
  more than BEAT_SE (2) SE of the paired differences (18.13 C1, C2 on MASE) over the 6 rolling origins, in at least 99 % of
  seeds. Golden 1 is phi 0.5 (the lead, 2026-11-26, on t3's review) with drift 0.5 (C2).
- The values are rounded to 10 decimals, so the sha256 pins do not rest on the last ULP of np.sin or the normals.
- Golden 2's and 3's processes have no structure beyond drift; a long AR(1) recovers phi; knob-off calls are byte-identical;
  `gap_share`; the four goldens' data and trap 12's two tables (pinned by sha256: t4 writes the CSVs from these calls).
Pure: no I/O besides importing the module by path.
"""

from __future__ import annotations

import hashlib
import importlib.util
import math
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

_PATH = Path(__file__).resolve().parents[1] / "timeseries_sarima.py"
_spec = importlib.util.spec_from_file_location("timeseries_sarima", _PATH)
tsg = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tsg)

GOLDEN_1 = {"seed": 1, "n": 144, "freq": "MS", "start": "2013-01-01", "season_length": 12, "seasonal_amplitude": 10, "phi": 0.5,
            "drift": 0.5, "sigma": 1, "level": 100}
GOLDEN_2 = {"seed": 11, "n": 120, "freq": "ME", "random_walk": True, "drift": 0.5, "sigma": 1, "level": 100}
GOLDEN_3 = {"seed": 3, "n": 400, "freq": "D", "random_walk": True, "drift": 0, "sigma": 1}
TRAP_12 = {"seed": 12, "n": 14, "freq": "MS", "season_length": 12, "phi": 0.5}
TRAP_12_TWIN = {**TRAP_12, "n": 144}
BEAT_SE = 2.0   # forecasting_checks.BEAT_SE (18.13 Q1, C1); this module imports only the generator, so the literal
MODEL_KNOBS = ("season_length", "seasonal_amplitude", "phi", "level", "drift", "random_walk")


def _csv(frame: pd.DataFrame) -> bytes:
    return frame.to_csv(index=False, lineterminator="\n").encode()


def _series(kw: dict) -> pd.DataFrame:
    return tsg.generate(**kw)[0]["series"]


# --- the oracle (18.8) ----------------------------------------------------------------------------------------------------------


def _mase(train: np.ndarray, test: np.ndarray, point: np.ndarray, m: int) -> float:
    scale = float(np.mean(np.abs(train[m:] - train[:-m])))
    return float(np.mean(np.abs(test - point))) / scale


def _benchmarks(train: np.ndarray, h: int, m: int) -> dict[str, np.ndarray]:
    k = np.arange(1, h + 1)
    last = train[-1]
    return {"naive": np.full(h, last), "seasonal_naive": train[-m:][(k - 1) % m],
            "drift": last + k * (last - train[0]) / (len(train) - 1)}


def _beats_all_at_beat_se(y: np.ndarray, params: dict, *, h: int, windows: int, m: int) -> bool:
    n = len(y)
    scores: dict[str, list[float]] = {"oracle": [], "naive": [], "seasonal_naive": [], "drift": []}
    for j in range(1, windows + 1):
        e = n - (windows - j + 1) * h
        train, test = y[:e], y[e:e + h]
        points = {"oracle": tsg.oracle_forecast(train, h=h, **params), **_benchmarks(train, h, m)}
        for name, point in points.items():
            scores[name].append(_mase(train, test, point, m))
    oracle = np.array(scores.pop("oracle"))
    for bench in scores.values():
        d = np.array(bench) - oracle
        if not d.mean() > BEAT_SE * d.std(ddof=1) / math.sqrt(windows) + 1e-9 * max(1.0, abs(d.mean())):
            return False
    return True


def test_the_oracle_beats_every_benchmark_at_beat_se_on_golden_1s_process_in_at_least_198_of_200_seeds() -> None:
    params = {k: GOLDEN_1[k] for k in MODEL_KNOBS if k in GOLDEN_1}
    h, m = 12, 12
    windows = min(8, GOLDEN_1["n"] // (2 * h))
    assert windows == 6
    wins = sum(_beats_all_at_beat_se(_series({**GOLDEN_1, "seed": s})["y"].to_numpy(), params, h=h, windows=windows, m=m)
               for s in range(200))
    # 18.13 C2: at least 99 % (198 of 200) at BEAT_SE. At 1 SE and phi 0.7 it was 195 (seeds 4, 8, 95, 117 and 167 lost to
    # seasonal naive); the lead set golden 1's phi to 0.5 (2026-11-26), and C2 adds drift 0.5.
    assert wins >= 198, wins


def test_a_random_walk_oracle_shifts_the_season_from_the_last_point() -> None:
    kw = {"seed": 2, "n": 60, "random_walk": True, "seasonal_amplitude": 5, "drift": 0.2}
    y = _series(kw)["y"].to_numpy()
    k = np.arange(1, 4)
    s = 5 * np.sin(2 * np.pi * np.arange(59, 63) / 12)
    want = y[-1] + s[1:] - s[0] + 0.2 * k
    np.testing.assert_allclose(tsg.oracle_forecast(y, h=3, seasonal_amplitude=5, drift=0.2, random_walk=True), want, atol=1e-12)


@pytest.mark.parametrize("golden", [GOLDEN_2, GOLDEN_3], ids=["golden_2", "golden_3"])
def test_random_walk_goldens_have_no_structure_beyond_drift(golden: dict) -> None:
    data, truth, _ = tsg.generate(**golden)
    y = data["series"]["y"].to_numpy()
    params = {k: golden[k] for k in MODEL_KNOBS if k in golden}
    np.testing.assert_allclose(tsg.oracle_forecast(y, h=12, **params), y[-1] + golden["drift"] * np.arange(1, 13), atol=1e-12)
    assert truth["season_length"] == 1 and truth["stationarity_class"] == "difference_stationary"
    long = tsg.generate(**{**golden, "n": 100_000})[0]["series"]["y"].to_numpy()
    dy = np.diff(long)
    assert abs(dy.mean() - golden["drift"]) < 4 / math.sqrt(len(dy))         # sigma 1: the increments' mean is the drift
    z = (dy - dy.mean()) / dy.std()
    acf = np.array([np.mean(z[k:] * z[:-k]) for k in range(1, 25)])
    assert np.all(np.abs(acf) < 4.5 / math.sqrt(len(dy))), acf               # white increments: no lag carries structure


def test_a_long_ar1_recovers_phi_and_the_season() -> None:
    kw = {**GOLDEN_1, "n": 120_000}
    y = _series(kw)["y"].to_numpy()
    t = np.arange(len(y))
    u = y - 100 - GOLDEN_1["drift"] * t - 10 * np.sin(2 * np.pi * t / 12)
    phi = float(np.sum(u[1:] * u[:-1]) / np.sum(u[:-1] ** 2))
    assert abs(phi - GOLDEN_1["phi"]) < 4 * math.sqrt((1 - GOLDEN_1["phi"] ** 2) / len(u))
    resid = u[1:] - GOLDEN_1["phi"] * u[:-1]
    assert abs(resid.std() - 1) < 0.02
    truth = tsg.generate(**GOLDEN_1)[1]
    assert truth["season_length"] == 12 and truth["stationarity_class"] == "trend_stationary"     # C2: drift 0.5


def test_the_oracle_is_the_conditional_mean_of_the_ar1_process() -> None:
    y = _series(GOLDEN_1)["y"].to_numpy()
    params = {k: GOLDEN_1[k] for k in MODEL_KNOBS if k in GOLDEN_1}
    t = np.arange(len(y) + 5)
    mean = 100 + GOLDEN_1["drift"] * t + 10 * np.sin(2 * np.pi * t / 12)
    want = mean[len(y):] + GOLDEN_1["phi"] ** np.arange(1, 6) * (y[-1] - mean[len(y) - 1])
    np.testing.assert_allclose(tsg.oracle_forecast(y, h=5, **params), want, atol=1e-12)


def test_a_trend_stationary_oracle_carries_the_trend() -> None:
    kw = {"seed": 2, "n": 50, "phi": 0.5, "drift": 0.3}
    y = _series(kw)["y"].to_numpy()
    want = 100 + 0.3 * np.arange(50, 53) + 0.5 ** np.arange(1, 4) * (y[-1] - 100 - 0.3 * 49)
    np.testing.assert_allclose(tsg.oracle_forecast(y, h=3, phi=0.5, drift=0.3), want, atol=1e-12)
    assert tsg.generate(**kw)[1]["stationarity_class"] == "trend_stationary"


# --- truth: the future continues the process on the grid -----------------------------------------------------------------------


def test_the_future_continues_the_grid_and_the_series() -> None:
    data, truth, notes = tsg.generate(**GOLDEN_1, horizon=12)
    frame = data["series"]
    assert list(frame.columns) == ["date", "y"] and len(frame) == 144
    grid = pd.date_range("2013-01-01", periods=156, freq="MS")
    assert (pd.to_datetime(frame["date"]) == grid[:144]).all()
    fut = truth["future"]
    assert fut["date"] == [d.strftime("%Y-%m-%d") for d in grid[144:]] and len(fut["y"]) == 12
    longer = tsg.generate(**{**GOLDEN_1, "n": 156})[0]["series"]["y"].to_numpy()
    np.testing.assert_array_equal(np.array(fut["y"]), longer[144:])
    np.testing.assert_array_equal(frame["y"].to_numpy(), longer[:144])
    assert notes["generator"] == "timeseries_sarima" and notes["version"] == 1 and notes["params"]["horizon"] == 12


# --- knob-off byte identity and gap_share --------------------------------------------------------------------------------------


@pytest.mark.parametrize("off", [{"gap_share": 0.0}, {"gap_share": 0}, {"random_walk": False}, {"drift": 0.0},
                                 {"seasonal_amplitude": 0.0}, {"phi": 0.0}, {"horizon": 12}])
@pytest.mark.parametrize("base", [{"seed": 0}, {"seed": 5, "n": 60}, GOLDEN_1, GOLDEN_2, GOLDEN_3, TRAP_12])
def test_a_knob_off_is_byte_identical_to_the_default_call(base: dict, off: dict) -> None:
    if any(k in base for k in off):
        pytest.skip("the base sets this knob")
    a, ta, _ = tsg.generate(**base)
    b, tb, _ = tsg.generate(**base, **off)
    assert _csv(a["series"]) == _csv(b["series"]) and ta == tb


def test_the_series_does_not_depend_on_the_horizon() -> None:
    a = tsg.generate(**GOLDEN_1, horizon=3)
    b = tsg.generate(**GOLDEN_1, horizon=24)
    assert _csv(a[0]["series"]) == _csv(b[0]["series"])
    assert a[1]["future"]["y"] == b[1]["future"]["y"][:3]


def test_the_gaps_do_not_depend_on_the_horizon() -> None:
    kw = {"seed": 7, "n": 400, "freq": "D", "gap_share": 0.05}
    a, ta, _ = tsg.generate(**kw, horizon=12)
    b, tb, _ = tsg.generate(**kw, horizon=14)
    assert ta["gaps"] == tb["gaps"] and _csv(a["series"]) == _csv(b["series"])


def test_the_values_are_rounded_to_10_decimals() -> None:
    for kw in (GOLDEN_1, GOLDEN_2, GOLDEN_3, TRAP_12):
        data, truth, _ = tsg.generate(**kw)
        y = np.concatenate([data["series"]["y"].to_numpy(), np.array(truth["future"]["y"])])
        np.testing.assert_array_equal(y, np.round(y, 10))


def test_gap_share_drops_interior_grid_points_and_nothing_else() -> None:
    kw = {"seed": 7, "n": 400, "freq": "D", "phi": 0.3}
    full = _series(kw)
    data, truth, notes = tsg.generate(**kw, gap_share=0.05)
    frame = data["series"]
    assert len(frame) == 380 and truth["gaps"]["n"] == 20 and notes["params"]["gap_share"] == 0.05
    times = pd.to_datetime(frame["date"])
    grid = pd.date_range(times.iloc[0], times.iloc[-1], freq="D")
    assert len(grid) == 400 and (len(grid) - len(frame)) / len(grid) == 0.05         # 18.3's gap_share, recomputed
    assert times.is_monotonic_increasing and times.is_unique
    dropped = truth["gaps"]["index"]
    assert dropped == sorted(dropped) and 0 not in dropped and 399 not in dropped and len(set(dropped)) == 20
    kept = full.drop(index=dropped).reset_index(drop=True)
    pd.testing.assert_frame_equal(frame, kept)
    assert tsg.generate(**kw)[1]["gaps"] == {"n": 0, "index": []}
    assert tsg.generate(**{**kw, "seed": 8}, gap_share=0.05)[1]["gaps"]["index"] != dropped


def test_a_one_percent_daily_gap_breaks_infer_freq_but_not_the_grid() -> None:
    frame = tsg.generate(seed=1, n=200, freq="D", gap_share=0.01)[0]["series"]
    times = pd.to_datetime(frame["date"])
    assert len(frame) == 198 and len(pd.date_range(times.iloc[0], times.iloc[-1], freq="D")) == 200


# --- the four goldens' data and trap 12's two tables (18.8) --------------------------------------------------------------------


def test_the_goldens_data_have_their_shape_and_grid() -> None:
    g1, g2, g3 = (_series(g) for g in (GOLDEN_1, GOLDEN_2, GOLDEN_3))
    assert len(g1) == 144 and len(g2) == 120 and len(g3) == 400
    assert (pd.to_datetime(g2["date"]) == pd.date_range("2013-01-31", periods=120, freq="ME")).all()
    assert (pd.to_datetime(g3["date"]) == pd.date_range("2013-01-01", periods=400, freq="D")).all()
    for frame in (g1, g2, g3):
        assert list(frame.columns) == ["date", "y"] and np.isfinite(frame["y"]).all()
    assert _csv(g1).startswith(b"date,y\n2013-01-01,")
    # golden 1 is seasonal: the January-July swing shows on the series itself
    month = pd.to_datetime(g1["date"]).dt.month
    assert g1["y"][month == 4].mean() - g1["y"][month == 10].mean() > 15


def test_trap_12s_two_tables() -> None:
    pos, truth, _ = tsg.generate(**TRAP_12)
    twin, twin_truth, _ = tsg.generate(**TRAP_12_TWIN)
    p, t = pos["series"], twin["series"]
    assert len(p) == 14 and len(t) == 144
    pd.testing.assert_frame_equal(p, t.iloc[:14])                               # the twin is the same process, longer
    assert truth["season_length"] == 1 == twin_truth["season_length"]          # no seasonal amplitude: m = 1 is the truth
    assert truth["stationarity_class"] == "stationary"


@pytest.mark.parametrize(
    ("kw", "sha"),
    [
        (GOLDEN_1, "e8ca1c7d6d3d7334ce14e29ea16a259b6477a63798917382e037f9af3d5b6102"),
        (GOLDEN_2, "fb7544271a0ddf4e40f4240efb2c8e795a37af18d953df0ee0af5f96cbcba8a4"),
        (GOLDEN_3, "ec3e9b17266c096261dabf9e41d0534018949b1a51c3c9b35549078fa6d05545"),
        (TRAP_12, "549e677dd4ac21b940771ee5a6be042f5b6c71e035d305060564519d745b1a33"),
        (TRAP_12_TWIN, "ee18b4ee98dc12433fc5a2237d40479ddf5a4a11ff7469d8e799d7483194223a"),
    ],
    ids=["golden_1", "golden_2", "golden_3", "trap_12", "trap_12_twin"],
)
def test_the_goldens_and_trap_tables_are_pinned(kw: dict, sha: str) -> None:
    assert hashlib.sha256(_csv(_series(kw))).hexdigest() == sha


# --- purity and refusals -------------------------------------------------------------------------------------------------------


def test_pure_and_seeded() -> None:
    a, ta, na = tsg.generate(**GOLDEN_1)
    b, tb, nb = tsg.generate(**GOLDEN_1)
    assert _csv(a["series"]) == _csv(b["series"]) and ta == tb and na == nb
    assert _csv(tsg.generate(**{**GOLDEN_1, "seed": 2})[0]["series"]) != _csv(a["series"])


@pytest.mark.parametrize(
    ("kw", "name"),
    [({"n": 1}, "n"), ({"n": 2.5}, "n"), ({"freq": "M"}, "freq"), ({"freq": "nope"}, "freq"), ({"start": "x"}, "start"),
     ({"season_length": 0}, "season_length"), ({"season_length": 1, "seasonal_amplitude": 5}, "season_length"),
     ({"seasonal_amplitude": float("nan")}, "seasonal_amplitude"), ({"phi": 1.0}, "phi"), ({"phi": -1.0}, "phi"),
     ({"sigma": 0}, "sigma"), ({"level": float("inf")}, "level"), ({"drift": "x"}, "drift"), ({"random_walk": 1}, "random_walk"),
     ({"random_walk": True, "phi": 0.5}, "phi"), ({"gap_share": 1.0}, "gap_share"), ({"gap_share": -0.1}, "gap_share"),
     ({"horizon": 0}, "horizon"), ({"n": 3, "gap_share": 0.9}, "gap_share")],
)
def test_bad_knobs_name_themselves(kw: dict, name: str) -> None:
    with pytest.raises(ValueError, match=name):
        tsg.generate(seed=0, **kw)


def test_oracle_forecast_refuses_bad_input() -> None:
    with pytest.raises(ValueError, match="history"):
        tsg.oracle_forecast(np.array([1.0, np.nan]), h=2)
    with pytest.raises(ValueError, match="h"):
        tsg.oracle_forecast(np.array([1.0, 2.0]), h=0)
