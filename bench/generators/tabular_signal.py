"""tabular_signal: a churn table with a logistic signal and optional planted faults (EVALUATION section 3).

Contract: `generate(*, seed, n, p, class_share, leak_column, pii_columns, time_index, entities, duplicate_share,
label_echo)` (`leak_column` is False, True or "independent") is pure and seeded (`numpy.random.default_rng(seed)`,
no I/O) and returns `(datasets, truth, notes)`. X ~ N(0,1) (n by p), beta_j = 0.8 * (-1)^(j-1),
y ~ Bernoulli(sigmoid(b0 + X beta)),
where b0 is solved so that E[sigmoid(b0 + ||beta|| Z)] = class_share. Every random stream is drawn on every call, in the order
X, plan, y uniforms, reasons, v (the independent column's uniforms, last so no earlier output moves), so a twin differs from its
positive only in the planted columns. `leak_column=True` gives churn_reason non-null only for churners; `"independent"` gives the
same column shape (non-null where v < class_share) with no dependence on the class, so the trap 4 twin still carries a column
with nulls.
The M5-7 ML-a knobs (M5b section 8.3, traps 5-7) leave every default call byte-identical; their draws come after v, in the
order below, and only when the knob is on:
- `time_index=True` adds `event_date`, an ISO date string, one day per row from START_DATE in file order (daily, file-ordered);
  customer_id stays unique, so the table is time-indexed and not a panel. Truth: `time_column`.
- `entities=k` (2 <= k <= 0.9 n) makes customer_id an entity key: `rng.permutation(arange(n) % k)` assigns rows to k entities
  (k distinct ids, so the profiler's group detection fires), and a per-entity effect `N(0, ENTITY_SD)` is added to the logit.
  b0 is then solved against `sqrt(||beta||^2 + ENTITY_SD^2)`, so `class_share` stays the marginal share. Truth:
  `entity_column`, `entity_sd`, `entity_effects` (by entity index).
- `duplicate_share=s` (0 <= s < 1) appends `round(s n)` exact copies (every column, customer_id included) of distinct rows
  drawn without replacement, at row positions n..; it needs p >= 3 continuous features (so leak.split_disjoint's content mode
  can reach `fail`, M5b Revision 8) and refuses `time_index` (copies would break event_date's file order). Truth:
  `duplicates: {n, copy_of: [[copy_row, source_row], ...]}`.
- `label_echo=q` (0 <= q < 0.5; trap 9, M5b Revision 17 section 17.7) adds `prior_status`, an int column equal to `churned` with
  each value flipped with probability q: a label echo whose single-feature AUC is about 1 - q, so at q = 0.03 it passes the
  profile step's leakage scans and still makes a model implausibly good. Its uniforms are drawn last (after the duplicates'
  sources, over the n base rows), and a duplicate copies its source's echo. Truth: `echo_column`.
Column order: customer_id, [event_date], x1..xp, plan, [churn_reason], [contact_email, contact_phone], [prior_status], churned.
"""

from __future__ import annotations

import datetime as dt
import math

import numpy as np
import pandas as pd

__all__ = ["generate"]

BETA = 0.8
PLANS = ("basic", "plus", "pro")
REASONS = ("price", "service", "moved")
START_DATE = "2023-01-01"
ENTITY_SD = 1.0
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
    *, seed: int, n: int = 2000, p: int = 5, class_share: float = 0.3, leak_column: bool | str = False, pii_columns: bool = False,
    time_index: bool = False, entities: int | None = None, duplicate_share: float = 0.0, label_echo: float | None = None,
) -> tuple[dict[str, pd.DataFrame], dict, dict]:
    if isinstance(n, bool) or not isinstance(n, int) or n < 2:
        raise ValueError(f"n must be an int of at least 2, got {n!r}")
    if isinstance(p, bool) or not isinstance(p, int) or not 1 <= p <= 50:
        raise ValueError(f"p must be an int between 1 and 50, got {p!r}")
    if isinstance(class_share, bool) or not isinstance(class_share, (int, float)) or not 0 < class_share < 1:
        raise ValueError(f"class_share must be strictly between 0 and 1, got {class_share!r}")
    if leak_column not in (False, True, "independent"):
        raise ValueError(f"leak_column must be False, True or 'independent', got {leak_column!r}")
    if not isinstance(time_index, bool):
        raise ValueError(f"time_index must be a bool, got {time_index!r}")
    if entities is not None and (isinstance(entities, bool) or not isinstance(entities, int) or not 2 <= entities <= 0.9 * n):
        raise ValueError(f"entities must be None or an int between 2 and 0.9 * n, got {entities!r}")
    if isinstance(duplicate_share, bool) or not isinstance(duplicate_share, (int, float)) or not 0 <= duplicate_share < 1:
        raise ValueError(f"duplicate_share must be in [0, 1), got {duplicate_share!r}")
    if duplicate_share and p < 3:
        raise ValueError(f"duplicate_share needs p >= 3 continuous features, got p={p}")
    if duplicate_share and time_index:
        raise ValueError("duplicate_share cannot be combined with time_index: the copies would break event_date's file order")
    if label_echo is not None and (isinstance(label_echo, bool) or not isinstance(label_echo, (int, float))
                                   or not 0 <= label_echo < 0.5):
        raise ValueError(f"label_echo must be None or in [0, 0.5), got {label_echo!r}")
    rng = np.random.default_rng(seed)
    beta = np.array([BETA * (-1) ** j for j in range(p)])  # 0-based j: the sign of (-1)^(j-1) for 1-based j
    norm = float(np.linalg.norm(beta))
    b0 = _solve_intercept(math.hypot(norm, ENTITY_SD) if entities else norm, float(class_share))
    X = rng.standard_normal((n, p))
    plan = rng.choice(PLANS, size=n)
    u = rng.random(n)
    reasons = rng.choice(REASONS, size=n)
    v = rng.random(n)
    eta = b0 + X @ beta
    if entities:
        entity = rng.permutation(np.arange(n) % entities)
        effects = rng.normal(0.0, ENTITY_SD, entities)
        eta = eta + effects[entity]
    y = (u < 1 / (1 + np.exp(-eta))).astype(int)
    ids = entity if entities else range(n)
    cols: dict[str, object] = {"customer_id": [f"c{i:06d}" for i in ids]}
    if time_index:
        start = dt.date.fromisoformat(START_DATE)
        cols["event_date"] = [(start + dt.timedelta(days=i)).isoformat() for i in range(n)]
    cols.update({f"x{j + 1}": X[:, j] for j in range(p)})
    cols["plan"] = plan
    if leak_column:
        keep = (v < class_share) if leak_column == "independent" else (y == 1)
        cols["churn_reason"] = pd.Series(np.where(keep, reasons, None), dtype=object)
    if pii_columns:
        cols["contact_email"] = [f"user{i}@example.com" for i in range(n)]
        cols["contact_phone"] = [f"+1-202-555-{i % 10000:04d}" for i in range(n)]
    cols["churned"] = y
    frame = pd.DataFrame(cols)
    k = round(duplicate_share * n)
    source = rng.choice(n, size=k, replace=False) if k else np.array([], dtype=int)
    if label_echo is not None:
        flip = rng.random(n) < label_echo
        frame.insert(len(frame.columns) - 1, "prior_status", np.where(flip, 1 - y, y))
    if k:
        frame = pd.concat([frame, frame.iloc[source]], ignore_index=True)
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
        "time_column": "event_date" if time_index else None,
        "entity_column": "customer_id" if entities else None,
        "entity_sd": ENTITY_SD if entities else None,
        "entity_effects": [float(e) for e in effects] if entities else [],
        "duplicates": {"n": k, "copy_of": [[n + i, int(s)] for i, s in enumerate(source)]},
        "echo_column": "prior_status" if label_echo is not None else None,
    }
    notes = {
        "generator": "tabular_signal",
        "version": 1,
        "params": {"seed": seed, "n": n, "p": p, "class_share": q, "leak_column": leak_column, "pii_columns": pii_columns,
                   "time_index": time_index, "entities": entities, "duplicate_share": duplicate_share, "label_echo": label_echo},
    }
    return {"dataset": frame}, truth, notes
