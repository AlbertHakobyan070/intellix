# ADR-DRAFT-E: The OOM retry climbs only to a profile admission can satisfy

| | |
|---|---|
| Status | DRAFT (proposal by Fable, 2026-11-10; not decided) |
| Date | 2026-11-10 |
| Decides | CONSENSUS **D5** ("one retry on a larger profile after OOM") and SPEC §13's kernel-OOM row; closes ADR-0006's open follow-up on the `large` profile |

## Context

- SPEC §13 (line 234): "kernel OOM: one retry on a larger profile; then the step's policy". D5 says the same;
  `RetryPolicy.larger_profile_on_oom` is a frozen M1 field (ADR-0008 Context).
- `docs/adr/0006-wsl2-memory-budget.md` lines 98–100: "a `large` kernel (16 GiB) cannot be admitted on a 16 GB host at all.
  Admission control must refuse it, or the profile table must change." Its Result (lines 189–208): cap 11 GB, kernel budget
  8 GiB, "one `medium` kernel". Follow-up (line 211) open.
- `docs/TRD.md` lines 1012–1016: when a kernel does not fit, idle kernels are stopped; "if it still does not fit, the request
  queues and emits `sandbox.queued`, and the ETA shows waiting for sandbox memory".
- ADR-0008 (Proposed sections) is where offload to a bigger machine would be decided; M4 only records resource fields.

So on the owner's PC a `medium` kernel that hits its 8 GiB limit retries on `large`, which the budget can never admit. The
request queues with an ETA that cannot be met, or is refused with no named reason. Both contradict "nothing degrades
silently".

## Decision (proposed)

1. `sandboxd` exposes `max_admissible_profile` in `/v1/health` (the largest profile whose memory fits the budget even with
   every other kernel stopped). `/status` and the Ops screen show it.
2. The OOM retry rule becomes: retry once on the next profile **at or below `max_admissible_profile`**. If the failing
   profile already is the maximum, no retry: the attempt ends with the named degradation `oom_no_larger_profile` (event
   `sandbox.oom` plus `service.degraded {service: "sandbox", reason: "oom_no_larger_profile"}`) and the step's `on_exhausted`
   policy applies.
3. The degradation's card text tells the owner the three options: chunk or sample the data (a replan the planner can
   propose), free memory (stop other kernels or services), or a bigger machine (ADR-0008 §3 when accepted).
4. The profile table is unchanged; `large` stays defined for hosts that can admit it (a VPS, Stage 3).

## Consequences

- SPEC §13 and TRD Sandbox gain the rule; the planner's `repair` learns one more reason (`oom_no_larger_profile`) for which
  a chunking replan is the default proposal.
- No frozen M4a field changes: `max_admissible_profile` is an additive health field; the retry decision is M4b's
  `sandbox.exec` tool and the runtime's `RetryPolicy` reading. If the lead takes it as a real defect, it is an M4b
  amendment; otherwise M6 docs plus M9-3 (when profiles are revisited for GPU).

## Alternatives considered

| Option | Why not |
|---|---|
| Keep D5 literally and let the request queue | a queue that can never drain is a silent degradation |
| Drop `large` from the table | wrong on a VPS; the table is per host capacity, not per product |
| Always chunk instead of retrying | chunking changes the analysis (a GBM on chunks is not the same model); it must be a proposed replan the owner sees |

## Follow-ups

- Architect: the health field, the degradation name in the kinds registry, the retry rule in the runtime; hermetic test
  with a fake admission whose maximum is `medium`: an OOM on `medium` ends with the named degradation and no queued
  request.
- Docs keeper: SPEC §13, TRD Sandbox, ADR-0006 follow-up closed by reference.
