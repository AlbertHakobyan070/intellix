# Session runbook — building DS Agents with Claude Code (Opus 5.5 + Sonnet 5.5, ultracode)

> The "gold blueprint" for the build: how to prepare, how to start each Claude Code session, what to paste,
> which saved workflow runs, how to verify, and when a milestone is done. Milestone content lives in
> [`../IMPLEMENTATION_PLAN.md`](../IMPLEMENTATION_PLAN.md); decisions in [`../debate/CONSENSUS.md`](../debate/CONSENSUS.md);
> standing rules in [`../../CLAUDE.md`](../../CLAUDE.md).

---

## 1. One-time preparation

> First time on the PC? Follow [`PC_KICKOFF.md`](PC_KICKOFF.md): prerequisites, settings for low-intervention runs, Remote Control, and the exact M0 start command.

**On the PC** (needed from M0 on; the spikes must run where Docker, WSL2 and `A:` are):

```powershell
# Windows: create the home and clone the repo into it
mkdir A:\DS_Agents; cd A:\DS_Agents
git clone https://github.com/AlbertHakobyan070/DS-multi-agents app
cd app; git checkout main   # or the branch the previous session left
```

- Docker Desktop (WSL2) or the WSL2 Docker Engine distro — see [`../TELEGRAM_PC_LINK.md` §2](../TELEGRAM_PC_LINK.md#2-prerequisites-on-the-pc).
- `uv`, Python 3.12, Node (for `node --check` of workflow scripts), Git.
- Claude Code (CLI or desktop) signed in with the MAX plan.

**Claude Code configuration for the build sessions**

| What | How |
|---|---|
| Main model | Opus 5.5 (`/model opus`), effort **max** (`/effort max`) for M0, M3, M4, M6; `xhigh` is enough for the rest |
| Ultracode | `"ultracode": true` in user settings, `/effort ultracode` for one session, or the word **ultracode** in the prompt; `/config` → Dynamic workflow size = **large** |
| Subagents | the eight definitions in `.claude/agents/` (Opus: architect, reviewer, methodologist, security auditor; Sonnet: implementer, test engineer, UI builder, docs keeper) load automatically |
| Saved workflows | `.claude/workflows/build-milestone.js`, `review-milestone.js`, `cookbook-factory.js`, `adr-panel.js` — run by name |
| Permissions | **auto** mode in `%USERPROFILE%\.claude\settings.json` (it is ignored in project files) plus an allow rule for `Workflow`; copy `docs/blueprints/claude-settings.recommended.json` to `.claude/settings.json` (tests, lint, git, compose without prompts; `.env` unreadable). Full steps: [`PC_KICKOFF.md`](PC_KICKOFF.md) |
| Noetrix MCP (optional, M5+) | `claude mcp add --transport http noetrix http://127.0.0.1:8053/mcp` — lets sessions ground cookbooks in your course material |
| Token budget | add a budget to heavy prompts, e.g. "+2M" — workflows read it as a hard ceiling (`budget.total`) |

## 2. The session loop (every milestone)

```mermaid
flowchart LR
  A[fresh session on the PC<br/>Opus 5.5, max effort, ultracode] --> B[paste the milestone kickoff]
  B --> C[workflow build-milestone]
  C --> D[workflow review-milestone]
  D -->|fix verdict| C
  D -->|ship| E[owner runs the live acceptance table]
  E --> F[commit · push · PR]
  F --> G[docs/notes/M&lt;n&gt;.md + ADRs]
```

Rules that keep sessions clean:
1. **One milestone per fresh session** (M9 waves may take several). Start from a green `main` (or the previous
   milestone's branch) and create `milestone/M<n>`.
2. The session reads `CLAUDE.md`, `CONSENSUS.md`, the milestone section of `IMPLEMENTATION_PLAN.md` and the
   previous `docs/notes/` before planning — the kickoff prompts say so.
3. **Contracts are frozen before code** (`docs/contracts/M<n>.md`, written by `build-milestone`'s Scope phase).
4. A workflow interrupted mid-way is resumed, not restarted: `Workflow({scriptPath, resumeFromRunId})` — the
   unchanged prefix returns cached results.
5. A session never pushes or merges on its own: it commits locally; you push/PR (or tell it to).
6. Anything that changes a CONSENSUS decision → `adr-panel` → ADR → only then code.

## 3. Kickoff prompts (paste one per session)

Each prompt is complete; change only the bracketed parts.

### M0 — Foundations, spikes and the D1 bake-off  *(on the PC; Opus, max)*

```text
ultracode. You are building DS Agents. Read CLAUDE.md, docs/debate/CONSENSUS.md (esp. D1 and §6),
docs/IMPLEMENTATION_PLAN.md §M0 and docs/TELEGRAM_PC_LINK.md. Create branch milestone/M0.
Run the build-milestone workflow with {milestone: "M0"}. M0 is measurement, not features:
the repo skeleton + compose with Postgres, then the spikes as scripted, repeatable experiments with
recorded results: (1) the D1 bake-off — the same 7-step plan on a DBOS Transact prototype and a LangGraph
kernel prototype, against the six scripted tests plus the five DBOS criteria in CONSENSUS §2; (2) Docker
Desktop disk image under A:\DS_Agents\runtime vs Docker Engine in a WSL2 distro, unattended reboot;
(3) artifact commit throughput ext4 CAS vs NTFS; (4) reaching Noetrix/ARGUS/FreeLLMAPI from containers;
(5) SSE through a named Cloudflare tunnel in iOS/Android/Desktop WebViews (I will test the phones when you
ask); (6) WSL2 memory with Noetrix running. Write each result as ADR-0001..0006 using adr-panel where the
answer is not clear-cut. Then run review-milestone {milestone: "M0"}. Ask me before any step that needs my
hands (phone tests, reboot, Docker settings).
```

### M1 — Roles, schema and contracts  *(Opus, xhigh)*

```text
ultracode. Read CLAUDE.md, CONSENSUS.md, IMPLEMENTATION_PLAN.md §M1, the ADRs from M0 and docs/notes/M0.md.
Branch milestone/M1. The engines layer (src/ds_agents) already exists with the final role catalogue — keep
its 65 tests green. Run build-milestone {milestone: "M1"}: Postgres schema + migrations for the core tables
in TRD, the Plan IR pydantic models and canonical digests, artifact registry + ArtifactStore (LocalStore),
the RunSubstrate interface chosen by ADR-0001, and docs/contracts/M1.md. Then review-milestone {milestone: "M1"}.
```

### M2 — Run lifecycle core  *(Opus, xhigh)*

```text
ultracode. Read CLAUDE.md, CONSENSUS.md, IMPLEMENTATION_PLAN.md §M2, docs/contracts/M1.md, docs/notes/M1.md.
Branch milestone/M2. Run build-milestone {milestone: "M2"}: the gateway (python-telegram-bot 22.x, long polling,
allow-list, progress card, /status, /whoami; port ARGUS bot/common.py and bot/progress.py patterns), the event
log with NOTIFY, commands/outbox tables, the run queue on the chosen substrate, the T0 path end to end
(intake.classify → chat.answer, grounded when Noetrix is up). Include kill -9 and sleep tests.
Then review-milestone {milestone: "M2"}, and give me the live acceptance table to run in Telegram.
```

### M3 — Plan IR, compiler, scheduler, step runtime, gates  *(Opus, max)*

```text
ultracode. Read CLAUDE.md, CONSENSUS.md (D1, D7), IMPLEMENTATION_PLAN.md §M3, contracts M1–M2, notes M2.
Branch milestone/M3. Run build-milestone {milestone: "M3"}: cookbook loader + restricted condition grammar,
deterministic compiler and validator, pure schedule(), step runtime (tool loop over ds_agents.llm, append-only
history with util.digest_output, budgets reserved per call), journal, replay --audit, fork, plan gate and question
cards in Telegram. Property tests over random completion orders; gates must block only their branch.
Then review-milestone {milestone: "M3"}.
```

### M4 — Sandbox and T1  *(Opus, max; security-heavy)*

```text
ultracode. Read CLAUDE.md, CONSENSUS.md (D5, D17), IMPLEMENTATION_PLAN.md §M4, notes M3.
Branch milestone/M4. Run build-milestone {milestone: "M4"}: sandboxd (sole Docker client), the kernel agent,
digest-pinned ds-py image, per-project internal networks, hardening, admission control and reaper, notebook
journaling, T1 single-step cookbooks. The security auditor reviews every WP of kind infra.
Then review-milestone {milestone: "M4"} and give me the escape/egress red-team checklist to run on the PC.
```

### M5 — Agents, checks, critic, decision tables, first 8 cookbooks (T2)  *(Opus lead, Sonnet content)*

```text
ultracode. Read CLAUDE.md, CONSENSUS.md (D6, D7, D10), docs/COOKBOOKS.md, docs/EVALUATION.md,
IMPLEMENTATION_PLAN.md §M5, notes M4. Branch milestone/M5. Run build-milestone {milestone: "M5"} for the agent
charters, the checks library, the three-pass critic, the decision-table engine and MethodChoice, then
cookbook-factory {ids: ["eda.profile","stats.ab_test","ml.tabular_classification","ts.forecast_univariate",
"db.erd_normalized","data.ingest_files","report.analysis_or_slides","knowledge.vault_answer"]}.
Then review-milestone {milestone: "M5"}. Exit criterion: T2 benchmark tasks pass within budget.
```

### M6 — Knowledge routing (Noetrix, ARGUS, light web)  *(Opus, max)*

```text
ultracode. Read CLAUDE.md, CONSENSUS.md (D9, D15, D16), docs/NOETRIX_INTEGRATION.md, docs/ARGUS_INTEGRATION.md,
IMPLEMENTATION_PLAN.md §M6, notes M5. Branch milestone/M6. Run build-milestone {milestone: "M6"}: the researcher,
route table, evidence bundles and conflicts, the ported ARGUS fetchers for light web, the ARGUS client, and —
in the ARGUS repo, as a separate PR — the three ARGUS work packages (service token, origin/notify flags,
auto-approve flags). Then review-milestone {milestone: "M6"}.
```

### M7 — Mini App v1  *(Sonnet UI, Opus security review)*

```text
ultracode. Read CLAUDE.md, docs/CONSOLE_UX_BRIEF.md, docs/MINIAPP_APP_FLOW.md, docs/AGENT_STUDIO.md,
CONSENSUS.md (D13, D14, D21), IMPLEMENTATION_PLAN.md §M7, notes M6. Branch milestone/M7. Port the ARGUS console
(static/, server.py, auth.py, api.js, router, arsenal kit, Noetrix themes) and run build-milestone {milestone: "M7"}:
session tokens, the fetch-based SSE stream with polling fallback, every screen in the app flow, the named tunnel, and
the Agent Studio (M7-8 projector first: it is pure and needs no UI; then the studio API, scene and views; open
docs/mockups/agent-studio.html for the intended look, but build to AGENT_STUDIO.md, not to the prototype's code).
UI builders must screenshot 360 px and 1280 px in light, dark and one Noetrix theme. Then review-milestone
{milestone: "M7"}, and run the AGENT_STUDIO §12 live table with the owner during a real T2 run.
```

### M8 — ETA, observability, evaluation  *(Opus design, Sonnet harness)*

```text
ultracode. Read CLAUDE.md, CONSENSUS.md (D12, D18), docs/EVALUATION.md, IMPLEMENTATION_PLAN.md §M8, notes M7.
Branch milestone/M8. Run build-milestone {milestone: "M8"}: step_stats + NIG lognormal ETA + DAG Monte Carlo,
calibration report, OTel → Phoenix, MLflow mirror, the bench (suites, traps, synthetic truth, coursework goldens
via Noetrix), regression gates in CI. Then review-milestone {milestone: "M8"}. Exit: a deliberately bad change is blocked.
```

### M9 — Breadth (waves)  *(parallel Sonnet per domain, Opus methodologist)*

```text
ultracode. Read CLAUDE.md, docs/COOKBOOKS.md (catalogue and waves), IMPLEMENTATION_PLAN.md §M9, notes M8.
Branch milestone/M9-<wave> (waves M9a, M9b, M9c = COOKBOOKS.md Waves 2–4). Run cookbook-factory {ids: [...]} with
exactly the ids that wave lists (or {area: "<prefix>"} for one catalogue area: stats, ml, dl, ts, causal, eda, prep,
fe, data, de, db, dwh, bi, mkt, nlp, genai, rl, viz, report, research, knowledge, math, prob, mlops), then
build-milestone {milestone: "M9"} for the platform items of this wave (ds-r image, GPU profile, T3 phases, local
Bot API option, Agent SDK executor behind a flag). Then review-milestone {milestone: "M9"}.
```

### M10 — Hardening  *(Opus, max)*

```text
ultracode. Read CLAUDE.md, CONSENSUS.md, IMPLEMENTATION_PLAN.md §M10, all notes. Branch milestone/M10.
Run build-milestone {milestone: "M10"}: restore drill (< 30 min), sandbox-escape and prompt-injection red-team
suites, runbooks, Stage-2 rehearsal (VPS control plane + PC workers over Tailscale). Then review-milestone
{milestone: "M10"} with max_rounds 6.
```

## 4. Definition of done (per milestone)

- [ ] `docs/contracts/M<n>.md` written before code; no contract drift (review dimension `contracts` clean).
- [ ] `uv run pytest -q` and `uv run ruff check` green; new behaviour has failure-case tests.
- [ ] `review-milestone` verdict **ship** (no open critical/major findings).
- [ ] Live acceptance table run on the PC (and in Telegram where relevant), results in `docs/notes/M<n>.md`.
- [ ] Deviations from CONSENSUS recorded as ADRs; TRD synced (`dsa-docs-keeper`).
- [ ] One local commit per milestone (or per WP), pushed by the owner; PR opened from `milestone/M<n>`.

## 5. When things go wrong

| Symptom | Do |
|---|---|
| `build-milestone` scope returns overlapping file ownership twice | it stops by design; ask the architect to merge the overlapping WPs, re-run |
| a WP keeps failing review after 2 fix rounds | the workflow logs it as unresolved; open a focused session on that WP with `dsa-reviewer` findings |
| full-suite failures after waves | the Verify phase routes failures to owners; if "unowned", fix in the main session, then re-run `review-milestone` |
| workflow killed / session ended | relaunch with `resumeFromRunId` — completed agent calls are cached |
| token budget pressure | add "+NNNk" to the prompt; workflows read `budget.total`; split M9 into more waves |
| a spike result contradicts CONSENSUS | `adr-panel {question, evidence: ["docs/notes/M0.md"], number}` → ADR → update TRD |
| live check fails but tests pass | trust the live check: add the missing test first, then fix |

## 6. Deploying a build to the stack (the lead's runsheet)

A deploy builds the images from a **clean tree** and starts the stack from them. Three variables belong to the deploy step:

| Variable | Rule |
|---|---|
| `DSA_VERSION` | the image tag (`dsa/core:${DSA_VERSION}`); a session's own checks use a throwaway tag so the owner's tag is never overwritten |
| `DSA_GIT_SHA` | the **full 40-character sha of the clean tree the images are built from**, set beside `DSA_VERSION`. The orchestrator forwards it to the bench, and a test-split bench run is refused unless its ledger opening's `git_sha` equals it (an empty value refuses every such run). Never a short sha, a branch name or the sha of a dirty tree |
| `DSA_OTEL_TRACES_URL`, `DSA_MLFLOW_URL` | **both stay empty on the stack until a build that has both real bodies (the exporter and the MLflow mirror) and W0m-b's wiring in `serve` (`obs.tasks.m8_tasks`, `m8_probes`, `m8_counters` in `engine/orchestrator.py`) is deployed.** With a stub in the image and one of these set, the task would wait for ever and send nothing: a silent degradation. Empty means the feature is off and nothing is queued |

**The check, before each deploy until both real bodies and W0m-b's wiring are live.** This tree's `serve` does not yet start any M8 task, so setting either URL today shows nothing. The orchestrator reads `.env.orchestrator`, so the compose
file alone cannot guarantee the rule; assert it in the running container and print no value:

```bash
docker compose exec orchestrator sh -c 'test -z "${DSA_OTEL_TRACES_URL}" && test -z "${DSA_MLFLOW_URL}"'
```

Exit status 0 means both are empty; any other status stops the deploy. After the build that carries both real bodies and W0m-b's wiring is
deployed, the rule is retired by setting the variables deliberately (once A7's start check lands, M8 Revision 9 item 22.1, a bad
`DSA_MLFLOW_URL` stops `serve` with exit code 2; until then the mirror logs `mlflow_url_invalid` and stays off), not by editing the check away. With both blank, `serve` is meant to start exactly one M8 task (the ETA service); the contract (M8 21.1 item 3) requires a
test for it (`tests/engine/test_orchestrator_m8.py`, work package A12, not yet in the tree).
