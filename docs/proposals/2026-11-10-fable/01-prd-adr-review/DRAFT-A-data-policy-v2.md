# ADR-DRAFT-A: Data policy v2 — one table of channels, provider attributes, the shared vault

| | |
|---|---|
| Status | DRAFT (proposal by Fable, 2026-11-10; not decided; owner review required because it is privacy) |
| Date | 2026-11-10 |
| Decides | CONSENSUS **D17** (data policy: three values enforced at two points) and the open findings F-02, F-08, F-09, F-10 in `docs/notes/DECISIONS.md`; refines PRD FR-72 and NFR-5 |

## Context

D17 defines `cloud_ok | redacted | local_only` and says it is "enforced where data enters a prompt and in the engine
facade". Since then:

- The owner answered (DECISIONS L-50, 2026-11-05) that `redacted` prompts must never go to a provider that trains on
  them, that a project setting `strict` is added for business data, that `local_only` means "nothing leaves this PC (no
  cloud model, no home-network host)", and that vault-saved deliverables get a PII scan when `redacted`. The lead read the
  training rule as applying to `local_only` projects only and deferred the ADR.
- The TRD adds `no_retention` projects, which never bind Fable 5.1 (V016, `docs/TRD.md` line 1104). The PRD has no such
  setting.
- L-34 (V020, `PolicyContext.tool_forwards_to`) made tools, not only roles, subject to `local_only`: `argus.*` is cloud,
  `noetrix.*` is `provider:noetrix`, `vault.ingest` is `shared_vault`.
- F-08 asks what `local_only` covers besides model calls (L2 tools, kernel egress, L3 tools, Telegram cards, the Mini App)
  and where "local" ends (this PC, the LAN, hosts DS Agents controls at Stage 2). `docs/contracts/M4a.md` §13 item 5
  keeps it open.
- F-09: `providers.noetrix` is declared cloud because `/query` runs Noetrix's generator, so `local_only` projects lose
  grounding even though `/search` may make no off-PC call.
- F-10: deliverables ingested into the shared vault come back into every project's grounding.
- M4b-D19: T1 is the first path by which project data reaches a provider that trains on prompts; the vault PII-scan item has
  no milestone.

M6 (knowledge routing: light web, ARGUS, Noetrix wrapper, librarian with gated vault ingest) is the milestone in which
content actually leaves the machine by channels other than a model call. Its contract should be frozen against one
definition.

## Decision (proposed)

1. **Three policy values stay.** No fourth value is added. `strict` and `no_retention` are not policy values.
2. **Provider attributes.** Every provider in the engines registry declares `locality: local | lan | cloud`,
   `trains_on_prompts: bool`, `retention_days: int` and `as_of: date`. An undeclared attribute fails closed (`cloud`,
   `true`, `30`). Noetrix declares two localities: `locality` for `/query` (its generator) and `retrieval_locality` for
   `/search`, `/evidence_pack`, `/chunks` (F-09); `retrieval_locality` defaults to `locality`.
3. **Project flags**, beside `data_policy`: `no_retention: bool` (default false) and `business_data: bool` (the owner's
   `strict`, default false). They do not change the policy; they add refusals: a `no_retention` project never binds a
   provider with `retention_days > 0`; a `business_data` project never binds a provider with `trains_on_prompts: true`
   whatever its policy.
4. **The channel table** is the definition of each value. "Derived content" is anything the filter would pass about the
   project's data (schemas, aggregates, masked rows, column names, error text). Cells are tested one by one.

| Channel | `cloud_ok` | `redacted` | `local_only` |
|---|---|---|---|
| model call, provider `locality: cloud` | masked rows ≤ 20 per result | schema and aggregates only | refused (V015, facade) |
| model call, provider `trains_on_prompts: true` | allowed unless `business_data` | **refused** | refused |
| model call, provider `locality: lan` (a home-network host) | as cloud | as cloud | **refused** (the owner's "no home-network host") |
| Noetrix retrieval (`retrieval_locality: local`) | yes | yes | yes, query text only, no derived content in the query unless the project's own vault |
| Noetrix `/query` (generator) | per its `locality` | per its `locality` | refused unless local |
| L2 tools `web.search`, `web.fetch`, `data.fetch_url`, `data.api_pull` | yes, with no derived content in the request | yes, with no derived content in the request | refused when the request would carry derived content; a URL the owner typed is allowed |
| kernel egress grant | gated L2 | gated L2 | refused |
| L3 external writes (`data.sql_write`, `git.push`, `dashboard.publish`) | gated | gated; payload filtered as a prompt would be | refused unless the target is on this machine (owner's database on localhost); gated |
| `vault.ingest` (shared vault) | gated L3 | gated L3 **after a PII scan passes** (L-50) | **refused** (DECISIONS L-34 already asks for this); the project's own vault, if one exists, allowed |
| Telegram cards and Mini App | masked rows per policy | aggregates only | aggregates only; gate texts and deviation values withheld (M5a lead ruling) |
| Journal bodies in the CAS | stored as sent | stored as sent (already filtered) | stored as sent |

5. **Where "local" ends.** This PC, until an ADR for Stage 2 says otherwise; a Stage-2 worker on this PC keeps
   `local_only` runs here (the control plane sees rows, never derived content, because the filter runs in the orchestrator).
   This is the owner's wording in L-50 taken literally; the alternative readings are in Alternatives.
6. **Enforcement points** (unchanged in kind, extended in coverage): the compiler (V015, V016, V020 extended to every
   channel row), the facade (provider attributes), the egress filter (derived content into tool requests), the outbox
   consumer (L3 and `vault.ingest` rows re-check the project's policy at execution), the publisher (card content).

## Consequences

- PRD FR-72 and NFR-5 are rewritten (see `prd-addendum.md`). The TRD Data policy section gains the channel table.
- M6's contract (knowledge routes, librarian, evidence) is frozen against the table; M6-4's light web and M6-7's librarian
  implement their rows; M6-3's wrapper reads `retrieval_locality`.
- The engines registry schema gains four provider fields; existing profiles are back-filled with `as_of` dates. A quarterly
  check of provider terms becomes a runbook item (M10-4).
- `local_only` projects regain Noetrix grounding when the owner confirms the vault's retrieval makes no off-PC call (F-09's
  read-only check).
- What gets harder: a `local_only` project cannot use the owner's own cloud-hosted database as an L3 target; the owner
  must make the project `redacted` for that, which the gate card explains.

## Alternatives considered

| Option | Why not (or why it stays open) |
|---|---|
| Keep D17 as is and treat `strict`/`no_retention` as extra values | five values with overlapping meanings; every enforcement point needs a five-way switch; the owner's L-50 answers do not fit a single axis |
| `local_only` = "no cloud model" only (the lead's narrow reading) | contradicts the owner's words in L-50 and leaves L2 tools and egress as leak paths for the strictest setting |
| `local_only` = this PC plus the LAN | the owner excluded home-network hosts in L-50; could be re-opened if a LAN model server appears |
| Scan at ingest instead of before the vault | ingest cannot see what the deliverable will contain; the deliverable is what reaches other projects (F-10) |

## Follow-ups

- The owner answers open question 1 and 4 of `review.md` (scope of "local"; `strict` as a flag).
- Architect: the channel table into M6's contract; the provider fields into the engines schema with a migration of the
  registry file; one hermetic test per cell.
- F-09 read-only check of Noetrix's retrieval path before M6 freezes (DECISIONS L-59 already plans it).
- Docs keeper: PRD FR-72/NFR-5, TRD Data policy, SPEC §10.
