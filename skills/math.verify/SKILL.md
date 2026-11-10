---
name: math.verify
version: 1.3.0
description: Judge a derivation instead of trusting it; parse each claim into sympy, re-derive or test it symbolically, re-evaluate both sides with mpmath at 50 digits at seeded points inside the stated domain, and return verified, refuted, unverifiable or inconclusive per claim, never a pass on a guess.
provides:
  tables: []
  checks: [checks/verify.py, checks/checks.yaml]
  rubrics: [rubrics/derivation.v1.md]
  templates: [templates/derivation_report.md, templates/math_verify_result.v1.schema.json, templates/verify_cell.py]
loads_for: [math.derive_verify]
desk: analyst.maths
---

# math.verify

The analyst writes the derivation; this pack only judges it. A derivation is a model's output and is wrong often enough
(a dropped constant, a sign, `ln x` for `ln|x|`) that no claim is reported until two independent tiers have looked at it.
There is **no decision table** in this pack: the claim kind (derivative, antiderivative, definite integral, limit, series, ODE,
identity, inequality) is a param or is read from the request, and every kind runs the same two tiers. The reference
implementation is `checks/verify.py` (pure: sympy and mpmath only, no I/O, no network, no LLM); a later M5 `math.verify` tool
reuses it. Until then (M4b-D6) the verification is one `sandbox.exec` cell that calls it (section 5).

## 1. What the step produces

`result.json` (`templates/math_verify_result.v1.schema.json`): per claim a `verdict`, the `symbolic` status and residual, and
the `numeric` tier (status, valid points, the largest discrepancy, a counterexample); top-level `n_verified`, `n_refuted`,
`n_unverifiable`, `n_inconclusive`, `method_used: "sympy+mpmath"`, `digits: 50`, `seed`, `n_points`, `sympy_version`, `mpmath_version`. `report.md` follows
`templates/derivation_report.md`. Every number in the report is copied from the cell output or `result.json`.

## 2. Claim objects

One JSON object per claim: `id` (short, unique), `kind`, the expressions as text, optional `var` (default `x`), optional
`domain` `{variable: [lo, hi]}` (required for an `inequality`; every key must be a variable of the claim, or the claim is `unverifiable`; for `definite_integral`, `limit` and `series` it takes the parameters only, never the integration, limit or expansion variable, and the numeric tier samples those parameters inside it), and optional `revises` (the id of an earlier claim this one corrects: it is a new claim, never a replacement).

| kind | fields | the claim is |
|---|---|---|
| `derivative` | `expr`, `claimed` | d(expr)/d(var) equals `claimed` |
| `antiderivative` | `integrand`, `claimed` | `claimed` is a real antiderivative of `integrand` on the domain |
| `definite_integral` | `integrand`, `lower`, `upper`, `claimed` | the integral equals `claimed` (`oo` allowed as a bound) |
| `limit` | `expr`, `point` (a number or `oo`), `direction` (`+`, `-`, `both`), `claimed` | the limit equals `claimed` (`oo` allowed); a symbolic point, or a `claimed` that contains the variable, is `unverifiable` |
| `series` | `expr`, `point`, `order` n (1 to 10), `claimed` | the expansion through order n - 1 equals `claimed` |
| `ode` | `equation` (the left side, right side 0, written with `diff(y(x), x, 2)`), `function` (`y`), `claimed` (a function of the variable; other names are free constants), optional `initial_conditions` `[{at, value, order}]` | substituting `claimed` back gives residual 0 |
| `identity` | `lhs`, `rhs` | equal wherever both sides are defined |
| `inequality` | `lhs`, `op` (`<`, `<=`, `>`, `>=`), `rhs`, `domain` | the relation holds on the whole interval |

Choose the kind from the request: "derive the derivative of ... and verify it" is `derivative`; "is F an antiderivative" or "integrate
... " is `antiderivative` or `definite_integral`; "show that ... = ..." is `identity`. A request that mixes several claims is several
claim objects. State the `domain` whenever the claim is true only on part of the real line (`ln(x)` for `1/x` holds on `x > 0` only);
with no domain (not allowed for an inequality) the numeric tier samples the default window [-5, 5] and skips points where a side is not real, so it can still refute
but cannot flag a domain failure, and the report says the verdict covers that window only. Statedness is per variable: a domain for a parameter only leaves every other variable unstated (default window, non-real points skipped, no symbol assumption, listed in the row's `domain_unstated` and bannered in the report); `domain_stated` is true only when every variable of the claim has a domain; the default `var` `x` counts as a variable of an identity only when the claim uses it; an inequality must name its variable in `var` (an unused `var` is unverifiable). With a partly stated domain, a point where a side is not real is skipped; complex agreement counts only when no domain is stated. A domain that is `null` or `{}` is no domain: an inequality with one is `unverifiable` (every variable needs a stated interval).

**Closed grammar** (anything else is `unverifiable`, never a pass): ASCII only; `+ - * / **` and `^` (which means power);
parentheses; the functions `sin cos tan cot sec csc asin acos atan acot sinh cosh tanh asinh acosh atanh exp log ln sqrt Abs abs sign`
(`log` and `ln` are natural; `log(x, b)` has base b); the constants `pi`, `E`, `I`, `oo`; decimals are read as exact rationals;
other names are variables; `diff` is allowed only in an ODE `equation` (a claim must be a closed form); Python keywords are refused. **No implicit multiplication (`2x`) and no implicit function application (`sin x`)**: both are ambiguous
(`sin x/x`, `1/2x`) and the parser refuses them. `e` is refused (it is a variable or Euler's number: write `E` or `exp(x)`).
A decimal literal with an exponent above 900 (`1e200000000`; the bound counts Python's underscore digit separators, so `1e20_000_000` too) is refused before it is built (it is bounded on the text, since building it is one uninterruptible call). A constant above about 900 digits, a number raised to a power above 1000 (towers such as `7**7**9` included), or an expression whose constant value would exceed about 900 digits (`10**1000`, `(10**1000)**5*x`: the size is read from the unevaluated tree, so small pieces that multiply up are caught) or `exp`, `sinh` or `cosh` of a constant above 1e4 in magnitude (`exp(exp(exp(exp(3))))`, `exp(-exp(10**900))`: checked innermost first, so the outer argument is never sized) is refused as `unverifiable`, reason `numbers_too_large`, before anything is evaluated (a size bound: evaluating it would hang or exhaust memory). A finite domain bound above 1e15 in magnitude (`1e999999999999`) is refused as `unverifiable`, reason `domain_bound_too_large`. The whole parse also runs under the per-claim deadline: a parse that outlives it is `unverifiable` with reason `parse_timeout`. Text is never evaluated as code: names are bound to sympy objects and nothing else, so `__import__` or an attribute access is
refused (the grammar admits no `.` except inside a number).

## 3. The two tiers (per kind)

**Symbolic, engine A (sympy).** Never read the claim's own derivation back; recompute it.

| kind | residual that must simplify to 0 |
|---|---|
| `derivative` | `diff(expr, var) - claimed` |
| `antiderivative` | `diff(claimed, var) - integrand` (compared by differentiation, so a constant of integration never fails a correct answer; Stewart 2015 ch. 4). `claimed` must also be continuous wherever the integrand is, checked for each parameter at its window's endpoints and midpoint (a stated window, else the default one); a jump is `discontinuous` (Jeffrey 1994, Mathematics Magazine 67(4):294-300) |
| `definite_integral` | `integrate(integrand, (var, lower, upper)) - claimed`; an unevaluated `Integral` is `unproved` |
| `limit` | `limit(expr, var, point, dir) - claimed`; an unevaluated `Limit` is `unproved` |
| `series` | `series(expr, var, point, n).removeO() - claimed`, expanded (the claimed text itself, so extra higher-order terms are not truncated away) |
| `ode` | `equation.subs(y(x), claimed).doit()` |
| `identity` | `lhs - rhs` |
| `inequality` | the solution set of `lhs op rhs` (`solve_univariate_inequality`) contains the interval; one variable only |

`simplify` reaching exactly 0 is `proved`. Anything else is `unproved`, **which is not a refutation**: deciding whether an
expression is identically zero is undecidable in general, so an unsimplified residual says nothing about falsity (Davenport,
Siret & Tournier 1988). A stated domain sets the symbol assumptions (`positive`, `negative`, `real`), so `sqrt(x**2) == x` is
proved on `[1, 2]` and refuted on `[-2, 2]`.

**Numeric (mpmath, `mp.dps = 50`).** Both sides are evaluated at seeded points; the derivative and the integral are taken
**numerically** (`mpmath.diff`, `mpmath.quad`), not read from sympy, so the tiers are independent.

- *Points.* The two endpoints and the midpoint of the stated interval, then seeded interior points (`random.Random(f"{DSA_SEED}:{id}")`,
  so the same request gives the same points), `n_points` in all (default 12; limits and series use their own approach points).
- *Away from singularities.* A point where either side is not finite, raises a division error or lies
  within 1e-6 (relative) of a real pole (asked per point, so periodic poles such as `tan` are fine) is **skipped and counted as skipped, never as a pass or a failure**. The midpoint of
  `[-1, 1]` for `sin(x)/x` is such a point (a removable singularity at 0): it is skipped, and the remaining points decide.
- *Strict inequalities.* Within the tolerance, the numeric tier evaluates `lhs - rhs` exactly at the rationalised sampled point. When sympy decides its sign, that sign decides the point for every op: an exact tie refutes `<` and `>`, and a wrong-signed gap below the tolerance refutes any op. When sympy cannot decide, a gap within the tolerance is never a counterexample. So `x*y > 0` on `[1e-15, 1]` is not refuted by a point where `x*y = 1e-30` (not an exact zero), but `x**2 > 0` on `[-1, 1]` is refuted at the midpoint `x = 0`; the symbolic tier decides strictness otherwise (a strict claim sympy cannot prove stays `inconclusive`).
- *Parameters.* A definite integral with parameters checks for an interior pole at each sampled parameter value (`interior_singularity`, not a branch-cut `engines_disagree`).
- *Tolerance.* `|a - b| / (1 + max(|a|, |b|))` at most 1e-25 (50 working digits leave 25 digits of margin for `diff`, `quad` and
  cancellation; Goldberg 1991). A limit is approached at h between 1e-9 and 1e-12 (or |x| between 1e12 and 1e16) and compared at
  1e-6, since the limit itself is never reached. A series is tested by the order of its remainder: `|f - g|/h**n` must stay bounded
  as h halves (it doubles when the claimed expansion is wrong by one order).
- *Domain.* On a **stated** real domain the claimed expression must itself be real where the reference side is real; if not, the
  tier reports `domain_violation` (`ln(x)` as an antiderivative of `1/x` on `[-5, -1]` is not real there; `ln(abs(x))` is). With a partly stated domain, a point where the claimed side (for an antiderivative, `F` itself, not only `f` and `dF/dx`) is not real is skipped.
- *Too few valid points* (fewer than 5, or fewer than planned when planned is smaller), an interval wider than 1e6 or unbounded, or
  an interior pole of a definite integral: `inconclusive`, with the reason. A wide interval never turns into a pass.

## 4. The verdict (the only place it is decided)

| symbolic | numeric | verdict |
|---|---|---|
| parse failure, unknown kind, missing field | not run | `unverifiable` |
| `discontinuous` (F jumps where f is continuous) | any | `refuted` |
| any | `domain_violation` | `refuted` |
| `unproved` or `timeout` | `fail` (a counterexample point) | `refuted`, counterexample recorded in `result.json` |
| `proved` | `fail` | `inconclusive` (the engines disagree; never reported as a pass; look for a branch cut or an ill-conditioned point) |
| `proved` | `pass` | `verified` |
| `unproved` | `pass` | `inconclusive` (no counterexample is not a proof) |
| `timeout` (the claim outlived its deadline) | `pass` or `inconclusive` | `inconclusive`, reason `symbolic_timeout` |
| parse failure, reason `parse_timeout` (the parse outlived the claim deadline) | not run | `unverifiable` |
| any | `inconclusive`, reason `numeric_resource` (an evaluation needs more memory than the kernel has) | `inconclusive` |
| any | `inconclusive`, reason `numeric_timeout` (the numeric tier outlived the claim deadline) | `inconclusive` |
| any | `inconclusive` | `inconclusive` |

An evaluation that runs out of memory is inconclusive (`numeric_resource`; a symbolic tier that does is `unproved`), never a crash.

The analyst never edits a verdict. `check math.verdicts_consistent` recomputes each verdict from the recorded tiers (`decide()` in
`checks/verify.py`), re-judges every claim on the host (each in a child process under a wall-clock limit of twice the per-claim deadline; a re-judge that exceeds it, or a child that dies before answering, is a recorded problem), fails a result whose `seed` differs from the step seed (`$run.seed`, bound in `checks.yaml`: a cell cannot pick its own), fails a row recorded as a symbolic `timeout` when the result records `claim_timeout_s: null` (no deadline was enforced) or when the host's full re-judge refutes it (a row recorded as `unverifiable` with reason `parse_timeout` is checked alike: no deadline recorded, or a host refutation, fails it; a host that finishes with any other verdict does not, so the cut kernel deadline never punishes a slower kernel; a row recorded as a numeric `numeric_timeout` is checked alike: no deadline recorded, or a host refutation, fails it; a host timeout does not; only a host refutation fails the row: an honest kernel timeout on a slower kernel is never punished; otherwise the numeric tier is compared), and fails a `result.json` whose verdict, counts or `unverifiable` rows
disagree with the table, whose approved `$params.claims` are missing or changed, or whose `revises` names a missing id.

## 5. The cell

One `sandbox.exec` call (`timeout_s` 200, at most the step's `sandbox_cpu_s`). A claim can need three phases (parse, symbolic, numeric) of the per-claim deadline, and a cell takes at most 8 claims (`maxItems`); the cell passes `budget_s=180`, which cuts the deadline to `180 // (3 * n_claims)` seconds per phase (recorded as `claim_timeout_s`), so the worst case fits the sandbox timeout and one hard claim never costs the other verdicts. The cell is a single call of the reference
implementation, so all 8 kinds, every guard and the closed grammar are the ones of section 3 and 4; there is no second
implementation to drift. The pack's `verify` module is not in the kernel image until M5-2k (no mount is claimed): until then the cell cannot run live and the pack is proved by its tests only. Collect `result.json` (name
`result`) in the same call that writes it.

```python
"""The verification cell (SKILL.md section 5): one call of the reference engine, `checks/verify.py`, for all 8 claim kinds.

`verify.py` is the pack's module that M5-2k puts in the kernel image (not importable before it; never pasted or
re-implemented); `DSA_SEED` and `DSA_OUT` are bound by the kernel. Set `claims` to the approved claims
(`$params.claims`, unchanged) and `N_POINTS` to `$params.n_points`.
"""
import json

from verify import verify_claims

claims = [{"id": "c1", "kind": "derivative", "var": "x", "expr": "x**2*sin(x)", "claimed": "2*x*sin(x) + x**2*cos(x)",
           "domain": {"x": [-3, 3]}}]
N_POINTS = 12
result = verify_claims(claims, seed=DSA_SEED, n_points=N_POINTS, budget_s=180)  # the 200 s cell less a margin  # noqa: F821  (DSA_SEED is bound by the kernel)
json.dump(result, open(f"{DSA_OUT}/result.json", "w"), indent=1)  # noqa: F821
print(json.dumps({k: v for k, v in result.items() if k != "claims"}))
for r in result["claims"]:
    print(r["id"], r["verdict"], r["symbolic"]["status"], r["numeric"]["status"])
```

## 6. The report

`templates/derivation_report.md`: one line per claim, the claim id and `verdict:` together, then the symbolic residual, the numeric
status, the number of valid points and the largest discrepancy; the derivation labelled as the analyst's own; and
`## Assumptions and limitations` with a `Unit of analysis:` line ("no dataset; each claim is judged on its stated domain"), the domain
(with a banner when it was not stated), the seed, `n_points`, the sympy and mpmath versions and the skipped-point counts. Report a
refuted claim with its counterexample and, if useful, a corrected claim under a new id with `revises`, judged in the same call. Say what a verdict
does not cover: an ODE solution with free constants is checked to solve the equation, not to be the general solution.

## 7. Pitfalls

Comparing antiderivatives by text (they differ by a constant); ignoring the domain (`ln x`, `sqrt(x**2)`, `1/x` across 0); sampling
the singular point itself and counting the failure; treating a symbolic `unproved` as `refuted`, or a numeric match as a proof;
a numeric tier at 15 digits (cancellation near a removable singularity then fails correct claims); `^` read as XOR; implicit
multiplication; `e**x` written with a bare `e`; a definite integral across an interior pole (`1/x**2` on `[-1, 1]` is divergent,
not `-2`); a slowly converging limit judged by sampling (a symbolic proof then stands as `inconclusive`).

## 8. References

Meurer et al. 2017 *SymPy: symbolic computing in Python*, PeerJ Computer Science 3:e103 · Johansson et al. 2013 *mpmath: a Python
library for arbitrary-precision floating-point arithmetic* (v1.3 documentation: `diff`, `quad`, `workdps`) · Davenport, Siret &
Tournier 1988 *Computer Algebra* (zero equivalence is undecidable in general) · Goldberg 1991 *What every computer scientist should
know about floating-point arithmetic*, ACM Computing Surveys 23:5 · Stewart 2015 *Calculus* (antiderivatives, improper integrals,
domains).
