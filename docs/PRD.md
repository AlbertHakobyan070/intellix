# PRD — DS Agents: a personal Data-Science team in Telegram

| | |
|---|---|
| Owner | Albert Hakobyan (single user) |
| Status | Approved for build (consensus of the Opus 5.5 × Fable 5.1 design debate, 2026-11-01) |
| Related | [`SPEC.md`](SPEC.md) · [`TRD.md`](TRD.md) · [`MINIAPP_APP_FLOW.md`](MINIAPP_APP_FLOW.md) · [`CONSOLE_UX_BRIEF.md`](CONSOLE_UX_BRIEF.md) · [`IMPLEMENTATION_PLAN.md`](IMPLEMENTATION_PLAN.md) · [`debate/CONSENSUS.md`](debate/CONSENSUS.md) |

## 1. Summary

DS Agents is a **team of role-based AI agents that does data-science work for one owner**. The owner sends a
task from Telegram ("is this A/B result real?", "design a warehouse for these sources", "forecast next
quarter and explain it"). The team classifies the request, proposes an **explicit, typed plan** built from
vetted DS cookbooks, asks for approval when it matters, executes it in **sandboxed Python/R notebooks**
on the owner's PC, grounds method choices in the owner's **own course material (Noetrix)** and the web
(**ARGUS**), has an **independent critic** review methodology and every number, and delivers a cited
report, notebook, charts and data — with an ETA, a live event log and a cost ledger the whole way.

## 2. Problem

- General chat assistants answer DS questions fluently but **do not run the analysis**, choose tests and
  models inconsistently, invent numbers, and forget the owner's own conventions.
- The owner already has two strong pieces — **Noetrix** (grounded RAG over the owner's DS courses) and
  **ARGUS** (judged, cited web research) — but nothing that turns a request into an executed, reviewed,
  reproducible DS deliverable.
- DS work spans many specialities (statistics, ML, time series, causal inference, databases, BI…).
  One prompt cannot hold them all; a crowd of persona bots argues instead of working.

## 3. Goals and non-goals

**Goals**
1. **G1 — Correct DS by construction**: method choices from decision tables and assumption checks,
   pre-registered hypotheses, leakage and multiplicity checks, numbers only from computations.
2. **G2 — Deterministic, inspectable plans**: the same request, data profile and cookbook versions
   compile to the same plan; every plan is a document the owner can read, edit, approve, fork, replay.
3. **G3 — Whole lifecycle**: research → data collection → engineering/DB/DWH design → EDA/features →
   statistics/ML/TS/causal → visualisation → reports → MLOps hand-off.
4. **G4 — Grounded**: method and concept claims cite the owner's vault or judged web sources; model
   knowledge is labelled as such.
5. **G5 — Operable**: ETA (from history, never guessed), live progress, cost caps, crash/sleep resume,
   a beautiful Mini App console.
6. **G6 — Any model backend**: Claude (native), free proxies, OpenAI-compatible APIs, local models;
   per-role bindings, fallbacks, per-project data policy.
7. **G7 — Portable**: runs on the Windows PC today (`A:/DS_Agents`), moves to a VPS or AWS without redesign.

**Non-goals (v1)**
- Multi-tenant SaaS, team accounts, billing (single owner; allow-listed).
- Autonomous actions on external systems without approval (every external write is gated).
- Training foundation models; GPU clusters (a single local GPU is optional).
- Replacing Noetrix or ARGUS (they stay separate services with their own UIs).
- A Telegram forum/topic per department (rejected); per-project topics are a later option.

## 4. User and jobs to be done

**The owner**: a data-science student/practitioner who studies (AUA courses in maths, statistics,
probability, databases, ML/DL/RL, NLP, GenAI, data viz, BI, marketing analytics), builds projects and
wants a reliable DS partner available from the phone.

| Job | Example request | Tier |
|---|---|---|
| Recall and explain a method the way I learned it | "What do my notes say about choosing ARIMA orders?" | T0 |
| Quick computation | "Power for 5 % baseline, +0.5 pp, α 0.05" | T1 |
| Analyse a dataset properly | "Here's a CSV of an experiment — is B better?" | T2 |
| Model something | "Churn model with explanation and 3 retention actions" | T2 |
| Design data infrastructure | "Pick a database and draw an ERD + star schema for these sources" | T2 |
| Research a method | "State of the art in hierarchical forecast reconciliation" | T2 (ARGUS) |
| Run a project | "Demand forecasting system: research → data → models → dashboard → MLOps" | T3 |

## 5. Requirements

Priorities: **P0** must ship in v1 (M0–M8), **P1** v1.x (M9–M10), **P2** later.

### 5.1 Intake and conversation
| ID | Requirement | P |
|---|---|---|
| FR-1 | Every message is classified into **T0 answer / T1 task / T2 workflow / T3 project** with logged signals and confidence; the owner can force a tier (`/ask`, `/task`, `/plan`, `/project`) | P0 |
| FR-2 | Missing parameters are asked in **one batched question card** with defaults, never one question at a time | P0 |
| FR-3 | Files sent in chat (CSV, XLSX, Parquet, JSON, PDF, images ≤ 20 MB) land in the inbox, are hashed, type-checked and PII-sniffed, then attached to a project | P0 |
| FR-4 | Larger data: a path under `A:/DS_Agents`, a URL, a database connection, or the Mini App's resumable uploader | P0 |
| FR-5 | Voice notes are transcribed and treated as text requests | P1 |

### 5.2 Planning
| ID | Requirement | P |
|---|---|---|
| FR-10 | T2/T3 requests compile into a **Plan IR** from versioned **cookbooks**; the LLM only selects cookbooks and fills declared parameters/choice points; a deterministic compiler + validator produce the plan | P0 |
| FR-11 | Method selection (test, model family, CV scheme, forecasting ladder, database engine) comes from **decision tables** over the data profile; each choice records the rule or rationale and the rejected alternatives | P0 |
| FR-12 | A **pre-registration block** (hypotheses, primary metric, α, multiplicity correction, CV scheme, baselines, stop rule) is locked at the plan gate; any later deviation is a visible event | P0 |
| FR-13 | **Plan gate**: steps, side effects, budget, ETA, critic notes and a diff to the previous revision; approve / edit / reject; auto-approve within policy (budget and side-effect thresholds) | P0 |
| FR-14 | Plans are immutable revisions; **replan** produces a new revision with a reason; **fork from step** and **replay** are available | P0 |
| FR-15 | T3 projects run as phases, each a gated plan, with project memory (decisions log, data dictionary, ERD) | P1 |

### 5.3 Execution
| ID | Requirement | P |
|---|---|---|
| FR-20 | Code runs in **hardened per-project sandboxes** (Python, R, SQL via DuckDB) with no network by default; every executed cell is recorded in a notebook | P0 |
| FR-21 | Data moves between steps as **artifacts** (Parquet/DuckDB/JSON/figures) referenced by `art://` URIs; raw rows never enter prompts beyond the project's data policy | P0 |
| FR-22 | Network egress for data collection is a per-step, allow-listed, approved capability | P0 |
| FR-23 | Steps are idempotent and resumable after a crash, reboot or sleep; external writes execute at most once | P0 |
| FR-24 | GPU sandbox profile for deep learning when a GPU exists | P1 |

### 5.4 Knowledge
| ID | Requirement | P |
|---|---|---|
| FR-30 | Each sub-question is routed by a **route table**: owner material → Noetrix; empirical → compute; current facts → light web; literature → ARGUS; preferences → owner; fallback → labelled model knowledge | P0 |
| FR-31 | Evidence carries route, provenance, locator, verbatim quote and credibility; Noetrix `generated` text is never evidence | P0 |
| FR-32 | Conflicts between sources are recorded and shown ("where sources disagree"); a report cannot hide one | P0 |
| FR-33 | ARGUS deep research runs as a service call with its judged evidence imported | P1 |
| FR-34 | "Save this report to my vault" (gated Noetrix ingest) | P2 |

### 5.5 Review and reporting
| ID | Requirement | P |
|---|---|---|
| FR-40 | An independent **critic** (another model family when configured) reviews the plan, the results and the grounding of the final report | P0 |
| FR-41 | Every number in a deliverable traces to an artifact or a citation; untraceable numbers are cut and listed | P0 |
| FR-42 | Deliverables: report (Markdown/HTML/PDF), notebook (.ipynb), figures (PNG + interactive HTML), datasets, model cards, ERD/DDL, decision memo, slide summary | P0 |
| FR-43 | Reports carry assumptions, limitations, confidence labels and degradation banners | P0 |

### 5.6 Mini App console
| ID | Requirement | P |
|---|---|---|
| FR-50 | Screens: Home, New, Run (DAG + timeline), Plan gate, Artifacts, Evidence, Critic, Studio, Projects, Cookbooks, Engines, Ops, Settings ([`MINIAPP_APP_FLOW.md`](MINIAPP_APP_FLOW.md)) | P0 |
| FR-51 | Live updates by server push with automatic polling fallback; resumes by event sequence | P0 |
| FR-52 | Tap-to-verify on citations and on computed numbers (quote or code cell + output) | P0 |
| FR-53 | ARGUS's look: arsenal web-ui kit, Noetrix themes, Telegram light/dark sync, accessible | P0 |
| FR-54 | **Agent Studio**: each of the seven agents as an animated 3D character, alone (Roster) and together in a shared room (Studio), showing live whether it is idle, waiting on another agent, queued, thinking, working, handing an artifact over, reviewing, waiting for the owner, paused, blocked or done; projected deterministically from the event log; a text List view and a 2D fallback ([`AGENT_STUDIO.md`](AGENT_STUDIO.md)) | P1 |
| FR-55 | A presence strip on Home and `/team` in chat summarise the team's state and open the studio | P1 |
| FR-56 | A finished run can be replayed in the studio as a time-lapse of its event log (1×–600×, scrubber, jump to gates and failures) | P2 |
| FR-57 | **Recipe Book** for the owner: recipes with fill-in prompt templates, what to attach, what you get, fit verdicts and typical time/cost; a commands guide and template library; browse in `#/recipes`, use from chat with `/recipes` ([`RECIPE_BOOK.md`](RECIPE_BOOK.md)) | P1 |
| FR-58 | **Hooks**: owner automations (schedule, inbox file, run event, threshold → a recipe), always through the normal gates, data policy and budgets | P2 |
| FR-59 | Visual walkthrough per recipe (studio replay clip, plan diagram, sample outputs) | P3 |

### 5.6a Console and Studio (added 2026-11-19)

The owner, 2026-11-18: "I thought there would be agents or the 3D live building with live stuff, and I also thought
that the ui layout and design would be more special to the project and not a copy of Argus telegram mini-app design."
The design is [`CONSOLE_DESIGN.md`](CONSOLE_DESIGN.md); the decision is
[ADR-0017](adr/0017-studio-first-console-and-rust-studio-engine.md); the contract is
[`contracts/M7.md` §30](contracts/M7.md). These rows supersede FR-53's "ARGUS's look" and FR-55's Home strip (Home is
the studio; `/team` stays), and raise the Studio of FR-54 to P0.

| ID | Requirement | P |
|---|---|---|
| FR-80 | **Studio first:** the console opens on a live 3D building of the lab with all seven agents and all nine stations visible at once, each agent placed and posed by its presence state | P0 |
| FR-81 | **Its own identity:** DS Agents' section-drawing look (poche, elevation marks, dimension strings, callouts), two lab themes as defaults (`lab-night`, `lab-day`), the Plex faces, a lab cast with role props; nothing of the ARGUS console's look; the kit's and the Noetrix themes stay selectable | P0 |
| FR-82 | **Camera stops as routes:** building, floor and agent, with Telegram's BackButton walking back through them; a phone layout (scene, KPI strip, sheet, a floor rail under the thumb) and a wide layout (rails beside the scene) | P0 |
| FR-83 | **Panels with traced numbers:** waiting on you (deep links to the gate screen; nothing is approved from the scene), the session's activity, runs, the day's spend and the agent counts, each from a served field (`CONSOLE_DESIGN.md` §6); a figure with no served source is not shown | P0 |
| FR-84 | **Rust and three.js:** a zero-dependency Rust engine compiled to WebAssembly computes the scene's motion as a pure function of presence and time, so replay is exact; three.js renders; the only CSP change is `'wasm-unsafe-eval'` | P0 |
| FR-85 | **Never blank, never silent:** a text List view, an `aria-live` region for waiting, blocked and delivered, reduced motion honoured, and a 2D section with a named banner when WebGL2 or WebAssembly is unavailable | P0 |
| FR-86 | **Fast on a phone:** the DOM shell and 2D section within 1.5 s and the 3D scene within 2.5 s through the tunnel; no frame drawn while nothing moves; the budgets of `CONSOLE_DESIGN.md` §12 | P1 |

### 5.7 Operability
| ID | Requirement | P |
|---|---|---|
| FR-60 | One **edited progress card** per run in Telegram (throttled), with the ETA band (p50 and p80) and spend | P0 |
| FR-61 | **ETA from history**: per-step duration models updated by every finished run; "from N past runs" shown; priors labelled | P0 |
| FR-62 | Append-only **event log** for every run; cost **ledger** with budget reservation per call, step, run and day | P0 |
| FR-63 | `/status` health: gateway, engine, database, sandboxes, tunnel, Noetrix, ARGUS, providers | P0 |
| FR-64 | Cancel drains (finish the current step, keep state); `/continue` resumes | P0 |

### 5.8 Engines and privacy
| ID | Requirement | P |
|---|---|---|
| FR-70 | Per-role model bindings with fallbacks and failure policies; profiles switchable from chat and console (ported ARGUS engines — implemented) | P0 |
| FR-71 | Native Claude driver (effort, caching, refusal fallbacks) and Noetrix as a provider/grounding source (implemented) | P0 |
| FR-72 | Per-project **data policy** `cloud_ok \| redacted \| local_only`, enforced where data enters a prompt and in the engine facade (implemented) | P0 |

## 6. Telegram commands

| Command | Does |
|---|---|
| `/start`, `/help` | intro, command guide |
| `/ask <question>` | force T0: answer with route label (Noetrix / model / web) |
| `/task <request>` | force T1: one cookbook, one step |
| `/plan <request>` | force T2: plan, gate, execute |
| `/project <name> [goal]` | create or open a project; T3 phases |
| `/runs` | recent runs with status, ETA, spend |
| `/status` | health of every component |
| `/team` | what each agent is doing right now (Agent Studio summary), with an Open studio button |
| `/recipes [topic]` | request recipes that fit the crew, with fill-in templates; Use starts one |
| `/hooks` | list, pause or delete your automations |
| `/cancel [run]`, `/continue [run]` | drain-cancel, resume |
| `/budget` | spend today/month vs caps; change caps |
| `/engines` | profile, per-tier models, switch profile (ARGUS-style) |
| `/kb <query>` | search the Noetrix vault directly (evidence list, no synthesis) |
| `/research <topic>` | ARGUS deep research as a step |
| `/data` | list project datasets; attach the last upload |
| `/whoami` | your Telegram id (setup aid) |

Inline buttons: Approve / Edit / Reject on plan gates; Answer options on question cards; Open in
console (`web_app` deep link) on every card.

## 7. Non-functional requirements

| ID | Requirement |
|---|---|
| NFR-1 | T0 answer ≤ 30 s p90; T1 first result ≤ 5 min p90 on the PC |
| NFR-2 | No lost work: a crash, reboot or sleep resumes from the last committed step; at-most-once external writes |
| NFR-3 | Cost: default caps T0 $0.03, T1 $0.25, T2 $3, T3 $10 per phase; daily cap; alerts at 80 % |
| NFR-4 | Security: one allow-listed Telegram user; console auth by signed `initData`; secrets only in `.env`; sandboxes without network, secrets or Docker access |
| NFR-5 | Privacy: `local_only` projects never reach a cloud model; Fable 5.1 excluded where 30-day retention is not acceptable |
| NFR-6 | Portability: every path from `DS_AGENTS_HOME`; `art://` URIs; same images on PC, VPS, AWS |
| NFR-7 | Observability: event log is the source of truth; traces optional (Phoenix); metrics as SQL views |
| NFR-8 | Accessibility: Mini App meets WCAG 2.1 AA contrast, keyboard and screen-reader basics |
| NFR-9 | Reproducibility: pinned images, seeds, plan digests, artifact hashes; a notebook re-executes to the same digests |

## 8. Success metrics

| Metric | Target at v1 |
|---|---|
| Benchmark task success (hermetic suite, synthetic ground truth) | ≥ 85 % T1, ≥ 70 % T2 |
| Trap recall (planted leakage, SRM, Simpson's paradox, peeking, duplicates) | ≥ 90 % |
| Numbers traced in deliverables | 100 % (untraceable numbers cut) |
| Citations that resolve (vault chunk / ARGUS quote / artifact) | 100 % |
| ETA calibration: share of steps finishing under their p80 | 75–85 % |
| Plan determinism (same inputs → same plan digest) | 100 % |
| Median owner time at gates | < 2 min |
| Cost per T2 task (claude-max profile) | ≤ $3 p90 |

## 9. Release plan (summary — details in [`IMPLEMENTATION_PLAN.md`](IMPLEMENTATION_PLAN.md))

| Release | User-visible |
|---|---|
| v0.1 (M0–M2) | Chat bot with T0 answers, `/status`, engines; platform spikes recorded |
| v0.2 (M3–M4) | Plans, gates, sandbox; **T1 tasks usable** |
| v0.3 (M5) | Agents + first 8 cookbooks; **T2 workflows usable** |
| v0.4 (M6–M7) | Knowledge routing (Noetrix, ARGUS), Mini App v1 |
| v1.0 (M8) | ETA calibration, observability, evaluation gates |
| v1.x (M9–M10) | Full cookbook catalogue, R/GPU images, T3 projects, hardening, VPS rehearsal |

## 10. Assumptions and open questions

- **A1**: Docker Desktop with WSL2 runs on the PC; `A:` is a local NTFS drive (M0 measured I/O: ADR-0003 puts the CAS on ext4; the boot mode is still open, ADR-0002).
- **A2**: Noetrix and ARGUS keep running as separate services; ARGUS accepts three small changes ([`ARGUS_INTEGRATION.md`](ARGUS_INTEGRATION.md)).
- **A3**: The owner has an Anthropic API key for the `claude-max` / `hybrid` profiles; `free-proxy` works without one.
- **Q1**: A domain on Cloudflare for a stable Mini App URL (else Tailscale Funnel or the quick tunnel).
- **Q2**: Per-project data policies for coursework vs private datasets (default `cloud_ok` for public/course data, `redacted` for personal data).
