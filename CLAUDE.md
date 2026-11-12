# DS Agents — rules for Claude Code sessions

A personal Data-Science multi-agent team driven from Telegram (chat + Mini App), running on the owner's
Windows PC under `A:/DS_Agents` (Linux containers), later a VPS/AWS. Built milestone by milestone by
Opus 5.5 / Sonnet 5.5 sessions.

## Sources of truth (in this order)

1. `docs/debate/CONSENSUS.md` — every architectural decision (D1–D22), the role catalogue, the M0 bake-off.
2. `docs/contracts/M<n>.md` — contracts frozen for the current milestone (names, fields, types, routes, events).
3. `docs/TRD.md` — technical design. `docs/SPEC.md` — behaviour and guarantees. `docs/PRD.md` — requirements.
4. `docs/IMPLEMENTATION_PLAN.md` — milestones, work packages, acceptance.
5. Topic docs: `docs/COOKBOOKS.md`, `docs/EVALUATION.md`, `docs/MINIAPP_APP_FLOW.md`, `docs/CONSOLE_UX_BRIEF.md`,
   `docs/TELEGRAM_PC_LINK.md`, `docs/ARGUS_INTEGRATION.md`, `docs/NOETRIX_INTEGRATION.md`, `docs/AGENT_STUDIO.md`,
   `docs/RECIPE_BOOK.md`.

A change to a CONSENSUS decision needs an ADR in `docs/adr/` (use the `adr-panel` workflow when it is not
clear-cut). Never silently deviate.

## Guarantees you must not weaken

- Plans are data; compilation is deterministic (same inputs → same digest); method choices come from decision
  tables; pre-registration is locked at the plan gate; deviations are owner-acknowledged events.
- Steps are scheduled as soon as their inputs exist; a gate blocks only its branch; completed calls are never
  re-issued or re-charged after a crash; external writes (L3+) go through the outbox, at most once; two workers
  never drive one run.
- Every number in a deliverable traces to an artifact (cell) or a citation; Noetrix `generated` text is never
  evidence; nothing degrades silently (named degradation + event + banner).
- Raw rows never enter prompts beyond the project's `data_policy`; `local_only` never reaches a cloud provider.
- Secrets live only in `.env` / container env; never in code, config files, logs, prompts or sandboxes.
- Only `sandboxd` talks to Docker; kernels have no egress unless a step's approved allow-list says so.
- LLM calls go only through `ds_agents.llm.complete(role, …)` (the engines registry); no other module imports a
  provider SDK. Claude history is append-only (digest tool output before it enters history).

## Working rules

- **One work package per subagent, disjoint file ownership.** Edit only the files your WP owns; report anything
  else as a blocker. Contracts for the milestone are frozen before implementation starts.
- **Test first, hermetic by default** (fake drivers, `httpx.MockTransport`, no network, no real LLM).
  **Green tests ≠ a working system**: every milestone ends with its live acceptance table.
- **Verify before you rely**: versions, signatures, platform limits — check current docs and say what you verified.
- **Never search from a filesystem or drive root** (`find /`, `grep -r /`, recursive listings of `C:\` or `G:\`): Git
  Bash mounts every drive, including the owner's 5 TB Google Drive. Four such `find`s exhausted the PC's memory on
  2026-11-03 (`docs/notes/DECISIONS.md` L-15). Locate a package with `uv pip show -f <pkg>` or under
  `.venv/Lib/site-packages`.
- **Reuse ARGUS** where the plan says so (`AlbertHakobyan070/argus-research-bot`): copy, then adapt, keeping the
  intent of its tests. The engines layer in `src/ds_agents/engines/` is already ported.
- Paths derive from `DS_AGENTS_HOME` (config: `ds_agents.config.paths()`); database rows store `art://` URIs, never
  absolute Windows paths. Timestamps from the database clock. Canonical JSON (RFC 8785) for digests.
- Errors are explicit: typed exceptions, a code + human message at the edges (API, Telegram).
- Languages (`docs/adr/0007-language-policy-rust.md`): agents' code and all DS content is Python/R/Rmd/Jupyter/SQL;
  the platform is Python for now. Keep cross-process contracts language-neutral (JSON Schema next to each pydantic
  contract, golden JSON fixtures) so a component can later move to Rust where that costs nothing.

## Commands

```bash
uv venv --python 3.12 .venv && VIRTUAL_ENV=.venv uv pip install -e ".[dev]"   # setup
uv run pytest -q                                                               # hermetic suite
VIRTUAL_ENV=.venv uv pip install -e ".[dev,checks]" && uv run pytest -q skills   # skill-pack checks (numpy, scipy, pandas)
uv run ruff check src tests                                                    # lint (line length 130)
docker compose up -d && docker compose ps                                      # the stack (from M2)
```

## Models and orchestration

- **Opus 5.5** (`dsa-architect`, `dsa-reviewer`, `dsa-ds-methodologist`, `dsa-security-auditor`): contracts,
  ADRs, run engine, sandbox, security, methodology, reviews.
- **Sonnet 5.5** (`dsa-implementer`, `dsa-test-engineer`, `dsa-ui-builder`, `dsa-docs-keeper`): implementation,
  tests, cookbooks content, UI, docs sync.
- Saved workflows in `.claude/workflows/`: `build-milestone` (`{milestone: "M3"}`), `review-milestone`,
  `cookbook-factory` (`{ids: [...]}` or `{area: "stats"}`), `adr-panel` (`{question, evidence, number}`).
  The session runbook is `docs/blueprints/SESSION_RUNBOOK.md`.

## Python conventions

Python 3.12, pydantic v2, `httpx`, asyncio; ruff (`E F W I B UP`, line 130); type hints on public functions;
module docstrings that state the contract (ARGUS style); no `print` in services (structured logging, secrets
redacted); dataclasses/pydantic for every cross-module payload.
