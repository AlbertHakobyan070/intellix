# ADR-DRAFT-D: Two tiers of delegated decisions, a review cap and a digest card

| | |
|---|---|
| Status | DRAFT (proposal by Fable, 2026-11-10; not decided; a process change the owner must accept) |
| Date | 2026-11-10 |
| Decides | CONSENSUS **D20** (build process) as extended by ADR-0010 and the owner's delegation of 2026-11-03 (`docs/notes/DECISIONS.md` header) |

## Context

- The delegation says: "decide for me … and every time you do so register those decisions, so that failures found later
  can be traced to their cause and settled with the owner in the loop."
- `docs/notes/DECISIONS.md` holds L-01 … L-77 (2026-11-02 to 11-10). The "Owner review" column reads `open` on most rows;
  `ok` or `done` on L-30 … L-41, L-49, L-54, L-59. Two ADRs (0010, 0011) are "accepted by the lead under the owner's
  delegation; owner review open". ADR-0001 items 2 and 9 and ADR-0008 §1 were amended without the owner.
- Some open rows change guarantees or accept limits: L-41 (quota pause as a branch wait), L-66 (L3 retry under the same
  approval), L-64 (M3b-D21 gate decision without an epoch compare), L-73 (freezing a contract with mediums open), L-62
  (profile change). Others are pins and process (L-02, L-05, L-06).
- The owner has one slot a day (ADR-0008 Context, SCHEDULE) and reviews in the cockpit; review happens in bursts (L-59:
  twelve rows in three minutes).

The rationale of the delegation holds; the mechanism does not scale to sixty open rows of mixed weight, and nothing stops
a guarantee-changing decision from staying unreviewed through a milestone sign-off.

## Decision (proposed)

1. **Tier A** (owner must review before the next milestone sign-off): a decision that (a) changes or reads more strictly a
   CLAUDE.md guarantee, (b) touches security, privacy or data policy, (c) spends or risks money, (d) amends an ADR or a
   frozen contract's behaviour (not wording), or (e) accepts a known limit. The milestone's live-acceptance table lists the
   open tier-A rows; the sign-off is blocked while any is open, exactly as a failed live row blocks it.
2. **Tier B** (everything else): batched into one weekly **decision digest card** in Telegram: one line per row with
   `ok` / `change` buttons; `change` opens a reply prompt. The card is a tracked card (M3b §10.2's reply mechanism), so the
   owner's taps become `commands` rows and the docs keeper writes the column from them. Unanswered tier-B rows after two
   digests are marked `ok (silence)` with the date, so the ledger stays honest about how they closed.
3. **Cap.** When more than ten tier-A rows are open, the lead takes no new tier-A decision; it either waits for the owner or
   picks the option that changes nothing (the status quo), recorded as such.
4. **Format.** Each DECISIONS row gains a `tier` cell; ADR headers that say "owner review open" gain the review deadline
   (the next sign-off).

## Consequences

- The owner's time is spent on the rows that matter; tier B costs one tap each.
- A milestone cannot sign off over an unreviewed guarantee change. That may delay a sign-off by one owner slot, which is
  the price the delegation named ("settled with the owner in the loop").
- Small tooling: the digest card renderer and its command handler (gateway, M6 or later); until then the lead posts the
  digest by hand.

## Alternatives considered

| Option | Why not |
|---|---|
| Keep one queue, review when the owner has time | the queue has not closed in a week; guarantee changes sit beside pin choices |
| The owner reviews everything before sign-off | about sixty rows per week is more than one slot a day holds |
| No cap | a lead under deadline pressure keeps deciding; the cap makes the trade-off visible |

## Follow-ups

- Lead: classify L-01 … L-77 into tiers once; list the open tier-A rows in the M4 sign-off table.
- Gateway: the digest card (small WP, M6).
- Docs keeper: DECISIONS header, SESSION_RUNBOOK.
