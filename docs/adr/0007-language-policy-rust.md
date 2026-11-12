# ADR-0007: Language policy — Python/R for the DS crew, Rust where it costs nothing

| | |
|---|---|
| Status | **Accepted 2026-11-09** by the owner (cockpit decision `adr-0007`, choice A "Accept"; recorded by the lead on 2026-11-11 as `docs/notes/DECISIONS.md` L-92). Proposed 2026-11-01 (owner direction); the rules in "Decision → now" apply from M1 |
| Date | 2026-11-01 |
| Decides | the implementation language of platform components and future apps; no CONSENSUS decision changes |

## Context

The owner's direction, recorded for the long term: **if a piece of code can be written in Rust with no negative
trade-off, Rust is preferred**, including for the Telegram Mini App and future desktop apps for Windows, Linux and
macOS. **Python, R, R Markdown and Jupyter notebooks stay the crew's working languages.** The agents are data
scientists, and their packages, cookbooks, skill packs, decision tables and the Noetrix knowledge base are all
written for those ecosystems.

What CONSENSUS fixes today:

- the engines layer is Python and already built, ported from ARGUS;
- the run substrate is the in-house reconciler, which is Python (psycopg and asyncio), with DBOS Transact, also Python,
  as plan B (ADR-0001, owner-accepted 2026-11-02; D1 first named DBOS);
- the gateway uses python-telegram-bot;
- the Mini App is the ARGUS console, which is vanilla JS and runs under a strict CSP (no `eval`; WebAssembly would
  need `'wasm-unsafe-eval'`);
- kernels run Python, R and SQL through DuckDB.

Rewriting any of these now would cost time and break ARGUS reuse, so "no negative trade-off" does not hold for them
yet.

## Decision

**Never Rust (the DS crew's domain):** the code agents write and run, meaning Python, R, Rmd, Jupyter notebooks and SQL
in kernels. The same goes for cookbooks, skill packs and their `checks/*.py`, decision-table evaluators used by
cookbooks, and anything that calls an LLM. LLM calls stay in `ds_agents.llm`, because provider SDKs are Python-first.

**Now (cheap, keeps the door open), from M1:**

1. **Language-neutral contracts.** Every cross-process boundary is HTTP/JSON or SSE, a CLI, or Postgres rows. Its
   frozen contract in `docs/contracts/M<n>.md` gets a JSON Schema next to the pydantic model, generated with
   `model_json_schema()`, so a Rust service can be tested against the same contract. Examples: sandboxd's
   `/v1/kernels/*`, the Mini App API, studio presence, Noetrix and ARGUS.
2. **Shared golden fixtures.** Canonical JSON (RFC 8785) digests, the condition grammar and the presence projector
   keep their golden fixtures as plain JSON files, so a second implementation can prove it is identical.
3. **No Python pickles across boundaries.** Nothing that crosses a process boundary is Python-specific.

**Candidates.** Each is decided by its own ADR when its trigger arrives. "No negative trade-off" means all six
criteria below are met.

| Candidate | Why Rust fits | Trigger to revisit | Likely stack |
|---|---|---|---|
| **Desktop apps** (Windows, Linux, macOS) | a native shell around the same web console, small binaries, OS integration (tray, notifications, file access to `A:\DS_Agents`) | after M10, when a desktop client is wanted | Tauri 2 (Rust core plus the existing web UI) |
| **`sandboxd`** | security-critical, a narrow HTTP contract, the only Docker client; memory safety and one static binary | M10 hardening, or the Stage 2 move to a VPS | axum + bollard (Docker API) |
| **Mini App hot paths** | WebAssembly for heavy client compute (large table previews, client-side replay of long event logs) | only if profiling shows JS too slow; the CSP must then allow `'wasm-unsafe-eval'` (an ADR) | wasm-bindgen; the UI itself stays JS |
| **Python hot paths** | PyO3 extensions for CPU-bound pure functions (ETA Monte Carlo, digesting large artifacts, projector folding) | only if M8/M10 profiling shows them on the critical path | maturin + PyO3 |
| **Gateway / API** | possible later (teloxide, axum) | only if Python becomes a measured bottleneck; unlikely at personal scale | — |

**"No negative trade-off" criteria** (all must hold):

1. **Narrow contract.** The component is a separate process, or a pure function, behind a language-neutral contract.
2. **No Python-only dependency.** It needs no library that exists only for Python (DBOS, provider SDKs, pandas and
   friends).
3. **Same tests.** The Python contract tests and golden fixtures can run against it unchanged.
4. **Measurable gain.** The benefit is measured: security surface, memory, latency, distribution as one binary, or
   startup time.
5. **Build cost absorbed.** The extra toolchain fits a multi-stage Docker build and the CI time stays within budget.
6. **Sessions can maintain it.** The Claude Code build sessions can maintain it, which needs a `dsa-rust-implementer`
   agent definition and Rust rules in `CLAUDE.md` before the first Rust work package.

## Consequences

- Nothing in M0–M9 is written in Rust. M1 adds JSON Schemas beside the frozen pydantic contracts, a small cost.
- A future Rust component plugs in behind an existing contract without changing its callers.
- Two languages in one repo means two toolchains, two linters and two sets of agent rules. That is why every Rust
  candidate needs its own measured ADR.

## Alternatives considered

| Alternative | Why not |
|---|---|
| Rust now for the gateway, API and sandboxd | loses the ARGUS ports (auth, cards, console server), duplicates contracts before they are stable, slows M2–M7 |
| A Rust/WASM Mini App (Leptos, Yew, Dioxus) | the ARGUS console and the arsenal kit are JS; the CSP would need WebAssembly; three.js and Vega have no Rust equal; no measured gain |
| Python only, forever | ignores real gains for sandboxd (security) and desktop apps (Tauri) |

## Follow-ups

- **M1:** add JSON Schemas to `docs/contracts/M1.md` (and to every later contract); add golden JSON fixtures for
  canonical digests and the condition grammar.
- **M10:** a Rust `sandboxd` spike, measured against the Python version (RSS, cold start, attack surface, contract
  tests), then this ADR's candidate row becomes an ADR of its own.
- **After M10:** a Tauri desktop shell around the console.
