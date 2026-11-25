"""The owner's target power, daily traffic and metric type reach the checks (DECISIONS L-155 follow-up, wave 24; M5b Revision 16
and its addendum A).

Hermetic, on the real `cookbooks/` and `skills/`:
- `stats.hypothesis_test`'s `target_power` and `stats.ab_test`'s `power` (analyze mode) are locked in the pre-registration as
  `target_power` (the analyst reads it there: an analysis step is shown no `plan.params`) and bound to `stat.power_reported`,
  which fails an MDE stated at another power;
- `stats.ab_test`'s `daily_units` is required to design, bound to `stat.power_recomputed`, which recomputes the duration as
  n_total over it rounded up to whole weeks; the design step is shown that check's bound args in its contract's
  `# Design params` section (the runtime adds it), and a failure's message names the registered values (it reaches only a
  `local_only` executor: a pack check's message is fixed text under `cloud_ok` and `redacted`);
- the design binds `metric_type`, which picks the check's formula; the compiler refuses a baseline the metric type does not
  use (`forbidden_if`, 2.3.1), and the check, the backstop, finds a binary design with `sd` set `spec_invalid`.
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
    """Review (wave 24): the check's failure carries the registered values, so a `local_only` executor that wrote the pack's old
    default 0.8 learns 0.9 and the traffic in one fix round (every design step also reads them in `# Design params`)."""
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


def test_the_design_binds_its_metric_type_and_a_contradicting_baseline_is_spec_invalid():
    """M5b Revision 16 addendum A (B2): the check reads the registered metric_type, never `sd is not None`."""
    recomputed = _pack("stats.power", "power").power_recomputed
    cont = _compile(AB, "T1", {"mode": "design", "mde": 0.5, "metric_type": "continuous", "sd": 2.0, "daily_units": 100}, {})
    assert isinstance(cont, Compiled), cont
    assert _step_check(cont, "design", "stat.power_recomputed").args["metric_type"] == "continuous"
    binary = _compile(AB, "T1", {"mode": "design", "mde": 0.02, "metric_type": "binary", "baseline_rate": 0.10,
                                 "daily_units": 1000}, {})
    assert isinstance(binary, Compiled), binary
    args = {**_step_check(binary, "design", "stat.power_recomputed").args, "sd": 0.3}   # the compiler refuses an unused sd
    assert args["metric_type"] == "binary"
    spec = {"metric_type": "binary", "baseline_rate": 0.10, "mde": 0.02, "alpha": 0.05, "power": 0.8, "sided": "two",
            "ratio": 1.0, "n_per_arm": 3839, "n_total": 7678, "duration_days": 14, "daily_units": 1000}
    res = recomputed(spec, **args)
    assert res["status"] == "error" and res["details"] == {"error": "spec_invalid", "reason": "metric_type"}, res


# --- review of wave 25b: blockers outside this lane, pinned until their owners land them ------------------------------------


def test_the_design_steps_pack_text_reads_the_registered_design_params():
    """The design step's prompt carries this pack's SKILL.md; its Design section must read `# Design params`, not choose."""
    text = (SKILLS / "stats.experiment_design" / "SKILL.md").read_text(encoding="utf-8")
    design = " ".join(text.split("## Design", 1)[1].split("## Analyze", 1)[0].split())
    assert "# Design params" in design and "metric_type" in design and "Fix the primary metric" not in design


def test_the_compiler_refuses_a_baseline_the_metric_type_does_not_use():
    both = _compile(AB, "T1", {"mode": "design", "mde": 0.02, "metric_type": "binary", "baseline_rate": 0.10, "sd": 0.3,
                               "daily_units": 1000}, {})
    assert not isinstance(both, Compiled) and "sd" in str(both), both
    assert [v.code for v in both.violations] == ["C003"] and "param 'sd' is set" in both.violations[0].message
    rate = _compile(AB, "T1", {"mode": "design", "mde": 0.5, "metric_type": "continuous", "sd": 2.0, "baseline_rate": 0.1,
                               "daily_units": 100}, {})
    assert [v.code for v in rate.violations] == ["C003"] and "param 'baseline_rate' is set" in rate.violations[0].message
    unset = _compile(AB, "T1", {"mode": "design", "mde": 0.02, "metric_type": "binary", "baseline_rate": 0.10, "sd": None,
                                "daily_units": 1000}, {})
    assert isinstance(unset, Compiled), unset                   # a null passes


def test_a_wrong_metric_type_is_reported_and_not_the_baseline_it_needs():
    """baseline_rate sorts before metric_type; the forbidden_if pass runs after every value is valid."""
    wrong = _compile(AB, "T1", {"mode": "design", "mde": 0.02, "metric_type": "Binary", "baseline_rate": 0.10,
                                "daily_units": 1000}, {})
    assert [v.code for v in wrong.violations] == ["C003"], wrong
    message = wrong.violations[0].message
    assert "param 'metric_type'" in message and "baseline_rate' is set" not in message, message
