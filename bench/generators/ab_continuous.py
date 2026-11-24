"""ab_continuous: a two-arm experiment on a continuous outcome, independent or paired (EVALUATION section 3).

Contract: `generate(*, seed, n_per_arm, shift, sd_control, sd_treatment, paired, rho)` is pure and seeded
(`numpy.random.default_rng(seed)`, no I/O) and returns `(datasets, truth, notes)`; the one dataset is `events` in the long layout
(unit_id, arm, y), arms "A" (control) and "B". Both normal streams are drawn on every call (z for A, e for B), so a paired twin
differs from its unpaired positive only in the correlation: y_A = sd_control * z, y_B = shift + sd_treatment * (rho z +
sqrt(1 - rho^2) e) with rho = 0 when unpaired. Unpaired: 2 * n_per_arm distinct units; paired: n_per_arm units, each in both arms.
`truth`: mean_difference (B minus A), hedges_g (the population standardised difference, shift over sqrt of the mean variance),
se (the analytic standard error of the mean difference at `n_per_arm`).
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd

__all__ = ["generate"]


def _pos(name: str, value: object) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
        raise ValueError(f"{name} must be a positive finite number, got {value!r}")


def generate(
    *, seed: int, n_per_arm: int = 200, shift: float = 0.3, sd_control: float = 1.0, sd_treatment: float = 1.0,
    paired: bool = False, rho: float = 0.5,
) -> tuple[dict[str, pd.DataFrame], dict, dict]:
    if isinstance(n_per_arm, bool) or not isinstance(n_per_arm, int) or n_per_arm < 2:
        raise ValueError(f"n_per_arm must be an int of at least 2, got {n_per_arm!r}")
    if isinstance(shift, bool) or not isinstance(shift, (int, float)) or not math.isfinite(shift):
        raise ValueError(f"shift must be a finite number, got {shift!r}")
    _pos("sd_control", sd_control)
    _pos("sd_treatment", sd_treatment)
    if not isinstance(paired, bool):
        raise ValueError(f"paired must be a bool, got {paired!r}")
    if isinstance(rho, bool) or not isinstance(rho, (int, float)) or not -1 < rho < 1:
        raise ValueError(f"rho must be strictly between -1 and 1, got {rho!r}")
    rng = np.random.default_rng(seed)
    n = n_per_arm
    z = rng.standard_normal(n)
    e = rng.standard_normal(n)
    r = rho if paired else 0.0
    y_a = sd_control * z
    y_b = shift + sd_treatment * (r * z + math.sqrt(1 - r * r) * e)
    ids = [f"u{i:06d}" for i in range(n)]
    ids_b = ids if paired else [f"u{i:06d}" for i in range(n, 2 * n)]
    frame = pd.DataFrame({"unit_id": ids + ids_b, "arm": ["A"] * n + ["B"] * n, "y": np.concatenate([y_a, y_b])})
    var = sd_control**2 + sd_treatment**2 - (2 * r * sd_control * sd_treatment if paired else 0.0)
    truth = {
        "mean_difference": float(shift),
        "hedges_g": shift / math.sqrt((sd_control**2 + sd_treatment**2) / 2),
        "se": math.sqrt(var / n),
    }
    notes = {
        "generator": "ab_continuous",
        "version": 1,
        "params": {"seed": seed, "n_per_arm": n, "shift": shift, "sd_control": sd_control, "sd_treatment": sd_treatment,
                   "paired": paired, "rho": rho},
    }
    return {"events": frame}, truth, notes
