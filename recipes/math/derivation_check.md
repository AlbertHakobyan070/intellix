---
id: derivation_check
title: "Is my derivation right?"
cookbook: math.derive_verify
tier: T1
fit: great
good_for: [a derivative, an antiderivative, a definite integral, a limit, a Taylor series, a solved ODE, an identity, an inequality on an interval]
not_for: [statistics (use the test recipes), proofs by induction or existence claims, matrix factorisations or solver choice (later math cookbooks)]
attach: []
template: >-
  {statement}. Verify it.{domain_note}
slots:
  statement:   {type: text, required: true, example: "Derive the derivative of x^2 sin x"}
  kind:        {type: enum, values: [derivative, antiderivative, definite_integral, limit, series, ode, identity, inequality], default: null}
  domain_note: {type: text, example: " It should hold for x between 1 and 5.", default: ""}
you_get: [a report with one verdict per claim (verified, refuted, unverifiable or inconclusive), the symbolic residual, the numeric check at 50 digits, a counterexample for every refuted claim, result.json]
typical: {eta: "1-3 min", cost_usd: "0.05-0.20", gates: [], label: rough}
example_request: "Derive the derivative of x^2 sin x and verify it."
visual: {studio_clip: null, dag: auto, samples: []}
---

## When to use it

You have a closed-form result (yours or a model's) and want to know whether it is right, on which domain, and how sure the
check is. The crew writes the derivation; two independent engines then judge it, so a mistake cannot pass on the crew's own say-so.

## How to phrase it (good and bad examples)

- Good: "Derive the derivative of x^2 sin x and verify it." / "Is ln(x) an antiderivative of 1/x for x < 0?" / "Check that
  sin(x)/x tends to 1 as x goes to 0." Name the domain when the result only holds on part of the line.
- Bad: "Check my maths" with no formula (the crew will ask for one); a proof by induction (not a fit).
- Write formulas plainly: `x^2*sin(x)`, with `*` between factors and brackets around function arguments. `2x` and `sin x` are read
  as ambiguous and come back `unverifiable` rather than guessed.

## What the crew will ask you

Usually nothing. If the request has no formula, or an ambiguous one, it asks you to restate it. The domain is asked only when the
claim looks true on part of the real line.

## What you get, and how to read it

A report with one line per claim: `verified` (a symbolic proof and a numeric agreement), `refuted` (a counterexample, or not real on
your domain), `unverifiable` (the formula could not be read unambiguously), or `inconclusive` (no counterexample, but also no proof,
or the interval was too wide to say). Only `verified` means checked; `inconclusive` is not "probably fine".

## Pitfalls

An antiderivative is checked by differentiating, so `sin(x) + 7` is accepted for `cos(x)`; a result true only for positive x needs the
domain stated; a solved ODE with free constants is checked to solve the equation, not to be the general solution.
