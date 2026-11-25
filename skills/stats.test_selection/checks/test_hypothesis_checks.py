"""Tests for the stats.hypothesis_test structural checks: each review defect has a failing case and a passing counterpart."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "stats.power" / "checks"))

from hypothesis_checks import assumptions_logged, effect_ci_present, method_matches_choice  # noqa: E402
from power import power_reported  # noqa: E402

A = 0.05
GOOD = {
    "method_used": "welch_t",
    "ci_method": "welch_t_interval",
    "effect_size": "mean_difference",
    "mean_difference": 0.4,
    "estimate": 0.4,
    "ci": [-0.1, 0.9],
    "ci_level": 0.95,
    "p": 0.11,
    "companion_effect": {"name": "hedges_g_star_s", "estimate": 0.3, "ci": [-0.1, 0.7]},
}
CHOICE = {
    "rule_id": "cont2",
    "tie": False,
    "selected": {"test": "welch_t", "fallback": "mann_whitney_u", "effect_size": "mean_difference"},
}
NOFB = {**CHOICE, "selected": {**CHOICE["selected"], "fallback": "none"}}
TIE = {"rule_id": "bin_tie", "tie": True, "chosen": None, "selected": {"test": "tie"}}


def ci(result, choice=CHOICE, alpha=A):
    return effect_ci_present(result, choice, alpha)["status"]


def test_effect_ci_basics():
    assert ci(GOOD) == "pass"
    assert ci({**GOOD, "ci": [1, 0]}) == "fail"
    assert ci({**GOOD, "ci_level": 95}) == "fail"
    assert ci({"method_used": "none"}) == "pass"
    assert ci({"method_used": "none", "p": 0.0}) == "fail"


def test_defect5_bound_to_the_plan():
    assert ci({**GOOD, "ci_level": 0.5}) == "fail"  # a 50 % interval is not "the CI"
    assert ci({**GOOD, "ci_level": 0.9}, alpha=0.1) == "pass"
    assert ci({**GOOD, "effect_size": "cohens_d"}) == "fail"  # Cohen's d where the mean difference was pre-specified
    assert ci({**GOOD, "estimate": 5.0, "mean_difference": 5.0}) == "fail"  # outside its own interval
    assert (
        ci(
            {**GOOD, "estimate": 5.0, "mean_difference": 5.0, "ci_method": "bootstrap_percentile"},
            {**CHOICE, "selected": {**CHOICE["selected"], "ci_method": "bootstrap_percentile"}},
        )
        == "pass"
    )
    assert ci({**GOOD, "p": 0.0}) == "fail"  # a permutation p is never 0 (Phipson & Smyth 2010)
    assert ci({**GOOD, "p": 1.0}) == "pass"
    trap = {"method_used": "welch_t", "effect_size": "cohens_d", "estimate": 5.0, "ci": [-0.1, 0.9], "ci_level": 0.5, "p": 0.0}
    assert ci(trap) == "fail"
    discrete = {**CHOICE, "selected": {**CHOICE["selected"], "ci_method": "exact_order_statistic_ci"}}
    short = {
        **GOOD,
        "ci_method": "exact_order_statistic_ci",
        "n": {"a": 5},
        "ci_level": 0.9375,
        "limitations": ["coverage 0.9375: no order-statistic interval reaches 0.95"],
    }
    assert ci(short, discrete) == "pass"
    assert (
        ci({**GOOD, "ci_method": "exact_order_statistic_ci", "n": {"a": 5}, "ci_level": 0.9375}, discrete) == "fail"
    )  # below the target with no limitation that says so


def test_defect4_not_estimable_is_allowed_only_when_declared_and_named():
    sep = {
        "method_used": "brunner_munzel_studentized_permutation",
        "effect_size": "cliffs_delta",
        "estimate": 1.0,
        "ci_level": 0.95,
        "ci_method": "brunner_munzel_ci_for_delta",
        "p": 0.0079,
    }
    choice = {"selected": {"test": sep["method_used"], "effect_size": "cliffs_delta", "ci_method": "brunner_munzel_ci_for_delta"}}
    assert ci(sep, choice) == "fail"
    declared = {
        **sep,
        "ci_not_estimable": "separation",
        "limitations": ["the interval is not estimable under complete separation"],
    }
    assert ci(declared, choice) == "pass"
    assert ci({**declared, "limitations": []}, choice) == "fail"
    assert ci({**declared, "ci_not_estimable": "tiny"}, choice) == "fail"
    zero = {
        "method_used": "poisson_exact_test",
        "effect_size": "rate_ratio",
        "estimate": None,
        "ci_level": 0.95,
        "p": 0.125,
        "ci_not_estimable": "zero_arm_total",
        "arm_totals": {"a": 0, "b": 4},
        "limitations": ["zero_arm_total: the rate ratio is infinite"],
    }
    zc = {"selected": {"test": "quasi_poisson_glm", "fallback": "poisson_exact_test", "effect_size": "rate_ratio"}}
    assert ci(zero, zc) == "pass"
    assert ci({**zero, "ci_not_estimable": "separation"}, zc) == "fail"  # a null estimate needs zero_arm_total


def test_defect2_no_test_needs_a_reason():
    assert method_matches_choice({"method_used": "none"}, CHOICE)["status"] == "fail"  # skipping the test on any data
    const_ok = {"method_used": "none", "not_run_reason": "constant_sample", "constant_value": 3.0}
    assert method_matches_choice(const_ok, NOFB)["status"] == "pass"
    friedman = {"tie": False, "selected": {"test": "friedman", "fallback": "none"}}
    nf_ok = {"method_used": "none", "not_run_reason": "non_finite_no_fallback", "primary_statistic": None}
    assert method_matches_choice(nf_ok, friedman)["status"] == "pass"
    assert method_matches_choice({"method_used": "none", "not_run_reason": "tie"}, CHOICE)["status"] == "fail"  # not a tie
    assert method_matches_choice({"method_used": "none", "not_run_reason": "whim"}, CHOICE)["status"] == "fail"
    assert method_matches_choice({"method_used": "none", "not_run_reason": "tie"}, TIE)["status"] == "pass"
    const = {"method_used": "none", "not_run_reason": "constant_sample", "constant_value": 1}
    assert method_matches_choice(const, TIE)["status"] == "fail"


def test_defect3_fallback_needs_its_reason():
    mw = {"method_used": "mann_whitney_u", "estimate": 0.3, "ci": [0.01, 0.6], "ci_level": 0.95, "p": 0.03}
    assert method_matches_choice(mw, CHOICE)["status"] == "fail"  # fallback shopping
    assert (
        method_matches_choice({**mw, "fallback_reason": "non_finite_statistic", "primary_statistic": 1.8}, CHOICE)["status"]
        == "fail"
    )
    assert method_matches_choice({**mw, "fallback_reason": "non_finite_statistic"}, CHOICE)["status"] == "fail"
    for stat in (None, float("inf"), float("nan")):
        ok = {**mw, "fallback_reason": "non_finite_statistic", "primary_statistic": stat}
        assert method_matches_choice(ok, CHOICE)["status"] == "pass"
    zero = {**mw, "fallback_reason": "zero_arm_total"}
    assert method_matches_choice({**zero, "n": {"a": 5, "b": 5}}, CHOICE)["status"] == "fail"
    assert method_matches_choice({**zero, "arm_totals": {"a": 0, "b": 4}}, CHOICE)["status"] == "pass"
    assert method_matches_choice({**mw, "fallback_reason": "because"}, CHOICE)["status"] == "fail"
    assert method_matches_choice(GOOD, NOFB)["status"] == "pass"
    assert method_matches_choice({**GOOD, "method_used": "student_t"}, CHOICE)["status"] == "fail"


def test_defect8_an_owner_resolved_tie_runs_the_chosen_test():
    chosen = {**TIE, "chosen": "binomial_test", "decided_by": "owner"}
    assert method_matches_choice({"method_used": "binomial_test", "null_value": 0.5}, chosen, 0.5)["status"] == "pass"
    assert method_matches_choice({"method_used": "welch_t"}, chosen)["status"] == "fail"
    assert method_matches_choice({"method_used": "none", "not_run_reason": "tie"}, chosen)["status"] == "fail"
    assert method_matches_choice(GOOD, TIE)["status"] == "fail"
    owner_run = {
        "method_used": "binomial_test",
        "effect_size": "risk",
        "estimate": 0.5,
        "ci": [0.2, 0.8],
        "ci_level": 0.95,
        "p": 0.3,
    }
    assert ci(owner_run, chosen) == "pass"  # the tie row pre-sets no effect size


OK = "## Result\nHedges' g = 0.4 (95 % CI -0.1 to 0.9)\n\n## Diagnostics\n\n## Assumptions and limitations\n"


def test_defect6_assumptions_logged():
    ok = OK + "Unit of analysis: one row is one device; rows are assumed independent.\n- small sample"
    assert assumptions_logged(ok, GOOD, None)["status"] == "pass"
    unit = ok.replace("one row is one device; rows are assumed independent.", "")
    assert assumptions_logged(unit, GOOD, None)["status"] == "fail"  # an empty unit line
    no_indep = ok.replace("; rows are assumed independent", "")
    assert assumptions_logged(no_indep, GOOD, None)["status"] == "fail"
    assert assumptions_logged(no_indep, GOOD, "device_id")["status"] == "pass"
    assert assumptions_logged(ok.replace("- small sample", ""), GOOD, None)["status"] == "fail"  # no limitation
    bare = ok.replace("Hedges' g = 0.4 (95 % CI -0.1 to 0.9)", "p = 0.03")
    assert assumptions_logged(bare, GOOD, None)["status"] == "fail"
    assert (
        assumptions_logged("## Result\np = 0.03\n## Diagnostics\n## Assumptions and limitations\nUnit of analysis:", GOOD, None)[
            "status"
        ]
        == "fail"
    )
    none = {"method_used": "none", "not_run_reason": "tie"}
    assert assumptions_logged(ok.replace("-0.1 to 0.9)", "-0.1 to 0.9) p = 0.04"), none, None)["status"] == "fail"
    assert assumptions_logged(ok.replace("(95 % CI -0.1 to 0.9)", "No test was run: a tie."), none, None)["status"] == "pass"


def test_defect7_power_reported():
    mde = {"value": 0.8, "scale": "sd_units", "alpha": 0.05, "power": 0.8, "n": {"n1": 20, "n2": 20}}
    assert power_reported({**GOOD, "mde": mde}, A, 0.8)["status"] == "pass"
    assert power_reported({**GOOD, "mde": {**mde, "alpha": 0.2}}, A, 0.8)["status"] == "fail"  # an MDE at another alpha
    assert power_reported(GOOD, A, 0.8)["status"] == "fail"
    mc = {
        "method_used": "mcnemar_mid_p",
        "mde": {**mde, "value": None, "scale": "none", "n": {"pairs": 12}, "approximation": "not computed for mcnemar_mid_p"},
    }
    assert power_reported(mc, A, 0.8)["status"] == "pass"
    assert power_reported({**mc, "method_used": "welch_t"}, A, 0.8)["status"] == "fail"  # null only for its own method
    assert power_reported({**mc, "mde": {**mc["mde"], "approximation": "skipped"}}, A, 0.8)["status"] == "fail"


def test_defect1_no_fallback_for_a_non_finite_t_on_constant_differences():
    import csv

    table = Path(__file__).parents[1] / "tables" / "test_selector.csv"
    rows = {r["rule_id"]: r for r in csv.DictReader(table.open(encoding="utf-8"))}
    assert rows["cont2_paired"]["out.fallback"] == rows["cont2"]["out.fallback"] == "none"
    choice = {"rule_id": "cont2_paired", "tie": False, "selected": {"test": "paired_t", "fallback": "none"}}
    const = {"method_used": "none", "not_run_reason": "constant_sample", "constant_value": 1.0}
    assert method_matches_choice(const, choice)["status"] == "pass"
    shopped = {"method_used": "wilcoxon_signed_rank", "fallback_reason": "non_finite_statistic", "primary_statistic": None}
    assert method_matches_choice(shopped, choice)["status"] == "fail"


def test_defect2_a_fallback_owes_its_own_effect_size():
    sel = {"test": "welch_anova", "fallback": "kruskal_wallis", "effect_size": "omega_squared"}
    choice = {"rule_id": "contk", "tie": False, "selected": {**sel, "fallback_effect_size": "epsilon_squared"}}
    kw = {
        "method_used": "kruskal_wallis",
        "fallback_reason": "non_finite_statistic",
        "effect_size": "epsilon_squared",
        "estimate": 0.3,
        "ci": [0.1, 0.5],
        "ci_level": 0.95,
        "p": 0.02,
    }
    assert ci(kw, choice) == "pass"
    assert ci({**kw, "effect_size": "omega_squared"}, choice) == "fail"  # the fallback's estimand is not the primary's
    primary = {**kw, "method_used": "welch_anova", "effect_size": "epsilon_squared"}
    assert ci(primary, choice) == "fail"  # the primary keeps its own


def test_defect3_p_forms_and_estimate_first():
    ok = OK + "Unit of analysis: one row is one device; rows are assumed independent.\n- small sample"
    ran = {"method_used": "welch_t"}
    none = {"method_used": "none", "not_run_reason": "tie"}
    for line in ("p > 0.05, so no difference", "P = 0.03", "p-value = 0.03", "p ≤ 0.05"):
        bad = ok.replace("Hedges' g = 0.4 (95 % CI -0.1 to 0.9)", line)
        assert assumptions_logged(bad, ran, None)["status"] == "fail", line
        assert assumptions_logged(bad, none, None)["status"] == "fail", line
    no_est = ok.replace("Hedges' g = 0.4 (95 % CI -0.1 to 0.9)", "Test: Welch t, p = 0.03")
    assert assumptions_logged(no_est, ran, None)["status"] == "fail"
    assert assumptions_logged(ok, ran, None)["status"] == "pass"
    quiet = ok.replace("Hedges' g = 0.4 (95 % CI -0.1 to 0.9)", "No test was run: a tie.")
    assert assumptions_logged(quiet, none, None)["status"] == "pass"


def test_defect6_contk_small_skew_states_equal_spreads():
    base = OK + "Unit of analysis: one row is one device; rows are assumed independent.\n- small sample"
    choice = {"rule_id": "contk_small_skew", "tie": False, "selected": {"test": "kruskal_wallis"}}
    ran = {"method_used": "kruskal_wallis"}
    assert assumptions_logged(base, ran, None, choice)["status"] == "fail"
    said = base + "\n- Kruskal-Wallis answers a location question only when the groups have equal spreads"
    assert assumptions_logged(said, ran, None, choice)["status"] == "pass"
    assert assumptions_logged(base, ran, None, {**choice, "rule_id": "contk"})["status"] == "pass"


# --- Revision 16 -------------------------------------------------------------------------------------------------------------

PAIRED = {
    "rule_id": "cont2_paired",
    "tie": False,
    "selected": {
        "test": "paired_t",
        "fallback": "none",
        "effect_size": "mean_difference",
        "ci_method": "t_interval_on_mean_difference",
    },
}
PAIRED_A = [100.01, 102.99, 97.26, 91.09, 95.45, 90.08, 100.6, 113.4, 95.08, 93.8, 104.9, 103.57]
PAIRED_B = [105.12, 107.06, 102.23, 96.79, 99.11, 94.63, 103.7, 117.11, 98.24, 98.56, 108.63, 108.84]


def test_r16a_the_estimate_is_the_mean_difference_the_interval_is_on():
    """12 pairs: mean difference 4.316, t interval [3.769, 4.863], g_av 0.616. The honest result passes; a standardized estimate
    under the raw-unit interval, or a mislabelled one, fails (Lakens 2013 for g_av; the interval is the test's inversion)."""
    import numpy as np
    from scipy import stats

    d = np.array(PAIRED_B) - np.array(PAIRED_A)
    lo, hi = stats.t.interval(0.95, len(d) - 1, loc=d.mean(), scale=stats.sem(d))
    assert (round(d.mean(), 2), round(lo, 2), round(hi, 2)) == (4.32, 3.77, 4.86)
    honest = {
        "companion_effect": {"name": "hedges_g_av", "estimate": 0.616},
        "method_used": "paired_t",
        "ci_method": "t_interval_on_mean_difference",
        "effect_size": "mean_difference",
        "mean_difference": float(d.mean()),
        "estimate": float(d.mean()),
        "ci": [float(lo), float(hi)],
        "ci_level": 0.95,
        "p": 2.4e-9,
    }
    assert ci(honest, PAIRED) == "pass"
    assert ci({**honest, "estimate": 0.616}, PAIRED) == "fail"  # g_av under a raw-unit interval: outside it
    inside = {**honest, "ci": [0.1, 3.2], "estimate": 0.616}  # inside the interval by coincidence, still not the difference
    assert effect_ci_present(inside, PAIRED, A)["details"]["problems"] == ["estimate_is_not_mean_difference"]
    assert ci({k: v for k, v in honest.items() if k != "mean_difference"}, PAIRED) == "fail"  # the mean difference is owed
    assert ci({**honest, "effect_size": "hedges_g_av"}, PAIRED) == "fail"  # the choice's effect is the mean difference
    assert ci({**honest, "companion_effect": {"name": "hedges_g_av", "estimate": 0.7}}, PAIRED) == "pass"


def test_r16b_no_test_needs_evidence():
    ord2 = {
        "rule_id": "ord2",
        "tie": False,
        "selected": {"test": "brunner_munzel", "fallback": "brunner_munzel_studentized_permutation"},
    }
    base = {"method_used": "none"}
    const = {**base, "not_run_reason": "constant_sample"}
    assert method_matches_choice({**const, "constant_value": 2.0}, ord2)["status"] == "fail"  # not a rank test's reason
    assert method_matches_choice(const, CHOICE)["status"] == "fail"  # no constant shown
    assert method_matches_choice({**const, "constant_value": None}, CHOICE)["status"] == "fail"
    assert method_matches_choice({**const, "constant_value": 2.0}, CHOICE)["status"] == "pass"
    for test in ("paired_t", "one_sample_t", "welch_t", "rm_anova_greenhouse_geisser"):
        c = {"tie": False, "selected": {"test": test, "fallback": "none"}}
        assert method_matches_choice({**const, "constant_value": 0}, c)["status"] == "pass"
    tie = {**TIE, "chosen": "binomial_test"}  # a resolved tie is judged by the test the owner chose
    assert method_matches_choice({**const, "constant_value": 1}, tie)["status"] == "fail"
    nf = {**base, "not_run_reason": "non_finite_no_fallback"}
    assert method_matches_choice(nf, ord2)["status"] == "fail"
    assert method_matches_choice({**nf, "primary_statistic": 1.5}, ord2)["status"] == "fail"
    assert method_matches_choice({**nf, "primary_statistic": float("inf")}, ord2)["status"] == "fail"  # the fallback owes its own
    assert method_matches_choice({**nf, "primary_statistic": None, "fallback_statistic": 2.0}, ord2)["status"] == "fail"
    both = {**nf, "primary_statistic": None, "fallback_statistic": float("nan")}
    contk = {"tie": False, "selected": {"test": "welch_anova", "fallback": "kruskal_wallis"}}
    friedman = {"tie": False, "selected": {"test": "friedman", "fallback": "none"}}
    assert method_matches_choice(both, contk)["status"] == "pass"  # a fallback that is itself non-finite
    assert method_matches_choice({**nf, "primary_statistic": None}, friedman)["status"] == "pass"  # no fallback to try
    assert method_matches_choice({**nf, "primary_statistic": 3.0}, friedman)["status"] == "fail"


def test_r16c_a_resolved_one_arm_tie_runs_against_the_owners_null():
    chosen = {**TIE, "chosen": "binomial_test"}
    run = {"method_used": "binomial_test", "null_value": 0.5}
    assert method_matches_choice(run, chosen, 0.5)["status"] == "pass"
    assert method_matches_choice({**run, "null_value": 0.0}, chosen, 0.5)["status"] == "fail"  # an invented null
    assert method_matches_choice({"method_used": "binomial_test"}, chosen, 0.5)["status"] == "fail"  # none recorded
    assert method_matches_choice(run, chosen, None)["status"] == "fail"  # the owner stated no null: the gate refuses
    assert method_matches_choice({**run, "null_value": None}, chosen, None)["status"] == "fail"
    for test in ("one_sample_t", "wilcoxon_signed_rank", "sign_test", "poisson_exact_test"):
        tie = {**TIE, "chosen": test}
        assert method_matches_choice({"method_used": test, "null_value": 1.0}, tie, 1.0)["status"] == "pass"
        assert method_matches_choice({"method_used": test}, tie, None)["status"] == "fail"
    assert method_matches_choice(GOOD, CHOICE, None)["status"] == "pass"  # a non-tie run is unaffected
    assert method_matches_choice(GOOD, CHOICE, 3.0)["status"] == "pass"
    other = {**TIE, "chosen": "wilson_interval_only"}  # a test with no null value
    assert method_matches_choice({"method_used": "wilson_interval_only"}, other, None)["status"] == "pass"


def test_r16f_p_forms_a_no_test_report_may_not_carry():
    ok = OK + "Unit of analysis: one row is one device; rows are assumed independent.\n- small sample"
    none = {"method_used": "none", "not_run_reason": "tie"}
    quiet = ok.replace("Hedges' g = 0.4 (95 % CI -0.1 to 0.9)", "No test was run: a tie.")
    assert assumptions_logged(quiet, none, None)["status"] == "pass"
    for form in ("the p value of 0.03 would suggest", "p\u22480.03", "p ~ 0.03", "the p-value was 0.03", "p value: 0.2"):
        got = assumptions_logged(quiet + f"\n- {form}", none, None)
        assert got["status"] == "fail" and "no p-value when no test ran" in got["details"]["missing"], form
    for fine in ("a step of the plan", "the group of 12 units", "up to 5 rows", "an input was copied"):
        assert assumptions_logged(quiet + f"\n- {fine}", none, None)["status"] == "pass", fine


# --- Revision 16, round 2 -------------------------------------------------------------------------------------------------------


def problems(result, choice=CHOICE, alpha=A, null_value=None):
    return effect_ci_present(result, choice, alpha, null_value)["details"].get("problems", [])


def test_r16_ci_not_estimable_is_bound_to_its_evidence_and_row():
    """A dropped interval is allowed only for complete separation of a Cliff's delta or a zero arm total (cookbook step 4)."""
    dropped = {**GOOD, "ci": None, "ci_not_estimable": "separation", "limitations": ["the interval is not estimable: separation"]}
    assert "separation_needs_cliffs_delta_of_1" in problems(dropped)  # Welch cannot lose its interval
    zero = {**GOOD, "ci": None, "ci_not_estimable": "zero_arm_total", "limitations": ["zero arm total: no interval"]}
    assert "zero_arm_total_needs_a_zero_total" in problems(zero)
    assert "zero_arm_total_needs_a_zero_total" in problems({**zero, "arm_totals": {"a": 0, "b": 3}})  # welch is not a rate ratio
    bm = {
        "method_used": "brunner_munzel_studentized_permutation",
        "effect_size": "cliffs_delta",
        "estimate": 0.5,
        "ci": None,
        "ci_level": 0.95,
        "p": 0.04,
        "ci_not_estimable": "separation",
        "limitations": ["separation"],
    }
    bmc = {"selected": {"test": bm["method_used"], "effect_size": "cliffs_delta"}}
    assert "separation_needs_cliffs_delta_of_1" in problems(bm, bmc)  # delta 0.5 is not separation
    assert problems({**bm, "estimate": -1.0}, bmc) == []


def test_r16_a_non_finite_statistic_is_a_constant_sample_or_a_finite_fallback():
    nf = {"method_used": "none", "not_run_reason": "non_finite_no_fallback", "primary_statistic": None}
    for rule, test in (("cont2", "welch_t"), ("cont2_paired", "paired_t")):
        c = {"rule_id": rule, "tie": False, "selected": {"test": test, "fallback": "none"}}
        got = method_matches_choice(nf, c)
        assert got["status"] == "fail" and "constant_sample" in got["message"], rule
    perm = {"tie": False, "selected": {"test": "brunner_munzel", "fallback": "brunner_munzel_studentized_permutation"}}
    assert method_matches_choice({**nf, "fallback_statistic": None}, perm)["status"] == "fail"  # nan_to_num: always finite
    small = {"tie": False, "selected": {"test": "mann_whitney_u", "fallback": "brunner_munzel_studentized_permutation"}}
    assert method_matches_choice({**nf, "fallback_statistic": None}, small)["status"] == "fail"


def test_r16_the_companion_effect_is_the_non_pooled_standardized_effect():
    g = {"name": "hedges_g_star_s", "estimate": 0.3, "ci": [-0.1, 0.7]}
    assert problems({k: v for k, v in GOOD.items() if k != "companion_effect"}) == ["companion_effect"]
    assert problems({**GOOD, "companion_effect": {**g, "name": "hedges_g"}}) == ["companion_effect"]  # pooled g
    assert problems({**GOOD, "companion_effect": {**g, "ci": None}}) == ["companion_ci"]
    assert problems({**GOOD, "companion_effect": {**g, "ci": [0.4, 0.7]}}) == ["companion_ci"]  # estimate outside it
    assert problems({**GOOD, "companion_effect": {**g, "estimate": None}}) == ["companion_effect"]
    pg = {
        **{k: v for k, v in GOOD.items() if k != "companion_effect"},
        "method_used": "paired_t",
        "ci_method": "t_interval_on_mean_difference",
    }
    assert problems({**pg, "companion_effect": {"name": "hedges_g_av", "estimate": 0.6}}, PAIRED) == []  # interval optional
    assert problems({**pg, "companion_effect": {"name": "hedges_g_star_s", "estimate": 0.6}}, PAIRED) == ["companion_effect"]
    student = {**CHOICE, "tie": False, "selected": {**CHOICE["selected"], "test": "student_t"}}
    assert problems({**pg, "method_used": "student_t"}, student) == []  # an override owes no companion
    import json

    path = Path(__file__).parents[1] / "templates" / "hypothesis_result.v1.schema.json"
    schema = json.loads(path.read_text(encoding="utf-8"))
    names = schema["properties"]["companion_effect"]["properties"]["name"]["enum"]
    assert names == ["hedges_g_star_s", "hedges_g_av", "hedges_g"]


WELCH_CI = {**CHOICE, "selected": {**CHOICE["selected"], "ci_method": "welch_t_interval"}}


def test_r16_an_inverting_interval_agrees_with_its_p():
    assert problems(GOOD, WELCH_CI) == []  # p 0.11, interval includes 0
    assert problems({**GOOD, "p": 0.2, "ci": [0.1, 0.9]}, WELCH_CI) == ["ci_disagrees_with_p"]
    assert problems({**GOOD, "p": 0.01}, WELCH_CI) == ["ci_disagrees_with_p"]
    assert problems({**GOOD, "p": 0.05}, WELCH_CI) == []  # on the boundary the rounding decides nothing
    assert problems({**GOOD, "p": 0.2, "ci": [0.1, 0.9]}, CHOICE) == []  # a non-inverting interval may disagree
    one = {**TIE, "chosen": "one_sample_t", "selected": {"test": "tie", "ci_method": "t_interval_on_mean_difference"}}
    run = {"method_used": "one_sample_t", "effect_size": "mean", "estimate": 5.4, "ci": [5.1, 5.7], "ci_level": 0.95, "p": 0.001}
    # a resolved tie's null is the plan's: against null 5.0 an interval that excludes it goes with a small p
    assert problems(run, one, A, 5.0) == []
    assert problems({**run, "p": 0.4}, one, A, 5.0) == ["ci_disagrees_with_p"]
    assert problems({**run, "ci": [4.8, 5.7], "p": 0.001}, one, A, 5.0) == ["ci_disagrees_with_p"]


def test_r16_an_estimate_only_tie_option_runs_no_test():
    tie = {**TIE, "chosen": "wilson_interval_only"}
    run = {
        "method_used": "wilson_interval_only",
        "n": {"a": 8},
        "effect_size": "risk",
        "estimate": 0.5,
        "ci": [0.25, 0.75],
        "ci_level": 0.95,
    }
    assert problems(run, tie) == []
    assert problems({**run, "p": 0.3}, tie) == ["p_without_a_test"]
    ordc = {**TIE, "rule_id": "ord_tie", "chosen": "median_order_statistic_ci_only"}
    short = ["coverage 0.9375: no order-statistic interval reaches 0.95"]
    assert (
        problems(
            {**run, "method_used": "median_order_statistic_ci_only", "n": {"a": 5}, "ci_level": 0.9375, "limitations": short},
            ordc,
        )
        == []
    )
    assert problems({**run, "method_used": "garwood_interval_only"}, {**TIE, "chosen": "garwood_interval_only"}) == []
    assert problems({**run, "method_used": "binomial_test"}, {**TIE, "chosen": "binomial_test"}) == ["p"]  # a test owes its p
    assert problems(run, CHOICE) != []  # not a tie: a p is owed
    ok = OK + "Unit of analysis: one row is one device; rows are assumed independent.\n- small sample"
    assert assumptions_logged(ok.replace("-0.1 to 0.9)", "-0.1 to 0.9) p = 0.3"), run, None)["status"] == "fail"
    assert assumptions_logged(ok, run, None)["status"] == "pass"


def test_r16_p_statement_forms_and_estimate_first():
    ok = OK + "Unit of analysis: one row is one device; rows are assumed independent.\n- small sample"
    none = {"method_used": "none", "not_run_reason": "tie"}
    quiet = ok.replace("Hedges' g = 0.4 (95 % CI -0.1 to 0.9)", "No test was run: a tie.")
    for form in ("p .03", "p value .03", "p-values are 0.03", "p 0.03", "p value 0.03"):
        got = assumptions_logged(quiet + f"\n- {form}", none, None)
        assert got["status"] == "fail", form
    for fine in ("sharp 0.3", "step 5", "keep 0.3 as is"):
        assert assumptions_logged(quiet + f"\n- {fine}", none, None)["status"] == "pass", fine
    ran = {"method_used": "welch_t"}
    first = "Hedges' g = 0.4 (95 % CI -0.1 to 0.9)"
    for bad in ("p = 0.03, CI -0.1 to 0.9", "CI not reported", "Welch t, p 0.03; CI -0.1 to 0.9", "**p = 0.03**"):
        assert assumptions_logged(ok.replace(first, bad), ran, None)["status"] == "fail", bad
    good = "Mean difference 0.4 (95 % CI -0.1 to 0.9; Welch, p = 0.11)"
    assert assumptions_logged(ok.replace(first, good), ran, None)["status"] == "pass"


def test_r16_pooled_skew_rules_carry_a_limitation_line():
    base = OK + "Unit of analysis: one row is one device; rows are assumed independent.\n- small sample"
    choice = {"rule_id": "cont2_small_skew", "tie": False, "selected": {"test": "brunner_munzel"}}
    ran = {"method_used": "brunner_munzel", "n": {"a": 27, "b": 3}}
    assert assumptions_logged(base, ran, None, choice)["status"] == "fail"
    said = base + "\n- the skew rule reads the within-arm skew, which unequal spreads can move (ADR-0013 limitation)"
    assert assumptions_logged(said, ran, None, choice)["status"] == "pass"
    assert assumptions_logged(base, {**ran, "n": {"a": 15, "b": 15}}, None, choice)["status"] == "pass"  # equal arms
    assert assumptions_logged(base, ran, None, {**choice, "rule_id": "cont2_tiny_skew"})["status"] == "fail"
    assert assumptions_logged(base, ran, None, {**choice, "rule_id": "cont2"})["status"] == "pass"


# --- Revision 16, round 3 -------------------------------------------------------------------------------------------------------


def test_r16_3_mee_interval_inverts_the_pooled_z_test():
    """Mee 1984 (Miettinen-Nurminen without N/(N-1)): at a difference of 0 the restricted MLE is the pooled proportion, so the
    interval excludes 0 exactly when the pooled z p < alpha. Newcombe's hybrid interval does not (12/19 vs 6/19)."""
    from two_sample import score_interval_mee, two_proportions

    got = two_proportions(12, 19, 6, 19)["details"]
    assert got["ci_method_score"] == "score_interval_uncorrected"
    lo, hi = got["ci_risk_difference_score"]
    assert got["p_value"] > 0.05 and lo < 0 < hi  # p 0.0513: the score interval includes 0
    assert got["ci_risk_difference"][0] > 0  # Newcombe's excludes 0: the disagreement the row avoids
    n_disagree = 0
    for n1, n2 in ((10, 10), (12, 19), (15, 25), (30, 11)):
        for x1 in range(n1 + 1):
            for x2 in range(n2 + 1):
                if (x1 + x2) in (0, n1 + n2):
                    continue
                d = two_proportions(x1, n1, x2, n2)["details"]
                lo, hi = score_interval_mee(x1, n1, x2, n2)
                if (not lo <= 0 <= hi) != (d["p_value"] < 0.05) and abs(d["p_value"] - 0.05) > 1e-6:
                    n_disagree += 1
    assert n_disagree == 0


def test_r16_3_result_ci_method_is_the_choices():
    c = {**CHOICE, "selected": {**CHOICE["selected"], "ci_method": "welch_t_interval"}}
    assert problems(GOOD, c) == []
    assert problems({**GOOD, "ci_method": "welch_t_interval"}, c) == []
    assert problems({**GOOD, "ci_method": "newcombe_hybrid_score"}, c) == ["ci_method_not_the_choices"]


def test_r16_3_sign_test_tie_prints_its_achieved_coverage():
    tie = {**TIE, "rule_id": "ord_tie", "chosen": "sign_test", "selected": {"test": "tie", "ci_method": "none"}}
    run = {"method_used": "sign_test", "effect_size": "median", "estimate": 5.0, "ci": [4.0, 6.0], "ci_level": 0.9786, "p": 0.03, "n": {"a": 10}}  # noqa: E501
    assert problems(run, tie) == []
    bt = {**TIE, "chosen": "binomial_test", "selected": {"test": "tie", "ci_method": "none"}}
    assert problems({**run, "method_used": "binomial_test"}, bt) == ["ci_level_not_1_minus_alpha"]


def test_r16_3_contk_small_skew_and_equal_arms():
    base = OK + "Unit of analysis: one row is one device; rows are assumed independent.\n- small sample"
    choice = {"rule_id": "contk_small_skew", "tie": False, "selected": {"test": "kruskal_wallis"}}
    spreads = base + "\n- equal spreads are assumed"
    ran = {"method_used": "kruskal_wallis", "n": {"a": 10, "b": 10, "c": 10}}  # equal arms still move the within-arm skew
    got = assumptions_logged(spreads, ran, None, choice)
    assert got["status"] == "fail" and any("within-arm skew" in m for m in got["details"]["missing"])
    assert assumptions_logged(spreads + "\n- the within-arm skew can move with the spread", ran, None, choice)["status"] == "pass"


def test_r16_3_estimate_first_needs_a_stated_interval():
    ok = OK + "Unit of analysis: one row is one device; rows are assumed independent.\n- small sample"
    first = "Hedges' g = 0.4 (95 % CI -0.1 to 0.9)"
    ran = {"method_used": "welch_t"}
    for bad in ("Hedges' g = 0.4 (95 % CI)", "mean difference 0.4, CI to follow", "g = 0.4; the CI is wide"):
        assert assumptions_logged(ok.replace(first, bad), ran, None)["status"] == "fail", bad
    goods = (
        "g = 0.4 (95 % confidence interval -0.1 to 0.9)",
        "g = 0.4 (95 % CI [-0.1, 0.9])",
        "CI -0.1 to 0.9",
        "g not estimable",
    )
    for good in goods:
        assert assumptions_logged(ok.replace(first, good), ran, None)["status"] == "pass", good


def test_r16_3_p_statement_lookalikes_verbs_and_verdicts():
    ok = OK + "Unit of analysis: one row is one device; rows are assumed independent.\n- small sample"
    none = {"method_used": "none", "not_run_reason": "tie"}
    quiet = ok.replace("Hedges' g = 0.4 (95 % CI -0.1 to 0.9)", "No test was run: a tie.")
    for form in ("the \U0001d45d = 0.03", "p \ufe66 0.03", "p equals 0.03", "p below 0.05", "the result is significant"):
        got = assumptions_logged(quiet + f"\n- {form}", none, None)
        assert got["status"] == "fail", form
    for fine in ("sharp 0.3", "step 5"):
        assert assumptions_logged(quiet + f"\n- {fine}", none, None)["status"] == "pass", fine


def test_r16_3_a_resolved_one_sample_t_tie_inverts_against_the_owners_null():
    one = {**TIE, "chosen": "one_sample_t", "selected": {"test": "tie", "ci_method": "none"}}
    run = {"method_used": "one_sample_t", "effect_size": "mean", "estimate": 5.4, "ci": [5.1, 5.7], "ci_level": 0.95, "p": 0.001}
    assert problems(run, one, A, 5.0) == []
    assert problems({**run, "p": 0.4}, one, A, 5.0) == ["ci_disagrees_with_p"]
    wil = {**one, "chosen": "wilcoxon_signed_rank"}
    assert problems({**run, "method_used": "wilcoxon_signed_rank", "p": 0.4}, wil, A, 5.0) == []  # no inversion claimed


# --- Revision 16, final round: the review's regressions ---
ORD2P = {
    "rule_id": "ord2_paired",
    "tie": False,
    "selected": {
        "test": "sign_test",
        "effect_size": "matched_pairs_dominance",
        "ci_method": "newcombe_paired_score",
        "fallback": "none",
    },
}
ORD2P_RUN = {
    "method_used": "sign_test",
    "effect_size": "matched_pairs_dominance",
    "estimate": 0.2,
    "ci": [0.0, 0.4],
    "ci_level": 0.95,
    "ci_method": "newcombe_paired_score",
    "p": 0.04,
}


def test_r16f_a_sign_test_of_a_non_tie_row_keeps_the_alpha_level():
    """ord2_paired's sign test reports Newcombe's score interval (continuous), so only a resolved tie's order-statistic interval
    may print another level (Conover 1999 sec. 3.4)."""
    assert problems(ORD2P_RUN, ORD2P) == []
    assert problems({**ORD2P_RUN, "ci_level": 0.90}, ORD2P) == ["ci_level_not_1_minus_alpha"]


def test_r16f_a_discrete_interval_reaches_the_target_or_says_why():
    tie = {**TIE, "rule_id": "ord_tie", "chosen": "sign_test", "selected": {"test": "tie", "ci_method": "none"}}
    run = {
        "method_used": "sign_test",
        "effect_size": "median",
        "estimate": 3,
        "ci": [2, 4],
        "ci_level": 0.50,
        "n": {"a": 20},
        "p": 0.2,
        "null_value": 3,
    }
    assert problems(run, tie, A, 3.0) == ["ci_level_not_achieved_coverage"]
    assert problems({**run, "ci_level": 0.9375}, tie, A, 3.0) == ["ci_level_not_achieved_coverage"]
    n5 = {**run, "n": {"a": 5}, "ci_level": 0.9375, "limitations": ["coverage 0.9375: no order-statistic interval reaches 0.95"]}
    assert problems(n5, tie, A, 3.0) == []
    assert problems({**run, "ci_level": 0.9586}, tie, A, 3.0) == []
    # defect 2a: an unrelated 'coverage' line does not excuse a shortfall where the 0.95 interval exists
    other = {**run, "limitations": ["coverage of the survey frame is partial"]}
    assert problems(other, tie, A, 3.0) == ["ci_level_not_achieved_coverage"]
    # defect 2b: Clopper-Pearson exists at every level, so a shortfall is never justified (Clopper & Pearson 1934)
    cp = {**TIE, "chosen": "binomial_test", "selected": {"test": "tie", "ci_method": "clopper_pearson_conditional_ci"}}
    cprun = {
        "method_used": "binomial_test",
        "effect_size": "risk",
        "estimate": 0.5,
        "ci": [0.3, 0.7],
        "ci_level": 0.80,
        "p": 0.3,
        "limitations": ["coverage 0.80"],
    }
    assert problems(cprun, cp, A, 0.5) == ["ci_level_not_1_minus_alpha"]
    assert problems({**cprun, "ci_level": 0.96}, cp, A, 0.5) == ["ci_level_not_1_minus_alpha"]  # nominal is exactly 1 - alpha
    assert problems({**cprun, "ci_level": 0.95}, cp, A, 0.5) == []
    # order branch: the printed level is the achieved coverage (n 20: 0.9586), not any level >= 0.95
    assert problems({**run, "ci_level": 0.959}, tie, A, 3.0) == []
    assert problems({**run, "ci_level": 0.95}, tie, A, 3.0) == ["ci_level_not_achieved_coverage"]
    assert problems({**run, "ci_level": 0.999}, tie, A, 3.0) == ["ci_level_not_achieved_coverage"]


UNIT = "Unit of analysis: one row is one device; rows are assumed independent.\n- small sample"


def _first_line(line, result=None):
    ok = "## Result\n" + line + "\n\n## Diagnostics\n\n## Assumptions and limitations\n" + UNIT
    return assumptions_logged(ok, result or {"method_used": "welch_t"}, None)["status"]


def test_r16f_the_interval_is_read_in_every_common_format():
    for good in (
        "Mean difference \u22120.30 (95% CI \u22120.52 to \u22120.08), p = 0.01",  # U+2212
        "Mean difference 0.30 (95% CI 0.10-0.50), p = 0.01",
        "Mean difference \u22120.30 (95% CI, \u22120.52; \u22120.08); p = 0.01",
        "Mean difference -0.30 (95% CI [-1.5, -0.2])",
        "Rate 1.2e-3 (CI 1.2e-3 to 4.5e-2)",
        "Mean difference 0.30 (95% CI 0.10\u20130.50)",
        "Mean difference not estimable",
    ):
        assert _first_line(good) == "pass", good
    for bad in (
        "Mean difference 0.3 (CI not reported)",
        "Mean difference 0.3 (CI 0.1)",
        "Mean difference 0.3 (95% CI)",
        "Mean difference 0.3 [0.10, 0.50]",
    ):
        assert _first_line(bad) == "fail", bad


def test_r16f_a_significance_test_is_no_verdict():
    base = "## Result\nNo test was run: a tie.\n\n## Diagnostics\n{d}\n\n## Assumptions and limitations\n" + UNIT
    none = {"method_used": "none", "not_run_reason": "tie"}
    for fine in ("no significance test was run", "alpha is the 5% significance level"):
        assert assumptions_logged(base.format(d=fine), none, None)["status"] == "pass", fine
    for verdict in (
        "the difference is not significant",
        "it differs significantly",
        "statistically insignificant",
        "non-significant",
    ):
        got = assumptions_logged(base.format(d=verdict), none, None)
        assert got["status"] == "fail" and got["details"]["missing"] == ["no significance verdict when no test ran"], verdict


def test_r16f_p_statement_separators():
    base = "## Result\nNo test was run: a tie.\n\n## Diagnostics\nFor the record, {s}.\n\n## Assumptions and limitations\n" + UNIT
    none = {"method_used": "none", "not_run_reason": "tie"}
    for form in (
        "p_value = 0.03",
        "p\u2010value = 0.03",
        "p\u2011value = 0.03",
        "p\u2013value = 0.03",
        "p_value: 0.03",
        "p = 0.03",
        "p-value 0.03",
    ):
        assert assumptions_logged(base.format(s=form), none, None)["status"] == "fail", form
    for form in (
        "p_value = 0.03",
        "p\u2010value = 0.03",
        "p\u2011value = 0.03",
        "p\u2013value = 0.03",
        "p_value: 0.03",
    ):  # the first line too
        line = f"{form}; mean difference 2 (95 % CI 1 to 3)"
        assert _first_line(line) == "fail", form


def test_r16_5_interval_statement_forms_and_p_forms():
    ran = {"method_used": "welch_t"}
    none = {"method_used": "none"}
    ok = OK + "Unit of analysis: one row is one device; rows are assumed independent.\n- small sample"
    base = "Hedges' g = 0.4 (95 % CI -0.1 to 0.9)"
    # defect 3: correct statements are accepted, a line with no interval is not
    for good in ("g = 0.4, 95% CI between 0.10 and 0.50", "g = 0.4, CI 95%: 0.10 to 0.50"):
        assert assumptions_logged(ok.replace(base, good), ran, None)["status"] == "pass", good
    bad = "Mean difference 0.30 (CI omitted: n = 12, 3 arms), p = 0.01"
    assert assumptions_logged(ok.replace(base, bad), ran, None)["status"] == "fail"
    # defect 4: R's htest field name is a p statement
    for line in ("p.value = 0.03", "P.value: 0.03"):
        assert assumptions_logged(ok.replace(base, line), ran, None)["status"] == "fail", line
        assert assumptions_logged(ok.replace(base, "No test was run. " + line), none, None)["status"] == "fail", line
    assert assumptions_logged(ok.replace(base, "No test was run, see p. 12 of the appendix."), none, None)["status"] == "pass"
    # defect 5: the noun is a verdict too; the level and the test name are not
    for v in ("did not reach statistical significance", "Significance was not reached"):
        assert assumptions_logged(ok.replace(base, "No test was run; it " + v + "."), none, None)["status"] == "fail", v
    for v in ("at the 5% significance level", "no significance test was run"):
        assert assumptions_logged(ok.replace(base, "No test was run, " + v + "."), none, None)["status"] == "pass", v


def test_r16_6_a_result_must_name_the_choices_ci_method():
    c = {**CHOICE, "selected": {**CHOICE["selected"], "ci_method": "welch_t_interval"}}
    assert problems({k: v for k, v in GOOD.items() if k != "ci_method"}, c) == ["ci_method_not_the_choices"]
    assert problems(GOOD, c) == []


def test_r16_6_interval_forms_with_words_and_units_and_the_last_blacklist_gaps():
    for good in (
        "the 95% CI is 0.10 to 0.50",
        "95% confidence interval was [0.10, 0.50]",
        "Risk difference 2.0 pp (95% CI 1.0% to 5.4%)",
        "Risk difference 2.0 (95% CI 1.0 pp to 5.4 pp)",
        "Risk difference 2.0 (CI 1.0% to 5.4%)",
    ):
        assert _first_line(good) == "pass", good
    for bad in ("Mean difference 0.3 (CI is 0.1)", "CI was not computed for 3 arms", "Risk difference 2.0 (95% CI 1.0%)"):
        assert _first_line(bad) == "fail", bad
    base = "## Result\nNo test was run: a tie.\n\n## Diagnostics\n{d}\n\n## Assumptions and limitations\n" + UNIT
    none = {"method_used": "none", "not_run_reason": "tie"}
    for bad in ("the effect fell short of statistical significance", "p.adj = 0.04", "p_adj: 0.04"):
        assert assumptions_logged(base.format(d=bad), none, None)["status"] == "fail", bad
    for fine in ("p. 12 of the appendix", "the 5% significance level"):
        assert assumptions_logged(base.format(d=fine), none, None)["status"] == "pass", fine


def test_s3_the_order_level_of_a_large_n_is_fast_and_matches_the_cumulative_sum():
    import time

    from hypothesis_checks import _order_level

    t0 = time.perf_counter()
    assert _order_level(10000, 0.05) > 0.95
    assert time.perf_counter() - t0 < 1.0
    assert abs(_order_level(20, 0.05) - 0.9586) < 5e-5  # 1 - 2 P(Bin(20, 1/2) <= 5)
    assert abs(_order_level(5, 0.05) - 0.9375) < 1e-12  # no interval reaches 0.95: the best, 1 - 2 * 0.5**5
    assert abs(_order_level(1, 0.05) - 0.0) < 1e-12


def test_s4_an_order_statistic_level_that_is_not_the_achieved_coverage_has_its_own_token_and_the_expected_level():
    tie = {**TIE, "rule_id": "ord_tie", "chosen": "sign_test", "selected": {"test": "tie", "ci_method": "none"}}
    run = {"method_used": "sign_test", "effect_size": "median", "estimate": 3, "ci": [2, 4], "ci_level": 0.95, "n": {"a": 20},
           "p": 0.2, "null_value": 3}  # fmt: skip
    got = effect_ci_present(run, tie, A, 3.0)
    assert got["status"] == "fail" and got["details"]["problems"] == ["ci_level_not_achieved_coverage"]
    assert got["details"]["ci_level_expected"] == round(0.9586105346679688, 6)
    assert effect_ci_present({**run, "ci_level": 0.9586}, tie, A, 3.0)["status"] == "pass"
    # the other branch keeps its token and carries no expected level
    got = effect_ci_present({**GOOD, "ci_level": 0.9}, CHOICE, A)
    assert got["details"]["problems"] == ["ci_level_not_1_minus_alpha"] and "ci_level_expected" not in got["details"]


def test_s6_p_and_verdict_and_interval_separator_forms():
    none = {"method_used": "none", "not_run_reason": "tie"}
    base = "## Result\nNo test was run: a tie.\n\n## Diagnostics\n{d}\n\n## Assumptions and limitations\n" + UNIT
    for form in ("p‒value = 0.03", "p.adj = 0.03", "p_adj 0.03", "p.adjust = 0.03", "p adjusted = 0.03", "p-adj < 0.05"):
        assert assumptions_logged(base.format(d=form), none, None)["status"] == "fail", form
    for verdict in (
        "borderline significance",
        "marginal significance",
        "a trend towards significance",
        "the result missed significance",
        "the result fell short of significance",
        "it failed to reach significance",
    ):
        got = assumptions_logged(base.format(d=verdict), none, None)
        assert got["status"] == "fail" and got["details"]["missing"] == ["no significance verdict when no test ran"], verdict
    assert assumptions_logged(base.format(d="alpha is the significance level"), none, None)["status"] == "pass"
    for hyphen in ("\u2010", "\u2011", "\u2012"):
        assert _first_line(f"Mean difference 0.30 (95% CI 0.10{hyphen}0.50), p = 0.01") == "pass", hyphen


def test_m5_7_separation_with_an_interval_fails_and_without_one_passes():
    sep = {
        "method_used": "brunner_munzel_studentized_permutation", "effect_size": "cliffs_delta", "estimate": 1.0, "ci": [1.0, 1.0],
        "ci_level": 0.95, "p": 0.04, "ci_not_estimable": "separation", "limitations": ["separation"],
    }
    choice = {"rule_id": "cont2_tiny_skew", "tie": False,
              "selected": {"test": sep["method_used"], "effect_size": "cliffs_delta"}}
    got = effect_ci_present(sep, choice, A)
    assert got["status"] == "fail" and "separation_needs_ci_not_estimable" in got["details"]["problems"]
    assert effect_ci_present({**sep, "ci": None}, choice, A)["status"] == "pass"


# --- verify.m57b (wave 12): a one-sided analysis; p is one-sided, ci stays the two-sided 1 - alpha interval -------------------

BIN2 = {"rule_id": "bin2", "tie": False, "selected": {"test": "two_proportion_z", "effect_size": "risk_difference",
                                                     "ci_method": "score_interval_uncorrected", "fallback": "none"}}
BIN2_RUN = {"method_used": "two_proportion_z", "effect_size": "risk_difference", "ci_method": "score_interval_uncorrected",
            "ci_level": 0.95}


def one_sided(result, sided):
    return effect_ci_present(result, BIN2, A, None, sided=sided)


def test_m57b_a_correct_one_greater_analysis_passes():
    # one-sided p 0.0301 is in [alpha/2, alpha): the two-sided 95 % interval still covers 0, and that is consistent
    ok = {**BIN2_RUN, "estimate": 0.0188, "ci": [-0.0008, 0.0384], "p": 0.0301}
    assert one_sided(ok, "one_greater")["status"] == "pass"
    assert one_sided({**ok, "p": 0.0151, "ci": [0.0004, 0.0372]}, "one_greater")["status"] == "pass"
    mirror = {**ok, "estimate": -0.0188, "ci": [-0.0384, 0.0008]}
    assert one_sided(mirror, "one_less")["status"] == "pass"
    assert effect_ci_present(ok, BIN2, A)["details"]["problems"] == ["ci_disagrees_with_p"]     # read as two-sided it disagrees


def test_m57b_a_one_sided_p_in_the_wrong_orientation_fails():
    wrong = {**BIN2_RUN, "estimate": -0.03, "ci": [-0.0496, -0.0104], "p": 0.0013}
    res = one_sided(wrong, "one_greater")
    assert res["status"] == "fail" and res["details"]["problems"] == ["one_sided_p_points_the_other_way"]
    assert one_sided(wrong, "one_less")["status"] == "pass"
    assert one_sided({**wrong, "p": 0.9987}, "one_greater")["status"] == "pass"   # the honest one_greater p of that estimate
    # a one-sided p below alpha / 2 means the two-sided interval excludes 0 on the hypothesised side
    assert one_sided({**wrong, "estimate": 0.03, "ci": [-0.001, 0.0604], "p": 0.0013}, "one_greater")["details"][
        "problems"] == ["ci_disagrees_with_p"]


def test_m57b_sided_defaults_to_two_and_an_unknown_value_is_an_error():
    assert effect_ci_present(GOOD, CHOICE, A)["status"] == effect_ci_present(GOOD, CHOICE, A, sided="two")["status"] == "pass"
    res = effect_ci_present(GOOD, CHOICE, A, sided="greater")
    assert res["status"] == "error" and res["details"] == {"error": "spec_invalid"}


# --- review round 2: the one-sided direction rule holds for every test, not only for interval-inverting ones -----------------
def _row(rule, test, es, ci_method):
    sel = {"test": test, "effect_size": es, "ci_method": ci_method, "fallback": "none"}
    return {"rule_id": rule, "tie": False, "selected": sel}


NON_INVERTING = (  # (choice, estimate, ci, p from the opposite alternative, the honest one_greater p)
    (_row("cont2_small_skew", "brunner_munzel", "cliffs_delta", "brunner_munzel_ci_for_delta"),
     -0.1101, [-0.2038, -0.0105], 0.0095, 0.9905),
    (_row("bin2_sparse", "boschloo_exact", "risk_difference", "newcombe_hybrid_score"), -0.08, [-0.15, -0.02], 0.004, 0.997),
    (_row("count", "quasi_poisson_glm", "rate_ratio", "quasi_poisson_wald_ci"), 0.8, [0.7, 0.9], 0.001, 0.999),
)


def test_rv13_a_wrong_way_one_sided_p_fails_for_non_inverting_intervals_too():
    for ch, est, ci_, wrong_p, honest_p in NON_INVERTING:
        s = ch["selected"]
        res = {"method_used": s["test"], "effect_size": s["effect_size"], "ci_method": s["ci_method"], "ci_level": 0.95,
               "estimate": est, "ci": ci_}
        bad = effect_ci_present({**res, "p": wrong_p}, ch, A, None, sided="one_greater")
        assert bad["status"] == "fail" and bad["details"]["problems"] == ["one_sided_p_points_the_other_way"], s["test"]
        assert effect_ci_present({**res, "p": honest_p}, ch, A, None, sided="one_greater")["status"] == "pass", s["test"]
        assert effect_ci_present({**res, "p": wrong_p}, ch, A, None, sided="one_less")["status"] == "pass", s["test"]
        assert effect_ci_present({**res, "p": wrong_p}, ch, A, None)["status"] == "pass", s["test"]


def test_rv13_a_discrete_test_at_the_null_is_not_false_failed():
    # an estimate exactly at the effect's null (0, or 1 for a ratio) may carry any one-sided p: only the strictly wrong side fails
    for ch, est in ((NON_INVERTING[1][0], 0.0), (NON_INVERTING[2][0], 1.0)):
        s = ch["selected"]
        res = {"method_used": s["test"], "effect_size": s["effect_size"], "ci_method": s["ci_method"], "ci_level": 0.95,
               "estimate": est, "ci": [est - 0.1, est + 0.1], "p": 0.3}
        for sided in ("one_greater", "one_less"):
            assert effect_ci_present(res, ch, A, None, sided=sided)["status"] == "pass", (s["test"], sided)
