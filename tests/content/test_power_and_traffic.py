"""The owner's target power and daily traffic reach the checks (DECISIONS L-155 follow-up, wave 24).

Hermetic, on the real `cookbooks/` and `skills/`:
- `stats.hypothesis_test`'s `target_power` and `stats.ab_test`'s `power` (analyze mode) are locked in the pre-registration as
  `target_power` (the analyst reads it there: params are never shown) and bound to `stat.power_reported`, which fails an MDE
  stated at another power;
- `stats.ab_test`'s `daily_units` is required to design, bound to `stat.power_recomputed`, which recomputes the duration as
  n_total over it rounded up to whole weeks.
"""
from __future__ import annotations

import json

import yaml

from ds_agents.plan.compiler import Compiled
from tests.content.test_wave1 import AB, AB_GOLDENS, AB_PARAMS, SKILLS, _compile, _pack, _step_check

HYP = "stats.hypothesis_test"
HYP_PARAMS = {"paired": False, "layout": "long", "outcome_type": "continuous", "arm_column": "arm", "outcome_column": "y"}
MDE = {"value": 0.5, "scale": "sd_units", "alpha": 0.05, "power": 0.9, "n": {"n1": 50, "n2": 50}}


def _check(compiled: Compiled, cookbook: str, step: str, check: str):
    s = next(s for s in compiled.plan.steps if s.id == f"{cookbook}.{step}")
    return next(c for c in s.checks if c.id == check)


def test_hypothesis_test_target_power_is_locked_and_checked():
    data = {"data": b"arm,y\nA,1\nB,2\n"}
    compiled = _compile(HYP, "T1", {**HYP_PARAMS, "target_power": 0.9}, data)
    assert isinstance(compiled, Compiled), compiled
    assert compiled.plan.preregistration.locked["target_power"] == 0.9
    args = _check(compiled, HYP, "analyze", "stat.power_reported").args
    assert args["power"] == 0.9 and args["alpha"] == 0.05
    reported = _pack("stats.power", "power").power_reported
    assert reported({"method_used": "welch_t", "mde": MDE}, **args)["status"] == "pass"
    off = reported({"method_used": "welch_t", "mde": {**MDE, "power": 0.8}}, **args)      # the pack's old default
    assert off["status"] == "fail" and "power" in off["message"]


def test_ab_analysis_power_is_locked_and_checked():
    data = {"events": (AB_GOLDENS / "data" / "ab_known_lift.csv").read_bytes()}
    compiled = _compile(AB, "T1", {**AB_PARAMS, "power": 0.9}, data)
    assert isinstance(compiled, Compiled), compiled
    assert compiled.plan.preregistration.locked["target_power"] == 0.9
    args = _step_check(compiled, "analyze", "stat.power_reported").args
    assert args["power"] == 0.9
    reported = _pack("stats.power", "power").power_reported
    mde = {**MDE, "scale": "risk_difference"}
    assert reported({"method_used": "two_proportion_z", "mde": mde}, **args)["status"] == "pass"
    assert reported({"method_used": "two_proportion_z", "mde": {**mde, "power": 0.8}}, **args)["status"] == "fail"


def test_ab_design_needs_daily_units_and_the_check_recomputes_the_duration():
    g = yaml.safe_load((AB_GOLDENS / "ab_design_known_n.yaml").read_text(encoding="utf-8"))
    assert g["params"]["daily_units"] == 1000
    no_traffic = {k: v for k, v in g["params"].items() if k != "daily_units"}
    assert not isinstance(_compile(AB, "T1", no_traffic, {}), Compiled)
    compiled = _compile(AB, "T1", g["params"], {})
    assert isinstance(compiled, Compiled), compiled
    args = _step_check(compiled, "design", "stat.power_recomputed").args
    assert args["daily_units"] == 1000
    spec = {"metric_type": "binary", "baseline_rate": 0.10, "mde": 0.02, "alpha": 0.05, "power": 0.8, "sided": "two",
            "ratio": 1.0, "n_per_arm": 3839, "n_total": 7678, "duration_days": 14, "daily_units": 1000}   # 7.7 days: 2 weeks
    recomputed = _pack("stats.power", "power").power_recomputed
    ok = recomputed(spec, **args)
    assert ok["status"] == "pass" and ok["details"]["duration_days_expected"] == 14, ok
    for days in (8, 7, 21, None):
        res = recomputed({**spec, "duration_days": days}, **args)
        assert res["status"] == "fail" and res["details"]["duration_days_expected"] == 14, (days, res)
        assert "duration_days" in res["message"]


def test_a_design_at_the_owners_power_names_it_when_the_spec_uses_another():
    """Review (wave 24): a design step sees no params and no pre-registration, so the check's failure carries the registered
    values; an executor that wrote the pack's old default 0.8 learns 0.9 and the traffic in one fix round."""
    g = yaml.safe_load((AB_GOLDENS / "ab_design_known_n.yaml").read_text(encoding="utf-8"))
    compiled = _compile(AB, "T1", {**g["params"], "power": 0.9, "daily_units": 1234}, {})
    assert isinstance(compiled, Compiled), compiled
    args = _step_check(compiled, "design", "stat.power_recomputed").args
    assert args["power"] == 0.9 and args["daily_units"] == 1234
    spec = {"metric_type": "binary", "baseline_rate": 0.10, "mde": 0.02, "alpha": 0.05, "power": 0.8, "sided": "two",
            "ratio": 1.0, "n_per_arm": 3839, "n_total": 7678, "duration_days": 14, "daily_units": 1000}
    res = _pack("stats.power", "power").power_recomputed(spec, **args)
    assert res["status"] == "fail" and "power (registered 0.9)" in res["message"], res
    assert "daily_units (registered 1234)" in res["message"], res
    assert res["details"]["registered"] == {"power": 0.9, "daily_units": 1234}, res


def test_the_design_spec_records_its_traffic_and_the_owner_is_told_it_is_not_daily_visits():
    path = SKILLS / "stats.experiment_design" / "templates" / "ab_design.v1.schema.json"
    schema = json.loads(path.read_text(encoding="utf-8"))
    assert "daily_units" in schema["required"] and schema["properties"]["daily_units"]["type"] == "integer"
    text = " ".join((AB_GOLDENS.parent / "ab_test.md").read_text(encoding="utf-8").split())
    assert "A user who comes back counts once, so this is not your daily visits or daily active users." in text
