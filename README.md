<h1 align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/brand/intellix-logo-dark.svg">
    <img src="docs/assets/brand/intellix-logo.svg" width="560" alt="Intellix">
  </picture>
</h1>

<p align="center"><em>Released under the Novus Opus brand.</em></p>

**A personal data-science team of role-based agents that compiles each request into a checked plan, runs the code in a
sandbox, and traces every number it reports.**

You send a task from Telegram or a web console: "did variant B lift conversion?", "predict churn and evaluate it on
held-out data", "which test fits here, according to my course notes?". Intellix turns it into a typed plan compiled from
vetted data-science cookbooks, asks you to approve the plan when it matters, runs the analysis in network-less Jupyter
kernels on your own machine, grounds method choices in your notes and in judged web research, and has an independent
critic cut any number or claim it cannot trace before you see the report. Every run can be replayed offline and
compared byte for byte.

The Python package is `ds_agents`; the CLI is `dsa`.

<p align="center">
  <a href="https://github.com/AlbertHakobyan070/intellix/releases/download/v0.1.4/intellix-ad.mp4"><img
     src="docs/assets/video/intellix-ad-preview.webp" width="760"
     alt="The ad: a churn table profiled and a test set sealed, the decision table choosing quasi-Poisson for counts, an A/B answer with its interval, the Intellix logo"></a>
  <br><sub>Animated preview. <a href="https://github.com/AlbertHakobyan070/intellix/releases/download/v0.1.4/intellix-ad.mp4">Watch
  the short ad (MP4, with sound)</a> or <a href="docs/assets/video/intellix-explainer.mp4">the 90-second explainer (MP4)</a>.
  Real runs on synthetic data; the charts marked illustrative are drawn for the ad.</sub>
</p>

## What makes it different

- **Plans are data, compiled deterministically.** A request becomes a typed plan built from versioned cookbooks and CSV
  decision tables. Models fill only declared choice points, and every choice is recorded. The same inputs give the same
  plan digest. [Read more](docs/concepts/plans.md)
- **Pre-registration is locked at the plan gate.** Primary metric, α, multiplicity correction, CV scheme, baselines and
  the holdout fingerprint are part of the plan digest; a later change is an event you must acknowledge.
  [Read more](docs/concepts/gates.md)
- **Code runs in a sandbox.** Per-project kernels sit on an internal network with no egress, a read-only root, every
  capability dropped and a pinned seccomp profile. One service, `sandboxd`, is the only Docker client.
  [Read more](docs/concepts/sandbox.md)
- **Method choices are grounded.** Your own course vault first (Noetrix), judged web research (ARGUS) for what the
  vault does not cover. Quotes are verified before they are citable; generated text is never evidence.
  [Read more](docs/concepts/knowledge.md)
- **Every number is traced.** A critic checks each claim and number in a deliverable against the artifact cells and
  citations, and the report gate shows how many numbers were cut and claims left unsupported.
  [Read more](docs/concepts/critic.md)
- **Every run replays.** Model calls are journaled; `dsa replay <run> --audit` re-executes the run with no provider
  calls and compares every request and artifact hash. [Read more](docs/concepts/replay.md)
- **Data policy is enforced in code.** `cloud_ok`, `redacted` or `local_only` per project, checked before any prompt
  leaves the machine. [Read more](docs/concepts/data-policy.md)

## Architecture

```mermaid
flowchart LR
  you((You)) --> tg[Telegram chat<br/>and Mini App]
  you -. local browser .-> api
  tg --> gw[gateway]
  tg --> cf[cloudflared<br/>optional] --> api[api<br/>console, SSE]
  gw <--> pg[(Postgres 17<br/>plans, events, journal,<br/>ledger, gates, outbox)]
  api <--> pg
  pg <--> orch[orchestrator<br/>compiler, scheduler,<br/>agents, critic]
  orch --> sbx[sandboxd] --> k[kernels<br/>no egress]
  orch <--> cas[(artifacts<br/>sha256)]
  k --> cas
  orch --> nx[Noetrix<br/>your vault, optional]
  orch --> ar[ARGUS<br/>web research, optional]
  orch --> llm[model providers]
```

The gateway and the console never call the orchestrator directly: they write commands to Postgres, so any service can
restart without losing a request. Details: [docs/architecture.md](docs/architecture.md).

## Proven on five live chains

Checkpoint C1 ([ADR-0019](docs/adr/0019-checkpoint-c1-portfolio-pause.md)) required five end-to-end jobs to run live
on data with a known answer, produce a deliverable in which every number traces to a cell or a citation, and replay
exactly. They are now re-runnable from the repository with [`scripts/demo_chains.py`](scripts/demo_chains.py).

| Chain | What it proves | Checked by | Recorded C1 run |
|---|---|---|---|
| (a) T1 profile, chart, test | the single-step path, no planner model | the result against a truths file | passed after every deploy |
| (b) A/B readout | a pre-registered analysis locked at the plan gate | `two_proportion_z`; estimate equals the generator's oracle | estimate 0.02175 = truth; replay 31/31 requests, 12/12 artifacts |
| (c) churn classifier | a holdout scored exactly once against its pre-registered fingerprint | one scoring; ROC AUC above chance, not above the oracle | ROC AUC 0.762 vs oracle 0.8047; replay 106/106, 42/42 |
| (d) vault-grounded test | a method choice grounded in your vault, then run in a kernel | Welch's t, never Student's; known mean difference; a claim cites a vault item | 11/11 claims supported; replay 94/94, 15/15 |
| (e) vault + ARGUS literature | a vault gap topped up by ARGUS, imported as evidence and cited | a supported claim cites an ARGUS finding | 4/4 claims supported; replay 30/30, 10/10 |

Run ids, dates and the failed runs that came before are in [`docs/notes/DECISIONS.md`](docs/notes/DECISIONS.md)
(L-167 to L-169). How to run the chains and read their summary:
[docs/guides/demo-chains.md](docs/guides/demo-chains.md).

## Quick start

**Hermetic** (any OS with Python 3.12 and [uv](https://docs.astral.sh/uv/); fakes only, no network, no model calls):

```bash
uv venv --python 3.12 .venv
VIRTUAL_ENV=.venv uv pip install -e ".[dev,checks]"
uv run pytest -q                          # the hermetic suite
uv run pytest -q skills                   # decision-table goldens and pack checks
uv run dsa bench hermetic --without-pg    # the regression gate CI runs on every push
```

**Full stack.** Intellix runs today on one Windows 11 PC. You need:

- **Windows 11 with Docker Desktop on WSL2.** Every service is a Linux container; `sandboxd` refuses to start below the
  Docker Desktop and WSL versions set in `compose.yaml`.
- **Postgres** comes with Compose (pgvector pg17, pinned by digest).
- **A Telegram bot token and your Telegram user id.** Required even if you only use the local console: the console's
  sign-in key is derived from the token.
- **At least one model provider** (profiles in `ds_agents_engines.json`, including a local Ollama profile).
- **Noetrix and ARGUS are optional.** Without Noetrix, vault routes are skipped with a named banner and fall back to
  labeled model knowledge. Without ARGUS, research falls back to light web search, the vault and labeled model
  knowledge. `dsa doctor` reports both as warnings.
- **A Cloudflare tunnel is optional**, needed only to open the console inside Telegram on a phone.

The setup sequence (env file, keys, migrations, service logins, the kernel image, the host task) is in
[docs/getting-started.md](docs/getting-started.md).

## Repository tour

| Path | What |
|---|---|
| `src/ds_agents/` | the platform: `plan/` (IR, compiler, decision tables), `engine/` (scheduler, run substrate, journal, gates, replay), `agents/`, `checks/`, `knowledge/`, `sandboxd/`, `kernel_agent/`, `api/`, `gateway/`, `engines/` |
| `cookbooks/` | the vetted workflows, one Markdown file each, with their goldens |
| `skills/` | skill packs: decision tables (CSV), deterministic checks, templates, critic rubrics |
| `contracts/` | JSON Schemas and golden fixtures for every cross-process payload |
| `recipes/` | how to ask for a cookbook: prompt templates with typed slots |
| `bench/` | evaluation suites, synthetic-truth generators, gates |
| `images/` | the core service image, the `ds-py` kernel image, the egress proxy |
| `studio-engine/` | the console's 3D studio engine, a dependency-free Rust crate compiled to WebAssembly |
| `prototypes/bakeoff/` | the run-substrate bake-off (DBOS vs LangGraph vs the in-house reconciler) and its results |
| `scripts/demo_chains.py`, `tests/live/` | the live demo chains |
| `docs/` | design, contracts, ADRs, runbooks; the site's home is [docs/index.md](docs/index.md) |

## Status and known limits

Version 0.1.0 is the scope of checkpoint C1 ([ADR-0019](docs/adr/0019-checkpoint-c1-portfolio-pause.md)): the
platform, the knowledge loops and a small set of stable cookbooks, built and run live. Catalog breadth, the ML, R and
GPU kernel images, multi-phase projects and multi-host deployment are deferred, each with the condition that reopens
it. Named gaps (`docs/notes/DECISIONS.md`, L-168 and L-169):

- **Single-PC deployment.** The VPS and cloud stages are designed ([TRD § Deployment](docs/TRD.md#deployment)), not
  built.
- **The critic gap.** The results critic can end `not_reviewed` and the grounding judge can leave claims unjudged
  without the report gate naming it as a degradation. The demo harness refuses any `unjudged` claim, so the chains
  cannot pass on it.
- **C1-G3.** Under the `redacted` policy the modeling steps after the train/holdout split see no aggregates, so the
  model card reports no number. The fix changes what reaches a cloud model and waits for a security review.
- **No kernel egress.** The allow-listed egress proxy is designed but not enabled, so kernels cannot reach the network
  at all.
- **Reference-machine paths.** Compose defaults point at the reference PC's folders (`DS_AGENTS_HOME`); set your own.

## How it was built

Intellix was built by one person directing Claude Code agents through an explicit engineering process. Two models first
argued the design from opposite lenses (platform reliability and data-science methodology); the result is
[a consensus of numbered decisions](docs/debate/CONSENSUS.md). Questions argument could not settle went to spikes and a
bake-off, recorded as [ADRs](docs/adr/). Each milestone froze its contract (models, SQL, routes, events) in
`docs/contracts/` before any code; work packages had disjoint file ownership, a builder and a reviewer of a different
role (security auditor for infrastructure, a data-science methodologist for cookbooks). Tests came first and were
hermetic; every milestone closed with a live acceptance run, and a decision log records each deploy, failure and
delegated decision. More: [docs/how-it-was-built.md](docs/how-it-was-built.md).

## Documentation

The documentation site is at <https://alberthakobyan070.github.io/intellix/>; its source starts at
[docs/index.md](docs/index.md). To build the site locally:

```bash
uv pip install -e ".[docs]"
mkdocs serve
```

## License

[PolyForm Noncommercial 1.0.0](LICENSE): free to read, run, modify and share for personal, research, educational and
other noncommercial purposes. Any commercial use needs a separate license from the author; open an issue to ask.
Third-party code vendored in this repository keeps its own license. Intellix is released under the Novus Opus brand.
