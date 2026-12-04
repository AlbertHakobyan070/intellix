"""Tests for stats.power: the minimum detectable effect at the achieved n, and the power_reported check."""

from __future__ import annotations

import math
import sys
from pathlib import Path

import pytest
from scipy import stats

sys.path.insert(0, str(Path(__file__).resolve().parent))

from power import mde_paired_t, mde_rate_ratio, mde_two_proportions, mde_two_sample_t, power_reported  # noqa: E402


def _power_two_sample(d: float, n1: int, n2: int, alpha: float) -> float:
    df = n1 + n2 - 2
    ncp = d * math.sqrt(n1 * n2 / (n1 + n2))
    crit = stats.t.ppf(1 - alpha / 2, df)
    return float(stats.nct.sf(crit, df, ncp) + stats.nct.cdf(-crit, df, ncp))


def test_two_sample_mde_has_the_target_power():
    r = mde_two_sample_t(40, 15, alpha=0.05, power=0.8)
    assert _power_two_sample(r["value"], 40, 15, 0.05) == pytest.approx(0.8, abs=1e-6)
    assert r["scale"] == "sd_units" and r["n"] == {"n1": 40, "n2": 15}


def test_two_sample_mde_against_the_textbook_value():
    # n = 64 per arm, alpha 0.05, power 0.8 detects d = 0.5 (Cohen 1988); the z approximation gives 0.4957, the t exact a bit more
    assert mde_two_sample_t(64, 64)["value"] == pytest.approx(0.5, abs=0.01)


def test_paired_mde():
    r = mde_paired_t(12)  # one-sample t on 12 differences, 11 df
    crit = stats.t.ppf(0.975, 11)
    ncp = r["value"] * math.sqrt(12)
    p = stats.nct.sf(crit, 11, ncp) + stats.nct.cdf(-crit, 11, ncp)
    assert p == pytest.approx(0.8, abs=1e-6)


def test_two_proportions_mde():
    r = mde_two_proportions(2000, 2000, p0=0.04)
    assert r["scale"] == "risk_difference" and 0.015 < r["value"] < 0.02  # about 1.7 pp for 2,000 per arm at 4 %


def test_rate_ratio_mde():
    r = mde_rate_ratio(400, 400)  # total counts per arm
    assert r["scale"] == "rate_ratio" and 1.2 < r["value"] < 1.35


def test_rank_tests_are_flagged_as_approximate():
    assert "approximation" in mde_two_sample_t(30, 30, rank_based=True)
    assert "approximation" not in mde_two_sample_t(30, 30)


def test_bad_inputs_raise():
    for bad in ({"n1": 1, "n2": 5}, {"n1": 5, "n2": 5, "alpha": 1.2}, {"n1": 5, "n2": 5, "power": 0.04}):
        with pytest.raises(ValueError):
            mde_two_sample_t(**bad)


def test_power_reported():
    ok = {"mde": {"value": 0.5, "scale": "sd_units", "alpha": 0.05, "power": 0.8, "n": {"n1": 5, "n2": 5}}}
    assert power_reported(ok, 0.05, 0.8)["status"] == "pass"
    assert power_reported({}, 0.05, 0.8)["status"] == "fail"
    assert power_reported({**ok, "observed_power": 0.6}, 0.05, 0.8)["status"] == "fail"  # the Hoenig & Heisey fallacy
    assert power_reported({"method_used": "none"}, 0.05, 0.8)["status"] == "pass"


def test_power_reported_expects_the_mde_at_the_registered_target_power():
    """Wave 24: the plan locks target_power and binds it; an MDE stated at any other power fails and names it."""
    ok = {"mde": {"value": 0.5, "scale": "sd_units", "alpha": 0.05, "power": 0.9, "n": {"n1": 5, "n2": 5}}}
    assert power_reported(ok, 0.05, 0.9)["status"] == "pass"
    res = power_reported(ok, 0.05, 0.8)
    assert res["status"] == "fail" and "power (the registered target power is 0.8)" in res["message"], res
    assert power_reported({"mde": {**ok["mde"], "power": "0.9"}}, 0.05, 0.9)["status"] == "fail"
    assert power_reported({"method_used": "none"}, 0.05, 0.9)["status"] == "pass"         # no test ran: no power owed


# --- stat.power_recomputed (M5-7): the design spec's n per arm, recomputed from its own inputs ------------------------------

from power import power_recomputed as _raw_power_recomputed  # noqa: E402

TRAFFIC = 10**7                       # units per day: every spec here fits in one week, so only the duration tests vary it


def registered(spec) -> dict:
    """The registered params (M5b Revision 13 C4) that agree with `spec`: the arithmetic tests below vary the spec alone."""
    s = spec if isinstance(spec, dict) else {}
    guards = s.get("guardrails")
    cont = s.get("metric_type") == "continuous"
    return {"guardrails": list(guards) if isinstance(guards, list) and all(isinstance(g, str) for g in guards) else [],
            "metric_type": s.get("metric_type"),
            "alpha": s.get("alpha"), "power": s.get("power"), "sided": s.get("sided"), "mde": s.get("mde"),
            "baseline_rate": None if cont else s.get("baseline_rate"), "sd": s.get("sd") if cont else None,
            "planned_ratios": None, "daily_units": s.get("daily_units", TRAFFIC)}


def power_recomputed(spec, **kw):
    """The raw check, with n_total filled in (n_per_arm x (1 + ratio)) when a dict spec has the inputs and no n_total, and the
    registered params taken from the spec unless `kw` names them."""
    ok = isinstance(spec, dict) and all(isinstance(spec.get(k), (int, float)) for k in ("n_per_arm", "ratio"))
    if ok and "n_total" not in spec:
        spec = {**spec, "n_total": spec["n_per_arm"] * (1 + spec["ratio"])}
    return _raw_power_recomputed(spec, **{**registered(spec), **kw})

SPEC = {"metric_type": "binary", "baseline_rate": 0.10, "mde": 0.02, "alpha": 0.05, "power": 0.8, "sided": "two", "ratio": 1.0,
        "n_per_arm": 3839, "duration_days": 7, "daily_units": TRAFFIC}


def test_power_recomputed_matches_the_closed_form_and_rejects_a_3_percent_error():
    res = power_recomputed(SPEC)
    assert res["status"] == "pass" and res["check_id"] == "stat.power_recomputed" and res["details"]["n_control"] == 3839
    bad = power_recomputed({**SPEC, "n_per_arm": math.floor(3839 * 1.03)})
    assert bad["status"] == "fail" and bad["details"]["n_per_arm"] == 3954
    assert power_recomputed({**SPEC, "n_per_arm": 3839 * 1.015})["status"] == "pass"


def test_power_recomputed_one_sided_ratio_and_continuous():
    one = power_recomputed({**SPEC, "sided": "one_greater", "n_per_arm": 3024})
    assert one["status"] == "pass" and one["details"]["n_control"] == 3024            # z_{0.95} = 1.6449
    cont = {"metric_type": "continuous", "sd": 2.0, "mde": 0.5, "alpha": 0.05, "power": 0.8, "sided": "two", "ratio": 1.0,
            "duration_days": 7, "daily_units": TRAFFIC}
    n = math.ceil((stats.norm.ppf(0.975) + stats.norm.ppf(0.8)) ** 2 * 2 * 4.0 / 0.25)
    assert power_recomputed({**cont, "n_per_arm": n})["status"] == "pass" and n == 252
    assert power_recomputed({**cont, "n_per_arm": 200})["status"] == "fail"
    half = power_recomputed({**SPEC, "ratio": 0.5, "n_per_arm": 5000})  # Revision 13 addendum A3: a v2 design is 1:1
    assert half["status"] == "fail" and half["details"]["fields"] == ["ratio"]


def test_power_recomputed_invalid_specs_are_errors():
    for bad in (None, {"daily_units": TRAFFIC}, {**SPEC, "baseline_rate": 0.99}, {**SPEC, "mde": 0}, {**SPEC, "sided": "three"},
                {**SPEC, "n_per_arm": 0}, {**SPEC, "baseline_rate": None},
                {**SPEC, "alpha": 1.2}, {**SPEC, "metric_type": "ordinal"}, {k: v for k, v in SPEC.items() if k != "mde"}):
        res = power_recomputed(bad)
        assert res["status"] == "error" and res["details"]["error"] == "spec_invalid", bad


def test_power_recomputed_one_less_uses_p2_below_the_baseline():
    one_less = {**SPEC, "sided": "one_less", "n_per_arm": 2529}       # (z.95 + z.8)^2 (.09 + .0736) / .0004
    res = power_recomputed(one_less)
    assert res["status"] == "pass" and res["details"]["n_control"] == 2529
    twin = power_recomputed({**one_less, "n_per_arm": 3024})            # the +mde size is wrong for a decrease
    assert twin["status"] == "fail" and twin["details"]["n_control"] == 2529
    assert power_recomputed({**one_less, "baseline_rate": 0.01})["details"]["error"] == "spec_invalid"      # p2 = -0.01


def test_power_recomputed_checks_n_total():
    ok = {**SPEC, "n_total": 7678}
    assert _raw_power_recomputed(ok, **registered(ok))["status"] == "pass"
    for total in (3839, None):                                          # forgot the treatment arm / missing
        res = _raw_power_recomputed({**ok, "n_total": total}, **registered(ok))
        assert res["status"] == "fail" and res["details"]["n_total_expected"] == 7678


def test_power_recomputed_sizes_the_primary_at_its_holm_threshold():
    spec = {**SPEC, "guardrails": ["g1", "g2", "g3"]}                  # Holm's first step tests the primary at alpha / 4
    res = power_recomputed(spec)
    assert res["status"] == "fail" and res["details"]["n_control"] == 5453 and res["details"]["family_size"] == 4
    assert power_recomputed({**spec, "n_per_arm": 5453})["status"] == "pass"
    assert power_recomputed({**SPEC, "guardrails": []})["details"]["n_control"] == 3839
    for bad in ("g1", [1], [None], {"g1": 1}):
        assert power_recomputed({**SPEC, "guardrails": bad})["details"]["error"] == "spec_invalid", bad


def test_power_reported_expects_the_mde_at_the_primarys_holm_threshold():
    family = [{"metric": m, "p": 0.5, "p_adjusted": 0.5} for m in ("converted", "g1", "g2", "g3")]
    mde = {"value": 0.02, "scale": "risk_difference", "power": 0.8, "n": {"n1": 3839, "n2": 3839}}
    at = lambda a, **kw: power_reported({"method_used": "two_proportion_z", "mde": {**mde, "alpha": a}, **kw}, 0.05, 0.8)  # noqa: E731
    assert at(0.0125, family=family)["status"] == "pass"
    assert at(0.05, family=family)["status"] == "fail"
    assert at(0.05)["status"] == "pass" and at(0.05, family=family[:1])["status"] == "pass"


# --- M5b Revision 13 C4: the registered design comes from the params, the spec is compared with it ---------------------------

ARGS = registered(SPEC)                                                 # the golden's params: alpha .05, power .8, two, no sd


def test_c4_each_disagreement_with_the_registered_params_fails_and_names_its_field():
    for field, spec, kw in (
        ("alpha", {**SPEC, "alpha": 0.10}, {}),
        ("power", {**SPEC, "power": 0.7}, {}),
        ("sided", {**SPEC, "sided": "one_greater"}, {}),
        ("mde", {**SPEC, "mde": 0.03}, {}),
        ("baseline_rate", {**SPEC, "baseline_rate": 0.2}, {}),
        ("metric_type", SPEC, {"metric_type": "continuous", "sd": 2.0, "baseline_rate": None}),
        ("sd", {**SPEC, "metric_type": "continuous", "sd": 2.5}, {"metric_type": "continuous", "sd": 2.0, "baseline_rate": None}),
        ("guardrails", {**SPEC, "guardrails": ["g1"]}, {}),
        ("daily_units", {**SPEC, "daily_units": 999}, {}),
        ("daily_units", {k: v for k, v in SPEC.items() if k != "daily_units"}, {}),     # the spec records its traffic
    ):
        res = _raw_power_recomputed({**spec, "n_total": 7678}, **{**ARGS, **kw})
        assert res["status"] == "fail" and res["message"].startswith("spec_disagrees_with_params"), field
        assert field in res["details"]["fields"], (field, res["details"])
    assert _raw_power_recomputed({**SPEC, "n_total": 7678, "alpha": 0.05 + 1e-13}, **ARGS)["status"] == "pass"


def test_c4_a_spec_without_the_registered_guardrails_fails():
    res = _raw_power_recomputed({**SPEC, "n_total": 7678}, **{**ARGS, "guardrails": ["g1", "g2", "g3"]})
    assert res["status"] == "fail" and res["details"]["fields"] == ["guardrails"]


def test_c4_the_frozen_3839_and_5453_cases_pass_with_matching_args():
    assert _raw_power_recomputed({**SPEC, "n_total": 7678}, **ARGS)["status"] == "pass"
    four = {**SPEC, "guardrails": ["g3", "g1", "g2"], "n_per_arm": 5453, "n_total": 10906}
    res = _raw_power_recomputed(four, **{**ARGS, "guardrails": ["g1", "g2", "g3"]})
    assert res["status"] == "pass" and res["details"]["n_control"] == 5453 and res["details"]["family_size"] == 4


def test_c4_a_duplicate_registered_guardrail_is_family_invalid():
    for bad in (["g1", "g1"], "g1", [1], None):
        res = _raw_power_recomputed({**SPEC, "n_total": 7678}, **{**ARGS, "guardrails": bad})
        assert res["status"] == "error" and res["details"]["error"] == res["message"] == "family_invalid", bad


def test_rv13_sd_0_compiles_but_is_refused_at_the_check():
    # review round 2: ParamSpec has no exclusive minimum, so sd 0 is refused here, by name
    cont = {**SPEC, "metric_type": "continuous", "sd": 0.0, "mde": 0.5, "n_total": 7678}
    res = _raw_power_recomputed(cont, **{**ARGS, "metric_type": "continuous", "mde": 0.5, "sd": 0.0, "baseline_rate": None})
    assert res["status"] == "error" and res["details"] == {"error": "spec_invalid", "reason": "sd"}, res
    assert "Residual (named)" not in " ".join(_raw_power_recomputed.__doc__.split())    # addendum A3 binds the ratio


# --- M5b Revision 13 addendum A3: planned_ratios is bound, and a v2 design is an equal allocation ---------------------------


def test_a3_a_spec_ratio_other_than_1_fails_and_names_ratio():
    two = {**SPEC, "ratio": 2.0, "n_total": 3839 * 3}                   # a 2:1 design the owner never registered
    for planned in (None, [1, 1], (0.5, 0.5)):
        res = _raw_power_recomputed(two, **{**ARGS, "planned_ratios": planned})
        assert res["status"] == "fail" and res["details"]["fields"] == ["ratio"], (planned, res)
    assert _raw_power_recomputed({**SPEC, "n_total": 7678, "ratio": 1 + 1e-13}, **ARGS)["status"] == "pass"


def test_a3_an_equal_planned_allocation_passes_unchanged():
    for planned in (None, [1, 1], (1.0, 1.0), [0.5, 0.5]):
        res = _raw_power_recomputed({**SPEC, "n_total": 7678}, **{**ARGS, "planned_ratios": planned})
        assert res["status"] == "pass" and res["details"]["n_control"] == 3839, (planned, res)


def test_a3_an_unequal_planned_allocation_needs_arm_names():
    for planned in ([1, 2], (2, 1), [0.3, 0.7]):
        res = _raw_power_recomputed({**SPEC, "n_total": 7678}, **{**ARGS, "planned_ratios": planned})
        assert res["status"] == "error" and res["details"] == {"error": "ratios_need_arm_names"}, (planned, res)


def test_a3_planned_ratios_that_are_not_two_positive_finite_numbers_are_spec_invalid():
    for planned in ([1, 1, 1], [1], [], [0, 0], [-1, -1], [math.inf, math.inf], [math.nan, math.nan], [True, True],
                    ["1", "1"], "11", {"a": 1, "b": 1}, 1):
        res = _raw_power_recomputed({**SPEC, "n_total": 7678}, **{**ARGS, "planned_ratios": planned})
        assert res["status"] == "error" and res["details"] == {"error": "spec_invalid", "reason": "planned_ratios"}, planned


def test_n_control_keeps_the_unequal_allocation_arithmetic_for_m5b_13_item_9():
    """Unreachable through the check in v2 (A3: ratio 1), so pinned here: the methodologist's independent reference values."""
    from power import _n_control

    binary = {"two": {0.5: 5911, 1.0: 3839, 2.0: 2803, 3.0: 2457}, "one_greater": {2.0: 2208}, "one_less": {2.0: 1960}}
    for sided, by_ratio in binary.items():
        for ratio, want in by_ratio.items():
            assert _n_control("binary", 0.10, None, 0.02, 0.05, 0.8, sided, ratio, 1) == want, (sided, ratio)
    for ratio, want in {0.5: 377, 1.0: 252, 2.0: 189}.items():
        assert _n_control("continuous", None, 2.0, 0.5, 0.05, 0.8, "two", ratio, 1) == want, ratio


# --- wave 24: the duration is n_total over the registered daily_units, rounded up to whole weeks -----------------------------


def test_the_duration_is_recomputed_from_daily_units_in_whole_weeks():
    spec = {**SPEC, "n_total": 7678}
    at = lambda s, traffic: _raw_power_recomputed({**s, "daily_units": traffic}, **{**ARGS, "daily_units": traffic})  # noqa: E731
    for traffic, days in ((1000, 14), (7678, 7), (1097, 7), (1096, 14), (100, 77), (1, 7679)):
        res = at({**spec, "duration_days": days}, traffic)
        assert res["status"] == "pass" and res["details"]["duration_days_expected"] == days, (traffic, res)
    for wrong in (8, 7.5, 21, None, True, "14"):
        res = at({**spec, "duration_days": wrong}, 1000)
        assert res["status"] == "fail" and res["message"].startswith("duration_days"), (wrong, res)
        assert res["details"]["duration_days_expected"] == 14
    assert at({**spec, "duration_days": 14.0}, 1000)["status"] == "pass"
    # review: the duration is the required total's, so an n_total under-reported within the 2 % tolerance buys no week
    for total in (7600, 7525):
        res = at({**spec, "n_total": total, "duration_days": 7}, 1096)
        assert res["status"] == "fail" and res["details"]["duration_days_expected"] == 14, (total, res)
        assert "n_total 7678" in res["message"], res


def test_daily_units_that_is_not_a_positive_finite_number_is_spec_invalid():
    for bad in (None, 0, -5, math.inf, math.nan, True, "1000", [1000]):
        res = _raw_power_recomputed({**SPEC, "n_total": 7678}, **{**ARGS, "daily_units": bad})
        assert res["status"] == "error" and res["details"] == {"error": "spec_invalid", "reason": "daily_units"}, bad


def test_a_disagreement_names_the_registered_value_so_one_fix_round_converges():
    """Review (wave 24): the failure carries the owner's values (a local_only executor reads them; M5b Revision 16 shows every
    design step its bound args in `# Design params`)."""
    res = _raw_power_recomputed({**SPEC, "n_total": 7678}, **{**ARGS, "power": 0.9})
    assert res["status"] == "fail" and res["message"].startswith("spec_disagrees_with_params: power"), res
    assert "registered 0.9" in res["message"], res
    assert res["details"] == {"fields": ["power"], "registered": {"power": 0.9}}, res
    two = _raw_power_recomputed({**SPEC, "n_total": 7678, "daily_units": 1000}, **{**ARGS, "power": 0.9, "daily_units": 1234})
    assert two["details"]["registered"] == {"power": 0.9, "daily_units": 1234}, two
    assert "registered 1234" in two["message"] and "registered 0.9" in two["message"], two
    guards = _raw_power_recomputed({**SPEC, "n_total": 7678}, **{**ARGS, "guardrails": ["g2", "g1"]})
    assert guards["details"]["registered"] == {"guardrails": ["g1", "g2"]}, guards
    kind = _raw_power_recomputed({**SPEC, "n_total": 7678}, **{**ARGS, "metric_type": "continuous", "sd": 2.0,
                                                                  "baseline_rate": None})
    assert kind["details"]["registered"] == {"metric_type": "continuous"}, kind


# --- M5b Revision 16 addendum A (wave 25b): metric_type is bound, and a guardrail's column alias maps back ------------------


def test_b2_the_registered_metric_type_decides_the_formula_and_contradicting_params_are_spec_invalid():
    spec = {**SPEC, "n_total": 7678}
    cont = {**spec, "metric_type": "continuous", "sd": 2.0, "mde": 0.5, "n_per_arm": 252, "n_total": 504}
    reg_cont = {**ARGS, "metric_type": "continuous", "sd": 2.0, "mde": 0.5, "baseline_rate": None}
    assert _raw_power_recomputed(cont, **reg_cont)["status"] == "pass"
    for kw in ({"sd": 0.3},                                             # a binary design with sd set
               {"metric_type": "continuous", "sd": 2.0},                # a continuous one with baseline_rate set
               {"metric_type": None}, {"metric_type": "ordinal"}):
        res = _raw_power_recomputed(spec, **{**ARGS, **kw})
        assert res["status"] == "error" and res["details"] == {"error": "spec_invalid", "reason": "metric_type"}, (kw, res)
    with pytest.raises(TypeError):                                      # a binder that leaves metric_type out fails loudly
        _raw_power_recomputed(spec, **{k: v for k, v in ARGS.items() if k != "metric_type"})


def test_b1_a_spec_guardrail_written_as_its_column_alias_maps_back_to_the_registered_name():
    from power import column_alias

    guards = ["refund_rate", "latency_ms"]
    spec = {**SPEC, "n_per_arm": 5453, "n_total": 10906, "guardrails": [column_alias(g) for g in guards]}
    reg = {**ARGS, "guardrails": ["refund_rate", "latency_ms", "g3"]}
    four = {**spec, "guardrails": [*spec["guardrails"], "g3"]}
    res = _raw_power_recomputed(four, **reg)
    assert res["status"] == "pass" and res["details"]["family_size"] == 4, res
    mixed = {**four, "guardrails": ["refund_rate", column_alias("latency_ms"), "g3"]}
    assert _raw_power_recomputed(mixed, **reg)["status"] == "pass"
    for unknown in ([*four["guardrails"][:2], "col_deadbeef"], [*four["guardrails"][:2], column_alias("g4")]):
        res = _raw_power_recomputed({**four, "guardrails": unknown}, **reg)
        assert res["status"] == "fail" and res["message"].startswith("spec_disagrees_with_params"), res
        assert res["details"]["fields"] == ["guardrails"], res
