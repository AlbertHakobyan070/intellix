# M4b frozen contracts: sandbox tools, publishing, the profiler, the T1 path, the L3 effect seam

Frozen before implementation, on `milestone/M0` at 284fa00, together with `docs/contracts/M4a.md`, by the architect under the
owner's delegation to the lead. Revised the same day after an independent review (§16). Nothing here has been reviewed by the
owner. Decisions are in §0; open items in §13.

M4b is the second half of M4 (SCHEDULE A1): T1 tasks usable from Telegram, on M4a's sandbox. The milestone's exit criteria
(IMPLEMENTATION_PLAN M4) are checked when M4b closes.

Sources, in order: CONSENSUS D4, D5, D7, D8, D12, D17, D22; ADR-0001 (as amended), ADR-0003, ADR-0007, ADR-0008 §1.4 and §8's
M4b rows (accepted; a citation is the definition), ADR-0011; TRD Storage layout, Step runtime, Journal, Gates, Sandbox, Data
policy, Budgets, Telegram gateway; SPEC §8, §13; PRD FR-1 to FR-3, FR-11, FR-13, FR-20, FR-21, FR-23, FR-41 to FR-43, NFR-1,
NFR-3, NFR-9; `M1.md` §2.5, §6, §7, §9; `M2a.md` §5, §6, §8, §9; `M2b.md` §8; `M3a.md` §2.3, §3, §4, §12; **`M3b.md` §4, §5,
§6, §8, §10, §11.1, M3b-D16, M3b-D33, M3b-D34, M3b-D36**; `M4a.md`; COOKBOOKS §8.1, §10; EVALUATION §4;
`skills/stats.test_selection/` (SKILL §1, `tables/test_selector.csv`); DECISIONS L-34, L-39, L-50, L-65, L-66, L-70 (B-47,
B-48, B-49); F-06, F-08, F-10.

**How to read this file.** As `M4a.md`. Every number that may change over time is a named setting (§10).

## 0. Decisions in this contract, at a glance

| # | Decision | Section |
|---|---|---|
| M4b-D1 | **Order:** W0b; then M4-5a ∥ M4-9 ∥ M3-4c; then M4-5 (its tests need M4-5a's `prepare` and `after`); then M4-7p (the profiler runs through M4-5's `prepare` and thunk); then M4-7c (it reads the profile's paths); then M4-5p; then M4-7 (wiring), reviewed last; then M4-7r (replay wiring, after B-47); then the live table. Hermetic work may start once M4a's W0a is committed; live work waits for M4a's M4-12 and A9. Alt: the plan's M4-5 then M4-7. Rev: merge packages, since their files are disjoint | §11 |
| M4b-D2 | **The T1 plan is revision 2, proposed from intake's finish.** Revision 1 is always intake's, inserted approved (`auto:intake`) by the frozen reconciler's bootstrap (M2b §8.1). So "the revision-1 plan gate" of L-70 is, in this design, the gate of the run's first *plan* revision. Intake's finish transaction calls `gates.open_plan_gate(conn, run, plan, tier="T1", parent=<intake revision>)`. **Auto:** the revision is approved in the same transaction, `current_revision` becomes 2, and the driver's next tick schedules it. **Gated:** the run stays `running` (L-30; M3b §8.5's revision > 1 row; `running → awaiting_gate` does not exist, M2a-D31), and `IntakeProgram.schedule` waits on it (§3.3). Alt: approve at bootstrap (it skips the gate), or edit the reconciler (frozen until 11-13). Rev: none needed before M5, whose planner proposes the same way | §3 |
| M4b-D3 | **Classification and selection for T1.** A forced `T1` (`/task`) is still classified, for `cookbook_candidates` and `params`, and its tier stays the owner's; a forced `T0` is unchanged (no classify). A degraded or empty classification gets candidates from a pure matcher over each cookbook's `match` block. Each candidate that `t1_selection` (M3a §3) accepts is compiled at T1, in the classification's order, and the first that compiles is taken; each rejection is recorded. **When none compiles, the owner is asked** (one `t1_none` card: answer as an explanation, or cancel), as M3a §3 requires ("the caller asks the owner; it never escalates silently"). A T2 or T3 tier → `tier_unavailable:<tier>` (unchanged, M2b-D13; T2 arrives with M5) | §3.1 |
| M4b-D4 | **Missing required params: one batched question card, in the intake step** (FR-2). `ctx.questions` with batch slot `f"{S}:{attempt}:t1_params:{cookbook_id}"`, one per candidate that asks, and question ids `question_id(run_id, f"{slot}:{param}")` (M3b §4, §8.1 ids; a re-drive opens no second card, and a later candidate never reads an earlier one's answers). Defaults apply at the timeout; **a required param with no default is a design fact the data cannot settle** (for `stats.hypothesis_test`: `paired`, `layout`, `outcome_type`), so its timeout fails `t1_params_unanswered`, never a guess. The frozen question machinery never times out a question with no default (M3b §9.3: it "stays open past its deadline"; `questions.expire_due` skips it), so each such item carries the **sentinel default** `not_sure` (added to its options when it has options; consequence "not sure: the run stops"); a `not_sure` answer, chosen or defaulted, fails the attempt `t1_params_unanswered` before the recompile. No frozen file changes. Alt: `questions.open_params` plus a recompile step in `schedule`. Rev: move to `open_params` when the planner (M5) needs scheduler-side questions | §3.1, §11 |
| M4b-D5 | **T1 gate rules:** `auto_ok` (M3b §8.5) unchanged: T1 at most L1 auto-approves; L3 or L4 never; otherwise the policy. **A gated card shows the budget cap and an ETA band; an auto-approved T1 sends a notice with the same lines.** Both are labelled `rough estimate (cookbook prior)` (D12's "prior"). `PlanBody` gains `eta_p80_s` and `eta_source`. A cap is shown as a cap, never as a cost estimate (that is M8's) | §3.2, §8 |
| M4b-D6 | **The first tools that run code:** `sandbox.exec` (L1, Python, in the project's `ds-py` kernel) and `profiler.profile` (L1, a `tool` step). Nothing else is registered. `math.verify` and `checks.run` answer `not_implemented` (M5), and no `sandbox.exec.*` variant exists | §5, §7 |
| M4b-D7 | **The tool seam grows by defaulted fields.** `ToolImpl.hooks` (the impl's `CallHooks`, which the runtime chains inside its own), `ToolImpl.after` (a pure post-commit check that may end the attempt), `ToolImpl.prepare` (durable `sandbox` calls the tool makes before its own call: kernel acquisition), and `ToolCall.inputs`, `.hooks`, `.prepared` and `.call_key`. The runtime composes them; the substrate is untouched. Alt: a sandbox branch in `runtime.py`. Rev: none needed; the fields are additive | §4 |
| M4b-D8 | **Execute outcomes:** `ok` → result; `error` and `interrupted` (a disk-watcher interrupt included, M4a-D17) → a `status="error"` result the model can repair; a sandboxd refusal (`SandboxRefused`, an `OSError`) → a repairable tool error whose text is exactly `sandbox_error <code>` (M4a §7), which the filter passes under every policy (M4a §6.3); `timeout` → failure `timeout`; `oom` → failure `oom` (M3b §6.8; `schedule()` applies `larger_profile_on_oom`); `lost` → failure `transient`; no profile above `large` → failure `oom`. Each failure is raised from a committed body (`after`, or `prepare` after its committed call), so the measurement outlives the attempt and a re-drive reaches the same outcome (ADR-0008 §1.4) | §5.3 |
| M4b-D9 | **The notebook is a pure function of the journal**, `build_notebook(cells)`, built by the publisher from the attempt's committed `sandbox.exec` bodies, **setup cells included** (M4a §4.2), and registered as `art://<p>/<run>/<step>/notebook` (`notebook.ipynb`). The agent's file under `/work` is a convenience copy. So the notebook is deterministic, replayable and re-executable (NFR-9), and needs no kernel round trip | §6.1 |
| M4b-D10 | **Publishing runs after a run completes, from rows, never inside a step's transaction.** The publisher (an orchestrator task) finds `completed` runs of tier T1 or above with no `<run>:publish` outbox row, and inserts that row (`publish`, L1, consumer `orchestrator`). Under that row's lock, in one transaction, it traces numbers (M4b-D25), copies the deliverables, notebooks and `manifest.json` write-once to `workspace\projects\<project>\runs\<run_id>\`, records `published_path` and `artifact.published`, enqueues the result card and documents, and marks the row `done`. The row is never `in_flight`, because the frozen reconciler's sweep would read an `in_flight` orchestrator row as an interrupted L3 write. At least once, idempotent. A failure that will not clear is named (§6.2 step 6). T0 runs are not published: their answer is in chat and in the database | §6 |
| M4b-D11 | **Write-once means never overwrite.** A target that exists with the same bytes is a no-op; with other bytes it is `PublishConflict`, named, with `service.degraded {service: publisher}`, and that file is skipped. Writes go through a temporary file and `os.replace` in the same directory. A target inside a synced folder is refused (M1 §6). Alt: overwrite. Rev: none without weakening D4 | §6.2 |
| M4b-D12 | **The result card and documents:** a text card (`result_t1_card`) with the degradation banners and the published folder. Under `cloud_ok` the card also carries the traced deliverable text, cut at a sentence or paragraph boundary (the banners after the cut), and one `tg.document` row goes per written file (deliverables first, figures as photos, then the step notebooks) up to `t1.result_documents_max`. Under `local_only` (M4b-D28) and under `redacted` the card carries no report text and no `tg.document` is enqueued; a `redacted` run's `Files:` line says how many files of the manifest are kept on the PC in the folder it names (§6.2 step 4; amended 2026-11-18 by the lead's security fix, round 5, ruling 4, to round 4's ruling 2). The gateway sends the documents from the published path, read-only (M4a's M4-12 mount), with `DSA_TELEGRAM_MEDIA_TIMEOUT_S` as PTB's `media_write_timeout`. F-06: ARGUS uses 1,800 s; PTB 22.8's default of 20 s loses uploads | §6.2, §8 |
| M4b-D13 | **B-48: an effect dispatcher, wired, and unreachable until an L3 tool exists.** `engine/effects.py`: `register_effect(kind, fn)`, `dispatch(write)`, `has(kind)`. `serve()` passes `effect=effects.dispatch` to `Worker`. The runtime refuses an L3 or L4 call whose kind has no effect, as a journaled `not_implemented`, before `ctx.external_write`, so the reconciler never claims a row it cannot run (a claimed row that fails becomes `unknown`). A test keeps registered L3/L4 tools and effects equal. **M4 ships no L3 tool:** no T1 cookbook writes outside the workspace, and publishing is L1 (D17). The live check uses a fixture tool | §9 |
| M4b-D14 | **L-66 revisited:** an L3/L4 write's payload becomes `{"tool": tool, "args": nfc(<the validated args model's JSON dump>)}`. So omitted defaults and Unicode normalisation no longer make a retry a new write; key order and `1` against `1.0` never did (`jcs`, `jsonb`). An L3/L4 args model must reference artifacts by identity URI (`art://<p>/sha256/<hex>`) only. The accepted limit narrows to semantic changes: a retry whose model changes a value is still a new write under the same approval. Binding each write to the approved gate's listed writes needs `_check_write` in the frozen reconciler, so it waits for 11-13 and the first L3 tool, with an ADR if it changes D17's reading. **For the lead's review** | §9 |
| M4b-D15 | **Ingest:** a handler for the `ingest` command (M2a-D9) puts the inbox file into the CAS, checking its sha256 and size against the command, and passes the file's name and media type with the run (`RunRequest.files`). With a caption, it starts a run with the file (the caption is the request). Without one, it answers with the file's identity and "send it again with a caption". **FR-3's PII sniff happens at first compute, in the kernel**, by the profiler's `pii.scan`: the orchestrator has no presidio, and copying raw rows out to sniff them would be the leak it guards against. It is bounded so it is never skipped: every T1 cookbook that takes a tabular input has a `profiler.profile` step that every executor depends on (M4-7c), so no step reads a dataset before it is sniffed. Non-tabular files are not read by any M4 cookbook. The PRD and TRD wording is a needed clarification (§13). Alt: a reply-to-file flow (it needs a new `Track` kind). Rev: add it later | §3.4 |
| M4b-D16 | **Commands:** `/task <request>` ships (a `start_run` with `tier="T1"`). `/plan` waits for M5 (T2). `/project` and `/budget` wait for M7: project creation, the data-policy edit (L-34) and cap edits are its settings contract. None of the three is registered or listed until then, so the guide never shows a command with no handler | §8 |
| M4b-D17 | **B-49: every gate card, settled edit, question card and run notice opens with a header line** `#<run tag> · rev <revision>[ · <step_id>]`. The run tag is the last 6 characters of the run id, which are random in a ULID. `contracts/golden/gate_card.v1.json` is regenerated in the same commit. This amends M3b §10.1's text (a card, not a cross-process contract), so no ADR | §8 |
| M4b-D18 | **`DataProfile` v1 is outcome-blind for decisions: no field holds a location, scale, rate or rank statistic of the outcome conditional on an arm or any other grouping, and `outcome.skew_severe` and `arms.*` are unchanged when a constant is added to every outcome of one arm** (ADR-0013, Revision 19). Arm sizes and pooled-outcome statistics are allowed, as `stats.test_selection` SKILL §1 defines them, because a decision table needs them before the lock; they are not effect-invariant (`outcome.min_expected_count` is Cochran's expected count from the pooled rate, which a binary effect moves, and the long-form outcome column's `numeric` summary is pooled over arms). In the wide layout (one column per arm, `ProfileArgs.value_columns`, §7) the value columns get no `numeric` summary, since each would be a per-arm statistic; their pooled values fill `outcome`. Before the lock `skew_severe` is a boolean only, for a numeric outcome with more than two distinct values: for an unpaired design `\|G1_w\| > 2`, G1_w the pooled within-arm skewness (each arm's Fisher k-statistics k3 and k2 of its own mean-centred values, over arms with at least 3 values, weighted by n_i − 2 and n_i − 1; the residual pooling of Rochon, Gondan & Kieser 2012's Strategy II with a degrees-of-freedom correction), which equals Fisher's G1 when there is one arm; for a paired two-arm design `\|G1\| > 2` on the within-unit differences over complete pairs, **the one allowed statistic that contrasts arms**, because the table's paired rows decide on the skew of the differences. Arm means are computed inside the cell only to centre, and never leave it. The flag is invariant to an additive shift of any arm; it is **not** invariant to arm-wise scale or shape, so a multiplicative effect or one dominant-spread arm can still move it (SKILL §1 names the limitation). The robust-z outlier share on pooled values mistakes an unequal-variance design for skew, so it is computed within groups after the lock (M5). Its field names are the paths the shipped tables and cookbooks read (`n_rows`, `outcome.type`, `outcome.skew_severe`, `outcome.min_expected_count`, `arms.k`, `arms.n_min`). Profiles are cached by the step key's memo within a run and its forks (M3a §6.1), which includes the input's sha256. A cache across unrelated runs waits for a measured need. This narrows the plan's "cached by input sha" | §7 |
| M4b-D19 | **M3-4c lands before M4-7 merges** (L-50, M3b-D16): T1 is the first path by which project data can reach a provider that trains on prompts. Its `vault.ingest` PII-scan item moves to the milestone that registers `vault.ingest` (none does yet), so no deliverable reaches the shared vault before the scan exists | §1 |
| M4b-D20 | **The profile floor and `sandbox_seconds`** follow ADR-0008 §1.4. The floor is read in the `sandbox.kernel` call's `on_issue`, from `core.step_attempts` and `core.sandbox_executions` rows of the previous attempt, never from `ctx.action` (empty on a resume, L-66). `t` is computed with the CPUs of the kernel's profile as that call returned it. `PgLedger.step_remaining` is ADR-0008 row 35's addition | §5.4 |
| M4b-D21 | **Replay:** M3-5's `ReplayContext` serves `sandbox.kernel` and `sandbox.exec` bodies from the journal like any call, so `dsa replay --audit` stays a zero-kernel audit of everything downstream. **It builds the production dependencies** (`production_deps`, signature frozen in §11's M4-7 row: the filter and every tool, effect and reviser registration) with only `acomplete` replaced, for the default program and a `--program` one alike, so a replayed history equals the recorded one (package M4-7r, after B-47). ADR-0008 §1.4's rule for *re-executing* cells is package **M4-10**, on the cut line: NFR-9's re-execution evidence would then rest on M4-2's hermetic test and B2's nbclient run | §5.5, §11 |
| M4b-D22 | **`kernel_recreated`:** an execute whose `kernel_seq` is 0 after an earlier `ok` execute of the same attempt (its session was reaped, evicted, lost, or switched out by another attempt on the project, M4a-D3) appends `service.degraded {service: "sandbox", reason: "kernel_recreated"}` in `on_commit`. The model is told "fresh namespace: variables and DSA_OUT files from earlier cells are gone; recompute from DSA_INPUTS" (each session has its own `out_dir`, M4a §4.2, Revision 5), and the result card carries the banner (L-31) | §5.2 |
| M4b-D23 | **Content:** M4-7c adds `agents/charters/analyst.md` and the desks the three T1 cookbooks name, which M5-1 takes over under SCHEDULE rule 6. Without them, every T1 step fails `StepKindUnavailable` (no charter) | §11 |
| M4b-D24 | **`PlanReviser` is registered** (M3b-D23: "M4b registers the real one"). It recompiles the parent's selection with the parent's params and the edited ones, from the parent's pinned content. **No `Replanner`** (M3b-D32): a T1 step whose `on_exhausted` is `replan` fails `replan_failed:<step>`, named. M5 supplies one | §3.5 |
| M4b-D25 | **T1 number floor.** Until M5-2's `report.numbers_traced`, the publisher runs a pure `trace_numbers` on every `report.md` deliverable before it is written or carded: a number that no journaled cell output, cell-collected JSON, plan param or the request itself gives (at the printed precision) is removed and listed, and the card carries `numbers_untraced:<n>`. SPEC §8 ("untraceable numbers are cut and listed") therefore holds at T1 | §6.3 |
| M4b-D26 | **Degradation banners from events.** The publisher computes the run's degradations from its events and records: every `service.degraded` reason, `checks_not_run:<ids>` from the `check.warn`s M3b-D33 writes, `not_reviewed` when a critic had no runner, `numbers_untraced:<n>`, a method tie or missing table inputs, params set by the timeout, and a report with no limitations section. They open the published report as a "Limitations of this run" block and close the card after its cut. The publisher's own reasons go on the card only, so a retry rebuilds the same report and manifest bytes (M4b-D11). SPEC §13: nothing degrades silently | §6.4 |
| M4b-D27 | **Kernel acquisition is its own durable call, `sandbox.kernel`** (kind `sandbox`, L1), before the execute. Its thunk returns at the first of: ready, refused, a first `202`, or its poll bound spent queued (`sandbox.queued_notice_s`, never past the step's remaining `wall_s`, §5.2). Its `on_commit` appends ADR-0008 §1.4's admission pair, the `step.progress` note and, once per attempt, the owner notice, each in that fenced phase. The tool repeats the call until the kernel is ready. So the admission events carry the right database times and the 10-minute notice fires during the wait. Alt: record the pair in the execute's `on_commit` and drop the live notice (an ADR-0008 §1.4 amendment). Rev: none needed | §5.2 |
| M4b-D28 | **`local_only` deliverables never go to Telegram.** Under `local_only` the publisher enqueues no `tg.document`, and the result card carries only the run header, the status, the banners and the folder path. L-50 reads the owner's F-08 answer as "nothing leaves this PC"; the rest of F-08 stays with the owner. Alt: send them. Rev: the owner's F-08 answer | §6.2, §8 |
| M4b-D29 | **A T1 cookbook is `stable` only when `dsa cookbook test` passes every assertion M4 can evaluate**, trap goldens included: three compiles give one digest; the run's `MethodChoice` records equal the golden's; its known truth holds within tolerance, read from the executor's collected `result.json`; `must_not` holds. `expect.checks` entries are reported `unprovable_until:M5-2`. The live half runs as B9 on the check stack, before the commit that marks the cookbook `stable` merges (COOKBOOKS §8.1) | §11, §12 |
| M4b-D30 | **Hand-dropped files (Revision 8).** A file the owner puts under `workspace\inbox\drop\` (LocalSend, or a Google Drive for desktop sync folder) is listed by `/inbox` and used by `/inbox use <ref> <request>`, which writes an `ingest` command with `source="drop"` whose request is its caption, so it flows through §3.4 exactly as a captioned attachment does (`RunRequest.files`). The gateway lists only regular files strictly under `drop/`, unchanged across two reads `DSA_INBOX_SETTLE_S` apart, not temporary or hidden by name, NFC-named, non-empty, at most `DSA_INBOX_MAX_BYTES`, and not already used; it computes the sha256 streamed at `use` time; the handler stores with M1's streamed `LocalCas.put_file` and checks its sha256 and size against the command. **A request is required:** a later `/task` does not pick up an ingested file, because §3.4 has no such flow (M4b-D15's reply-to Alt), so the request travels with the `use`. No button: a button carries no request text. Nothing in the path sends file content anywhere; the PII sniff stays at first compute (M4b-D15). Alt: a `/task` that attaches the last ingested file (new chat state in a gateway that holds none). Rev: M7's uploader (§14) | §2, §3.4, §8.1, §11.2 |

## 1. Scope and build gate (Frozen)

**Build gate:** M4a's W0a committed (models, migration 0040, `Paths.images`); for live checks, M4a closed through M4-12 and A9.
M3-4c merged before M4-7 merges (M4b-D19). `content-m3a` closed before M4-7c's cookbook-factory run (L-39). B-47 (the replay
CLI, another workflow's) merged before M4-7r and M4-10.

| Consumed | From | Used as |
|---|---|---|
| `ToolDecl`, `ToolImpl`, `ToolCall`, `ToolOutput`, `register`, `check_call` | M3b §5 | §4 adds defaulted fields |
| `run_step`, `RuntimeDeps`, `EgressFilter`, `digest_for_history` | M3b §6 | M4-5a's edits are §4's and §9's only |
| `open_plan_gate`, `auto_ok`, `plan_gate_payload`, `register_plan_reviser`, `GatePayload`, `PlanBody` | M3b §8 | §3 |
| `StepContext.questions`, `QuestionBatch`, `batch_id`, `question_id` | M3b §4, §9 | M4b-D3, M4b-D4 |
| `ExternalWrite`, `Worker(effect=…)`, `OutboxUnknown`, `ExternalWriteRefused` | M3b §11.1 (`substrate_reconciler.py`, frozen) | §9; injected, never edited |
| `t1_selection`, `Classification`, `compile_plan`, `CompileRequest`, `RunInput` | M3a §2, §3, §4 | §3.1 |
| `register_handler`, `Handler`, `Applied`, `create_run`, `enqueue_tg`, `TgSend`, `Track`, `notice` | M2a | §3.4, §6.2, §8 |
| `PROFILES`, `KernelCreate`, `KernelState`, `ExecuteRequest`, `ExecuteResponse`, `ShowLimits`, `check_execute_response`, `SandboxClient` and its errors, `DataPolicyFilter`, `FILTER_V1`, `show_limits` | M4a §6, §7 | §5 |
| `core.sandbox_executions`, `step_seed`, `register` (artifacts) | M4a §2, M1 | §5.4, §6 |

**Rules binding every package:** LLM calls only through `ds_agents.llm.acomplete`. `durable_call` only for L0-L2. No module
here imports `substrate_reconciler` except `orchestrator.py`, which already does. No tool or service queries Docker; only
sandboxd's HTTP API is used. Database clock for timestamps; `plan.canonical.digest` and `jcs` for hashes.

## 2. Database, kinds and events (Frozen; W0b)

Range 0045-0049 (SCHEDULE A3).

```sql
-- 0045_kinds_m4b.sql (M4b; ADR-0008 row 33). Must equal src/ds_agents/events/kinds.d/M4b.json.
INSERT INTO core.event_kinds (kind, since) VALUES ('sandbox.measurement_invalid', 'M4b'), ('sandbox.cpu_unattributed', 'M4b');
```

```sql
-- 0046_settings_m4b.sql (M4b §10): seeds, never overwrites an owner's value. The filter's numbers are FILTER_V1 (M4a-D20).
INSERT INTO core.settings (key, value, updated_by) VALUES
  ('sandbox.queued_notice_s', '600'::jsonb, 'migration:0046'), ('sandbox.poll_s', '2'::jsonb, 'migration:0046'),
  ('profile.pii_sample_rows', '200'::jsonb, 'migration:0046'), ('publish.poll_s', '10'::jsonb, 'migration:0046'),
  ('t1.result_documents_max', '5'::jsonb, 'migration:0046'), ('t1.result_text_chars', '1500'::jsonb, 'migration:0046'),
  ('t1.none_timeout_s', '3600'::jsonb, 'migration:0046')
ON CONFLICT (key) DO NOTHING;
```

`events/kinds.d/M4b.json` = `{"piece": "M4b", "migration": "0045_kinds_m4b.sql", "kinds": ["sandbox.measurement_invalid",
"sandbox.cpu_unattributed"]}`. W0b adds these models to `events/models.py` and `EVENT_MODELS`, each with a `VALID` example
and a regenerated schema. They are ADR-0008 §1.4 and rows 15 and 33, plus the M1 kinds M4b is the first to emit:

```python
class SandboxQueued(Frozen):            # sandbox.queued, level info
    kernel_id: str | None
    profile: Profile
    mem: NonNegInt                      # the profile's mem_bytes
    reason: Literal["sandbox_budget", "host_commit", "host_unknown", "gpu", "project_busy"]   # project_busy: M4a-D3
    host: str | None = None             # absent on the PC (the offload milestone sets it)

class SandboxKernelStarted(Frozen):     # sandbox.kernel_started
    kernel_id: str
    profile: Profile
    mem: NonNegInt
    host: str | None = None

class SandboxOOM(Frozen):               # sandbox.oom, level warn; in on_commit for status "oom"
    kernel_id: str
    profile: Profile
    mem: NonNegInt
    mem_peak: NonNegInt | None
    oom_cause: Literal["limit", "vm", "unknown"]
    next_profile: Profile | None
    host: str | None = None

class SandboxTimeout(Frozen):           # sandbox.timeout, level warn; in on_commit for status "timeout"
    kernel_id: str
    profile: Profile
    timeout_s_used: PosInt

class SandboxMeasurementInvalid(Frozen):   # sandbox.measurement_invalid, level warn
    kernel_id: str
    invalid: tuple[InvalidValue, ...]       # {field: str, value: str (ASCII, ≤ 64)}

class SandboxCpuUnattributed(Frozen):   # sandbox.cpu_unattributed, level info
    kernel_id: str
    cpu_s_between: PositiveFloat
    prev_execute: PrevExecute              # {run_id, step_id, attempt}

class StepProgress(Frozen):             # step.progress (M1 kind): a one-line note on the progress card
    revision: PosInt
    attempt: PosInt
    note: Annotated[str, Field(max_length=200)]

class ArtifactPublished(Frozen):        # artifact.published (M1 kind)
    alias: str
    sha256: Sha256Str
    published_path: str                 # relative to the workspace, "/"-separated
```

Each has its event's `step_id` and `attempt` columns set, except `artifact.published` (run level). `service.degraded`
reasons M4b emits: `kernel_recreated`, `disk_low` (service `sandbox`); `egress_rule_missing` (service `egress_filter`, by the
runtime, §4); `publish_conflict`, `publish_failing`, `figure_invalid:<step>.<name>`, `csv_too_large:<step>.<name>` (service
`publisher`) (amended 2026-11-17 by the lead's security fix: `figure_invalid:<step>.<name>` joins the publisher's named
reasons, for a `figure.png` whose bytes fail `media.png_ok`, and in its round 4 `csv_too_large:<step>.<name>`, for a CSV over
`media.CSV_MAX_BYTES` published opaque, §6.2 step 3). Who appends what:

| Kind | Appended by | Transaction | Actor |
|---|---|---|---|
| `sandbox.queued`, `sandbox.kernel_started`, `step.progress` (admission), the owner notice (outbox) | M4-5's `sandbox.kernel` hooks, ADR-0008 §1.4's pair rule (M4b-D27) | that call's `on_commit`, phase (c) | `agent:<id>` |
| `sandbox.oom`, `sandbox.timeout`, `sandbox.measurement_invalid`, `sandbox.cpu_unattributed`, `service.degraded` (`kernel_recreated`) | M4-5's `sandbox.exec` hooks | `on_commit`, phase (c) | `agent:<id>` |
| `service.degraded` (`disk_low`) | M4-5's hooks: `sandbox.kernel` on a `refused: disk_low` body; `sandbox.exec` on an `interrupted` body whose `error.ename` is `DiskLow` or `DiskQuotaExceeded` | `on_commit`, phase (c) | `agent:<id>` |
| `service.degraded` (`disk_low`) | M4-5's `sandbox.exec` hooks, on a `409 disk_low` (`SandboxRefused`) | `on_error` | `agent:<id>` |
| `artifact.published`, `service.degraded` (`publisher`) | M4-5p | the publisher's own transaction (the run is terminal; no driver writes) | `service:publisher` |

**Additive changes to frozen models** (each regenerates its schema):
- `PlanBody` (M3b §8.2) gains `eta_p80_s: NonNegFloat | None = None` and `eta_source: Literal["prior", "history"] = "prior"`;
- `TgDocument` is new in `payloads.py` (outbox kind `tg.document`, `outbox_tg_document.v1.json`): `{chat_id: int,
  published_path: str, caption: str (≤ 1024), file_name: str, media_type: str, as_photo: bool = False, track: Track | None,
  reply_to_message_id: int | None}`;
- `RunFile` is new in `payloads.py` (`run_file.v1.json`): `{ref: str (an identity URI art://<p>/sha256/<hex>), file_name:
  str (≤ 255), media_type: str (≤ 127), size_bytes: NonNegInt}`; `RunRequest` gains `files: tuple[RunFile, ...] = ()`.
  `attachments` stays as it is;
- `ToolImpl`, `ToolCall`: §4;
- **`Ingest` (Revision 8, M4b-D30)** admits a drop file. Every payload the M2a gateway writes (`handlers.py:298-301`) still
  validates unchanged; the regenerated `command_ingest.v1.json` only widens (the `inbox_path` pattern, the `source` enum, a
  now-optional `tg_file_unique_id`, no schema-level `maximum` on `size_bytes`), and two new goldens pin both forms
  (`contracts/golden/command_ingest_telegram.v1.json`, `command_ingest_drop.v1.json`):

```python
DROP_PATH = r"^drop(?:/[^/\\.\x00-\x1f][^/\\\x00-\x1f]*){1,9}$"   # "drop/" + 1..9 components; none empty, none starting
                                        # with "." (so no ".", "..", or hidden name), no "/" or "\" inside, no C0 control
DROP_MEDIA_TYPES = {".csv": "text/csv", ".tsv": "text/tab-separated-values",
                    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    ".parquet": "application/vnd.apache.parquet", ".json": "application/json", ".txt": "text/plain",
                    ".pdf": "application/pdf"}       # by the lower-cased suffix; any other → "application/octet-stream"

class Ingest(CommandPayload):              # command_ingest.v1.json (regenerated)
    inbox_path: str = Field(max_length=1024, pattern=f"(?:{INBOX_PATH})|(?:{DROP_PATH})")
    file_name: str                         # "drop": the last component of inbox_path
    size_bytes: int = Field(ge=0)          # "telegram": ≤ MAX_UPLOAD (validator); "drop": the gateway's cap (§8.1)
    sha256: Sha256Str
    media_type: str                        # "drop": DROP_MEDIA_TYPES
    source: Literal["telegram", "drop"] = "telegram"
    tg_file_unique_id: str | None = None   # required for "telegram", None for "drop"
    drop_mtime_ns: int | None = Field(default=None, ge=0)   # required for "drop", None for "telegram": the st_mtime_ns
                                           # the gateway hashed at
    caption: str = Field(default="", max_length=1024)       # "drop": the request, 1..1024 characters after strip

    # model validator (after): "telegram" → inbox_path fullmatches INBOX_PATH, size_bytes ≤ MAX_UPLOAD, tg_file_unique_id
    # set, drop_mtime_ns None; "drop" → inbox_path fullmatches DROP_PATH, tg_file_unique_id None, drop_mtime_ns set, caption
    # not blank. Frozen's NFC applies to inbox_path, so the gateway lists only names already in NFC (§8.1).
```

```sql
-- 0047_inbox_drop.sql (M4b Revision 8): the gateway learns which drop files were used, and nothing else of core.commands.
CREATE VIEW core.inbox_drop_used AS
  SELECT payload->>'inbox_path' AS inbox_path, (payload->>'size_bytes')::bigint AS size_bytes,
         (payload->>'drop_mtime_ns')::bigint AS mtime_ns
  FROM core.commands
  WHERE kind = 'ingest' AND payload->>'source' = 'drop' AND status <> 'rejected';
GRANT SELECT ON core.inbox_drop_used TO dsa_gateway;
```

The view is not `security_invoker` (PostgreSQL's default: "access to the underlying base relations … is determined by the
permissions of the view owner"), so `dsa_gateway` reads these three columns while its grant on `core.commands` stays
`SELECT (dedupe_key)` (`0011_gateway_reads.sql:18`). A `rejected` drop ingest is not "used", so its file is listed again.

## 3. The T1 path (Frozen; M4-7)

### 3.1 Intake (`agents/intake.py`, `IntakeProgram.run_step`)

1. **Classify** as M2b §8.3 does. The system message is the charter, then the T1 catalogue block: each `stable` cookbook with
   `tier_min: T1`, sorted by id, with its `match` keywords and its params (name, type, required, default). The block is a
   pure function of the catalogue. Under `tier_forced == "T1"`, classify still runs, and the tier stays forced (M4b-D3); a
   forced `T0` skips classify, as today. A degraded classify uses `rules_classification` plus `match_candidates(text,
   catalogue) -> tuple[CookbookCandidate, ...]` (pure; keyword hits over `match.keywords` and `intents`, the score being hits
   over keywords, ties broken by id).
2. **T0** is unchanged.
3. **T1: select by compiling.** `t1_candidates(cls, catalogue) -> tuple[str, ...]` (pure, in `intake.py`): the candidates
   `t1_selection` would accept, in the classification's order (in the catalogue, `stable`, `tier_min == "T1"`). For each id,
   build its selection as `t1_selection` does and compile it (below). Take the first whose result is a plan or
   `NeedsAnswers`. Record each rejection in `selection.rationale` as `<id>:<first violation code>`.
   - **inputs:** each `request.files[i]` (§3.4) becomes a `RunInput(name=input_name(file_name), kind=kind_for(media_type),
     sha256=<hex of ref>, alias=f"art://{p}/{run}/_run/{name}")`. `input_name` (pure): the stem (no extension) NFKD-folded to
     ASCII (non-ASCII dropped), lower-cased, every run of other characters → `_`, stripped of `_` at both ends; `file` when
     that is empty; prefixed `f_` when it does not start with `[a-z]`; cut to 36 characters; then `_<n>` for the n-th file
     with that name (n ≥ 2). The result always matches `NAME` and `RUN_ALIAS` (`2024 sales.csv` → `f_2024_sales`,
     `данные.csv` → `file`). `kind_for`: CSV, TSV and XLSX → `dataset.tabular`; Parquet → `table.parquet`; else `file.blob`;
   - **compile:** `compile_plan(CompileRequest(run_id, project, revision=2, parent_revision=1, reason="t1", goal=text,
     data_policy, selection, answers, inputs, images=<the pin file's current ids>, engines=<pinned snapshot>), catalogue,
     policy_context)`. It is pure, with no LLM call (M3a's live check 3);
   - `NeedsAnswers` → `ctx.questions(QuestionBatch(batch_id(run, slot), items, timeout))` with `slot =
     f"{S}:{attempt}:t1_params:{cookbook_id}"`, one item per question with `question_id(run, f"{slot}:{param}")`, its default
     as `default_option` when it has one, else the sentinel `not_sure` (appended to `options` when they are not empty,
     `consequence` "not sure: the run stops") (M4b-D4). Any answer whose `option` or `value` is `not_sure` → failed
     `t1_params_unanswered`; otherwise compile again with `answers`. A second candidate that asks opens its
     own card, because `open_batch` inserts `ON CONFLICT (id) DO NOTHING` and `answers_of` would otherwise return the first
     candidate's answered rows.
     `NeedsAnswers` again (amended 2026-11-24 by Revision 29 ruling 1; it was: failed `t1_params_unanswered`) → the next
     round, at most `T1_MAX_PARAM_ROUNDS = 3` rounds per candidate; round `r >= 1` has slot
     `f"{S}:{attempt}:t1_params:{cookbook_id}:{r}"`; a round that asks an answered param, or a compile that still asks after
     round 3, fails `t1_params_unsettled`. `Invalid` after answers → record `<id>:<first code>` in
     `selection.rationale` and continue with the next candidate; when none remains, the `t1_none` card below.
     (A run input binds to a `requires` entry of another name by Revision 29 ruling 2.)
   - **None compiles:** one question card, batch slot `f"{S}:{attempt}:t1_none"`, timeout `t1.none_timeout_s`. Text: "I can't
     do this as a quick task: <id>: <plain reason>, for each candidate (or: no quick-task cookbook matches). Multi-step
     analyses (T2) arrive with M5." Options `ask` (answer it as an explanation, with no computation) and `cancel`; default
     `cancel`. `ask` → the T0 answer path (`chat.answer`), and the finish records tier `T0` with route `t1_none:ask`.
     `cancel` → the attempt succeeds with no `selection` output, and `schedule` ends the run (§3.3). No V-code reaches the
     owner as a run failure.
4. **Outputs** for T1: `classification` (as today) and `selection` (`spec.json`, the `PlannerSelection`), so a recompile from
   the record gives the same digest (TRD Compiler). `INTAKE_STEP` makes `answer` optional and adds `selection`, optional.
5. **Finish** (the fenced finish, M2b-D14): register outputs and the `_run` input aliases at (0, 0), `run.classified`, the
   tier, `plan.revision_proposed` (revision 2, its digest, `parent_revision` 1, reason `t1`; appended before the gate, as the
   reconciler's replan path does), then `open_plan_gate(conn, run_id, compiled.plan, tier="T1", parent=<revision 1>)`. With
   `auto` and `reply_to`, enqueue `t1_accepted_card` (§8); a gated plan gets its gate card from `open_gate`.

### 3.2 Gate rules

`auto_ok` as frozen (M3b §8.5). `plan_gate_payload` fills `eta_s` (the sum of the steps' `eta_prior.p50_s`), `eta_p80_s`
(the sum of `p80_s`) and `eta_source="prior"`. Quantiles do not add: for right-skewed step times the sum of p50s understates
the median total, and the sum of p80s approximates the p80 total for moderate skew (p90/p50 up to about 4, which covers the
shipped priors) and understates it for heavier tails. The line is therefore labelled "rough estimate";
M8 replaces it with TRD ETA's simulation. `budget_usd` is the plan's cap.

### 3.3 Waiting (`IntakeProgram.schedule`; `PlanSnapshot.proposal`)

`PlanProgram.load_state` sets, for an intake revision, `PlanSnapshot.proposal: Literal["none", "gated", "rejected"] = "none"`:
the status of the run's highest-numbered revision above the intake one (`gated` or `rejected`, else `none`), read in the
driver's read transaction. That covers an edit too, whose new revision 3 has parent 2 (M3b §8.6). An approved revision is
already current, so intake is not asked. `IntakeProgram.schedule`, after its attempt succeeded:

| `run.tier` | `proposal` | Actions |
|---|---|---|
| `T0` | — | `CompleteRun(completed, "answered")` (unchanged; the `t1_none:ask` path too) |
| `T1` | `none`, and the attempt has no `selection` output | `CompleteRun(revision=1, status="cancelled", reason="no_t1_cookbook")` (the `t1_none` card's `cancel`) |
| `T1` | `gated` | `()`: the gate's decision wakes the driver (M3b §8.4) |
| `T1` | `rejected` | `CompleteRun(revision=1, status="cancelled", reason="plan_rejected")` |
| `T1` | `none`, with a `selection` | `()`: the finish transaction that opens the proposal commits with the attempt, so this row exists only between ticks |

### 3.4 Ingest (`engine/ingest.py`, `register_handler("ingest", handle_ingest, Ingest)`)

In the pump's transaction:
1. `path = paths().inbox / cmd.inbox_path` (the orchestrator's workspace mount, M4a M4-12). A missing file → `not_found`.
   **Revision 8:** for `source == "drop"`, an `os.lstat(path)` whose `st_size` or `st_mtime_ns` differs from the command's
   `size_bytes` or `drop_mtime_ns` → `invalid_payload` ("<file_name> changed after /inbox use; send /inbox again"). For
   either source, when `os.statvfs(cas.root)`'s `f_bavail × f_frsize` minus `size_bytes` would fall below
   `DSA_SANDBOX_DISK_FLOOR_GIB` GiB → `invalid_state` ("Not enough disk for <file_name> (<size>): <free> free, the floor is
   <n> GiB."), so an ingest never takes the Docker data filesystem that holds the CAS, the staged inputs and Postgres
   below sandboxd's floor (M4a-D17; the CAS copy and M4a §3.7's staged copy take twice the size).
2. **Revision 8: `sha256, size = await cas.put_file(path)` for both sources**, replacing `put_bytes` (the CAS is the handler
   module's, set by `ingest.register(cas, disk_floor_bytes=…)` in `serve()`). It is M1's streamed put (`artifacts/cas.py`
   `_put_file`, lines 194-208): `open_source` refuses a link, a path under one or a non-regular file (`UnsafeSource`, lines
   115-145; on Linux it also checks `/proc/self/fd`), `hash_stream` hashes with `hashlib.file_digest` (line 148), and the
   copy reads 1 MiB chunks (`_CHUNK`, line 43) while hashing again and refuses a file that changed in between. Memory stays
   constant whatever the size, and the command's sha256 is checked against bytes read by the put itself. A result
   differing from the command's `sha256` or `size_bytes` → `invalid_payload`; `UnsafeSource` → `invalid_payload` with its
   reason. A blob without a row is harmless (blobs are never deleted, M1 §6.2), whether the transaction rolls back or
   settles the command `rejected`. No new CAS method: `put_file` exists and is frozen (M1).
3. With a caption: `create_run` exactly as `start_run`'s handler does, with `request.files = (RunFile(ref=
   f"art://{project}/sha256/{hex}", file_name=cmd.file_name, media_type=cmd.media_type, size_bytes=cmd.size_bytes),)`,
   `title` from the caption, `origin="telegram"`, and `reply_to` from the command. Then `applied` with the run id and a
   reconcile nudge.
4. Without one: `applied`, and a `notice` (dedupe `ingest:<command id>`): "Saved <file_name> (<sha256[:12]>). To use it, send
   it again with a caption saying what to do." Only a `telegram` command reaches this step: a `drop` one always has its
   request (§2).

**Revision 8: data policy.** The new path sends no file content anywhere. The gateway reads a drop file only to hash it and
logs, sends and stores none of its bytes; its card and replies carry the relative path, size, time and a sha256 prefix,
which Telegram's servers see as they see an attachment's name (§13.20). The handler copies the file into the CAS and
nowhere else. The first code that reads the content and can reach a prompt is still the profiler's, after `pii.scan`
(M4b-D15), and `local_only` and `redacted` apply as they do to an attachment. The pump is busy for `put_file`'s two reads
and one write, and the commands behind it wait (§13.19).

### 3.5 Edits and repairs

`plan_reviser.revise(conn, run_id, parent, changes) -> CompileResult`: the parent's recorded `selection` (its intake output),
compiled with `answers = {c: {**parent.params[c], **changes["params"].get(c, {})}}` for each cookbook `c` of the parent, so
the owner's earlier answers (M4b-D4) survive an edit, at `revision = parent.revision + 1`, from the parent's pinned catalogue
digests, engines snapshot and images. A digest that changes is required and tested; so is compiling twice to the same digest
(M3b §8.6). Registered by `serve()`. No `Replanner` (M4b-D24).

## 4. The tool seam (Frozen; `tools/registry.py` W0b, `engine/runtime.py` M4-5a)

```python
@dataclass(frozen=True)
class ToolImpl:                                      # M3b §5.1, plus:
    hooks: Callable[[ToolCall], CallHooks] | None = None     # chained inside the runtime's _Hooks (its `inner` chain)
    after: Callable[[Json], None] | None = None              # pure; may raise ToolAttemptEnd; run on the body after
                                                              # durable_call returns, recorded or fresh alike
    prepare: Callable[[ToolCall, Prepare], Awaitable[Json]] | None = None   # before the tool's own call (§5.2)

class Prepare(Protocol):
    async def call(self, name: str, request: Json, thunk: Callable[[], Awaitable[Json]],
                   hooks: CallHooks | None) -> Json: ...
    # one durable call of kind "sandbox", L1, at the step's next call_seq; journaled, re-driven and replayed like any call

@dataclass(frozen=True)
class ToolCall:                                      # M3b §5.1, plus:
    inputs: tuple[tuple[str, str], ...] = ()         # (input name, sha256) the step's inputs resolve to (M3b §6.1)
    hooks: CallHooks | None = None                   # the object `ToolImpl.hooks` returned, so the thunk reads its t
    prepared: Json | None = None                     # what `prepare` returned
    call_key: str = ""                               # the tool's own durable call's key (ADR-0011), 64 hex

class ToolAttemptEnd(Exception):                     # ends the attempt: StepResult("failed", AttemptError(failure, message))
    def __init__(self, failure: Literal["timeout", "oom", "transient", "error"], message: str) -> None: ...
```

Runtime rules (M4-5a):
- the chain is `_Hooks(attempt, inner=_Chain(_ToolLedger(…), impl.hooks(call)))`, with each phase run in that order, inside
  the same fenced transaction;
- **wall budget for every step kind:** before each `Prepare.call` and before the tool's own call, the runtime checks
  `ctx.call_seconds(seq) >= step.budget.wall_s` and, when it holds, ends the attempt `budget` (`budget wall_s: …`), a `tool`
  step included. Only the wall term applies to a `tool` step, whose token budget can be zero (`runtime.py`'s `stop_rule` is
  skipped for tool steps today). So a kernel wait on `host_unknown` ends at the step's `wall_s`;
- `prepare` runs after `check_call` and before the tool's own durable call. Its calls take call_seqs from the step's counter
  in the order made, so a re-drive meets the recorded ones first and follows the same path. When it returns
  `{"skip": {"text": str, "status": "error"}}`, the tool's own call is not made and that is the result. It may raise
  `ToolAttemptEnd`, only after one of its calls returned (recorded or fresh), so the outcome is the same on a re-drive;
- `after(body)` runs after `durable_call` returns, before the result text. `ToolAttemptEnd` ends the attempt with its failure,
  and is listed in §6.8's table. `on_issue` never raises it. A re-drive gets the same body, so the same outcome;
- a written entry's `data.lineage[name]` is passed to `register_artifact(lineage=…)` in the finish;
- `ToolCall.inputs` is the same resolution the contract message uses, so a resume (empty `ctx.action`, L-66) gets it from
  the plan;
- **previews:** `input_summaries` calls the filter with `source=f"input:{kind}:{binding.name}"`, where `kind` is the bound
  artifact's kind (the `RunInput`'s, or the producing step's `OutputContract`'s) (M4a §6.3);
- a filtered text that starts with `[withheld: egress_rule_missing:` adds `degrade("egress_rule_missing")`, as
  `egress_filter_missing` does today.

## 5. `sandbox.exec` (Frozen; `tools/sandbox_tools.py`; M4-5)

### 5.1 Arguments and request

```python
class Collect(Frozen):
    name: NameStr                       # a declared output of the step, or a scratch name (artifact.write's rule, M3b §5.2)
    path: Annotated[str, Field(min_length=1, max_length=255, pattern=COLLECT_PATH)]   # Revision 7: CollectItem.path's
                                        # bounds, so a bad path is a validation refusal before any call, never a pydantic
                                        # ValidationError in the thunk; COLLECT_PATH (sandbox_tools.py) is
                                        # ^C(?:/C)*$ with C = (?:[^/.\x00][^/\x00]*|\.[^/.\x00][^/\x00]*|\.\.[^/\x00]+):
                                        # no leading /, no empty, . or .. component (checked with pydantic 2.14.2)
                                        # relative to DSA_OUT, the live session's out_dir (M4a §4.2):
                                        # /work/out/<boot_id>/<run>/<step>/<attempt>/<cell_id of the session's first
                                        # execute>/<path> (boot_id: sandboxd's, M4a §4.2, Revision 6);
                                        # sent as ExecuteRequest.collect and read inside the execute (M4a §3.7), so a cell
                                        # collects only what its own session wrote
    kind: ArtifactKind                  # never "profile.json": only profiler.profile's fixed cell writes that kind
    media_type: str

class SandboxExecArgs(Frozen):          # extra="forbid"
    code: Annotated[str, Field(min_length=1, max_length=100_000)]
    profile: Profile = "small"          # ADR-0008 §1.4: default small; the floor applies
    timeout_s: Annotated[int, Field(ge=1, le=3600)] = 120
    collect: Annotated[tuple[Collect, ...], Field(max_length=16)] = ()
```

The journaled request stays M3b §6.3's `{"tool", "args", "call_id"}`. Everything the tool derives is a pure function of the
attempt, the prepared kernel and the hooks, never in `CallSpec.request` (ADR-0008 §1.4): the session, `cell_id =
ToolCall.call_key` (M4a-D19), the seed `step_seed(plan.pins.seed_root, step.id)`, the inputs, `mask_pii = data_policy !=
"local_only"`, `show = ToolCall.show` (Revision 26: the step attempt's limits, `show_limits(data_policy, max_n=unit_bound(...))`,
M4a §6.1 Revision 17, which the runtime computes once and also passes to the egress filter; `run_cell` without them raises),
and the clamped `t`.

### 5.2 Kernel acquisition, then the execute

**`prepare`: `sandbox.kernel` calls (M4b-D27).** Request `{"image": <step image name>, "image_digest": <its pin>,
"profile": <the agent's profile>}`. Its hooks' `on_issue` computes the floor (§5.4) and records the requested profile (the
larger of the two). The thunk:
- with no profile above `large` for the floor: returns `{"refused": "no_larger_profile"}` without calling sandboxd;
- else `POST /v1/kernels`. `200` → `{"state": "ready", "kernel": <KernelState>}`. `409` or `500` with a `SandboxError`
  body (M4a §3.3) → `{"refused": <code>, "message"}`.
  `202` → when this tool call's previous `sandbox.kernel` body was not `queued`, return `{"state": "queued", "kernel":
  …, "waited_s": 0}` at once; otherwise poll `GET` every `sandbox.poll_s` until the state leaves `queued` (→ ready or
  refused, as above) or the poll bound has passed (→ `{"state": "queued", …, "waited_s": <s>}`). A `404` on a poll
  (sandboxd dropped the entry) creates again.
- **The poll bound** is `min(sandbox.queued_notice_s, step.budget.wall_s − ctx.call_seconds(seq))`, computed at issue, so a
  queued wait overshoots the step's `wall_s` by at most `sandbox.poll_s` (§4's wall rule ends the attempt before the next
  call). The 10-minute notice therefore cannot fire for a step whose `wall_s` is under `sandbox.queued_notice_s`.
- **sandboxd unavailable** (`SandboxUnavailable` on a create or a poll, e.g. during M4a-D7's restart): the thunk treats it
  as "not yet", waits `sandbox.poll_s` and creates again, within the same poll bound. When the bound passes with sandboxd
  still unavailable it returns `{"refused": "unavailable"}`, which maps to `ToolAttemptEnd("transient", "sandbox_error
  unavailable")` (retried per `RetryPolicy.on`).

`on_commit` applies ADR-0008 §1.4's pair rule to the body: `queued` when the attempt's latest admission event is not a
`sandbox.queued` → `sandbox.queued` and a `step.progress` note naming the reason; `ready` when it is → `sandbox.kernel_started`;
`queued` with `waited_s ≥ sandbox.queued_notice_s` and reason `host_commit` or `host_unknown` → one owner notice through the
outbox, dedupe `<run>:<step>:<attempt>:sandbox_wait`. `prepare` repeats the call until `ready` or `refused`; the step's wall
budget bounds the wait (§4's wall rule, which runs before each of these calls; no admission timeout). A `refused` body maps
by its code, the same live and on a re-drive:

| Code | First attempt | Attempt with a floor (an OOM retry) |
|---|---|---|
| `no_larger_profile` | — | `ToolAttemptEnd("oom", …)` |
| `profile_exceeds_budget`, `profile_unavailable` | `{"skip": {"text": "sandbox_error <code>", "status": "error"}}`, which the model can repair (a smaller profile); the text is the client-failure form M4a §6.3 passes under every policy | `ToolAttemptEnd("oom", …)` |
| `disk_low` | `ToolAttemptEnd("transient", "disk_low")`, with `disk_low` appended (§2) | same |
| `unavailable` (above) | `ToolAttemptEnd("transient", "sandbox_error unavailable")` | same |
| `image_not_allowed`, `network_not_isolated`, `host_unpatched`, any other | `ToolAttemptEnd("error", "<code>: <message>")`: no model action can repair it | same |

`ready` returns the body.

**For `profiler.profile`** (a `tool` step: no model can repair anything), `prepare` never returns a `skip`:
`profile_exceeds_budget` and `profile_unavailable` end the attempt `ToolAttemptEnd("error", "sandbox_error <code>")`. Its
execute thunk catches `SandboxUnavailable` and `SandboxRefused` with code `disk_low` or `not_found` and returns `{"refused":
"unavailable", "sent": <SandboxUnavailable.sent>}` (Revision 6, M4a §7), `{"refused": "disk_low"}` or `{"refused":
"not_found"}` as its journaled body, and its `after` maps each to
`ToolAttemptEnd("transient", "sandbox_error <code>")`, so a sandboxd restart, a full disk or a kernel stopped between the
`sandbox.kernel` call and the execute (`404`: evicted, reaped, `project_busy`-stopped, M4a §3.4) is retried, never a
permanent `error`. Any other `SandboxRefused` ends it `error`, named by code. A `404` on an execute means sandboxd never
accepted that key, or dropped it unsent from a queue (its key check runs before the kernel lookup, M4a §3.4, Revision 6),
so no finished cell is thrown away and run again **within the current sandboxd process** (M4a-D19). After a sandboxd
restart a `404` can follow a cell the old process ran, whose CPU goes uncharged, as ADR-0008 §1.4's `on_reissue` allows
(Revision 7). **For `sandbox.exec`** the same `404` raises
`SandboxRefused` `not_found` from the thunk, which is the repairable tool error `sandbox_error not_found` (M4b-D8; its text
passes the filter under every policy, M4a §6.3): the model's next `sandbox.exec` call runs `prepare` again, whose
`sandbox.kernel` call recreates the kernel, and that call's first execute is `kernel_recreated` (M4b-D22). That costs one
tool call, not an attempt.

**The `sandbox.exec` thunk, in order:**
1. `POST /v1/projects/{p}/stage` with the inputs' sha256s. **`sent` is the execute request's only** (Revision 7): a
   `SandboxUnavailable` from this stage call is re-raised with `sent` false, here and in the profiler's thunk, since no
   execute was sent and so no cell can have run.
2. `POST /v1/kernels/{id}/execute` (`ExecuteRequest`, `timeout_s = t`, `cell_id`, `show`, and `collect` = the args'
   `Collect` items as `{path, max_bytes: COLLECT_ASK_BYTES}`, a constant of `sandbox_tools.py`, 268435456, which sandboxd
   clamps to its own `DSA_SANDBOX_COLLECT_MAX_BYTES`, M4a §3.7), then `check_execute_response` (M4a §7). The
   client's read timeout is the step's remaining `Budget.wall_s` at issue plus 30 s (sandboxd bounds each cell itself, M4a
   §3.4). `SandboxProtocolError` is recorded as `error` and never re-issued.
3. On `ok` with `collect`: the response's `collected` items, read by sandboxd inside the execute (M4a §3.7; there is no
   separate collect call, so nothing runs between the cell's write and the read, and a deduplicated re-issue returns the
   same hashes); each sha256 becomes an `OutputEntry(name, alias=f"art://{p}/{run}/{step}/{name}", sha256)` in `written`,
   and `data.lineage[name] = {"cells": [call_key], "image": image_digest, "seed": seed, "inputs": [[name, sha256], …]}`. An
   item with an `error` makes the result `error`: the header's `status` is `error` (the journaled `data.response` keeps
   sandboxd's own status), and the item gets the block `<collect_failed name="<the Collect's name>" code="<its
   CollectedItem.error>"/>` (Revision 6), never free text. The charter therefore writes a file and
   collects it in the same `sandbox.exec` call.
4. **Body:** `{"text": <the blocks below>, "data": {"response": <ExecuteResponse JSON>, "kernel_id", "lineage",
   "media_type", "size"}, "written": [...]}`.

**Text blocks** (M4a §6.3's input; the egress filter parses this format and nothing else):

```text
<exec status="ok|error|timeout|oom|interrupted|lost|refused" count="7" kernel_seq="3" duration_ms="812" mem_peak="1.2 GiB"/>
<output n="1" kind="stream|display|result|error" mime="text/plain|application/vnd.dsa.aggregate+json|image/png" chars="42">…</output>
<written name="chart" sha256="…" size="…"/>
<collect_failed name="chart" code="not_found|not_regular|too_large|outside_work|unreadable|not_run"/>
<note>fresh namespace: variables and DSA_OUT files from earlier cells are gone; recompute from DSA_INPUTS</note>
<note>unseeded generator: use DSA_RNG</note>
```

- Every output body is escaped (`&` → `&amp;`, `<` → `&lt;`, `>` → `&gt;`, in that order) before it enters a block, and
  `chars` is the escaped body's length. So no data value can close a block or open another.
- An `image/png` output's body is `[figure]` (the bytes stay in the journaled response; collect them to publish them).
- **MIME:** from each `display_data` or `execute_result` bundle the thunk emits only `text/plain` (masked in the kernel),
  the aggregate MIME (checked in the kernel, M4a §4.3) and `image/png` (`[figure]`); every other key becomes a block whose
  body is `[mime dropped]` with `mime="text/plain"`. The `mime` attribute is always one of the three fixed literals above,
  never text copied from the output, so a key cannot forge an attribute or an aggregate block.
- A `<collect_failed>` block's `name` comes from the call's args and its `code` from `CollectedItem.error`'s fixed enum
  (M4a §7), so the cell sets neither text; under `redacted` the filter drops `code` (M4a §6.3).
- The fresh-namespace note follows M4b-D22. The generator note is added when `code` matches `default_rng\(\s*\)`
  (M4a-D15). Both are pure functions of the journaled call, so replay gives the same text.
- The thunk always emits this full form, and the journal holds it. Under `redacted` the filter rebuilds what the model sees
  from the fields a cell cannot set (M4a §6.3: `status` and `kernel_seq`, passing aggregates, one error name, one fixed
  marker, `<written name>` and `<collect_failed name>`, the notes).

### 5.3 Hooks and `after`

- `sandbox.exec` `on_issue`: `t = min(timeout_s, floor(remaining / cpus))` and a reservation of `t × cpus` of
  `sandbox_seconds` (ADR-0008 §1.4), where `cpus` is `PROFILES[<ToolCall.prepared kernel profile>].cpus`, the kernel's
  profile as the `sandbox.kernel` call returned it (it may be larger than the request, M4a-D8 e). `t < 1` → `CapExceeded`.
- `on_reissue`, `on_error`: ADR-0008 §1.4, verbatim. `on_error` on `SandboxRefused` with code `disk_low` also appends
  `service.degraded {service: "sandbox", reason: "disk_low"}`.
- `on_commit`, **only when the body holds `data.response`** (an `ExecuteResponse`): insert `core.sandbox_executions`
  (ADR-0008 §1.3 c; `input_bytes` and `inputs` from `ToolCall.inputs`); commit `cpu_s` (and `cpu_s_between` per §1.4);
  append `sandbox.oom`, `sandbox.timeout`, `sandbox.measurement_invalid`,
  `sandbox.cpu_unattributed` and `service.degraded` (`kernel_recreated`, M4b-D22; `disk_low` for an `interrupted` body with
  `error.ename` `DiskLow` or `DiskQuotaExceeded`) as their conditions hold. A profiler body `{"refused": …}` (§5.2) has no
  response: `on_commit` inserts no row and treats the reservation as `on_error` would (ADR-0008 §1.4): a `{"refused":
  "unavailable", "sent": true}` body (a read timeout or reset after the request was sent, so the cell may have run) commits
  the whole reservation flagged `estimated`, and every other `refused` body (`sent: false`, `disk_low`, `not_found`,
  none of which ran a cell within the current sandboxd process; after a sandboxd restart a `not_found` can follow a cell
  the old process ran, uncharged as `on_reissue` allows, §5.2, Revision 7) commits nothing and releases it (Revision 6), so the
  `status NOT NULL CHECK` of ADR-0008 §1.3 c can never fail and roll phase (c) back into a re-issue (ADR-0008 line 444);
  its `disk_low` body still appends `service.degraded` (`disk_low`), as `sandbox.exec`'s `409 disk_low` does (§2).
- `after(body)`: `timeout` → `ToolAttemptEnd("timeout", …)`; `oom` → `("oom", …)`; `lost` → `("transient", …)` (M4b-D8).

### 5.4 Floor and ledger

ADR-0008 §1.4, with M4b-D20's source. The rows are the previous attempt's `core.sandbox_executions` with `oom_killed`, when
that attempt failed `oom` and `step.retry.larger_profile_on_oom` holds. The floor is computed in each `sandbox.kernel` call's
`on_issue` and kept on its hooks object; when it lies above `large`, `on_issue` records `no_profile`, reserves nothing, and the
thunk returns `{"refused": "no_larger_profile"}` (journaled `ok`), from which `prepare` raises `ToolAttemptEnd("oom", "no
larger profile")` (§5.2). W0b adds `PgLedger.step_remaining`:

```python
async def step_remaining(self, conn, run_id: str, step_id: str, attempt: int, caps: Mapping[str, Decimal]) -> dict[str, Decimal]:
    """caps minus this attempt's committed amounts and open reservations, per kind, never below 0 (ADR-0008 row 35)."""
```

### 5.5 Replay (M4-10; cut line, M4b-D21)

`dsa replay <run> --audit --cells`: re-executes each attempt's `sandbox.exec` and `profiler.profile` calls in call order (a
profiler call's cell is its body's `data.code`, §7), through a create (which may reach the project's live kernel, below)
with the journaled `profile` and the pinned image (admitted through the pin file's `allowed`, M4a-D5), sending each execute
with the journaled `timeout_s_used` and `collect` items, and restarting the session before any call whose journaled
`kernel_seq` is 0. **Keys:** the replay never sends a recorded `(session, cell_id)`, because sandboxd answers a key it
holds with the stored body and runs nothing (M4a-D19), and the create is idempotent per (project, language, digest), so it
would reach the live kernel. It draws a fresh replay run id (a new ULID; no row is written for it) **for each journaled
call with `kernel_seq` 0**, uses the session `<replay run id>:<step_id>:<attempt>` and `cell_id = sha256("replay:" +
call_key)` (64 hex), and so restarts a session by a session switch, **never by `DELETE`** (Revision 6): the create reaches
the project's live kernel, a `DELETE` would stop it under a live run's running cell, and a switch waits for that cell
(M4a-D3). It asserts that each restarted session's first execute answers `started` with `kernel_seq` 0, so a
deduplicated answer can never pass as a re-execution. **Every replay execute is checked against the journal** (Revision
7): its `kernel_seq` must equal the journaled one, and `started` must hold exactly where the journaled `kernel_seq` is 0.
A live run's execute on the same kernel switches the replay's session out (M4a-D3), so a mismatch is reported as
`replay_interrupted` for that call, never as an output mismatch, and the replay restarts once from the attempt's last
journaled `kernel_seq` 0 call in a fresh session; a second mismatch ends that attempt's replay `replay_interrupted`. A
call journaled without an `ExecuteResponse` (an error after `SandboxUnavailable`, a `404`, a profiler `refused` body) is
not sent, since whether its cell ran is unknown, and a following call of that session whose `kernel_seq` then disagrees
is reported `unreplayable`, with no restart (a restart meets the same gap). `replay_interrupted` and `unreplayable` are named per call in the audit and are not a pass (Revision 23: a call journaled `oom` or `lost` is not sent either; `not_sent` is named and is not a failure). **Pass:** every collected sha256 and every output equals the
journal's, after the replay's `out_dir` string is replaced by the recorded one, and then each replay `cell_id` by its
recorded `call_key`, in the outputs (the paths differ by `boot_id`, run id and cell id, and the agent's over-bound markers
and `cell_<cell_id>.txt` name the cell id, M4a §4.2; Revision 6). Without `--cells` the journal serves them (M3b §11.3).

## 6. Publishing and the notebook (Frozen; `artifacts/publisher.py`, `artifacts/numbers.py`, `artifacts/notebook.py`; M4-5p, M4-5)

### 6.1 `build_notebook(cells: Sequence[CellRecord]) -> bytes` (pure; M4-5)

nbformat v4.5. `CellRecord` is the cell's code (the journaled request's `args.code` for `sandbox.exec`, the body's `data.code`
for `profiler.profile`, §7) plus the response's fields, `setup_code` included. For
each record in call order: when `setup_code` is set, a code cell with it and metadata `{"dsa": {"setup": true, step_id,
attempt, call_seq, seed, image_digest}}`; then a code cell with the call's `code`, its masked `outputs`, its
`execution_count`, and the metadata `{"dsa": {step_id, attempt, call_seq, cell_id, seed, image_digest, kernel_seq,
profile}}`. A `kernel_recreated` session therefore gets its second setup cell where it ran. **Every cell has an `id`**
(the round-2 review's nbformat 5.11.1 run: a 4.5 cell without one validates only with `MissingIDFieldWarning`, and
`new_code_cell` draws a random one, so `build_notebook` never calls it): `dsa-<attempt>-<call_seq>` for a call's cell and `dsa-<attempt>-<call_seq>-setup`
for its setup cell, which match nbformat's `^[a-zA-Z0-9-_]+$` in 1-64 characters. The notebook metadata is `{"dsa":
{run_id, revision, step_id, attempt, inputs: [[name, sha256], …]}, "kernelspec": {"name": "python3", "display_name":
"Python 3", "language": "python"}, "language_info": {"name": "python"}}` (nbformat 4.5's schema requires `kernelspec`'s
`name` and `display_name`, and `language_info`'s `name`; Revision 5 read). The bytes are `jcs` of the notebook dict, which is valid JSON for nbformat, so the same journal always gives the
same sha256.

### 6.2 The publisher (M4-5p)

A task in `serve()` (M4-7 wires it), woken by `LISTEN run_events` and polling every `publish.poll_s`:
1. Claim: `INSERT INTO core.outbox (dedupe_key, kind, side_effect, consumer, run_id, payload) VALUES ('<run>:publish',
   'publish', 'L1', 'orchestrator', <run>, '{}') ON CONFLICT DO NOTHING` for each `completed` run of tier ≥ T1 without one.
   Then, in **one transaction per run**, take that row `FOR UPDATE SKIP LOCKED` while it is `pending` or `failed` and due,
   take `SAVEPOINT publish` at once, do steps 2-5 under the row lock, and set it `done` (or `failed` with a backoff, step 6)
   in the same transaction. **The row is never
   `in_flight`.** The frozen reconciler's sweep (`_OVERDUE`) treats every `consumer='orchestrator'` row that is `in_flight`
   past its lease as an interrupted L3 write: it would mark the row `unknown` and claim the completed run. A crash rolls the
   transaction back, so the row stays `pending` and is retried; the file writes are idempotent (step 3). This loop takes no
   other kind, and the L3 path never takes `publish`.
2. For the run's final approved revision: each `deliverable` output of each succeeded attempt, and a notebook per step with
   `sandbox.exec` or `profiler.profile` calls (`build_notebook`, put in the CAS, registered `art://<p>/<run>/<step>/notebook`
   at that attempt's binding). Each `report.md` deliverable is replaced by its traced form (§6.3), with the limitations block
   (§6.4) at its top; the traced form is put in the CAS and registered `art://<p>/<run>/<step>/<name>_published` (a name
   matching `NAME`, so the alias passes `ALIAS` and the `core.artifacts.alias` CHECK, which allow no dot in the name), so the
   original stays as written and the published bytes have their own identity.
3. Write under `paths().published(project) / "runs" / run_id`: `<step_id>/<name><ext>` (the extension and the media type
   from the deliverable's kind, `media.published_as`; only `dataset.tabular` reads the registered type, to tell CSV from
   Parquet), `notebooks/<step_id>.ipynb`, and `manifest.json` (`{run_id, revision, digest, degradations, files: [{alias, sha256,
   path}]}`, `jcs`). Write-once per M4b-D11. Then `UPDATE core.artifacts SET published_path` and `artifact.published` per
   file. A `figure.png` whose bytes fail `media.png_ok` is neither written nor sent: `service.degraded {service:
   "publisher", reason: "figure_invalid:<step>.<name>"}` (level `warn`, as `publish_conflict`) is appended and the card
   names it. A `notebook.ipynb` deliverable is opaque (`.bin`, `application/octet-stream`): a cell collects it. The step
   notebooks keep, in a `display_data` or `execute_result` output, only `text/plain`, `image/png`, `application/json` and
   `application/vnd.dsa.aggregate+json` (`build_notebook`: a `text/plain` `[mime dropped]` when it dropped another key and
   has none; `metadata` `{}`); `stream` and `error` outputs as they are. The published `report.md` is neutralised under
   every `data_policy`, on the traced text: each `<` followed by an ASCII letter, `/`, `!` or `?` becomes `&lt;` and each
   `![` becomes `!&#91;`, so no raw HTML, comment, image or URI autolink survives (an email autolink stays a mailto link,
   and a link destination written in `<...>` breaks); other links stay, and a report holding neither
   pattern keeps its bytes. (amended 2026-11-17 by the lead's security fix: the extension and type come from the
   deliverable's kind (`artifacts/media.py`), a figure must pass `png_ok`, a `notebook.ipynb` deliverable is opaque, the
   step notebooks keep only the four output types, the published `report.md` is neutralised)
   A `dataset.tabular` published as `.csv` is written and sent as `media.csv_neutral` of its bytes under every
   `data_policy`, so that a spreadsheet opening it, on the PC or from Telegram, runs no formula. The file is published
   opaque (`.bin`, `application/octet-stream`, its own bytes and alias) when its bytes are larger than
   `media.CSV_MAX_BYTES` (33,554,432, 32 MiB), hold a NUL (a BOM-less UTF-16 or UTF-32 file of ASCII text is valid UTF-8
   but splits its fields at NULs), are not strict UTF-8 (one leading BOM allowed), or start (after the BOM) with a first
   line `sep=` in any case whose fifth character is the apostrophe, `=` or missing. A CSV over the cap is not read for
   formulas and is named as a failed figure is: `service.degraded {service: "publisher", reason:
   "csv_too_large:<step>.<name>"}` (level `warn`) and a card banner, never a manifest or report degradation. Separators
   are `,`, `;`, a tab and the fifth character `c` of a first line that starts with `sep=` in any case, whatever follows `c`
   on that line (Excel takes that hint, else the system's list separator, `;` in many locales; LibreOffice and Google Sheets
   detect `,`, `;` or a tab); a line ends at CRLF, LF or a lone CR. A field start is each line's start (after the BOM) and
   the position after each separator, quoted or not. There every run of `"` and spaces is skipped, in any order, and one
   apostrophe goes before the character when it is `=` or `@`; or `+` or `-` when a `"` was skipped (a spreadsheet reads a
   quoted value whole, across separators and line ends); or `+` or `-` whose run is not plain numbers: after a separator
   `s` the run is the text up to the next `s` or the line end, plain when it is one number `N =
   [+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?` (`\d` any Unicode decimal digit); at a line start, where every separator splits,
   it is the rest of the line, plain when it is `N(S N?)*` (`S` any separator). A tab or a CR is no trigger of its own. A
   CSV with no such field start keeps its bytes and its alias; when the bytes change they are registered `<name>_published`
   as a report's are, so the manifest, `artifact.published` and the document's dedupe key carry the sha256 of the written
   bytes, and the CAS original keeps its own. The function is deterministic, so a re-publish after a crash writes the same
   bytes. **Known costs:** a line whose first field is a signed number followed by a field that is not a plain number gets
   the apostrophe (`-0.5,a` becomes `'-0.5,a`); so does a quoted signed number (`a,"-2"` becomes `a,"'-2"`, and `"-1,5"`)
   and a signed number with a space in its run (`a,-1 ` becomes `a,'-1 `); a CSV over 32 MiB, or holding a NUL, is opaque.
   Two choices of the implementation, both stricter than round 3's ruling and kept by round 4's: a hint naming the
   apostrophe publishes the file opaque (that separator would split each apostrophe off its formula), and the line-start
   check splits the run at every separator character, so a hint naming a character of a number (a digit, `.`, `e`, `E`,
   `+`, `-`) can only add apostrophes (matched literally, `N(S N?)*` backtracks exponentially on such a hint). Memory and
   time: `csv_neutral` walks the bytes in a few linear passes (the NUL scan, the ASCII and UTF-8 checks, the lazy field-start
   walk and its run checks), with no per-line or per-field state, and writes its output once, so its peak is about the
   output's size on top of the input (below 6 times the input for every shape, pinned by tracemalloc tests at a scaled-down
   cap). Its time is linear and is spent in the publisher's thread with the publish transaction open. Measured on the
   owner's PC for 32 MiB (rounds 4 and 5, 2026-11-18): the worst shape found is a hint naming `+` or `-` followed by that
   sign repeated (`sep=+`, a line end, then `+` repeated: every byte is a field start that needs its run checked and an
   apostrophe), 98 to 107 s over the runs, so a timeout or watchdog must allow two minutes for one CSV at the cap; `-,`
   repeated takes about one minute (57 to 66 s), and a file with few field starts to check a few seconds. (amended
   2026-11-17 by the lead's security fix: the CSV rule (ruling 3, finding C4 with Revision 17's close checks V3 and K3),
   and finding B2-3's wording for `published_as` and the report's autolinks; round 4, ruling 1: the quote and space skip,
   the hint in any case, the NUL, `=` and bare hints, the cap and its reason; round 5, ruling 3: the measured time bound
   and its shape)
4. If the run has `reply_to`: `result_t1_card` (dedupe `<run>:result:t1`); then, only when the run's `data_policy` is
   `cloud_ok`, one `tg.document` per written file (figures with `as_photo`), dedupe `<run>:doc:<sha256[:16]>`, at most
   `t1.result_documents_max`. Under `local_only` (M4b-D28) and `redacted` the card carries no report text and no
   `tg.document` is enqueued: `report.md`, `result.json` and `figure.png` are written by the analysis code, which can print
   data rows into them as into a step notebook or a table, and a `profile.json` can hold a flagged column's values as its
   labels. Every file is still written and in the
   manifest; under `redacted` the card's `Files:` line counts every file in the manifest as kept on the PC (§8;
   `manifest.json` itself is not counted, nor a file skipped by `publish_conflict`, which is not written). The policy read
   is `core.runs.data_policy`: the project's, copied when the run is created (`lifecycle.create_run`), never changed by
   code afterwards, and the one the engine, the egress filter and the compiled plan read. (amended 2026-11-17 by the lead's security fix: what a `redacted` run sends, ruling 1; round 4,
   ruling 2: a `redacted` run sends no file and no report text until the owner rules otherwise)
5. Mark the row `done` with `{files: n}`, in step 1's transaction.
6. **Any error in steps 2-5**, a database error (which aborts the transaction) or a Python one alike, runs `ROLLBACK TO
   SAVEPOINT publish`. That undoes every row, event and outbox insert of steps 2-5, while the files already written stay
   (write-once, so a retry finds the same bytes). Then, in the same transaction, the row is set `failed` with `attempts + 1`
   and `next_attempt_at` a backoff of `publish.poll_s` times its attempts, and the transaction commits. It is retried, and
   only the successful pass appends `artifact.published`, so no event is duplicated. A `SyncedFolderError`, or a third
   consecutive failure, also appends `service.degraded {service: "publisher",
   reason: "publish_failing"}` once and, when the run has `reply_to`, enqueues `result_t1_card` without files and with that
   banner (dedupe `<run>:result:t1`, so a later success sends no second card; the folder line then reads "not published
   yet").

### 6.3 T1 number floor (`artifacts/numbers.py`; M4-5p; M5's `report.numbers_traced` supersedes it)

```python
def trace_numbers(text: str, sources: NumberSources) -> tuple[str, tuple[str, ...]]: ...   # pure -> (text', untraced)

@dataclass(frozen=True)
class NumberSources:
    values: tuple[float, ...]           # finite numbers from the sources below, deduplicated and sorted
    p_values: tuple[float, ...] = ()    # the p sources below, deduplicated and sorted
    p_primary: tuple[float, ...] = ()   # the top-level "p" of each collected result.json: the primary test's p (M4-7c)
```

- **Sources** (`number_sources(run) -> NumberSources`, read by the publisher): every number in the run's journaled
  `sandbox.exec` outputs (`stream` text, `display_data` and `execute_result` `text/plain`, aggregate JSON values), in every
  collected JSON artifact whose lineage has `cells`, in the compiled plan's params, and in the run's request text. Never a
  number in model-written text. **p sources** (`p_values`): only the values under a key matching `^(p|p_value|pvalue)$` or
  ending `_p`, at any depth, in those collected JSON artifacts (the charter puts every p-value in `result.json` under such a
  key, M4-7c). **`p_primary`:** the value under the top-level key `p` of each collected `result.json` artifact whose lineage
  has `cells`; the charter puts the primary test's p there and nothing else (diagnostics go under `<name>_p`).
- **Tokens:** a number is `\d{1,3}(,\d{3})+` or `\d+`, with an optional `.\d+`, or a leading-dot decimal `.\d+` (`p = .027`,
  `d` = its digit count), then an optional exponent; it is not preceded by a word character or `.` and not followed by a word
  character. A sign (`+`, `-` or U+2212 `−`) belongs to it only at the start of the text or after whitespace or one of
  `( [ = < > ≤ ≥ , ;`; so a `-`, `–` or `−` between two digits is a range separator (`CI 0.12-0.45` gives `0.12` and `0.45`).
  A unit may follow after at most one space: `%`, or `pp`, `percentage point(s)` or `percentage-point(s)`. The lower bound
  of a range (`a to b`, `a–b`, `a-b`) takes the unit of its upper bound (`−0.07 to +0.77 pp`). Not tokenised: ISO dates and
  times, list markers at a line start (`1.`, `2)`), step ids, `art://` URIs, sha256 hex, and digits inside identifiers (`x2`,
  `H0`).
- **Traced:** a number `v` printed with `d` decimals in its mantissa and exponent `e` (0 when it has none) is traced when
  some source `x` has `|x − v| ≤ 0.5 · 10^(e−d) · (1 + 1e−9)` (a tolerance, not `round`, whose binary half-even result gives
  `round(2.675, 2) == 2.67` in this venv), with `v` signed as printed; for a percentage or percentage points, `x × 100` or
  `x` itself. So `2.1e-8` needs a source within `5e-10` of it, and `3e-9` one within `5e-10`. **p tokens:** a number at the end of a match of
  `P = r"(?i)\bp(?:[-_ ]?(?:values?|adj(?:usted)?))?\b(?:\s*(?:" + OPS + r"))?\s*(?=[+\-−]?(?:\d|\.\d))"` with
  `OPS = r"=|<|≤|>|≥|:|≈|~|,|\bof\b|\bis\b|\bwas\b|\bat\b|\bunder\b|\bbelow\b|\babove\b|\bequal(?:s|\s+to)?\b"` (the
  operator is optional) traces only against `p_values`, never against `values`, so a data value or a param (`alpha =
  0.05`) never traces a p claim, whatever the phrasing (`p-value: 0.05`, `p of 0.05`, `p ≈ 0.05`, `p-value 0.05`, `(p
  0.05)`, `two-sided p 0.05`, `p-value under 0.05`, `p value equal to 0.05`); `P(X<Y) = 0.71`, `Hedges g = 0.71`, `step 2`
  and `the top 5 %` hold no p token (the round-3 review's 20 cases, re-run in this revision). Only the operators `<` and
  `≤` make an inequality below; a claim with `under` or `below` must trace as a plain p number. **Inequalities:** only a p token after `<` or `≤` with bound
  `0 < b ≤ 0.05` is traced by inequality, and only by a `p_primary` value `x` with `0 ≤ x < b` (`≤` for `≤`; an analytic p
  that underflows to `0.0` supports `p < .001`): the APA convention of reporting a small p-value as `p < .001` (APA
  Publication Manual, 7th ed., §6.36). A diagnostic's p (`srm_p`, a dispersion or Schoenfeld test) never traces an
  inequality. Every other bound, and any number after `>` or `≥`, must trace as a plain number (a p token against
  `p_values`). `1.2 × 10^-5` tokenises as `1.2`, `10` and `5`, which are removed; the charter forbids that notation.
- **Limit:** outside p tokens, the floor checks values, not labels (§13).
- Each untraced number is replaced by `[untraced number removed]`, and a final "Numbers removed" heading lists them in order.
  When `(`, `[` or `:` directly follows the removed number, a backslash goes between the marker and it, so the marker's
  brackets never open a link, an image or a reference definition with what follows (amended 2026-11-18 by the lead's
  security fix, round 6; an author-written definition labelled with the marker itself stays possible, a link as §6.2's
  "other links stay" allows). The run's degradations gain `numbers_untraced:<n>` when `n > 0`.

### 6.4 Degradations (M4-5p; M4b-D26)

`degradations(run) -> tuple[str, ...]`, sorted, from the run's events and records:
- every `service.degraded` reason (`kernel_recreated`, `disk_low`, `egress_rule_missing`; the publisher's own, card only,
  below);
- `checks_not_run:<ids>` (ids sorted, comma-joined) from `check.warn` events whose detail is `check not available until M5-2`
  (the runtime's text, `runtime.py`), excluding the id `critic`;
- `not_reviewed` when a `check.warn` with id `critic` has that detail;
- `numbers_untraced:<n>` (§6.3);
- from every `MethodChoice` the run's `tables.evaluate` steps recorded (`plan/ir.py`): `method_tie:<choice_id>` when `tie` is
  true, and `method_inputs_missing:<choice_id>:<paths>` (paths sorted, comma-joined) when `missing_inputs ∪
  decisive_nulls(table, choice.inputs)` is not empty. `evaluate_table` treats a null input as present (`tables.py`: "a null
  input is present"), and it and its reference evaluator stay as M3a froze them. So the publisher computes, purely, the
  condition paths that hold null and alone kept a row above the winner from matching:
  ```python
  def decisive_nulls(table: DecisionTable, inputs: Mapping[str, Json]) -> tuple[str, ...]:
      winner = evaluate_table(table, inputs)["rule_id"]; out: set[str] = set()
      for row in table.rows:
          if row.get("rule_id") == winner: break
          cells = {c: parse_cell(row[c]) for c in table.conditions}
          blocked = [c for c, cell in cells.items() if not cell.matches(*_get_path(inputs, c))]
          if blocked and all(_get_path(inputs, c) == (True, None) for c in blocked): out.update(blocked)
      return tuple(sorted(out))
  ```
  The table is `catalogue.tables[choice.table]`; a `digest` that differs from the choice's gives
  `method_inputs_unchecked:<choice_id>` instead. Checked on the shipped table: a continuous two-arm unpaired input with
  `skew_severe` null gives `("profile.skew_severe",)`, a binary one with `min_expected_count` 9 gives `()`, and with it null
  `("profile.min_expected_count",)`. M4 has no `method.select` (M5-3), so a tie is never resolved at T1;
- **the method actually run** (Revision 5): each executor's collected `result.json` carries a top-level `method_used`, a
  table literal or `none` (M4-7c's charter, §11.1). Against the `MethodChoice` of the select step it depends on, in this
  order (Revision 6), at most one reason per choice: **for a tie choice**, nothing when `method_used` is `none` or there
  is no `result.json`, else `method_deviation:<choice_id>` (`method_tie` is already named above); **for any other choice**,
  `method_not_run:<choice_id>` when `method_used` is `none` (a constant sample, or a non-finite result with no usable
  fallback, §11.1); else `method_fallback:<choice_id>` when `out.fallback` is not `none` and `method_used` equals it (the
  charter allows it only on §11.1's fallback trigger); else `method_deviation:<choice_id>` when `method_used` differs from
  `out.test` or is missing. The reason carries only the choice id, never text a cell wrote;
- `params_defaulted:<names>` (sorted, comma-joined) from the `question.defaulted` events of the `t1_params:<cookbook_id>` batch
  of the selected cookbook (M4b-D4; another candidate's batch did not reach the plan): the values the owner never answered;
- `limitations_missing` when a published `report.md` has no line `## Assumptions and limitations`, or, in a run whose plan
  has a `profiler.profile` step, that section has no line starting `Unit of analysis:` (a pure check on the traced text;
  M4-7c's charter requires both: the line names the unit each row is, and, when no `unit_column` was given, states that
  rows are assumed independent).

`degradations` for `report.md` and `manifest.json` exclude every `service: publisher` reason (`publish_conflict`,
`publish_failing`, `figure_invalid:<step>.<name>`, `csv_too_large:<step>.<name>`), which go only on the card (amended
2026-11-17 by the lead's security fix: `figure_invalid`, and in its round 4 `csv_too_large`, join the publisher's card-only
reasons). So a retry after a partial write rebuilds the same report and manifest bytes,
and write-once (M4b-D11) never conflicts with the run's own files. They are written as a "Limitations of this run" block at
the top of each published `report.md`, into `manifest.json`, and, with the publisher's reasons, as banner lines on the result
card after its cut (§8).

## 7. `profiler.profile` and `DataProfile` (Frozen; `services/profiler.py`, `images/ds-py/dsa_kernel/profile.py`; M4-7p)

`profiler.profile` is a `tool` step (M3a §2.3's `$profile` source). Its args are the shipped cookbooks':

```python
ColumnName = Annotated[str, Field(min_length=1, max_length=256)]   # a header as the file has it ("Group", "Revenue (USD)"),
                                                                   # as ColumnProfile.name; `column_ref` params accept any string
class ProfileArgs(Frozen):              # extra="forbid"
    dataset: NameStr                    # an input of the step
    outcome_blind: Literal[True] = True # v1 profiles are always outcome-blind (M4b-D18)
    arm_column: ColumnName | None = None
    unit_column: ColumnName | None = None
    outcome_column: ColumnName | None = None
    value_columns: tuple[ColumnName, ...] | None = None   # the wide layout: one column per arm (M4b-D18); None is ()
    declared_outcome_type: Literal["continuous", "ordinal", "binary", "count"] | None = None   # the cookbook's outcome_type param
    paired: bool | None = None          # the cookbook's paired param ($params.paired); true needs unit_column in the long form
```

Every optional arg accepts null, because a cookbook's unused `$params` resolve to literal nulls at compile time and the
runtime drops nulls only from `tables.evaluate` inputs (`runtime.py`); `value_columns: null` reads as `()`.

Exactly one layout is given: the long form (`outcome_column`, with `arm_column` when there are arms) or the wide form
(`value_columns`, at least two, and neither `arm_column` nor `outcome_column`); anything else raises
`ToolAttemptEnd("error", "profile_args: …")`. `paired: true` in the long form without `unit_column` raises
`profile_args: paired long form needs unit_column`. **Units in the long form:** with `paired: true`, a (unit, arm) pair
with more than one non-null outcome raises `profile_args: duplicate unit <sha256(unit)[:8]> in arm <sha256(label)[:8]>` (hashes, never values), so
the differences are well defined. With `paired` false and `unit_column` given, a unit with more than one row raises
`ToolAttemptEnd("error", "clustered_units: <n_units> units for <n_rows> rows")`: rows of one unit are not independent
(design effect `1 + (m − 1)ρ`, Kish 1965 *Survey Sampling*; analysis unit against randomisation unit, Kohavi, Tang & Xu
2020 *Trustworthy Online Controlled Experiments* ch. 18; the delta method, Deng, Knoblich & Lu 2018 KDD), so T1 refuses by
name and cluster-robust methods wait for M5. Without `unit_column` the profiler cannot see clustering, and the charter makes
the report say so (§6.4's `Unit of analysis:` line). **Wide
form:** `arms.column` is the reserved name `layout_wide`, `arms.counts` maps each value column to its non-null count,
`k = len(value_columns)`; `outcome.column` is `layout_wide` and `outcome` is computed on the pooled values of the value
columns; those columns' `ColumnProfile.numeric` is null. **Long form:** `arms.counts` maps each arm label to the number of
rows with a non-null outcome. **`n_min`** is the smallest count, except when `paired` is true: then it is the number of
complete units, those with a non-null outcome in every arm (wide: rows non-null in every value column; long: `unit_column`
values with a non-null outcome under every arm). So the long and wide forms of the same data give equal `arms.k`,
`arms.counts` (by arm), `arms.n_min` and `outcome.*` except `outcome.column`, missing values included.

**Mismatch, only on a real contradiction.** With `declared_outcome_type` set, the profiler raises `ToolAttemptEnd("error",
"outcome_type_mismatch: declared <a>, data <reason>")`, and no test runs, when: `binary` is declared and the outcome has
more than two distinct non-null values; `continuous` is declared and it has exactly two; `continuous` or `count` is declared
on a non-numeric column; `ordinal` is declared on a non-numeric column (`declared ordinal, data non-numeric labels (order
unknown)`); or `ordinal` or `count` is declared and a value is non-integral (or, for `count`, negative). A small sample is
not a contradiction: a `binary` outcome with one observed level passes (its `min_expected_count` is 0, which routes it to
`bin2_sparse`), and an `ordinal` or `count` outcome with exactly two integral values passes. An outcome with no non-null
value, or a non-binary declared type with fewer than two distinct non-null values, raises `ToolAttemptEnd("error",
"outcome_constant: <n> distinct values")`. A whole-number column read as float64 because of one empty cell (pandas holds NaN only in
floats, checked with `read_csv`; pyarrow's `to_pandas` casts integer columns with nulls the same way, per its "Pandas
Integration" docs, not run here) contradicts nothing.

It runs one fixed cell through §5's `prepare` and thunk (the same hooks and ledger): `from dsa_kernel.profile import
profile; import json; profile(DSA_INPUTS[<dataset>], out=DSA_OUT / "profile.json", sample_rows=<n>,
args=json.loads(<repr of jcs(args)>))`. **The args enter the cell only as `repr()` of their JCS text, parsed by
`json.loads` in the cell**, never interpolated as code, because column names are free text (`ColumnName`). `n` is
`profile.pii_sample_rows` read at issue, and `pii.scan` reads the first `n` non-null values of each string column, so the
sample is deterministic. The body records the exact cell source as `data.code`, so the cell is in the step's notebook (§6.1,
FR-20) and `--cells` re-executes it (§5.5). **The same execute collects `profile.json`** (`ExecuteRequest.collect`, M4a §3.7;
the one caller allowed that kind), and the tool validates it as `DataProfile`, raising `ToolAttemptEnd("error", …)` when the
file fails the model **or when its `input`, `sha256`, `image_digest` or `profiler` differ from what the tool knows** (the
step's dataset name, that input's sha256 from `ToolCall.inputs`, the step's pinned image, and `dsa_kernel.profile
<profiler_version>` of the pin file's `allowed` entry for that image id, M4a §5; an entry whose `profiler_version` is null
ends the attempt `error`, `profiler_unavailable`), so a profile is never taken on the cell's word for its own provenance
(M4a §6.3), and a run pinned before a rebuild compares against its own image's version (M4a-D5).

```python
class NumericSummary(Frozen):
    q25: float; q50: float; q75: float; mean: float   # finite (JCS)
    std: float | None                   # null when n_non_null < 2 (a one-value std is NaN, which JCS refuses)
    min: float | None = None; max: float | None = None            # null under redacted (M4a §6.3), so the filtered
                                                                  # profile still validates against data_profile.v1.json
DtypeFamily = Literal["bool", "int", "float", "decimal", "string", "binary", "date", "time", "timestamp", "duration",
                      "dictionary", "null", "other"]   # the pyarrow type's family (pyarrow.types.is_*), never its free text

class ColumnProfile(Frozen):
    name: Annotated[str, Field(max_length=256)]
    dtype: DtypeFamily
    role: Literal["id", "time", "numeric", "categorical", "text", "bool", "other"]
    n_non_null: NonNegInt
    n_null: NonNegInt
    n_unique: NonNegInt | None
    numeric: NumericSummary | None      # numeric columns with n_non_null >= 1 only
    pii: tuple[str, ...] = ()           # presidio entity types, sorted; never a value

class OutcomeProfile(Frozen):
    column: ColumnName                  # the outcome column as the file names it, or "layout_wide"
    type: Literal["continuous", "ordinal", "binary", "count", "time_to_event"] | None
        # v1's fixed rule: "binary" iff exactly two distinct non-null values; "continuous" iff numeric with more than two
        # distinct non-null values and at least one non-integral value; otherwise None (a whole-number column, int64 or
        # float64, is None: the data cannot tell interval from ordinal or count). A scale the data cannot settle is a
        # cookbook param (M4-7c), and the select step reads the declared type, never this one
    skew_severe: bool | None            # before the lock, |Fisher G1| > 2 alone (bias-adjusted G1, scipy skew(bias=False)),
                                        # whatever `type` is, for a numeric outcome with more than two distinct non-null
                                        # values: for an unpaired design |G1_w| > 2, the pooled within-arm skewness
                                        # (ADR-0013: each arm's k-statistics of its own mean-centred values, over arms with
                                        # at least 3 values, weighted by n_i - 2 and n_i - 1; Fisher's G1 with one arm or no
                                        # arm column); when `paired` is true and k == 2, |G1| > 2 on the
                                        # within-unit differences (second arm minus first, wide by value_columns order,
                                        # long by sorted label) over complete units, null for k > 2. Null otherwise, and
                                        # null whenever the sample it is computed on (unpaired: the values of the arms with
                                        # at least 3) has fewer than 5 values, is
                                        # numerically constant (max - min <= 1e-9 * max(1, max |value|); unpaired: every such
                                        # arm constant, whatever the arm means), or gives a
                                        # non-finite G1: abs(nan) > 2 is False and scipy gives 0.0 at n = 2, so a
                                        # natural implementation would say false. §6.4 names a null that decided a row. The robust-z outlier share of SKILL §1 is
                                        # computed within groups after the lock (M5): on pooled values it fires on unequal
                                        # variances (M4b-D18, §14)
    min_expected_count: float | None    # binary only: min_i n_i * min(p, 1 - p), p the pooled rate (Cochran 1954)

class ArmsProfile(Frozen):
    column: ColumnName                  # the arm column as the file names it, or "layout_wide"
    k: PosInt
    counts: dict[Annotated[str, Field(max_length=64)], NonNegInt]   # rows with a non-null outcome per arm (wide: non-null
                                                                     # values per column), at most 20 arms; no outcome statistic
    n_min: NonNegInt                    # min(counts), or complete units when paired (above)

class DataProfile(Frozen):              # data_profile.v1.json; golden contracts/golden/data_profile.v1.json
    schema_v: Literal[1] = 1
    input: NameStr
    sha256: Sha256Str
    media_type: Annotated[str, Field(pattern=r"^[a-z0-9.+-]{1,63}/[a-z0-9.+-]{1,63}$")]
    n_rows: NonNegInt
    columns: Annotated[tuple[ColumnProfile, ...], Field(max_length=PROFILE_MAX_COLUMNS)]  # file order
    outcome_blind: Literal[True] = True
    outcome: OutcomeProfile | None = None
    arms: ArmsProfile | None = None
    profiler: Annotated[str, Field(pattern=r"^dsa_kernel\.profile \d+\.\d+\.\d+$")]
    image_digest: ImageDigestStr

PROFILE_MAX_COLUMNS = 2000              # a fixed definition of data_profile.v1; for a wider input the kernel module
                                        # raises ValueError("profile_too_wide: <n> columns"), and the tool ends the
                                        # attempt ToolAttemptEnd("error", "profile_too_wide")
```

No field holds a statistic of the outcome by arm or by any other grouping (M4b-D18). Under `redacted` the filter keeps
`arms.counts` whole (M4a §6.3, §13.7).
Column names come from here for `column_ref` checks (L-65), whose named `check.warn` then stops for profiled inputs. The ML
paths that `ml.tabular_classification` and `cv_scheme.csv` read (`target`, `time_index`, `groups`, `categoricals`, `text`)
arrive in M5 as additive fields (§13).

## 8. Cards and commands (Frozen; `gateway/`; M4-9)

```python
def run_header(run_id: str, revision: int | None, step_id: str | None = None) -> str: ...   # "#7Q2KXM · rev 2 · viz.chart.plot"
def t1_accepted_card(chat_id: int, run: RunView, *, cookbook: str, budget_usd: float, eta_p50_s: float | None,
                     eta_p80_s: float | None, reply_to_message_id: int | None = None) -> TgSend: ...   # Track kind "notice"
def result_t1_card(chat_id: int, run: RunView, *, text: str | None, folder: str | None, degradations: Sequence[str],
                   reply_to_message_id: int | None = None, kept: int = 0) -> TgSend: ...              # Track kind "result"
def cut_text(text: str, limit: int) -> str: ...      # pure; below
```

- `gate_card`, `gate_settled_edit`, `gate_restored_edit`, `question_card` and the two cards above start with `run_header`
  (M4b-D17).
- An ETA line reads `ETA ~<p50>–<p80> (rough estimate, cookbook prior)`, or `ETA unknown` when there is no prior. A cost line
  reads `Budget cap $<x>`.
- `result_t1_card`'s text is the first published `report.md`'s traced body (§6.3) **without** the §6.4 Limitations block,
  through `cut_text(text, t1.result_text_chars)`: cut at the last paragraph or sentence boundary before the limit; when there
  is none, at the last whitespace before the limit; never inside a token; followed by `… (full report in Files)`. Then `Files: workspace\projects\<p>\runs\<run>\` (or "not published yet"), then one banner
  line per degradation (§6.4, the publisher's reasons included). The banners come after the cut, never count toward the
  limit, and appear once. Under `local_only` (M4b-D28), `text` is None: the card has the header, the status, the banners and the
  folder only. Under `redacted` (§6.2 step 4) `text` is None too, and the `Files:` line ends ` (kept on the PC under
  redacted: <n> files)` (`1 file` for one), `kept=n` counting every file in the manifest; with `kept=0` (the default, and always
  under `cloud_ok` and `local_only`) the line is unchanged. (amended 2026-11-17 by the lead's security fix: the kept count,
  ruling 1; round 4, ruling 2: under `redacted` no file is sent, so every file in the manifest is counted, and there is no text)
- **`tg.document`** (`outbox_consumer.py`): `send_document` (or `send_photo` when `as_photo`) from
  `paths().workspace / published_path`, opened read-only. The gateway's `HTTPXRequest` gets `media_write_timeout =
  DSA_TELEGRAM_MEDIA_TIMEOUT_S`. A missing file settles `failed` with no retry, as `BadRequest` does (M2a §9.2).
- **Problem cards** (`outbox_consumer.py`): `problem_card` prints the failure message (the last attempt's
  `error.message`, which can quote a data value), and the frozen reconciler builds and enqueues it, so the rule applies at
  send time. For a `tg.send` whose `track.kind` is `problem`, the consumer reads the run's (`track.run_id`) `data_policy`
  from `core.runs`, the column the publisher reads. Under `local_only` or `redacted`, a text of more than one line is sent
  as its first line (the glyph, the title, the ref and "failed.") followed by a newline and `The details stay on the PC
  under <policy>: open the run in the console or the logs.`, with the same buttons. A one-line card (paused) and a
  `cloud_ok` run's card are sent unchanged. A run with no row fails closed: it is treated as `local_only` and an error is
  logged. The transform is deterministic, so a replay of the same row sends the same text; the stored outbox payload and
  the dedupe key stay as enqueued, and the render sha recorded in `core.tg_messages` is `card_sha` of the text actually
  sent. Only a problem card is transformed: a result, notice or gate card is sent as enqueued. The progress card and the
  status widget follow the next bullet, a cancelled gate's or question's card the one after it. (amended 2026-11-17 by the
  lead's security fix: no free error text on the problem card under `local_only` or `redacted`, ruling 2; round 4: its scope)
- **Progress card and status widget** (`outbox_consumer.py`, `CardFollower`): the follower reads the run's `data_policy`
  with the run's row (`core.runs`, the column the publisher reads). Under `local_only` or `redacted`, when the folded state
  holds `run.failed`'s reason (`<reason>: <message>`, which can quote a data value), the text card and the widget are
  rendered from a copy of that state whose error is the problem card's sentence `The details stay on the PC under
  <policy>: open the run in the console or the logs.`, so the text card's `⚠️` line and the widget's `err` and caption
  line show that sentence; `cloud_ok` renders as before. The render sha recorded in `core.tg_messages` is that of what is
  shown. (amended 2026-11-17 by the lead's security fix, round 4, ruling 3)
- **Cancelled gate and question cards** (`engine/gates.py` `_cancel`, `engine/questions.py` `cancel_where`): the card edit
  of a cancelled gate (`🚫 Cancelled. <note>`) or question (`➖ Cancelled: <note>`) is a `tg.edit`, which the consumer sends
  as enqueued, so the rule applies where the engine builds it. The note is the first 100 characters of
  `questions.shown_reason(conn, run_id, reason)`, read once by each of the two functions: the cancel reason under `cloud_ok`, and under
  `local_only` or `redacted` the problem card's sentence `The details stay on the PC under <policy>: open the run in the
  console or the logs.`, because the reason is the attempt's `error.message` or the run's `<reason>: <message>` when a
  failure ended it and can quote a data value. A run with no row reads as `local_only` (it fails closed). The
  `gate.cancelled` and `question.cancelled` events keep `reason[:140]` for the console under every policy. **Cost:** under
  `local_only` and `redacted` a benign reason ("run ended", "attempt succeeded") is replaced by the sentence too. (added
  2026-11-18 by the lead's security fix, round 5, ruling 1, finding A4-1)
- **`/task <request>`** (`handlers.py`): exactly `/ask`'s path with `tier="T1"`; listed in `COMMANDS` and the guide. `/plan`,
  `/project` and `/budget` are not added (M4b-D16).

### 8.1 `/inbox`: hand-dropped files (Frozen; Revision 8; `gateway/inbox.py`, `handlers.py`, `config.py`, `store.py`; M4-9)

```python
# gateway/inbox.py
DROP_MAX_DEPTH = 8          # directories below drop/ (DROP_PATH allows 9 components)
DROP_SCAN_MAX = 2000        # entries one scan visits; past it the scan stops and the card says so
DROP_LIST_MAX = 20          # files on the card, newest first
DROP_TEMP = re.compile(r"(?i)^(?:~\$.*|.*\.(?:tmp|temp|part|partial|crdownload|download)|desktop\.ini|thumbs\.db)$")

@dataclass(frozen=True)
class DropFile:
    inbox_path: str         # "drop/<relative path>", POSIX, NFC, fullmatches DROP_PATH
    size_bytes: int
    mtime_ns: int
    ref: str                # drop_ref(inbox_path, size_bytes, mtime_ns)

@dataclass(frozen=True)
class DropScan:
    files: tuple[DropFile, ...]          # candidates, newest mtime first, then by inbox_path
    skipped: Mapping[str, int]           # reason → count (below); never a file's name

def drop_ref(inbox_path: str, size_bytes: int, mtime_ns: int) -> str: ...
    # sha256(f"{inbox_path}\0{size_bytes}\0{mtime_ns}".encode()).hexdigest()[:6]
def scan_drop(inbox: Path, *, max_bytes: int) -> DropScan: ...                 # one pass; blocking, run via asyncio.to_thread
def hash_drop(inbox: Path, f: DropFile) -> tuple[str, int]: ...               # streamed; blocking, run via asyncio.to_thread
```

- **The ref, not a number.** `use` names a file by the 6-hex `ref` the card shows, because a list number shifts when a file
  arrives between the card and the command. The ref binds the path, size and mtime, so a file that changed after the card
  no longer matches it, and two files sharing a ref at `use` time give "ambiguous", never a guess.
- **The scan** walks `inbox / "drop"` with `os.scandir`, never following a link: an entry that `is_symlink()` or
  `is_junction()` (Python 3.12; an NTFS junction on a Windows host) → `link`; a directory (`is_dir(follow_symlinks=False)`)
  whose `st_dev` differs from `drop`'s → `other_device` (a mount, or a reparse point the bind mount shows as a directory),
  deeper than `DROP_MAX_DEPTH` → `too_deep`, else descended; a regular file (`is_file(follow_symlinks=False)`) → a
  candidate; anything else (FIFO, socket, device) → `special`. A component starting with `.` → `hidden`, and a hidden
  directory is not descended (Drive's `.tmp.drivedownload` and `.tmp.driveupload`, a `.part-*` file); a file name matching
  `DROP_TEMP` → `temporary`; an `inbox_path` that is not NFC, does not encode as UTF-8 (a surrogate escape) or does not
  fullmatch `DROP_PATH`, or a file name over 255 characters → `name`; size 0 → `empty`; size above `DSA_INBOX_MAX_BYTES` →
  `too_large`. A directory that cannot be listed → `unreadable`, and none of its files are listed (fail closed). The walk
  stops after `DROP_SCAN_MAX` entries → `truncated`. A missing `drop` folder is not created (the gateway may get it
  read-only, §14): the card says to create it.
- **`/inbox`:** scan, sleep `DSA_INBOX_SETTLE_S`, `os.lstat` each candidate again; one that vanished or whose size or
  `st_mtime_ns` changed → `arriving`. Then `GatewayStore.used_drop_files(paths) -> set[tuple[str, int, int]]` (one query on
  `core.inbox_drop_used` for the candidates' paths) drops each used `(inbox_path, size_bytes, mtime_ns)` → `used`. The
  card (plain text, `tg_cut`):

  ```
  📂 workspace\inbox\drop: <n> file(s) ready
  1. <ref>  <inbox_path without "drop/", cut_chars 60>  <fmt_bytes>  <yyyy-mm-dd HH:MM> UTC
  …                                   (at most DROP_LIST_MAX lines; then "… and <k> more")
  To use one: /inbox use <ref> <what to do with it>
  Not listed: <k> still arriving, <k> already used, <k> over the <fmt_bytes(cap)> cap, <k> temporary or hidden, <k> empty,
  <k> links or special files, <k> on another drive or too deep, <k> unreadable or badly named[, scan stopped after 2000 entries]
  ```
  With no file ready: `📂 workspace\inbox\drop has no file ready. Put one there with LocalSend or a Google Drive for desktop
  folder, then send /inbox.` and the "Not listed" line when any count is non-zero; with no folder: `Create the folder
  workspace\inbox\drop on the PC first.` A "Not listed" part with a zero count is left out.
- **`/inbox use <ref> <request>`:** `ref` is `[0-9a-f]{6}` and the request 1..1024 characters after strip; otherwise
  `Usage: /inbox use <ref> <what to do with it>`, and no command. Then one scan (no settle wait: a file that still matches
  the ref kept its size and mtime since the card's two reads) and the used check; no unused candidate with that ref →
  `No ready file <ref> in workspace\inbox\drop: it changed, was used, or is still arriving. Send /inbox again.`; two →
  `Two files share <ref>; send /inbox again.` A match is answered `📥 Reading <path> (<size>)…` before the hash.
  `hash_drop` opens through `artifacts.cas.open_source` (links, paths under one and non-regular files refused), requires
  `os.path.realpath` of the file to lie under `os.path.realpath(inbox / "drop")`, `fstat`s the open file (size and
  `st_mtime_ns` must equal the ref's), hashes with `artifacts.cas.hash_stream`, and `fstat`s again; any difference →
  `<path> changed while it was read; send /inbox again.` and no command. Then `insert_command("ingest", Ingest(inbox_path,
  file_name=<last component>, size_bytes, sha256, media_type=DROP_MEDIA_TYPES.get(<suffix, lower-cased>,
  "application/octet-stream"), source="drop", drop_mtime_ns, caption=<request>, reply_to), actor=f"telegram:<id>",
  run_id=None, dedupe_key=f"tg:<chat>:<message>")`; a redelivered update inserts nothing and sends nothing more; an
  inserted one is answered `📥 Using <path> (<size>, sha256 <first 12 hex>…).` plus §9.5's queued warning (M2a), and the
  run's progress card follows from §3.4 step 3.
- `/inbox` is registered as a `CommandHandler` and listed in `COMMANDS` and the guide as `BotCommand("inbox", "Files you
  dropped into workspace\\inbox\\drop on the PC")`. The gateway processes updates one at a time (`gateway/app.py:220`), so
  `/inbox` holds the next update for `DSA_INBOX_SETTLE_S` and `use` for one read of the file (§13.19).
- **The M2a-D9 texts' successors** (`handlers.py`, M4-9): the refusal of a file over 20 MB (M2a §9.6; `too_big`,
  `handlers.py:270-272`) becomes `This file is {size}; the bot can receive at most 20 MB. Drop it into workspace\inbox\drop
  on the PC (LocalSend or a Google Drive for desktop folder), then send /inbox.`; and the saved-attachment reply
  (`handlers.py:307-308`) loses its second sentence, `Attaching inbox files to a project is not built yet; the file waits in
  the inbox.`, which §3.4's handler makes false: it ends after the sha256, and §3.4's notice or the run's card follows.
- **Settings:** `GatewayConfig` gains `inbox_max_bytes` and `inbox_settle_s` from `DSA_INBOX_MAX_BYTES` and
  `DSA_INBOX_SETTLE_S` (§10); a value that is not a positive integer raises `GatewayConfigError` naming the variable.

## 9. L3 and L4 writes: B-48 and L-66 (Frozen; `engine/effects.py` W0b; `runtime.py` M4-5a; `orchestrator.py` M4-7)

```python
Effect = Callable[[ExternalWrite], Awaitable[Json]]
def register_effect(kind: str, fn: Effect) -> None: ...   # twice raises ValueError
def has(kind: str) -> bool: ...
async def dispatch(write: ExternalWrite) -> Json: ...      # the registered fn; an unknown kind raises ExternalWriteRefused
```

- `serve()` builds `Worker(substrate, program, ledger=…, die=…, effect=effects.dispatch)`.
- `runtime.external` (M3b §6.3 step 3) first checks `effects.has(call.tool)`. Without an effect, the call is a journaled
  refusal `not_implemented` and never reaches `ctx.external_write` (M4b-D13).
- **Identity (M4b-D14):** `ExternalWrite.payload = {"tool": call.tool, "args": nfc(args.model_dump(mode="json"))}`, where
  `args` is `check_call`'s validated model, replacing the raw `call.args`, and `nfc` applies `unicodedata.normalize("NFC",
  …)` to every string, keys included. The `tool.call` event's `args_sha256` is unchanged.
- **Invariant test** (`tests/tools/test_registry.py`): the set of registered L3/L4 implementations equals `effects`' kinds.
  Today both are empty.
- An effect, once one exists, never calls a provider SDK, and runs inside the orchestrator with its own credentials only.

## 10. Settings (Frozen names)

| Name | Where | Default | Meaning |
|---|---|---|---|
| `sandbox.queued_notice_s` | `core.settings` | 600 | ADR-0008 §1.4's 10-minute owner notice; also the `sandbox.kernel` thunk's longest wait, never past the step's remaining `wall_s` (§5.2) |
| `sandbox.poll_s` | `core.settings` | 2 | the queued-create poll |
| `profile.pii_sample_rows` | `core.settings` | 200 | rows `pii.scan` reads per string column |
| `publish.poll_s` | `core.settings` | 10 | the publisher's poll, besides `LISTEN` |
| `t1.result_documents_max`, `t1.result_text_chars` | `core.settings` | 5, 1500 | §6.2, §8 |
| `t1.none_timeout_s` | `core.settings` | 3600 | the `t1_none` card (§3.1) |
| `DSA_TELEGRAM_MEDIA_TIMEOUT_S` | gateway env | 1800 | F-06 (ARGUS's value) |
| `questions.timeout_s` | `core.settings` (M3b) | 14400 | M4b-D4's batch |
| `DSA_INBOX_MAX_BYTES` | gateway env | 4294967296 (4 GiB) | Revision 8, §8.1: the largest drop file `/inbox` lists and `use` hashes. Why 4 GiB: the largest kernel profile has 16 GB (TRD Sandbox), and a pandas frame usually takes several times its CSV's size (a rule of thumb, not measured here), so a much larger file cannot be analysed whole at T1 anyway; each GiB costs the gateway one streamed read and the pump two, while other updates and commands wait (§13.19); the CAS copy and the staged copy take twice the size on the Docker data filesystem, against its 10 GiB floor. It covers the brief's 2 GB case. The handler does not re-check it; the disk floor is its guard |
| `DSA_INBOX_SETTLE_S` | gateway env | 5 | Revision 8, §8.1: the gap between `/inbox`'s two reads |
| `DSA_SANDBOX_DISK_FLOOR_GIB` | orchestrator env (M4a §10's name, meaning and default) | 10 | Revision 8, §3.4 step 1: the free space an ingest must leave on the Docker data filesystem; one variable for sandboxd and the orchestrator (§14) |

The filter's numbers are M4a's `FILTER_V1` (M4a-D20), not settings. The T1 caps are the tier defaults of TRD Budgets ($0.25,
600 CPU-s, 30 tool calls), held by M1's ledger code; `sandbox.kernel` calls are not model tool calls and do not count toward
the tool-call cap.

## 11. Work packages (Frozen)

| WP | Owns | Depends on | Acceptance tests |
|---|---|---|---|
| **W0b** (lead) | (Revision 8 adds §11.2's row) `db/migrations/0045_kinds_m4b.sql`, `0046_settings_m4b.sql`; `events/kinds.d/M4b.json`; `events/models.py` (§2's models only); `tests/events/test_models.py` (`VALID` only); `payloads.py` (`TgDocument`, `RunFile`, `RunRequest.files`); `outbox.py` (`_KIND[TgDocument] = "tg.document"` and `enqueue_tg`'s type widened to `TgSend \| TgEdit \| TgDocument`, only; consumer `gateway`, L1); `tests/test_outbox_tg_document.py` (new); `engine/gates.py` (`PlanBody`'s two fields only); `tools/registry.py` (§4's fields, `Prepare`, `ToolAttemptEnd`); `engine/effects.py`; `budget/pg_ledger.py` (`step_remaining`); `tests/tools/test_registry.py` (§9's effects invariant only); `tests/budget/test_pg_ledger_m4b.py` (new: `step_remaining`); the regenerated schemas | M4a W0a | suite green; schemas byte-equal; kinds equal `core.event_kinds`; `step_remaining` against reservations and commits (`pg`); a `RunRequest` without `files` validates as before; `enqueue_tg` of a `TgDocument` inserts one `tg.document` row and a second with the same dedupe key inserts none (`pg`) |
| **M4-5a runtime seam** | `engine/runtime.py` (§4's rules, §9's two rules); `tests/engine/test_runtime_m4b.py` | W0b | hooks chain in order inside one transaction; the wall rule: a fake kernel that stays `queued` ends a `tool` step (zero token budget) `budget wall_s` at its `wall_s`, and an agent step likewise; `prepare`'s calls take consecutive call_seqs and a re-drive replays them in order; a `skip` result makes no tool call; `ToolAttemptEnd` from `prepare` and from `after` ends the attempt per M4b-D8 on a fresh and a recorded body alike; lineage reaches the registry; previews pass `input:<kind>:<name>`; an `egress_rule_missing` text degrades by name; an L3 tool without an effect → `not_implemented`, no outbox row, no claim; omitted defaults and `café` in NFC and NFD give one outbox row, a changed value gives two (fixture L3 tool, `FakeStepContext`); M3b's suite unchanged |
| **M4-5 sandbox tools** | `tools/sandbox_tools.py`, `artifacts/notebook.py`; `tests/tools/test_sandbox_tools.py`, `tests/artifacts/test_notebook.py` | W0b, M4-5a, M4a W0a, M4a M4-1's `client.py` | ADR-0008 §1.4 point by point (the floor from rows, `t` from the kernel's profile when it is larger than the request, `CapExceeded`, `on_reissue` releasing, `on_error` release or estimated commit, `cpu_s_between` attribution, `sandbox.cpu_unattributed`); `sandbox.kernel`: an immediate `queued` body then a `ready` one give the admission pair with the `step.progress` note, a wait past `sandbox.queued_notice_s` with `host_commit` gives the notice once across a re-drive, **the poll bound (fake clock):** a profiler step with `wall_s` 120 and a kernel that stays `queued` ends `budget wall_s` within 120 s plus `sandbox.poll_s`, with no owner notice; **unavailable:** `SandboxUnavailable` on a create, then a `200`, gives `ready` within one call, and unavailable past the bound ends the attempt `transient` with `sandbox_error unavailable`; for `profiler.profile`, an execute that raises `SandboxUnavailable` or `409 disk_low` ends the attempt `transient` and `profile_exceeds_budget` ends it `error`, never a `skip`; **`404` after `ready`:** the kernel is ready, the `FakeEngine` removes it, the execute gets `404`: the profiler journals `{"refused": "not_found"}` and ends `transient`, and `sandbox.exec` returns the repairable `sandbox_error not_found`, after which the next call's `sandbox.kernel` recreates the kernel and its execute appends `kernel_recreated`; a profiler `refused` body inserts no `core.sandbox_executions` row and leaves no open reservation (`pg`; released, or committed `estimated` for `unavailable` with `sent` true); **collect inside the execute:** the `ExecuteRequest` carries the `Collect` items, no collect route is called (`httpx.MockTransport` counts), and a crash after the execute re-drives to the same `written` sha256s from the deduplicated response; every row of §5.2's refusal table on a first attempt and on an OOM retry (`profile_exceeds_budget` a `skip` whose text is exactly `sandbox_error profile_exceeds_budget` and passes the real filter unchanged under `cloud_ok` and `redacted`, then `oom`; `disk_low` `transient` with `disk_low` appended; `image_not_allowed`, `500 network_not_isolated` and `host_unpatched` `error` named, never `oom`), a floor above `large` journals `no_larger_profile` and ends `oom` live and on a re-drive; an `interrupted` body with `DiskQuotaExceeded` appends `disk_low`; a bundle with `text/markdown` and `application/json` keys gives `[mime dropped]` blocks whose `mime` is `text/plain`, and a key holding `" chars=…><output` forges no block; `cell_id` equals `call_key`; every status's outcome; a collect writes `written` with lineage; an `ok` execute with one failed `collect` item gives the header `status="error"` and one `<collect_failed name code>` block, which the real filter parses under `cloud_ok` and `redacted` (Revision 6); a profiler execute that raises `SandboxUnavailable` with `sent` true commits its whole reservation `estimated`, and with `sent` false releases it (`pg`, Revision 6); `Collect(kind="profile.json")` is refused; **Revision 7:** a `Collect.path` of 0 or 256 characters, `/abs`, `a/../b` or `..` is refused by `SandboxExecArgs` before any call, while `out/chart.png` and `.hidden` pass; a stage call that raises `SandboxUnavailable` after sending (`ReadTimeout`) ends with `sent` false and the profiler's reservation released (`pg`); the text blocks escape a body holding `</output>` and carry `chars`; the `default_rng()` note; `kernel_recreated` once; `409 disk_low` appends `disk_low`, and with the real filter the model's history holds `sandbox_error disk_low` under `cloud_ok` and `redacted`, live and on a re-drive; `build_notebook` is deterministic, every cell has §6.1's `id`, `nbformat.validate` passes (the `kernelspec` has `name` and `display_name`) and raises no `MissingIDFieldWarning`, and a body with `kernel_seq` 0 twice in one attempt gives two setup cells; a crash after commit re-drives with no second execute (`httpx.MockTransport` counts) |
| **M4-7p profiler** | `services/__init__.py`, `services/profiler.py`; `images/ds-py/dsa_kernel/profile.py`, `design.py`; `contracts/schemas/data_profile.v1.json`; `contracts/golden/data_profile.v1.json`; `tests/services/test_profiler.py`; **the seeded fixtures `tests/fixtures/stats/trap15.csv` (long: n 40 and 15, sd 1 and 4, means 0 and 0.5, written once with a recorded seed and committed as bytes) and `tests/fixtures/stats/paired12.csv` (wide, `rng = default_rng(22)`: `A = np.round(rng.normal(50, 10, 12), 2)`, then `B = np.round(A + rng.normal(1.7, 2, 12), 2)`; recomputed in this revision from the rounded columns: mean difference B − A 1.6442, differences G1 0.439, pooled G1 0.131) and its long form `paired12_long.csv` (`unit, arm, y`, 24 rows, arms `A` and `B`), plus `revenue_int30.csv` (long, arms of 15 and 15, outcome `np.round(np.random.default_rng(2).lognormal(4, 1.2, 30)).astype(int)` written as integers), `paired_skewdiff20.csv` (wide, `default_rng(7)`: A = N(50, 10), D = LogNormal(0, 1.2), B = A + D, n 20, both rounded to 2 dp) and `paired_skewlevel20.csv` (wide, `default_rng(3)`: A = LogNormal(3, 1), B = A + N(1, 1), n 20), `hetero_null55.csv` (long, `default_rng(6)`: a = LogNormal(0, 0.5) × 40, b = LogNormal(0, 1.5) × 15, equal medians), `paired_median0_20.csv` (wide, `rng = default_rng(9)`: `A = rng.normal(50, 10, 20)`, then `D = rng.lognormal(0, 1.2, 20) − 1`, B = A + D, both rounded to 2 dp, so the true median difference is 0; checked in this revision: differences G1 4.12, pooled 0.06, so it routes to `cont2_paired_small_skew`; seed 8, the round-2 review's, gives differences G1 1.48 and would route to `cont2_paired`), `clustered_null.csv` (long, `default_rng(11)`: `unit, arm, y`, 2 arms × 20 units × 10 rows, a unit effect N(0, 0.2) and a row effect N(0, 0.8) in variance, so ICC 0.2, no arm effect) and `paired_const12.csv` (wide: `paired12.csv`'s A, and B = A + 1.0, 2 dp), which M4-7c's goldens name by path. Each generator script is committed next to its CSV** | W0b, M4-5 | the golden validates (`min`/`max` null included); `trap15.csv` gives `skew_severe` false and `arms.n_min` 15; `paired12.csv` (with `value_columns` and `paired: true`) gives `skew_severe` false from its differences and `arms.n_min` 12, and `paired12_long.csv` (with `unit_column: unit` and `paired: true`) gives the same `arms` (by label) and `outcome` except `outcome.column`; `paired_const12.csv` (paired) gives `skew_severe` null; a numeric column with one non-null value has `std` null and the profile validates; every `dtype` is a `DtypeFamily`; `revenue_int30.csv` gives type None, `skew_severe` true (within-arm G1 3.13 on int64, equal to the same values written with `.0`; **Revision 19:** adding a constant to one arm of `revenue_int30`, `hetero_null55`, `contk_spreads` or the `tiny_skew5` data leaves `skew_severe` and `arms` equal, one arm gives Fisher's G1 at any offset, and a string outcome with arms, arms that are constant but different, and arms of 2, 2 and 4 values give null); `paired_skewdiff20.csv` gives `skew_severe` true (differences G1 2.07, pooled −0.04) and `paired_skewlevel20.csv` false (differences −0.78, pooled 3.87); a wide pair with 29 and 30 non-null values and 28 complete rows gives `n_min` 28 when paired and 29 when not, and the long form of it the same `counts` and `n_min`; `paired: true` in the long form without `unit_column` raises `profile_args: paired long form needs unit_column`, a (unit, arm) pair with two non-null rows raises `profile_args: duplicate unit …` with hashes only, and `clustered_null.csv` with `unit_column: unit` and `paired: false` raises `clustered_units: 40 units for 400 rows`; `arm,score` with rows `a,1 a,2 a,3 b, b,5 b,4` declared `ordinal` gives no mismatch (type None, float64), while a non-integral value declared `count`, three values declared `binary` and string labels declared `ordinal` each raise `outcome_type_mismatch`; 0/1 declared `ordinal` passes, routed by the declared type; `arm,y` with a: 0,1,0,0,1 and b: 0,0,0,1,0 declared `count` passes; a binary outcome with one observed level passes with `min_expected_count` 0; a constant outcome declared `continuous` raises `outcome_constant`; the long and wide forms of one dataset give equal `arms.k`, `arms.n_min` and `outcome.*` except `outcome.column`, and no `numeric` for the value columns; the tool refuses a collected profile whose `sha256`, `input`, `image_digest` or `profiler` differs from what it sent, takes the expected `profiler` from the pin file entry of the step's pinned id (two entries with different `profiler_version`s: a run pinned to the older id accepts the older version), and ends `profiler_unavailable` when that entry's version is null; **free-text headers:** the fixture `tests/fixtures/stats/headers_free.csv` (M4-7p's, header `Group,Revenue (USD)`, long form, `arm_column: "Group"`, `outcome_column: "Revenue (USD)"`) profiles with `outcome.column` and `arms.column` holding those names, and an arm column named `x"); import os; os.system("id"); ("` reaches the cell only inside the `json.loads` literal (the cell source parses with `ast` to exactly the fixed call); an inconsistent layout raises `profile_args`; a 0/1 outcome declared `continuous` raises `outcome_type_mismatch`; two runs on one input give the same `profile.json` sha256, and the body's `data.code` is the fixed cell with `sample_rows` filled in; outcome-blind: no field holds an outcome statistic by arm (the kernel module is tested on a two-arm fixture whose arms differ in mean, and no per-arm mean appears anywhere in the JSON); `pii` lists types, never values; the type rule on binary, float, integer and string outcomes; `skew_severe` and `min_expected_count` on fixtures with known values; **the profile of the `ab_test` golden data resolves every `$profile` path in `cookbooks/stats/ab_test.md` and `skills/stats.test_selection/tables/test_selector.csv`**; `outcome_and_arms(frame, args)` is a pure function of a pandas frame and `ProfileArgs` in `images/ds-py/dsa_kernel/design.py`, which imports only numpy, scipy, pandas and the standard library (no presidio, no pyarrow, no `dsa_kernel` module, so it loads by path as well as by package), and `profile` uses it; the memo reuses a profile for the same input sha in a fork |
| **M4-9 gateway** | (Revision 8 adds §11.2's row) `gateway/cards.py` (§8's builders, `cut_text`), `gate_cards.py` (`run_header`), `handlers.py` (`/task`), `outbox_consumer.py` (`tg.document`, the media timeout); `contracts/golden/gate_card.v1.json` (regenerated), `result_t1_card.v1.json`; `tests/gateway/test_cards.py`, `test_gate_cards.py`, `test_handlers.py`, `test_outbox_consumer.py` | W0b | headers on every card kind, distinct for two runs with the same goal (B-49); goldens; `cut_text` on a 1,600-character report whose character 1,500 falls inside `p = 0.0412` keeps that number whole or drops its sentence, and the banners `checks_not_run:repro.seeded,stat.effect_ci_present` follow the cut uncounted; `cut_text` on 1,600 characters with no paragraph or sentence boundary cuts at the last whitespace before the limit; the card text excludes the §6.4 block, so each banner appears once; the `local_only` card has no report text; `/task` writes `start_run` with `tier="T1"`; `tg.document` sends from the path with the timeout set, and a missing file settles `failed` |
| **M4-7c content** | the cookbook-factory outputs for `viz.chart`, `stats.hypothesis_test`, `math.derive_verify` (under `cookbooks/`, `skills/`); `agents/charters/analyst.md` and the desks they name; `src/ds_agents/cli_cookbook.py` (`dsa cookbook test <id>`, SCHEDULE A2); `tests/test_cli_cookbook.py` | W0b, M4-7p (the profile's paths); `content-m3a` closed | each compiles at T1 with no LLM call and three compiles give one digest; `tier_min: T1`; every step granted `sandbox.exec` authors `sandbox_cpu_s > 0` (C008); **every T1 cookbook that `requires` a `dataset.tabular` or `table.parquet` input has exactly one `profiler.profile` step, with `outcome_blind: true`, that every executor depends on**; no required param whose answer the profile can compute, except `outcome_type`, which v1's type rule cannot settle for ordinal or count; every design fact the data cannot settle is `required` with no default (`stats.hypothesis_test`: `paired: bool`, `layout: enum[long, wide]`, `outcome_type: enum[continuous, ordinal, binary, count]`); **`stats.hypothesis_test` has a `tables.evaluate` step on `skills/stats.test_selection/tables/test_selector.csv` after its profiler step and before its single executor; the select step binds `profile.outcome.type` to `$params.outcome_type`, and the profiler step passes the same param as `declared_outcome_type` and `$params.paired` as `paired` (§7); its profiler args resolve for both layouts (long: `arm_column` and `outcome_column` params, and an optional `unit_column` param, `column_ref`, default null, passed to the profiler as `unit_column`; wide: a `value_columns` param; the unused ones resolve to literal nulls, which `ProfileArgs` accepts as absent, §7); and the executor's args pin `$steps.select.method`**; its goldens include trap 15 (`tests/fixtures/stats/trap15.csv`, "use Student's t": `rule_id: cont2`, `welch_t`), trap 20 (a Likert fixture with at least 10 per arm, `rule_id: ord2`, `brunner_munzel`; below 10 per arm the row is `ord2_small`, Revision 6), the paired golden (`tests/fixtures/stats/paired12.csv`, wide, `paired: true`: `rule_id: cont2_paired`, mean difference B − A = 1.64, tolerance 0.01, `must_not: [{method_used: welch_t}]`) and its long form (`paired12_long.csv`, long, `unit_column: unit`, `paired: true`: the same rule and truth), the integer golden (`revenue_int30.csv`, long, `outcome_type: continuous`, `paired: false`: `rule_id: cont2_small_skew`, `brunner_munzel`, no `method_inputs_missing`), the unequal-spread trap (`hetero_null55.csv`, long, continuous, unpaired: `rule_id: cont2_small_skew`, `brunner_munzel`, `must_not: [{method_used: mann_whitney_u}]`), three paired-skew goldens (`paired_skewdiff20.csv`: `rule_id: cont2_paired_small_skew`, `sign_test`; `paired_median0_20.csv`: the same, `must_not: [{method_used: wilcoxon_signed_rank}]`; `paired_skewlevel20.csv`: `rule_id: cont2_paired`, `paired_t`), the constant-difference golden (`paired_const12.csv`, paired: `rule_id: cont2_paired`, and the card carries `method_inputs_missing:<choice_id>:profile.skew_severe`), the clustered golden (`clustered_null.csv`, long, `unit_column: unit`, `paired: false`: failed `clustered_units`, no test run), the small-count golden (`arm,y` with a: 0,1,0,0,1 and b: 0,0,0,1,0, `outcome_type: count`: `rule_id: count`, no mismatch), a tie golden on a case outside v1 (binary outcome, long layout, one arm, `k = 1`: the `MethodChoice` has `tie: true` and the one-arm binary options `binomial_test` and `wilson_interval_only` (Revision 6), `report.md` has no p-value, the card carries `method_tie:<choice_id>`) and a mismatch golden (a 0/1 outcome declared `continuous`: failed `outcome_type_mismatch`, no test run); every executor collects a `result.json` holding the numbers its goldens' `truth` reads, and every p-value it reports under a key matching §6.3's p sources (`p`, `p_value`, `pvalue` or `*_p`); **the table:** `skills/stats.test_selection/tables/test_selector.csv` and its golden file become exactly §11.1's rows and cases (Revision 5; the methodologist signs them off through cookbook-factory), and the skill-pack check `uv run pytest -q skills` passes on them; `contk_small_skew` is §13.13's; **the analyst charter** says, besides §11.1's rules: run exactly `out.test` with `out.effect_size` and `out.ci_method`, and **on a tie (`out.test` is `tie`, or `tie` is true) run no test** and write `report.md` naming the gap and the table's options; print the confidence level the CI uses (`ci_level`) in a cell; report `out.report`'s diagnostics; `report.md` has the headings `## Result` (estimate with its CI first, never a bare p-value), `## Diagnostics` and `## Assumptions and limitations`, and that last section has a line starting `Unit of analysis:` naming what one row is and, when no `unit_column` was given, stating that rows are assumed independent (§6.4); a `sign_test` report under `cont2_paired_small_skew` states that its estimand is the median difference, and under `ord2_paired` states that the test compares P(B > A) with P(B < A), zero differences dropped, and reports `matched_pairs_dominance` as the effect, never a median difference (Conover 1999 §3.4; Revision 7); `result.json` holds the primary test's p under the top-level key `p` and every diagnostic's p under `<diagnostic>_p`, never under `p` (§6.3's `p_primary`); p-values are written only as `p = x` or `p < b` (plain or e-notation such as `2.1e-8`, never `× 10^`), and the bare letter `p` names nothing else; a permutation p-value is computed as `(b + 1)/(m + 1)` per tail for `m` random draws (Phipson & Smyth 2010 Stat Appl Genet Mol Biol 9:39), never 0, and over all arrangements (exact) as the count of arrangements at least as extreme, the observed one included, divided by their number, with no `+ 1`; a two-sided one is twice the smaller tail, at most 1 (scipy's `permutation_test`; Revisions 6 and 7); every random draw uses `DSA_RNG` or `random_state=DSA_SEED`, never `default_rng()` without a seed; aggregates reach the model through `dsa_kernel.show(…, n=…)`; under `redacted` a column known only as `col_<hash>` is read with `dsa_kernel.col(df, …)`; numbers in `report.md` are copied from cell output; **`dsa cookbook test <id>`** asserts M4b-D29's list: its pure half (digest, `must_not` on the plan, and **the table choice**: compile stage 4 skips a `tables.evaluate` whose inputs hold a reference, so for each golden the pure half computes the profile's `outcome` and `arms` in-process with M4-7p's `outcome_and_arms` on the golden's fixture, which `cli_cookbook` loads by path (`importlib.util.spec_from_file_location`) from `images/ds-py/dsa_kernel/design.py` under the checkout it runs from (`Path(ds_agents.__file__).parents[2]`), refusing with a named error when that file is absent (a non-editable install), since the package ships only `src/ds_agents`, resolves the select step's inputs from that and the params, and asserts `rule_id`, `test` and `must_not` with `plan.tables.evaluate_table`) runs hermetically in `tests/test_cli_cookbook.py` where the `checks` extra is installed (as the skill-pack checks are), and `--live` runs each golden as a T1 run through the command path the gateway uses and asserts the run's `MethodChoice` records, `truth` within tolerance from `result.json` and `must_not`, reporting `expect.checks` as `unprovable_until:M5-2`; the cookbooks are committed `status: stable` only in the commit B9 tests; charters fit the desk cap |
| **M3-4c** (lead's call, M3b-D16) | as M3b §12's row | before M4-7 merges | as M3b §12, minus the `vault.ingest` item (M4b-D19) |
| **M4-5p publisher** | `artifacts/publisher.py`, `artifacts/numbers.py`; `tests/artifacts/test_publisher.py`, `test_numbers.py` | M4-5 (`build_notebook`), M4-9 (builders) | claim once under concurrency (two loops, `pg`); the row is never `in_flight`, and `_OVERDUE`'s query over a completed run with a pending, failed or done `publish` row selects nothing (`pg`); write-once (same bytes no-op, other bytes `PublishConflict` named); synced-folder refusal; manifest digest stable; cards and documents deduped; T0 runs skipped; a crash mid-run re-publishes idempotently; **`trace_numbers`**: a collected `result.json` `{'p': 0.0268, 'g': 0.6912}` and a report "p = 0.027, Hedges g = 0.71" give `untraced == ("0.71",)`, keep "p = 0.027", and the card carries `numbers_untraced:1`; with `{'p': 0.0268}`, "p = .027" is kept, and with `{'p': 0.27}`, "p < .001" is removed; "p < 0.001" with a `result.json` `{'p': 3e-9}` is kept, and with `{'p': 0.0}` (an analytic underflow) kept; **primary binding:** `{'p': 0.31, 'srm_p': 0.0004}` and "the difference is significant (p < 0.001)" give `untraced == ("0.001",)`; **exponents:** `{'p': 0.03}` and "p = 2.1e-8" give `untraced == ("2.1e-8",)`, `{'p': 2.06e-8}` keeps it, and `{'p': 0.27}` with "p = 3e-9" removes `3e-9`; **phrasings:** with the param `alpha` 0.05 and `{'p': 0.0012}`, each of "p-value: 0.05", "p of 0.05" and "p ≈ 0.05" removes `0.05`; `{'p': 0.27, 't': -1.1}` and a report "p < 0.001" give `untraced == ("0.001",)`; **p binding:** a cell printing `{'p': 0.27, 'rate_b': 0.0004}` (with `result.json` `{'p': 0.27}`) and a report "p < 0.001" remove `0.001`, and a `result.json` `{'p': 0.0012}` with the param `alpha` 0.05 and a report "p > 0.05" remove `0.05`; a source 2.675 and a report "2.68" keep it; a cell printing `ci_level` 0.95 and `[-0.0007, 0.0077]` and a report "95 % CI −0.0007 to +0.0077" (U+2212) remove nothing; sources `rd` 0.0035, CI `[-0.0007, 0.0077]` and a cell printing `ci_level` 0.95, and a report "B converted 0.35 pp more than A (95 % CI −0.07 to +0.77 pp)" give `untraced == ()`, and "0.35 percentage points" is kept; sources 0.12 and 0.45 and a report "CI 0.12-0.45" give `untraced == ()`; a mean quoted from `display(df.describe())`'s `text/plain` is kept; **the documented limit:** a `result.json` `{'p': 0.0268, 'g': 0.6912}` and a report "Hedges g = 0.03, p = 0.7" remove `0.7` only (`g = 0.03` is traced by the value 0.0268: values, not labels, outside p tokens, §13); ISO dates, list markers and URIs are untouched; the alias `art://<p>/<run>/<step>/report_published` registers against the real `core.artifacts.alias` CHECK (`pg`); **idempotency:** three failures after a partial write of `report.md` and `manifest.json`, then a success, give no `PublishConflict`, and neither file holds a `publisher` reason; a run with a `MethodChoice` whose `tie` is true gets `method_tie:<choice_id>` and, with `method_used: none`, no other method reason, and a non-tie choice whose `out.fallback` is `none` and whose `method_used` is `none` (wide ordinal pairs A = 1,2,3,1,2,3 and B = A, every difference 0, `ord2_paired`; Revision 7) gets `method_not_run:<choice_id>` only, never `method_fallback` (Revision 6), one with `missing_inputs` gets `method_inputs_missing:…`, one whose only gap is a null `skew_severe` that blocked `cont2_small_skew` gets `method_inputs_missing:<choice_id>:profile.skew_severe`, a `question.defaulted` of the selected cookbook's `t1_params:<cookbook_id>` batch gets `params_defaulted:<names>` and one of another candidate's batch does not, and a report without `## Assumptions and limitations` gets `limitations_missing`, as does, in a run with a `profiler.profile` step, one whose section has no `Unit of analysis:` line; a profiler step gets a notebook holding its fixed cell; **degradations**: a run whose step lists `stat.effect_ci_present` and `repro.seeded` with no runner gives `checks_not_run:repro.seeded,stat.effect_ci_present` on the card, in the manifest and at the top of the report; a critic without a runner gives `not_reviewed`; a `local_only` run enqueues zero `tg.document` rows and no report text in any card; a third consecutive failure appends `publish_failing` once and sends the card without files once; **the SAVEPOINT (`pg`):** a CHECK violation injected while registering an alias leaves the row `failed` with `attempts` 1 and `next_attempt_at` moved, the third such failure appends `publish_failing` once, and an `OSError` after step 3's first `artifact.published` followed by a success leaves exactly one `artifact.published` per file |
| **M4-7 T1 wiring** | (Revision 8 adds §11.2's row) `agents/intake.py`, `agents/charters/intake.md`; `engine/plan_program.py` (`PlanSnapshot.proposal`); `engine/plan_reviser.py`; `engine/ingest.py`; `engine/orchestrator.py` (`def production_deps(*, catalogue: Catalogue, acomplete: Callable[..., Awaitable[llm.LLMResult]] = llm.acomplete, question_timeout_s: int = 14400) -> RuntimeDeps`, frozen: it builds the `DataPolicyFilter` and runs the tool, effect and reviser registrations behind a module-level once-guard, so a second call registers nothing (`register_effect` raises on a repeat); it does no I/O and builds no `SandboxClient` (the tools build their client lazily); `serve()` reads `questions.timeout_s` through its pool, passes it in, and wires the publisher and ingest; `probe_all` and the heartbeat's host notice stay as M4-11 left them); `engine/gates.py` (`plan_gate_payload`'s ETA lines only); `tests/agents/test_intake_t1.py`, `tests/engine/test_ingest.py`, `test_plan_reviser.py`, `test_t1_flow.py` | everything above; M4a M4-11 (`orchestrator.py` passes M4-11 → M4-7, §11) | §3 end to end on `FakeSubstrate` and on `pg`: T0 unchanged and a forced T0 makes no classify call; forced T1 classified for candidates; with `stats.ab_test` listed first and `stats.hypothesis_test` second the plan uses `stats.hypothesis_test` and the rationale records `stats.ab_test:<code>`; a fixture cookbook that returns `NeedsAnswers` and then `Invalid` after the answers, listed before `stats.hypothesis_test`, gives a plan that uses `stats.hypothesis_test` with `<fixture id>:<code>` in the rationale, after a second question card (its own `t1_params:stats.hypothesis_test` batch, asking `paired`) is sent and its answers, not the fixture's, reach the plan, even when the fixture also asks a param named `paired`, and the fixture alone opens the `t1_none` card; `input_name` gives `f_2024_sales` for `2024 sales.csv` and `file` for `данные.csv`, both valid `RunInput`s; with only `ab_test` listed the run opens the `t1_none` card, `cancel` ends it `cancelled`/`no_t1_cookbook` and `ask` answers at T0, and no V-code ever fails the run; params batch once across a crash, and an unanswered `paired` (its item has options `true`, `false`, `not_sure` and default `not_sure`) defaults at the batch's timeout through the real `questions.expire_due` and fails `t1_params_unanswered` (`pg`), as does an owner who picks `not_sure`; auto → revision 2 approved, `current_revision` 2, the notice; gated → status `running`, intake waits, approve runs it, reject → `plan_rejected`; an edit after a params answer keeps that answer and recompiles; ingest with and without caption fills `files`; **a CSV with a planted email column produces `pii: ["EMAIL_ADDRESS"]` in the profile before the first `sandbox.exec`, and under `redacted` the analyst's contract message shows that column as `col_<hash>`**; **§12's planted-PII flow under `cloud_ok`, `redacted` and `local_only` (the fake cloud drivers' call count 0 under `local_only`), plus M4a M4-6's sentinel golden under `redacted`, in `tests/engine/test_t1_flow.py`**; `DataPolicyFilter` injected (no `egress_filter_missing` under any policy); `Worker` gets `effects.dispatch`; `production_deps` does no I/O, builds no `SandboxClient`, and a second call registers nothing twice |
| **M4-7l live runner** | `src/ds_agents/cli_cookbook.py`, live half only: the module docstring's `--live` lines, `LiveResult` (+ `run_id`, `plan_mismatch`), `LiveRunner` (+ optional `prepare`), `DbLiveRunner`, `default_live_runner(cas=None)`, `run_live` (calls `prepare` when present, skips a golden whose pure half failed, copies `run_id`, `spend_exceeded`), `_live_check` (`live.plan`, every `expect.checks` entry `unprovable_until:M5-2`), `GoldenReport.run_id`, `_cookbook_test`'s `--live` branch (selector loop on win32), `register`'s `--cas`; `tests/test_cli_cookbook.py` (live tests only; replaces the `live_runner_unavailable` test); `tests/test_cli_cookbook_live.py` (new, `pg`) | M4-7w (closed fix rounds; the `pg` tests import test_t1_flow's `stack` fixture and helpers, which monkeypatch the private `tools._IMPLS`, `commands._HANDLERS`, `ingest._state`, `gates._REVISER`; re-check those names when M4-7w closes), M4-7c, M4-7s | §"The live runner (M4-7l)" point by point. **No database:** every `prepare` refusal happens before a connection or file write (`cookbook_not_stable`, `live_inputs_unsupported`, `caption_too_long`, `cas_unavailable` for host-view `paths().cas`, a missing `--cas` and a synced `--cas`, with no traceback; `db_unconfigured` for no DSN and for `INVALID_CONNINFO`; `db_unavailable` with the password sentinel in neither stdout, stderr nor any caplog record at DEBUG); the drop path fullmatches `DROP_PATH`, `input_name` gives the golden's input key, and `Ingest` validates; the failure-code parser; `FakeRunner`: `live.plan`, `ask_owner` checks reported unprovable, `spend_exceeded` stops the next golden, a pure-half failure never reaches `runner.run`, M4-7c's zero-argument `default_live_runner` lambda test stays green on the draft fixture; a cancel insert that raises gives `cancel_unconfirmed` naming the run. **`pg`** (test_t1_flow's `stack`, `DbLiveRunner` called directly with an injected `inbox` and `timeout_s`): one golden end to end (one `ingest` row by `cli`, no `answer`, `gate_decision` or `tg.*` row, the drop file gone, `runs.project_id` `cookbook-test`); `cookbook_mismatch`, `params_mismatch`, `owner_question:intake.t0`, `gate_open:plan`, `timeout`, each with exactly one confirmed `cancel` and `wall_s` not None; `clustered_null` fails `clustered_units`; `not_a_test_stack` and `too_privileged` write nothing; `ingest_rejected`, the late-settling `ingest_not_applied` (cancels and names the run), `cas_mismatch`, `catalogue_mismatch` |
| **M4-7r replay wiring** | `cli_replay.py` (`_audit`'s `RuntimeDeps` construction, `_default_program` and its `_t1_support` only); `tests/engine/test_cli_replay_m4b.py`; **Revision 22:** `engine/orchestrator.py`'s public `t1_support` only | B-47 merged, M4-7 | `_audit` builds `production_deps(catalogue=…, acomplete=counted)` and passes it to both `_default_program` and `_load_program`; a recorded T1 run with a `data_derived` `sandbox.exec` result and a `sandbox.kernel` call replays ok with zero provider calls through the default program **and through `--program`** (a fixture program spec), with no `[withheld: egress_filter_missing]` in either history |
| **M4-10 replay re-execution** (cut line) | `engine/replay.py` (the `--cells` path only), `cli_replay.py` (the flag only), `tests/engine/test_replay_cells.py` | M4-7r; M4-5 | §5.5 on a fake kernel; a crash-reset session (`kernel_seq` 0 mid-attempt) replays to equal outputs; **Revision 7:** a fake live run's execute between the replay's calls 2 and 3 makes call 3 `replay_interrupted` (not an output mismatch) and the replay restarts once from the last `kernel_seq` 0 call; a journaled `sandbox.exec` error with no `ExecuteResponse` is not sent, and the next call, whose `kernel_seq` then disagrees, is `unreplayable` |

### 11.1 M4-7c's decision table, goldens and charter rules (Frozen; Revision 5)

**Rows.** `test_selector.csv` keeps its header and every shipped row not named here. Changed and new rows, in table order
(first match wins), as CSV lines:

```text
bin2_paired,binary,2,true,*,*,*,mcnemar_mid_p,difference_of_correlated_proportions,newcombe_paired_score,none,none,discordant_pairs,none,false,*,"two_proportion_z ignores the pairing and overstates the standard error of the difference; the exact conditional McNemar test is conservative, so the mid-p version is fixed in advance rather than chosen on the discordant count","McNemar 1947 Psychometrika 12:153; Fagerland, Lydersen & Laake 2013 BMC Med Res Methodol 13:91; Newcombe 1998 Stat Med 17:2635 (method 10 for paired data)"
bin_k_paired,binary,"(2,inf]",true,*,*,*,cochrans_q,pairwise_difference_of_correlated_proportions,newcombe_paired_score,pairwise_mcnemar_mid_p,holm,discordant_pairs,none,false,*,"chi_square_homogeneity ignores the pairing; uncorrected pairwise McNemar tests inflate the family-wise error rate","Cochran 1950 Biometrika 37:256; McNemar 1947 Psychometrika 12:153; Holm 1979 Scand J Stat 6:65"
cont2_paired_small_skew,continuous,2,true,<30,true,*,sign_test,median_difference,exact_order_statistic_ci,none,none,qq_plot_of_differences;skewness,none,false,*,"paired_t: fewer than 30 pairs with severely skewed differences (Fagerland & Sandvik 2009); wilcoxon_signed_rank assumes symmetric differences, which this row's trigger contradicts, so it rejects on skew alone; no fallback, since a bootstrap of the mean difference would change the estimand","Dixon & Mood 1946 JASA 41:557; Conover 1999 Practical Nonparametric Statistics 3rd ed. (sign test, order-statistic CI); Hollander, Wolfe & Chicken 2014 Nonparametric Statistical Methods 3rd ed. ch. 3 (signed-rank assumptions)"
cont2_tiny_skew,continuous,2,false,<10,true,*,brunner_munzel_studentized_permutation,cliffs_delta,brunner_munzel_ci_for_delta,none,none,rank_plot;skewness;variance_ratio;group_sizes,none,false,*,"asymptotic brunner_munzel is liberal below 10 per group (Neubert & Brunner 2007) and undefined under complete separation; no test of P(X<Y)=1/2 is exact under unequal spreads at this size, and the interval is the asymptotic one, so the report states both","Neubert & Brunner 2007 Comput Stat Data Anal 51:5192; Brunner & Munzel 2000 Biom J 42:17"
cont2_small_skew,continuous,2,false,<30,true,*,brunner_munzel,cliffs_delta,brunner_munzel_ci_for_delta,none,none,rank_plot;skewness;variance_ratio;outlier_share,brunner_munzel_studentized_permutation,false,*,"mann_whitney_u: its type I error for P(X<Y)=1/2 is inflated when the arm spreads differ (Fagerland & Sandvik 2009); welch_t: with a group under 30 and severe skew the t reference is unreliable; cliffs_delta is Brunner-Munzel's estimand (2p-1) and the interval is the test's own for p mapped by delta = 2p-1, so test, effect and interval agree; the permutation version runs only when the asymptotic one is not finite (complete separation)","Brunner & Munzel 2000 Biom J 42:17; Neubert & Brunner 2007 Comput Stat Data Anal 51:5192; Karch 2021 Adv Methods Pract Psychol Sci 4(2); Fagerland & Sandvik 2009 Stat Med 28:1487"
ord2_paired,ordinal,2,true,*,*,*,sign_test,matched_pairs_dominance,newcombe_paired_score,none,none,distribution_of_differences;zero_difference_share,none,false,*,"paired_t and wilcoxon_signed_rank treat ordinal code differences as interval-scaled (Agresti 2010); the sign test drops zero differences, and the dominance P(B>A)-P(B<A) keeps them in its denominator, a difference of correlated proportions","Dixon & Mood 1946 JASA 41:557; Conover 1999 Practical Nonparametric Statistics 3rd ed. §3.4; Newcombe 1998 Stat Med 17:2635 (method 10, paired)"
ord2_small,ordinal,2,false,<10,*,*,brunner_munzel_studentized_permutation,cliffs_delta,brunner_munzel_ci_for_delta,none,none,cumulative_distributions_by_group;group_sizes,none,false,*,"asymptotic brunner_munzel is liberal below 10 per group (Neubert & Brunner 2007) and undefined under complete separation, which few ordinal levels make common; no test of P(X<Y)=1/2 is exact under unequal spreads at this size, and the interval is the asymptotic one, so the report states both","Neubert & Brunner 2007 Comput Stat Data Anal 51:5192; Brunner & Munzel 2000 Biom J 42:17"
ord2,ordinal,2,false,*,*,*,brunner_munzel,cliffs_delta,brunner_munzel_ci_for_delta,none,none,cumulative_distributions_by_group,brunner_munzel_studentized_permutation,false,*,"welch_t treats ordinal codes as interval-scaled (Agresti 2010); mann_whitney_u's type I error for P(X<Y)=1/2 is inflated when the spreads differ, and choosing between them on a rank-variance pre-test is the gate Zimmerman 2004 rejects; the permutation version runs only when the asymptotic one is not finite (complete separation)","Agresti 2010 Analysis of Ordinal Categorical Data; Brunner & Munzel 2000 Biom J 42:17; Cliff 1993 Psychol Bull 114:494; Zimmerman 2004 Br J Math Stat Psychol 57:173"
ordk_paired,ordinal,"(2,inf]",true,*,*,*,friedman,kendalls_w,bootstrap_percentile,pairwise_sign_test,holm,cumulative_distributions_by_group,none,false,*,"kruskal_wallis ignores the pairing; pairwise wilcoxon_signed_rank treats ordinal code differences as interval-scaled (Agresti 2010), so the post-hoc test is the pairwise sign test","Friedman 1937 JASA 32:675; Kendall & Babington Smith 1939 Ann Math Stat 10:275; Holm 1979 Scand J Stat 6:65"
count2_paired,count,2,true,*,*,*,conditional_binomial_paired_counts,rate_ratio,clopper_pearson_conditional_ci,none,none,dispersion_statistic;zero_share;pair_totals,none,false,*,"poisson_gee_exchangeable: the robust sandwich is anti-conservative with few pairs (Mancl & DeRouen 2001); conditioning on each pair's total removes the unit effect exactly under Poisson sampling with equal exposure within a pair, which v1 assumes (no exposure column)","Mancl & DeRouen 2001 Biometrics 57:126; Liang & Zeger 1986 Biometrika 73:13"
countk_paired,count,"(2,inf]",true,*,*,*,poisson_gee_exchangeable,rate_ratio,bias_reduced_sandwich_ci,pairwise_contrasts,holm,dispersion_statistic;zero_share,none,false,*,"the uncorrected sandwich is anti-conservative with few units (Mancl & DeRouen 2001), so the bias-reduced covariance is used (statsmodels GEE.fit with cov_type bias_reduced)","Mancl & DeRouen 2001 Biometrics 57:126; Liang & Zeger 1986 Biometrika 73:13"
count,count,"[2,inf]",false,*,*,*,quasi_poisson_glm,rate_ratio,quasi_poisson_wald_ci,pairwise_contrasts,holm,dispersion_statistic;zero_share;exposure_offset,poisson_exact_test,false,*,"a t-test on counts: skewed and heteroscedastic; log(y+1) transforms fail on zeros and bias the estimates (O'Hara & Kotze 2010); the dispersion is estimated, never tested: quasi-Poisson scales the Poisson standard errors by phi = max(1, Pearson X2/(n-p)), fixed in advance, so no dispersion pre-test switches the model; when an arm's total count is 0 the rate ratio's MLE does not exist and the Wald test at IRLS's finite stopping point is meaningless (Hauck & Donner 1977), so the conditional exact test of the totals runs instead","Cameron & Trivedi 2013 Regression Analysis of Count Data 2nd ed.; O'Hara & Kotze 2010 Methods Ecol Evol 1:118; McCullagh & Nelder 1989 Generalized Linear Models 2nd ed. ch. 9; Ver Hoef & Boveng 2007 Ecology 88:2766; Hauck & Donner 1977 JASA 72:851; Przyborowski & Wilenski 1940 Biometrika 31:313"
tte_paired,time_to_event,2,true,*,*,*,stratified_cox_by_pair,hazard_ratio,cox_wald_interval,none,none,km_curves;schoenfeld_ph_test;censoring_share,none,false,*,"an unstratified log-rank or Cox model ignores the within-pair correlation","Holt & Prentice 1974 Biometrika 61:17"
bin_tie,binary,*,*,*,*,*,tie,none,none,*,*,profile_snapshot,*,true,"{binomial_test,wilson_interval_only}","a binary outcome whose design no row covers (for example one arm): the owner chooses among one-arm methods","Agresti 2013 Categorical Data Analysis 3rd ed."
ord_tie,ordinal,*,*,*,*,*,tie,none,none,*,*,profile_snapshot,*,true,"{sign_test,ordinal_logistic_regression}","an ordinal outcome whose design no row covers (for example one arm): the owner chooses among one-arm methods","Agresti 2010 Analysis of Ordinal Categorical Data"
count_tie,count,*,*,*,*,*,tie,none,none,*,*,profile_snapshot,*,true,"{poisson_exact_test,quasi_poisson_glm}","a count outcome whose design no row covers (for example one arm): the owner chooses among count tests","Cameron & Trivedi 2013 Regression Analysis of Count Data 2nd ed."
```

Placement: `bin2_paired` replaces its row (Revision 6: the shipped row switched to the exact test below 25 discordant
pairs, a data-gated switch to its own `out.fallback`); `bin_k_paired` after `bin_k`; `cont2_paired_small_skew` replaces its row; `cont2_tiny_skew` then `cont2_small_skew`
replace the shipped `cont2_small_skew`; `ord2_paired` replaces its row; `ord2_small` then `ord2` replace the shipped `ord2`;
`ordk_paired` directly above `ordk`, whose `design.paired` becomes `false`; `count2_paired`, `countk_paired`, `count` replace
the shipped `count`; `tte_paired` directly above `tte`, whose `design.paired` becomes `false` (its `rmst_difference` fallback,
gated on the PH test in its `why_not`, is unreachable at T1, whose `outcome_type` excludes `time_to_event`, and is M5's,
§13.15); the three tie rows directly above `default`. The paired rows with `*` that remain are `cont1` (one sample) and
the tie rows. The tie rows write `none` for `out.effect_size` and `out.ci_method` (a tie runs no test), which the shipped
`test_every_non_default_row_has_an_effect_size_and_a_citation` accepts, while `*` fails it (Revision 6). **Checked in
Revision 6** on a scratch copy of the skill pack with these rows and cases: `validate()` gives `[]`, `run_goldens` gives
`[]`, and the shipped `checks/test_stats_tables.py` passes (4 passed; with Revision 5's `*` it failed, 1 of 4).

**Table goldens** (`test_selector.golden.json`): six shipped cases change their name and expectation, since they pin the
old tests: "small and severely skewed" expects `out.test` `brunner_munzel` (its `out.effect_size` stays `cliffs_delta`);
"paired, small, skewed differences" `sign_test`; "ordinal two groups" `brunner_munzel`; "ordinal paired" `sign_test`;
"counts" `quasi_poisson_glm` with `out.fallback` `poisson_exact_test`; "paired binary" `mcnemar_mid_p` (Revision 6). New
cases: (count, 1, unpaired) → `count_tie` (Revision 6); (continuous, 2, unpaired, `n_min` 5, skewed) →
`cont2_tiny_skew`; (ordinal, 2, unpaired, `n_min` 4) → `ord2_small`; (ordinal, 3, paired) → `ordk_paired` with `out.posthoc`
`pairwise_sign_test`; (count, 2, paired) → `count2_paired`; (count, 3, paired) → `countk_paired`; (binary, 3, paired) →
`bin_k_paired`; (binary, 1, unpaired) → `bin_tie`; (ordinal, 1, unpaired) → `ord_tie`; (count, 1, paired) → `count_tie`;
(time_to_event, 2, paired) → `tte_paired`.

**Charter rules** (`agents/charters/analyst.md`), in addition to M4-7c's row:
- **`method_used`:** `result.json` holds the test actually run under the top-level key `method_used` (a table literal, or
  `none` when no test ran), which §6.4 compares with the choice.
- **Fallback:** run `out.fallback` only when `out.test` gives a non-finite statistic or p on the data (scipy's
  `brunnermunzel` under complete separation returns `pvalue nan`, checked), or, for `count` and `countk_paired` (Revision
  7), when an arm's total count is 0, where the estimate does not exist (Revision 6; checked with a plain IRLS stopping at a 1e-8 relative deviance change,
  since statsmodels is not in this venv: a: 0, 0, 0, 0, 0 against b: 0, 1, 0, 2, 1 stops at a finite coefficient with
  Wald p 0.9988 and rate ratio 1.3e-9); never on a diagnostic, a pre-test or the dispersion statistic; the publisher then
  names `method_fallback:<choice_id>` (§6.4). `count`'s `poisson_exact_test` with two arms is `scipy.stats.binomtest(sum_b,
  sum_a + sum_b, n_b / (n_a + n_b))` (conditional on the total, equal exposure per row), and the rate ratio (second arm
  over first) is reported as 0 or infinite with no Wald interval and a limitation line; with more than two arms T1 runs
  no test, reports the counts and rates per arm, and writes `method_used: none`. `countk_paired` with an all-zero arm
  does the same (its `out.fallback` is `none`): the GEE's arm coefficient has no root, so the fit stops at a finite
  statistic whose Wald p tends to 0 with the iterations (Revision 7; checked with a Poisson GEE under independence and the
  uncorrected cluster sandwich in numpy: the coefficient falls by 1 per iteration, the robust SE stays 0.433 and p is 0
  by iteration 20; statsmodels' `bias_reduced` covariance not run). When `out.test` is non-finite and `out.fallback` is
  `none`, or the fallback is non-finite too, no p is reported and `method_used` is `none`.
- **Quasi-Poisson** (`count`, Revision 7): a Poisson GLM with log link; φ = max(1, Pearson X²/(n − p)) from that fit,
  fixed before inference; standard errors scaled by √φ; the Wald test and interval (`quasi_poisson_wald_ci`, the rate
  ratio's as exp(β ± t·SE)) and the pairwise contrasts use t with n − p degrees of freedom, never z, fixed here so the
  choice is not made per implementation (φ is estimated; t is R's `summary.glm` convention for quasi families and z
  statsmodels' GLM default, both from memory, not re-read). At 10 rows and 2 parameters the critical value is 2.306 against
  z's 1.960 (scipy, checked). The cell prints φ and the degrees of freedom.
- **No test on a constant sample:** when `out.test` is scaled by the sample's spread (`paired_t`, `one_sample_t`, and for
  k > 2 `rm_anova_greenhouse_geisser`) and the paired differences (or a one-sample outcome) are numerically constant (the
  profile's rule, §7), run no test, report the constant difference, and write `result.json` without `p` and with
  `method_used: none` (`paired_t` on `paired_const12.csv` gives `t = inf, p = 0.0`, checked, which is not a p-value).
  `sign_test`, `mcnemar_mid_p` and `conditional_binomial_paired_counts` run as usual on constant nonzero differences, which
  are the strongest evidence they can see (Revision 7: six pairs all +1 give `binomtest(6, 6)` p 0.03125, and McNemar
  mid-p with b 6 and c 0 gives 0.0156, checked); with no nonzero difference (every d = 0, or b + c = 0) they have no test,
  and `method_used` is `none`. An
  unpaired design whose arms are each constant runs `out.test` as usual, and a non-finite result follows the fallback rule
  (Revision 6: the profiler already refuses a constant pooled outcome, `outcome_constant`, §7).
- **Direction of δ** (Revision 6): `cliffs_delta` is reported as P(second arm > first) − P(second arm < first), the
  direction of §7's "second arm minus first" (long form: sorted label order; wide: `value_columns` order). Compute it as
  the pack's `cliffs_delta(second, first)` (which is P(x > y) − P(x < y), SKILL §3), or as 2p̂ − 1 from
  `brunnermunzel(first, second)`, whose p̂ is P(first < second) + ½P(tie), and map the interval from that same call
  (checked: with a = 1, 2, 3, 4, 5, 7 and b = 3, 6, 8, 9, 40, 2, `cliffs_delta(a, b)` is −0.5 and 2p̂ − 1 is +0.5).
- **McNemar mid-p** (Revision 6): with b and c the discordant counts and X ~ Bin(b + c, ½), p = min(1, 2·(P(X ≤ min(b, c))
  − ½·P(X = min(b, c)))), the exact conditional p less the point probability (Fagerland, Lydersen & Laake 2013). With
  b + c = 0 there is no discordant pair, so no test runs. `bin_k_paired`'s post-hoc `pairwise_mcnemar_mid_p` applies the
  same formula to each pair of arms, then Holm (Revision 7: the variant decides the result, 0.125 mid-p against 0.219
  exact for 5 and 1 discordant pairs).
- **Brunner-Munzel's permutation version:** the statistic is `scipy.stats.brunnermunzel`'s, mapped with
  `numpy.nan_to_num(s, nan=0.0, posinf=1e300, neginf=-1e300)`, through `scipy.stats.permutation_test(...,
  permutation_type="independent", vectorized=True)`, exact (`n_resamples=numpy.inf`) when the arrangements number at most
  100,000, else 9,999 draws with `random_state=DSA_SEED` (scipy's two-sided p: twice the smaller one-sided p, at most 1;
  a one-sided p is (b + 1)/(m + 1) for m random draws, never 0, Phipson & Smyth 2010, and over all arrangements the count
  at least as extreme, the observed one included, over their number, with no `+ 1`, `_resampling.py`'s `adjustment = 0
  if exact_test else 1`; checked: arms 0-11 against 100-111 give 0.0002 = 2/10,000 at 9,999 draws; Revisions 6 and 7). The raw statistic is `inf` under
  separation, and `permutation_test` compares against the observed value less a relative tolerance, which is `nan` for
  `inf`, so it returns p = 0; checked in this venv (scipy 1.18.1): raw `0.0`, mapped `0.0079` (= 2/252) on a: 1-5 against
  b: 6, 7, 8, 9, 40, and `0.0286` on a: 3, 3, 3, 3 against b: 4, 4, 5, 5.
- **Separation:** when `cliffs_delta` is ±1, the CI is reported as not estimable by this method, with a limitation line,
  never as a zero-width interval (a percentile bootstrap gives `[1, 1]`, and the test's own interval has zero variance).
  Likewise for `count2_paired` when one arm's total is 0 (Revision 6): the rate ratio is 0 or infinite and its
  Clopper-Pearson interval unbounded on one side, so it is reported as not estimable with a limitation line, while the
  conditional binomial p stands.
- **Sign-test interval:** the exact order-statistic interval is the narrowest `[d(k), d(n−k+1)]` whose coverage
  `1 − 2·P(Bin(n, ½) ≤ k − 1)` is at least the target, and the cell prints its achieved coverage as `ci_level`. When none
  reaches the target (n ≤ 5 at 95 %), it reports `[min, max]` with its coverage and a limitation line saying the test
  cannot reject at α (n 5: minimum two-sided p 0.0625, best coverage 0.9375; checked with `binomtest`).
- **Collect in the call that writes:** a file is collected by the `sandbox.exec` call whose cell writes it (§5.2 step 3).

**Cookbook goldens** (M4-7c's, beside those of its row; inline data committed with the cookbook): `arm,y` with a: 1, 2, 3, 4,
5 and b: 6, 7, 8, 9, 40, continuous, unpaired (within-arm G1 3.06; Revision 19 adds `shift_invariant_skew`, arms of 80 and 10 flat values ten apart: `rule_id: cont2`, and `revenue_int30_shifted`, `revenue_int30.csv` with 1000 added to arm b: `rule_id: cont2_small_skew`; the pooled rule fails both): `rule_id: cont2_tiny_skew`, a finite `p ≤ 0.0159`, `δ = +1`
(b is the second arm; Revision 6) with no zero-width interval; ordinal a: 3, 3, 3, 3 and b: 4, 4, 5, 5: `rule_id: ord2_small`, a finite `p`;
ordinal a: 3, 3, 3, 3 and b: 5, 5, 5, 5 (each arm constant): `rule_id: ord2_small`, `p` 0.0286 (2/70) and `method_used`
the row's test (Revision 6); twelve binary pairs, six concordant and discordant counts 5 and 1: `rule_id: bin2_paired`,
`method_used: mcnemar_mid_p`, p 0.125, no `method_fallback` (Revision 6); `arm,y` with a: 0, 0, 0, 0, 0 and b: 0, 1, 0, 2,
1, `outcome_type: count`, unpaired: `rule_id: count`, `method_used: poisson_exact_test`, p 0.125 (`binomtest(4, 4, 0.5)`),
no p near 1, no finite rate-ratio interval, and the card carries `method_fallback:<choice_id>` (Revision 6); wide ordinal
pairs with A = 3 in ten rows and B = 4 in six and 0 in four (d = +1 × 6, −3 × 4): `rule_id: ord2_paired`, dominance
`+0.20`, whose sign is the sign test's majority direction (its p 0.754); five pairs with A = 50 and B − A = 0.1, 0.2, 0.3,
0.4, 10 (differences G1 2.23): `rule_id: cont2_paired_small_skew`, p 0.0625, printed `ci_level` 0.9375, no claim of
significance; twelve pairs from `rng = default_rng(12); u = rng.gamma(2, 0.5, 12); A = rng.poisson(3 * u); B =
rng.poisson(3 * u)` (`outcome_type: count`, paired): `rule_id: count2_paired`, and the reported p equals `binomtest(sum(B),
sum(A + B)).pvalue` (0.1654); `paired_const12.csv` (row's golden, extended): no `p` key in `result.json`, `method_used:
none`, no `p <` in `report.md`, and the card carries `method_not_run:<choice_id>` besides `method_inputs_missing`;
wide ordinal pairs A = 1, 2, 3, 1, 2, 3 and B = A + 1 (every d = +1): `rule_id: ord2_paired`, `method_used: sign_test`,
p 0.03125, no `method_not_run` (Revision 7); wide counts of six units in three arms, A = 2, 3, 1, 4, 2, 3, B = 3, 2, 4,
1, 3, 2 and C = 0 in every row (`outcome_type: count`, paired): `rule_id: countk_paired`, no `p` key, `method_used:
none`, and the card carries `method_not_run:<choice_id>` (Revision 7);
`headers_free.csv` (M4-7p's): the run compiles with `arm_column: "Group"` and `outcome_column: "Revenue (USD)"`, the
profiler step passes, and the select step's rule is the one its data gives.

**Order:** W0b; then M4-5a ∥ M4-9 ∥ M3-4c; then M4-5 (after M4-5a); then M4-7p (after M4-5); then M4-7c (after M4-7p);
then M4-5p (after M4-5 and M4-9); then M4-7, reviewed last; then M4-7r once B-47 has landed; M4-10 after it.
**Ownership hand-offs (SCHEDULE rule 6):** `outbox.py` is W0b's alone in M4; `gates.py` passes W0b → M4-7;
`orchestrator.py` passes M4a's M4-11 → M4-7; `cli_replay.py` passes B-47 → M4-7r → M4-10; `runtime.py` is M4-5a's alone;
`registry.py` is W0b's alone.

### 11.2 Revision 8 additions (Frozen; M4b-D30)

The same three packages own the new code, so the order above is unchanged: W0b first, M4-9 after it, M4-7 last. Each file
below is owned by one package; the gateway's fake `GatewayStore`s live in `tests/gateway/test_handlers.py` and
`test_gate_cards.py`, which M4-9 already owns.

| WP | Adds to what it owns | Acceptance tests added (hermetic unless marked `pg`) |
|---|---|---|
| **W0b** | `db/migrations/0047_inbox_drop.sql`; `payloads.py` (`DROP_PATH`, `DROP_MEDIA_TYPES`, `Ingest`'s Revision 8 fields and validator, §2); `tests/test_payloads.py` (the ingest cases only); `contracts/schemas/command_ingest.v1.json` (regenerated); `contracts/golden/command_ingest_telegram.v1.json`, `command_ingest_drop.v1.json` (new) | the shipped `test_ingest_validators` cases stay refused, 20 MiB + 1 among them; a payload built as `handlers.py:298-301` builds it validates unchanged and equals the telegram golden; the drop golden validates; 5 GiB passes for `drop`; `source="telegram"` with `drop/a.csv`, and `source="drop"` with `2026-11-04/12_a`, a `tg_file_unique_id`, no `drop_mtime_ns` or a blank caption, are each refused; `DROP_PATH` accepts `drop/a.csv`, `drop/drive/sales 2026.csv`, eight directories deep, `drop/данные.csv`, `drop/a..b.csv` and `drop/~$x.xlsx`, and refuses `drop`, `drop/`, `drop/..`, **`drop/../x`**, `drop/./x`, `drop/.hidden`, `drop/a/.tmp.drivedownload/x`, `drop/a\b`, `drop//a`, `drop/a/`, a NUL, `\x01` or newline in a name, `/drop/a`, `xdrop/a` and nine directories deep (the cases this revision ran); an NFD `inbox_path` comes back NFC; **`pg`:** the view returns a drop command whose status is `new`, `taken` or `done`, not one `rejected` and no telegram ingest; as `dsa_gateway` the view is readable and `SELECT payload FROM core.commands` raises `InsufficientPrivilege` |
| **M4-9** | `gateway/inbox.py` (§8.1's scan, `drop_ref`, `hash_drop`); `gateway/config.py` (the two settings); `gateway/store.py` (`used_drop_files`); `handlers.py` (`/inbox`, the two M2a-D9 texts); `tests/gateway/test_inbox.py`, `test_handlers.py`, `test_gateway_sql.py` (the `used_drop_files` query only) | real trees under `tmp_path`, with fake `os.scandir` entries (monkeypatched) where the Windows host cannot make the case unprivileged: **a planted symlink** to a file and to a directory outside `drop`, and a junction, each `link`, never listed and never opened (`open_source` counted); a FIFO and a device entry `special`; a directory with another `st_dev` `other_device`; ten directories deep `too_deep`; `DROP_SCAN_MAX + 1` entries stop the walk with `truncated` after at most `DROP_SCAN_MAX + 1` visits; an unlistable directory `unreadable` and none of its files listed; `x.tmp`, `~$x.xlsx`, `x.partial`, `x.crdownload`, `.hidden.csv` and `.tmp.drivedownload/a.csv` `temporary` or `hidden`; an NFD name `name`; an empty file `empty`; **a file still growing** (the patched settle sleep appends bytes) and one rewritten with equal size and a new mtime, each `arriving`; **an oversize file** (`max_bytes` 1000 and 1001 bytes) `too_large`, and `use` of its ref sends no command; **an already used file** (the fake store returns its triple) `used` and not listed, and listed again once rewritten; the card's lines, its "Not listed" line without zero parts, the no-file and no-folder texts, and the cut at 4096; `use` with a wrong ref, a missing request or a ref two files share → its text and no command; the right ref → one `ingest` row equal in shape to the drop golden, its sha256 equal to `hashlib`'s; a file changed after the card (ref no longer matches) and one changed during the hash (patched `hash_stream`) → no command; a redelivered update → one row; **a 2 GiB stream:** `hash_drop` over a patched `open_source` returning a reader that yields 2 GiB of zeros gives their sha256 with a `tracemalloc` peak below 64 MiB; the new refusal text (`GUIDANCE` in `test_handlers.py`) and the saved reply without its old second sentence; `/inbox` in `COMMANDS` and the guide; `DSA_INBOX_MAX_BYTES=0` and `DSA_INBOX_SETTLE_S=x` raise `GatewayConfigError` naming the variable; **`pg`:** `used_drop_files` reads the view as `dsa_gateway` |
| **M4-7** | `engine/ingest.py` (§3.4's Revision 8 steps); `engine/orchestrator.py` (`ingest.register(cas, disk_floor_bytes=…)` from `DSA_SANDBOX_DISK_FLOOR_GIB`, default 10); `tests/engine/test_ingest.py` | a drop command fills `RunRequest.files` with the same `RunFile` a captioned attachment of the same file gives (`pg`); the handler calls `put_file` for both sources and never `put_bytes` or `Path.read_bytes` (a fake `BlobStore` whose `put_bytes` raises); **a 2 GiB fake stream through the streamed put:** `LocalCas.put_file` with `open_source` patched to a 2 GiB zero reader and `_store` writing to a counting sink returns their sha256 and size with a `tracemalloc` peak below 64 MiB; an `lstat` size or mtime differing from the command → `invalid_payload`, no run; a sha256 differing from what `put_file` read → `invalid_payload`, no run; **a planted symlink** at the command's path (or, where the host refuses one, a directory junction in it) → `invalid_payload` from `UnsafeSource`, no blob; **a `..` path:** a row whose payload has `inbox_path` `drop/../x.csv` settles `invalid_payload` in the pump's validation, before the handler opens anything; a fake `statvfs` below the floor → `invalid_state` and no blob; `kind_for` maps the CSV, TSV and XLSX values of `DROP_MEDIA_TYPES` to `dataset.tabular` and the Parquet one to `table.parquet`; §12's planted-PII flow passes once more with its CSV arriving as a drop command under `cloud_ok`, `redacted` and `local_only` |

## 12. Tests and live acceptance (Frozen rules)

**Hermetic:** no Docker, network or real LLM. sandboxd is `httpx.MockTransport` over M4a's `FakeEngine` semantics, or a stub
returning golden `ExecuteResponse`s. `FakeStepContext` (M3b W0) for the runtime; `pg` tests on M1's throwaway databases.
`DataPolicyFilter` is the real one in every runtime test that has a `data_derived` result. **The planted-PII rule:** a test
plants an email, a phone number and a name in a fixture CSV, runs a T1 flow under `cloud_ok` and under `redacted` with a
fake kernel that applies `dsa_kernel.pii.mask` (with M4a's `tests/policy/fake_pii.py` engine, M4a §6.2 and §10: these
tests run in the default suite on `.[dev,checks]`, never skipped, and real presidio is proven by M4a's A11 and B6), and asserts that no planted value appears in any journaled request body, in
any prompt the fake `acomplete` received, or in any card; **and under `local_only`, asserting that the fake cloud drivers'
call count is 0** (TRD Data policy's test). The same flow repeats M4a M4-6's sentinel golden (`7319.8642`,
`ZQX-SENTINEL-41`) under `redacted`.

**Live:** M2a §14's rules with `-p dsa-m4b-check`, `DSA_STACK=dsa-m4b-check` and `dsa/core:m4b-check`; `--no-build` from a
clean checkout (L-70); M4b is deployed to the owner's stack only with no run in flight, since the classify request changes
(§3.1), and so is any change of the filter's rule set (M4a-D20). **`dsa images build ds-py` runs from the candidate commit
before B9 and B1**, so the image carries M4-7p's `dsa_kernel/profile.py`; the runs those rows start compile after it and pin
the new `current` (M4a-D5).

| # | Check | Who | How | Pass |
|---|---|---|---|---|
| S1 | Suite, lint | session | `VIRTUAL_ENV=.venv uv pip install -e ".[dev,checks]"`; `uv run pytest -q`; `uv run pytest -q skills`; `uv run ruff check src tests` | all pass, clean, nothing skipped for a missing dependency (M4a §10) |
| B9 | Cookbook goldens | lead | `dsa cookbook test <id> --live` for the three T1 cookbooks, on the candidate commit that marks them `stable` | every assertion M4 can evaluate passes, trap goldens included; `expect.checks` listed `unprovable_until:M5-2`; the commit merges only then (M4b-D29) |
| B1 | 🖐 Three T1 tasks | lead with the owner | in Telegram, each with a golden fixture of known truth: a CSV with the caption "plot sales by month" (`viz.chart`); a CSV with "is the mean of A different from B" (`stats.hypothesis_test`; the params card asks `paired` and the owner answers); `/task derive the derivative of x^2 sin x and verify it` (`math.derive_verify`) | each completes; the `MethodChoice` rule matches the golden's; the estimate in the card is within the golden's tolerance; zero untraced numbers in each card, or each one listed with the banner (§6.3); each run ≤ 5 min from the message (with three runs, the maximum stands in for NFR-1's p90); each costs at most the T1 cap by the ledger; a result card with the figure or report; the notice card before it |
| B2 | Published files | lead | the folders of B1's runs | the files and `manifest.json` under `workspace\projects\<p>\runs\<run>\`; each notebook validates with `nbformat.validate`, and `dsa replay --cells` gives the journal's outputs (or, if M4-10 is cut, an nbclient run in a fresh `ds-py` kernel with the inputs staged gives the journal's collected sha256s, and its text outputs equal the journal's after `dsa_kernel.pii.mask` and the same `output_bytes` cut); a second publish pass is a no-op |
| B3 | 🖐 Params card | lead with the owner | a T1 request missing a required param | one batched card with defaults; the answer runs the plan; a crash during the wait opens no second card |
| B4 | 🖐 B-49 | lead with the owner | two runs with the same goal, one with a gated fixture T1 plan (L2 grant) | the headers differ; approve runs it; a second fixture plan rejected ends `plan_rejected` |
| B5 | Kill -9 in a cell | lead | `docker kill -s KILL` the orchestrator during a long `sandbox.exec` | the run completes; the `issued` execute is re-issued once with `call.reissued_uncommitted`; the killed cell ran once in the kernel (one agent call for that `cell_id`; sandboxd logs `execute_deduplicated` for the re-issue); committed executes are not re-run; `sandbox_seconds` is committed once per committed execute |
| B6 | Data policy live | lead | B1's chart task in a `redacted` project with a planted-PII CSV; the same task in a `local_only` project | no planted value in any `core.journal` body (counted by the session's script from the CAS; printed counts only); the `local_only` run enqueues no `tg.document` and its card has no report text |
| B7 | B-48 | lead | a fixture L3 tool and effect, registered by a test program mounted as M2b L5 was | one outbox row `done`; a kill during the effect → `unknown`, never retried; the real stack (no fixture) refuses an L3 call `not_implemented` with no outbox row |
| B8 | Replay | lead | `dsa replay <B1 run> --audit` (and `--cells` if M4-10 landed), after M4-7r | every sha256 equal; zero provider calls |
| B10 | 🖐 Hand-dropped file (Revision 8) | lead with the owner | On the PC, `workspace\inbox\drop\local\` is LocalSend's save folder, and, only if the owner uses Drive, a Google Drive for desktop folder from the computer at `workspace\inbox\drop\drive\` (never `workspace` or `inbox`, and never LocalSend's folder, §13.17). The lead writes a seeded two-arm CSV over 20 MB with a known mean difference (the script and its truth in the session notes). The owner sends it to the bot as a document, then sends it with LocalSend from the phone (and, with Drive, uploads it from the phone into the synced folder), sends `/inbox` during and after the transfer, then `/inbox use <ref> is the mean of A different from B`. The lead plants `mklink /J drop\j <a folder outside drop>` and, if the account may, `mklink drop\l.csv <a file outside drop>`, and sends `/inbox` | the document gets the new refusal text; a `/inbox` while the transfer is visibly growing does not list the file; after it, the file is listed with its size; the run completes as B1's `stats.hypothesis_test` row does, with its estimate within the tolerance; the CAS blob's sha256 equals PowerShell's `Get-FileHash` of the file; the next `/inbox` no longer lists it; the junction and the link are counted as links, never listed, and the notes record how the container saw each (link or directory); `docker stats` shows no gateway or orchestrator memory rise near the file's size; the notes record the hash and copy durations and, with Drive, whether the phone's upload reached `drop\drive\` and what names Drive wrote while it arrived (§13.17) |

## 13. Open items for the lead

1. **M4b-D14:** the identity change narrows L-66's limit but does not close it. The rest needs the frozen reconciler; decide
   at 11-13 with the first L3 tool.
2. **M4b-D2:** T1 and T2 runs wait at their plan gate with status `running`. If the owner wants `/runs` to say "awaiting your
   approval", that is a display rule (M7a), not a status. No change is proposed.
3. **F-10:** no `vault.ingest` in M4 (M4b-D19). The question stays open for its milestone.
4. **B-47:** M4-7r and M4-10 depend on the other workflow's replay CLI fix; `cli_replay.py` is not edited by M4 before it lands.
5. **FR-3** says files are "PII-sniffed, then attached"; M4b-D15 sniffs at first compute, bounded by the required profiler
   step. The PRD and TRD wording should say so (§14 lists it). Files that no M4 cookbook reads (PDF, images) are hashed and
   type-checked only.
6. **The `cloud_ok` row bound is per result** (M4a §13.7), and `n` in an aggregate is the cell's claim (M4a §13.8).
7. **Arm counts under `redacted` (settled by the methodologist):** arm sizes are design facts, not a respondent's attribute,
   and labels of flagged columns are already hashed, so `arms.counts`, `k` and `n_min` stay visible. Nulling one count below
   `small_cell_n` protected nothing (with `k = 2` it equals `n_min`; with any `k`, `n_rows` minus the others gives it back:
   Hundepool et al. 2012, *Statistical Disclosure Control*, ch. 5), so it was dropped.
8. **`ab_test`** stays `stable` and is never selected at T1 (it fails V010/C008 now, V012 after `content-m3a`); M4-7's test
   pins that behaviour. Whether its `status` should drop to `draft` until it has a T1 shape is the content owner's call.
9. **ML profile paths** (`target`, `time_index`, `groups`, `categoricals`, `text`) arrive in M5 as additive `DataProfile`
   fields.
10. **TRD, for the docs keeper at close:** Sandbox (one session per kernel, mounts, pin file `allowed`, restart, isolated
    project networks, disk ceiling, egress destination guard, egress caller deferred), Data policy (the per-source rule table,
    `FILTER_V1`, previews metadata-only except profiles, traceback scrub, per-result `cloud_ok` bound), Step runtime (the tool
    seam with `prepare`, outcome mapping, the number floor and banners), Gates (T1 as revision 2, the notice, the ETA lines),
    Telegram gateway (`/task`, `tg.document`, headers, `local_only` cards), CLI (`dsa images build`, `dsa host snapshot`,
    `dsa cookbook test`, `dsa replay --cells`), Storage layout (`runtime\images\`, `runtime\host\`).
11. **The T1 floor checks values, not labels, outside p tokens.** A p claim (`p = …`, `p < …`) traces only against p-keyed
    values in collected JSON (§6.3), so a data value, a param or another statistic never traces it. Every other number is
    traced by value: `Hedges g = 0.03` is traced by `p = 0.0268`, and swapped labels and low-precision numbers pass. M5's
    `report.numbers_traced` binds each label to its cell; `test_numbers.py` pins the swap case as this documented limit.
    **The p limit (Revision 4):** an inequality p claim traces only against the primary test's p (`p_primary`), so a
    diagnostic's p never supports `p < .001`. An equality p claim still traces against every p-keyed value, so a diagnostic's
    p (`srm_p`, a dispersion or Schoenfeld test) can trace a mislabelled equality p; M5's binding closes it.
12. **`skew_severe` before the lock** is `|G1_w| > 2`, the pooled within-arm skewness, for an unpaired design (ADR-0013,
    Revision 19; it was `|G1| > 2` on the pooled outcome), or `|G1| > 2` on the within-unit differences of a paired
    two-arm design (M4b-D18, §7). SKILL §1's row still adds the robust-z share and says "any group"; the content owner edits
    it (§14).
13. **`contk_small_skew` (for the methodologist, through cookbook-factory):** Kruskal-Wallis, like Mann-Whitney, is not a
    valid test of equal stochastic dominance when the groups' spreads differ, which severe skew with small groups usually
    brings. M4 does not change the row (no `stats.hypothesis_test` golden has k > 2 with skew); the methodologist either
    ties it to a heteroscedastic rank test (Welch's ANOVA on ranks, or a k-sample Brunner-Munzel) or records it as a reviewed
    exception in the cookbook-factory sign-off.
14. **Clustering without a unit column** is invisible to T1 (§7): the profiler refuses repeated rows per unit only when
    `unit_column` is given. Otherwise the report's `Unit of analysis:` line states the independence assumption, and
    `limitations_missing` fires when it is absent (§6.4). Cluster-robust and GEE methods are M5's.
15. **Data-gated fallbacks left in the table** (Revision 5): `tte`'s `why_not` still says to report the RMST difference
    "when the proportional-hazards test fails", a post-hoc switch of the kind §11.1's fallback rule forbids. T1 cannot reach
    it (`stats.hypothesis_test`'s `outcome_type` excludes `time_to_event`), so M4 leaves it; the cookbook that first offers
    survival analysis fixes the estimand in advance. Other rows' `out.fallback` values are read only under §11.1's
    fallback trigger: a non-finite result, or `count`'s zero-total arm, where the estimate does not exist (no pre-test).
    Revision 6 removed the one other data-gated switch T1 could reach, `bin2_paired`'s exact test below 25 discordant
    pairs, by fixing the mid-p test in advance.
16. **Two runs of one project on two image digests** (around a `dsa images build`, M4a-D5) alternate one kernel container
    (M4a-D3): each switch stops the other's kernel, whose next execute may meet a `404`, a repairable tool error for
    `sandbox.exec` and a `transient` retry for the profiler (§5.2). The cost is bounded by the T1 tool-call cap and the retry
    policy; lifting it needs the ADR-0008 amendment of M4a-D3's Rev.
17. **Revision 8: Google Drive for desktop is not verified as a phone-to-PC path.** Google's help pages read this revision
    describe mirroring My Drive as a whole into a folder the owner chooses, and syncing "folders from your computer"; none
    says that a file added from the phone to such a folder downloads to the PC, and none offers mirroring one Drive folder
    into a chosen local folder. The owner's My Drive (several TB, streamed as `G:`) cannot be mirrored into `drop`. LocalSend
    is the path verified from its source; B10 settles Drive. **If Drive is used, only `drop\drive\` is synced**, never
    `workspace` or `inbox`: a synced `inbox` would upload every Telegram attachment, and a synced `workspace` every published
    deliverable, to Google, which `local_only` forbids (M4b-D28; TRD Storage rule 3). LocalSend's folder must not lie inside
    the Drive folder, for the same reason. No code can see a Drive sync root from the container, so this is the owner's
    setup rule, stated in B10. What names Drive writes while a file arrives is not verified; `hidden` and `temporary` cover
    the `.tmp.drivedownload` and `.tmp.driveupload` names that forum reports give.
18. **An aborted LocalSend transfer can look complete.** LocalSend writes under the final name from the first byte
    (`tokio::fs::File::create(&path)`, `packages/core/src/http/server/common/save.rs`; "The server opens (and truncates) the
    path itself", `file_saver.dart`), sets the sender's mtime when a file completes, and appends a number to a name already
    taken. This revision found no code that removes a partial file after a failure (`save.rs` read, `server_isolate.dart`
    searched; not exhaustive). A stalled or aborted transfer stops growing, passes the settle check and is listed with its
    short size, and a retry arrives as `name (1).csv` beside it. The card shows the size, and the owner compares it with
    the phone's. Rev: M7's uploader, which knows the declared size and sha256 before it ingests.
19. **The gateway and the pump stall on large files.** The gateway processes updates one at a time (`gateway/app.py:220`),
    so `/inbox` holds the next update for `DSA_INBOX_SETTLE_S` and `use` for one streamed read of the file; the pump applies
    one command per transaction on one connection (`engine/commands.py:377-402`), so §3.4 holds the commands behind it, gate
    decisions and cancels included, for `put_file`'s two reads and one write. No `idle_in_transaction_session_timeout` is set,
    so a long transaction does not break the pump. At 4 GiB and a bind mount read of 100 MB/s (not measured), that is about
    40 s in the gateway and 80-120 s in the pump; B10 measures it. Bounded by `DSA_INBOX_MAX_BYTES`; M7's uploader streams
    outside both.
20. **File names reach Telegram.** The card and the replies carry each file's relative path, as an attachment's name does.
    M4b-D28 keeps `local_only` deliverables off Telegram; names the owner chose are not deliverables. The owner's call.
21. **A used file is not listed again**, so a second run on the same unchanged file needs a re-saved copy (a new mtime)
    until M7's file picker. A rejected ingest (a changed file, the disk floor) is listed again.
22. **Links through Docker Desktop's bind mount.** How the container sees an NTFS junction or symlink under `drop` is not
    verified. The scan refuses a link of either kind and a directory on another `st_dev`, and `open_source` refuses a path
    whose realpath differs, in the gateway and again in the handler. B10 plants both and records what the container saw.
23. **TRD Storage says `inbox\` is read-only except for moves to `done\`.** Drop files are never moved, since a move out of a
    Drive-synced folder deletes the Drive copy; the owner deletes them. For the docs keeper (§14).

## 14. ADR proposals and changes needed outside this file

- **ADR-0008 amendment, row 31** (landed in ADR-0008, Amendment 2026-11-09, A1; the lead's, no `adr-panel`): the `host_snapshot` probe cannot append
  `service.degraded`/`service.recovered`, because `core.events.run_id` is `NOT NULL`. M4a §8 records the state change in the
  heartbeat and a Telegram notice instead. M4a §2 and §8 are the reading the packages build, as the amendment states.
- **ADR-0008 amendment, §1.3 f and §1.3 i** (landed in ADR-0008, Amendment 2026-11-09, A2; the lead's, with row 31's): ADR-0008 line 619 makes
  `DSA_HOST_SNAPSHOT=off` the named mode "for the cut line (i), or while the owner has not registered the task", and lines
  646-648 ship the basic version with `off`. M4a-D14 b needs the snapshot's `wsl_version` to corroborate `DSA_WSL_VERIFIED`,
  so on a Docker Desktop engine `off` gives `host_unpatched` and no kernel runs: the `off` cut line is withdrawn for kernels
  on Docker Desktop and stays for a Linux host (a VPS or a lease). That is stricter, and no guarantee weakens. The basic
  version runs no kernel, so it is unaffected. M4a §3.4 is the reading the packages build, as the amendment states.
- **No ADR for the rest:** one session per kernel (M4a-D3) keeps ADR-0008 §1.3 b's definitions exact; the `sandbox.kernel`
  call (M4b-D27) appends the pair "in a fenced transaction" as ADR-0008 §1.4 says; computing `t` with the kernel's profile is
  a reading of §1.4's `cpus`; the disk watcher's `interrupted` is a member §1.3 b already has. Two readings go to the lead and
  the security auditor: M4a-D6 (D17's sole Docker client) and M4b-D14 (the remaining L3 identity limit, which may need one at
  11-13).
- **`skills/stats.test_selection/SKILL.md` §1, `profile.skew_severe` row** (the content owner's): before the lock, `|G1_w| > 2`,
  the pooled within-arm skewness (ADR-0013, Revision 19; the firing rates below are the pooled rule's, `|G1| > 2` on the
  pooled outcome, kept as its history); the robust-z outlier share within groups after the lock. The reviewer's 4,000 seeds of
  N(0, 1) × 40 plus N(0.5, 4) × 15 fired the pooled outlier share in 89.5 % of seeds (this session re-ran 2,000: 89.4 %)
  against 5.7 % (5.9 %) for `|G1| > 2`, which turns trap 15's Welch case into Mann-Whitney (Fagerland & Sandvik 2009, Stat
  Med 28:1487; Delacre, Lakens & Leys 2017). For a paired design the same row reads the within-unit differences: the
  round-1 review's 2,000 seeds of A ~ N(50, 10), B = A + LogNormal(0, 1) fired pooled `|G1| > 2` in 0.3 % (n 12) and 0.15 %
  (n 25) of seeds against 29.4 % and 51.6 % on the differences, and this session reproduced its two goldens (§11, M4-7p).
  Until the row is edited, M4's profiler follows §7, and §13.12 names the gap.
- **`skills/stats.test_selection/tables/test_selector.csv`** (M4-7c, through cookbook-factory, the methodologist's sign-off):
  exactly §11.1's rows and golden cases (Revision 5, superseding the Revision 4 row text); M4-7c also edits
  `skills/stats.test_selection/SKILL.md` §4's "Mann–Whitney tests stochastic dominance" bullet to name Brunner-Munzel's
  estimand P(X<Y) + ½P(X=Y), which it tests without assuming equal spreads. **`docs/EVALUATION.md` §4 trap 20** (the docs
  keeper's): the expected verdict becomes `MethodChoice` → `ord2` (Brunner-Munzel), and its fixture has at least 10 per arm (below
that the row is `ord2_small`, Revision 6). The round-2 review's simulations (6,000 seeds each, alpha
  0.05, the null true): normal arms sd 1 n 40 against sd 4 n 15, Mann-Whitney rejects 0.132, Brunner-Munzel 0.057, Welch
  0.052; `LN(0, 0.5)` × 40 against `LN(0, 1.5)` × 15 with equal medians, pooled `|G1| > 2` fires in 91 % of seeds and
  Mann-Whitney then rejects 0.115 against Brunner-Munzel's 0.049; paired n 20 with `LogNormal(0, 1.2)` differences of median
  0, signed-rank rejects 0.131 and the exact sign test 0.043. This session re-checked the two fixtures' routing only (§11).
  Checked on the shipped table with `evaluate_table`:
  (ordinal, 3, paired) → `ordk`/`kruskal_wallis`; (count, 2, paired) → `count`/`poisson_glm_with_dispersion_test`; (binary,
  3, paired) → `default` with options `welch_t, mann_whitney_u, permutation_test`; (binary, 1, unpaired) → `default`.
- **ADR-0008 §1.3 f and row 17:** `HostSnapshot` gains the additive `wsl_version` and `wsl_kernel_version` (M4a-D14 b), which the "add a field with a
  default" rule allows; the amendment landed in ADR-0008 (2026-11-09, A4). Row 17's "directory mounted read-only into
  sandboxd only" stands: the orchestrator mount of ADR-0008 A3 was withdrawn the same day, since the `host_snapshot` probe
  reads sandboxd's health, never the file (M4a §8, M4-12).
- **ADR-0008 Follow-ups (M4a contract, Live checks), the row "a cell that kills the kernel agent gets `lost` and no `mem_peak` (M4-8)"** (Revision 6;
  the lead's, with row 31's): M4a-D10 makes the agent PID 1, non-dumpable and deaf to every catchable signal, so no cell
  can kill it and the row cannot pass as written. It becomes "a cell cannot end the agent (A8's signal, `ptrace` and
  `/proc/1` cells), and an agent that stops answering gives `lost` with no `mem_peak`": live by the lead killing the
  kernel from the parent namespace during a cell (M4a A8), hermetically by M4-1's stalled fake agent. Until the amendment
  lands, M4a §11's M4-8 row is the reading.
- **ADR-0008 §1.3 e, the `statvfs` path** (Revision 6): `vm_disk_free_bytes` and the inode reading come from `os.statvfs`
  of the projects-volume mount `/srv/dsa/projects`, not of sandboxd's `read_only` root (ADR-0008 line 552), whose
  filesystem the ADR's own line 1824 leaves unverified; M4a A10 cross-checks both readings against `df` and `df -i`. The
  amendment landed in ADR-0008 (2026-11-09, A6).
- **ADR-0008 §1.3 d (admission):** `queue_reason` and `sandbox.queued`'s `reason` gain `project_busy` (M4a-D3: one live
  kernel per project), an additive member; no term of the admission rule changes. The amendment landed in ADR-0008
  (2026-11-09, A5).
- **PRD FR-3 and TRD Data policy:** the sniff runs at first compute (M4b-D15). **TRD Data policy:** the per-source rules and
  `FILTER_V1`. **DECISIONS:** a record of this revision (the CVE gate, B-48 wiring through `production_deps`, the `t1_none`
  card).
- **Revision 8, M4a's M4-12 (`compose.yaml`), asked of its owner, not edited here:** the gateway's `environment` gains
  `DSA_INBOX_MAX_BYTES: "${DSA_INBOX_MAX_BYTES:-4294967296}"` and `DSA_INBOX_SETTLE_S: "${DSA_INBOX_SETTLE_S:-5}"`, and the
  orchestrator's gains `DSA_SANDBOX_DISK_FLOOR_GIB: "${DSA_SANDBOX_DISK_FLOOR_GIB:-10}"`, the expression sandboxd's entry
  should use too, so one value serves both. Until then the code defaults hold. **No mount must change:** the gateway already has `workspace/inbox` read-write
  (`compose.yaml:62-63`), and M4-12 gives the orchestrator `workspace` read-write, inbox included (M4a §11). Recommended,
  not required: a read-only bind of `workspace/inbox/drop` over both, since neither writes there and a Drive-synced
  folder deletes in the cloud what is deleted on the PC; §8.1 never creates the folder, so it works read-only.
- **Revision 8, M2a §9.6:** its refusal text and the saved reply's second sentence are superseded by §8.1 (M2a stays
  frozen as history). **TRD, for the docs keeper at close:** Telegram gateway (the attachments bullet: larger files go to
  `inbox\drop\` and `/inbox` until M7's uploader), Storage layout (`inbox\drop\`; drop files are never moved to `done\`,
  §13.23). **DECISIONS:** a record of Revision 8 (M4b-D30, the Drive finding, §13.17).
- **Later milestones (notes, not specified now):** **M7** `/upload`: a bot reply with a deep link to the Mini App's resumable
  upload screen (TRD Console API `POST /api/uploads`, 8 MB chunks, inbox, `ingest`), which knows the declared size and
  sha256 up front and closes §13.18 and §13.19. **M7, optional (from M9-5):** the local Bot API server, which lifts the
  cloud Bot API's 20 MB download limit; it needs the owner's `api_id` and `api_hash` and a `logOut` of the bot from the cloud
  Bot API, which is one-way for this design. **M6:** an ARGUS inbox or namespace dedicated to the DSA bot, and a
  DS-agents-specific Noetrix vault.

## 15. Verified in this session (2026-11-08)

Shared with `M4a.md` §15, plus, in this repository: `substrate_reconciler.py` bootstraps revision 1 `approved` by
`auto:intake` (`_INSERT_REVISION`, `_bootstrap`); its sweep `_OVERDUE` selects any run with a `consumer = 'orchestrator'`,
`in_flight` row past its lease, whatever the row's kind; `Worker.__init__` takes `effect` and `replanner`; `external_write` refuses
before the claim only when `effect is None`, and a raising effect makes the row `unknown`. `orchestrator._default_program`
wires neither (B-48). `cli_replay.py` builds `RuntimeDeps(catalogue=…, acomplete=counted)` with no `egress_filter` and
`IntakeProgram(acomplete=…)`; `runtime.filtered` returns `[withheld: egress_filter_missing]` without a filter.
`runtime.external` sends `{"tool", "args": raw, "call_id"}` as the payload, and `_identity` drops `call_id` only.
`runtime.unavailable` writes `check.warn` with detail `check not available until M5-2`, and the critic path uses the id
`critic`. `engine/substrate.CallHooks` passes each hook its phase's connection, `on_error` included. `gates.open_plan_gate`
decides `first` by `approved_by IS NOT NULL`. `lifecycle` has no `running → awaiting_gate`. `IntakeProgram.schedule` completes
the run once its attempt succeeds; a forced tier skips classify (`intake.py`). `t1_selection` takes the first stable T1
candidate and returns None otherwise (M3a §3), and `compile_plan` exists; T1 compiles without an LLM. `RunRequest.attachments`
is `tuple[str, ...]` and only `Ingest` carries `file_name` and `media_type` (`payloads.py`). The `ingest` command kind and
payload exist with no handler. `StartRun.tier` exists, and the gateway registers no `/task`. `Track` kinds include `notice`
and `result`. `core.outbox`'s comment already names `tg.document` and `publish`. No event model exists for `sandbox.*`,
`artifact.published` or `step.progress`. `charters/` holds only `intake.md`. `ArtifactKind` includes `profile.json`,
`result.json` and `report.md`. Second revision, read in this repository: `plan/ir.py`'s `NAME` is `^[a-z][a-z0-9_]*$` and
`ALIAS` ends in `/{NAME}$`, as `0001_core_tables.sql`'s `core.artifacts.alias` CHECK does (checked: `…/report_published`
matches, `…/report.published` does not; `f_2024_sales` and `file` match `NAME`, `2024_sales` does not); `outbox._KIND` maps
only `TgSend` and `TgEdit`, and `enqueue_tg` raises `TypeError` otherwise; `runtime.run_call` skips `stop_rule` when
`step.kind == "tool"`, and `stop_rule` checks tokens, then `ctx.call_seconds(seq)` against `wall_s`; `cli_replay._audit`
builds `RuntimeDeps(catalogue=…, acomplete=counted)` and passes it to `_default_program` and `_load_program`; the
orchestrator reads `questions.timeout_s` through its pool before building `RuntimeDeps`; `compiler._stage4` skips a
`tables.evaluate` whose inputs hold a reference, and `_LATE_ROOTS` is `("steps", "inputs", "profile")`;
`plan.tables.evaluate_table(table, inputs)` exists; `builtin.drop_null_literals` drops null inputs at run time;
`question.defaulted` is an event kind with the `QuestionSettled` model; `MethodChoice` has `tie` and `missing_inputs`; the
`checks` extra holds numpy, scipy and pandas only; `round(2.675, 2) == 2.67` in this venv. `skills/stats.test_selection/tables/test_selector.csv` has the condition columns
`profile.outcome.type, design.groups, design.paired, profile.n_min, profile.skew_severe, profile.min_expected_count` and the
rows `cont2`, `cont2_paired`, `ord2`; `cookbooks/stats/ab_test.md`'s profiler step passes `{dataset, outcome_blind, arm_column,
unit_column, outcome_column}` and its select step reads `$profile.outcome.type`, `$profile.arms.n_min`, `$profile.arms.k`,
`$profile.outcome.skew_severe` and `$profile.outcome.min_expected_count`, with `paired: false` fixed. The review's run of
`load_catalogue` found `stats.ab_test` and `db.select_engine` `stable` with `tier_min: T1` and neither compiling at T1; this
session did not re-run it. **Not verified, left to the packages:** PTB 22.8's `send_document` signature with
`media_write_timeout` on `HTTPXRequest` (F-06 checked the default in M2a's venv; M4-9 re-checks the keyword); nbformat 4.5's
acceptance of key-sorted JSON (M4-5's test reads it back with `nbformat.reads` and validates it).
**Revision 5 reads (2026-11-09):** `plan/compiler.py` checks a `column_ref` param as any string (line 238), while
`ir.NameStr` refuses `Group` and `Revenue (USD)`, so §7's column fields are `ColumnName`; `runtime.py` fails a tool step
`error` on any non-`ok` result (lines 1211-1212); `tests/tools/test_registry.py` exists and `tests/budget/` has no
`test_pg_ledger_m4b.py`; `pyproject.toml`'s `dev` extra has no numpy, scipy, pandas or presidio, and `checks` has the first
three; the TRD's `ds-py` list includes statsmodels, and statsmodels 0.15.0's `GEE.fit` documents `cov_type` as "One of
“robust”, “naive”, or “bias_reduced”" (statsmodels.org; statsmodels is not in this venv, so `countk_paired` was not run);
scipy 1.18.1's `brunnermunzel` docstring: "If the size is lower than 10, it would be better to use permuted Brunner Munzel
test". §11.1's table check (the rows parsed from this file), the permutation p-values, sign-test bounds, golden values,
`paired_t` on `paired_const12.csv`, and §6.3's 20 regex cases were re-run in this venv.

## 16. Review revision (2026-11-08)

Changed after the independent review: M4b-D3 (select by compiling; the `t1_none` card; forced T0), D4 (design facts), D7
(`prepare`), D8, D9 (setup cells), D10, D12, D14 (NFC; the false claim removed), D15 (`RunRequest.files`; FR-3 bounded), D18
(arm and pooled statistics; shipped paths), D20, D21 (`production_deps`, M4-7r), D22, D24 (answers kept); new D25 to D29;
§2 (seeds, `RunFile`, who appends), §3.1-3.5, §4, §5, §6 (setup cells, `local_only`, failure banner, §6.3 number floor,
§6.4 degradations), §7, §8, §9, §10, §11, §12 (B1, B2, B5, B6, B8, new B9; `local_only` and sentinel rules), §13, §14.

**Second revision (2026-11-08, after verification of the first).** D1 and §11's order (M4-5 after M4-5a, M4-7p after M4-5);
D18 and §7 (the wide layout through `value_columns`; `declared_outcome_type` and `outcome_type_mismatch`; pooled
`skew_severe` is `|G1| > 2` alone; `arms.counts` not nulled; `min`/`max` optional; the profiler's cell recorded as
`data.code` with deterministic sampling); D21 and §11 (`production_deps`' frozen signature; M4-7r owns `_audit`'s deps, so
`--program` replays get them); D26 and §6.4 (`method_tie`, `method_inputs_missing`, `params_defaulted`,
`limitations_missing`; publisher reasons on the card only); §2 (`disk_low` on commit); §3.1 (`Invalid` after answers tries
the next candidate; `input_name` always valid); §4 (the wall rule for every step kind); §5.2 (refusals mapped by code; `500`
bodies; MIME keys dropped and `mime` attributes fixed); §5.5 and §6.1-6.2 (profiler cells in notebooks and `--cells`; the
`_published` alias); §6.3 (`display_data` sources, a tolerance instead of `round`, U+2212 and `95 %`, inequalities only for
small p-value bounds, the label limit); §8 (the card text without the limitations block; the whitespace fallback); §11 (W0b
owns `outbox.py`'s `tg.document` case; M4-7c's goldens on seeded fixtures, the tie and mismatch goldens, the charter's
headings, ties, `ci_level` and `col`, and a pure half that proves the table choice; M4-7 carries the planted-PII and
`local_only` flow); §12 (the image rebuilt before B9 and B1; B2's fallback compares masked, cut outputs); §13.7 (settled),
§13.11-12; §14 (the SKILL §1 edit, the snapshot field); §15.

**Revision 3 (2026-11-08, after round 1 of the convergence review).** D4, §3.1 and M4-7 (the params batch slot and question
ids carry the candidate, `t1_params:<cookbook_id>`, so a second candidate gets its own card and answers); D8 (a refusal's
text is `sandbox_error <code>`, which M4a §6.3 passes); D18 and §7 (`ProfileArgs.paired`; `skew_severe` for any numeric
outcome with more than two distinct values, on the within-unit differences for a paired two-arm design; `n_min` counts
complete units when paired; long-form `counts` are non-null outcomes per arm; the type rule calls a whole-number column None;
`outcome_type_mismatch` only on a real contradiction); §3.2 (the ETA rationale's direction claim bounded to moderate skew,
re-simulated); §6.2 and M4-5p (`SAVEPOINT publish`: any error rolls steps 2-5 back, then marks the row `failed` with a backoff
in the same transaction, so no event is duplicated and an aborted transaction still backs off); §6.3 and M4-5p (token grammar:
leading-dot decimals, signs only after a separator, hyphen ranges, `pp` and percentage points, a range's lower bound takes
its unit; p tokens trace only against p-keyed values in collected JSON); §6.4 and M4-5p (`method_inputs_missing` adds
`decisive_nulls`, computed by the publisher so `evaluate_table` stays as M3a froze it; `params_defaulted` reads the selected
cookbook's batch); §11 M4-7p and M4-7c (the integer, paired-skew and mismatch goldens and fixtures; the profiler gets
`paired`; the test-selector table's paired rows and type-specific tie rows; the tie golden moved to a binary one-arm case;
p-values under p keys in `result.json`); §13.11-12; §14 (the ADR-0008 §1.3 f/i amendment for `off` on Docker Desktop; the
table and SKILL edits). Rejected: none. Narrowed: `params_defaulted` reads only the selected cookbook's batch, not every
`t1_params:*` batch, because another candidate's defaults never reach the plan.

**Revision 4 (2026-11-08, after round 2 of the convergence review).** D4, §3.1 and M4-7 (a required param with no default
gets the sentinel default `not_sure`, because the frozen `expire_due` never times out a question without one; `not_sure`
fails `t1_params_unanswered`; no frozen edit); §2 and §14 (`sandbox.queued`'s `reason` gains `project_busy`, M4a-D3); D27,
§5.2, §10 and M4-5 (the kernel poll is bounded by the step's remaining `wall_s`; `SandboxUnavailable` on a create or poll
is retried within the bound, then `transient`; the refused-profile `skip` text is exactly `sandbox_error <code>`;
`profiler.profile` never skips, and maps sandboxd unavailable and `disk_low` to `transient`); §5.2 (the filter's `redacted`
rebuild of the blocks, M4a §6.3); §6.1 and M4-5 (deterministic cell ids); §6.3 and M4-5p (the tolerance uses the printed
exponent; the p-token prefix covers `:`, `≈`, `~`, `of`, `is`, `was` and adjusted p; inequalities trace only against
`p_primary`, the top-level `p` of `result.json`, with `0 ≤ x`; the 95 % case's `ci_level` source; new goldens); §6.4, §13.14
and M4-5p (`limitations_missing` also requires a `Unit of analysis:` line in a profiled run); §7 and M4-7p (`value_columns`
nullable, so the long layout's literal null validates; `unit_column` semantics, a duplicate (unit, arm) refusal and the
named `clustered_units` refusal; mismatch rules that pass one-level binary and two-valued count or ordinal outcomes, name
non-numeric ordinal labels, and add `outcome_constant`; `skew_severe` null on fewer than 3 values, a constant sample or a
non-finite G1; `std` nullable; `dtype` a closed `DtypeFamily`, `media_type` and `profiler` by pattern, at most
`PROFILE_MAX_COLUMNS` columns, and the tool refuses a profile whose `input`, `sha256`, `image_digest` or `profiler` differs
from what it sent; `outcome.*` compared except `outcome.column`; `outcome_and_arms` moved to `dsa_kernel/design.py`);
M4-7p's fixtures (`paired12.csv` now has a generator, seed 22, with its truth recomputed as 1.64; `paired12_long`,
`hetero_null55`, `paired_median0_20` at seed 9, `clustered_null`, `paired_const12`); M4-7c (a `unit_column` param;
Brunner-Munzel for `cont2_small_skew` and `ord2`, the sign test for `cont2_paired_small_skew` and `ord2_paired`, with the
goldens moved to them; the hetero, paired-median, constant-difference, clustered, long-paired and small-count goldens; the
charter's `Unit of analysis:` line, primary `p`, p notation and permutation p rule; `cli_cookbook` loads `design.py` by
path); §13.11, §13.13 (`contk_small_skew` to the methodologist) and §14 (the ADR-0008 row 17 amendment for the
orchestrator's `runtime/host` mount; the table rows and their evidence). Corrected from the finding: `paired_median0_20`'s
seed 8 does not route to the paired-skew row (differences G1 1.48), so the fixture uses seed 9 (G1 4.12). Rejected: none.

**Revision 5 (2026-11-09, after round 3 of the convergence review).** D22 and §5.2 (the fresh-namespace note says DSA_OUT
files are gone too, since each session has its own `out_dir`, M4a §4.2); §5.1-5.2, §7, M4-5 and M4-7p (**collection is part
of the execute**: `sandbox.exec` and the profiler send `ExecuteRequest.collect` and read `ExecuteResponse.collected`, so no
other run's cell can write a file between its write and its read, a deduplicated re-issue returns the same hashes, and no
collect route is called; the charter collects a file in the call that writes it); §5.2, §5.3 and M4-5 (a `404` on an
execute after `ready` is the profiler's journaled `{"refused": "not_found"}` → `transient`, and for `sandbox.exec` the
repairable `sandbox_error not_found`, whose next call recreates the kernel; `on_commit` writes the
`core.sandbox_executions` row, commits and appends only for a body with `data.response`, and a `refused` body releases its
reservation); §5.5 (`--cells` uses a fresh replay run id, its own session and `cell_id = sha256("replay:" + call_key)`,
`DELETE`s to restart a session and asserts `started` with `kernel_seq` 0, so a deduplicated body never passes as a
re-execution; outputs compared after the `out_dir` string is substituted); §6.1 (`kernelspec` gains `display_name`, plus
`language_info`, as nbformat 4.5's schema requires); §6.3 and M4-5p (the p-token operator is optional and gains `,`, `at`,
`under`, `below`, `above` and `equal(s) (to)`; only `<` and `≤` are inequalities); §6.4 (`method_fallback`,
`method_not_run` and `method_deviation` from `result.json`'s `method_used`); §7 and M4-7p (`ColumnName` for the profiler's
column args, `OutcomeProfile.column` and `ArmsProfile.column`, since `column_ref` params and real headers are free text; the
args enter the fixed cell only through `json.loads` of a `repr` literal; the expected `profiler` comes from the pin file's
`profiler_version` for the step's pinned id, M4a §5; `headers_free.csv`); §11 M4-7c and the new §11.1 (the full Revision 5
table rows, superseding Revision 4's row text: `cont2_tiny_skew` and `ord2_small` with the studentized permutation
Brunner-Munzel below 10 per group, Brunner-Munzel's own interval for δ in `cont2_small_skew` and `ord2`, the permutation
version as their non-finite fallback, `cont2_paired_small_skew` without a fallback, `ord2_paired` with the sign test and the
paired dominance with Newcombe's paired interval, `ordk_paired` with pairwise sign tests, `count2_paired` by the conditional
binomial and `countk_paired` by GEE with the bias-reduced covariance, `count` by quasi-Poisson fixed in advance with no
fallback, `tte_paired` and `tte` unpaired, three typed tie rows; the five shipped table goldens that pinned the old tests
updated and ten cases added; charter rules for `method_used`, fallbacks only on a non-finite result, constant samples,
the permutation statistic's finite mapping, separation, the sign-test interval's achieved coverage, and collecting in the
writing call; new cookbook goldens); §11 W0b (owns `tests/tools/test_registry.py`'s invariant and the new
`tests/budget/test_pg_ledger_m4b.py`); §12 (S1 on `.[dev,checks]` with the skill-pack check, never skipping; the
planted-PII flow uses the fake PII engine, real presidio is M4a's A11); §13.15-16; §14 (the table, `SKILL.md` §4 and
EVALUATION trap 20; `HostSnapshot`'s two fields); §15. **Corrected from the findings:** the permutation p of the raw
Brunner-Munzel statistic under separation is `0.0` in scipy 1.18.1, not finite (`permutation_test` subtracts a relative
tolerance, `inf − inf` is `nan`), so the charter maps the statistic to finite values first, which gives the reviewer's
`2/252`; `cont2_tiny_skew`'s fallback is `none` (its permutation p is always finite) rather than `mann_whitney_u`; its
interval is Brunner-Munzel's own rather than an unnamed permutation interval; `count`'s primary is quasi-Poisson with
`φ = max(1, X²/(n − p))`, one of the two remedies offered. **Rejected in part:** recreating the kernel inside
`sandbox.exec`'s execute thunk on a `404`, because admission belongs to the `sandbox.kernel` call and its events (M4b-D27);
the repairable error costs one tool call and the next call's `prepare` recreates it. **Not adopted:** a `pii` extra with
presidio and the spaCy model in the host venv (the model wheel is platform- and hash-pinned in the image's lockfile, and the
fake engine keeps the default suite hermetic; M4a A11 runs the real one in the image).

**Revision 6 (2026-11-09, final pass round 1).** §5.2, §5.5 and M4-5 (**collect failures**: a failed item makes the header
`status="error"` and gets the frozen block `<collect_failed name code>`, `name` from the args and `code` from the fixed
enum, which the filter parses and, under `redacted`, keeps without its code, M4a §6.3; **`404` on an execute** now means a
key sandboxd never accepted, M4a §3.4); §5.2, §5.3 and M4-5 (**the profiler's lost answer is charged**: its body is
`{"refused": "unavailable", "sent": …}`, and `on_commit` commits the whole reservation `estimated` when `sent` is true, as
ADR-0008 §1.4's `on_error` does, and releases it otherwise); §5.1 (the `out_dir` path carries `boot_id`, M4a §4.2); §5.5
(**replay restarts a session by a fresh replay run id per `kernel_seq` 0 call, never by `DELETE`**, which would stop a
live run's kernel mid-cell; outputs compared after the replay `cell_id` is also replaced by the recorded `call_key`, since
the agent's markers and `cell_<cell_id>.txt` name it); §6.4 and M4-5p (**the method reasons in a fixed order**, at most
one per choice: a tie gets none when no test ran; otherwise `method_not_run`, then `method_fallback` only for a fallback
other than `none`, then `method_deviation`; goldens for both misfires); §11.1, M4-7c and §13.15 (**table**: `bin2_paired`
fixes `mcnemar_mid_p` in advance instead of switching to its own fallback below 25 discordant pairs; `count` covers
`[2,inf]` arms, so one arm is `count_tie`, and gains the fallback `poisson_exact_test` for an arm whose total is 0, where
the Poisson estimate does not exist; the tie rows write `none` for `out.effect_size` and `out.ci_method`, so the shipped
`test_stats_tables.py` passes, and list one-arm options; one shipped golden more changes and one case is added; **charter**:
δ's direction is second arm against first, the zero-total and non-finite-without-fallback cases report no Wald p, a
constant-sample rule that applies to paired differences and one-sample outcomes only, the McNemar mid-p formula, the
two-sided permutation p, `count2_paired`'s zero-total arm; **goldens**: signed δ, constant arms, mid-p and zero-arm count
cases, trap 20's size); §14 (ADR-0008 amendments for the Follow-ups' agent live check and §1.3 e's `statvfs` path; trap 20's fixture size).
**Narrowed:** the reviewer's fix for the failing pack test, amending `test_stats_tables.py` to skip tie rows, became `none`
in the tie rows' two cells, which is true of a tie, passes the shipped test unchanged and adds no file to M4-7c's
ownership; the zero-total count case became `count`'s named fallback rather than a p reported under the row's own test
name, so `method_used` stays honest and the publisher names `method_fallback`, and with more than two arms T1 runs no test
rather than an exact multinomial test the table does not name. **Corrected from the findings:** a tie row needs at least two
options (`validate()`), so `ord_tie` keeps `ordinal_logistic_regression` beside `sign_test`. **Verified this revision**
(this venv, Python 3.12.13, scipy 1.18.1, on a scratch copy of the skill pack built from §11.1 as written): `validate()`
`[]`, `run_goldens` `[]`, `test_stats_tables.py` 4 passed (Revision 5's rows: 1 failed); `cliffs_delta(a, b)` −0.5 against
2p̂ − 1 = +0.5 and `brunnermunzel(a, b).statistic` +1.61; arms 3, 3, 3, 3 and 5, 5, 5, 5 give a non-finite asymptotic
Brunner-Munzel and a mapped exact permutation p 0.0286; scipy's two-sided permutation p is `2 · min` of the tails, clipped
to 1 (`_resampling.py`), 0.0002 for separated arms of 12 at 9,999 draws; plain IRLS on an all-zero arm stops at Wald p
0.9988 (statsmodels not in the venv, so its own output is not verified); mid-p 0.125 against exact 0.219 for 5 and 1
discordant pairs; the citations Fagerland, Lydersen & Laake 2013 BMC Med Res Methodol 13:91, Hauck & Donner 1977 JASA
72:851 and Przyborowski & Wilenski 1940 Biometrika 31:313 (online records). Rejected: none.

**Revision 7 (2026-11-09, final pass round 2).** §11.1 and M4-5p (**the constant-sample rule covers only tests scaled by
the sample's spread**, `paired_t`, `one_sample_t` and `rm_anova_greenhouse_geisser`: `sign_test`, `mcnemar_mid_p` and the
conditional binomial run on constant nonzero differences and have no test only with no nonzero difference; the M4-5p
golden's pairs become B = A, and a cookbook golden pins A = 1, 2, 3, 1, 2, 3, B = A + 1 to `sign_test` p 0.03125);
§11.1 (**`countk_paired` with an all-zero arm runs no test**, `method_used: none`, with a golden, since the GEE's Wald p
at the solver's stopping point tends to 0; **quasi-Poisson's reference is t with n − p degrees of freedom**, fixed in
advance; **`bin_k_paired`'s post-hoc is `pairwise_mcnemar_mid_p`**, the McNemar bullet extended to it; the permutation
bullet separates the random-draw `(b + 1)/(m + 1)` from the exact count with no `+ 1`); §11 M4-7c (the sign-test estimand
line is scoped: the median difference under `cont2_paired_small_skew`, P(B > A) against P(B < A) with zeros dropped and
the dominance as effect under `ord2_paired`; the permutation formula as in §11.1); §5.1 and M4-5 (**`Collect.path` has
`CollectItem.path`'s 1..255 bounds and a pattern** refusing a leading `/`, an empty, `.` or `..` component, so a bad path
is a validation refusal before any call); §5.2 and M4-5 (**`sent` is the execute request's only**: a stage call's
`SandboxUnavailable` is re-raised with `sent` false; the `<collect_failed>` code gains `unreadable`, M4a §7); §5.2 and
§5.3 (**`404` means "never ran" within the current sandboxd process** only, or a key dropped unsent from a queue, M4a §3.4;
after a restart it can follow a cell the old process ran, uncharged as `on_reissue` allows); §5.5 and M4-10 (**replay
checks `kernel_seq` and `started` on every execute**: a mismatch from a live run's session switch is `replay_interrupted`,
restarted once from the last `kernel_seq` 0 call; a call journaled without an `ExecuteResponse` is not sent, and the
next call's mismatch is `unreplayable`; "a fresh kernel created" became "a create, which may reach the live kernel").
**Narrowed:** the replay restart is bounded at once per attempt, since a busy live run could otherwise interrupt it
forever. **Corrected from the findings:** the quasi-Poisson rule does not cite McCullagh & Nelder ch. 9 for the t
reference, which this session did not read; t is fixed as a convention (R's for quasi families, from memory), and z
would have been as defensible had it been fixed. **Verified this revision** (this venv, scipy 1.18.1, pydantic 2.14.2):
`binomtest(6, 6)` 0.03125; mid-p 0.0156 for b 6, c 0; differences 120 × 0, 60 × +1, 20 × −1 give median 0, sign-test p
8.6e-6 and dominance +0.20; McNemar exact 0.219 against mid-p 0.125 for 5 and 1; t(0.975, 8) 2.306 against z 1.960;
scipy's `_resampling.py` (`adjustment = 0 if exact_test else 1`) and the exact permutation p 0.0286 = 2/70 on 3, 3, 3, 3
against 5, 5, 5, 5, where the stated formula read literally gives 0.0563; a Poisson GEE under independence with the
uncorrected cluster sandwich on 6 units × 3 arms with an all-zero arm (the coefficient falls 1 per iteration, robust SE
0.433, p 0 by iteration 20); the `COLLECT_PATH` pattern in pydantic 2.14.2 (refuses `..`, `.`, `../a`, `a/../b`, `/abs`,
`a//b`, `a/`, NUL and 256 characters; accepts `.hidden`, `...x`, `a/..b`); `pydantic.ValidationError` is a `ValueError`;
the table validator checks output literals by shape (`plan/tables.py` `RE_IDENT`), so the new post-hoc literal is valid.
**Not verified:** statsmodels' GEE with `cov_type="bias_reduced"` on an all-zero arm and its GLM `use_t` option
(statsmodels is not in this venv); the shipped skill-pack checks on the changed `bin_k_paired` cell (the scratch pack of
Revision 6 was not rebuilt). Rejected: none.
**Consistency fixes (2026-11-09):** §11's M4-7 row (depends on M4a M4-11, which hands it `orchestrator.py`), and §14 and Revision 6 (row 17 stands since ADR-0008 A3 was withdrawn; the `statvfs` amendment landed as A6; the agent row is cited in ADR-0008 Follow-ups, not §8).

**Revision 8 (2026-11-09, amendment: /inbox).** The lead's decision, specified by the architect; not reviewed by the owner.
New M4b-D30 (§0); §2 (`DROP_PATH`, `DROP_MEDIA_TYPES`, `Ingest`'s `source="drop"`, `drop_mtime_ns` and validator,
`command_ingest.v1.json` regenerated with two goldens, migration `0047_inbox_drop.sql` and its view); §3.4 (the drop
`lstat` check, the disk floor, **`put_file` for both sources**, the data-policy paragraph); new §8.1 (`/inbox`, `/inbox use
<ref> <request>`, the scan's rules, the texts, the two M2a-D9 successors); §10 (`DSA_INBOX_MAX_BYTES` 4 GiB,
`DSA_INBOX_SETTLE_S` 5, `DSA_SANDBOX_DISK_FLOOR_GIB` for the orchestrator); §11 (pointers) and new §11.2 (W0b, M4-9 and
M4-7 own the additions; the order is unchanged); §12 (B10); §13.17-23; §14 (M4-12's environment, no mount change, M2a §9.6
and the TRD, later-milestone notes). **Corrected from the brief:** a following `/task` does not receive an ingested file,
because §3.4 has no such flow, so `use` carries the request as the caption, and there is no list button, since a button
carries no text; `use` takes the card's 6-hex ref, not a list number, which shifts when a file arrives; Drive for desktop
does not, by Google's pages, mirror one Drive folder into a chosen local folder (§13.17); no new CAS method is needed,
since M1's `put_file` already streams. No CLAUDE.md guarantee is weakened: content reaches no prompt before `pii.scan`,
the gateway copies nothing and the handler copies only into the CAS, nothing degrades silently (every skipped file is counted by reason), and no
mount widens. **Verified this revision** (this repository and venv, Python 3.12.13, pydantic 2.14.2): `payloads.py:34`
(`INBOX_PATH`), `:244-252` (`Ingest`; `le=MAX_UPLOAD`, `tg_file_unique_id` required) and the shipped
`test_ingest_validators`; `DROP_PATH` with pydantic 2.14.2's regex engine, combined with `INBOX_PATH`, on every case §11.2's
W0b row lists, and `Frozen` turning an NFD `inbox_path` into NFC (a scratch script); `gateway/inbox.py:74-98`
(`save_attachment` writes only `inbox/<date>/`, so `drop/` cannot collide); `handlers.py:261-311` (the attachment path, the
`too_big` text, `insert_command` with `tg:<chat>:<message>`); `gateway/app.py:220` (updates one at a time);
`engine/commands.py:377-402` (one pump, one transaction per command, a handler inside a savepoint); `artifacts/cas.py:115-208`
(`open_source`, `hash_stream`, `put_file`'s two passes and 1 MiB chunks); `compose.yaml:62-63` (the gateway's inbox mount)
and `:86-91` (no workspace mount for the orchestrator yet; M4a §11's M4-12 row adds `workspace` rw); `0001_core_tables.sql:213-226`
(`core.commands`, `dedupe_key UNIQUE`, `ingest` a kind) and `0004_roles_grants.sql:35-37`, `0011_gateway_reads.sql:18`
(`dsa_gateway` reads `core.settings` and only `dedupe_key` of `core.commands`); no migration 0045-0049 exists yet; no
`idle_in_transaction_session_timeout` in `src/` or `compose.yaml`; `mimetypes.MimeTypes()` knows `.csv` and `.tsv` but not
`.xlsx` or `.parquet` (hence `DROP_MEDIA_TYPES`); `os.DirEntry.is_junction` and `os.path.isjunction` exist. Online:
LocalSend's `main` (`packages/core/src/http/server/common/save.rs`, `packages/localsend_isolates/lib/src/task/server/file_saver.dart`,
`.../isolate/child/server_isolate.dart`), as §13.18 states; PostgreSQL 17 `CREATE VIEW` (the owner's privileges by default);
IANA's `application/vnd.apache.parquet` (registered 2024-02-14); Google's Drive for desktop help (answers 2374987 and
13401938), as §13.17 states. **Not verified:** Drive for desktop's names while a file arrives and its phone-to-PC behaviour
for a computer's folder (B10); how Docker Desktop's bind mount shows an NTFS junction or symlink (B10); the bind mount's
read throughput (§13.19); that LocalSend never removes a partial file (searched, not exhaustive); the pandas memory rule of
thumb behind the cap. Rejected: none.

**Revision 9 (2026-11-09, the lead, from the M5 contract review).** §4 and §11 W0b: `src/ds_agents/plan/policy.v1.json`'s
role allow-lists grant `sandbox.exec.*`, and `fnmatchcase("sandbox.exec", "sandbox.exec.*")` is false, so every T1
cookbook step that grants `sandbox.exec` would fail V005. W0b owns `policy.v1.json` and adds the bare `sandbox.exec` to the
`analyst` and `data_engineer` rows (and any other tool name M4b's T1 cookbooks grant that no row admits: W0b checks every
grant in M4-7c's three cookbooks against the policy with the validator, and lists what it added). If a digest or golden
pins the policy file, W0b regenerates it in the same commit and names it. Acceptance: V005 passes for a T1 plan that grants
`sandbox.exec` to an analyst step and still refuses an ungranted tool.

**Revision 10 (2026-11-10, the lead, from M4b wave 1's build: M4-5a, M4-9).** §11 M4-5a's "M3b's suite unchanged" means
M3b's behaviour is unchanged, not its fixtures: since M4b-D13 refuses an L3/L4 kind with no registered effect, the M3b
fixtures that register an L3/L4 tool impl (`tests/engine/test_runtime.py`'s `writers` fixture and its confirm-L4 test,
`tests/engine/test_substrate_dag.py`'s `write_run`) also register a no-op effect for that kind (monkeypatching
`effects._EFFECTS`), and change nothing else; M4-5a owns that edit. §9: the effect check sits after `check_call`, the L3
before-gate check and `ask_owner`'s refusal paths, and before the `tool_calls` count, so a no-effect call spends no
`tool_calls` and opens no `confirm_l4` gate (kept). A prepare that skips or raises before its tool's own call spends no
`tool_calls` either, and the call counter is restored on every exit from prepare. Two argument keys that are equal after
NFC are a journaled `bad_args` refusal (kept: the call's identity would otherwise depend on key order). A body's
`data.lineage[name]` that is not an object is a repairable `bad_args` result at the call, never an error in the finish
transaction. §8 (M4-9): the gateway's one `HTTPXRequest` (`gateway/app.py`) gets `media_write_timeout =
DSA_TELEGRAM_MEDIA_TIMEOUT_S`, and M4-9 owns that line. `question_card` carries the batch's plan revision when the batch
has one, and `question_settled_edit` / `question_hidden_edit` receive `run_id`, `revision` and `step_id` from their callers
in `engine/questions.py` and `engine/gates.py` (M4-9 owns those call sites), so a settled card keeps its M4b-D17 header;
M4-9 regenerates `contracts/golden/question_card.v1.json`. `result_t1_card` shows `rev 2` (`T1_REVISION`).
`GatewayStore.command_seen(dedupe_key)` is kept (a redelivered `/inbox use` stays silent). M4-5p passes `result_t1_card`
text already cut with `cut_text` and without the §6.4 block, and `folder` as the display string
`workspace\projects\<p>\runs\<run>\`; a banner renders as its reason code behind a warning glyph, once. The tg.document
sender opens the published file without following a link and without blocking on a FIFO (`O_NOFOLLOW | O_NONBLOCK` where `os`
defines them, as in the Linux container; then a regular-file check with `fstat` on the open descriptor, on every platform), and `cut_text` never ends a card on a bare list number.

**Revision 11 (2026-11-10, the lead, from M4b wave 2's build: M4-5, M3-4c).** §5.2 (M4-5): a `sandbox.exec` body that writes
several collected files carries `data.meta[<name>] = {media_type, size}` per written name, and `runtime.write_meta` reads
it by the entry's name, falling back to `data.media_type`/`data.size` (so two collects never share the first one's type
and size); the M4-5 fix owns that function in `engine/runtime.py`. `SandboxProtocolError` (`sandboxd/contract.py`)
carries `status: int | None` (the HTTP status when an answer arrived, None when none did); `on_error` commits the
reservation as `estimated` only when the execute was sent and either no answer arrived or a 200 failed the model check,
and releases it for any non-200 answer and for any failure before the execute was sent (a stage failure sends nothing);
the M4-5 fix owns that class and `sandboxd/client.py`'s raise sites. §5.4: `PgLedger.step_remaining` sums every attempt
of the step, as `reserve`'s step caps and `runtime._ToolLedger` do (an attempt-2 reservation is clamped by what attempt 1
spent); the M4-5 fix owns that method, with a `pg` test. Accepted additions: every `sandbox.kernel` body carries
`oom_retry` (bool) so §5.2's refusal table maps the same live and on a re-drive; `CellRecord` carries `run_id`, `revision`
and `inputs` for the notebook metadata; a prepare may end the attempt (`ToolAttemptEnd`) before any call. M3-4c:
`ProviderSpec.trains_on_prompts` (default false) is set for `freellmapi`, `gemini` and `openrouter` (free tiers or routed
free models; the owner may unset `gemini` if the key is on a paid tier, which does not train), and a `redacted` project's
call refuses such a provider as a recorded attempt. Projects default to `cloud_ok` (0001), so this binds only `redacted`
projects. The same refusal also covers grounding through `StepRuntime.ground` and `NoetrixClient.from_provider`; the M4-5
fix carries it (it already owns `runtime.py` in this round; `engines/noetrix_client.py`'s `from_provider` is granted). `strict`
stays a keyword of `llm.complete` that defaults to false: no surface sets it (L-50, M3b-D16), and its carriers (a
`core.projects` setting, the plan IR field, the runtime passing it) come with the data-policy ADR the M6 contract drafts.

**Revision 12 (2026-11-10, the lead, after M4-5 landed).** §5.2: when the execute response's `kernel_seq` is null (a
field the model check nulled, M4a §3), the header says `kernel_seq="unknown"`, never `0`, since `0` means a fresh kernel;
M4a §6.3's header grammar accepts `unknown` there, and under `redacted` the rebuilt header keeps it (lead fix, test-first,
in `tools/sandbox_tools.py` and `policy/data_policy.py`). §5.1 records what M4-5 built: a stage answer `404` (a CAS blob
of the call's inputs is missing) is `data = {"refused": "input_missing"}` with the text `input_missing: an input blob is
not in sandboxd's store; no retry can fix it`, for `sandbox.exec` and `profiler.profile` alike, and ends the attempt
`error`; the kernel's own `404` stays `not_found` (transient, the next call recreates). Under Revision 11 (corrected by
fc7b60e, L-77's sibling): `gemini` no longer carries `trains_on_prompts`, since the owner's key is on a paid tier.

**Revision 13 (2026-11-10, the lead, from M4b wave 3's build: M4-7p, M4-5p).** Accepted readings and rulings:
- §7 (M4-7p) `image_digest`: the tool passes the step's pinned digest as one extra key of the cell's JCS args, and the
  profile echoes it. The provenance check that counts is the tool's comparison of `ExecuteResponse.image_digest` with the
  pin (the kernel has no independent source of its digest).
- §7 `ProfileArgs.dataset`: a `NameStr` **or** the artifact alias of one of the step's run inputs (refs are resolved
  before `check_call`); `prepare` maps an alias to its input name, and an alias that names no input of the step is `bad_args`.
- §7 `dtype`: in v1 the family comes from the pandas dtype (and, for an object column, the type of its first non-null
  value), not from pyarrow, which the host venv lacks (M5b §13). An all-empty CSV column is `float`. A list- or struct-
  valued column is `other` with `n_unique` null, never a crash. The Parquet branch is checked in the image at live
  acceptance (B9), not on the host.
- §7 layout: `arm_column`, `outcome_column` and `unit_column` must be pairwise distinct, else `profile_args`.
- §7 budget: a `profiler.profile` tool step must author `sandbox_cpu_s` above 0, as free steps granted `sandbox.exec*`
  already must. M4-7c adds it to `cookbooks/stats/ab_test.md`'s profile step, and its cookbook test checks every
  shipped `profiler.profile` step. With 0 the tool ends `budget`, as it does today.
- §5.4 for the profiler: a collected blob that cannot be read after a 200 (`BlobNotFound`, `BlobCorrupt`) counts as a
  cell that ran. The reservation is committed `estimated` and the execution row written, as for a 200 that failed the
  model check (Revision 11).
- Under `mask_pii` the agent may alter a refusal's `evalue`; the tool maps by the fixed code prefix. Live row A11 checks the
  real presidio path. The memo item stays tested by `step_key` plus a fork of a profile-shaped step; a fork of the
  registered tool is a live row of M4-7.
- §6.3 (M4-5p) `number_sources` and §6.4 `degradations` are pure, keyword-only functions over facts the publisher loads
  (the frozen `(run)` forms are the publisher's own loading step). The grammar keeps the implementer's additions:
  `<=`/`>=`, separators `-`, `_`, space, U+2010 and U+2011 (at most 3), an optional verb before the operator, Markdown
  emphasis and ellipses blanked before tokenising, and an `https?://` URL mask (link text stays checked). Two changes:
  the time mask hides only ISO times (`HH:MM` or `HH:MM:SS` with hour 00–23, minute and second 00–59), so `40:15` is
  checked; and **a number is never cut inside its mantissa**: a token followed by a word character (`2.5x`, `1.5M`,
  `1.96σ`) is not a token at all, whole.
- §6.4 reasons: a conflict's reason is exactly `publish_conflict` (the path goes in the event's data and the manifest),
  and a differing table digest gives `method_inputs_unchecked:<choice_id>` **instead of** `method_inputs_missing`.
- §8: the card quotes the first report.md that was **published** (written and in the manifest); a skipped one is not quoted.
- §11 M4-5p row: the `method_not_run` case uses a table row whose `out.fallback` is `none`; the shipped `ord2_paired`
  falls back to `sign_test`, so that row's named data is only an example of a zero-difference pair.
- `artifacts/__init__.py`'s docstring is granted to M4-5p (the package now holds a module that opens a connection).
- `tests/fixtures/stats/**` is `-text` in `.gitattributes` (lead).

**Revision 14 (2026-11-10, the lead, closing M4-5p after four fix rounds; lead fixes test-first).** §6.3: the date and
time masks may follow a dot that is not a decimal point (`sales.2026-11-10.csv`); an ISO time may carry a zone designator
(`14:05Z`, `14:05+04:00`) and may be followed by a sentence colon (only `:` plus a digit continues it); the list-marker
mask reads the raw text only (`**42.**` is checked prose); a nonzero number that underflows the double range is
untraced, never 0. The exponent has no length limit (the frozen grammar); a run too long to evaluate is untraced, and no
input can raise out of `trace_numbers` or `number_sources` (property-tested). §6.2/§6.4: a collected JSON artifact that
does not parse (or nests past the parser) is no number source and gives the reason `collected_unreadable:<step>/<name>`;
the pass publishes. Failing the pass would retry forever on bytes that never change, and losing a source can only remove
numbers. §11 M4-7c is built in two halves (L-82): the CLI (`cli_cookbook.py`, its tests and `tests/fixtures/cookbooks/**`)
first, then the content through `cookbook-factory`.

**Revision 15 (2026-11-10, the lead, from M4b wave 4a: the M4-7c CLI half).** `dsa cookbook test <id>`:
- The pure half resolves every reference exactly as the runtime's `_descend` does: a missing key, or a path below a
  null node, fails the golden with `reference_missing:<ref>`; it never evaluates the table on a None.
- The digest assertion is mandatory (M4b-D29): every golden run asserts three compiles give one digest, and a golden
  carrying the removed `digest_stable` field is `golden_invalid`.
- The golden's CSV is read as the kernel reads it, so a parse error is `profile_unreadable: <ExceptionType>`.
- `expect.truth` is typed at load: finite numbers, and a `tolerance` map with an entry for every truth key
  (COOKBOOKS §8.1); anything else is `golden_invalid` (exit 2).
- Golden format, ratified (COOKBOOKS §8.1 gains these): `expect.failure: <code>` for a refusal golden;
  `inputs.<name>` is `{path: <below the checkout>}` or `{csv: <inline text>}`; `ci_covers_truth` reads `result.json`'s
  top-level `ci` as `[low, high]`; `gates: [plan]` is always present (the plan gate is not a plan step);
  `must_not.claim_matches` is a regex over `report.md`, live only; `expect.compile.steps` is set equality of step ids
  plus an order that respects `depends_on`.
- `expect.compile.gates` is equality: the expected kinds equal `{plan}` plus the kinds of the plan's gate steps, so an
  unexpected `approve_l3`, `confirm_l4` or review gate fails the golden. Golden names are unique within a cookbook
  (`golden_invalid` otherwise); references inside lists and tuples resolve as `runtime.resolve_refs` does.
- Exit codes: 0 pass, 1 an assertion failed, 2 a named refusal (`code: message` on stderr); `--checkout DIR` (default
  the package's checkout) names where `images/ds-py/dsa_kernel/design.py` is read from. Pandas is imported lazily, so
  every other `dsa` command works without the `checks` extra.
- `--live` stays the named refusal `live_runner_unavailable` until a DB-backed runner exists. That runner needs M4-7's
  intake and params wiring, so it is the follow-up **M4-7l** (owned files: `cli_cookbook.py`'s runner and its tests),
  built after M4-7. B9 cannot pass before it.

**Revision 16 (2026-11-10, the lead, closing M4-7c's content half: one cookbook-factory run, three closing rounds and a
conformance review; L-84, L-85).** `stats.hypothesis_test`, `viz.chart` and `math.derive_verify` land `status: draft`.
- **Grant name (M4b-D6).** An executor step grants `sandbox.exec`, the only registered name. `registry.check_call` matches
  the called tool against the grant with `fnmatchcase`, so a grant named `sandbox.exec.py` refuses every cell
  `not_granted`; the pure half cannot see that, because V005 accepts the name through the policy's `sandbox.exec.*` row.
  `tests/test_cookbook_content.py` asserts the grant name over every shipped cookbook and runs `check_call` against the
  compiled executor step of the three new ones. The M3a cookbooks (`stats.ab_test`, `ts.forecast_univariate`,
  `ml.tabular_classification`) still grant `sandbox.exec.py`: B-60.
- **Pack code in a kernel.** A skill pack's modules are not importable in a kernel until M5-2k delivers them (M5b §3 and
  its open item on pack sources): the `ds-py` image holds `dsa_kernel` only, and the container mounts `/work` and
  `/data/in`. M4-7c's content therefore states each rule in words the executor can implement with numpy, scipy and
  pandas, and names the pack function as the reference the M5 check applies. `math.derive_verify`'s one cell imports the
  pack's `verify`, so it cannot run live before M5-2k: it is proved by the pure half and the pack's tests, and is not in
  B9's live set.
- **§11.1's table, ratified deviations** (ten; each row carries its reason and source, the cookbook lists them, and a
  test holds the list): the `out.fallback_effect_size` column; `bin2_sparse` runs `boschloo_exact` (Boschloo 1970) with no
  fallback; `ord_tie` offers `{sign_test, median_order_statistic_ci_only}` and `count_tie` offers `{poisson_exact_test,
  garwood_interval_only}`; `count` reports `exposure_assumed_equal`; `cont1` is a tie row; `cont2`'s effect is
  `mean_difference` with Welch's interval and no fallback; `cont2_paired`'s is `mean_difference` with the t interval and
  no fallback; `bin2`'s interval is Mee's 1984 score interval (`score_interval_uncorrected`, the inversion of the pooled z
  test; Newcombe's hybrid can disagree with p) and `srm_check` leaves its report list; `contk_small_skew` and `ordk` have
  no fallback. The rule behind them: the primary effect is the estimand the test inverts, so its interval excludes the
  null exactly when p < alpha, and a standardized effect is a reported companion (`hedges_g_star_s` with Bonett 2008's
  interval beside Welch, `hedges_g_av` beside the paired t); a method that answers a different question is not a fallback.
  `constant_sample` and `non_finite_no_fallback` are named outcomes only where the table allows them, with evidence in
  `result.json`.
- **Params.** `null_value` (float, default null) is a locked field: a one-arm test runs against it, never against a value
  chosen after the data is read. `outcome_name` keeps the default `primary outcome` (no binding can coalesce it with the
  outcome column; known limit). `time_column`, `time_index` and the `time_ordered_arms` refusal are removed
  (`ProfileArgs` is `extra="forbid"`, so every run would have ended `bad_args`); the cookbook says time-ordered arms are
  not detected until M5b.
- **§7, `skew_severe`:** null below 5 values (the comment said 3; Dalén's bound makes `|G1| > 2` unreachable at n <= 4).
  The pooled rule stands in this revision and the cookbook states its limitation; ADR-0013 replaces it (Revision 17).
- **Checks** (`skills/stats.test_selection/checks/hypothesis_checks.py`): the p-statement detector accepts `_`, `.`,
  U+2010 to U+2013 between `p` and the value, and the adjusted-p names; the CI-stated pattern accepts Unicode minus and
  hyphen ranges, `is`/`was` and bounds with units; a significance verdict has its own regex and failure name;
  `clopper_pearson_conditional_ci` prints its nominal level, exactly 1 - alpha; an order-statistic interval prints its
  achieved coverage (`ci_level_not_achieved_coverage` with `ci_level_expected` in the details), and when none reaches
  1 - alpha a limitation line says so and that the test cannot reject at alpha.
- **Goldens.** §11.1's three missing ones are added (`ord2_small` with a finite p; `count2_paired`, p = 0.1654;
  `headers_free.csv`). COOKBOOKS §8.1 gains `expect.checks.<check_id>: ask_owner` beside `pass` and `fail`; any other
  value is `golden_invalid`. A critic verdict (`plan.review: revise`, trap 14) is not a check expectation; M5 adds its
  own assertion.
- **Charters.** `analyst.md` holds the general rules; the desks are `analyst.statistics.md`, `analyst.visualisation.md`
  and `analyst.maths.md`, each within `est_tokens(charter + desk) <= 6000` (tested).
- **CLI** (`cli_cookbook.py`): the pure half validates each `kind: tool` step's args against the tool's argument model
  (`tool_args_invalid:<step>`, `tool_unknown:<step>`); the live half's `LiveResult` gains `owner_question_check`.
- **Content test.** `tests/test_cookbook_content.py` asserts M4-7c's structural rules over every shipped cookbook, with a
  `KNOWN_GAPS` dict for other owners' cookbooks (B-60) and a test that fails when a listed gap stops failing.
- **Edits outside M4-7c's files, kept (L-84):** `plan/catalogue.py` also reads `contracts/schemas/*.json` (M3a amended;
  without it no real cookbook compiles: V010 on `tabular.v1`), with `tests/plan/test_catalogue_real_tree.py`; `sympy`
  and `mpmath` join the `checks` extra (the `ds-py` image already pins sympy). `tests/plan/test_loader.py`'s shipped-pack
  test requires tables only of a pack that has a `tables/` folder: `math.verify` makes no method choice and ships none.
- **Known limits, recorded and not built:** B-61 (the plan gate does not refuse a one-arm tie resolved to a test that
  needs a null value while `null_value` is null; the run stops at `stat.method_matches_choice` and asks the owner);
  B-62 (a `json` param has no `max_items`, so `math.derive_verify`'s 8-claim cap is the cell's); a one-sample question
  in the long layout needs an `arm_column` holding one constant label.

**Revision 17 (2026-11-10, the lead: M4-7's build split and ADR-0013; L-86).**
- **§11's M4-7 is built as three sub-packages with disjoint files.** **M4-7a ingest:** `engine/ingest.py`,
  `tests/engine/test_ingest.py`; §3.4 with Revision 8, `register(cas, disk_floor_bytes=…)`; §11.2's M4-7 items except
  `kind_for` and the planted-PII flow. **M4-7b intake and revisions:** `agents/intake.py`, `agents/charters/intake.md`,
  `engine/plan_program.py` (`PlanSnapshot.proposal`), `engine/plan_reviser.py`, `engine/gates.py` (the ETA lines),
  `tests/agents/test_intake_t1.py`, `tests/engine/test_plan_reviser.py`; §3.1, §3.2, §3.3, §3.5 on `FakeSubstrate` and
  pure functions. `input_name` and `kind_for` are pure functions in `agents/intake.py`, and `kind_for`'s mapping of
  `DROP_MEDIA_TYPES` is tested there. **M4-7w wiring**, after both, with the security review: `engine/orchestrator.py`,
  `tests/engine/test_t1_flow.py`; `production_deps`, `serve()`'s registrations (publisher, ingest, reviser, effects),
  every `pg` item of the M4-7 rows and the planted-PII flows. Then M4-7l, M4-7r and M4-10 as frozen.
- **Tests and draft cookbooks.** §3.1 lists only `stable` cookbooks and the shipped T1 ones are `draft` until B9's
  commit, so a test that needs a stable T1 cookbook builds its catalogue from fixtures or from a copy with the status set.
- **`null_value_required` is not M4-7's:** B-61 (Revision 16).
- **ADR-0013 is accepted:** the unpaired `skew_severe` becomes `|G1_w| > 2`, the pooled within-arm skewness, invariant to
  an additive shift of any arm. Package **M4-7s**, after M4-7c's commit, owns the change the ADR's Consequences list:
  `images/ds-py/dsa_kernel/design.py` and `profile.py` (`__version__` 1.1.0), `tests/services/test_profiler.py`, two
  goldens, and the `within-arm skew` wording in SKILL §1, the cookbook, the check and the statistics desk. D18's and §7's
  text change in the revision that lands it; until then they stand. The lead rebuilds and re-pins `ds-py` before the
  live table.

**Revision 18 (2026-11-10, the lead, from the review of M4b wave 5a: M4-7a and M4-7b; L-87).**
- **§3.4, notices.** The no-caption notice is the command's settled message, which the pump sends under
  `cmd:<command id>` (step 4 said `ingest:<command id>`; one notice per command either way). A captioned ingest sends
  no "Created" notice: `CommandPump._notify` skips an ok result that carries a run id for `ingest` as it does for
  `start_run`, because the run's progress card is the answer. `origin="telegram"` is passed literally (step 3).
  `commands.reconcile_nudge` is the public name of the nudge both handlers use.
- **§3.4, registration.** `register_handler("ingest", …)` runs inside `ingest.register(cas, disk_floor_bytes=…)`, not at
  import, so a process that never configured a CAS leaves ingest rows `new`. An `UnsafeSource` reason reaches the owner
  without any path.
- **§3.5, the reviser.** `plan_reviser.revise(conn, run_id, parent, changes, *, catalogue, policy, blobs)`, and
  `plan_reviser.reviser(catalogue=…, policy=…, blobs=…)` returns the `gates.PlanReviser` that `serve()` registers. The
  parent's selection is read through the alias `art://<project>/<run>/intake.t0/selection`; the revision's reason is
  `edit`. "From the parent's pinned catalogue digests" means: when a cookbook, skill pack or table the parent pinned is
  absent from the catalogue or has another digest, `revise` raises the typed `CataloguePinChanged` and compiles nothing;
  with no recorded selection it raises `NoRecordedSelection`. Both subclass one base exception defined beside
  `gates.PlanReviser`, and `gates._edit_plan` settles them as the named refusal `invalid_state` with the message, never
  `internal_error`.
- **§3.1.** The T1 finish registers each `_run` input by name, not by position (the compiler sorts `plan.inputs` by
  name, so a positional zip mislabels files when names sort differently from the request order). A `bool` param's
  question shows the options `true`, `false` and `not_sure`. `match_candidates` scores hits over the distinct keywords
  plus intents of the stable T1 cookbooks. The degraded classifier's attachment rule counts `request.files` as well as
  `request.attachments`. `INTAKE_STEP` has three outputs: `classification`, `answer` (optional) and `selection`
  (optional). The accepted card's dedupe key is `<run>:notice:<seq>`.

**Revision 19 (2026-11-10, the lead, ADR-0013; package M4-7s).** M4b-D18 and §7: the unpaired `skew_severe` is
`|G1_w| > 2`, the pooled within-arm skewness from centred per-arm k-statistics over arms with at least 3 values; one arm
or no arm column is unchanged; paired is unchanged. `skew_severe` and `arms.*` are invariant to an additive shift of one
arm (tested); pooled-outcome fields are not, and D18 no longer implies they are. §7's comment now says null below 5
values, as the code and Revision 16 do. `dsa_kernel.profile` is 1.1.0, so the pin file's `profiler_version` separates
the two rules on replay; the lead rebuilds and re-pins `ds-py` before B9 and B1. No table row, schema or golden
expectation changes; two goldens that fail under the pooled rule are added (`shift_invariant_skew`,
`revenue_int30_shifted`, both `version_min: 1.8.0`, the cookbook's version with this rule). The required limitation
line's token is `within-arm skew` (cookbook, check, statistics desk). **The lead's ruling on the review's question:** the
rule is chosen by the number of arm levels. One arm level (or no arm column) keeps the 1.0.0 rule exactly, as ADR-0013
item 2 says, and its constancy guard is relative to `max |value|`, so a sample whose range is at most 1e-9 of its
magnitude is null there while the same values beside an ineligible second arm are judged on their centred spread. That
near-constant sample at a large offset is the one case in which a shift moves the flag; `design.py`'s docstring names it
and a test pins it. The invariance D18 states is for designs with two or more arm levels.

**Revision 20 (2026-11-11, the lead, closing M4-7: the reviews of waves 5b and 5c; L-89).**
- **§4, previews (M4-5a's `input_summaries`).** The egress filter runs **before** the cut. A `profile.json` input reaches
  the filter whole, because its rule parses the whole JSON (cut first, every real profile was
  `[withheld: malformed_blocks]`) and the profile is the analyst's view of the data. A filtered profile longer than
  `PROFILE_PREVIEW_CHARS` (24000) is **fitted by structure, never cut as a string**: its text is canonical JSON with
  sorted keys, so a cut inside `columns` would lose `n_rows` and `outcome`. Every other key is kept, the longest prefix
  of `columns` that fits is kept, `columns_omitted` holds the number dropped, and the step records the named degradation
  `profile_preview_cut`. A too-long text that is not such an object, that does not fit even with no column, or that
  the canonicaliser cannot write (a NaN, an integer outside I-JSON, nesting deeper than it walks; reachable only
  under `local_only`, where the profile rule is skipped) is cut and ends with
  `[… cut at the profile preview cap …]`, with the same degradation; no such input fails the step. A profile blob over `PROFILE_MAX_BYTES` (4 MiB) is
  neither decoded nor filtered: its preview is `[withheld: profile_too_large]`, with the degradation `profile_too_large`.
  Of any other kind the filter sees the first `FILTER_WINDOW_CHARS` (16 × `PREVIEW_CHARS`) characters and the filtered
  text is cut at `PREVIEW_CHARS`: a value that starts inside the preview is whole when its rule runs, and a huge input is
  neither decoded nor scanned on the event loop. A value longer than the window that starts inside the preview is the
  one residual case (it reaches only a local engine: under `cloud_ok` and `redacted` such an input is metadata only).
- **§3.4.** `ingest.register` is repeatable for its own handler (a repeat replaces the CAS and the floor) and raises only
  when another handler holds the kind; `commands.handler_for(kind)` is the public way to ask. `serve()` calls
  `ingest.register` directly. **Step 3 is amended, and Revision 18's sentence with it:** a run's `origin` is
  `commands.origin_of(row.actor)`, so a drop sent by the `cli` actor (M4-7l) is a run of origin `cli`, and Telegram's is
  `telegram` as before.
- **§11, the M4-7 row.** `production_deps` registers the two tools (`sandbox.exec`, `profiler.profile`), each behind the
  registry's own check, and does no I/O; the plan reviser is registered in `serve()`/`_default_program`, because
  `production_deps` has neither the CAS nor the policy. This replaces "the tool, effect and reviser registrations behind
  a module-level once-guard". `_default_program` reads the engines config and raises when none is loaded (no fallback).
- **T1 policy.** `no_retention` is true for every T1 compile and for the reviser: a T1 plan never binds a model that
  needs retention (V016, fail closed). Reading the project's own flag needs it on the run snapshot: known limit **B-65**
  (with the `claude-fable` engines profile a project that allows retention still gets no Fable binding in a T1 plan).
  `gate_policy` is `GatePolicy(auto_approve_max_usd=0)`; a T1 plan up to L1 is approved by tier. Under `local_only` with
  no local engine the owner gets the `t1_none` card naming the reason.
- **§6.2, the publisher's supervisor.** A loop run that fails is logged and restarted after `pump_poll_s`. After 3
  consecutive failed runs (`PUBLISHER_FAILURES_BEFORE_NOTICE`) the owner is told once, through the path the heartbeat's
  host notice uses (dedupe key `publisher_failing:<database now>`); a run that completed two passes before it broke
  resets the streak (the loop reads its settings after the first pass, so one pass proves nothing). A lost database
  still ends the process with exit 70. No new event kind, table or setting.
- **Tests.** `tests/engine/test_orchestrator.py` puts `serve()`'s process-wide registrations back after each test (the
  ingest handler, the reviser, the tool table); without it `test_commands.py` failed when it ran after that file.

**Revision 21 (2026-11-11, the lead: the contract of M4-7l, from a design round of two proposals, one draft, a code-fit
review and a security review; L-89).** The row is in §11's table and the section follows. The lead's rulings on its open
questions: inside `cli_cookbook.py` the package owns the live half named in its row; **every `expect.checks` entry,
`ask_owner` included, is reported `unprovable_until:M5-2` in a live run in M4** (no check runs before M5-2, and
`viz.chart`'s plot step grants no `ask_owner`), which supersedes Revision 16's "provable live" wording; B9 goes through
the real classifier, so a wrong cookbook or a missed parameter is a named failure and never a pass, and a field that
forces the cookbook would need an ADR; the project `cookbook-test` is `redacted`; no dedicated database role in M4 (the
check stack has its own database, and `not_a_test_stack` and `too_privileged` keep the runner off the owner's stack);
`images/test/Dockerfile` is not edited (its bytes are pinned), and this revision records that B9's one-off container is
the one case in which a `dsa/test` image joins a stack's network; with Revision 20's origin rule the `pg` end-to-end
test also asserts `runs.origin == 'cli'`. B9 runs every `stats.hypothesis_test` and `viz.chart` golden; before it
starts the lead tells the owner the expected spend, and the check stack's database password is its own, in an env file
outside the repository.

### The live runner (M4-7l; Revision 21)

`dsa cookbook test <id> --live` runs each golden as one T1 run on a running **check stack**. It sends the command that
`/inbox use` sends (`gateway/handlers.py:287-327`), with actor `cli` and no `reply_to`, so nothing reaches Telegram. It never
talks to Docker, never answers a question and never decides a gate. The only thing it deletes is its own drop file.

**Runner.** `DbLiveRunner(*, conninfo, cas, inbox, timeout_s=900, poll_s=2.0)`. `default_live_runner(cas: str | None = None)`
builds it from `conninfo_from_env("DSA_DB_URL")`, `LocalCas(--cas or paths().cas)` (the `dsa replay` rule, L-71) and
`paths().inbox`. `run_live` calls `await runner.prepare(cookbook, goldens, catalogue)` when the runner has that method
(`FakeRunner` does not; Revision 22: the plan check compiles against the `--root` catalogue `run_live` already holds), then
calls `runner.run` once per golden, one golden at a time, in file order, and awaits the runner's `aclose()` when it has one,
after the last golden or the refusal that ended the loop. A golden whose pure half failed is not run,
and its `live.skipped` assertion fails. `_cookbook_test` runs the loop with `asyncio.SelectorEventLoop` on win32. Database
imports stay inside the runner.

**`prepare`, before any write.** It refuses with:
- `cookbook_not_stable`: the `--root` catalogue lists the cookbook as `draft` (intake lists only stable cookbooks, §3.1).
- `live_inputs_unsupported`: a golden that does not have exactly one input. This covers `math.derive_verify` (Revision 16).
- `caption_too_long`: a caption over 1024 characters.
- `cas_unavailable`: `paths().cas` in the host view (`PathUnavailable`), a missing `--cas` directory, or `SyncedFolderError`.
- `db_unconfigured`: no DSN, or `describe(conninfo) == INVALID_CONNINFO`. The runner never connects in that case; the password
  must be percent-encoded.
- `db_unavailable`: the connect failed. The message gives the error's type name and `describe` only, never the DSN.
- `too_privileged`: the login has INSERT on `core.outbox` (`dsa_orchestrator`, `dsa_admin`). The runner needs `dsa_api`'s grants.
- `not_a_test_stack`: the `core.settings` value `projects.default` is not `"cookbook-test"`. The owner's stack defaults to
  `chat` (0012), so the runner cannot start runs there.

It then writes one stderr line, `live: tag <tag> project cookbook-test data_policy <policy>`. `<tag>` is `secrets.token_hex(6)`.

**One golden, one run.**
1. The input bytes go to `<inbox>/drop/cookbook-test/<tag>/<n>/<input>.csv`, created exclusively. `<n>` is the golden's index
   and `<input>` its input key, so `input_name` maps the file back to the cookbook's `requires` name. The mtime is truncated to
   a whole second. `size_bytes` and `drop_mtime_ns` come from `os.lstat`, and `sha256` from `hashlib`.
2. The runner inserts one row: `INSERT INTO core.commands (kind, payload, actor, dedupe_key) ... RETURNING id`, with kind
   `ingest`, a validated `Ingest(source="drop", media_type=DROP_MEDIA_TYPES[".csv"], reply_to=None, ...)`, actor `cli` and
   dedupe key `cookbook-test:<tag>:<golden>`. The caption is a pure function of the golden: `cookbook test <golden>: use the
   cookbook <id> with exactly these parameters: <JSON of {**params, **owner_answers}, sorted keys>`.
3. The runner polls the row every `poll_s` for 60 s.
   - `done`: the result gives the run id.
   - `rejected`: refusal `ingest_rejected`, with the handler's code and message.
   - Still unsettled: the runner removes the drop file and polls another 60 s, because the pump takes, handles and settles a
     row inside one transaction (`commands.py:380-392`). If the row then settles `done`, the runner cancels that run and
     refuses `ingest_not_applied`, naming the run. Otherwise `ingest_not_applied` says the row is still pending.
4. `runs.project_id` must be `cookbook-test`, and the CAS must hold the input's sha256 (else refusal `cas_mismatch`).

Intake's classifier is an LLM call, so no command can force the cookbook. The runner checks the plan afterwards.

**Plan check.** At the run's first approved revision above 1 (found with the publisher's `_PLAN` query, copied), the runner
compiles the golden once with this file's `_request`, `_context`, `_snapshot` and `compile_plan`. It checks, in this order:
1. `{s.origin.cookbook for s in steps if s.origin is not None}` must be exactly `{<id>}`. Otherwise: `cookbook_mismatch:<ids>`.
2. `pins.cookbooks`, `pins.skills` and `pins.tables` must equal the compile's. Otherwise: refusal `catalogue_mismatch`.
3. `params[<id>]` must equal the compile's, with defaults filled. Otherwise: `params_mismatch:<names>`.

The mismatch reasons from checks 1 and 3 go into `plan_mismatch`. Every mismatch cancels the run and sets the status to
`cancelled`. A run that ends without such a revision gets `plan_mismatch = "no_plan"`.

**Waiting.** The runner polls one connection every `poll_s`, uses the database clock and never uses LISTEN. The timeout is
`now() - runs.created_at > timeout_s`: 900 s, three times every golden's `budget_max.wall_s`, with no flag to change it.
- A status in `lifecycle.TERMINAL`: the runner reads the result.
- An open `core.gates` row: status `awaiting_owner`, with `failure_code` `gate_open:<kind>`.
- An open `core.questions` row: status `awaiting_owner`, with `owner_question:<step_id>`. The question text never enters the
  result.
- The timeout: status `timeout`.
- An interrupt or task cancellation: the runner sends a cancel in `finally`, then re-raises the exception.

Every non-terminal end inserts one `Cancel(run_ref=<run>, mode="now")`, with actor `cli` and dedupe key
`cookbook-test:<tag>:<golden>:cancel`, and waits up to 30 s for it to settle. The cancel counts as confirmed when it settles
`done`, or `rejected` with the run already terminal. In every other case (the insert fails, the cancel is rejected for another
reason, or it never settles), the runner writes `cancel_unconfirmed: <run_id> ...` to stderr and the command exits 2.

For a `failed` run, the step `S` comes from the `run.failed` reason (`replan_failed:S`, `abort:S:...`, `lock_failed:S:...` or
`owner_abort:S`). `failure_code` is the leading `[a-z][a-z0-9_]*` token of `error.message` on S's latest failed
`core.step_attempts` row. Without such a row, it is the reason's leading token.

**Reading the result.** Every read is keyed by this run's id. The chosen attempt of a step is its latest succeeded one, as in
the publisher's `_ATTEMPTS` and `_chosen`.
- `choices`: a dict keyed by `choice_id`. `plan.choices` go in first; each `tables.evaluate` step's first output wins over them.
- `result`: the CAS bytes of the single chosen output of a `<id>.*` step whose contract kind is `result.json`.
- `report`: the same for kind `report.md`. Both are None when there is not exactly one such output, and neither is ever
  `<alias>_published`.
- `deliverables`: the contracts with `deliverable: true` that have an output in a chosen attempt.
- `usd`: from `core.run_spend`, 0 when there is no row.
- `wall_s`: `extract(epoch FROM coalesce(finished_at, now()) - created_at)`.

`LiveResult` gains `run_id` and `plan_mismatch`. `owner_question_check` stays None. `GoldenReport.as_json` gains `run_id`,
which is null in the pure half.

**`_live_check`.** `live.plan` comes first and passes only when `plan_mismatch` is None. `run.completed`, `budget_max` and the
other assertions work as they do now. Every `expect.checks` entry, `ask_owner` included, is reported `unprovable_until:M5-2`
(M4b-D29), for two reasons: no check runner exists before M5-2 (`runtime.py:1322-1326`), and `viz.chart.plot` does not grant
`ask_owner`. A golden with an `ask_owner` check still skips `run.completed` and truth, as it does today. When a golden's `usd`
exceeds its `budget_max.usd`, the command refuses `spend_exceeded` before the next golden.

**Isolation (B9 preconditions, set by the lead).**
- The check stack runs with `DS_AGENTS_HOME_HOST` pointing at a scratch home, never `A:/DS_Agents`.
- The check stack's setup creates the project `cookbook-test` (`redacted`) and sets `projects.default` to it.
- B9 runs from a one-off `dsa/test:<candidate>` container joined only to that compose project's `dsa_core` network, with
  `--read-only --tmpfs /tmp --cap-drop ALL --security-opt no-new-privileges`. It gets no Docker socket and no stack `env_file`.
- Mounts: `dsa_cas` read-only at `/srv/dsa/cas`, and `<scratch>/workspace/inbox/drop/cookbook-test` read-write at its container
  path. Nothing else is mounted read-write.
- Settings: `DSA_PATHS_VIEW=container`, `DS_AGENTS_HOME=/srv/dsa` and `--root /repo`. The DSN comes through `--env-file` from a
  file outside the repository, never through `-e` with a value.

What stays behind: runs, rows, blobs, published folders and command rows (B8 may replay a run by its `run_id`). Nothing that
belongs to the owner is touched.

**Exit codes** stay as they are: 0 pass, 1 an assertion failed, 2 a named refusal (`code: message` on stderr). A refusal raised
after the first write names `<tag>` and every `run_id` created so far. Anything the stack did wrong within one golden is an
assertion failure, not a refusal.

**Not done:** answering, deciding or forcing a cookbook (an ADR question); parallel runs or retries; goldens with several inputs
or none; check attribution (M5-2); waiting for publish or reading the manifest (B2, B8); timeout or DSN flags; deleting runs;
any Docker call; any private `src` import outside this file.

**Revision 22 (2026-11-11, the lead, closing M4-7l and M4-7r: the review of wave 6; L-90; fix packages M4-7m and M4-7q).**
- **Live runner, signature.** `prepare(cookbook, goldens, catalogue)` and the optional `aclose()` are the contract (the Runner
  paragraph above is amended). Readings accepted as built: a `cookbook_mismatch` skips plan checks 2 and 3; a stack with no
  `cookbook-test` project row, and a run whose `project_id` is not `cookbook-test`, are both `not_a_test_stack`; every
  `expect.checks` entry is reported by the pure half and by the live half, the live one `unprovable_until:M5-2`.
- **Live runner, unreadable outputs.** A `result.json`, a `tables.evaluate` record that is not a UTF-8 JSON object, or a
  recorded plan IR that fails validation, is something the stack did wrong within one golden: the assertion `live.readable`
  fails and names the step and the artifact name (never its content), the value is treated as missing so the assertions that
  need it fail by name, and the command exits 1 with its JSON document. It is never a traceback and never a refusal.
- **Live runner, any other error while a golden runs.** After the cancel logic (unchanged: a started run is cancelled, and a
  cancel that cannot be confirmed is `cancel_unconfirmed` naming the run), an exception that is neither a refusal, a database
  error (`db_unavailable`, type name and `describe` only) nor an interrupt is the refusal
  `live_error: <golden> (tag <tag>, run <id or none>): <TypeName>: <message>`, chained from the error, exit 2. No raw
  traceback leaves `dsa cookbook test --live`.
- **Live runner, a pending ingest.** Whenever the runner stops between the ingest insert and its settle, for an interrupt, a
  database error, an `OSError` or anything else, stderr names the command id and the tag: an interrupt keeps its line
  (`cancel_unconfirmed: ingest command <id> (tag <tag>) ...: stop it by hand`) and re-raises; every other cause is the refusal
  `ingest_not_applied` naming the command id and the tag.
- **Live runner, the drop file.** Removing it never changes the flow. An `OSError` from the unlink (on Windows the handler
  may still hold the file) is retried for up to 5 s; the second settle window, the late-settle cancel and the result are as
  specified whether or not the file went. A drop file still present when its golden ends is the refusal
  `drop_not_removed: <path>`, raised after that golden's cancel logic. The late-settle test is deterministic: the test
  controls when the handler releases the file, or injects the unlink.
- **Live runner, as closed (packages M4-7m and the lead).** `LiveResult` gains `unreadable: tuple[str, ...]`, the texts of
  `live.readable`. Unreadable also covers bytes nested deeper than the JSON parser walks. A recorded plan that fails
  validation while the run is followed sets `plan_mismatch = "plan_unreadable"`: a run still going is cancelled and
  reported `cancelled`; a run that already ended keeps its own status and nothing is cancelled. When a drop file is left
  behind while another refusal is in flight, the refusal is `drop_not_removed`, quoting that refusal's code and message
  and chained from it, except `cancel_unconfirmed`, which stays the refusal with the file named on stderr; on an interrupt
  the file is named on stderr and the interrupt re-raises. A refusal raised after a database error is never chained from
  the driver's error, whose text can name the connection target.
  An output object nested deeper than `MAX_JSON_DEPTH` (64) is unreadable, and so is a recorded plan that overflows
  validation; a result value beyond float range fails its truth check. A cancel counts once it is confirmed: a second
  request to cancel a run whose cancel was sent but never confirmed (an interrupt or an error landed while it settled) is
  `cancel_unconfirmed` naming the run, and an interrupt inside the interrupt's own cancel names the run on stderr too.
- **Live runner, docstring.** The module docstring no longer lists `--live` without a runner as a refusal.
- **Replay wiring.** `cli_replay._default_program` builds intake with the T1 support production records with; without it
  no recorded T1 run replays (the classify request lacks the catalogue block). That support is built by one public,
  no-database function, `orchestrator.t1_support(catalogue, *, params_timeout_s=None, none_timeout_s=None)`: a `None` leaves
  the field's default; `orchestrator._t1_support` reads the two settings and calls it; `cli_replay` calls it with the
  catalogue alone, because a replay serves recorded answers and compares no timeout. `cli_replay` imports no private name of
  the orchestrator. It loads the engines config when none is loaded; a failure is an `AuditSetupError`. Tests: the T1
  recording is made with `orchestrator.t1_support`, and a deps object without the egress filter is shown to produce
  `[withheld: egress_filter_missing]`, so the assertion that no history holds it can fail.

**Revision 23 (2026-11-11, the lead, closing M4-10: the review of wave 7; L-91).**
- **A call journaled `oom` or `lost` is not sent** (verdict `not_sent`, naming the status). The replay's create may reach the
  project's live kernel, so re-running a cell that exhausted memory or lost its kernel could end that kernel under a live
  run, and a `lost` outcome is not reproducible. The row's `kernel_seq` is still read (a null one is accepted here): when
  it is 0 the skipped call started a session, so the replay closes its own session and only a later journaled `kernel_seq` 0
  call opens one (the calls between are `unreplayable`, never run in an older session's state). Otherwise the existing gap
  rule applies: a call whose `kernel_seq` disagrees with the replay session is `unreplayable`. This also settles the
  `started` check: a journaled `kernel_seq` 0 response without `setup_code` exists only for these statuses, so the check
  stays as §5.5 states it. A call journaled `ok` with `oom_killed`, `timeout` or `interrupted` is re-executed.
- **Pass rule.** `not_sent` is not a failure. An attempt passes when each of its calls is `ok` or `not_sent` (an attempt may
  hold nothing comparable, for example a retried attempt whose only cell was refused). The report passes when every attempt
  passes and at least one call of the report was re-executed equal; otherwise the command exits 1, and when nothing was
  compared and no call failed it says so on stderr.
- **Read-only, as read.** The replay writes nothing to the recorded run: no row, no journal entry, no outbox entry, no
  provider call, no egress grant, no `DELETE`. Sending the journaled `collect` items makes real sandboxd store the collected
  bytes in the content-addressed store and create out_dirs under the project's work folder; equal bytes are the blobs the
  run already has, different bytes are blobs no row names. These writes are sandboxd's and are accepted.
- **Effects on a live run of the same project (named; the operator's rule).** The replay shares sandboxd with live runs, and
  §5.5's "a session switch that waits for the running cell" is not the whole of it: (1) the create carries the journaled
  `image_digest`, and when that is not the digest of the project's live kernel sandboxd ends the idle live kernel (one live
  kernel per project, M4a-D3); (2) the create carries the journaled `profile`, and a larger one raises the live kernel's
  memory in place, may stop idle kernels of other projects to make room, and is then what the live run's later executes
  record; (3) a cell journaled `timeout` is re-run for its full `timeout_s_used`, and a live execute queued behind it can
  time out; (4) any re-executed cell that fails inside sandboxd on replay (deadline, agent connection loss, too large)
  ends the shared kernel. So **`--cells` is run only when the project has no live run**; B8 runs it on finished runs.
  A guard that refuses when the project has a live kernel is B-66.
- **Setup errors.** A `DSA_SANDBOXD_URL` that is not a URL or a `DSA_SANDBOXD_TOKEN` httpx cannot send (not ASCII) is exit
  2 with a message that echoes neither value; no traceback.
- **Readings accepted as built.** A call's inputs come from `core.sandbox_executions.inputs` in one read-only query, and a
  call without that row, or with a column that is not `[[name, sha256], ...]`, is `unreplayable`; `started` is read as
  `setup_code is not None`; `setup_code` is not compared (sandboxd checks it against the setup it computes from the request);
  an interruption that the one restart repaired still passes and is listed in the attempt's `interrupted`; a mismatch prints
  the field, both digests, both sizes and the first differing offset, never a value; a row that is not the expected shape is
  `unreplayable` naming step, attempt and call, never an exception; `--cells` sends cell code only to the sandboxd in
  `DSA_SANDBOXD_URL`, the one the live tools use, so a `local_only` project's code goes nowhere it has not already been.

**Revision 24 (2026-11-11, the lead: B9's second live run; the executor is told how files move in the kernel; L-97).**
Cause: with native carriage working (ADR-0014), both `stats.hypothesis_test` goldens run (trap15, trap20) failed in `analyze`.
Nothing the executor saw named `DSA_INPUTS`, `DSA_OUT` or the collect base, so it searched the filesystem until the step's
`llm_usd` cap (13 cells) or a 100 s cell timeout (a recursive glob of `/`); the charter's generic `show(..., n=...)` fits only a
scalar or a mapping and gave no shape for a table, and under `redacted` the model sees no `print` output, error message or
traceback, so it could not learn them. The review of the fix found that the statistics desk named pack functions the kernel cannot
import (`cliffs_delta`, `two_proportions`, `two_sample.welch_t`) with no formula for three intervals.
No frozen rule was broken: M4a §4.2 binds the globals and §11.1 below lists no I/O rule (a contract gap). Amended:
- **§11.1 charter rules:** `agents/charters/analyst.md`'s first bullet becomes three: **Inputs** (`DSA_INPUTS["<name>"]`, a
  `Path` with no extension; Parquet by its `PAR1` magic, else CSV; `.json` kinds by `json.load`; a `MethodChoice`'s `selected`
  values are strings, `tie` and `chosen` are top level; never search the filesystem; skill-pack code is not importable, as
  Revision 16 ruled), **Outputs** (write into `DSA_OUT`; collect in the same call with `name` the output's name, `kind` from
  `# Required outputs`, `path` relative to `DSA_OUT`; a cell that raises collects nothing; submit a collected file by the alias
  the contract message gives, M3b Revision 2, never the result's `ref=`), **What reaches you** (`show` output of the right shape
  within a per-result limit, masked; `show` carries only statistics over its rows, never an error message, a `str`/`repr`, a
  listing, one row's value, a minimum or maximum or text from the data; its two shapes, with the example
  `show(df.groupby("arm")["y"].agg(n="size", mean="mean"), title="by arm")`; the group labels of an aggregate table are allowed).
  No number of FILTER_V1 is restated.
- **Statistics desk formulas:** `analyst.statistics.md` states `brunner_munzel_ci_for_delta` (placements, scipy's statistic and
  df, the interval of p mapped to delta = 2p - 1), Mee's `score_interval_uncorrected` (restricted MLE by bounded 1-D maximisation,
  ends by `brentq`) and Bonett's `hedges_g_star_s` interval (exact J at the Welch df), each checked numerically by the lead against
  the reference (40 of 40 each: Brunner-Munzel's statistic equals scipy's and its interval excludes 0 exactly when p < 0.05; Mee
  within 1.5e-8 of `two_sample.score_interval_mee`; Bonett within 2e-13 of `two_sample.welch_t`). The desk is not in the plan pins.
- **Cookbooks:** `stats.hypothesis_test` 1.8.2 and `viz.chart` 1.0.8 point their `show` sentence at the charter's two shapes
  (their `show(..., n=...)` is wrong for a table and reached the model verbatim in `# Procedure`); plan digests change.
- **viz.charts 1.0.5:** §2 step 1 reads the frame from `DSA_INPUTS` and shows aggregates as a table with an integer `n` per row
  and no `n=` (1.0.4's `show(<aggregate frame>, n=<rows>)` always raised); the size show is not mandated, since several viz
  goldens have fewer rows than the small-cell limit; `chart_data` is shown with `n_rows` renamed to `n`. `analyst.visualisation.md`
  line 10 likewise. The pack digest, so a viz.chart plan digest, changes; compilation stays deterministic.
- **Tests:** the charter's facts and the absence of the wrong show calls (`tests/test_cookbook_content.py`); the charter's own
  example text, evaluated, and both shapes display while run 1's six calls raise (`tests/policy/test_kernel_helpers.py`); the alias
  line, and a red-team case that the advertised alias is refused until this attempt writes it (`tests/engine/test_runtime.py`;
  `run_cell`'s alias is pinned in `tests/tools/test_sandbox_tools.py`).
- **Deploy rule:** charter and contract bytes enter the journaled request of every executor turn, so a re-driven turn diverges
  loudly (never re-issued or re-charged). Deploy on a drained stack: no run with an open executor attempt (one waiting on
  `ask_owner` included) and no locked, unstarted viz.chart plan; such runs are restarted as new runs. `dsa replay --audit` of
  executor runs recorded before this revision reports request divergence, as expected while system-message pinning is M5's.
- **Deferred (named):** the kernel's PII mask also masks a builtin `ename`, so M4a §6.3's repair from the ename fails whenever
  presidio tags the name (all 16 errors of B9's run 1 arrived as `<ORGANIZATION>`) (B-67; a change to masking: an M4a §4.3
  revision reviewed by the security auditor, with a red-team test that a user-defined class named like a builtin still masks its
  `evalue`); a `.tsv` or `.xlsx` upload is a `dataset.tabular` staged with its own bytes, which the charter's Parquet-else-CSV rule
  and `dsa_kernel.profile` both misread (B-68); the `artifact.write` sentence of the protocol texts (M3b Revision 2).

**Revision 25 (2026-11-12, the lead: B9's third live run; the executor writes in one cell and the desk states the k-arm effects;
L-98).** Cause: B9 r3 (candidate 78824aa) passed 27 of 37 `stats.hypothesis_test` goldens. Eight failed on the `analyze` step's
`llm_usd` cap: the executor spent turns trying to see numbers under `redacted` (five goldens with fewer than 10 rows), lost
aggregates to keys presidio masked alike, guessed a `ci_method` it never read, or had its submit turn refused by the reservation
(M3b Revision 3). The model also forged `n` to pass the small-cell gate, which the security auditor ruled a breach of the
`redacted` guarantee (M4a Revision 17, L-99). Two refusal goldens failed only on a stray `deliverables` line (fixed in the goldens).
- **Charter (`analyst.md`):** a new **One cell, then submit** rule (branch on the method choice in code, copy every name, compute,
  write and collect in one call, no `show`/`assert`/`sys.exit` in that cell, no `number` claim without a number seen); What reaches
  you: output is assumed withheld, `n` is computed on exactly the rows behind a value and a group's value carries the group's `n`, a
  `<10` or a refused show is the answer, a step with fewer than `small_cell_n` rows (or arm) is blind, and these rules are guidance,
  the platform's checks are the control.
- **Desk (`analyst.statistics.md`):** `out.test` is the pre-registered `family`; the fallback rule is for `count` with two arms; a
  Brunner-Munzel permutation test that is `out.test` is the test; k-arm zero totals give `non_finite_no_fallback`; the t-based MDE
  (verified against `power.py`, 42 cases, to 5.12e-13); the k-arm effects `omega_squared` (N form, Kirk 1996), `epsilon_squared`,
  `partial_eta_squared` with the Greenhouse-Geisser p, `kendalls_w`, `cramers_v` and the `bootstrap_percentile` recipe on
  `DSA_RNG`, each verified by the methodologist against scipy or an independent computation on three seeds, with the warning that
  the bounded effects' intervals almost never hold 0 under the null. A degenerate-resample rule (`ci_not_estimable:
  degenerate_resamples`) is deferred: it needs the result schema's enum and the check's `NOT_ESTIMABLE` (B-69).
- **Tests:** the new facts are pinned in `tests/test_cookbook_content.py`, the stated limit read from `FILTER_V1`.
- **Deploy rule:** as Revision 24 (charter bytes enter every executor request): a drained stack only.

**Revision 26 (2026-11-12, the lead, from M4a Revision 17: the security auditor's unit bound after B9 r3; L-99).** Cause: B9
r3's model forged and offset `n` under `redacted` to pass the small-cell gate (M4b Revision 25 records it; the auditor ruled it a
breach of D17). Amended in place, marked "Revision 26": **§5.2**'s `ExecuteRequest.show` is `ToolCall.show`, the step attempt's
`ShowLimits` with its `max_n` (M4a §6.1, §7), never `show_limits(data_policy)`; the same limits reach the egress filter (M3b §6.1
Revision 4). `tools.registry.ToolCall` gains `show: ShowLimits | None = None` (§4's seam), and `run_cell` raises
`RuntimeError` without it. A profiler step stages its dataset with no profile bound, so under `redacted` its limits carry
`max_n = 0`; its fixed cell calls no `show`, so nothing changes for it. **§5.5** (`replay --cells`): every execute sends the
attempt's recorded limits; under `redacted` `max_n` is read from the attempt's recorded setup cell, and an attempt recorded
before M4a Revision 17 is `unreplayable`. **Survey of the cookbooks under `redacted`** (the steps that grant `sandbox.exec*`
and what they bind): `stats.hypothesis_test` `analyze` and `viz.chart` `plot` bind `profile.profile` of the staged dataset
(their bound holds; a golden under 10 rows or arm runs blind); `stats.ab_test` `srm` and `analyze` bind the profile of
`events`; `ml.tabular_classification` `split` and `features` bind the profile, while `baselines`, `tune` and `evaluate` stage
the dataset (and `evaluate` also `holdout_keys`, a `table.parquet`) with no profile bound, so they run blind under `redacted`
(`unprofiled_input`); `ts.forecast_univariate` has no profiler step, so `diagnostics`, `baselines`, `candidates` and `forecast`
run blind (`unprofiled_input`); `math.derive_verify` `verify` and `stats.ab_test` `design` stage no dataset, so they run blind
(`no_profiled_input`). These are findings for the cookbook owners (bind the profile, or add a profiler step), never a reason to
weaken the rule. **Deploy rule:** `ExecuteRequest` bytes change: a drained stack only, in-flight runs restart as new runs, and
the ds-py kernel image is rebuilt (`dsa_kernel/show.py` and the kernel agent's setup cell change).

**Revision 27 (2026-11-12, the lead: B9's fourth live run; the visualisation pack gives its rules as code to copy; L-100).** Cause:
`viz.chart` 21 of 30 in r4, every failure a prompt error found by two independent diagnoses, an architect and a skeptic. Amended:
`viz.charts` 1.0.6 gives the offset rule as `viz_checks._OFFSET`'s literal plus the parse line (an offset only follows a time of day, so
`2025-07` keeps its month; dated stamps only, month names keep the ordinal key), the period `key` text of `viz_checks._label` (a week is
its Monday), the `fd_bins` block with the reference's `cap = min(cap, n)`, typed result keys (counts are JSON integers; `gap_rows`,
`order_violations`, and the new `bin_count_total`), a pie that is never pooled, cut or swapped (more than 5 slices fail
`viz.marks_readable` and the owner decides; section 3's row too), and the value-order sort as code (only for `value_desc`/`value_asc`);
`analyst.visualisation.md` points at those lines and says the acceptance checks run from M5-2 (M4b-D29). `viz.chart` 1.0.9 records it.
Tests: the SKILL's offset literal and `fd_bins` block equal the reference, and every viz golden truth key is named in step 6. An offline
replay of all 30 viz goldens by the recipes gives 29 passing every truth key and expected check and one reaching its ask-owner rule;
the old regex in its place fails 7. **Residual:** until M5-2 runs the checks in the step, a model that ignores a recipe still fails
silently. Deploy rule as Revision 24 (charter and pack bytes reach every executor request): a drained stack only.

**Revision 28 (2026-11-23, the architect: `publish_conflict`'s event data; the lead orders the fix).** Cause: §6.2 and Revision 13
put the skipped path in the event's data, and the publisher writes `service.degraded {service: publisher, reason: publish_conflict,
path: <rel>}` (`artifacts/publisher.py:950-951` for a file, `:973-974` for `manifest.json`), but `events/models.py:198-201`
`ServiceDegraded` (`extra="forbid"`: `service`, `reason`, `detail`) refuses `path`: `EVENT_MODELS["service.degraded"]
.model_validate` raises `extra_forbidden` on it (checked 2026-11-23). No test caught it: `tests/artifacts/test_publisher.py:459`
and `:498` compare the dict but do not validate it. Ruling: **the build's event stands and the model gains the field**, as M4a
Revision 17 added `detail` (commit 136cd0b, same schema file, still `v1`):
`path: Annotated[str, Field(max_length=300)] | None = None`, the file's path relative to the run's published folder
(`<step_id>/<name><ext>`, `notebooks/<step_id>.ipynb` or `manifest.json`; never absolute), set only with `reason:
publish_conflict`, one event per skipped file. Dropping `path` instead is refused: a `manifest.json` conflict writes no manifest,
so the event is the only record of which file was skipped, and the events already appended (append-only) would stay off-schema.
Consumers checked, none reads `path`, so the optional field changes no reader: `api/routes/core.py:594` (banners: `reason`),
`db/migrations/0081_views.sql:70-72` (`v_degradations`: `service`, `reason`), `studio/projector.py:674-677` (`service`),
`artifacts/publisher.py:198` (`_DEGRADED_ONCE`) and `:332` (`degradations` leaves out every publisher reason, §6.4), `eta/service.py:565`;
M8-3's `obs/export.py` (m8/otel 2dcc5ab) and M6-1/M6-2 (m6/knowledge 6536754) do not read `service.degraded` data. Unchanged: the
manifest's `conflicts`, the card's `⚠️ publish_conflict` (reason only, `test_publisher.py:465`), the `warn` level. Code, in order:
(1) `events/models.py`: the field above on `ServiceDegraded`, with its comment and a docstring line naming this revision;
(2) `contracts/schemas/event_service_degraded.v1.json` regenerated (`tests/events/test_models.py` compares the bytes);
(3) `tests/artifacts/test_publisher.py`: the two conflict tests validate every `service.degraded` data with `EVENT_MODELS`, as
`test_publisher_t2.py:344` does. `publisher.py` does not change. No migration; the live stack takes it at its next image build.

**Revision 28, emitters line (2026-11-23, the architect, after wave 13's review of m8/otel f1a9ccd).** Three emitters
dump the model, so they now write `path: null` on their own `service.degraded` events: `eta/service.py:571`
(`eta_beyond_support`), `agents/critic.py:493` (`not_reviewed`, `unreviewed_plan`) and `agents/planner.py:376-377`
(`unreviewed_plan`, `injection_suspect`). No consumer reads `path` (the list above). An event without the key and one
with `path: null` both validate, because the field is optional. Frozen as built: an emitter does not dump with
`exclude_none`, which would also drop `detail: null`, and `tests/agents/test_critic.py:490` reads that key. The one
exact-dict test, `tests/eta/test_service.py:571`, now expects `"path": None` (f1a9ccd). `test_critic.py` and
`test_planner.py` (:421, :435) read single keys, so they do not change. `events/models.py`'s docstring names this
revision (:23).

**Revision 29 (2026-11-24, the lead, from the live owner session; dsa/core:m7-251ca85, milestone/M0 8fdafaa).** No quick task
(T1) with a file had completed on the live stack. Three runs failed for three causes, each checked by the architect in the code
at 8fdafaa. The rulings below change the T1 params loop, one compiler binding rule and two cookbooks. They keep every guarantee:
plans are data; compilation stays pure and deterministic (same inputs, same digest); method choices still come from the decision
tables; a completed call or an answered card is never re-issued after a crash; nothing degrades silently (each new refusal is a
named failure or a C005 the owner reads).

1. **T1 asks in rounds** (run 43BEYV, "plot sales by month" + `01-sales.csv`). Intake asked one batch (`viz.chart.question_kind`,
   `viz.chart.x_column`). The owner answered `trend` and `order_date`, and the step failed with `t1_params_unanswered: viz.chart still
   needs y_column`. Cause: `y_column` is `required_if` on `question_kind` (`cookbooks/viz/chart.md:17`). Stage 2 evaluates a
   `required_if` over the values known at that compile (`plan/compiler.py:636-637`), so a param whose condition reads an unanswered
   param is asked only by the next compile. `agents/intake.py:551-559` asked once and failed on the second `NeedsAnswers`, as §3.1
   froze it (this file, the `NeedsAnswers again` sentence before this revision). The cookbook is not at fault: a chained
   `required_if` is the designed way to ask a dependent param (`viz.chart`, `stats.ab_test`, and `stats.hypothesis_test` after
   ruling 3 all have one). T2 already asks in rounds (M5a §9.1 step 2, slot `f"{S}:{attempt}:t2_params:{round}"`,
   `agents/planner.py:330`, cap `MAX_PARAM_ROUNDS = 3` at `:81`). **Change** (§3.1, amended in place):
   - For each candidate, round `r = 0, 1, 2` (`T1_MAX_PARAM_ROUNDS = 3` in `agents/intake.py`, equal to T2's cap). Compile; on
     `NeedsAnswers`, open one batch for round `r`. Round 0's slot stays `f"{S}:{attempt}:t1_params:{cookbook_id}"`, so a run already
     waiting on a round-0 card before the deploy resumes on its own batch, but only when the new compile asks the same round-0
     questions (see **Waiting across the deploy** below). Round `r >= 1` has slot
     `f"{S}:{attempt}:t1_params:{cookbook_id}:{r}"`. The items are as before (`question_id(run, f"{slot}:{param}")`, M4b-D4's
     default or `not_sure`). A cookbook id holds no `:`, so no slot of one candidate or round equals another's.
   - The answers build up per candidate. Each compile gets `answers={cookbook_id: <every answer so far>}`, and the recorded
     `selection` keeps `params={**given, **<every answer>}`, as today.
   - A `not_sure` in any round → failed `t1_params_unanswered: <id>.<param> was not answered`, before any recompile (unchanged).
   - A round whose questions name a param that is already answered → failed `t1_params_unsettled: <id>.<param> was asked again`,
     before its card opens. Stage 2 layers the answers over the given params and counts an answered param as supplied (`compiler.py:626-627`, `:687`), so this only fires on a compiler
     defect, and then loudly.
   - `NeedsAnswers` after round 3's answers → failed `t1_params_unsettled: <id> still needs <names> after 3 rounds`.
   - `Invalid` after any round → `<id>:<first code>` in the rationale and the next candidate (unchanged).
   - **Crash safety:** the compile is pure and a re-drive gives it the same request. So each round asks the same questions again,
     `ctx.questions` finds the batch by its id (`open_batch` inserts `ON CONFLICT (id) DO NOTHING`) and returns the recorded
     answers. No card opens twice and no answered question is asked again. A one-round run keeps its slot, answers and digest.
   - **Waiting across the deploy** (added 2026-11-24 from the wave 18 review). Ruling 3's two cookbook bumps change the round-0
     questions of the same slot in two cases; every other case is unchanged:
     - `stats.ab_test` 2.1.0 with `mode: design` already given asks `mde`, `metric_type`. 2.0.0 asked `baseline_rate`, `mde`
       (`cookbooks/stats/ab_test.md:23-26`).
     - `stats.hypothesis_test` 1.9.0 with `layout` already given adds that layout's columns. With `layout: long` it asks
       `arm_column`, `outcome_column`, `outcome_type`, `paired`; 1.8.2 asked `outcome_type`, `paired` (`hypothesis_test.md:18-21`).

     What happens when the new image re-drives a run waiting on such a card (T1 `t1_params` round 0, or T2 `t2_params:0`,
     `agents/planner.py:330-332`, which compiles the same cookbooks):
     - The batch id is the slot's, so the step reopens the same batch.
     - `open_batch` inserts the new question ids `ON CONFLICT (id) DO NOTHING` (`engine/questions.py:174`). Because a row was
       inserted, it sends a second card for the batch (`:187-196`).
     - The old card's rows stay in the batch, and `answers_of` returns nothing while any row is open (`:228`). So the step waits
       until the owner answers both cards, or their rows time out.
     - The step reads only the new items' answers (`engine/substrate_reconciler.py:841-846`). An answer to a dropped row
       (ab_test's `baseline_rate`) is ignored, and round 1 asks `baseline_rate` again under slot `:1`.

     Nothing is mis-bound: answers map by question id, and the selection records only what the new compile used. But the
     owner gets two cards and is asked one question twice. **Precondition (the lead, no code):** deploy the orchestrator image
     with this revision only when no T1 or T2 run is waiting on an open `t1_params` or `t2_params` question for `stats.ab_test`
     or `stats.hypothesis_test`. Check `core.questions` for open rows whose text starts with either cookbook id
     (`agents/intake.py:605`, `agents/planner.py:252`), and cancel those runs or let them settle first. The round-0 slot stays.
   - **Bound:** a content test checks that every stable cookbook's `required_if` chain needs at most `T1_MAX_PARAM_ROUNDS` rounds.
     The level of a param with no `required_if` is 0; otherwise it is 1 plus the highest level of the params its condition reads.
     The rounds needed are the highest level plus 1. After ruling 3 this is at most 3 (`stats.ab_test`: `mode`, then `metric_type`,
     then `sd` or `baseline_rate`).

2. **A sole compatible run input binds to the requires entry** (run RPC57G, "trend of total amount by order_date per month" +
   `01-sales.csv`). Compile stage 5 gave `C005 viz.chart: requires dataset (dataset.tabular) is unbound: no input and no earlier
   cookbook produces`. Cause: `input_name` names a run input after its file (`agents/intake.py:223-244`, §3.1: `01-sales.csv` →
   `f_01_sales`). Every shipped cookbook names its own `requires` entry (`viz.chart` `dataset`, `stats.hypothesis_test` `data`,
   `stats.ab_test` `events`). Stage 5 binds run inputs by name only (`plan/compiler.py:1144-1161`, M3a §4.3 step 5). The hermetic
   tests passed by coincidence: `tests/agents/test_intake_t1.py`'s variant requires `events` and its T2 file is `events.csv`.
   `cli_cookbook --live` names its drop file after the requires key (Revision 21), so the goldens never met the gap either. The
   lead's rename (`dataset.csv`, `data.csv`) bound, which confirms the cause. T2 has the same gap: `agents/planner.py:292` uses
   `intake.input_names`. **Decision: the compiler binds.** Stage 5 binds a kept `requires` entry `name` of kind `K` by these
   rules, in order:
   1. the run input named `name` (unchanged; an incompatible kind is V004);
   2. else the unique compatible `produces` entry of an earlier selected cookbook (unchanged; more than one is C005);
   3. **new:** else, when no earlier cookbook produces a compatible output, the unique run input whose kind is compatible with `K`
      (M3a's `_compat`) binds, with source `run.<that input's name>`. More than one compatible run input is C005, with the message
      `<cookbook>: requires <name> (<K>) is unbound: more than one run input is compatible: <their names, sorted, comma-separated>`.
      None is C005 as today.

   Why the compiler and not intake renaming the input after the selected cookbook's entry:
   - Renaming would make the input's name, its `_run` alias and `plan.inputs` depend on which candidate is being tried.
   - With two cookbooks whose entries have different names (`dataset` and `data`), one file cannot carry both names.
   - With two files, intake would have to guess which one gets the name.
   - T2's planner, `plan_reviser` and the recompile from the record all compile the same `request.inputs`, so they get the fix
     with no change of their own.

   Determinism: rule 3 is a pure function of `request.inputs` and the catalogue, and it applies only where stage 5 returned C005
   before. So every request that compiled before this revision compiles to the same bytes and digest. The binding is in the plan
   (the step input's `source` is `run.f_01_sales`), so the plan gate and the console show which file feeds the step. The runtime
   resolves by `source` (`engine/runtime.py:619-623`, `engine/schedule.py:152-157`). Ambiguity is never guessed: with two compatible
   CSVs the result is a C005 naming both. At T1 that C005 is the `t1_none` card's plain reason (no code reaches the owner, §3.1). At
   T2 it goes to `plan.repair`. Rule 2 comes before rule 3, which keeps M3a's link order (the selection's order is the link order):
   `tests/plan/test_compiler.py:779-784` (TS binds ML's `predictions` while a compatible run input `events` exists) does not change.
   M3a §4.3 step 5 needs a line pointing here (docs keeper; this file does not own M3a.md).
   **Residuals (accepted):**
   - A T2 request with two files and two cookbooks that each want a different file is C005, because `CookbookSelection` has no
     binding map. Add one when a live run needs it.
   - Stage 5 runs after stage 2, so a two-CSV T1 request is told "can't" only after its params card. The stage order is frozen
     (M3a §4.3).

3. **`stats.hypothesis_test`'s layout columns, and the param audit** (run 9P0JP9, `data.csv`, answers `paired=true`, `layout=wide`,
   `outcome_type=continuous`). The request compiled, then the profile step failed with `profile_args: give outcome_column (long form)
   or value_columns (wide form)`. Cause: `arm_column`, `outcome_column`, `unit_column` and `value_columns` are `default: null` with no
   `required_if` (`cookbooks/stats/hypothesis_test.md:18-21`), so nothing ever asks for them. The profile step passes them on
   (`:50-53`) to `dsa_kernel.design.check_layout` (`images/ds-py/dsa_kernel/design.py:44-73`), which infers the layout from which
   columns are given and refuses at run time; the param `layout` never reaches the profiler. Run 6266A3 got past the profile only
   because the caption named the columns and the classifier filled them. **Change, `stats.hypothesis_test` 1.9.0:**
   - `arm_column: {type: column_ref, required_if: "params.layout == 'long'", …}`;
   - `outcome_column: {type: column_ref, required_if: "params.layout == 'long'", …}`;
   - `unit_column: {type: column_ref, required_if: "params.layout == 'long' and params.paired == true", …}`. The kernel already
     refuses this case: `paired long form needs unit_column`, `design.py:69-70`;
   - `value_columns: {type: column_list, required_if: "params.layout == 'wide'", …}`. Its description adds "the names separated
     by commas".

   Each of the four loses `default: null`, because a param needs exactly one of `required`, `required_if` and `default`
   (`plan/cookbooks.py:118`). When its condition is false the param resolves to null, as stage 2 does today (`compiler.py:646`).
   Every shipped golden already sets these columns: all 37 `stats.hypothesis_test` goldens were checked; each long one sets
   `arm_column`, each wide one sets `value_columns`, and each paired long one sets `unit_column`. So the goldens do not change.
   A one-arm long design names a column with one level, as `goldens/one_arm_continuous.yaml` and `goldens/tie_one_arm_binary.yaml`
   do. A long file with no arm column can no longer reach the arm-less profile path at T1 unasked: the owner names the column, or
   answers "not sure" and the run stops with that reason.
   **Typed answers for a `column_list`:** the owner types `A, B`. The reply parser keeps text that is not JSON as a string
   (`engine/questions.py:72-80`, `default_value`), and stage 2 refuses a string for a `column_list` with C003
   (`compiler.py:277-279`), so the wide fix alone would end as `Invalid`. Ruling: when a `column_list` question's answer value is a
   string, T1's and T2's answer conversion (`agents/intake.py:338-347` and `agents/planner.py:259-268`, `_answer_value`) turn it
   into its comma-separated items, each stripped, with empty items dropped. A JSON list is kept as given. One helper in
   `intake.py` serves both. This happens at the owner's edge: the compiler's type rule does not change.
   **Audit of every cookbook under `cookbooks/`** for a param that a step's code or the profile needs but that is neither
   `required` nor `required_if`, or whose null default silently changes the method:
   - `stats.hypothesis_test` (`hypothesis_test.md:18-21`): the finding above, fixed.
   - `stats.ab_test` 2.0.0 (`ab_test.md:23-25`): **finding.** In design mode `sd` is `default: null` and `baseline_rate` is
     `required_if: "params.mode == 'design' and params.sd is null"`. An owner with a continuous metric is never asked for `sd`, is
     asked for a "baseline_rate", and gets the binary design formula (`ab_test.md:171`). `stat.power_recomputed` (`:91`;
     `skills/stats.power/checks/power.py:239`, where `metric_type` is continuous exactly when `sd` is not null) then recomputes the
     same formula, so nothing fails. **Fix, `stats.ab_test` 2.1.0:**
     - new `metric_type: {type: enum, values: [binary, continuous], required_if: "params.mode == 'design'", description: …}`,
       matching `ab_design.v1`'s own `metric_type` (`skills/stats.experiment_design/templates/ab_design.v1.schema.json:8`);
     - `baseline_rate: {type: float, min: 0, max: 1, required_if: "params.mode == 'design' and params.metric_type == 'binary'"}`;
     - `sd: {type: float, min: 0, required_if: "params.mode == 'design' and params.metric_type == 'continuous'", …}`, which loses
       `default: null`.

     `goldens/ab_design_known_n.yaml` gains `metric_type: binary`. The deepest chain is three rounds: `mode`, then `metric_type`,
     then `sd` or `baseline_rate`.
   - `viz.chart` 1.0.9: no change.
     - `y_column` and `time_grain` are `required_if` (ruling 1 asks for them).
     - `agg` (default `sum`) and `empty_period` (default `gap`) are stated in the caption.
     - A null `category_count` sends a requested pie to the table's `pie_declined` row, which the `MethodChoice` records.
     - `period_start` and `period_end` are documented as optional.
   - `eda.profile` 1.0.0: no change. A null `target`, `time_column` or `group_column` means "off" or "detect" (the profiler's
     `none` layout, `design.py:52-53`).
   - `db.select_engine` 1.1.1: no change. Its `elicit` gate asks for the nulls (`select_engine.md:29-35`).
   - `math.derive_verify` 1.4.1: no change. A null `kind` is read from `claims`, which is required.
   - `ts.forecast_univariate` 1.2.1: no change. A null `freq` or `season_length` is inferred by the diagnostics step and gated by
     `fc.regular_frequency`.
   - `ml.tabular_classification` 1.3.2: no change. It is T2 only, and a null `time_column` still runs `leak.temporal_split` from
     the profile's `time_index` (M5a M5-2).

   **Residuals (accepted):**
   - In an unpaired long design with no `unit_column`, repeated units are not detected. The clustered check needs the column, and
     only the owner knows whether rows repeat a unit; the description says so.
   - A typed answer that parses as JSON but is not a string (a column named `2024`) is C003 for a `column_ref`. Fix it when an
     owner meets it.
   - (Added 2026-11-24 from the wave 18 review.) A one-column `value_columns` answer (`A`) compiles: stage 2's `column_list`
     rule checks only that the items are strings (`plan/compiler.py:279-281`), and the param grammar has no minimum item
     count. The run then fails at the profile step's `check_layout` with `profile_args: the wide form needs at least two
     value_columns and neither arm_column nor outcome_column` (`images/ds-py/dsa_kernel/design.py:58-60`). That is a named
     failure, not a silent one. Close it with a min-items rule in the param grammar when a later package changes the grammar.
     An answer with no item left (`,`) is kept as typed, so stage 2 refuses it with C003 (`agents/intake.py:356-362`).

4. **The live smoke test, scoped (not built in this revision).** `tests/live/test_t1_smoke.py`, marker `live`, never in the
   hermetic suite (`pyproject.toml` `addopts` deselects it). It drives the deployed api on `127.0.0.1` through its public routes,
   for one `viz.chart` and one `stats.hypothesis_test` request with `A:/DS_Agents/session-1123/01-sales.csv` and `02-a-vs-b.csv`,
   and asserts `A:/DS_Agents/session-1123/truths.json`.
   - **Sign-in:** `cli_console`'s recipe. Read the settings with `cli_console._settings(None)` (from `DS_AGENTS_HOME/app/.env`,
     with the process environment over it), take `k_local = tag_key.derive(tag_key.read_tag_key(env), tag_key.LOCAL)`, and call
     `api.auth.sign_init_data({"auth_date": <now>, "dsa_local": 1, "user": {"id": <DSA_TELEGRAM_ALLOWED_USER_ID>}}, k_local)`.
     Then `POST /api/session` with `Authorization: tma <initData>`, a loopback `Host` and none of `auth.PROXY_HEADERS`, which
     returns `SessionOut.token`, sent as `Authorization: Bearer` from then on. The initData, the token and the key are never
     printed, logged, put in an assertion message or written to a file.
   - **Flow:**
     1. Attach the file with M7.md §7.1's upload routes.
     2. `POST /api/runs` with `StartRunIn.uploads` and an `Idempotency-Key`; the run id is in the 202.
     3. Poll `GET /api/runs/{run}`. For each `waiting` item of kind `questions`, `GET /api/gates/{batch}` and answer with
        `POST /api/gates/{batch}` `{"action": "answer", "values": {<QuestionView.name>: <value>}}` from a fixed map: viz
        `question_kind=trend`, `x_column=order_date`, `y_column=amount`, `time_grain=month`; hypothesis `truths.json`'s `answers`
        plus `value_columns="A, B"`. A question outside the map fails the test and names the param.
     4. For each `gate` item, approve it with the `payload_sha256` tag read from `GET /api/gates/{id}`.
     5. Wait until `completed`, with a timeout; `failed` fails the test with the run's banners.
   - **Asserts:**
     - the profile step's `StepRow.inputs` is `("run.f_01_sales",)` (ruling 2);
     - viz: `rule_id`, `chart`, `n_points`, `y_first`, `y_last`, `y_min` and `y_max` from the published `chart_data` and the
       `select` step's `method_choice`;
     - hypothesis: `rule_id` `cont2_paired`, test `paired_t` (never `welch_t`), and `mean_difference` 1.644167 ± 0.01 from the
       analyze step's `result.json`.
   - **What the deployed api lacks for it** (8fdafaa):
     1. A file cannot be attached. `api/uploads.py` is W0g's empty stub, and `POST /api/runs` with a non-empty `uploads` answers
        503 `unavailable`, "attached files need M5-11" (`api/routes/core.py:975-977`). Both are M7-6's (M7.md §3.4, §7.1).
     2. A non-deliverable artifact (the hypothesis `result.json`, the `method_choice`) cannot be read. `api/routes/artifacts.py`
        is a W0g stub; `GET /api/artifacts/{ref}` and `/download` are M7-6's (M7.md §7). The published folder
        (`RunDetail.published_path` under `paths().workspace`) holds deliverables only (`artifacts/publisher.py:1-16`).

     Everything else exists: sign-in, `GET /api/runs/{run}` (with `waiting` and `steps[].inputs`), `GET` and `POST
     /api/gates/{id}` for a batch and a gate, and `GET /api/commands/{id}`. The test is built when M7-6 is deployed. Until then
     the T1 acceptance stays the lead's chat-and-drop session with these two files.

**Revision 29, code (one work package, `t1-rounds`, worktree from milestone/M0 8fdafaa).**
- **Files:** `agents/intake.py` (ruling 1; ruling 3's answer helper); `agents/planner.py` (ruling 3: one call to the helper);
  `plan/compiler.py` (ruling 2, `_stage5` only); `cookbooks/stats/hypothesis_test.md` and `cookbooks/stats/ab_test.md` (ruling 3,
  with versions and changelog entries); `cookbooks/stats/goldens/ab_design_known_n.yaml`.
- **Tests:**
  - every live run above becomes a hermetic regression test on the real `cookbooks/` (`load_catalogue(<repo root>)`), which fails
    before the change and passes after;
  - the rounds rules: slots, the re-ask guard, the cap, a re-drive opening no new batch id, and a two-round recompile from the
    record giving the same digest;
  - the binding rules: the sole input, two inputs as C005 naming both, name before position, an earlier producer before position,
    and the same digest twice;
  - the content bound on `required_if` chains;
  - the test edits the new required params force (`tests/content/test_wave1.py`, `tests/plan/test_compiler_m5.py`,
    `tests/engine/test_t1_flow.py`'s real-tree `local_only` test).
- **Deploy:** the orchestrator image picks it up at its next build. A run waiting on a round-0 card keeps its batch. Deploy only
  when no T1 or T2 run is waiting on an open params question for `stats.ab_test` or `stats.hypothesis_test`, whose round-0
  questions change (ruling 1, **Waiting across the deploy**).

**Revision 30 (2026-11-24, the architect, UX-0 of ADR-0018; worktree at 24aed94).** ADR-0018 (accepted by the owner
2026-11-24) puts the data before the choice: every table sent without a request is profiled by code and shown as a data
card. This revision amends §3.4 (ingest), §7 (the profiler's second output, M7-14's contract) and §8 (M4b-D17's header
position), and adds the pre-registration fact `rows_seen_before_lock`. M7 Revision 14 (M7.md §32) holds the api side, the
models it serves and the build briefs (§32.11: UX-5, UX-6, UX-9, UX-2). It keeps every guarantee: no model call and no
prompt sees the card; the compiler stays pure (the fact is a recorded input); `local_only` shows nothing through the
tunnel; every number on the card is a profile field or a count over its columns.

1. **§3.4 step 4 amended: the data card run** (UX-6, `engine/ingest.py`). An ingest with no caption whose `media_type` is
   `text/csv`, `text/tab-separated-values` or `application/vnd.apache.parquet` (`artifacts/preview.py:55`'s `SUPPORTED`)
   stores the file as today and then creates a run, as step 3 does, with `RunRequest(text="Data card", files=(<the
   RunFile>,), cookbook="eda.data_card", tier_forced="T1", reply_to=cmd.reply_to, actor=row.actor, command_id=row.id)`
   (`cookbook` is M7 §32.6's), `title` `Data card: <file_name>` and `tier` `"T1"`, in `cmd.project_id` for `upload` and
   `projects.default` for `telegram`, then `applied` with the run id and a reconcile nudge. Its message: `Saved
   <file_name> (<sha256[:12]>). Profiling it now: the data card follows.` for `telegram`, and the same without the hash for
   `upload` (C6-1). Another media type with no caption keeps today's two messages. A `drop` always has its request (§2).
   The run is pinned, so intake runs no classification and no model; it sends no accepted card for `eda.data_card`.
   **`cookbooks/eda/data_card.md`** (new, UX-6): `id: eda.data_card`, `status: stable`, `tier_min: T1`, every `match` list
   empty (classification never picks it; only the ingest pins it), `explain` (M5a Revision 21), `params: {}`, `requires:
   [{name: data, kind: dataset.tabular, contract: tabular.v1}]` (a `table.parquet` input binds to it,
   plan/compiler.py:263), `preregistration: null`, `skills: []`, one step `profile` (`kind: tool`, `tool:
   profiler.profile`, `args: {dataset: $inputs.data, outcome_blind: true}`, outputs `profile` (`profile.json`,
   `data_profile.v1`) and `table_preview` (`table_preview.json`), `budget: {wall_s: 90, sandbox_cpu_s: 90}`), `budgets:
   {T1: {usd: 0, wall_s: 120}}`, `produces` the profile as the deliverable. No agent step, so no model call and no AI
   spend. The run passes no gate: UX-6's hermetic test runs it to `completed` with no gate and no question, on the real
   gate rules (§3.2). When it completes, the publisher's T1 result card (`artifacts/publisher.py:984`) is replaced for this
   cookbook by item 2's text and two buttons, **Open the data card** (`web_app` to `#/artifact/<project>/sha256/<hex>`) and
   **What can I do with it?** (`#/recipes?data_kind=tabular&file=<hex>`), sent where the result card goes today. Under the
   run's effective policy `local_only` the text is `withheld_text`'s: `Saved and profiled <file_name>; details withheld
   under local_only: open them on the PC.`, with no count and no button. A file sent with a request goes to that run as
   today; its own profile is the one the Mini App's card reads (M7 §7.3's lookup), with no chat card.
   *Note (2026-11-26, the lead, wave 25b).* The `Saved ... Profiling it now` message is the ingest command's result
   (`engine/commands.py`, unchanged; the api shows it for an `upload`), not a Telegram message: in chat the progress card
   and then the data card are the answer. The plan of this run is one tool step and no executor; M3a's V012 accepts a T1
   plan whose steps are all tool steps (M3a.md, V012 and M3a-D10, same date). Classification never offers a cookbook whose
   `match` intents and keywords are both empty: `t1_catalogue_block`, `t1_candidates` and the T2 catalogue block skip it,
   and a pin still binds it.
   *Note (2026-11-26, the lead).* A staged upload (`Ingest.staged`, M7 §32.11's note of this date: a file attached in the
   console's New-run form, its request to follow in the run New starts) is stored and makes no run, whatever its media
   type: no data card run. Its message is `Saved <file_name>.` (C6-1). `staged` is valid only for `source: "upload"` and
   never with a caption, and is left out of the payload when false, so every other ingest is unchanged.

2. **The data card, one function** (UX-5, `render/data_card.py`, M7 §32.8's models; the chat card, the api's
   `TablePreview.flags` and the console all call it). For a column `c` of a `DataProfile` `p` (services/profiler.py:89-152):

   | Flag | `true` when | `not_computed` when | Label |
   |---|---|---|---|
   | `personal_data` | `c.pii` non-empty | never | looks like personal data (masked) |
   | `all_missing` | `c.n_non_null == 0` | never | empty |
   | `mostly_missing` | `p.n_rows > 0` and `2 * c.n_null >= p.n_rows` | never | mostly empty |
   | `gaps` | `c.n_null > 0` | never | has gaps (`<p> %`) |
   | `constant` | `c.n_unique == 1` and `c.n_null == 0` | `c.n_unique` is None | one value only |
   | `one_value_with_gaps` | `c.n_unique == 1` and `c.n_null > 0` | `c.n_unique` is None | one value, the rest empty (may be a yes/no flag) |
   | `all_distinct` | `c.role == "id"` | `c.n_unique` is None | every value is different (may be an ID) |
   | `many_levels` | `c.role == "categorical"` and `c.n_unique > MANY_LEVELS` (50) | `c.n_unique` is None | many distinct values |
   | `time_column` | `p.time_index.column == c.name` | `p.time_index` is None | time column |
   | `repeated_entities` | `p.groups.column == c.name` | `p.groups` is None | repeated entities |

   Otherwise `false`. A `not_computed` flag reads "not checked for this file". `time_index` and `groups` are None in a `long`
   or `wide` profile (`dsa_kernel/profile.py:18-23`, :222-223), so a file profiled inside a request's run never shows "no
   time column"; a wide value column has `n_unique` None (:15-16), so its four `n_unique` flags are `not_computed`.
   `MANY_LEVELS` equals `dsa_kernel.profile.HIGH_CARDINALITY_LEVELS` (:51) by a parity test, as `aggregate_ok` is copied
   (`policy/data_policy.py:13-14`). `2 * n_null >= n_rows` is the 0.5 share in integers, a display convention, not
   inference. `<p>` is `(200 * n_null + n_rows) // (2 * n_rows)` (half up, no float), shown `<1` when it is 0 and `>99`
   when it is 100 with `n_non_null > 0`; with `n_rows == 0` there is no percentage and the card says `No rows`.
   **Buckets** over the 13 `DtypeFamily` values (services/profiler.py:71-72): `int`, `float`, `decimal` → numbers; `date`,
   `time`, `timestamp`, `duration` → dates; `string`, `dictionary` → text; `bool` → yes/no; `binary`, `null`, `other` →
   other. **`chat_text(card, file_name=)`** is one line of parts joined by ` · `, counts only, never a value or a column
   name: `<file_name>`; `<n_rows> rows × <n_columns> columns` (`n_rows` with `,` thousands separators, not the locale's);
   the non-zero buckets in the order dates, numbers, text, yes/no, other as `<k> dates`/`1 date`, `<k> numbers`/`1 number`,
   `<k> text`, `<k> yes/no`, `<k> other`, joined by `, `; `<k> columns have gaps (worst <p> %)` / `1 column has gaps
   (worst <p> %)` / `no gaps`; then, for each of `personal_data`, `all_missing`, `constant`, `all_distinct`,
   `time_column` with a non-zero count, `<k> columns <label>` / `1 column <label>` (`personal_data`: "look like" / "looks
   like" personal data (masked)); then `some checks not run for this file` when `not_computed` is not empty. `No rows`
   replaces the gaps part when `n_rows == 0`. **Goldens:** a free-text column and an all-distinct amount column (both
   `role == "id"`, so `all_distinct`); `['Y', None, None, 'Y', None]` (`one_value_with_gaps`, not `constant`); a `long`
   profile whose `time_column` is `not_computed`; a profile whose column names are sentinel strings, whose `chat_text`
   holds none of them and no `numeric` value.
   *Note (2026-11-26, the lead), F5 of the owner's session.* `personal_data` reads `c.pii`, which carries no policy, so
   `dsa_kernel.profile` 1.3.0's date rule (M7 §32.8's note of this date: no `DATE_TIME` on a column whose values are all
   ISO dates or plain numbers, unless its name is a birth date's or year's) changes the count under every policy: the
   session's sales table counts 4 columns, not 5 (`order_date` no longer). Under `redacted` that column is named unaliased
   (`DataPolicyFilter` aliases only columns with `pii`); the flagged ones stay `col_<hash>`. A profile made before 1.3.0
   keeps its flags.

3. **§7 amended: the profiler's second output** (UX-5; M7-14's contract, M7.md:2838-2854). When the step declares an
   output of kind `table_preview.json` (a new `ArtifactKind` member, plan/ir.py:123-127, refused by `Collect` as
   `profile.json` is, tools/sandbox_tools.py:113-117), `cell_source` (services/profiler.py:190-197) adds one keyword to the
   fixed call, `preview_out=DSA_OUT / "table_preview.json"`, and the step collects it under that output's name; without
   the output the cell is byte-identical to today's, so every existing memo key holds. `dsa_kernel.profile.profile` then
   writes M7 §32.8's `TablePreviewDoc` from the same frame it profiled: `PREVIEW_HEAD = PREVIEW_TAIL = 10` (the owner's
   answer), the cell rule and the emitted-cell scan of M7 §32.8, `masked` ⊇ the profile's flagged columns ∪ the columns
   with a hit, canonical JSON as the profile is (sorted keys, no spaces). `after` (pure) validates the collected document
   as `TablePreviewDoc` and checks `sha256` and `n_rows` equal to the profile's, `columns` equal to its names and `masked`
   ⊇ its flagged columns; otherwise the attempt ends `error` with the new code `preview_invalid`. Two runs on one input
   give equal preview bytes. **The open point of M7-14** ("whether earlier agent code in the same kernel session can
   influence the fixed cell"): settled by M4a-D3 (M4a.md:29): a session is one step attempt, a fresh session is a fresh
   namespace, and an execute for another session shuts the current one down, so no earlier step's code shares the fixed
   cell's interpreter; in a data card run there is no other step at all. What remains is the residual `profile.json`
   already carries: files an earlier attempt left in the project's `/work`. It is named here and stays with the security
   recheck; it is not new.

4. **The pre-registration fact** (UX-9). `Preregistration` (plan/ir.py:377-390) gains `rows_seen_before_lock:
   tuple[NameStr, ...] = ()`: the sorted names of the run's inputs whose rows the owner viewed before the lock (M7 §32.9's
   `rows_seen_before_lock`, passed as `CompileRequest.rows_seen_before_lock`). The compiler copies it into the confirmatory
   pre-registration it builds (plan/compiler.py:1313-1335) and nowhere else; with the default left out of the digest
   (`exclude_defaults`, plan/canonical.py:175) every stored digest is unchanged. It is a fact about the owner, not an
   analysis choice: `stat.prereg_followed` does not compare it with a result (checks/method.py, a test). **The
   limitation line:** `report.limitations_present` (checks/report.py:364-378) also fails when the plan's
   pre-registration names inputs in `rows_seen_before_lock` and the `## Assumptions and limitations` section lacks, for each,
   a line holding `rows of <input> were viewed before pre-registration` (case-insensitive); its message names the missing
   line, so the writer's retry (`on_fail: retry`, checks/models.py:64) can add it. Exploratory cookbooks have no confirmatory
   block, so they are unaffected.

5. **M4b-D17's header position** (UX-2). With the console configured, the header `#<run tag> · rev <n>[ · <step>]`
   (`gateway/gate_cards.py:108-117`) is the **last** line of a question card, a gate card and their settled, restored and
   hidden edits, not the first; the first line is M7 §32.5's plain sentence. Without the console every card keeps it
   first, as today. `contracts/golden/gate_card.v1.json` is regenerated in the same commit, as M4b-D17 asks.

6. **One migration** for the structured asks: `0071_question_ask.sql` adds `core.questions.ask jsonb` (M7 §32.2, UX-3).
   The event kind of item 4's source, `data.rows_viewed`, is migration 0072 (M7 §32.9, UX-9).

## Revision 31 (accepted 2026-11-26 by the lead; drafted by the architect): the 11-26 session's F1 (T1 json params escalate to T2) and F9 (the chart's checks)


Base: 9aa0d26 (`wt_int10`, read only). Evidence: `tmp/session_1126_findings.md` and DECISIONS L-159 and L-163. Not run: any
test, docker or network. I could not read the live runs (QBYRTP, or the chart run of F9), so where the answer depends on a
run's bytes, the ruling names what to read and who reads it.

---

## F1: how `math.derive_verify` gets its claims when the owner asks to "derive X and verify it"

### What happens today (the cause, in code)

- At T1, params come only from `RunRequest.params` (a pin) and from the owner's answers. `Classification.cookbook_candidates`
  holds `CookbookCandidate(id, score)` and nothing else (plan/selection.py:35-37), and `t1_candidates` returns ids only
  (agents/intake.py:243-247). The classify prompt lists each cookbook's param names and types (`t1_catalogue_block`,
  intake.py:213-222), but no model output is read as a param.
- `claims` is `{type: json, required: true}` (cookbooks/math/derive_verify.md:18). The compile therefore returns
  `NeedsAnswers` for it, and `_item` turns it into a free-text question, "math.derive_verify.claims: a list of 1 to 8 claim
  objects ..." (intake.py:649-664). The owner was asked to type claim JSON, and QBYRTP was cancelled. That is the finding.
- This is CONSENSUS D8 working as written: T1 is "one cookbook step, compiled without the planner LLM". At T1 nobody may
  write a claim. The cookbook promises otherwise: "The crew writes them out from your request at the planning step, and you
  see them before anything runs" (derive_verify.md:20). That promise is true only at T2, where the planner writes params
  and the plan gate shows them.

### Rejected options

- **The classify call fills `claims` at T1.** That makes the intake model a planner at T1, against D8. It is also one more
  model-written input that no gate policy reviews when T1 plans auto-approve.
- **Make `claims` optional and let the analyst write them in the step.** That unlocks what is judged after the gate. The
  cookbook's step 0 lock (derive_verify.md:99-102, review fix 1.1.0 at :72) is the pre-registration analogue for this cookbook. That
  would weaken a guarantee.
- **Keep asking the owner for JSON.** It is a dead end in chat, and it is the finding.

### Ruling (amends M4b section 3.1; Revision 31)

1. **A `json` param is never asked in a T1 params batch.** When a T1 candidate's compile returns `NeedsAnswers` and one of its
   questions has `type == "json"`, intake asks nothing for that candidate. It records `<cookbook>:t1_param_unaskable:<param>`
   in `selection.rationale`, and the T1 loop ends. The classifier's best candidate needs a planner, so intake does not fall
   through to a worse candidate.
2. **Escalation to T2, in the same attempt.** If `T2Support` is configured, and the request is not a pin (a pin must be a T1
   cookbook, M7 section 32.12 ruling 3), intake continues on its existing T2 path in the same attempt:
   - the `RunFile` blob check, then `planner.plan_t2` with `calls = runtime.attempt_calls(..., next_seq=itertools.count(2)
     .__next__)`, exactly as a request classified T2 (intake.py docstring, T2 bullet);
   - the T1 path makes no model call after classify (call_seq 1), so the call order stays a pure function of the replayed
     replies, and a re-drive issues nothing new;
   - the tier UPDATE runs before the first plan call's reservation, so the T2 run caps and the cookbook's
     `budgets.T2: {usd: 0.80}` apply;
   - `Classification.signals` gains `{"escalated": "t1_param_unaskable:math.derive_verify.claims"}` in `run.classified`;
   - the accepted card or the plan gate's card adds the line "Planned (T2): this request needs claims written by the
     planner".

   The planner writes `claims` from the request. The plan gate shows them under the owner's T2 gate policy (D8: auto-approved
   within policy), and the step judges exactly those claims. Nothing escalates silently: the event and the card name it.
3. **Without `T2Support`, or for a pin.** The step fails `error` with
   `t1_param_unaskable: math.derive_verify.claims needs the planner (/plan)`. It is named, and it never falls back.
4. **A json param with a default** (none ships today) is not asked either. The default is used and listed in
   `params_defaulted`, as for any param, because a defaulted param is never asked.
5. **L-159's parked question ("a json param no slot type holds") is answered by the same rule.** A json param is
   request-supplied (a pin's `params`) or planner-written (T2), and never asked in chat. For a recipe of `math.derive_verify`
   (`recipes/math/derivation_check`, parked), M5b 9.2's example-compile rule supplies `claims` from the recipe's example, and
   the recipe pins T2. That recipe stays parked until its own lane. This ruling does not build it.

### Tests (the F1 lane; fail first)

- In a new `tests/agents/test_intake_t1_json.py`, with a fake classify reply whose best candidate is `math.derive_verify`
  and no params:
  - no `QuestionBatch` is opened (the recording fake's `questions` is never called);
  - with a fake planner that writes two claim objects, the run proposes a T2 plan whose gate payload's params hold exactly
    those claims;
  - `run.classified` carries the `escalated` signal;
  - a re-drive over the journal issues no call and gives the same plan digest;
  - without `T2Support`, the step fails `error` with the named message;
  - a pinned request for `math.derive_verify` without `claims` fails with the same message and no compile fallback;
  - a candidate whose only missing param is an `int` (askable) is still asked, as today.
- An existing T1 params test may need its fixture changed only if it asked a json param. Each such test is named at brief
  time and kept to its intent.

**Lens:** reviewer (determinism: call_seq, re-drive, the plan digest; no new model call at T1) and methodologist (the claims
are locked at the gate; nothing judged is written after it).
**Live:** the owner's B1 re-run (the "derive" request) at the next session shows a T2 plan with the claims and a verdict per
claim.

---

## F9: a T1 chart with `limitations_missing`, `method_inputs_missing:chart_choice:params.category_count`, `not_reviewed`, `numbers_untraced:4`

Verdicts: three are expected by contract and correctly named. One is a defect.

1. **`not_reviewed`: expected (by contract).** `viz.chart`'s `plot` step holds `sandbox.exec` (cookbooks/viz/chart.md:106),
   so its `report.md` reaches the results critic only as `[metadata only: report.md]`. M5a Revision 18 ruling 44 (and
   ruling 3) names this case: "Shipped: chart's `plot` and derive_verify's `verify` ... are held outside `local_only`". The
   critic's `unreviewed` result emits `service.degraded {reason: not_reviewed}` (agents/critic.py:790-791), and the publisher
   lists it (artifacts/publisher.py:378-383). That is honest and named, and the gate stays manual. No change. A real review
   of chart prose needs a report the platform renders from `result.json`, which is a later content design and not a fix.
2. **`method_inputs_missing:chart_choice:params.category_count`: expected, given the request.**
   - `category_count` defaults to null (chart.md:46).
   - The path is listed only when a null alone kept a row above the winner from matching (`decisive_nulls`,
     publisher.py:290-302).
   - With `requested_chart` at its default `none` (chart.md:41), rows `pie_many` and `pie_ok` are blocked by a non-null
     cell, so nothing would be listed. So the owner asked for a pie on a comparison or composition question. The
     `pie_many` and `pie_ok` rows (chart_choice.csv) could not be decided, and the winner was `pie_declined`, a sorted
     horizontal bar.
   - The table did the safe thing and the run says why. That is not a defect.
   - **Recommended content change (methodologist to rule in the F9 lane):** `category_count` gains
     `required_if: "params.requested_chart == 'pie'"`. T1 then asks it as an `int` question, which is askable, instead of
     degrading. The blind profile cannot supply it, because `outcome_column` is `x_column` (chart.md:79).
3. **`limitations_missing`: a defect. The acceptance check is looser than the publisher's rule.**
   - The publisher requires a line that is exactly `## Assumptions and limitations` (publisher.py:176). Because the plan has
     a `profiler.profile` step, it also requires a `Unit of analysis:` line in that section (publisher.py:175, :395-404).
   - `viz.limitations_present` accepts any heading level and any letter case (`#{1,6}`, `(?ims)`,
     skills/viz.charts/checks/viz_checks.py:627), and never looks for `Unit of analysis:`.
   - So the check passed, no retry ran, and the publisher named the gap after delivery. The pack's template has the line
     (skills/viz.charts/templates/figure_caption.md:23-25), so the analyst can meet the rule.
   - **Fix (strict direction only):** `viz.limitations_present` fails when the exact level-2 heading is absent, and when its
     section has no `Unit of analysis:` line.
   - **Order:** the F9 lane (wave 33) writes prose messages. The finding codes `limitations_missing` and
     `unit_of_analysis_missing` (redacted-feedback contract R22.1) come with RF-1 (wave 34), after FILTER_V3 is on the base.
   - The pack's version, `viz.chart`'s changelog (1.0.12) and the goldens that change go with the fix. A changed pack fails
     open attempts with `pack_changed`, so the deploy is drained.
4. **`numbers_untraced:4`: the mechanism is expected; whether the four numbers are legitimate is unknown here.**
   - At T1, `report.numbers_traced` is skipped by design (engine/runtime.py:2404-2407, M5b Revision 10 item 7, B-78). The
     publisher's floor removes each untraced number and lists it under the report's final `## Numbers removed` heading
     (artifacts/numbers.py:271-272).
   - The sources are the cells' outputs, the collected JSON artifacts, the plan's params and the request text. `chart_data`
     is a CSV (`dataset.tabular`), not a source (numbers.py, `number_sources`).
   - **The lead reads the four tokens** from the published report on the PC (they are listed there) and sorts each into one
     of three cases:
     - (a) the value is in `result.json` or a cell output but printed another way: a tracer defect, fixed in
       `artifacts/numbers.py` by a reviewed lane;
     - (b) the value is only in `chart_data.csv`: a content defect (the template's line should print `result.json` values
       only), folded into the F9 lane;
     - (c) a number the analyst computed in prose: correct removal, no change.
   - The floor is never loosened to trace model-written text.

**The F9 lane:**
- Owns `skills/viz.charts/checks/viz_checks.py`, `skills/viz.charts/checks/test_viz_checks.py`, `skills/viz.charts/SKILL.md`
  (version line), `cookbooks/viz/chart.md` (the param and the changelog), and the `cookbooks/viz/goldens/*` the change
  touches.
- Tests: the two failing reports of item 3 (heading `### Assumptions and limitations`; no `Unit of analysis:` line) fail
  the check. The template's own rendering passes. A pie request with no `category_count` at T1 opens one `int` question.
- **Lens:** methodologist ship (the narrative says only what the checks enforce) and reviewer (the check matches the
  publisher's rule exactly).

## Revision 32 (2026-11-27, the architect): F1b's gate rulings

Source: the wave 33b rulings on the F1b build (the T2 claims card, L-164), read against Revision 31 F1 and M7 section 32.15.
No ADR is needed: D8 auto-approves "within policy", and a plan whose params the planner wrote as json is outside that policy,
as an SRM or leakage flag gates "at any tier". The change makes the gate stricter and weakens no guarantee.

### 1. Replacement text for Revision 31 F1 Ruling item 2 (F1b.1 and F1b.3)

**Ruling.** Accept F1b.1 (applied): every T2 plan that sets a json param of its cookbook opens a manual gate, whether it
reached T2 by escalation, by `/plan` or by classification.

**Reason.** Pre-registration is locked at the plan gate and what is judged is exactly the planner-written claims, so
auto-approving them would apply the lock to text the owner never saw; the flag depends only on the pinned plan and its
catalogue, so replay keeps the payload sha.

**Contract text.** It replaces, in Revision 31 F1 Ruling item 2, the paragraph "The planner writes `claims` from the request.
The plan gate shows them under the owner's T2 gate policy (D8: auto-approved within policy), and the step judges exactly those
claims. Nothing escalates silently: the event and the card name it." with:

The planner writes `claims` from the request. The plan gate is opened manually (`open_plan_gate(..., manual=True)`, L-164
R2): the owner approves the planner-written claims, which lock at the gate, and the step judges exactly those claims. It is
never auto-approved and has no accepted card. The same holds for every T2 plan that sets a `json` param of its cookbook,
whether it reached T2 by escalation, by `/plan` or by classification. A plan outside D8's "within policy" is gated, as an
SRM or leakage flag is at any tier. `PlanBody.notes` carries "Planned (T2): this request needs claims written by the
planner" only on the escalated route. Both values depend only on the classification and the pinned plan with its
catalogue, so a replay keeps the payload sha. Under `redacted` and `local_only` the Telegram card masks the claims and
says where they are (M7 section 32.15 B.11). Nothing escalates silently: the event and the card name it.

In the same item's bullet list, replace "the accepted card or the plan gate's card adds the line ..." with "the plan gate's
card adds the line ...".

Tests in the tree:
`test_a_direct_t2_plan_with_planner_written_claims_is_gated_manually_without_the_note[plan_command|classified_t2]`.

### 2. Masked claims on the Telegram card (F1b.2)

**Ruling.** Keep them masked; there is no exemption from M7 section 32.15 B.3. The pointer line applies to every masked diff
line, with or without notes. The contract text is `M7.md` section 32.15 row B.11.

**Reason.** Telegram is a cloud surface, and under `local_only` the planner's free text can carry values, so masking fails
closed; the card says where the values are (the console on the PC), so the owner still approves knowingly.

### 3. Still open from the F1b notes (not ruled here)

- `cookbooks/math/derive_verify.md`'s `claims` description and its version bump;
- the audit-replay divergence note for DECISIONS.

Done in the lead's commit 8aed028: the `gate_payload.v1.json` regeneration (the `notes` array), `gate.js` rendering
`body.notes`, and `cards.py`'s hint that replaces the `/task` hint.

**Note (checkpoint C1): golden tier and data policy.** A golden (`cli_cookbook.Golden`) has a `tier` (default: the cookbook's `tier_min`; a lower tier is `golden_invalid`) and may set `data_policy` (default `local_only`). `dsa cookbook test --live` stays T1: a golden whose effective tier is above T1 is `golden_invalid` under `--live`.
