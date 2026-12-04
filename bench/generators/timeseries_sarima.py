"""timeseries_sarima: one univariate series on a regular grid with known truth (EVALUATION section 3; M5b Revision 18 18.8).

Contract: `generate(*, seed, n, freq, start, season_length, seasonal_amplitude, phi, sigma, level, drift, random_walk, gap_share,
horizon)` is pure and seeded (`numpy.random.default_rng(seed)`, no I/O) and returns `(datasets, truth, notes)`:
- `datasets = {"series": DataFrame[date, y]}`; `date` is a string on `pandas.date_range(start, periods=n, freq=freq)`
  (`%Y-%m-%d` when every grid time is midnight, else `%Y-%m-%dT%H:%M:%S`); `freq` is a pandas 3 alias (`MS`, `ME`, `D`, ...;
  `M` is refused by `to_offset`, Revision 18 F6).
- The process over t = 0 .. n + horizon - 1, with s(t) = seasonal_amplitude * sin(2 pi t / season_length) and e_t ~ N(0, 1)
  (one draw of n + horizon normals, so the series does not depend on `horizon` and a longer call extends a shorter one):
  - default (stationary AR(1) around a deterministic mean): y_t = level + drift t + s(t) + u_t, u_t = phi u_{t-1} + sigma e_t,
    u_0 = sigma e_0 / sqrt(1 - phi^2) (the stationary start);
  - `random_walk=True`: y_t = level + s(t) + sum_{i <= t} (drift + sigma e_i); `phi` must be 0 (no ARIMA(1,1,0) mode).
- `gap_share=g` drops round(g n) interior grid points (never the first or the last, so the grid from first to last keeps n
  points and 18.3's recomputed gap_share is exactly round(g n) / n), drawn from `default_rng([seed, 1])` (independent of the
  normals, so the gaps do not depend on `horizon`) and only when the knob is on; every default call is byte-identical to the
  same call with a knob at its off value.
- Every value (the frame's and `truth.future`'s) is rounded to 10 decimals, so the CSV bytes do not rest on the last ULP of
  `np.sin` or the normals on a given host.
- `truth`: `future` (`{date, y}`: the next `horizon` grid points and the process' values there), `season_length` (the
  generator's when `seasonal_amplitude != 0`, else 1), `stationarity_class` of the deseasonalised process (`stationary`,
  `trend_stationary` when drift != 0, `difference_stationary` for a random walk), `gaps: {n, index}` (dropped grid positions).
- `oracle_forecast(history, *, h, <the model knobs>)` is the true conditional mean of the next `h` values given a gap-free
  history that starts at t = 0: mean(T + k) + phi^k (y_T - mean(T)) by default, y_T + s(T + k) - s(T) + k drift for a random walk.
- Not built (doc debt, EVALUATION section 3): SARIMA orders and a structural break.
Errors: a bad knob is `ValueError` naming it.
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd

__all__ = ["generate", "oracle_forecast"]


def _num(name: str, value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{name} must be a finite number, got {value!r}")
    return float(value)


def _int(name: str, value: object, low: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < low:
        raise ValueError(f"{name} must be an int of at least {low}, got {value!r}")
    return value


def _model(season_length: object, seasonal_amplitude: object, phi: object, level: object, drift: object,
           random_walk: object) -> tuple[int, float, float, float, float, bool]:
    m = _int("season_length", season_length, 1)
    amp = _num("seasonal_amplitude", seasonal_amplitude)
    if amp and m < 2:
        raise ValueError(f"season_length must be at least 2 with a seasonal_amplitude, got {m}")
    ar = _num("phi", phi)
    if not -1 < ar < 1:
        raise ValueError(f"phi must be strictly between -1 and 1, got {phi!r}")
    if not isinstance(random_walk, bool):
        raise ValueError(f"random_walk must be a bool, got {random_walk!r}")
    if random_walk and ar:
        raise ValueError(f"phi must be 0 with random_walk (no ARIMA(1,1,0) mode), got {phi!r}")
    return m, amp, ar, _num("level", level), _num("drift", drift), random_walk


def _seasonal(t: np.ndarray, m: int, amp: float) -> np.ndarray:
    return amp * np.sin(2 * np.pi * t / m) if amp else np.zeros(len(t))


def oracle_forecast(
    history: np.ndarray, *, h: int, season_length: int = 12, seasonal_amplitude: float = 0.0, phi: float = 0.0,
    level: float = 100.0, drift: float = 0.0, random_walk: bool = False,
) -> np.ndarray:
    m, amp, ar, lvl, dr, rw = _model(season_length, seasonal_amplitude, phi, level, drift, random_walk)
    _int("h", h, 1)
    y = np.asarray(history, dtype=float)
    if y.ndim != 1 or len(y) < 1 or not np.isfinite(y).all():
        raise ValueError("history must be a non-empty 1-D gap-free finite series starting at t = 0")
    last = len(y) - 1
    k = np.arange(1, h + 1)
    s = _seasonal(np.arange(last, last + h + 1), m, amp)
    if rw:
        return y[-1] + s[1:] - s[0] + k * dr
    mean_last = lvl + dr * last + s[0]
    return lvl + dr * (last + k) + s[1:] + ar**k * (y[-1] - mean_last)


def generate(
    *, seed: int, n: int = 144, freq: str = "MS", start: str = "2013-01-01", season_length: int = 12,
    seasonal_amplitude: float = 0.0, phi: float = 0.0, sigma: float = 1.0, level: float = 100.0, drift: float = 0.0,
    random_walk: bool = False, gap_share: float = 0.0, horizon: int = 12,
) -> tuple[dict[str, pd.DataFrame], dict, dict]:
    _int("n", n, 2)
    _int("horizon", horizon, 1)
    m, amp, ar, lvl, dr, rw = _model(season_length, seasonal_amplitude, phi, level, drift, random_walk)
    sd = _num("sigma", sigma)
    if sd <= 0:
        raise ValueError(f"sigma must be positive, got {sigma!r}")
    g = _num("gap_share", gap_share)
    k = round(g * n)
    if not 0 <= g < 1 or k > n - 2:
        raise ValueError(f"gap_share must be in [0, 1) and leave the first and last of n={n} points, got {gap_share!r}")
    try:
        offset = pd.tseries.frequencies.to_offset(freq)
    except (TypeError, ValueError) as error:
        raise ValueError(f"freq must be a pandas offset alias, got {freq!r}") from error
    try:
        first = pd.Timestamp(start)
    except (TypeError, ValueError) as error:
        raise ValueError(f"start must be a timestamp, got {start!r}") from error
    if pd.isna(first):
        raise ValueError(f"start must be a timestamp, got {start!r}")
    rng = np.random.default_rng(seed)
    total = n + horizon
    e = rng.standard_normal(total)
    t = np.arange(total)
    s = _seasonal(t, m, amp)
    if rw:
        y = lvl + s + np.cumsum(dr + sd * e)
    else:
        u = np.empty(total)
        u[0] = sd * e[0] / math.sqrt(1 - ar * ar)
        for i in range(1, total):
            u[i] = ar * u[i - 1] + sd * e[i]
        y = lvl + dr * t + s + u
    y = np.round(y, 10)
    grid = pd.date_range(first, periods=total, freq=offset)
    dates = grid.strftime("%Y-%m-%d" if (grid == grid.normalize()).all() else "%Y-%m-%dT%H:%M:%S")
    gap_rng = np.random.default_rng([seed, 1])
    gaps = sorted(int(i) for i in gap_rng.choice(np.arange(1, n - 1), size=k, replace=False)) if k else []
    keep = np.setdiff1d(np.arange(n), gaps)
    frame = pd.DataFrame({"date": list(dates[keep]), "y": y[keep]})
    truth = {
        "future": {"date": list(dates[n:]), "y": [float(v) for v in y[n:]]},
        "season_length": m if amp else 1,
        "stationarity_class": "difference_stationary" if rw else "trend_stationary" if dr else "stationary",
        "gaps": {"n": k, "index": gaps},
    }
    notes = {
        "generator": "timeseries_sarima",
        "version": 1,
        "params": {"seed": seed, "n": n, "freq": offset.freqstr, "start": start, "season_length": m, "seasonal_amplitude": amp,
                   "phi": ar, "sigma": sd, "level": lvl, "drift": dr, "random_walk": rw, "gap_share": g, "horizon": horizon},
    }
    return {"series": frame}, truth, notes
