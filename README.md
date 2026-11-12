# DS Agents

*Data Scientist Multi-Agent Telegram Bot that does what a team of Data Scientists actually do.*

**A personal Data-Science team in Telegram.** Send a task — "is this A/B result real?", "design a warehouse for
these sources", "forecast next quarter and explain it" — and a team of seven role-based agents turns it into an
explicit, typed plan built from vetted DS cookbooks, asks for approval when it matters, runs the analysis in
sandboxed Python/R notebooks on your PC, grounds method choices in your own course material (Noetrix) and in
judged web research (ARGUS), has an independent critic check the methodology and every number, and delivers a
cited report, notebook, charts and data — with an ETA, a live event log and a cost ledger.

```
Telegram chat + Mini App ─► gateway / api ─► orchestrator (plan compiler · durable executor · critic)
                                             ├─► sandboxd ─► per-project Jupyter kernels (no egress)
                                             ├─► engines: Claude · OpenAI-compatible · local · Noetrix
                                             ├─► Noetrix (your DS vault) · ARGUS (judged web research)
                                             └─► Postgres 17 · DuckDB/Parquet · artifacts (sha256)
```

## Status

| Part | State |
|---|---|
| Design (debate → consensus) | done — [`docs/debate/CONSENSUS.md`](docs/debate/CONSENSUS.md) |
| PRD, SPEC, TRD, app flow, UX brief, implementation plan | done — [`docs/`](docs/README.md) |
| Engines layer (ported from ARGUS + native Claude + Noetrix grounding + data policy) | **implemented** — `src/ds_agents/`, tests green |
| Cookbook format, exemplar cookbooks and skill packs | done — `docs/COOKBOOKS.md`, `cookbooks/`, `skills/` |
| Claude Code build blueprints | done — `CLAUDE.md`, `.claude/agents/`, `.claude/workflows/`, `docs/blueprints/` |
| Agent Studio (the team live in 3D in the Mini App) | designed and prototyped — [`docs/AGENT_STUDIO.md`](docs/AGENT_STUDIO.md), [`docs/mockups/agent-studio.html`](docs/mockups/agent-studio.html); built in M7 |
| M0: platform spikes and the run-substrate bake-off | built and measured as far as the PC allows without the owner — [`docs/notes/M0.md`](docs/notes/M0.md) (ADR status, open owner steps) |
| Run engine, sandbox, gateway, Mini App, knowledge routing | to build: milestones M1–M10 ([`docs/IMPLEMENTATION_PLAN.md`](docs/IMPLEMENTATION_PLAN.md)) |

## Quick start (engines layer)

```bash
uv venv --python 3.12 .venv && VIRTUAL_ENV=.venv uv pip install -e ".[dev]"
cp .env.example .env            # fill the keys of the profile you use
uv run pytest -q
```

```python
import asyncio
from ds_agents import llm
from ds_agents.engines import registry

registry.load_config_sync()                                  # ds_agents_engines.json (+ .local.json)
snapshot = asyncio.run(registry.active_snapshot())           # resolves the active profile
res = llm.complete("chat.answer",
                   [{"role": "system", "content": "You are a careful statistician."},
                    {"role": "user", "content": "When is Welch's t-test preferable to Student's?"}],
                   engines=snapshot, data_policy="cloud_ok")
print(res.text, res.record.served_model, res.record.usd)
```

Profiles: `free-proxy` (default, FreeLLMAPI), `claude-max` (Haiku 5.5 / Sonnet 5.5 / Opus 5.5), `claude-fable`
(Fable 5.1 for frontier planning), `hybrid` (free cheap tier + Claude + a Gemini judge), `hybrid+noetrix`
(grounding in your vault), `local-ollama`.

## Building the rest

Open a Claude Code session on the PC (Opus 5.5, max effort, **ultracode**) and follow
[`docs/blueprints/SESSION_RUNBOOK.md`](docs/blueprints/SESSION_RUNBOOK.md): one milestone per session, each driven
by the saved `build-milestone` and `review-milestone` workflows.

## License

MIT — see [`LICENSE`](LICENSE).
