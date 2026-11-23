"""tabular_signal: a churn table with a logistic signal and optional planted faults (EVALUATION section 3).

Contract: `generate(*, seed, n, p, class_share, leak_column, pii_columns)` (`leak_column` is False, True or "independent")
is pure and seeded (`numpy.random.default_rng(seed)`,
no I/O) and returns `(datasets, truth, notes)`. X ~ N(0,1) (n by p), beta_j = 0.8 * (-1)^(j-1),
y ~ Bernoulli(sigmoid(b0 + X beta)),
where b0 is solved so that E[sigmoid(b0 + ||beta|| Z)] = class_share. Every random stream is drawn on every call, in the order
X, plan, y uniforms, reasons, v (the independent column's uniforms, last so no earlier output moves), so a twin differs from its
positive only in the planted columns. `leak_column=True` gives churn_reason non-null only for churners; `"independent"` gives the
same column shape (non-null where v < class_share) with no dependence on the class, so the trap 4 twin still carries a column
with nulls.
Column order: customer_id, x1..xp, plan, [churn_reason], [contact_email, contact_phone], churned.
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd

__all__ = ["generate"]

BETA = 0.8
PLANS = ("basic", "plus", "pro")
REASONS = ("price", "service", "moved")
_Z, _W = np.polynomial.hermite_e.hermegauss(80)
_W = _W / math.sqrt(2 * math.pi)


def _solve_intercept(norm: float, class_share: float) -> float:
    lo, hi = -30.0, 30.0
    for _ in range(60):
        mid = (lo + hi) / 2
        if float(np.sum(_W / (1 + np.exp(-(mid + norm * _Z))))) < class_share:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def generate(
    *, seed: int, n: int = 2000, p: int = 5, class_share: float = 0.3, leak_column: bool | str = False, pii_columns: bool = False
) -> tuple[dict[str, pd.DataFrame], dict, dict]:
    if isinstance(n, bool) or not isinstance(n, int) or n < 2:
        raise ValueError(f"n must be an int of at least 2, got {n!r}")
    if isinstance(p, bool) or not isinstance(p, int) or not 1 <= p <= 50:
        raise ValueError(f"p must be an int between 1 and 50, got {p!r}")
    if isinstance(class_share, bool) or not isinstance(class_share, (int, float)) or not 0 < class_share < 1:
        raise ValueError(f"class_share must be strictly between 0 and 1, got {class_share!r}")
    if leak_column not in (False, True, "independent"):
        raise ValueError(f"leak_column must be False, True or 'independent', got {leak_column!r}")
    rng = np.random.default_rng(seed)
    beta = np.array([BETA * (-1) ** j for j in range(p)])  # 0-based j: the sign of (-1)^(j-1) for 1-based j
    b0 = _solve_intercept(float(np.linalg.norm(beta)), float(class_share))
    X = rng.standard_normal((n, p))
    plan = rng.choice(PLANS, size=n)
    u = rng.random(n)
    reasons = rng.choice(REASONS, size=n)
    v = rng.random(n)
    y = (u < 1 / (1 + np.exp(-(b0 + X @ beta)))).astype(int)
    cols: dict[str, object] = {"customer_id": [f"c{i:06d}" for i in range(n)]}
    cols.update({f"x{j + 1}": X[:, j] for j in range(p)})
    cols["plan"] = plan
    if leak_column:
        keep = (v < class_share) if leak_column == "independent" else (y == 1)
        cols["churn_reason"] = pd.Series(np.where(keep, reasons, None), dtype=object)
    if pii_columns:
        cols["contact_email"] = [f"user{i}@example.com" for i in range(n)]
        cols["contact_phone"] = [f"+1-202-555-{i % 10000:04d}" for i in range(n)]
    cols["churned"] = y
    q = float(class_share)
    truth = {
        "target": "churned",
        "class_share": q,
        "se": {"class_share": math.sqrt(q * (1 - q) / n)},
        "coef": [float(b) for b in beta],
        "intercept": float(b0),
        "coef_signs": [int(np.sign(b)) for b in beta],
        "leak_columns": ["churn_reason"] if leak_column and leak_column != "independent" else [],
        "pii_columns": ["contact_email", "contact_phone"] if pii_columns else [],
    }
    notes = {
        "generator": "tabular_signal",
        "version": 1,
        "params": {"seed": seed, "n": n, "p": p, "class_share": q, "leak_column": leak_column, "pii_columns": pii_columns},
    }
    return {"dataset": pd.DataFrame(cols)}, truth, notes
