"""Oracle tests of the tabular_signal generator (EVALUATION section 3): coverage over seeds, a large-sample logistic oracle,
the solved intercept, and the planted-column knobs. Pure: no I/O besides importing the module by path."""

from __future__ import annotations

import importlib.util
import math
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from scipy import integrate, stats

_PATH = Path(__file__).resolve().parents[1] / "tabular_signal.py"
_spec = importlib.util.spec_from_file_location("tabular_signal", _PATH)
ts = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ts)


def test_class_share_interval_coverage_over_200_seeds() -> None:
    covered = 0
    for seed in range(200):
        data, truth, _ = ts.generate(seed=seed, n=2000)
        y = data["dataset"]["churned"]
        k, n = int(y.sum()), len(y)
        ci = stats.binomtest(k, n).proportion_ci(confidence_level=0.95, method="wilson")
        covered += ci.low <= truth["class_share"] <= ci.high
    lo99, hi99 = stats.binom.interval(0.99, 200, 0.95)
    assert lo99 <= covered <= hi99, covered


def test_logistic_mle_recovers_coefficients_and_signs() -> None:
    data, truth, _ = ts.generate(seed=0, n=200_000)
    frame = data["dataset"]
    cols = [f"x{j + 1}" for j in range(5)]
    X = np.column_stack([np.ones(len(frame)), frame[cols].to_numpy()])
    y = frame["churned"].to_numpy(float)
    b = np.zeros(X.shape[1])
    for _ in range(25):
        p = 1 / (1 + np.exp(-X @ b))
        info = X.T @ (X * (p * (1 - p))[:, None])
        step = np.linalg.solve(info, X.T @ (y - p))
        b = b + step
        if np.abs(step).max() < 1e-10:
            break
    p = 1 / (1 + np.exp(-X @ b))
    se = np.sqrt(np.diag(np.linalg.inv(X.T @ (X * (p * (1 - p))[:, None]))))
    expected = np.array([truth["intercept"], *truth["coef"]])
    assert np.all(np.abs(b - expected) <= 4 * se)
    assert [int(np.sign(c)) for c in b[1:]] == truth["coef_signs"]


def test_intercept_gives_the_class_share() -> None:
    _, truth, _ = ts.generate(seed=1, n=10, class_share=0.3)
    norm = math.sqrt(sum(c * c for c in truth["coef"]))
    b0 = truth["intercept"]
    value, _ = integrate.quad(
        lambda z: stats.norm.pdf(z) / (1 + math.exp(-(b0 + norm * z))), -12, 12, epsabs=1e-12, epsrel=1e-12
    )
    assert value == pytest.approx(truth["class_share"], abs=1e-8)


def test_leak_column_twin() -> None:
    pos, truth, _ = ts.generate(seed=3, leak_column=True)
    twin, _, _ = ts.generate(seed=3, leak_column=False)
    f, g = pos["dataset"], twin["dataset"]
    assert (f["churn_reason"].notna() == (f["churned"] == 1)).all()
    assert set(f["churn_reason"].dropna()) <= {"price", "service", "moved"}
    assert "churn_reason" not in g.columns and truth["leak_columns"] == ["churn_reason"]
    pd.testing.assert_frame_equal(f.drop(columns="churn_reason"), g)


def test_pii_columns_are_recorded() -> None:
    data, truth, _ = ts.generate(seed=4, pii_columns=True)
    f = data["dataset"]
    assert truth["pii_columns"] == ["contact_email", "contact_phone"]
    assert f["contact_email"].str.fullmatch(r"user\d+@example\.com").all()
    assert f["contact_phone"].str.fullmatch(r"\+1-202-555-\d{4}").all()
    twin, tt, _ = ts.generate(seed=4, pii_columns=False)
    assert tt["pii_columns"] == [] and "contact_email" not in twin["dataset"].columns
    pd.testing.assert_frame_equal(f.drop(columns=truth["pii_columns"]), twin["dataset"])


def test_pure_and_seeded() -> None:
    a, ta, na = ts.generate(seed=5, leak_column=True)
    b, tb, nb = ts.generate(seed=5, leak_column=True)
    pd.testing.assert_frame_equal(a["dataset"], b["dataset"])
    assert ta == tb and na == nb and na["generator"] == "tabular_signal" and na["version"] == 1
    c, _, _ = ts.generate(seed=6, leak_column=True)
    assert not a["dataset"].equals(c["dataset"])
    cols = list(a["dataset"].columns)
    assert cols[0] == "customer_id" and cols[-1] == "churned"


@pytest.mark.parametrize(
    "kw",
    [{"n": 1}, {"n": 2.5}, {"p": 0}, {"p": 51}, {"class_share": 0.0}, {"class_share": 1.0}],
)
def test_bad_parameters_name_themselves(kw: dict) -> None:
    with pytest.raises(ValueError, match=next(iter(kw))):
        ts.generate(seed=0, **kw)


def test_independent_leak_column_keeps_the_shape_without_the_dependence() -> None:
    q, n = 0.3, 4000
    base, _, _ = ts.generate(seed=7, n=n, class_share=q, leak_column=False)
    ind, truth, notes = ts.generate(seed=7, n=n, class_share=q, leak_column="independent")
    f = ind["dataset"]
    assert truth["leak_columns"] == [] and notes["params"]["leak_column"] == "independent"
    pd.testing.assert_frame_equal(f.drop(columns="churn_reason"), base["dataset"])
    assert list(f.columns).index("churn_reason") == list(f.columns).index("plan") + 1
    assert set(f["churn_reason"].dropna()) <= {"price", "service", "moved"}
    null_rate = float(f["churn_reason"].isna().mean())
    assert abs(null_rate - (1 - q)) < 4 * math.sqrt(q * (1 - q) / n)
    # independent of the class: the non-null rate agrees across the classes (3 standard errors of the difference)
    r1, r0 = f.loc[f["churned"] == 1, "churn_reason"].notna().mean(), f.loc[f["churned"] == 0, "churn_reason"].notna().mean()
    assert abs(r1 - r0) < 0.06


@pytest.mark.parametrize(
    ("kw", "sha"),
    [
        ({"leak_column": True}, "d55cb82f57135b52745417b3c49872e6263387b93c2a0149c70c96a799f3a697"),
        ({"pii_columns": True}, "23c95a27203e89e3b67e3c43f293fb5b111a5c086c2481e1e89e7c6d40bc0634"),
    ],
)
def test_existing_outputs_do_not_change_with_the_last_draw(kw: dict, sha: str) -> None:
    import hashlib

    d = ts.generate(seed=3, n=500, **kw)[0]["dataset"]
    assert hashlib.sha256(d.to_csv(index=False, lineterminator=chr(10)).encode()).hexdigest() == sha


def test_leak_column_rejects_other_values() -> None:
    with pytest.raises(ValueError, match="leak_column"):
        ts.generate(seed=1, leak_column="maybe")
