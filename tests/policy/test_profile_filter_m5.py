"""M5-7p: the profile filter on the ML fields (docs/contracts/M5b.md section 7.1, Revision 6)."""
from __future__ import annotations

import hashlib
import json
from typing import Any

import pytest

from ds_agents.policy import data_policy as dp
from ds_agents.policy.data_policy import DataPolicyFilter
from ds_agents.services import profiler as pf

F = DataPolicyFilter()
NEW_KEYS = ("n_features", "target", "time_index", "groups", "categoricals", "text")


def h(s: str) -> str:
    return "col_" + hashlib.sha256(s.encode()).hexdigest()[:8]


def run(profile: dict[str, Any], policy: str) -> str:
    show = dp.show_limits(policy, max_n=1000)
    return F.filter_text(json.dumps(profile), data_policy=policy, source="profiler.profile", show=show)


def col(name: str, role: str = "categorical", pii: tuple[str, ...] = ()) -> dict[str, Any]:
    return {"name": name, "dtype": "string", "role": role, "n_non_null": 50, "n_null": 0, "n_unique": 20, "numeric": None,
            "pii": list(pii)}


def ml_profile(n_rows: int = 50, **over: Any) -> dict[str, Any]:
    p = {"schema_v": 1, "input": "data", "sha256": "0" * 64, "media_type": "text/csv", "n_rows": n_rows,
         "columns": [col("patient_id", "id", ("PERSON",)), col("visit_date", "time", ("DATE_TIME",)),
                     col("outcome", "bool", ("MEDICAL",)), col("plain")],
         "outcome_blind": True, "outcome": None, "arms": None, "profiler": "dsa_kernel.profile 1.1.0",
         "image_digest": "sha256:" + "1" * 64,
         "n_features": 1, "target": {"column": "outcome", "type": "binary", "class_min_share": 0.3},
         "time_index": {"present": True, "column": "visit_date"}, "groups": {"present": True, "column": "patient_id"},
         "categoricals": {"high_cardinality": False}, "text": {"count": 0}}
    p.update(over)
    return p


def test_redacted_aliases_flagged_group_time_and_target_names():
    got = json.loads(run(ml_profile(), "redacted"))
    assert got["groups"] == {"present": True, "column": h("patient_id")}
    assert got["time_index"]["column"] == h("visit_date") and got["target"]["column"] == h("outcome")
    assert [c["name"] for c in got["columns"]] == [h("patient_id"), h("visit_date"), h("outcome"), "plain"]


def test_unflagged_names_are_unchanged():
    p = ml_profile(columns=[col("a"), col("b"), col("c")], target={"column": "a", "type": "binary", "class_min_share": 0.3},
                   time_index={"present": True, "column": "b"}, groups={"present": True, "column": "c"})
    got = json.loads(run(p, "redacted"))
    assert (got["target"]["column"], got["time_index"]["column"], got["groups"]["column"]) == ("a", "b", "c")


def test_an_absent_presence_keeps_its_null_column():
    got = json.loads(run(ml_profile(groups={"present": False, "column": None}), "redacted"))
    assert got["groups"] == {"present": False, "column": None}


@pytest.mark.parametrize("policy", ["cloud_ok", "redacted"])
def test_a_profile_with_the_new_fields_is_a_profile(policy):
    out = run(ml_profile(), policy)
    assert "not_a_profile" not in out
    got = json.loads(out)
    dp.validate_profile(got)
    pf.DataProfile.model_validate(got)


def test_an_m4_profile_has_none_of_the_new_keys_after_the_filter():
    p = {k: v for k, v in ml_profile().items() if k not in NEW_KEYS}
    for policy in ("cloud_ok", "redacted"):
        assert not set(NEW_KEYS) & set(json.loads(run(p, policy)))


def test_redacted_nulls_the_class_share_below_small_cell_n_and_keeps_it_at_or_above():
    n = dp.FILTER_V1.small_cell_n
    assert json.loads(run(ml_profile(n_rows=n - 1), "redacted"))["target"]["class_min_share"] is None
    assert json.loads(run(ml_profile(n_rows=n), "redacted"))["target"]["class_min_share"] == 0.3


def test_cloud_ok_does_not_alias_and_keeps_the_share():
    got = json.loads(run(ml_profile(n_rows=3), "cloud_ok"))
    assert got["groups"]["column"] == "patient_id" and got["target"]["column"] == "outcome"
    assert got["target"]["class_min_share"] == 0.3


def test_an_unknown_key_inside_target_is_not_a_profile():
    p = ml_profile(target={"column": "outcome", "type": "binary", "class_min_share": 0.3, "rows": [1]})
    assert "not_a_profile" in run(p, "redacted")


def test_redacted_nulls_the_class_share_when_the_target_has_few_non_null_values_in_a_large_table():
    n = dp.FILTER_V1.small_cell_n
    cols = [col("patient_id", "id", ("PERSON",)), col("visit_date", "time", ("DATE_TIME",)),
            {**col("outcome", "bool", ("MEDICAL",)), "n_non_null": n - 1}, col("plain")]
    assert json.loads(run(ml_profile(n_rows=1000, columns=cols), "redacted"))["target"]["class_min_share"] is None
    assert json.loads(run(ml_profile(n_rows=1000), "redacted"))["target"]["class_min_share"] == 0.3
