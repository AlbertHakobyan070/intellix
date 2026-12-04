# Noetrix link — the owner's knowledge spine

> Noetrix (`AlbertHakobyan070/Advanced-Obsidian-RAG`; this page was checked against 0.33.0, and
> `GET /health` reports the running version) answers from the owner's own DS
> vault: course books, lecture notes and slides, homework/exam/quiz material, notebooks and code,
> later transcribed lecture audio. DS Agents treats it as the **authority on how the owner
> learned a method** and as the first route for method, concept and "my own code" questions.
> Decision **D16** in [`debate/CONSENSUS.md`](debate/CONSENSUS.md); routing rules in
> [`TRD.md` §Knowledge routing](TRD.md#knowledge-routing).

## 1. Three ways DS Agents uses Noetrix

| Path | Where | Use |
|---|---|---|
| **Typed HTTP client** (hot path) | `ds_agents.engines.noetrix_client.NoetrixClient` (implemented) | the researcher's knowledge steps: `/search`, `/evidence_pack`, `/chunks/{id}`, probes |
| **Grounding on any role** | `RoleBinding.grounding` in `ds_agents_engines.json` (implemented) | evidence injected after the role's stable system prompt; cite `[E<n>]`; fails soft unless `required` |
| **`noetrix` provider kind** | `drivers/noetrix.py` (implemented) | a role answered by Noetrix's own grounded generator (`/query`), e.g. `knowledge.vault_answer` for T0 "what do my notes say about…" |
| MCP server (`:8053/mcp`) | Claude Code build sessions; the optional Agent SDK executor | not on the runtime hot path: an extra process hop and no backpressure control |

## 2. Endpoints used (query API `:8051`)

| Call | When | Notes |
|---|---|---|
| `GET /health` | startup probe, circuit-breaker half-open | distinguishes `loading` from `failed` |
| `GET /schema` | capability probe at run start | the live endpoint map; contract tests compare against it |
| `GET /outline` | scope discovery when the vault's shape matters | sources by domain and course; generated maps listed apart |
| `GET /stats` | ETA priors | endpoint latency p50/p95 |
| **`POST /search`** | **the primary call** | → `{"results": [...], "retrieval": {...}}`; a bad knob or failed rerank is HTTP 200 with `"error"` |
| `POST /evidence_pack` | multi-part questions (2–4 sub-questions) | → `evidence`, `coverage`, `gaps`, `generated_only`, `provenance_mix`; `min_score` is in reranker units |
| `GET /chunks/{id}` | before citing a chunk in a deliverable | `lookup_available: false` items (live Omnisearch) are never cited |
| `POST /query` | owner-facing cited write-ups, the `noetrix` provider | `confidence: ERROR` is a failure; `LOW` is an answer |
| `POST /compare` | tuning and evaluation only | never on a run's hot path |
| `noetrix_ingest` (console `:8052`) | "save this report to my vault" | an **L3** action behind a gate |

Noetrix 0.33 adds three optional request fields; the client passes them through as knobs:
`profile` (`fast` | `balanced` | `strict`: how much work a call spends; an explicit field beats
the profile, which beats the preset, and `GET /schema` lists the live profiles), `rerank_pool`
(how many fused candidates reach the reranker; `0` = all) and, on `/query`, `audit_mode`
(`off` | `deterministic` | `gated` | `full`). `/query` returns the audit as `audit` (`flagged`,
`reasons`, per-citation coverage; null when no audit ran), and the `noetrix` provider keeps it in
the call record's `extra`: a filter, never proof. `fast` together with `/evidence_pack`'s
`min_score` is a 400, because `min_score` needs a scoring reranker.

Which profile each use should get (proposed for M6-3; until then no call names one):

| DS use | Profile |
|---|---|
| intake and planner discovery (scope, "which file covers X") | `fast`: no reranker, no LLM call |
| researcher grounding, `/evidence_pack` | none: the defaults |
| the `noetrix` provider's owner-facing `/query` | `balanced`: free deterministic citation checks |
| an answer quoted in a deliverable | `strict`, only once the audit rule in §6 is decided |

## 3. How a knowledge step queries the vault

1. **Preset by question shape** (Noetrix's own table, not by department): `concept` for definitions,
   theorem conditions and method rules; `code` for "how did I implement…" (name the library and
   course: naming `sql`, `pytorch`, `ggplot` opens the code lane and keeps HyDE off);
   `synthesis` (or `/evidence_pack`) for cross-course questions. **No preset turns HyDE on.**
2. **Climb the ladder once** (`NoetrixClient.ladder_search`): as asked → scope words prepended
   (course / domain / library names fire the scope router) with wider pools (`dense_top_k`,
   `sparse_top_k` = 40) and `rerank_pool: 0` (0.33 caps the reranker's input, and the widened
   tail is what the cap cuts first) → `parent_context`. Then stop.
3. **Judge coverage by reading the returned text** for the entities the question names. Scores are
   reranker units (values like 6.2 and 3.8 occur), so no fixed threshold across presets means
   anything; `min_score` is used only on `/evidence_pack` and only with a calibrated value.
4. **Gap** → the next route in the table (ask owner for owner material; labelled model
   knowledge for methods), never silence.

## 4. Evidence mapping

| Noetrix field | DS Evidence item |
|---|---|
| `id`, `origin_id`, `lookup_available` | `locator.id` / `origin_id`; only lookup-able ids are citable |
| `label`, `source_file`, `pages`, `heading` (pack items) | `locator` (file, pages, heading) |
| `provenance`: `authored` / `source` | evidence; base credibility 0.9 (owner-authored) / 0.85 (books, official docs) |
| `provenance: generated` | **never evidence** (maps, summaries, agent files) |
| `found_via` (route mode) | cite the page, never the map |
| `score` | kept for triage, never shown as confidence |

Every quote is re-read through `GET /chunks/{id}` before it appears in a report.

## 5. Concurrency, caching, failure

- **Semaphore 4** per orchestrator (Noetrix is one warm process with a single-writer ChromaDB), held for one client call.
  `ladder_search` is one synchronous call of up to three requests, so a permit covers the whole ladder and at most four
  requests are ever in flight. **Role grounding takes a permit too**: `knowledge.setup` replaces the runtime's `ground` with
  the gate's, which runs `engines.grounding.ground` inside the same semaphore and behind the same breaker (an open breaker
  gives the existing `unavailable` status).
- **Per-run cache** keyed by `(q, preset, knobs)`, the profile among the knobs (it changes the
  result); the corpus does not change mid-run.
- **Circuit breaker**: 3 consecutive connection failures → open 60 s → half-open `/health` probe.
- **Timeouts** (M6-3's wrapper, per endpoint class, passed to each call's client): `/search` and `/evidence_pack` 60 s,
  `/chunks/{id}` 15 s, `/health` and `/schema` 5 s. The `noetrix` provider's own `/query` is 180 s (CPU generation can be
  slow), and the provider's grounding call takes the provider's `timeout_s`. The gate does not retry a timeout (the first
  request may still be running). A grounding call that times
  out is not retried (it records `unavailable`, or raises when `required`); a provider `/query` that
  times out is retried up to the provider's `timeout_retry_max` (the default is 1; checked
  2026-11-16). A `/query` with a `gated` or `full` audit (or profile `strict`) needs up to about three
  times Noetrix's `generation.audit.timeout_s` more (Noetrix's client retries each audit attempt), so
  raise its timeout before using one: a retried `/query` sends the question and its sources out again
  while Noetrix still runs the first (B-86).
- **The vault's name is checked.** At a run's first Noetrix call the gate reads `GET /schema` and `GET /health`. When either
  names a vault or collection other than `knowledge.noetrix.vault`, every Noetrix call of that run fails
  `noetrix_unavailable` with `service.degraded {service: "noetrix", reason: "wrong_vault"}`. When neither names one, the
  setting's name is only recorded, and the lead's read-only O4 reading (M6-D39; saved under `docs/notes/M6-evidence/`) is the check. A server whose `/schema` does not
  list `profiles` (pre-0.33) is used with no `profile` field, and its bundles carry `noetrix_pre_033`.
- **Down** → grounding fails soft (`status: unavailable` on the call record); required
  grounding raises; knowledge steps degrade to the next route with a banner.

## 6. Security

- `RAG_API_TOKEN` (optional) lives only in the orchestrator's environment.
- Noetrix checks `Host`/`Origin`: add the name DS uses (`host.docker.internal`, or `rag` on a
  shared Docker network) to `security.allowed_hosts`.
- **`retrieval_locality`.** The researcher's retrieval calls (`noetrix.search`, `noetrix.evidence_pack`, `noetrix.chunk`) send
  only the query, scope words and knobs, and make no model call. Their policy check reads the provider field
  `retrieval_locality` (default: the provider's `locality`; generation, the `/query` path, always uses `locality`). It fails
  closed: while the field is null a `local_only` project gets no vault evidence. The owner sets it `local` in the engines file
  only after confirming that the embedder and the reranker both run on this PC.
- Sandboxes have **no route** to Noetrix (internal network); agent-written code never holds the
  token, so the management API stays out of reach.
- **What `/query` sends out.** `/query` sends the question and every retrieved source to Noetrix's
  generator; `gated`, `full` and profile `strict` send the answer and all its sources there a second
  time. The `noetrix` provider is `locality: cloud`, so `local_only` refuses it and its grounding. It
  does not carry its generator's `trains_on_prompts`, so `redacted`, and a project's L-50 `strict`
  setting, let it through even when that generator trains on prompts, against L-50 (B-85; no shipped
  role binds the provider today). DS Agents names no `gated`, `full` or profile `strict` until the
  owner rules on the audit rule (proposed: under `redacted` or the project's `strict`, never call
  `/query` while Noetrix's generator is a provider DS Agents marks `trains_on_prompts`, and otherwise
  use at most `deterministic`). A call that names neither `audit_mode` nor a profile that sets one gets
  Noetrix's `generation.audit_mode`, whose null keeps the legacy `verify_citations` meaning (`true`
  runs `full`), so check that setting before relying on the default.

## 7. Scale-out path (Noetrix on Kubernetes, VPS or AWS)

Today Noetrix's manifests run **one replica on purpose**: the ChromaDB on-disk store has one writer and
the PVCs are ReadWriteOnce (`deploy/k8s/base/rag.yaml`). Serving many concurrent agent queries
needs one of:

| Option | Change in Noetrix | DS Agents side |
|---|---|---|
| **A. Read replicas over a snapshot** | a writer Deployment (ingest, console) + N read-only Deployments mounting a ReadOnlyMany snapshot of the indexes; snapshot swap after ingest | `NOETRIX_BASE_URLS` list; round-robin reads, per-endpoint semaphores |
| **B. Server-mode vector store** | dense lane on Qdrant or pgvector (server), sparse bm25 index per replica | unchanged client |
| **C. Pinecone-indexed variant** | dense (or sparse-dense hybrid) lane on Pinecone serverless; rerank sidecar stays | unchanged client; data leaves the PC, so `data_policy` applies |
| D. Autoscaling | HPA/KEDA on request rate for read replicas; EmbeddingGemma 2 sidecar and the reranker as their own GPU Deployments | none |

Lecture audio: transcribe (faster-whisper locally or an OpenAI-compatible audio API), ingest
the transcripts with timestamps as `source` provenance, embed with EmbeddingGemma 2. Transcript
chunks then cite as `lecture-07.md @ 00:41:10`.

## 8. Tests

- Hermetic: `tests/test_noetrix_and_ledger.py` (search parsing, 200-with-error, 503/409,
  connection errors, the ladder, grounding placement, the `noetrix` driver).
- Contract: compare `GET /schema` of a running Noetrix against the client's expectations.
- Live: `scripts/live_check_noetrix.py` → `/health`, one `/search` per preset, one `/evidence_pack`.
