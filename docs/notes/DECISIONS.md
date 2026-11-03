# Decisions taken in the owner's absence

The owner delegated decisions on 2026-11-03: "decide for me (M1 freeze, etc.) and every time you do so --> register those
decisions", so that failures found later can be traced to their cause and settled with the owner in the loop.

How it works:
- Every session records each decision it takes without the owner in its milestone note's "Decisions taken without the
  owner, and why" section (`docs/notes/M<n>.md`). This file indexes them and holds the lead session's own.
- An entry gives: when (UTC), who, the decision, the alternatives, why (evidence), how to reverse it, owner review.
- Owner review: `open` (not yet seen), `ok` (agreed), `changed` (the owner changed it; link the commit).
- ADRs the owner accepted are in `docs/adr/`, not here. Money, security exposure and the owner's own apps or Windows
  settings are never decided here: they stay owner actions.
- Telegram (`@DataScientist_agents_bot`) is the lead's line to the owner for steps that need hands. Replies there are
  status, not instructions; instructions and decisions come through the Claude chat.

## Lead session (milestone/M0)

| # | When (UTC) | Decision | Alternatives | Why | Reverse by | Owner review |
|---|---|---|---|---|---|---|
| L-01 | 2026-11-02 23:23 | Push `milestone/M0` and open draft PR #3; merge only when M0's exit criteria hold and CI is green | merge now; keep unpushed | owner delegated push and merge; exit criterion 1 waits on the reconciler run; secret scan of tracked files clean | mark ready and merge, or close the PR | open |
| L-02 | 2026-11-03 00:05 | Pin `cloudflare/cloudflared:2026.10.1@sha256:a15a3b50…` | `2026.10.7` (newest, 4 days old) | newest release at least two weeks old; the spike README forbids `latest` | change the digest | open |
| L-03 | 2026-11-03 00:30 | Own tunnel `ds-agents` beside `argus`; route `dsa-sse.<owner-domain>` to `http://host.docker.internal:8795`, connector without `--network host` | reuse `argus`; `--network host` | separate token and blast radius; ADR-0004 reaches the host via `host.docker.internal` (owner approved the hostname) | delete the route or tunnel in the Cloudflare dashboard | open |
| L-04 | 2026-11-03 01:02 | Run the SSE spike through a session supervisor (token only in memory, owner-only menu button, restart by TerminateProcess and a 10 s wait); the lead triggered the restart because the owner's "restart" never reached the chat | the README's manual steps with Ctrl+C | no secret in `.env` or logs; the client sees the same dropped stream | rerun with the manual steps in `docs/notes/M0-spikes/0005-sse-tunnel.md` | open |
| L-05 | 2026-11-03 00:10 | CI: pin `astral-sh/setup-uv` to the v10.3.0 commit; ruff over `src tests prototypes scripts` | `@v10` (does not resolve) | the action has no floating major tags after v7; the M0 contract §3 lists the four directories | edit `.github/workflows/ci.yml` | open |
| L-06 | 2026-11-03 00:25 | `pytest.importorskip("langgraph")` before `kernel.route()` in one hermetic test | install the bake-off extras in CI | the M0 contract installs only `.[dev]` in CI | drop the skip and widen the CI extras | open |
| L-07 | 2026-11-03 00:45 | Start sessions `proto-reconciler` and `milestone-m1` in parallel worktrees before M0 closes | wait for M0 to close | the owner's dates; M1 depends only on settled M0 decisions; the M2 gate is unchanged | stop the sessions; their branches stay unmerged | open |
| L-08 | 2026-11-03 01:10 | ADR-0005 stays Proposed after Android passed (iOS and Desktop not run) | accept on Android alone | the ADR's rule names three clients | — | open |
| L-09 | 2026-11-03 01:05 | Stop the spike server, reset the menu button and remove the connector after the Android run | leave them running for a later Desktop run | rotates the spike token; frees RAM; restarting is one command | rerun the supervisor and the connector | open |
| L-10 | 2026-11-03 01:25 | At 0.78 GB available RAM, leave the elevated `updater` process (about 950 MB, not identifiable without admin rights) alone and start no new parallel work until the DBOS run ends | kill it; pause a session | never stop the owner's or the system's processes without asking | — | open |

| L-11 | 2026-11-03 02:00 | Adopt the overlapping tracks of `docs/blueprints/SCHEDULE.md` (M2a/b, M3a/b, M4a/b) through ADR-0010, accepted under the delegation | the strict D20 chain | the chain misses Sunday by about two days; only the two 24 h runs truly gate | return to the strict chain (ADR-0010 Follow-ups) | open |
| L-12 | 2026-11-03 02:05 | M1 freeze order: Plan IR, `RunSubstrate` with fake, DDL with `driver_epoch` and `issued`, events and ledger kinds, ArtifactStore and Paths; `cli_*.py` loader; throwaway test databases | let the M1 session choose | unblocks M2a, M3a and M4a soonest; avoids shared-file collisions between sessions | ordering only, nothing to undo | open |
| L-13 | 2026-11-03 04:08 | Merge `claude/proto-reconciler-97d920` into `milestone/M0` (`11df276`) and push | wait for the owner | the owner delegated merges; the branch touches only `prototypes/bakeoff`, which M0 had not changed since the fork point; on the merged tree 472 tests passed and ruff was clean | `git revert -m 1 11df276` | open |
| L-14 | 2026-11-03 04:20 | The lead created the CREATEDB-only role `dsa_bakeoff_runner` in `dsagents-postgres-1` for the reconciler live run. Its password is generated at each start, held only in the run's process env, sent to psql on stdin and rotated on restart. The role's existence is checked first, so the statement that carries the password cannot fail and be logged | the owner creates the role | the hand-over makes this an owner or lead action; nothing is written to `.env` or to a file | `DROP ROLE dsa_bakeoff_runner` | open |
| L-15 | 2026-11-03 12:28 | Kill four orphaned Git Bash `find.exe` processes (`find / -path *site-packages/dbos…`, started 2026-11-02 04:30–04:51Z by a dead session's agents; their parents were gone), holding 11.8–16.4 million handles each | wait for the owner | about 50 million handles held 20.5 GB of kernel paged pool and put Windows at 47.9 of 48 GB commit. Process starts failed, sessions crashed, and Docker restarted at 12:23Z. The owner allowed clearing ended or irrelevant processes. After the kill: commit 24.3 GB, paged pool 1.2 GB, 8.8 GB available | — | open |
| L-16 | 2026-11-03 12:31 | Re-run the reconciler live run from the start | resume at c7 | the Docker restart killed the first run (started 04:30:55Z) 6 h into c7's 24 h leg, after c1–c6 had passed at time_scale 1.0 (logs in `var/bakeoff-results-killed-2026-11-03T1223Z/`). `decide_reconciler` reads one complete result, and the harness cannot resume | — | open |
| L-17 | 2026-11-03 12:35 | New working rule in `CLAUDE.md`: never search from a filesystem or drive root | no rule; a permission deny rule | this was the cause of L-15: Git Bash mounts every drive, including the owner's 5 TB Google Drive. How a deny rule matches compound commands is unverified, while `CLAUDE.md` reaches every session and subagent | delete the line | open |

## Blockers waiting for the owner

- **M1 session stopped** (2026-11-03 01:57Z, again at 05:27Z). Resolved by the lead at 12:33Z, nothing needed from the
  owner. The stops came from the commit-limit exhaustion of L-15, not from RAM as first suspected. It committed its
  freeze (`0b55f1a`, on its branch) before the second stop and was resumed with its infra/security review's fixes still
  to apply.

- **ADR-0008 session did not start** (2026-11-03 01:15): "Background full checkout failed: config-hooks-refused". The app
  allows a retry only at the owner's request: retry from that session's row in the app, or say so in the Claude chat.

## Open findings (to schedule, not yet decided)

From `docs/research/free-llm-apis-2026-11.md` (2026-11-03):
- **F-01 `local_only` can leak through Ollama.** A signed-in Ollama runs `:cloud` models on ollama.com behind
  `localhost:11434`, while the `ollama` provider still reports `locality: local`. Fix: reject `:cloud` model names in
  the engines static checks and document `OLLAMA_NO_CLOUD=1`. Plan: an engines WP in M2, with a hermetic test.
- **F-02 `redacted` does not keep prompts away from providers that train on them.** Only `local_only` is enforced. A
  provider attribute (trains on prompts yes/no) plus enforcement changes D17, so it needs an ADR (privacy: the owner
  reviews it).
- **F-03 A chain-wide 429 pauses the run.** `llm.py` raises `QuotaExhausted` when every engine in a chain returns 429.
  Ending cheap chains with a local model turns that into a named degradation. Plan: profile change with the F-01 WP.
- **F-04 Judges need their own key.** In the 2026-10-25 ARGUS run on the free proxy, 0 of 73 findings were judged
  (429s). Plan: give the critic or judge role a separate provider key in the M5 profiles.

## Indexed from other sessions

None yet. Each session's entries appear here as its branch is merged.
