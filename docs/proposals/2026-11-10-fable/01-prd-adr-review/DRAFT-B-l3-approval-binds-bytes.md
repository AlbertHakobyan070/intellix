# ADR-DRAFT-B: An L3 approval binds the canonical argument digest of the write

| | |
|---|---|
| Status | DRAFT (proposal by Fable, 2026-11-10; not decided) |
| Date | 2026-11-10 |
| Decides | The reading of CONSENSUS **D17** ("L3 external write … gated, outbox, at most once") and ADR-0001 item 6 (outbox) with respect to what an approval covers; closes the accepted limit of DECISIONS L-66 and the last bullet of `docs/notes/M3b.md` "Open after M3" |

## Context

- DECISIONS L-66 (2026-11-07), after M3-7's adversarial passes: "The limit is accepted: a retry whose model rewords any
  byte of the args is a new write under the same approval, to be revisited with M4's first L3 tool." M3b-D36 records the
  write identity and sweep.
- M4 wires only the `publish` effect (B-48, `docs/contracts/M4b.md`) and declares no L2 or new L3 tool (`docs/contracts/M4a.md`
  §14), so the revisit has not happened. M5 freezes the agent profiles; the data_engineer holds `data.sql_write`,
  `git.push`, `dashboard.publish` (`docs/TRD.md` line 1246), and `vault.ingest` has no consumer yet.
- Gate decisions are already bound to a payload: `POST /api/gates/:gid` carries `payload_sha256` and a stale sha is a
  conflict (`docs/TRD.md` line 1300; M3-6 acceptance). The gap is between the approved payload and the bytes the outbox
  later executes after a retry.
- Guarantees: "external writes (L3+) go through the outbox, at most once" (CLAUDE.md) holds per write identity. "Every
  external write is gated" (PRD §3, SPEC §1) is the one at risk: the owner approved bytes A and bytes B ran.

## Decision (proposed)

1. **Approval digest.** When a step requests an L3 write, the runtime computes `approval_digest = sha256(RFC 8785 canonical
   JSON of the tool's validated arguments with the tool's `approval_excluded` fields removed)`. The gate card shows the
   arguments and names the excluded fields. The gate row stores `approval_digest`.
2. **Excluded fields.** A tool schema may mark fields `approval_excluded` (generated ids, timestamps, idempotency tokens).
   The list is part of the tool's frozen contract and of the gate card text. Nothing that names a target (table, path,
   repository, host, row filter) may be excluded; V-code at tool registration.
3. **Outbox check.** The outbox claim (`pending → in_flight`, one fenced transaction, ADR-0001 item 6) recomputes the digest
   of the row's arguments and compares it with the gate's. A mismatch leaves the row `pending`, appends
   `outbox.approval_mismatch` with the field-level diff (names and digests, never raw values under `redacted`), and opens a
   new `approve_l3` gate whose card shows the diff ("the retry changed `table` from `a` to `b`"). The step waits on that
   gate like any in-step gate (branch-local).
4. **Approval reuse.** An approval is spent by one `done` or `unknown` outbox row. A second write with an equal digest in
   the same attempt is a duplicate and is refused (the dedupe key already does this); in a later attempt it is a new write
   needing a new approval, because the first may have executed (`unknown`).
5. **Hooks** (D22) auto-approve only on an identical plan digest already; this adds that the L3 arguments' digest must also
   equal the first run's, else the hook's run stops at the gate.

## Consequences

- One more field on gate rows and outbox rows (additive migration), one event kind, one V-code, a change to the gate card
  renderer. `substrate_reconciler.py` is frozen until 11-13; the comparison lives in the outbox claim path, which M3-7 owns,
  so this is an amendment after the freeze or a new module the claim calls.
- Cost to the owner: one extra tap when a retry legitimately rewords a write. In exchange, what the owner approved is what
  runs.
- Replay: the digest is a pure function of recorded arguments, so `replay --audit` reproduces it.
- Alternative behaviour (fail the attempt instead of re-gating) is one line in the outbox check; open question 2 in
  `review.md` asks the owner which they prefer. Default here: re-gate.

## Alternatives considered

| Option | Why not |
|---|---|
| Keep L-66's limit (approval covers the step, not the bytes) | the owner approves what they did not see; weakens "every external write is gated" |
| Pin the arguments at approval and execute the pinned bytes on retry | a retry exists because the first attempt failed; executing stale arguments can be wrong (a table the model learned does not exist) |
| Forbid retries of steps that hold L3 tools | loses recovery after transient errors; the common case is a provider timeout before any write |
| Compare the full argument bytes without exclusions | every generated id or timestamp would re-gate |

## Follow-ups

- Lead: decide whether this is an M5 amendment (first agents with L3 tools) or M6 (first consumer of `data.sql_write`/`vault.ingest`).
- Architect: gate and outbox fields, event kind `outbox.approval_mismatch`, tool-schema `approval_excluded`, the V-code,
  card text; hermetic tests: a reworded retry re-gates and never writes; an excluded-field change writes once; replay equal.
- Docs keeper: SPEC §10 L3 row, TRD Security and Gates, PRD FR-13 clause.
