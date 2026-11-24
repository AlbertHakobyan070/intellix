"""Regression cases for the math.verify review defects (one test per defect, numbered as in the review)."""
from __future__ import annotations

import json
import re
import signal
import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))

import verify  # noqa: E402
from verify import check_verdicts_consistent, decide, verify_claim, verify_claims  # noqa: E402

PACK = Path(__file__).resolve().parents[1]
COOKBOOK = PACK.parents[1] / "cookbooks" / "math" / "derive_verify.md"


def v(c, **kw):
    return verify_claim(c, seed=7, **kw)


def idt(i, lhs, rhs, **kw):
    return {"id": i, "kind": "identity", "lhs": lhs, "rhs": rhs, **kw}


# 1 -- the guards the old cell lacked now live in the one engine
@pytest.mark.parametrize("claim,verdict", [
    (idt("i1", "sin(x)/x", "1 + (sin(x) - x)/x", domain={"x": [-1e9, 1e9]}), "inconclusive"),
    (idt("k7", "sin(x)**2 + cos(x)**2", "1"), "verified"),
    (idt("x1", "__import__('os').getcwd()", "1"), "unverifiable"),
    (idt("x2", "sqrt(x**2)", "x", domain={"x": [1, 2]}), "verified"),
    ({"id": "u3", "kind": "derivative", "expr": "e**x", "claimed": "e**x", "domain": {"x": [0, 1]}}, "unverifiable"),
])
def test_1_guards_of_the_reference(claim, verdict):
    assert v(claim)["verdict"] == verdict


# 2 -- the check re-judges and locks the claims
W1 = {"id": "w1", "kind": "derivative", "expr": "x**2*sin(x)", "claimed": "2*x*cos(x)", "domain": {"x": [-3, 3]}}


def forged_w1(claim):
    r = verify_claims([W1], seed=7)
    row = r["claims"][0]
    row.update(verdict="verified", claim=claim)
    row["symbolic"]["status"], row["numeric"]["status"], row["numeric"]["counterexample"] = "proved", "pass", None
    r.update(n_verified=1, n_refuted=0)
    return r


def test_2_rejudge_catches_a_forged_verdict_and_a_narrowed_domain():
    r = check_verdicts_consistent(forged_w1(W1), [W1])
    assert r["status"] == "fail" and "w1: recorded verified, re-judged refuted" in r["message"]
    narrow = {**W1, "domain": {"x": [0, 0.001]}}
    r = check_verdicts_consistent(forged_w1(narrow), [W1])
    assert r["status"] == "fail" and "w1: missing or changed after the plan gate" in r["message"]


def test_2_a_dropped_claim_and_a_dangling_revises_fail():
    res = verify_claims([W1, {**W1, "id": "w2", "revises": "nope"}], seed=7)
    assert "w2: revises nope" in check_verdicts_consistent(res)["message"]
    one = verify_claims([W1], seed=7)
    gone = check_verdicts_consistent(one, [W1, {**W1, "id": "w9"}])
    assert gone["status"] == "fail" and "w9: missing or changed" in gone["message"]
    assert check_verdicts_consistent(one, [W1])["status"] == "pass"


def test_2_registry_binds_the_approved_claims():
    assert 'claims: "$args.claims"' in (PACK / "checks" / "checks.yaml").read_text(encoding="utf-8")
    front = yaml.safe_load(COOKBOOK.read_text(encoding="utf-8").split("---")[1])
    entry = next(a for a in front["steps"][0]["acceptance"] if a["check"] == "math.verdicts_consistent")
    assert entry["args"]["claims"] == "$params.claims"           # the check reads the claims the plan gate froze


# 3 -- periodic poles no longer hang
@pytest.mark.parametrize("claim", [
    {"id": "p1", "kind": "derivative", "expr": "tan(x)", "claimed": "1/cos(x)**2", "domain": {"x": [-1, 1]}},
    idt("p2", "1/sin(x)", "csc(x)", domain={"x": [0.5, 3]}),
    {"id": "p3", "kind": "derivative", "expr": "tan(x)", "claimed": "1/cos(x)**2", "domain": {"x": [-900000, 0]}},
], ids=["p1", "p2", "p3"])
def test_3_periodic_poles_terminate_and_verify(claim):
    assert v(claim)["verdict"] == "verified"


# 4 -- an antiderivative with a jump
def test_4_jump_is_refuted_and_continuous_stays_verified():
    j1 = {"id": "j1", "kind": "antiderivative", "integrand": "1/(1+x**2)", "claimed": "-atan(1/x)", "domain": {"x": [-1, 1]}}
    r = v(j1)
    assert r["verdict"] == "refuted" and r["symbolic"]["status"] == "discontinuous"
    j2 = {"id": "j2", "kind": "antiderivative", "integrand": "1/(1+sin(x)**2)", "claimed": "atan(sqrt(2)*tan(x))/sqrt(2)",
          "domain": {"x": [0, 3]}}
    assert v(j2)["verdict"] == "refuted"
    assert v({**j1, "id": "j3", "domain": {"x": [0.5, 2]}})["verdict"] == "verified"
    assert decide("discontinuous", "pass")[0] == "refuted"


# 5 -- extra terms in a series claim
def test_5_series_extra_terms():
    s2 = {"id": "s2", "kind": "series", "expr": "exp(x)", "point": "0", "order": 3, "claimed": "1 + x + x**2/2 + 7*x**5"}
    assert v(s2)["verdict"] == "inconclusive"
    s3 = {"id": "s3", "kind": "series", "expr": "1/x + exp(x)", "point": "0", "order": 3, "claimed": "1/x + 1 + x + x**2/2"}
    assert v(s3)["verdict"] == "verified"


# 6, 7, 8 -- never raise, never judge what was not stated
def test_6_inequality_needs_a_domain():
    r = v({"id": "q1", "kind": "inequality", "lhs": "x**3 + 200", "op": ">", "rhs": "0"})
    assert r["verdict"] == "unverifiable" and "needs `domain`" in r["reason"]


def test_7_no_crash_and_limit_misjudgements():
    q2 = {"id": "q2", "kind": "inequality", "lhs": "pi", "op": ">", "rhs": "3", "domain": {"x": [0, 1]}}
    assert v(q2)["verdict"] == "verified"
    l1 = {"id": "l1", "kind": "limit", "expr": "(x**2 - a**2)/(x - a)", "point": "a", "claimed": "2*a"}
    assert v(l1)["verdict"] == "unverifiable"
    assert v({"id": "l2", "kind": "limit", "expr": "x", "point": "0", "claimed": "x"})["verdict"] == "unverifiable"


def test_8_domain_for_a_foreign_variable_is_unverifiable():
    r = v(idt("t1", "sqrt(x**2)", "x", domain={"X": [1, 2]}))
    assert r["verdict"] == "unverifiable" and "not variables of the claim" in r["reason"]


# 9 -- result.json records what is needed to re-judge
def test_9_result_records_seed_n_points_and_versions():
    import mpmath
    import sympy
    r = verify_claims([W1], seed=7, n_points=9)
    assert (r["seed"], r["n_points"], r["sympy_version"], r["mpmath_version"]) == ("7", 9, sympy.__version__, mpmath.__version__)
    assert check_verdicts_consistent(r, [W1])["status"] == "pass"


# 10 -- the report template forces the limitations
def test_10_report_template_has_the_limitations():
    t = (PACK / "templates" / "derivation_report.md").read_text(encoding="utf-8")
    for needle in ("Unit of analysis:", "{{seed}}", "{{n_points}}", "{{sympy_version}}", "{{n_skipped}}", "NOT stated"):
        assert needle in t, needle


# 11 -- a per-claim deadline
def test_11_a_timeout_is_inconclusive_with_a_named_reason(monkeypatch):
    def slow(b):
        raise verify._Timeout

    monkeypatch.setattr(verify, "_symbolic", slow)
    r = v(W1)
    assert (r["verdict"], r["symbolic"]["status"], r["numeric"]["status"]) == ("refuted", "timeout", "fail")
    assert decide("timeout", "pass")[0] == "inconclusive" and decide("timeout", "fail")[0] == "refuted"
    res = {"seed": "7", "claim_timeout_s": 20, "n_points": 12, "claims": [r], "n_verified": 0, "n_refuted": 1,
           "n_unverifiable": 0, "n_inconclusive": 0}
    assert check_verdicts_consistent(res)["status"] == "pass"
    r2 = {**r, "verdict": "inconclusive"}
    res2 = {**res, "claims": [r2], "n_refuted": 0, "n_inconclusive": 1}
    assert check_verdicts_consistent(res2)["status"] == "fail"


@pytest.mark.skipif(not hasattr(signal, "SIGALRM"), reason="the deadline needs signal.alarm (Linux kernel)")
def test_11_the_alarm_really_interrupts_sympy():
    slow = {"id": "k3", "kind": "definite_integral", "integrand": "exp(-x**2)*log(1+x**4)", "lower": "0", "upper": "1",
            "claimed": "1"}
    r = verify_claims([W1, slow], seed=7, timeout_s=2)
    assert r["claims"][0]["verdict"] == "refuted" and r["claims"][1]["verdict"] in ("inconclusive", "refuted")


# 12 -- large finite values are numbers; n_points minimum
def test_12_large_scale_identity_is_verified():
    assert v(idt("h1", "exp(2*x)", "exp(x)**2", domain={"x": [40, 50]}))["verdict"] == "verified"


def test_12_cookbook_n_points_minimum_and_timeout_fit_the_step_budget():
    text = COOKBOOK.read_text(encoding="utf-8")
    front = yaml.safe_load(text.split("---")[1])
    assert front["params"]["n_points"]["min"] == 5
    assert front["steps"][0]["budget"]["sandbox_cpu_s"] == 200 and "`timeout_s` 200" in text


def test_schema_enums_name_the_new_statuses():
    s = json.loads((PACK / "templates" / "math_verify_result.v1.schema.json").read_text(encoding="utf-8"))
    enum = s["properties"]["claims"]["items"]["properties"]["symbolic"]["properties"]["status"]["enum"]
    assert {"discontinuous", "timeout"} <= set(enum)


# --- review 2 (numbered from 13) -----------------------------------------------------------------------------------------------

WD = {"id": "wd", "kind": "derivative", "expr": "x**2*sin(x)", "claimed": "2*x*cos(x)", "domain": {"x": [-3, 3]}}


def test_13_a_decimal_bound_is_parsed_at_50_digits():
    b1 = v(idt("b1", "sqrt(Abs(10*x-3))", "sqrt(10*x-3)", domain={"x": [0.3, 1]}))
    assert b1["verdict"] != "refuted"
    b2 = v({"id": "b2", "kind": "inequality", "lhs": "x", "op": ">=", "rhs": "3/10", "domain": {"x": [0.3, 1]}})
    assert b2["verdict"] == "verified"


@pytest.mark.parametrize("claim", [
    {"id": "d1", "kind": "derivative", "expr": "x**2*sin(x)", "claimed": "diff(x**2*sin(x), x)", "domain": {"x": [-3, 3]}},
    idt("d2", "diff(sin(x),x)", "cos(x)"),
])
def test_14_diff_is_not_a_closed_form(claim):
    assert v(claim)["verdict"] == "unverifiable"


def test_15_a_jump_is_found_without_a_stated_domain_but_a_complex_stretch_is_not_one():
    j1 = v({"id": "j1", "kind": "antiderivative", "integrand": "1/(1+x**2)", "claimed": "-atan(1/x)"})
    assert (j1["verdict"], j1["symbolic"]["status"]) == ("refuted", "discontinuous")
    k1 = {"id": "k1", "kind": "antiderivative", "integrand": "2*x*exp(x**2)", "claimed": "exp(x**2)"}
    assert v(k1)["verdict"] == "verified"


def test_16_a_parameter_domain_is_honoured_and_a_domain_on_the_integration_variable_is_refused():
    c = {"id": "i1", "kind": "definite_integral", "integrand": "exp(-a*x)", "lower": "0", "upper": "oo", "claimed": "1/a"}
    assert v({**c, "domain": {"a": [1, 3]}})["verdict"] == "verified"
    assert v({**c, "domain": {"x": [0, 1]}})["verdict"] == "unverifiable"


@pytest.mark.parametrize("claim", [
    {"id": "o1", "kind": "ode", "equation": "diff(y(x),x) - y(x)", "claimed": "y(x)", "function": "y"},
    {"id": "o2", "kind": "ode", "equation": "diff(y(x),x) - y(x)", "claimed": "exp(x)", "function": "sin"},
    {"id": "s1", "kind": "series", "expr": "1/(1+x)", "point": "oo", "order": 3, "claimed": "1/x - 1/x**2"},
])
def test_17_no_crash_on_an_unknown_function_in_claimed_a_bad_function_name_or_a_series_at_infinity(claim):
    r = verify_claims([claim, WD], seed=7)                                   # the other claim must survive
    assert [c["verdict"] for c in r["claims"]] == ["unverifiable", "refuted"]
    assert check_verdicts_consistent(r, [claim, WD])["status"] in ("pass", "warn")


def test_18_a_timeout_keeps_a_counterexample_and_a_forged_downgrade_fails(monkeypatch):
    def boom(*a, **k):
        raise verify._Timeout

    monkeypatch.setattr(verify, "_symbolic", boom)
    r = verify_claims([WD], seed=7)
    assert (r["claims"][0]["verdict"], r["claims"][0]["numeric"]["status"]) == ("refuted", "fail")
    forged = {**r, "claims": [{**r["claims"][0], "verdict": "inconclusive"}], "n_refuted": 0, "n_inconclusive": 1}
    assert check_verdicts_consistent(forged, [WD])["status"] == "fail"


def test_19_the_plan_locks_claims_and_n_points():
    front = yaml.safe_load(COOKBOOK.read_text(encoding="utf-8").split("---")[1])
    assert front["params"]["claims"]["required"] is True
    reg = yaml.safe_load((PACK / "checks" / "checks.yaml").read_text(encoding="utf-8"))
    assert reg["math.verdicts_consistent"]["binds"]["n_points"] == "$args.n_points"
    entry = next(a for a in front["steps"][0]["acceptance"] if a["check"] == "math.verdicts_consistent")
    assert entry["args"]["n_points"] == "$params.n_points"       # the check reads the n_points the plan gate froze
    r = verify_claims([WD], seed=7, n_points=5)
    assert check_verdicts_consistent(r, [WD], 12)["status"] == "fail"
    assert check_verdicts_consistent(r, [WD], 5)["status"] == "pass"
    assert "Re-judged on the host" in (PACK / "templates" / "derivation_report.md").read_text(encoding="utf-8")


@pytest.mark.parametrize("claim,verdict", [
    (idt("g1", "x or 1", "x"), "unverifiable"),
    (idt("g2", "1 if x else 2", "1"), "unverifiable"),
    ({"id": "a1", "kind": "antiderivative", "integrand": "1/x", "claimed": "ln(abs(x))", "domain": {"x": [-5, -1]}}, "verified"),
])
def test_20_keywords_are_refused_and_abs_is_allowed(claim, verdict):
    assert v(claim)["verdict"] == verdict


def test_21_ode_initial_conditions_are_parsed_alike_in_both_tiers():
    o = {"id": "o3", "kind": "ode", "equation": "diff(y(x),x,2) + y(x)", "claimed": "sin(x)", "function": "y"}
    assert v({**o, "initial_conditions": [{"at": "pi", "value": "0"}]})["verdict"] == "verified"
    assert v({**o, "initial_conditions": [{"at": "pi/2", "value": "1"}]})["verdict"] == "verified"
    assert v({**o, "initial_conditions": [{"at": "pi/2", "value": "0"}]})["verdict"] == "refuted"


# --- Revision 16 -------------------------------------------------------------------------------------------------------------


def test_22_huge_integers_are_refused_fast_and_never_raise():
    import time
    t = time.time()
    with pytest.raises(verify.Unparseable):
        verify.parse("7**7**9")
    assert time.time() - t < 1
    r = verify_claims([idt("b1", "10**5000*x", "x*10**5000")], seed=7)
    assert r["claims"][0]["verdict"] == "unverifiable"
    for bad in ("10**5000", "x**1001", "2**(10**6)"):
        with pytest.raises(verify.Unparseable):
            verify.parse(bad)
    assert verify.parse("x**1000") is not None


def test_23_verdict_docstring_has_the_timeout_rows():
    doc = verify.__doc__
    assert "timeout" in doc and "not run                inconclusive (symbolic_timeout)" not in doc
    assert re.search(r"timeout[^\n]*\s+fail\s+refuted", doc)
    assert re.search(r"timeout[^\n]*\s+pass or inconclusive\s+inconclusive", doc)
    assert decide("timeout", "fail")[0] == "refuted" and decide("timeout", "pass")[0] == "inconclusive"


def test_24_rejudge_has_a_wall_clock_limit(monkeypatch):
    """A re-judge that outlives its limit is a recorded problem, not a stall (fork children inherit the patched function)."""
    import multiprocessing
    import time
    if "fork" not in multiprocessing.get_all_start_methods():
        pytest.skip("the slow-judge patch reaches the child only under fork")
    r = verify_claims([idt("k7", "sin(x)**2 + cos(x)**2", "1")], seed=7)
    monkeypatch.setattr(verify, "CLAIM_TIMEOUT_S", 0.5)
    monkeypatch.setattr(verify, "verify_claim", lambda *a, **k: time.sleep(60))
    t = time.time()
    out = check_verdicts_consistent(r, [r["claims"][0]["claim"]], 12)
    assert time.time() - t < 15 and out["status"] == "fail" and "re-judge timeout" in out["message"]


def test_25_the_step_seed_is_bound_when_given():
    r = verify_claims([idt("k7", "sin(x)**2 + cos(x)**2", "1")], seed=7)
    ok = check_verdicts_consistent(r, [r["claims"][0]["claim"]], 12, seed=7)
    assert ok["status"] == "pass"
    bad = check_verdicts_consistent(r, [r["claims"][0]["claim"]], 12, seed=8)
    assert bad["status"] == "fail" and "seed differs" in bad["message"]


def test_26_parameter_domains_reach_limit_series_ode_and_the_pole_guard():
    a = {"a": [-2, -1]}
    lim = {"kind": "limit", "expr": "exp(-a*x)", "point": "oo", "claimed": "oo"}
    assert v({"id": "L1", **lim, "domain": a})["verdict"] == "verified"
    assert v({"id": "L3", **lim, "domain": {"x": [1, 2]}})["verdict"] == "unverifiable"
    o = {"id": "O2", "kind": "ode", "equation": "diff(y(x), x, 2) - k*y(x)", "function": "y", "claimed": "exp(sqrt(k)*x)",
         "domain": {"k": [1, 2]}}
    assert v(o)["verdict"] == "verified"
    d = {"id": "D1", "kind": "definite_integral", "integrand": "1/(x-a)**2", "lower": "-1", "upper": "1",
         "claimed": "-1/(1-a) - 1/(1+a)", "domain": {"a": ["-0.5", "0.5"]}}
    assert v(d)["numeric"]["reason"].startswith("interior_singularity")


def test_27_a_strict_inequality_is_not_refuted_by_a_tie():
    c = {"id": "I2", "kind": "inequality", "lhs": "x*y", "op": ">", "rhs": "0", "domain": {"x": ["1e-15", 1], "y": ["1e-15", 1]}}
    assert v(c)["verdict"] != "refuted"
    assert v({**c, "id": "I4", "op": "<"})["verdict"] == "refuted"      # a real counterexample still refutes


# --- Revision 16, round 2 ----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("bad", ["(10**1000)**5*x", "((2**1000)**1000)**1000", "10**1000", "((2**1000)**1000)**1000*x"])
def test_28_a_value_built_from_small_pieces_is_refused_fast(bad):
    import time
    t = time.time()
    with pytest.raises(verify.Unparseable, match="numbers_too_large"):
        verify.parse(bad)
    assert time.time() - t < 1
    r = verify_claims([idt("b3", bad, "x")], seed=7)
    assert r["claims"][0]["verdict"] == "unverifiable"
    for ok in ("10**900*x", "x**2*sin(x)", "2**I", "(1+x)**10", "sqrt(2)**3", "x**(-3)"):
        verify.parse(ok)


def test_28_a_parse_that_outlives_the_deadline_is_unverifiable_with_a_named_reason(monkeypatch):
    if not verify._alarm_ok():
        pytest.skip("signal.alarm is not available on this host")
    import time
    monkeypatch.setattr(verify, "_build", lambda claim: time.sleep(30))
    r = verify_claim(idt("t1", "x", "x"), seed=7, timeout_s=1)
    assert r["verdict"] == "unverifiable" and "parse_timeout" in r["reason"]


@pytest.mark.parametrize("claim", [
    {"id": "T1", "kind": "inequality", "lhs": "x**2", "op": ">", "rhs": "0", "domain": {"x": [-1, 1]}},
    {"id": "T2", "kind": "inequality", "lhs": "-x**2", "op": "<", "rhs": "0", "domain": {"x": [-1, 1]}},
])
def test_29_an_exact_tie_at_a_sampled_point_refutes_a_strict_inequality(claim):
    r = v(claim)
    assert r["verdict"] == "refuted" and r["numeric"]["counterexample"] is not None


def test_30_statedness_is_per_variable():
    # a domain for the parameter k only: x is sampled on the default window and its non-real values are skipped, not a violation
    c = {"id": "P1", "kind": "identity", "lhs": "sqrt(x)*k", "rhs": "k*sqrt(x)", "domain": {"k": [1, 2]}}
    r = v(c)
    assert r["domain_stated"] is False and r["domain_unstated"] == ["x"]
    assert r["numeric"]["status"] != "domain_violation" and r["verdict"] != "refuted"
    # x is not made real by a domain stated for k only
    sym = verify._build(c)["exprs"][0]
    assert {s.name: s.is_real for s in sym.free_symbols}["x"] is None
    full = v({**c, "id": "P2", "domain": {"k": [1, 2], "x": [0, 4]}})
    assert full["domain_stated"] is True and full["domain_unstated"] == []
    assert "domain_unstated" in (PACK / "templates" / "derivation_report.md").read_text(encoding="utf-8")


def _rows_for(path_stem):
    g = yaml.safe_load((PACK.parents[1] / "cookbooks" / "math" / "goldens" / f"{path_stem}.yaml").read_text(encoding="utf-8"))
    return g["params"]["claims"]


def test_31_a_forged_timeout_cannot_downgrade_a_refutation():
    j1 = next(c for c in _rows_for("trap_antiderivative_jump") if c["id"] == "j1")
    r = verify_claims([j1], seed=7)
    row = r["claims"][0]
    assert row["verdict"] == "refuted" and row["symbolic"]["status"] == "discontinuous"
    forged_row = {**row, "verdict": "inconclusive", "symbolic": {"status": "timeout", "residual": None},
                  "numeric": {**row["numeric"], "status": "pass", "counterexample": None}}
    forged = {**r, "claims": [forged_row], "n_refuted": 0, "n_inconclusive": 1, "claim_timeout_s": None}
    out = check_verdicts_consistent(forged, [j1], 12)
    assert out["status"] == "fail" and "no deadline" in out["message"]
    forged["claim_timeout_s"] = 20
    out = check_verdicts_consistent(forged, [j1], 12)
    assert out["status"] == "fail" and "the host refutes it" in out["message"]


def test_32_the_registry_binds_the_step_seed():
    reg = yaml.safe_load((PACK / "checks" / "checks.yaml").read_text(encoding="utf-8"))
    assert reg["math.verdicts_consistent"]["binds"]["seed"] == "$run.seed"


def test_33_a_rejudge_child_that_dies_is_a_recorded_problem_not_a_raise(monkeypatch):
    import multiprocessing

    class DeadProc:
        exitcode = 137

        def __init__(self, *a, **k): ...
        def start(self): ...
        def terminate(self): ...
        def join(self, t=None): ...

    class Ctx:
        Process = DeadProc

        def Pipe(self, duplex=False):    # noqa: N802
            return multiprocessing.Pipe(duplex=False)

    monkeypatch.setattr(multiprocessing, "get_context", lambda *a: Ctx())
    assert verify._rejudge({"id": "a"}, 7, 12) == ("error", "the re-judge process died (exit 137)")
    r = verify_claims([idt("k7", "sin(x)**2 + cos(x)**2", "1")], seed=7)
    out = check_verdicts_consistent(r, [r["claims"][0]["claim"]], 12)
    assert out["status"] == "fail" and "re-judge error" in out["message"]


# round 3 -- partly stated domains, an empty inequality domain, literal exponents, the numeric deadline, tie sign
_NONREAL_ID = {"id": "o1", "kind": "identity", "lhs": "C*sqrt(-1-x**2)", "rhs": "sqrt(-1-x**2)*C", "domain": {"x": [0, 1]}}
_NONREAL_ODE = {"id": "i1", "kind": "ode", "equation": "diff(y(x), x) - I*k", "function": "y", "claimed": "I*k*x",
                "domain": {"k": [1, 2]}}


@pytest.mark.parametrize("claim", [_NONREAL_ID, _NONREAL_ODE])
def test_34_a_partly_stated_domain_never_lets_complex_agreement_verify(claim):
    assert v(claim)["verdict"] != "verified"
    assert v(claim)["numeric"]["status"] != "pass"


def test_34b_stating_the_other_domain_still_refutes():
    c = {"id": "o2", "kind": "identity", "lhs": "x", "rhs": "x + I*C", "domain": {"x": [0, 1]}}
    assert v(c)["numeric"]["status"] == "inconclusive"          # partly stated: a non-real point is skipped
    r = v({**c, "domain": {"x": [0, 1], "C": [1, 2]}})
    assert r["verdict"] == "refuted" and r["numeric"]["status"] == "domain_violation"


@pytest.mark.parametrize("dom", [None, {}])
def test_35_an_inequality_needs_a_domain_not_just_the_key(dom):
    r = v({"id": "q2", "kind": "inequality", "lhs": "x**3 + 200", "op": ">", "rhs": "0", "domain": dom})
    assert r["verdict"] == "unverifiable"


def test_36_a_big_decimal_exponent_is_refused_on_the_text_in_no_time():
    import time
    t = time.time()
    for bad in ("1e200000000*x", "2.5E99999999999+x"):
        with pytest.raises(verify.Unparseable, match="numbers_too_large"):
            verify.parse(bad)
    assert time.time() - t < 1
    for ok in ("1.5e3*x", "x2e5000 + 1", "ab12e1000"):
        verify.parse(ok)


def test_37_the_numeric_tier_runs_under_the_deadline(monkeypatch):
    if not verify._alarm_ok():
        pytest.skip("signal.alarm is not available on this host")
    import time
    monkeypatch.setattr(verify, "_numeric", lambda *a, **k: time.sleep(30))
    r = verify_claim(idt("t2", "x", "x"), seed=7, timeout_s=1)
    assert r["verdict"] == "inconclusive" and "numeric_timeout" in r["reason"]


def test_38_a_tie_inside_the_margin_is_decided_from_the_exact_sign():
    # x**2 + 1e-30 > 0 is true; x**2 - 1e-30 > 0 is false at x = 0 sampled points near zero by a gap below the margin
    c = {"id": "G1", "kind": "inequality", "lhs": "x**2 - 1/10**30", "op": ">", "rhs": "0", "domain": {"x": [0, "1e-20"]}}
    r = v(c)
    assert r["verdict"] == "refuted" and r["numeric"]["counterexample"] is not None


# round 4 (M4b Revision 16) -- underscore exponents, claimed-side realness, numeric_timeout check branch, claim cap, var default
def test_39_underscore_digit_separators_in_an_exponent_are_refused_on_the_text():
    import time
    t = time.time()
    for bad in ("1e20_000_000*x", "1e5_000*x", "1.5E1_0_000+x"):
        with pytest.raises(verify.Unparseable, match="numeric literal's exponent"):
            verify.parse(bad)
    assert time.time() - t < 1
    for ok in ("1e9_0*x", "1.5e3*x", "x1_2e5000 + 1", "ab12e1000"):
        verify.parse(ok)
    with pytest.raises(verify.Unparseable):          # a trailing underscore is a parse error, never a ValueError
        verify.parse("1e5_*x")


def test_40_a_non_real_claimed_antiderivative_is_skipped_on_a_partly_stated_domain():
    c = {"id": "a1", "kind": "antiderivative", "integrand": "k/x", "claimed": "k*log(x)", "domain": {"x": [-2, -1]}}
    r = v(c)
    assert r["verdict"] == "inconclusive" and r["numeric"]["status"] == "inconclusive"
    assert v({**c, "domain": {"x": [-2, -1], "k": [1, 2]}})["verdict"] == "refuted"      # fully stated: still refuted
    assert v({**c, "claimed": "k*log(abs(x))"})["verdict"] == "verified"


def test_41_a_numeric_timeout_row_is_checked_with_its_own_branch(monkeypatch):
    r = verify_claims([idt("t1", "x", "x")], seed=7)
    row = r["claims"][0]
    row["numeric"] = {"status": "inconclusive", "reason": "numeric_timeout: the numeric tier outlived 20 s"}
    row["verdict"] = "inconclusive"
    r["n_verified"], r["n_inconclusive"], r["claim_timeout_s"] = 0, 1, 20
    calls = []
    monkeypatch.setattr(verify, "_rejudge", lambda *a, **k: calls.append(a) or ("timeout", "the re-judge exceeded 40 s"))
    assert check_verdicts_consistent(r)["status"] == "warn"
    monkeypatch.setattr(verify, "_rejudge", lambda *a, **k: ("ok", "refuted"))
    out = check_verdicts_consistent(r)
    assert out["status"] == "fail" and "host refutes" in out["message"]
    monkeypatch.setattr(verify, "_rejudge", lambda *a, **k: ("ok", "verified"))
    assert check_verdicts_consistent(r)["status"] == "warn"
    r["claim_timeout_s"] = None
    out = check_verdicts_consistent(r)
    assert out["status"] == "fail" and "no deadline" in out["message"]


def test_42_the_number_of_claims_is_bounded_and_the_budget_shrinks_the_deadline():
    many = [idt(f"c{i}", "x", "x") for i in range(verify.MAX_CLAIMS + 1)]
    with pytest.raises(ValueError, match="at most"):
        verify_claims(many, seed=7)
    ok = verify_claims(many[:verify.MAX_CLAIMS], seed=7, budget_s=180)
    if verify._alarm_ok():
        assert ok["claim_timeout_s"] * 3 * ok["n_claims"] <= 180
    schema = json.loads((PACK / "templates" / "math_verify_result.v1.schema.json").read_text(encoding="utf-8"))
    assert schema["properties"]["claims"]["maxItems"] == verify.MAX_CLAIMS


def test_43_the_default_var_counts_only_when_it_appears():
    r = v({"id": "q4", "kind": "inequality", "lhs": "y**2", "op": ">=", "rhs": "0", "domain": {"y": [-1, 1]}})
    assert r["verdict"] == "unverifiable" and "set `var`" in r["reason"]
    assert v({"id": "q5", "kind": "inequality", "lhs": "y**2", "op": ">=", "rhs": "0", "var": "y",
              "domain": {"y": [-1, 1]}})["verdict"] == "verified"


# round 2 of M4b Revision 16 -- parameterised jump, exp towers, parse_timeout branch, default var in an identity
@pytest.mark.parametrize("dom", [{"x": [-1, 1], "k": [1, 2]}, {"x": [-1, 1]}, None])
def test_44_a_parameter_does_not_hide_a_jump_in_the_claimed_antiderivative(dom):
    c = {"id": "jk", "kind": "antiderivative", "integrand": "k/(1+x**2)", "claimed": "-k*atan(1/x)"}
    if dom:
        c["domain"] = dom
    assert v(c)["verdict"] == "refuted"
    ok = {"id": "ok", "kind": "antiderivative", "integrand": "k/(1+x**2)", "claimed": "k*atan(x)",
          "domain": {"x": [-1, 1], "k": [1, 2]}}
    assert v(ok)["verdict"] == "verified"


def test_45_exp_of_a_huge_constant_is_refused_by_name_never_raised():
    import time
    t = time.time()
    for bad in ("exp(-exp(10**900))*x", "exp(exp(exp(exp(3))))*x", "exp(exp(1000))*x", "sinh(10**5)*x"):
        r = v(idt("z1", bad, bad))
        assert r["verdict"] == "unverifiable" and "numbers_too_large" in r["reason"], (bad, r["reason"])
    assert time.time() - t < 5
    verify.parse("exp(9000)*x")
    verify.parse("exp(-x**2)*exp(20)")


def test_45b_an_overflow_inside_sympy_is_unproved_not_a_crash(monkeypatch):
    monkeypatch.setattr(verify.sympy, "diff", lambda *a, **k: (_ for _ in ()).throw(OverflowError("int too large")))
    r = v({"id": "d1", "kind": "derivative", "expr": "x**2", "claimed": "2*x"})
    assert r["symbolic"]["status"] == "unproved" and r["verdict"] != "verified"


def test_46_a_parse_timeout_row_is_checked_with_its_own_branch(monkeypatch):
    r = verify_claims([idt("t1", "x", "x")], seed=7)
    row = r["claims"][0]
    row.update(verdict="unverifiable", reason="unparseable: parse_timeout", symbolic={"status": "not_run", "residual": None},
               numeric={"status": "not_run"})
    r["n_verified"], r["n_unverifiable"], r["claim_timeout_s"] = 0, 1, 7
    monkeypatch.setattr(verify, "_rejudge", lambda *a, **k: ("ok", "verified"))
    assert check_verdicts_consistent(r)["status"] == "warn"           # a host that finishes is not a punishment
    monkeypatch.setattr(verify, "_rejudge", lambda *a, **k: ("ok", "refuted"))
    out = check_verdicts_consistent(r)
    assert out["status"] == "fail" and "host refutes" in out["message"]
    monkeypatch.setattr(verify, "_rejudge", lambda *a, **k: ("ok", "verified"))
    r["claim_timeout_s"] = None
    out = check_verdicts_consistent(r)
    assert out["status"] == "fail" and "no deadline" in out["message"]


def test_47_an_identity_in_y_with_a_domain_for_y_is_fully_stated():
    r = v(idt("i1", "sqrt(y**2)", "y", domain={"y": [-2, 2]}))
    assert r["domain_stated"] is True and r["domain_unstated"] == [] and r["verdict"] == "refuted"


# round 3 of M4b Revision 16 -- an evaluation that runs out of memory is inconclusive, never a crash
def test_48_a_memory_error_in_a_tier_is_inconclusive_not_a_crash(monkeypatch):
    bad = idt("bad", "exp(exp(exp(x)))", "exp(exp(exp(x)))+1", domain={"x": [28, 29]})      # mpf_exp wants about 2**41 bits
    good = idt("good", "x", "x")
    r = verify_claims([good, bad], seed=7)
    rows = {c["id"]: c for c in r["claims"]}
    assert rows["good"]["verdict"] == "verified"
    assert rows["bad"]["verdict"] == "inconclusive" and rows["bad"]["numeric"]["reason"].startswith("numeric_resource")
    assert check_verdicts_consistent(r)["status"] in ("pass", "warn")
    # deterministic: a MemoryError from either tier
    monkeypatch.setattr(verify, "_numeric", lambda *a, **k: (_ for _ in ()).throw(MemoryError()))
    r = verify_claims([good], seed=7)
    assert r["claims"][0]["verdict"] == "inconclusive" and r["claims"][0]["numeric"]["reason"].startswith("numeric_resource")
    monkeypatch.setattr(verify, "_symbolic", lambda *a, **k: (_ for _ in ()).throw(MemoryError()))
    assert verify_claims([good], seed=7)["claims"][0]["symbolic"]["status"] == "unproved"


def test_49_a_huge_domain_bound_is_refused_by_name_never_built():
    import time
    t = time.time()
    for hi in ("1e999999999999", 10**16, "-1e999999999999", 1e300):
        lo, up = (hi, 1) if isinstance(hi, str) and hi.startswith("-") else (0, hi)
        r = v({"id": "m1", "kind": "identity", "lhs": "sin(x)/x", "rhs": "1 + (sin(x) - x)/x", "domain": {"x": [lo, up]}})
        assert r["verdict"] == "unverifiable" and "domain_bound_too_large" in r["reason"], (hi, r["reason"])
    assert time.time() - t < 5
    ok = {"id": "m2", "kind": "identity", "lhs": "x+1", "rhs": "1+x", "domain": {"x": [0, 10**15]}}
    assert v(ok)["verdict"] != "unverifiable"
