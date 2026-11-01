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
| **A1 — service token** | `api.auth` accepts `Authorization: Bearer <ARGUS_LINK_TOKEN>` next to `tma <initData>` | constant-time compare; only for an allow-list of routes (`POST /api/runs`, `GET /api/runs/{id}`, `GET …/events`, `GET …/evidence`, `GET …/report`, `POST …/plan`, `POST …/report`, `POST …/cancel`); `request[USER]` becomes a service principal `{id: 0, first_name: "dsa"}`; the token is never logged; unset token → the mode is off |
| **A2 — origin and chat silence** | `POST /api/runs` accepts `origin: "dsa"`, `notify_chat: false`, `external_ref` | a DS-started run still shows in ARGUS's own `/runs` (origin `dsa`), but ARGUS does not post its progress card or report preview to the owner's chat: DS Agents shows them in its own progress card and Mini App |
| **A3 — unattended gates** | `auto_approve_plan: bool`, `auto_send_report: bool` (plus the existing `length`, `depth`, `engines_profile`, `recency`, `overrides`) | lets a run go end to end inside a budget; with the flags off, DS Agents relays ARGUS's gates to the owner as its own gate cards |

Each is a small, testable change with ARGUS's own hermetic tests (`tests/test_webapp_api.py`,
`tests/test_webapp_auth.py`). Until A1–A3 land, the link runs in **relay mode**: DS Agents can
only show the owner a deep link ("Open in ARGUS") and import the finished `evidence.json` from
`ARGUS_REPORTS_ROOT` by run id.

## 3. Contract (DS Agents → ARGUS)

```http
POST {ARGUS_API_URL}/api/runs
Authorization: Bearer {ARGUS_LINK_TOKEN}
Content-Type: application/json

{"topic": "State of the art in hierarchical forecast reconciliation for retail, 2024–2026",
 "length": "medium", "depth": "standard", "recency": "y",
 "origin": "dsa", "notify_chat": false, "external_ref": "run_01JCA3…/research.lit_review",
 "auto_approve_plan": true, "auto_send_report": true}
```

| Step | Call | DS Agents does |
|---|---|---|
| start | `POST /api/runs` | records `argus_run_id` on the step; reserves `argus_runs: 1` in the ledger |
| follow | `GET /api/runs/{id}/events?after={seq}` every 3 s (ARGUS has no push) | maps ARGUS stage events to `knowledge.argus_progress` events; the step's ETA uses ARGUS's own past stage durations |
| plan gate (flags off) | `GET /api/runs/{id}` shows `awaiting: "plan"` | opens a DS gate card with ARGUS's sub-questions and found sources; the owner's choice goes to `POST /api/runs/{id}/plan {action: approve\|edit\|cancel}` |
| result | `GET /api/runs/{id}/evidence`, `GET /api/runs/{id}/report?format=html` | imports findings into an Evidence Bundle (below); stores report + evidence in the CAS |
| cancel | `POST /api/runs/{id}/cancel` | ARGUS drains (finishes its step, keeps its checkpoint) |

**Importing ARGUS evidence** (`evidence.json` schema 1: `sources`, `notes`, `findings`, `panel`, `engines`, `degraded`):

| ARGUS field | DS Evidence item |
|---|---|
| finding with `status: kept` and a grounding verdict `supported` | `source_kind: argus_finding`, `provenance: web`, credibility base 0.8 × source `credibility_score` |
| finding kept but **unjudged** (panel `judged < total`, e.g. 429s) | credibility **capped at 0.5**, flagged `unjudged`; the report banner says so |
| finding cut by the judge | never imported |
| `sources[].url`, note quotes | `locator {url, title, published}`, `quote` (verbatim, already checked by ARGUS) |
| `degraded: true`, `degradations[]` | copied into the bundle's `warnings`; shown in the Evidence screen |

## 4. Scheduling, budgets and failure

- **Concurrency**: ARGUS researches one run at a time → DS resource gate `argus = 1`. A second
  research step waits in the queue with an ETA ("ARGUS busy, ~12 min").
- **Budgets**: ARGUS keeps its own Exa ledger; DS records `argus_runs` and the run's `exa_usd` (from
  ARGUS `metadata.json`) in its ledger so the owner sees one total.
- **Failure modes**

| Situation | Behaviour |
|---|---|
| ARGUS down / connection refused | circuit breaker opens 60 s; the step degrades to the light-web route + Noetrix + labelled model knowledge, with a banner; never silent |
| ARGUS quota exhausted (`paused_quota`) | the step waits up to its budgeted wall time, then degrades as above |
| ARGUS plan gate unanswered (flags off) | DS gate timeout (default 24 h) → cancel the ARGUS run, mark the step `ask_owner` |
| degraded ARGUS run | imported with warnings and capped credibility |

## 5. Security and networking

- ARGUS listens on `127.0.0.1:8787` on Windows; DS containers reach it at
  `http://host.docker.internal:8787` (verified in the M0 networking spike).
- `ARGUS_LINK_TOKEN` lives in both `.env` files, nowhere else; only the DS `orchestrator` service
  holds it. Sandboxes have no route to ARGUS.
- ARGUS keeps its own Telegram bot and token (one poller per token): the two bots are separate.

## 6. Tests

- Contract tests against a fake ARGUS aiohttp server (start → events → evidence → import mapping,
  busy, down, degraded, unjudged caps).
- A live check (`scripts/live_check_argus.py`) that starts a `quick` ARGUS run and imports its evidence.
