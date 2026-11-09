# Fable review of DS Agents, 2026-11-10: ranked summary for the lead

This file sums up four proposal sets written by a Fable subsession and checked by an independent verifier.
The lead decides what to adopt. Nothing here is decided. Nothing outside `docs/proposals/2026-11-10-fable/` was changed.

Terms used below. **PRD**: product requirements (`docs/PRD.md`). **ADR**: architecture decision record (`docs/adr/`),
needed when a CONSENSUS decision (D1-D22) or an accepted ADR changes. **Frozen contract**: `docs/contracts/M4a.md`, `M4b.md`,
`M5a.md`, `M5b.md`; additions are allowed, changes need a recorded amendment or an ADR (`docs/IMPLEMENTATION_PLAN.md:16`).
**Gate**: a point where the owner must tap before the run continues. **L3 write**: a tool call that writes outside the
platform (database, git, dashboard, vault); it needs an owner approval. **CAS**: the content-addressed artifact store.
**Verdict**: the verifier's word. *Confirmed* means the evidence holds. *Partly* means the gap is real but the proposal
overstated, mis-cited or mis-designed something. *Refuted* means the premise is false.

Area files: `01-prd-adr-review/` (P-ids), `02-reviews-guardrails/` (RP- and GR-ids), `03-cookbooks-skills/` (C03-ids),
`04-telegram-layers/` (TL-ids).

## 1. Verdict on the design

The design is sound where it matters. The core guarantees (plans as data, deterministic compilation, pre-registration
locked at the plan gate, at-most-once external writes, no raw rows in prompts beyond policy, one LLM facade, only
`sandboxd` talking to Docker) are stated, tested and mostly enforced by structure rather than by prompt text. The
verifier refuted or trimmed most claims of "silent" failures: `sandboxd` names its refusals, `check_call` refuses
ungranted tools whatever the model read, the request text is scanned for injection, and `PreregSpec` already locks
arbitrary values. The real weaknesses are of three kinds. First, a few guarantees are stated more strongly than they
are enforced: an L3 approval does not yet bind the exact arguments written (accepted limit L-66, narrowed by M4b-D14,
closure scheduled for the first L3 tool); the orchestrator database role holds `GRANT ALL` on append-only history
tables; forwarded Telegram messages become the owner's request. Second, process debt: findings are scattered across
notes, the verifier step that caught the worst bugs is not a workflow phase, security review of prompt-side packages
is optional, and most delegated decisions remain "owner review open". Third, product gaps a DS team feels: no route
from exploring data to a pre-registered study, no reasoning cookbook for "what to study next", no metric-change
diagnosis, no notification policy, no backup before M10, and a CI that runs only ruff and pytest. None of these needs a
redesign. Almost all land in M6-M10, whose contracts are not drafted yet, so they are cheap to adopt now.

## 2. Confirmed and partly-confirmed proposals, ranked

Ranked by the verifier's adjusted severity, then by cost to adopt. Cost: **low** = docs, tests, process or workflow
files only; **mid** = new code in an undrafted milestone; **high** = frozen-contract amendment, ADR, or engine work.
Duplicates across areas are merged into one row and both ids are given.

### High severity

| # | Ids | Proposal | Area file | Verdict | ADR | Milestone | Cost |
|---|-----|----------|-----------|---------|-----|-----------|------|
| 1 | RP-2 | Add a verifier phase to `build-milestone`: after each fix round a fresh agent (in a writable scratch worktree, not read-only as drafted) checks the test fails on pre-fix files and passes after; three hand mutations must turn tests red on guarantee-carrying modules; last thing cut under budget. | 02/review-plan.md §4 | confirmed, high | no | M6 workflow (can start with M4b fixes) | low |
| 2 | P1 + GR-3 | Bind an L3 approval to the bytes it approves: the approval covers a canonical digest of the validated arguments; a retry whose arguments differ re-opens the gate (or fails the attempt; open question). M4b-D14 already narrowed the hole from "any byte" to semantic value changes; M4b §13.1 schedules the remaining binding for 11-13 and the first L3 tool. No L3 tool is implemented yet (registry declarations only), so this is latent, not live. | 01/DRAFT-B, 02/guardrails.md A1 | P1 confirmed high; GR-3 partly medium | yes, if D17 is read as "one approval, one payload"; M4b §13.1 already names this condition | first L3 tool / `vault.ingest` consumer (M6), through the M4b §13.1 follow-up | high |
| 3 | C03-01 + P13 (FR-16) | Insight identification cookbook and `research.insight` pack: turn exploratory results into candidate claims screened for multiplicity, Simpson's paradox, regression to the mean and practical size, then graded and handed to pre-registration. The owner asked for this by name. The draft does not load (param types, `map` without agent, `$item` root), and its check families (`insight.*`) sit outside CONSENSUS D7's list; rename into `stat.*`/`report.*`. | 03/drafts/cookbooks/research/insight_identification.md; 03/drafts/skills/research.insight/ | partly, high | no, if checks are renamed into existing families; otherwise a note against D7 | M9a (PRD text now) | high (re-author) |
| 4 | C03-02 + P13 (FR-17) | Research-direction development cookbook: vague question to typed sub-questions, falsifiable hypotheses, feasibility, ordinal priority from value-of-information inputs, stop rules. Owner asked for it. The `knowledge` kind is usable now (M3a), so no M6 wait is needed; a fan-out per leaf is forbidden by M3a-D33. Draft does not load (desk, kinds, tools form, YAML). | 03/drafts/cookbooks/research/direction_development.md; 03/drafts/skills/research.framing/ | partly, high | no | M9a (PRD text now) | high (re-author) |

### Medium severity

| # | Ids | Proposal | Area file | Verdict | ADR | Milestone | Cost |
|---|-----|----------|-----------|---------|-----|-----------|------|
| 5 | RP-6 | Flaky-test register: ledger rows with test id, measured n/N, suspected cause, one-milestone deadline; no silent CI re-runs; flaky on a guarantee module counts as major. B-50 (fork memo) is still open. | 02/review-plan.md | confirmed | no | now | low |
| 6 | RP-4 | Security lens mandatory for prompt-side backend packages (`engine/runtime.py`, `protocol.py`, `tools/`, `policy/`, `llm.py`, `gateway/`): `dsa-security-auditor` reviews in addition to the kind's reviewer. Workflow file only. | 02/review-plan.md | confirmed | no | M5 build (workflow change, touches no frozen contract) | low |
| 7 | RP-3 | Wiring and crash-safety sweep across every guarantee-carrying module a milestone touched, run before the live acceptance table, with a record in `docs/reviews/`. M4b §9's invariant test already covers the B-48 class. | 02/review-plan.md | confirmed | no | from M4b's acceptance on | low |
| 8 | RP-1 + GR-11 | Global findings ledger (`docs/reviews/LEDGER.md`, F-ids, states, closure = test seen red then green) and a refreshed guarantee-to-test map. The TRD already has an NFR traceability table (`docs/TRD.md:1394`) that names three tests which do not exist; refresh it rather than add a parallel file. Note: Close also commits on a red suite (`build-milestone.js:244-250`), which the proposal missed. Correction: the B-46/B-20 collision is in L-69, not L-70. | 02/review-plan.md §3 | partly | no | seed now; workflow rule M6 | low |
| 9 | GR-6 | History tables cannot be rewritten: `0004_roles_grants.sql:19-25` grants ALL (UPDATE, DELETE, TRUNCATE) on every core table to `dsa_orchestrator`. No code updates `core.events` or `core.ledger`, so `REVOKE UPDATE, DELETE, TRUNCATE` on those two is cheap. `core.journal` is legitimately updated by the frozen reconciler, so it gets no blanket rule. | 02/guardrails.md A7 | confirmed (worse than stated) | no | M6 migration | low |
| 10 | P4 + GR-9 + GR-8 | CI hardening: `uv sync --locked`, `uv audit` (exists in uv 0.11.21; `pip-audit` over `uv.lock` is unverified), gitleaks over history, image scan before any kernel digest is recorded, ruff `S` rules, and an AST import-boundary test (provider SDKs only under `engines/drivers/`; `docker.sock`/UDS references only under `sandboxd/`, with `health/doctor.py` and `cli_images.py` subprocess calls as named exemptions). The "only sandboxd imports docker" lint as drafted guards nothing: no module imports a Docker SDK. Also update `tests/infra/test_ci_static.py:35-40`. | 01/review.md §4; 02/guardrails.md B3 | confirmed | no | M6 | low |
| 11 | P3 | Backup before M10: nightly `pg_dump -Fc` plus append-only copy of new CAS blobs, 14 kept, `/status` warns past 36 h, restore drill before v1.0. PRD NFR-10. Caveat: the A: drive is one SMR HDD, itself not redundant. | 01/prd-addendum.md | confirmed | no | M6 or M7 minimal job; M10 drill | mid |
| 12 | GR-4 | Global pause switch `platform.paused` (reason, who, when): `/pause`, `/resume`, panel action; read by the command pump, driver, outbox consumer, `sandboxd`, egress grants. Carry it through the existing `set_setting` kind (a new command kind needs a migration because of the CHECK). `docker compose stop` is the working stop today. | 02/guardrails.md A2 | confirmed | no | M6 | mid |
| 13 | P6 + GR-1 | Hermetic injection-to-side-effect suite in `tests/security/injection/`: planted text in cells, column names, READMEs, fetched pages, vault chunks; assert no command, outbox or egress row without a gate. M5a already plans `test_runtime_m5_injection.py` and scans judge DataParts, so the gap is the cross-channel assertion, not the pattern list. Land in M6 beside light web, not M5 (frozen). | 01/prd-addendum.md NFR-4; 02/guardrails.md A3 | partly | no | M6 (live part stays M10-2) | mid |
| 14 | GR-2 | Prompt-entry architecture test: a registry of prompt-content builders and an AST test that each passes through `DataPolicyFilter` or is allow-listed as data-free. The filter is applied at four separate sites in `runtime.py`. M5a §7.1 already defines a per-source filter table; `runtime.py` is M5-R's, so this lands in M6. | 02/guardrails.md A5 | partly | no | M6 | mid |
| 15 | P5 + TL-02 | Forwarded and `via_bot` messages are never requests. Today any non-reply text becomes `start_run` (`handlers.py:335-342`) and a forwarded caption becomes `Ingest.caption` (`:412-415`); nothing reads `forward_origin`. Keep forwarded content as material and ask the owner what to do. Cost is higher than drafted: the frozen `Ingest(source="telegram")` validator requires a file and `tg_file_unique_id`, so a new source value is needed, and "reply to a stored file to start a run" is M4b-D15's deferred flow. Only intake's classifier is unscanned; the request DataPart is scanned (M5a §7.1). | 01/prd-addendum.md FR-8; 04/proposals.md TL-02 | P5 confirmed medium; TL-02 partly low | no | M6 gateway follow-up (M4b addition for the source value) | mid |
| 16 | P2 | Data-policy ADR: keep three project values (`cloud_ok`, `redacted`, `local_only`); add provider attributes (locality, retrieval locality, trains on prompts, retention days, as-of) and project flags; one channel table (model calls, LAN hosts, Noetrix, L2 tools, kernel egress, L3 writes, vault ingest, cards, journal) with a test per cell. Corrections from the verifier: M3-4c already schedules "redacted or strict refuses a training provider" before M4-7 merges; M4a-D12 already reads L-50 as "nothing leaves the PC" for `local_only`; DRAFT-A widens frozen V016 and loosens the `local_only` card rule without saying so. | 01/DRAFT-A-data-policy-v2.md | partly | yes | M6 (freeze M6's knowledge contract against the table) | high |
| 17 | P7 | Fork of a locked confirmatory plan: record `prereg_parent_digest`; a post-lock change to pre-registration labels the result exploratory unless the owner acknowledges a deviation at the fork gate, and the report discloses the diff. DRAFT-C as written breaks frozen V021 (`$prereg` outside a confirmatory step fails compile), so label at plan or report level instead. `fork.py` has no owning contract (moved from M3 to "the M5 window", never picked up). | 01/DRAFT-C-forks-after-the-lock.md | partly | yes | M6 (M7 console fork screen reads the label) | high |
| 18 | P10 + GR-12 | Owner-review debt: 89 rows end "open"; guarantee-level rows (L-41, L-64, L-66) share a queue with pin choices. Tier A (guarantee, security, money, ADR, frozen-behaviour amendment) listed in its own live table; tier B batched into a weekly digest card. Do not make tier-A review block sign-off without asking: that cuts against the owner's delegation (`DECISIONS.md:3-4`). The digest card needs a new tracked-card kind (`read_tracked_card` resolves only gate and question). | 01/DRAFT-D-owner-review-tiers.md | P10 confirmed medium; GR-12 partly low | process rule, draft framed as ADR; owner decision on blocking | now (format); digest card M6 | low |
| 19 | TL-05 + P12 (FR-7) | Notification policy: `importance` field on `TgSend`/`TgEdit`/`TgDocument` (additive); consumer maps importance x settings to `disable_notification`; quiet window that never defers L4 confirms or deadline gates; daily digest in M8. `set_setting` has a kind but no handler yet, so M7 must build it. Health DMs bypass the outbox today. | 04/proposals.md TL-05; 01/prd-addendum.md FR-7 | confirmed | no | M7 (digest M8) | mid |
| 20 | TL-01 | Gate cards you can act on in one glance: decision-first layout, immediate keyboard edit to an "Applying..." row, `show_alert` two-tap for `confirm_l4`, `ForceReply` placeholder after Edit. The gate card text is frozen (M3b §10, golden `gate_card.v1.json`), so this is an M7 contract amendment. Missing: recovery when the pump refuses the command (card stuck on "Applying..."). Double-tap safety comes from the pump's `already` result, not the dedupe key; L-70 recorded the double tap as a passed test. | 04/proposals.md TL-01 | partly | recorded amendment (not "no ADR" as drafted) | M7 | high |
| 21 | TL-03 | Problem cards with a fixed grammar (what failed, why, what the system did, what you can do) and a Retry button. `problem_card` is frozen in M2a §8.5, so add a new builder beside it or record an amendment. `retry_step` has a kind but no handler, owner or semantics (Q6). | 04/proposals.md TL-03 | partly | recorded amendment | M7 (engine WP for `retry_step`) | high |
| 22 | TL-11 | Voice notes: transcribe locally by default (new engines role `speech.transcribe`, a faster-whisper image), show a confirm card (Run this / Edit / Discard); no run starts on an unconfirmed transcript. `llm.complete` takes text only, so driver work is needed. M9-8 already plans transcription through an engines role. | 04/proposals.md TL-11 | confirmed | yes (role catalogue) | M9-8 amended | high |
| 23 | C03-03 | Metric-change diagnosis cookbook (`bi.metric_change_diagnosis`): screen pipeline suspects first, decompose a two-period change exactly over slices or into rate and mix terms (Kitagawa maths verified correct), size it against history, forbid causal wording. Draft faults: pack `eda.data_quality` not in the planned list (V010), desk `analyst.eda` vs catalogue `analyst.bi`, `diag.*` checks outside D7 families, cross-pack check reuse forbidden outside `skills/_shared`. | 03/drafts/cookbooks/bi/metric_change_diagnosis.md; 03/drafts/skills/bi.metrics/ | partly | no, if checks are renamed | M9b | high (re-author) |
| 24 | C03-10 | Methodologist ruling on the nine conventions in `catalogue-gaps.md §4` before any of the four cookbooks is marked stable, plus the five faults the verifier added (blocking `practical_threshold_stated` on a legitimate grade-C result; screens bound once not per candidate; the `max_candidates` cap shrinks the multiplicity family; RTM expected change ignores the population shift; a new slice's contribution lands in "rate"). The claim "no joint spec-curve test without randomisation" overstates Simonsohn et al. 2020. | 03/catalogue-gaps.md §4 | partly | no | M9a, before stable | low |
| 25 | P13 (FR-16/17/18 PRD text) | PRD requirements for the exploratory-to-confirmatory loop, a research-direction cookbook, a robustness step and a null-result deliverable. Fix before adopting: FR-16 must require the holdout to be sealed before exploration (a split ledger), not just a different fingerprint; FR-18's curve varies alternatives and is labelled secondary; FR-17's "information gain" is really value of information (EVSI). | 01/prd-addendum.md §C | confirmed | no | PRD now; cookbooks M9 | low |

### Low severity

| # | Ids | Proposal | Area file | Verdict | ADR | Milestone | Cost |
|---|-----|----------|-----------|---------|-----|-----------|------|
| 26 | GR-15 | Deny `docker compose down -v`, `docker volume rm`, `docker system prune` in `.claude/settings.json` (belt and braces with L-77's external volume). | 02/guardrails.md | confirmed | no | now | low |
| 27 | GR-14 | PreToolUse hook rejecting `find /`, `grep -r /`, `rg` over drive roots. Drop the conftest half: asserting `tempfile.gettempdir()` under a Windows path breaks Linux CI and containers. | 02/guardrails.md | partly | no | now (hook only) | low |
| 28 | RP-5 | Write `M<n>-review.md` in the M0 table format even for a one-reviewer pass, signed by the reviewer. The README does not promise this; it only says the review workflow writes it. | 02/review-plan.md §2.1 | partly | no | now | low |
| 29 | P11 | PRD FR-3 rewritten: hash and type-check at ingest; in-kernel PII scan before any step reads content; unreadable types marked unscanned and never enter a prompt. No cookbook reads PDFs or images yet, so no exposure today. | 01/prd-addendum.md | confirmed | no | PRD text now; scan step with the first PDF/image cookbook (M6/M9) | low |
| 30 | P14 | PRD §8 "first measured at" column with per-release minimums (v0.2: T1 goldens + trap 15; v0.3: trap subset >= 90 % hermetic, pass@1 on ten workflow tasks with an interval). | 01/prd-addendum.md | confirmed | no | PRD now; M5-8 scope note | low |
| 31 | P15 | Known document drift list for the docs-keeper at M5 close: SPEC §4/§6 report gate wording vs M5a; EVALUATION traps 6 and 8 vs C012; TELEGRAM_PC_LINK §7 and FR-3 vs M4b-D15; NFR-5/FR-72 vs L-50. The SPEC report-gate wording needs the owner's eye (L-36). | 01/review.md | confirmed | no | M5 close | low |
| 32 | P9 | PRD §11 risk register (risk, trigger, impact, mitigation, owner, review date) from `prd-addendum.md §D`. SCHEDULE.md already has a Risks section; merge rather than duplicate. Drop or ADR the "confirm_l4 needs a fresh Mini App session" clause: it changes D17's L4 flow. | 01/prd-addendum.md §D | partly | only for the confirm_l4 clause | now (docs); M10-4 runbook | low |
| 33 | P8 | OOM retry wording: SPEC §13, D5 and TRD 1016 promise a larger-profile retry the 16 GB host cannot give. `sandboxd` already refuses with `409 profile_exceeds_budget` and M4b-D8 surfaces it as a named tool error, so the "silent queue" claim is wrong. What remains: docs fix, optional `max_admissible_profile` health field, card wording. | 01/DRAFT-E-oom-ladder-admissible.md | partly | only if D5's wording is changed | SPEC/TRD text now; health field M6; card M9-3 | low |
| 34 | TL-04 | Degradation banners as "sentence (code)" from a fixed text table; unknown prefix shows the code alone. Merge with M5-12's T2 banner table rather than a second table; the T1 banner line is frozen in M4b §8, so record an amendment. | 04/proposals.md TL-04 | confirmed | recorded amendment | M7 (or M5-12 if the lead folds it in) | low |
| 35 | TL-15 | Bot API drift policy: PTB 22.8 = Bot API 10.0 (verified in the venv, `constants.py:187`); Telegram is at 10.4. One guarded wrapper per gap in `gateway/botapi.py` with a 10.0 fallback. `Bot.do_api_request` exists. TRD 1418 says 10.3; update. | 04/proposals.md TL-15 | confirmed | no | M7-7 | low |
| 36 | TL-08 + P12 (ack) | Reactions as acknowledgement: bot sets an emoji on the accepted message and at the terminal state (`set_message_reaction` exists in PTB 22.8). Owner reactions never decide anything. Whether a bot gets `message_reaction` updates in a private chat is open (Q1); a live spike answers it. | 04/proposals.md TL-08 | confirmed | no | M7 (bot to owner); M9 spike | low |
| 37 | GR-13 | `scripts/live_up.py` refusing a dirty tree or HEAD mismatch and tagging the image with the commit (L-70's rule is prose only; compose uses `pull_policy: build`). | 02/guardrails.md | confirmed | no | M10-4, earlier if cheap | low |
| 38 | GR-10 | Frozen-file sha-pin test. Low value: the reconciler freeze ends 11-13. Keep as a general mechanism for future frozen files. | 02/guardrails.md | confirmed | no | optional | low |
| 39 | RP-7 | Periodic test-quality sweep: seeded 10 % sample plus every fix test, each checked by revert or one mutation; generalise `test_suite_shape`. | 02/review-plan.md | confirmed | no | M6, every two milestones | low |
| 40 | RP-8 | Dead-code lens; ruling on `prototypes/` in pytest testpaths (bakeoff and sse_tunnel still collected, imported by nothing). | 02/review-plan.md | confirmed | no | M6 | low |
| 41 | P16 | NFR-12: one unattended-reboot acceptance row before v1.0 (run resumed, gate re-posted, back-online card, time to healthy); add the back-online card to FR-60's family. ADR-0002 is deferred; L-49 added Docker Desktop to startup. | 01/prd-addendum.md | confirmed | no | M8/M10 | low |
| 42 | P18 | PRD G7 note: portability holds for the platform; sandbox host requirements are re-derived per engine at the Stage-2 rehearsal. | 01/review.md | confirmed | no | M10-5 | low |
| 43 | TL-14 | Do not adopt inline mode; record the decision. The access handler already drops chat-less updates. | 04/proposals.md TL-14 | confirmed | no | record now | low |
| 44 | TL-16 | Widgets (10.4) and rich messages (10.1): watch, do not adopt; PTB 22.8 lacks both. Note in M7's "later" list. | 04/proposals.md TL-16 | confirmed | no | later | low |
| 45 | C03-06 | Cookbook `area` is a free string; add an area table to COOKBOOKS §2 and a lint or enum; decide `research.*` vs `reason.*` (Q1). | 03/catalogue-gaps.md | confirmed | no | M6-M10 | low |
| 46 | C03-09 | `cookbook-factory` Prove phase: check each `out.*` a step consumes is named in the body; `dsa cookbook compile/test` do not exist yet (only `cli_plan.py`). | 03/catalogue-gaps.md | confirmed | no | M6-M10 | low |
| 47 | C03-05 | Three further catalogue ids specified, not drafted: `stats.analysis_review`, `ml.anomaly_detection_tabular`, `mlops.retrain_decision`. Partial coverage exists (`fe.leakage_audit`, `ml.model_evaluation_report`, `mlops.handoff`). | 03/catalogue-gaps.md §1.5-1.7 | partly | no | M9c | low |
| 48 | TL-13 + P12 (FR-6, note part) | Steering notes: a reply to a progress card becomes a `run_note` command and a `run.note` event, reaching the planner only at a replan as a DataPart. Needs a data-policy rule for a new `owner_note` source, or it renders as withheld (M5a §7.1). `read_tracked_card` must be widened beyond gate/question. | 04/proposals.md TL-13; 01/prd-addendum.md FR-6 | confirmed | no | M9 | mid |
| 49 | P12 (FR-6, fork part) | Continuity by reply: "redo with alpha 0.01" on a result card opens a fork gate. This revisits CONSENSUS §4 (which turned "time travel by reply" into a button) and depends on unowned `fork.py`. Its "T0 with computed answers" stretches SPEC's T0 row. | 01/prd-addendum.md FR-6 | partly | note against CONSENSUS §4 | M7 at the earliest, after P7 and a `fork.py` owner | high |
| 50 | TL-10 | Conversational control: intake adds a "control" outcome that yields a proposal card with the exact command button. Sound principle (model proposes, owner taps). Gaps: intake runs inside a run that already exists; the `run` callback namespace has only cancel/stop/continue; a fifth outcome changes FR-1 and the intake charter. | 04/proposals.md TL-10 | partly | contract amendment | M7 | high |
| 51 | TL-06 | Figure albums (`tg.media_group`, 2-10 items) and captions with alias, sha prefix, cell and run tag. M4b §8 froze one document per row; the publisher is M5's. Trace already survives through the CAS; this is convenience. | 04/proposals.md TL-06 | partly | recorded amendment | M7 | mid |
| 52 | TL-12 | Mini App hand-off: `downloadFile` (8.0) with a 60 s single-use signed URL, CloudStorage for the theme pin only, named app with `startapp` links, card/console parity rule, QA line for the 10.2 origin hardening. The token sits in a URL query: keep it out of api and tunnel logs; the route breaks TRD's "Bearer only" rule, which needs a TRD edit. | 04/proposals.md TL-12 | partly | no | M7 | mid |
| 53 | GR-7 | `owner_asks` budget kind (cap on owner attention). Overstated: `llm_calls` and `MAX_FIX_ROUNDS` already bound asks. `on_exhausted=ask_owner` would loop. M2b added event kinds, not a budget kind. | 02/guardrails.md | partly | no | M6, if at all | mid |
| 54 | GR-5 | Owner-facing output scan on cards and reports. Smaller than stated: cards are plain text with previews off, and M5a's `sanitize()` drops external hrefs. What remains is visible URL text and instruction-to-owner phrasing. | 02/guardrails.md A4 | partly | no | M7 (not M5, frozen) | mid |
| 55 | TL-09 | Streaming T0 answers with `send_message_draft` (exists in PTB 22.8). Blocked: `ds_agents.llm` streams nothing, so the facade must change. Risk: pattern scrubbing on a growing prefix can show the start of a secret. | 04/proposals.md TL-09 | partly | no | M8/M9 | high |
| 56 | TL-07 | Topic per project in the private chat (Bot API 9.4; `create_forum_topic` accepts a private chat). `has_topics_enabled` is the bot's flag from `getMe`, set in BotFather. CONSENSUS §1 named this a later option; its reason for rejecting topics (traces belong in the console) still applies. | 04/proposals.md TL-07 | partly | no | M9 | mid |
| 57 | P17 | Purge project (L4): remove blobs referenced only by the project, redact journal bodies to digests, delete the published folder. Redacting journal bodies amends ADR-0001's immutable journal and affects replay. | 01/review.md | partly | yes | M10 | high |
| 58 | C03-04 | Robustness check cookbook (pre-registered specification curve). Method-specific robustness already exists in planned causal, Bayesian and missing-data cookbooks. The draft chooses specifications after seeing the primary result; two table rows are unreachable from the cookbook's enums; `prereg.deviate` is granted by the compiler, not the author. Use `PreregSpec`'s existing locked fields (see refuted C03-08). | 03/drafts/cookbooks/stats/robustness_check.md; 03/drafts/skills/stats.robustness/ | partly | no | M9b, after redesign | high (re-author) |
| 59 | C03-07 | `$item` reference root and per-item `tables.evaluate` for `map` steps. Mostly overstated: `knowledge` and `map` are defined in M3a with fixtures. The real ask (per-item fan-out) reverses frozen M3a-D33. | 03/catalogue-gaps.md | partly | yes, if fan-out is wanted | M6-M10 | high |

## 3. Refuted proposals and claims (do not re-raise)

One proposal was refuted outright. Several partly-confirmed proposals carried a false premise; those premises are
listed so they are not raised again.

- **C03-08 refuted.** "`PreregSpec` cannot lock an artifact." It can. `PreregSpec` has `extra="allow"`
  (`src/ds_agents/plan/cookbooks.py:158-159`), the IR has `Preregistration.locked` (`plan/ir.py:379`), the compiler fills it
  (`compiler.py:1117`), `cookbooks/ts/forecast_univariate.md` already locks a late `$steps` value, and `stat.prereg_followed`
  compares every locked path (M5a lines 388, 411-414). No schema change is needed.
- **P8's "silent queue".** `sandboxd` refuses an over-budget profile with `409 profile_exceeds_budget` and the budget detail
  (`sandboxd/app.py:613`; M4a acceptance A4); M4b-D8 surfaces it as a named tool error. Only the SPEC/D5/TRD wording is stale.
- **GR-3's "any byte" limit.** Frozen M4b-D14 already narrowed the write identity to `{tool, nfc(validated args)}`, and
  M4b §13.1 schedules the remaining binding with an ADR condition.
- **P4/GR-9's "only sandboxd imports docker" lint.** No module imports a Docker SDK; `sandboxd` uses httpx over the UDS socket.
- **GR-11's parallel GUARANTEES.md.** `docs/TRD.md:1394` already has an NFR traceability table; it is stale, not missing.
- **GR-6's open question OQ-2.** Answerable from the repo: `0004_roles_grants.sql:19-25` grants ALL to the orchestrator.
- **GR-7's "at no ledger cost".** Each `ask_owner` costs a model turn bounded by `llm_calls` and `MAX_FIX_ROUNDS`.
- **TL-02's "INJECTION_PATTERNS only runs on data parts, not the request".** M5a §7.1 scans the `request` source; only intake's
  classifier is unscanned.
- **TL-01's dedupe-key safety and "double taps seen live".** Safety comes from the pump's `already` result
  (`engine/gates.py:650-651`); L-70 recorded the double tap as a passed test, and B-49 was fixed by M4b-D17.
- **TL-07's `has_topics_enabled` as the owner's flag.** It is the bot's flag, returned only by `getMe` (PTB `_user.py:123`).
- **TL-09's open question Q2.** `ds_agents.llm.complete/acomplete` return `LLMResult` and stream nothing.
- **C03-07's "`knowledge` has no fields, `map` has no exemplar".** Both are defined in M3a §2.4 with compile fixtures
  (`tests/fixtures/cookbooks/compile/cookbooks/ts/forecast_univariate.md:44`, `.../ml/tabular_classification.md:64`).
- **C03-01's "adoptable with no re-authoring".** None of the four cookbook drafts loads with the live loader.
- **P2/DRAFT-A's "the lead read L-50 narrowly".** The narrow reading concerns only which projects F-08 'B' applies to;
  M4a-D12 already enforces "nothing leaves the PC" for `local_only`, and M3-4c is scheduled before M4-7 merges.
- **P1/DRAFT-B's "data_engineer holds dashboard.publish/vault.ingest".** Neither TRD 1246 nor M5a 246 says so.
- **P6's "no adversarial suite behind the pattern list".** M5-R owns `tests/engine/test_runtime_m5_injection.py`.
- **RP-5's "README promises a record per milestone".** It says the review workflow writes one; the workflow has not run since M0.
- **GR-14's conftest half.** Hardcoding a Windows temp path breaks Linux CI and containers.

## 4. Drafts produced and what each still needs

### 01-prd-adr-review

| Draft | Content | Needs before adoption |
|-------|---------|-----------------------|
| `review.md` | 18 findings P1-P18 with evidence | Severity of P5 reconciled (text says medium-high, JSON high). Otherwise a reference, not an adoption item. |
| `prd-addendum.md` | New FR/NFR text for FR-3, FR-6, FR-7, FR-8, FR-9, FR-13, FR-16, FR-17, FR-18, FR-24, FR-25, FR-26, NFR-4, NFR-10, NFR-11, NFR-12, §8 column, §11 risk register | Renumber FR-24 (already "GPU sandbox profile" in the PRD). Move the approve_l3 clause off FR-13 (plan gate) into FR-25. FR-16: require a sealed holdout (split ledger) before exploration. FR-18: label the curve secondary; fix the tautological acceptance. FR-17: say "value of information", not "information gain". FR-6: state that it revisits CONSENSUS §4 and needs a `fork.py` owner; drop the T0 computed-answer line or amend SPEC. FR-7: the inbox notices carry file identity a reaction cannot carry; keep them. NFR-11: replace "pip-audit over uv.lock" with `uv audit` or an exported requirements file. Lead's edit pass, then docs-keeper. |
| `DRAFT-A-data-policy-v2.md` | Provider attributes, project flags, channel table | Owner decision on F-08 scope and on "strict" as a project setting vs provider attribute. Remove the claim about the lead's reading of L-50. Cite M3-4c. Flag that it widens frozen V016 (any provider with `retention_days > 0`) and loosens the `local_only` card rule; either keep current behaviour or state the change. Then `adr-panel`. |
| `DRAFT-B-l3-approval-binds-bytes.md` | Canonical args digest in the approval; mismatch re-gates | Rebase on M4b-D14 and M4b §13.1 (the write identity already uses `nfc(validated args)`). Fix the role claim (TRD 1246). Owner choice: re-gate or fail the attempt on a mismatch. Decide whether D17 already means one exact payload (defect fix) or not (ADR). |
| `DRAFT-C-forks-after-the-lock.md` | `prereg_parent_digest`, exploratory relabel, disclosure | Redesign rule 2: labelling at plan or report level, since `confirmatory:false` on `$prereg` readers fails frozen V021. Name a `fork.py` owner. Then `adr-panel`. |
| `DRAFT-D-owner-review-tiers.md` | Tier A/B, digest card, cap of ten | Ask the owner whether tier-A review may block a sign-off (delegation at `DECISIONS.md:3-4`). Drop "ok by silence". The digest card needs a new tracked-card kind. |
| `DRAFT-E-oom-ladder-admissible.md` | `max_admissible_profile`, named degradation | Rewrite the premise: the refusal is already named. Keep the health field and card wording; drop the "silent" claim. ADR only if D5's wording changes. |

### 02-reviews-guardrails

| Draft | Content | Needs before adoption |
|-------|---------|-----------------------|
| `review-plan.md` | Ledger, verifier phase, sweeps, security lens, flaky register, records | Fix L-69/L-70 cite. Verifier gets a writable scratch worktree. Note that Close also commits on a red suite. Add RP-9 (reviewer signs) to the proposal list. Architect confirms the guarantee-carrying module list against CONSENSUS. Decide ledger format (Markdown vs JSONL). |
| `guardrails.md` | GR-1..GR-15 with evidence | Fix: `actions/checkout@v4` is a tag, not a commit pin; L-01 delegates merges to the lead; orchestrator grants are at `0004:19-25`; `test_cards.py:322` is not the scrub evidence (`cards.py:7, 168, 236, 250` is). Move GR-1, GR-2, GR-5 from M5 to M6 or write the dated M5 amendment. Cite M4b-D14 in A1. Replace the docker-import lint with a `docker.sock`/UDS reference check plus subprocess exemptions. |

### 03-cookbooks-skills

| Draft | Content | Needs before adoption |
|-------|---------|-----------------------|
| `README.md`, `catalogue-gaps.md`, `validation-log.md` | Gap ranking, seven specs, nine methodologist items | Fix catalogue line cites (459/460/483/491/503-504 are all off). Add the verifier's five methodology faults to §4. Decide `research.*` vs `reason.*` (Q1). |
| `drafts/cookbooks/research/insight_identification.md` + `drafts/skills/research.insight/` (tables, 4 screens, 20 tests, rubric, memo, 3 goldens) | Reasoning pattern: results to graded candidate insights | Re-author to load: param types (`artifact_ref`, `list[artifact_ref]`), requires kind `artifact.set`, `map` steps need `agent`, no `$item` root. Replace per-item `map` fan-out (forbidden by M3a-D33) with one agent attempt. Rename `insight.*` checks into `stat.*`/`report.*`. Fix: blocking `practical_threshold_stated`, per-candidate screen bindings, `max_candidates` cap vs multiplicity family, RTM population shift, `thresholds` gate default type. Methodologist review (C03-10). Run `dsa plan compile` once the cookbook CLI exists. Artifact schemas (`insight_candidates.v1` etc.) do not exist. |
| `drafts/cookbooks/research/direction_development.md` + `drafts/skills/research.framing/` additions (2 tables, 4 checks, 12 tests, rubric, brief, 2 goldens) | Reasoning pattern: vague question to typed, prioritised research directions | Re-author to load: YAML error at line 119, desk `planner` fails the `<agent>.<desk>` pattern, kinds `catalog.json`/`evidence_bundle.json` invalid, tools must be plain names (make ARGUS a separate `knowledge` step with `when`, as the fixture does), `map` steps need `agent`. `web.search`/`web.fetch` are L2 against `side_effect_max` L1 (V006). `decision_exists` is not a field of the elicit gate. Methodologist review. |
| `drafts/cookbooks/bi/metric_change_diagnosis.md` + `drafts/skills/bi.metrics/` additions (1 table, decomposition module, 9 tests, rubric, memo, 2 goldens) | Pipeline screen, exact slice and rate/mix decomposition, size vs history | Re-author: param type `date_range` invalid; pack `eda.data_quality` not planned (V010); desk `analyst.bi`; `diag.*` into existing families; Simpson screen via `skills/_shared`, not cross-pack import; zero-base slice attribution; seasonality in the noise estimate. Methodologist review. |
| `drafts/cookbooks/stats/robustness_check.md` + `drafts/skills/stats.robustness/` (1 table, lock module, 11 tests, rubric, appendix, 2 goldens) | Pre-registered specification curve | Redesign: choose specifications before reading `primary_result`; lock the spec list through `PreregSpec`'s existing locked fields; remove the authored `prereg.deviate` grant; fix `$params.<name>.<path>` (L008) and the string-valued `clustered` expression; make the `causal_*` table rows reachable or remove them; param type `object` invalid. Relabel "no joint test without randomisation" as a conservative choice. Methodologist review. |

The 52 pack tests and all six decision tables pass with the live `skills/_shared/decision_table.py`. The spot-checked
literature citations are correct. None of the goldens' generators exists.

### 04-telegram-layers

| Draft | Content | Needs before adoption |
|-------|---------|-----------------------|
| `proposals.md` | TL-01..TL-16 with Bot API facts (10.1-10.4 dates verified against the changelog; PTB 22.8 methods verified in the venv) | Header says "Fable 5.1"; the request names 5.2. Fix line cites (`cards.py:300`, `:322-328`; `outbox_consumer.py` dispatch; UX brief `:27-28`, `:241`). Mark TL-01, TL-03, TL-04, TL-06 as frozen-contract amendments. Rewrite the L-70/B-49 paragraph. Fix the `has_topics_enabled` and `set_setting` claims. Add the log-redaction rule to TL-12 and the prefix-scrub risk to TL-09. Answer Q2 from `llm.py` (no streaming). |

## 5. Suggested adoption order

The rule: nothing below changes a frozen M4 or M5 contract except what those contracts already schedule. Everything
else waits for the M6-M10 contracts, which are not drafted yet.

**Step 0, now, docs and process only (no frozen file, no code in `src/`).**
Flaky register and findings ledger seed (RP-6, RP-1, RP-5); refresh the TRD traceability table (GR-11); settings denies
and the root-search hook (GR-15, GR-14 hook half); verifier phase and mandatory security lens in `build-milestone.js`
(RP-2, RP-4), so M4b's remaining fixes and the M5 build get them; tier A/B format in `DECISIONS.md` and the owner
question on blocking (P10); PRD text with the corrections above: FR-3 (P11), §8 column (P14), §11 risk register without the
confirm_l4 clause (P9, merged with SCHEDULE's risks), FR-16/17/18 after the methodology fixes (P13), G7 note (P18), NFR-10
and NFR-11 wording (P3, P4); SPEC/TRD wording for the OOM retry (P8) and Bot API version (TL-15); record the inline-mode
decision (TL-14). Docs-keeper drift list at M5 close (P15).

**Step 1, during M4b and the M5 build, only what is already scheduled.**
The wiring sweep before M4b's live table (RP-3). The L3 argument binding through M4b §13.1's own follow-up on 11-13
(P1/GR-3), with `adr-panel` if D17 is read as changing; DRAFT-B rebased on M4b-D14 is the input. Nothing else enters
M4a/M4b/M5a/M5b. GR-1, GR-2, GR-5 and the forwarded-message fix wait for M6, however tempting.

**Step 2, M6 contract drafting (the cheapest window; the knowledge contract is written here).**
Data-policy ADR and channel table, frozen into M6's knowledge contract (P2, DRAFT-A after its fixes). Fork rule ADR and a
`fork.py` owner (P7, DRAFT-C redesigned). Forwarded messages never requests, with the new `Ingest` source value (P5/TL-02).
Hermetic injection-to-side-effect suite beside light web (P6/GR-1). Prompt-entry architecture test (GR-2). Pause switch via
`set_setting` (GR-4). `REVOKE` on `core.events` and `core.ledger` (GR-6). CI: `--locked`, `uv audit`, gitleaks, image scan,
ruff S, import-boundary test (P4/GR-9/GR-8). Minimal backup job (P3). Digest card for tier-B reviews (P10). Define the
cookbook area table and decide `research.*` vs `reason.*`, and whether per-item `map` evaluation is wanted (C03-06,
C03-07; the latter is an M3a-D33 reversal and needs an ADR if taken). Test-quality sweep and `prototypes/` ruling (RP-7,
RP-8). `owner_asks` only if the lead still wants it after the llm_calls argument (GR-7).

**Step 3, M7 contract (Mini App and Telegram).**
Notification policy and `importance` field, `set_setting` handler (TL-05/P12 FR-7). Reaction acknowledgement, bot to owner
only (TL-08). Gate card, problem card, banner and album changes as recorded M7 amendments to M3b §10, M2a §8.5, M4b §8
(TL-01, TL-03, TL-04, TL-06), with `retry_step` given an owner. `gateway/botapi.py` guarded wrappers (TL-15). Mini App
download route with the token kept out of logs and the TRD Bearer rule amended (TL-12). Owner-facing output scan (GR-5).
Conversational control proposal cards only if FR-1 and the intake charter are amended (TL-10). Continuity-by-reply forks
(P12 FR-6) only after P7 lands and with a note against CONSENSUS §4.

**Step 4, M8 and M9.**
Daily digest from the M8 views (TL-05). Streaming drafts if the engines facade grows streaming and the prefix-scrub risk is
solved (TL-09). Voice confirm card with the `speech.transcribe` role ADR (TL-11, M9-8). Steering notes with an `owner_note`
data-policy rule (TL-13). Topic per project after a live `create_forum_topic` test (TL-07). Cookbooks in order: methodologist
ruling (C03-10), then re-authored insight identification and direction development in M9a (C03-01, C03-02), metric-change
diagnosis and a redesigned robustness check in M9b (C03-03, C03-04), the three specified ids in M9c (C03-05). The OOM card
wording (P8) in M9-3. Reboot acceptance row and back-online card (P16).

**Step 5, M10.**
Restore drill (P3). Live injection suite (M10-2). Purge project with the journal-redaction ADR (P17). Live-start script in
the runbooks (GR-13). Per-engine sandbox host requirements at the Stage-2 rehearsal (P18). M10-4 runbook items: Telegram
2-step verification, backup checks.

**Questions only the owner can answer** (collected from the four areas): F-08 scope of `local_only` (this PC, the LAN, or
Stage-2 hosts); re-gate or fail on an L3 argument mismatch; whether tier-A review may block a sign-off under the delegation;
whether a fresh Mini App session should be required for `confirm_l4`; forwarded messages kept as material or dropped;
reaction emoji as acknowledgement or keep the text notice; `research.*` vs `reason.*`; whether an iOS device exists for
ADR-0005; which milestone first reads a PDF or image.
