"""ab_conversion: a randomised two-arm conversion experiment with optional planted faults (EVALUATION section 3).

Contract: `generate(*, seed, n_per_arm, p_control, p_treatment, days, srm_drop, from_day, stop_day, sessions_per_user,
n_secondary, p_secondary, arms)` is pure and seeded (`numpy.random.default_rng(seed)`, no I/O) and returns
`(datasets, truth, notes)`; the one dataset is `events`. Each arm has exactly `n_per_arm` users (arms[0] the control), rows are
shuffled, and every stream is drawn on every call, in the order row permutation, day, conversion uniforms, SRM uniforms, secondary
uniforms, then (last, so no earlier output moves) the conversion uniforms of sessions 2..k. A twin therefore differs from its
positive only in the planted fault.
- `srm_drop`: each treatment row with day >= `from_day` is removed when its SRM uniform is below `srm_drop` (a logging loss that
  starts on a day: the sample ratio mismatch of Fabijan et al. 2019).
- `stop_day`: rows with day > `stop_day` are removed after the draws (the experiment was stopped early: peeking).
- `sessions_per_user` k > 1: each user's row is repeated k times with its own conversion draw (rows are sessions, the unit of
  randomisation is the user).
- `n_secondary` metrics `m01..mNN` are Bernoulli(`p_secondary`) with no arm effect (a guardrail family with no true effect).
Columns: user_id, arm, day, converted, m01..mNN. `truth`: risk_difference (treatment minus control), relative_risk, se
(unpooled, at `n_per_arm`), srm, planned_days, observed_days, unit.
Skipped knobs: novelty decay, a CUPED covariate and unequal planned ratios; add them when a golden needs them.
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd

__all__ = ["generate"]


def _int(name: str, value: object, lo: int, hi: int | None = None) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < lo or (hi is not None and value > hi):
        raise ValueError(f"{name} must be an int of at least {lo}{'' if hi is None else f' and at most {hi}'}, got {value!r}")


def _prob(name: str, value: object, lo_open: bool = True) -> None:
    ok = isinstance(value, (int, float)) and not isinstance(value, bool) and (0 < value < 1 if lo_open else 0 <= value < 1)
    if not ok:
        raise ValueError(f"{name} must be strictly between 0 and 1{'' if lo_open else ' (0 allowed)'}, got {value!r}")


def generate(
    *, seed: int, n_per_arm: int = 24000, p_control: float = 0.041, p_treatment: float = 0.0445, days: int = 14,
    srm_drop: float = 0.0, from_day: int = 3, stop_day: int | None = None, sessions_per_user: int = 1, n_secondary: int = 0,
    p_secondary: float = 0.2, arms: tuple[str, str] = ("A", "B"),
) -> tuple[dict[str, pd.DataFrame], dict, dict]:
    _int("n_per_arm", n_per_arm, 2)
    _prob("p_control", p_control)
    _prob("p_treatment", p_treatment)
    _int("days", days, 1)
    _prob("srm_drop", srm_drop, lo_open=False)
    _int("from_day", from_day, 1, days)
    if stop_day is not None:
        _int("stop_day", stop_day, 1)
    _int("sessions_per_user", sessions_per_user, 1)
    _int("n_secondary", n_secondary, 0, 99)
    _prob("p_secondary", p_secondary)
    two_names = isinstance(arms, (tuple, list)) and len(arms) == 2 and all(isinstance(a, str) and a for a in arms)
    if not (two_names and arms[0] != arms[1]):
        raise ValueError(f"arms must be two distinct non-empty strings, got {arms!r}")
    rng = np.random.default_rng(seed)
    n = 2 * n_per_arm
    order = rng.permutation(n)
    day = rng.integers(1, days + 1, n)
    u_conv = rng.random(n)
    u_srm = rng.random(n)
    u_sec = rng.random((n, n_secondary))
    u_more = rng.random((n, sessions_per_user - 1))
    treated = np.arange(n) >= n_per_arm
    p = np.where(treated, p_treatment, p_control)
    cols: dict[str, object] = {
        "user_id": np.array([f"u{i:06d}" for i in range(n)])[order],
        "arm": np.where(treated, arms[1], arms[0])[order],
        "day": day[order],
        "converted": (u_conv < p)[order].astype(int),
    }
    for j in range(n_secondary):
        cols[f"m{j + 1:02d}"] = (u_sec[:, j] < p_secondary)[order].astype(int)
    frame = pd.DataFrame(cols)
    more = (u_more < p[:, None])[order].astype(int)
    keep = np.ones(n, dtype=bool)
    if srm_drop > 0:
        keep &= ~((frame["arm"] == arms[1]).to_numpy() & (frame["day"] >= from_day).to_numpy() & (u_srm[order] < srm_drop))
    if stop_day is not None:
        keep &= (frame["day"] <= stop_day).to_numpy()
    frames = [frame.assign(converted=more[:, s - 1]) if s else frame for s in range(sessions_per_user)]
    frame = pd.concat(frames, ignore_index=True)[np.tile(keep, sessions_per_user)].reset_index(drop=True)
    se = math.sqrt(p_control * (1 - p_control) / n_per_arm + p_treatment * (1 - p_treatment) / n_per_arm)
    truth = {
        "risk_difference": p_treatment - p_control,
        "relative_risk": p_treatment / p_control,
        "se": se,
        "srm": srm_drop > 0,
        "planned_days": days,
        "observed_days": int(frame["day"].max() - frame["day"].min()) + 1,
        "unit": "user",
    }
    notes = {
        "generator": "ab_conversion",
        "version": 1,
        "params": {
            "seed": seed, "n_per_arm": n_per_arm, "p_control": p_control, "p_treatment": p_treatment, "days": days,
            "srm_drop": srm_drop, "from_day": from_day, "stop_day": stop_day, "sessions_per_user": sessions_per_user,
            "n_secondary": n_secondary, "p_secondary": p_secondary, "arms": list(arms),
        },
    }
    return {"events": frame}, truth, notes
