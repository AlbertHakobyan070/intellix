# Delivery schedule: 2026-11-03 to 2026-11-13

> Written 2026-11-03 by the architect. Sources: [`../IMPLEMENTATION_PLAN.md`](../IMPLEMENTATION_PLAN.md) (work packages, dependencies), [`../debate/CONSENSUS.md`](../debate/CONSENSUS.md), [ADR-0001](../adr/0001-run-substrate.md) (the reconciler gate and the 24 h legs), [`../notes/M0.md`](../notes/M0.md).
> Times are local (UTC+4) unless marked Z. They are targets: a piece that finishes early starts its dependants early, and a slip moves its dependants, never a gate. This file changes when work packages start, never what they must prove. The plan's milestone sections are unchanged.

## Targets and fixed facts

| Item | Value |
|---|---|
| Basic version: v0.1-v0.2 = M0-M4 | Moved by the owner to Sun 11-08 11:00 (07:00Z); M0-M4 does not fit, see L-63 |
| Great prototype: v0.4 = adds M5, M6, M7 | Fri 11-13, owner slot |
| After 11-13 | M8, M9, M10 |
| Usage | Weekly limit only. 9% was used at the start (11-03 05:00). It resets Sun 11-08 11:00 (07:00Z), one hour after the basic-version deadline, so M1-M4 must fit in this week's budget. The pace line is 9% + 14.5 points a day (about 83% at Sun 08:00); in week 2 it is 14 points a day from the reset |
| Estimate | This week's 9% covers M0's whole cycle: build, the 40-finding review, fixes, the ADR-0001 panel and the close-out. At 9-12% per milestone, M1-M4 plus the reconciler and ADR-0008 take 45-55%. Recalibrate at slot 1 with M1's real figure |
| PC | Runs 24/7 with no reboot, so ADR-0002 cannot be measured in this window. Claude Code's low-memory reaper killed two M0 jobs |
| Wall-clock legs | The reconciler's confirming run (about 1.6 h plus a real 24 h c7 leg) gates M2b. ADR-0001 also requires a real 24 h c7 leg before the sign-off of any milestone that changes `substrate_reconciler.py`; here that is M3 |

## Rules for parallel work

1. A work package starts only when every contract it consumes is frozen and committed, and when its files are disjoint from the files of every open piece. Each piece freezes its own contract file before it writes code.
2. At most three build lanes (A, B, C) run at once, plus the reconciler watcher. If usage is above the pace line at a slot, or the reaper fires, run two lanes until it is back under. Optional work stops first.
3. Quiet windows. While a 24 h leg runs, there is no PC sleep, no `wsl --shutdown`, no Docker Desktop restart or update, and no red-team bombs. Microsoft Learn's WSL config page (checked 11-03) says `wsl --shutdown` "will shut down all running distributions", which stops every container. No image builds run during the reconciler's timed criteria, roughly its first 1.6 h. Legs run as detached containers in their own compose project, so the main stack stays usable and no session shell holds them.
4. Shared files:
   - One open piece at a time edits `compose.yaml`, in the order M2b, M4a, M7a.
   - Re-lock `uv.lock` after each merge.
   - TRD edits stay inside the milestone's own sections.
   - `tools/data_tools.py` belongs to M6-4 only (the source tree also names M5-7).
   - New `.env.example` names go to `var/env.example.proposed`, and the owner copies them over.
5. Each piece has its own worktree branch, cut from the newest commit it depends on, and merges upstream pieces locally as they land. The owner pushes and merges the PRs in the order M0, M1, M2, M3, M4.
6. When a piece closes, a file it created may pass to the next piece that needs it, but never to two open pieces at once. `substrate_reconciler.py` passes from M1-7 to M2-4 to M3-7. Once M3's leg passes, that file is frozen until 11-13, because any change costs a new 24 h leg. M4-M7 do not touch it. `tests/engine/test_substrate_contract.py` and `tests/engine/support.py` pass the same way, from M1-7 to M2-4 to M3-7, so each can remove its strict xfails. `substrate.py` and `substrate_fake.py` pass from M1-7 to the M3b piece that adds the in-step gate wait, which M3b's contract names; M2-4 does not take them (DECISIONS L-38).

## Amendments (in force for this schedule)

| # | Amendment | Reason |
|---|---|---|
| A1 | M2, M3 and M4 each split into two pieces (see Tracks): **M2a**, which is substrate-neutral, then **M2b** once a passing `reconciler.json` is committed; **M3a** (loader, compiler, validator, `schedule()`, the Anthropic driver: all pure), then **M3b**; **M4a** (the sandbox), then **M4b** (sandbox tools and the T1 wiring). Each piece runs `build-milestone` and `review-milestone` under its own id and writes `docs/contracts/M<n>a.md` or `M<n>b.md`, plus notes of the same name. The milestone's exit criteria are checked when its second piece closes | M2's entry condition protects code that builds on the substrate, and M2a's work is the same under plan B. The owner's ADR-0001 sign-off follows the passing file and must come before M2 signs off |
| A2 | M4-7 owns `dsa cookbook test <id>` (`src/ds_agents/cli_cookbook.py`) | TRD §CLI lists the command and cookbook-factory's Prove phase calls it, but no work package owns it |
| A3 | Migration ranges: M1 0001-0009; M2a 0010-0014, M2b 0015-0019; M3a 0030-0034, M3b 0035-0039; M4a 0040-0044, M4b 0045-0049; M5 0050-0059; M6 0060-0069; M7 0070-0079; M8 0080-0089. 0020-0029 stays unused | From M3 on, the plan's "M2 → 0010-0019" contradicts M6-2's `0060` and M8-2's `0080`. These ranges keep every number the plan names, and they stop M7 colliding with M6 while the two run in parallel |
| A4 | The week-2 fronts **M7a** and **M6a** start with M5. The plan's rule that only M6 and M7 run in parallel still holds for M6b and M7b | Each front needs only contracts that are already frozen (see Tracks) |
| A5 | The real 24 h leg that ADR-0001 requires before each sign-off is c7. c7 needs gate rows, which arrive with M3-7, so the leg first applies at M3. M2 signs off on c3, c6, c11 and the lease-kill scenario (M2-4's acceptance) | If the owner reads it otherwise, M2 needs its own 24 h leg and the basic version slips by about a day |
| A6 | D20 lists the milestones in sequence. A1 and A4 keep its rules: contracts frozen per milestone before code, disjoint files, and the dependency order between work packages. Only start times change. If the owner reads D20 as a strict sequence of milestones, an ADR must come before A1 | Never deviate silently |

To start a piece, paste the runbook's M<n> prompt and add: "Run build-milestone {milestone: "M3a"}. M3a is work packages M3-1, M3-2, M3-3 and M3-8 of IMPLEMENTATION_PLAN.md §M3, as split by docs/blueprints/SCHEDULE.md (A1). Freeze only the contracts they need." Then run `review-milestone {milestone: "M3a", base: <the commit the piece branched from>}`.

## Tracks

| Track | Work packages | Gate: the freeze it needs | Earliest | Verdict |
|---|---|---|---|---|
| R | The `proto_reconciler` confirming run | ADR-0001 (owner-accepted) | Tue ~09:00 | Running. Its passing file gates M2b |
| M2a | M2-1, M2-3, M2-6, then M2-2 | M1's contract (DDL, event kinds v1, `RunSubstrate`) and M1's build commit; M2a's contract (command and outbox kinds, `tg_messages`, cards, gateway commands, heartbeat) | Tue ~11:00 | Yes. The work is the same under plan B |
| M2b | M2-4, then M2-5, then M2-7 | A committed, passing `reconciler.json`; M2b's contract (ADR-0001 Follow-up 5, resource classes, ADR-0008 fields); `Classification` from M3a | Wed ~12:00 | Yes |
| M3a: the compiler half | M3-1, M3-3, M3-8, then M3-2 | M1's IR, canonical-JSON and grammar sections, plus M1's build commit; M3a's contract (`cookbook.v1.json`, CSV semantics, `PlannerSelection`, `Classification`, `MethodChoice`, V001-V016, `RunState`, `Action`, `dsa plan compile`) | Tue ~11:00 | Yes. `schedule()` takes `Capacity` as an input (TRD §Scheduling), so it belongs here and nothing in M3a needs M2. It also sits on the critical path to M3-7 |
| M3b, wave 1 | M3-4, M3-6 | M3a closed; M2a's card format; M3b's contract (JSON actions, tool grants, gate and question payloads and cards) | Wed ~10:00 | Yes. Both code against M1's protocol, so the work survives plan B |
| M3b, wave 2 | M3-5, M3-7, then the 24 h leg | M2b's contract (journal states `issued` and `ok`); M2's reviewed `substrate_reconciler.py`; `dsa replay` | Thu ~03:00 | Yes |
| M4a: the sandbox | M4-1, M4-2, M4-6, then M4-3, M4-4, then M4-8 | M1; ADR-0008 accepted; M4a's contract (`sandboxd` and kernel-agent APIs, profiles, hardening flags, egress grants, PII helpers, data-policy rules). ADR-0006's numbers must be in before its live checks | Tue evening | Yes |
| M4b | M4-5, then M4-7 with `dsa cookbook test` | M3-4's `tools/registry.py`, M3-2, M4-1, M4-6; M4b's contract (commit and publish rules, sandbox tools, `DataProfile`, T1 wiring) | Thu ~03:00 | Yes |
| `content-m3a`: content fixes from M3a's freeze (DECISIONS L-39) | One piece, no M-numbered work package: the load fixes M3a §12 lists for the content track (the `stat.two_sample.*` check ids, `$diagnostics`, tool names, budgets, `mlflow.log` dropped), the `split_spec.v1` fingerprint pattern and `decision_table.py`'s digest over normalised bytes (L-33). It owns `skills/_shared/decision_table.py` and `test_shared.py`, the `ml.validation_design`, `stats.test_selection` and `db.selection` packs, the four exemplar cookbooks and COOKBOOKS §2.2, §3, §4.4, §6.1, §6.2, §7 and §9. It changes no condition text and not `skills/_shared/condition.py` | M3a's contract of record, `claude/m3a-wave1`'s tip (L-40) | The first free lane after M1 closes | Yes. It closes before M4-7's cookbook-factory run (Fri 11-06), which then takes `skills/stats.test_selection/**` under rule 6 |
| M5 cookbooks and decision tables as early content | M5-7's eight | M3a's `cookbook.v1.json` and CSV semantics plus M5's check ids, not M1's contracts. Proving them needs `dsa cookbook test` (M4b), kernels (M4a) and the checks runner (M5-2) | none | No. Before M5 only unprovable drafts are possible, and three of the eight already exist as exemplars (11-03). The three T1 cookbooks go in M4b |
| M7a: the Mini App against fakes | M7-1, M7-8, then M7-3, M7-4, M7-7, then M7-9, M7-10, then M7-11 | M7a's contract (session token, SSE wire format, error codes, CSP, `StudioSnapshot` and its deltas, integration points); M1's event kinds v1; ADR-0005 | Sun 11:00 (contract on Sat, if under the line) | Partly. The routes and screens (M7b: M7-2, M7-5a/b/c, M7-6, M7-12) need M5's critic and report payloads and M6's evidence, beyond the M2 and M3 contracts |
| M6a: knowledge clients against fakes | M6-3, M6-4, M6-6 (in the ARGUS repo, with the owner's go-ahead) | M6's contract (Noetrix wrapper limits, light-web counters, ARGUS client §3; `Credibility` and `Conflict` come from M1's IR) | Sun 11:00 | Partly. M6b (M6-1, M6-2, M6-5, M6-7) needs M5's charters, runtime and critic |

## Day by day

There is one owner slot a day, 20:00-21:00; on Sunday 11-08 it is 08:00-09:00. Claude runs every check that does not need the owner's hands.

| Day | Lane A | Lane B | Lane C | Wall clock and gates | Owner slot | Pace line |
|---|---|---|---|---|---|---|
| Tue 11-03 | M1: contract committed early, build commit ~11:00, review, close ~16:00. Then the M4a scope, once ADR-0008 is accepted | M3a from M1's build commit (~11:00) | ADR-0008 (~10:00), then M2a from M1's build commit | ~09:00 the DBOS run ends; its results are filed and `m0rr-dbos` is torn down (M0 note, item 3). The reconciler run starts ~09:00-11:00 | 1: ADR-0005 on Desktop (and iOS, if available); accept ADR-0008; defer ADR-0002; add the Anthropic and Gemini keys, if you have them | 18% |
| Wed 11-04 | M4a: M4-1, M4-2, M4-6, then M4-3, M4-4, then M4-8 | M3a review and close (~10:00). M3b scope, then M3-4 and M3-6 | M2a review and close (~04:00). M2b on the passing file: M2-4, M2-5, M2-7 | ~11:00-13:00 `reconciler.json` passes and M2b starts | 2: sign off ADR-0001; ADR-0006 steps 1-6, including `wsl --shutdown` (Docker quiet 19:45-21:00); `/whoami`, `/start`, `/status` | 32% |
| Thu 11-05 | M4a verify and review | M3-5 and M3-7 once M2 hands over `substrate_reconciler.py` (~03:00). M3-7 is reviewed first, then frozen (~13:00) | M2 review and close. M4b: M4-5, then M4-7 with `dsa cookbook test` | ~21:00, after the slot: M3's 24 h leg starts | 3: the M2 live table, including the 10-minute sleep (a sleep, not a reboot) | 47% |
| Fri 11-06 | M4a close; buffer | M3b review of the other files while the leg runs | M4b; cookbook-factory for `viz.chart`, `stats.hypothesis_test`, `math.derive_verify` | ~21:00 the leg ends and M3 signs off; the M4-8 red-team live run follows | 4: the M3 gate flow (approve, edit, reject); a granted download from a kernel | 61% |
| Sat 11-07 | Optional, under the line only: the M5 contract | Optional, under the line only: the M6 and M7a contracts | M4 review, fixes, close | Basic-version candidate by the evening | 5: the M4 live table (three T1 tasks with p90 ≤ 5 min, published files, the red-team checklist) | 76% |
| Sun 11-08 | Fixes only until 10:00; from 11:00, M5 | M7a from 11:00 | M6a from 11:00 | 10:00 basic version; 11:00 usage reset | 6 (08:00): sign off the basic version; merge M0-M4 | 5% |
| Mon 11-09 | M5: M5-1, M5-2, then M5-3, M5-4, then M5-5, M5-6, then the M5-7 factory | M7a | M6a | | 7: the method-choice card; `/team` | 19% |
| Tue 11-10 | M5-8, M5-9, review, close | M7a close, then M7b | M6a close, then M6b on M5's code | M5 closes | 8: the M5 live table; the console opens from the menu on three clients | 33% |
| Wed 11-11 | Buffer, or cookbook breadth if under the line | M7b: M7-2, then M7-5a/b/c and M7-6, then M7-12 | M6b: M6-1, M6-2, then M6-5, M6-7 | | 9: M6 live (a vault answer; ARGUS busy, down and degraded; a quick ARGUS run or relay mode) | 47% |
| Thu 11-12 | Buffer | M7b review and UI fixes | M6 review and close | M6 closes | 10: a T2 run watched on a phone; a gate approved in the console; a 200 MB upload | 61% |
| Fri 11-13 | | M7 close | | v0.4 | 11: the AGENT_STUDIO §12 table during a real T2 run; a recipe run from the phone; sign off v0.4 | 75% |

Buffers: Thu 13:00-21:00, before M3's leg starts; the leg's own slack (the latest start that still meets Sunday is Sat 07:00, so one restart fits); lane A on Friday; Saturday evening to Sunday 10:00; lane A on Wednesday and Thursday of week 2; Friday 11-13 daytime.

## Cut lines (first dropped first)

Basic version (11-08):
1. T1 cookbook breadth: ship `stats.hypothesis_test` and `viz.chart`, and move `math.derive_verify` into M5.
2. `ds-py` image breadth: only what the shipped T1 cookbooks import. The heavy stacks belong to M9-1 anyway.
3. M3-5's fork (`fork.py`) moves into the M5 window; `replay --audit` stays.
4. A hands-on check that misses its slot moves to the next slot, and its sign-off moves with it.

Never cut: the reconciler gate, M3's 24 h leg, the kill -9 and lease-kill tests, gates and the L4 rules, the outbox, the data-policy filter, red-team v1, the secrets split, plan determinism. If the reconciler fails, or M3's leg fails twice, the date moves and the notes say why.

Great prototype (11-13):
1. M5-7 cookbook breadth. Keep the T2 spine first (`eda.profile`, `stats.ab_test`, `ml.tabular_classification`, `report.analysis_or_slides`), then `ts.forecast_univariate` and `knowledge.vault_answer`, and drop `db.erd_normalized` and `data.ingest_files` first.
2. Recipes (M5-9, M7-12) move past 11-13. D22 names no milestone for them, so this needs no ADR.
3. M7-5c (Projects, Cookbooks, Engines, Ops, Settings) and M7-6's resumable uploads. Chat attachments up to 20 MB still work.
4. ARGUS live (M6-6 merged in ARGUS, M6-5 run live) gives way to relay mode, the plan's own mitigation.
5. The Agent Studio in 3D: M7-10 and the 3D parts of M7-11. The projector, the studio API, `/team` and the List view stay. This needs a short ADR, because D21 says "Built in M7".

Never cut: `numbers_traced` and the critic's cut list; the pre-registration lock and deviation gates; `leak.*` and SRM gating; the rule that Noetrix `generated` text is never evidence; citation resolution; the data policy at prompt entry; Mini App auth and CSP; the SSE fallback.

## Risks

| Risk | Mitigation |
|---|---|
| The reconciler run fails or lands late. M2b and M3b's wave 2 wait, ADR-0001 reopens, and each re-run costs about 26 h | M2a, M3a, M3b's wave 1 and M4a are substrate-neutral, so they continue. A failure goes to `adr-panel` the same day, and the basic-version date moves by the re-run, stated openly |
| M3's 24 h leg fails, or a late fix to `substrate_reconciler.py` restarts it. Only one restart fits before Sunday | Inside M3b, build and review M3-7 first, freeze the file, then start the leg. Fake-clock c7, c11 and lease-kill run in CI on every change, quiet windows hold, and M4 does not touch the file |
| Three lanes share one PC. The low-memory reaper can kill jobs, and the lanes share state: the dev database, `cli.py`, the event-kind registry, `compose.yaml`, `uv.lock` and the migration order | The message to M1 below, rules 2-6, and A3. Legs are detached containers. Drop to two lanes if the reaper fires. ADR-0006's cap (slot 2) bounds the WSL VM |
| Weekly usage runs out before the reset. The deadline falls an hour before it, so running out means missing the date | Check the pace line at every slot. Start optional work only under the line, and keep a 5% reserve for Sunday |
| One owner slot a day carries every hands-on check | The slot lists above are batched, and Claude runs every other check. The Saturday-to-Sunday buffer and Friday 11-13 daytime each absorb one missed slot |
| ADR-0006 needs zero containers and ends with `wsl --shutdown` | It sits in slot 2, between the two legs. If the reconciler run ends after Wed 20:00, it moves to slot 3, still before M3's leg |
| Prerequisites. Only `FREELLMAPI_API_KEY` is confirmed among the provider keys. `hybrid+noetrix` (M2-5's T0 path) needs `ANTHROPIC_API_KEY` and `GEMINI_API_KEY`; `claude-max` (agent steps, M5's T2) needs `ANTHROPIC_API_KEY` | Slot 1 asks for both keys. Without them, the T0 check runs on `free-proxy`, and its label shows that |
| Only Android has SSE reports, but ADR-0005 and M7 need iOS, Android and Desktop | Desktop runs in slot 1. If there is no iOS device, the owner decides, as ADR-0005 now allows, whether iOS runs on the declared polling fallback; this must be settled before M7a's contract |
| ADR-0008 lands late, yet its fields must reach M2b and M4a before they freeze | The target is acceptance by slot 1; M4a starts after it. M2b and M4a freeze without it only if the owner agrees, and its fields then arrive as additive migrations |
| ADR-0002 cannot be measured, so M0's exit criterion 1 fails as written | In slot 1 the owner defers ADR-0002 past 11-13, and M0 merges with that recorded. `restart: unless-stopped` covers Docker restarts; unattended boot stays untested and is named in the v0.2 notes |

## Message for the `milestone-m1` session

```text
From the architect (docs/blueprints/SCHEDULE.md, Tracks). M3a, M2a and M4a start from your contract and
your build-milestone Close commit, not from your milestone close. Please work in this order.
1. Commit docs/contracts/M1.md, with its JSON Schemas and golden fixtures, as soon as Scope writes it and
   before any implementation, then tell the owner. Settle its sections in this order:
   a. The Plan IR: ir.py, including the types the TRD leaves to M1.md (Capacity, GateState, GateDecision,
      ArtifactKind, Conflict, Credibility, Claim, OutputClaim); canonical JSON and the digest rules
      (finite floats rounded to 6 decimals); and the condition-grammar EBNF. M3a needs these first.
   b. The RunSubstrate protocol and the fake its contract suite uses. M2a and M3b need these.
   c. The DDL. Carry core.runs.driver_epoch and the journal status issued|ok: M1-7's three-phase
      durable_call needs them, and notes/M0.md leaves the choice open. Stay inside 0001-0009. Either let
      the runner apply every unapplied file in number order even when a higher number is already
      applied (parallel tracks merge out of order), or say in the contract that it will not.
   d. Event kinds v1: the whole TRD §Events table plus run.fenced, call.reissued_uncommitted and
      step.queued (ADR-0001). Ledger kinds: everything in TRD §Budgets. State how a later milestone adds
      a kind without editing an M1 file.
   e. The ArtifactStore protocol and its alias rules, and Paths.
2. Make src/ds_agents/cli.py load every cli_*.py module (each exposes register(subparsers)), and give
   that file to M1-1. Today every new command would have to edit cli.py. M2-6 then moves doctor out.
3. DB tests create a throwaway database per test session (a CREATEDB role) and never migrate the shared
   dev database: three worktrees will run DB tests at the same time.
4. The migrate container needs a container-side DB URL, because 127.0.0.1:55432 is host-only
   (notes/M0.md). Leave the authenticated postgres check in doctor to M2-6.
5. Let build-milestone's Close commit land before review-milestone starts, because dependants branch
   from it. A review fix that would change a frozen contract needs an ADR.
6. Don't wait for ADR-0008: its fields arrive in M2b and M4a as additive migrations. Run M1-8's image
   build outside the reconciler's first ~1.6 h (ask the owner when the run started).
```
