# Gates and pre-registration

A gate is a point where you decide. Intellix places gates where a decision changes what the analysis may claim, costs
money, or touches something outside the project. A gate blocks only its own branch of the plan: other steps keep
running while it waits.

## Pre-registration, locked at the plan gate

A confirmatory analysis (an A/B readout, a held-out model evaluation) is easy to bend after the fact: try another test,
another metric, another split, and report the one that worked. Intellix removes that freedom by writing the analysis plan
down before the outcome is seen and locking it into the plan digest.

A cookbook's `preregistration` block ([COOKBOOKS §1.2](../COOKBOOKS.md#12-the-pre-registration-block)) names what is
locked:

- the primary metric and the hypotheses, each with its α and sidedness;
- the multiplicity correction and the stop rule;
- for modeling work, the cross-validation scheme, the baselines and the **holdout fingerprint** (a hash of the held-out
  keys, so the evaluation can prove it scored exactly the rows that were set aside).

Everything before the **lock point** must be outcome-blind: the profiler may describe the data, but not the outcome by
arm. The validator rejects a plan whose pre-lock profiling is not marked outcome-blind.

After the lock, a change to any locked field is a `plan.deviation` event that you must acknowledge. Exploratory results
are labeled as such and cannot support a confirmatory claim.

Checks enforce the lock at run time, not only at compile time. The ML packs carry `stat.prereg_followed` and
`model.holdout_fingerprint_match` (`src/ds_agents/checks/method.py`, `skills/ml.validation_design/checks/`). In one
classifier demo run the model echoed the pre-registration back without its `primary_metric`, and
`stat.prereg_followed` failed the step and opened a review gate rather than letting the run continue
(`docs/notes/DECISIONS.md`, entry L-167, run 9).

## The gate kinds

From [TRD § Gates and questions](../TRD.md#gates-and-questions):

| Gate | Opened when | Default on timeout |
|---|---|---|
| `plan` | a T2 or T3 plan is compiled (T1 only for L2 and above) | approve only if the auto-approve policy holds, else stays open |
| `approve_l2` | a step wants undeclared network egress or a paid call | reject |
| `approve_l3` | an external write | reject |
| `confirm_l4` | a destructive action, with the exact list of objects echoed | reject; never pre-approved |
| `deviation` | a confirmatory step departs from the lock | reject (keep the lock) |
| `method_choice` | a decision-table tie the model could not settle | the table's tie order, flagged |
| `report` | after the grounding pass | approve if the critic passed, else stays open |

Each decision carries the `payload_sha256` of what you saw. A decision against a stale payload is rejected with
`conflict`, so you can never approve a plan that changed under you.

Auto-approval exists for low-risk plans within a USD ceiling and at most side-effect level L1. It is never silent: it
emits `gate.decided` with `decided_by: auto:<policy>`. A T2 plan in which the planner wrote a free-form `json`
parameter (for example the claims a derivation step will judge) always opens a manual plan gate.

## Side-effect levels

| Level | Meaning | Approval |
|---|---|---|
| L0 | read and compute | none |
| L1 | write the project workspace | none |
| L2 | network egress or paid calls | at the plan gate, within budget |
| L3 | external write or vault ingest | gated; executed once through the outbox |
| L4 | destructive (delete, drop, overwrite external) | confirmed per action; never auto-approved, never pre-approved |

## Questions

When a step needs something only you know (which column is the arm, which arm is control), it asks. Questions are
batched per step into one card, each with options, a default and the consequence of the default. If you do not
answer, the default applies after a timeout and a `question.defaulted` event records that it did. A defaulted answer is
never cited as evidence.

Next: [the sandbox](sandbox.md).
