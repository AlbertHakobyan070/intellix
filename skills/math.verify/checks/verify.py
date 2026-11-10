"""``math.verify`` -- pure functions that JUDGE a derivation; they never write one (sympy + mpmath only, no I/O).

``verify_claims(claims, *, seed, ...)`` returns the ``result.json`` of the ``math.derive_verify`` cookbook:
per claim a verdict ``verified | refuted | unverifiable | inconclusive``, the symbolic residual and the numeric tier.

Two independent tiers (docs/COOKBOOKS.md section 6.2: no I/O, no network, no LLM; a later M5 ``math.verify`` tool reuses this):

* **Symbolic (engine A, sympy).** The claim is parsed with a closed grammar (``parse``) and re-derived or its claimed
  difference is simplified: ``diff(f) - claimed`` (derivative), ``diff(F) - f`` (antiderivative: results are compared by
  differentiating, never by text, so ``F + C`` passes), ``integrate(f) - claimed``, ``limit``, ``series``, the ODE residual
  after substituting the claimed solution back, ``lhs - rhs`` (identity) or the solution set of an inequality.
* **Numeric (mpmath, 50 digits).** Both sides are evaluated at seeded points inside the stated domain and away from
  singularities (a point where either side is not finite, or within ``POLE_GUARD`` of a real pole, is skipped, never
  counted). The derivative and the integral are taken numerically (``mpmath.diff``, ``mpmath.quad``), not read from sympy.

Verdict rule (the only place it is decided; ``check_verdicts_consistent`` recomputes it from the recorded tiers):

====================================  =====================  ========================================
symbolic                              numeric                verdict
====================================  =====================  ========================================
parse failure / unknown kind          not run                unverifiable
any                                   domain_violation       refuted (the claim is not real-valued on its domain)
discontinuous (F jumps where f is continuous)  any            refuted (not an antiderivative on the interval)
timeout (a claim's deadline)          fail                   refuted (counterexample recorded)
timeout (a claim's deadline)          pass or inconclusive   inconclusive (symbolic_timeout)
unproved                              fail                   refuted, with a counterexample point
proved                                fail                   inconclusive (engines disagree; never a pass)
proved                                pass                   verified
unproved                              pass                   inconclusive (no counterexample is not a proof)
any                                   inconclusive           inconclusive (too few valid points, domain too wide)
any                                   inconclusive (numeric_resource)  inconclusive (an evaluation ran out of memory)
any                                   inconclusive (numeric_timeout)  inconclusive (the numeric tier outlived the claim deadline)
====================================  =====================  ========================================

Within the tolerance, the numeric tier evaluates ``lhs - rhs`` exactly at the rationalised sampled point. When sympy decides its
sign, that sign decides the point for every op: an exact tie refutes ``<`` and ``>``, and a wrong-signed gap below the tolerance
refutes any op. When sympy cannot decide, a gap within the tolerance is never a counterexample.

A stated ``domain`` also sets sympy's symbol assumptions (positive / negative / real), so ``sqrt(x**2) == x`` is proved on
``[1, 2]`` and refuted on ``[-2, 2]``. A point sample can refute; only the symbolic tier can prove.
"""
from __future__ import annotations

import contextlib
import keyword
import math
import random
import re
import signal
import threading
from typing import Any

import mpmath
import sympy
from sympy.calculus.util import continuous_domain
from sympy.parsing.sympy_parser import auto_number, auto_symbol, convert_xor, parse_expr, rationalize

__all__ = ["Unparseable", "parse", "verify_claim", "verify_claims", "check_verdicts_consistent", "decide", "KINDS", "DIGITS"]

CHECK_ID = "math.verdicts_consistent"
CITATION = ("Meurer et al. 2017 PeerJ CS 3:e103 (SymPy); mpmath 1.3 documentation (arbitrary-precision evaluation, "
            "diff, quad); Davenport, Siret & Tournier 1988 (zero-equivalence is undecidable in general, so a "
            "symbolic 'unsimplified' is not a refutation); Goldberg 1991 ACM CSUR 23:5 (why equality needs a tolerance)")
DIGITS = 50
KINDS = ("derivative", "antiderivative", "definite_integral", "limit", "series", "ode", "identity", "inequality")
TOL = mpmath.mpf(10) ** -25          # relative; 50 working digits leave 25 digits of margin for diff, quad and cancellation
LIMIT_TOL = mpmath.mpf(10) ** -6     # a limit is approached, never reached: h is 1e-9 to 1e-12 (or |x| 1e12 to 1e16)
POLE_GUARD = mpmath.mpf(10) ** -6    # a sampled point this close (relative) to a real pole is skipped
MAX_CLAIMS = 8                      # 3 phases (parse, symbolic, numeric) x 20 s x 8 = 480 s; budget_s shrinks the deadline to fit
CLAIM_TIMEOUT_S = 20                 # per-claim deadline for the symbolic tier (kernel is Linux: signal.alarm)
EDGE = mpmath.mpf(10) ** -30
MAX_BOUND = 10**15                   # finite domain bounds above this are refused (_poles builds a Rational)
MAX_SPAN = 1e6                       # a stated interval wider than this cannot be sampled representatively
DEFAULT_WINDOW = (-5, 5)             # the sampling window when the claim states no domain (not a stated domain: no violation)
FUNCS = {n: getattr(sympy, n) for n in (
    "sin cos tan cot sec csc asin acos atan acot sinh cosh tanh asinh acosh atanh exp log sqrt Abs sign").split()}
FUNCS["ln"] = sympy.log
FUNCS["abs"] = sympy.Abs
CONSTS = {"pi": sympy.pi, "E": sympy.E, "I": sympy.I, "oo": sympy.oo}
_ALLOWED_CHARS = re.compile(r"^[A-Za-z0-9_+\-*/^().,\s]*$")
_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_BAD_DOT = re.compile(r"(?<!\d)\.|\.(?!\d)")
_MAX_TEXT = 2000
_LIT_EXP = re.compile(r"(?<![\w.])\d[\d._]*[eE]([+-]?\d[\d_]*)")   # Python allows `1e20_000_000`: the exponent counts its `_`


class Unparseable(ValueError):
    """The text is outside the closed grammar or ambiguous; the verdict is `unverifiable`, never a pass."""


MAX_INT_BITS = 3000                  # ~900 digits; Python's own int/str limit is 4300 digits (sys.set_int_max_str_digits)
MAX_EXPONENT = 1000
MAX_EXP_ARG = 10**4                  # exp/sinh/cosh of a constant: its value would need that many digits


def _bound_numbers(raw: sympy.Basic) -> None:
    """Refuse a constant or an exponent big enough to be a denial of service, before anything is evaluated.
    Exponent towers are sized by a float evaluation of the (unevaluated)
    exponent, which is cheap even when the exact value is astronomically large."""
    for n in raw.atoms(sympy.Integer):
        if abs(int(n.p)).bit_length() > MAX_INT_BITS:
            raise Unparseable("a constant has more than 900 digits")
    for p in raw.atoms(sympy.Pow):
        if p.exp.is_number and not p.exp.free_symbols:
            try:
                ev = sympy.N(p.exp, 15)
            except Exception as e:   # an exponent that cannot even be sized is not bounded
                raise Unparseable(f"an exponent cannot be sized: {type(e).__name__}") from e
            if ev.is_real and abs(ev) > MAX_EXPONENT:
                raise Unparseable(f"an exponent above {MAX_EXPONENT} is outside the grammar")
    # innermost first, so the outer argument of a tower is never sized (exp(exp(exp(exp(3)))) hangs in mpmath)
    for f in sorted(raw.atoms(sympy.exp, sympy.sinh, sympy.cosh), key=lambda a: len(sympy.srepr(a))):
        a = f.args[0]
        if a.is_number and not a.free_symbols:
            try:
                big = abs(sympy.N(a, 15)) > MAX_EXP_ARG
            except Exception as e:
                raise Unparseable(f"numbers_too_large: an exp argument cannot be sized: {type(e).__name__}") from e
            if big:
                raise Unparseable(f"numbers_too_large: exp, sinh or cosh of a constant above {MAX_EXP_ARG:g} "
                                  "is outside the grammar")
    if _bits(raw) > MAX_INT_BITS:     # each piece can be small while the value they build is not: (10**1000)**5
        raise Unparseable(f"numbers_too_large: the expression builds a constant above {MAX_INT_BITS} bits (about 900 digits)")


def _bits(e: sympy.Basic) -> float:
    """Upper bound on log2 of the numerator/denominator a numeric subtree evaluates to, read from the UNEVALUATED tree."""
    if e.is_Rational:
        return max(math.log2(abs(int(e.p))) if e.p else 0.0, math.log2(int(e.q)))
    if e.is_Pow and e.exp.is_number and not e.exp.free_symbols:
        try:
            k = float(abs(sympy.N(e.exp, 15)))
        except (OverflowError, TypeError, ValueError):
            k = float("inf")
        return max(_bits(e.base), 1.0) * k
    return sum(_bits(a) for a in e.args) + (len(e.args) if e.is_Add else 0)


def parse(text: Any, *, functions: tuple[str, ...] = (), assume: dict[str, dict[str, bool]] | None = None) -> sympy.Basic:
    """Parse one expression. Closed grammar: ASCII, `+ - * / ^ **`, parentheses, the names in FUNCS and CONSTS, numbers
    (decimals become exact rationals), and variables. No implicit multiplication (`2x`) and no implicit application
    (`sin x`): both are ambiguous and raise `Unparseable`. `e` is refused (use `E` or `exp`). `^` means power.
    `functions` names undefined functions (ODEs: `y(x)`); `assume` maps a variable to sympy assumptions."""
    if not isinstance(text, str) or not text.strip():
        raise Unparseable(f"empty or non-text expression: {text!r}")
    if len(text) > _MAX_TEXT or not _ALLOWED_CHARS.match(text) or _BAD_DOT.search(text):
        raise Unparseable("characters outside the closed grammar (ASCII arithmetic, names, parentheses)")
    for m in _LIT_EXP.finditer(text):    # Rational('1e...') builds 10**n in one C call that no SIGALRM can interrupt
        if abs(int(m.group(1).replace("_", ""))) > 900:
            raise Unparseable("numbers_too_large: a numeric literal's exponent is above 900")
    local: dict[str, Any] = {}
    for name in set(_IDENT.findall(text)):
        if name.startswith("_"):
            raise Unparseable(f"name {name!r} is not allowed")
        if keyword.iskeyword(name):
            raise Unparseable(f"{name} is a Python keyword, not part of the grammar")
        if name == "e":
            raise Unparseable("`e` is ambiguous: write E for Euler's number or exp(x)")
        if name in functions:
            local[name] = sympy.Function(name)
        elif name == "diff":
            if not functions:
                raise Unparseable("diff is allowed only in an ODE equation: a claim must be a closed form")
            local[name] = sympy.diff
        elif name in FUNCS:
            local[name] = FUNCS[name]
        elif name in CONSTS:
            local[name] = CONSTS[name]
        else:
            local[name] = sympy.Symbol(name, **(assume or {}).get(name, {}))
    tr = (auto_symbol, auto_number, rationalize, convert_xor)
    try:       # one unevaluated parse to bound the numbers: evaluating 7**7**9 first would hang or exhaust memory
        raw = parse_expr(text, local_dict=local, transformations=tr, evaluate=False)
        _bound_numbers(raw)
        out = parse_expr(text, local_dict=local, transformations=tr, evaluate=True)
    except Unparseable:
        raise
    except Exception as e:   # sympy raises SyntaxError, TypeError, TokenError, ...: all are "not in the grammar"
        raise Unparseable(f"{type(e).__name__}: {e}") from e
    if not isinstance(out, sympy.Basic):
        raise Unparseable("not an expression")
    if out.has(sympy.nan, sympy.zoo):
        raise Unparseable("the expression is undefined (nan or complex infinity)")
    return out


# --- numeric helpers -----------------------------------------------------------------------------------------------------


def _bound(v: Any) -> mpmath.mpf:
    if isinstance(v, str) and v.strip().lower() in ("inf", "+inf", "oo", "+oo"):
        return mpmath.inf
    if isinstance(v, str) and v.strip().lower() in ("-inf", "-oo"):
        return -mpmath.inf
    if isinstance(v, bool) or not isinstance(v, (int, float, str)):
        raise Unparseable(f"domain bound {v!r} is not a number")
    try:
        with mpmath.workdps(DIGITS):          # a float bound read at 15 digits lands outside the stated interval
            q = mpmath.mpf(str(v))
    except ValueError as e:
        raise Unparseable(f"domain bound {v!r} is not a number") from e
    if mpmath.isfinite(q) and abs(q) > MAX_BOUND:
        raise Unparseable(f"domain_bound_too_large: a finite domain bound above {MAX_BOUND:g} in magnitude is refused")
    return q


def _domain(claim: dict, var_names: set[str]) -> tuple[dict[str, tuple], bool]:
    """-> ({name: (lo, hi)} for every sampled variable, stated). A stated domain is `{var: [lo, hi]}`."""
    stated = claim.get("domain")
    if stated is None:
        return {n: (mpmath.mpf(DEFAULT_WINDOW[0]), mpmath.mpf(DEFAULT_WINDOW[1])) for n in var_names}, False
    if not isinstance(stated, dict) or not all(isinstance(v, (list, tuple)) and len(v) == 2 for v in stated.values()):
        raise Unparseable("domain must be {variable: [lo, hi]}")
    extra = set(stated) - var_names
    if extra:
        raise Unparseable(f"domain names {sorted(extra)}, which are not variables of the claim")
    out = {n: (mpmath.mpf(DEFAULT_WINDOW[0]), mpmath.mpf(DEFAULT_WINDOW[1])) for n in var_names}
    for n, (lo, hi) in stated.items():
        out[n] = (_bound(lo), _bound(hi))
        if not out[n][0] <= out[n][1]:
            raise Unparseable(f"domain of {n} has lo > hi")
    return out, set(var_names) <= set(stated)


def _assumptions(dom: dict[str, tuple], claim: dict) -> dict[str, dict[str, bool]]:
    """sympy assumptions implied by a stated domain, for the variables that have one; any other symbol is a generic complex."""
    given = claim.get("domain") or {}
    out = {}
    for n, (lo, hi) in dom.items():
        if n not in given:
            continue
        a: dict[str, bool] = {"real": True}
        if lo > 0:
            a["positive"] = True
        elif lo >= 0:
            a["nonnegative"] = True
        elif hi < 0:
            a["negative"] = True
        out[n] = a
    return out


def _u(rng: random.Random) -> mpmath.mpf:
    return mpmath.mpf(rng.getrandbits(200)) / mpmath.mpf(2) ** 200


def _points(names: list[str], dom: dict[str, tuple], n: int, rng: random.Random) -> list[dict[str, mpmath.mpf]]:
    """endpoints and midpoint first (they hit removable singularities on purpose), then seeded interior points."""
    pts: list[dict] = []
    for u in (EDGE, mpmath.mpf(1) / 2, 1 - EDGE):     # just inside the closed interval
        pts.append({k: dom[k][0] + u * (dom[k][1] - dom[k][0]) for k in names})
    while len(pts) < n:
        pts.append({k: dom[k][0] + _u(rng) * (dom[k][1] - dom[k][0]) for k in names})
    return pts[:n]


def _real(v: Any) -> bool:
    return abs(mpmath.im(v)) <= mpmath.mpf(10) ** -40 * (1 + abs(mpmath.re(v)))


def _finite(v: Any) -> bool:
    return bool(mpmath.isfinite(v))


def _fmt(v: Any) -> str:
    return mpmath.nstr(v, 12)


def _lam(expr: sympy.Basic, names: list[str]):
    return sympy.lambdify([sympy.Symbol(n) for n in names], expr, modules="mpmath")


def _poles(expr: sympy.Basic, var: sympy.Symbol, lo: Any, hi: Any) -> list[float]:
    """Real singularities of `expr` in [lo, hi]. Asking about a bounded interval keeps periodic pole sets (tan, csc) finite;
    a set sympy cannot enumerate raises ValueError (the caller skips the point or is inconclusive), never a silent []."""
    b = [sympy.oo if q == mpmath.inf else -sympy.oo if q == -mpmath.inf else sympy.Rational(mpmath.nstr(q, 30)) for q in (lo, hi)]
    try:
        s = sympy.singularities(expr, var, sympy.Interval(*b))
    except (NotImplementedError, TypeError):
        return []
    if not isinstance(s, (sympy.FiniteSet, type(sympy.S.EmptySet))):
        raise ValueError(f"poles_not_enumerable: {str(s)[:80]}")
    return [float(q) for q in s if q.is_real]


def _free(*exprs: sympy.Basic) -> list[str]:
    return sorted({s.name for e in exprs for s in e.free_symbols})


def _rename(expr: sympy.Basic) -> sympy.Basic:
    """Symbols parsed with domain assumptions differ from plain ones; lambdify and `_free` work by name, so drop them."""
    return expr.xreplace({s: sympy.Symbol(s.name) for s in expr.free_symbols})


# --- the symbolic tier ----------------------------------------------------------------------------------------------------


def _zero(expr: sympy.Basic) -> tuple[str, str]:
    """-> (status, residual). `proved` only when simplification reaches exactly 0; anything else is `unproved`, which is
    not a refutation (zero-equivalence is undecidable in general)."""
    r = sympy.simplify(expr)
    if r == 0:
        return "proved", "0"
    r2 = sympy.simplify(sympy.expand(sympy.expand_trig(sympy.expand_log(r, force=False))))
    return ("proved", "0") if r2 == 0 else ("unproved", str(r2)[:300])


# --- the claim kinds -----------------------------------------------------------------------------------------------------------
# Each builder returns a dict: symbolic() -> (status, residual), names (sampled variables), pair(pt) -> (a, b, realness_values)
# or points(...) for the kinds that are not pointwise. `a` is the reference side, `b` the claimed side.


def _need(claim: dict, *keys: str) -> list[str]:
    for k in keys:
        if k not in claim:
            raise Unparseable(f"{claim.get('kind')} claim needs `{k}`")
    return [claim[k] for k in keys]


def _var(claim: dict) -> str:
    v = claim.get("var", "x")
    if not isinstance(v, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", v) or v in FUNCS or v in CONSTS or v == "e":
        raise Unparseable(f"var {v!r} is not a variable name")
    return v


def _param_domain(claim: dict, v: str, names: set[str]) -> tuple[dict[str, tuple], bool]:
    if isinstance(claim.get("domain"), dict) and v in claim["domain"]:
        raise Unparseable(f"{v} is the limit/expansion/integration variable; state a domain only for the parameters")
    return _domain(claim, names)


def _build(claim: dict) -> dict:
    b = _build_kind(claim)
    b["claim"] = claim
    return b


def _build_kind(claim: dict) -> dict:
    kind = claim.get("kind")
    if kind not in KINDS:
        raise Unparseable(f"kind {kind!r} is not one of {', '.join(KINDS)}")
    v = _var(claim)
    # parse once without assumptions to learn the names, then again with the assumptions the stated domain implies
    def both(*texts, functions=()):
        plain = [parse(t, functions=functions) for t in texts]
        names = {s.name for e in plain for s in e.free_symbols}
        if kind != "identity" or not names:      # the default `var` counts only when the claim uses it (or nothing else is there)
            names |= {v}
        dom, stated = _domain(claim, names)
        ass = _assumptions(dom, claim)
        return [parse(t, functions=functions, assume=ass) for t in texts], plain, names, dom, stated

    if kind == "ode":
        fn = claim.get("function", "y")
        eq, claimed_t = _need(claim, "equation", "claimed")
        if not isinstance(fn, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", fn) or fn in FUNCS or fn in CONSTS or fn == v:
            raise Unparseable("function must be a fresh name")
        (E, G), (Ep, Gp), names, dom, stated = both(eq, claimed_t, functions=(fn,))
        if Gp.atoms(sympy.core.function.AppliedUndef) or Gp.has(sympy.Derivative):
            raise Unparseable("the claimed solution must be a closed form, without the unknown function or diff")
        if claim.get("initial_conditions") and {s.name for s in Gp.free_symbols} - {v}:
            raise Unparseable("initial conditions need a particular solution: substitute the free constants first")
        return {"kind": kind, "var": v, "names": names, "dom": dom, "stated": stated, "ode": (E, G, sympy.Function(fn)),
                "plain": (Ep, Gp), "claim": claim}
    if kind == "identity":
        lhs, rhs = _need(claim, "lhs", "rhs")
        (L, R), (Lp, Rp), names, dom, stated = both(lhs, rhs)
        return {"kind": kind, "var": v, "names": names, "dom": dom, "stated": stated, "exprs": (L, R), "plain": (Lp, Rp)}
    if kind == "inequality":
        lhs, op, rhs, _ = _need(claim, "lhs", "op", "rhs", "domain")
        if op not in ("<", "<=", ">", ">="):
            raise Unparseable(f"op {op!r} is not one of < <= > >=")
        (L, R), (Lp, Rp), names, dom, stated = both(lhs, rhs)
        if not stated:
            missing = names - set(claim["domain"] or {})
            if missing == {v} and v not in {s.name for s in Lp.free_symbols | Rp.free_symbols}:
                raise Unparseable(f"the inequality does not use `{v}`: set `var` to its variable")
            raise Unparseable(f"an inequality needs a stated domain for every variable; missing {sorted(missing)}")
        return {"kind": kind, "var": v, "names": names, "dom": dom, "stated": stated, "exprs": (L, R), "plain": (Lp, Rp),
                "op": op}
    if kind in ("derivative", "antiderivative"):
        a_key = "expr" if kind == "derivative" else "integrand"
        a_t, c_t = _need(claim, a_key, "claimed")
        (A, C), (Ap, Cp), names, dom, stated = both(a_t, c_t)
        return {"kind": kind, "var": v, "names": names, "dom": dom, "stated": stated, "exprs": (A, C), "plain": (Ap, Cp)}
    if kind == "definite_integral":
        f_t, lo_t, hi_t, c_t = _need(claim, "integrand", "lower", "upper", "claimed")
        texts = (f_t, lo_t, hi_t, c_t)
        plain = [parse(t) for t in texts]
        names = {s.name for e in plain for s in e.free_symbols} - {v}
        dom, stated = _param_domain(claim, v, names)
        exprs = [parse(t, assume=_assumptions(dom, claim)) for t in texts]
        return {"kind": kind, "var": v, "names": names, "dom": dom, "stated": stated, "exprs": tuple(exprs),
                "plain": tuple(plain)}
    if kind == "limit":
        e_t, p_t, c_t = _need(claim, "expr", "point", "claimed")
        direction = claim.get("direction", "both")
        if direction not in ("+", "-", "both"):
            raise Unparseable(f"direction {direction!r} is not + - or both")
        plain = [parse(t) for t in (e_t, p_t, c_t)]
        if plain[1].free_symbols or v in {s.name for s in plain[2].free_symbols}:
            raise Unparseable("the limit point must be a number or oo, and the claimed limit must not contain the variable")
        names = {s.name for e in plain for s in e.free_symbols} - {v}
        dom, stated = _param_domain(claim, v, names)
        exprs = tuple(parse(t, assume=_assumptions(dom, claim)) for t in (e_t, p_t, c_t))
        return {"kind": kind, "var": v, "names": names, "dom": dom, "stated": stated, "exprs": exprs,
                "plain": tuple(plain), "direction": direction}
    # series
    e_t, p_t, n, c_t = _need(claim, "expr", "point", "order", "claimed")
    if isinstance(n, bool) or not isinstance(n, int) or not 1 <= n <= 10:
        raise Unparseable("order must be an integer 1..10")
    plain = [parse(t) for t in (e_t, p_t, c_t)]
    if plain[1].free_symbols or not plain[1].is_finite:
        raise Unparseable("the series point must be a finite number (expansions at oo are not supported)")
    names = {s.name for e in plain for s in e.free_symbols} - {v}
    dom, stated = _param_domain(claim, v, names)
    exprs = tuple(parse(t, assume=_assumptions(dom, claim)) for t in (e_t, p_t, c_t))
    return {"kind": kind, "var": v, "names": names, "dom": dom, "stated": stated, "exprs": exprs, "plain": tuple(plain),
            "order": n}


def _symbolic(b: dict) -> tuple[str, str]:
    kind, v = b["kind"], sympy.Symbol(b["var"])
    try:
        if kind == "derivative":
            A, C = b["exprs"]
            return _zero(sympy.diff(A, next((s for s in A.free_symbols | C.free_symbols if s.name == b["var"]), v)) - C)
        if kind == "antiderivative":
            A, C = b["exprs"]
            xs = next((s for s in A.free_symbols | C.free_symbols if s.name == b["var"]), v)
            status, residual = _zero(sympy.diff(C, xs) - A)
            lo, hi = b["dom"][b["var"]]
            params = sorted(set(b["names"]) - {b["var"]})
            # each parameter at both ends and the midpoint of its window: a jump of F can hide behind one extra parameter
            at_pts = [{}] if not params else _points(params, b["dom"], 3, random.Random(0))
            for ppt in (at_pts if status == "proved" and mpmath.isfinite(lo) and mpmath.isfinite(hi) else []):
                # F must be continuous wherever f is (Jeffrey 1994)
                iv = sympy.Interval(sympy.nsimplify(str(lo)), sympy.nsimplify(str(hi)))
                xr = sympy.Symbol(b["var"], real=True)
                ps = {s: sympy.Rational(mpmath.nstr(ppt[s.name], 30)) for s in A.free_symbols | C.free_symbols if s.name in ppt}
                Cr, Ar = C.subs(ps).subs(xs, xr), A.subs(ps).subs(xs, xr)
                cd = continuous_domain(Cr, xr, iv)
                jumps = sympy.Complement(continuous_domain(Ar, xr, iv), cd)
                # an empty domain for the claimed F means it is not real there: the numeric tier's domain_violation says so
                # unstated domain: only isolated jump points; a non-real stretch (log(x), x < 0) is complex-valid there
                if cd is not sympy.S.EmptySet and jumps is not sympy.S.EmptySet and (
                        b["stated"] or isinstance(jumps, sympy.FiniteSet)):
                    return "discontinuous", f"the claimed antiderivative jumps at {str(jumps)[:200]} where f is continuous"
            return status, residual
        if kind in ("identity",):
            L, R = b["exprs"]
            return _zero(L - R)
        if kind == "definite_integral":
            f, lo, hi, c = b["exprs"]
            val = sympy.integrate(f, (v, lo, hi))
            if val.has(sympy.Integral):
                return "unproved", "sympy could not evaluate the integral in closed form"
            return _zero(val - c)
        if kind == "limit":
            e, p, c = b["exprs"]
            d = {"+": "+", "-": "-", "both": "+-"}[b["direction"]]
            val = sympy.limit(e, v, p, d)
            if val.has(sympy.Limit):
                return "unproved", "sympy could not evaluate the limit"
            if val.is_finite and c.is_finite:
                return _zero(val - c)
            return ("proved", "0") if val == c else ("unproved", f"{val} vs {c}")
        if kind == "series":
            e, p, c = b["exprs"]
            n = b["order"]
            s = sympy.series(e, v, p, n).removeO()
            return _zero(sympy.expand(s - c))
        if kind == "ode":
            E, G, F = b["ode"]
            x = next((s for s in E.free_symbols | G.free_symbols if s.name == b["var"]), v)
            status, residual = _zero(E.subs(F(x), G).doit())
            for ic in b["claim"].get("initial_conditions", []):      # a bad initial condition is a symbolic failure too
                try:
                    at, val = parse(str(ic["at"])), parse(str(ic["value"]))
                    s2, r2 = _zero(sympy.diff(G, x, int(ic.get("order", 0))).subs(x, at) - val)
                except (Unparseable, KeyError, TypeError, ValueError):
                    return "unproved", f"unreadable initial condition {ic!r}"
                if s2 != "proved":
                    status, residual = "unproved", f"initial condition {ic!r}: residual {r2}"
            return status, residual
        if kind == "inequality":
            L, R = b["exprs"]
            names = sorted(b["names"])
            if len(names) != 1:
                return "unproved", "symbolic inequality proofs cover one variable; the numeric tier cannot prove"
            x = next((s for s in L.free_symbols | R.free_symbols if s.name == names[0]), sympy.Symbol(names[0], real=True))
            lo, hi = b["dom"][names[0]]
            if not (mpmath.isfinite(lo) and mpmath.isfinite(hi)):
                return "unproved", "unbounded domain"
            rel = {"<": sympy.Lt, "<=": sympy.Le, ">": sympy.Gt, ">=": sympy.Ge}[b["op"]](L, R)
            sol = sympy.solve_univariate_inequality(rel, x, relational=False)
            iv = sympy.Interval(sympy.nsimplify(str(lo)), sympy.nsimplify(str(hi)))
            return ("proved", str(sol)[:300]) if iv.is_subset(sol) is True else ("unproved", f"holds on {str(sol)[:250]}")
    except (NotImplementedError, ValueError, TypeError, OverflowError, RecursionError, sympy.PoleError) as e:
        return "unproved", f"sympy could not decide: {type(e).__name__}: {str(e)[:150]}"
    raise AssertionError(kind)


# --- the numeric tier -----------------------------------------------------------------------------------------------------------


def _cmp(a: Any, b: Any) -> mpmath.mpf:
    return abs(a - b) / (1 + max(abs(a), abs(b)))


def _numeric(b: dict, rng: random.Random, n_points: int, min_valid: int) -> dict:
    kind = b["kind"]
    rec: list[dict] = []
    skipped = 0
    worst = mpmath.mpf(0)
    counter: dict | None = None
    violation: dict | None = None
    tol = TOL

    def take(pt: dict, a: Any, c: Any, realness: list, label: dict | None = None, *, bad: bool | None = None, d=None) -> None:
        nonlocal skipped, worst, counter, violation
        if not (_finite(a) and all(_finite(r) for r in realness) and _finite(c)):
            skipped += 1
            return
        if b["stated"] and _real(a) and not all(_real(r) for r in realness):
            violation = violation or {"at": {k: _fmt(x) for k, x in pt.items()}, "claimed_value": _fmt(realness[0]),
                                      "why": "the claimed expression is not real-valued on the stated real domain"}
            return
        if b["claim"].get("domain") and not all(_real(r) for r in realness):  # partly stated: skip a non-real claimed value
            skipped += 1
            return
        if not (_real(a) and _real(c)) and not (not b["claim"].get("domain") and not _real(a) and not _real(c)):
            skipped += 1
            return
        disc = _cmp(a, c) if d is None else d
        failing = (disc > tol) if bad is None else bad
        worst = max(worst, disc)
        item = {"at": {k: _fmt(x) for k, x in pt.items()} if label is None else label, "reference": _fmt(a), "claimed": _fmt(c),
                "discrepancy": _fmt(disc)}
        rec.append(item)
        if failing and counter is None:
            counter = item

    with mpmath.workdps(DIGITS):
        names = sorted(b["names"])
        dom = b["dom"]
        n_planned = n_points
        if kind in ("derivative", "antiderivative", "identity", "inequality"):
            exprs = tuple(_rename(e) for e in b["exprs"])
            v = b["var"]
            fa, fc = _lam(exprs[0], names), _lam(exprs[1], names)
            pts = _points(names, dom, n_points, rng)
            span_bad = [n for n in names if (not mpmath.isfinite(dom[n][0]) or not mpmath.isfinite(dom[n][1]) or
                                              dom[n][1] - dom[n][0] > MAX_SPAN)]
            if span_bad:
                return _inconclusive(f"domain_too_wide: {', '.join(span_bad)} spans more than {MAX_SPAN:g} or is unbounded; "
                                     "state a bounded interval")
            syms = {n: sympy.Symbol(n) for n in names}
            for pt in pts:
                try:       # ask about this point's neighbourhood, never list every pole (tan, csc have infinitely many)
                    near = any(_poles(e, syms[n], pt[n] - POLE_GUARD * (1 + abs(pt[n])), pt[n] + POLE_GUARD * (1 + abs(pt[n])))
                               for n in names for e in exprs)
                except ValueError:
                    near = True
                if near:
                    skipped += 1
                    continue
                try:
                    args = [pt[n] for n in names]
                    if kind == "derivative":
                        i = names.index(v)
                        a = mpmath.diff(lambda t, args=args, i=i: fa(*args[:i], t, *args[i + 1:]), args[i])
                        c = fc(*args)
                        take(pt, a, c, [c])
                    elif kind == "antiderivative":
                        i = names.index(v)
                        a = fa(*args)
                        c = mpmath.diff(lambda t, args=args, i=i: fc(*args[:i], t, *args[i + 1:]), args[i])
                        F = fc(*args)
                        take(pt, a, c, [F])
                    elif kind == "identity":
                        a, c = fa(*args), fc(*args)
                        take(pt, a, c, [a, c])
                    else:
                        a, c = fa(*args), fc(*args)
                        if not (_real(a) and _real(c)):
                            skipped += 1
                            continue
                        a, c = mpmath.re(a), mpmath.re(c)
                        margin = TOL * (1 + max(abs(a), abs(c)))
                        op = b["op"]
                        holds = {"<": a - c < margin, "<=": a - c <= margin, ">": a - c > -margin, ">=": a - c >= -margin}[op]
                        if abs(a - c) <= margin:    # a tie: settle it exactly at this point, from the exact sign
                            at = {sympy.Symbol(k): sympy.Rational(mpmath.nstr(pt[k], DIGITS)) for k in names}
                            d = sympy.simplify((exprs[0] - exprs[1]).xreplace(at))
                            r = {"<": sympy.Lt, "<=": sympy.Le, ">": sympy.Gt, ">=": sympy.Ge}[op](d, 0)
                            if r in (sympy.true, sympy.false):
                                holds = bool(r)
                        viol = abs(a - c) if not holds else mpmath.mpf(0)
                        take(pt, a, c, [a, c], bad=not holds, d=viol)
                except (ZeroDivisionError, ValueError, OverflowError, TypeError):
                    skipped += 1
        elif kind == "definite_integral":
            f, lo, hi, c = (_rename(e) for e in b["exprs"])
            x = sympy.Symbol(b["var"])
            fnames = [b["var"]] + names
            ff = _lam(f, fnames)
            lo_f, hi_f = _lam(lo, names), _lam(hi, names)
            cf = _lam(c, names)
            pts = _points(names, dom, 1 if not names else n_points, rng) if names else [{}]
            n_planned = len(pts)
            for pt in pts:
                args = [pt[n] for n in names]
                try:
                    a_lo, a_hi = lo_f(*args), hi_f(*args)
                    try:
                        f_at = f.subs({sympy.Symbol(n): sympy.Rational(mpmath.nstr(pt[n], 30)) for n in names})
                        inside = _poles(f_at, x, a_lo, a_hi)
                    except ValueError as e:
                        return _inconclusive(str(e), n_points=1, skipped=1)
                    for p in inside:
                        if a_lo < p < a_hi:
                            return _inconclusive(f"interior_singularity: the integrand has a pole at {p:g} inside the interval, "
                                                 "so the integral is improper there", n_points=1, skipped=1)
                    a = mpmath.quad(lambda t, args=args: ff(t, *args), [a_lo, a_hi])
                    take(pt, a, cf(*args), [cf(*args)])
                except (ZeroDivisionError, ValueError, OverflowError, TypeError):
                    skipped += 1
        elif kind == "limit":
            e, p, c = (_rename(t) for t in b["exprs"])
            ff = _lam(e, [b["var"]] + names)
            pv = sympy.N(p, 60) if p.is_finite else p
            n_planned = 6
            sides = {"+": [1], "-": [-1], "both": [1, -1]}[b["direction"]]
            given = b["claim"].get("domain") or {}
            others = {n: dom[n] if n in given else (mpmath.mpf(1), mpmath.mpf(3)) for n in names}
            for _ in range(3):
                opt = {n: lo + _u(rng) * (hi - lo) for n, (lo, hi) in others.items()}
                oargs = [opt[n] for n in names]
                cval = _lam(c, names)(*oargs) if c.is_finite else None
                for s in sides:
                    h = mpmath.mpf(10) ** -(9 + 3 * _u(rng))
                    if p in (sympy.oo, -sympy.oo):
                        xv = (1 if p == sympy.oo else -1) * mpmath.mpf(10) ** (12 + 4 * _u(rng))
                    else:
                        xv = mpmath.mpf(str(pv)) + s * h
                    try:
                        a = ff(xv, *oargs)
                    except (ZeroDivisionError, ValueError, OverflowError, TypeError):
                        skipped += 1
                        continue
                    pt = {b["var"]: xv, **opt}
                    if cval is None:    # claimed +-oo
                        sign = 1 if c == sympy.oo else -1
                        if not (mpmath.isfinite(a) or abs(a) < mpmath.inf) or not _real(a):
                            skipped += 1
                            continue
                        ok = sign * mpmath.re(a) >= mpmath.mpf(10) ** 6
                        rec.append({"at": {k: _fmt(q) for k, q in pt.items()}, "reference": _fmt(a), "claimed": str(c),
                                    "discrepancy": "0" if ok else "diverges_not"})
                        if not ok and counter is None:
                            counter = rec[-1]
                        worst = max(worst, mpmath.mpf(0) if ok else mpmath.mpf(1))
                    else:
                        tol = LIMIT_TOL
                        take(pt, a, cval, [cval])
                        tol = TOL
        else:   # series
            e, p, c = (_rename(t) for t in b["exprs"])
            n = b["order"]
            ff, cf = _lam(e, [b["var"]] + names), _lam(c, [b["var"]] + names)
            p0 = mpmath.mpf(str(sympy.N(p, 60)))
            n_planned = 12
            noise = mpmath.mpf(10) ** -12
            for _ in range(2):
                win = {n: dom[n] if n in (b["claim"].get("domain") or {}) else (mpmath.mpf(1), mpmath.mpf(3)) for n in names}
                opt = [win[n][0] + _u(rng) * (win[n][1] - win[n][0]) for n in names]
                for s in (1, -1):
                    h1 = mpmath.mpf("0.01") + mpmath.mpf("0.04") * _u(rng)
                    r = []
                    for j in range(3):
                        h = h1 / 2 ** j
                        xv = p0 + s * h
                        try:
                            a, cc = ff(xv, *opt), cf(xv, *opt)
                        except (ZeroDivisionError, ValueError, OverflowError, TypeError):
                            skipped += 1
                            continue
                        if not (_finite(a) and _finite(cc) and _real(a) and _real(cc)):
                            skipped += 1
                            continue
                        r.append((abs(a - cc) / h ** n, xv, a, cc))
                    for rem, xv, a, cc in r:
                        rec.append({"at": {b["var"]: _fmt(xv)}, "reference": _fmt(a), "claimed": _fmt(cc),
                                    "discrepancy": _fmt(rem)})
                        worst = max(worst, rem)
                    grow = mpmath.mpf("1.5")
                    if len(r) == 3 and r[2][0] > grow * r[1][0] + noise and r[1][0] > grow * r[0][0] + noise:
                        counter = counter or rec[-1]
            # ponytail: the series tier tests the order of the remainder (error / h^n stays bounded as h halves), it does not
            # recompute the coefficients; the symbolic tier does that.
    return _finish(rec, skipped, worst, counter, violation, n_planned, min_valid)


def _inconclusive(reason: str, *, n_points: int = 0, skipped: int = 0, status: str = "inconclusive") -> dict:
    return {"status": status, "reason": reason, "digits": DIGITS, "n_points": n_points, "n_valid": 0, "n_skipped": skipped,
            "max_discrepancy": None, "counterexample": None, "domain_violation": None, "points": []}


def _finish(rec, skipped, worst, counter, violation, n_planned, min_valid) -> dict:
    n_valid = len(rec)
    need = min(min_valid, n_planned)
    if violation:
        status, reason = "domain_violation", violation["why"]
    elif counter:
        status, reason = "fail", "numeric mismatch at a valid point inside the domain"
    elif n_valid < need:
        status = "inconclusive"
        reason = (f"too_few_valid_points: {n_valid} valid of {n_planned} planned (need {need}); "
                  "the rest hit a singularity or a non-real value")
    else:
        status, reason = "pass", "all valid points agree within tolerance"
    w = float(worst)
    return {"status": status, "reason": reason, "digits": DIGITS, "n_points": n_planned, "n_valid": n_valid, "n_skipped": skipped,
            "max_discrepancy": w if w == w and w != float("inf") else None, "counterexample": counter,
            "domain_violation": violation, "points": rec[:12]}


# --- the verdict ----------------------------------------------------------------------------------------------------------------


def decide(symbolic: str, numeric: str) -> tuple[str, str]:
    """The verdict table of this module's docstring. `symbolic` in {proved, unproved, discontinuous, timeout, not_run};
    `numeric` in {pass, fail, domain_violation, inconclusive, not_run}."""
    if symbolic == "discontinuous":
        return "refuted", "the claimed antiderivative is discontinuous where the integrand is continuous: not an antiderivative"
    if numeric == "domain_violation":
        return "refuted", "domain: the claim is not real-valued (or not defined) on the stated domain"
    if numeric == "fail":
        if symbolic == "proved":
            return "inconclusive", "engines_disagree: sympy proves it but mpmath finds a mismatch; never reported as a pass"
        return "refuted", "a counterexample point inside the domain"
    if symbolic == "timeout":
        return "inconclusive", "symbolic_timeout"
    if numeric == "pass":
        if symbolic == "proved":
            return "verified", "symbolic proof and numeric agreement at 50 digits"
        return "inconclusive", "no counterexample, but sympy could not prove it: a numeric match is not a proof"
    return "inconclusive", "the numeric tier could not run on enough valid points"


class _Timeout(BaseException):     # BaseException: sympy's own `except Exception` must not swallow the deadline
    pass


def _alarm_ok() -> bool:
    return hasattr(signal, "SIGALRM") and threading.current_thread() is threading.main_thread()


@contextlib.contextmanager
def _deadline(seconds: int | None):
    """signal.alarm deadline (Linux kernel, main thread). Where it cannot be enforced (Windows host, a worker thread) the claim
    runs without one and `verify_claims` records `claim_timeout_s: null`: declared, not silent."""
    if not seconds or not _alarm_ok():
        yield
        return

    def fire(*_):
        raise _Timeout

    old = signal.signal(signal.SIGALRM, fire)
    signal.alarm(int(seconds))
    try:
        yield
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, old)


def verify_claim(claim: Any, *, seed: int | str = 0, n_points: int = 12, min_valid: int = 5,
                 timeout_s: int | None = CLAIM_TIMEOUT_S) -> dict:
    """Judge one claim `{id, kind, ...}`; never raises for a bad claim (that is `unverifiable`). A symbolic tier that outlives
    `timeout_s` gives `inconclusive` with reason `symbolic_timeout`."""
    cid = claim.get("id") if isinstance(claim, dict) else None
    out: dict[str, Any] = {"id": cid, "kind": claim.get("kind") if isinstance(claim, dict) else None}
    try:
        if not isinstance(claim, dict):
            raise Unparseable("a claim is an object {id, kind, ...}")
        if not isinstance(cid, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,40}", cid):
            raise Unparseable("a claim needs a short id")
        with _deadline(timeout_s):       # the parse is bounded in size (_bound_numbers) and in time
            b = _build(claim)
    except _Timeout:
        out.update(verdict="unverifiable", reason="unparseable: parse_timeout", symbolic={"status": "not_run", "residual": None},
                   numeric=_inconclusive("", status="not_run"), claim=claim)
        return out
    except Unparseable as e:
        out.update(verdict="unverifiable", reason=f"unparseable: {e}", symbolic={"status": "not_run", "residual": None},
                   numeric=_inconclusive("", status="not_run"), claim=claim if isinstance(claim, dict) else None)
        return out
    try:
        with _deadline(timeout_s):
            sym, residual = _symbolic(b)
    except _Timeout:
        sym, residual = "timeout", None
    except MemoryError:     # a refused giant allocation (nothing was used): the tier could not decide, it did not crash
        sym, residual = "unproved", "sympy could not decide: MemoryError (an intermediate value is too large)"
    rng = random.Random(f"{seed}:{cid}")
    try:
        with _deadline(timeout_s):
            num = (_numeric_ode if b["kind"] == "ode" else _numeric)(b, rng, n_points, min_valid)
    except _Timeout:
        num = _inconclusive("numeric_timeout: the numeric tier outlived the claim deadline", n_points=n_points)
    except MemoryError:     # at the tier, never per point: a skipped point would thin the sample silently
        num = _inconclusive("numeric_resource: an intermediate value needs more memory than the kernel has", n_points=n_points)
    verdict, why = decide(sym, num["status"])
    if num["status"] == "inconclusive" and sym != "timeout":
        why = num["reason"]
    out.update(verdict=verdict, reason=why, symbolic={"status": sym, "residual": residual}, numeric=num,
               domain={k: [_fmt(lo), _fmt(hi)] for k, (lo, hi) in b["dom"].items()}, domain_stated=b["stated"],
               domain_unstated=sorted(b["names"] - set(claim.get("domain") or {})), claim=claim)
    return out


def _numeric_ode(b: dict, rng: random.Random, n_points: int, min_valid: int) -> dict:
    """Substitute the claimed solution back: y and its derivatives come from mpmath.diff of the claimed function, the residual
    from the equation, free constants get seeded values."""
    with mpmath.workdps(DIGITS):
        E, G, F = (_rename(b["ode"][0]), _rename(b["ode"][1]), b["ode"][2])
        xs = sympy.Symbol(b["var"])
        eq = E
        ders = sorted({d.derivative_count for d in E.atoms(sympy.Derivative)} | {0})
        dsyms = {k: sympy.Symbol(f"__d{k}") for k in ders}
        for d in list(E.atoms(sympy.Derivative)):
            eq = eq.subs(d, dsyms[d.derivative_count])
        eq = eq.subs(F(xs), dsyms[0])
        consts = sorted(n for n in b["names"] if n != b["var"])
        g = _lam(G, [b["var"]] + consts)
        res = _lam(eq, [b["var"]] + consts + [dsyms[k].name for k in ders])
        dom = b["dom"]
        pts = _points([b["var"]], dom, n_points, rng)
        rec, skipped, worst, counter, violation = [], 0, mpmath.mpf(0), None, None
        stated_dom = b["claim"].get("domain") or {}
        span = {c: dom[c] if c in stated_dom else (mpmath.mpf(-3), mpmath.mpf(3)) for c in consts}
        for pt in pts:
            cv = [span[c][0] + _u(rng) * (span[c][1] - span[c][0]) for c in consts]
            x0 = pt[b["var"]]
            try:
                vals = [mpmath.diff(lambda t, cv=cv: g(t, *cv), x0, k) if k else g(x0, *cv) for k in ders]
                r = res(x0, *cv, *vals)
            except (ZeroDivisionError, ValueError, OverflowError, TypeError):
                skipped += 1
                continue
            if not _finite(r) or not all(_finite(v_) for v_ in vals):
                skipped += 1
                continue
            if b["stated"] and not _real(vals[0]):
                violation = violation or {"at": {b["var"]: _fmt(x0)}, "claimed_value": _fmt(vals[0]),
                                          "why": "the claimed solution is not real-valued on the stated real domain"}
                continue
            if not _real(r) or (stated_dom and not all(_real(v_) for v_ in vals)):   # partly stated: a non-real point is skipped
                skipped += 1
                continue
            scale = 1 + max([abs(v_) for v_ in vals])
            disc = abs(r) / scale
            worst = max(worst, disc)
            item = {"at": {b["var"]: _fmt(x0)}, "reference": "0", "claimed": _fmt(mpmath.re(r)), "discrepancy": _fmt(disc)}
            rec.append(item)
            if disc > TOL and counter is None:
                counter = item
        for ic in b["claim"].get("initial_conditions", []):
            try:
                at, val = (mpmath.mpf(str(sympy.N(parse(str(ic[k])), DIGITS + 10))) for k in ("at", "value"))
                order = int(ic.get("order", 0))
                ones = [(span[c][0] + span[c][1]) / 2 if c in stated_dom else mpmath.mpf(1) for c in consts]
                got = mpmath.diff(lambda t, ones=ones: g(t, *ones), at, order) if order else g(at, *ones)
            except Exception as e:   # a malformed initial condition is a failed check, not a crash
                counter = counter or {"at": str(ic), "reference": "?", "discrepancy": "inf",
                                      "claimed": f"unreadable initial condition: {type(e).__name__}"}
                continue
            disc = _cmp(got, val)
            rec.append({"at": {"initial_condition": str(ic)}, "reference": _fmt(val), "claimed": _fmt(got),
                        "discrepancy": _fmt(disc)})
            worst = max(worst, disc)
            if disc > TOL and counter is None:
                counter = rec[-1]
        n_ic = len(b["claim"].get("initial_conditions", []))
        out = _finish(rec, skipped, worst, counter, violation, n_points + n_ic, min_valid)
        if consts:
            out["note"] = ("free constants were given seeded values; this checks that the function solves the ODE, "
                           "not that it is the general solution")
        return out


def verify_claims(claims: Any, *, seed: int | str = 0, n_points: int = 12, min_valid: int = 5,
                  timeout_s: int | None = CLAIM_TIMEOUT_S, budget_s: int | None = None) -> dict:
    """The `result.json` of the cookbook. `seed` is DSA_SEED (the step seed); the same inputs give the same output.
    A claim can need three phases of `timeout_s` (parse, symbolic, numeric). With `budget_s` (the cell's time, less a margin) the
    per-phase deadline is cut to `budget_s // (3 * n_claims)` so the worst case fits; the cut deadline is recorded in
    `claim_timeout_s`. More than MAX_CLAIMS claims, or a budget too small for one second per phase, is a ValueError."""
    if not isinstance(claims, list) or not claims:
        raise ValueError("claims must be a non-empty list of claim objects")
    if len(claims) > MAX_CLAIMS:
        raise ValueError(f"at most {MAX_CLAIMS} claims per cell: {len(claims)} given (split them over steps)")
    if budget_s is not None and timeout_s:
        timeout_s = min(timeout_s, budget_s // (3 * len(claims)))
        if timeout_s < 1:
            raise ValueError(f"{len(claims)} claims leave under 1 s per phase in a {budget_s} s cell budget")
    rows = [verify_claim(c, seed=seed, n_points=n_points, min_valid=min_valid, timeout_s=timeout_s) for c in claims]
    ids = [r["id"] for r in rows if r["id"] is not None]
    if len(set(ids)) != len(ids):
        raise ValueError("claim ids must be unique")
    count = lambda v: sum(r["verdict"] == v for r in rows)  # noqa: E731
    return {"method_used": "sympy+mpmath", "digits": DIGITS, "seed": str(seed), "n_points": n_points,
            "sympy_version": sympy.__version__, "mpmath_version": mpmath.__version__,
            "claim_timeout_s": timeout_s if timeout_s and _alarm_ok() else None, "n_claims": len(rows),
            "n_verified": count("verified"), "n_refuted": count("refuted"), "n_unverifiable": count("unverifiable"),
            "n_inconclusive": count("inconclusive"), "claims": rows}


def _rejudge_child(conn, claim, seed, n_points, numeric_only) -> None:
    try:
        if numeric_only:
            b = _build(claim)
            rng = random.Random(f"{seed}:{claim['id']}")
            conn.send(("ok", (_numeric_ode if b["kind"] == "ode" else _numeric)(b, rng, n_points, 5)["status"]))
        else:
            conn.send(("ok", verify_claim(claim, seed=seed, n_points=n_points, timeout_s=None)["verdict"]))
    except BaseException as e:   # reported to the parent as a problem; nothing is swallowed
        conn.send(("error", f"{type(e).__name__}: {str(e)[:100]}"))
    finally:
        conn.close()


def _rejudge(claim: Any, seed: Any, n_points: Any, numeric_only: bool = False) -> tuple[str, str]:
    """Re-judge one claim in a child process under a wall-clock limit (the host has no SIGALRM in a worker thread), so one
    approved claim cannot stall the run this check gates. -> ("ok", verdict-or-numeric-status) | ("timeout"|"error", why)."""
    import multiprocessing as mp
    ctx = mp.get_context("fork" if "fork" in mp.get_all_start_methods() else "spawn")
    recv, send = ctx.Pipe(duplex=False)
    proc = ctx.Process(target=_rejudge_child, args=(send, claim, seed, n_points, numeric_only), daemon=True)
    proc.start()
    send.close()
    limit = CLAIM_TIMEOUT_S * 2
    try:
        got = recv.recv() if recv.poll(limit) else None
    except (EOFError, BrokenPipeError):   # the child died before answering (OOM kill, segfault; Windows: BrokenPipeError)
        got = None
    if got is None:
        proc.terminate()
    proc.join(5)
    if got is None:
        return ("timeout", f"the re-judge exceeded {limit} s") if proc.exitcode is None or proc.exitcode < 0 else (
            "error", f"the re-judge process died (exit {proc.exitcode})")
    return got


def check_verdicts_consistent(result: Any, claims: Any = None, n_points: Any = None, seed: Any = None) -> dict:
    """Registry check `math.verdicts_consistent`: every claim's verdict equals `decide()` of its recorded tiers, an
    `unverifiable` claim ran neither tier, and each claim is re-judged here (so a cell that records `proved`/`pass` for a false
    claim fails). `claims` is `$params.claims` as approved at the plan gate: each must appear unchanged in the result, and a
    `revises` must name a claim of the result.
    A row recorded as a symbolic timeout fails when no deadline was enforced, or when the host's full re-judge refutes it;
    otherwise its numeric tier is compared."""
    problems: list[str] = []
    try:
        rows = result["claims"]
        for c in rows:
            sym, num = c["symbolic"]["status"], c["numeric"]["status"]
            if c["verdict"] == "unverifiable":
                if sym != "not_run" or num != "not_run":
                    problems.append(f"{c['id']}: unverifiable but a tier ran")
            elif c["verdict"] != decide(sym, num)[0]:
                problems.append(f"{c['id']}: verdict {c['verdict']} but tiers {sym}/{num} give {decide(sym, num)[0]}")
        verdicts = ("verified", "refuted", "unverifiable", "inconclusive")
        counts = {v: sum(c["verdict"] == v for c in rows) for v in verdicts}
        for v, n in counts.items():
            if result.get(f"n_{v}") != n:
                problems.append(f"n_{v} is {result.get(f'n_{v}')} but {n} claims are {v}")
        ids = {c["id"] for c in rows}
        for c in rows:
            rev = c["claim"].get("revises") if isinstance(c["claim"], dict) else None
            if rev is not None and rev not in ids:
                problems.append(f"{c['id']}: revises {rev}, which is not a claim of this result")
            if c["verdict"] == "unverifiable" and str(c.get("reason", "")).endswith("parse_timeout"):
                if result.get("claim_timeout_s") is None:
                    problems.append(f"{c['id']}: a parse timeout is recorded but the kernel enforced no deadline")
                else:
                    how, out = _rejudge(c["claim"], result["seed"], result.get("n_points", 12))
                    if how == "ok" and out == "refuted":
                        problems.append(f"{c['id']}: recorded unverifiable after a parse timeout, but the host refutes it")
                    elif how not in ("ok", "timeout"):
                        problems.append(f"{c['id']}: re-judge {how}: {out}")
                continue
            if c["numeric"]["status"] == "inconclusive" and str(c["numeric"].get("reason", "")).startswith("numeric_timeout"):
                if result.get("claim_timeout_s") is None:
                    problems.append(f"{c['id']}: a numeric timeout is recorded but the kernel enforced no deadline")
                    continue
                how, out = _rejudge(c["claim"], result["seed"], result.get("n_points", 12))
                if how == "ok" and out == "refuted":
                    problems.append(f"{c['id']}: recorded {c['verdict']} after a numeric timeout, but the host refutes it")
                elif how not in ("ok", "timeout"):
                    problems.append(f"{c['id']}: re-judge {how}: {out}")
                continue
            if c["symbolic"]["status"] == "timeout":
                if result.get("claim_timeout_s") is None:
                    problems.append(f"{c['id']}: a symbolic timeout is recorded but the kernel enforced no deadline")
                    continue
                how, out = _rejudge(c["claim"], result["seed"], result.get("n_points", 12))   # full re-judge
                if how == "ok" and out == "refuted" and c["verdict"] != "refuted":
                    problems.append(f"{c['id']}: recorded {c['verdict']} after a timeout, but the host refutes it")
                    continue
                if how not in ("ok", "timeout"):
                    problems.append(f"{c['id']}: re-judge {how}: {out}")
                    continue
                # the host also timed out, or agrees: compare the numeric tier alone (an honest slow kernel is never punished)
                how, out = _rejudge(c["claim"], result["seed"], result.get("n_points", 12), True)
                if how != "ok":
                    problems.append(f"{c['id']}: re-judge {how}: {out}")
                    continue
                want, got = decide("timeout", out)[0], c["verdict"]
                if got != want:
                    problems.append(f"{c['id']}: recorded {got} after a timeout, the numeric tier gives {want}")
                continue
            how, out = _rejudge(c["claim"], result["seed"], result.get("n_points", 12))
            if how != "ok":
                problems.append(f"{c['id']}: re-judge {how}: {out}")
            elif c["verdict"] != out:
                problems.append(f"{c['id']}: recorded {c['verdict']}, re-judged {out}")
        if seed is not None and result.get("seed") != str(seed):
            problems.append("seed differs from the step seed")
        if n_points is not None and result.get("n_points") != n_points:
            got_n = result.get("n_points")
            problems.append(f"n_points is {got_n} but the plan approved {n_points}")
        if claims is not None:
            recorded = {c["id"]: c["claim"] for c in rows}
            problems += [f"{c['id']}: missing or changed after the plan gate" for c in claims if recorded.get(c["id"]) != c]
    except (KeyError, TypeError, Unparseable) as e:
        return {"check_id": CHECK_ID, "status": "error", "message": f"result.json is malformed: {type(e).__name__}: {e}",
                "details": {}, "citation": CITATION}
    if problems:
        return {"check_id": CHECK_ID, "status": "fail", "message": "; ".join(problems)[:300], "details": {"problems": problems},
                "citation": CITATION}
    unresolved = [c["id"] for c in rows if c["verdict"] in ("inconclusive", "unverifiable")]
    if unresolved:
        names = ", ".join(map(str, unresolved))
        return {"check_id": CHECK_ID, "status": "warn", "message": f"{len(unresolved)} claim(s) not decided: {names}",
                "details": {"undecided": unresolved}, "citation": CITATION}
    return {"check_id": CHECK_ID, "status": "pass", "message": "every verdict follows from its recorded tiers",
            "details": {"n_claims": len(rows)}, "citation": CITATION}
