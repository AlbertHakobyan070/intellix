# Getting started

There are two ways in. The **hermetic** path needs only Python and runs the compiler, the checks, the cookbook goldens
and the regression gate on your machine, with fake model drivers and no network. The **full stack** runs the real
system and is built around one Windows 11 PC; expect an afternoon of setup.

## Hermetic: the code and its guarantees

Requirements: Python 3.12 and [uv](https://docs.astral.sh/uv/).

```bash
git clone <this repository> intellix && cd intellix
uv venv --python 3.12 .venv
VIRTUAL_ENV=.venv uv pip install -e ".[dev,checks]"

uv run pytest -q                         # the hermetic suite: fakes, no network, no real model
uv run pytest -q skills                  # decision-table goldens and the skill packs' checks
uv run ruff check src tests              # lint
uv run dsa cookbook test stats.ab_test   # one cookbook's goldens and traps
uv run dsa bench hermetic --without-pg   # the regression gate CI runs on every push
```

`pytest` deselects tests marked `live`, `kernel`, `posix`, `ui` and `e2e` by default (`pyproject.toml`); those need
Docker, Postgres, a real kernel or a browser. Tests marked `pg` use a throwaway Postgres (`DSA_TEST_PG_URL`).

The regression gate compiles every golden of every `stable` cookbook, checks that each compiles to one digest under
several hash seeds, runs the trap goldens, and fails on any golden that drifts. It is what keeps a change to one
cookbook from silently breaking another ([add a cookbook](guides/add-a-cookbook.md)).

## Full stack

!!! warning "Built for one machine"
    Intellix runs today on a single Windows 11 PC. The sequence below is assembled from the frozen contracts and
    runbooks cited beside each step; it has not been rehearsed on a clean machine. Host paths default to the reference
    layout (`DS_AGENTS_HOME_HOST` in `compose.yaml`); set them to your own folders.

### What you need

| Requirement | Why | Without it |
|---|---|---|
| Windows 11 with Docker Desktop on WSL2 | every service is a Linux container | nothing runs. `sandboxd` also refuses to start below the Docker Desktop and WSL versions set in `compose.yaml` ([the sandbox](concepts/sandbox.md#the-host-gate)) |
| Python 3.12 and uv on the host | the `dsa` CLI (secrets, migrations, images, doctor, console sign-in) | — |
| A Telegram bot token and your Telegram user id | the `gateway` polls with the token; the console's sign-in key is derived from it, and the `api` refuses to start without the allowed user id | not optional today, even if you only use the local console |
| At least one model provider | the agents' model calls (profiles in `ds_agents_engines.json`, including a local Ollama profile) | model steps fail; roles with a named degradation fall back (intake, for example, to rule-based classification) |
| Postgres | the system of record | provided by Compose (`pgvector/pgvector` pg17, pinned by digest); nothing to install |
| **Noetrix** (optional) | your DS vault as the first knowledge route, on `http://127.0.0.1:8051` | vault routes are skipped with the banner `noetrix_unavailable`; method and definition questions fall back to labeled model knowledge; `dsa doctor` warns |
| **ARGUS** (optional) | judged web research for literature and decision-critical facts | the ARGUS route is skipped with a named banner (`argus_off` when unconfigured) and falls back to light web, the vault and labeled model knowledge; `dsa doctor` warns |
| A Cloudflare named tunnel (optional) | opens the Mini App inside Telegram on your phone | use the console in a browser on the PC |

### Steps

1. **Configure.** Copy `.env.example` to `.env` and fill it: database passwords, the bot token, your Telegram user id,
   provider keys, `DSA_STACK=dsagents`, a `DSA_SANDBOXD_TOKEN`, the sandbox memory budget and your acknowledged WSL
   version. `.env` is gitignored; secrets never go anywhere else.
2. **Derive keys.** `dsa secrets tag-key` and `dsa secrets initdata-key` write the console's signing keys into `.env`
   and print only their names ([M7 contracts §8.4](contracts/M7.md)).
3. **Database.** Build the core image and migrate:
   ```bash
   docker compose -p dsagents build
   docker compose -p dsagents up -d --wait postgres
   docker compose -p dsagents run --rm migrate
   ```
4. **Service logins and per-service env.** `dsa secrets logins` sets each service role's password from a client-side
   SCRAM verifier; `dsa secrets split` writes `.env.orchestrator`, so provider keys reach the orchestrator only
   ([M2b contracts §10](contracts/M2b.md)).
5. **Sandbox.** `dsa images build ds-py` builds and pins the kernel image. `dsa host snapshot --install` installs the
   host task that reports WSL and kernel versions to `sandboxd`; run the `schtasks` line it prints
   ([M4a contracts §8](contracts/M4a.md)).
6. **Start everything.**
   ```bash
   docker compose -p dsagents up -d
   docker compose -p dsagents ps          # every service healthy
   dsa doctor                             # stack, database, WSL, Noetrix, ARGUS, providers, clock
   ```
7. **Open the console.** `dsa console open` signs a short-lived local login and opens the console on the PC's loopback.
   Or message the bot in Telegram.

Then run the [demo chains](guides/demo-chains.md) to see the whole loop on known data.

### Backups

Postgres and the artifact store are backed up by Compose jobs, and a restore drill proves the backup can be restored.
See the [backup and restore runbook](runbooks/restore.md). The drill passed on the reference PC on 2026-11-30
(`docs/notes/DECISIONS.md`, L-167).
