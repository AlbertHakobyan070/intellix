# Architecture

Intellix is a set of Linux containers defined in `compose.yaml`, plus two optional knowledge services that run on the
host. Postgres is the system of record; every other service is either stateless or a cache.

## Components

```mermaid
flowchart TB
  you((You))
  subgraph tg [Telegram]
    chat[Chat]
    mini[Mini App]
  end
  subgraph stack [Compose stack]
    cf[cloudflared<br/>optional tunnel]
    gw[gateway<br/>bot long polling]
    api[api<br/>console, REST, SSE]
    pg[(Postgres 17<br/>runs, plans, events,<br/>journal, ledger, gates, outbox)]
    orch[orchestrator<br/>scheduler, step runtime,<br/>agents, critic, engines]
    sbx[sandboxd<br/>only Docker client]
    cas[(artifact store<br/>sha256 addressed)]
    subgraph kernels [per-project internal networks, no egress]
      k1[kernel<br/>ds-py]
    end
  end
  subgraph host [host services, optional]
    nx[Noetrix<br/>your DS vault]
    ar[ARGUS<br/>judged web research]
  end
  llm[Model providers]

  you --> chat --> gw
  you --> mini --> cf --> api
  you -. local browser .-> api
  gw <--> pg
  api <--> pg
  pg <--> orch
  orch --> sbx --> k1
  orch <--> cas
  k1 --> cas
  orch --> nx
  orch --> ar
  orch --> llm
```

| Service | Role | Notes |
|---|---|---|
| `postgres` | system of record | `pgvector/pgvector` pg17 image pinned by digest; a named volume, never an NTFS bind mount |
| `migrate` | applies SQL migrations | run once per deploy: `docker compose run --rm migrate` |
| `gateway` | Telegram I/O: commands, files, cards, buttons | the single poller of the bot token; holds no provider keys |
| `api` | the console server: sign-in, REST, live updates over SSE, uploads, the studio projection | published on the host loopback only; never receives the bot token |
| `orchestrator` | intake, planning, execution, review, delivery | provider keys reach only this service (`dsa secrets split`); no published port |
| `sandboxd` | creates, runs, limits and reaps kernels | the only service with the Docker socket |
| kernels | run notebook cells for one project | created by `sandboxd` on an internal network |
| `cloudflared` | the public HTTPS entry for the Mini App | Compose profile `tunnel`; routes only the console paths |
| `egress` | allow-listed proxy for approved kernel egress | Compose profile `egress`; not enabled in this release |
| `backup-*`, `drill-*`, `restore-*` | backup, restore drill, real restore | Compose profiles; see [the runbook](runbooks/restore.md) |

Every service has a memory limit. The application services (`migrate`, `gateway`, `api`, `orchestrator`, `sandboxd`)
also run with a read-only root filesystem, all capabilities dropped and `no-new-privileges`. Each receives only its own
secrets.

## Control and data flow

1. **A request arrives** as a chat message or a console action. The `gateway` or `api` writes a row to a Postgres
   `commands` table and sends a `NOTIFY`. Neither talks to the orchestrator directly, so either can restart without
   losing a request.
2. **The orchestrator** classifies the request, compiles a plan revision and opens the plan gate when policy requires it
   ([from request to plan](concepts/plans.md)).
3. **The scheduler** computes the next actions from the plan and the run's state, and the step runtime executes them:
   model calls through the engines registry, code through `sandboxd`, knowledge routes through the Noetrix and ARGUS
   clients. Every durable call is journaled before its result is used ([replay](concepts/replay.md)).
4. **Artifacts** leave the kernel into the content-addressed store; the next step binds them by hash.
5. **The critic** reviews results and grounding; the report gate shows the cut numbers and unsupported claims
   ([the critic](concepts/critic.md)).
6. **Events** are appended for every state change. The chat progress card, the console and the 3D studio view all read
   the same event log; the studio view is a pure projection of it (`src/ds_agents/studio/projector.py`).

## The package

`src/ds_agents/`, one Python package for every service, run by the `dsa` CLI (`dsa serve <service>`):

| Module | Holds |
|---|---|
| `plan/` | Plan IR (pydantic), cookbook loader, condition grammar, decision tables, compiler, validator, canonical JSON |
| `engine/` | scheduler, run substrate (the in-house reconciler), step runtime, journal, gates, questions, replay |
| `agents/` | intake, planner, researcher, reporter, critic, and the role charters in `agents/charters/` |
| `checks/` | the platform checks and their runner (schema, method, report, repro, claims) |
| `knowledge/` | routing, evidence bundles, credibility, the Noetrix wrapper, the ARGUS client, light web |
| `engines/`, `llm.py` | the model registry and the single entry point `llm.complete(role, ...)` |
| `sandboxd/`, `kernel_agent/` | the sandbox service and the agent inside every kernel |
| `policy/` | the data-policy egress filter |
| `api/`, `gateway/` | the console server and the Telegram gateway |
| `studio/` | the presence projection behind the studio view |
| `budget/`, `eta/`, `events/`, `obs/` | the cost ledger, ETA estimates, the event log, traces and the MLflow mirror |
| `ops/`, `bench/` | backup and restore, the benchmark and the regression gate |

Content sits beside the code and is mounted read-only into the services that load it: `cookbooks/`, `skills/`,
`contracts/` (JSON Schemas and golden fixtures for every cross-process payload) and `recipes/`. The studio's scene
engine is a dependency-free Rust crate compiled to WebAssembly (`studio-engine/`,
[ADR-0017](adr/0017-studio-first-console-and-rust-studio-engine.md)).

## Deployment

Today Intellix runs on one Windows 11 PC under Docker Desktop with WSL2. Postgres, the artifact store and the project lake
are named volumes inside Docker's disk image; published deliverables and backups go to a host folder
(`DS_AGENTS_HOME`). A hybrid stage (control plane on a VPS, kernels on the PC) and a cloud stage are designed in
[TRD § Deployment](TRD.md#deployment) and deferred by [ADR-0019](adr/0019-checkpoint-c1-portfolio-pause.md).
