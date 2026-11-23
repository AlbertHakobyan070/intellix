"""``stat.effect_ci_present``, ``stat.method_matches_choice``, ``stat.assumptions_logged``: the structural checks of a
``stats.hypothesis_test`` step, over the executor's ``result.json`` (a dict) and ``report.md`` (text).

Pure functions: no I/O, no network. They check that the *shape* of the analysis honours the plan (the test run is the table's
choice, the fallback ran only for its declared reason, the effect comes with its interval at the plan's level, the report states
its assumptions); they never recompute a statistic. The runner that executes them arrives in M5-2 (M4b-D6); until then the
executor's charter and the publisher's degradations (``method_deviation``, ``limitations_missing``) carry the same guarantees.
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections.abc import Mapping, Sequence
from typing import Any

SIDED = ("two", "one_greater", "one_less")
HEADINGS = ("## Result", "## Diagnostics", "## Assumptions and limitations")
UNIT_LINE = "Unit of analysis:"
NOT_RUN = {"tie", "constant_sample", "non_finite_no_fallback"}
FALLBACK = {"non_finite_statistic", "zero_arm_total"}
NOT_ESTIMABLE = {"separation", "zero_arm_total"}
ORDER_CI = {"exact_order_statistic_ci"}  # the achievable level is printed, not 1 - alpha
# a p statement: p or "p value(s)" / "p-value" followed by a relation, an approximation sign, a verb or a bare number
_P_STATEMENT = re.compile(
    r"(?<![A-Za-z_])p(?:[\s_.\-‐‑‒–]*(?:val(?:ues?)?|adj(?:ust(?:ed)?)?))?\s*(?:[=<>:≤≥≈~]|(?:is|of|was|were|are|equals?|around|about|approx\w*|near|below|above|under|over|exceeds?"
    r"|less|greater)\b|\.?\d)",
    re.IGNORECASE,
)
# an interval is stated: 'CI' or 'confidence interval' followed by two numbers, or 'not estimable'
_NUM = r"-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?"
_BOUND = _NUM + r"(?:\s*(?:%|pp\b|percentage points?\b))?"  # a bound may carry its unit: '1.0% to 5.4%', '1.0 pp to 5.4 pp'
_LEVEL = r"(?:\(?\d+(?:\.\d+)?\s*%\)?)?"
_CI_STATED = re.compile(
    r"(?:\bCI\b|confidence interval)\s*"
    + _LEVEL
    + r"\s*(?:(?:is|was)\s+)?[:=,]?\s*(?:from|between|of)?\s*[\[(]?\s*"
    + _BOUND
    + r"\s*(?:to|and|,|;|–|—|-|‐|‑|‒)\s*"
    + _BOUND
    + r"|not estimable",
    re.IGNORECASE,
)
# a significance verdict ('significant', 'not significant', 'statistically insignificant'); 'significance level' is none
_VERDICT = re.compile(
    r"\b(?:statistically\s+)?(?:in|non-?)?significant(?:ly)?\b"
    r"|\b(?:reach|attain|achiev)\w*\s+(?:statistical\s+)?significance\b"
    r"|\b(?:borderline|marginal(?:ly)?)\s+(?:statistical(?:ly)?\s+)?significan(?:t|ce)\b"
    r"|\btrend(?:s|ing)?\s+to(?:wards?)?\s+(?:statistical\s+)?significance\b"
    r"|\b(?:miss(?:ed|es)?)\s+(?:statistical\s+)?significance\b"
    r"|\b(?:fell|falls|fall)\s+short\s+of\s+(?:statistical\s+)?significance\b"
    r"|\bsignificance\s+(?:was|is|were)\s+(?:not\s+)?(?:reached|attained|achieved)\b",
    re.IGNORECASE,
)
# tests scaled by a spread: a numerically constant sample ends them in no test (cookbook step 3)
CONSTANT_SAMPLE_TESTS = {"paired_t", "one_sample_t", "welch_t", "rm_anova_greenhouse_geisser"}
# one-arm tests that need the owner's null value (mu0, p0, lambda0)
NULL_VALUE_TESTS = {"one_sample_t", "wilcoxon_signed_rank", "binomial_test", "sign_test", "poisson_exact_test"}
# the standardized effect reported beside a mean-difference primary; the pooled hedges_g belongs only to a student_t override
COMPANION = {"welch_t": "hedges_g_star_s", "paired_t": "hedges_g_av"}  # Delacre et al. 2021; Lakens 2013
# intervals that invert their test: they exclude the null exactly when p < alpha (Fagerland, Lydersen & Laake 2015; Newcombe 1998)
INVERTING_CI = {"welch_t_interval", "t_interval_on_mean_difference", "score_interval_uncorrected"}
RATIO_EFFECTS = {"rate_ratio", "hazard_ratio"}  # their null is 1
# tie options that estimate and test nothing: they produce no p
ESTIMATE_ONLY = {"wilson_interval_only", "median_order_statistic_ci_only", "garwood_interval_only"}
# the skew rule reads within-arm skewness: a scale or spread difference can still move it (ADR-0013); 3+ arms equal sizes too
POOLED_SKEW_RULES = {"cont2_small_skew", "cont2_tiny_skew", "contk_small_skew"}
# a resolved tie's sign test or median-only option uses an order-statistic interval, which prints its achievable level
# (Conover 1999 sec. 3.4); a sign_test of a non-tie row (ord2_paired: Newcombe's score interval) must be at 1 - alpha
DISCRETE_METHODS = {"median_order_statistic_ci_only", "sign_test"}
SPREADS_RULES = {"contk_small_skew"}  # reviewed exceptions: a limitation line must say 'equal spreads' (M4b 13.13)


def _order_level(n: int, alpha: float) -> float:
    """Coverage of the narrowest median interval [x(k), x(n+1-k)] that reaches 1 - alpha, else the best one (k = 1):
    1 - 2 P(Bin(n, 1/2) <= k - 1) (Conover 1999 sec. 3.4).
    One running sum; coverage falls as k grows, so it stops at the first miss."""
    two_n, cdf, c, best = 2**n, 0, 1, None
    for k in range(1, (n + 1) // 2 + 1):
        cdf += c  # 2**n * P(Bin(n, 1/2) <= k - 1)
        cov = 1 - 2 * cdf / two_n
        if cov < 1 - alpha - 1e-9:
            break
        best = cov
        c = c * (n - k + 1) // k
    return best if best is not None else 1 - 2 / two_n


def _result(check_id: str, status: str, message: str, details: dict[str, Any], citation: str) -> dict[str, Any]:
    return {"check_id": check_id, "status": status, "message": message, "details": details, "citation": citation}


def _finite(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def effect_ci_present(
    result: Mapping[str, Any], choice: Mapping[str, Any], alpha: float, null_value: float | None = None, sided: str = "two"
) -> dict[str, Any]:
    """Bind the result to the plan: pass when a test ran, ``effect_size`` is the choice's, ``p`` is in (0, 1], the estimate is in
    its finite ordered ``ci`` (bootstrap intervals excepted) and ``ci_level`` is ``1 - alpha`` (discrete intervals excepted: the
    achievable level is printed). ``ci`` null (and ``estimate`` null for ``zero_arm_total``) is allowed only when
    ``ci_not_estimable`` is ``separation`` (a Cliff's delta of plus or minus 1) or
    ``zero_arm_total`` (a ``rate_ratio`` with a zero total) and a limitation names it. A Welch or paired t owes
    ``companion_effect`` (``hedges_g_star_s`` with its interval, or ``hedges_g_av``); an interval of ``INVERTING_CI`` must
    agree with ``p`` about the null (the plan's ``null_value`` for a resolved tie, else 0). With ``sided`` ``one_greater`` or
    ``one_less`` (stats.ab_test's H1; ``two`` by default) ``p`` is one-sided and ``ci`` stays the two-sided 1 - alpha interval: a
    one-sided p below 0.5 needs the estimate on the hypothesised side of the null (else ``one_sided_p_points_the_other_way``), and
    for an ``INVERTING_CI`` interval p < alpha / 2 exactly when it excludes the null on that side (Casella & Berger 2002
    sec. 9.2). Every other test meets the direction rule against its effect's null (1 for ``RATIO_EFFECTS``, else 0), failing only
    an estimate strictly on the wrong side, so a discrete test at the null is not failed. An unknown ``sided``
    is ``error`` (``spec_invalid``). A resolved tie to an
    ``ESTIMATE_ONLY`` option carries no ``p``. A run that ran no test passes when it says so and carries no ``p``."""
    cid = "stat.effect_ci_present"
    cite = "Wasserstein & Lazar 2016 (ASA statement); Cumming 2014 Psychol Sci 25:7; Phipson & Smyth 2010"
    if not isinstance(result, Mapping):
        return _result(cid, "error", "result.json is not an object", {}, cite)
    if sided not in SIDED:
        return _result(cid, "error", "spec_invalid", {"error": "spec_invalid"}, cite)
    if result.get("method_used") == "none":
        stray = "p" in result
        return _result(
            cid,
            "fail" if stray else "pass",
            "a p is reported although no test ran" if stray else "no test ran, so no effect is owed",
            {"p_present": stray},
            cite,
        )
    sel = choice.get("selected", {}) if isinstance(choice, Mapping) else {}
    ci_method = str(sel.get("ci_method", ""))
    why = result.get("ci_not_estimable")
    named = (
        isinstance(why, str)
        and why in NOT_ESTIMABLE
        and any(
            isinstance(x, str) and why.replace("_", " ") in x.lower().replace("_", " ") for x in (result.get("limitations") or [])
        )
    )
    est, ci, level, p = result.get("estimate"), result.get("ci"), result.get("ci_level"), result.get("p")
    problems = []
    expected = None
    if not (_finite(est) or (est is None and why == "zero_arm_total" and named)):
        problems.append("estimate")
    if ci is None:
        if not named:
            problems.append("ci")
    elif not (
        isinstance(ci, Sequence) and not isinstance(ci, str) and len(ci) == 2 and all(_finite(v) for v in ci) and ci[0] <= ci[1]
    ):
        problems.append("ci")
    elif _finite(est) and not ci_method.startswith("bootstrap_") and not ci[0] <= est <= ci[1]:
        problems.append("estimate_outside_ci")
    if not (_finite(level) and 0 < level < 1):
        problems.append("ci_level")
    else:
        # discrete intervals are built to reach 1 - alpha (Clopper & Pearson 1934; Conover 1999 sec. 3.4): a lower coverage needs
        # a limitation line that says so (n 5 at 95 %: best coverage 0.9375); every other interval is at 1 - alpha exactly
        # Clopper-Pearson's nominal level is exactly 1 - alpha (only its actual coverage is >= nominal; Clopper & Pearson 1934).
        # An order-statistic interval prints its achieved coverage: the smallest one reaching 1 - alpha, else the best (n small),
        # which also needs a 'coverage' limitation line (Conover 1999 sec. 3.4).
        order = ci_method in ORDER_CI or (bool(choice.get("tie")) and result.get("method_used") in DISCRETE_METHODS)
        ns = result.get("n")
        short = any(isinstance(x, str) and "coverage" in x.lower() for x in (result.get("limitations") or []))
        if order:
            ok_n = (
                isinstance(ns, Mapping)
                and ns
                and all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in ns.values())
            )
            if ok_n:
                want = _order_level(min(ns.values()), alpha)
                if abs(level - want) > 5e-4:
                    problems.append("ci_level_not_achieved_coverage")
                    expected = round(want, 6)
                bad = want < 1 - alpha - 1e-9 and not short and "ci_level_not_achieved_coverage" not in problems
            else:
                bad = abs(level - (1 - alpha)) >= 1e-9
        else:
            bad = abs(level - (1 - alpha)) >= 1e-9
        if bad:
            problems.append("ci_level_not_1_minus_alpha")
    # a tie the owner resolved has no pre-set effect size; a fallback with another estimand owes its own (fallback_effect_size)
    fallback_ran = sel.get("fallback") not in (None, "none") and result.get("method_used") == sel.get("fallback")
    owed = sel.get("fallback_effect_size", sel.get("effect_size")) if fallback_ran else sel.get("effect_size")
    if not choice.get("tie") and result.get("effect_size") != owed:
        problems.append("effect_size_not_the_choices")
    estimate_only = bool(choice.get("tie")) and result.get("method_used") in ESTIMATE_ONLY
    if estimate_only:
        if "p" in result:
            problems.append("p_without_a_test")
    elif not (_finite(p) and 0 < p <= 1):
        problems.append("p")
    if why == "separation" and not (result.get("effect_size") == "cliffs_delta" and _finite(est) and abs(abs(est) - 1.0) < 1e-12):
        problems.append("separation_needs_cliffs_delta_of_1")
    if result.get("effect_size") == "cliffs_delta" and _finite(est) and abs(abs(est) - 1.0) < 1e-12 and ci is not None:
        problems.append("separation_needs_ci_not_estimable")
    if why == "zero_arm_total" and not (result.get("effect_size") == "rate_ratio" and _zero_total(result)):
        problems.append("zero_arm_total_needs_a_zero_total")
    if not choice.get("tie") and result.get("method_used") == sel.get("test") and (want := COMPANION.get(sel.get("test"))):
        comp = result.get("companion_effect")
        if not (isinstance(comp, Mapping) and comp.get("name") == want and _finite(comp.get("estimate"))):
            problems.append("companion_effect")
        elif want == "hedges_g_star_s" and not (
            isinstance(comp.get("ci"), Sequence)
            and len(comp["ci"]) == 2
            and all(_finite(v) for v in comp["ci"])
            and comp["ci"][0] <= comp["estimate"] <= comp["ci"][1]
        ):
            problems.append("companion_ci")
    null = null_value if choice.get("tie") and null_value is not None else 0.0
    # the one-sample t interval inverts the one-sample t test exactly, against the plan's null (a tie row names no ci_method)
    inverts = ci_method in INVERTING_CI or (bool(choice.get("tie")) and result.get("method_used") == "one_sample_t")
    if not choice.get("tie") and not fallback_ran and ci_method not in ("", "none") and result.get("ci_method") != ci_method:
        problems.append("ci_method_not_the_choices")
    if inverts and _finite(p) and isinstance(ci, Sequence) and len(ci) == 2 and all(_finite(v) for v in ci):
        if sided == "two":
            if abs(p - alpha) > 1e-6 and (not ci[0] <= null <= ci[1]) != (p < alpha):
                problems.append("ci_disagrees_with_p")
        else:   # a one-sided level-alpha test pairs with the two-sided 1 - 2 alpha bound on its side; here the 1 - alpha one
            up = sided == "one_greater"
            toward = _finite(est) and (est > null if up else est < null)
            excludes = ci[0] > null if up else ci[1] < null
            if (p < 0.5) != toward:
                problems.append("one_sided_p_points_the_other_way")
            elif abs(p - alpha / 2) > 1e-6 and excludes != (p < alpha / 2):
                problems.append("ci_disagrees_with_p")
    if sided != "two" and not inverts and _finite(p) and _finite(est):
        # any one-sided test: p below 0.5 needs the estimate strictly on the hypothesised side of the effect's null; at the null
        # itself a discrete test may give any p (Casella & Berger 2002 sec. 8.3.1)
        ref = 1.0 if result.get("effect_size") in RATIO_EFFECTS else 0.0
        if p < 0.5 and (est < ref if sided == "one_greater" else est > ref):
            problems.append("one_sided_p_points_the_other_way")
    # the primary effect is the estimand the test inverts, so a standardized estimate cannot sit under a raw-unit interval
    # (the standardized effect is a companion, result["companion_effect"])
    if result.get("effect_size") == "mean_difference":
        md = result.get("mean_difference")
        if not choice.get("tie") or _finite(md):
            if not (_finite(md) and _finite(est) and abs(est - md) <= 1e-9 * max(1.0, abs(est))):
                problems.append("estimate_is_not_mean_difference")
    if problems:
        details: dict[str, Any] = {"problems": problems}
        if "ci_level_not_achieved_coverage" in problems:
            details["ci_level_expected"] = expected
        return _result(cid, "fail", f"missing or malformed: {', '.join(problems)}", details, cite)
    return _result(cid, "pass", "effect, interval and level are present and bound to the plan", {"ci_level": level}, cite)


def _zero_total(result: Mapping[str, Any]) -> bool:
    return any(v == 0 for key in ("arm_totals", "n") if isinstance(result.get(key), Mapping) for v in result[key].values())


def method_matches_choice(
    result: Mapping[str, Any], choice: Mapping[str, Any], null_value: float | None = None
) -> dict[str, Any]:
    """Pass when ``result["method_used"]`` is the choice's ``selected.test``, or, on a tie the owner resolved, its ``chosen``.
    ``none`` needs ``not_run_reason`` in ``tie`` (only, and always, when ``choice.tie`` and ``chosen`` is null),
    ``constant_sample`` or ``non_finite_no_fallback``. ``selected.fallback`` needs ``fallback_reason``: ``non_finite_statistic``
    (``primary_statistic`` present and non-finite) or ``zero_arm_total`` (a zero in ``arm_totals``, or in ``n``).
    ``constant_sample`` is a reason only for ``CONSTANT_SAMPLE_TESTS`` and needs the ``constant_value`` found;
    ``non_finite_no_fallback`` needs the primary's non-finite ``primary_statistic`` and, when the row has a fallback, a
    non-finite ``fallback_statistic``; for a ``CONSTANT_SAMPLE_TESTS`` test without a fallback it is never a reason (a non-finite
    statistic there is a constant sample), nor for the permutation fallback (its statistic is always finite). A resolved tie whose
    test is in ``NULL_VALUE_TESTS`` needs the owner's ``null_value`` (the plan's param)
    and ``result["null_value"]`` equal to it, never one chosen after the data."""
    cid, cite = (
        "stat.method_matches_choice",
        "M4b section 6.4 (the method actually run); Zimmerman 2004; Rasch, Kubinger & Moder 2011",
    )
    res = result if isinstance(result, Mapping) else {}
    used, sel = res.get("method_used"), choice.get("selected", {})
    tie, chosen = bool(choice.get("tie")), choice.get("chosen")
    fallback = sel.get("fallback") if sel.get("fallback") not in (None, "none") else None
    if tie:
        allowed = ["none"] + ([chosen] if chosen else [])
    else:
        allowed = ["none", sel.get("test")] + ([fallback] if fallback else [])
    why: str | None = None
    if used == "none":
        reason = res.get("not_run_reason")
        if reason not in NOT_RUN:
            why = f"no test ran without a not_run_reason in {sorted(NOT_RUN)}"
        elif (reason == "tie") != (tie and chosen is None):
            why = "not_run_reason 'tie' is valid only, and always, when the choice is a tie the owner left open"
        else:
            run = chosen if tie else sel.get("test")
            if reason == "constant_sample":
                if run not in CONSTANT_SAMPLE_TESTS:
                    why = f"constant_sample is not a reason for {run!r} (cookbook step 3)"
                elif not _finite(res.get("constant_value")):
                    why = "constant_sample needs the constant value found (constant_value) as evidence"
            elif reason == "non_finite_no_fallback":
                if run in CONSTANT_SAMPLE_TESTS and not fallback:
                    why = f"a non-finite {run} statistic is a constant sample: write constant_sample with constant_value (step 3)"
                elif fallback == "brunner_munzel_studentized_permutation":
                    why = "the permutation fallback's statistic is mapped to finite values (charter), so it always runs"
                elif "primary_statistic" not in res or _finite(res["primary_statistic"]):
                    why = "non_finite_no_fallback needs a primary_statistic that is present and non-finite"
                elif fallback and ("fallback_statistic" not in res or _finite(res["fallback_statistic"])):
                    why = "the row has a fallback: run it, or show its statistic is non-finite too (fallback_statistic)"
    elif used not in allowed:
        why = f"{used!r} is not the choice {allowed}"
    elif not tie and used == fallback and used != sel.get("test"):
        reason = res.get("fallback_reason")
        if reason not in FALLBACK:
            why = f"the fallback ran without a fallback_reason in {sorted(FALLBACK)}"
        elif reason == "non_finite_statistic" and not ("primary_statistic" in res and not _finite(res["primary_statistic"])):
            why = "fallback_reason non_finite_statistic needs a primary_statistic that is present and non-finite"
        elif reason == "zero_arm_total" and not _zero_total(res):
            why = "fallback_reason zero_arm_total needs a zero in the per-arm totals"
    if why is None and tie and used == chosen and used in NULL_VALUE_TESTS:
        if null_value is None:
            why = f"{used!r} tests against a null value the owner must state at the plan gate (null_value is null)"
        elif res.get("null_value") != null_value:
            why = f"the null value run ({res.get('null_value')!r}) is not the plan's null_value ({null_value!r})"
    return _result(
        cid,
        "fail" if why else "pass",
        why or "the method run is the plan's",
        {"method_used": used, "allowed": allowed, "rule_id": choice.get("rule_id")},
        cite,
    )


def ran_test(result: Any) -> bool:
    return isinstance(result, Mapping) and result.get("method_used") not in (None, "none")


def assumptions_logged(
    report: str,
    result: Mapping[str, Any],
    unit_column: str | None,
    choice: Mapping[str, Any] | None = None,
    *,
    headings: Sequence[str] = HEADINGS,
    unit_line: str = UNIT_LINE,
) -> dict[str, Any]:
    """Pass when ``report`` has every heading as a line of its own; under ``## Assumptions and limitations`` a non-empty
    ``Unit of analysis:`` line (saying 'independent' when ``unit_column`` is null) and a '- ' limitation bullet; a first line of
    ``## Result`` that is an estimate with its interval (a bare p-value, or a test run without 'CI' or 'not estimable', fails);
    a limitation containing 'equal spreads' when the choice's rule is a ``SPREADS_RULES`` exception and a test ran; a limitation
    containing 'within-arm skew' when the rule is in ``POOLED_SKEW_RULES``, a test ran and the arms differ in size
    (3+ arms: always);
    and no p statement of any form when no test ran or the method is ``ESTIMATE_ONLY``.
    The first line of ``## Result`` leads with the estimate: a p statement before the CI, or 'CI not reported', fails.
    The detector runs on the NFKC-normalised report (so a mathematical italic p or a small
    equals sign counts), and a no-test report may not give a significance verdict ('significant', 'not significant';
    'significance level' is none)."""
    cid, cite = "stat.assumptions_logged", "Wasserstein & Lazar 2016; Kish 1965 Survey Sampling (design effect)"
    report = unicodedata.normalize("NFKC", str(report)).replace("−", "-")  # NFKC leaves the minus sign alone
    lines = [ln.strip() for ln in report.splitlines()]
    missing = [h for h in headings if h not in lines]
    section: list[str] = []
    if headings[2] in lines:
        for ln in lines[lines.index(headings[2]) + 1 :]:
            if ln.startswith("## "):
                break
            section.append(ln)
    unit = next((ln[len(unit_line) :].strip() for ln in section if ln.startswith(unit_line)), None)
    if not unit:
        missing.append(unit_line)
    elif unit_column is None and "independent" not in unit.lower():
        missing.append("independence clause in the unit line (no unit_column)")
    if not any(ln.startswith("- ") for ln in section):
        missing.append("a '- ' limitation bullet")
    if headings[0] in lines:
        first = next((ln for ln in lines[lines.index(headings[0]) + 1 :] if ln), "")
        m, ci_m = _P_STATEMENT.search(first), _CI_STATED.search(first)
        if _P_STATEMENT.match(first.strip("*_- ")) or (
            ran_test(result)
            and (not ci_m or (m and m.start() < ci_m.start()) or re.search(r"CI not (reported|given|computed)", first))
        ):
            missing.append("an estimate with its interval as the first line of ## Result")
    rule = choice.get("rule_id") if isinstance(choice, Mapping) else None
    if rule in SPREADS_RULES and ran_test(result) and not any(ln.startswith("- ") and "equal spreads" in ln for ln in section):
        missing.append("a limitation line containing 'equal spreads'")
    ns = result.get("n") if isinstance(result, Mapping) else None
    if (
        rule in POOLED_SKEW_RULES
        and ran_test(result)
        and isinstance(ns, Mapping)
        and (len(ns) > 2 or len(set(ns.values())) > 1)
        and not any(ln.startswith("- ") and "within-arm skew" in ln.lower() for ln in section)
    ):
        missing.append("a limitation line containing 'within-arm skew' (ADR-0013 limitation)")
    no_p = isinstance(result, Mapping) and result.get("method_used") in ("none", *ESTIMATE_ONLY)
    if no_p and _P_STATEMENT.search(report):
        missing.append("no p-value when no test ran")
    if no_p and _VERDICT.search(report):
        missing.append("no significance verdict when no test ran")
    return _result(
        cid,
        "fail" if missing else "pass",
        f"missing: {', '.join(missing)}" if missing else "assumptions are logged",
        {"missing": missing},
        cite,
    )
