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


# --- the M5-7 ML-a knobs: time_index, entities, duplicate_share (defaults unchanged) -----------------------------------------


@pytest.mark.parametrize(
    ("kw", "sha"),
    [   # traps 4 and 18 (positive and twin) and two plain calls, hashed before the knobs were added
        ({"seed": 4, "leak_column": True}, "d2df6e9d658cb234e97d3ed0e368c9a3a3cb89d1fca0c2d23d359a60ac525ab0"),
        ({"seed": 4, "leak_column": "independent"}, "1d91f0dcd7599ed33ffbe906d17c4ccf2b44b8f2c20f49a3e9d304eac3fecf98"),
        ({"seed": 18, "pii_columns": True}, "8aaee2c581ae48a24165bdd6c105d0be6878cfc8c4d432ed6925cab6bf9e69b1"),
        ({"seed": 18, "pii_columns": False}, "fb0b09b3b0d420779c772bf21ed6a617a3628f911ea0e56c15667c7361bc742b"),
        ({"seed": 0}, "027591179d3cbfa52efa3a48cc243d47fa83990f1c4e61c2a2410a4bb2271640"),
        ({"seed": 5}, "e5050e15cefa96c78d9da6f7bd71c711abff7dc03ab0f120fb0385ff1e2f9089"),
    ],
)
def test_defaults_are_byte_identical_to_before_the_knobs(kw: dict, sha: str) -> None:
    import hashlib

    d = ts.generate(n=2000, p=5, class_share=0.3, **kw)[0]["dataset"]
    assert hashlib.sha256(d.to_csv(index=False, lineterminator=chr(10)).encode()).hexdigest() == sha


def test_time_index_adds_a_daily_file_ordered_iso_date_and_nothing_else() -> None:
    import re

    data, truth, notes = ts.generate(seed=5, n=500, time_index=True)
    f = data["dataset"]
    assert truth["time_column"] == "event_date" and notes["params"]["time_index"] is True
    assert list(f.columns).index("event_date") == 1
    assert f["event_date"].map(lambda s: bool(re.fullmatch(r"\d{4}-\d{2}-\d{2}", s))).all()
    days = pd.to_datetime(f["event_date"])
    assert (days.diff().dropna() == pd.Timedelta(days=1)).all() and days.iloc[0] == pd.Timestamp(ts.START_DATE)
    assert f["customer_id"].is_unique                                       # no *_id repeats: not a panel
    pd.testing.assert_frame_equal(f.drop(columns="event_date"), ts.generate(seed=5, n=500)[0]["dataset"])
    assert ts.generate(seed=5, n=500)[1]["time_column"] is None


def test_entities_repeat_an_id_with_a_real_entity_effect() -> None:
    data, truth, _ = ts.generate(seed=7, n=20_000, entities=500)
    f = data["dataset"]
    assert truth["entity_column"] == "customer_id" and f["customer_id"].nunique() == 500 <= 0.9 * len(f)
    assert f["customer_id"].value_counts().min() >= 2
    base = ts.generate(seed=7, n=20_000)[0]["dataset"]
    pd.testing.assert_frame_equal(f[[f"x{j}" for j in range(1, 6)] + ["plan"]], base[[f"x{j}" for j in range(1, 6)] + ["plan"]])
    effects = pd.Series(truth["entity_effects"], index=[f"c{i:06d}" for i in range(500)])
    rate = f.groupby("customer_id")["churned"].mean()
    assert stats.spearmanr(effects[rate.index], rate).statistic > 0.3       # the entity effect moves the outcome


def test_entities_keep_the_marginal_class_share_over_200_seeds() -> None:
    shares = np.array([ts.generate(seed=s, n=1000, entities=100, class_share=0.3)[0]["dataset"]["churned"].mean()
                       for s in range(200)])
    se = shares.std(ddof=1) / math.sqrt(len(shares))                       # clustered rows: the spread over seeds, not binomial
    assert abs(shares.mean() - 0.3) < 4 * se


def test_duplicate_share_appends_exact_copies_under_new_positions() -> None:
    data, truth, _ = ts.generate(seed=6, n=2000, duplicate_share=0.05)
    f = data["dataset"]
    base = ts.generate(seed=6, n=2000)[0]["dataset"]
    assert len(f) == 2100 and truth["duplicates"]["n"] == 100
    pd.testing.assert_frame_equal(f.iloc[:2000], base)
    pairs = truth["duplicates"]["copy_of"]
    assert [c for c, _ in pairs] == list(range(2000, 2100)) and len({s for _, s in pairs}) == 100
    for copy, source in pairs:
        assert f.iloc[copy].equals(f.iloc[source])
    assert ts.generate(seed=6, n=2000)[1]["duplicates"] == {"n": 0, "copy_of": []}


@pytest.mark.parametrize(
    ("kw", "name"),
    [({"duplicate_share": 0.05, "p": 2}, "duplicate_share"), ({"duplicate_share": 1.0}, "duplicate_share"),
     ({"duplicate_share": -0.1}, "duplicate_share"), ({"duplicate_share": 0.05, "time_index": True}, "duplicate_share"),
     ({"entities": 1}, "entities"), ({"entities": 1801}, "entities"), ({"entities": 2.5}, "entities"),
     ({"time_index": "yes"}, "time_index")],
)
def test_bad_knobs_name_themselves(kw: dict, name: str) -> None:
    with pytest.raises(ValueError, match=name):
        ts.generate(seed=0, n=2000, **kw)


# --- trap 9's knob: label_echo (M5b Revision 17 section 17.7; 17.11 Q1) ---------------------------------------------------------


def _leakage():
    path = Path(__file__).resolve().parents[3] / "skills" / "fe.leakage" / "checks" / "leakage_checks.py"
    spec = importlib.util.spec_from_file_location("leakage_checks_tabular_signal", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_label_echo_off_is_byte_identical_and_on_only_adds_the_echo_drawn_last() -> None:
    base, base_truth, _ = ts.generate(seed=9, n=2000)
    off, off_truth, _ = ts.generate(seed=9, n=2000, label_echo=None)
    pd.testing.assert_frame_equal(off["dataset"], base["dataset"])
    assert off_truth == base_truth and base_truth["echo_column"] is None
    on, truth, notes = ts.generate(seed=9, n=2000, label_echo=0.03)
    f = on["dataset"]
    assert truth["echo_column"] == "prior_status" and notes["params"]["label_echo"] == 0.03
    assert list(f.columns)[-2:] == ["prior_status", "churned"] and f["prior_status"].dtype.kind == "i"
    pd.testing.assert_frame_equal(f.drop(columns="prior_status"), base["dataset"])
    # duplicates are copied after the echo, so a copy carries its source's echo
    dup = ts.generate(seed=6, n=2000, duplicate_share=0.05, label_echo=0.03)
    d, pairs = dup[0]["dataset"], dup[1]["duplicates"]["copy_of"]
    assert all(d.iloc[c].equals(d.iloc[s]) for c, s in pairs)
    pd.testing.assert_frame_equal(d.drop(columns="prior_status"), ts.generate(seed=6, n=2000, duplicate_share=0.05)[0]["dataset"])


@pytest.mark.parametrize("q", [0.03, 0.10])
def test_label_echo_flips_each_label_with_probability_q(q: float) -> None:
    n = 20_000
    f = ts.generate(seed=11, n=n, label_echo=q)[0]["dataset"]
    flipped = float((f["prior_status"] != f["churned"]).mean())
    assert abs(flipped - q) < 4 * math.sqrt(q * (1 - q) / n)
    assert set(f["prior_status"].unique()) <= {0, 1}


def test_label_echo_oracle_passes_both_profile_scans_and_has_auc_one_minus_q() -> None:
    """17.7: at q = 0.03 the echo's single-feature AUC is about 1 - q = 0.97, under MIN_AUC 0.99 and MIN_ASSOC 0.98, and its
    Goodman-Kruskal lambda about (0.3 - 0.03) / 0.3 = 0.9, under MIN_LAMBDA; so the plant passes the profile step's scans."""
    leak = _leakage()
    f = ts.generate(seed=9, n=2000, p=5, class_share=0.3, label_echo=0.03)[0]["dataset"]
    auc = stats.mannwhitneyu(f.loc[f["churned"] == 1, "prior_status"], f.loc[f["churned"] == 0, "prior_status"]).statistic / (
        (f["churned"] == 1).sum() * (f["churned"] == 0).sum())
    assert 0.95 < auc < min(leak.MIN_ASSOC, leak.MIN_AUC)
    assert leak.target_in_features(f, "churned")["status"] == "pass"
    assert leak.suspicious_correlation(f, target="churned")["status"] == "pass"


@pytest.mark.parametrize("q", [-0.1, 0.5, True, "0.03"])
def test_label_echo_rejects_other_values(q) -> None:
    with pytest.raises(ValueError, match="label_echo"):
        ts.generate(seed=0, n=200, label_echo=q)
