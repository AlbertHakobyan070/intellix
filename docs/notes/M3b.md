# M3b — milestone note (sign-off 2026-11-08, L-72)

M3b's contract is `docs/contracts/M3b.md` (frozen; amended by M3b-D36, B-47/L-71). The decisions behind this note are
L-65 to L-72 in `docs/notes/DECISIONS.md`. Code: W0, M3-4, M3-6, M3-7 (`41d07c8`, the reconciler frozen there), M3-5
(`9f17403`), the L1 follow-ups (`ed998d6`), B-46 (`284fa00`), B-47 (`788e8ca`).

## Live acceptance (§13)

Every row below was re-derived by an independent read-only verifier from saved evidence, except S1 and S2 (run by the lead)
and L7 (its own log). Evidence directories are in the lead's scratchpad (`m3b_l2/`, `m3b_live/`, `m3b_live2/`, `m3b_live3/`).

| # | Result | Evidence |
|---|---|---|
| S1 | pass | full suite at `788e8ca`: 5,894 passed, 1 failed (B-50, a race older than M3b: 5 of 20 failures with the change, 4 of 20 without, alternated run by run); ruff clean |
| S2 | pass | the substrate regression set runs inside S1 |
| L1 | pass (2026-11-07) | a real Sonnet 5.5 drove a two-turn `agent_task` (act, then submit); Anthropic accepted the replayed block; the byte-compare held; 0.040 USD over 3 runs (L-67) |
| L2 | pass (2026-11-08, with the owner) | approve plus a double tap, twice (the owner tapped the "L2-C" and "L2-B" cards; `applied` then `already` each time; each card edited in place); an edit reply `alpha=0.01` made revision 2 (digest `026b6fd66f11` → `c27bf083cb3c`, revision 1 `superseded`, a new gate and card); rejecting revision 2 ended the run `cancelled`, `plan_rejected`, not resumable. The roles of two runs were swapped in the check's baseline after the owner's taps landed on other cards (the original baseline kept); no command was touched. B-49 records the cards' sameness |
| L3 | pass (2026-11-08) | one invocation on `-p dsa-m3b-check`, `dsa/core:m3b-check` (`4e28ee0b1ea8`, built from a clean checkout of `788e8ca`), trap teardown. Run A completed after 5 SIGKILLs (the plan gate open with no claim; calls issued; inside `s5` after 3 `ok` calls; the review gate open; inside `s6` after 1 `ok` call): 11 journal rows all `ok`, at most one `ok` per call; the 4 calls `ok` before a kill kept `issue_count` 1 and ran once (served from the journal); 5 extra issues matched 1:1 by `call.reissued_uncommitted`; epochs 1-5, 0 `run.fenced`; one `gate.opened` and one `gate.decided` per gate; the L3 publish ran once, `done`. Run B, one kill while the publish was `in_flight`: the row became `unknown`, one `service.degraded outbox_unknown`, the attempt ended `OutboxUnknown`, the run `failed` with that reason (§11.1), the effect ran once and was never retried. An earlier invocation (`m3b_live/`) was only partly shown and is superseded |
| L4 | pass (2026-11-08) | B-19: `/continue` 64 ms after `run.cancelled` with attempt 1's call still in flight; attempt 2's first call started 22 ms after attempt 1's call finished (database clock); exactly one `step.queued` `prior_task`; every call `ok` once |
| L5 | pass (2026-11-08) | branch-local: `a3` of the ungated branch ran wholly inside the review gate's wait (started 2.1 s after it opened, finished 4.1 s before the decision); `b2` started after the decision; the run completed |
| L6 | pass (2026-11-08) | in the L3 invocation's one-off orchestrator container with all 8 provider-key variables empty. Leg 1, `dsa replay <L3 run> --audit --program tests.engine.substrate_child:seven_program`: exit 0, 11 calls compared and equal, 5 artifacts compared and equal, 0 provider calls. Leg 2, a real-model `PlanProgram` run (Sonnet 5.5, 0.00603130 USD, ledger equal to provider usage) replayed with the default program: exit 0, 3 calls and 1 artifact compared and equal, 0 provider calls. The "equal" counts follow from the attempt's `ok` (they cannot differ from "compared"), so the exit code and the per-attempt `ok` lines are the evidence |
| L7 | pass (2026-11-08) | the real 24 h leg: `c7.log` ends `exit=0`, status `cancelled`, 1 passed in 86,423 s (L-69) |

**Deviations, recorded.** L2, L4 and L5 ran on the isolated project `dsa-m2b-check` with `dsa/core:c015c2c`, not on
`dsa-m3b-check` with `dsa/core:m3b-check` as §13's live rules say; their code is the same (`c015c2c`'s `src` equals
`ed998d6`'s; `788e8ca` changes only the replay CLI and tests). L3 and L6 followed the rules.

## Open after M3

- B-48: `orchestrator.serve()` wires no effect, so a real L3 write fails; settled in the M4 contract.
- B-49: plan cards need a distinct header; settled in the M4 contract.
- B-50: `test_a_forks_memo_takes_its_parents_results_except_at_step_and_its_descendants` fails about one run in five.
- B-51: the core image ships only the intake charter; a real `PlanProgram` run needed the analyst charter bind-mounted.
- The replay CLI's "equal" counts are not counted independently of "compared" (low).
- L-66's limit stands: a retry whose model rewords an argument's value is a new write under the same approval.
