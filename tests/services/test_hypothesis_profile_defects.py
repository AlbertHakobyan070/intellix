"""stats.hypothesis_test review defects 10 and 11 in the profiler's design half (images/ds-py/dsa_kernel/design.py):
the dead small-n skew gate, and arms that are a contiguous split of a time index."""

from __future__ import annotations

from pathlib import Path

import pytest

from ds_agents.artifacts.publisher import decisive_nulls
from ds_agents.plan.tables import evaluate_table, load_table

pytest.importorskip("numpy")  # dsa_kernel.design needs the `checks` extra; CI installs only `dev`
pytest.importorskip("scipy")
pd = pytest.importorskip("pandas")
import dsa_kernel.design as design  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
WIDE = {"value_columns": ["A", "B"], "paired": True, "declared_outcome_type": "continuous"}


def _profile(a, b, **extra):
    return design.outcome_and_arms(pd.DataFrame({"A": a, "B": b}), {**WIDE, **extra})


def test_defect10_skew_is_unknown_below_five_values_and_the_banner_names_it():
    outcome, arms = _profile([10, 20, 30, 40], [11, 21, 31, 140])  # differences 1, 1, 1, 100: G1 = 2.0, the n = 4 maximum
    assert outcome["skew_severe"] is None and arms["n_min"] == 4
    table = load_table(ROOT / "skills/stats.test_selection/tables/test_selector.csv", root=ROOT, pack="stats.test_selection")
    inputs = {
        "profile": {"outcome": {"type": "continuous"}, "n_min": 4, "skew_severe": None},
        "design": {"groups": 2, "paired": True},
    }
    assert evaluate_table(table, inputs)["rule_id"] == "cont2_paired"
    assert decisive_nulls(table, inputs) == ("profile.skew_severe",)  # method_inputs_missing:<choice>:profile.skew_severe


def test_defect10_five_pairs_still_see_the_skew():
    outcome, _ = _profile([1, 2, 3, 4, 5], [2, 3, 4, 5, 15])  # differences 1, 1, 1, 1, 10: G1 = 2.236
    assert outcome["skew_severe"] is True


def test_defect10_an_unpaired_two_by_two_pooled_sample_is_unknown_too():
    frame = pd.DataFrame({"arm": ["a", "a", "b", "b"], "y": [1.0, 2.0, 3.0, 400.0]})
    args = {"arm_column": "arm", "outcome_column": "y", "declared_outcome_type": "continuous"}
    outcome, _ = design.outcome_and_arms(frame, args)
    assert outcome["skew_severe"] is None
