# ADR-0020: The vault first for `literature`, ARGUS for what the vault does not cover

| | |
|---|---|
| Status | **Accepted by the owner 2026-12-01** (option A of the combined loop) |
| Date | 2026-12-01 |
| Decides | Amends D9's route table, the `literature` row only: the primary route becomes Noetrix (`synthesis`), and ARGUS becomes its `then` route, which also runs when the vault's answer is thin (a *vault gap*). It serves [ADR-0019](0019-checkpoint-c1-portfolio-pause.md) item 1, third bullet (the combined loop). Reverses no guarantee in `CLAUDE.md` |
| Sources | the owner's choice of 2026-12-01 (option A); `docs/contracts/M6.md` sections 2.2, 2.3, 3.4, 3.5, 7.7 and Erratum 5 item 5; `src/ds_agents/knowledge/router.py`, `src/ds_agents/agents/researcher.py`, `src/ds_agents/knowledge/evidence.py`, each read in this worktree |

## Context

ADR-0019 item 1 asks for a combined loop. The router answers a question from the Noetrix vault first and calls ARGUS only for
what the vault does not cover. Every route is recorded on the run, conflicts are visible, and `generated` text is never
evidence. Both "together" and "each alone" are demonstrated.

D9's table, as built (M6 section 2.2), sends `literature` to ARGUS first and to the vault only when ARGUS fails or gaps.
The researcher's `then` routes fire after a gap, a refusal or a failure (section 2.3 step 6). They never fire on a thin
answer: one verified vault quote that a judge calls `partial` ends the routes.

## Decision

1. **The `literature` row** (`router.ROUTE_TABLE`): primary `noetrix` with preset `synthesis`, then `argus`, never none.
   The other eight rows are unchanged.
2. **The vault gap.** A `noetrix` answer for a kind whose rule has primary `noetrix` and `argus` in `then` (today only
   `literature`) is a gap when it holds fewer than `VAULT_MIN_CITABLE = 2` citable items. Citable is
   `evidence.citable`, which is `quote_verified`: a quote re-read through `noetrix.chunk`. A `generated` hit never
   counts, because the wrapper drops it before it is an item. An unverified hit never counts either. `router.vault_gap(kind,
   n_citable)` returns the route reason (`vault gap: 1 citable item < 2`) or None. N is a named constant, not a
   decision-table value: the router reads a table only to classify (`rules_routing.csv`), and no table holds thresholds.
3. **The top-up.** On a vault gap, and only while `argus` is still open (`args.argus` is `allowed`), the researcher records a
   `knowledge.route_decided` for `argus` with that reason. It skips the vault-only judge. ARGUS's imported items are added to
   **the same sub-question's bundle** (`evidence_<id>`). One coverage judge then reads every citable item of both routes.
   Each contradiction it names becomes a `Conflict` under section 3.4's rules. For `literature`, that is rule `method`:
   open, with a default, and asked in the step's batch.
4. **One bundle, not two.** This is the least change the contracts already support, for three reasons:
   - `_Q.items` already gathers every route's items for a sub-question, as `current_fact` does (light web, then ARGUS).
   - V022 fixes a knowledge step's outputs at exactly one `evidence_<id>` per sub-question.
   - Section 3.4 compares items only within one bundle ("two bundles that disagree are not compared in M6"). A second bundle
     would hide every vault-against-ARGUS conflict.

   No field, event kind, warning code or schema changes. `RouteRule` keeps its shape: only values change.
5. **ARGUS adds nothing citable after a vault gap.** This covers ARGUS's own gap, a refusal and a failure (including the
   relay `argus_off`). The vault's citable items go to the judge alone. If the judge says `covered` or `partial`, the routes
   end there:
   - the bundle's `route` is `noetrix`, the route that produced its items (section 3.5);
   - its `route_reason` says `after argus: <why>; the vault's items stand`.

   Any ARGUS failure keeps its named warning, its banner and its `service.degraded`. If the judge says `gap`, section 7.7's
   chain continues: light web, then labelled model knowledge. An ARGUS `transient` still ends the attempt (section 7.4).
6. **Each alone.**
   - The vault alone: the vault has two or more citable items and the judge says covered. Or the plan closes ARGUS
     (`args.argus` is `never`, the default), so no gap reaches it.
   - ARGUS alone: the vault is down, refused or empty. The existing `then` routes ARGUS with the vault's failure named
     (`noetrix_unavailable` and the others, each with a banner).

## What stays guaranteed

- **Coverage is judged by reading text, never by score thresholds (D9).** N counts verified quotes, which is a boolean
  per item, not a reranker score. It decides only whether ARGUS is asked. The judge still decides coverage. A thin vault
  answer is never called covered by the count alone.
- **Every route is recorded.** Each route tried is one `knowledge.route_decided` with `attempt_index`. The bundle's
  `routes_tried` holds them in order. The gap's reason is stored there, at most 200 characters.
- **`generated` text is never evidence.** That holds at the type level (`Provenance`) and in the wrapper's
  `dropped_generated`, and generated text cannot fill the vault's quota.
- **A suspect input never ends routing nor removes a conflict.** The top-up's judge counts the vault route's suspect
  calls as well as ARGUS's.
- **Nothing degrades silently.** Determinism holds: no clock and no randomness, and a re-drive or a replay builds the same
  bundle bytes. Data policy holds: `local_only` still refuses ARGUS (`argus_refused_policy`) and the vault obeys
  retrieval locality. Budgets hold: at most one ARGUS run per phase.

## Consequences

- A literature question costs one Noetrix search before any ARGUS spend. ARGUS runs only on a vault gap, a vault failure,
  or a judged gap, so `argus_usd` falls when the vault covers a question.
- A literature answer can now come from the vault alone (two or more verified quotes, judged covered). Vault books can be
  older than the current literature. The judge reads the text, and credibility's freshness weighs the items, but a
  question that must reflect recent work needs ARGUS: the plan cannot force it today, so a vault-only literature answer
  is read as the vault's answer (its bundle's `routes_tried` shows that ARGUS was not asked).
- C1 demo (e) ("an ARGUS research run whose findings are imported") reaches ARGUS only when the vault has a gap on its
  question, or when the vault is down. The demo's question has to be chosen with that in mind.
- `cookbooks/research/lit_review.md` describes the old order in its prose ("literature goes to ARGUS, and the vault takes
  it on a gap"). Correcting it needs a cookbook version bump and its goldens. That follow-up is the cookbook owner's.
- The researcher's call sequence for `literature` changes. So a literature attempt open across the deploy would diverge
  from its journal. The deploy follows M6-D49's drain rule (no step attempt open), as Erratum 5 item 1e does.
- M6 Erratum 6 records the row and the gap rule. CONSENSUS D9 carries a pointer here. The TRD's and SPEC's route rows are
  updated.

## Alternatives considered

| Option | Why not |
|---|---|
| B: two sub-questions in one run (one routed to the vault, one to ARGUS) | It always runs ARGUS, so it is not "ARGUS only for what the vault does not cover". It also yields two bundles, and section 3.4 never compares two bundles, so vault-against-ARGUS conflicts would stay invisible |
| C: defer (keep ARGUS first) | ADR-0019 item 1's combined loop stays unmet, and C1 cannot close |
| A with the trigger on the judge's `partial` instead of a count | It needs a second judge call per literature question, and it lets a fallible model verdict decide spend. A judged `gap` still reaches ARGUS under this decision, through the existing `then` |
| A with a second, ARGUS-only bundle per sub-question | It needs a V022 change (outputs are exactly `evidence_<id>`) and hides cross-route conflicts (section 3.4's scope) |

## Follow-ups

- The live check: one literature question the vault covers (no ARGUS call), one it covers thinly (both routes, one bundle),
  and one with Noetrix stopped (ARGUS alone). Each is recorded in `docs/notes/DECISIONS.md`.
- `lit_review.md`'s prose and version (above).
