# ADR-0011: Journal call keys include the run id

| | |
|---|---|
| Status | Accepted by the lead under the owner's delegation (2026-11-03); owner review open (`docs/notes/DECISIONS.md` L-18) |
| Date | 2026-11-03 |
| Decides | The `call_key` encoding: M1 contract §2.5 (M1-D7) and TRD [Plan IR](../TRD.md#plan-ir). CONSENSUS D7's "`step_key`/`call_key` idempotency" is kept |

## Context
- TRD Plan IR derives `call_key = sha256(step_key ‖ attempt ‖ call_seq)`. M1 §2.5 (M1-D7) encodes it as
  `sha256(f"{step_key}:{attempt}:{call_seq}")`.
- M1-D25 (pre-build review, `d36bc64` on `claude/milestone-m1-7bda7d`) made `step_key` independent of the run, so that
  memo carry-over and fork reuse can fire. Before it, `step_key` hashed the whole plan digest, which carried the run id
  through `RunInput.alias`.
- `core.journal` is keyed by `call_key` alone (M1 migration `0001_core_tables.sql`), and `durable_call` looks a call
  up by `call_key` (M1 §9.2, phase (a) step 3). The outbox dedupes L3+ writes on `call_key` too (TRD `dedupe_key`).
- Together, two runs of the same request on the same data compute equal call keys:
  - Run B's `durable_call` returns run A's recorded response, so B makes no new call (TRD's rerun with fresh
    samples breaks), writes no journal row of its own and is not charged.
  - A's error rows raise `RecordedCallError` in B.
  - A fork that re-runs a step its parent failed hits the parent's rows.
  - B's L3+ external writes are deduplicated against A's and never happen.

  Found by track M3a while freezing its contract, from the committed files.

## Decision
- `call_key = sha256(f"{run_id}:{step_key}:{attempt}:{call_seq}".encode("ascii")).hexdigest()`. Identifiers contain
  no `:`.
- Within a run, attempt numbers are unique per `(run_id, step_id)` across revisions (M3a's contract), so a replan
  cannot reach an earlier revision's rows by restarting attempts at 1.
- Work is reused across runs only through the step memo, keyed by `step_key` (M1-D25), never through the journal.

## Consequences
- M1 amends §2.5 and M1-D7. `canonical.py` (M1-2) and `substrate_reconciler.py` with `substrate_fake.py` (M1-7)
  compute the new key, with tests showing that:
  - two runs of one plan get disjoint call keys and both make their calls;
  - a fork that re-runs a failed step makes fresh calls.
- TRD Plan IR's formula gains `run_id` when M1 merges.
- `replay --audit` is unchanged: the same run gives the same keys.
- ADR-0001 item 4's lookup ("`call_key` + input digest") is unchanged; the input digests are already inside `step_key`.
- No migration change: `call_key` stays `text PRIMARY KEY` with the same check.

## Alternatives considered
| Option | Why not |
|---|---|
| Key the journal by `(run_id, call_key)` | the same effect with more DDL churn: the primary key, its foreign keys and the outbox `dedupe_key` |
| Keep cross-run equality as a response cache | it silently skips calls, charges, errors and external writes; reuse must be explicit, through the memo |

## Follow-ups
- M1 applies this before it closes, and before tracks merge its build; it reports the commit hash to the lead.
- Owner review: `docs/notes/DECISIONS.md` L-18.
