# Changelog

## 0.1.4 — 2026-12-07

- **Studio:** walking agents keep clear of each other: a walk that would cross another agent's path waits or steps
  aside, the kernels and You-counter spots were spaced out, and the second agent at a shared window no longer stands
  in a desk. Hovering a floor lifts only the tower's floors, not the city around it (studio engine rebuilt).
- **Media:** a new ad built around charts rather than text: the data engineer sealing a test set, the decision table
  picking Welch, Brunner–Munzel or quasi-Poisson, the power curve and the locked pre-registration, an A/B answer and a
  churn model with their intervals, the evidence trail, and a clearly labelled roadmap of what comes next. Insets
  show the live Mini App at each step, and the soundtrack is new.

## 0.1.3 — 2026-12-07

- **Studio:** the bots keep clear of the furniture and of each other. Desks stand a little forward of the seats; each
  chair waits beside its desk and slides in as its agent sits down; walks on a floor go by the aisle instead of through
  desks, chairs and seated agents; agents sharing a station or a window stand 1.5 u apart, the reviewer stands clear of
  the desk under review, and the You counter's slots are wider apart. A new pose eases in from the last one, and a stuck
  agent slumps without touching its desk (studio engine rebuilt).
- **Media:** the ad was re-recorded with the new studio; it now shows a real model card from a demo run with every
  number traced to its source, and closes on the animated Intellix logo. The videos and the social card say
  source-available, matching the license.

## 0.1.2 — 2026-12-06

- **Brand:** Intellix has its own logo (the wordmark with the agents on its letters) on the README and the docs site,
  and the docs use its agent mark as their icon. Intellix is released under the Novus Opus brand: its name is on
  the README, the docs footer and both videos, which close on the animated Novus Opus logo.
- **Studio:** the agents' bots are 20 % smaller, so the desks and floors read clearly around them; a seated bot sits
  a little higher and the You counter is 20 % lower, so faces still show over desks and the counter. The ad was
  re-recorded with them.

## 0.1.1 — 2026-12-05

- **License:** the project is licensed under [PolyForm Noncommercial 1.0.0](LICENSE) from 2026-12-05,
  replacing MIT; commercial use needs a separate license from the author.
- **Console:** dark by default (the lab-night theme is pinned unless you choose otherwise in Settings). Claim sources
  read as labels (notebook, step, cell) with the full path on hover. The console says Intellix.
- **Studio:** a night palette, new procedural bots whose poses follow the run (working, waiting for you, stuck, done),
  floors above lift when you hover a floor, and selecting a floor opens it as a cutaway.
- **Linux:** the first public CI run on Linux found six portability faults, all fixed: file names are capped in UTF-8
  bytes, tests read the repository's own skill tables, an environment test asserts the guarantee rather than an exact
  key set, and CI installs the studio engine's pinned Rust toolchain.
- **Media:** a short ad, recorded from the live console on synthetic data, with original music; see the release page.

## 0.1.0 — 2026-12-04

The state of the project at checkpoint C1 ([ADR-0019](docs/adr/0019-checkpoint-c1-portfolio-pause.md)), published under
the name Intellix. The Python package remains `ds_agents` and the CLI `dsa`.

### What is in it

- **Run engine.** A typed Plan IR with deterministic compilation from cookbooks and CSV decision tables; a pure
  scheduler on the in-house run substrate over Postgres ([ADR-0001](docs/adr/0001-run-substrate.md)); a call journal,
  gates and questions, an at-most-once outbox; `dsa replay <run> --audit`.
- **Sandbox.** `sandboxd` as the only Docker client; per-project kernels from the pinned `ds-py` image on internal
  networks with no egress; every cell recorded to a notebook.
- **Agents and review.** Intake, planner, researcher, analyst, data engineer, reporter and a three-pass critic (plan,
  results, grounding); platform and skill-pack checks; the report gate.
- **Knowledge.** Routing per sub-question; evidence bundles; the Noetrix vault client; light web search; the ARGUS
  client; the combined loop that asks the vault first and ARGUS for the gap
  ([ADR-0020](docs/adr/0020-vault-first-literature-route.md)); project memory and conflict resolution.
- **Content.** A small set of stable cookbooks across EDA, visualization, statistics, ML, mathematics and literature review, with their
  skill packs, goldens and traps (see `cookbooks/` for the live list and each file's `status`).
- **Console and chat.** The Telegram gateway, the web console (Mini App) with live updates and the 3D studio view, and
  local sign-in with `dsa console open`.
- **Operations.** ETA estimates, the cost ledger, traces and the MLflow mirror (optional), backup and a restore drill
  ([runbook](docs/runbooks/restore.md)), and the hermetic regression gate (`dsa bench hermetic --without-pg`) in CI.
- **Demo chains.** `scripts/demo_chains.py` and `tests/live/test_chains.py` re-run the five C1 demo jobs and audit each
  with a replay ([guide](docs/guides/demo-chains.md)).

### Evidence

- [`docs/notes/DECISIONS.md`](docs/notes/DECISIONS.md) **L-167**: the C1 build work, the restore drill (2026-11-30),
  the regression gate, ADR-0020 and named gaps C1-G2 to C1-G4.
- **L-168**: demos (b) to (e) completed on the live stack, each with its report gate approved and
  `dsa replay --audit` equal on every request and artifact; C1-G4 closed; the critic gap and the conflict-question gap
  named.
- **L-169**: checkpoint C1 closed.
- **c26/c27** (after L-169): the demo chains became re-runnable from the repository (`tests/live/test_chains.py`,
  `scripts/demo_chains.py`); a method-conflict question now shows a scrubbed excerpt of what each source says.

### Known limits

The critic gap, C1-G3 (blind modeling steps under `redacted`, pending a security review), kernel egress not enabled,
and a single-PC deployment. Deferred by ADR-0019: catalog breadth, the
`ds-py-ml`, `ds-r` and GPU images, T3 projects, the weekly bench, and the VPS and cloud stages.
