# M0 handoff checkpoint (temporary; folded into docs/notes/M0.md and deleted when M0 closes)

A fresh session resumes M0 from here. The owner's standing rules for this run: work autonomously, never ask; docs
(CONSENSUS > contracts > TRD > IMPLEMENTATION_PLAN) decide choices, record why in docs/notes/M0.md; owner-only steps become
"pending owner" with exact steps; stay inside A:\DS_Agents; no destructive git, commit locally, never push; never read
or edit `.env` (it holds credentials).

## State (2026-11-02, ~00:00 UTC)

- Commits on `milestone/M0`: `963c423` (build-milestone close), `22bebf8` (spike 0004 re-measure).
- `build-milestone {M0}` done: 7 WPs pass review; hermetic 195 passed / 6 skipped; ruff clean on `src tests`.
- `DSA_PG_ADMIN_PASSWORD` is not in `.env`. Live runs use throwaway compose projects with a password generated in the
  shell and kept only in process env (never written): see the scratchpad script pattern below.

## Running jobs

| What | Where | Ends | Output |
|---|---|---|---|
| DBOS bake-off, criteria 1-11, time_scale 1.0 (c7 has the real 86 400 s gate leg, started 2026-11-01T22:02Z) | container `m03final`, compose project `m03dbos` | c7 ~2026-11-02T22:05Z, then c8-c11 | `prototypes/bakeoff/results/dbos.json`, `results/logs/dbos/c*.log` |
| `review-milestone {M0}` | workflow `wf_51867c94-24d` | ? | `docs/reviews/` |
| Full-size CAS (1 GB, 10 000 files, 1 rep, 90 min cap) | `scripts/spikes/cas_throughput.py` | ~02:30Z | `docs/notes/M0-spikes/0003-cas_throughput.json` |

Done since: `m0verify` re-run (commit `90cd127`): LangGraph c1/c2 fail again, c3-c6 pass, digests recorded; DBOS c8-c11 all
pass (`results/dbos_c8-11.preview.json`). WSL memory postgres/noetrix states measured (`7f60852`). Noetrix
`allowed_hosts` edited by the owner but Noetrix not yet restarted (probe still 400).

`review-milestone` done (`e542c0e`, `docs/reviews/M0-review.md`): 40 verified findings, 21 major, incl. bugs in both
prototypes and the c4 detector, and an unfalsifiable DBOS c6. So every bake-off result so far measures buggy code. Fix
workflow `wf_4db71644-b8f` (script `m0-review-fixes`, 5 disjoint packages A-E, adversarial re-verify, whole suite) is
running. After it: commit, then re-run BOTH bake-offs at time_scale 1.0 on a fresh throwaway project (DBOS incl. a new
24 h c7); `m03final`'s c7 is kept only as a supplementary early signal on the DBOS durable timer (old code).

Update ~03:40Z: fixes committed `dcaa06c` (38/40 verified; #26 open; .env Read-deny regression found and fixed by the
orchestrator with tests). Hermetic suite: 1 expected failure (stale LangGraph LOC record, cleared by the re-run). CAS full
run committed `b44cd00`. Tearing down `m03dbos` was denied by the auto-mode classifier: leave it running (supplementary).
Clean re-run on fixed code, scratchpad scripts `m0rerun.sh` / `m0rerun-full.sh`:
- `m0rr-lg`: LangGraph c1-c6 -> `var/bakeoff-results/langgraph.json` (~80 min)
- `m0rr-dbosfast`: DBOS c1-6,8-11 preview -> `var/bakeoff-results/dbos_no-c7.preview.json` (~90 min)
- `m0rr-dbos`: DBOS c1-c11 authoritative, incl. 24 h c7 -> `var/bakeoff-results-full/dbos.json` (~25 h)
Copy result JSONs + logs into `prototypes/bakeoff/results/` when done, then `decide()`.
ADR-0002..0006 workflow `wf_c17c3887-89d` running (writer + trace verifier per ADR).

Update ~04:20Z: ADR-0002..0006 committed `d9efd58` (all Proposed - pending owner, every number traced). Clean bake-off
committed `70debb2`: LangGraph c1/c2 fail, c3-c6 pass; DBOS preview c6 FAILS (queue runs one run's step workflows on two
executors), all else pass; `decide()` = undecided for c7 pass or fail -> `adr-panel` for ADR-0001 running
(`wf_afab44e5-dbb`, writes docs/adr/0001-run-substrate.md; set Status to "Proposed - pending owner acceptance" after).
Authoritative DBOS run `m0rr-dbos` in c7 since 04:13Z (real leg ends ~04:15Z+24h, then c8-c11) -> var/bakeoff-results-full/.
3-rep full CAS run starts ~04:30Z (task bbdhj6xia) -> 0003-cas_throughput.json; then ADR-0003 can be Accepted.

Old note (pre-review): D1 outcome hinges only on c7: pass -> `decide()` = dbos (clear-cut, no panel); fail -> undecided -> `adr-panel`.

Do not run anything against `m03dbos`'s postgres: `harness.run` calls `db.reset()` and would wipe c7.
When `m03final` exits: `docker compose -p m03dbos down -v` (both are throwaway).

## Spike status

- 0001 run substrate: DBOS c1-c6 pass (logs); LangGraph c1, c2 fail (s3 started 840 s after s1: superstep barrier), c3-c6
  pass. Decide with `harness.results.decide()` once `dbos.json` exists; `adr-panel` if undecided or contested.
- 0002 boot: pending owner (two reboots, `scripts/spikes/boot.py --mode ... --json`).
- 0003 CAS: ext4 ~7.7x (big) / ~28x (small) faster than NTFS on the reduced run. Still to do: full-size ext4-only run.
- 0004 host reach: measured 2026-11-01T23:43Z. ARGUS and FreeLLMAPI 200; Noetrix 400 for Host `host.docker.internal`
  (allowed_hosts), 404 for Host 127.0.0.1. Decided; owner adds `host.docker.internal` to
  `A:\DS_Vault\DS Main Vault\rag_project\config.yaml` -> `security.allowed_hosts`, restarts Noetrix, re-runs host_reach.
- 0005 SSE tunnel: hermetic green; pending owner (cloudflared login + three WebViews).
- 0006 WSL memory: idle measured. Still to do: `--state postgres` and `--state noetrix` (Noetrix is up on :8051/:8052)
  once `m0verify` has finished (fewer containers = cleaner reading; note `m03final` still running).

## Remaining steps

1. When `m0verify` and the review finish: WSL memory states, the full CAS run, apply substantiated review fixes (tests first).
2. ADR-0001..0006: Accepted where the evidence decides, otherwise "Proposed, pending owner" with exact steps.
3. `uv run pytest -q`, `uv run ruff check src tests`; record the output.
4. Rewrite `docs/notes/M0.md` (built, spike results, test/lint status, decisions + why, Owner actions); delete this file;
   local commit.
