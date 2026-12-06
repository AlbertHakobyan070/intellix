<h1 align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/brand/intellix-logo-dark.svg">
    <img src="assets/brand/intellix-logo.svg" width="560" alt="Intellix">
  </picture>
</h1>

<p align="center"><em>Released under the Novus Opus brand.</em></p>

**A personal data-science team of role-based agents that compiles each request into a checked plan, runs the code
in a sandbox, and traces every number it reports.**

You send a task from Telegram or a web console ("did variant B lift conversion?", "predict churn and evaluate it on
held-out data", "which test should I use here, according to my course notes?"). Intellix classifies it, compiles a typed
plan from vetted data-science cookbooks, asks you to approve the plan when it matters, runs the analysis in network-less
Jupyter kernels on your own machine, grounds its method choices in your notes and in judged web research, and has an
independent critic cut any number or claim it cannot trace before you see the report.

The Python package is `ds_agents` and the CLI is `dsa`.


<video controls preload="metadata" poster="assets/video/intellix-social.png" style="width:100%;max-width:960px">
  <source src="assets/video/intellix-explainer.mp4" type="video/mp4">
  <a href="assets/video/intellix-explainer.mp4">The 90-second explainer (MP4)</a>
</video>

*The explainer follows one real run from 2026-12-04 (synthetic data): the vault-grounded test, chain (d).*

## What is different

| | How | Where to read |
|---|---|---|
| **Plans are data, compiled deterministically** | Cookbooks plus CSV decision tables compile to a typed plan whose digest is stable: the same inputs give the same plan | [From request to plan](concepts/plans.md) |
| **The analysis is pre-registered** | Primary metric, α, correction, CV scheme and holdout fingerprint are locked at the plan gate; a later change is an event you must acknowledge | [Gates and pre-registration](concepts/gates.md) |
| **Code runs in a sandbox** | Per-project kernels on an internal network with no egress, read-only root, all capabilities dropped; one service is the only Docker client | [The sandbox](concepts/sandbox.md) |
| **Method choices are grounded** | Your own course vault first (Noetrix), judged web research (ARGUS) for the gap; quotes verified before they are citable | [Knowledge and evidence](concepts/knowledge.md) |
| **Every number is traced** | A critic checks each claim and number against artifacts and citations; the report gate shows what was cut | [The critic and the report gate](concepts/critic.md) |
| **Every run replays** | Model calls are journaled; `dsa replay <run> --audit` re-executes offline and compares every request and artifact hash | [Replay and determinism](concepts/replay.md) |
| **Data stays where policy says** | `cloud_ok`, `redacted` or `local_only`, enforced in code before any prompt leaves | [Data policy](concepts/data-policy.md) |

## Proven on five live chains

Checkpoint C1 required five end-to-end jobs to run live on known data, with every number traced and an exact replay.
The last of them completed on 2026-12-04; [the demo chains guide](guides/demo-chains.md) lists each run, what it
proved and how to run the chains yourself.

## Where to go next

- [Getting started](getting-started.md): run the hermetic suite in minutes, or the full stack.
- [Architecture](architecture.md): the services, the data flow and the package layout.
- [How it was built](how-it-was-built.md): design debate, frozen contracts, work packages and live acceptance.
- Reference: the [system specification](SPEC.md), the [technical design](TRD.md) and the
  [cookbook format](COOKBOOKS.md).

## Status

Version 0.1.0 is the scope of checkpoint C1 ([ADR-0019](adr/0019-checkpoint-c1-portfolio-pause.md)): the platform,
the knowledge loops and a small set of stable cookbooks are built and run live; catalog breadth, extra kernel images and
multi-host deployment are deferred. The known gaps are named, not hidden:

- **Single-PC deployment.** One Windows 11 machine with Docker Desktop; the VPS and cloud stages are designed, not built.
- **The critic gap.** The results critic can end `not_reviewed`, and the grounding judge can leave claims unjudged,
  without the report gate naming it as a degradation ([details](concepts/critic.md#a-known-gap)).
- **C1-G3.** Under the `redacted` policy the modeling steps after the split see no aggregates, so the model card reports
  no number; the fix waits for a security review ([details](concepts/data-policy.md#a-known-limit-under-redacted)).
- **No kernel egress at all**: the allow-listed proxy is designed but not enabled.
