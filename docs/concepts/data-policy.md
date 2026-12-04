# Data policy

Each project carries a data policy that decides what a cloud model may see of its data. The policy is copied onto every
run and enforced in code at two points, not left to prompt instructions.

## The three policies

| Content entering a prompt | `cloud_ok` | `redacted` | `local_only` |
|---|---|---|---|
| schema, dtypes, aggregates (n ≥ 10 per cell) | yes | yes | local models only |
| sample rows | at most 20, PII columns masked, values cut to 64 characters | none | local models only |
| free-text columns | PII spans masked | omitted | local models only |
| small aggregate cells (n < 10) | shown | suppressed as `<10` | local models only |
| tracebacks | values scrubbed | values scrubbed | local models only |

The full table is in [TRD § Data policy](../TRD.md#data-policy).

## Where it is enforced

1. **The egress filter** (`src/ds_agents/policy/data_policy.py`) sits in front of every prompt that carries content
   derived from the data, including what a kernel cell printed or wrote. PII masking runs inside the kernel
   (presidio is in the `ds-py` image), so raw values never leave the sandbox to be filtered.
2. **The engine facade.** Every model call goes through `ds_agents.llm.complete(role, ..., data_policy=...)`; no other
   module imports a provider SDK. Under `local_only` the facade refuses every engine whose provider is not marked
   `locality: local`, as a recorded failed attempt, before any request is sent. The compiler also rejects a
   `local_only` plan whose roles have no local engine.

Secrets are scrubbed from every prompt and log line whatever the policy, and they live only in the containers'
environment, never in a sandbox.

## Knowledge routes obey it too

A route the policy forbids is skipped with a named banner rather than silently: `local_only` refuses ARGUS
(`argus_refused_policy`) and the web (`web_refused_policy`), and the vault follows its own retrieval locality
(`noetrix_refused_policy`). See [knowledge and evidence](knowledge.md).

## Memory respects the strictest policy

Project memory (past decisions, answered questions) is read only from episodes written under a policy no stricter than
the current run's. Loosening a project later never hands a run what an older, stricter run wrote.

## A known limit under `redacted`

Under `redacted`, a step sees aggregates only through a data profile. In the modeling cookbook, the key tables that
the split step stages (the held-out and purged keys) have no profile, so every step after the split is blind and the
model card reports no number. This is named gap **C1-G3** (`docs/notes/DECISIONS.md`, L-167). A fix (profile or exempt
one-column key tables) changes what reaches a cloud model, so it waits for a security review. The C1 demos ran their
synthetic data in a `cloud_ok` project for that reason.
