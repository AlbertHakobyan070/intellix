---
id: math.derive_verify
version: 1.4.3
title: Derive and verify — a derivation is written by the analyst and judged by sympy and mpmath
area: math
status: stable
tier_min: T1
desk: analyst.maths
explain:
  plain: "Checks a mathematical result such as a derivative, an integral, a limit or a solved equation. The answer is never simply trusted: it is worked out again and tested with numbers, and you get a verdict for each claim."
  technical: "The analyst writes the derivation; each claim is parsed into sympy and re-derived or its difference simplified, then evaluated with mpmath at fifty digits at seeded points inside the stated domain. A claim that cannot be parsed is unverifiable and one the two tiers cannot settle is inconclusive; neither is ever a pass."
match:
  intents: [derive_verify, verify_derivation, symbolic_math]
  keywords: [derive, derivation, derivative, antiderivative, integral, limit, series expansion, taylor, differential equation, ode, identity, inequality, prove, verify, check my]
  data_kinds: [none]
  question_kinds: [derivation, method]
params:
  claims: {type: json, required: true, description: "a list of 1 to 8 claim objects, written at the plan step and shown at the plan gate. Every claim has: id (unique, 1 to 40 characters from A-Z a-z 0-9 _ . -, e.g. c1); kind (one of the kinds below); var (optional, default x: the variable of the claim); domain (optional {variable: [lo, hi]}, required for an inequality, state it whenever the claim holds only on part of the real line, and for definite_integral, limit and series it names the parameters only, never the integration, limit or expansion variable); revises (optional: the id of an earlier claim this one corrects, as a new claim, never a replacement). Every expression field (expr, claimed, integrand, lower, upper, point, lhs, rhs, equation) is a JSON string in a closed grammar, numbers included (\"0\", \"3\", \"oo\", never the JSON number 0); order is a JSON integer; domain bounds and initial_conditions at/value may be numbers or strings (\"oo\", \"-oo\"). Grammar: + - * / ** and ^ (power), explicit * (no 2x), function arguments in parentheses (no sin x), functions sin cos tan cot sec csc asin acos atan acot sinh cosh tanh asinh acosh atanh exp log ln sqrt Abs sign, constants pi E I oo, decimals exact, E for Euler number (never a bare e). Fields per kind: derivative: expr, claimed (d(expr)/d(var) equals claimed). antiderivative: integrand, claimed (claimed is a real antiderivative of integrand on the domain). definite_integral: integrand, lower, upper, claimed (oo allowed as a bound). limit: expr, point (a number or oo, as text), direction (+, - or both), claimed (a symbolic point or a claimed that contains the variable is unverifiable). series: expr, point (a finite number as text; oo is not supported), order (an integer 1 to 10), claimed (the expansion through order - 1). ode: equation (left side, right side 0, written with diff(y(x), x, 2)), function (y), claimed (a function of the variable; other names are free constants), optional initial_conditions [{at, value, order}], only with a particular solution (claimed has no free constants left; write exp(x), not C1*exp(x)). identity: lhs, rhs. inequality: lhs, op (<, <=, > or >=), rhs, domain, and var naming the variable. Full definition: skills/math.verify/SKILL.md section 2.",
    label: "Claims to check",
    explain: {plain: "The results to check, such as a derivative or a limit. The crew writes them out from your request at the planning step, and you see them before anything runs.",
      technical: "A list of one to eight claim objects (skills/math.verify/SKILL.md section 2), written at the plan step and shown at the plan gate; each is judged by the symbolic tier and the numeric tier."}}
  kind: {type: enum, values: [derivative, antiderivative, definite_integral, limit, series, ode, identity, inequality], default: null, description: "the claim kind when the request is one claim; null means it is read from the request",
    label: "Kind of claim (optional)",
    explain: {plain: "What kind of result you want checked, when your request is a single one. Leave it empty and it is read from your request.",
      technical: "The claim kind of a one-claim request, which decides how the claim is re-derived and compared. Empty: the kind is read from the request."},
    value_labels: {derivative: "Derivative", antiderivative: "Antiderivative (indefinite integral)", definite_integral: "Definite integral", limit: "Limit", series: "Series expansion", ode: "Solution of a differential equation", identity: "Identity (two expressions are equal)", inequality: "Inequality on an interval"}}
  n_points: {type: int, min: 5, max: 50, default: 12, description: "sample points per claim for the numeric tier (endpoints and midpoint included)",
    label: "Number of numeric test points",
    explain: {plain: "How many points each claim is also checked at with numbers, as a second check next to the algebra. More points take longer.",
      technical: "Seeded sample points per claim for the numeric tier (mpmath at fifty digits inside the stated domain), endpoints and midpoint included."}}
requires: []
produces:
  - {name: result, kind: result.json, schema: math_verify_result.v1}
  - {name: report, kind: report.md, deliverable: true}
preregistration: null
skills: [math.verify]
steps:
  - id: verify
    title: derive, parse the claims, run both tiers, write result.json and report.md
    kind: agent_task
    agent: analyst
    desk: maths
    skills: [math.verify]
    inputs: []
    outputs:
      - {name: result, kind: result.json, schema: math_verify_result.v1}
      - {name: report, kind: report.md}
    tools: [sandbox.exec, artifact.write]
    side_effect_max: L1
    acceptance:
      - {check: math.verdicts_consistent, on_fail: retry, args: {n_points: $params.n_points, claims: $params.claims}}
      - {check: critic, rubric: skills/math.verify/rubrics/derivation.v1.md, min_score: 0.7, blocking: true}
    budget: {usd: 0.20, tokens: 90000, wall_s: 240, tool_calls: 12, sandbox_cpu_s: 200}
    retry: {max_attempts: 2, on: [transient, acceptance_failed], fresh_context: true}
    on_exhausted: ask_owner
    eta_prior: {p50_s: 75, p90_s: 200}
budgets:
  T1: {usd: 0.25, wall_s: 300}
  T2: {usd: 0.80, wall_s: 1200}
eta_priors:
  verify: {p50_s: 75, p90_s: 200}
knowledge:
  noetrix_queries: ["symbolic differentiation and simplification zero equivalence", "mpmath arbitrary precision numerical differentiation", "antiderivative on a domain with a singularity"]
  argus: never
goldens: [goldens/known_truth_all_kinds.yaml, goldens/trap_wrong_derivative.yaml, goldens/trap_antiderivative_constant.yaml, goldens/trap_domain_log.yaml, goldens/trap_unparseable.yaml, goldens/trap_removable_singularity.yaml, goldens/trap_wide_interval.yaml, goldens/trap_antiderivative_jump.yaml, goldens/trap_series_extra_terms.yaml, goldens/trap_inequality_no_domain.yaml, goldens/trap_bound_rounding.yaml, goldens/trap_diff_not_an_answer.yaml, goldens/trap_antiderivative_jump_no_domain.yaml, goldens/trap_parameter_domain.yaml, goldens/trap_never_raises.yaml, goldens/trap_closed_grammar.yaml, goldens/trap_ode_initial_condition_pi.yaml, goldens/trap_limit_series_param_domain.yaml, goldens/trap_ode_param_domain.yaml, goldens/trap_strict_inequality_tiny_gap.yaml, goldens/trap_huge_integer.yaml, goldens/trap_param_interior_pole.yaml, goldens/trap_exp_tower_domain.yaml, goldens/trap_huge_bound.yaml]
changelog:
  - {version: 1.4.3, date: 2026-11-27, note: "the claims param description now states the claim shape (id, kind, var, domain, revises and each kind's own fields, as skills/math.verify/SKILL.md section 2 defines them) because the planner reads param descriptions and never the SKILL.md; description only: no step, check or golden changes"}
  - {version: 1.4.2, date: 2026-11-24, note: "plain and technical explanations, plain labels and value labels for the cookbook and every param (ADR-0018 3.1, M5a Revision 21); display only: no prompt, compiler stage or decision table reads them, so the plan is unchanged"}
  - {version: 1.4.1, date: 2026-11-17, note: "the acceptance entry of math.verdicts_consistent passes n_points and claims as args from the plan's params, and the math.verify registry binds them through args, so the check reads the values the plan gate froze (M5a Revision 16, M5-2 ruling 2 (b))"}
  - {version: 1.4.0, date: 2026-11-10, note: "closing fix (M4b Revision 16): a finite domain bound above 1e15 in magnitude is refused by name (domain_bound_too_large, unverifiable) instead of building a huge number; limitations state the 8-claim cap is enforced by the cell only and that the pack's verify module is not in the kernel image until M5-2k (draft, not in M4b's live set); stale 1.2.0 note corrected"}
  - {version: 1.3.0, date: 2026-11-10, note: "review fixes round 2 (M4b Revision 16): the antiderivative continuity check runs per parameter point (a parameter no longer hides a jump); exp, sinh and cosh of a constant above 1e4 are refused before they are sized, and an OverflowError inside sympy is unproved, never a crash; a parse_timeout row has its own check branch; the default var counts as a variable of an identity only when the claim uses it, and an inequality must name its variable in var (an unused var is unverifiable); a MemoryError in a tier is inconclusive (numeric_resource) or unproved, never a crash; a claim cap of 8 and underscore digit separators in a literal's exponent are bounded; analyst.maths charter"}
  - {version: 1.2.0, date: 2026-11-10, note: "review fixes (M4b Revision 16): parameter domains honoured for limit, series and ode constants in the numeric tier; inside the tolerance the exact sign decides a point for every inequality op (an exact tie refutes < and >); the parser bounds integer constants and exponents (refused, never a hang); the interior-pole guard runs per sampled parameter point; the host re-judge runs under a wall-clock limit; the verdict table in the docstring lists the timeout rows; underscore digit separators in an exponent are bounded; the realness of an antiderivative's claimed side is checked; numeric_timeout rows have their own check branch; at most 8 claims per cell and a cell budget that cuts the per-phase deadline; the default var counted only when the inequality used it (revised in 1.3.0: an inequality must name its var)"}
  - {version: 1.1.0, date: 2026-11-10, note: "review fixes: claims required and locked at the plan gate, n_points bound; bounds parsed at 50 digits; diff only in ODE equations; antiderivative jump check without a stated domain; parameter domains honoured; no crashes on ode/series; a timeout no longer hides a counterexample; keywords refused, abs allowed; ODE initial conditions parsed alike in both tiers"}
  - {version: 1.0.0, date: 2026-11-10, note: "first version: one sandbox.exec step; sympy re-derivation plus an mpmath 50-digit numeric tier; no math.verify tool until M5"}
---

# Derive and verify

## Purpose

Let the owner ask for a derivation (a derivative, an antiderivative, a limit, a series, a solved ODE, an identity, an
inequality) and get back not just an answer but a verdict on it. The analyst writes the derivation; **it is never trusted**.
Each claim is parsed into sympy, re-derived or its difference simplified (engine A), and evaluated again with mpmath at 50
digits at seeded points inside the stated domain (the numeric tier). A claim that cannot be parsed is `unverifiable`, never a
pass; a claim the two tiers cannot settle is `inconclusive`, never a pass.

## When to use, when not

Use it for closed-form calculus and algebra claims in one or a few variables, including the owner's own derivation to check.
Do not use it for statistics (use the stats cookbooks), for linear-algebra numerics or optimisation (`math.linear_algebra_numerics`,
`math.optimization_numerics`, Wave 4), or for proofs by induction or existence statements: the cookbook judges equalities,
limits, expansions, ODE solutions and inequalities on an interval, nothing else. It takes no dataset, so it has no profiler step.
M4b-D6 registers no `math.verify` tool in M4 (it answers `not_implemented` until M5), so verification runs as this one
`sandbox.exec` step following the pack's procedure.

## Procedure

### `verify`

0. **Lock the claims at the plan gate.** `$params.claims` is required: the plan step writes the claims (ids, kinds,
   expressions, domains) and `n_points` into the approved plan params, so the gate shows exactly what will be judged. The
   `verify` step takes them unchanged: it may not add, drop, narrow or re-domain an approved claim.
1. **State the claims.** Use the approved `$params.claims` (the claim objects of the pack's `SKILL.md` section 2: an `id`, a
   `kind`, the expressions as text in the closed grammar (`**` or `^` for power, explicit `*`, function arguments in
   parentheses, `E` for Euler's number), and a `domain` whenever the claim holds only on part of the real line).
   Write the derivation (the working, step by step) in the report as the analyst's own text.
2. **Run both tiers in one cell** (`sandbox.exec`, `timeout_s` 200, at most the step's `sandbox_cpu_s`): the cell of
   `skills/math.verify/templates/verify_cell.py` calls `verify_claims` of the pack's `checks/verify.py` (the cell of M5-2k; no
   second implementation) with the seed `DSA_SEED` and `$params.n_points` points. It writes `result.json` (schema
   `math_verify_result.v1`, with seed, `n_points` and the sympy and mpmath versions) into `DSA_OUT`; collect it in the same
   call and print the verdict line of every claim. A claim whose symbolic tier outlives its deadline still gets the numeric tier:
   a counterexample makes it `refuted`, otherwise it is `inconclusive` (`symbolic_timeout`); the others keep their verdicts.
3. **Read, do not decide.** The verdict of each claim is the one in `result.json`; the table in `SKILL.md` section 4 decides it
   and nothing else may; `math.verdicts_consistent` re-judges every claim on the host and fails a result whose approved claim
   is missing or changed, or whose `n_points` differs from the plan. It runs from M5-2; until then the critic is the only
   gate and the report says so (the limitations line). A `refuted` claim is reported with its counterexample point. A corrected claim gets a **new id** and
   `revises: <id>`, and all claims (the original included) are judged together in one `verify_claims` call; the refuted claim
   stays in the result.
4. **Report.** `report.md` follows `skills/math.verify/templates/derivation_report.md`: the summary, one line per claim with
   `verdict:`, the derivation, and `## Assumptions and limitations` with the `Unit of analysis:` line, the domain (a banner when
   it was not stated), the seed, `n_points`, the library versions and the skipped-point counts. Every number is copied from the
   cell output or the request.

## Interpretation language

"The derivative `2*x*sin(x) + x**2*cos(x)` is verified: sympy reduces `diff(x**2*sin(x), x)` minus the claim to 0, and the two
sides agree to 50 digits at 12 seeded points in [-3, 3]." "The claim `2*x*cos(x)` is refuted: the sides differ at x = 1.2,
where the derivative is 1.5 and the claim is 0.7." "`ln(x)` as an antiderivative of 1/x on x < 0 is refuted: it is not real
there; `ln(abs(x))` is." "Inconclusive: sympy could not prove it and no counterexample was found; a numeric match is not a
proof."

## Pitfalls

Limits of this version. The skill-pack code is not importable in the kernel until M5-2k delivers the pack's `verify` module into
the kernel image (the ds-py image holds only `dsa_kernel`; the container mounts only `/work` and `/data/in`), so the cell's
`from verify import verify_claims` raises `ModuleNotFoundError` today: `math.derive_verify` cannot run live before M5-2k. Until then it is proved by the
pure half and the pack tests only, stays draft, and is not in M4b's live set (B9). The "1 to 8 claims" limit cannot be enforced
at the plan gate (the param grammar has no `max_items` for json params, B-62): a plan with more than 8 claims passes the gate
and is refused by the cell. A finite domain bound above 1e15 in magnitude is refused by name (`domain_bound_too_large`).

Comparing antiderivatives by text instead of by differentiation (they differ by a constant); verifying a formula on the wrong
domain (`1/x` and `ln x`); sampling a removable singularity (`sin(x)/x` at 0) and counting the failure; trusting a numeric match
over a symbolic non-zero; reading `inconclusive` as "probably true"; an interval so wide that the sample says nothing; implicit
multiplication (`2x`) and bare function application (`sin x`), which the grammar refuses on purpose; a limit approached too
slowly for the numeric tier (a symbolic proof then stands as `inconclusive`, not `refuted`).

## References

Meurer et al. 2017 (SymPy, PeerJ Computer Science 3:e103) · Johansson et al. 2013 (mpmath 1.3) · Davenport, Siret & Tournier
1988 (Computer Algebra, zero equivalence) · Goldberg 1991 (ACM Computing Surveys 23:5, floating-point comparison) · Stewart
2015 (Calculus, domain and improper integrals).
