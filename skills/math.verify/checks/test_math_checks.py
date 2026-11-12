"""Tests for the math.verify pack: the parser's closed grammar, each claim kind, the verdict table and the consistency check."""
from __future__ import annotations

import copy
import itertools
import json
import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))

import verify  # noqa: E402
from verify import (  # noqa: E402
    KINDS,
    Unparseable,
    check_verdicts_consistent,
    decide,
    parse,
    verify_claim,
    verify_claims,
)

PACK = Path(__file__).resolve().parents[1]


def v(claim, seed=7):
    return verify_claim(claim, seed=seed)


# --- the grammar -------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("text", ["sin x", "2x", "x y", "e**x", "x.real", "__import__('os')", "x; 1", "[1]", "x**2 # c", "", "  ",
                                  "open('f')", "x²", "1/2x", "lambda: 1", "sin", "y(x)"])
def test_refused_text(text):
    with pytest.raises(Unparseable):
        parse(text)


def test_accepted_text_and_caret_is_power():
    assert parse("x^2*sin(x)") == parse("x**2*sin(x)")
    assert parse("0.25*x") == parse("x/4")          # decimals are exact rationals
    assert parse("ln(x)") == parse("log(x)")
    assert parse("log(x, 2)") is not None


@pytest.mark.parametrize("kind", KINDS)
def test_every_kind_is_declared_in_the_skill(kind):
    assert f"`{kind}`" in (PACK / "SKILL.md").read_text(encoding="utf-8")


# --- each kind: a true and a false claim -------------------------------------------------------------------------------------

TRUE = [
    dict(id="t1", kind="derivative", expr="x**2*sin(x)", claimed="2*x*sin(x)+x**2*cos(x)", domain={"x": [-3, 3]}),
    dict(id="t2", kind="antiderivative", integrand="cos(x)", claimed="sin(x)+7"),
    dict(id="t3", kind="definite_integral", integrand="x**2", lower="0", upper="3", claimed="9"),
    dict(id="t4", kind="limit", expr="sin(x)/x", point="0", claimed="1"),
    dict(id="t5", kind="limit", expr="(1+1/x)**x", point="oo", claimed="E"),
    dict(id="t6", kind="limit", expr="x**2", point="oo", claimed="oo"),
    dict(id="t7", kind="series", expr="exp(x)", point="0", order=4, claimed="1+x+x**2/2+x**3/6"),
    dict(id="t8", kind="ode", equation="diff(y(x),x,2)+y(x)", claimed="C1*sin(x)+C2*cos(x)", function="y"),
    dict(id="t9", kind="identity", lhs="sin(x)**2+cos(x)**2", rhs="1"),
    dict(id="t10", kind="identity", lhs="sqrt(x**2)", rhs="x", domain={"x": [1, 2]}),
    dict(id="t11", kind="inequality", lhs="x**2+1", op=">", rhs="0", domain={"x": [-3, 3]}),
    dict(id="t12", kind="ode", equation="diff(y(x),x)-y(x)", claimed="exp(x)", function="y",
         initial_conditions=[{"at": 0, "value": 1, "order": 0}]),
]
FALSE = [
    dict(id="f1", kind="derivative", expr="x**2*sin(x)", claimed="2*x*cos(x)", domain={"x": [-3, 3]}),
    dict(id="f2", kind="antiderivative", integrand="cos(x)", claimed="-sin(x)"),
    dict(id="f3", kind="definite_integral", integrand="x**2", lower="0", upper="3", claimed="8"),
    dict(id="f4", kind="limit", expr="sin(x)/x", point="0", claimed="0"),
    dict(id="f5", kind="limit", expr="x**2", point="oo", claimed="0"),
    dict(id="f6", kind="series", expr="exp(x)", point="0", order=4, claimed="1+x+x**2/2+x**3/3"),
    dict(id="f7", kind="ode", equation="diff(y(x),x,2)+y(x)", claimed="C1*sin(2*x)", function="y"),
    dict(id="f8", kind="identity", lhs="sqrt(x**2)", rhs="x"),
    dict(id="f9", kind="inequality", lhs="x**2", op=">", rhs="x", domain={"x": [0, 3]}),
    dict(id="f10", kind="ode", equation="diff(y(x),x)-y(x)", claimed="exp(x)", function="y",
         initial_conditions=[{"at": 0, "value": 2, "order": 0}]),
]


@pytest.mark.parametrize("claim", TRUE, ids=lambda c: c["id"])
def test_true_claims_are_verified_by_both_tiers(claim):
    r = v(claim)
    assert r["verdict"] == "verified", r
    assert r["symbolic"]["status"] == "proved" and r["numeric"]["status"] == "pass"
    assert r["numeric"]["n_valid"] >= 1 and r["numeric"]["digits"] == 50


@pytest.mark.parametrize("claim", FALSE, ids=lambda c: c["id"])
def test_false_claims_are_refuted_with_a_counterexample(claim):
    r = v(claim)
    assert r["verdict"] == "refuted", r
    assert r["numeric"]["counterexample"] is not None
    assert r["numeric"]["max_discrepancy"] is None or r["numeric"]["max_discrepancy"] > 1e-6


def test_residual_of_a_proved_claim_is_zero_and_of_a_refuted_one_is_not():
    assert v(TRUE[0])["symbolic"]["residual"] == "0"
    assert v(FALSE[0])["symbolic"]["residual"] != "0"


def test_derivative_discrepancy_is_at_the_50_digit_floor():
    assert v(TRUE[0])["numeric"]["max_discrepancy"] < 1e-45


# --- the trap cases ----------------------------------------------------------------------------------------------------------


def test_antiderivative_is_compared_by_differentiation_not_text():
    assert v(dict(id="a", kind="antiderivative", integrand="2*x", claimed="x**2 - 12345"))["verdict"] == "verified"
    assert v(dict(id="a", kind="antiderivative", integrand="1/(1+x**2)", claimed="atan(x)"))["verdict"] == "verified"


def test_log_antiderivative_of_one_over_x_on_negative_domain_is_refuted_by_domain():
    c = dict(id="d", kind="antiderivative", integrand="1/x", claimed="log(x)", domain={"x": [-5, -1]})
    r = v(c)
    assert r["verdict"] == "refuted" and r["numeric"]["status"] == "domain_violation"
    assert r["symbolic"]["status"] == "proved"      # the formal derivative matches: only the domain check refutes it
    assert "domain" in r["reason"]
    assert v(dict(c, claimed="log(Abs(x))"))["verdict"] == "verified"
    assert v(dict(c, domain={"x": [1, 5]}))["verdict"] == "verified"      # the same claim on x > 0 is fine


def test_without_a_stated_domain_a_non_real_point_is_skipped_not_a_violation():
    r = v(dict(id="d", kind="antiderivative", integrand="1/x", claimed="log(x)"))
    assert r["numeric"]["status"] != "domain_violation"
    assert r["verdict"] != "refuted"


@pytest.mark.parametrize("claim", [
    dict(id="u1", kind="derivative", expr="sin x", claimed="cos(x)"),
    dict(id="u2", kind="derivative", expr="2x", claimed="2"),
    dict(id="u3", kind="derivative", expr="e**x", claimed="e**x"),
    dict(id="u4", kind="derivative", expr="x**2", claimed=""),
    dict(id="u5", kind="derivative", expr="x**2"),
    dict(id="u6", kind="not_a_kind", expr="x", claimed="x"),
    dict(id="u7", kind="inequality", lhs="x", op="=", rhs="x"),
    dict(id="u8", kind="series", expr="exp(x)", point="0", order=99, claimed="1"),
    dict(id="u9", kind="limit", expr="x", point="0", direction="sideways", claimed="0"),
    dict(id="u10", kind="derivative", expr="x", claimed="1", domain={"x": [3, 1]}),
    dict(id="u11", kind="derivative", expr="x", claimed="1", domain={"x": ["a", 1]}),
    dict(id="u12", kind="derivative", var="sin", expr="x", claimed="1"),
    dict(id="u13", kind="derivative", expr="__import__('os').system('echo hi')", claimed="1"),
])
def test_unparseable_or_ambiguous_claims_are_unverifiable_and_run_no_tier(claim):
    r = v(claim)
    assert r["verdict"] == "unverifiable"
    assert r["symbolic"]["status"] == "not_run" and r["numeric"]["status"] == "not_run"


def test_a_claim_that_is_not_an_object_or_has_no_id_is_unverifiable():
    assert verify_claim("x**2", seed=1)["verdict"] == "unverifiable"
    assert verify_claim({"kind": "derivative", "expr": "x", "claimed": "1"}, seed=1)["verdict"] == "unverifiable"


def test_removable_singularity_is_skipped_never_counted():
    c = dict(id="s", kind="identity", lhs="sin(x)/x", rhs="1+(sin(x)-x)/x", domain={"x": [-1, 1]})
    r = v(c)
    assert r["verdict"] == "verified"
    assert r["numeric"]["n_skipped"] >= 1                                  # the midpoint 0
    assert all(float(p["at"]["x"]) != 0 for p in r["numeric"]["points"])
    assert v(dict(c, domain={"x": [0, 1]}))["verdict"] == "verified"       # the endpoint 0 is skipped too


def test_too_wide_or_unbounded_interval_is_inconclusive_not_a_pass():
    c = dict(id="w", kind="identity", lhs="sin(x)/x", rhs="1+(sin(x)-x)/x")
    for dom in ([-1e9, 1e9], ["-inf", "inf"], [0, 2e6]):
        r = v(dict(c, domain={"x": dom}))
        assert r["verdict"] == "inconclusive" and "domain_too_wide" in r["reason"], dom


def test_too_few_valid_points_is_inconclusive():
    r = v(dict(id="p", kind="identity", lhs="1/x", rhs="1/x", domain={"x": [0, 0]}))      # the only point is the pole
    assert r["verdict"] == "inconclusive" and "too_few_valid_points" in r["reason"]


def test_a_numeric_match_without_a_symbolic_proof_is_inconclusive():
    r = v(dict(id="e", kind="inequality", lhs="exp(x)", op=">=", rhs="1+x", domain={"x": [-3, 3]}))
    assert r["symbolic"]["status"] == "unproved" and r["numeric"]["status"] == "pass"
    assert r["verdict"] == "inconclusive"


def test_a_definite_integral_across_a_pole_is_inconclusive():
    r = v(dict(id="i", kind="definite_integral", integrand="1/x**2", lower="-1", upper="1", claimed="-2"))
    assert r["verdict"] == "inconclusive" and "interior_singularity" in r["reason"]


def test_ode_with_free_constants_carries_the_generality_note():
    assert "general solution" in v(TRUE[7])["numeric"]["note"]


def test_domain_assumptions_decide_sqrt_of_a_square():
    c = dict(id="q", kind="identity", lhs="sqrt(x**2)", rhs="x")
    assert v(dict(c, domain={"x": [-2, -1]}))["verdict"] == "refuted"
    assert v(dict(c, domain={"x": [0, 2]}))["verdict"] == "verified"


# --- determinism -------------------------------------------------------------------------------------------------------------


def test_same_seed_same_result_different_seed_different_points():
    c = TRUE[0]
    a, b = v(c, seed=7), v(c, seed=7)
    assert json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)
    assert [p["at"] for p in v(c, seed=8)["numeric"]["points"]] != [p["at"] for p in a["numeric"]["points"]]
    assert a["verdict"] == v(c, seed=8)["verdict"]


def test_points_stay_inside_the_domain():
    pts = v(TRUE[0], seed=3)["numeric"]["points"]
    assert pts and all(-3 <= float(p["at"]["x"]) <= 3 for p in pts)


# --- the verdict table --------------------------------------------------------------------------------------------------------


def test_decide_table():
    assert decide("proved", "pass")[0] == "verified"
    assert decide("unproved", "pass")[0] == "inconclusive"
    assert decide("proved", "fail")[0] == "inconclusive"
    assert decide("unproved", "fail")[0] == "refuted"
    assert decide("proved", "domain_violation")[0] == "refuted"
    assert decide("unproved", "domain_violation")[0] == "refuted"
    for s in ("proved", "unproved", "error", "not_run"):
        assert decide(s, "inconclusive")[0] == "inconclusive"
        assert decide(s, "not_run")[0] == "inconclusive"


def test_only_proved_and_pass_can_verify():
    syms = ("proved", "unproved", "error", "not_run")
    nums = ("pass", "fail", "domain_violation", "inconclusive", "not_run")
    for s, n in itertools.product(syms, nums):
        assert (decide(s, n)[0] == "verified") == (s == "proved" and n == "pass")


# --- the result and the consistency check ------------------------------------------------------------------------------------


def result():
    return verify_claims([TRUE[0], FALSE[0], dict(id="u", kind="derivative", expr="2x", claimed="2")], seed=7)


def test_result_shape_and_schema():
    import jsonschema
    r = result()
    schema = json.loads((PACK / "templates" / "math_verify_result.v1.schema.json").read_text(encoding="utf-8"))
    jsonschema.validate(json.loads(json.dumps(r)), schema)         # JSON-safe: no nan, inf or mpf
    assert (r["n_verified"], r["n_refuted"], r["n_unverifiable"], r["n_inconclusive"]) == (1, 1, 1, 0)
    assert r["method_used"] == "sympy+mpmath" and r["digits"] == 50


def test_verify_claims_rejects_bad_input():
    with pytest.raises(ValueError):
        verify_claims([], seed=1)
    with pytest.raises(ValueError):
        verify_claims("x", seed=1)
    with pytest.raises(ValueError):
        verify_claims([TRUE[0], dict(TRUE[0])], seed=1)            # duplicate ids


def test_consistency_check_passes_a_genuine_result_and_warns_on_undecided():
    assert check_verdicts_consistent(result())["status"] == "warn"           # one unverifiable claim
    clean = verify_claims([TRUE[0], FALSE[0]], seed=7)
    r = check_verdicts_consistent(clean)
    assert r["status"] == "pass" and r["check_id"] == "math.verdicts_consistent" and r["citation"]


def test_consistency_check_catches_an_edited_verdict_or_count():
    clean = verify_claims([TRUE[0], FALSE[0]], seed=7)
    forged = copy.deepcopy(clean)
    forged["claims"][1]["verdict"] = "verified"
    forged["n_verified"], forged["n_refuted"] = 2, 0
    r = check_verdicts_consistent(forged)
    assert r["status"] == "fail" and "f1" in r["message"]
    counts = copy.deepcopy(clean)
    counts["n_refuted"] = 0
    assert check_verdicts_consistent(counts)["status"] == "fail"
    ran = copy.deepcopy(result())
    ran["claims"][2]["numeric"]["status"] = "pass"
    assert check_verdicts_consistent(ran)["status"] == "fail"


def test_consistency_check_reports_malformed_input_as_error():
    assert check_verdicts_consistent({})["status"] == "error"
    assert check_verdicts_consistent(None)["status"] == "error"


def test_registry_entry_resolves():
    reg = yaml.safe_load((PACK / "checks" / "checks.yaml").read_text(encoding="utf-8"))
    module, func = reg["math.verdicts_consistent"]["entry"].split(":")
    assert module == "verify" and callable(getattr(verify, func))
