# Context pack — DS Multi-Agent Team (Telegram + PC backend)

> Shared brief for the architecture debate (Opus 5.5 vs Fable 5.1) and for every later
> build session. Facts below were read from the source repositories on 2026-11-01;
> anything marked **UNVERIFIED** came from a degraded research run and must be checked.

---

## 1. The mission (the owner's prompt, squeezed and augmented)

Build a **personal Data-Science multi-agent team** that lives on the owner's Windows PC
(later a VPS / AWS), is driven from **Telegram** (chat + a Mini App console), and turns a
task or request into:

1. **Solutions and orchestration plans**: which role-based agents, tools, skills and
   operational DS blueprints/cookbooks to use, in which order, with which data, under
   which budget and approval gates. Plans are **explicit, typed, deterministic step lists**
   (not free-form chat) and their depth scales with task complexity: a quick answer, a
   single-specialist task, a multi-agent workflow, or a multi-phase project.
2. **End-to-end DS execution** across the whole lifecycle:
   - research (web via ARGUS, personal knowledge via Noetrix RAG, papers);
   - data research, fetching and collection (APIs, files, scraping, public datasets,
     SQL sources), licensing and PII checks;
   - data engineering: ETL/ELT, pipelines, data contracts, data quality;
   - **database selection** (OLTP/OLAP/document/graph/time-series/vector), ERD and schema
     design, data-warehouse modelling (Kimball, Data Vault, medallion), DWH/ETL/ELT
     requirements derived from the task, the goal and the data;
   - preprocessing, EDA, feature engineering and feature selection;
   - statistics and probability (descriptive/inferential, frequentist/Bayesian,
     parametric/non-parametric, experimental design, power, multiple testing);
   - mathematics (linear algebra, calculus 1–3, numerical methods, discrete maths) as
     derivation/verification support;
   - ML/DL/RL/NLP/GenAI model brainstorming, training, tuning, evaluation, explainability;
   - time series and forecasting, causal inference and A/B testing, BI, business and
     marketing analytics (KPIs, funnels, cohorts, CLV, attribution, MMM);
   - data visualisation, dashboards, reports, notebooks, slide-ready summaries;
   - MLOps hand-off: packaging, tracking, monitoring, reproducibility.
3. **RAG-aware reasoning routes**: for each sub-question decide whether to ground in the
   owner's own knowledge base (Noetrix), run live web research (ARGUS), compute the
   answer empirically (sandboxed code), rely on model knowledge, or ask the owner, and
   record the route and its evidence.
4. **Operability**: ETA estimates and an append-only event log for every run, cost and
   token ledgers, provenance for every artifact, a beautiful and informative Mini App.
   ("EAT" in the owner's prompt is read as **ETA** (time-to-completion estimates) next to
   event logs; source-trust scoring in the E-E-A-T sense is covered too, as evidence
   credibility.)
5. **Buildability with Claude Code**: the outputs of this design session are the "gold
   blueprints" the owner will execute in later Claude Code sessions (Opus 5.5 / Sonnet 5.5
   with subagents, MAX effort, ultracode on). The owner starts those sessions; this
   session does not run ultracode workflows.

## 2. Hard constraints and owner preferences

| # | Constraint |
|---|---|
| C1 | Backend runs on the owner's **Windows PC** first. **All files live under `A:/DS_Agents`** (configurable root, `DS_AGENTS_HOME`); later a VPS or AWS (Kubernetes + object storage). |
| C2 | Front door is a **Telegram bot** (single owner, allow-listed) plus a **Telegram Mini App** console reshaped from ARGUS's Mini App. |
| C3 | The agents do **sandboxed programming and Jupyter-notebook workloads**, build reports and store them. |
| C4 | **Any LLM backend**: reuse ARGUS's modular engine registry (providers, profiles, role bindings, fallbacks), add native Claude support and **Noetrix as an optional grounded-generation / retrieval backend**. |
| C5 | **Noetrix** (the owner's RAG over DS course material) is attached later via MCP/HTTP; design for it now. It may later run on Kubernetes (cloud VPS or AWS, or a Pinecone-indexed variant) and serve many concurrent agent queries. |
| C6 | Optional link to **ARGUS** (the owner's research bot) for cited web research. |
| C7 | Event logs + ETAs + provenance; the plan must be inspectable and resumable. |
| C8 | Secrets only in `.env`; config files hold env-var *names*, never values (ARGUS rule). |

## 3. Existing asset 1 — ARGUS research bot (`AlbertHakobyan070/argus-research-bot`)

Python 3.12, `langgraph>=1.2.8,<2`, `langchain>=1.3`, `langgraph-checkpoint-sqlite`,
`aiosqlite`, `python-telegram-bot[ext]>=21.6`, `pydantic>=2.7`, `httpx 0.28`,
`aiohttp>=3.14` (Mini App server), `openai>=2.44` (engine driver), `trafilatura`, `pypdf`,
`reportlab`, `ddgs`. Runs on Windows (Git Bash `scripts/run.sh`) and macOS.

**Graph.** `intake → brief → scout ═╣PLAN GATE╠═ research → outline → compose → analyst →
panel → report_builder ═╣REPORT GATE╠═ deliver`. Gates are LangGraph `interrupt()`s resumed
by a run driver; panel can route back for a bounded gap wave or a targeted rewrite. Quick
path `/ask`: intake → quick_answer → deliver. Cancel = drain (finish current step, keep the
checkpoint, `/continue` resumes). One run researches at a time.

**Trust model.** Links only from live search or the user; every source digested into
claims with verbatim-checked quotes; a separate judge grounds each claim against its
quotes; failing claims are cut to an appendix; degradations are announced as banners.
Outputs: `report.md`, PDF, `metadata.json`, `evidence.json` (sources with credibility
scores, notes, findings, panel verdicts, engine provenance, spend ledger).

**Engines (the part to port).** `src/argus/engines/`:
- `roles.py` — role ids (`intake.classify`, `brief.draft`, `research.digest`, …), each with
  a tier (`cheap|strong|judge`), JSON roles, failure-policy classes
  (`SKIPPABLE_ROLES` → `skip_item`, `DEGRADABLE_ROLES` → named deterministic degradation,
  `MUST_RAISE_ROLES`).
- `schema.py` — pydantic `ProviderSpec` (base_url[_env], api_key_env NAME, headers,
  extra_body, json mode, token param, models endpoint, known models, model preferences,
  rpm limit, timeouts, retry caps, quota wait), `EngineSpec`, `RoleBinding` (primary +
  ordered fallbacks + `on_exhausted`), `Profile` (tiers + role overrides), `EnginesConfig`,
  `EnginesSnapshot` (resolved, stored in the checkpointed run config so resumes reproduce).
- `registry.py` — layered config (defaults file → gitignored local file → library
  settings), static validation at startup (no network), live `/models` resolution at run
  start, key redaction, model-family detection (judge/writer diversity warning), call
  summaries for `metadata.json`.
- `llm_openai.py` — one OpenAI-compatible driver (served model, routed-via, finish reason,
  usage incl. reasoning tokens, rate-limit headers); `Driver` protocol reserved for native
  drivers (`ProviderSpec.kind`, "future: anthropic_native").
- `llm.py` — the facade `complete(role, messages, engines=…)`: transient retries with
  backoff and Retry-After, quota wait + 60 s provider latch, truncation retry for JSON
  roles, one "reply with only the JSON" nudge on validation failure, fallbacks, then the
  role's policy (`EngineError` / `EngineSkipped` / `EngineDegraded` / `QuotaExhausted`), a
  `CallRecord` per attempt.
- `ledger.py` — `SpendLedger`: atomic capped budgets, counters, USD.
- `argus_engines.json` — providers: `freellmapi` (local free proxy, default), `groq`,
  `openrouter`, `gemini` (OpenAI-compat), `openai`, `anthropic` (via OpenAI-compat layer;
  known models `claude-fable-5-1`, `claude-opus-5-5`, `claude-sonnet-5-5`,
  `claude-haiku-5-5`), `ollama`, `lmstudio`. Profiles: `free-proxy`, `proxy+direct-judge`,
  `max-quality` (Haiku 5.5 cheap / Sonnet 5.5 strong / Opus 5.5 judge), `local-ollama`,
  `local-lmstudio`, `hybrid-local`. Exa pricing block.

**Mini App console** (`src/argus/webapp/`): aiohttp on `127.0.0.1:8787`; public URL from a
supervised **cloudflared quick tunnel** (random `*.trycloudflare.com`, re-registered as the
chat's menu button on every change) or `ARGUS_WEBAPP_PUBLIC_URL`; every `/api/*` call is
authenticated by Telegram `initData` (HMAC with the bot token, max age, single allowed user
id); strict CSP (scripts only from self and telegram.org). Frontend: vanilla ES modules, a
hash router (`#/runs`, `#/run/<id>`, `#/new`, `#/media`, `#/engines`, `#/settings`), the
vendored **arsenal web-ui kit** (tokens, rail + top bar shell, IBM Plex + Fraunces type, motion,
icons) and 10 **Noetrix themes** (Tokyo Night, Nordic Slate, Obsidian & Electric Iris, …),
Telegram theme sync, skeleton loaders, explicit problem panels, MainButton/BackButton use.
Run view: progress timeline (polls `/events?after=seq` every 2 s), plan gate, report gate,
report reader with **tap-to-verify citations** (popover with the verbatim quote),
send-to-chat.
**Event bus** (`bot/progress.py`): per-run ring buffer (500 events, `seq`, `ts`, `kind`, `node`,
`data`), readers poll `since(seq)`; the Telegram progress card is edited every 3 s.
**Library**: aiosqlite run + asset registry; LangGraph checkpoints in SQLite, both outside
synced folders. Default vault root `A:\DS_Vault\DS Main Vault\DS_AUA_Toolkit\Assets\Argus`.

**Weak points to improve on:** single run at a time; SQLite everywhere; polling only;
quick tunnel URL changes every restart; one process hosts bot + console + runs.

## 4. Existing asset 2 — Noetrix (`AlbertHakobyan070/Advanced-Obsidian-RAG`)

Grounded, cited QA over the owner's vault (DS courses: maths, statistics, probability,
databases, ML/DL/RL, NLP, GenAI, data viz, BI, marketing analytics, data structures …;
books, lecture notes, homework/exams, notebooks, code; lecture audio to be transcribed).
- **Query API `:8051`** (FastAPI, warm): `POST /search` (retrieval only, no LLM — *the
  primary agent call*), `POST /query` (cited answer + confidence; per-call configured
  provider/model), `POST /evidence_pack` (2–4 sub-questions → merged evidence with
  provenance, coverage, gaps), `POST /compare`, `POST /graph/expand` (canvas graph walk),
  `POST /answer` (generate over caller-supplied docs), `GET /chunks/{id}`, `GET /outline`,
  `GET /health`, `GET /schema`. Presets `code | concept | synthesis`; knobs: `top_k`,
  `dense_top_k`/`sparse_top_k`, `rerank`, `rerank_instruction`, lanes and weights, `decompose`,
  relevance `gate`, `source_file`/`pages`, `include_text`, `max_sources`.
- **Console API `:8052`** (Corpus Ledger): documents, ingest jobs (status, progress,
  **ETA from past runs of that job kind — never guessed**), engines map, OCR studio.
- **MCP server** (`mcp_server.py`): stdio or streamable HTTP `:8053/mcp`; tools
  `noetrix_health`, `noetrix_outline`, `noetrix_search`, `noetrix_evidence_pack`,
  `noetrix_query`, `noetrix_compare(_options)`, `noetrix_get_chunk`, `noetrix_stats`,
  `noetrix_documents`, `noetrix_vault_search`, `noetrix_ingest`, `noetrix_job`,
  `noetrix_engines`, `noetrix_set_engine` + tiered dispatchers `noetrix_read|change|remove`.
  Read/mutating/destructive annotations; optional bearer `RAG_API_TOKEN`; Host/Origin checks.
- **Retrieval**: hybrid dense (ChromaDB, bge-small-en-v1.5; EmbeddingGemma 2 GPU sidecar
  optional) + sparse (bm25s) fused by RRF (k=60), code lane, scope lanes, cross-encoder /
  HTTP / lexical rerank, relevance gate (abstains), small-to-big expansion, citation
  verification. **Provenance** per chunk: `authored | source | generated`; generated text is
  never evidence. Domain signals map: `stats, ml, nlp, viz, biz, ts, db, math, swe, prog`;
  content signals: `homework, lectures, books, tech_books, cheatsheets, notebooks, capstone,
  coursera, daily_notes, current, passed`.
- **Generation**: provider registry (`kind: openai | anthropic` wire protocols; keys by env
  name), FreeLLMAPI default.
- **Deploy**: Docker Compose and kustomize manifests (`rag`, `freellmapi`, opt-in
  paddleocr/rerank/embed-gpu). **`replicas: 1` on purpose**: ChromaDB on-disk store has one
  writer and the PVCs are ReadWriteOnce; read scale-out would need a read-only deployment
  over a ReadOnlyMany index copy (not built) or a server-mode vector DB.

## 5. Existing asset 3 — the ARGUS research report on this very topic (degraded run)

`report_2.md` + `evidence.json` (66 sources, 73 findings, **0 judged** — every grounding
batch hit a 429; treat as leads, not facts). Useful leads:
- LangGraph supervisor / subagents-as-tools pattern; subagents stateless, memory in the
  supervisor; `Send` fan-out for parallel specialists; `Command` for handoffs; `interrupt()`
  for HITL; checkpointer per `thread_id` (Postgres/Redis in production); explicit state
  reducers; test state transitions, not only outputs.
- Deep Agents (`deepagents`) subagent spec: name, description, system prompt, skills dir,
  model, `mode: fork|isolated`.
- Sandboxing: ephemeral or per-conversation Docker containers (no network by default,
  read-only root, non-root uid, CPU/mem/pids limits, timeouts, tmpfs), gVisor/nsjail/
  Firecracker for stronger isolation, Pyodide/WASM for in-process sandboxes
  (`langchain-sandbox`), idle cleanup (~10 min), snapshot/fork for parallel hypotheses.
- Observability: per-agent latency percentiles, token/cost by agent and model, error
  rates by type with alerts, escalation (HITL) rate, OpenTelemetry traces, MLflow trace
  DAGs, Prometheus/Grafana, online evals on 10–20 % sampled traffic, annotation queues.
- Repos to skim for ideas: `francescofano/langgraph-telegram-bot`, `5dive-ai/langgraph-telegram-hitl`,
  `dor-rondel/telegram-data-agent`, `philogicae/telegram-agent-mcp-client`,
  `onyx-dot-app/python-sandbox`, `evylegzhanin/agent-with-sandbox`, `langchain-ai/open-swe`.
- **UNVERIFIED / likely wrong:** "langgraph 0.6.0" pins (ARGUS already runs 1.2.x), "MCP =
  Multi-agent Coordination Protocol" (it is the Model Context Protocol), Python 3.14
  requirements, `trpc_agent_sdk` claims.

## 6. Existing asset 4 — the owner's Gemini ("Argon") conversation

Title: **"Multi-Agent Data Science Telegram Bot"** — full export in
`docs/research/gemini-argon-conversation.md` (9 turns). Its proposals, to be adopted,
adapted or rejected explicitly by the debate:
- LangGraph hierarchical supervisor + **aiogram 3** gateway; Hermes Agent / DeepSeek `dsh`
  rejected for DS work on determinism, role isolation and token efficiency grounds
  (5–10× fewer billable tokens claimed for isolated nodes vs one ReAct context; unverified figure).
- A 13-persona roster: Chief DS Director, Statistician, Probability & Math, Data Analyst,
  DataViz, SQL Specialist, DBA, Programmer, MLOps, Data Quality Auditor, Feature Engineer &
  ML Scientist, LLMOps & RAG Specialist, Model Governance & Explainability, Technical Writer.
- **Telegram supergroup forum topics** per department (`#general-director`, `#sql-and-db`,
  `#math-and-stats`, `#eda-and-dataviz`, `#ml-and-mlops`, `#live-trace-logs`, `#vault-ops`).
- **Local Telegram Bot API server** (Docker) to lift uploads to 2 GB.
- **Out-of-band artifact bus**: DuckDB + Arrow/Parquet; agents pass pointer URIs
  (`artifact://session/x.parquet`), never raw rows.
- `langgraph-checkpoint-postgres`; time travel by replying to an old bot message (fork the
  checkpoint); one edited status message; `interrupt_before` approval gates; local
  self-healing retry loops (max 3).
- Hard guardrails: never raw rows in prompts; never compute maths in text (sympy/scipy
  tool calls); least-privilege tools per node; never evaluate on training data; leakage
  check; assumption checks before parametric vs non-parametric tests; never > 4096-char dumps.
- Noetrix as the "epistemic and procedural spine": `/search` first, per-department presets,
  cheapest-first escalation ladder (scope words → preset → top_k → HyDE/HyPE →
  parent_context), DECOMPOSE → SEARCH → SYNTHESIZE → VERIFY, chunk-id pointers +
  `GET /chunks/{id}`, `/compare`, `GET /stats` for live corpus shape, MCP permission tiers
  mapped to Telegram approval buttons, PaddleOCR on demand, `.canvas` ERD/causal-graph editing.
- **Known inaccuracies**: Noetrix's README says no preset turns HyDE on (Gemini says
  `synthesis` does); its sample client guesses response field names; Hermes/`dsh` claims are
  unverified.

## 7. Claude platform facts that matter here (from the official Claude API skill, cached 2026-10-06)

| Model | ID | Context / max out | $ in / out per MTok | Notes |
|---|---|---|---|---|
| Fable 5.1 | `claude-fable-5-1` | 1M / 128K | 10 / 50 | most capable; thinking always on; forced `tool_choice` any/tool → 400; 30-day retention required |
| Opus 5.5 | `claude-opus-5-5` | 1M / 128K | 4 / 20 | default flagship; thinking can't be disabled; **effort default `medium`**; forced tool_choice → 400 |
| Sonnet 5.5 | `claude-sonnet-5-5` | 1M / 128K | 2 / 10 | `between_tools` to turn thinking off; effort default `high` |
| Haiku 5.5 | `claude-haiku-5-5` | 1M / 128K | 0.10 / 0.50 (≤100K prompt) | cheap router/extractor |

- From API version `2026-10-21`, `temperature`/`top_p`/`top_k` are rejected on every model.
- Server-side refusal `fallbacks` (beta) recommended on Opus 5.5 / Sonnet 5.5 / Fable 5.1.
- Structured outputs via `output_config.format`; `strict: true` tools; prompt caching
  (prefix-stable: tools → system → messages); Batches API at 50 % cost; compaction (beta);
  task budgets (beta); MCP connector (`mcp_servers` + `mcp_toolset`, beta).
- Four agent harness options: **manual loop**, **Tool Runner** (SDK helper, your tools only),
  **Managed Agents** (Anthropic-hosted loop + sandbox, multi-agent workflows, scheduled
  deployments, vault credentials; beta), **Claude Agent SDK** (Claude Code as a library:
  built-in Read/Write/Edit/Bash/Grep/Web tools, subagents, hooks, permissions, sessions,
  MCP; you host it). Agent SDK and Managed Agents are Claude-only; the owner wants
  multi-provider backends.

## 8. Decisions the debate must settle (D-list)

| ID | Decision |
|---|---|
| D1 | **Orchestration harness**: LangGraph vs Claude Agent SDK vs Managed Agents vs Pydantic AI / OpenAI Agents SDK / Google ADK / CrewAI / AutoGen — or a hybrid (which layer does what). |
| D2 | **Telegram framework**: python-telegram-bot (ARGUS reuse) vs aiogram 3; polling vs webhook. |
| D3 | **Process topology** on the PC: one process vs bot gateway + API + workers + sandboxes; queue choice (none / Postgres-based / Redis / Temporal); how concurrency works. |
| D4 | **Persistence**: SQLite vs Postgres (+pgvector?) for runs, checkpoints, event log, ledger; DuckDB/Parquet for analytical data; artifact store layout under `A:/DS_Agents`; S3-compatible abstraction for later. |
| D5 | **Sandbox / notebook runtime**: Jupyter kernels in Docker (per project), kernel gateway, E2B/Daytona-style, Pyodide, Claude code-execution tool; Python + R + SQL; network policy; Windows + WSL2 + Docker Desktop realities (drive mounts, performance, GPU). |
| D6 | **Agent roster**: which role-based agents exist (vs skills/cookbooks loaded into fewer agents); responsibilities, tools, model tier per role; critic/reviewer design. |
| D7 | **Plan IR and determinism**: the typed plan schema, how cookbooks compile into it, gates, validators, replay, budgets, idempotency. |
| D8 | **Complexity tiers and routing**: how intake classifies a request and selects the orchestration depth. |
| D9 | **Knowledge routing (RAG decision routes)**: Noetrix vs ARGUS vs compute vs model knowledge vs ask-owner; evidence grading and citation contract. |
| D10 | **Cookbook / blueprint format** and initial catalogue. |
| D11 | **Engine registry port**: roles for this system, native Anthropic driver, Noetrix as a provider kind, per-role model defaults, cost controls. |
| D12 | **Event log + ETA + observability**: schema, ETA method, OpenTelemetry/Langfuse/Phoenix/MLflow choice, metrics. |
| D13 | **Mini App**: reuse ARGUS stack (aiohttp + vanilla ES modules + arsenal kit) vs a new SPA framework; push (SSE/WebSocket) vs polling; screens. |
| D14 | **Telegram ↔ PC link**: cloudflared quick vs named tunnel vs Tailscale Funnel vs ngrok; menu button lifecycle; security. |
| D15 | **ARGUS integration**: in-process import vs HTTP API vs MCP vs shared queue. |
| D16 | **Noetrix integration and scale-out path**: MCP vs HTTP client; async concurrency; k8s read replicas / server-mode vector DB / Pinecone. |
| D17 | **Security**: allow-listing, sandbox isolation, secrets, prompt-injection handling for fetched data, approval gates for side effects. |
| D18 | **Evaluation**: DS task benchmark, golden runs, LLM-judge diversity, regression gates. |
| D19 | **Deployment path**: PC (Docker Desktop/WSL2) → VPS (Compose or k3s) → AWS (EKS/ECS, S3, RDS). |
| D20 | **Build plan with Claude Code**: milestone order, session sizing, subagent roles (Opus vs Sonnet), verification gates, what can be parallelised. |
