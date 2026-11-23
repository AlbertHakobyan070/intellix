"""Calibration of the estimate (docs/contracts/M8.md section 2.9; pure, stdlib).

Contract:
- `pit` is the predictive CDF at the actual work time; `coverage` equals `core.v_eta_coverage` (EVALUATION section 10) and
  `adr_evidence` equals `core.v_eta_runs`, including the views' clamp of every logarithm's argument at 1 s.
- `next_c` is M8-D14: below `CAL_MIN_N` observations, or while the Wilson 95 % interval of coverage@80 holds 0.80, `c` stays;
  an interval entirely below 0.80 raises it by `C_UP`, one entirely above lowers it by `C_DOWN`; the result is clamped to
  [`C_MIN`, `C_MAX`].
- The dataclasses are in-process values (not cross-process contracts): no JSON Schema."""
from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

from ds_agents.eta.models import Basis, Prediction
from ds_agents.eta.tdist import t_cdf

C_UP, C_DOWN, C_MIN, C_MAX = 1.1, 0.95, 0.5, 3.0
CAL_MIN_N = 20
CAL_WINDOW_DAYS = 30
GATE_N = 200


@dataclass(frozen=True)
class Settled:
    actual_s: float
    p50_s: float
    p80_s: float
    pit: float
    basis: Basis


@dataclass(frozen=True)
class Coverage:
    n: int
    coverage_50: float | None
    coverage_80: float | None
    log_error: float | None
    sharpness: float | None
    prior_share: float | None
    pit_hist: tuple[int, ...]            # ten equal bins; pit = 1 falls in the last


@dataclass(frozen=True)
class RunSettled:
    actual_s: float
    mc_p50_s: float
    mc_p80_s: float
    cp_p50_s: float
    cp_p80_s: float


@dataclass(frozen=True)
class AdrEvidence:
    n: int
    mc_coverage_80: float | None
    cp_coverage_80: float | None
    mc_sharpness: float | None
    cp_sharpness: float | None


def _ln1(x: float) -> float:
    return math.log(max(x, 1.0))


def _mean(values: Sequence[float]) -> float | None:
    return math.fsum(values) / len(values) if values else None


def pit(actual_s: float, pred: Prediction) -> float:
    """The probability integral transform of the actual work time under the stored predictive, in [0, 1]."""
    return min(1.0, max(0.0, t_cdf((_ln1(actual_s) - pred.mu) / pred.scale, pred.df)))


def coverage(rows: Sequence[Settled]) -> Coverage:
    hist = [0] * 10
    for r in rows:
        hist[min(math.floor(r.pit * 10), 9)] += 1
    return Coverage(
        n=len(rows), coverage_50=_mean([float(r.actual_s <= r.p50_s) for r in rows]),
        coverage_80=_mean([float(r.actual_s <= r.p80_s) for r in rows]),
        log_error=_mean([abs(_ln1(r.actual_s) - _ln1(r.p50_s)) for r in rows]),
        sharpness=_mean([_ln1(r.p80_s) - _ln1(r.p50_s) for r in rows]),
        prior_share=_mean([float(r.basis == "prior") for r in rows]), pit_hist=tuple(hist))


def _wilson(k: int, n: int, z: float = 1.959963984540054) -> tuple[float, float]:
    # ponytail: duplicates bench.stats.wilson (M8-5a); use that function once M8-5a merges
    p = k / n
    centre = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return centre - half, centre + half


def next_c(c: float, hits: int, n: int) -> float:
    if not 0 <= hits <= n:
        raise ValueError(f"hits must be within 0..n, got {hits} of {n}")
    if n < CAL_MIN_N:
        return c
    lo, hi = _wilson(hits, n)
    if hi < 0.80:
        c *= C_UP
    elif lo > 0.80:
        c *= C_DOWN
    return min(C_MAX, max(C_MIN, c))


def adr_evidence(runs: Sequence[RunSettled]) -> AdrEvidence:
    return AdrEvidence(
        n=len(runs), mc_coverage_80=_mean([float(r.actual_s <= r.mc_p80_s) for r in runs]),
        cp_coverage_80=_mean([float(r.actual_s <= r.cp_p80_s) for r in runs]),
        mc_sharpness=_mean([_ln1(r.mc_p80_s) - _ln1(r.mc_p50_s) for r in runs]),
        cp_sharpness=_mean([_ln1(r.cp_p80_s) - _ln1(r.cp_p50_s) for r in runs]))
