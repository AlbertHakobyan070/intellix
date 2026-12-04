"""Seeded synthetic data for the demo chains (tests/live/test_chains.py, docs/guides/demo-chains.md).

Every file is generated, never downloaded, so a chain's truth is known before it runs:

- ``ab_events(out)``: bench task ``wf.ab_conversion_lift_01`` (bench generator ``ab_conversion``, seed 21, 4,000 users per arm,
  10% against 12%); the oracle B minus A on the sample is ``AB_ORACLE``.
- ``churn(out)``: a churn table drawn from a logistic model with fixed coefficients (seed 20261130, 1,200 rows); returns the
  truth, including the ROC AUC of the true probabilities, the ceiling a fitted classifier should approach.
- ``TRAP15``: the committed fixture of trap 15 (unequal n and spread), where Welch's t is right and Student's t is the trap.
"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
TRAP15 = ROOT / "tests" / "fixtures" / "stats" / "trap15.csv"
TRAP15_TRUTH = {"test": "welch_t", "must_not": "student_t", "mean_difference_b_minus_a": 0.71325, "tolerance": 1e-4}
AB_ORACLE = 0.021750000000000005                     # wf.ab_conversion_lift_01's expected.truth.estimate
CHURN_SEED, CHURN_N = 20261130, 1200


def ab_events(out: Path) -> Path:
    spec = importlib.util.spec_from_file_location("ab_conversion_chain", ROOT / "bench" / "generators" / "ab_conversion.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    frames, _, _ = module.generate(seed=21, n_per_arm=4000, p_control=0.10, p_treatment=0.12)
    path = out / "events.csv"
    frames["events"].to_csv(path, index=False, lineterminator="\n")
    return path


def churn(out: Path) -> tuple[Path, dict]:
    rng = np.random.default_rng(CHURN_SEED)
    tenure = rng.integers(1, 73, CHURN_N)
    fee = np.round(rng.uniform(15, 120, CHURN_N), 2)
    calls = rng.poisson(1.5, CHURN_N)
    annual = rng.random(CHURN_N) < 0.4
    p = 1 / (1 + np.exp(-(-1.2 - 0.045 * tenure + 0.022 * fee + 0.45 * calls - 1.1 * annual)))
    y = (rng.random(CHURN_N) < p).astype(int)
    ranks = np.empty(CHURN_N)
    ranks[np.argsort(p)] = np.arange(1, CHURN_N + 1)
    pos = y == 1
    auc = (ranks[pos].sum() - pos.sum() * (pos.sum() + 1) / 2) / (pos.sum() * (~pos).sum())
    path = out / "churn.csv"
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write("customer_id,tenure_months,monthly_fee,support_calls,contract,churned\n")
        for i in range(CHURN_N):
            f.write(f"C{i:05d},{tenure[i]},{fee[i]:.2f},{calls[i]},{'annual' if annual[i] else 'monthly'},{y[i]}\n")
    truth = {"seed": CHURN_SEED, "n_rows": CHURN_N, "positive_rate": round(float(y.mean()), 4),
             "oracle_roc_auc": round(float(auc), 4)}
    (out / "churn_truth.json").write_text(json.dumps(truth, indent=1), encoding="utf-8")
    return path, truth
