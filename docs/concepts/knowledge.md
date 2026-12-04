# Knowledge and evidence

A data-science answer needs two kinds of support: numbers computed from the data, and reasons for the method. Intellix
keeps them apart. Numbers come only from computation. Reasons come from evidence that platform code has fetched,
quoted verbatim and re-checked. A model's own recollection can fill a gap, but it is labeled as such and is never
cited.

## Routes per sub-question

The researcher splits a question into sub-questions and gives each a **kind**. The kind decides the route
(`ROUTE_TABLE` in `src/ds_agents/knowledge/router.py`; the rationale is in [SPEC §8](../SPEC.md#8-knowledge-and-evidence)):

| Kind | First route | Then | Never |
|---|---|---|---|
| empirical (about this data) | compute | — | model, vault, web, ARGUS |
| method | vault (`concept`) | labeled model knowledge | — |
| procedure ("how did I do X") | vault (`code`) | light web | — |
| definition | vault (`concept`) | labeled model knowledge | — |
| current fact (versions, prices, APIs) | light web | ARGUS, if decision-critical | model |
| literature | vault (`synthesis`) | ARGUS | — |
| owner context | ask you | memory of past decisions | model |
| derivation | compute | vault, for your notation only | model |
| tooling | light web | vault (`code`) | — |

A sub-question that names the project's data is `empirical` whatever was declared, so it can only be answered by
computing.

## Noetrix: your vault first

**Noetrix** is a local retrieval service over your own data-science material (course books, lecture notes, homework,
notebooks). It runs outside Intellix's stack on the host, by default on `http://127.0.0.1:8051`; containers reach it at
`host.docker.internal:8051` ([ADR-0004](../adr/0004-host-services-from-containers.md)). The client is
`src/ds_agents/engines/noetrix_client.py`, wrapped for evidence in `src/ds_agents/knowledge/noetrix.py`; the full
contract is in [Noetrix integration](../NOETRIX_INTEGRATION.md).

- The query preset follows the question's shape (`concept`, `code`, `synthesis`), and the retrieval ladder is climbed
  once, never looped.
- Coverage is judged by a model **reading the returned text**, never by a score threshold: retrieval scores are
  reranker units and mean nothing across presets.
- Text that Noetrix itself generated (maps, summaries) is dropped before it becomes an item (`dropped_generated`).
  Only authored and source passages can be evidence.
- A quote is citable only after it is verified against the passage it came from. A cited vault item resolves through
  Noetrix's `/chunks/{id}`.

## ARGUS: judged web research for what the vault does not cover

**ARGUS** is a separate research service: it searches the web, digests sources into verbatim-quoted notes, writes a
cited report and has a judge cut claims its quotes do not support. Intellix calls its HTTP API with a service token,
follows the run, and imports its verified note claims as evidence items. Findings ARGUS did not judge are capped at a
lower credibility. See [ARGUS integration](../ARGUS_INTEGRATION.md).

For literature questions the order is vault first, ARGUS for the gap
([ADR-0020](../adr/0020-vault-first-literature-route.md)): if the vault yields fewer than two citable items
(`VAULT_MIN_CITABLE`), the researcher records a route decision for ARGUS with the reason (for example
`vault gap: 1 citable item < 2`) and ARGUS's items join **the same evidence bundle**. One coverage judge then reads
both routes together, so a disagreement between your course book and a recent paper surfaces as a conflict instead of
hiding in two separate bundles. The count only decides whether ARGUS is asked; coverage is still judged by reading.

## Evidence bundles and citations

Each sub-question produces one bundle: the route and the reason it was taken, every route tried in order, a coverage
verdict, open conflicts, and items. An item holds its source kind, a locator, its provenance, a verbatim quote and a
credibility score. Vault items carry ids starting `nx`, ARGUS items `ar`, and a deliverable cites them by id.

Rules that hold everywhere:

- **Only platform code makes citable evidence.** A model never supplies an item's provenance, locator, credibility or
  quote.
- **A number inside a quote is not a cited number.** A literature review states findings in words; every number in a
  deliverable must trace to a computation.
- **Conflicts stay visible.** Method conflicts go to you with a default; a report cannot hide an open conflict.
- **Nothing degrades silently.** A route that is down or refused leaves a named banner on the deliverable, for example
  `noetrix_unavailable`, `argus_off`, `noetrix_refused_policy` or `argus_refused_policy`.

## Both loops, shown live

The two literature-related demo chains exercise these paths (`docs/notes/DECISIONS.md`, entries L-168 and L-169):

- **Vault alone.** Chain (d) grounded the choice of Welch's t test in a vault passage, cited as `nx002` and resolved
  through `/chunks/{id}`. The grounding critic judged all 11 claims supported.
- **Vault and ARGUS together.** Chain (e) asked for a literature review of double machine learning. The vault had a gap,
  so ARGUS ran; the brief cites ARGUS findings `ar001` and `ar002` and vault items `nx001` and `nx002`. The researcher
  raised two method conflicts between ARGUS items, which were answered at a question card rather than silently merged.

Next: [the critic and the report gate](critic.md).
