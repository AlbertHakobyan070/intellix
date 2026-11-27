# ARGUS link — cited web research for the DS team

> ARGUS (`AlbertHakobyan070/argus-research-bot`) is the owner's research bot: it plans with the
> owner, searches live (Exa, DDGS, arXiv, GitHub), digests sources into verbatim-quoted notes,
> writes a cited report, judges every claim against its quotes and cuts what fails. DS Agents
> uses it for the **deep research** route of knowledge routing ([`TRD.md` §Knowledge
> routing](TRD.md#knowledge-routing)). Decision **D15** in [`debate/CONSENSUS.md`](debate/CONSENSUS.md).

## 1. Choice: a service-to-service HTTP link

| Option | Verdict | Why |
|---|---|---|
| **HTTP client of ARGUS's console API** (+ a service token) | **chosen** | process isolation (two LangGraph apps, two engine registries and ARGUS's "one run researches at a time" never share a process); the API already exists (`webapp/api.py`); ARGUS's trust model (plan gate, judge, cuts, banners) stays intact |
| Import ARGUS as a library | rejected | dependency and event-loop collisions; ARGUS's module-level state (engines registry, run handles) assumes it owns the process |
| MCP | later, optional | no ARGUS MCP server exists; a thin `argus-mcp` adapter over the same HTTP API can serve Claude Code sessions later |
| Shared queue / database | rejected | couples two schemas; ARGUS keeps aiosqlite |

The DS side also ports ARGUS's **SSRF-guarded fetcher and search providers** (`engines/fetchers.py`,
`engines/search.py`, `engines/urls.py`) for the cheap **light-web** route (a version number, an API
signature, a price). The ARGUS service is used only when the question deserves a judged report.

## 2. What ARGUS needs (three small work packages in the ARGUS repo)

| WP | Change | Detail |
|---|---|---|
| **A1 — service token** | `api.auth` accepts `Authorization: Bearer <token>` (ARGUS reads it from `ARGUS_SERVICE_TOKEN`; DS keeps the same value as `ARGUS_LINK_TOKEN`) next to `tma <initData>` | constant-time compare; only on `POST /api/runs`, `GET /api/runs/{id}`, `GET …/events`, `GET …/evidence`, `GET …/report`, `POST …/plan` and `POST …/cancel`. **Not** `POST …/report` (DS never calls it, and it can send a report to the owner's chat or extend a run); any other route answers 401 to a Bearer. A Bearer is accepted only on a request whose `Host` is the internal name DS uses (`ARGUS_SERVICE_HOSTS`, default `host.docker.internal:8787`), never through the tunnel, because the same app is what cloudflared exposes. `request[USER]` becomes the principal `{id: 0, first_name: "service"}`; the token is never logged; unset token → the mode is off and a Bearer is a 401 |
| **A2 — origin, chat silence and `external_ref`** | `POST /api/runs` accepts `notify_chat: false`, `external_ref` | a DS-started run still shows in ARGUS's own `/runs` (origin `ARGUS_SERVICE_ORIGIN`, default `api`), but ARGUS posts no progress card and no report preview to the owner's chat. A known `external_ref` is resolved from ARGUS's persistent library **before** the claim and the busy check and returns that run's id with outcome `existing`, live or finished, so a retried start attaches to the same run; the ref is recorded with the new run under the same lock that claims it. The DS client never sends `origin`; the service principal's runs always carry `ARGUS_SERVICE_ORIGIN` whatever the body says, and it reads and acts only on such runs (M6 Erratum 3, section 19.9, as built in ARGUS PR #33) |
| **A3 — unattended gates, and the refused knobs** | `auto_approve_plan: bool`, `auto_send_report: bool`, beside the existing `length`, `depth` and `recency` | lets a run go end to end inside a budget; with the flags off, DS Agents relays ARGUS's plan gate to the owner as its own card. For the service principal, `overrides` and any engines-profile field are refused with a 400 at start, and `POST …/plan` `approve` with `length`, `depth` or an engines-profile field is refused with a 400 |

Each is a small, testable change with ARGUS's own hermetic tests (`tests/test_webapp_api.py`,
`tests/test_webapp_auth.py`). Until A1–A3 land, the link runs in **relay mode**: DS Agents can
only show the owner a deep link ("Open in ARGUS") and import the finished `evidence.json` from
`ARGUS_REPORTS_ROOT` by run id. Relay mode needs that reports folder: with the root unset the mode is
`off`, named `argus_off`, and the fallback of §4 runs. The pull request for A1–A3 is the owner's to approve, and it was approved
with all three hardening items (the Host rule, the dropped route, the refused knobs).

## 3. Contract (DS Agents → ARGUS)

```http
POST {ARGUS_API_URL}/api/runs
Authorization: Bearer {ARGUS_LINK_TOKEN}
Content-Type: application/json

{"topic": "State of the art in hierarchical forecast reconciliation for retail, 2024–2026",
 "length": "medium", "depth": "standard", "recency": "y",
 "notify_chat": false, "external_ref": "<64 hex, one per step>",
 "auto_approve_plan": true, "auto_send_report": true}
```

| Step | Call | DS Agents does |
|---|---|---|
| start | `POST /api/runs` | records `argus_run_id` on the step; reserves `argus_runs: 1` in the ledger |
| follow | `GET /api/runs/{id}` every 3 s, plus `GET /api/runs/{id}/events?after={cursor}` for progress text (ARGUS has no push) | **`GET /api/runs/{id}` is ARGUS's record; the events are best effort.** `knowledge.argus_progress` is appended when the run's stage or status changes; when `last_seq` falls below the cursor the poller resets it and appends one `argus_progress` with stage `events_reset` |
| plan gate (flags off) | `GET /api/runs/{id}` shows `awaiting: "plan"` | opens a DS gate card with ARGUS's sub-questions and found sources; the owner's choice goes to `POST /api/runs/{id}/plan {action: approve\|edit\|cancel}` |
| result | `GET /api/runs/{id}/evidence`, `GET /api/runs/{id}/report?format=html` | imports findings into an Evidence Bundle (below); stores report + evidence in the CAS |
| cancel | `POST /api/runs/{id}/cancel` | ARGUS drains (finishes its step, keeps its checkpoint) |

**Importing ARGUS evidence** (`evidence.json` schema 1: `sources`, `notes`, `findings`, `panel`, `engines`, `degraded`). An item is
one *verified note claim*, not a finding's prose: a finding's `claim` is a model's extraction from the composed report, while a
note claim's `quote` is the verbatim excerpt ARGUS checked against the fetched page. A document that is not schema 1 fails
the call (`argus_evidence_schema`); the import trusts ARGUS's `quote_verified` boolean and cannot re-check it.

| ARGUS field | DS Evidence item |
|---|---|
| a `notes[].claims[]` entry with `quote_verified` true whose note's source is cited by at least one `kept` finding that is not flagged in `panel.flagged_finding_ids` | one item: `source_kind: argus_finding`, `provenance: web`, `quote` verbatim, `quote_verified: true`, locator `{url, title, published}` plus the finding ids |
| a kept finding none of whose sources has such a claim | not imported; counted in the event |
| a finding cut by the judge (`cut`, `unlocated`) or flagged | never counts toward an item |
| `sources[].credibility_score`, `registrable_domain` | the credibility base's factor and the authority class (`TRD.md` §Knowledge routing) |
| panel not positively judged (grounding `off` or `unjudged`, or `judged` < `total`, or no findings) | **every** imported item capped at 0.5 and flagged `unjudged`; the bundle says so. Only positive evidence that every finding was judged lifts the cap |
| a source whose URL is not plain http(s) | dropped with its items; warning `source_url_refused` |
| `degraded: true`, `degradations[]` | warning `argus_degraded` on the bundle, shown in the Evidence screen; the event carries only the count |

## 4. Scheduling, budgets and failure

- **Concurrency**: ARGUS researches one run at a time → DS resource gate `argus = 1`. A second
  research step waits in the queue with an ETA ("ARGUS busy, ~12 min").
- **Budgets**: ARGUS keeps its own Exa ledger. DS reserves `argus_runs: 1` and the ledger kind `argus_usd` (unit `usd`) before the
  start and commits `argus_usd` from the run's `exa_usd` (a null `exa_usd` commits the whole reservation). Because it is a
  `usd` kind, `budget.daily_usd` and `budget.monthly_usd` count it with the LLM spend, so the owner sees one total. `length`
  and `depth` come from `knowledge.argus` by tier, never from a model; a T2 run's depth is never above `standard`.
- **Failure modes**

| Situation | Behaviour |
|---|---|
| ARGUS down / connection refused | circuit breaker opens 60 s; the sub-question continues on the light-web route, then Noetrix, then labelled model knowledge, with a named warning (`argus_down`) on the bundle and one `service.degraded`; **the step still ends `succeeded` and keeps its bundles** |
| `409 busy` (ARGUS runs one at a time, and the owner may be using it) | wait, retrying the start every 30 s up to `knowledge.argus.wait_busy_s`; then `argus_busy_timeout` and the fallback above. A 409 proves ARGUS holds no run for that `external_ref`, so nothing is left to cancel |
| ARGUS quota exhausted (`paused_quota`) | the step waits up to its budgeted wall time, cancels the ARGUS run, then degrades as above (`argus_quota`) |
| `redacted` or `local_only` project | refused before any request (`argus_refused_policy`): ARGUS's shipped engines profile sends prompts to a provider DS Agents marks `trains_on_prompts`. No vetted profile is named, so the request never carries an `engines_profile`; relay mode is refused too, then the fallback above |
| mode `off`, or no token and no `ARGUS_REPORTS_ROOT` | `argus_off`, then the fallback above |
| ARGUS plan gate unanswered (flags off) | DS gate timeout (default 24 h) → cancel the ARGUS run, mark the step `ask_owner` |
| degraded ARGUS run | imported with the `argus_degraded` warning; credibility is capped only when the panel was not positively judged (§3) |

## 5. Security and networking

- ARGUS listens on `127.0.0.1:8787` on Windows; DS containers reach it at
  `http://host.docker.internal:8787` (verified in the M0 networking spike).
- The token lives in both `.env` files, nowhere else: `ARGUS_SERVICE_TOKEN` and `ARGUS_SERVICE_HOSTS` in ARGUS's, `ARGUS_LINK_TOKEN` in DS's (set by name only, the same value); only the DS `orchestrator` service
  holds it. Sandboxes have no route to ARGUS.
- ARGUS keeps its own Telegram bot and token (one poller per token): the two bots are separate.

## 6. Tests

- Contract tests against a fake ARGUS aiohttp server (start → events → evidence → import mapping,
  busy, down, degraded, unjudged caps).
- A live check (`scripts/live_check_argus.py`) that starts a `quick` ARGUS run and imports its evidence.
