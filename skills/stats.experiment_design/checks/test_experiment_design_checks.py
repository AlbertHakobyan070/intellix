"""Tests for stat.stop_rule_respected: a fixed-horizon test must run its planned days; an always-valid rule may stop any time."""

from __future__ import annotations

import datetime as dt
import json
import sys
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from stop_rule import stop_rule_respected  # noqa: E402


def _rows(days) -> pd.DataFrame:
    return pd.DataFrame({"day": list(days)})


def _run(rows, **kw) -> dict:
    res = stop_rule_respected(rows, rule="fixed_horizon", time_column="day", planned_days=14, **kw)
    json.dumps(res, allow_nan=False)
    return res


def test_stopped_at_day_4_of_a_14_day_plan_fails() -> None:
    res = _run(_rows(list(range(1, 5)) * 50))
    assert res["status"] == "fail" and "stopped at day 4 of a 14-day plan" in res["message"]
    assert res["check_id"] == "stat.stop_rule_respected"


def test_the_full_horizon_passes_and_so_do_iso_dates() -> None:
    assert _run(_rows(list(range(1, 15)) * 3))["status"] == "pass"
    start = dt.date(2025, 3, 3)
    strings = [(start + dt.timedelta(days=i)).isoformat() for i in range(14)]
    assert _run(_rows(strings))["status"] == "pass"
    assert _run(_rows([s + "T12:30:00Z" for s in strings]))["status"] == "pass"
    assert _run(_rows([start + dt.timedelta(days=i) for i in range(14)]))["status"] == "pass"
    assert _run(pd.DataFrame({"day": pd.date_range("2025-03-03", periods=14)}))["status"] == "pass"
    assert _run(_rows(strings[:5]))["status"] == "fail"


def test_a_seven_day_overrun_warns() -> None:
    res = _run(_rows(range(1, 22)))
    assert res["status"] == "warn" and res["details"]["reason"] == "horizon_exceeded" and res["details"]["observed_days"] == 21


def test_null_times_warn_and_are_counted() -> None:
    res = _run(_rows([*range(1, 15), None, None]))
    assert res["status"] == "warn" and res["details"]["n_null_time"] == 2 and res["details"]["observed_days"] == 14


def test_integer_like_floats_are_day_indices_and_other_floats_are_unparseable() -> None:
    assert _run(_rows([float(d) for d in range(1, 15)]))["status"] == "pass"
    bad = _run(_rows([0.5, 1.5, 2.25]))
    assert bad["status"] == "error" and bad["details"]["error"] == "unparseable_time"
    assert _run(_rows(["monday", "tuesday"]))["details"]["error"] == "unparseable_time"
    assert _run(_rows(["2025-02-30", "2025-03-01"]))["details"]["error"] == "unparseable_time"


def test_sequential_msprt_is_an_error_never_a_pass_and_unknown_rule_and_missing_column_are_errors() -> None:
    for kw in ({"time_column": "day", "planned_days": 14}, {}):
        res = stop_rule_respected(_rows([1, 2]), rule="sequential_msprt", **kw)
        assert res["status"] == "error" and res["details"]["error"] == "rule_unknown"
    res = stop_rule_respected(_rows([1, 2]), rule="peek_often", time_column="day", planned_days=14)
    assert res["status"] == "error" and res["details"]["error"] == "rule_unknown"
    res = stop_rule_respected(_rows([1, 2]), rule="fixed_horizon", time_column="when", planned_days=14)
    assert res["status"] == "error" and res["details"]["error"] == "no_time_column"


@pytest.mark.parametrize("kw", [{"time_column": None, "planned_days": 14}, {"time_column": "day", "planned_days": None}])
def test_an_unstated_horizon_warns(kw: dict) -> None:
    res = stop_rule_respected(_rows([1, 2, 3]), rule="fixed_horizon", **kw)
    assert res["status"] == "warn" and res["details"]["reason"] == "horizon_unverified"
