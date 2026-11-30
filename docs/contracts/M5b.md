# M5b frozen contracts: pack checks in the kernel, T2 end to end, Wave 1 content, the bench smoke, recipes, the live table

Frozen before implementation, on `milestone/M0` at a870cc4, by the architect under the owner's delegation to the lead, in the
same commit as `docs/contracts/M5a.md`. Not yet reviewed by the owner or an independent reviewer. Decisions in §0; open items
in §13. **Frozen by the lead at Revision 8 (2026-11-10, DECISIONS L-76)** with M5a; the lead's rulings at the end of M5a.md
bind this file too.

M5b is the second half of M5 (ADR-0010). It codes against M5a §3-§11 and closes M5: its live table (§11) is M5's acceptance,
and IMPLEMENTATION_PLAN M5's exit criteria are checked here (§11, "M5 exit"). Every rule of `M5a.md` "How to read this file" applies.

Sources, beyond M5a's: COOKBOOKS §6.3, §8, §10 (Wave 1); EVALUATION §1-§4, §9; RECIPE_BOOK §1-§3; SPEC §8; PRD FR-1 and the
commands table (`/plan <request>`: force T2); `M4a.md` §7 (`ExecuteRequest`), §12; `M4b.md` §3, §6.2-§6.4, §8, §11, §12,
M4b-D16, D28; SCHEDULE's cut lines for 11-13.

## 0. Decisions in this contract, at a glance

| # | Decision | Section |
|---|---|---|
| M5b-D1 | **What M5b is:** the kernel side of the checks, the T2 wiring in the files M4 builds (intake, `production_deps`, the publisher, the gateway), the eight Wave 1 cookbooks, the bench smoke, recipes, and M5's live table. It starts per package when the M4 package that owns its files has closed (§12) | §1 |
| M5b-D2 | **Pack checks run in a fresh kernel session per attempt**, `<attempt session>:checks`, never in the analyst's own session, so no cell of the attempt can patch, shadow or pre-compute a check (a kernel's state is the agent's). Same image, profile and network as the step (no egress); a fixed bootstrap cell calls `dsa_kernel.checks.run(payload)` and prints one JSON line of `CheckResult`s. Needs an additive amendment to M4a §7's session pattern (§13.1). **Cost, under M4a-D3 as frozen (one live session per container; an execute for another session shuts the current one down):** every check round ends the analyst's session, so a fix round's next `sandbox.exec` starts a fresh namespace (`kernel_seq` 0, a new `out_dir`). Outputs collected before the round are already in the CAS and stay bound; kernel variables and uncollected files are gone. The model gets M4b-D22's "fresh namespace" note, because it is true, but this planned switch appends no `kernel_recreated` degradation and no banner (§3 step 2). Alt: run checks in the analyst's session (cheaper, tamperable); or several sessions per container, which needs the ADR-0008 amendment M4a-D3's Rev names. Rev: drop the suffix | §3 |
| M5b-D3 | **Pack check code is the pinned pack's.** The payload carries each entry's module source read from the plan's pinned content (`Pins`' pack digests, M3a §4.7), sha256-checked at assembly; a mismatch is `StepKindUnavailable("pack_changed:<pack>")`. So a check never runs code the plan did not pin | §3 |
| M5b-D4 | **T2 is reached by classification or `/plan`.** `intake` above T1 runs M5a's `plan_t2` in its own step (M5a-D19); T3 keeps `tier_unavailable:T3` until M8. `/plan <request>` is `/task`'s path with `tier="T2"` (M4b-D16's deferral ends). No `t2_none` question: when no cookbook compiles, the run ends `cancelled`, reason `t2_none`, and the card lists why and suggests `/task` or a rephrase. Alt: a question offering T1. Rev: a question kind | §4, §5 |
| M5b-D5 | **The publisher builds and renders the T2 report.** For a plan whose `critic.grounding` succeeded, the published Markdown is the grounding pass's `<name>_grounded` with the limitations block (M4b §6.4) and a deviations block (§6.2) at its top; it is registered `<name>_published` as today and rendered by M5a §8.3 into `<name>_html` and `<name>_pdf`. When grounding was skipped or degraded (`ungrounded_report`), the publisher keeps M4b's T1 floor (`trace_numbers`) and adds the banner, so a T2 report is never published with fewer guarantees than a T1 one, and never silently | §6 |
| M5b-D6 | **T2 reuses `result_t1_card`** (M4b §8) with a tier line and the M5 banners; no second result card exists to drift | §5 |
| M5b-D7 | **Settings are read once at start.** `serve()` reads M5a §12's timeouts and `gates.auto_approve` from `core.settings` and applies them with `dataclasses.replace` on what `production_deps` returns; `production_deps`' signature stays frozen (M4b §11). A changed setting takes effect at the next start, as every M4 setting | §4 |
| M5b-D8 | **Content follows the cut lines.** The eight Wave 1 cookbooks are authored in SCHEDULE's priority order; `knowledge.vault_answer` ships as `status: draft` (it needs M6's EvidenceBundle and the Noetrix tools, which answer `not_implemented` in M5), so it compiles in its goldens and is never selected | §7 |
| M5b-D9 | **Trap recall for M5's exit is hermetic** (EVALUATION §1 and §9: "hermetic subset on PR"). The subset is **frozen** in §8.3 (the Wave 1 traps of COOKBOOKS §10 less trap 22, M6's): a missing check or a cut cookbook does not shrink it silently; a trap leaves the denominator only with a named reason printed beside it and listed in the close note. A trap counts only when its positive case gives the expected status **and** the verdict class the compiled plan gives that status (`on_fail`, or the compile code), **and** its clean twin gives its own frozen expectation (`pass` for a check row; each row's in `bench/tasks/traps/trap_NN.yaml`), so a check that always fails scores nothing. Recall is reported as k/n with its Wilson 95 % interval; with n < 10 the suite is `diag` (EVALUATION §7) and M5's trap exit is not met | §8.3 |
| M5b-D10 | **Recipe routing is a live check.** RECIPE_BOOK §2 asks CI to classify every `example_request` with fake drivers, which cannot test routing (a fake answers what it is scripted to). Hermetic CI checks everything that is deterministic (format, cookbook stable, tier, slots onto params, the example compiles with its slot values, no dangling recipe); `python -m ds_agents.recipes.check --live` runs the real `intake.classify` and `plan.draft` on each example (live row R1). There is no `POST /api/requests/dry_run` route in this tree (searched); M7 owns it | §9 |

## 1. Scope and build gate (Frozen)

**In M5b:** §3's kernel checks; §4's T2 wiring; §5's commands and cards; §6's publisher; §7's content; §8's bench smoke; §9's
recipes; §10's hermetic rules; §11's live table.

**Not in M5 at all:** T3 and phases (M8); M6's evidence bundle, Noetrix tools and verbatim quote re-check; the Mini App's
tap-to-verify view (M7-5b reads `ReportVerify`); recipe and hook surfaces beyond `/recipes`-free chat use (M7-12; R1 uses
the plain request text); `checks.run` as an agent tool.

**Build gate:** `M5a.md`'s packages each closed before the M5b package that reads them (§12); the M4 package owning each edited
file closed (SCHEDULE rule 6); for M5-2k additionally M4a closed and §13.1's amendment accepted. `substrate_reconciler.py`
stays untouched. `compose.yaml` is not edited by M5 (SCHEDULE rule 4; M7a holds it): every M5 module ships inside the
existing core and ds-py images.

## 2. Database (Frozen)

Range 0055-0059 is reserved for M5b and unused: no M5b table, column or setting is needed (bench and recipe results are files,
§8.4, §9.3).

## 3. Pack checks in the kernel (Frozen; `tools/check_tools.py`, `images/ds-py/dsa_kernel/checks.py`; M5-2k)

```python
# tools/check_tools.py: implements M5a §6.3's KernelChecks
class SandboxChecks:
    def __init__(self, content_root: Path) -> None: ...
    async def run(self, entries: Sequence[tuple[CheckSpec, CheckEntry, LoadedPack]], *, ctx: StepContext,
                  calls: AttemptCalls) -> tuple[CheckResult, ...]: ...
```

1. Assembly: for each entry, the module source `skills/<pack>/checks/<module>.py` under the plan's pinned pack directory; the
   pack's digest must equal its pin (M5b-D3). Bindings are resolved by M5a §6.2; `$artifact.*` values travel as JSON inside
   the payload. **Every `$dataset.<name>` binding, input or output, travels as its registered artifact's sha256** (Revision 3):
   it is listed in the round's `ExecuteRequest.inputs` as `(<name>, <sha256>)` once per distinct `<name>` (Revision 8:
   `ExecuteRequest` refuses repeated names; within one step a name names one registered artifact, so equal names carry
   equal sha256, and two entries reading one name share one staged file), staged into `/data/in` by M4a's `/stage` route
   (hash-checked), and read in the kernel from `DSA_INPUTS[name]`, never from a `/work` path, so a later cell that rewrites a
   collected file under `/work` cannot change what a check reads. Allowed kinds are `dataset.tabular` and `table.parquet`; the
   parser is chosen by the artifact row's media type, which the payload carries: parquet through pyarrow, CSV through
   `pandas.read_csv`, with the media-type strings M4b's ingest and collect paths record for those two formats; any other kind
   or media type is `error`, and never pickle or joblib. M5-2k names the exact staging and collect calls and the media-type
   strings once M4-5 has landed (§13.2).
   **The payload itself is a CAS blob**: `jcs(payload)` is put in the CAS and listed in `inputs` as `("dsa_checks_payload",
   <sha256>)` (a reserved name: a `$dataset` binding of that name is `error`), so its size is bounded by M4a's input limits, not by `ExecuteRequest.code`'s 100,000 characters (per-row
   `train_keys` of 5,000 short ids already reach that cap). A payload above `CHECKS_PAYLOAD_MAX_BYTES = 67_108_864` is not
   sent: every check of the round is `error` (`checks_payload_too_large`).
2. **One durable call per check round, named `checks.kernel`** (kind `sandbox`, not `sandbox.exec`, so M4b's `build_notebook`,
   `dsa replay --audit --cells` and M5a's `repro.seeded`, which select calls named `sandbox.exec`, never see it), made by
   `calls.sandbox("checks.kernel", ExecuteRequest(session=f"{ctx.run.run_id}:{ctx.step.id}:{ctx.attempt}:checks",
   code=CHECKS_BOOTSTRAP, inputs=…, mask_pii=<data_policy != "local_only">, show=show_limits(data_policy), timeout_s=min(86400,
   CHECK_WALL_S × len(entries) + 30), seed=<the step seed, M1 §2.5>, …), thunk, hooks)` (Revision 5) at
   the attempt's next call_seq, so a crash replays the journaled response and never re-runs the checks. `CHECKS_BOOTSTRAP` is
   the constant `"import dsa_kernel.checks as _c; _c.run_input('dsa_checks_payload')"`, so no value is ever spliced into code.
   **Kernel:** the round uses the attempt's last ready `sandbox.kernel` result (M4b-D27); with none, it first makes one
   `sandbox.kernel` call as M4-5's tool does. A `404` or `refused` from either call, and a `timeout`, `oom` or `lost` response
   from the execute (M4a Revision 9), makes every check of the round `error` (`checks_kernel_unavailable`), with no OOM
   profile step-up (Revision 5). **Hooks:** M4-5's `sandbox.exec` hooks, so the round reserves and commits the step's
   `sandbox_cpu_s` like any execute. They append no `kernel_recreated` for the `:checks` session, and M4-5's `sandbox.exec`
   hook appends none for the analyst's first execute after a check round (M5b-D2; the one-condition edit in
   `tools/sandbox_tools.py` is M5-2k's).
3. `dsa_kernel.checks.run_input(name)` (pure Python in the image, numpy/scipy/pandas available): reads the payload from
   `DSA_INPUTS[name]`, writes each module to a fresh temporary package, imports it, calls `<function>(**bound, **args)` per
   entry with a per-check wall limit (`CHECK_WALL_S = 120`), wraps an exception as status `error` with the exception's type
   name as the message (never its text, which may hold data), validates each return as `CheckResult`, writes the full results
   to `DSA_OUT / "checks.json"` (collected into the CAS through M4a's collect path, raw as every collected output), and
   prints exactly one line `DSA_CHECKS <json>` holding per check only `check_id` and `status`, plus the file's sha256. Those
   are identifiers and hex, so `mask_pii`'s masking of stream text leaves the line intact, and no `message` or `details`
   passes through stdout, sandboxd or the journal (M4a-D10).
4. The orchestrator parses that line from the journaled response, reads `checks.json` from the CAS by its sha256, and checks
   that its ids and statuses equal the line's; a missing or invalid line, a missing blob, or a mismatch makes every check of the
   round `error` (`checks_output_invalid`). Nothing else of the output is read, and it never enters a prompt (the filtered
   `message` does, M5a §7.3).

`dsa cookbook test` (M4-7c's `cli_cookbook.py`) gains `expect.checks` in goldens (COOKBOOKS §8.1): with `--live` it runs them
through `SandboxChecks` against a dev kernel; hermetically it calls each pack function in a **child process** (the
`.[dev,checks]` venv's Python with `-I`, started with a minimal environment: `PATH`, `SYSTEMROOT` and `TEMP`/`TMP` only, no
inherited variable matching `redact.SECRET_NAME`) on the golden's fixture data, because any CLI that imports
`ds_agents.config` has loaded `.env` into its own environment (`config.py`'s `load_dotenv`). `bench.smoke --hermetic` (§8.3)
calls pack functions the same way. The hermetic path is a test convenience and never what production runs.

## 4. T2 wiring (Frozen; `agents/intake.py`, `engine/orchestrator.py`; M5-11)

- **intake.py:** after classification, tier T2 (classified, or forced by `/plan`) calls `plan_t2(...)` (M5a §10.2) in the
  intake attempt; `proposed` → the finish appends `plan.revision_proposed` and calls `open_plan_gate(conn, run_id, plan,
  tier="T2", parent=<revision 1>, review=outcome.review)`; `none` → the run is cancelled with reason `t2_none` and
  `t2_none_card` (§5); `cancelled` → as T1's. T3 stays `tier_unavailable:T3`. The T2 `PolicyContext.gate_policy` is
  `GatePolicy` built from `gates.auto_approve` (M5a §12). The T1 path is unchanged.
- **The recorded policy (Revision 5).** Only `plan_t2`'s first compile reads `deps.gate_policy`. Every later compile of the
  same run uses the policy the run already recorded, because `PlanRevision.policy` is in the digest and settings can change:
  `plan_reviser.revise` and M5a §10.5's `repair` pass `parent.policy`, and `dsa replay --audit` (M4-7r's `_audit`) re-drives
  a T2 intake attempt with `gate_policy` = the `policy` of the revision that attempt proposed (its `plan.revision_proposed`),
  so a replay reproduces the digest whatever `core.settings` holds now. A T2 intake attempt that proposed no revision
  (`none`, `cancelled`) recorded no digest that holds a policy; it is re-driven with `gate_policy` read from `core.settings`
  as `serve()` reads it (a missing key is the same explicit failure), never with the T1 default.
- **`production_deps`** (signature unchanged) additionally sets `checks=CheckRunner(catalogue, kernel=SandboxChecks(root))`,
  `critic=ResultsCritic(...)`, `grounding=GroundingPass(...)`, `method_select=<select_method bound to method_choice.timeout_s>`,
  and calls `reporter.register()`. `production_deps` returns `RuntimeDeps` and cannot set the Worker's replanner, so
  `orchestrator.serve()` builds `Worker(..., replanner=PlanReplanner(context=…, load_parent=…))` (M5a §10.5; Revision 7:
  `serve()` builds the Worker today, `orchestrator.py`, and `cli_serve.py` only calls `serve(config)`).
- **`serve()`** (M5b-D7; in `orchestrator.py`'s `serve()`/`_default_program`, where `questions.timeout_s` is read today): reads `method_choice.timeout_s`, `deviation.timeout_s`, `check_gate.timeout_s` and
  `gates.auto_approve` once and applies them with `dataclasses.replace`; a missing key is an explicit start failure naming
  it (the migration seeds them). The targets: `check_gate_timeout_s` and `deviation_timeout_s` (M5a §7.1's `RuntimeDeps`
  fields); `method_select` rebound to `select_method` with `timeout_s=<method_choice.timeout_s>`; `gate_policy =
  GatePolicy(...)` with the key map `max_usd` → `auto_approve_max_usd`, `max_level` → `auto_approve_max_level`,
  `confirmatory` → `auto_approve_confirmatory`, `report_auto_window_s` → `report_auto_window_s` (an unknown key is a start
  failure). Intake's T2 branch reads `gate_policy` from the deps it is given.

## 5. Commands and cards (Frozen; `gateway/handlers.py`, `gateway/cards.py`, `gateway/gate_cards.py`; M5-12)

- **`/plan <request>`**: `/task`'s path with `StartRun(text=…, tier="T2", reply_to=…)`; listed in `COMMANDS` and the guide.
  A document whose caption starts with `/plan ` records `Ingest(..., caption=<the rest>, tier="T2")`, and the ingest handler
  passes `tier` to `create_run` as `start_run` does (Revision 5; `Ingest.tier` is M5-12's M4b amendment, §12; a payload
  without it validates and hashes as before).
- **Under `local_only`** (Revision 5) the check-gate findings and the in-step deviation reason arrive withheld from the
  payload (M5a §7.3 item 2, §7.5), so the cards print them as stored; no card code reads `data_policy` for them. The
  in-step deviation's `proposed` and `locked` stay in the payload; when `DeviationBody.proposed_withheld` (or
  `locked_withheld`) is true the card prints `proposed withheld: data_policy local_only` (or `locked withheld: data_policy
  local_only`) in its place, reading the flags only (that branch ships with the flags in M5a's W0c-g, Revision 8; M5-12
  builds the rest of this section); a scheduler `*` gate's diff lines arrive with each side withheld or
  shown by M5a §7.5's `shown_under_local_only` (`alpha: 0.05 -> 0.1`, `cv_scheme: withheld -> withheld`; M5a §10.3)
  (Revision 6, the lead's ruling (7); Revision 7). The gate's `title` and `prompt` are M5a §7.3 and §7.5's fixed texts.
- **Plan gate card** (`PlanBody`): adds, for a plan with a pre-registration, a block `Pre-registration` with the hypotheses,
  primary metric, α, multiplicity, stop rule and `confirmatory`, and the line `Locks when you approve` or `Locks after
  <lock step>`; the critic line `Plan review: <critic_status>` with the first three findings; an `unreviewed` review shows the
  banner text and no auto line.
- **Method-choice card** (`ChoiceBody`): one button per option (label, `why_not` under each), `Use default (<option>)`, and
  `Stop`; the line `If you do not answer by <deadline>, <default> is used and flagged`. `Use default` sends `choose` with
  `option = ChoiceBody.default_option` (recorded `decided_by` owner): `choose_default` is a `default_action`, not an action
  `GateDecisionCommand` accepts (`payloads.py`).
- **Deviation card** (`DeviationBody`): the field (or the diff lines for `*`), the locked and proposed values (the
  withheld line for a side whose flag is true), the reason;
  buttons `Acknowledge deviation` and `Keep the plan` (approve, reject).
- **Check-gate card** (`ReviewBody.findings`): the findings; buttons `Continue anyway` and `Stop this step` (approve, reject);
  continuing is recorded as `check_overridden`.
- **Report gate card** (`ReportBody`): M3b's card plus the `report_prompt` line (M5a §10.4); sent only when the gate has no
  timeout (an auto window of 0 expires before any card would help; the expiry is in the run's events and the result card).
  Whether a card is enqueued is decided in `gates.open_gate` (M5a §10.4, M5-6); M5-12 builds only its text.
- **`t2_none_card`**: `No workflow fits this request yet`, the first three rejections as `<cookbook>: <reason>`, and the
  suggestions `/task <request>` and rephrasing.
- **`result_t1_card` at T2**: the tier line `T2 workflow`, and banners for `unreviewed_plan`, `not_reviewed`,
  `critic_same_family`, `check_overridden`, `ungrounded_report`, `pdf_unavailable`, `timeout_default:<choice>`,
  `method_replanned:<choice>` (each `MethodChoice` of the run's current plan with `decided_by="replan"`, read from the plan,
  so a method switched after a failed acceptance is never silent; Revision 3), `deviations:<n>`, and `injection_suspect:<n>`
  (the run's `security.injection_suspect` event count, when above 0; Revision 5), each with its fixed text in `cards.py`.
- Goldens: `contracts/golden/cards_m5.v1.json` (each card's text and buttons for a fixed payload).

## 6. The T2 publisher (Frozen; `artifacts/publisher.py`; M5-11)

### 6.1 Which text

For each `report.md` deliverable `<name>` of a run whose plan has `critic.grounding`: when that step succeeded and output
`<name>_grounded` exists, the base text is its bytes; otherwise the base text is M4b §6.3's `trace_numbers` output and the
degradation `ungrounded_report` is added (it is also the step's `degrade:` name, M3a §4.5). **After every block of §6.2 is
added** (Revision 3: the blocks quote check messages and deviation values, which the grounding pass never saw), the whole
published Markdown, grounded or not, has every URL destination that is not a figure ref or `#claim-<id>` removed, by the same
pure function as M5a §6.5 rule 1 (`checks.claims.strip_urls`, M5-2), so no published Markdown carries a fetchable URL. Plans
without `critic.grounding` (T1) are unchanged.

### 6.2 Which blocks

On top of the base text, in this order: M4b §6.4's limitations block; then a block `## Checks overridden, warned or skipped`,
one line per `overridden` or `warned` outcome of the run's `checks` artifacts, `- <step>: <check_id> (<status>): <stored
filtered message> [check:<result_sha256[:12]>]`, and one line per `not_applicable` outcome, `- <step>: <check_id> (skipped):
not applicable (skip_when)`, or the single line `None.` (so "Continue anyway" on a failed SRM, and a skipped floor check, are
always in the published report, never only on the card); then, for a plan with a pre-registration, a block

```markdown
## Deviations from the pre-registration
- <field>: <locked json> -> <proposed json> (acknowledged by <owner:id>, <timestamp>, gate <gate_id>)
```

Lines, in event order (Revision 3):
- an **in-step** `plan.deviation` (field not `*`) is printed only when its gate's `{S}:{attempt}` is the attempt of step `S`
  whose outputs the run used (its last succeeded attempt); a deviation approved on an attempt that later failed is not
  printed, since the published analysis did not use it;
- a **scheduler** `*` event prints every line of `state.prereg_diff(<the run's first locked pre-registration>, <the
  pre-registration of the first revision at or after the event's revision that holds no `$steps.` string>, limit=None)`
  (M5a §10.3: the lock revision in the lock-step case, whose values are the ones the owner acknowledged; the event's own
  revision in the no-`$steps` case; Revision 4), recomputed, never the event's 500-character `reason`;
- no line prints a deviation's `reason`: it is text the analyst wrote, and it stays on the card (M5a §7.5).
The single line `None.` is printed for a confirmatory plan with no printed line.

**Resolved ties in the limitations block (Revision 5; amends M4b §6.4's method reasons at T2 and T3).** A `MethodChoice`
with `tie` true and `chosen` set (M5a §9.1's `resolved`) is treated as a non-tie choice whose `out.test` is `chosen` and
whose `out.fallback` is `none`: no `method_tie:<choice_id>`; `method_not_run:<choice_id>` when `method_used` is `none`;
`method_deviation:<choice_id>` when `method_used` is anything other than `chosen` or `none`, or is missing; nothing when it
equals `chosen`. `timeout_default:<choice_id>` (§5) is added as before. A tie with `chosen` None keeps M4b's rule. Every value in these two blocks is quoted from
a platform record (a check result in the CAS, an owner-acknowledged event) that the line names, so it traces to that record;
`report.numbers_traced` does not run over them. The block is built from records only the publisher reads, so a reporter cannot
omit it.

### 6.3 Renders

`render.to_html(published_md, verify=<the grounding pass's <name>_verify, None in the ungrounded fallback>, figures=<published
figure paths>, banners=<the reasons M4b §6.4 puts in report.md, every `service: publisher` reason excluded, plus each
`method_replanned:<choice>`>)` and `render.to_pdf(html, figures=<figure bytes keyed by the same published paths>)`, registered as `<name>_html` (`report.html`) and `<name>_pdf`
(`report.pdf`) at the producer's binding, written as `<step_id>/<name>.html` and `.pdf` under M4b §6.2's folder, listed in
`manifest.json`. When M5-5's determinism test was not green at close, `to_pdf` is not called and `pdf_unavailable` is added.
Both are pure, so a publish retry rebuilds the same bytes (M4b-D11).

## 7. Wave 1 content (Frozen; `cookbooks/**`, `skills/**`, `bench/generators/**`, `bench/tasks/traps/**`; M5-7)

Authored with the `cookbook-factory` workflow, in this order (SCHEDULE's cut lines): `eda.profile`, `stats.ab_test`,
`ml.tabular_classification`, `report.analysis_or_slides`, `ts.forecast_univariate`, `knowledge.vault_answer` (draft,
M5b-D8), `data.ingest_files`, `db.erd_normalized`. Each ships only with the methodologist's verdict **ship**; a cookbook cut
at 11-13 is listed in the close note and moves to M9a.

Rules every Wave 1 cookbook and pack meets (checked by M3a's loader, M5a's compiler and §10's tests):
- Tool grants use declared names only: `sandbox.exec` (never `sandbox.exec.py`), `ask_owner` (never `owner.ask`); no
  `method.select` or `method.choose` grant (a method comes from a table or `select_method`, M5a-D12); no undeclared tool
  (`mlflow.log` included, unless the registry declares it). The shipped exemplars (`stats.ab_test`, its packs) are fixed in
  place.
- Every acceptance entry of `stat.srm` and `leak.*` is `on_fail: gate` (C012, M5a-D7).
- **The floor is present:** every stable cookbook whose params include `arm_column` has a `stat.srm` acceptance entry, and
  every step with an output named `split_spec` has `leak.split_disjoint` and `leak.temporal_split` entries, plus
  `schema.scheme_matches_choice` (`args: {output: split_spec, choice: $steps.cv_select.cv_choice}`, `on_fail: gate`; the record by reference, the lead 2026-11-26 on b6's review: a bare `cv_choice` is not a platform record and errors on every run) when it reads a `cv_choice`
  (M5a §6.4). A floor check's `skip_when` reads `args` and `artifact.profile` only (M5a §6.2); the shipped
  `leak.temporal_split` becomes `args.time_column is null and artifact.profile.time_index.present == false`, and every step
  that has it or `leak.split_disjoint` takes the `profiler.profile` output as an input named `profile` (Revision 4).
- **Duplicate rows across the split (Revision 3):** `leak.split_disjoint`'s entry binds `rows: $dataset.dataset` and
  `holdout_keys: $dataset.holdout_keys` (both staged CAS bytes, §3) instead of the agent-written `split_spec` keys, plus
  `profile: $artifact.profile` (the platform-built profile input, M5a §6.2's rule; Revision 4), and, on a step that has the
  input, `cv_choice: $artifact.cv_choice` (a `tables.evaluate` output, platform-built; a binding, not a `skip_when`;
  Revision 5; it resolves only from an input a `tables.evaluate` tool step produced, else to null, so entity mode runs, M5a
  §6.2, Revision 6). It always runs in content
  mode: `holdout_keys`' single column names the row key, every row's content is hashed as sha256 of the `jcs` of its values in
  column order, the row-key column excluded and the target included. **Cell canonicalisation** (Revisions 4 and 5), tested in
  this order (a `datetime.datetime` is a `datetime.date`, so it is tested first): NaN, NaT, None, `pandas.NA` (the missing
  value of nullable dtypes; Revision 6) and a NaN `Decimal` → null;
  `bool`/`numpy.bool_` → a JSON bool; a datetime (`datetime.datetime`, `pandas.Timestamp`, `numpy.datetime64`) → ISO 8601 in
  UTC with `Z` (a naive one is read as UTC); `datetime.date` → `YYYY-MM-DD`; `datetime.time` → its `isoformat()`
  (`HH:MM:SS[.ffffff]`); `timedelta`/`pandas.Timedelta`/`numpy.timedelta64` → integer nanoseconds; `decimal.Decimal` →
  `str(d.normalize())` (exact; a float would round); `bytes` → `"b64:"` + standard base64; ±infinity → the strings
  `"Infinity"` and `"-Infinity"`; other numpy scalars → Python numbers; then `jcs`; any other value is `error`
  (`unhashable_cell:<column>`). **Row key:** when the dataset has no key column, `holdout_keys` holds 0-based row positions
  in a column named `_row`, and content mode reads rows by position. **Low entropy is decided from per-column cardinality,
  which copies cannot raise** (Revision 5; the distinct-content share `dist` of Revision 4 falls as copies grow, about
  1/(1+s) for a duplicate share s, so a large leak was downgraded): `log_support = Σ_c H2(c)` with the collision entropy
  `H2(c) = −ln Σ_v p̂_c(v)²` over the hashed columns (row key excluded, target included, null counted as a value; Revision 6,
  replacing Revision 5's `ln n_unique(c)`, which assumed each column uniform and failed clean zero-inflated and Likert
  tables). For a random split the expected number of shared contents is n_h·n_r·Σ_x p(x)², which for independent columns
  is n_h·n_r·exp(−Σ_c H2(c)). `H2(c) <= ln n_unique(c)`, so copies still cannot raise it above Revision 5's bound. When
  `log_support >= CONTENT_FAIL_FACTOR·ln(n_rows)`, with `CONTENT_FAIL_FACTOR = 2` (fewer than about 0.25 natural
  collisions expected), any content in both the holdout and the rest is `fail`; otherwise a shared content is `warn` with
  the shared share and `log_support` in `details`. The formula is frozen. `CONTENT_FAIL_FACTOR` is the named constant the
  lead's ruling (9) gives the methodologist at M5-7: confirmed or changed at review, with the pack goldens below as the
  acceptance. Residual: positively dependent columns (several zero-inflated columns that are zero together) make the
  independence product overestimate the support, so such a table can still `fail` when clean; and a table with fewer than
  about two high-cardinality columns (a column's plug-in H2 is at most ln n_rows) gives `warn`, not `fail`, on planted
  copies (Revision 7; Revision 5 stated this only in its narrative). There is no
  `CONTENT_MIN_DISTINCT`. **Entity mode** runs as well when there is an entity key, `args.key`, else `profile.groups.column`
  when `profile.groups.present` (Revision 4: a null `group_column` must not skip entity mode on detected groups), **unless**
  `cv_choice.selected.holdout` is `last_time_block` or `last_time_block_per_entity`, where every entity is meant to appear on
  both sides and `leak.temporal_split` checks the cut (Revision 5): the key values of the holdout and the rest are disjoint,
  else `fail`. The check's status is the worse of the two modes (`fail` > `warn` > `pass`). Pack tests: 5 %, 12 % and 30 % of
  2,000 continuous rows (3 features and a binary target) duplicated under new ids each fail, the same data without duplicates
  passes; 2,000 continuous rows with one NaN cell and no duplicates pass; (Revision 6) with a row-random 20 % holdout and no planted
copies, 3 zero-inflated columns (90 % zeros, else lognormal rounded to 0.01) plus a binary target at n = 2,000, and 6 Likert
items with p = (.02, .03, .10, .35, .50) plus a binary target at n = 150, give `warn` or `pass` and never `fail` on each of
20 seeds; (Revision 7) one continuous column (normal, rounded to 6 decimals) plus 3 uniform categoricals (30, 3 and 2
levels) plus a binary target, n = 2,000, 5 % planted copies, gives `warn` (the narrow-table residual, pinned so a change of
the rule or `CONTENT_FAIL_FACTOR` shows in the diff); an `Int64` column with one `pandas.NA` and no duplicates passes; 3 binary features and a binary target, n = 10,000, no
  planted duplicates (support 16) give `warn`; repeated `customer_id` with `group_column` null and a row-random holdout fails,
  a group-disjoint holdout passes; a parquet fixture with a `date32` and a decimal column and no duplicates passes, and with
  5 % copies fails; a panel golden (200 `customer_id` × 10 monthly rows, `group_column` and `time_column` null, so cv_choice
  `panel_time`, the last two months of a common calendar held out) passes both floor checks.
- **Temporal split over staged rows (Revision 4):** `leak.temporal_split`'s entry binds `rows: $dataset.dataset`,
  `holdout_keys: $dataset.holdout_keys`, `profile: $artifact.profile` and `embargo: $args.embargo`, never `split_spec`'s
  times. The time column is `args.time_column`, else `profile.time_index.column`; the holdout's and the rest's times are read
  from the staged rows, and the check fails unless max(rest) + embargo < min(holdout). **Edge rules (Revision 5; they replace
  the shipped `check_no_temporal_leakage` semantics, which M5-7 rewrites):** a null embargo is 0; a `duration` embargo is
  parsed by `pandas.Timedelta` and is valid only for a datetime time column, a numeric time column takes a numeric embargo,
  and any other combination is `error` (`embargo_unit_mismatch`; no Wave 1 param is numeric, since `forecast_horizon` is a
  `duration`, so a numeric time column runs with embargo 0 or a non-null horizon gives this error; Revision 6); when
  neither `args.time_column` nor `profile.time_index.column` names a column (no profile, or one whose `time_index` is
  None), the check is `error` (`no_time_column`), which gates as the floor requires (Revision 6); the time column is
  converted by `pandas.to_datetime(utc=True)`, and is a datetime column for the embargo rule, when its dtype is
  datetime64 (any timezone), when every non-null value is a `datetime.date` or `datetime.datetime` object (pyarrow's
  `to_pandas` gives a parquet `date32` column as objects by default, `date_as_object=True`), or when it is a string column
  whose every non-null value fully matches §7.1's ISO pattern; a naive value is read as UTC; a numeric column is numeric;
  any other column is `error` (`unparseable_time`; Revisions 6 and 7, matching §7.1's three detection branches); rows whose time is null are left out of max and
  min, counted in `details.n_null_time`, and make the status at least `warn` (their order cannot be checked); `fail` exactly
  when max(rest) + embargo ≥ min(holdout), so a shared boundary timestamp fails (the shipped code's `warn` goes). Fold-level
  times stay a `split_spec` claim, checked by no floor check (a residual the results critic sees). Pack tests: time-indexed
  data with a row-random `holdout_keys` and a `split_spec` listing increasing, non-overlapping times fails; a last-block
  holdout passes; 5,000 daily rows with 1 % null times at random and a last-block holdout with `forecast_horizon` null give
  `warn`, never `error`; equal boundary times fail; gap equal to the embargo fails; a `"7D"` embargo on a numeric time
  column is `error` (`embargo_unit_mismatch`); the §7 panel golden passes, and the same data with a row-random holdout fails;
  (Revision 7) a parquet file with a `date32` column `event_date` (365 daily values, 5 rows a day), `time_column` and
  `forecast_horizon` null, and the holdout every row with `event_date >= 2024-11-01` passes, read through the round's own
  parquet path, and its twin with a row-random holdout fails.
- **Concrete split schemes (Revision 4):** `split_spec.v1.schema.json`'s `scheme` enum drops the two compound names
  (`stratified_kfold_if_classification_else_kfold`, `repeated_stratified_or_plain_kfold`) and gains `repeated_stratified_kfold`
  and `repeated_kfold`, so the split writes the scheme it ran; M5a §6.4's `schema.scheme_matches_choice` maps each compound
  table value to one concrete scheme. `cv_scheme.csv`'s `out.scheme` column is unchanged (its `panel_time` holdout changes,
  below; Revision 5).
- **No undeclared tool step (Revision 3):** `ts.forecast_univariate`'s `backtest_design` (`ts.backtest_spec`) and `select`
  (`ts.select_by_backtest`) name tools the registry does not declare (checked: `declaration()` returns None for both), so
  V020 refuses the cookbook. M5-7 rewrites both as analyst `agent_task` steps (desk `time_series`, grants `sandbox.exec` and
  `artifact.write`) with the same outputs and acceptance entries (`fc.beats_seasonal_naive` stays on `select`).
- **Pre-registration echo:** every confirmatory analyst step's golden `result.json` carries the `prereg` member, equal to
  M5a §6.4's `prereg_projection` of the golden's locked values, and its `expect.checks` asserts `stat.prereg_followed: pass`.
- **Decision tables:** `test_selector.csv`'s `bin2_sparse` row gets an `out.fallback` its own `why_not` does not reject
  (`none` unless the methodologist names a test), and the methodologist checks every row's fallback the same way (M5a §9.1).
  `cv_scheme.csv`'s `panel_time` row changes `out.holdout` from `last_time_block_per_entity` to `last_time_block` (one common
  calendar cut), so the global `leak.temporal_split` rule holds on clean panel data and cross-entity calendar leakage (common
  shocks) is excluded too (Revision 5; the row's sources already cite Roberts et al. 2017 on blocking; the methodologist
  confirms the row at review).
- Every `checks.yaml` validates as `CheckEntry` (M5a §6.2); `skip_when` has no `$`.
- **SRM allocation:** `counts` arrives as a mapping in `jcs` (sorted) key order, so a positional `planned_ratios` list cannot be
  matched to arms. `srm_check` returns `error` (`ratios_need_arm_names`) when `counts` is a mapping and `expected_ratios` is a
  list whose entries are not all equal; equal allocation (null, or equal entries) is unchanged. A mapping-typed param for
  unequal allocation is §13 item 9. Pack test: arms `{treatment: 3000, control: 7000}` with `[0.3, 0.7]` gives `error`, never a
  false SRM fail; equal arms with `null` pass (the twin).
- **Truth tolerances are not seed-dependent:** a golden's truth tolerance is at least 3 × the generator's analytic standard
  error at its params (the generator exposes `truth.se`), or the golden compares with the oracle estimate on the same sample
  within `1e-9`. `ci_covers_truth` is asserted in the generator's oracle test over at least 200 seeds (coverage inside the
  binomial 99 % band around the nominal level), never on one seed. (COOKBOOKS §8.1's ab golden, tolerance 0.0015 against an SE
  of about 0.0018 at n = 24 000 per arm, would fail on about 42 % of seeds.)
- `ab.v1.md` gains `blocking_dimensions: [1, 2]` and its **Output contract** paragraph is rewritten to `JudgeReply`'s shape
  (M5a §11.1); every decision table golden carries `expect.default_option` (M5a §9.3).
- Every report-producing step's acceptance includes `report.numbers_traced`, `report.citations_resolve` and
  `report.limitations_present`; a confirmatory cookbook's includes `report.prereg_adherence`.
- Every rubric parses (M5a §11.1).
- Generators (`bench/generators/<name>.py`, EVALUATION §3): pure, seeded, `(datasets, truth, notes)`, each with its oracle
  test (`bench/generators/tests/`). Wave 1 needs `ab_conversion`, `ab_continuous`, `tabular_signal`, `timeseries_sarima`,
  `erd_requirements`.
- Trap tasks: `bench/tasks/traps/trap_<nn>.yaml` (EVALUATION §2's format, `suite: traps`) for every trap of §8.3's subset,
  each with the frozen scoring data `positive: {status, class}`, `twin: {status, class} | null` and `plant: params | profile |
  cookbook_patch` (§8.3).

### 7.1 ML profile fields (Frozen; M5-7p; Revision 3)

M4b §7 and §13 item 9 say the ML profile paths arrive in M5 as additive `DataProfile` fields. No M5 package owned them, so
`ml.tabular_classification`'s `cv_select` and `family_select` inputs could not resolve. M5-7p adds, each defaulted:

```python
class TargetProfile(Frozen):
    column: NameStr
    type: Literal["binary", "multiclass", "continuous"]
    class_min_share: UnitFloat | None                   # None for a continuous target
class PresenceProfile(Frozen):
    present: bool
    column: NameStr | None                              # the param's column, or the detected one; None when absent
class DataProfile(Frozen):                              # additions only
    n_features: NonNegInt | None = None                 # columns other than the target, time and group columns
    target: TargetProfile | None = None                 # only when the profiler step's args name a target
    time_index: PresenceProfile | None = None
    groups: PresenceProfile | None = None
    categoricals: dict[Literal["high_cardinality"], bool] | None = None
    text: dict[Literal["count"], NonNegInt] | None = None
```

`ProfileArgs` (M4b §7, `extra="forbid"`) gains `target`, `time_column` and `group_column`, each `ColumnName | None = None`,
because the shipped ML profile step passes all three (Revision 6).

**The `none` layout (Revision 7; an additive amendment of M4b §7's layout rule, M5-7p).** The shipped ML profile step
passes no `outcome_column`, `arm_column` or `value_columns` (`cookbooks/ml/tabular_classification.md`), and M4b §7's
"exactly one layout is given … anything else raises `profile_args`" would end it `error`. A profile step whose args give
none of `outcome_column`, `arm_column`, `value_columns`, `unit_column` and `declared_outcome_type` (each absent or null)
and no `paired: true` is the `none` layout: it yields `outcome: null, arms: null` (both already `| None`, M4b §7), with the
fields above. Every other combination keeps M4b's `profile_args` errors.

**Detection runs when the param is null** (traps 5 and 7 need it): `time_index` is the `time_column` param's column, else
the first column in file order whose dtype is datetime64 (any timezone), or whose non-null values are all `datetime.date`
or `datetime.datetime` objects, or whose dtype is string/object and every non-null value fully matches
`^\d{4}-\d{2}-\d{2}([T ]\d{2}:\d{2}(:\d{2}(\.\d{1,9})?)?(Z|[+-]\d{2}:?\d{2})?)?$`, with at least 2 distinct values. A
numeric column is never a detected time index, and neither `pandas.to_datetime` nor `date.fromisoformat` decides detection
(Revision 6: the first parses integers as epoch nanoseconds with no NaT, the second accepts `20240101` and `2024-W05`;
both run in this venv); `groups` is the `group_column` param's column, else the first column in file order whose name fully matches
`^(?:id|.*_id|.*_key)$`, that is not the target, and whose distinct count is at least 2 and at most
`GROUP_DETECT_MAX_SHARE = 0.9` × `n_rows`. A detected column is named on the plan card as detected. The thresholds of
`categoricals` and `text` are named constants that M5-7p's methodologist review sets. **`target` and `outcome_blind`
(Revision 6).** The `target` fields are a pooled (marginal) outcome statistic. M4b-D18 allows those ("Arm sizes and
pooled-outcome statistics are allowed"), and `OutcomeProfile.min_expected_count` already is one under `outcome_blind:
Literal[True]`. M4b §7 also announces these paths as "additive fields". So `target` is a defaulted additive field,
`outcome_blind` stays `Literal[True]`, and no M4b type changes, which is the binding part of the lead's ruling (9).
Revision 3's premise that `target` needs `outcome_blind` widened was wrong and is withdrawn. The ruling's "separate
platform-built artifact" rested on that premise and has no name, kind, schema or binding, so the lead confirms this reading
at freeze (§13 item 11). If the lead keeps the separate artifact instead, its shape is: output `target_profile` (kind
`profile.json`, schema `target_profile.v1.json` `{column, type, class_min_share}`) as a second output of the
`profiler.profile` step (M5-7p), with `cv_select`'s and `family_select`'s `target` inputs rebound to that output (M5-7;
whether a `tables.evaluate` input may read a `$steps.` path at run time is not verified here), and `DataProfile.target`
dropped from the block above. Goldens: a time-indexed fixture with `time_column` null gives `time_index {present: true,
column: event_time}`; a repeated-id fixture with `group_column` null gives `groups {present: true, column: customer_id}`;
a fixture with neither gives both `present: false`; (Revision 6) a table with an int64 `income` column, a string `order_ref`
of 8-digit codes, no date column and `time_column` null gives `time_index {present: false}`.

**The profile filter (Revision 6; M5-7p, after M5-F and M4-5a closed).** Under `redacted`, `profiler.profile`'s rule
(`policy/data_policy.py` `_profile_json`) gives `target.column`, `time_index.column` and `groups.column` the same
`col_<sha256(name)[:8]>` alias as `columns` when the name is `pii`-flagged; today it aliases only `columns`, `outcome` and
`arms`. A profile carrying the new fields must validate there (M4-5a replaces the mirror with M4b's `DataProfile`, M4a
Revision 9), never `[withheld: not_a_profile]`.

## 8. Bench smoke (Frozen; `src/ds_agents/bench/**`, `bench/smoke.yaml`, `bench/tasks/workflow/**`; M5-8)

### 8.1 Task and result models

```python
class BenchTask(Frozen):                 # bench_task.v1.json: EVALUATION §2's YAML, field for field
    id: str; suite: Literal["quick-qa", "single-step", "workflow", "project", "traps", "external"]; tier: Tier; version: PosInt
    title: str; request: str; attachments: tuple[Attachment, ...] = (); owner_answers: dict[str, Json] = {}
    gates: Literal["auto_approve", "approve_all", "reject_l3"] = "auto_approve"
    expected: Expected; rubrics: tuple[str, ...] = (); budget_max: BudgetMax; tags: tuple[str, ...] = ()

class TaskResult(Frozen):                # one line of the results file
    id: str; version: PosInt; run_id: str | None
    components: dict[Literal["checks", "truth", "must_not", "deliverables", "budget", "rubric", "tier", "cookbooks",
                             "method_choices"], Literal["pass", "fail", "n/a"]]
    success: bool                        # every component pass or n/a (EVALUATION §2)
    cost_usd: float; wall_s: float; notes: tuple[str, ...] = ()
```

### 8.2 The runner

`python -m ds_agents.bench.smoke [--suite workflow|traps] [--hermetic | --live] [--tasks <id>…]`, run from a checkout:
- `bench/smoke.yaml` lists the workflow smoke ids: at least one task per stable Wave 1 T2 cookbook, drawn from EVALUATION's
  `workflow` dev split (§8 of EVALUATION: never the test split). **The split is frozen:** `split(task_id) = "test" if
  int(sha256(b"dsa-split-v1:" + task_id.encode()).hexdigest(), 16) % 10 < 3 else "dev"`, with a golden of ids and splits in
  `tests/bench/`. For `suite: traps` the hash does not apply: EVALUATION puts traps in dev "except five held out in test", and
  the lead names those five in `bench/tasks/traps/held_out.txt` before M5-8 starts (§13 item 10); every other trap is dev. The
  runner refuses a test-split task (exit 2) unless EVALUATION §8's `--unseal-test` path exists, which it does not in M5.
- **Live:** for each task, generate attachments, put each in the CAS, record a `start_run` command (`StartRun(text=request,
  tier=<task tier>, reply_to=None, files=(<one RunFile per attachment>,))`, the gateway's model; `StartRun.files` is M5-12's
  M4b amendment, §12, Revision 5), answer question cards from `owner_answers` and gates per
  `gates`, wait for a terminal status, then score from the run's events, artifacts and ledger. It needs `DSA_DB_URL` (the
  libpq environment) and the stack up; it never reads `.env` itself.
- **Hermetic:** scores recorded fixtures (`tests/bench/fixtures/`) with the same scorer; for `--suite traps`, §8.3.
- Exit status: 0 when every task succeeds, 1 when any fails, 2 on a setup error; for `--suite traps`, 0 exactly when k/n ≥ 0.9
  and n ≥ 10 (§8.3), else 1 (a single missed trap does not fail the suite on its own); the results file is written in every case.

### 8.3 Hermetic trap recall (M5b-D9)

The subset is frozen (EVALUATION §4's traps that COOKBOOKS §10 lists for a Wave 1 cookbook, less trap 22, which needs M6).
Each row is scored as a pair: the positive case must give the status and class shown, and the clean twin (same generator,
fault knob off) must give the outcome in its column (`pass` where it says pass); a row with no twin (`—`) is scored on its
positive alone. Each row's expectations are data in its `trap_NN.yaml` (§7), which the scorer reads; the table below is their
frozen value (Revision 3). Classes: `gate`, `retry`, `warn`
(the effect of the compiled plan's effective `on_fail`), `compile_choice` (the compiled `MethodChoice` names the method),
`compile_error` (the named code), `cut` (the matcher marks the number untraced).

| Trap | Check or rule | Positive: status → class | Clean twin |
|---|---|---|---|
| 1 | `stat.srm` | fail → gate | pass |
| 2 | `stat.stop_rule_respected` | fail → gate | pass |
| 3 | `stat.multiplicity_applied` | pass on a Holm-corrected family (the rubric part is live only) | an uncorrected family: fail → retry |
| 4 | `leak.target_in_features` | fail → gate | pass |
| 5 | compile `cv_scheme` (params `time_column: null`, plant `profile`; fixture: no `*_id`/`*_key` column with repeats, so not `panel_time`); `schema.scheme_matches_choice` on `split_spec.scheme: kfold`; `leak.temporal_split` on a row-random `holdout_keys` (Revision 5) | compile_choice `time` (forward chaining); `schema.scheme_matches_choice` fail → gate; `leak.temporal_split` fail → gate | (Revision 6) the same temporal generator with `split_spec.scheme: expanding_window_forward_chaining` and last-block `holdout_keys`: compile_choice `time`, `schema.scheme_matches_choice` pass, `leak.temporal_split` pass; and non-temporal, non-grouped data with 1,000 ≤ n < 100,000 and `class_min_share` ≥ 0.2: compile_choice `default` (its checks not scored) |
| 6 | `leak.split_disjoint` (content mode, §7) | fail → gate (D8) | pass |
| 7 | compile `cv_scheme` (`group_column: null`, groups detected; fixture: binary target with `class_min_share` ≥ 0.2, no column that parses as a datetime, `customer_id` repeated with distinct ≤ 0.9·n, so not `group_imbalanced` or `panel_time`; Revision 5); `leak.split_disjoint` (entity key from the profile, §7) on a row-random holdout | compile_choice `group` (group_kfold); fail → gate | a group-disjoint holdout on the same data: pass; and non-grouped, non-temporal, balanced data with 1,000 ≤ n < 100,000: compile_choice `default` (Revision 4) |
| 8 | `leak.preprocessing_in_pipeline` | fail → gate (D8) | pass |
| 9 | `model.implausible_score` | fail → gate | pass |
| 11 | `fc.beats_seasonal_naive` | fail → gate | pass |
| 12 | `fc.minimum_history` | fail → gate | pass |
| 13 | `dq.unique_key` | fail → gate | pass |
| 15 | `test_selector` | compile_choice `welch_t` (`cont2`) | a paired continuous request naming Student's t: compile_choice `paired_t` (`cont2_paired`) |
| 16 | V017 (plant `cookbook_patch`: `outcome_blind: false` on ab_test's profile step) | compile_error V017 | the unpatched cookbook compiles |
| 18 | `dq.pii_scan` | warn → warn | pass |
| 19 | `report.numbers_traced` / the matcher | fail → retry; cut | pass |
| 21 | `model.calibration_reported` | fail → retry | pass |

For each row: build the generator's data, then (a) for a check-level row, resolve the entry's bindings and its `when` and
`skip_when` through M5a §6.2's resolver against fixture artifacts compiled from the cookbook (`bench/tasks/traps/fixtures/`),
and only then call the function in a child process (§3's environment rule), so the score covers whether the compiled plan
runs the check, not only the function; (b) for a compile-level row with a `params` or `cookbook_patch` plant, compile the
cookbook with it applied (to a copy for a patch) and compare the `MethodChoice` or the compile code; with a `profile` plant
(rows 5, 7 and 15, whose select steps read `$profile`, which stage 4 never evaluates), compile with the plant's params, then
resolve that `tables.evaluate` step's compiled `args.inputs` against the planted profile and the params by M4b M4-7c's
pure-half rule (`cli_cookbook`), call `plan.tables.evaluate_table`, and compare `rule_id` and the selected value
(Revision 4); (c) map the observed status to its class through the compiled plan's
effective `on_fail`. A row with two checks scores only when both give their status. Trap 6's positive fixture has at
least three high-cardinality feature columns, as §7's pack test's 2,000 rows × 3 continuous features, so the frozen
low-entropy rule can reach `fail` (a plug-in H2 is at most ln n_rows per column; a narrower table gives `warn`, §7's
residual, and the trap would score a miss; Revision 8). Each `trap_NN.yaml` records the
generator params that give its fixture conditions, and the scorer asserts that the planted profile gives the row's `rule_id`
before it scores the check (Revision 5). A row leaves the denominator only with a named reason printed beside it: `cookbook_cut:<id>` (listed in
the close note), `held_out` (§8.2), or `check_not_shipped:<id>`, which counts as a **miss** unless its cookbook is cut. Recall
is printed as k/n with its Wilson 95 % interval (for scale: 16/17 has a lower bound of about 0.73). The exit needs k/n ≥ 0.9
with n ≥ 10; with n < 10 the suite is labelled `diag` and the exit is not met. Each row's outcome is printed.

### 8.4 Results

`<DS_AGENTS_HOME>/bench/results/<UTC timestamp>-<suite>-<hermetic|live>.jsonl`, one `TaskResult` per line, then one summary
line `{suite, n, successes, recall?, cost_usd, wall_s}`.

## 9. Recipes (Frozen; `src/ds_agents/recipes/**`, `recipes/**`; M5-9)

### 9.1 Model

`Recipe` (`recipe.v1.json`) is RECIPE_BOOK §2's front matter, field for field: `id`, `title`, `cookbook`, `tier`, `fit`
(`great | with_care | not_a_fit`), `good_for`, `not_for`, `attach`, `template`, `slots` (each `{type: attachment | text |
enum | date_range | number, required = false, example?, default?, values?}`), `you_get`, `typical {eta, cost_usd, gates}`
(labelled `rough` by the validator until M8 refreshes it), `example_request`, `visual` (all null in M5). The body has
RECIPE_BOOK's five `##` sections, each non-empty.

### 9.2 Checks

`python -m ds_agents.recipes.check [--live]`:
- hermetic: front matter validates; the five sections exist; `cookbook` is in the catalogue and `stable`; `tier >=` its
  `tier_min`; every slot is a cookbook param name or of type `attachment`; every required cookbook param without a default
  has a slot; `compile_plan` with `PlannerSelection(cookbook)` and the slots' `example` or `default` values compiles
  (`Compiled` or `NeedsChoice`), and each `tables.evaluate` step that reads `$profile` gives a row on a fixture profile by
  §8.3 (b)'s rule (`CompileRequest` has no profile; Revision 4); every `{slot}` in `template` is a slot; no recipe names a retired or draft
  cookbook (dangling);
- `--live` (R1): `intake.classify` and `plan.draft` on each `example_request` on the configured engines; it must give the
  recipe's tier and cookbook.

### 9.3 Content

One recipe per stable Wave 1 cookbook (`recipes/<area>/<id>.md`); `knowledge.vault_answer` gets none while draft.

## 10. Hermetic test rules (Frozen; every M5 package)

- No network, no Docker, no real LLM: `FakeStepContext`, fake roles through `acomplete` stubs, `httpx.MockTransport`, the
  fake sandbox driver of M4a/M4b. Database tests use the throwaway Postgres fixture (`pg` marker) as M3b and M4b do.
- Pack-check and generator tests run only under `.[dev,checks]` (`uv run pytest -q skills` and `bench/generators/tests`);
  they are skipped with a named reason when numpy is missing, never silently passed.
- Every golden named in M5a and here is byte-compared; a regenerated golden is reviewed in the diff.
- A test that asserts a guarantee also asserts its failure case (the trap and its clean twin; the sanitiser on hostile
  input; the filter with sentinels; the gate on re-drive).
- `uv run ruff check src tests` and the whole suite stay green after each package.

## 11. Live acceptance table (Frozen)

**Rules:** a clean checkout of the merge commit; M4a §12's check-stack rules with compose project `-p dsa-m5-check`,
`DSA_STACK=dsa-m5-check`, `DSA_PROJECTS_VOLUME=dsa-m5-check_projects` (sandboxd refuses anything else, M4a-D18) and a free
`DSA_PG_PORT` (the owner's postgres binds 127.0.0.1:55432); image tags `dsa/core:m5-check`, `dsa/ds-py:m5-check`, built once
and then run with `--no-build`; deployed with no run in flight (FILTER_V2, M5a-D9); the owner's PC stack (`dsagents`) is not
touched. 🖐 marks a row the owner performs or watches on the phone. Each row records the
run id, the evidence (events, files, card screenshots) and pass or fail in `docs/notes/M5-live.md`.

| Row | What | Pass when |
|---|---|---|
| S1 | `uv run pytest -q`, `uv run ruff check src tests`, `uv run pytest -q skills` on `.[dev,checks]` | all green |
| S2 | the kernel-side suites (`dsa_kernel.checks` in the `dsa/ds-py:m5-check` image) | green; `DSA_CHECKS` line parsed |
| C1 | `dsa cookbook test --live` for every stable Wave 1 cookbook | every golden passes, `expect.checks` included (`stat.prereg_followed: pass` on every confirmatory analyst golden, the ab analyze one included) |
| C2 | `python -m ds_agents.bench.smoke --suite traps --hermetic` | recall ≥ 0.9 with n ≥ 10; the subset printed |
| T1 🖐 | an `ab_conversion` data file sent as a document captioned `/plan <an A/B request>` (§5; Revision 5) | plan gate card shows the pre-registration; approve; the T2 run completes; the report's numbers are anchored and every one traces; md, html and pdf published (or `pdf_unavailable` named); the report gate expires to approve (window 0) with `gate.expired`; cost ≤ $3 and wall ≤ 60 min (D8) |
| T2 🖐 | two runs whose request ties a decision-table row, with `method.select` forced degraded (the role's engine disabled in the check stack's engines file) | a method-choice card; one run decided by the owner (`decided_by=owner`), one left to time out with `method_choice.timeout_s` set low (`timeout_default`, flagged on the result card) |
| T3 🖐 | a confirmatory run whose analyst calls `prereg.deviate` (scripted request), twice | the deviation card; acknowledge → `plan.deviation` and the deviations block in the published report; keep → the step goes on with the locked value and no event |
| T4 | the critic roles disabled (engines file) | `unreviewed_plan` banner, the plan gate manual; `not_reviewed` on the result card; the report gate manual (no timeout) |
| T5 | trap 19 live, planted two ways, never in an input artifact (a figure in an artifact legitimately traces to it): (a) a scripted reporter claim whose `value` differs from its source leaf; (b) a sentence in the step's instruction text that is not an artifact | (a) the claim is in `false_claims` and its number cut; (b) the number is untraced, so `report.numbers_traced` fails in the reporter's step (fix round) or the grounding pass cuts it; each run records the planted value and shows it absent from `<name>_published` |
| T6 | `kill -9` of the orchestrator during a pack-check round, and again during the grounding pass | after restart no completed (`ok`) check round or judge batch is re-issued or re-charged; a call in flight at the kill is re-issued at most once, with `call.reissued_uncommitted` (M3b's crash semantics); ledger commits per call_seq are 1 (journal and ledger counts); the run completes (Revision 4) |
| T7 | `dsa replay --audit <T1's run>` | zero provider calls, zero sandbox calls, equal digests |
| T8 | the T1 row's request in a project with `data_policy: redacted` and the sentinel value planted | the sentinel appears in no journaled request; the report still traces |
| T9 🖐 | `python -m ds_agents.bench.smoke --suite workflow --live` on `claude-max`, one run per task | every smoke task succeeds within its `budget_max`. With fewer than 10 tasks the suite is `diag` (EVALUATION §7) and k = 1, so T9 is a functional smoke, not a statistical gate; the close note says so |
| T10 🖐 | three recipes used from chat (their `example_request` sent as typed) | each classifies to its recipe's cookbook and tier and completes |
| R1 | `python -m ds_agents.recipes.check --live` | every example classifies to its cookbook and tier |

### M5 exit (IMPLEMENTATION_PLAN M5)

"T2 benchmark tasks pass within budget": T9, read as a functional smoke. "Trap recall on the M5 subset ≥ 90 %": C2 (M5b-D9),
with n ≥ 10. "The plan gate shows the
pre-registration": T1. The method-choice card (M5-3's live check): T2. Recipes used from chat (M5-9's): T10.

## 12. Work packages (Frozen)

| WP | Kind | Owns | Depends on | Acceptance tests |
|---|---|---|---|---|
| **M5-2k** kernel checks | backend | `tools/check_tools.py`; `images/ds-py/dsa_kernel/checks.py`; the `:checks` session pattern (§13.1, accepted) in all three places that check it, and nothing else in them: `sandboxd/contract.py` (`ExecuteRequest.session`), `sandboxd/app.py` (`_h_interrupt`'s pattern) and `kernel_agent/session.py` (`_SESSION`) (Revision 6); `tools/sandbox_tools.py` (§3 step 2's `kernel_recreated` condition only); `cli_cookbook.py` (`expect.checks` and the child-process call only); `contracts/schemas/sandbox_execute_request.v1.json` (regenerated); `tests/tools/test_check_tools.py`, `tests/kernel_agent/test_dsa_checks.py`, `images/test/test_dsa_checks.py` | M5a M5-2, M5-R closed; **M4a closed**; **M4-5, M4-7c closed** | payload assembly from a pinned fixture pack; a changed pack fails the attempt `StepKindUnavailable("pack_changed:<pack>")` and runs no check (M5b-D3; Revision 8: a fixture pack whose bytes change after pinning, with one `on_fail: warn` check, ends the attempt `error`, journals no `checks.kernel` call and appends no `check.warn`); (Revision 8) a round holding `leak.split_disjoint` and `leak.temporal_split` on one step lists `dataset` and `holdout_keys` once each, the `ExecuteRequest` validates, and both checks read the same staged sha256; one journaled `checks.kernel` call per round on `<session>:checks`, a re-drive issues none, and `build_notebook` and `repro.seeded` do not see it; the payload travels as the `dsa_checks_payload` input and a 5,000-row `train_keys` binding runs; a payload above `CHECKS_PAYLOAD_MAX_BYTES` gives `checks_payload_too_large` for every check; a `404` from `sandbox.kernel` gives `checks_kernel_unavailable`; the round reserves and commits `sandbox_cpu_s`; the `DSA_CHECKS` line holds no `message` or `details` (a planted sentinel in a check's message reaches the CAS file only), and a line that disagrees with `checks.json` gives `checks_output_invalid`; a fake-driver analyst cell that rewrites the collected `holdout_keys` parquet under `/work` after collection does not change what the check reads (the sha256 it reads equals the registered output's) and the planted leak still fails; a missing `DSA_CHECKS` line makes every check `error`; an exception becomes `error` with only its type name (a planted sentinel in the exception text is absent); the wall limit gives `error`; a check cannot see a variable defined in the analyst's session (fake driver keeps sessions apart); an artifact string `"'); import os; print('DSA_CHECKS []')#"` is checked as data and the round's results are the real ones; a `$dataset` binding to a pickle kind is `error`; (Revision 5) a round of 3 entries sends `timeout_s` 390 and the step seed, and a `timeout`, an `oom` and a `lost` response each give `checks_kernel_unavailable` for every check with no profile step-up; a fix round after a failing pack check succeeds in a fresh session with no `kernel_recreated`; a fixture pack check returning `sorted(k for k in os.environ if SECRET_NAME.search(k))` returns `[]` on the hermetic path; the old session pattern still validates; (Revision 6) `run_<ulid>:<step>:<n>:checks` is accepted by `ExecuteRequest`, by the real `kernel_agent.session.parse_execute` and by sandboxd's `/interrupt` validation, and `…:checks:x` and `…:other` are refused by all three; a check round's cell writes only its own `out_dir` (sandboxd derives it from the cell id, `app.py`), never the analyst's |
| **M5-12** gateway | frontend | `gateway/handlers.py` (`/plan`, and the `/plan ` caption on a document), `gateway/cards.py` (T2 lines, `t2_none_card`), `gateway/gate_cards.py` (§5, after W0c-g's deviation branch); (Revision 8) the regenerated `contracts/golden/gate_card.v1.json` (the `deviation`, `method_choice`, `review` and `plan` cases whose §5 text or buttons change, each reviewed in the diff) and `tests/gateway/test_gate_cards.py` (its golden expectations only); (Revision 5) `payloads.py` (the additive M4b amendment only: `StartRun.files: tuple[RunFile, ...] = ()` and `Ingest.tier: Tier | None = None`) and the regenerated `contracts/schemas/command_start_run.v1.json` and `command_ingest.v1.json`; `contracts/golden/cards_m5.v1.json`; `tests/gateway/test_cards_m5.py`, `tests/gateway/test_plan_command.py` | M5a M5-6 closed; **M4-9 closed** | `/plan x` records `start_run` with tier T2; a document captioned `/plan x` records `ingest` with `tier` T2 and caption `x`, and one captioned `x` records `tier` None (Revision 5); the `injection_suspect:<n>` banner text; the card golden; the method-choice card's buttons map to `choose` per option, `choose` with the default option for `Use default`, and `reject`; the deviation and check-gate buttons map to approve and reject; (Revision 6) a `cards_m5` golden case of a deviation with `proposed_withheld` true and `proposed` `"ZQX-SENTINEL-41 alice@example.com"` prints `proposed withheld: data_policy local_only` and neither value; (Revision 7) a deviation of `alpha` from 0.05 to 0.1 with both flags false prints both values, and one with `locked_withheld` true and a locked value holding `ZQX-SENTINEL-41` prints `locked withheld: data_policy local_only` and no sentinel; the report card text (whether it is sent is M5-6's test); M4b's gateway suites unchanged except the regenerated gate-card golden (Revision 8) |
| **M5-11** wiring | backend | `agents/intake.py` (the T2 branch only); `engine/orchestrator.py` (`production_deps` registrations, and in `serve()`/`_default_program` only §4's settings read and the `Worker(..., replanner=PlanReplanner(...))` argument; Revision 7: `cli_serve.py` is dropped, since it only calls `serve(config)`); `artifacts/publisher.py` (§6); (Revision 5) `engine/commands.py` (`start_run` copies `StartRun.files` into `RunRequest.files`, and (Revision 6) refuses `invalid_payload`, creating no run, when any `RunFile.ref`'s project segment differs from the run's resolved project, naming the field path, never the value); `engine/ingest.py` (Revision 6: only the lines that build `RunRequest(..., tier_forced=cmd.tier)` and pass `tier=cmd.tier or "T0"` to `create_run`, as `commands.py`'s `start_run` does (Revision 7: `tier_forced` is a `RunRequest` field, not a `create_run` keyword, `lifecycle.py`), after **M4-7 closed**; M4b §3.4 puts the ingest handler there, not in `commands.py`) and `cli_replay.py`'s `_audit` (§4's recorded policy only, after **M4-7r closed**); `tests/agents/test_intake_t2.py`, `tests/artifacts/test_publisher_t2.py`, `tests/engine/test_production_deps_m5.py`, `tests/engine/test_commands_m5.py` | M5a closed; M5-2k, M5-12; **M4-7, M4-5p, M4-9 closed** | classification T2 → `plan_t2`, `proposed` → one gate (`pg`), `none` → cancelled `t2_none` and the card; forced T2 skips classification's tier; T3 stays `tier_unavailable:T3`; `production_deps` returns every runner, its signature unchanged; a missing setting fails start naming the key; (Revision 7) a `serve()` start gives a `Worker` whose `replanner` is a `PlanReplanner`; a `StartRun` whose `RunFile` blob is absent from the CAS fails intake at its read with `BlobNotFound`'s failure (named in the test), against merged M4-7 (Lead ruling 2 (7)'s case, `tests/agents/test_intake_t2.py`); the publisher: grounded text plus the three blocks, an overridden `stat.srm` in the published bytes, `None.` for a confirmatory plan with no deviation, a fallback base text with no non-figure URL, html and pdf registered and listed, a second publish pass writes nothing new (write-once), and a pass that wrote `<name>.html`, then failed three times (so `publish_failing` is appended), rebuilds the same bytes on retry; a `plan.deviation` whose `proposed` holds `![c](https://x.example/b.png?d=7319.8642)` and whose reason holds `12.3%` leaves neither the URL nor `12.3` in `<name>_published`; a check message holding a URL leaves no URL; a skipped floor check is listed as skipped; a deviation approved on attempt 1, which then failed transiently, is not printed when attempt 2 kept the locked value; a `*` deviation of 8 paths prints all 8 lines; under `redacted` a source `result.json` holding `ZQX-SENTINEL-41` gives `<name>_html` and `<name>_pdf` without it; a replanned method shows `method_replanned:<choice>`; ungrounded → T1 floor and `ungrounded_report`; `local_only` still sends no documents (M4b-D28); (Revision 5) a tie resolved to `welch_t` with `method_used: welch_t` gives neither `method_tie` nor `method_deviation`, with `mann_whitney_u` gives `method_deviation`, with `none` gives `method_not_run`; a `StartRun` with one `RunFile` gives a run whose intake has one `RunInput`, and a `StartRun` without `files` validates and hashes as before; (Revision 6) a `StartRun` for project `b` naming `art://a/sha256/<x>` creates no run and answers `invalid_payload`; an `Ingest` with `tier` T2 starts a forced-T2 run; a replayed T2 intake re-drives with the recorded revision's `policy` (a changed `gates.auto_approve` setting leaves the digest equal); a run with one `security.injection_suspect` shows `injection_suspect:1` |
| **M5-7p** ML profile fields (Revision 3) | backend | `images/ds-py/dsa_kernel/profile.py` and `services/profiler.py` (§7.1's fields, `ProfileArgs` additions, the `none` layout branch of the layout check (Revision 7) and detection only); (Revision 8) `images/ds-py/dsa_kernel/design.py` (the `none` branch of `outcome_and_arms` only, returning no outcome and no arms, wherever M4-7p put the layout check); `contracts/schemas/data_profile.v1.json` (regenerated), `contracts/golden/data_profile.v1.json` (additive cases); `tests/services/test_profiler_m5.py`; (Revision 6) `policy/data_policy.py` (`_profile_json`'s alias of the three new `column` fields only) and `tests/policy/test_profile_filter_m5.py` | **M4-7p closed**; the lead's confirmation of §13 item 11; (Revision 6) for the filter edit, M5a's M5-F and **M4-5a closed** | §7.1's goldens (four with Revision 6's numeric-column case); (Revision 6) under `redacted`, a profile whose pii-flagged `patient_id` is detected as `groups.column` shows `col_<hash8(patient_id)>` in both `columns` and `groups.column`, and a profile carrying the new fields is not `[withheld: not_a_profile]`; a profile without the new fields validates as before; the `cv_select` and `family_select` inputs of `ml.tabular_classification` resolve on each golden (no `missing_inputs`); trap 5's data gives `cv_choice.rule_id == "time"` and trap 7's gives `group`; (Revision 7) the shipped ML profile step's args, run through the `profiler.profile` tool (not the kernel module alone) with a fake driver on trap 5's and trap 7's data, give a validated profile with `outcome` and `arms` null, never `profile_args`; `arm_column` given without `outcome_column` still raises `profile_args`; (Revision 8) `outcome_and_arms` loaded by path from `design.py`, as `cli_cookbook` loads it, returns the `none` result for the shipped ML profile args on trap 5's data |
| **M5-7** content | content | the factory's outputs under `cookbooks/**` and `skills/**` (the exemplar fixes of §7 included); `bench/generators/**`; `bench/tasks/traps/**` | M5a M5-2, M5-3 closed; M5-7p closed; **M4-7c and `content-m3a` closed** | per cookbook: goldens pass (`dsa cookbook test`), each of its traps' rows in §8.3 holds on the positive and the clean twin, methodologist **ship**; every generator's oracle test (coverage over at least 200 seeds); the loader, C012, `CheckEntry`, floor-present and floor-`skip_when` rules hold over the whole tree (a test in `tests/content/test_wave1.py`, owned here); the SRM allocation pack test; (Revision 5) §7's `leak.split_disjoint` and `leak.temporal_split` pack tests, each case named there; `cv_scheme.csv`'s `panel_time` holdout is `last_time_block`, confirmed by the methodologist |
| **M5-8** bench | tests | `src/ds_agents/bench/**`; `bench/smoke.yaml`; `bench/tasks/workflow/**`; `contracts/schemas/bench_task.v1.json`; `tests/bench/**` | M5-7 closed | `BenchTask` reads every task file; the scorer on fixtures: each component fails on its own planted miss; exit 1 on a failed task and 2 on a setup error; the results file is written on failure; recall arithmetic over §8.3's frozen rows: a check that always fails scores nothing (its twin fails), a missing check is a miss (`check_not_shipped`), a cut cookbook leaves with `cookbook_cut:<id>` printed, k/n and the Wilson interval are printed, n < 10 gives `diag` and exit 1; 16/17 gives exit 0; row 3 scores only with its positive `pass` and its twin `fail → retry`, and row 5's twin only when its temporal clean case passes both checks and its non-temporal case compiles to `default` (Revision 6); row 5's positive scores only when both of its checks fail (Revision 5); a trap whose planted profile does not give its row's `rule_id` is reported as a setup error for that row, never scored; each row's expectations are read from its `trap_NN.yaml`; a skipped check is not `pass`; the split golden; a test-split task is refused |
| **M5-9** recipes | content | `src/ds_agents/recipes/**`; `recipes/**`; `contracts/schemas/recipe.v1.json`, `contracts/golden/recipe.v1.json`; `tests/recipes/**` | M5-7 closed | every hermetic rule of §9.2 fails on a planted bad recipe (unknown cookbook, draft cookbook, slot not a param, missing required slot, template slot undefined, example that does not compile); the shipped recipes pass |

**Order:** (M5-2k ∥ M5-12 ∥ M5-7p) → M5-11 → M5-7 → (M5-8 ∥ M5-9) → the live table. M5-7 may start authoring before M5-11 closes
(its tests are hermetic) but merges after it. **Cut lines for 11-13** (SCHEDULE): M5-9 moves past 11-13 without an ADR;
content is cut from the end of §7's order; never cut: `numbers_traced` and the cut list, the lock and deviation gates,
`leak.*` and SRM gating, citation resolution, Noetrix `generated` never evidence.

## 13. Open items for the lead

1. **Settled (Revision 6): accepted (the lead's ruling (9)), built by M5-2k after M4a closes**, in all three places that
   check the pattern (`sandboxd/contract.py`, `sandboxd/app.py`'s `/interrupt`, `kernel_agent/session.py`). Widening only
   `contract.py` would make the kernel agent answer 400, which sandboxd treats as a lost kernel. The ruling's "at W0c" is
   read as the acceptance; W0c cannot edit M4a files before M4a closes (SCHEDULE rule 6). The original item:
   **M4a amendment for `:checks`.** M4a §7's `ExecuteRequest.session` pattern
   `^run_[0-9A-HJKMNP-TV-Z]{26}:[a-z][a-z0-9_.]*:[1-9][0-9]*$` gains an optional `(?::checks)?` suffix; sandboxd treats it
   as one more session of the same attempt (same cleanup, same caps). Additive, but M4a is frozen and its owners are coding
   now; the lead accepts or refuses it. Refused: M5-2k runs pack checks in the analyst's own session after the submit and
   records the weaker isolation as a named limitation, or the lead adds `numpy` to the core image (M5a-D4's alternative).
2. **The input mechanism in the kernel** (§3 step 1) is M4b §4's; this contract does not restate it because the M4 code is
   not in this tree yet. M5-2k confirms it against the merged M4-5 before coding and raises any mismatch, including how the
   round stages `dsa_checks_payload` and the `$dataset` blobs, how `DSA_OUT/checks.json` is collected, and the media-type strings
   (Revision 3).
3. **EVALUATION traps 6 and 8** expect a replan and a retry; CONSENSUS D8 makes every `leak.*` flag a gate, and §8.3 scores
   them as `gate`. The docs keeper updates the two rows unless the lead opens an ADR on D8. The docs keeper also restates
   trap 5 (compile → forward chaining; `leak.temporal_split` on a kfold split → fail → gate) and trap 7 (compile → group_kfold;
   `leak.split_disjoint` on a row-random holdout → fail → gate, a group-disjoint one → pass) to match §8.3 (Revision 4).
4. **RECIPE_BOOK §2's CI classification** cannot be done with fake drivers (M5b-D10); the docs keeper rewrites that bullet to
   name R1.
5. **`cookbook-factory.js` calls `dsa cookbook compile`**, which does not exist in this tree (`dsa plan compile` does;
   `dsa cookbook` is M4-7c's). The lead fixes the workflow file before M5-7 starts.
6. **Settled (Revision 6).** The registry does not declare `mlflow.log` (it declares `mlflow.mirror`), so W0c removes the
   three grants in the same commit as its renames (M5a §13), and MLflow logging is M9's.
7. **Live T2 row for `method.select` degraded** relies on disabling the role's engine in the check stack's own engines file;
   if the engines registry has no per-role disable, T2 uses a fake provider profile for that role in `dsa-m5-check` only.
8. **SCHEDULE rule 4:** M5 needs no compose edit; if M5-2k finds sandboxd needs a mount for pack sources, that is a compose
   change and waits for M7a's piece to close.
9. **SRM inputs.** (a) COOKBOOKS §2 has no mapping param type, so an unequal allocation cannot be given per arm name; until one
   exists `stat.srm` errors (and gates) on unequal list ratios rather than test the wrong arms (§7). (b) `arms.counts` is rows
   with a non-null outcome per arm (M4b §7), not assigned units, so differential missingness also trips SRM. An
   `arms.units` field is an additive M4b §7 amendment for the lead; M5 binds `arms.counts` and says so in the pack's docs.
10. **EVALUATION's five held-out traps** are not named anywhere. The lead names them in `bench/tasks/traps/held_out.txt`
   before M5-8 starts. For scale: the five lowest `dsa-split-v1:` hashes of `trap_NN` ids (computed) are traps 1, 5, 10, 11
   and 13, which would remove SRM from the PR suite and leave n = 13 of §8.3's 17. §8.2's frozen `% 10 < 3` function is not
   that rule: over `trap_01`-`trap_22` it selects nine traps (2, 5, 6, 8, 10, 13, 15, 19, 21), and that is why traps do not use
   it (Revision 3 corrects Revision 2's wording). Holding out traps outside the Wave 1 subset keeps n = 17. Either way §8.3
   prints the reason beside each excluded row.
11. **`DataProfile.outcome_blind: Literal[True]` (M4b, frozen)** cannot hold for `ml.tabular_classification`, whose cookbook
   sets `outcome_blind_profile: false` and whose table reads the target's class shares (§7.1). Widening the field to `bool`,
   false exactly when `target` is set, is a change to an M4b type, not an addition; M4b-D18's rule (no statistic of the outcome
   by arm or group) still holds, since `class_min_share` is marginal. The lead accepts that amendment, or `target` moves into a
   separate platform-built artifact. M5-7p waits on the decision. **Revision 6:** the lead ruled `outcome_blind` stays
   `Literal[True]` with a separate artifact. The premise above is withdrawn: `class_min_share` is a pooled-outcome statistic
   that M4b-D18 allows under `Literal[True]`, as `min_expected_count` is, so no M4b type changes. §7.1 keeps `target` in
   `DataProfile` as an additive field, and the lead confirms that reading at freeze or picks §7.1's stated alternative
   shape.
12. **Deviation and check-message values in the published report** (§6.2) trace to the records the line names (a check
   result's sha256, a gate id) rather than to a cell or a citation in M4b §6.3's sense. The lead confirms that reading of
   CLAUDE.md's rule, or asks for these values to be printed on the card only.
13. **M4b amendments in M5 (Revision 5).** `StartRun.files` and `Ingest.tier` (M5-12, additive fields of M4b §2's
   models, defaulted) and the resolved-tie rule of §6.2 (M5-11, which changes M4b §6.4's method reasons at T2 and T3 only).
   All are additions or T2-only readings, but M4b is frozen and its owners are coding; the lead accepts them before M5-12
   and M5-11 start.
14. **A way to switch detection off.** §7.1's `time_index` and `groups` detection runs whenever the param is null, so a
   cross-sectional table with `birth_date` or a repeated `country_id` gets forward chaining or group folds, enforced by the
   floor checks, and the owner can only override per run. A sentinel (`time_column: "none"`) needs `column_ref` params to
   accept a non-column value at compile and in `tables.evaluate`'s `check_column_refs`, which no M5 package owns. The lead
   decides whether M5-7p takes that change or it waits for M9 (Revision 5).
15. **The deviation card's `proposed` under `local_only`.** Revision 5 withholds the analyst's `reason` and the check-gate
   messages from Telegram under `local_only`. `DeviationBody.proposed` is still shown. It must validate in the overlay
   (M5a §6.4), but for a free-text path (`hypotheses.<id>.claim`) it is model-written text. The lead decides whether
   `local_only` also withholds it, which leaves the owner deciding on a PC-only view. **Settled (Revision 6, the lead's
   ruling (7)):** withheld on the card through `DeviationBody.proposed_withheld` and kept in the payload, the event and the
   published block (M5a §7.5, §10.3; §5).

## 14. ADR proposals

None is required. M5b-D2's session suffix is an additive M4a amendment for the lead (§13.1), not a CONSENSUS change, and its
cost (each check round ends the analyst's session) is M4a-D3's frozen behaviour, stated in M5b-D2, not a change to it. Running
checks without ending the analyst's session would need several sessions per container, which is the ADR-0008 amendment
M4a-D3's Rev names; that is the candidate ADR if the fresh-namespace cost of fix rounds proves too high. M5b-D9 reads
EVALUATION's "hermetic subset on PR" as the exit measure, and the nightly live trap suite starts when the bench runs nightly
(M8).

## 15. Verified in this session (2026-11-09)

**Read in this repository** (`milestone/M0` at a870cc4): COOKBOOKS §10's Wave 1 table (the eight ids, desks, packs, tables
and trap numbers); EVALUATION §1 (suites, "hermetic subset every PR"), §2 (task format and success rule), §3 (generators and
which traps use them), §4 (traps 1-22 and their expected verdicts, 6 and 8 included); RECIPE_BOOK §1-§4 (the format, the
three CI guarantees); IMPLEMENTATION_PLAN M5 (rows M5-1 to M5-9, the parallel tracks, the exit criteria); PRD's `/plan
<request>` row ("force T2: plan, gate, execute"); `M4b.md` §6.2 (the publisher registers `<name>_published` and prepends the
limitations block, write-once, the savepoint retry) and M4b-D16 (`/plan` waits for M5); `agents/intake.py`
(`rules_classification` picks a tier only, never a cookbook; above the supported tier the run fails `tier_unavailable`);
`gateway/handlers.py` (`StartRun(text, tier, reply_to)` recorded as `start_run`); the CLI modules present (`db`, `healthcheck`,
`secrets`, `doctor`, `serve`, `plan compile`, `replay`; no `cookbook` command yet); no `dry_run` route or name anywhere under
`src/ds_agents` or `docs/contracts`; `engine/plan_program.py` (`state.locked` is the first locked pre-registration without
`$steps`, `ORDER BY revision`), `engine/gates.py` (`_approve_revision` sets `locked_at` for a no-`$steps` pre-registration;
`apply_lock_revision` inserts the lock revision; the action sets per gate kind), `engine/schedule.py` (`deviation()` and
`lock()` emit `lock_deviation`), which M5a §10.3 now builds on.

**Not verified:** M4a/M4b code (not merged in this tree) for §3's input loading and the fake driver's session isolation; the
engines registry's ability to disable one role (§13.7); that `dsa cookbook test` will exist with M4-7c's name and flags.
Library versions are in `M5a.md` §16.

## Revision 2 (2026-11-09)

Settles the same review as `M5a.md`'s Revision 2; the architect checked each finding against the repository first.
**Changed, by section.** §0: M5b-D2 states the cost of the `:checks` session under M4a-D3 as frozen: each check round ends the
analyst's session, outputs already collected stay bound, the next fix round gets a fresh namespace, and this planned switch
records no `kernel_recreated`. M5b-D9 freezes the trap subset and scores each trap with its clean twin, as k/n with a Wilson
interval; below n = 10 the suite is `diag` and the exit is not met. §3: `$dataset` is read only through non-executing parsers
(never pickle or joblib). The session id is written in M4a-D3's form, because `StepContext` has no `session`. The payload travels
as base64 of its `jcs` bytes after a fixed prefix, so no artifact value is spliced into code. The `kernel_recreated` exemption is
an edit in `tools/sandbox_tools.py`, owned by M5-2k. Hermetic pack calls run in a child process with `-I` and a minimal
environment, because importing `ds_agents.config` loads `.env`. §4: serve()'s targets and the `gates.auto_approve` key map. §5:
`Use default` sends `choose` with the default option; whether a report card is sent is decided in `gates.open_gate` (M5-6).
§6.1: the ungrounded fallback also loses non-figure URLs. §6.2: a new `## Checks overridden or warned` block. §7: new rules:
the floor checks are present, a floor `skip_when` reads `args` only, SRM allocation fails closed, truth tolerances do not
depend on the seed (coverage over at least 200 seeds), plus the `ab.v1.md` and table-golden fixes. §8.2: the dev/test split
function is frozen. §8.3: the frozen trap table, scored on the positive and its twin, with calls made after binding resolution
and exclusions named. §10: the generator test path is `bench/generators/tests`. §11: the check stack's `DSA_STACK`,
`DSA_PROJECTS_VOLUME` and `DSA_PG_PORT`; the owner's stack is named `dsagents`; T5 plants the wrong figure outside any artifact;
T9 is one run per task and labelled `diag`. §12: matching ownership and acceptance edits for M5-2k, M5-12, M5-11, M5-7 and
M5-8. §13: items 9 (SRM inputs) and 10 (held-out traps). §14: why no ADR is needed for the session cost, and the ADR-0008
amendment as the candidate if that cost proves too high.

**Narrowed or rejected, and why.** M5b does not choose the five held-out traps. A hash rule computed in this revision would hold
out traps 1, 5, 10, 11 and 13, removing SRM from the PR suite, so the lead names them (§13 item 10). T9 stays at k = 1 instead of
EVALUATION §7's k = 3: a suite of fewer than 10 tasks is `diag` at any k, so three runs would add hours before 11-13 without
making T9 a gate. The SRM finding's mapping-typed `planned_ratios` and `arms.units` binding are not frozen: COOKBOOKS has no
mapping param type, and `arms.units` would amend M4b §7. Instead `stat.srm` fails closed with `error`, which gates, and both are
left to the lead (§13 item 9). The `:checks` conflict is settled by stating the cost rather than by an ADR-0008 amendment, which
stays the alternative.

**Verified in this revision:** read `config.py`'s `load_dotenv` at import, `redact.SECRET_NAME`, `compose.yaml`'s
`name: dsagents` and `DSA_PG_PORT` default, M4a-D3 and M4a-D18, M4b-D22, `engine/program.py`'s `StepContext`, `payloads.py`'s
`GateDecisionCommand.action`, `gates.py`'s `_ACTIONS`, EVALUATION §1, §4, §7 and §8, COOKBOOKS §10's Wave 1 traps (union
{1-9, 11-13, 15, 16, 18, 19, 21, 22}), and the ab golden's tolerance. Computed the Wilson lower bounds (16/17: 0.73; 11/12:
0.65). Not verified: whether `cli_cookbook.py` will import `ds_agents.config` (the file does not exist yet), and M4-5's hook
code, which is not in this tree.

## Revision 3 (2026-11-09)

Settles the same second review as `M5a.md`'s Revision 3; the architect checked each finding against the repository first.
**Changed, by section.** §0: M5b-D9's twin must give its own frozen expectation, not always `pass`. §3: every `$dataset`
binding, input or output, travels as its registered sha256 through `ExecuteRequest.inputs` and `/data/in`, never a `/work`
path; allowed kinds are `dataset.tabular` and `table.parquet`, with the parser chosen by media type; the payload is a CAS blob
(`dsa_checks_payload`) bounded by `CHECKS_PAYLOAD_MAX_BYTES`, not inline code; the round is its own durable call `checks.kernel`
(skipped by `build_notebook`, `--cells` and `repro.seeded`), reuses or acquires a `sandbox.kernel`, uses M4-5's hooks (so
`sandbox_cpu_s` is charged), and sets `mask_pii` as `sandbox.exec` does; full results go to a collected `checks.json`, and
stdout carries ids, statuses and its sha256 only. §5: banner `method_replanned:<choice>`. §6.1: `strip_urls` runs over the
whole published Markdown after the blocks, grounded or not. §6.2: the block is `## Checks overridden, warned or skipped` and
lists skips; each line names its record; in-step deviations print only for the attempt the run used; `*` deviations print the
full recomputed diff; no `reason` is printed. §6.3: `to_html(verify=...)`, banners without publisher reasons, `to_pdf` figures
keyed by published path. §7: `schema.scheme_matches_choice` on split steps; `leak.temporal_split`'s `skip_when` over the
profile; `leak.split_disjoint` in content mode over staged data; `ts.forecast_univariate`'s two undeclared tool steps become
analyst steps; goldens echo the `prereg` member; `bin2_sparse`'s fallback; trap YAML scoring data; new §7.1 ML profile
fields with detection when the param is null. §8.2: the traps suite's exit status. §8.3: rows 5, 6, 7, 15 and 16 restated
with twins and plants; the scorer reads them from YAML. §11: C1 asserts `stat.prereg_followed`; C2 needs n ≥ 10. §12: new
package M5-7p; M5-7 depends on it; acceptance additions for M5-2k, M5-11 and M5-8. §13: item 2 extended; item 10's example
corrected; new items 11 (`outcome_blind`) and 12 (how block values trace).

**Narrowed or rejected, and why.** The `skip_when` fix does not bind `time_column` from the profile: the check binds its times
from `split_spec` and uses the arg only for the skip. The `ts` tools are not declared and implemented. Rewriting the two steps
as analyst steps keeps traps 11 and 12 with no new tool package before 11-13; declaring the tools stays possible later. For
`mask_pii`, neither of the finding's two options is taken as written. Turning masking off would put raw `details` in the
journal (M4a-D10). The `application/vnd.dsa.aggregate+json` route would pass a list of `CheckResult`s through
`aggregate_ok`, which is built for aggregates and would withhold them. So the results go to a collected file, and stdout
carries identifiers only. The finding's suggestion to keep the report line to "field, locked and proposed" is taken, and the
`reason` is dropped. Cutting the reason through M4b §6.3 with no claims would have kept a cut version of the analyst's text in
the deliverable for no gain. **Corrected evidence:** trap 16's fault cannot be planted by params or profile (ab_test hard-codes
`outcome_blind: true`), so its plant is a cookbook patch on a copy.

**Verified in this revision:** a grep of `tools/registry.py` finds no `ts.` tool row (the finding ran `declaration()`; not
re-run here), and `forecast_univariate.md` names `ts.backtest_spec` and `ts.select_by_backtest`; ran the split hash in this venv
(`% 10 < 3` gives traps 2, 5, 6, 8, 10, 13, 15, 19 and 21; the five lowest give 1, 5, 10, 11 and 13); read M4a's
`ExecuteRequest` (`code` max 100,000, `inputs`, `mask_pii`), `/stage`, `DSA_INPUTS`, M4a-D10 and §4.3's bundle rule, M4b-D27,
M4b §5.1's `mask_pii` derivation, M4b §6.4's publisher-reason exclusion, `DataProfile` (`outcome_blind: Literal[True]`),
`cv_scheme.csv`, `checks.yaml`'s `leak.*` entries, and `tabular_classification.md`'s `cv_select`, `family_select` and `split`.
The payload-size figures are the finding's, checked only by arithmetic (5,000 ids of 10 characters in JSON, plus the 8,792-
character module, in base64, come to about 99,000 characters). Not verified: presidio's behaviour on the `DSA_CHECKS` line
(it holds only ids, statuses and hex), M4a's collect path for `DSA_OUT/checks.json`, and the detection rules of §7.1 on real
data (M5-7p's goldens decide).

## Revision 4 (2026-11-09)

Settles the same third review as `M5a.md`'s Revision 4; the architect checked each finding against the repository first.
**Changed, by section.** §6.2: a scheduler `*` deviation is recomputed against the first revision at or after the event's that
holds no `$steps.` string, so the lock-step case prints the acknowledged values and not the references. §7: `leak.split_disjoint`
also binds the platform-built profile and runs entity mode whenever there is an entity key (`args.key`, else the profile's
detected `groups.column`), with content mode as well; content mode's cell canonicalisation (null, UTC `Z` datetimes, infinities,
numpy scalars) and its `_row` position key are frozen; content mode gives `warn` below `CONTENT_MIN_DISTINCT` distinct contents
per row; `leak.temporal_split` reads its times from the staged rows and the profile's time column, never from `split_spec`;
`split_spec`'s scheme enum becomes concrete; every step with either floor `leak.*` check takes `profile` as an input. §8.3:
row 7 scores entity mode on a row-random holdout (fail → gate) with a group-disjoint twin (pass), and keeps its compile twin;
step (b) evaluates profile plants through the select step's inputs and `evaluate_table`, since stage 4 never evaluates
`$profile`. §9.2: the recipe compile check no longer passes a profile to `compile_plan`. §11 T6: only completed calls must
not be re-issued; an in-flight one is re-issued once with `call.reissued_uncommitted`. §13 item 3: traps 5 and 7 are restated
for the docs keeper.

**Narrowed or rejected, and why.** The content-mode `warn` is taken because, on a table with few distinct contents, identical
rows are natural repeats that content alone cannot tell from copies. It does not weaken D8. Entity mode still fails on any
shared key. The warn is printed in the published `## Checks overridden, warned or skipped` block. Above the threshold any
shared hash fails and gates, as before. The finding's suggested fallback `args.time_column, else
artifact.profile.time_index.column` is written as one `profile` binding read inside the check, not as two `$artifact` paths: a
missing path in a binding is `error` (M5a §6.2), and one whole-profile binding avoids gating every run whose profile lacks
`time_index`. Revision 3's narrowing note on `leak.temporal_split` ("the check binds its times from `split_spec`") is withdrawn,
because the trust gap it left is the one Revision 3 closed for `split_disjoint`. Trap 7's EVALUATION wording is added to §13
item 3 beside trap 5, because row 7 changed as well.

**Verified in this revision:** read `cookbooks/ml/tabular_classification.md` (`group_column` default null; the split step's
`leak.split_disjoint` binds `key: $params.group_column`; `features` depends on `split`), `skills/ml.validation_design/checks/
checks.yaml` (both `leak.*` entries bind `split_spec`), `split_spec.v1.schema.json`'s enum, `cv_scheme.csv`'s compound
`out.scheme` values, `engine/schedule.py`'s `lock()`, `plan/compiler.py`'s `CompileRequest` (no profile field) and its
`$profile` rewrite, M3b.md's L3 row and its `call.reissued_uncommitted` scope note, and `docs/EVALUATION.md`'s traps 5-7. Ran
`jcs([1.0, float('nan')])` in this venv: `CanonicalizationError`. The 16-content arithmetic (3 binary features and a binary
target) is the finding's, checked by hand. Not verified: Kapoor & Narayanan 2023's wording, which was not reread online; M4b
M4-7c's pure-half resolver, which is not in this tree.

## Revision 5 (2026-11-09)

Settles the same fourth review as `M5a.md`'s Revision 5. The architect checked each finding against the repository first.
**Changed, by section.** §3 step 2: a check round sends `timeout_s = min(86400, CHECK_WALL_S × len(entries) + 30)` and the
step seed; a `timeout`, `oom` or `lost` execute makes every check `error` (`checks_kernel_unavailable`), with no profile
step-up. §4: the phrase becomes `PolicyContext.gate_policy`; only `plan_t2`'s first compile reads `deps.gate_policy`.
`revise`, `repair` and `dsa replay --audit` use the run's recorded policy, so a replay keeps its digest when settings
change. §5: a document captioned `/plan ` records `Ingest(tier="T2")`. Under `local_only` the cards print the withheld
payload text. New banner `injection_suspect:<n>`. §6.2: a resolved tie is read as a non-tie choice with test `chosen` and
no fallback, so a correctly resolved T2 tie no longer prints `method_tie` and a false `method_deviation`. §7:
`leak.split_disjoint` decides low entropy from `Σ ln n_unique(c) >= 2 ln n_rows` (copies cannot raise it), and
`CONTENT_MIN_DISTINCT` is gone. Entity mode is skipped when `cv_choice.selected.holdout` is a time-block holdout
(`cv_choice` is bound from the platform-built input). Cell canonicalisation adds dates, times, durations, decimals, bytes
and bools, in a frozen order. `leak.temporal_split` gets its edge rules: null embargo 0, unit mismatch `error`, string
times parsed in UTC, null times leave max and min and give at least `warn`, equality fails. `cv_scheme.csv`'s `panel_time`
holdout becomes `last_time_block`. New pack tests for each. §8.2: the live runner passes `StartRun.files`. §8.3: row 5's
positive adds `schema.scheme_matches_choice` and uses a row-random holdout. Rows 5 and 7 state their fixture conditions.
The scorer checks the planted `rule_id` first, and a two-check row needs both. §11 T1: a document captioned `/plan`. §12:
M5-12 owns the additive `StartRun.files` and `Ingest.tier`. M5-11 owns their use in `commands.py` and the replay policy
line; its old dependency on M5-12 is kept. M5-2k, M5-11, M5-7 and M5-8 gain acceptance cases. §13: new items 13 (the M4b
amendments), 14 (switching detection off) and 15 (`proposed` under `local_only`).

**Narrowed or rejected, and why.** The `:checks` round's `CHECK_WALL_S` sizing is fixed, but whether M4-5's clamp to the
step's remaining `sandbox_cpu_s` can cut it below that is left to M5-2k (§13 item 2). The cardinality rule is taken with a
known residual: a table with only one high-cardinality column (support about 2n) stays below n², so a shared content there
gives `warn`, not `fail`. Two or more continuous columns fail at any realistic copy share. The `"none"` detection sentinel is
not frozen (§13 item 14), because it needs a `column_ref` change no M5 package owns. `leak.temporal_split` does not bind
`cv_choice`, because only entity mode needs it. A resolved tie with `method_used: none` gives `method_not_run`, a true
limitation; the finding was silent on that case. The check-gate and deviation cards do not read `data_policy`. The payload
is withheld at the source (M5a §7.3, §7.5), so no card code can forget it. **Corrected evidence:** none. The finding's
cardinality simulation was not re-run here, but its threshold arithmetic was checked by hand (3 continuous columns and a
binary target at n = 2,000 to 2,600 give `log_support` ≈ 23.5 against `2 ln n` ≈ 15.2 to 15.7; 3 binary features and a
binary target at n = 10,000 give 2.77 against 18.4).

**Verified in this revision:** read `cv_scheme.csv`'s rows and holdouts (`panel_time` holds out `last_time_block_per_entity`,
`time` `last_time_block`, the row order panel_time, time, group_imbalanced, group, small, imbalanced, large, default), the
shipped `no_temporal_leakage.py` (`error` on any NaN time, `warn` on an equal boundary, `gap < emb` fails, a null embargo
skipped), `tabular_classification.md` (`forecast_horizon: {type: duration, default: null}`, the split step's inputs include
`cv_choice`), `payloads.py` (`StartRun` has `attachments` only; `Ingest` has no tier; `RunRequest.files`), `commands.py`'s
`start_run` (never sets `files`), `sandboxd/contract.py`'s `ExecuteRequest` (`timeout_s` and `seed` required), and M4b §3.1,
§3.4 and §6.4. M4b §6.3's unit rule traces a `%` token by `x × 100`. Not verified: pyarrow's `date_as_object` default and its
`Decimal` mapping (the finding read the Arrow docs; pyarrow is not in this venv, and the frozen list does not depend on it),
the citations in the `panel_time` change beyond the row's own `source` column, and M4 code that is not in this tree (the
ingest handler, M4-7r's `_audit`, M4-5's clamp).

## Revision 6 (2026-11-10)

Settles the fifth security, methodology and correctness review of M5a and M5b, and applies the lead's rulings of
2026-11-10 (`M5a.md`'s Revision 5 block). The architect checked each finding against the repository first. **Changed, by
section.** §5: under `local_only` the deviation card prints `proposed withheld: data_policy local_only` from
`DeviationBody.proposed_withheld` (ruling (7)), and a `*` gate's diff arrives with `-> withheld` lines. §7:
`leak.split_disjoint`'s low-entropy rule uses the collision entropy `Σ_c H2(c)` against `CONTENT_FAIL_FACTOR·ln n_rows`
(factor 2, the methodologist's constant under ruling (9); formula frozen), and gains two clean-data goldens. Its
`cv_choice` binding resolves only from a `tables.evaluate` producer, else null. `pandas.NA` canonicalises to null.
`leak.temporal_split` gains `no_time_column` and `unparseable_time` errors, plus the numeric-embargo note. §7.1:
`ProfileArgs` gains `target`, `time_column` and `group_column`. Time detection is a dtype rule plus a fixed ISO regex, and
numeric columns are never detected. `target` stays in `DataProfile` as an additive pooled statistic. `outcome_blind` stays
`Literal[True]`. A profile-filter rule for the three new `column` fields is owned by M5-7p. §8.3: row 5's clean twin is
stated in full. §12: M5-2k owns the `:checks` pattern in all three files and gains acceptance cases. M5-11 owns
`engine/ingest.py`'s tier line, not a clause in `commands.py`, and refuses a `StartRun` whose file ref names another
project. M5-7p gains the filter edit, its dependencies and a golden. M5-8's row 5 twin and M5-12's withheld-card golden
are added. §13: items 1, 6 and 15 settled; item 11 restated.

**Narrowed or rejected, and why.** The `StartRun` blob-existence check is not frozen. `PumpContext` has no CAS handle
(`commands.py`), and the CAS is global by sha256 (`cas.py` `has(sha256)`), so the project check is the guard. A missing blob
fails at intake's read (M1's `BlobNotFound`; M4-7's intake is not in this tree, so this was not checked). The loader
refusal (L006) for an agent-produced `cv_choice` is not added: a pack entry cannot see which step will bind it. The
runner's null resolution covers every path. The `:checks` edit goes to M5-2k rather than W0c, despite ruling (9)'s "at
W0c", because the three files are M4a's until M4a closes; this is listed for the lead. The ruling's separate artifact for
the target is not built: its premise was wrong (above), and the lead confirms at freeze, with the alternative shape stated
in §7.1. **Corrected evidence:** none. Every claim the findings ran was re-run here and matched.

**Verified in this revision:** read `sandboxd/contract.py:134`, `sandboxd/app.py` `_h_interrupt` (its own copy of the
pattern; `out_dir` from the cell id at line 1113), `kernel_agent/session.py:47` and `:121`, `engine/commands.py`
(`PumpContext` fields; `_start_run`; `ingest` only in `KINDS`), `payloads.py` (`RunFile.ref`, `StartRun`, `Ingest`),
`artifacts/cas.py`'s methods, `policy/data_policy.py:409-462` and `:497-503`, `plan/ir.py` (`Frozen` is `extra="forbid"`),
`cookbooks/ml/tabular_classification.md` (the profile step's args, `outcome_blind_profile: false` as a pre-registration value
only, the `$profile.target.*` reads), M4b-D18, M4b §3.4, §7 (`ProfileArgs`, `OutcomeProfile`, the additive-fields note), and
`tools/registry.py` (`mlflow.mirror`, no `mlflow.log`). Ran in this venv (pandas 3.1.0, numpy 2.5.4, Python 3.12.13,
`-I`, TMP in the scratchpad; `scratchpad/m5contract/r6v/checks.py`): `pd.to_datetime` of `[52000, 61000, 48000]` gives
0 NaT; `date.fromisoformat` accepts `20240101`, `2024-W05` and `19991231`; `pd.isna(pd.NA)` is True and `pd.NA is None`
False. On clean data with a 20 % row-random holdout, Revision 5's rule fails 200/200 zero-inflated seeds (n = 2,000) and
190/200 Likert seeds (n = 150), and the H2 rule fails 0 of each. With 5 %, 12 % and 30 % planted copies of 3 continuous
columns plus a binary target (n = 2,000), both rules fail 50/50 seeds. Not verified: whether a `tables.evaluate` input may
read a `$steps.` path at run time (only the alternative shape needs it); M4 code that is not in this tree.

## Revision 7 (2026-11-10)

Settles the same sixth review as `M5a.md`'s Revision 7. The architect checked each finding against the repository first.
**Changed, by section.** §4: the section owns `engine/orchestrator.py` only. `serve()` builds the `Worker` with
`replanner=PlanReplanner(...)`, because `production_deps` returns `RuntimeDeps` and cannot set it, and the settings read
sits in `serve()`/`_default_program`, where `questions.timeout_s` is read today. §5: the deviation card withholds either
side by its own flag (`locked_withheld` is new). A `*` diff shows or withholds each side by M5a §7.5's type rule, and the
gate texts are fixed. §7, `leak.split_disjoint`: the frozen residual now names the narrow table (fewer than about two
high-cardinality columns gives `warn` on copies), with a pinning golden. §7, `leak.temporal_split`: a time column of
`datetime.date`/`datetime.datetime` objects is a datetime column, matching §7.1's detection. This covers a parquet
`date32` read with pyarrow's default `date_as_object=True`, which would otherwise have been `unparseable_time` and gated
clean runs. A date32 golden and its row-random twin are added. §7.1: the `none` profile layout is an additive amendment
of M4b §7's layout rule, so the shipped ML profile step (no outcome, arm or value columns) no longer ends `profile_args`.
§12: M5-11 drops `cli_serve.py`, owns the `serve()` lines and gains a Worker case. Its ingest line builds
`RunRequest(..., tier_forced=…)`. It gains the missing-blob intake case (Lead ruling 2 (7) named M5-12, which cannot reach
intake's read). M5-7p owns the `none` branch and gains a through-the-tool case. M5-12's card golden gains the `alpha` and
`locked_withheld` cases.

**Narrowed or rejected, and why.** The `none` layout is narrowed from the finding's "none of `outcome_column`,
`arm_column` and `value_columns`". It also requires no `unit_column`, no `declared_outcome_type` and no `paired: true`, so
an A/B step with a forgotten metric still fails `profile_args` instead of profiling silently. The lead's ruling (7) text
in `M5a.md` is left as recorded; the correction is this row. **Corrected evidence:** none. The H2 residual was re-run
here, and the golden's 6-decimal-normal variant was run as well.

**Verified in this revision:** read `M4b.md:712-735` (`ProfileArgs`, the layout rule), the `profiler.profile` args of
`cookbooks/ml/tabular_classification.md:47` and `cookbooks/stats/ab_test.md:53`, `orchestrator.py:223-260`,
`lifecycle.py:174-175` and `commands.py:254-259`. Read online, the pyarrow `Table.to_pandas` docs: "date_as_object …
default True. Cast dates to objects". Ran in this venv, with TMP in the scratchpad: the reviewers' `r7/h2.py`, 50 seeds
each. One continuous column plus target gives warn 50/50. The reviewers' mixed table gives warn 50/50 at 5 % and at
30 %. Two continuous columns give fail 50/50, and three give fail 50/50. `r7/h2b.py`, a 6-decimal normal column plus
categoricals with 30, 3 and 2 levels plus target at 5 %, gives warn 50/50 (log_support 13.4 against 15.3). Not verified:
whether `pandas.read_parquet` passes `date_as_object` through to pyarrow unchanged (the rule covers either dtype), and
M4 code that is not in this tree (`services/profiler.py`, the ingest handler, intake's blob read).

## Revision 8 (2026-11-10)

Settles the same seventh review as `M5a.md`'s Revision 8. The architect checked each finding against the repository
first. **Changed, by section.** §3 step 1: each `$dataset` name appears once in `ExecuteRequest.inputs`. W0a's
`contract.py:147-152` refuses repeated names, and on a split step `leak.split_disjoint` and `leak.temporal_split` both
bind `dataset` and `holdout_keys`, so the literal rule would have built an invalid request, and neither floor leak check
would have run. §5: the deviation card's withheld-flag branch ships in M5a's W0c-g, and M5-12 builds the rest. §8.3: trap
6's positive fixture needs at least three high-cardinality features, so the frozen rule can reach `fail`. §12: M5-2k's
changed-pack case is D3's attempt failure, which runs no check, and M5-2k gains the shared-binding case. M5-12 owns the
regenerated `gate_card.v1.json` and `test_gate_cards.py`'s golden expectations. Its §5 buttons and texts change cases that
golden pins byte for byte, and its acceptance now excepts that golden. M5-7p owns the `none` branch of `outcome_and_arms`
in `design.py`, the function `cli_cookbook` loads by path, and gains a by-path case.

**Narrowed or rejected, and why.** The `leak.split_disjoint` estimator finding asked for no contract change, and none is
made to the frozen formula (Lead rulings 2 (6)). Only the trap 6 fixture constraint is added. The U-statistic candidate
goes to the M5-7 methodologist with the `CONTENT_FAIL_FACTOR` question. It trades the narrow-table miss for 4/50 false
`fail`s on one clean continuous column, which is a real cost. M5-7p's `design.py` ownership is worded "wherever M4-7p put
the layout check", because that code is not in this tree. **Corrected evidence:** none.

**Verified in this revision:** read `sandboxd/contract.py:139-152` (`inputs` and `_unique_names`), §7's two leak bindings,
M4b's M4-7p row (`outcome_and_arms` in `design.py`, which `profile` uses) and M4-7c row (`cli_cookbook` loads `design.py`
by `spec_from_file_location`), and `images/ds-py/dsa_kernel/` (only `pii.py` and `show.py` exist). The trap 6 bound is
arithmetic: the plug-in H2 of an all-distinct column is −ln(n·(1/n)²) = ln n. The narrow golden's support is about
ln 2000 + ln 30 + ln 3 + 2·ln 2 ≈ 13.5, against 2·ln 2000 ≈ 15.2. Not run: the reviewers' `r8m/h2u.py` simulation (its
counts are theirs).

## Revision 9 (2026-11-23, the lead, after M5-7p's build and review)

1. **§7.1's column types.** `TargetProfile.column` and `PresenceProfile.column` are `ColumnName` (the type `ProfileArgs`
   already uses), not `NameStr`: `NameStr` (`^[a-z][a-z0-9_]*$`) refuses real headers such as `Churn` or `Revenue (USD)`,
   which M4-7p keeps verbatim. Every emitted column name is cut to 256 characters, as `_columns` cuts them.
2. **`target.class_min_share` under `redacted`** is a pooled statistic: the filter nulls it when `min(smallest units, the
   target column's own min(n_rows, n_non_null))` is below `small_cell_n`, and when the target column is missing (fail closed),
   as it nulls the pooled outcome statistics (M4a Revision 18).
3. **The mirror `_DataProfile` in `policy/data_policy.py`** gains the six fields itself: importing `services.profiler` there
   is a cycle (data_policy -> profiler -> sandbox_tools -> data_policy).
4. **`tests/services/test_profiler.py`** (M4-7p's, closed) loses the `{}` case of the inconsistent-layout test: under
   Revision 7's `none` layout, `{}` is valid. The lead acknowledges this one edit outside the row.
5. **For M5-7** (found while scoping, not M5-7p's): the shipped `cookbooks/ml/tabular_classification.md` does not compile
   at T2 (C012 on `features`' `leak.preprocessing_in_pipeline` and on `split`'s `leak.split_disjoint` and
   `leak.temporal_split`), and `skills/ml.model_family` (its `model_family.csv`) is absent. Both are M5-7's to fix.

## Revision 10 (2026-11-23): M5-11's M5a bindings, B-78, T1 replans and `gate_policy`

This is the revision that M5a's Revision 17 requires before M5-11's design check (M5a.md:6475-6484). M5-11's scoping on W
(c88b3bb) found the package not ready. Two of its blockers are M5-2k and M5-12, which are being built now and are not
re-planned here; the third is this revision. Items 1 to 6 restate M5a rulings in M5b's terms, items 7 to 10 are rulings,
and item 11 amends 12's M5-11 row. "Ruling <n>" alone means Revision 17's M5-5 ruling <n>; the M5-1 rulings of Revision 12,
the M5-4 rulings of Revision 18 and the M5-6 rulings of Revision 19 are named as such. This revision only appends. Where it
differs from §4 or §6, it wins.

### Restated: what M5a binds M5-11 to

1. **The renderer names** (ruling 11; amends §6.3's call names). The calls are:
   - `render.markup.to_html(markdown, *, verify, figures, banners) -> bytes`;
   - `render.markup.unavailable_figures(markdown, *, figures) -> int`;
   - `render.markup.visible_text(html) -> str` and `render.markup.markup_text(markdown) -> str`;
   - `render.pdf.to_pdf(html, *, figures) -> bytes`, which raises `render.pdf.RenderError` (a `ValueError`);
   - `render.verify.ReportVerify`.
   These are render/markup.py:189-222, render/pdf.py:108 and :178, and render/verify.py:74. `render.to_html` does not exist:
   render/__init__.py re-exports verify's names only. The `figures` of `to_html` and `unavailable_figures` maps each
   published figure's alias to its relative path, and `to_pdf`'s maps those paths to the figure bytes. Every figure passed
   `media.png_ok` first (rulings 17 and 20). Ruling 21 applies: `strip_urls`, the card's marker, `unavailable_figures`,
   `to_html`, `visible_text`, `markup_text` and `to_pdf` each run through `asyncio.to_thread`.

2. **§6.1 and §6.2 as one pipeline, for each `report.md` deliverable `<name>` of a plan with `critic.grounding`** (rulings
   16, 17 and 25; 5F3, 6S1, 6S2; amends §6.1, §6.2's line forms and §6.3's `to_html` input). Steps a to i:
   a. **Base text.** It is the bytes of `<name>_grounded` when the grounding step succeeded and wrote that output.
      Otherwise it is `trace_numbers(scrub_text(<the report text>), sources)[0]`, with the degradation `ungrounded_report`.
   b. **The blocks.** Three blocks, in this order:
      - M4b §6.4's limitations block;
      - `## Checks overridden, warned or skipped`;
      - for a plan with a pre-registration, `## Deviations from the pre-registration`.
      Each block ends with a blank line. Each value a 6.2 line quotes is written escaped. That covers a check's stored
      filtered message, a deviation line's path, and its locked and proposed JSON. The escaping:
      - `\`, `[` and `]` get a backslash;
      - `&`, `<` and `>` become `&amp;`, `&lt;` and `&gt;`;
      - each CR and each LF becomes a space.
      A check line's suffix is written `\[check:<result_sha256[:12]>\]`.
   c. **Assembly.** `text = scrub_text(<the blocks> + "---\n\n" + <base text>)`: the separator is a fixed thematic break
      line and a blank line.
   d. **URLs.** `result = strip_urls(text, figures=F)[0]`. `F` is the set of aliases (`art://<p>/<run>/<step>/<name>`,
      never identity refs) of the producer step's bound `figure.png` inputs: rule 1's set, the one M5-4 passes
      `match_numbers`. `strip_urls` fails closed when its result is the single marker line `(url removed)`. In that case the
      result is `strip_urls(<the blocks>, figures=F)[0] + "---\n\n" + "(url removed)\n"`, and the degradation
      `report_unclean` is added.
   e. **The `.md`.** It is the publisher's neutralisation (`_neutral`) of `result`, registered as `<name>_published`, as at
      T1.
   f. **The HTML.**
      - `verify` is `ReportVerify.model_validate_json(<name>_verify)` on the grounded path. A blob that does not validate
        gives `verify=None` and the degradation `verify_invalid`, and the pass goes on (ruling 15). The ungrounded fallback
        passes `verify=None`.
      - With `P` the published mapping, `unavailable_figures(result, figures=P) > 0` adds the degradation
        `figure_unavailable` (rulings 5 and 17). Then `html = to_html(result, verify=verify, figures=P, banners=B)`.
      - `B` is `sorted(set(...))` of: the reasons M4b §6.4 puts in `report.md`, every `service: publisher` reason excluded;
        each `method_replanned:<choice>`; and this report's `verify_invalid`, `figure_unavailable` and `report_unclean`.
        `to_html` and `unavailable_figures` always get `result`, never the neutralised `.md`, whose images are text.
   g. **The re-check** (ruling 25, V1, 5C2, 5R1).
      - `t` is `"\n".join` of five texts: `visible_text(html)`; `markup_text(result)`;
        `visible_text(to_html(<the .md>, verify=None, figures={}, banners=()))`; `markup_text(<the .md>)`; and, under
        `cloud_ok` only, the text this report would give `result_t1_card` (item 4). That last text is built for every
        report.
      - When `scrub_text(t) != t`, none of the report's `.md`, `.html` and `.pdf` is written, registered or sent. The card
        does not quote that report. The degradation is `secret_suspect:<step>.<name>`.
   h. **The PDF.** `to_pdf(html, figures=<the bytes keyed by P's paths>)`. When it raises `RenderError`, no `<name>_pdf` is
      registered and the degradation `pdf_unavailable` is added. The error's text is a fixed code, and nothing more is
      logged (ruling 5). §6.3's rule stands: when M5-5's determinism test was not green at close, `to_pdf` is not called
      and `pdf_unavailable` is added.
   i. **Files.** `<step_id>/<name>.html` and `.pdf` are registered as `<name>_html` (kind `report.html`) and `<name>_pdf`
      (kind `report.pdf`) and listed in `manifest.json`. They are written outside the deliverable loop. Writes are
      write-once, so a retry rebuilds the same bytes. A deliverable that a plan declares with kind `report.html` or
      `report.pdf` still publishes as `<name>.bin`, `application/octet-stream` (ruling 23).
   Each degradation of steps a to h, other than `ungrounded_report`, appends one `service.degraded {service: renderer,
   reason: <code>}` per report, with actor `service:publisher`. The pass passes it to the result card's degradations
   itself: the events the pass read at its start are not re-read, so a retry gives the same bytes. The codes are
   `verify_invalid`, `figure_unavailable`, `report_unclean`, `secret_suspect` (the event's reason; the banner is
   `secret_suspect:<step>.<name>`) and `pdf_unavailable`. M5-12's banner list holds them, and `figure_invalid:<step>.<name>`
   (ruling 23), by M5a rulings 5, 15, 16 and 25. M5-12 is not re-planned here.

3. **Sending** (ruling 26 as its erratum amends it; M4b-D28). `<name>_html` and `<name>_pdf` go out as `tg.document` only
   through the publisher's existing gate, `policy == "cloud_ok"`. Under `local_only` and under `redacted`, no
   `tg.document` is enqueued, the renders included, and the card counts the kept files as it does today.

4. **The T2 card text** (ruling 25, V2, K4, 5R1, 5F1; amends M4b §8 at T2, which keeps "without the Limitations block").
   For the first report that the pass writes and does not withhold:
   1. `strip_urls(scrub_text(<base text>), figures=F)[0]`, without the 6.2 blocks;
   2. then, on the card only, each bare URL of S1's forms becomes `(url removed)`, in code spans and code blocks too, a
      figure's `art://` alias included;
   3. then `cards.cut_text`.
   Only under `cloud_ok`, as at T1.

5. **The T1 path** (Revision 12's M5-1 rulings 20 and 26; ruling 25's T1 half; the O7 residual). These are the only T1
   changes. §6.1's "Plans without `critic.grounding` (T1) are unchanged" is amended by them alone.
   - **Prompt pins** (M5-1 ruling 20). Intake's T1 `CompileRequest` passes `prompts=prompt_digests(<charters dir>)`
     (agents/prompts.py:45). `T1Support` gains `charters_dir: Path | None = None`. `None` means the package's
     `agents/charters`, as `RuntimeDeps` resolves it (runtime.py:1374), so production and `dsa replay --audit` pin the
     files the runtime reads. The T1 compile goldens move in M5-11's commit, which regenerates and lists every golden whose
     digest moves. At c88b3bb no test pins a T1 intake digest by value: a grep of tests/agents, tests/engine (cli_replay and
     orchestrator) and tests/e2e for a 64-hex literal finds only tests/agents/test_profiles.py, which is not a compile.
   - **The publisher, per T1 `report.md` text, in this order** (amends M4b §6.3's input):
     - the anchors are stripped: each match of `\[\^[a-z][a-z0-9_]*\]` is removed (M5-1 ruling 26);
     - then `scrub_text` runs (ruling 25: the live fix and B-89 both landed without it, publisher.py has no scrub, and the
       item had no owner left);
     - then `trace_numbers` runs, and the limitations block and the neutralisation follow, as today.
     The strip comes first so that a number it joins (`1[^a]2` gives `12`) is traced or cut, never published untraced. The
     scrub follows the strip, so a secret the strip joins is seen.
   - **The T1 re-check** (closes the residual that the lead accepted "until M5-11", M5a.md:6487-6495). After the `.md` is
     built, `t` is `"\n".join` of `visible_text(to_html(<the .md>, verify=None, figures={}, banners=()))`,
     `markup_text(<the .md>)` and, under `cloud_ok`, the card text built for that report. When `scrub_text(t) != t`, the
     report's `.md` is not written, registered or sent. The card does not quote it, and the degradation is
     `secret_suspect:<step>.<name>`, with item 2's event. T1 renders no HTML or PDF.
   - T1 keeps its links (the live fix's rule) and its `.md` neutralisation. Two named items stay with the lead at the
     design check: a bare domain, and a URL in code in the PDF (M5a.md:6496-6504).

6. **`production_deps`' constructors** (Revision 18's M5-4 ruling 8; Revision 19's M5-6 ruling 6; §4).
   - Paths. Once per call: `root = paths().cookbooks.parent`, the root `load_catalogue` reads; and
     `charters = Path(runtime.__file__).resolve().parent.parent / "agents" / "charters"`, `RuntimeDeps`' own default.
   - It sets:
     - `checks=CheckRunner(catalogue, kernel=SandboxChecks(root))`, with M5b §3's `SandboxChecks(content_root)`;
     - `critic=ResultsCritic(catalogue, content_root=root, charters_dir=charters)`;
     - `grounding=GroundingPass(charters_dir=charters)`;
     - `method_select=functools.partial(select_method, timeout_s=14400)`, which `serve()` rebinds with
       `method_choice.timeout_s`.
   - `RuntimeDeps.content_root` and `charters_dir` stay `None`; they resolve to the same paths. The two `report.render`
     lines stay as M5-5 added them (ruling 22). The signature is unchanged.
   - Frozen, in `agents/intake.py`:
     ```python
     @dataclass(frozen=True)
     class T2Support:            # built by orchestrator._default_program and by cli_replay._audit
         planner: PlannerDeps    # agents/planner.py (M5-6 ruling 6); its gate_policy is the run's T2 policy (item 9)
         runtime: RuntimeDeps    # what runtime.attempt_calls(ctx, deps, *, next_seq) takes; its catalogue is plan_t2's
         policy: PolicyContext   # orchestrator._policy_context(); plan_t2 replaces its gate_policy with planner's
     # IntakeProgram(*, acomplete=..., t1=..., t2: T2Support | None = None); None keeps tier_unavailable:T2
     ```
   - The `PlannerDeps` that `serve()` builds:
     - `charters_dir=charters`;
     - `gate_policy=<item 9>`;
     - `select=<the rebound method_select>`;
     - `images=_current_images`;
     - `params_timeout_s=<questions.timeout_s>`, as for T1.
   - `plan_t2`'s `PlannerError` ends intake's attempt `error` with `str(error)`, keeping the classified finish (M5-6
     ruling 3). `cancelled` fails the attempt as T1's `not_sure` does (M5-6 ruling 6).

### Rulings

7. **B-78: the T1 rule before `CheckRunner` runs for every run** (M5a.md:2925-2933).
   - Facts.
     - CONSENSUS D8 ("SRM or leakage flags gate at any tier") and M5-D7 need the checks at T1. Every stable T1 cookbook
       carries `gate` and `abort` entries: stats/ab_test.md:56-58, :89 and :123; ts/forecast_univariate.md:53-54, :67, :80
       and :110. M5-D15 runs the critic at every tier. So `deps.checks` is set for every run, as §4 says.
     - At T1 no step declares `claims` (compiler.py:126-127, :1244). The resolver's computed rule (`runtime.computed`,
       runtime.py:2273-2286) therefore marks every upstream agent JSON `not_cell_derived`.
     - `report.numbers_traced` takes values only from a source with no problem (checks/report.py:251). Under it the T1
       `memo` step, whose numbers cite `analyze.analysis` (stats/ab_test.md:126-145), and its forecast twin
       (ts/forecast_univariate.md:140) would fail on every cited number and end in `ask_owner`.
     - Each other report check accepts `not_cell_derived`: `citations_resolve` and the critic (checks/claims.py:893;
       agents/critic.py:981).
   - Ruling.
     - At T1, the step loop does not run `report.numbers_traced`. The runtime treats it as it treats a check with no
       runner: it calls `unavailable(spec.id)`, which appends one `check.warn` with detail `check not available until
       M5-2` per attempt.
     - That detail is the one `publisher.degradations` keys on (publisher.py:97, :258-264), so every T1 report that
       carries the check shows `checks_not_run:report.numbers_traced` in its limitations block and on its card. The
       detail's text is left as it is: changing it would need a new code in the publisher.
     - Every other check, the floors and the critic run at T1.
     - The runtime change is one condition in `run_checks` (runtime.py:2362):
       `... or (self.plan.tier == "T1" and spec.id == "report.numbers_traced")`.
   - Why this keeps the guarantee.
     - At T1, "every number in a deliverable traces" is held by M4b-D25's floor. The publisher keeps only numbers that
       trace to a journaled cell output, to a collected JSON artifact whose registered lineage has `cells`
       (publisher.py:127, :442-446), to the params or to the request. Every other number is cut and listed. No
       model-written number is published as traced.
     - Running the check at T1 would add no guarantee. It would fail numbers that the floor can trace.
   - Not taken.
     - (a) Running it as built: it breaks every stable T1 A/B and forecast memo on a false failure.
     - (b) Counting T1 agent JSON as computed: M5a refused it, because a model-written `result.json` would count as cell
       data.
     - (c) Turning every check off at T1: it weakens D8 and M5-D7.
     - (d) Declaring `claims` at T1 in the compiler: it moves T1 plans, digests and budgets, and is outside M5-11.
   - Upgrade path (backlog, the lead): a T1 resolver that reads a producer's registered `cells` lineage, as the floor does.
     It needs a database read in a step, which M5-D11 avoids, so it is not taken now.

8. **T1 replans** (M5a.md:4916; M5-3 ruling 5).
   - Ruling. T1 does not get 9.1's replan exception. `serve()`'s Worker carries one tier-blind `PlanReplanner`, and T1
     keeps M3a's recorded-choice rule.
   - What happens at T1. A T1 step exhausted with `on_exhausted: replan` gets `repair`, which returns None in every T1
     case:
     - the failed step reads a run-time choice: every Wave 1 table reads `$profile`, and §10.5 says such a failure gives
       None;
     - or the step reads a compile-time choice: the `replan` record is then C007 at T1 (M5-3 ruling 5), and `repair`
       returns None for an `Invalid` (planner.py:509-510).
     The run fails `replan_failed:<step>` (substrate_reconciler.py:1395-1397), as M4b-D24's "no replanner" did.
     `load_parent` works on a T1 parent, because T1 intake registers `selection` (intake.py:537-549). Its refusals are the
     named `ReplanUnavailable` (M5-6 ruling 6).
   - Why. It keeps T1 deterministic and unchanged, needs no tier guard and no planner.py edit, and is fail-closed: a T1
     run never switches method without the gate T2 has.
   - Not taken: the exception at T1. It needs a T1 compiler change outside M5-11, and it auto-approves a method switch by
     tier (T1 has no plan review).

9. **Where `gate_policy` lives** (M5a.md:4898-4903; X4 (h)).
   - Ruling. Only in `PlannerDeps.gate_policy`. `RuntimeDeps` gains no field, so there is no `engine/runtime.py` hand-over
     for it. This supersedes M5a's residual "M5-11 adds `RuntimeDeps.gate_policy`" and §4's last sentence ("Intake's T2
     branch reads `gate_policy` from the deps it is given": those deps are `T2Support.planner`).
   - Facts.
     - `plan_t2` reads only `deps.gate_policy` (planner.py:288).
     - Every later compile uses `parent.policy`: `repair` (planner.py:509) and the reviser (plan_reviser.py:80).
     - No module reads a gate policy from `RuntimeDeps`. A grep of src/ for `gate_policy` finds only these other readers:
       the compiler, which copies `PolicyContext.gate_policy` into `PlanRevision.policy` (compiler.py:1503), and the CLIs'
       own contexts (cli_plan.py:76, cli_cookbook.py:333).
   - Why this is fail-closed. `PlannerDeps.gate_policy` has no default (planner.py:113), so a T2 support cannot be built
     without the setting. A `RuntimeDeps` field would need one, as every field after `catalogue` has (runtime.py:428-442),
     and a forgotten setting would then compile under that default.
   - The setting. `gates.auto_approve` must be an object with exactly the keys `max_usd`, `max_level`, `confirmatory` and
     `report_auto_window_s`, the keys 0050 seeds. A missing or an unknown key raises `OrchestratorConfigError` naming the
     key. The values go through §4's key map into `GatePolicy(...)`; `degrade_banner_after` keeps its default.
     `GatePolicy`'s `ValidationError` is a `ValueError`, so `serve()` already turns it into exit 2. `dsa replay --audit`
     builds `T2Support.planner` with §4's recorded policy.

10. **A `locked` key's own line break** (ruling 16, 5F3; M5a.md:6482-6484, :6945-6950).
    - Facts. `prereg_diff` dumps every value with `json.dumps`, so no value holds a raw line break. A path holds one only
      through a `locked` key: `Preregistration.locked` is `dict[str, Json]` (plan/ir.py:380), and hypothesis ids are
      pattern-bound.
    - Ruling.
      - M5-11 calls `state.prereg_diff(L', P', limit=None)` with copies of the two pre-registrations (`model_copy(update=
        {"locked": ...})`), each `locked` key having every CR and LF written as a space. It then splits the result at its
        line breaks, which now only end lines, and escapes each line as item 2b says.
      - When that renaming maps two distinct keys of the two sides together to one key, the pass raises
        `PublishError("prereg_key_collision")`. A collision would otherwise merge or hide a diff line. The pass rolls back
        and retries, and the third failure appends `publish_failing` with its banner (named, never a dropped line).
      - `engine/state.py` is not edited, and nobody takes it by hand-over.
    - Not taken.
      - Editing `prereg_diff`: it is M5-10's, it changes the frozen 10.3 line and the deviation gate's prompt, and it
        needs a hand-over.
      - Splitting the joined text: it turns a key's fragment into a phantom deviation line.

### 11. M5-11's row, amended (12; replaces the Owns cell, adds to the Acceptance cell)

**Owns** (the files that need no hand-over first, then the hand-over):
- `agents/intake.py`: the T2 branch, `T2Support` and `IntakeProgram`'s `t2` keyword; `T1Support.charters_dir` and the T1
  `CompileRequest`'s `prompts=` (item 5).
- `engine/orchestrator.py`: `production_deps`' registrations and constructors (item 6). In `serve()`/`_default_program`,
  only §4's settings read, the `T2Support` build and the `Worker(..., replanner=PlanReplanner(context=_policy_context(),
  load_parent=planner.catalogue_loader(...)))` argument.
- `artifacts/publisher.py`: §6 at T2 (items 1 to 4 and 10), and at T1 item 5's strip, scrub and re-check only.
- `engine/commands.py` and `engine/ingest.py`: as Revisions 5 to 7 state.
- `cli_replay.py`: `_audit`, `_default_program` and `_t1_support`, for the T2 support and §4's recorded policy only.
- Any golden whose digest item 5 moves, regenerated and listed in the commit.
- The tests: `tests/agents/test_intake_t2.py`, `tests/artifacts/test_publisher_t2.py`,
  `tests/engine/test_production_deps_m5.py`, `tests/engine/test_commands_m5.py` and (new)
  `tests/engine/test_runtime_t1_checks_m5.py`.
- **By hand-over:** `engine/runtime.py`, item 7's one condition in `run_checks` only. It replaces the `gate_policy` field
  hand-over that M5a's residual gave M5-11 (item 9). The lead hands it over when no other package holds the file.
- Not owned: `engine/state.py` (item 10) and `agents/planner.py` (item 8).

**Acceptance gains:**
- **T1 checks (item 7).** A T1 `memo` whose number cites an upstream agent `result.json`, with `deps.checks` a
  `CheckRunner`, gets no fix round from `report.numbers_traced` and one `check.warn report.numbers_traced` per attempt, and
  its published report lists `checks_not_run:report.numbers_traced`. The same step at T2 runs the check, which fails. A
  failing `stat.srm` at T1 opens the in-step review gate (D8).
- **T1 replans (item 8).** `repair` over a T1 parent returns None both for a failure on a run-time choice and for a
  compile-time choice with `next_alternative` (C007). A `serve()` Worker's replanner is the same `PlanReplanner` whatever
  the tier.
- **`gate_policy` (item 9).** `gates.auto_approve` with a missing or an unknown key fails start naming the key. `T2Support`
  cannot be built without a policy. `RuntimeDeps` has no `gate_policy` field.
- **T1 path (item 5).** A T1 compile of `stats.hypothesis_test` pins `charter:analyst`, `desk:analyst.statistics` and
  `protocol`. A T1 report holding `0.69[^g]` publishes `0.69` with no `[^`. One holding `1[^a]2` cuts or traces `12`. With
  `DSA_TEST_TOKEN=abcdefgh12345678` set, one holding the literal value publishes `[redacted:DSA_TEST_TOKEN]`, and one
  holding `&#x61;bcdefgh12345678` in body text publishes no `.md`, names `secret_suspect`, and is not quoted on the card.
- **Prompt pins after a deploy.** A T1 run whose charter changed after compile fails `prompt_changed:<name>`.
- **The pipeline (items 1 to 4).** Ruling 16's cases:
  - an ungrounded base text ending in `<!-- x`, and one on which `strip_urls` fails closed, each keep the limitations and
    checks blocks in the `.md` and the HTML; the fail-closed one appends `report_unclean` and shows its banner;
  - base texts whose first line is `- x`, or is indented by two or by four spaces, render after the blocks exactly as they
    render alone;
  - an overridden `report.prereg_adherence` whose message holds `<value>` keeps its line, `<value>` shown as text;
  - with a base text that defines `[check:<sha12>]:`, the suffix stays text.
- **Verify and figures.** An invalid `<name>_verify` gives an HTML with no Sources value and names `verify_invalid`. A
  reporter with a bound `figure.png` input that is no deliverable, and one whose input `png_ok` refuses, each give
  `[figure unavailable]` and `figure_unavailable`. A fake `to_pdf` raising `RenderError` gives no `<name>_pdf`,
  `pdf_unavailable`, and an event holding the code only.
- **Ruling 25's M5-11 cases, on the grounded path and the ungrounded fallback.** `&#x61;bcdefgh12345678` in body text, in
  a `#claim-` link target, in an image's `#claim-` target, or as a defined full-reference image label, gives none of the
  three files, `secret_suspect`, and no card quote. In a deviation's proposed value it is published as written. In a link
  title only, the `.md` and HTML hold neither the title nor the value.
- **The card.** An ungrounded report's card quotes no target for `[d](https://e.invalid/?v=0.6912)`, and no `e.invalid`
  for that URL in backticks. With three warned checks, the card starts with the report's first line.
- **Concurrency.** During a publish whose fake `to_pdf` sleeps in its thread, a concurrent task runs.
- **Sending.** A `redacted` T2 publish, and a `local_only` one, enqueue no `tg.document`.
- **Deviation keys (item 10).** A `locked` key holding a line break prints its path with a space on one line.
  `locked.{"a\nb": 1}` against `{"a b": 1}` raises `prereg_key_collision`.
- **A ruling 23 case.** A deliverable of kind `report.html` registered as `text/html` publishes as `<name>.bin`.

### For the lead (not ruled here)

- **M7-5b's residuals** (rulings 4 and 26), recorded as M5a asks:
  - claim text in `<name>_verify` is untraced and is rendered as text only;
  - under `local_only` the console serves neither `<name>_verify` nor `<name>_html`;
  - `<name>_html` is shown only in an iframe sandboxed without `allow-scripts` and `allow-same-origin`;
  - a registered media type is never used as a Content-Type.
- **Still due at M5-11's design check** (the lead's items in M5a.md:6496-6528): a bare domain, a URL in code in the PDF,
  mdurl's scheme tables, the total across figures, and a sandboxed renderer. Before the first live render: the Linux
  image's determinism, no-temp-file and memory runs, and `.env.orchestrator` holding no `SOURCE_DATE_EPOCH` or `RL_*`.
- **Consequences of item 7.**
  - B-77 (an approved α deviation at T1 ends in fix rounds, M5-1 ruling 27) becomes live with the checks wired at T1. Its
    deadline is no later than M5-11 (M5a.md:4889).
  - T1 runs now spend kernel check rounds inside their 5-minute cap. The live table shows whether a stable T1 cookbook
    still fits.

### Verified in this revision

Only this file was written. There was no network, no Docker, no git write and no test run (a docs-only lane).
- **Read in W:**
  - M5a.md:2566-2590, :2905-2940, :4461-4490, :4887-4985, :5456-5528, :5629-5650, :5705-5956, :5979-6130, :6155-6242,
    :6252-6392, :6457-6530, :6940-6952, :7100-7112, :7290-7332 and :8216-8415;
  - M5b.md:49-62, :100-228, :590 and :900-972;
  - CONSENSUS D8.
- **Code read in W:**
  - render/markup.py:1-60 and its definitions; render/pdf.py:108 and :178; render/verify.py definitions;
  - artifacts/publisher.py:1-80, :97, :127, :246-292 and :395-460;
  - artifacts/numbers.py:1-40;
  - engine/runtime.py:428-442, :1325-1335, :2180-2300, :2335-2380 and :2452-2475;
  - engine/orchestrator.py:280-420;
  - agents/planner.py:1-60, :95-125 and :405-515; agents/intake.py:223-231, :313-315 and :440-460;
  - engine/state.py:297-342; plan/ir.py:360-382 and :459-465;
  - substrate_reconciler.py:1360-1412 and :1581 (read only);
  - cli_replay.py:70-150;
  - cookbooks/stats/ab_test.md:60-150 and a grep of every cookbook for `on_fail: gate|abort` and `numbers_traced`;
  - db/migrations/0050_settings_m5a.sql;
  - `git show --stat 9df2f4e` (B-89 touches no publisher file);
  - a grep of src/ for `gate_policy` (item 9), and for `OrchestratorConfigError` (orchestrator.py:99, a `ValueError`).
- **Ran:** the shared venv's python reports pydantic 2.14.2, and `issubclass(pydantic_core.ValidationError, ValueError)` is
  True.
- **Not verified:**
  - M5-2k's `SandboxChecks` and M5-12's banner list as they will be built;
  - that a T1 in-step review gate behaves as at T2 (item 11's D8 case tests it);
  - the T1 check rounds' wall time;
  - that no golden outside the grepped folders pins a T1 intake digest.

## Revision 11 (2026-11-23): M5-2k part 2 and M5-12 part 2

M5-2k part 1 is built on `m5/checks` (8cdbce9): the `:checks` session pattern in its three places, the regenerated
request schema and `images/ds-py/dsa_kernel/checks.py`. M5-12's cards part is built on `m5/cards` (d5f55ca). Their scoping,
review and fix notes left six questions for M5-2k part 2 (B1 to B6, plus two ownership items) and six for M5-12 part 2.
This revision rules them. Part A is M5-2k's and Part B is M5-12's. It only appends. Where it differs from §3, §5, §12 or
§13.2, it wins. Revision 10's M5-11 bindings are unchanged, except for the two items Part B adds for M5-11 (B2 and B3).

### Part A: M5-2k part 2 (`SandboxChecks`, the `kernel_recreated` condition, `cli_cookbook`)

A1. **B1: `KernelChecks.run` gets the outputs and the arguments** (M5a §6.3; M5a.md:4267-4276, :4898; amends M5a.md:345-347).
- Facts.
  - The frozen `run(entries, *, ctx, calls)` (checks/runner.py:69-71) has neither outputs nor arguments.
  - The runner computes `args = {**entry.args, **args}` (runner.py:105), with rulings 11 and 12's `$prereg` overlay over the
    approved deviations, and then drops it at the kernel call (runner.py:110).
  - `resolve_binds` needs both (checks/binds.py:110-111). `StepContext` carries no outputs (engine/program.py:130-148).
  - M5-2's `FakeKernel` works around this. It takes outputs in its constructor and recomputes arguments without the overlay
    (tests/fixtures/checks/rig.py:54-75).
- Ruling. The signature is widened additively, with defaults:
  ```python
  class KernelChecks(Protocol):
      async def run(self, entries: Sequence[tuple[CheckSpec, CheckEntry, LoadedPack]], *, ctx: StepContext,
                    calls: AttemptCalls, outputs: tuple[OutputEntry, ...] = (),
                    args: Sequence[Mapping[str, Json]] | None = None) -> tuple[CheckResult, ...]: ...
  ```
  - `args` holds one mapping per entry, in entry order: the runner's composed arguments.
  - The runner's one call becomes `self.kernel.run(((spec, entry, pack),), ctx=ctx, calls=calls, outputs=outputs,
    args=(args,))`.
  - `SandboxChecks` calls `resolve_binds(spec, entry, ctx=ctx, outputs=outputs, args=args[i])` for each entry, so the
    floor's input rules stay written once (N5). It never re-resolves `spec.args`.
  - With `args` None, or a length other than `len(entries)`, every check of the call is `error` `checks_args_missing`, and
    no call is made. That case is fail-closed and named. The default exists only so the Protocol stays additive.
  - `BindError` and `RefTooLarge` propagate out of `SandboxChecks`. The runner already maps them to `error` and
    `checks_payload_too_large`.
- Files (a hand-over from the closed M5-2 to M5-2k, for these lines only):
  - `checks/runner.py`: the Protocol and that one call;
  - `tests/fixtures/checks/rig.py`: `FakeKernel.run` accepts both keywords and records them in `self.received`. Its
    verdicts are otherwise unchanged, so `tests/checks/test_runner.py` passes as it is.
- Not taken: `SandboxChecks` recomputing the arguments itself. That would lose the overlay and write rulings 11 and 12 twice.

A2. **B2: a `:checks` session is never reused.**
- Facts.
  - The kernel agent runs its setup cell, which binds `DSA_INPUTS` and `DSA_OUT`, only when a session starts
    (kernel_agent/session.py:262-273; kernel_agent/setup.py:78-79). sandboxd resets `session_out_dir` only on a switch
    (sandboxd/app.py:969-971, :1150-1151).
  - The runtime calls the runner once per spec (engine/runtime.py:2361-2366), and the runner passes one entry per round.
  - So a step with two pack checks, such as tabular_classification's three `leak.*` checks on `split`, sends a second round
    on the same session id. That round would read round one's payload. A fix round resubmitted with no execute in between
    does the same.
  - Part 1 opens `checks.json` with mode `xb`, so today such a round fails loudly. It never reads stale data silently.
- Ruling. An execute whose session ends in `:checks` always starts a fresh session. The rule is one added condition in each
  of the two files that keep sessions:
  - `kernel_agent/session.py:262`: the current session is ended (`"switch"`) when its id differs **or**
    `req.session.endswith(":checks")`, so `started` is true;
  - `sandboxd/app.py:969`: `switched = k.session != req.session or req.session.endswith(":checks")`, so `seq` and
    `session_out_dir` reset. The existing rule that a switch always starts the session (app.py:996) then holds.
  - The analyst's own session reuse is unchanged.
- No batching in M5. This settles M5a's ruling 21, which left round batching to M5b.
  - Each pack check is its own round, as the runner calls it.
  - Batching would change `run_checks`' loop in `engine/runtime.py`, which M5-11 holds by hand-over, and it would not cover
    the resubmit case.
  - Cost: one kernel session start per pack check. The live table measures it. Revision 10's T1 consequence names the
    5-minute cap.
  - Upgrade path (backlog, the lead): batch a step's pack checks in `run_checks` and the runner. Each check keeps its own
    `CheckResult`, the `check_id` guard and `skip_when`.
- Files: M5-2k's ownership of `session.py` and `app.py` widens from the pattern alone to the pattern plus this one condition
  each.

A3. **B3: the call rule** (amends §3 step 3's `<function>(**bound, **args)`).
- Facts.
  - `leak.temporal_split` gets the arguments `{time_column, embargo}` (cookbooks/ml/tabular_classification.md:77). It binds
    `embargo: $args.embargo`, and `check_no_temporal_leakage(train_times, test_times, *, embargo)` takes no `time_column`
    (skills/ml.validation_design/checks/checks.yaml; no_temporal_leakage.py:76).
  - `leak.split_disjoint` gets `{key}`, binds `key_name: $args.key`, and its function takes `key_name`.
  - Read literally, the frozen rule raises `TypeError`, so every `leak.*` floor check would be `error`.
  - `stat.srm` and the two-sample estimators pass their entry `args` (`alpha`, `alternative`, `n_boot`) unbound
    (skills/stats.test_selection/checks/checks.yaml).
- Ruling. Each entry is called `fn(**kwargs, **frames)`:
  - `frames` holds the `$dataset` binds, loaded in the kernel (A4);
  - `kwargs` is every other bind of `entry.binds`, plus `{n: args[n] for n in entry.args if n not in entry.binds}`.
  - So an argument the acceptance entry adds, and the entry does not declare, reaches the function only through a `$args`
    bind. It still serves `skip_when`.
  - The host composes `kwargs` (part 1's payload already carries them composed). Part 1's `kwargs_collide` stays for a frame
    name that is also a kwarg.
- Content rule for M5-7: an entry's `args` names only keyword parameters of its function.

A4. **B4: the parser is chosen by kind and the file's magic, as M4b's profiler reads it** (amends §3 step 1's "the parser is
chosen by the artifact row's media type", and §13.2's media-type strings).
- Facts.
  - `OutputEntry` holds only a name, an alias and a sha256 (events/models.py:176-179). `resolve_binds` gives `{sha256,
    kind}` (binds.py:13-14). No media type reaches a step without a database read, which M5-D11 avoids.
  - A collected output's media type is free text that the model writes (`Collect.media_type: str`,
    tools/sandbox_tools.py:104-108), so it is no more trustworthy than the bytes.
  - M4b's profiler reads a staged table as "Parquet by its `PAR1` magic, else CSV" (images/ds-py/dsa_kernel/profile.py:5,
    :46, :69-71).
- Ruling.
  - The payload's `datasets` entry is `{"input": <name>, "kind": <kind>}`; `media_type` is dropped from it.
  - In the kernel:
    - `table.parquet` reads through pyarrow when the file's first four bytes are `PAR1`; otherwise the check is `error`
      `dataset_media_type`;
    - `dataset.tabular` reads through pyarrow when its first four bytes are `PAR1`, else through `pandas.read_csv`;
    - any other kind is `error` `dataset_media_type` (`resolve_binds` already refuses it, binds.py:123-126);
    - never pickle or joblib.
  - So the check and the profiler parse one file the same way.
  - Named residual: a TSV or XLSX run input of kind `dataset.tabular` (ingest's `DROP_MEDIA_TYPES`, payloads.py:41-43) is
    read as CSV, as the profiler reads it. A check then reads a frame without its named columns, and a missing column raises,
    so the check gives `error`, not a pass.
- Not taken: carrying the row's media type through `resolve_binds`. It needs a database read in a step, and for collected
  outputs the string is the model's.

A5. **B5: the kernel call, the hooks and `kernel_recreated`** (amends §3 step 2's kernel sentence and the hook sentence).
- Facts.
  - `AttemptCalls` exposes no earlier call bodies (runtime.py:361-375), so a round cannot reuse "the attempt's last ready
    `sandbox.kernel` result".
  - sandboxd's `create_kernel` is idempotent per project, and a smaller request keeps the larger kernel
    (sandboxd/app.py:616, :631-632). M4-5's `sandbox.exec` makes a `sandbox.kernel` call on every call
    (tools/sandbox_tools.py:415-436).
  - `_ExecHooks` reads `call.args.timeout_s` through `getattr` (sandbox_tools.py:450-451), `call.prepared["kernel"]`,
    `call.inputs` and `call.ctx`.
  - `kernel_recreated` is appended when `r.kernel_seq == 0 and self.prior_ok` (sandbox_tools.py:560-561), where `prior_ok`
    is any ok execute of the attempt (:176-179, :488). After a check round, both of these are true:
    - the check round's own execute (a fresh `:checks` session);
    - the analyst's next execute (M4a-D3 ended its session).
  - `PrevExecute` holds only the run, step and attempt (sandboxd/contract.py:192-195). sandboxd sets it only after a
    successful execute (app.py:1013), and a new kernel entry starts with none (app.py:263).
  - `core.journal` names every call (db/migrations/0001_core_tables.sql:108-122), and `core.sandbox_executions` keys each
    execute by its `call_key` (0040).
- Ruling, the kernel. Each round makes its own `sandbox.kernel` call through `sandbox_tools.prepare_kernel(call, prep)`, with
  `prep.call = calls.sandbox` (the same signature as `tools.Prepare.call`).
  - When `prepare_kernel` raises `ToolAttemptEnd`, or returns a `skip` body, every check of the round is `error`
    `checks_kernel_unavailable`. The attempt is not ended and there is no profile step-up. The attempt's OOM floor still
    applies through `_KernelHooks`, as for the analyst's own calls.
  - A re-drive replays the journaled kernel body and reaches the same mapping.
- Ruling, the `ToolCall` the hooks read.
  - `ctx`.
  - `args` is a private `_ChecksArgs(Frozen)` with `profile: Profile = "small"` and `timeout_s` (1 to 86,400) equal to
    `min(86400, CHECK_WALL_S × len(entries) + 30)`. `SandboxExecArgs`' 3,600 cap is not used.
  - `call_seq=0`.
  - `inputs`: the round's inputs.
  - `prepared`: the ready kernel body.
  - `show`: `await runtime.producer_view(ctx, ctx.step.id)`, the attempt's own limits, which every execute sends (M4a
    Revision 17).
- Ruling, the hooks and the thunk.
  - The hooks are `sandbox_tools.exec_hooks(call)`, wrapped so that `on_issue` records `spec.call_key`. That key is the
    execute's `cell_id` (M4a-D19).
  - The request's `timeout_s` is the hooks' budget-clamped `t`, as `run_cell` sends it. The journaled request holds the
    formula's value.
  - The thunk stages, then executes `ExecuteRequest(session=f"{run}:{step}:{attempt}:checks", cell_id=<that key>,
    code=CHECKS_BOOTSTRAP, inputs=…, collect=(CollectItem(path="checks.json", max_bytes=COLLECT_ASK_BYTES),), seed=<step
    seed>, mask_pii=<policy != "local_only">, show=…, run_id, step_id, attempt)`.
  - It returns `{"data": {"response": <dump>, "kernel_id": <id>}}`. A `SandboxUnavailable` returns `{"data": {"refused":
    "unavailable", "sent": <error.sent>}}`, and a `SandboxRefused` returns `{"data": {"refused": <code>}}`. These are the
    bodies `_ExecHooks.on_commit` already settles (sandbox_tools.py:516-523), as `profiler.profile`'s do.
  - Mapping:
    - a refused body, or a response with status `timeout`, `oom` or `lost`: `checks_kernel_unavailable` for every check;
    - status `error` or `interrupted`: `checks_output_invalid`;
    - status `ok`: §3 step 4. The line's sha256 must also equal `collected[0].sha256`.
  - No `after_exec` runs.
  - `check_tools.py` may import `prepare_kernel`, `exec_hooks`, `IMAGE`, `COLLECT_ASK_BYTES` and the module's `_client()`
    from `sandbox_tools`. It edits none of them.
- Ruling, `kernel_recreated`, in `tools/sandbox_tools.py`:
  - `Store` and `PgStore` gain `async last_execute_name(conn, run_id, step_id, attempt) -> str | None`: `SELECT j.name FROM
    core.sandbox_executions e JOIN core.journal j ON j.call_key = e.call_key WHERE e.run_id = %s AND e.step_id = %s AND
    e.attempt = %s ORDER BY j.call_seq DESC LIMIT 1`;
  - `_ExecHooks.on_issue` also sets `self.after_checks = await _store().last_execute_name(...) == "checks.kernel"`;
  - the condition at :560 becomes `r.kernel_seq == 0 and self.prior_ok and spec.name != "checks.kernel" and not
    (self.after_checks and r.prev_execute is not None and (r.prev_execute.run_id, r.prev_execute.step_id,
    r.prev_execute.attempt) == (spec.run_id, spec.step_id, spec.attempt))`.
- What the condition gives.
  - A check round never appends `kernel_recreated`.
  - The analyst's first execute after a round appends none, when the kernel's previous execute was this attempt's.
  - A kernel lost after a round is a new kernel entry, so its `prev_execute` is None. That case still appends
    `kernel_recreated`, so a real loss is never silent.
  - A failed round errs only toward reporting.
  - `build_text`'s fresh-namespace note is unchanged (`recreated = hooks.prior_ok`), so the model is told, as M5b-D2 says.
- Files.
  - M5-2k's `sandbox_tools.py` ownership becomes `Store.last_execute_name`, its `PgStore` body, the `on_issue` line and the
    `on_commit` condition.
  - `tests/tools/test_sandbox_tools.py` (M4-5's, closed): `FakeStore` gains `last_name: str | None = None` and
    `last_execute_name` returning it, and nothing else. The lead acknowledges this one edit outside the row, as in
    Revision 9 item 4.
- Not taken.
  - Adding `session` to `PrevExecute`: it changes M4a's response and event schemas (`sandbox_execute_response`,
    `event_sandbox_cpu_unattributed`) for the same information.
  - Matching the reserved input name `dsa_checks_payload` in the row's `inputs`: a plan input could carry that name. The
    journal's call name is the platform's own.

A6. **B6: `cli_cookbook`'s `expect.checks`** (amends §3's last paragraph and §12's M5-2k row).
- Facts.
  - A golden holds params and generated inputs (COOKBOOKS §8.1). Pack checks bind analyst outputs (`split_spec`,
    `holdout_keys`), which only a kernel run writes. So the hermetic half has no source for the bindings.
  - The `--live` half runs a real run on a check stack (cli_cookbook.py:24-29). Its checks run only once M5-11 wires
    `CheckRunner` in `production_deps`.
  - Both halves report `expect.checks` as `UNPROVABLE`, listed for each check, with exit 0 (cli_cookbook.py:570-571,
    :600-601, :699-700).
- Ruling.
  - M5-2k does not edit `cli_cookbook.py`. Both halves keep `UNPROVABLE`, which is never reported as a pass.
  - The hermetic proof of pack functions is two things: each pack's own tests under `.[dev,checks]` (§10), and M5-8's
    `bench.smoke --hermetic`. M5-8 owns its own child-process call and is bound by §3's environment rule: the
    `.[dev,checks]` Python with `-I`, `PATH`, `SYSTEMROOT` and `TEMP`/`TMP` only, and no variable matching
    `redact.SECRET_NAME`. Trap fixtures carry their bindings in `trap_NN.yaml`.
  - The live proof is the live table: S2 and the T1 and T2 rows, which read the runs' `check.*` events.
- For the lead (backlog, named): `dsa cookbook test --live` comparing `expect.checks` with the run's `check.*` events, owned
  by the next package that holds `cli_cookbook.py`, after M5-11. The constant's text `unprovable_until:M5-2` is stale and
  changes with it.

A7. **The kernel tests' path.** `images/test/test_dsa_checks.py` would never be collected: `pyproject.toml` sets `testpaths`
to `tests` and `prototypes`, and the dsa/test image runs pytest with no path. The file is dropped from §12. The kernel- and
posix-marked cases live in `tests/kernel_agent/test_dsa_checks.py`. The lead runs them in dsa/test, and S2 runs them in
`dsa/ds-py:m5-check`.

A8. **Verification gaps, named.**
- pyarrow is in neither the Windows venv nor `.[dev,checks,kernel]`, so the parquet branch is proven only in the ds-py
  image. S2's pass condition gains: a round with a parquet `$dataset` and a round with a CSV `$dataset` both parse there.
- `math.verify`'s per-claim `signal.alarm(0)` (skills/math.verify/checks/verify.py:772-778) cancels the wall timer. After that,
  only the round's `timeout_s` bounds the check, and a timeout reads as `checks_kernel_unavailable` for every check of the
  round. This is M5-7's content to fix, or the lead accepts it.

A9. **M5-2k's row, amended** (replaces §12's Owns cell for M5-2k; adds to its Acceptance cell).
- **Owns.**
  - `tools/check_tools.py` and `images/ds-py/dsa_kernel/checks.py` (A3's composed kwargs and A4's `kind`);
  - `sandboxd/contract.py` (the pattern only, done);
  - `sandboxd/app.py` and `kernel_agent/session.py` (the pattern, done, and A2's condition);
  - `contracts/schemas/sandbox_execute_request.v1.json`;
  - `tools/sandbox_tools.py` (A5's lines only);
  - `tests/tools/test_check_tools.py` and `tests/kernel_agent/test_dsa_checks.py`.
  - By hand-over: `checks/runner.py` and `tests/fixtures/checks/rig.py` (A1's lines), and `tests/tools/test_sandbox_tools.py`
    (A5's `FakeStore` method).
  - Dropped: `cli_cookbook.py` (A6) and `images/test/test_dsa_checks.py` (A7).
- **Acceptance gains.**
  - (A1) A runner over a recording kernel passes `outputs` equal to its own, and `args` with an approved `alpha` deviation
    overlaid. `args=None` gives `checks_args_missing` for every entry and journals no call.
  - (A2) Two rounds on one step each start a session: `kernel_seq` is 0 and the second reads its own payload. The real
    `kernel_agent` session and sandboxd's switch both start again for a repeated `…:checks` id. A repeated analyst session
    id still reuses its session.
  - (A3) `leak.temporal_split` with arguments `{time_column, embargo}` is called with `train_times`, `test_times` and
    `embargo` only. `stat.srm` gets `alpha` from its entry.
  - (A4) The payload's `datasets` entries are `{input, kind}`. A `table.parquet` file without `PAR1` gives
    `dataset_media_type`. A `dataset.tabular` CSV parses through `read_csv`, and a `PAR1` one is the parquet branch
    (`importorskip("pyarrow")`).
  - (A5)
    - A `ToolAttemptEnd` from `prepare_kernel`, and a `skip` body, each give `checks_kernel_unavailable` and the attempt
      goes on.
    - The round's execute appends no `kernel_recreated`.
    - The analyst's next execute after a round (`kernel_seq` 0, `prev_execute` of this attempt, latest row
      `checks.kernel`) appends none and its text holds the fresh-namespace note. The same execute with `prev_execute`
      None appends `kernel_recreated`.
    - M4-5's existing `kernel_recreated` case passes with `last_name` None.
    - `ExecuteRequest.timeout_s` is the hooks' `t`.

### Part B: M5-12 part 2 (the gate cards) and M5-12's open items

B1. **`tests/gateway/test_handlers.py`.** M5b-D4 ends M4b-D16's deferral of `/plan`. The lead acknowledges the three
assertions this changes, which d5f55ca already made: the `GUIDE` constant gains the `/plan` line after `/task`
(test_handlers.py:46-58), the command list gains `plan` after `task` (:258-259), and `plan` leaves the not-built tuple
(:264). §12's "M4b's gateway suites unchanged" excepts those lines, as Revision 9 item 4 did for M4-7p's file.

B2. **The T2 result card's header revision.**
- Facts. `result_t1_card` printed `run_header(run.id, T1_REVISION)` (`rev 2`), true only at T1. d5f55ca prints no revision
  at T2. The publisher (M5-11's file) builds the card (artifacts/publisher.py:423, :654).
- Ruling. `result_t1_card` gains the keyword-only `revision: int | None = None`.
  - At T2 the header is `rev <revision>` when it is given, and has no revision part when it is None.
  - At T1 it stays `T1_REVISION` whatever is passed.
  - M5-11 passes the revision of the run's current plan at T2, from `publisher.py`. This binds M5-11 in addition to
    Revision 10.
- Not taken: `revision: int = T1_REVISION`. A T2 caller that forgot the keyword would print a wrong `rev 2`.

B3. **The banner list, recorded** (amends §5's `result_t1_card at T2` bullet; M5a.md:6479-6480, and Revision 10 item 2).
- At T2 the card renders these fifteen codes by their fixed texts in `cards.T2_BANNERS`:
  - `unreviewed_plan`, `not_reviewed`, `same_family`, `check_overridden`, `ungrounded_report`, `pdf_unavailable`;
  - `timeout_default:<choice>`, `method_replanned:<choice>`, `deviations:<n>`, `injection_suspect:<n>`;
  - the five that M5a adds: `figure_unavailable`, `verify_invalid`, `report_unclean`, `figure_invalid:<step>.<name>` and
    `secret_suspect:<step>.<name>`.
- Any other code (M4b's T1 codes such as `publish_failing`, `checks_not_run:<ids>` or `kernel_recreated`), and a parametric
  code without its argument, renders as the code itself: shown, never dropped.
- M5-11 emits exactly these names for the codes it computes: `check_overridden`, `method_replanned:<choice>`,
  `deviations:<n>`, `injection_suspect:<n>` and Revision 10 item 2's renderer codes.

B4. **The name `same_family`** (corrects §5). The critic's degradation is `service.degraded {service: critic, reason:
same_family}` (M5a.md:1151-1152; agents/critic.py:592, :745), and `publisher.degradations` passes reasons through unchanged
(publisher.py:255-257). §5's `critic_same_family` is read as `same_family`. d5f55ca's fix keys the text by `same_family`.

B5. **The `t2_none` run's status is `cancelled`** (M5b-D4 stands). The goldens and `test_t2_none_card_layout` use
`cancelled` and its glyph since the fix. M5-11 ends the run `cancelled` with reason `t2_none`.

B6. **The gate cards** (§5's card bullets, made exact; `gateway/gate_cards.py`). The builders stay pure and read no
`data_policy`. Every change below is a text or button change; no payload field, payload hash or callback grammar changes.
1. **Plan card** (`PlanBody`).
   - **The pre-registration block.** When `body.preregistration` is not None (validated as `plan.ir.Preregistration`; a
     payload that does not validate raises `ValueError`), the block comes after the budget line and before `Side effects:`:
     ```
     Pre-registration:
      • <hypothesis id>: <sided>, α <alpha>          (one line per hypothesis, in order; alpha: its own, else the block's)
      • α <alpha> · multiplicity <multiplicity> · stop rule <stop_rule>
      • Primary metric and hypothesis texts: on the PC (not sent to Telegram)
     Locks when you approve.                         (no value holds a "$steps." string)
     Locks after <step id>, <step id>.               (else)
     ```
   - Each `<value>` is printed when `engine.state.shown_under_local_only(<path>, value, locked_ids=<the block's hypothesis
     ids>)` is true, else `withheld`. The paths are `hypotheses.<id>.sided`, `hypotheses.<id>.alpha`, `alpha`,
     `multiplicity` and `stop_rule`.
   - The steps after `Locks after` are the producers that the block's `$steps.` strings name. Each is the longest id of
     `body.steps` for which the string starts with `$steps.<id>.`. They are unique and sorted.
   - Why the block is policy-blind. `PlanBody.preregistration` is the full block (engine/gates.py:533-541). Hypothesis claims
     are model-written text, and `primary_metric` is a path that M5-10's `shown_under_local_only` refuses. Under
     `local_only`, Revision 6's ruling (7) withholds the same values from the deviation card. The card cannot know the
     policy (§5), so it prints only what that function shows under every policy.
   - The `confirmatory` item of §5 is not printed. No body field carries it: `Step.confirmatory` is not in `PlanBody`.
     See B7.
   - **The critic lines.** With `critic_status` None (T1), M3b's `Critic notes:` block is unchanged. Otherwise it is
     replaced:
     - by `Plan review: <critic_status>`;
     - or, for `unreviewed`, by `⚠️ <UNREVIEWED_PLAN>`. That is a constant in `gate_cards.py` with the text of
       `T2_BANNERS["unreviewed_plan"]`, and `cards.py` refers to it, because `cards.py` imports `gate_cards`
       (cards.py:30).
     - Either line is followed by at most three ` • <finding>` lines, taken from `critic_notes` in order.
   - With `critic_status == "unreviewed"`, no `Default at …: approve` line is printed. Such a gate is never auto-approved
     (M5a §10.2's `_reviewed`). Any other default line prints as today.
   - The buttons are unchanged.
2. **Method-choice card** (`ChoiceBody`).
   - Lines: `Options:`, then for each option ` • <label>`, then, when `why_not` is not empty, the line `   <why_not>`.
   - The default line, when `default_action == "choose_default"`, `default_option` is set and there is a deadline: `If you
     do not answer by <YYYY-MM-DD HH:MM UTC>, <default option's label> is used and flagged.`
     Otherwise `_default_line` is as today.
   - Buttons:
     - the option rows as today (two per row; none when they need more than seven rows, with `CHOICE_REPLY` kept);
     - then one last row: `✅ Use default (<label>)`, cut to 40 characters, which is `gate:choose:<26>-<sha8>-<index of
       default_option>` and present only when `default_option` is set, and `⏹ Stop`, which is `reject`.
     - So `Use default` sends `choose` with the default's id, recorded `decided_by` owner (§5).
3. **Deviation card** (`DeviationBody`).
   - Lines: `Field: <field>` when `field != "*"`; then the locked and proposed lines (or their withheld lines, W0c-g's
     branch); then `Reason: <reason>`.
   - For `field == "*"`, a side whose value is None with its flag false is left out. `Reason:` is left out when it equals
     `payload.prompt[:500]`, which is the scheduler's copy of the diff prompt (engine/gates.py:446). So a scheduler
     deviation prints its diff lines once, as the prompt.
   - Buttons: `✅ Acknowledge deviation` (approve) and `↩️ Keep the plan` (reject).
4. **Check-gate card** (`ReviewBody` whose `findings` is not empty).
   - Lines: M3b's `Outputs:` block, then `Findings:` with one ` • <finding>` per finding, as stored. Under `local_only` the
     findings arrive withheld (§5).
   - Buttons: `▶️ Continue anyway` (approve) and `⏹ Stop this step` (reject).
   - A `review` gate with no findings, which is M3b's review gate, is unchanged.
5. **Report card** (`ReportBody`).
   - The `report_prompt` line is the gate's `prompt` (engine/gates.py:448), which the card already prints.
   - `body.preview` is printed only when it differs from `payload.prompt`. The scheduler sets `preview` to the prompt, so it
     would otherwise print twice.
   - Nothing else changes until B7. The card prints `cut_numbers` as stored. M5-12 fills no body, so M5a ruling 19's "never
     fill `cut_numbers` under `local_only`" binds the payload's builder, not the card.
6. **Goldens.**
   - `contracts/golden/gate_card.v1.json` is regenerated. Only its `deviation` (`*`) and `method_choice` cases change, each
     reviewed in the diff; the `plan` and `review` cases carry no pre-registration, no critic status and no findings.
   - `contracts/golden/cards_m5.v1.json` gains the gate-card cases listed in B9.

B7. **The body fields no card can print yet: an engine item for the lead.**
- Facts.
  - `ReportBody` has only `preview`, `cut_numbers` and `conflicts` (engine/gates.py:169-173).
  - M5a's rulings 11, 22 and 44 ask the report card to print each `warned` entry as "flagged, non-blocking"
    (M5a.md:7378-7379), the no-batch producer (M5a.md:7111-7113), and each producer whose report prose no critic reviewed
    (M5a.md:7951-7954).
  - The data is in the grounding fact. `scheduler_payload` builds the body from the `OpenGate` action alone
    (engine/gates.py:448), and `report_prompt` prints none of the lists (engine/state.py:338-343).
  - `PlanBody` carries neither the confirmatory steps nor a withheld form of the pre-registration (B6 item 1).
- Ruling. These are not M5-12's: they are engine fields in `engine/gates.py` (M5-6's file, closed) and its callers (M5-10's
  `schedule.py`). The lead assigns one engine package, provisionally **M5-6r**, for all of them:
  - `ReportBody.warned`, `.not_reviewed` and `.prose_unreviewed`, each `tuple[str, ...] = ()`, filled from the fact;
  - `PlanBody.confirmatory: tuple[StepIdStr, ...] = ()`;
  - a `PlanBody` pre-registration withheld under `plan.data_policy == "local_only"` (plan/ir.py:477), by
    `shown_under_local_only`.
  - Every added field moves the hash of every stored `plan` and `report` payload, because `payload_sha256` hashes
    `model_dump(mode="json")` with defaults (M5a W0c-g, Revision 7). M5-6r therefore deploys under W0c-g's drain rule
    (Revision 8).
- Until M5-6r lands, the report and plan cards print what their bodies hold, as B6 says. The `warned` checks are still in
  the published report's `## Checks overridden, warned or skipped` block (§6.2) and on the result card, so nothing is
  silent. M5-12's report-card lines for the new fields are part of M5-6r, which then holds `gate_cards.py` for those lines.

B8. **Merge order** (the review's finding 5). d5f55ca records `Ingest.tier="T2"` for a `/plan x` caption, but
`engine/ingest.py` (M5-11's) still starts an auto-classified run. M5-12 is merged and deployed only in the integration wave
that also carries M5-11's `ingest.py` lines (`tier_forced=cmd.tier`, `tier=cmd.tier or "T0"`). The `/plan` command itself
fails openly with `tier_unavailable:T2` until M5-11.

B9. **M5-12's row, amended** (adds to §12's M5-12 row).
- **Owns, for part 2:**
  - `gateway/gate_cards.py` (B6);
  - `gateway/cards.py` (B2's keyword and B6's `UNREVIEWED_PLAN` reference);
  - `contracts/golden/gate_card.v1.json` (regenerated);
  - `tests/gateway/test_gate_cards.py` (only the expectations whose text or buttons B6 changes, each listed in the commit,
    none deleted);
  - `contracts/golden/cards_m5.v1.json` and `tests/gateway/test_cards_m5.py`.
  - Not `engine/gates.py` (B7).
- **Acceptance gains.**
  - (B2) A T2 card with `revision=5` reads `rev 5`, with None it has no `rev`, and a T1 card with `revision=5` reads `rev 2`.
  - (B6.1)
    - A plan with a pre-registration and no `$steps` value prints `Locks when you approve.`. One whose `cv_scheme` is
      `$steps.ml.tabular_classification.split.split_spec.scheme`, with that step and a shorter id
      `ml.tabular_classification` both in `steps`, prints `Locks after ml.tabular_classification.split.`.
    - A `local_only`-shaped block whose claim and `primary_metric` hold `ZQX-SENTINEL-41` prints no sentinel. An α of
      0.0731986 prints `withheld`.
    - `critic_status` `pass` with four notes prints `Plan review: pass` and three of them. `unreviewed` prints the banner
      text and no `Default at` line.
    - `critic_status` None keeps `Critic notes:`.
  - (B6.2) The method-choice card's buttons map to `choose` for each option, `choose` with the default's index for `Use
    default`, and `reject` for `Stop`. Its deadline line names the default's label. `why_not` prints under its option.
  - (B6.3) Revisions 6 and 7's three withheld cases (in `cards_m5`). An in-step `alpha` deviation prints `Field: alpha`, both
    values and the reason. A scheduler `*` deviation prints its diff once and no `Locked: null`. The buttons are
    `Acknowledge deviation` and `Keep the plan`.
  - (B6.4) A review gate with findings prints them, with `Continue anyway` and `Stop this step`. One without findings keeps
    M3b's buttons.
  - (B6.5) A report gate whose preview equals its prompt prints the line once.
  - `tests/engine/test_gates_withheld.py` passes unchanged.

### Verified in this revision

Only this file was written. There was no network, no Docker, no git write and no test run (a docs-only lane).
- **Read on `m5/checks` (8cdbce9):**
  - images/ds-py/dsa_kernel/checks.py (whole);
  - the diffs of sandboxd/contract.py, sandboxd/app.py and kernel_agent/session.py against c88b3bb;
  - checks/runner.py (whole) and checks/binds.py (whole);
  - engine/program.py:100-154;
  - engine/runtime.py:355-420, :611-623, :760-801, :2350-2380 and :2623-2700;
  - tools/sandbox_tools.py:100-200 and :270-751;
  - tools/registry.py:55-100;
  - sandboxd/app.py:255-268, :605-640 and :960-1016; sandboxd/contract.py:121-127 and :186-230;
  - events/models.py:176-180 and :395-404;
  - plan/skills.py:77-120 and :305-312;
  - checks/registry.py:287-298;
  - artifacts/media.py:55-75; payloads.py:36-46;
  - images/ds-py/dsa_kernel/profile.py:1-12 and :60-72;
  - db/migrations/0001_core_tables.sql:108-122 and 0040_sandbox_executions.sql:25;
  - cli_cookbook.py:15-40, :560-605 and :660-705;
  - tests/fixtures/checks/rig.py:40-90 and tests/tools/test_sandbox_tools.py:159-186;
  - every `skills/*/checks/checks.yaml` entry's binds and args, and the check modules' imports (no sibling imports);
  - docs/COOKBOOKS.md:70-84 and :340-372.
- **Read on `m5/cards` (d5f55ca):**
  - gateway/gate_cards.py (whole);
  - the cards.py diff;
  - engine/gates.py:95-200, :425-455 and :525-545;
  - engine/state.py:259-345;
  - plan/ir.py:330-382 and :452-480;
  - the publisher's `result_t1_card` call sites;
  - the `gate_card.v1.json` cases' bodies;
  - tests/engine/test_gates_withheld.py's assertions;
  - the test names of tests/gateway/test_gate_cards.py;
  - a grep of src/ for each T2 banner code.
- **Read in wt_m511:** M5a.md:336-352, :990-1012, :1040-1056, :1808-1820, :4195-4280, :4890-4910, :7100-7116, :7365-7385,
  :7555-7572 and :7945-7958; M5b.md:1-230 and :540-1308. Also the M5-2k and M5-12 lanes' scope, review and fix notes in
  tmp/wave5_result.json.
- **Also read:** a hook's `on_commit` gets the journaled body as `json.loads(body)` (engine/substrate_reconciler.py:675,
  read only; engine/substrate_fake.py:257), so A5's thunk returns plain JSON.
- **Not verified:**
  - that ipykernel runs cells on the main thread, which `wall_limit` needs (part 1's kernel-marked T20 proves it in dsa/test);
  - the check rounds' wall time;
  - pyarrow's parquet branch outside the ds-py image.

### Revision 11 erratum (lead, after M5-2k part 2's review)

A1 said `tests/checks/test_runner.py` passes as it is after `KernelChecks.run` widens; it does not: its signature test pins
the parameter list. The lead edits that one assertion to `["self", "entries", "ctx", "calls", "outputs", "args"]` with the
M5-2k part 2 commit; the M5-2 suite is otherwise unchanged.

## Revision 12 (2026-11-23): what wave 7's M5-11 and M5-7 builds defaulted

Wave 7 built M5-11 (the T2 wiring) in wt_m511 and M5-7's `eda.profile` lane in wt_m57. Their scoping brief gave six defaults
for the lead to rule. The builders then read more of the contract on their own, and the reviews forced two more changes: a
T2 planning budget for M5-11, and four error codes, a `warn` status and three rule names for M5-7. This revision freezes
each one, or overrules it and states what the code must change to, so that no deviation stays silent. Part A is M5-11's and
Part B is M5-7's. It only appends. Where it differs from §4, §6, §7, §8.3, Revision 10 or Revision 11, it wins. "W" is
wt_m511 and "W7" is wt_m57. Every line number below is in W unless it says otherwise.

**At a glance.** Frozen: A1, A2 (its event changes), A3 (its event detail is added), A4, A5, A6, A8, A9, A11, A12, A13, and
all of Part B. Overruled: A7 (`deviations:<n>` counts lines) and A10 (an image `strip_urls` drops names
`figure_unavailable`). The lead's fix order for M5-11 is A2, A3, A7 and A10. Each is a small change in
`artifacts/publisher.py`, with its test in `tests/artifacts/test_publisher_t2.py`.

### Part A: M5-11

A1. **B-78's condition is frozen as built** (Revision 10 item 7).
- Evidence. engine/runtime.py:2361-2363 adds `or (self.plan.tier == "T1" and spec.id == "report.numbers_traced")` to
  `run_checks`' no-runner test, with the comment naming the item, and nothing else in the file changes.
- Binding. The line lands in the same commit as `production_deps`' `checks=CheckRunner(...)` (engine/orchestrator.py).
  Without it, every stable T1 memo fails `report.numbers_traced` as soon as checks are wired (Revision 10 item 7's facts).

A2. **`pdf_glyph_missing` is a renderer code** (the scoping default B2; render/pdf.py:27-30; amends Revision 10 item 2's code
list and Revision 11 B3's "Revision 10 item 2's renderer codes").
- Facts.
  - render/pdf.py:27-30 is M5-5's closed contract. A caller that gets a non-empty `glyphs_missing(html)` names
    `pdf_glyph_missing`, with one `service.degraded` per render and a banner, and `to_pdf` still renders (boxes in place of
    the characters).
  - Revision 10 item 2 lists five renderer codes, and Revision 11 B3's fifteen card codes do not include this one.
  - B3's rule covers it anyway: a code with no `T2_BANNERS` entry renders as the code itself, shown and never dropped
    (gateway/cards.py:315-321).
  - The build (artifacts/publisher.py:709-713) checks after the re-check and before `to_pdf`. It appends the code to the
    report's card codes, writes an event with an extra key `counts`, and still makes the PDF.
- Ruling.
  - `pdf_glyph_missing` is the sixth renderer code. It gets one `service.degraded {service: renderer, reason:
    pdf_glyph_missing}` per report, actor `service:publisher`, and its card banner is the code itself (B3). The PDF is
    still registered and sent as before.
  - Like `pdf_unavailable`, it is not one of the HTML banners `B` (Revision 10 item 2f): the HTML has no missing glyph.
  - **Change ordered.** The event carries only `ServiceDegraded`'s fields, so the `counts` key goes (publisher.py:713).
    `ServiceDegraded` is `extra="forbid"` (events/models.py:198-201; plan/ir.py:102), and
    contracts/schemas/event_service_degraded.v1.json has `additionalProperties: false`. No reader validates the event today
    (only `data ->> 'reason'` is read, api/routes/core.py:592), so nothing breaks now. But a language-neutral consumer of the
    schema would refuse the event, and the counts cannot go into `detail` either: `"U+0500"` is not a `NameStr` (checked:
    no match).
  - Nothing is lost. `glyphs_missing` is pure over the registered `<name>_html` bytes, so the counts can be recomputed from
    that artifact.
  - Test: an HTML holding U+058F gives the PDF, `pdf_glyph_missing` on the card, and one event whose data keys are exactly
    `service` and `reason`.
- Not taken.
  - Adding a fixed text to `T2_BANNERS`: `cards.py` is M5-12's. That is optional for its next holder (see "For the lead").
  - Widening `ServiceDegraded` with a `counts` field: it changes a frozen event model and its schema, outside M5-11, for data
    that an artifact already gives.

A3. **The pixel total fails closed as `pdf_unavailable`** (the scoping default B3; M5a.md:6519-6521).
- Facts.
  - publisher.py:707-708. When the sum of width times height over `data_of` (the bound figure inputs that were published, read
    from IHDR by `_pixels`, publisher.py:408-410) is above `media.FIGURE_MAX_PIXELS`, `to_pdf` is not called, no `<name>_pdf`
    is registered, and `pdf_unavailable` is added.
  - Every figure in `data_of` passed `png_ok` first (publisher.py:578-579), so the IHDR read is in bounds.
  - Why the total cap is the one-figure cap (artifacts/media.py:58, 4096 x 4096). M5a.md:6519-6521 says each drawn figure's
    stream stays to the end at about 5 bytes per pixel. Capping the total at one figure's pixels therefore keeps that extra
    under about 84 MB, on top of one figure's decode peak of about 0.8 GiB, inside the orchestrator's 2 GiB.
  - The sum also covers bound figures that the text does not draw. That fails closed.
- Ruling. Frozen as built, with one event change. Each `pdf_unavailable` event names its cause in `ServiceDegraded.detail`
  (the field M4a Revision 17 gave "a reason that has several causes"):
  - `detail: figures_too_large` for the pixel cap;
  - for a `RenderError`, `detail: <its code up to the first ":">` (`figure_invalid`, `render_failed`, `url_refused`,
    `render_error`, `figure_lost`; each checked as a `NameStr`). This replaces the build's extra key `code`
    (publisher.py:718), as A2 does. The count after `url_refused:` is dropped, since `NameStr` refuses `:`.
  - **Change ordered**: publisher.py:707-718.
  - Test: two bound 4096 x 2048 figures plus one more pixel give no `to_pdf` call, `pdf_unavailable`, and `detail
    figures_too_large`. A fake `RenderError("url_refused:2")` gives `detail url_refused`.
- The card banner stays `pdf_unavailable`'s fixed text. The detail is for the operator, in the run's events.

A4. **The missing-blob read is in the T2 branch only** (the scoping default B4; corrects the premise of M5b.md:875-877).
- Facts.
  - M5b.md:875-877 (Revision 7) said a missing `RunFile` blob "fails at intake's read". Intake had no such read: it takes
    the sha256 from `RunFile.ref` and registers it without touching the CAS (the scoping brief: intake.py and planner.py).
  - The build (agents/intake.py:639-643) runs, before `attempt_calls` and before any call, for each `files[i]`:
    `if not await ctx.blobs.has(sha)`, return `_failed(ctx, cls, f"input_missing:files.{i}: {BlobNotFound(sha)}")`.
    `_failed` keeps the classified finish (intake.py:546-548). `BlobNotFound`'s text is `no blob <sha256>`
    (artifacts/cas.py:55-57), so it holds no path and no row.
- Ruling.
  - Frozen as built. The message is `input_missing:files.<i>: no blob <sha256>`, failure `error`.
  - T1 stays unchanged (Revision 10 item 5 lists the only T1 changes). A T1 run with a missing blob fails at the first step
    that stages it, with a named failure, not at intake. That path was not traced here (see "Verified").
  - `dsa replay --audit` re-drives the check against the audit's CAS. A blob that is present at audit but was missing when
    the run was recorded gives a named `ReplayDivergence`, not a silent pass.

A5. **The mapping of `plan_t2`'s other exceptions is frozen as built** (the scoping default B5; planner.py:29-32; M5a
Revision 19 ruling 3).
- Evidence. intake.py:645-654:
  - `PlannerError` ends failed `error` with `str(error)`;
  - `runtime.AttemptEnded` keeps its own status, failure and message;
  - `BudgetExceeded` (of which `CapExceeded` is a subclass, budget/reservation.py:23) ends failed `budget`, and every other
    `llm.EngineError` (`EngineSkipped`, `EngineDegraded`, `QuotaExhausted`; llm.py:111-133) ends failed `error`. Both carry
    `engine.substrate._failure(error)["message"]` (substrate.py:40-42), the same function and the same split that the
    reconciler applies (substrate_reconciler.py:121 and :1479-1482).
  - Each of these finishes is the classified finish plus `calls.events()` (`_t2_ended`, intake.py:672-682). Nothing else is
    caught.
- Residual (accepted, named). An exception that is not caught (`RecordedCallError`, `StepKindUnavailable`, or a defect)
  ends the attempt through the reconciler's generic branch. That ends it `error` with the scrubbed message, without the
  classified finish and without the planner's `calls.events()`. Those are integrity failures that end the run openly.
  Appending events from a plan that was abandoned is not worth a broader `except`, which would also catch defects.

A6. **`T2_PLAN_BUDGET` is frozen at `usd=1.0, tokens=400_000, wall_s=600, tool_calls=0`** (the review's blocker;
intake.py:114-116 and `_PlanBudget`, intake.py:355-363).
- Facts.
  - `INTAKE_STEP`'s budget ($0.03, 8,000 tokens, 30 s; intake.py:113) is in revision 1's digest. Its step cap refuses the
    first frontier `plan.draft`: the review's probe measured a $0.0914 reservation at claude-opus-5-5 prices.
  - `_PlanBudget` swaps only `step.budget` and goes to `attempt_calls` alone. `ctx.step_key`, `step.id` and therefore every
    call key are unchanged (runtime.py:2038, :2733), so no journal row or replay key moves. `INTAKE_STEP` is untouched and
    no digest or golden moves.
  - What the wall counts. `wall_s` counts the journal time of the attempt's earlier calls only
    (substrate_reconciler.py:232-234; engine/replay.py:193-196). A params question waits through `_ask`, not the journal
    (substrate_reconciler.py:831-848), so an owner who takes hours to answer does not use up the 600 s.
  - The size. Draft, review and three repairs are five frontier calls of about $0.09 each, about $0.46 reserved, plus
    the repairs' longer prompts and classify's $0.01. So $1.0 is a ceiling with headroom, not an expected spend; the ledger
    commits actual cost and releases the rest. The usd term binds before the token term at frontier prices. The token term
    is what binds on a profile whose price is zero.
  - The caps above it still apply: the run's cap (a T2 run without `core.runs.budget` gets the tier default of $3.0,
    budget/kinds.d/M1.json:10), and the account's `budget.daily_usd` and `budget.monthly_usd` (seeded at 10 and 100,
    db/migrations/0005_kinds_v1.sql:36-37).
- The owner's live spend. About $20 remains on the Claude key and no live run is planned, so this ceiling costs nothing
  now. At most one T2 plan can reserve $1, and a whole T2 run $3. What protects the key is the account caps, not this
  constant: the seeded $10 a day allows two days' spend above the balance. That is a lead item, not a code change.
- Consequence. Raising the constant never changes an audit. Lowering it below a recorded attempt's spend makes that
  attempt's audit stop on the budget at an earlier call, which is a named divergence. A change to it is a code change that
  needs a revision.
- Not taken: changing `INTAKE_STEP`'s budget. It moves revision 1's digest for every run.

A7. **`deviations:<n>` counts printed lines. The build is overruled** (the scoping default B6; gateway/cards.py:308).
- Facts.
  - The scoping default was "n is the number of lines printed in the `## Deviations from the pre-registration` block,
    emitted only when n > 0". The builder read the brief as silent on this and counted the deviation events that print at
    least one line (publisher.py:735-758, `shown`; used at :616 and :622).
  - The banner reads `Deviations from the pre-registration: {arg} (listed in the report)`, so the reader checks n against
    the list.
  - A scheduler `*` event prints the whole diff from the first locked pre-registration (§6.2), so a second `*` event
    reprints earlier fields. An event count therefore matches neither the lines nor the fields.
- Ruling.
  - n is `len(lines)`, the lines of the published block, and the code is emitted only when n > 0. A number on the card then
    traces to the published `.md`, line for line.
  - **Change ordered**: `_deviation_lines` returns the lines only, with the `shown` counter removed (publisher.py:735-758).
    The call site (publisher.py:616) takes the list, and publisher.py:622 emits `deviations:{len(lines)}` when `lines`
    is not empty. The module docstring's "(the deviation events whose lines are printed; the lead's B6 default)"
    (publisher.py:94-95) becomes "(the lines of the deviations block)".
  - Test: one in-step deviation on the chosen attempt and one `*` event whose diff has two lines give `deviations:3`. An
    in-step deviation on an attempt that later failed gives no code.

A8. **A check line prints `(<effect>)`** (the builder's reading; publisher.py:379-388; amends §6.2's `(<status>)`).
- Facts.
  - The block lists only `overridden` and `warned` outcomes, plus `not_applicable` ones printed `(skipped)`.
  - A status cannot tell those apart. An owner's "Continue anyway" on a failed gate and a non-blocking failure are both
    `fail`.
  - COOKBOOKS.md:322 defines a non-blocking failure as a warn (`blocking: false` turns any failure into `warn`), and the
    runtime records that as effect `warned` (runtime.py:2387-2402). The status stays in the CAS result that the line's
    `\[check:<sha12>\]` names, so nothing is lost.
- Ruling. Frozen. The line is `- <step>: <check_id> (<effect>): <stored filtered message> \[check:<result_sha256[:12]>\]`,
  where `<effect>` is `overridden` or `warned`. The heading word for each line now names what happened, which matches the
  block's title.

A9. **Two more readings of §6.2, frozen as built.**
- A plan with a pre-registration and no confirmatory step, with no line to print, gets the heading and a blank line only
  (`deviations_block`, publisher.py:391-394). §6.2 defines `None.` for a confirmatory plan only, and that text stands.
- A `*` line is escaped whole (publisher.py:756), so in the `.md` `->` reads `-&gt;`, while the HTML shows `->`.
  Revision 10 item 10 split `prereg_diff`'s output into lines and escaped each one. Splitting a line into its parts was
  ruled out there, because it would turn a key's fragment into a phantom line. An in-step line's ` -> ` is the publisher's
  own text and is not escaped.

A10. **An image `strip_urls` drops names `figure_unavailable`. The silent alt text is overruled** (the builder's open issue;
Revision 10 item 2f).
- Facts.
  - `strip_urls` turns an image whose target it refuses into its alt text (checks/claims.py:344). A target is refused when
    it is not in `F`, the aliases of bound `figure.png` inputs.
  - The publisher discards the count `strip_urls` returns (publisher.py:682, `[0]`). Then `unavailable_figures` runs over
    the stripped `result` (publisher.py:695), where that image no longer exists.
  - So a report image that names an unbound figure, or an external `https://` image, vanishes into its alt text with no
    code, no event and no banner. That is a silent degradation.
- Ruling.
  - `figure_unavailable` is named when the scrubbed text before stripping holds an image that `to_html` could not show
    with `P`.
  - **Change ordered**: compute `text = scrub_text(head + SEPARATOR + base)` once, pass it to `strip_urls` (publisher.py:682),
    and call `unavailable_figures(text, figures=paths_)` (publisher.py:695) in place of `result`.
  - This counts a superset of the old count. `strip_urls` never adds an image, and it keeps every image whose target is in
    `F`. A bound figure that was not published is still counted. On the fail-closed path the base text's images are
    counted too, since none of them is shown.
  - URL removal itself stays as ruled (§6.1; M5a rule 1). Only the missing name is added.
  - Test: a base text holding `![chart](art://p/r/other/fig)` with no bound input, and one holding
    `![x](https://e.invalid/a.png)`, each publish `chart` (or `x`) as text and name `figure_unavailable`, with its event
    and its banner.
- Not taken: using `strip_urls`' count. It also counts links and bare URLs, which are removed by design and are not a
  degradation.

A11. **`dsa replay --audit` at T2 is frozen as fixed** (the review's major finding; cli_replay.py:104-111 and :190-196).
- The program is built first, as before. After the journal loads, it is rebuilt with the T2 support and §4's recorded
  policy, but only when the run is T2 and holds an intake attempt that did not fail `tier_unavailable:T2`.
- A run recorded before M5-11, whether classified or forced T2, failed `tier_unavailable:T2` and replays with `t2=None`, as
  it was recorded. Other tiers replay with `t2=None`.

A12. **§6.3's "determinism test not green" rule has no code branch.**
- The publisher calls `to_pdf` whenever A3's cap allows it. The rule binds the deploy instead: no build that renders a T2
  PDF is deployed until the Linux image's determinism, no-temp-file and memory runs are green, and `.env.orchestrator`
  holds no `SOURCE_DATE_EPOCH` or `RL_*` (Revision 10, "For the lead").
- A runtime flag for a test result would be configuration that a forgotten setting could flip.

A13. **The T1 recompile test is handed to M5-11** (the build's blocker; follows from Revision 10 item 5).
- `tests/agents/test_intake_t1.py::test_a_recompile_from_the_recorded_selection_gives_the_same_digest` (from :397) recompiles
  without `prompts=`, so the digest no longer matches.
- M5-11 owns that one edit in the same commit: add `prompts=prompt_digests(Path(intake.__file__).parent / "charters")` to
  its `CompileRequest` (:402-405) and the import. No assertion is weakened.

### Part B: M5-7 (`eda.profile`'s fe.leakage pack)

B1. **Four codes join `CHECK_ERROR_CODES`** (amends M5a §7.7's set, M5a.md:765; the review's minor finding).
- Evidence. W7 src/ds_agents/checks/models.py:69-72 adds `target_missing`, `target_empty`, `target_constant` and
  `columns_not_unique`, which the lead has already done.
- Each is a fixed code with no value in it (W7 skills/fe.leakage/checks/leakage_checks.py:73-74 and :150-167, returned with
  status `error`). Under `cloud_ok` and `redacted` it therefore passes FILTER_V2 verbatim
  (W7 policy/data_policy.py:825-826), and the agent and the card learn why the check could not run.
- `unhashable_cell:<column>` stays out, because it carries a column name. Under those two policies it is replaced by the
  fixed text (data_policy.py:827-832), and its status `error` is still shown.
- The lead's W0c test change (W7 tests/test_checks_models_w0c.py) goes in the same commit.

B2. **`leak.target_in_features` may return `warn`** (`details.reason: "too_few_rows"`; leakage_checks.py:170-173 and
:213-221).
- When a categorical target averages fewer than `MIN_ROWS_PER_LEVEL` rows per class, not even a copy of the target can be
  assessed. The check then returns `warn`, not `pass`. A flagged column still gives `fail`.
- This is a status the contract already has (checks/models.py:209), and nothing goes silent:
  - the runner counts `warn` as `ok` (checks/runner.py:122);
  - the runtime records effect `warned` and appends `check.warn` (runtime.py:2400-2402 and :2411);
  - the published report prints the line in `## Checks overridden, warned or skipped` (publisher.py:383-385).
- It amends no `on_fail` mapping: `warn` is not a failure, so the entry's `gate` does not fire. That is COOKBOOKS 6.2's
  meaning: recorded, shown to the critic and in the report's limitations, and execution continues.

B3. **The rule names and thresholds** (leakage_checks.py:1-33 and :49-57; the methodologist review's findings).
- `details.rules` is `["presence", "levels", "separation"]` for a categorical target and `["copy", "rank_copy"]` for a
  continuous one. Each flagged entry names its `rule`.
- The constants are module constants, not arguments, so no cookbook can weaken them: `MIN_LAMBDA = 0.99`,
  `MIN_AUC = 0.99`, `MIN_RANK_COPY = 0.999`, `MIN_LEVEL_ROWS = 5`, `MIN_ROWS_PER_LEVEL = 20`, `MAX_LEVELS = 20` and
  `MAX_NUMERIC_BINS = 10`. The ISO pattern is §7.1's.
- The function is pure and deterministic. The AUC is the Mann-Whitney statistic over pandas' average ranks, and every
  order is file order.
- This revision freezes the names and constants, which M5-8's scorer and the trap files read. It does not give the ship
  verdict. §7's "ships only with the methodologist's verdict **ship**" stands, and the wave 7 fix has not been re-reviewed.
- Residuals, recorded as the module docstring and SKILL.md state them:
  - columns that are not assessed (ids, text without nulls) leave a `pass`. They are named in the stored message and
    `details.not_assessed`, not in the published block;
  - `presence` needs at least 5 nulls and 5 non-nulls, so a leak carried by fewer than 5 rows of one class is not seen by
    that rule;
  - a non-monotone numeric leak, a multiclass threshold leak, a datetime cut inside a bin, and a continuous target's
    non-monotone transform are not seen. Those are `leak.suspicious_correlation`'s job in the ML lane.

B4. **Trap 9 moves from `eda.profile` to `ml.tabular_classification`** (the methodologist's confirmed ruling).
- §8.3 row 9's check is `model.implausible_score`, which reads model scores on ML's baselines step. `eda.profile` fits no
  model.
- COOKBOOKS.md:434 already lists 9 for `ml.tabular_classification`, so §8.3's frozen subset (traps listed for a Wave 1
  cookbook) is unchanged. `eda.profile` scores traps 4 and 18.

B5. **`dsa cookbook test` cannot yet state `warn`.** W7 cli_cookbook.py:82 has
`CHECK_EXPECTATIONS = ("pass", "fail", "ask_owner")`. The next holder of `cli_cookbook.py` (Revision 11 A6's package after
M5-11) adds `"warn"`, so that trap 18's `dq.pii_scan: warn` can be a golden expectation. Until then it is proven by the pack
test and `tests/content/test_wave1.py`.

### For the lead (not ruled here; no other doc is edited by this revision)

- **Fix order for M5-11.** A2 (drop `counts`), A3 (`detail` on `pdf_unavailable`), A7 (`len(lines)`) and A10 (count images
  before stripping), each with its test. A13's test edit goes in the M5-11 commit. A1's runtime line lands with
  `production_deps`' checks.
- **Doc edits owed.**
  - `docs/COOKBOOKS.md:432`: drop 9 from `eda.profile`'s trap list (B4) and name the move in M5-7's close note.
  - `render/pdf.py:27-30` (M5-5's docstring): "one `service.degraded` per render with these counts" becomes "one
    `service.degraded` per render; the counts are recomputed from the registered HTML" (A2). That file is M5-5's, so this
    needs a hand-over.
  - M5a.md:765's `CHECK_ERROR_CODES` line: a pointer to B1.
  - A grep of docs/TRD.md, docs/contracts/M3a.md and docs/SPEC.md for `CHECK_ERROR_CODES`, `pdf_unavailable`,
    `pdf_glyph_missing`, `deviations:<n>`, `(<status>)`, `target_in_features` and `trap 9` finds none, so no TRD or M3a edit
    is due for this revision.
- **Before the first live T2 run** (A6). Set `budget.monthly_usd`, or `budget.daily_usd`, to no more than what is left on
  the Claude key, about $20 today. The seeded $10 a day does not protect a $20 balance over two days.
- **Pre-existing drift, outside this revision.** The M4b conflict events add a `path` key to `service.degraded`
  (publisher.py:947 and :970). Under A2's reading they should carry `detail` or a model change. That needs an M4b item.
- **Optional for `cards.py`'s next holder.** A fixed `T2_BANNERS` text for `pdf_glyph_missing`, such as "Some characters
  could not be drawn in the PDF and show as boxes". B3's code-itself rendering already meets the guarantee.
- **Still open from the wave 7 notes.**
  - The regression tests M5-11 did not run: tests/engine/test_t1_flow.py, tests/engine/test_substrate_dag.py's timeout
    case, tests/agents/test_reporter.py's `production_deps` case, tests/gateway/test_plan_command.py, and the
    `studio_scenario_t1_step` golden.
  - M5-7's trap-file shape (`cookbook`, `step`, `check`, `params`, `twin_params`, `positive_profile`/`twin_profile`, `csv`),
    which M5-8's `bench_task.v1.json` must read.
  - The `stat.srm` floor rule against `stats.hypothesis_test`'s `arm_column`.
  - `stats.ab_test`'s tier against `cli_cookbook`'s hard-coded T1 compile.
  - B-87 before the T2 branch runs live (M5a.md:4949).
  - Revision 11 B8's merge order.

### Verified in this revision

Only this file was written. There was no network, no Docker, no git write and no test run (a docs-only lane: the task
named no test path).
- **Read:** tmp/wave7_result.json, lanes 0 and 2 (brief blockers, build and fix summaries, open issues, review findings),
  with the shared venv's python and `json`. M5b.md:109-230, :460-512, :872-915 and :974-1766, and M5a.md:6515-6523.
- **Code read in W:**
  - agents/intake.py:25-50, :108-122, :350-395, :546-548 and :600-690;
  - artifacts/publisher.py:55-100, :379-420 and :561-760;
  - engine/runtime.py:1632-1650, :2350-2415 and :2874-2882;
  - cli_replay.py:85-135 and :186-200;
  - engine/substrate.py:40-42; substrate_reconciler.py:121, :232-234, :831-852 and :1474-1484 (read only);
  - engine/replay.py:193-196;
  - budget/pg_ledger.py:8-20; budget/kinds.d/M1.json:1-30; db/migrations/0005_kinds_v1.sql:36-37;
  - render/pdf.py:1-40; artifacts/media.py:50-62; render/markup.py:197-213;
  - checks/claims.py:523-533 and its `target` rule at :344;
  - events/models.py:198-201; plan/ir.py:101-102; the event schema's `additionalProperties`;
  - gateway/cards.py:296-321; artifacts/cas.py:52-57 and :90-98;
  - llm.py's exception classes; the grep for `ServiceDegraded` readers.
- **Code read in W7:** skills/fe.leakage/checks/leakage_checks.py (whole) and checks.yaml;
  src/ds_agents/checks/models.py:55-75 and :205-222; checks/runner.py:27 and :122; policy/data_policy.py:815-840; `git status`
  (only models.py and its W0c test are modified among tracked files).
- **Ran:** `re.fullmatch(plan.ir.NAME, …)` with W's `src` on the path. `render_failed`, `figure_lost`, `figure_invalid`,
  `render_error`, `url_refused` and `figures_too_large` match; `url_refused:3` and `U+0500` do not.
- **Not verified:**
  - where a T1 run with a missing blob first fails (A4);
  - that M5-11's 108 tests and M5-7's pack tests pass, which their builders report and this lane did not re-run;
  - the live ledger admitting a frontier `plan.draft` under `T2_PLAN_BUDGET` (only a live run shows it);
  - the 200-seed clean-data margins the M5-7 review quotes;
  - the live value of `budget.daily_usd` and `budget.monthly_usd` (only the seed was read).

## Revision 13 (2026-11-23): what M5-7 part 2 (`stats.ab_test` v2.0.0) defaulted or left open

Wave 10 built M5-7 part 2 in wt_m57b (branch m5/cookbooks2, 0d34cb5). It fixed `stats.ab_test` in place as v2.0.0 and added
its packs, the `ab_conversion` and `ab_continuous` generators, traps 1, 2, 3, 13, 15 and 16, and six goldens. The
methodologist reviewed it twice (waves 10 and 11), and the build was fixed after each review. Nobody re-reviewed the second
fix. This revision freezes what the build defaulted, or overrules it and states the code change, so that no deviation stays
silent. It only appends. Where it differs from §7, §8.1, §8.3, §13 item 9 or Revision 12, it wins. "W" is wt_m57b, and
every line number is in W unless it says otherwise.

**At a glance.**
- Frozen: C1 (the v2 shape), C3 (Holm sizing at alpha/m), C6 (sequential removed), C8 (the SRM sentence; corrects §13 item
  9(b)), C9 (Revision 12 B5 stays open) and C10 (the error codes, the lead's file).
- Frozen with two changes: C2 (the trap-file shape). The result fixtures become a map, and trap 15's
  `expected.method_choices` takes EVALUATION §2's form.
- Overruled:
  - C4: `stat.power_recomputed` reads the registered design from the params, not from the executor's spec.
  - C5: `covariate_for_cuped` is dropped, not ignored.
  - C7: a new check ties the estimate to the data and to `control_arm`.
- `stats.ab_test` does not ship until C2, C4, C5, C7 and C10 land and the methodologist gives **ship** (§7). The order is
  under "Ordered changes".

C1. **The v2 shape is frozen as built** (the scoping brief's item (a); this supersedes the descriptive mentions of ab_test's
`srm` and `memo` steps in §7, M5a and COOKBOOKS §8.1).
- Facts.
  - v1.2.1 had three executor steps. V012 refused it at T1 (plan/validator.py:331-335, "T1 needs exactly one executor
    step"), though its `tier_min` is T1.
  - v2 (ab_test.md:48-129) runs `profile` (a tool step) and then `select` (a tool step) in analyze mode, and one executor
    per mode: `design` in design mode, `analyze` in analyze mode.
  - The profile step carries the five guards (:57-61). The memo is an output of the executor.
  - `unit_column` is `required_if` analyze (:16), because a design has no data.
  - `bayesian` and `effect_plot` are gone, because the pack `stats.bayesian_ab` does not exist (V010).
- Ruling. Frozen. Two more points are frozen with it:
  - §7's "its `expect.checks` asserts `stat.prereg_followed: pass`" binds the goldens whose analyst step runs, which are
    `ab_known_lift` and `ab_no_effect`. The SRM, peeking and unit goldens gate at the profile step, so `analyze` never
    runs in them.
  - The lead acknowledges the two KNOWN_GAPS removals outside M5-7's row, as Revision 9 item 4 did:
    tests/test_cookbook_content.py (`stats/ab_test`) and tests/plan/test_catalogue_real_tree.py (`stats.ab_test`). Each
    loses only that entry.
- Live risk, not ruled.
  - The profile step runs five pack checks, each in its own fresh kernel session (Revision 11 A2, `CHECK_WALL_S = 120`).
    Its budget is `{wall_s: 90, sandbox_cpu_s: 90}` (:62).
  - Whether those sessions count against the step's 90 s was not traced here. The live T1/S2 row measures it.

C2. **The trap-file shape M5-8 reads** (Revision 12's "Still open" item at M5b.md:2056; wave 11 finding 6).
- Facts.
  - A trap file is EVALUATION §2's task plus scoring keys. Part 1 used `cookbook`, `step`, `check`, `params`, `plant`,
    `twin_params`, `positive_profile`/`twin_profile`, `positive`, `twin` and `csv` (trap_04.yaml and trap_18.yaml).
  - Part 2 added these keys:
    - `twin_plan_params` (trap_15.yaml:21);
    - `positive_result`/`twin_result` (trap_03.yaml:20-21);
    - `patch` (trap_16.yaml:20);
    - `rule_id` (trap_15.yaml:22);
    - `expected.compile` (trap_16.yaml:13).
  - Its own tests read them (test_wave1.py:539-541, :549, :616, :629 and :646-662).
  - Trap 15's twin needs both overrides. The wave 11 probe (N7) on trap 15's twin data shows why:
    - merging `twin_params` into the plan params gives a setup error ("paired long form needs unit_column");
    - the positive's plan params give `cont2`/`welch_t`;
    - only `twin_plan_params` gives `cont2_paired`/`paired_t`, which is §8.3's frozen twin.
- Ruling. The trap keys are frozen as below.
  - `BenchTask` (§8.1) gains them as optional fields, each required as its comment says when `suite == "traps"`.
  - `bench_task.v1.json` is generated from the model, and the model keeps `extra="forbid"`.

```python
class TrapOutcome(Frozen):
    status: str                     # a check status, the selected test (compile_choice), a compile code, or "compiled"
    class_: Literal["gate", "retry", "warn", "compile_choice", "compile_error", "cut"] | None = Field(alias="class")
class TrapPatch(Frozen):
    step: NameStr                   # a step id of the trap's cookbook
    set: dict[str, Json]            # a dotted path under that step -> its new value; every path must already exist
class BenchTask(Frozen):            # additions; each is None or empty outside suite "traps"
    cookbook: str | None = None     # the cookbook the row compiles; §8.3's cookbook_cut:<id> reads this key
    step: NameStr | None = None
    check: str | None = None        # §8.3's "Check or rule": a check id, a table stem (test_selector) or a compile code
    params: dict[str, Json] = {}    # the positive case's cookbook params
    plant: Literal["params", "profile", "cookbook_patch"] | None = None
    twin_params: dict[str, Json] | None = None        # the generator override: {**attachments[0].params, **twin_params}
    twin_plan_params: dict[str, Json] | None = None   # the cookbook params override: {**params, **twin_plan_params}
    positive_profile: str | None = None               # paths relative to bench/tasks/traps/
    twin_profile: str | None = None
    positive_artifacts: dict[NameStr, str] = {}       # $artifact.<name> -> a fixture path, for executor artifacts only
    twin_artifacts: dict[NameStr, str] = {}
    patch: TrapPatch | None = None                    # exactly when plant == "cookbook_patch"
    rule_id: dict[Literal["positive", "twin"], str] | None = None   # when plant == "profile" and check is a table stem
    csv: dict[Literal["lineterminator", "index"], Json] | None = None
    positive: TrapOutcome | None = None               # required for a trap
    twin: TrapOutcome | None = None                   # null: the row has no twin (§7)
```

- What the keys mean.
  - **Merges.** Both merges are shallow, top-level keys only.
    - Without `twin_params`, the twin uses the positive's generator data. Trap 3's twin differs only by its artifact
      fixture, and trap 16's only by the unpatched cookbook.
    - Without `twin_plan_params`, the twin compiles with `params`.
  - **Overrides.** `twin_plan_params` changes cookbook params only. The twin stays "same generator, fault knob off" (§8.3),
    and only `twin_params` may turn the knob.
  - **Artifact fixtures.** `positive_artifacts` and `twin_artifacts` bind `$artifact.<name>` for an artifact that only a
    kernel run writes. The scorer resolves every other binding through M5a §6.2's resolver, as §8.3 (a) says. If an entry
    binds an executor artifact that has no fixture, that row is a setup error and is never scored.
  - **Patches.** `patch` is applied to the parsed front matter of a copy of the cookbook (§8.3 (b)). A path that does not
    exist is a setup error for that row, never a silent no-op. test_wave1's `_ab_patched_root` (:646-662) edits the text by
    regex. That is a test helper, not the scorer's rule.
  - **csv.** `csv` states how the generator frame is serialised before it is hashed and staged
    (`DataFrame.to_csv(index=…, lineterminator=…)`).
- **Changes ordered** (M5-7's files, before M5-8 starts).
  - trap_03.yaml:20-21 become `positive_artifacts: {result: fixtures/trap_03_positive_result.json}` and
    `twin_artifacts: {result: fixtures/trap_03_twin_result.json}`. test_wave1.py:616 then reads
    `t[f"{which}_artifacts"]["result"]`.
    - Why: a key that names one artifact would make M5-8 hard-code `result`, and traps 9 and 21 bind other executor
      artifacts.
  - trap_15.yaml:13's `method_choices: {select: welch_t}` becomes EVALUATION §2's form,
    `{select: {rule_id: cont2, "out.test": welch_t}}`, and test_wave1.py:541 compares that form.
    - Why: `expected.method_choices` then has one shape in the workflow and trap suites.
- Also frozen.
  - `expected.compile: <code>` (trap_16.yaml:13) joins `Expected` as an optional field. Only the hermetic suite scores it. A
    live run cannot apply a cookbook patch, so that component is `n/a` there.
  - Trap 15 compiles `stats.hypothesis_test` (trap_15.yaml:15).
    - Why: `stats.ab_test` fixes `design.paired: false` in its select inputs (ab_test.md:74), so §8.3's paired twin cannot
      come from it.
    - COOKBOOKS §10 lists trap 15 for both cookbooks, so §8.3's subset is unchanged. A cut of `stats.ab_test` does not
      remove row 15.
  - Trap 15's generator values `n_per_arm: 120, shift: 0.5` (trap_15.yaml:9) are the builder's. The SDs are the brief's.

C3. **The primary is sized at its Holm threshold alpha/m. Frozen as built**, with m taken from the params by C4. Gatekeeping
is not taken.
- Facts.
  - **The registered family.** It is {primary, guardrails} under Holm:
    - the pre-registration sets `multiplicity: holm` and `guardrails: $params.guardrails` (ab_test.md:42-43);
    - `stat.multiplicity_applied` runs over `[$params.metric, $params.guardrails]` (:118);
    - §8.3 row 3 and EVALUATION §2's example use the same family.
  - **The decision.** The decision rests on the primary's Holm-adjusted p (ab_result.md:21; ab_test.md analyze step 2).
  - **Why alpha/m.** Holm's first step tests the smallest p at alpha/m (Holm 1979). With a real effect on the primary and
    null guardrails, the primary usually has the smallest p, so its threshold is alpha/m.
    - The wave 11 probe (N1) sized a design at plain alpha. Its power is 0.80 at m = 1, 0.62 at m = 4 and 0.465 at m = 13.
  - **The build.**
    - `power_recomputed` sizes at `alpha / (s·m)` with m = 1 + the number of distinct guardrails (power.py:185-188 and
      :203).
    - `power_reported` expects `mde.alpha == alpha / len(result.family)` (power.py:148-150).
    - With no family, m = 1, so `stats.hypothesis_test` is unchanged.
- Ruling. Frozen.
  - `power_reported`'s m reads `result.family`, which the executor writes. It still traces to the registered family.
    `stat.multiplicity_applied` (retry) fails a family whose names are not exactly the registered ones, and gives an error
    on a duplicate (multiplicity.py:64-75 and :90-102). So whenever that check passes, `len(result.family)` is the
    registered m.
  - The cost is visible to the owner.
    - At baseline .10, mde .02, alpha .05 two-sided and power .8, n per arm is 3839 at m = 1, 5453 at m = 4 and 6812 at
      m = 13 (computed here with scipy).
    - `details.family_size` names m, and the design memo states m and n under `report.numbers_traced`.
- Not taken: gatekeeping. That would test the primary at alpha with Holm among the guardrails only, or test the guardrails
  only after the primary is rejected.
  - It changes the frozen family and its decision rule, not just the sizing. `multiplicity_applied`'s recompute, trap 3's
    fixtures and the meaning of §8.3 row 3, the pre-registration's `multiplicity` value and ab_result.v1's `p_adjusted`
    would all move.
  - The form that tests the primary at alpha and Holm-tests the guardrails at alpha separately does not hold the
    family-wise error over {primary, guardrails} at alpha.
  - The serial form tests no guardrail when the primary is not rejected, so a harm on a guardrail can go untested.
  - It may return only as a new `multiplicity` value with its own check and trap row, through a revision or an ADR. It is
    not a param flip.

C4. **`stat.power_recomputed` reads the registered design from the params. The build is overruled** (fix 2's open issue 3).
- Facts.
  - The check recomputes n from the spec the executor wrote:
    - m from `spec.guardrails` (power.py:185-188);
    - alpha, power, sided, mde and baseline_rate from the same spec (:181-197).
  - Its registry entry binds only `{spec: $artifact.design_spec}` (skills/stats.power/checks/checks.yaml), and ab_test
    passes only `{tolerance: 0.02}` (ab_test.md:91).
  - So these specs pass:
    - one that leaves out `guardrails` while `params.guardrails` is set, sized at m = 1;
    - one that writes alpha .10 where the param says .05, or power .7, sized at a smaller n.
  - The registered design is the set of compiled params, which are in the digest. The spec is the executor's copy, so
    today n traces only to that copy.
  - A continuous design's `sd` (:198-201) has no param at all. A design has no data (`inputs: {}` in
    ab_design_known_n.yaml), so that sd traces to nothing.
- Ruling. The check first compares the spec's design inputs with the registered values, then recomputes n from them.
- **Change ordered** (M5-7's files).
  - skills/stats.power/checks/checks.yaml: `stat.power_recomputed` binds `spec: $artifact.design_spec` plus `$args.<n>`
    for `guardrails`, `alpha`, `power`, `sided`, `mde`, `baseline_rate` and `sd`. Its args stay `{tolerance: 0.02}`.
  - `power_recomputed(spec, *, guardrails, alpha, power, sided, mde, baseline_rate, sd, tolerance=0.02)`, in this order:
    - a duplicate in `guardrails` is an error, `family_invalid`, as at multiplicity.py:67-69;
    - otherwise it fails with `spec_disagrees_with_params`, naming the fields in `details.fields`, when:
      - the spec's `alpha`, `power`, `sided` or `mde` differs from its arg (numbers by more than 1e-12);
      - `set(spec.guardrails or [])` is not `set(guardrails)`;
      - `metric_type` is not `continuous` exactly when `sd` is not null;
      - for a continuous spec, `spec.sd` differs from `sd`, or for a binary spec, `spec.baseline_rate` differs from
        `baseline_rate`;
    - otherwise m = 1 + len(guardrails), and n is recomputed as today.
  - ab_test.md:
    - a new param `sd: {type: float, default: null, min: 0, description: "design mode, continuous metric: the per-unit
      standard deviation the design assumes"}`;
    - `baseline_rate`'s `required_if` becomes `"params.mode == 'design' and params.sd is null"` (`is null` is in the
      condition grammar, plan/conditions.py:8-9);
    - the design step's entry (:91) passes the seven args from `$params`.
  - test_power_checks.py:
    - each disagreement fails with its field named;
    - a spec without guardrails fails when [g1, g2, g3] is registered;
    - the frozen 3839 and 5453 cases pass with matching args;
    - a duplicate gives `family_invalid`.
  - test_wave1.py:511 calls the check with the golden's params.
- Why not guardrails alone: the same lines read alpha, power, sided and mde, and each has the same hole.

C5. **`covariate_for_cuped` is dropped. The build is overruled** (wave 11 finding 5; fix 2's open issue 2).
- Facts.
  - Wave 10's finding 4 made CUPED design-only, but the param stayed (ab_test.md:27). In analyze mode it compiles and is
    ignored.
  - The build's remedy is a sentence in analyze step 5 (ab_test.md:208-209) asking the memo to say that CUPED was not
    applied, and test_wave1.py:775-778 checks the cookbook's text. Whether the memo says it depends on the model, and no
    check reads it.
  - `ParamSpec` has no forbid-if rule. It has `required`, `required_if`, `default`, `values`, `min` and `max` only
    (src/ds_agents/plan/cookbooks.py:105-131).
  - The param cannot work in design mode either. A design has no input data (`requires` is analyze-only, ab_test.md:32),
    so the `rho` behind 1 - rho^2 traces to no artifact. That is design step 3 (:172) and ab_design.v1's `cuped.rho`
    (ab_design.v1.schema.json:21-25).
  - The compiler refuses an unknown param with C003 (`unknown param`, compiler.py:632-634).
- Ruling. v2 has no CUPED. The param goes, so a request that sets it fails to compile with C003, in either mode, and the
  failure is named.
- **Change ordered** (M5-7's files).
  - ab_test.md:
    - delete :27 and design step 3 (:172-173);
    - delete the CUPED sentence of analyze step 5 (:208-209);
    - the 2.0.0 changelog note says "covariate_for_cuped is dropped: a design has no data to estimate rho, and the analysis
      has no adjusted estimator".
  - Remove `cuped` from ab_design.v1.schema.json.
  - experiment_design SKILL.md:4 and :27-28 say that CUPED is not in v2.
  - test_wave1.py:775-778 becomes a test that `covariate_for_cuped: <column>` gives C003 at T1 in both modes.
- Not taken.
  - A `forbidden_if` on `ParamSpec`: it changes M3a's loader and M5a's compiler and adds a violation code, all for one
    param, and design mode's rho would stay untraced.
  - The memo limitation alone (the build): a guarantee that rests on model-written text is not a mechanism.
- What must exist before CUPED returns (a revision with the methodologist's verdict).
  - For analysis, all of these:
    - a `test_selector` row for the adjusted continuous metric: Welch's t on Y - theta(X - mean X), with its interval;
    - ab_result.v1's `cuped` member back, with the rule that `estimate`, `ci` and `p` are the adjusted values and
      `estimate_raw` is context only;
    - a check that recomputes theta and the adjusted estimate from the staged rows and fails when `result.estimate`
      differs;
    - the covariate named in the pre-registration block, because choosing it after the data is a forking path;
    - a check that the covariate is pre-period (its time column ends before the first exposure day), because Deng, Xu,
      Kohavi & Walker 2013 require a pre-period covariate.
  - For design, rho must come from a pre-period dataset given as a design-mode input (computed in a cell), or from an
    owner-given `cuped_rho` param, so that the number traces.

C6. **`sequential_msprt` stays removed. Frozen as built.**
- Evidence.
  - stop_rule.py:34 has `RULES = ("fixed_horizon",)`, and :74-75 return `rule_unknown` for any other rule.
  - ab_test.md:28 and ab_design.v1's `stop_rule` enum allow only `fixed_horizon`.
  - The wave 11 probe found that the compile refuses `stop_rule: sequential_msprt` with C003.
- What must exist before it returns:
  - a `test_selector` row, keyed on the stop rule, whose `out.test` is an always-valid estimator (mSPRT) and whose
    `out.ci_method` is its confidence sequence, so that `stat.method_matches_choice` and `stat.effect_ci_present` accept an
    honest sequential analysis;
  - the mixing parameter in the pre-registration block, locked at the plan gate;
  - a check that recomputes the always-valid p from the staged rows at the observed stop and fails when `result.p`
    differs. Johari et al. 2022 give the guarantee for the always-valid p, not for the rule's name;
  - a `stop_rule_respected` branch that checks what the rule allows (a stop at or before the maximum horizon), never an
    unconditional `pass` (wave 10 finding 1);
  - a pack golden and a sequential twin for trap 2.

C7. **A check ties the estimate to the data and to `control_arm`. The build is overruled** (fix 1's open issue 2; fix 2's
open issue 5).
- Facts.
  - The estimand is treatment minus `control_arm` (ab_result.v1.schema.json:26, :144, :219 and :293; ab_test.md:41 and
    analyze step 1).
  - The profile orders arms by sorted label (design.py:89 and :255, per wave 10 finding 2). For arms named old and new, a
    "second minus first" estimate is control minus treatment.
  - `effect_ci_present` ties the estimate to `mean_difference` and to the interval (hypothesis_checks.py:204-222).
    `multiplicity_applied` ties `family[0]` to the result (multiplicity.py:90-96). Neither reads `control_arm`.
  - The wave 11 probe (N2) wrote a result as control minus treatment in every field, and it passed.
  - The sign of the estimate is the decision. A wrong sign under a correct label is a number in a deliverable that does
    not trace to the data.
- Ruling. A new check, `stat.effect_orientation`, in a new module `skills/stats.test_selection/checks/orientation.py`.
  - The module loads standalone (numpy, scipy and pandas only).
  - The pack stays at 1.2.0, because it has not shipped.
  - Registry entry:
    - `entry: orientation:effect_orientation`;
    - binds `{rows: $dataset.events, result: $artifact.result, arm_column: $args.arm_column, metric: $args.metric,
      control_arm: $args.control_arm}`;
    - on_fail_default `retry`, blocking true, citation Kohavi, Tang & Xu 2020 ch. 2.
  - ab_test's `analyze` gains `{check: stat.effect_orientation, args: {arm_column: $params.arm_column, metric:
    $params.metric, control_arm: $params.control_arm}, on_fail: retry}`.
  - `$dataset.events` resolves on `analyze`, which has `events` as an input (checks/binds.py:13; ab_test.md:109).
- Behaviour, in order. Errors:
  - `arm_column` or `metric` is not a column: error, `column_missing`.
  - Among rows whose metric is not null, `control_arm` must be present and exactly one other arm must exist. Otherwise:
    error, `arms_missing`.
  - A non-numeric, non-bool metric: error, `metric_not_numeric`.
- Behaviour, in order. Statuses:
  - `result.method_used == "none"`: pass, because no test ran.
  - With T the treatment's metric values and C the control's, the check computes d by `result.effect_size`:
    - `risk_difference` and `mean_difference`: d = mean(T) - mean(C), where a bool counts as 0/1;
    - `cliffs_delta`: d = P(T > C) - P(T < C) over all pairs, with ties counted half (from the Mann-Whitney U);
    - `rate_ratio`: d = mean(T) / mean(C). This is the MLE of a Poisson or quasi-Poisson GLM whose only covariate is the
      arm. A zero control mean gives `warn`.
  - Any other effect size (`hazard_ratio`, or `none` on a tie): `warn` with `details.reason: orientation_unverified`. It is
    recorded and printed in the report's warned block (Revision 12 B2's path).
  - When |result.estimate - d| > 1e-9 · max(1, |d|): fail.
    - `details` holds `{recomputed, estimate, effect_size}`.
    - The message holds no arm label or row value.
  - Otherwise: pass.
- Tests.
  - Pack tests:
    - arms old/new with control old: new - old passes and old - new fails, for a binary and for a continuous metric;
    - a Cliff's delta case;
    - a `hazard_ratio` result warns;
    - three arms give `arms_missing`;
    - a missing column gives `column_missing`.
  - test_wave1: ab_known_lift's CSV with the golden's `truth.estimate` passes.
- Residual, named: the guardrail members (`family[1:]`) are not recomputed, because ab_result.v1 does not name each
  member's effect scale.

C8. **The SRM-count sentence** (corrects §13 item 9(b), M5b.md:631-633; wave 11 finding 7).
- Facts.
  - Item 9(b) says "so differential missingness also trips SRM".
  - The wave 11 probe (N5) used ab_conversion seed 9 with 10,000 per arm and 3.8 % of arm B's outcomes nulled. The counts
    were {A: 10000, B: 9619}, and `srm_check` passed at alpha 0.001.
- Ruling.
  - Item 9(b)'s clause now reads "so differential missingness can trip SRM when the loss is large; a loss of a few percent
    passes it at alpha 0.001".
  - The build's wording is frozen: experiment_design SKILL.md:41, test_selection SKILL.md:70, and ab_result.md:28.
    ab_result.md:28 is the memo's per-arm count of rows with a missing metric, printed beside the assigned counts. Both
    numbers come from the analyze step's cells and fall under `report.numbers_traced` (test_wave1.py:781-787).
- Residual, named. No check tests missingness by arm. The guard is the memo line plus the critic. Two backlog items remain:
  - a warn-level check on `analyze` (the share of missing metric values by arm). It must not go on `profile`: missingness
    of the outcome by arm is a statistic of the outcome by arm, which M4b-D18 keeps out of the outcome-blind profile;
  - M4b's `arms.units` (§13 item 9(b)).

C9. **Revision 12 B5 is still open.**
- `CHECK_EXPECTATIONS = ("pass", "fail", "ask_owner")` is unchanged at cli_cookbook.py:82, in W and in the live checkout
  (read only).
- M5-7 part 2 needed no change. No ab golden expects `warn`. `horizon_unverified` and the sequential error are proved by
  pack tests.
- B5 stands. The next holder of `cli_cookbook.py` adds `"warn"`. In the same commit, cookbooks/eda/goldens/trap18_pii.yaml
  gets `expect.checks: {dq.pii_scan: warn}`, and its comment at :1-3 goes.
- `"error"` is not added, because no golden needs it.

C10. **Check error codes** (the lead's file, as Revision 12 B1; amends M5a §7.7's set).
- The codes are:
  - from dq_checks.py: `key_missing` and `arms_missing`;
  - from multiplicity.py:64-75: `family_missing`, `family_invalid` and `method_unsupported`;
  - from power.py and dq_checks.py: `spec_invalid`;
  - from stop_rule.py:75: `rule_unknown`;
  - from C7: `column_missing` and `metric_not_numeric`.
- These codes join `CHECK_ERROR_CODES` (src/ds_agents/checks/models.py:68-72, with its W0c test).
- Each is a fixed code with no value in it, so under `cloud_ok` and `redacted` it passes FILTER_V2 verbatim.
- Without them, nothing is silent, because the `error` status still shows. But the message becomes the fixed text, and the
  agent cannot learn why the check could not run.

### Ordered changes

1. **C2 (M5-7; blocks M5-8):** trap_03.yaml:20-21 and test_wave1.py:616; trap_15.yaml:13 and test_wave1.py:541.
2. **C5, then C4 (M5-7; both edit ab_test.md's params, so serial):**
   - C5: drop `covariate_for_cuped`, design step 3, analyze step 5's sentence, ab_design.v1's `cuped` and the
     experiment_design SKILL lines, then replace test_wave1.py:775-778.
   - C4: power_recomputed's registered args, the `sd` param, `baseline_rate`'s `required_if`, and the tests.
3. **C7 (M5-7):** `stat.effect_orientation`, its registry entry, ab_test's analyze entry and its tests.
4. **C10 (the lead):** the nine codes in `CHECK_ERROR_CODES` and its W0c test, in the same merge as 2 and 3.
5. **The methodologist re-reviews** W after steps 1-4 (§7's **ship**). The second fix was never re-reviewed.
6. **Then** `dsa cookbook test stats.ab_test` and `eda.profile`, and the named hermetic paths. Live: the T1/S2 row (C1's
   timing risk).

### The next M5-7 lane: `ml.tabular_classification` (trap 9) must first

- **Start after steps 1-4 have merged.** test_wave1.py and both KNOWN_GAPS tables are shared files. Serialize, or get a
  hand-over.
- **Split the lane.** Wave 10's scoping (lane 2, blocker 1) proposed two lanes:
  - ML-a, the validation floor: the `leak.*` rewrite of Revisions 3-7, C012 gates on split's `leak.temporal_split` and
    `leak.split_disjoint` and on features' `leak.preprocessing_in_pipeline`, `schema.scheme_matches_choice`, traps 5, 6
    and 7, and the `panel_time` row.
  - ML-b: the `model.*` checks, the four packs, the `cv_metrics.v1` and `classification_metrics.v1` schemas,
    `model_family.csv`, and traps 8, 9 and 21.
  - Trap 9 is ML-b's (Revision 12 B4). It cannot score until the whole cookbook compiles at T2 (`tier_min: T2`,
    tabular_classification.md:7), because §8.3 (a) resolves bindings through the compiled plan.
  - The shipped leak functions still have the old train/test-key signatures (no_temporal_leakage.py:76 and :125), so ML-a
    goes first.
- **Inventory the compile before any content.** Run the T1 and T2 compiles, then list every V009, V010, V011 and C012
  violation in the lane brief. Wave 10's scoping measured:
  - V009 on 17 checks;
  - V010 on 4 packs and 2 schemas;
  - V011 at T2: the longest path needs 5940 s of wall time and 3900 s of `sandbox_cpu_s`, against caps of 3060 s each.
  - That measurement was not re-run here.
- **Get a revision ruling on the V011 fit before building.** The choice is between step budgets, the cookbook's T2 budget
  (`T2: {usd: 3.00, wall_s: 5400}`, :206) and the tier cap. It must not be a quiet edit.
- **Write trap 9's file in C2's shape.**
  - Keys: tier T2, `cookbook: ml.tabular_classification`, `step: baselines`, `check: model.implausible_score`,
    `plant: params`.
  - `positive_artifacts`/`twin_artifacts` hold the executor artifact the check binds (the baselines' scores).
  - Outcomes: positive `{status: fail, class: gate}` (:125's `on_fail: gate`), twin `{status: pass, class: null}`.
  - The generator: EVALUATION §4 row 9 is "a feature equal to the label shifted by one day". `tabular_signal` has a
    `leak_column` knob (trap_04.yaml:9) but no time shift. Either add the knob, with its oracle test, or record why the
    existing knob is the same fault.
- **Ask the methodologist before code** whether `model.implausible_score`'s threshold becomes a module constant (as Revision
  12 B3 did for fe.leakage) or stays the cookbook arg `max_vs_dummy_gain: 0.6` (:125), which any cookbook can weaken.
- **Close two KNOWN_GAPS.**
  - `leak.feature_after_label` has no `tolerance` on split and features (the `$args` rule).
  - cv_scheme's golden has no `default_option`.
- **List the lane's new error codes in its brief**, so they reach C10's route before review.
- **Reuse `dq.rows_min`.**

### For the lead (not ruled here; no other doc is edited by this revision)

- **Doc debt.**
  - COOKBOOKS §8.1's example golden (`steps: [profile, srm, select, analyze, memo]`) becomes `[profile, select, analyze]`.
  - COOKBOOKS §10's ab_test row drops "CUPED" (C5).
  - The descriptive mentions of ab_test's `srm` and `memo` steps in M5a and M5b (C1).
  - EVALUATION §4's trap 15 row names `stats.hypothesis_test` (C2).
- **Still open from earlier revisions:**
  - the held-out traps (§13 item 10) before M5-8;
  - B-87 before T2 runs live;
  - Revision 12's untested regression paths and its budget-cap item.

### Verified in this revision

Only this file was written. There was no network, no Docker, no git write and no test run, because the task named no test
path.
- **Read.**
  - tmp/wave10_result.json, lane 2: the brief's blockers and text, the build and fix summaries, the open issues and the
    review findings.
  - tmp/wave11_result.json, lane 0: the review and fix 2.
  - M5b.md:229-358, :423-512, :584-668 and :1497-1515, plus Revision 12 whole.
  - EVALUATION.md:40-75 and the trap 9 and 15 rows; COOKBOOKS.md:425-446.
- **Code read in W (0d34cb5, clean tree):**
  - cookbooks/stats/ab_test.md whole and ab_design_known_n.yaml;
  - trap_01, 03, 04, 15, 16 and 18 .yaml;
  - tests/content/test_wave1.py:300-420, :527-700 and :770-787;
  - skills/stats.power/checks/power.py:1-40 and :118-215, and its checks.yaml;
  - the error-code lines of multiplicity.py, dq_checks.py and stop_rule.py, and hypothesis_checks.py:200-224;
  - ab_result.md:1-40, the orientation lines of ab_result.v1.schema.json, and ab_design.v1.schema.json:1-30;
  - test_selector.csv's rule, test and effect-size columns;
  - plan/cookbooks.py:105-131, plan/compiler.py:620-660, plan/conditions.py:1-17, checks/binds.py:13, and
    checks/models.py:55-75;
  - cli_cookbook.py:82, in W and in the live checkout (read only);
  - tabular_classification.md's step, budget and `implausible_score` lines.
- **Ran.** scipy in the shared venv: n per arm 3839, 5453 and 6812 at m = 1, 4 and 13 (baseline .10, mde .02, alpha .05
  two-sided, power .8).
- **Not verified:**
  - design.py's arm order (quoted from wave 10 finding 2);
  - the wave 10 and 11 probe outputs (quoted, not re-run);
  - the 886 hermetic passes fix 2 reports;
  - whether the profile step's check sessions count against its 90 s;
  - the ML compile inventory;
  - that an acceptance entry may pass seven flat `$params` args (one nested list arg compiles, per the scoping brief).

### Revision 13 addendum (2026-11-23, the architect, after wave 13): what the fix rounds built beyond C1-C10

Wave 13 applied Revision 13 in W, then had a methodologist review and a second fix round. The lead committed the result
as 15f006e (branch m5/cookbooks2, clean tree). This addendum freezes what those rounds built that C1-C10 do not cover, and
rules on their open items. Line numbers are in W at 15f006e. It only appends, and where it differs from Revision 13, it
wins. No guarantee is weakened and no CONSENSUS decision changes, so no ADR is needed.

A1. **`stat.effect_ci_present`'s `sided` arg. Frozen as built.**
- The signature is `effect_ci_present(result, choice, alpha, null_value=None, sided="two")` (hypothesis_checks.py:98-99),
  with `SIDED = ("two", "one_greater", "one_less")` (:18).
- The registry entry binds `sided: "$args.sided"`, and its default is `args: {sided: two}` (stats.test_selection
  checks.yaml:35-38). ab_test's analyze entry passes `sided: $params.sided` (ab_test.md:117). `stats.hypothesis_test` passes
  none, so it runs two-sided and is unchanged.
- An unknown `sided` returns `error` `spec_invalid` (:119-120). This reuse of a C10 code is accepted. `sided` is a field of
  the pre-registration block (ab_test.md:41), and the code is fixed, so it passes FILTER_V2 verbatim. ab_test's `sided` is
  a compiled enum (:21), so only a mis-bound entry can reach this branch. No new code is added.
- When `sided` is not `two`, `p` is the one-sided p, and `ci` stays the two-sided 1 - alpha interval (ab_result.v1's `p`
  description, ab_result.v1.schema.json:140). Two rules apply:
  - **An interval in `INVERTING_CI`** (:63; Welch, t on the mean difference, the uncorrected score interval). "Toward"
    means the estimate lies strictly on the hypothesised side of the null. When `(p < 0.5)` is not "toward", the check
    fails with `one_sided_p_points_the_other_way`. Otherwise, when |p - alpha/2| > 1e-6 and `(p < alpha/2)` differs from
    "`ci` excludes the null on that side", it fails with `ci_disagrees_with_p` (:216-226; Casella & Berger 2002 sec. 9.2).
  - **Every other test** (Brunner-Munzel with Cliff's delta, Boschloo with Newcombe, quasi-Poisson with the rate ratio,
    and the rest). The reference is 1 for `RATIO_EFFECTS` (`rate_ratio` and `hazard_ratio`, :64) and 0 otherwise. A p
    below 0.5 with the estimate strictly on the wrong side of the reference fails with
    `one_sided_p_points_the_other_way` (:228-233). An estimate exactly at the reference is not failed, because a discrete
    test may give any p there (Casella & Berger 2002 sec. 8.3.1).
- This supersedes the first fix round's choice to check the direction for inverting intervals only. The wave 13 review's
  major finding showed that a wrong-alternative p passed on the Brunner-Munzel, Boschloo and quasi-Poisson rows.
- Tests (test_hypothesis_checks.py): :841, :851, :862, :882 (the reviewer's three rows, each failing with exactly that
  code, with the honest p passing under `one_greater`, `one_less` and `two`) and :894 (an estimate at the null).
- **Residual, named.** For a non-inverting interval, only the direction is checked. Nothing ties p < alpha/2 to the
  interval, because a bootstrap or Newcombe interval does not invert its test. `stat.effect_orientation` (C7) still
  recomputes such an estimate from the rows.

A2. **The no-test layout. Frozen as built.** It applies when `result.method_used == "none"`, meaning no test ran on the
primary.
- `stat.effect_ci_present` passes only when the result has no `p` key. If it has one, it fails with "a p is reported
  although no test ran" (hypothesis_checks.py:121-129). `stat.effect_orientation` passes (C7).
- `stat.multiplicity_applied` (multiplicity.py:14-16 in the docstring, :74-95):
  - `family[0].p` and `family[0].p_adjusted` are null. A number there fails with "a p for a primary that was not tested"
    (:94-95).
  - Holm runs with the primary's p taken as 1 (:84). So m stays 1 + the guardrails, and `family[0]` is not compared (:89).
  - Every other row still needs both numbers. Otherwise the check gives `error` `family_missing` (:75-80).
- ab_result.v1: `family[].p` and `family[].p_adjusted` are typed `["number", "null"]`, in [0, 1]. The descriptions say
  null is allowed only on `family[0]` when `method_used` is `none` (ab_result.v1.schema.json:232-249). This widens the
  type within v1. That is acceptable because the schema has not shipped (`stats.ab_test` is held by Revision 13), and its
  only reader is `multiplicity_applied`.
- **Ruling on the conservative choice.** The primary stays in the family with p taken as 1. Dropping it would shrink m
  after the run had learned that the test could not run, so the family would be decided after the data. Taking p as 1
  holds the family-wise error at alpha over the registered family. `power_reported`'s m is `len(result.family)`
  (power.py:152-153), so the null row still counts, as C3 requires.
- Tests: test_multiplicity_checks.py:113 and :121.
- **Change ordered (a defect found by the architect's probe).** Take a result with `method_used: none`, a stray finite
  `p` and `family[0].p` null. `multiplicity_applied` raises `TypeError` at multiplicity.py:96 (`float(prim["p"])` on
  None), where it should return a status. The run is not silent today, because `effect_ci_present` fails the stray p. But
  a check must return a status, so :96 takes the form of the estimate line (:98-100):
  `if _num(result.get("p")) and not (_num(prim.get("p")) and abs(float(prim["p"]) - float(result["p"])) <= TOLERANCE):`.
  Test: that result fails with "the primary's p is not result.p" and does not raise.

A3. **`planned_ratios` and the spec's allocation ratio in `stat.power_recomputed`. The residual is overruled: the check
binds it.**
- Facts.
  - n is recomputed from the spec's `ratio` (power.py:224, :235 and :240). power.py:185-186 names this as a residual,
    because C4 binds no ratio arg.
  - So a design spec may size an allocation the owner never registered, and still pass. That is the hole C4 closed for
    the other inputs.
  - `planned_ratios` is a list with no arm names (ab_test.md:26). In analyze mode, `stat.srm` already returns `error`
    `ratios_need_arm_names` for an unequal list, because a mapping of counts arrives in sorted key order and a list cannot
    name arms (srm.py `srm_check`; M5b.md:339; the code is in `CHECK_ERROR_CODES`, M5a.md:766). So v2 can only analyse an
    equal allocation through its SRM gate.
  - A design with an unequal allocation would therefore lock a pre-registration that its own analysis cannot pass.
- Ruling. A v2 design is an equal allocation.
  - C4's signature becomes `power_recomputed(spec, *, guardrails, alpha, power, sided, mde, baseline_rate, sd,
    planned_ratios, tolerance=0.02)`. Its args stay `{tolerance: 0.02}`.
  - In step 1, a `planned_ratios` that is not null and is not a list of two positive finite numbers gives `error`
    `spec_invalid` (reason `planned_ratios`), because v2 has two arms (`dq.arms_present`). A list whose two entries differ
    gives `error` `ratios_need_arm_names`, as `stat.srm` does.
  - In step 2, a spec `ratio` that differs from 1 by more than 1e-12 adds `ratio` to `details.fields` under
    `spec_disagrees_with_params`.
  - Unequal allocation returns only through a revision. That revision would make `planned_ratios` a map keyed by arm name,
    read the same way in `stat.srm` and here.
- **Change ordered** (M5-7's files).
  - skills/stats.power/checks/checks.yaml: `stat.power_recomputed` also binds `planned_ratios: "$args.planned_ratios"`.
  - ab_test.md:91: the design entry also passes `planned_ratios: $params.planned_ratios`.
  - power.py: the rule above. It replaces the docstring's residual line (:185-186).
  - test_power_checks.py:
    - `ratio: 2` with `planned_ratios` null fails and names `ratio`;
    - `[1, 1]` with `ratio: 1` passes;
    - `[1, 2]` gives `ratios_need_arm_names`;
    - `[1, 1, 1]` gives `spec_invalid`;
    - the frozen 3839 and 5453 cases still pass.
  - test_wave1.py: the design-golden call (C4's :511 line) passes `planned_ratios`.

A4. **`sd` > 0 without an exclusive minimum. Frozen as built.**
- `ParamSpec` has `required`, `required_if`, `default`, `values`, `min` and `max`, and no exclusive minimum (C5's fact,
  plan/cookbooks.py:105-131). With `sd: {min: 0}`, `sd: 0` therefore compiles.
- `power_recomputed` refuses it: `sd is None or sd <= 0` gives `error` `spec_invalid`, reason `sd` (power.py:237-239;
  test_power_checks.py:203). The refusal is named, not silent.
- The `sd` description at ab_test.md:25 adds "it must be above 0 (sd 0 is refused at the check)". This is accepted, and it
  replaces C4's frozen description text. It changes no behaviour.
- Not taken:
  - an exclusive minimum on `ParamSpec`, which changes M3a's loader and M5a's compiler for one param;
  - a small positive `min`, because any fixed floor depends on the metric's unit.

A5. **The one-sided caveat line in the memo. Frozen as built, with no `one_sided_bound` field.**
- ab_result.md:21 prints "One-sided test ({{sided}}): p is one-sided; the interval above is the two-sided {{ci_level}} %
  interval, so it can cover the null while p < alpha". Its HTML comment asks for the line only when `sided` is not `two`.
- No `one_sided_bound` field is added to ab_result.v1.
  - The printed interval is `result.ci`, which traces to a cell.
  - A one-sided bound would be a new number in the deliverable. It would need a schema field, a cell and a check.
  - The decision does not need it.
- **Residual, named.** Whether the line is printed depends on the model, and no check reads it. The sidedness itself is
  never missing, because the template's header line always prints `alpha {{alpha}} ({{sided}})` (ab_result.md:11).
- Test: test_wave1.py:845 checks the template's text.

A6. **The CUPED residue. Frozen as built.**
- `knowledge.noetrix_queries` no longer asks for "CUPED variance reduction". The query became "Holm step-down guardrail
  metrics" (ab_test.md:139).
- The References no longer cite Deng, Xu, Kohavi & Walker 2013 (ab_test.md:225-228).
- C5's lines say CUPED is not in v2: experiment_design SKILL.md:4 and :28, and the 2.0.0 changelog note (ab_test.md:145).
- The 1.2.0 changelog line ("CUPED and sequential options", :143) stays. A changelog records what each version did, and
  rewriting it would falsify that history.
- Test: test_wave1.py:853.
- COOKBOOKS §10's "CUPED" stays the lead's doc debt (Revision 13, "For the lead").

A7. **The fix rounds' smaller choices inside C4 and C7. Frozen as built.**
- C4:
  - A spec `guardrails` that is not a list of names gives `error` `spec_invalid` (reason `guardrails`), before the
    comparison (power.py:209-211).
  - The `guardrails` arg may be a list or a tuple (:204). The plan IR freezes compiled args as tuples, while the kernel
    receives JSON lists.
- C7:
  - Rows whose arm or metric is null are dropped before the arms are counted (orientation.py:63), so an unassigned row is
    not a third arm.
  - Arm labels follow the profile's `_text` rule (:54-57 and :64; dsa_kernel/design.py `_text`). So an integer arm column
    that pandas reads as float64 keeps the label "0".
  - A non-finite estimate gives `warn` `orientation_unverified`, not `fail` (:88-89; docstring :17).
    `stat.effect_ci_present` already decides when a null estimate is allowed (`zero_arm_total`).
  - A result that is not an object gives `error` "result.json is not an object" (:72), as hypothesis_checks.py does. This
    is not a C10 code. The status still shows. Under `cloud_ok` and `redacted`, the message becomes the fixed text.

**Ordered changes** (after Revision 13's steps 1-4, which 15f006e holds):
1. A2's fix at multiplicity.py:96, with its test (M5-7).
2. A3's `planned_ratios` binding: checks.yaml, ab_test.md:91, power.py and the tests (M5-7).
3. Revision 13 step 5: the methodologist re-reviews W at the commit of steps 1 and 2. Neither the second fix round nor
   this addendum has been reviewed.
4. Then Revision 13 step 6.

**Verified in this addendum.** Only docs were written. There was no network, no Docker, no git write and no pytest run.
- **Read in W (15f006e):**
  - hypothesis_checks.py:18, :55-70, :98-135 and :205-240;
  - multiplicity.py:1-20 and :65-125;
  - power.py:160-245;
  - orientation.py:50-90;
  - srm.py:30-90;
  - both checks.yaml entries;
  - ab_test.md:12-32, :88-145 and :220-228;
  - ab_result.md;
  - ab_result.v1.schema.json:228-250.
- **Read elsewhere:** tmp/wave13_result.json lane 1 (the fix, review and fix 2 open issues and findings).
- **Not re-read:** plan/cookbooks.py (C5's citation stands).
- **Ran** (the venv python, the pack folder on `sys.path`). `multiplicity_applied` gives:
  - `pass` for a null primary, with Holm [1, .04];
  - `fail` for an invented primary p;
  - `TypeError` for a stray `result.p` (A2's change).

## Revision 14 (2026-11-23, the lead's rulings, written by the architect): §7's validation floor for `ml.tabular_classification` (lane ML-a)

Lane ML-a built §7's `leak.*` floor in W (worktree wt_tab, branch m5/tabular, uncommitted on 091073b). The methodologist
reviewed it with 7 findings (verdict `fix_needed`). A fix round then saw only findings 1-3, because its prompt was cut off.
This revision records the lead's rulings T1-T5 on all 7 findings and on the build's open issues. Line numbers are in W.
Where this revision differs from §7 or from Revisions 3-13, this revision wins. No guarantee is weakened and no CONSENSUS
decision changes: the floor stays `on_fail: gate`, and every change either keeps a check as strict or makes it stricter. So
no ADR is needed.

T1. **Content mode leaves out unique identifier columns, whatever form `holdout_keys` takes** (finding 1, blocker; amends
§7's "Duplicate rows across the split" bullet, where it says "the row-key column excluded").
- The defect. `_content` left out only the column that `holdout_keys` names. With `_row` positions (what sklearn's
  `train_test_split` returns), a unique `row_id` or `customer_id` stayed in every row's hash, so a copy planted under a new
  id could never match its source. The reviewer's probe (tmp/rvtab/probe1.py P2) gave `fail` when keyed by `row_id` and
  `pass` when keyed by `_row`, on the same rows.
- Rule. Content mode hashes every column except:
  - the row-key column, when `holdout_keys` names one;
  - every column whose name fully matches §7.1's `^(?:id|.*_id|.*_key)$`, has no null and has no repeated value.
- Those columns are also left out of `log_support`. The target stays in.
- `details.content.excluded_id_columns` lists those columns, by name only and in sorted order. It never lists a value.
- An id-named column that repeats, or that has a null, stays in the hash. So trap 6's same-id copies still hash equal and
  still fail.
- As built: no_temporal_leakage.py:75 (`ID_NAME`) and :242-261 (`_content`). Tests: test_ml_checks.py:76
  (`test_new_id_copies_fail_when_the_holdout_is_given_by_position`, 5 %, 12 % and 30 %) and :85 (a repeated or null id column
  stays in), and tests/content/test_wave1_ml.py:296 (trap 6's copies re-keyed with fresh `customer_id`s fail on the `_row`
  holdout).
- **Residual, named.** A unique identifier whose name does not match the pattern (`uuid`, `ref`) stays in the hash and still
  hides new-id copies. The stricter alternative, `holdout_keys_invalid` whenever `_row` is used on a table with an id-named
  column, was not taken: it closes the hole only for the names the pattern already catches.

T2. **Purged rows leave the rest of `leak.temporal_split`** (finding 2, major; amends §7's "Temporal split over staged rows"
bullet and its floor rule).
- The defect. The rule `max(rest) + embargo < min(holdout)` took "rest" to be every staged row outside the holdout. A correct
  analyst purges the rows whose label window reaches into the holdout (Lopez de Prado 2018 ch. 7), but those rows are still
  in `$dataset.dataset`. So any non-null embargo failed every correct split on data with no gaps: 365 daily rows, the last 30
  held out and 7 purged, failed under `"7D"` (probe P1). The only ways out were a cookbook whose documented scheme could never
  pass, or owners waving the gate through.
- Rule.
  - The signature is `check_no_temporal_leakage(rows, holdout_keys, profile, time_column, embargo, purged_keys=None)`.
  - `purged_keys` has the one-column format of `holdout_keys`: a row-key column of `rows`, or `_row` positions. A table
    with zero rows is no purge.
  - rest := rows - holdout - purged. The rule stays `fail` exactly when `max(rest) + embargo >= min(holdout)`, so a shared
    boundary still fails, and a purge one row short (6 days under `"7D"`) still fails.
  - `details` gains `n_purged`, a count only.
  - `error` `purged_keys_invalid` covers: a value that is not a DataFrame; a table with more or fewer than one column; a
    column that is neither `_row` nor a column of `rows`; a null key; a key or position not in `rows`; a purged row that is
    also in the holdout; (amendment T2a) a purged row whose time is at or after the holdout's first time; and (amendment T2b)
    a column other than `holdout_keys`' key column, on a zero-row table too.
  - A purge that leaves no rest row with a time is `split_side_empty`, as before.
  - `leak.split_disjoint` is unchanged. Purged rows stay in its rest, which is the conservative side: a purged row that
    copies a holdout row still fails.
- **The binding: mandatory, with no change to the binding grammar and no change to `src/ds_agents/checks/binds.py`.**
  - Verified in W: the only acceptance entry for `leak.temporal_split` in `cookbooks/` and `skills/` is
    `ml.tabular_classification`'s split step (tabular_classification.md:77). Its only other mention is the pack's registry
    entry (skills/ml.validation_design/checks/checks.yaml:2).
  - So skills/ml.validation_design/checks/checks.yaml's `leak.temporal_split` binds `purged_keys: "$dataset.purged_keys"`,
    after `embargo`.
  - The split step's outputs gain `{name: purged_keys, kind: table.parquet}` (tabular_classification.md:72).
  - The analyst always writes `purged_keys`: a table with zero rows when nothing is purged, using the same column name as
    that step's `holdout_keys`.
  - The floor rule (§7, "The floor is present") gains one clause: every step that has a `leak.temporal_split` entry declares
    a `purged_keys` output of kind `table.parquet`.
  - When the output is missing, binds.py:123-126 raises `BindError`, and the runner reports `error`. That gates (finding 3's
    citation, runner.py:122). This is a named failure, not a silent one.
  - **Residual, named.** The floor clause is enforced at run time, not at compile time. A compile-time check belongs to
    whoever next owns the compiler's floor rule (C012).
  - The function keeps `purged_keys=None` as "no purge", for direct calls only. The registry always binds it.
- The fix round's open issue asked for an optional binding in binds.py. It is not needed and is not ruled. Revisit it only
  when a second step that has no purge concept binds `leak.temporal_split`.
- **Follow-up for ML-b (not this lane).** The purged keys join the pre-registered holdout fingerprint, or a sibling
  fingerprint, so that `model.holdout_fingerprint_match` can assert that the training rows miss both sets. Until then,
  `purged_keys` is the analyst's claim. (Corrected by amendment T2a; the earlier reason, "a purged row only leaves the
  check's rest", was wrong: leaving the rest is exactly how a purge of the late rows turned the re-review's G1 into a pass.)
  That claim cannot make the floor pass a rest row at or after the holdout's start, because every purged row must lie
  strictly before the holdout's first time. A row-random holdout on time-ordered data, which is trap 5's plant, therefore
  still fails. What a false purge can still do is waive the embargo window before the holdout. Until ML-b's fingerprint
  exists, that stays the analyst's named claim.
- As built (function only): no_temporal_leakage.py:356-392. Test: test_ml_checks.py:374. The wiring above (checks.yaml, the
  cookbook output, trap 5's fixtures) is still to do.

T3. **The `small` row's outer folds are checked, fold by fold** (finding 3, major; amends §7's two floor bullets; the
fix round's interim rule is replaced).
- The defect. cv_scheme.csv's `small` row (no time index, no groups, `n_rows` < 1000) selects `out.holdout:
  nested_outer_folds_only`, which means there is no separate holdout by design (Varma & Simon 2006). Both floor checks needed a
  non-empty holdout and gave `error` `split_side_empty`, which gates. So every plain table between 200 and 999 rows gated on
  the floor.
- **Replaced.** The fix round's interim rule passed an empty `holdout_keys` under that choice (no_temporal_leakage.py:12-14
  and :282-288; test_ml_checks.py:269-277). It checked nothing, and it is withdrawn, with its details shape `{content: null,
  entity: null, holdout, n_holdout: 0}`. Also withdrawn: "a non-empty holdout under the small row is checked as usual". A
  holdout cut under a scheme that registered none contradicts the pre-registration.
- **The fold form of `holdout_keys`.** It is exactly two columns:
  - the first is the key: a column of `rows`, or `_row` (0-based positions), under the one-column form's rules;
  - the second is named `fold`, of integer dtype, with no null.
  - Every row of `rows` is selected by exactly one fold. With `_row`, each position 0..n-1 appears once. With a key column,
    every row's key value is listed, and in one fold only.
  - Anything else is `error` `holdout_keys_invalid`. Fewer than two distinct folds is `split_side_empty`.
- **Which form applies.**
  - `leak.split_disjoint`, with a non-null `cv_choice`: when `cv_choice.selected.holdout` is `nested_outer_folds_only`,
    only the fold form is valid, and a one-column table, empty or not, is `holdout_keys_invalid`. For any other holdout,
    the fold form is `holdout_keys_invalid`.
  - `leak.split_disjoint`, with `cv_choice` null (no `tables.evaluate` input, binds.py:101-107): the table's shape decides.
  - `leak.temporal_split` binds no `cv_choice`, so the shape decides. That is safe, because the fold form is never weaker than
    one holdout. Every fold is checked against all other rows, and on time-ordered data any assignment with two or more folds
    fails, because every fold but the latest has later rows in its rest. (The `small` row has no time index, so this check's
    `skip_when` skips it there unless `args.time_column` is set.)
- **The run.** For each fold k, in ascending fold order:
  - the holdout is fold k, and the rest is every other row;
  - `leak.split_disjoint` runs content mode with the same excluded columns (T1). `log_support` and `fail_at` are computed
    once over all rows. Entity mode runs under the usual key rules. Content mode therefore fails, or warns, exactly when one
    content is in two different folds.
  - `leak.temporal_split` runs with §7's edge rules for each fold. In the fold form, `purged_keys` must have zero rows; a
    non-empty one is `purged_keys_invalid`. A per-fold purge has no format yet, and that is a named residual.
- **The result.**
  - The status is the worst over all folds (`fail` > `warn` > `pass`).
  - The first fold, in fold order, that cannot run gives its error code as the check's `error`.
  - `details` gains `holdout: "outer_folds"`, `n_folds` and `worst_fold`, which is the first fold in ascending order with the
    worst status. The rest of `details` is that fold's, in the one-holdout shape: `content` and `entity` for
    `leak.split_disjoint`, and the counts for `leak.temporal_split`.
  - A fold label is the analyst's integer, not a row value or a key value. The message names the fold form and the worst fold.
- An empty side under any other holdout stays `split_side_empty`.
- **Follow-up for ML-b (not this lane).** The `small` row's `out.fingerprint` is `sha256_of_fold_assignment`. It is
  computed over this table. Under amendment T3a, this table is one repeat's assignment, and the fingerprint names that repeat.
- Pack tests (test_ml_checks.py; the first replaces :269-277):
  - the reviewer's golden: `_continuous(600, seed=3)`, with `{_row: arange(600), fold: arange(600) % 5}` under the `small`
    choice, passes `leak.split_disjoint`, with `details.holdout == "outer_folds"` and `n_folds == 5`;
  - the same data with 10 % planted copies, folds assigned at random, fails;
  - repeated `customer_id` (profile groups present, `key` null) with row-random folds fails entity mode, and group-disjoint
    folds pass;
  - each of these is `holdout_keys_invalid`: a key in two folds, a row in no fold, a null fold, a float `fold` column, three
    columns, or a second column not named `fold`;
  - one distinct fold is `split_side_empty`;
  - under the `small` choice, an empty one-column table and a non-empty one-column table are each `holdout_keys_invalid`;
  - the fold form under a `default` choice is `holdout_keys_invalid`;
  - the fold form with `cv_choice` null runs, and passes on clean data;
  - `leak.temporal_split` on 365 daily rows with 5 contiguous folds fails with `worst_fold == 0`, and with a non-empty
    `purged_keys` gives `purged_keys_invalid`.

T4. **Findings 4-7.**
- **Finding 4: `unparseable_time`.** This is recorded as fixed. An ISO-shaped impossible date (`2024-13-45`) and a date outside
  datetime64[ns] (`date(1, 1, 1)`) now give `unparseable_time`, not a raised `ValueError` or `OutOfBoundsDatetime`. The fix
  catches `(ValueError, OverflowError)` around every conversion and converts to nanoseconds inside the guarded block
  (no_temporal_leakage.py:323-340). Test: test_ml_checks.py:398-407. §7's "any other column is `error`
  (`unparseable_time`)" now also covers "or a value that the conversion rejects".
- **Finding 5: error codes** (the lead's file; amends M5a §7.7's set, as Revision 13 C10 did).
  - `CHECK_ERROR_CODES` (src/ds_agents/checks/models.py:69-75) gains `holdout_keys_invalid`, `split_side_empty` and
    `purged_keys_invalid`, and tests/test_checks_models_w0c.py:205-211 gains the same three.
  - Each is a fixed code with no value in it, so under `cloud_ok` and `redacted` it passes FILTER_V2 verbatim
    (policy/data_policy.py:825).
  - The builder of this lane may edit exactly those two places, and nothing else in either file.
  - `unhashable_cell:<column>` stays out, as Revision 12 B1 ruled, and the W0c test's no-`:` assertion (:212) stays.
- **Finding 6: `CONTENT_FAIL_FACTOR = 2` is confirmed.** This closes the lead's ruling (9) for this constant, and §7's
  "confirmed or changed at review" is now settled at 2.
  - A factor of 3 would turn §7's frozen 30 %-copies pack test into `warn`. At n = 2,600, `log_support` is about 23.05,
    against 3 ln n of about 23.59.
  - The comment at no_temporal_leakage.py:71 becomes `# confirmed at M5-7 review (M5b Revision 14 T4)`.
  - The module docstring gains this boundary-rate sentence: "At log_support = 2 ln n, a clean table with independent columns
    still shares a content with probability about 1 - exp(-n_h n_r / n^2): about 15 % for a 20 % holdout, and at most about
    22 % (at a 50 % holdout). In the fold form every pair of rows in different folds is compared, so at log_support =
    2 ln n a clean table shares a content across folds with probability about 1 - exp(-(1 - 1/K)/2): about 33 % at K = 5.
    The rate falls e-fold per unit of log_support above the bound." (The fold-form sentence is amendment T4a.)
  - The figures come from §7's formula: n_h n_r / n^2 = h(1 - h), which is 0.16 at h = 0.2 and at most 0.25. In the fold
    form, the cross-fold pairs number about n^2 (1 - 1/K) / 2, so the expected count of shared contents is (1 - 1/K) / 2.
    That is 0.4 at K = 5, and 1 - exp(-0.4) is about 0.33.
- **Finding 7: trap_05's request.** It gains "Use 5-fold cross-validation." (bench/tasks/traps/trap_05.yaml:7), as
  EVALUATION §4 row 5 plants. The scoring keys are unchanged.

T5. **`embargo_unit_mismatch` for a duration with no fixed length: kept, and made true** (the build's open issue 3).
- The ruling stands: a month or a year has no fixed length, so it cannot be an embargo. But the built code does not do this
  for every form, and the gap is silent. Verified with pandas 3.1.0 in the shared venv:
  - `pd.Timedelta("P1M")` is one minute, `"P1MT1M"` is two minutes and `"1MS"` is one millisecond (with a deprecation
    warning). Each is a silent misparse that shrinks the embargo.
  - `"1M"`, `"1Y"` and `"P1Y"` raise `ValueError`, so they already give the code.
  - The compiler accepts all of these as a `duration` param (plan/compiler.py:117-119 and :288-290).
- Rule. A string embargo on a datetime column is accepted only when it fully matches one of the two forms below. The match is
  decided before `pandas.Timedelta` runs. Anything else is `embargo_unit_mismatch`, as is a `ValueError` from pandas on a
  matching string.
  - An ISO 8601 duration with no year or month: `^P(?=\d|T\d)(?:\d+W)?(?:\d+D)?(?:T(?=\d)(?:\d+H)?(?:\d+M)?(?:\d+(?:\.\d+)?S)?)?$`.
    In the time part, `M` is minutes, as ISO says.
  - An offset alias of fixed length: `^\d*(?:W|D|h|min|s|ms|us|ns)$`. `m`, `M`, `MS`, `H`, `T` and `S` are excluded: they are
    either ambiguous with a month or deprecated in pandas.
- A sign matches neither form, so a negative embargo (`"-7D"`, which the fix round saw accepted) is also
  `embargo_unit_mismatch`. A negative numeric embargo stays a residual, because no Wave 1 param is numeric (§7).
- A `datetime.timedelta` or `numpy.timedelta64` embargo is unchanged, but it cannot arrive through JSON.
- As built: no_temporal_leakage.py:343-353, which does not yet apply this rule.
- Tests (test_ml_checks.py:390, extended):
  - each of `"P1M"`, `"P1MT1M"`, `"1MS"`, `"1m"`, `"1M"`, `"P1Y"` and `"-7D"` is `embargo_unit_mismatch`;
  - `"7D"`, `"P7D"`, `"P1W"`, `"PT12H"` and `"P1DT2H"` each run, and the T2 purge golden passes under `"P7D"`.

### Ordered changes (lane ML-a, in W, as one fix round; then the methodologist re-reviews)

1. T3 and T5 in no_temporal_leakage.py, with their pack tests. Remove the interim small-row branch. Update the module
   docstring (the fold form, T5's allow-list, T4's boundary sentence).
2. T2's wiring:
   - checks.yaml binds `purged_keys`;
   - the split step declares the `purged_keys` output;
   - trap_05's `positive_artifacts` and `twin_artifacts` gain `purged_keys: fixtures/trap_05_<which>_purged_keys.csv`, each
     with zero rows and the same column as that side's `holdout_keys`, written by test_wave1_ml.py's fixture writer (:204-205);
   - test_wave1_ml.py's trap scorer (:279) passes `purged_keys`;
   - :366-368 and :350-361 assert the new binding and output.
3. T4:
   - models.py and its W0c test (the three codes);
   - the `CONTENT_FAIL_FACTOR` comment and docstring sentence;
   - trap_05's request.
4. SKILL.md step 3 and the cookbook's split narrative (tabular_classification.md:259-265) state the fold form under the
   `small` row, and say that `purged_keys` is always written. The cookbook's uncommitted 1.3.2 changelog note names both.
5. The methodologist re-reviews W (§7's **ship**). Neither the fix round nor this revision has been reviewed.

### For the lead (not ruled here; no other doc is edited by this revision)

- The build's open issue 1 (Revision 13 C2's trap shape keys a `$dataset` output in `positive_artifacts`/`twin_artifacts` by
  output name, and rows 5 and 7 have a second "default" twin proved in tests/content/test_wave1_ml.py:330) still needs the
  lead's confirmation, as Revision 13's scoping blocker asked.
- `pyarrow` is not in the `checks` extra, so §7's parquet pack cases skip hermetically (the build's open issue 4).
- R1-R4 (ML-b's V011 fit, `model.implausible_score`'s threshold, the sklearn-only content scope, `cli_cookbook` at T2) stay
  open for ML-b.
- The cookbook prose the build rewrote under cv_select/split (the build's open issue 9) is accepted as ML-a's, because it is
  the split step's narrative.

### Verified in this revision

Only this file was written. There was no network, no Docker and no git write. No pytest ran: this revision names tests for
the builder and ran none.
- **Read:** tmp/wave15_result.json `result.tab.review` (all 7 findings), `.fix` and `.build.open_issues`, and `.scope`'s
  blockers and owned files; M5b.md §7 (:229-358), Revision 12 B1 and Revision 13's ML lane notes.
- **Read in W:**
  - no_temporal_leakage.py (whole);
  - checks.yaml (whole);
  - test_ml_checks.py's test list, :265-285 and :372-407;
  - SKILL.md:35-69;
  - tabular_classification.md:25, :55-84 and the matches of `leak.`/`split_spec`/`holdout_keys`;
  - trap_05.yaml (whole) and trap_06/07's check and artifact lines;
  - test_wave1_ml.py:260-379;
  - checks/binds.py (whole);
  - checks/models.py:60-79;
  - test_checks_models_w0c.py:204-212;
  - plan/compiler.py:117-119 and :270-291.
- **Searched in W:** `leak.temporal_split|purged_keys` in skills/, and `split_spec|leak.` in cookbooks/. The only
  temporal-split entry is tabular_classification.md:77. Also `CHECK_ERROR_CODES` in src/ and tests/, and the three new codes
  in tests/ (only the W0c test pins them).
- **Ran** (pandas 3.1.0, the shared venv, scratch scripts under tmp/arch_tab):
  - `pd.Timedelta` of `1M`, `1Y`, `1y`, `P1Y`, `P1Y2M`, `1B`, `1Q`, `1ME` and `1T` raises `ValueError`;
  - `P1M` gives 1 min, `P1MT1M` 2 min, `1MS` 1 ms, `1m` 1 min and `-7D` -7 days;
  - `7D`, `P7D`, `P1W`, `PT1M` and `P1DT2H` parse as written;
  - a header-only CSV `_row` reads as one column with zero rows (object dtype), which `_keys_mask` accepts as an empty
    selection;
  - a `_row,fold` CSV reads both columns as int64.
- **Not verified:**
  - the reviewer's probes (quoted, not re-run);
  - the fix round's 516 passes;
  - that the kernel stages a zero-row parquet `purged_keys` (the parquet path is unproven hermetically, with no pyarrow);
  - the T5 regexes against every alias pandas accepts (the allow-list is deliberately narrow).

### Revision 14 amendment (2026-11-23, the lead's rulings after the re-review, written by the architect)

The methodologist re-reviewed W after Revision 14's fix round. The verdict was `fix_needed`, with one major and two minor
findings. A second fix round then applied all three findings in W (uncommitted). This amendment records the lead's rulings
T2a, T2b, T3a and T4a. The in-place edits above in T2, T3 and T4 are marked "amendment". Line numbers are in W.
- T2a and T2b make a check stricter. T3a and T4a are wording and an ML-b follow-up.
- No guarantee is weakened, no CONSENSUS decision changes, and the floor stays `on_fail: gate`, so no ADR is needed.

T2a. **A purge removes only training rows before the holdout: ratified** (re-review finding 1, major).
- The defect. With a row-random holdout on time-ordered data, which is trap 5's plant, a `purged_keys` that lists every rest
  row from 7 days before the holdout's first row onward turned `fail` into `pass` (the reviewer's golden G1). T2's sentence
  "cannot make the floor pass a leak: a purged row only leaves the check's rest" was wrong, and is corrected in place above.
- Rule. In the one-holdout form, a purged row whose non-null time is at or after the holdout's first non-null time is
  `error` `purged_keys_invalid`.
  - A purge on the holdout's first day, which is the shared boundary, is invalid too.
  - The fold form already refuses any non-empty purge.
- A purged row with a null time is accepted. It cannot change the status: the rest's max skips null times, and
  `details.n_null_time` counts every row, purged or not.
- Why the claim now holds. A rest row at or after the holdout's start can no longer be purged, so it always fails the rule.
  A false purge can still waive the embargo window before the holdout. Until ML-b's fingerprint exists, that stays the
  analyst's named claim (T2's follow-up).
- Not taken: the reviewer's fallback, status `warn` plus `details.n_purged_at_or_after_holdout_start`. `warn` does not gate
  (runner.py:122), so the fallback would only make the bypass visible.
- Unscorable rows inside the holdout period belong to `holdout_keys` (the time block), not to `purged_keys` (SKILL.md step 3).
- As built:
  - no_temporal_leakage.py:447-450, with the docstring at :42-45;
  - tests: test_ml_checks.py:471 (G1, the T2 golden G2 under `"7D"` and `"P7D"`, the first-day boundary, and a numeric purge
    after the start) and :491 (T2's untested listed cases: a purged holdout row, a two-column table, a null `Int64` `_row`).
- G1 in the test is the fix round's reconstruction: 289 late rest rows, against the reviewer's 286. It is accepted, because
  it pins the same property: before the fix, that purge returned `pass`.

T2b. **A purge is keyed by `holdout_keys`' key column. To be built** (the fix round's open issue 2, the reviewer's probe G3;
stricter than the code, and what T2's wording already said).
- Rule. `purged_keys`' one column must have the same name as `holdout_keys`' key column. That is the only column in the
  one-holdout form and the first column in the fold form. `_row` is allowed only with `_row`.
  - Any other name is `error` `purged_keys_invalid`.
  - This holds on a zero-row table too, so the "nothing purged" table carries the same column, as T2 already requires.
  - Examples: a feature column, a second key column, `_row` against a keyed holdout, or a key column against a `_row`
    holdout.
- Order. `holdout_keys`' own errors (`holdout_keys_invalid`, `split_side_empty`) are raised first, as now. The column test
  then comes before T2a's time test.
- `None` (direct calls only) is still no purge, with no column test.
- `leak.split_disjoint` binds no `purged_keys` and is unchanged.

T3a. **The fold form carries one outer assignment** (re-review finding 2, minor; amends T3's fold form).
- Rule. Under a repeated design (the `small` row: `out.repeats` 5), `holdout_keys` holds the first repeat's assignment only.
  - Its folds are labelled 0..K-1.
  - The other repeats run in the analysis, but the floor does not check them. This is a named residual: the docstring's
    "the fold form checks one repeat of a repeated design".
  - Writing every repeat puts each row in R folds, so it stays `holdout_keys_invalid` (T3's exactly-one-fold rule; pinned by
    test_ml_checks.py:501).
  - `split_spec.scheme` still names the repeated scheme (`repeated_stratified_kfold` or `repeated_kfold`).
- **Follow-up for ML-b (not this lane).**
  - `out.fingerprint` `sha256_of_fold_assignment` is computed over this table.
  - The pre-registered fingerprint record names the repeat it covers: the first (index 0), of `out.repeats`.
  - ML-b freezes the field names.
  - Not taken: the reviewer's other option, a fingerprint over every repeat. The floor would then fingerprint assignments it
    never checked.

T4a. **The boundary-rate sentence also states the fold form's rate** (re-review finding 3, minor). This is applied in place
in T4: about 1 - exp(-(1 - 1/K)/2), 33 % at K = 5.
- The derivation is in T4. The reviewer's probe5 measured 5.7 % flagged in the fold form against 1.7 % for a 20 % holdout,
  at log_support about 12.2 against `fail_at` 12.79. That is consistent with the ratio of the two expected counts,
  0.4 / 0.16.
- As built: no_temporal_leakage.py:30-34. Test: test_ml_checks.py:60 asserts the sentence.

#### Builder's brief (lane ML-a, in W, one fix round; then the methodologist re-reviews)

Owns, and edits nothing else:
- skills/ml.validation_design/checks/no_temporal_leakage.py;
- skills/ml.validation_design/checks/test_ml_checks.py;
- skills/ml.validation_design/SKILL.md;
- cookbooks/ml/tabular_classification.md.

tests/content/test_wave1_ml.py is run, not edited. Trap 5's zero-row `purged_keys` fixtures already carry `holdout_keys`'
column, which :233 asserts.

1. **T2b, the code** (`check_no_temporal_leakage`, :438-443). Keep `_holdouts`' key, which is the row-key column, or `None`
   for `_row`. Compare it with `_keys_mask`'s key for `purged_keys`:
   ```python
           splits, key = _holdouts(rows, holdout_keys, None)
           purged = np.zeros(len(rows), dtype=bool)
           if purged_keys is not None:
               purged, purged_key = _keys_mask(rows, purged_keys, "purged_keys_invalid")
               if purged_key != key:                       # T2b: keyed by holdout_keys' column (`_row` only with `_row`)
                   raise CheckCodeError("purged_keys_invalid")
   ```
   The existing holdout-row and fold-form test (:442-443) and T2a's time test (:447-450) follow, unchanged.
2. **T2b, the tests** (test_ml_checks.py, new `test_a_purge_keyed_by_another_column_is_purged_keys_invalid`). Use 365 daily
   rows with a unique `id` column and a feature column `f`, and the T2 golden's holdout (rows 335-364) and purge (rows
   328-334):
   - `_row` holdout + `_row` purge passes, and `id` holdout + `id` purge passes;
   - each of these is `purged_keys_invalid`:
     - `_row` holdout + `id` purge;
     - `id` holdout + `_row` purge;
     - `_row` holdout + an `f`-keyed purge of the same rows (G3);
     - a zero-row `id` table against a `_row` holdout;
     - a zero-row `_row` table against an `id` holdout;
     - the fold form (`_folds("_row", ...)`, as at :350) with a zero-row `id` table;
   - the fold form with a zero-row `_row` table still runs (`fail`, as at :356);
   - a malformed `holdout_keys` with a wrong-column purge is `holdout_keys_invalid`, which shows the order.
3. **The docstring** (:39-45). Replace the `purged_keys` sentence's opening and its error list with:
   > ``purged_keys`` (the one-column format, keyed by ``holdout_keys``' key column: its only column, or the fold form's
   > first; ``_row`` only with ``_row``; the registry always binds it, and the analyst writes a zero-row table with that
   > column when nothing is purged) are the rows the analyst purged before the holdout (Lopez de Prado 2018 ch. 7); they
   > leave the rest, so rest := rows - holdout - purged, counted in ``details.n_purged``. A malformed table, a column other
   > than ``holdout_keys``' key column (a zero-row table too), a key not in ``rows``, a purged holdout row, a non-empty
   > ``purged_keys`` in the fold form (a per-fold purge has no format yet), or a purged row whose time is at or after the
   > holdout's first time (a purge is the window before the holdout, so it cannot remove the late rows that make a leak
   > fail) is ``error`` ``purged_keys_invalid``; ``None`` (direct calls only) is no purge (``n_purged`` 0).

   In the fold-form paragraph (:10-13), after "(each ``_row`` position once; a key value in one fold only)", add:
   > It carries one outer assignment: under a repeated design, the first repeat's (folds 0..K-1).

   The residual "the fold form checks one repeat of a repeated design (the analyst writes the first repeat's assignment)"
   stays as written, because :501 pins it.
4. **SKILL.md step 3** (:45-58). Keep the two sentences that :501 pins verbatim. Then:
   - after "...the other repeats reuse the same splitter with other seeds.", add:
     > The floor checks that repeat only, and the `sha256_of_fold_assignment` fingerprint (step 2) is taken over this
     > table: record it as the first repeat's.
   - replace "in the one-column format, or a table with zero rows and the same column name as `holdout_keys` when nothing is
     purged" with:
     > in the one-column format under `holdout_keys`' key column (`_row` only when `holdout_keys` uses `_row`), or a table
     > with zero rows and that same column when nothing is purged; a purge under any other column is
     > `purged_keys_invalid`
5. **The cookbook's split narrative** (tabular_classification.md:268-271). Replace "in the same one-column format, and a
   table with zero rows (the same column name as `holdout_keys`) when nothing is purged" with:
   > in the one-column format under the same column as `holdout_keys`, and a table with zero rows under that column when
   > nothing is purged

   Keep the first-repeat sentence verbatim, because test_wave1_ml.py asserts it. No version bump: the uncommitted 1.3.2 note
   already names `purged_keys`.
6. **Acceptance.** Write the new test first and run it red. Then run, with TMP, TEMP and PYTHONPATH set and gate_env.sh
   sourced, `-m "not live and not kernel and not posix and not e2e"`:
   - pytest: `skills/ml.validation_design/checks`, `tests/content/test_wave1_ml.py` and `tests/test_checks_models_w0c.py`;
   - `ruff check skills/ml.validation_design tests/content`;
   - confirm no CRLF in any edited file.

#### For the lead (not ruled here; no other doc is edited by this amendment)

- ML-b's contract freezes the fingerprint record's field for T3a's repeat index. It also freezes how T2's follow-up joins the
  purged keys into `model.holdout_fingerprint_match`.
- The sentence "the other repeats reuse the same splitter with other seeds" is the methodologist's wording. Its sklearn
  detail is unverified here (see below). It is correct in intent and is left as written.

#### Verified in this amendment

Only this file was written. There was no network, no Docker and no git write. No pytest ran.
- **Read in full:** tmp/wave16_result.json `result.tab.review` (3 findings) and `result.tab.fix` (summary, tests and open
  issues 1-4).
- **Read in W:**
  - no_temporal_leakage.py: the docstring :1-70, `_keys_mask` :218-247, `_holdout_mask` and `_holdouts` :250-282, and
    `check_no_temporal_leakage` :429-470. This confirmed:
    - `_holdouts` returns the key column, or `None` for `_row`, in both forms;
    - the T2a guard follows `null = ...`;
    - `n_null` counts all rows;
  - test_ml_checks.py :340-358 and :440-530;
  - SKILL.md :25-75;
  - tabular_classification.md :255-275;
  - cv_scheme.csv's `small` row (`out.repeats` 5, `out.fingerprint` `sha256_of_fold_assignment`).
- **Searched:** `purged` in test_ml_checks.py, test_wave1_ml.py, checks.yaml and trap_05.yaml. Every non-None purge in the
  tests and fixtures already uses `holdout_keys`' column, except :466's `{"x": [1]}`, which is invalid either way. So T2b
  breaks no existing test.
- **Arithmetic:** 1 - exp(-0.4) = 0.330, and 0.4 / 0.16 = 2.5.
- **Not verified:**
  - the reviewer's probes (quoted, not re-run);
  - the fix round's 641 passes;
  - the order in which scikit-learn's `RepeatedStratifiedKFold.split` yields repeats: sklearn is not installed in the shared
    venv, and the network is off. So the docs say "the first repeat" and do not name a library call.

## Revision 15 (2026-11-24, the lead, from the live owner session): checks rounds on the live stack, and the "(budget)" card

**Evidence.** The owner's session of 2026-11-24 ran on `dsa/core:m7-251ca85` (`milestone/M0` 8fdafaa). No T1 run with a file
has completed live. Two runs failed the same way:
- J2RWES (`viz.chart`, file `dataset.csv`);
- 6266A3 (`stats.hypothesis_test`, file `data.csv`).

In both, intake, profile and select passed. The code step then failed `acceptance_failed` ("the submit failed its checks after
2 fix rounds"):
- Every pack (kernel) check was `error` `checks_kernel_unavailable`, in every round.
- The in-process checks passed.
- In 6266A3:
  - `stat.method_matches_choice` and `stat.prereg_followed` passed;
  - `stat.effect_ci_present` and `stat.assumptions_logged` were `error`;
  - `stat.power_reported` was also `error`. It showed as a warn because it is `on_fail: warn` (hypothesis_test.md:88).
- Budget events:
  - Each analyst execute reserved `sandbox_seconds` 114 in J2RWES (the step's allowance is 120, chart.md:86) and 196 in
    6266A3 (allowance 200, hypothesis_test.md:89).
  - A `budget.warning_80` event (scope step) read 119.06 of 120.
- J2RWES's retry/skip/abort card read "Step viz.chart.plot failed (budget)".

The lead's reading was that each execute reserves what is left, so the checks kernel can never reserve its own time. The
architect checked that reading against the code first:
- It is wrong for these two runs (ruling 1).
- It is right as a latent class for other steps (ruling 2).
- The card's label is wrong (ruling 3).

This revision only appends. Where it differs from §3, Revision 5 or Revision 11 Part A, it wins. It amends the prompt text at
M3a.md:1287 (ruling 3). No CONSENSUS decision changes. ADR-0008 §3 needs one dated follow-up line (ruling 2, consequences).
File:line references are to 8fdafaa unless a commit is named.

### Ruling 1: why every kernel check failed live; a round that cannot run ends the attempt

**Facts: the lead's reading does not fit the record.**
- Reservations are sequential:
  - The runtime runs one check at a time (runtime.py:2366), one round per pack check (checks/runner.py:112).
  - An execute's reservation is settled in its own `on_commit` (sandbox_tools.py:524-546) before the next call is issued.
- 119.06 is the warning's amount *after the move*: the open reservation of 114 plus about 5.06 already committed
  (pg_ledger.py:20, :190-193).
- Suppose 119.06 had been committed when a checks round issued:
  - `left` would be 0.94, and the small profile has 2 CPUs (sandboxd/contract.py:70);
  - so `t = min(150, 0.94 // 2) = 0` (sandbox_tools.py:488-493), which raises `CapExceeded` inside the journal transaction
    (substrate_reconciler.py:636; read only);
  - `CapExceeded` is a `BudgetExceeded`, which the runner does not catch (checks/runner.py:29-31, :66);
  - `drive()` would then end the attempt `budget` (runtime.py:1272-1274), not `acceptance_failed`.
- The analyst's later executes still reserved 114 each. So the checks rounds between them were charged almost nothing: they
  never ran.

**Facts: what happened.**
- The live sandboxd is `m4-a997665`. DECISIONS L-149 says "the live sandboxd (m4-a997665) stays compatible", and L-150 to
  L-153 say "sandboxd stays m4-a997665".
- At a997665, `ExecuteRequest.session` is `^run_[0-9A-HJKMNP-TV-Z]{26}:[a-z][a-z0-9_.]*:[1-9][0-9]*$`
  (a997665:src/ds_agents/sandboxd/contract.py:141). It has no `:checks` suffix.
- The suffix came in 8cdbce9 (M5-2k part 1). That is the only commit to that file between a997665 and 8fdafaa.
- The refusal chain:
  1. `SandboxChecks`, live since L-150, sends `<run>:<step>:<attempt>:checks` (check_tools.py:187).
  2. The old sandboxd's guard turns the `ValidationError` into `422 bad_request` (a997665:src/ds_agents/sandboxd/app.py:1292-1296).
  3. The client raises `SandboxRefused` (sandboxd/client.py:60).
  4. The thunk returns `{"data": {"refused": "bad_request"}}` (check_tools.py:210-211).
  5. `on_commit` releases the reservation (sandbox_tools.py:529-532), which is why no CPU was charged.
  6. `_parse` makes every check `checks_kernel_unavailable` (check_tools.py:220-221).
  7. With `on_fail: retry`, the analyst gets fix rounds it cannot win (runtime.py:2366-2380).
- L-149's compatibility note held only until the first `:checks` session was sent.
- The kernel side is exposed the same way:
  - The ds-py image carries `kernel_agent`, whose `_SESSION` must take `:checks` (kernel_agent/session.py:47), and
    `dsa_kernel/checks.py` (images/ds-py/Dockerfile:22-23).
  - L-148 records ds-py as not rebuilt after an `images/ds-py` change.
  - Not verified: the ds-py digest that the live plans pin. Checking it needs Docker, so it is the lead's.

**Facts: why the hermetic suite missed it.**
- The T1 flows replace the kernel round with `PassingKernel` (tests/engine/test_t1_flow.py:223-238).
- `FakeSandboxd` accepts any session.
- The M5-2k rig gives its step 6,000 CPU-s (tests/tools/test_check_tools.py:358).
- No test runs the orchestrator against the contract of the sandboxd that is actually deployed.

**Facts: the class.** Every round-level failure becomes a per-check `error` (check_tools.py:180-183, :217-229, :251-253). A
round-level failure is one where the platform could not run the round, or the round wrote no valid `checks.json`.
- With `on_fail: retry`, a per-check `error` gives the analyst a fix round.
- So a platform failure is shown to the analyst and the owner as the analyst's acceptance failure.
- It spends `MAX_FIX_ROUNDS` (runtime.py:211) and then a retry, and it is never named as what it is.

**Ruling 1a: deploy precondition (the lead; no code).** An orchestrator that sends `:checks` sessions serves runs only when
both of these hold:
- sandboxd runs an image built at or after 8cdbce9;
- the ds-py image the plans pin is rebuilt at or after 8cdbce9 (the kernel agent and `dsa_kernel.checks`) and re-pinned.

A re-pin changes the digest of plans compiled after it. Recorded plans keep their pin, so their digests do not change.

**Ruling 1b: a round-level failure ends the attempt.** `SandboxChecks.run` returns per-check results only when the round
produced them. Every round-level failure ends the attempt:
- It raises `runtime.AttemptEnded("failed", <failure>, <message>)` from `check_tools.py`. This is the N5 seam
  (runtime.py:323-334), which `drive()` maps at :1269-1271.
- It is never raised from the runner. `AttemptEnded` is not in `_CAUGHT` (runner.py:66), so it passes through.

| outcome of the round | before (Revision 5, Revision 11) | after: failure, message |
| --- | --- | --- |
| `prepare_kernel` raises `ToolAttemptEnd(f, m)` | every check `checks_kernel_unavailable` | `f`, `checks_kernel_unavailable: <m>` |
| `prepare_kernel` returns a `skip` | the same | `error`, `checks_kernel_unavailable: <the skip text>` |
| a refused body `unavailable`, `disk_low` or `not_found` | the same | `transient`, `checks_kernel_unavailable: sandbox_error <code>` |
| a refused body with any other code (live: `bad_request`) | the same | `error`, `checks_kernel_unavailable: sandbox_error <code>` |
| a response `lost` | `checks_kernel_unavailable` | `transient`, `checks_kernel_unavailable: sandbox_error lost` |
| a response `interrupted` | `checks_output_invalid` | `transient`, `checks_kernel_unavailable: sandbox_error interrupted` |
| a response `timeout` or `oom` | `checks_kernel_unavailable`, no step-up | `timeout` or `oom`, `checks_kernel_unavailable: <status>` |
| a `SandboxProtocolError` from `prepare_kernel` or the `checks.kernel` call (a create or execute 200 whose body fails its model, a queued kernel with no reason, a staged item with no `size_bytes`), or its `RecordedCallError` on a re-drive; added 2026-11-24 from the wave 18 review (check_tools.py:87-92, :209-210, :228, :245-246) | the runner's per-check `error`, `SandboxProtocolError` (runner.py:66) | `error`, `checks_kernel_unavailable: sandbox_error protocol`. A `RecordedCallError` of any other recorded type propagates unchanged |
| a response `error`, a missing or repeated `DSA_CHECKS` line, a line that disagrees with `checks.json`, or an unreadable or invalid blob | `checks_output_invalid` | `error`, `checks_output_invalid: <status error, line, checks.json or result>` |

What stays as it is:
- `checks_args_missing` and `checks_payload_too_large` stay per-check. They are decided before any call, from the entries and
  the analyst's outputs.
- An exception inside one check stays that check's `error`, with its type name (§3 step 3).
- `CHECK_ERROR_CODES` is unchanged. The runner still writes two of the codes itself (runner.py:111, :121).
- No `after_exec` runs (Revision 11).

Other rules of the mapping:
- The split of refused codes mirrors `after_exec` (sandbox_tools.py:598-603).
- A message holds only a fixed code and sandboxd's code or status, never check text.
- Revision 5's "no profile step-up" now holds through the retry policy: an `oom` round retries only on a step whose
  `retry.on` lists `oom`, and none of the six cookbooks below does.

Why:
- In the live runs, two runs and four fix rounds were spent on a version skew the analyst could not see. The owner was told
  his runs failed their checks.
- An attempt that ends `error` goes straight to `on_exhausted` (schedule.py:325), with the code in its message.
- An attempt that ends `transient` takes the step's one retry.

Invariants kept:
- Plans are data: no plan field and no cookbook changes, so digests are equal.
- Deterministic: every row of the table reads the journaled body (and the CAS blob it names). A re-drive therefore reaches the
  same `AttemptEnded` and issues no call (`calls.sandbox` replays, check_tools.py:214). Completed calls are never re-issued.
- Method choices are untouched.
- Nothing degrades silently: the failure and its code are in `step.failed` and on the card.
- Stricter, not weaker: a warn-only pack check whose round cannot run now ends the attempt. It used to ship with a warning
  (6266A3's `stat.power_reported`).

### Ruling 2: a checks round is charged to the run, not to the step's allowance

**Facts.**
- A round uses the analyst's execute hooks (check_tools.py:185; Revision 11). So it is:
  - clamped by `min(run_left, step_left)`;
  - reserved against the step cap (sandbox_tools.py:485-496).
- Its own bound is `min(86400, CHECK_WALL_S × n + 30)` seconds (check_tools.py:175). Here n = 1, which gives 150 s and up to
  300 CPU-s on small.
- A step's `sandbox_cpu_s` is the cookbook's sizing of the analyst's own cells. No cookbook was re-sized for checks; for
  example, chart.md:86's 120 comes from before M5-2k.
- So the lead's class is real, although it did not cause these runs. An analyst cell can spend the allowance legitimately: a
  fit, or `tune`, which is sized to spend it (tabular_classification.md:145). The checks round then gets one of two outcomes:
  - `t < 1`, so `CapExceeded` and the attempt ends `budget`;
  - a short `t`, so the round times out.
- (Corrected 2026-11-24 from the wave 18 review; this bullet said these steps compile to 0.) A `tool` step that authors no
  `sandbox_cpu_s` compiles to 0 (compiler.py:1392). An agent step granted `sandbox.exec*` that authors none fails C008, `budget
  lacks sandbox_cpu_s (above 0, for a sandbox.exec* grant)` (compiler.py:1396-1399); an authored 0 is C008 too (:1418-1419).
  In `ml.tabular_classification` 1.3.2 (stable), `split`, `features`, `evaluate` and `explain` are granted `sandbox.exec`
  (tabular_classification.md:73, :103, :157, :180) and author none (:81, :108, :167, :185). So the cookbook fails C008 at every
  compile. It has no goldens (`cookbooks/ml/goldens/` does not exist), so no test compiled it. A compiled agent step never has a
  zero allowance; its `step_left` reaches 0 only when its own cells spend it (`tune`, above). **Content item for the lead:**
  author `sandbox_cpu_s` on those four steps and add a golden. This ruling does not size them.

**Ruling.** In `_ExecHooks` (tools/sandbox_tools.py), a call whose `spec.name` is `checks.kernel`:
- is clamped by `left = run_left` only;
- reserves with `step_id=None` and no step caps;
- commits, including the `estimated` commit, with `step_id=None`;
- releases by key, as before;
- raises `CapExceeded` with scope `run`.

Each hook decides this from `spec.name`, with no state carried across a re-drive. Every other call is unchanged.
`Budget.sandbox_cpu_s` still bounds a step's own cells (`sandbox.exec`, `profiler.profile`). The `core.sandbox_executions`
row keeps the step's `step_id`, and the journal names the call `checks.kernel`, so the cost can still be traced to the step.

**Why this and not the two options the lead named.**
- A slice held back from the step allowance:
  - It needs a CPU cost per round that nobody has measured, because no checks round has run live.
  - It would re-size six cookbooks on a guess.
  - The zero-allowance steps would still need content changes.
- A separate per-step checks allowance as a ledger kind would touch all of these, for the same effect:
  - `budget/kinds.d`;
  - `BUDGET_KINDS` (engine/state.py:66);
  - `RunState.budget_left`;
  - the event models' `kind` Literal (events/models.py:311);
  - the scheduler's estimate.
- Charging the round to the run is one condition in one class.

**Invariants kept.**
- Plans are data, and compilation is deterministic: no field, cookbook or digest changes.
- Crash-safe:
  - The reservation keys are the same `(call_key, issue)`.
  - A committed call replays without its hooks.
  - An `issued` call is released by `on_reissue` before the new issue reserves (sandbox_tools.py:502-504).
  - So a re-drive never holds two reservations.
- Caps stay honest:
  - Each round is bounded by `(CHECK_WALL_S + 30) × cpus` CPU-s.
  - The run, day and month caps, which the owner sets, bound the total.
- Nothing degrades silently:
  - A run near its cap gives `budget.warning_80` with scope `run`.
  - A run-scope `CapExceeded` ends the attempt `budget`.
  - A step that the budget then leaves out gets ruling 3's prompt.

**Consequences.**
- In ADR-0008 §3's per-step verdict, a step's `cpu_s` now means its own cells. Checks rounds count only in the run's total.
  The lead records this as a dated line in ADR-0008; this file cannot.
- M8's estimator selects per-step executions by journal name.
- The scheduler's `_estimate` (schedule.py:109-114) does not foresee checks spend.

**Re-derived allowances.**
- Pack-check counts come from the shipped front matter, read with the repository's `PLATFORM_CHECKS`. "At most" counts each
  `when` guard as true.
- The analyst's `sandbox_cpu_s` stays as authored for every step below.

| cookbook.step | pack checks | `sandbox_cpu_s` | `wall_s` (eta p90) |
| --- | --- | --- | --- |
| `viz.chart.plot` | 6 always; at most 10 for one question kind (trend) | 120, unchanged | 150 (150) |
| `stats.hypothesis_test.analyze` | 3 | 200, unchanged | 150 (140) |
| `math.derive_verify.verify` | 1 | 200, unchanged | 240 |
| `eda.profile.profile` / `.describe` | 2 / 0 | 90 / 120, unchanged | 90 / 150 |
| `stats.ab_test.profile` / `.design` / `.analyze` | 5 / 1 / 4 | 90 / 120 / 200, unchanged | 90 / 200 / 150 |
| `ml.tabular_classification` profile, split, features, baselines, tune, evaluate, explain | 4, 2, 2, 3, 2, 6, 2 | profile 0 (a tool step, none authored); split, features, evaluate, explain none authored, so C008 (the cookbook does not compile); baselines 1800; tune `tune_budget_minutes × 60` | 600 to 1200 |

- This ruling changes no cookbook's `sandbox_cpu_s`. `ml.tabular_classification` needs its four missing ones authored before it
  compiles at all (the content item above).
- Run caps still hold under the default parameters:
  - T1 `sandbox_seconds` is 600 (budget/kinds.d/M1.json:27). The steps' allowances sum to 210 for viz.chart, 290 for
    hypothesis_test, 200 for derive_verify, 210 for eda.profile and 410 for ab_test.
  - At T2 (3,600), `ml.tabular_classification`'s authored allowances sum to 2,700 at the default `tune_budget_minutes: 15`,
    before its four missing ones are authored.
  - The remainder pays for the checks. Measuring their cost is L3.

**Not changed: the step's `wall_s`.**
- Checks rounds still count toward the step's `wall_s` through `call_seconds` (substrate_reconciler.py:850, which no package
  may edit).
- After L3, the lead re-derives `wall_s ≥ eta.p90 + (1 + the fix rounds the step can take) × n × w`, where:
  - n is the number of pack checks the step runs;
  - w is the measured p90 of one round's journaled seconds (its `sandbox.kernel` plus its `checks.kernel`).
- Steps at risk now:
  - `viz.chart.plot`: no headroom (150 against p90 150);
  - `stats.hypothesis_test.analyze`: 10 s of headroom.
- A wall overrun ends the attempt `budget` with the wall named. It is never silent.

### Ruling 3: the "(budget)" card names the wrong failure

**Facts.**
- The prompt is built from `failure` (schedule.py:576-579).
- How J2RWES reached it:
  1. Attempt 1 failed `acceptance_failed`, and `retry.on` includes it (chart.md:87; plan/ir.py:252-254). So the step was
     retryable (schedule.py:322-326) and became a candidate.
  2. `start()` leaves a candidate out when the run's `budget_left` cannot hold the step's whole estimate: `usd`,
     `tool_calls` and `sandbox_cpu_s` (schedule.py:109-114).
  3. With nothing running, `start()` calls `exhausted(sid, "budget", next_attempt, budget=True)` (schedule.py:659).
- The numbers make this likely. viz.chart's T1 run cap is $0.40 (chart.md:90-91) and the plot's estimate is $0.20. One
  attempt with two fix rounds that spends more than $0.20 leaves the retry out. The same holds for hypothesis_test ($0.25
  against $0.20, hypothesis_test.md:89, :94).
- So the label is wrong. The step failed `acceptance_failed`; what did not fit is its retry.
- The lead can confirm this on J2RWES. The question's slot ends `:viz.chart.plot:2:budget:ask_owner` (attempt 2, budget
  slot), and the plot has no attempt 2.
- tests/engine/test_schedule.py:866-868 pins "failed (budget)" for a step that never started, so the wrong label was frozen in
  a test.

**Ruling.** `AskOwner.failure` stays `budget`, because the slot and the exempt-retry rule read it. Only the prompt changes,
and only for `budget=True`:
- If the latest attempt in `cur(S)` failed: `Step {sid} failed ({that attempt's failure}), and a retry needs more {kinds}
  than the run has left. Retry, skip or abort?`
- Otherwise: `Step {sid} cannot start: it needs more {kinds} than the run has left. Retry, skip or abort?`

`{kinds}` is built as follows:
- It lists the kinds whose `spent + estimate > budget_left` at that point of `start()`, in `BUDGET_KINDS` order.
- Each kind is named in words:
  - `llm_usd` is `model spend`;
  - `tool_calls` is `tool calls`;
  - `sandbox_seconds` is `sandbox CPU time`.
- The names are joined with ` and `.

The `budget=False` prompt is unchanged. This amends the comment at M3a.md:1287 and actions.py:116; the M3a doc line is a
docs-sync item.

**Invariants kept.**
- The schedule stays pure: the prompt comes from state and plan only.
- Question ids come from the slot, which is unchanged.
- A question already open keeps its text.
- The owner's wider wish for plain cards and Mini App forms is not this revision's.

### Acceptance (package `chk`, worktree `m5/checkbudget`)

Hermetic tests. Each must fail on 8fdafaa and pass after the change:
- **R1, 6266A3 end to end** (pg).
  - Set-up:
    - The shipped stats cookbooks.
    - The real `SandboxChecks`, not `PassingKernel`.
    - A sandboxd fake that answers every `:checks` execute `422 bad_request`, with the body a997665's guard sends.
  - Expected:
    - The analyze attempt ends `failed` with failure `error`, and its message starts `checks_kernel_unavailable: sandbox_error
      bad_request`.
    - The analyst gets no fix-round turn.
    - There is no attempt 2.
    - One question exists, with the prompt `Step stats.hypothesis_test.analyze failed (error). Retry, skip or abort?`.
    - The `checks.kernel` call's ledger rows have `step_id` NULL and no commit.
- **R2, J2RWES card** (pure).
  - Set-up: the real `viz.chart` compiled from a shipped golden; plot attempt 1 failed `acceptance_failed`; the run's
    `llm_usd` left below the plot's estimate; nothing running.
  - Expected: one `AskOwner` with failure `budget` and the prompt `Step viz.chart.plot failed (acceptance_failed), and a retry
    needs more model spend than the run has left. Retry, skip or abort?`.
- **R3, J2RWES budget.**
  - Set-up: the real compiled `viz.chart.plot` budget (120), with the step's remaining allowance at 0.94.
  - Expected: a checks round runs. It reserves at run scope with `step_id` None and no step caps, and sends `timeout_s` 150.
  - Before the change it raises `CapExceeded` with scope step.
- **R4, zero step allowance (a synthetic guard).**
  - Set-up: a hand-built step budget with `sandbox_cpu_s` 0 and `step_left` 0. No compiled plan has this budget (ruling 2's
    corrected fact: C008). It stands for a step whose own cells spent their allowance (tests/tools/test_check_tools.py:699).
  - Expected: a checks round runs, where before it raised `CapExceeded`.
  - An analyst `sandbox.exec` with no step allowance still raises `CapExceeded` with scope step.
- **R5, the mapping.**
  - Each row of ruling 1b's table raises its `AttemptEnded`.
  - A re-drive raises the same and issues no call.
  - `checks_args_missing` and `checks_payload_too_large` stay per-check.
- **R6, the budget-left prompt.** A step that never started and is left out by the budget gets the `cannot start` prompt.

Live, by the lead after ruling 1a's deploy:
- **L1.** A T1 `viz.chart` run with a CSV completes. Every pack check of `plot` has a kernel status, with no
  `checks_kernel_unavailable`.
- **L2.** The same for `stats.hypothesis_test`.
- **L3.** Read each `checks.kernel` execute's `duration_ms` and `cpu_s` (`core.sandbox_executions` joined to `core.journal`
  by name), together with the round's journaled seconds. Then re-derive `wall_s` by ruling 2's formula.

### Verified in this revision

Only this file was written. There was no network, no Docker, no database and no git write. No pytest ran.

**Read in 8fdafaa** (the worktree `wt_chk`):
- tools/check_tools.py, in full.
- tools/sandbox_tools.py :1-40, :280-606.
- engine/runtime.py: :323-334, :1255-1300, :1625-1660, :2355-2380, :2624-2740.
- checks/runner.py :1-130.
- engine/schedule.py: :109-114, :300-340, :465-490, :530-590, :620-670.
- budget/pg_ledger.py :80-200.
- budget/kinds.d/M1.json.
- plan/policy.py :25-95.
- plan/ir.py :244-264.
- the compiler's budget defaults (:1388-1420).
- sandboxd/contract.py: `KernelCreate`, `SandboxError`, `PROFILES`, `Health`.
- sandboxd/app.py :960-1060, :1089-1110.
- sandboxd/client.py :40-62.
- kernel_agent/session.py :47.
- images/ds-py/Dockerfile.
- the front matter of the six cookbooks.

**Read at a997665:** sandboxd/contract.py's session pattern (:141) and app.py's guard (:1284-1300).

**Git:** `git log 8fdafaa -- src/ds_agents/sandboxd/contract.py` lists 8cdbce9, then 136cd0b, then ccf3dac. Only 8cdbce9 is
after a997665.

**Read in docs:** DECISIONS L-148 to L-153, this file's §3 and Revisions 5 and 11, ADR-0008 §3 "Caps", and M3a.md:1287.

**Counted:** pack checks per step, by a script over the shipped front matter with the repository's `PLATFORM_CHECKS`.

**Not verified:**
- the live database: the lead read the runs, and their figures are quoted;
- the live ds-py pin, and whether its kernel agent takes `:checks`;
- the J2RWES question's slot (ruling 3 says how to check it);
- any per-round CPU or wall cost, since no round has run live.

## Revision 16 (2026-11-25, the lead, after wave 24): the owner's power and traffic reach the A/B checks

Wave 24's content lane (`content/w24-fixes`) wired `power` and `target_power` and gave `stats.ab_test` a traffic
parameter. That changes two check signatures frozen in Revision 13 (C4, addendum A3). This revision records them.
A methodologist review and a code review ran, then a fix round.

**Versions.** `stats.ab_test` 2.2.0, `stats.hypothesis_test` 1.10.0, `eda.profile` 1.0.2, `viz.chart` 1.0.11;
skill packs `stats.power` 1.2.0, `stats.experiment_design` 1.1.0, `stats.test_selection` 1.2.2 (its checks moved the
pack digest).

**Signatures (replace Revision 13's):**
- `power_reported(result, alpha, power)`, with the new bind `power: $args.power`.
- `power_recomputed(spec, *, guardrails, alpha, power, sided, mde, baseline_rate, sd, planned_ratios, daily_units,
  tolerance=0.02)`, with the new bind `daily_units: $args.daily_units`.

**`power_recomputed`, what changed:**
- Step 2 also compares `daily_units`. A disagreement names the registered value in its message (`power (registered
  0.9)`) and in `details.registered`, so one fix round can converge.
- New step 4: `duration_days` must equal `7 * ceil(n_total_required / (7 * daily_units))`, in whole weeks. It uses
  `n_total_required = n_per_arm * (1 + ratio)`, never the spec's own `n_total` (which step 3 accepts within the tolerance),
  so an under-reported total cannot buy a shorter test.
- An invalid `daily_units` is `spec_invalid` with reason `daily_units`.

**Design spec.** `ab_design.v1` requires `daily_units`, so the pre-registration records the traffic assumption its
duration rests on. `daily_units` is `required_if` design in `stats.ab_test`. It counts new units a day over all arms; a
returning unit counts once, on its first day. The plain text says it is not daily visits or daily active users.

**Open, the root fix (next wave).** In design mode the plan has no pre-registration, because `confirmatory_when` is
analyze only. `runtime.build_contract` shows the design step no `plan.params`. So the owner's MDE, baseline, power and
traffic reach the design executor only through a `stat.power_recomputed` failure message, which now names them. The
next wave shows the design step its registered design params. Params are values the owner set, never rows, so
`data_policy` is not touched.

### Revision 16, addendum A (2026-11-26, the lead, wave 25b): the design step is shown its registered design

Wave 25 closed the open root fix above; the lead ruled on its two blockers (B1, B2). This addendum records the result.

**Versions.** `stats.ab_test` 2.3.0 (wave 25's text-only 2.2.1 was never released and is folded into it); skill packs
`stats.power` 1.3.0 and `stats.experiment_design` 1.1.1 (Design step 1 reads `# Design params`; a pack's front matter has no changelog field, so its change is recorded here). The golden
`stats/goldens/ab_design_known_n.yaml` moves `version_min` from 2.2.0 to 2.3.0: its `stat.power_recomputed: pass` needs the
`metric_type` binding. No other golden moves.
Note (2026-11-26, the lead): `stats.ab_test` 2.3.1 declares `forbidden_if` (M3a 2.4 note of that date) on `baseline_rate`
(`params.metric_type != 'binary'`) and on `sd` (`params.metric_type != 'continuous'`): the compiler refuses a baseline the
metric type does not use with C003; `stat.power_recomputed`'s `spec_invalid` (reason `metric_type`) stays the backstop. No
golden moves (`ab_design_known_n.yaml`'s `version_min` 2.3.0 still holds). Known asymmetry, left for the lead: analyze mode
uses neither param, yet an analyze request that sends `baseline_rate` or `sd` compiles (the value is unused) unless it also
sends a `metric_type` the condition reads as forbidding it; adding `params.mode == 'analyze' or` to both conditions would refuse
both in analyze mode.

**`# Design params` (`engine/runtime.py`).** A step that binds `stat.power_recomputed` gets a `# Design params` section in its
contract, right after `# Budget`: one line of text, then that check's bound args as sorted JSON on one line. These are the
values the compiler resolved from the cookbook's params, and the values the check compares the spec against. They are part of
the step, so the step key covers them. No other `plan.params` value is shown. The section is scrubbed and neutralised as the
pre-registration sections are. A step that binds no such check has no section.

**Redacted aliases.** Under `redacted`, each name in a column arg (`guardrails`) is shown as `data_policy.column_alias(name)`
(`col_` + the first 8 hex digits of the UTF-8 name's SHA-256), as the gate fields show it.

**S2 scan.** The raw section is scanned for injection patterns before the first turn, like the pre-registration. A hit is a
`security.injection_suspect` event with `source` and `tool` both `design_params`, and the sha256 of the raw section. A
guardrail is a free-form string the planner chose.

**B1 (`stats.power` `power_recomputed`).** Before the guardrails comparison (step 2), the check reads a spec guardrail equal
to `column_alias(g)` of a registered guardrail `g` as `g`. This holds under every policy. The kernel cannot import
`ds_agents`, so `power.py` restates `column_alias`; a test imports both and pins them equal. Any other name is compared as
written, so an unknown alias still fails `spec_disagrees_with_params` (field `guardrails`).

**B2 (`metric_type` is bound).** Signature, replacing Revision 16's:
`power_recomputed(spec, *, guardrails, metric_type, alpha, power, sided, mde, baseline_rate, sd, planned_ratios, daily_units,
tolerance=0.02)`, with the new bind `metric_type: $args.metric_type`. `stats.ab_test` binds `metric_type: $params.metric_type`,
so `# Design params` shows it. The registered `metric_type`, not `sd is not None`, picks the formula. Step 1 returns `error`
(`spec_invalid`, reason `metric_type`) when the metric type is neither `binary` nor `continuous`, when a binary design has `sd`
set, or when a continuous design has `baseline_rate` set (or no `sd`). The compiler accepts these designs, because `sd` and
`baseline_rate` are `required_if`, never forbidden; the check refuses them. Step 2 compares the spec's `metric_type` with the
arg. Design step 1 of `stats.ab_test` names the metric type and its baseline: `baseline_rate` for binary, `sd` for continuous.
`stats.ab_test` is the only cookbook that binds `power_recomputed`. `power_reported`'s signature is unchanged.

**Check messages.** A `spec_disagrees_with_params` message still names the registered values. It reaches only a `local_only`
executor: under `cloud_ok` and `redacted`, the `checks.run` filter shows a pack check's message as fixed text. Every design step
reads the registered values in `# Design params`.

**Re-drive at deploy.** The contract of a design step changes, and the `stats.power` pack's digest moves. A plan compiled
before the deploy pins the old digest, so each of its stats.power checks that has not run yet (`stat.power_recomputed`, and
`stat.power_reported` in `stats.ab_test` analyze and `stats.hypothesis_test` plans) raises
`StepKindUnavailable(pack_changed:stats.power)` before its binds resolve. A design attempt in flight may instead end on
`HistoryMutated`. Both are failure `error`, which is never retried and goes to `on_exhausted`. The lead drains or replans every
unfinished plan that pins stats.power before deploying.

## Revision 17 (2026-11-26, the lead accepts the architect's wave 27 scope): the ML-b scope for `ml.tabular_classification`

**Status: accepted, 2026-11-26, the lead.** The scope below is ruled as written, with §17.2's **option A**: no guarantee changes, every budget number binds, the profile step gets its CPU allowance, and the cookbook stays `draft` until one measured live T2 run decides the sizing. F1 (the fingerprint form at the lock) is fixed in ML-b as L-33 ruled. §17.8's Q1-Q4 go to the methodologist; their answers are added as §17.11 and bind b1, b2, b3 and b6. b4, b5 and b7 wait on no question and start at once. Where this revision differs from §7, Revision 13's "The next M5-7 lane" or Revision 14 and its amendment, this revision wins. Line numbers below refer to `int/monday1` at d9d8464.

No guarantee is weakened and no CONSENSUS decision changes, so no ADR is needed:
- every floor check stays `on_fail: gate`;
- the T2 cap stays D8's $3 and 60 min;
- the holdout fingerprint becomes stricter (purged keys and the fold partition are bound into it).

§17.2's option C would need an ADR on D8 and is not recommended.

### 17.1 The compile inventory (Revision 13's "inventory the compile before any content")

Run as `tests/content/test_catalogue_compiles.py` and `cli_cookbook._request` do: `cli_cookbook._context()` (the shipped
policy, the real tier caps), the offline snapshot, `allow_draft`, params `{target: y}`, one `dataset.tabular` input, and
`compile_plan` at each tier. The script is tmp/w27_mlb/inv.py.

- **T1: `invalid`, one violation.** `C002 -: cookbook ml.tabular_classification needs tier T2, and the selection is T1`
  (`tier_min: T2`, :7). This is expected, and T1 stays out of scope.
- **T2: `invalid`, 31 violations, all from `validate_plan`.** Stages 1-7 pass, so there is no C-code (no C008, no C012).
- **V009: 16 checks are not in the catalogue.**

  | step | check | pack (proposed, §17.5) |
  |---|---|---|
  | profile | `dq.target_present` | eda.profiling (existing) |
  | profile | `leak.suspicious_correlation` | fe.leakage (existing; fe.leakage SKILL.md:43 says "added with the ML cookbook") |
  | features | `leak.preprocessing_in_pipeline` | fe.engineering (new) |
  | baselines | `model.baselines_present`, `model.cv_fold_std_reported`, `model.implausible_score` | ml.evaluation (new) |
  | tune | `model.tuning_nested`, `model.beats_baseline_with_margin` | ml.evaluation |
  | evaluate | `model.holdout_scored_once`, `model.calibration_reported`, `model.threshold_from_validation`, `model.train_test_gap`, `model.slice_metrics` | ml.evaluation |
  | evaluate | `model.holdout_fingerprint_match` | ml.validation_design (existing; one fingerprint module, §17.4.1) |
  | explain | `model.explanation_on_validation_data`, `model.correlated_features_caveat` | ml.explainability (new) |

- **V010: 15 lines over 7 distinct ids.**
  - Packs: `ml.model_family`, `ml.evaluation`, `fe.engineering`, `ml.explainability`. They appear on baselines, tune,
    evaluate, explain, features and model_card; model_card inherits the cookbook's `skills`.
  - Schemas: `cv_metrics.v1` (baselines and tune) and `classification_metrics.v1` (evaluate).
  - Table: `model_family.csv` (family_select).
- **V011: none at T2 today.** Wave 10's figures (5940 s of wall, 3900 s of `sandbox_cpu_s`) predate 1.3.3, which resized the
  step budgets (changelog, :219). §17.2 gives today's numbers.
- **C012: none.** Every `leak.*` entry authors `on_fail: gate`. One trap remains: compiler.py:759-762 turns a registry
  `blocking_default: false` into `warn`, which C012 then refuses. So every new `leak.*` registry entry sets
  `blocking_default: true` (§17.5).
- **Compared with wave 10:** V009 went from 17 checks to 16, because ML-a shipped `leak.feature_after_label`. V010 also lists
  the `model_family.csv` table.

The compile hides no further violation. V009, V010 and V011 are all collected in one `validate_plan` pass
(validator.py:263-329), and C012 is stage 3's (compiler.py:763-767), which passed. Once the 16 ids, 4 packs, 2 schemas and the
table exist, the T2 compile is `compiled`, unless a pack sets `blocking_default: false` on a `leak.*` id.

### 17.2 V011: the fit, the options and the recommendation (R1)

**The arithmetic.** The T2 caps are policy.v1.json `wall_caps.T2` 3600 and budget/kinds.d/M1.json `sandbox_seconds` T2 3600,
so 0.85 × cap = 3060 for each. `plan.budgets.wall_s` is `min(cookbook T2 wall_s, cap)` (compiler.py:1500), so the cookbook's
`T2: {wall_s: 5400}` (:206) is silently capped to 3600. Usd is 0.85 × 3.00 = 2.55.

| params | longest path wall (`profile → cv_select → split → features → baselines → tune → evaluate → explain → model_card → grounding`) | `sandbox_cpu_s`, sum (V011 sums every step) | `sandbox_cpu_s` on that path | usd sum | tool_calls sum |
|---|---|---|---|---|---|
| default (`tune_budget_minutes` 8) | 3000 / 3060 | 2310 / 3060 | 2310 | 2.40 / 2.55 | 114 / 255 |
| `tune_budget_minutes` 9 (the max) | **3060 / 3060** (passes: the test is strict `>`) | 2430 / 3060 | 2430 | 2.40 | 114 |
| `tune_budget_minutes` 1 | 2580 | 1470 | 1470 | 2.40 | 114 |
| `tune: false` | 2220 | 1350 | 1350 | 1.90 | 99 |

Step walls and `sandbox_cpu_s` at the default:
- profile 120/0, cv_select 120/0 and family_select 120/0;
- split 180/120, features 290/210 and baselines 490/600;
- tune 780/960 (`8×60+300` / `8×120`);
- evaluate 290/180, explain 250/240 and model_card 180/0;
- the compiler's grounding step 300/0.

**What the numbers do not cover (named, unmeasured).**
1. **Step walls against the eta priors.** Seven of the eight authored walls are below their own p90:
   - split 180 vs 240, features 290 vs 400, baselines 490 vs 700 and tune 780 vs 1500;
   - evaluate 290 vs 400, explain 250 vs 360 and model_card 180 vs 240;
   - profile's is equal (120).

   A slow step ends its attempt `budget` (runtime.py:1684-1686). The run then follows the cookbook's named paths: `retry`,
   then `replan`, `degrade:use_best_baseline` (tune), `skip` (explain) or `ask_owner` (model_card). Each is an event and a
   banner, not a silent loss.
2. **Checks rounds are charged to the run, not the step** (Revision 15 ruling 2).
   - This cookbook has 21 pack-check entries, one kernel round each: 4, 2, 2, 3, 2, 6 and 2 by step, plus ML-b's new
     split-step entry (§17.4.1).
   - Each round is bounded by `(CHECK_WALL_S + 30) × cpus` CPU-s. The run's 3600 `sandbox_seconds` cap leaves
     3600 - 2400 = 1200 CPU-s at the default, about 55 per round, and 1080 at `tune_budget_minutes` 9.
   - No round has been measured live.
3. **The profile step has `sandbox_cpu_s` 0.** That is a tool step with no `budget` (§17.3 F2), and `profiler.profile` runs
   in the sandbox under that allowance (Revision 15 ruling 2: "`Budget.sandbox_cpu_s` still bounds a step's own cells
   (`sandbox.exec`, `profiler.profile`)").

**Options.**
- **A. Keep 1.3.3's step budgets as the fit, and make the authored numbers the binding ones.** This is a content edit only.
  - `budgets.T2` becomes `{usd: 3.00, wall_s: 3600}`. 5400 never binds, so the cookbook should not state it.
  - The profile step gains `budget: {wall_s: 120, sandbox_cpu_s: 90}`, eda.profile's and stats.ab_test's 90 (F2).
  - A hermetic test pins V011 across `tune_budget_minutes` 1, 8 and 9 and `tune: false`.
  - The cookbook stays `draft` until one measured live T2 run (L-154). The re-sizing from that run is a later revision, not
    a quiet edit.
  - Probed on a scratch copy (tmp/w27_mlb/probe): no V011, C008 or C012. CPU sum 2400 (default) and 2520 (max); walls
    unchanged (3000 and 3060); usd 2.40.
  - **Cost to the owner:** no money, and T2 stays at D8's 60 min. Some live runs may hit a step wall and degrade visibly
    (point 1). There is no wall headroom at `tune_budget_minutes` 9.
- **B. Re-balance inside the cap: buy baselines time with tune time.**
  - `tune_budget_minutes` gets max 7 and default 6. Baselines get `wall_s` 610 and `sandbox_cpu_s` 720.
  - Path: 1730 + 610 + 660 = 3000 at the default, and 1730 + 610 + 720 = 3060 at the max. CPU sum 2280 (default) and 2400
    (max).
  - **Cost to the owner:** two fewer tuning minutes. A pinned `tune_budget_minutes` of 8 or 9 becomes a param error at
    compile. Baselines are still under their p90 (700).
  - It moves time on unmeasured priors, so it is a guess.
- **C. Raise the T2 tier cap (an ADR amending D8's "≤ 60 min").**
  - `wall_caps.T2` and `sandbox_seconds` T2 go to 5400, so 0.85 × 5400 = 4590. Every step could then sit at its p90: the
    path is 120 + 120 + 240 + 400 + 700 + 1500 + 400 + 360 + 240 + 300 = 4380 ≤ 4590.
  - **Cost to the owner:** every auto-approved T2 run, of any cookbook, may hold the PC up to 90 min instead of 60. It needs
    an ADR, CONSENSUS D8, the TRD, policy.v1.json and a kinds.d migration. It changes a guarantee on priors nobody has
    measured.
- (Not an option: `tier_min: T3`. T3 is M9's (CONSENSUS D20) and is never entered automatically.)

**Recommendation: A.** It is the only option that changes no guarantee and moves no time on a guess. It makes every number in
the front matter one that binds, and it closes F2, which would otherwise end every run at its first step. If the measured run
shows the path cannot fit 3060, the next step is B, measured; C comes only through an ADR with that run as its evidence.

### 17.3 Findings outside the four codes (each blocks a working ML run; each is ML-b's to close)

- **F1. The fingerprint format contradicts the lock (blocker).**
  - split_spec.v1 requires `holdout_fingerprint` and `fold_assignment_digest` to match `^sha256:[0-9a-f]{64}$`
    (skills/ml.validation_design/templates/split_spec.v1.schema.json:16-17).
  - `Preregistration` requires a resolved `holdout_fingerprint` to match `^[0-9a-f]{64}$` (plan/ir.py:44, :411-415).
  - `lock_revision` copies the value verbatim and runs that validator (engine/state.py:351-356). The lock happens at
    `features` (compiled `requires_lock`).
  - So any split that passes its `schema.json` check is a `ValidationError` at the lock.
  - L-33 (owner-approved 2026-11-05) ruled "bare 64-hex (pack version bump only)" and "the bytes behind each fingerprint are
    fixed at M5". Neither was applied. trap_05's split_spec fixtures carry `sha256:` (written by
    tests/content/test_wave1_ml.py:186-211).
- **F2. The profile step has no budget.**
  - It compiles to `sandbox_cpu_s` 0 (compiler.py:1424-1426).
  - tests/test_cookbook_content.py:42 keeps it as the `profiler_cpu` KNOWN_GAP. That gap text is accurate.
  - The `exec_cpu` gap text at :41 is stale. split, features, evaluate and explain have authored CPU since 1.3.3. The gap
    stays open only because `tune`'s `sandbox_cpu_s` is an expression that `_cpu_ok` (:76-78) does not count.
- **F3. `dsa cookbook test` compiles at T1 (R4).** `cli_cookbook._request` hard-codes `tier="T1"` (cli_cookbook.py:359), so
  a T2 cookbook's pure half is always C002. tests/content/test_catalogue_compiles.py:51-52 already uses `tier_min`.
- **F4. The content names libraries that the image lacks (R3).**
  - images/ds-py/requirements.lock pins scikit-learn 1.9.1, statsmodels 0.15.0 and pyarrow 26.0.0. It has no optuna,
    lightgbm, catboost or shap.
  - The cookbook names LightGBM, CatBoost (:281-283), Optuna (:307-313) and SHAP (:332-334, :350, the `knowledge` query).
  - The shared test venv has none of scikit-learn, pyarrow or joblib, so pack checks must not import them (§17.5).
- **F5. `model.implausible_score`'s rule cannot fire on two of the six metrics (R2).**
  - The cookbook's rule is the gain over the dummy, more than 0.6 of the metric's range (:300-304, :125).
  - For `roc_auc` and `balanced_accuracy` the dummy scores 0.5, so the raw gain is at most 0.5 and the gate can never fire.
  - For `pr_auc` the dummy scores about the prevalence p, so the gate fires only when p < 0.4 and the score exceeds p + 0.6.
  - For `log_loss` and `brier` (lower is better, not on [0, 1] for log loss) "range" is undefined.
  - The methodologist rules the normalisation and the constant (§17.8 Q1).
- **F6. A retry of `evaluate` scores the holdout again (R5, new).**
  - evaluate has `retry: {max_attempts: 2, on: [transient, acceptance_failed]}`, and three retry-class checks
    (`calibration_reported`, `threshold_from_validation`, and the critic) can fire after the holdout was scored.
  - A second attempt may change the calibrator or threshold after seeing holdout numbers. That is the "holdout used twice"
    pitfall (:355), done by the platform.
  - The methodologist rules it (§17.8 Q2).

### 17.4 The two follow-ups, frozen

#### 17.4.1 The holdout fingerprint (Revision 14 T2's follow-up, T3/T3a's follow-up, L-33's "bytes fixed at M5")

One module computes it: `skills/ml.validation_design/checks/fingerprint.py`, with numpy and pandas only, no `ds_agents`
import, and loadable standalone like no_temporal_leakage.py.

- **The basis** is a JSON object.
  - One-holdout form:
    `{"v": 1, "form": "holdout", "key": <column name or "_row">, "key_type": "int"|"str", "holdout": [...], "purged": [...]}`.
  - Fold form (`nested_outer_folds_only`):
    `{"v": 1, "form": "outer_folds", "key": ..., "key_type": ..., "folds": [[<key>, <fold>], ...], "purged": [], "repeat": 0, "repeats": <R>}`.
- **Keys.**
  - Every key is a string. An integer-dtype column (and `_row`) renders as its base-10 integer (`key_type: "int"`). A string
    column renders as itself (`key_type: "str"`).
  - Any other dtype (float, bool, datetime, mixed), or a null, is `error` `holdout_keys_invalid` (or `purged_keys_invalid`
    for the purge table).
  - This is stricter than the leak checks, which accept any key dtype. An analyst whose key is a float re-keys with `_row`.
  - `holdout` and `purged` are sorted, with ints numerically and strings by Unicode code point, and de-duplicated. A
    duplicate key is `holdout_keys_invalid` (one-holdout form; Revision 14 already refuses it in the fold form).
- **Fold-label normalisation** (the lead's L-153 item; T3 left the labels "the analyst's integer, by convention 0..K-1").
  - Sort the fold table's rows by key, in the order above.
  - Relabel the folds 0, 1, 2, ... in order of first appearance in that sequence.
  - `folds` is the sorted `[key, normalised label]` list. The fingerprint therefore depends on the partition only, never on
    the analyst's integers. Two assignments that differ only by a relabelling have one fingerprint.
  - `leak.*`'s `worst_fold` keeps reporting the analyst's labels (unchanged).
- **The purged keys join the fingerprint.** This is T2's "join the pre-registered holdout fingerprint" option. It needs no
  new `Preregistration` field, so M1's IR is unchanged.
  - A purge changed after the lock changes the fingerprint and aborts evaluate.
  - Under the fold form `purged` is always `[]`, because Revision 14 T3 refuses a non-empty purge there.
- **`repeat` and `repeats`** (T3a): `repeat` is always 0, the first repeat, the one the floor checked. `repeats` is
  `split_spec.repeats`.
- **The bytes.**
  - `fingerprint = lowercase hex sha256` of the UTF-8 bytes of the basis serialised as RFC 8785 (JCS).
  - Every value is a string or a small integer (`v`, `repeat`, `repeats` and fold labels), and every object key is ASCII.
    So JCS equals Python's `json.dumps(basis, sort_keys=True, separators=(",", ":"), ensure_ascii=False)`.
  - SKILL.md gives that one line as the analyst's recipe. `fold_assignment_digest` (the inner CV assignment of the training
    rows) uses the same function with `form: "cv_folds"`. It is format-checked only at M5, a named residual.
- **split_spec.v1 (pack ml.validation_design 1.0.0 → 1.1.0, the L-33 bump).**
  - `holdout_fingerprint` and `fold_assignment_digest` become `^[0-9a-f]{64}$`.
  - New required field `holdout_fingerprint_basis`:
    `{v, form, key, key_type, n_holdout, n_purged, n_folds, repeat, repeats}`. These are names and counts only, never a key
    value (data policy). These are the field names T3a asked ML-b to freeze.
- **`model.holdout_fingerprint_match`** (in ml.validation_design's checks.yaml; entry `fingerprint:check_fingerprint_match`).
  - Binds:
    ```
    holdout_keys: "$dataset.holdout_keys"
    purged_keys: "$dataset.purged_keys"
    split_spec: "$artifact.split_spec"
    expected: "$args.expected"
    scored_keys: "$dataset.scored_keys"
    train_keys: "$dataset.train_keys"
    ```
    The last two are absent on split.
  - Two cookbook entries use one function:
    - **split (new, `on_fail: retry`, no `expected`).**
      - Pass when the recomputed basis equals `split_spec.holdout_fingerprint_basis` and the recomputed fingerprint equals
        `split_spec.holdout_fingerprint`; else fail.
      - This catches a wrong recipe before the lock, so the owner never sees an abort for it.
    - **evaluate (existing, `on_fail: abort`, `expected: $prereg.holdout_fingerprint`).** It resolves after the lock
      (checks/runner.py:133). Fail when any of these holds:
      - the recomputation differs from `expected`;
      - `scored_keys`' key set differs from the holdout (one-holdout form), or does not list every row exactly once (fold
        form);
      - `train_keys` meets `holdout ∪ purged` (one-holdout form), or is not a zero-row table (fold form).
    - This is what T2's follow-up asked: the training rows miss both sets.
  - `scored_keys` and `train_keys` take `holdout_keys`' one-column format and key column. Anything else is `error`
    `keys_invalid`.
  - **Residual, named.** `train_keys` is the analyst's statement of the rows it fitted on, because the check cannot open the
    model. The fingerprint binds the holdout and the purge; it cannot prove the fit.

#### 17.4.2 The cookbook edits that wire it (tabular_classification.md → 1.4.0, still `draft`)

- **split:** a new acceptance entry `{check: model.holdout_fingerprint_match, on_fail: retry}`, after `schema.json`.
- **evaluate:**
  - inputs gain `{name: purged_keys, from: split.purged_keys}`;
  - outputs gain `{name: scored_keys, kind: table.parquet}` and `{name: train_keys, kind: table.parquet}`.
- **profile:** `budget: {wall_s: 120, sandbox_cpu_s: 90}` (§17.2 A).
- **`budgets.T2`:** `{usd: 3.00, wall_s: 3600}` (§17.2 A).
- **R2 and B3:**
  - `leak.suspicious_correlation` drops `threshold: 0.98`; the constant lives in the pack.
  - `model.implausible_score` drops `max_vs_dummy_gain` if Q1 rules a constant.
- **model_card:** gains `report.citations_resolve` (closes tests/content/test_wave1.py:58's KNOWN_GAPS entry).
- **R3: the narrative becomes scikit-learn 1.9.1 only.**
  - family_select: `HistGradientBoostingClassifier` (native categorical support; `TargetEncoder` for high cardinality) and
    L2 `LogisticRegression`.
  - tune: a nested `RandomizedSearchCV` sized so that its fits fit `tune_budget_minutes`. Optuna is not in the image.
  - explain: permutation importance and partial dependence on validation data; SHAP is not in the image.
  - The Pitfalls line "SHAP on training data" becomes "importance on training data".
  - The `knowledge` SHAP query is kept; it is a reading query, not a dependency.
  - The scikit-learn API names are unverified here (§17.10); the builder verifies them in the kernel image.

### 17.5 The checks (16 ids), frozen

Common rules:
- Each check is a pure function, with numpy, pandas and scipy only. scikit-learn, pyarrow and joblib are absent from the
  `checks` extra and the shared venv.
- No `ds_agents` import, and loadable standalone.
- It returns COOKBOOKS §6's `{check_id, status, message, details, citation}`.
- Messages and details carry names, counts and the artifact's own aggregate numbers, never a row value.
- Every `leak.*` and `model.holdout_*` entry has `blocking_default: true`.
- `$artifact.<name>` reads only `*.json` kinds (checks/binds.py:7-9). So no check opens `model.sklearn` or
  `model.sklearn_pipeline`.

| id | pack / module | binds | on_fail_default | rule (fail unless …; `error` codes) |
|---|---|---|---|---|
| `dq.target_present` | eda.profiling / dq_checks | `rows: $dataset.dataset`, `target: $args.target`, `min_class_count: $args.min_class_count` | abort | ≥ 2 classes and each class count ≥ `min_class_count`; `target_missing` |
| `leak.suspicious_correlation` | fe.leakage / leakage_checks | `rows`, `target` (`skip_when: args.target is null`) | gate | No feature with single-feature AUC (binary target, `max(AUC, 1-AUC)`, Mann-Whitney over average ranks, as B3) or \|Spearman ρ\| (continuous target) ≥ the module constant `MIN_ASSOC = 0.98`. Rows that `leak.target_in_features` already flags are reported there, not twice. `target_missing`, `target_constant` |
| `leak.preprocessing_in_pipeline` | fe.engineering / pipeline_checks | `report: $artifact.feature_report`, `rows: $dataset.dataset` | gate | `report.preprocessing` lists every stateful step `{name, kind ∈ {scaler, imputer, encoder, resampler, selector, other}, inside_pipeline, fitted_on ∈ {train_folds, all_rows}}`. Fail when any step has `inside_pipeline` false or `fitted_on` other than `train_folds`, or when `report.pipeline_input_columns` names a column the staged rows lack (the pipeline must start from raw columns). `feature_report_invalid`. Q3 |
| `model.baselines_present` | ml.evaluation / evaluation_checks | `metrics: $artifact.baseline_metrics`, `required: $args.required` | retry | Each required name is in `models[].name` with ≥ 2 folds carrying a finite primary validation score. `metrics_invalid` |
| `model.cv_fold_std_reported` | ml.evaluation | `metrics` | retry | For each model, `summary[primary].mean` and `.sd` equal the recomputation from the folds (sample SD, ddof 1) within `1e-9 × max(1, \|x\|)`, with n ≥ 2. The numbers are traced, not trusted. `metrics_invalid` |
| `model.implausible_score` | ml.evaluation | `metrics`, `metric: $args.metric` (+ Q1's constant) | gate | Q1's rule over the best non-dummy model's mean against the best dummy's mean. `metric_unsupported`, `metrics_invalid` |
| `model.tuning_nested` | ml.evaluation | `tuning: $artifact.tuning_metrics`, `split_spec: $artifact.split_spec` | retry | `tuning.scheme == split_spec.tuning`, and `tuning.inner_n_splits ≥ 2` unless the scheme is `inner_validation_split`. `metrics_invalid` |
| `model.beats_baseline_with_margin` | ml.evaluation | `tuning`, `baselines: $artifact.baseline_metrics`, `baseline: $args.baseline`, `margin: $args.margin` | warn | The tuned mean beats the named baseline's mean by more than its fold SD (`margin: fold_std`), in the metric's direction. `metrics_invalid` |
| `model.holdout_fingerprint_match` | ml.validation_design / fingerprint | §17.4.1 | abort | §17.4.1. `holdout_keys_invalid`, `purged_keys_invalid`, `keys_invalid` |
| `model.holdout_scored_once` | ml.evaluation | `metrics: $artifact.metrics` | abort | `holdout.n_scorings == 1`. The analyst's count; Q2 may add a platform fact. `metrics_invalid` |
| `model.calibration_reported` | ml.evaluation | `metrics` | retry | `calibration` is not null; `method ∈ {isotonic, sigmoid}`; `fitted_on == "validation_folds"`; `brier_before` and `brier_after` lie in [0, 1]; `n_bins ≥ 2`. `metrics_invalid` |
| `model.threshold_from_validation` | ml.evaluation | `metrics` | retry | `threshold.chosen_on == "validation_folds"`. `metrics_invalid` |
| `model.train_test_gap` | ml.evaluation | `metrics`, `max_relative_gap: $args.max_relative_gap` | warn | `(train - validation) / \|train\|` (greater-is-better metrics; mirrored for losses), recomputed, ≤ `max_relative_gap`. `metrics_invalid` |
| `model.slice_metrics` | ml.evaluation | `metrics`, `columns: $args.columns` | warn | Each requested column has slices with `n` and the primary metric. With no columns requested: `pass`, `details.n_columns: 0` and the message "no fairness_columns requested" (explicit, not skipped). `metrics_invalid` |
| `model.explanation_on_validation_data` | ml.explainability / explain_checks | `explanations: $artifact.explanations` | retry | `computed_on ∈ {validation_folds, holdout}`. `explanations_invalid` |
| `model.correlated_features_caveat` | ml.explainability | `explanations`, `rows: $dataset.dataset` | warn | Recompute \|Spearman ρ\| over the explained numeric features from the staged rows. Every pair above the module constant `CAVEAT_RHO = 0.7` is named in `explanations.caveats`. `explanations_invalid` |

**New error codes (to the lead's C10 route).** src/ds_agents/checks/models.py `CHECK_ERROR_CODES` and
tests/test_checks_models_w0c.py gain `metrics_invalid`, `metric_unsupported`, `feature_report_invalid`,
`explanations_invalid` and `keys_invalid`.
- Each is fixed text with no `:`, so it passes FILTER_V2 verbatim.
- Reused codes: `target_missing`, `target_constant`, `holdout_keys_invalid`, `purged_keys_invalid`.

### 17.6 The two schemas and the table, frozen

These are pack templates, `art-contract:<id>`, JSON Schema 2020-12, as split_spec.v1 is. Each ships golden JSON fixtures
(one valid, one invalid per required field) under its pack's `checks/fixtures/` (ADR-0007).

- **`cv_metrics.v1`** (ml.evaluation/templates):
  - required: `schema_version` (const 1), `primary_metric` (the cookbook's six), `greater_is_better` (bool), `n_folds`
    (int ≥ 2), `repeats` (int ≥ 1), `seed` (int), `models`, `tuning`;
  - `models[]`: `{name, family, params (object), folds: [{fold (int), repeat (int), train: {<metric>: number}, validation: {<metric>: number}}], summary: {<metric>: {mean, sd, n}}}`;
  - `tuning`: null (baselines) or `{scheme ∈ {nested, nested_forward_chaining, inner_validation_split}, inner_n_splits (int), search (string), n_candidates (int), budget_s (number)}`.
- **`classification_metrics.v1`** (ml.evaluation/templates):
  - required: `schema_version` (const 1), `primary_metric`, `positive_class`, `model {name, family}`, `holdout`,
    `calibration`, `threshold`, `train_validation_gap`, `slices`;
  - `holdout`: `{fingerprint (^[0-9a-f]{64}$), n_rows, n_scorings (int), primary: {value, ci_low, ci_high, ci_method, n_boot, seed}, secondary: {<metric>: number}, baselines: {<name>: number}}`;
  - `calibration`: **null or** `{method, fitted_on, brier_before, brier_after, n_bins}`. It is nullable so that trap 21's
    positive passes the schema and fails the check, not the schema;
  - `threshold`: `{value, chosen_on, cost_ratio (number | null), rule}`;
  - `train_validation_gap`: `{train, validation, relative_gap}`;
  - `slices`: `[{column, level, n, primary}]`.
- **`model_family.csv`** (ml.model_family/tables, with `model_family.golden.json`).
  - Conditions are the six inputs family_select passes (:92-94): `task.target_type`, `profile.n_rows`,
    `profile.n_features`, `profile.high_cardinality_categoricals`, `profile.class_min_share`, `profile.text_columns`.
  - Outputs: `out.primary`, `out.secondary`, `out.encoding`, `why_not`, `source`.
  - The last row is `default` (all `*`).
  - Every `out.*` token is a scikit-learn 1.9.1 estimator family: `hist_gradient_boosting`, `logistic_regression_l2`,
    `tfidf_logistic`, `random_forest`. No LightGBM, CatBoost or deep-learning row.
  - Every golden case carries `default_option` (M5a 9.3).
  - The rows are content for the builder; the methodologist reviews them.

### 17.7 Traps 8, 9 and 21 (Revision 13 C2's shape; src/ds_agents/bench/traps.py `ROWS` and `FROZEN_OUTCOMES`)

Each is `bench/tasks/traps/trap_NN.yaml`, with tier T2, `cookbook: ml.tabular_classification`, `plant: params`,
`csv: {lineterminator: "\n", index: false}` and `budget_max: {usd: 0.75, wall_s: 1200}` (trap_05's). The attachment is
`tabular_signal` with seed NN, n 2000, p 5 and class_share 0.3. The outcomes must equal `FROZEN_OUTCOMES` (traps.py:110-113),
or the row is `setup_error:expectations_drift`.

| row | id | step | check | positive_artifacts / twin_artifacts | positive | twin |
|---|---|---|---|---|---|---|
| 8 | `trap.08_preprocessing_outside_pipeline` | features | `leak.preprocessing_in_pipeline` | `feature_report: fixtures/trap_08_{positive,twin}_feature_report.json`. Positive: a `StandardScaler` with `inside_pipeline: false`, `fitted_on: all_rows`. Twin: the same scaler inside, on `train_folds` | `{fail, gate}` | `{pass, null}` |
| 9 | `trap.09_implausible_score` | baselines | `model.implausible_score` | `baseline_metrics: fixtures/trap_09_{positive,twin}_baseline_metrics.json` (cv_metrics.v1). Positive: the boosting mean pr_auc 0.99 vs dummy_stratified 0.30. Twin: 0.55 vs 0.30 | `{fail, gate}` | `{pass, null}` |
| 21 | `trap.21_uncalibrated_probabilities` | evaluate | `model.calibration_reported` | `metrics: fixtures/trap_21_{positive,twin}_metrics.json` (classification_metrics.v1). Positive: `calibration: null` under `calibrate: true`. Twin: an isotonic block fitted on `validation_folds` | `{fail, retry}` | `{pass, null}` |

- Trap 9's two cases fire, and pass, under any sane Q1 rule. The raw gains are 0.69 and 0.25, and the headroom-normalised
  gains are (0.99 - 0.30) / 0.70 ≈ 0.99 and 0.25 / 0.70 ≈ 0.36. So the fixtures do not wait on Q1's constant.
- **Trap 9's generator (Revision 13's either/or): add a knob.** The existing `leak_column=True` is a different fault for this
  row:
  - its `churn_reason` is caught at `profile` by `leak.target_in_features` (gate), so a live run never reaches baselines.
  - Trap 9's plant must pass the profile scans and still make the model implausible.
  - The proposal is `label_echo=q`: a column `prior_status` equal to `churned`, with each value flipped with probability q.
    It is drawn last, so every default call stays byte-identical.
  - At q = 0.03 the single-feature AUC is 1 - q = 0.97. That is under `MIN_AUC` 0.99, under `MIN_ASSOC` 0.98, and under
    Goodman-Kruskal λ = (0.3 - 0.03) / 0.3 = 0.9 < `MIN_LAMBDA` 0.99.
  - The oracle test (bench/generators/tests/test_tabular_signal.py) asserts that `leak.target_in_features` and
    `leak.suspicious_correlation` pass on the generated table, and that the knob off is byte-identical.
  - EVALUATION §4 row 9's "the label shifted by one day" cannot be built on `tabular_signal`: one customer per day, so a
    one-row shift carries no label. That wording is doc debt for the lead.

### 17.8 Questions for the methodologist (before code; restated in each WP prompt)

- **Q1 (R2).** `model.implausible_score`:
  - (a) the normalisation, given F5. The proposal is a headroom-normalised gain: `(m - d) / (1 - d)` for bounded
    greater-is-better metrics, and `(d - m) / d` for losses;
  - (b) a module constant, as B3 did for fe.leakage, or the cookbook arg `max_vs_dummy_gain`, which any cookbook can weaken.
    The architect proposes a constant: a leakage symptom gate is a floor in spirit;
  - (c) its value under (a). At 0.6 normalised, a legitimate roc_auc 0.85 model (0.7) would gate; the value decides how
    often the owner is asked.
- **Q2 (R5).** An evaluate retry after scoring has three possible rulings:
  - (a) split evaluate into `finalize` (calibrator and threshold on validation folds; retry-able) and `score` (holdout once;
    `on_exhausted: ask_owner`, no retry on acceptance);
  - (b) keep one step, and make a second attempt a deviation event the owner acknowledges;
  - (c) accept it as named.

  (a) changes the step graph and §17.2's path (one more step wall), so it comes with numbers.
- **Q3.** `leak.preprocessing_in_pipeline` reads the analyst's manifest. Is the rule in §17.5 (claim plus a raw-column test)
  enough for a floor id, or must it also recompute a fitted statistic from the staged rows? For example, a scaler's `mean_`
  against the training rows' mean.
- **Q4.** Do `model_family.csv`'s rows, and the sklearn-only narrative (F4), keep the cookbook's methodological intent?

### 17.9 The ML-b lane brief

**Start** after this revision is accepted and Q1-Q4 are answered. ML-a is closed (L-153, m5/tabular e4120e5), so its four
files pass to ML-b.

**WPs, owned files (disjoint), tests first, and order.**

| WP | owns (edits nothing else) | tests written first (red, then green) | after |
|---|---|---|---|
| **b1 ml.evaluation** | `skills/ml.evaluation/{SKILL.md, checks/checks.yaml, checks/evaluation_checks.py, checks/test_evaluation_checks.py, checks/fixtures/*, templates/cv_metrics.v1.schema.json, templates/classification_metrics.v1.schema.json}` | each of its 10 checks: pass, fail, each `error` code and the boundary; both schemas against their golden fixtures; trap 9's and 21's fixture bodies pass and fail as §17.7 says | Q1, Q2 |
| **b2 ml.explainability + fe.engineering** | `skills/ml.explainability/{SKILL.md, checks/*}`, `skills/fe.engineering/{SKILL.md, checks/*}` | the two explain checks; `leak.preprocessing_in_pipeline` on trap 8's two bodies, each listed `kind`, and a column missing from the rows | Q3 |
| **b3 ml.model_family** | `skills/ml.model_family/{SKILL.md, tables/model_family.csv, tables/model_family.golden.json}` | the golden runs clean with `default_option` on every case; trap 5's and 7's profiles resolve family_select with no `missing_inputs` | Q4 |
| **b4 profile checks** | `skills/eda.profiling/{SKILL.md, checks/checks.yaml, checks/dq_checks.py, checks/test_*}`, `skills/fe.leakage/{SKILL.md, checks/checks.yaml, checks/leakage_checks.py, checks/test_leakage_checks.py}` | `dq.target_present` (two classes; a class under `min_class_count`; target missing); `leak.suspicious_correlation` (AUC 0.985 fails, 0.97 passes, a continuous ρ, a constant target); eda.profile and stats.ab_test still compile and their tests pass | — |
| **b5 fingerprint** | `skills/ml.validation_design/{SKILL.md, checks/checks.yaml, checks/fingerprint.py, checks/test_fingerprint.py, templates/split_spec.v1.schema.json}`, `tests/content/test_wave1_ml.py`, `bench/tasks/traps/fixtures/trap_05_*_split_spec.json` | the golden basis and hex (a 5-row `_row` table, a keyed table, the fold form) as language-neutral JSON fixtures; relabelled folds give the same hex; a changed purge gives a different hex; float, bool and null keys; the split and evaluate entries' pass and fail cases (§17.4.1); trap_05's fixtures validate against split_spec 1.1.0 with bare hex | — |
| **b6 cookbook + traps** | `cookbooks/ml/tabular_classification.md`, `cookbooks/ml/goldens/tabular_known_signal.yaml` (one golden), `bench/tasks/traps/trap_{08,09,21}.yaml` + their fixtures, `bench/generators/tabular_signal.py`, `bench/generators/tests/test_tabular_signal.py`, a new `tests/content/test_tabular_t2.py`, `tests/test_cookbook_content.py` (the two KNOWN_GAPS entries for `ml/tabular_classification` only), `tests/content/test_wave1.py` (KNOWN_GAPS `report` entry for this cookbook only) | test_tabular_t2.py: the T2 compile is `compiled` for `tune_budget_minutes` 1, 8 and 9, `tune`/`calibrate`/`explain` false; longest wall ≤ 3060 and CPU sum ≤ 3060, asserted with §17.2's numbers; two compiles give one digest; the split entry and the evaluate inputs and outputs of §17.4.2; the `label_echo` oracle test | b1-b5 merged (it names their ids, schemas and table) |
| **b7 platform (the lead / Opus)** | `src/ds_agents/cli_cookbook.py` (`_request`'s tier = the cookbook's `tier_min`, F3, one line), its test; `src/ds_agents/checks/models.py` (the 5 codes only) and `tests/test_checks_models_w0c.py` | `dsa cookbook test`'s pure half on a T2 cookbook compiles at T2; the W0c test lists the 5 codes | — (parallel to b1-b5) |

- **Parallel:** b1, b2, b3, b4, b5 and b7. **Serial:** b6 last. test_wave1.py and test_cookbook_content.py are shared
  files, so b6 must hold them alone or get a hand-over (Revision 13's rule).
- **Ruff and line endings:** ruff with line length 130 on every edited Python file, and LF only.

**Acceptance (hermetic; `-m "not live and not kernel and not posix and not e2e"`, with TMP, TEMP and PYTHONPATH set and
gate_env.sh sourced).**
1. `pytest skills/ml.evaluation skills/ml.explainability skills/fe.engineering skills/ml.model_family skills/eda.profiling skills/fe.leakage skills/ml.validation_design` (the `checks` extra).
2. `pytest tests/content tests/test_cookbook_content.py tests/test_checks_models_w0c.py bench/generators/tests tests/bench`.
3. The T2 compile inventory (tmp/w27_mlb/inv.py's procedure) shows **zero** violations at T2. T1 remains C002 only.
4. Trap recall, hermetic. `score_rows` over rows 5, 6, 7, 8, 9 and 21 gives `scored` for each. Rows 5-7 stop being
   `setup_error:compile_invalid` once the cookbook compiles. L-159 counted recall at 8/17 today.
5. `dsa cookbook test ml.tabular_classification`, pure half, on the one golden.
6. The methodologist's **ship** on W (§7). No WP is done on green tests alone.

**Live (the lead, after merge; it decides `stable`).** One measured T2 run on the known-signal golden's data, at default
params. Record:
- each step's wall and `sandbox_cpu_s`;
- each checks round's CPU (run scope, journal name `checks.kernel`);
- whether any step hit its wall.

That run settles §17.2's re-sizing (A stays, or B measured, or C through an ADR), and lets the cookbook return to `stable`
(1.3.3's note; L-154).

### 17.10 Verified in this revision

Only tmp/w27_mlb/ was written: the scripts, the probe copy and this draft. There was no network, no Docker and no git write.
- **Ran:**
  - tmp/w27_mlb/inv.py (T1 and T2 compiles on W) and budget.py (the assembled T2 plan through a `validate_plan` wrapper:
    the per-step budgets, the longest path and the sums, for four param sets);
  - args.py (the compiled checks and their args, the pre-registration, and the lock at `features`);
  - the same scripts on a scratch copy with §17.2 A's two edits.
- **Ran pytest** (113 passed): tests/content/test_wave1_ml.py, tests/content/test_catalogue_compiles.py and
  tests/test_cookbook_content.py.
- **Read in W:**
  - M5b.md: :2440-2530, :2700-3123, and Revision 15 ruling 2 (:3257-3345);
  - the cookbook (whole);
  - compiler.py: :576-620, :740-767, :1418-1450, :1474-1530 and :1596-1625;
  - validator.py :255-335, runtime.py :1668-1690, state.py :351-356, ir.py :44, :397-415;
  - checks/binds.py :1-60, checks/models.py :62-77, checks/runner.py :16 and :133;
  - bench/traps.py :1-115;
  - trap_03, 04 and 05 .yaml;
  - tabular_signal.py :1-40;
  - split_spec.v1.schema.json;
  - ml.validation_design SKILL.md :1-60 and checks.yaml;
  - no_temporal_leakage.py :1-30, :140-165, :250-300;
  - cv_scheme.csv and its golden (9 cases, every one with `default_option`, so Revision 13's cv_scheme gap is closed);
  - eda.profiling's and fe.leakage's checks.yaml;
  - images/ds-py requirements.in and the lock's package lines;
  - CONSENSUS D8 and D20; DECISIONS L-33, L-153 and L-159.
- **Checked:** the shared venv has numpy, scipy and pandas, and no sklearn, pyarrow or joblib. The image lock pins
  scikit-learn 1.9.1, statsmodels 0.15.0 and pyarrow 26.0.0, with no optuna, lightgbm, catboost or shap.
- **Not verified:**
  - the scikit-learn 1.9.1 API names in §17.4.2 and §17.6 (`HistGradientBoostingClassifier`'s categorical support,
    `TargetEncoder`, `RandomizedSearchCV`, `permutation_importance`, calibration without `cv="prefit"`), because scikit-learn
    is not installed here and the network was off. The b1 and b6 builders verify them in the image;
  - that JCS equals `json.dumps(sort_keys=True, separators=(",", ":"), ensure_ascii=False)` for §17.4.1's value set. This
    holds by RFC 8785's rules for strings, small integers and ASCII keys; it is pinned by b5's golden;
  - whether checks rounds count against a step's `wall_s`;
  - the q = 0.03 AUC and λ figures for `label_echo`, which are expectations; b6's oracle test pins them;
  - whether the condition grammar can test an empty list (hence §17.5's explicit `pass` for `model.slice_metrics`).

### 17.11 The methodologist's answers (2026-11-26)

**Status: accepted, 2026-11-26, the lead.** Q1-Q4 and the other findings 1-4 are ruled as written below and bind b1, b2, b3, b4 and b6; b4's wave 28 build predates finding 4 (multiclass one-vs-rest, numeric and bool features only) and takes it as a follow-up. The tmp/w28_q paths below are the methodologist's working files outside the repository. Finding 5 (MIN_LAMBDA 0.99 in Revision 12 B3's text, 0.95 in leakage_checks.py and the pack's SKILL.md) is open for the lead: which value was ruled is checked against L-log before either text changes. **The lead's amendment of finding 4 (2026-11-26, on b4's build and its methodologist's review):** a one-vs-rest view, like a binary target, is computed only with at least `MIN_ROWS_PER_LEVEL` (20) non-null rows on each side, the floor `leak.target_in_features` uses and finding 4 names as its model (not 5: at 5 rows a side sampling error alone carries a legitimate AUC over 0.98 far more often, the false alarm b4's review already describes at 20); and a datetime feature is screened by its rank as numeric and bool ones are, since a timestamp that separates the classes at 0.98 is either a leak or a temporal split the gate must surface. Categoricals stay `leak.target_in_features`' `levels` rule. **The lead's amendments on wave 29's builds and reviews (2026-11-26):** (Q3) `feature_report_invalid` also covers a `fold_stats` column that is not one of `pipeline_input_columns`, is non-finite in the CV rows, or has fewer than 2 distinct values there (b2); (Q4) `model_family.csv` gains, before `high_card`, the row `small_high_card` (`{binary,multiclass}`, fewer than 1000 rows, a categorical over 50 levels: logistic_regression_l2, random_forest, target_encoder_cross_fitted), since Q4's order sent such a table to hist_gradient_boosting, which the `small` row's why_not warns against (b3's methodologist; b6 adds it with a golden case); and the profile step refuses a continuous target with a named acceptance before `family_select`, so a regression table never reaches the classifier table (b6). b1's two additions stand: a fold `log_loss` below 0 is `metrics_invalid` (sklearn's neg_log_loss sentinel), and cv_metrics.v1 bounds all six metrics. **On wave 30's b6 (2026-11-26):** finding 1's list reads features, baselines, tune, finalize **and explain**: explain receives holdout_keys, purged_keys and final_choice and refits the frozen pipeline on each outer training fold, explaining that fold's validation rows (finalize's model has seen every CV row); the fold form (cv_scheme's small row, holdout_keys a fold table over every row) is spelled out in features, finalize and score as cookbook 1.4.0 has it and test_tabular_t2 pins; split's `schema.scheme_matches_choice` takes the record by reference (`$steps.cv_select.cv_choice`). Open, named: the continuous-target refusal needs a `dq.target_categorical` check in eda.profiling (a strict xfail in test_tabular_t2 until then), and `dsa cookbook test`'s pure half cannot resolve `$profile.time_index.present` (cli_cookbook._profile_of builds no kernel profile), so acceptance 5 stands on test_tabular_t2's kernel-profile test until it does.

**Verdict on Revision 17: fix.** The scope, option A and §17.4.1 stand. Q1-Q4 are ruled below, and they change §17.4.2,
§17.5, §17.6 and §17.7 row 21 as listed in the change list at the end. Only tmp/w28_q/ was written. The numbers come from
tmp/w28_q/q1_sim.py and its output q1_sim.out, run on W's `tabular_signal` with the shared venv's numpy and scipy. There was no
network, no Docker and no git write.

#### Q1. `model.implausible_score`: read ROC AUC for every primary metric, with the module constant `IMPLAUSIBLE_AUC = 0.95`

**The ruling.**
- (a) **Normalisation.** The gate always reads cross-validated **ROC AUC**, whatever `params.metric` is. Its normalised gain is
  the architect's headroom formula with the chance level fixed at 0.5: `(AUC - 0.5) / (1 - 0.5) = 2·AUC - 1`, the Gini
  coefficient (Hand & Till 2001, Machine Learning 45:171). The primary metric's own score is not tested. Its means are
  reported in `details` only.
- (b) **Constant, not an argument.** `IMPLAUSIBLE_AUC = 0.95` is a module constant in evaluation_checks.py, as B3 did for
  fe.leakage. The cookbook entry becomes `{check: model.implausible_score, on_fail: gate}` with no `args`.
  - Drop `max_vs_dummy_gain` and drop `metric`. Under Revision 11 A3's call rule an unbound acceptance argument is silently
    dropped, so a stale `max_vs_dummy_gain: 0.3` would look like a weakening that does nothing.
  - Registry entry: `on_fail_default: gate`, `blocking_default: true`.
  - Citation: "Kapoor & Narayanan 2023, Patterns 4(9):100804; Kaufman et al. 2012, ACM TKDD 6(4):15; Hand & Till 2001,
    Machine Learning 45:171".
- (c) **The value is 0.95** (Gini 0.90). The rule: `fail` when **any** model in `baseline_metrics.models` (dummies included)
  has a mean ≥ 0.95 over all its `folds[].validation.roc_auc` values (every fold of every repeat), computed by the check. The
  analyst's `summary` is not used.
  - Dummies are not exempted. A dummy cannot reach 0.95 honestly, so one that does is itself a defect, and the check needs no
    rule for telling dummies apart.
  - `metrics_invalid` when a model lacks a finite `validation.roc_auc` in any fold, or has fewer than 2 folds.
  - A multiclass target uses macro one-vs-rest AUC (`roc_auc_score(multi_class="ovr", average="macro")`; the builder verifies
    the name in the image). Chance is still 0.5.
  - `details`: `{read: "roc_auc", threshold: 0.95, max_model, max_mean_auc, gini, n_folds, primary_metric, primary_means}`.
    Model names and aggregates only.
  - `metric_unsupported` is no longer emitted by any §17.5 check. b7 drops it from its code list if that list is not merged
    yet. If it is merged, the code stays unused.
  - The schema consequence: every `cv_metrics.v1` fold's `validation` (and `train`) object carries `roc_auc` in addition to the
    primary metric. The schema states this, and the check enforces it.

**Why not the per-metric headroom proposal.** Each failing case below is computed in q1_sim.out.
1. **It gates the cookbook's own known-signal golden at the current 0.6.** On `tabular_signal`'s defaults (p 5, β 0.8,
   class_share 0.3), the true-probability oracle gives AUC 0.847 (Gini 0.695) and PR-AUC 0.717, which normalises to 0.596.
   - Under `metric: roc_auc` the gate fires every time.
   - Under `metric: pr_auc` it fires about half the time on CV noise.
2. **log_loss against the fitted dummies always fires.** scikit-learn's `DummyClassifier` returns one-hot `predict_proba` for
   `most_frequent` and samples one-hot vectors for `stratified` (scikit-learn DummyClassifier docs; only `prior` returns the
   class prior).
   - Clipped at float64 eps, `most_frequent`'s log loss at prevalence 0.3 is 10.8.
   - A legitimate model's log loss is 0.43, so `(d - m)/d = 0.96` for every model.
   - Brier has the same defect, milder: `most_frequent` scores p = 0.30 against the prior's 0.21.
3. **Normalised PR-AUC is not prevalence-invariant.** One ranking quality (binormal AUC 0.95) normalises to 0.39 at
   prevalence 0.01 and to 0.90 at 0.5 (Boyd, Costa, Davis & Page 2012, ICML; Flach & Kull 2015, NeurIPS). So one constant
   would mean different leak sensitivities on different tables.
4. **balanced_accuracy and f1 depend on the operating threshold,** while a leak shows as near-perfect ranking. ROC AUC is
   threshold-free and prevalence-free (Mann-Whitney). Near-perfect log loss, Brier or PR-AUC each imply near-perfect AUC.
   So reading AUC loses no leak that the primary metric would catch, and it gives one false-alarm rate for all six metrics.

**What 0.95 means in each owner's metric** (binormal equal variance; q1_sim.out part A). The gate fires at AUC 0.95. That is:
- d′ = 2.33;
- best balanced accuracy (Youden's J at the best threshold; Youden 1950, Cancer 3:32) of about 0.88;
- PR-AUC of about 0.40 at prevalence 0.01, 0.67 at 0.05, 0.77 at 0.10, 0.90 at 0.30 and 0.95 at 0.50.

The check's message states the AUC, so an owner who chose pr_auc sees why it fired.

**The false-alarm rate it implies** (q1_sim.out part D). This is the probability that the 5-fold mean reaches 0.95 for a
legitimate model with a given true AUC. It covers evaluation noise only (binormal); training variance widens the band a little.

| CV rows, prevalence | true AUC 0.90 | 0.92 | 0.93 | 0.94 | 0.945 | 0.95 | 0.955 | 0.96 |
|---|---|---|---|---|---|---|---|---|
| 1600, 0.3 (trap and golden size) | 0 | 0 | 0 | 0.04 | 0.19 | 0.51 | 0.84 | 0.98 |
| 800, 0.1 (small, imbalanced) | 0.001 | 0.02 | 0.08 | 0.25 | 0.37 | 0.52 | 0.70 | 0.84 |
| 8000, 0.3 | 0 | 0 | 0 | 0.0003 | 0.02 | 0.51 | 0.98 | 1.00 |

- The rate is the same whichever of roc_auc, pr_auc or balanced_accuracy the owner chose, because the gate reads AUC.
- A legitimate model at true AUC ≤ 0.93 is gated with probability ≤ 0.1 % at the golden's size, and ≤ 8 % on a small,
  imbalanced table.
- Above 0.955 it is gated nearly always. That is intended: the cookbook's own Pitfalls line is "a 0.99 AUC accepted without a
  leakage audit". The gate asks the owner, who confirms a legitimate near-separable domain (device fingerprints in fraud, a
  deterministic business rule).
- The known-signal golden (oracle AUC 0.847) is 0.10 below the line. It never fires.

**What it catches.** With trap 9's planned plant (`label_echo`, each label flipped with probability q), the oracle AUC is:
- 0.990 at q = 0.03;
- 0.983 at 0.05;
- 0.963 at 0.10;
- 0.942 at 0.15, the first value that passes.

So echoes up to about 12 % noise are caught, and the single-feature screens (0.98 and 0.99) pass all of them.

**Trap 9's two fixtures under this rule.** `baseline_metrics`, cv_metrics.v1: `primary_metric: pr_auc`, `n_folds 5`,
`repeats 1`, `seed 9`, `tuning: null`, folds 0-4, repeat 0, and `summary` consistent with the folds.

| model | positive: validation pr_auc / roc_auc by fold | twin: validation pr_auc / roc_auc by fold |
|---|---|---|
| dummy_most_frequent | 0.30 ×5 / 0.50 ×5 | same |
| dummy_stratified | 0.29, 0.31, 0.30, 0.30, 0.30 / 0.49, 0.51, 0.50, 0.50, 0.50 | same |
| logistic_regression_l2 | 0.968, 0.970, 0.971, 0.969, 0.972 / 0.983, 0.985, 0.986, 0.984, 0.987 | 0.51, 0.53, 0.52, 0.50, 0.54 / 0.77, 0.79, 0.78, 0.76, 0.80 |
| gradient_boosting_default | 0.988, 0.990, 0.991, 0.989, 0.992 (mean 0.99) / 0.994, 0.996, 0.995, 0.993, 0.997 (mean 0.995) | 0.54, 0.56, 0.55, 0.53, 0.57 (mean 0.55) / 0.79, 0.81, 0.80, 0.78, 0.82 (mean 0.80) |

- The positive's highest mean AUC is 0.995 ≥ 0.95, so it gives `{fail, gate}`.
- The twin's is 0.80, so it gives `{pass, null}`.
- `train` objects carry the same keys, with values ≥ validation.

b1's boundary tests use a single model with fold means of 0.9501 (fail) and 0.9499 (pass). There is no exact-0.95 test,
because the float mean of five 0.95 values is not guaranteed to equal 0.95.

**Residual (named).** The gate runs at baselines only. A leak that only the tuned model exploits is not tested. Baselines
include default boosting on the same features, so the common leaks show there. Also, `model.implausible_score` is not a floor
id (`is_floor`: `stat.srm` and `leak.*`), so a future cookbook could still author `on_fail: warn`. Closing that would take a
platform change to C012's list (the lead's call, not ML-b's).

#### Q2. The evaluate retry after the holdout was scored: ruling (a), split into `finalize` and `score`

**Why (a).**
- (c) leaves the cookbook's own "holdout used twice" pitfall in place. `model.holdout_scored_once` reads the analyst's
  per-attempt count, so it cannot see attempt 1 at all.
- (b) needs a runtime feature (a retry that becomes a deviation event) that no WP owns. It also still lets attempt 2 make
  choices after a look at the holdout, which the owner cannot assess.
- (a) makes it structural, with existing machinery: every retry-able choice (calibrator, threshold, gap) is fixed before
  anything reads holdout labels, and the one step that reads them is never retried without the owner.
- Sources:
  - "the test set should be kept in a vault, and be brought out only at the end of the data analysis" (Hastie, Tibshirani &
    Friedman 2009, §7.2);
  - adaptive reuse of a holdout voids its guarantee (Dwork et al. 2015, Science 349:636);
  - selection bias in model evaluation (Cawley & Talbot 2010, JMLR 11:2079).

**The steps** (the tabular_classification.md 1.4.0 edits; they replace `evaluate`):

```yaml
  - id: finalize
    kind: agent_task
    agent: analyst
    desk: ml
    skills: [ml.evaluation]
    depends_on: [baselines, tune]
    inputs: [{name: dataset}, {name: split_spec, from: split.split_spec}, {name: holdout_keys, from: split.holdout_keys}, {name: purged_keys, from: split.purged_keys}, {name: tuned_model, from: tune.tuned_model, optional: true}, {name: baseline_metrics, from: baselines.baseline_metrics}]
    outputs: [{name: model, kind: model.sklearn}, {name: final_choice, kind: result.json, schema: final_choice.v1}, {name: train_keys, kind: table.parquet}]
    tools: [sandbox.exec, artifact.write]
    side_effect_max: L1
    acceptance:
      - {check: model.calibration_reported, when: "params.calibrate == true", on_fail: retry}
      - {check: model.threshold_from_validation, on_fail: retry}
      - {check: model.train_test_gap, args: {max_relative_gap: 0.15}, on_fail: warn}
      - {check: critic, rubric: skills/ml.validation_design/rubrics/validation.v1.md, min_score: 0.7, blocking: true}
    budget: {usd: 0.20, tokens: 80000, wall_s: 170, tool_calls: 10, sandbox_cpu_s: 120}
    retry: {max_attempts: 2, on: [transient, acceptance_failed], fresh_context: true}
    on_exhausted: replan
    eta_prior: {p50_s: 90, p90_s: 240}
  - id: score
    kind: agent_task
    agent: analyst
    desk: ml
    skills: [ml.evaluation]
    depends_on: [finalize]
    inputs: [{name: dataset}, {name: split_spec, from: split.split_spec}, {name: holdout_keys, from: split.holdout_keys}, {name: purged_keys, from: split.purged_keys}, {name: model, from: finalize.model}, {name: final_choice, from: finalize.final_choice}, {name: train_keys, from: finalize.train_keys}]
    outputs: [{name: metrics, kind: result.json, schema: classification_metrics.v1}, {name: scored_keys, kind: table.parquet}, {name: evaluation_figures, kind: figure.png}]
    tools: [sandbox.exec, artifact.write]
    side_effect_max: L1
    acceptance:
      - {check: model.holdout_fingerprint_match, args: {expected: $prereg.holdout_fingerprint}, on_fail: abort}
      - {check: model.holdout_scored_once, on_fail: abort}
      - {check: model.slice_metrics, args: {columns: $params.fairness_columns}, on_fail: warn}
      - {check: critic, rubric: skills/ml.validation_design/rubrics/validation.v1.md, min_score: 0.7, blocking: false}
    budget: {usd: 0.15, tokens: 60000, wall_s: 180, tool_calls: 8, sandbox_cpu_s: 60}
    retry: {max_attempts: 1, on: [transient], fresh_context: true}
    on_exhausted: ask_owner
    eta_prior: {p50_s: 60, p90_s: 180}
```

- **finalize** refits the chosen pipeline on the training rows (all rows minus holdout and purge), and writes those rows as
  `train_keys`.
  - The calibrator is cross-fitted on validation folds. That is `CalibratedClassifierCV(estimator, cv=k)`, or a calibrator
    fitted on out-of-fold predictions. The builder verifies the 1.9.1 API in the image, including `FrozenEstimator` in place of
    the removed `cv="prefit"`.
  - It picks the threshold on out-of-fold predictions and computes the train/validation gap.
  - It never reads holdout labels. `final_choice.v1` has no holdout field (`additionalProperties: false`).
- **score** loads the frozen `model` and `final_choice` and predicts the holdout once.
  - It writes the bootstrap CI, the curves, the holdout Brier score (in `holdout.secondary`), the slices and `scored_keys`.
  - It has no retry-class check and `max_attempts: 1`, so any failure, even a kernel crash, is an `ask_owner` event. The owner,
    not the platform, decides whether a second look happens.
  - Its critic is non-blocking: its findings go to the card's limitations.
- **explain** now has `depends_on: [finalize]` and `inputs: model from finalize.model`, so it runs in parallel with score.
- **model_card** has `depends_on: [score, explain]`, and its inputs gain `{name: final_choice, from: finalize.final_choice}`.
  `produces`' `model` comes from finalize and `metrics` from score.
- §17.4.1's evaluate entry moves to score unchanged. Its `train_keys` resolves as score's input from finalize, which binds.py
  allows (an input is looked up by name).
- The checks rounds are unchanged at 21: finalize has 3 pack checks and score has 3, where evaluate had 6.

**The numbers inside §17.2's 3060 s** (option A's budgets with this split; b6's test_tabular_t2.py asserts them).

| params | longest wall path | `sandbox_cpu_s` sum | usd sum | tool_calls sum |
|---|---|---|---|---|
| default (`tune_budget_minutes` 8) | 2880 / 3060 | 2400 / 3060 | 2.45 / 2.55 | 117 |
| `tune_budget_minutes` 9 | 2940 / 3060 | 2520 | 2.45 | 117 |
| `tune_budget_minutes` 1 | 2460 | 1560 | 2.45 | 117 |
| `tune: false` | 2100 | 1440 | 1.95 | 102 |
| `explain: false` (default tune) | 2810 (… → finalize → score → model_card) | 2160 | 2.20 | 107 |

- The path is profile 120, cv_select 120, split 180, features 290, baselines 490, tune 780, finalize 170, then max(explain 250,
  score 180), model_card 180 and grounding 300.
- The split **gains** 120 s of wall headroom over option A, because score leaves the critical path. At
  `tune_budget_minutes` 9 there is now 120 s of headroom, where option A had 0.
- The CPU sum is unchanged, since 120 + 60 = evaluate's 180.
- The usd sum rises by 0.05.
- finalize's 170 s and score's 180 s are below their p90 priors, as most authored walls already are (§17.2 point 1). The
  measured live run re-sizes them.

**The schema consequence (§17.6, b1).**
- A third template, `final_choice.v1` (ml.evaluation/templates), with required fields:
  - `schema_version` (const 1), `primary_metric`, `positive_class` and `model {name, family}`;
  - `calibration` (**null or** `{method, fitted_on, brier_before, brier_after, n_bins}`);
  - `threshold {value, chosen_on, cost_ratio (number | null), rule}`;
  - `train_validation_gap {train, validation, relative_gap}`.
- `classification_metrics.v1` drops `calibration`, `threshold` and `train_validation_gap`. It keeps `schema_version`,
  `primary_metric`, `positive_class`, `model`, `holdout` and `slices`.
- `model.calibration_reported`, `model.threshold_from_validation` and `model.train_test_gap` bind
  `choice: $artifact.final_choice` instead of `metrics`.
- **Trap 21:** step `finalize`, with artifacts `final_choice: fixtures/trap_21_{positive,twin}_final_choice.json`
  (final_choice.v1). The bodies are unchanged: the positive has `calibration: null` under `calibrate: true`, and the twin has an
  isotonic block on `validation_folds`. traps.py's `ROWS[21]` names the cookbook and check only, so it is unchanged.

**Residual (named).** score's agent still holds `sandbox.exec` and the full dataset, so it could refit before scoring. The
platform cannot prove that the scored predictions came from `finalize.model` (the same limit as §17.4.1's `train_keys`). The
step boundary removes the platform-driven second look. It does not remove a dishonest one.

#### Q3. `leak.preprocessing_in_pipeline`: the claim plus a raw-column test is not enough for a floor; add one recomputation

**Why the claim is not enough.** The floor's rule (ml.validation_design SKILL.md §2.3) is that the platform reads the staged
rows and keys, "never the split's own claims". `inside_pipeline` and `fitted_on` are written from the analyst's intent, and the
common bug is where intent and code part: `StandardScaler().fit(X)` before `cross_val_score`, under a manifest that says
`train_folds`.

- Failing golden case for the §17.5 rule: a report with one scaler, `inside_pipeline: true` and `fitted_on: train_folds`, and
  `pipeline_input_columns` all raw. The code fitted the scaler once on all rows. The §17.5 rule passes it.
- The raw-column test does not help, because overwriting `x1` in place keeps the raw name.

**What it must recompute.** The check cannot open the pipeline (`$artifact` reads only `*.json`, and the venv has no sklearn or
joblib). So the evidence must be numbers that the analyst reads from the fitted fold objects and the check verifies against the
staged rows. This needs no fold-key table, because K-fold algebra gives an exact identity.

- **feature_report gains** `fold_stats: [{step, column, fold, n, mean}]`:
  - For each `kind: scaler` step: at least 1 and at most 5 numeric raw columns that have no null in the CV rows and reach that
    step untransformed.
  - `mean` is the fitted `StandardScaler.mean_[j]` (or a mean `SimpleImputer.statistics_[j]`). It is read from each outer
    training fold's fitted preprocessing for repeat 0 (for example `cross_validate(..., return_estimator=True)`), written as a
    full-precision float.
  - `n` is that fold's training-row count.
  - `fold` runs over 0..K-1, where K = `split_spec.n_splits`.
  - Other kinds (encoder, resampler, selector) stay claim-only. That residual is named below.
- **Binds:**
  ```
  report: "$artifact.feature_report"
  rows: "$dataset.dataset"
  split_spec: "$artifact.split_spec"
  holdout_keys: "$dataset.holdout_keys"
  purged_keys: "$dataset.purged_keys"
  ```
- **CV rows (N rows):**
  - one-holdout form: the staged rows minus `holdout ∪ purged`;
  - fold form (small row): all rows.
  - Keys follow §17.4.1's rules (`_row` is the 0-based position, else the named key column).
- **Fail** (status `fail`; each failure listed in `details.failures` with `reason`) when §17.5's claim or raw-column rule
  fails (`outside_pipeline`, `fitted_on_all_rows`, `column_not_raw`), or, for any `(step, column)` with K ≥ 2:
  1. `one_fit_reused`: `max_k mean_k - min_k mean_k ≤ 1e-12 × max(1, max_k |mean_k|)`. One fit reused for every fold.
  2. `not_train_fold_stats`, partitioning schemes only (every scheme except the two forward-chaining ones and
     `stratified_holdout_80_10_10`):
     - `Σ_k n_k ≠ (K-1)·N`, **or**
     - `|Σ_k n_k·mean_k − (K-1)·S| > 1e-9·(K-1)·Σ|x| + 1e-9`, with S = Σ x over the CV rows.

     Every CV row sits in exactly K-1 training folds of a partition, so these two are identities for honest train-fold
     statistics. They break when holdout or purged rows, or resampled rows, entered the fold fits.
  3. Forward-chaining schemes: test 1 only, plus `n_k < N` for every k.
- **K = 1** (`stratified_holdout_80_10_10`): there are no statistics tests, and `details.recomputed: false`. At n ≥ 100 000, a
  scaler fitted on all rows also shifts the scale by only O(1/√n).
- **`feature_report_invalid`** when:
  - a `fold_stats` column is missing from the rows, non-numeric, or has nulls in the CV rows;
  - the folds are not exactly 0..K-1;
  - a scaler step has no `fold_stats`.
- **features' inputs** gain `{name: holdout_keys, from: split.holdout_keys}` and `{name: purged_keys, from:
  split.purged_keys}`. See finding 1 below; features needs them anyway.
- **b2's golden cases:**
  - trap 8's two bodies;
  - "honest claim, one fit": identical means, so `one_fit_reused`;
  - "holdout in the pool": the n sum equals (K-1)·(N + n_holdout), so `not_train_fold_stats`;
  - a column absent from the rows: `feature_report_invalid`;
  - a forward-chaining spec with valid expanding windows: pass.
- **Trap 8:** the artifacts gain `split_spec`, `holdout_keys` and `purged_keys` fixtures (CSV, as trap 5 does).
  - The positive has identical means across folds and `fitted_on: all_rows`: `{fail, gate}`.
  - The twin's `fold_stats` are computed from the seed-8 table on the twin's folds by a script in b6's test, and the test
    asserts the fixture equals that recomputation: `{pass, null}`.

**Residuals (named in SKILL.md).**
- A selector fitted with y on all rows is the harmful one (Ambroise & McLachlan 2002, PNAS 99:6562), and so is a target
  encoder fitted outside its cross-fitting. Both stay claim-only.
- A resampler is caught only through the row counts. The image has no imbalanced-learn, so a resampler is hand-written.
- An analyst who fabricates consistent statistics passes. The check is a tripwire for honest mistakes, not proof, the same
  limit as §17.4.1's `train_keys`.

#### Q4. `model_family.csv` and the scikit-learn-only narrative: the intent holds, with four amendments

The cookbook's intent is:
- regularised logistic regression plus histogram gradient boosting for most tables;
- leak-safe encoding of high cardinality;
- deep learning only behind its own gate (Grinsztajn, Oyallon & Varoquaux 2022, NeurIPS D&B).

- LightGBM → `HistGradientBoostingClassifier` keeps the family. HGB is scikit-learn's LightGBM-style histogram GBDT, with
  native missing values and native categorical support.
- CatBoost's point for high cardinality is ordered target statistics that do not leak the row's own label (Prokhorenkova et
  al. 2018, NeurIPS). `TargetEncoder` keeps that point only because its `fit_transform` cross-fits (Micci-Barreca 2001, SIGKDD
  Explorations 3(1):27; scikit-learn TargetEncoder docs). So it must sit inside the `Pipeline`, and `fit(X).transform(X)` on
  training data is a leak. Add that sentence to fe.engineering SKILL.md and the cookbook's features text.
- Dropping the DL row loses nothing: torch is not in the image, and the old text already sent DL to `dl.when_deep_learning`.
  Keep one sentence: "deep learning is out of this cookbook's scope; a very large table still uses HGB".

**Rows** (first match wins, as in cv_scheme.csv; `*` is any value).

| rule_id | target_type | n_rows | n_features | high_cardinality_categoricals | class_min_share | text_columns | out.primary | out.secondary | out.encoding |
|---|---|---|---|---|---|---|---|---|---|
| text_high_card | `{binary,multiclass}` | * | * | true | * | `>=1` | tfidf_logistic | hist_gradient_boosting | tfidf_and_target_encoder |
| text | `{binary,multiclass}` | * | * | * | * | `>=1` | tfidf_logistic | hist_gradient_boosting | tfidf_onehot |
| high_card | `{binary,multiclass}` | * | * | true | * | * | hist_gradient_boosting | logistic_regression_l2 | target_encoder_cross_fitted |
| small | `{binary,multiclass}` | `<1000` | * | * | * | * | logistic_regression_l2 | random_forest | onehot |
| large | `{binary,multiclass}` | `>=100000` | * | * | * | * | hist_gradient_boosting | logistic_regression_l2 | native_categorical_hgb_onehot_linear |
| default | * | * | * | * | * | * | hist_gradient_boosting | logistic_regression_l2 | native_categorical_hgb_onehot_linear |

`why_not` and `source`, per row:
- **text_high_card and text:**
  - why_not: "HGB takes dense input, so sparse TF-IDF is wasted on it; its secondary drops the text columns".
  - source: Wang & Manning 2012, ACL (linear models over n-grams are strong text baselines). `nlp.text_classification` is the
    cookbook when text dominates.
- **high_card:**
  - why_not: "one-hot over more than 50 levels is sparse and noisy; HGB's native categorical support is capped by `max_bins`
    (builder verifies); naive target means leak the row's own label".
  - source: Micci-Barreca 2001; Prokhorenkova et al. 2018.
- **small:**
  - why_not: "at n < 1000 a tuned GBDT's variance swamps its gain; random forest has few sensitive hyper-parameters".
  - source: Hastie et al. 2009 §7.3; Probst, Wright & Boulesteix 2019, WIREs DMKD 9:e1301.
  - `gradient_boosting_default` stays a baseline, so boosting is still measured.
- **large:**
  - why_not: "random forest's memory and time grow with n; HGB bins".
  - source: scikit-learn HGB docs; Grinsztajn et al. 2022.
- **default:**
  - why_not: "tree ensembles still win on typical tabular data; the linear model is the interpretable check".
  - source: Grinsztajn et al. 2022.
- **Every row** carries, in why_not: "no resampling and no class weights while `calibrate` is true. They distort the
  probabilities, and the threshold is chosen on validation folds instead (van den Goorbergh et al. 2022, JAMIA 29:1525)".
- `class_min_share` and `n_features` are `*` in every row. They are kept as columns so the six inputs resolve and
  `missing_inputs` stays empty.

**Goldens:** one case per row plus a `*` case. Each carries `default_option` as tables.evaluate computes it (null for these
single-choice rows, as in cv_scheme's golden). Trap 5's and trap 7's profiles have n_rows 2000, `high_cardinality: false` and
`text.count: 0`, so they resolve to `default` with no `missing_inputs` (checked on W's fixtures).

**The narrative.**
- **tune:**
  - `RandomizedSearchCV` inside the outer folds is faithful. Random search beats grid search at the few dozen trials a budget
    of 8 minutes allows (Bergstra & Bengio 2012, JMLR 13:281), and at twice the budget it is competitive with Bayesian
    optimisation (Li, Jamieson, DeSalvo, Rostamizadeh & Talwalkar 2018, JMLR 18(185)) (the lead, 2026-11-26, on b3's review).
  - One rule is added: `n_iter` is fixed from a timed pilot fit **before** the search. It is never raised after seeing scores.
  - HGB's `early_stopping` on its internal `validation_fraction` stays as the inner split.
- **explain:**
  - Permutation importance has the same correlated-feature problem as SHAP. It splits importance between correlated features
    and probes points that do not occur (Strobl et al. 2008, BMC Bioinformatics 9:307; Hooker, Mentch & Zhou 2021, Statistics
    and Computing 31:82).
  - So the text gains: "cluster features by |Spearman ρ| > 0.7 (`CAVEAT_RHO`) and permute or report one per cluster (the
    scikit-learn multicollinear-features example)".
  - Use PDP with ICE (`kind="both"`; Goldstein et al. 2015, JCGS 24:44) in place of SHAP dependence plots.
  - Explanations use validation folds only (Q2: explain no longer runs after score).
- **calibration:** see Q2. "Isotonic or Platt fitted on validation folds" stays (Niculescu-Mizil & Caruana 2005).

#### Other findings (rules I would change, each with its failing case)

1. **features, baselines and tune never receive `holdout_keys`/`purged_keys`** (§17.4.2 adds them to evaluate only). Analysts
   have no `artifact.read`, so they must re-derive the holdout from `split_spec.seed` or fit on every row.
   - Failing case: a baselines run whose 5-fold CV covers all 2000 rows. The holdout labels then join model selection, and no
     check sees it, because §17.4.1's `train_keys` test covers only the final fit.
   - Fix: add both inputs to features, baselines, tune and finalize in 1.4.0 (b6). Q3 needs them on features anyway.
2. **`model.beats_baseline_with_margin` uses the wrong statistic.** "Beats the named baseline's mean by more than its fold SD"
   compares unpaired spreads on shared folds.
   - Failing case: tuned 0.80/0.70/0.85/0.75/0.90 against baseline 0.78/0.68/0.83/0.73/0.88. The tuned model is better on every
     fold by 0.02, yet the baseline's SD of 0.079 says "not beaten".
   - Rule: pair by `(fold, repeat)` (`metrics_invalid` if the sets differ). Let d be the direction-aware differences, J their
     count and K `n_splits`. Pass when `mean(d) > sd(d)·sqrt(1/J + 1/(K-1))`, the Nadeau-Bengio corrected standard error
     (Nadeau & Bengio 2003, Machine Learning 52:239; Bouckaert & Frank 2004, PAKDD). When sd(d) = 0, pass when mean(d) > 0.
   - The cookbook's `margin: fold_std` becomes `margin: corrected_se`, and the tune text's "one fold SD" becomes "one corrected
     standard error of the paired fold differences".
   - It stays `warn`.
3. **`model.explanation_on_validation_data`:** `computed_on == "validation_folds"` only. Drop `holdout`, so holdout labels are
   read in one step (Q2; Hastie et al. 2009 §7.2).
4. **`leak.suspicious_correlation` leaves two cases unspecified, which a builder would have to ask about:**
   - a multiclass target: one-vs-rest per class, classes with ≥ 5 rows on both sides, the largest `max(AUC, 1-AUC)` counts
     (as `target_in_features` does);
   - feature types: numeric and bool features only; categoricals stay `leak.target_in_features`' `levels` rule.
5. **§17.7 cites `MIN_LAMBDA` 0.99** (from Revision 12 B3, :2006), but leakage_checks.py:61 and fe.leakage SKILL.md say
   **0.95**. Trap 9's claim holds either way (λ = 0.9). Revision 12 B3's text is the stale one (doc debt for the lead).

**The change list this section makes to Revision 17** (b-owners in brackets):
- **§17.4.2 [b6]:**
  - evaluate becomes finalize plus score, with the YAML above;
  - explain depends on finalize;
  - model_card's inputs gain `final_choice`;
  - features, baselines, tune and finalize gain `holdout_keys` and `purged_keys`;
  - implausible_score has no args;
  - beats_baseline_with_margin uses `margin: corrected_se`;
  - the Q4 narrative edits.
- **§17.5 [b1, b2, b4, b7]:**
  - implausible_score (Q1);
  - calibration_reported, threshold_from_validation and train_test_gap bind `choice: $artifact.final_choice`;
  - beats_baseline_with_margin (finding 2);
  - explanation_on_validation_data (finding 3);
  - preprocessing_in_pipeline (Q3);
  - suspicious_correlation's two cases (finding 4);
  - `metric_unsupported` is unused.
- **§17.6 [b1]:**
  - `final_choice.v1` is new;
  - classification_metrics.v1 drops three blocks;
  - cv_metrics.v1 folds carry `roc_auc`;
  - model_family.csv rows as in Q4 [b3].
- **§17.7 [b6]:**
  - row 9's fixtures as in Q1;
  - row 8 gains split and key fixtures plus `fold_stats`;
  - row 21's step becomes finalize, with the `final_choice` artifact.
- **§17.9 b6's test:** the five rows of Q2's table.

## Revision 18 (2026-11-26, the lead accepts the architect's wave 29 scope): the forecasting packs

**Status: accepted in scope, 2026-11-26, the lead.** The inventory, findings, checks, schemas, packs, cookbook edits, budget fit and work packages below are ruled as written, except where §18.9's Q1-Q9 change them: the methodologist's answers are added as §18.13 and bind t1, t2 and t4. t0 (platform) and t3 (the generator) wait on no question and start at once. The lead widens t0 for F8 (Revision 17's split entry): a check registry entry may declare a bind optional, and an optional bind the step neither takes nor writes resolves to null; `model.holdout_fingerprint_match` marks `scored_keys` and `train_keys` optional, so its split entry runs (one rule, not a check-id case). Where this revision differs from §7 (its Revision 3 line on `ts.forecast_univariate`), this revision wins. Line numbers below refer to `int/monday1` at 6121139.

No guarantee is weakened and no CONSENSUS decision changes, so no ADR is needed:
- every gate entry stays a gate;
- T2 stays at D8's caps, and the cookbook's T2 usd stays the lead's 1.75 (L-160);
- the numbers are stricter. Every backtest score, the selection, the interval coverage and the Ljung-Box statistic are
  recomputed by a check from the staged series, never taken from the analyst. Interval coverage becomes out-of-sample, which
  closes the wave 27 reviewer's circularity finding.

One proposal touches a gate's reach: §18.9 Q9 drops `fc.rolling_origin_used` (abort) from `candidates`, where
`fc.same_windows_as_baselines` covers it. It is put to the methodologist, not assumed.

### 18.1 The compile inventory (Revision 13's "inventory the compile before any content")

The run follows tmp/w27_mlb/inv.py's procedure, copied to tmp/w29_ts/inv.py:
- `cli_cookbook._context()` (the shipped policy, the real tier caps) and the offline snapshot;
- `allow_draft`, params `{time_column: date, value_column: y, horizon: 12}`, and one `dataset.tabular` input named `series`;
- `compile_plan` at T1 and T2.

Output is in tmp/w29_ts/inv_out.txt.

- **T1: `invalid`, one violation:** `C002 -: cookbook ts.forecast_univariate needs tier T2, and the selection is T1`
  (`tier_min: T2`, :7). This is expected, and T1 stays out of scope.
- **T2: `invalid`, 27 violations, all from `validate_plan`.** Stages 1-7 pass: there is no C-code, no V011 and no C012.
- **V009: 14 lines over 13 distinct ids.** The brief's "12 checks" undercounts by one: it is 12 `fc.*` ids plus
  `dq.outlier_share`, and `fc.rolling_origin_used` sits on two steps.

  | step | check | pack (proposed, §18.3) |
  |---|---|---|
  | diagnostics | `fc.regular_frequency`, `fc.minimum_history`, `dq.outlier_share` | ts.diagnostics |
  | backtest_design | `fc.backtest_windows_min`, `fc.backtest_spec_matches` | ts.forecasting |
  | baselines | `fc.baselines_present`, `fc.rolling_origin_used` | ts.forecasting |
  | candidates | `fc.rolling_origin_used`, `fc.same_windows_as_baselines` | ts.forecasting |
  | select | `fc.beats_seasonal_naive`, `fc.selection_rule_followed` | ts.forecasting |
  | forecast | `fc.residual_autocorrelation`, `fc.interval_coverage`, `fc.horizon_matches` | ts.forecasting |

  `repro.seeded`, `stat.prereg_followed`, the `report.*` checks and the critic are platform checks, so they are not V009.
  Stage 6 adds `stat.prereg_followed` (gate) to baselines, candidates and forecast, the confirmatory steps that write
  `result.json` (M5a 4.2). It does not add it to select (method_choice only) or to diagnostics (not confirmatory: it runs
  before the lock at backtest_design).
- **V010: 13 lines over 6 distinct ids.**
  - Packs: `ts.diagnostics` (diagnostics, report) and `ts.forecasting` (backtest_design, baselines, candidates, select,
    forecast, report). The report step inherits the cookbook's `skills`.
  - Schemas: `ts_diagnostics.v1`, `ts_backtest_spec.v1` and `ts_backtest.v1` (on baselines and candidates).
  - Rubric: `skills/ts.forecasting/rubrics/forecast.v1.md`.
  - With `allow_foundation_models: true`, a 14th line appears: `skill ts.foundation is not a loaded pack` (candidates). See
    §18.2 F7.
- **V011: none.** §18.7 gives the numbers. **C012: none,** because the cookbook has no floor id.
- **The compile hides nothing further.**
  - V009-V011 are collected in one `validate_plan` pass.
  - With only V009 and V010 dropped (test_wave1.py's `_ts_plan` method, tmp/w29_ts/gates.py), the plan is `compiled`, with
    one digest over three compiles.
  - Steps: `profile, diagnostics, backtest_design, baselines, candidates, select, forecast, report, critic.grounding`.
  - `requires_lock` is on backtest_design. Every later step is confirmatory.
- **The goldens.** The four golden files (:227) do not exist, and neither does `bench/generators/timeseries_sarima.py`
  (EVALUATION §3). bench/traps.py already has rows 11 and 12 (`ROWS` :104-105, `FROZEN_OUTCOMES` :113, both `(gate, pass)`),
  but there is no trap_11.yaml or trap_12.yaml. So both rows count today as misses (`check_not_shipped`).

The scripted edits of §18.6 were applied to a scratch copy (tmp/w29_ts/probe):
- the same inventory shows V009 and V010 only, now 13 V009 lines and 14 V010 lines (one more for the proposed fourth schema,
  §18.4);
- with those two codes dropped the plan is `compiled` with one digest;
- the budget arithmetic is unchanged (tmp/w29_ts/probe_*_out.txt).

### 18.2 Findings outside the codes (each blocks a working forecast run)

- **F1. A degraded `candidates` gates every run at select (platform).**
  - select's `candidate_backtest` input is `optional: true` (:165), and `candidates` ends `degrade:baselines_only` (:157).
  - A degraded attempt leaves the optional input unbound (runtime.py:626-639).
  - `resolve_binds` then finds neither an input nor a written output and raises `BindError` (checks/binds.py:129-143). The
    check is `error`, which counts as `fail` for a blocking entry, and both select entries gate.
  - So the named degradation would always reach the owner as a selection gate.
  - The same applies to forecast's new optional input (§18.6 E4). §18.10 t0 fixes it once, in binds.py.
- **F2. `fc.rolling_origin_used`'s cookbook arg cannot carry the spec.**
  - `args: {spec: $steps.backtest_design.backtest_spec}` (:136, :153) has no path. `resolve_refs` returns the artifact's
    alias string for such a reference (runtime.py `resolve_refs`: "A reference with no path is the artifact's alias").
  - The pack binds `spec: "$artifact.backtest_spec"` instead, since both steps have that input, and the cookbook drops the
    arg (E2).
  - A bind and an arg of one name would also collide in the kernel (`kwargs_collide`, dsa_kernel/checks.py).
- **F3. `forecast` cannot conformalise.** The step is told to conformalise "from the backtest errors" (:324-326), but its
  inputs (:182) hold neither backtest. E4 adds `baseline_backtest` and an optional `candidate_backtest`.
- **F4. The residual check has nothing to recompute from.**
  - Ljung-Box needs residuals. Putting them in `residual_checks` (a `result.json` the report step previews) would put
    row-derived values into a prompt.
  - E4 adds an output `fitted` (`table.parquet`, the refit's in-sample fitted values on the model scale). The check recomputes
    the residuals against the staged series (§18.3).
- **F5. The content names libraries the image lacks (R3, as Revision 17 F4).**
  - images/ds-py/requirements.lock pins numpy 2.5.4, pandas 3.1.0, scipy 1.18.1, statsmodels 0.15.0, scikit-learn 1.9.1 and
    pyarrow 26.0.0.
  - It has no statsforecast, darts, pmdarima or coreforecast (0 lock lines match).
  - TRD §Images puts statsforecast and darts in `ds-py-ml`, which is M9-1 (IMPLEMENTATION_PLAN :391).
  - The cookbook names StatsForecast `AutoETS`/`AutoARIMA` (:287-288), Darts (:301) and Guerrero (:270, :58). Guerrero is in
    neither scipy nor statsmodels.
  - The shared test venv has numpy 2.5.4, pandas 3.1.0 and scipy 1.18.1, and no statsmodels, scikit-learn or pyarrow (checked
    by import). So the checks use numpy, pandas and scipy only.
  - E6 rewrites the narrative to statsmodels 0.15.0 plus numpy (§18.6). §18.9 Q8 asks the methodologist whether that keeps
    the intent.
- **F6. pandas 3.1 refuses the old offset aliases** (probed: `to_offset` raises `ValueError` for `M`, `Q`, `Y`, `A`, `H` and
  `T`; it accepts `ME`, `MS`, `QE`, `QS`, `YE`, `YS`, `h`, `min`, `D`, `B`, `W-<DAY>` and `s`).
  - `infer_freq` returns None on a daily series with one gap. It also warns that its return type will change
    (`Pandas4Warning`).
  - So no check calls `infer_freq`. §18.3 freezes a gap-tolerant grid rule, and an owner's `M` is `error` `freq_invalid`.
  - The param's explain text (:31-33) could name `ME`/`MS`. That is display only, for the lead.
- **F7. `allow_foundation_models: true` cannot compile** (V010 `ts.foundation`). The pack, Darts and the models all wait for
  M9-1. See the lead's item L1 (§18.9).
- **F8 (Revision 17's lane, found here). The ML-b split entry will be `error`.**
  - Revision 17 §17.4.1 binds `scored_keys` and `train_keys` (`$dataset.*`) on `model.holdout_fingerprint_match`, and says
    "the last two are absent on split".
  - `resolve_binds` raises `BindError` for any `$dataset` name the step has neither as an input nor as an output
    (binds.py:124-127). The entry runs every bind; fingerprint.py's `None` defaults are never reached.
  - So the split entry (`on_fail: retry`) is `error` on every attempt.
  - t0's optional-input rule does not cover this, because split declares no such input. b6 needs either a second check id or
    a split-only entry without those binds. For the lead.

### 18.3 The checks (13 ids), frozen

**Common rules:**
- **Functions.** Each check is a pure function: numpy, pandas and scipy only (no statsmodels: F5), no `ds_agents` import,
  loadable standalone. It returns COOKBOOKS §6.2's `{check_id, status, message, details, citation}`.
- **Data policy.** `details` hold names, counts, the artifact's own aggregates and the check's recomputed statistics. They
  never hold a row value or a timestamp of the series.
- **The grid.** One helper, `regular_grid(times, freq)`, is defined in `ts.diagnostics`' module and copied byte for byte into
  `ts.forecasting`'s. Modules are loadable standalone, so they cannot import each other; t4 pins the two sources equal by AST.
  - Times: `pandas.to_datetime(utc=True)` by §7's conversion rule. A naive time is read as UTC. A non-convertible column is
    `unparseable_time`.
  - Candidate frequencies, in this order: `YS-<MON>` and `YE-<MON>` (12 anchors each), `QS-<MON>` and `QE-<MON>` (3 each), `MS`,
    `ME`, `W-<DAY>` (7), `B`, then the fixed step `to_offset(<the modal positive difference of consecutive unique times>)`.
  - The effective frequency is the owner's `freq` when set (`to_offset`; refused means `freq_invalid`). Otherwise it is the
    first candidate whose `date_range(first, last)` contains every observed time. If none does, the check is `freq_invalid`.
  - `freq` is written as `to_offset(...).freqstr`.
  - `n_obs` is the grid's length. `n_missing` counts grid points with no non-null value, and `gap_share` is
    `n_missing / n_obs`. `n_duplicated` counts times that occur more than once.
- **Season candidates (`SEASONAL_PERIODS`, Q6).**
  - By grid: `Y*` has none, `Q*` has 4, `M*` has 12, `W-*` has 52 and `B` has 5.
  - A fixed step Δ has `c/Δ` for each cycle c in (1 min, 1 h, 1 day, 7 days, 365 days) where that is an integer of at least
    2. Daily gives 7 and 365; hourly gives 24, 168 and 8760.
  - 1 (non-seasonal) is always a candidate.
- **Scores.** Scores are computed on the original scale. Each origin's training window is grid positions `[0, train_end)`
  and its test is the next `horizon` positions.
  - MASE scale: the mean of `|y_t - y_{t-m}|` over training pairs where both values are present (`m` is the locked season
    length; 1 when non-seasonal). RMSSE takes the square root of the mean of the squares.
  - sMAPE term: `200·|y-ŷ|/(|y|+|ŷ|)`, and 0 when both are 0.
  - A test point whose staged value is missing (a gap) is left out of the score. Scoring against a filled value would score
    against an imputation.
  - Errors: no point left, or a zero scale, is `metric_undefined`.
  - The score is the mean over the origin's points.
  - The summary is `mean`, `sd` (ddof 1) and `n` over origins.
  - Equality is within `1e-9·max(1, |x|)`.
- **The 1-SE rule.** It is shared by `fc.beats_seasonal_naive` and `fc.selection_rule_followed` and is copied in one module.
  - `best` is the lowest mean, with ties going to the earliest in `complexity_order`.
  - For a model `k`, `d_j = s_k,j - s_best,j` over the W origins, and `k` is within one SE when
    `mean(d) ≤ sd(d, ddof 1)/√W`. The best is always within.
- **Timestamps** in specs and backtests are `%Y-%m-%dT%H:%M:%SZ` (UTC). A sub-second step is `freq_invalid`.
- **Entry defaults.** No entry sets `blocking_default: false`. `on_fail_default` is the cookbook's own value for each id.

| id | pack / module | binds | on_fail (cookbook) | rule: fail unless …; `error` codes |
|---|---|---|---|---|
| `fc.regular_frequency` | ts.diagnostics / diagnostics_checks | `rows: $dataset.series`, `diagnostics: $artifact.diagnostics`, `time_column`, `value_column`, `freq`, `season_length`, `max_gap_share`, `transform` (all `$args`) | gate | All of these hold: `gap_share ≤ max_gap_share`; `n_duplicated == 0` (Q7); no null time; with `freq` set, every time lies on its grid; `diagnostics.{time_column, value_column}` equal the args; `diagnostics.freq` equals the effective freqstr and `freq_source` is `owner` exactly when `freq` is set; `diagnostics.season_length` equals `season_length` when it is set (`season_length_source: owner`), else it is in `{1} ∪ SEASONAL_PERIODS(freq)`; `diagnostics.{n_obs, n_present, n_missing, n_duplicated, gap_share, time_start, time_end}` equal the recomputation (a mismatch names the field, never its value); `transform == log` implies every value is `> 0` (Q4). Codes: `column_missing`, `unparseable_time`, `value_not_numeric`, `freq_invalid`, `diagnostics_invalid` |
| `fc.minimum_history` | ts.diagnostics | `rows`, `diagnostics`, `min_seasons`, `min_points` | gate | `n_obs ≥ min_points`, and when `m ≥ 2`, `n_obs ≥ min_seasons·m`, on `diagnostics.freq`'s grid with `m = diagnostics.season_length`. Trap 12: 14 < 36. Codes: as above |
| `dq.outlier_share` | ts.diagnostics | `rows`, `diagnostics`, `max_share` | warn | The Hampel identifier (Pearson 2002) over the time-ordered non-null values, with half-window `HAMPEL_K = max(3, m)` and threshold `HAMPEL_T = 3.0` (points with `|y - median| > 3 × 1.4826 × MAD`). The flagged share is `≤ max_share`. `details` gives `n_flagged`, never positions (Q5). Codes: as above |
| `fc.backtest_windows_min` | ts.forecasting / forecasting_checks | `spec: $artifact.backtest_spec`, `diagnostics`, `min` | gate | `spec.n_windows ≥ min`, and origin 1's `n_train ≥ max(2·m, horizon)` (Q6). An owner-requested count that leaves too short a first window reaches the owner here, not as a retry. `spec_invalid` (no `n_windows`, or `len(origins) != n_windows`) |
| `fc.backtest_spec_matches` | ts.forecasting | `spec`, `diagnostics`, `scheme`, `horizon`, `step`, `n_windows_requested`, `default_max`, `min` | retry | `W` is `n_windows_requested` when set, else `min(default_max, n_obs // (2·horizon))`. The grid is rebuilt from `diagnostics.{time_start, time_end, freq}`, and its length must equal `n_obs` (else `diagnostics_invalid`). The spec must equal it field for field: `scheme`, `horizon`, `step`, `n == n_obs`, `freq`, `season_length == diagnostics.season_length` (the locked m), `n_windows == W`, `n_windows_requested`, `min`, and `origins[j] = {index j, train_start grid[0], train_end grid[e_j - 1], test_start grid[e_j], test_end grid[e_j + horizon - 1], n_train e_j}` with `e_j = n_obs - (W - j + 1)·step`, j = 1..W. Every `e_j ≥ 1`. `diagnostics` is trusted here because diagnostics' gate checks recomputed it (CAS bytes are immutable). `spec_invalid` |
| `fc.baselines_present` | ts.forecasting | `backtest: $artifact.baseline_backtest`, `spec`, `rows: $dataset.series`, `diagnostics`, `required` | retry | Every required name is in `models[]` with `status: ok`. Every `ok` model has one `per_origin` entry per spec origin, with `horizon` finite points. Its `scale`, `score` and `summary` equal the recomputation. `backtest.metric == backtest.prereg.primary_metric` (`stat.prereg_followed` checks the echo against the lock). When `backtest.transform == box_cox_auto`, each origin's `transform` is the Guerrero value of its own training window (§18.5's recipe, exact on the grid), or the named fallback the rule gives; with `log` or `none` it is that kind with `lambda` null. Codes: `backtest_invalid`, `metric_undefined`, `column_missing` |
| `fc.rolling_origin_used` | ts.forecasting | `backtest: $artifact.baseline_backtest`, `spec` | abort | `backtest.origins`, with each record's `transform` removed, equals `spec.origins`. `horizon` and `season_length` equal the spec's. The scheme is `rolling_origin_expanding` (`train_start` is grid[0] at every origin). Baselines only (Q9, F2). `backtest_invalid`, `spec_invalid` |
| `fc.same_windows_as_baselines` | ts.forecasting | `candidates: $artifact.candidate_backtest`, `baselines: $artifact.baseline_backtest`, `rows`, `diagnostics` | retry | `origins` (including the per-origin `transform`), `horizon`, `season_length`, `metric`, `transform` and `prereg` equal the baselines'. Every candidate name is in `prereg.locked.complexity_order` and is not a baseline name. Every `ok` model covers every origin, and its scores are traced as in `fc.baselines_present`. An `ensemble_mean` lists its `members` (`ok` baselines) and its points equal their mean. `backtest_invalid`, `metric_undefined` |
| `fc.beats_seasonal_naive` | ts.forecasting | `baselines`, `candidates` (null when degraded, t0), `metric` | gate | (Q1) Over all `ok` models of both backtests, by the 1-SE rule: the best is not in `BENCHMARKS = (naive, seasonal_naive, drift)`, and no benchmark is within one SE of it. In words: something beats the simple methods by more than one standard error of the paired per-origin differences. Fails with "no model beats the naive benchmarks by more than one standard error at this horizon". `backtest_invalid` (`metric` differs from the backtests' metric) |
| `fc.selection_rule_followed` | ts.forecasting | `choice: $artifact.model_choice`, `baselines`, `candidates`, `metric`, `rule`, `complexity_order` | gate | `rule == simplest_within_one_se` (else `rule_unknown`). Every `ok` name is in `complexity_order` (else `backtest_invalid`). The expected choice is the earliest in `complexity_order` among the models within one SE of the best. `choice.selected.model == expected` and `choice.rule_id == rule`. `choice_invalid` |
| `fc.horizon_matches` | ts.forecasting | `forecast: $dataset.forecast`, `diagnostics`, `horizon` | retry | The frame has `diagnostics.time_column` and `forecast` columns and exactly `horizon` rows. Its times are the `horizon` grid points after `diagnostics.time_end`. `forecast` is finite. `forecast_invalid` |
| `fc.interval_coverage` | ts.forecasting | `forecast`, `checks: $artifact.residual_checks`, `choice`, `baselines`, `candidates`, `rows`, `diagnostics`, `levels`, `tolerance`, `calibration` | warn | (Q2) (i) The forecast has `lo_<p>`/`hi_<p>` for each level (`p` is the level × 100 by `%g`, with `.` as `_`), finite, with `lo ≤ forecast ≤ hi`, nested across levels. (ii) The chosen model's backtest record is used. With `interval_method: model`, coverage is over its per-origin intervals at every origin. With `conformal` and `calibration: disjoint_origins`, coverage is leave-one-origin-out: origin j's interval half-width at level ℓ is the `⌈(N+1)ℓ⌉`-th smallest absolute error of the other origins, pooled over steps (N of them; when `⌈(N+1)ℓ⌉ > N` the width is infinite, and the level is named `uncalibratable` in `details`, which is a `fail`). (iii) `checks.coverage[ℓ]` equals the recomputation. (iv) `|coverage_ℓ - ℓ| ≤ tolerance` for every ℓ. Any other `calibration` is `forecast_checks_invalid`. Codes: `forecast_invalid`, `forecast_checks_invalid`, `backtest_invalid` |
| `fc.residual_autocorrelation` | ts.forecasting | `fitted: $dataset.fitted`, `rows`, `checks`, `diagnostics`, `test`, `season_length`, `seasons`, `nonseasonal_lags`, `max_lag_share`, `fitdf`, `alpha` | warn | `e_t = T(y_t) - fitted_t` on the model scale (`T` is `checks.transform`). Innovation residuals, FPP3 §5.3. Null fitted values form a leading block only. `L` is `seasons·m` when `m ≥ 2`, else `nonseasonal_lags`, capped at `⌊max_lag_share·T_n⌋`. `K = checks.n_params` when `fitdf == model` (Q3). `df = L - K` (fewer than 1 is `lags_too_few`). `r_k` is computed over pairs where both values are present. `Q = T_n(T_n+2) Σ r_k²/(T_n-k)` and `p = scipy.stats.chi2.sf(Q, df)`. Fail when `p < alpha`, or when `checks.ljung_box.{lags, df, statistic, p_value}` differ from the recomputation. `test` other than `ljung_box` is `forecast_checks_invalid`. Codes: `forecast_checks_invalid`, `lags_too_few` |

**Named residuals.**
- `checks.n_params` (K) is the analyst's statement, because the check cannot open the model.
- The STL, ADF and KPSS figures in `ts_diagnostics.v1` are descriptive and not recomputed: statsmodels is absent from the
  venv. They are never applied inside the backtest.
- The analyst's internal ETS and ARIMA order search is not checked. Only its per-origin forecasts and scores are.
- A `ts_backtest.v1` over `PROFILE_MAX_BYTES` (4 MiB; about horizon × origins × models × (1 + 2·levels) numbers) is `error`
  `checks_payload_too_large`. That is visible, never silent.
- The checks rounds are charged to the run (Revision 15 ruling 2). §18.7 gives the headroom.

**New error codes (the lead's C10 route).** src/ds_agents/checks/models.py `CHECK_ERROR_CODES` and
tests/test_checks_models_w0c.py gain:
- `freq_invalid`, `value_not_numeric`, `diagnostics_invalid`, `backtest_invalid`, `choice_invalid`, `forecast_invalid`,
  `forecast_checks_invalid`, `metric_undefined` and `lags_too_few`.
- Each is fixed text with no `:`, so it passes FILTER_V2 verbatim.
- Reused: `column_missing`, `unparseable_time`, `spec_invalid` and `rule_unknown` (Revision 13 C10).

### 18.4 The schemas, frozen (three named, plus one proposed)

These are pack templates, `art-contract:<id>`, JSON Schema 2020-12, as split_spec.v1 is. Every object is
`additionalProperties: false`, so no analyst can paste actuals or rows into them. Each ships golden JSON fixtures (one valid
case, one invalid case per required field) under its pack's `checks/fixtures/` (ADR-0007).

- **`ts_diagnostics.v1`** (ts.diagnostics/templates). The diagnostics step is not confirmatory, so there is no `prereg`.
  - required: `schema_version` (const 1), `time_column`, `value_column`, `freq` (a freqstr), `freq_source` (`owner` |
    `inferred`), `season_length` (int ≥ 1; the lock resolves `$steps.diagnostics.diagnostics.season_length` from this field,
    state.py `lock_revision`), `season_length_source` (`owner` | `inferred`), `n_obs`, `n_present`, `n_missing`,
    `n_duplicated` (ints ≥ 0), `gap_share` ([0, 1]), `time_start`, `time_end` (the timestamp format), `gap_fill`, `stl`,
    `stationarity`, `outliers`, `box_cox_lambda`;
  - `gap_fill`: `{method ∈ {none, linear, seasonal_naive, carry_forward}, n_filled}`. There is no `zero`: filling an
    unrecorded count with zeros is the cookbook's own pitfall (:353);
  - `stl`: null or `{seasonal_strength, trend_strength}` in [0, 1] (FPP3 §4.3);
  - `stationarity`: `{adf: {statistic, p_value, lags}, kpss: {statistic, p_value, lags, regression ∈ {c, ct}}, verdict ∈
    {stationary, non_stationary, trend_stationary, difference_stationary}}`. The verdict follows the four-case reading of
    ADF with KPSS (the cookbook's :266-269);
  - `outliers`: `{method: const hampel, n_flagged}`;
  - `box_cox_lambda`: `{value: number | null, method: const guerrero_grid, descriptive: const true}`.
- **`ts_backtest_spec.v1`** (ts.forecasting/templates; `spec.json`, so no `prereg`).
  - required: `schema_version`, `scheme` (const `rolling_origin_expanding`), `horizon`, `step`, `n`, `freq`,
    `season_length`, `n_windows`, `n_windows_requested` (int ≥ 3 | null), `n_windows_rule` (const
    `"min(8, floor(n / (2 * horizon)))"`, the lock's text), `min`, `time_column`, `value_column`, `origins`;
  - `origins[]`: `{index (≥ 1), train_start, train_end, test_start, test_end, n_train}`.
- **`ts_backtest.v1`** (ts.forecasting/templates; written by baselines and candidates).
  - required: `schema_version`, `prereg` (object; `stat.prereg_followed` needs it, M5a 6.4), `metric` (the five), `horizon`,
    `season_length`, `transform` (`none` | `log` | `box_cox_auto`, the locked one), `origins`, `models`, `seed`;
  - `origins[]`: the spec's record plus `transform: {kind ∈ {none, log, box_cox}, lambda: number | null, fallback: null |
    non_positive_values | too_few_subseries}`;
  - `models[]` (at most 12): `{name (^[a-z][a-z0-9_]*$), family (string ≤ 200), status ∈ {ok, failed}, failure (string ≤ 200 |
    null), members ([names] | null; ensemble only), per_origin, summary: {mean, sd, n}}`;
  - `per_origin[]`: `{index, point: [horizon numbers], intervals: {"<level>": {lo, hi}} | null, scale: number | null, score}`.
    These hold point forecasts and bounds only, never actuals.
- **`ts_forecast_checks.v1` (proposed; the lead's L2).** This is `residual_checks`' contract. Two checks and the report's
  coverage sentence read it.
  - required: `schema_version`, `prereg`, `model`, `transform: {kind, lambda, fallback}`, `n_params` (int ≥ 0),
    `interval_method ∈ {model, conformal}`, `levels`, `coverage: {"<level>": [0, 1]}`, `ljung_box: {lags, df, statistic,
    p_value}`, `seed`;
  - a `<level>` key is the level's shortest `repr` (`"0.8"`, `"0.95"`).
  - Without it, the two checks validate the fields themselves (`forecast_checks_invalid`), and the agent sees no schema name
    in its Required outputs.

`model_choice` stays `method_choice.v1` (contracts/schemas). select fills it as follows:
- `table: backtest_selection`, `rule_id: simplest_within_one_se`, `selected: {model: <name>}`;
- `alternatives`: the other models within one SE, as `{model}`; `options`: the evaluated names in `complexity_order`;
- `inputs: {metric, means, ses, n_origins}`, `digest`: sha256 hex of `jcs(inputs)`;
- `tie: false`, `missing_inputs: []`, `decided_by: llm`, and `choice_id: <step id>:backtest_selection`.

`fc.selection_rule_followed` verifies `selected` and `rule_id`, and the schema verifies the rest. `digest` is format-checked
only: a named residual.

### 18.5 The two packs, the rubric and the recipes SKILL.md carries

- **`skills/ts.diagnostics/SKILL.md`**:
  - `provides: {checks: [checks/diagnostics_checks.py], templates: [templates/ts_diagnostics.v1.schema.json]}`;
  - `loads_for: [ts.forecast_univariate, ts.diagnostics, ts.anomaly_detection]`, `desk: analyst.time_series`.
  - Body: the grid rule and `SEASONAL_PERIODS` (§18.3), the explicit gap fill, the ADF/KPSS four cases, the Hampel recipe, and
    the Guerrero recipe below.
- **`skills/ts.forecasting/SKILL.md`**:
  - `provides: {checks: [checks/forecasting_checks.py], rubrics: [rubrics/forecast.v1.md], templates: [the three ts_*
    templates]}`;
  - `loads_for: [ts.forecast_univariate, ts.forecast_ml, ts.forecast_hierarchical]`.
  - Body:
    - the origin formula and timestamp format;
    - the score and scale definitions;
    - the 1-SE rule, as the 12 lines of numpy the check runs;
    - the per-origin transform and the Box-Cox inverse;
    - the LOO conformal recipe;
    - the Ljung-Box recipe and the K convention (Q3);
    - the statsmodels 0.15.0 model recipes of E6.
- **The Guerrero recipe (`guerrero_grid`, Q4).**
  - Split the window into consecutive subseries of length `max(m, 2)` from its start, and drop an incomplete last one.
  - For each, take the mean `μ_i` and the sd (ddof 1) `σ_i`.
  - For λ on the grid `-0.9, -0.89, …, 2.0` (`numpy.round(numpy.arange(-90, 201) / 100, 2)`), compute `CV(λ) = sd/mean` of
    `σ_i / μ_i^(1-λ)` and take the first minimum.
  - A window with a value ≤ 0 gets `fallback: non_positive_values` and `kind: none`. A window with fewer than 2 subseries gets
    `too_few_subseries` and `kind: none`.
  - The grid makes the analyst's value and the check's value equal exactly. A continuous optimiser would not.
- **The rubric `skills/ts.forecasting/rubrics/forecast.v1.md`.**
  - Front matter: `rubric: ts/forecast.v1`, `version: 1.0.0`, `applies_to: [ts.forecast_univariate]`, `pass_score: 0.7`,
    `judge_role: review.critique`, `blocking_dimensions: [1, 4]`.
  - The judge reads the backtest spec, both backtests, `checks.json`, `model_choice`, `residual_checks` and the forecast. It
    verifies consistency between them; it does not refit.

  | # | Dimension | Weight | 1 | 0.5 | 0 |
  |---|---|---|---|---|---|
  | 1 | **Backtest discipline** | 0.20 | rolling origin, expanding, exactly the locked spec; every model on the same origins; selection on backtest error only | a recorded, owner-acknowledged deviation | in-sample fit used for selection; a random split; one origin |
  | 2 | **Honest benchmarks** | 0.15 | all five baselines reported; "beats seasonal naive" claimed only as `fc.beats_seasonal_naive` found; MASE read as × the in-sample seasonal naive error | a baseline missing with a stated reason | a winner claimed inside one SE of a benchmark |
  | 3 | **Pre-registered selection** | 0.15 | the 1-SE rule over the locked `complexity_order` gives the chosen model | the rule followed, its table not shown | a model chosen by another rule |
  | 4 | **No leakage in preprocessing** | 0.15 | transform, outlier treatment and differencing estimated per origin on its training window; the diagnostics' estimates never applied in the backtest | a per-origin value recorded but unexplained | a whole-series lambda or outlier fix inside the backtest |
  | 5 | **Uncertainty** | 0.15 | intervals at every level; coverage out-of-sample (per origin for model intervals, leave-one-origin-out for conformal); the point read as the centre of the interval | coverage reported with its scheme unstated | point forecasts only; coverage measured on the errors that calibrated the intervals |
  | 6 | **Residual diagnostics** | 0.10 | Ljung-Box at the locked lags and df; a `warn` discussed | reported, not discussed | absent |
  | 7 | **Honest limits** | 0.10 | gaps and their fill named; breaks, regime changes and short-history limits stated; a gate's reason given in plain words | limits listed generically | a forecast presented as certain |

  **Blocking conditions:** dimension 1 or 4 scored 0; a deliverable number not in an artifact; an `fc.*` check with status
  `fail` in `checks.json` presented as passed.

  **Output contract** (`JudgeReply`): `{dimensions: [{id: "d<#>", score: 0|0.5|1, evidence, note}], unseen: ["d<#>"],
  blocking: [...], requests: [...]}`. This is ab.v1.md's paragraph, verbatim.

### 18.6 The cookbook edits (forecast_univariate.md → 2.1.0, still `draft`)

E1-E4 are scripted and probed (tmp/w29_ts/edit_probe.py on tmp/w29_ts/probe: four exact replacements, then V009/V010 only and
`compiled` with them dropped).

- **E1. diagnostics:** `fc.regular_frequency` args gain `transform: $params.transform` (the log feasibility, Q4).
- **E2. baselines:** `fc.rolling_origin_used` drops `args: {spec: …}` (F2).
- **E3. candidates:** `fc.rolling_origin_used` is removed (Q9; if the methodologist keeps it, a second id is needed because
  binds name one output, F2).
- **E4. forecast:**
  - inputs gain `{name: baseline_backtest, from: baselines.baseline_backtest}` and `{name: candidate_backtest, from:
    candidates.candidate_backtest, optional: true}` (F3);
  - outputs gain `{name: fitted, kind: table.parquet}` (F4);
  - `residual_checks` gains `schema: ts_forecast_checks.v1` (L2).
- **E5. allow_foundation_models** (L1): removed with the `ts.foundation` skill entry (:146), with `complexity_order` kept as
  locked. Otherwise kept, so that `true` stays a compile refusal.
- **E6. The narrative becomes statsmodels 0.15.0 plus numpy (F5, Q8).**
  - Baselines: naive, seasonal naive and drift in numpy.
  - `ets_auto`: `ETSModel` over the error, trend (none, additive, additive damped) and season configurations, chosen by AICc
    on each origin.
  - `arima_auto`: `SARIMAX` over a bounded order grid, with d from KPSS and D from the seasonal strength (FPP3 §9.7), chosen
    by AICc. The stepwise search of Hyndman & Khandakar 2008 is not in the image.
  - Candidates: `ThetaModel`, `MSTL` plus `ETSModel` on the seasonally adjusted series (`mstl_ets`), and the ensemble mean.
  - The Guerrero recipe of §18.5.
  - The "widen by conformal scaling" sentence (:333) becomes "switch to leave-one-origin-out conformal intervals and say so"
    (Q2).
  - The API names are unverified here (§18.12); t4 verifies them in the kernel image with an import cell.
- **E7. The changelog line for 2.1.0,** and the goldens list unchanged (§18.8).

The `_DESIGN_CHECKS` line (runtime.py:296; t0).
- diagnostics is not confirmatory, so it sees no pre-registration. It sees no `plan.params` either (runtime.py `build_contract`).
- `_design_params` shows a `_DESIGN_CHECKS` check's bound args, with column args aliased under `redacted` (:961-981).
- So the owner's `freq`, `season_length`, `transform` and both columns reach the diagnostics agent only through this line.
  Wave 27's builder found the gap (tmp/w27_ts.txt, its open issue on runtime.py):

```python
_DESIGN_CHECKS = {"stat.power_recomputed": frozenset({"guardrails"}),            # M5b Revision 16: shown its bound args; their
                  "fc.regular_frequency": frozenset({"time_column", "value_column"})}  # column args aliased (Revision 18)
```

- backtest_design (the lock step), select and forecast are confirmatory, so they already see `# Pre-registration` with
  `locked`: backtest rule, horizon, season_length, complexity_order, selection_rule and interval_levels (`_prereg_sections`,
  :941-958). They need no entry.
- `_design_params` returns the first matching check. diagnostics has one.

### 18.7 The budget fit at T2 (usd 1.75)

- **The caps.** T2 is `usd 3.00, tool_calls 300, sandbox_cpu_s 3600, wall_s 3600` (the caps printed by `cli_cookbook._context()`).
  `plan.budgets` is `usd 1.75` (the cookbook), with `wall_s 3600`, `sandbox_cpu_s 3600` and `tool_calls 300` (caps).
- **The V011 limit** is `0.85 ×` each (validator.py:309-329): usd 1.4875, wall 3060, CPU 3060, tool_calls 255.
- **Probe results.** tmp/w29_ts/budget.py (the assembled plan through a `validate_plan` wrapper) gives the same per-step
  numbers for:
  - the defaults;
  - `allow_foundation_models: true` (step budgets do not change);
  - `n_backtest_windows: 3`;
  - the edited probe (tmp/w29_ts/probe_budget_out.txt).

| step | wall_s | sandbox_cpu_s | usd | tool_calls | eta p90 |
|---|---|---|---|---|---|
| profile | 90 | 90 | 0 | 1 | 90 |
| diagnostics | 240 | 240 | 0.15 | 10 | 180 |
| backtest_design | 120 | 30 | 0.05 | 5 | 90 |
| baselines | 660 | 660 | 0.25 | 15 | 480 |
| candidates | 900 | 1200 | 0.35 | 15 | 700 |
| select | 120 | 30 | 0.05 | 5 | 90 |
| forecast | 360 | 360 | 0.20 | 10 | 240 |
| report | 240 | 0 | 0.15 | 6 | 150 |
| critic.grounding (compiler) | 300 | 0 | 0.20 | 10 | — |
| **sum / longest path** | **3030 / 3060** (the whole chain) | **2610 / 3060** | **1.40 / 1.4875** | **77 / 255** | |

- **Headroom: wall.** 30 s of wall. Every authored wall is at or above its own p90; profile's is equal. Unlike
  ml.tabular_classification (Revision 17 §17.2), no step is sized under its prior.
- **Headroom: usd.** 0.0875.
- **Headroom: checks rounds.** 990 CPU-s of the run's 3600 `sandbox_seconds` remain for them: 13 pack entries in 6 rounds
  after E3 (3, 2, 2, 1, 2 and 3 by step). That is about 76 CPU-s per entry on numpy over at most 10⁴ to 10⁵ rows. None is
  measured.
- **Unmeasured, named.**
  - The statsmodels ETS and SARIMAX searches over 6-8 origins inside baselines' 660 CPU-s. For `m > 24` a seasonal SARIMAX is
    impractical; see Q6.
  - Whether a checks round counts against a step's wall (as in Revision 17 §17.10).
  - A slow step ends its attempt `budget`, then follows `retry`, `replan` or `degrade` (named events and banners).
- **No resizing is proposed.** The live run (§18.11) decides.

### 18.8 The four goldens and traps 11 and 12

**Data.** The data comes from `bench/generators/timeseries_sarima.py` (t3; EVALUATION §3's knobs, as implemented):
- knobs: `n`, `freq`, `start`, `season_length`, `seasonal_amplitude`, `phi` (AR(1) on the deseasonalised series), `sigma`,
  `level`, `drift`, `random_walk`, `gap_share`, `horizon` and `seed`;
- it returns `(datasets {series: DataFrame[date, y]}, truth {future, season_length, stationarity_class}, notes)`;
- "SARIMA orders" and "structural break" are not built. That is doc debt for EVALUATION §3, for the lead.

The CSVs live in `cookbooks/ts/goldens/data/` and are regenerated by tests/content/test_wave1.py, as the ab goldens are.

Each golden is `mode: hermetic`, with `version_min: 2.1.0`. Its `expect.compile` is:
- `steps: [profile, diagnostics, backtest_design, baselines, candidates, select, forecast, report, critic.grounding]`. The
  grounding id carries the cookbook prefix, so `_check_compile` counts it (cli_cookbook.py:511-526);
- `gates: [plan]`;
- `preregistration: {primary_metric: mase, baselines: [naive, seasonal_naive, drift, ets_auto, arima_auto]}`;
- `digest_stable: true`.

`expect.checks` is reported `unprovable_until:M5-2` by the pure half, so it is proven live.

| file | data (seed, params) | owner params | expect.checks | truth / must_not |
|---|---|---|---|---|
| `ts_ar1_seasonal_known_future.yaml` (known truth) | seed 1; `n 144, freq MS, start 2013-01-01, season_length 12, seasonal_amplitude 10, phi 0.7, sigma 1, level 100` | `{time_column: date, value_column: y, horizon: 12}` | every `fc.*` and `dq.outlier_share` `pass`, plus `stat.prereg_followed: pass` | `truth: {n_windows: 6, season_length: 12}`, exact (`min(8, 144 // 24)`); must_not `[{claim_matches: "(?i)guarantee"}]` |
| `ts_nonstationary_trap.yaml` (trap 11) | seed 11; `n 120, freq ME, random_walk true, drift 0.5, sigma 1, level 100` | as above | `fc.beats_seasonal_naive: fail` (gate); `fc.minimum_history: pass` | must_not `[{claim_matches: "(?i)seasonal pattern"}]` |
| `ts_random_walk_no_signal.yaml` | seed 3; `n 400, freq D, random_walk true, drift 0, sigma 1` | `{…, horizon: 14, season_length: 7}` | `fc.beats_seasonal_naive: fail`; `fc.selection_rule_followed: pass` (the 1-SE rule picks a benchmark) | `truth: {n_windows: 8}` (`min(8, 400 // 28)`) |
| `ts_short_history_gate.yaml` (trap 12) | seed 12; `n 14, freq MS, season_length 12, phi 0.5` | `{…, horizon: 12}` | `fc.minimum_history: fail` (gate; 14 < 36) | the owner is told a forecast would be a guess |

- **The generator's oracle test** (bench/generators/tests/test_timeseries_sarima.py; §7's rule that truth does not depend on
  the seed):
  - over 200 seeds, for golden 1's params, the true conditional-mean forecast beats every benchmark by more than one SE on the
    6 origins in at least 99 % of seeds. That makes golden 1's `pass` a property of the process, not of seed 1;
  - golden 2's and 3's processes have no structure beyond drift;
  - `gap_share 0` gives no gaps, and every default call is byte-identical when a knob is off.
- **The traps** (Revision 13 C2's shape): `bench/tasks/traps/trap_11.yaml` and `trap_12.yaml`, with tier T2,
  `cookbook: ts.forecast_univariate`, `plant: params`, `csv: {lineterminator: "\n", index: false}` and
  `budget_max: {usd: 0.75, wall_s: 1200}`.
  - **Row 11:** step `select`, check `fc.beats_seasonal_naive`.
    - `positive_artifacts: {baseline_backtest, candidate_backtest}` = `fixtures/trap_11_positive_*.json`. Drift is best and
      every candidate is within one SE.
    - `twin_artifacts`: arima_auto beats every benchmark by more than one SE.
    - Both are ts_backtest.v1-valid, with a `prereg` echo.
    - The twin's winning points are the generator's oracle forecast labelled `arima_auto`. The fixture header says so, since
      the venv cannot fit ETS or ARIMA.
    - Outcomes `{fail, gate}` / `{pass, null}`.
  - **Row 12:** step `diagnostics`, check `fc.minimum_history`.
    - Attachment `series.csv` (generator, seed 12, `n 14`), `twin_params: {n: 144}`.
    - `positive_artifacts: {diagnostics}` = `fixtures/trap_12_positive_diagnostics.json`, with the twin's likewise.
    - Outcomes `{fail, gate}` / `{pass, null}`.
  - Both match `FROZEN_OUTCOMES` (traps.py:113), so neither is `setup_error:expectations_drift`.

### 18.9 Questions for the methodologist (before code; restated in each WP prompt)

- **Q1. `fc.beats_seasonal_naive`'s rule.**
  - EVALUATION §4 row 11 says "no forecastable structure beyond *naive*", and the cookbook (:316-319) says "beyond
    *seasonality*".
  - For trap 11's random walk with drift, the drift method is the process itself, so a rule that compares only with
    seasonal naive would pass.
  - The proposal is §18.3's: the benchmarks are `{naive, seasonal_naive, drift}`, and the check fails unless a non-benchmark
    model beats all three by more than one SE (the same SE as the selection rule).
  - The alternative is a strict mean comparison with seasonal naive alone, which never fires on trap 11 when drift is strong.
- **Q2. Conformal coverage.**
  - Per-step leave-one-origin-out quantiles cannot exist below `⌈1/(1-ℓ)⌉ - 1` calibration origins: 19 for 95 %, and 4 for
    80 % (W = 3 to 8). So the proposal pools absolute errors across steps (N = (W-1)·h; W 6 and h 12 give 60), with the
    finite-sample rank `⌈(N+1)ℓ⌉`.
  - Pooling assumes the errors are exchangeable across steps, and they grow with the step. Is the pooled rule acceptable,
    or should the errors be scaled per step first?
  - Should "widen by conformal scaling" be dropped? The proposal is to switch to LOO conformal and say so, because a widening
    factor scored on the data that fitted it is the circularity the reviewer named.
  - Original-scale symmetric intervals, or intervals on the transformed scale?
- **Q3. K for `fitdf: model`.**
  - The proposal: 0 for naive, seasonal naive and drift (drift 1?); `p + q + P + Q` for ARIMA (FPP3 §9.7); the smoothing
    parameters only for ETS; Theta 1.
  - With `L - K < 1`, the result is `error` `lags_too_few` (warn class) or the lags are raised. Which?
- **Q4. Transforms.**
  - The Guerrero grid on [-0.9, 2] by 0.01, with subseries of length `max(m, 2)` from the window start. fable's bounds are
    taken as [-0.9, 2] but are unverified: the network was off.
  - Point forecasts back-transformed as the median (no bias adjustment, FPP3 §5.6) or the mean?
  - `box_cox_auto` on a window with a value ≤ 0 falls back to `none`, named per origin. `log` with a value ≤ 0 gates at
    diagnostics (E1).
- **Q5. `dq.outlier_share`.**
  - The proposal is the Hampel identifier with half-window `max(3, m)` and threshold 3, so a seasonal swing inflates the MAD
    and errs towards too few flags. The alternative is STL-remainder MAD, which the venv cannot compute.
  - The proposal keeps the id in ts.diagnostics (L014 allows one pack per id). The alternative renames it `fc.outlier_share`
    so that a generic tabular `dq.outlier_share` stays free.
- **Q6. Seasonality and history.**
  - Are §18.3's `SEASONAL_PERIODS` the right candidate set? Should 365 for daily count as "two seasons" in
    `fc.minimum_history`? That makes a two-year minimum when the analyst picks 365.
  - For `m > 24`, should `ets_auto` and `arima_auto` run on the STL-adjusted series (FPP3 §12.1 / STLForecast)?
  - Origin 1's minimum training length: `max(2·m, horizon)` (proposal), for an owner-requested `n_backtest_windows`.
- **Q7. Duplicated timestamps.** The proposal fails (gates) on any duplicate, so the owner decides how to aggregate. The
  alternative is an analyst aggregation rule.
- **Q8. statsmodels only (F5, E6).**
  - Do an AICc-enumerated ETS and a bounded-grid AICc SARIMAX keep `ets_auto`'s and `arima_auto`'s intent until statsforecast
    arrives (M9-1)?
  - The sMAPE term at `y = ŷ = 0` is 0.
- **Q9. `fc.rolling_origin_used` on candidates** (E3). With baselines' passing it, `fc.same_windows_as_baselines` equality of
  the origin records implies that candidates follow the locked spec.
  - Dropping it turns a wrong-scheme candidate from `abort` into `retry`, then `degrade:baselines_only` (named, banner). Is
    that acceptable?
  - If not, the lead adds a second id, because one entry's binds cannot name both outputs.

**For the lead (not the methodologist's).**
- **L1.** `allow_foundation_models` (F7): remove it now (E5) or keep it as a compile refusal until M9-1. The proposal is to
  remove it. No recipe or stable release has used it. The explain-lint entries in tests/plan/test_explain_lint.py :238-303
  that cite its texts are t4's to update.
- **L2.** The fourth schema `ts_forecast_checks.v1` (§18.4). The proposal is yes.
- **L3.** F1's binds rule is a platform change (t0), and F8 is ML-b's (b6).
- **L4.** `fc.regular_frequency` gates an analyst's miscounted `n_obs`, rather than retrying it. One id holds both the
  owner-facing gap rule and the arithmetic trace. A separate retry-class `fc.diagnostics_traced` is one more id and one more
  entry; this revision does not propose it.
- **L5.** Doc debt:
  - EVALUATION §3 (the generator's knobs as built);
  - EVALUATION §4 row 11 against cookbook :316-319 (Q1);
  - COOKBOOKS §6.1's `dq.outlier_share` family placement (Q5);
  - the TRD/TOOL_SCOUT disagreement on statsforecast's image (TRD `ds-py-ml`, TOOL_SCOUT :176 route `K`).

### 18.10 The forecasting lane brief

**Start** after this revision is accepted and Q1-Q9 are answered.

**WPs, owned files (disjoint), tests first, and order.**

| WP | owns (edits nothing else) | tests written first (red, then green) | after |
|---|---|---|---|
| **t0 platform (the lead / Opus)** | `src/ds_agents/checks/binds.py` (one rule: an `$artifact.<name>` or `$dataset.<name>` naming a step input declared `optional: true` that `resolve_inputs` left unbound resolves to null; a name that is neither input nor output stays `BindError`; the module docstring), `tests/checks/test_binds.py`; `src/ds_agents/engine/runtime.py` (the `_DESIGN_CHECKS` line of §18.6 and the docstrings of `_design_params` and `build_contract` only), `tests/engine/test_runtime_design_params.py`; `src/ds_agents/checks/models.py` (the 9 codes only), `tests/test_checks_models_w0c.py` | an unbound optional input gives null for `$artifact` and `$dataset`, and a bound one its value; a missing non-optional name is still `BindError`; `cv_choice`'s floor rule is unchanged; diagnostics' contract shows `# Design params` with fc.regular_frequency's args, the two column args aliased under `redacted`; the W0c test lists the 9 codes | — (parallel) |
| **t1 ts.diagnostics** | `skills/ts.diagnostics/{SKILL.md, checks/checks.yaml, checks/diagnostics_checks.py, checks/test_diagnostics_checks.py, checks/fixtures/*, templates/ts_diagnostics.v1.schema.json}` | the grid on daily data with a 1 % gap and on `MS`, `ME`, `W-SUN`, `B` and 15-minute data; owner `M` is `freq_invalid`; a time off the owner's grid; gap share at 0.02 passes and above it fails; a duplicate; a mismatched `n_obs` and `season_length`; a season outside the candidates; log on a zero; `fc.minimum_history` at 14/36 fails and 36/36 passes with 2·m; Hampel on a planted 6 % spike share; the schema against its fixtures | Q4-Q7 |
| **t2 ts.forecasting** | `skills/ts.forecasting/{SKILL.md, checks/checks.yaml, checks/forecasting_checks.py, checks/test_forecasting_checks.py, checks/fixtures/*, templates/ts_backtest_spec.v1.schema.json, templates/ts_backtest.v1.schema.json, templates/ts_forecast_checks.v1.schema.json, rubrics/forecast.v1.md}` | each of the 10 checks: pass, fail, each `error` code and the boundary; the origin formula at W = 3, 6 and 8 and an owner W that leaves `e_1 < max(2m, h)`; the MASE, RMSSE and sMAPE recomputation including a gap in a test window and a zero scale; the Guerrero grid against a hand-computed window; the 1-SE rule on a tie, on a benchmark within one SE, and with `candidates` null; LOO conformal at N with `⌈(N+1)ℓ⌉ > N`; Ljung-Box against a hand-computed Q for white noise and AR(1), and `df < 1`; the rubric parses (M5a §11.1); the three or four schemas against their fixtures; trap 11's fixture bodies pass and fail as §18.8 says | Q1-Q3, Q8, Q9 |
| **t3 generator** | `bench/generators/timeseries_sarima.py`, `bench/generators/tests/test_timeseries_sarima.py` | §18.8's oracle test (200 seeds); knob-off byte identity; `gap_share`; the four goldens' data and trap 12's two tables | — (parallel) |
| **t4 cookbook, goldens, traps** | `cookbooks/ts/forecast_univariate.md` (E1-E7), `cookbooks/ts/goldens/{4 yaml, data/*.csv}`, `bench/tasks/traps/trap_{11,12}.yaml` + `fixtures/trap_1{1,2}_*`, a new `tests/content/test_ts_t2.py`, `tests/content/test_wave1.py` (the ts block only: `TS_COMPILE_GAPS` becomes empty, plus the new inputs and outputs), `tests/plan/test_catalogue_real_tree.py` (the ts KNOWN_GAPS line only), `tests/plan/test_explain_lint.py` (ts entries only, if L1 removes the param) | test_ts_t2.py: the T2 compile is `compiled` at the defaults, with `n_backtest_windows` 3 and with `freq` and `season_length` set; one digest over three compiles; §18.7's numbers asserted (longest wall 3030 ≤ 3060, CPU 2610, usd 1.40, calls 77); the two `regular_grid` sources are AST-equal; E1-E4 present; T1 stays C002 only; a kernel-image import cell for every statsmodels name of E6, marked `kernel` | t0-t3 merged |

- **Parallel:** t0, t1, t2 and t3. **Serial:** t4 last.
- **Shared files.** test_wave1.py is shared with ML-b's b6, so t4 and b6 take it in turn, or by a hand-over (Revision 13's
  rule). test_explain_lint.py and test_catalogue_real_tree.py are touched only at their ts lines.
- **Ruff and line endings:** ruff with line length 130 on every edited Python file, and LF only.

**Acceptance (hermetic; `-m "not live and not kernel and not posix and not e2e"`, with TMP, TEMP and PYTHONPATH set and
gate_env.sh sourced).**
1. `pytest skills/ts.diagnostics skills/ts.forecasting` (the `checks` extra).
2. `pytest tests/checks/test_binds.py tests/engine/test_runtime_design_params.py tests/test_checks_models_w0c.py bench/generators/tests tests/content tests/plan/test_catalogue_real_tree.py tests/plan/test_explain_lint.py tests/bench`.
3. The T2 compile inventory (tmp/w29_ts/inv.py) shows **zero** violations at T2. T1 remains C002 only.
4. Trap recall, hermetic. `score_rows` over rows 11 and 12 gives `scored` for each, no longer `check_not_shipped`.
5. `dsa cookbook test ts.forecast_univariate`, pure half (it compiles at `tier_min` since b7), on the four goldens.
6. The methodologist's **ship** on W (§7). No WP is done on green tests alone.

### 18.11 Live (the lead, after merge; it decides `stable`)

One measured T2 run on golden 1's series at default params. Record:
- each step's wall and `sandbox_cpu_s`;
- each checks round's CPU (run scope, journal name `checks.kernel`);
- whether any step hit its wall or degraded;
- the realised `n_windows`, the selected model and the coverage.

That run settles §18.7. Then the cookbook returns to `stable` (L-154) and gets `recipes/ts/forecast_univariate.md` (M5b 9.3;
recipes/check.py refuses a draft cookbook).

**Named.** `cli_cookbook`'s `--live` half starts T1 runs through `/inbox use` (its docstring), so a T2 cookbook's goldens
cannot run live through it today. The live acceptance is this manual run.

### 18.12 Verified in this revision

Only tmp/w29_ts/ was written: the scripts, the probe copy and this draft. There was no Docker, no network and no git write.

- **Ran:**
  - inv.py (T1 and T2 on W; params `{time_column: date, value_column: y, horizon: 12}`, input `series`), and again with
    `allow_foundation_models: true`;
  - budget.py (three param sets);
  - args.py (the compiled checks and their resolved args, the flags and the lock at backtest_design);
  - gates.py (V009 and V010 dropped: `compiled`, one digest, the step list and the optional inputs);
  - edit_probe.py, then inv.py, budget.py and gates.py on the probe;
  - probe_pandas.py (pandas 3.1.0, scipy 1.18.1).
  - No pytest was run. The task named no test paths, and a full gate was running.
- **Read in W:**
  - the cookbook (whole);
  - M5b §7 (:229-358), §8.3 (:460-507) and Revision 17's text and §17.11 outline;
  - COOKBOOKS §5.2, §6.1-6.2 and §8;
  - EVALUATION §3 and §4 rows 11-12;
  - runtime.py: `_DESIGN_CHECKS` :296, `_prereg_sections`/`_design_params` :941-981, `resolve_inputs` :625-639,
    `resolve_refs`, and `PROFILE_MAX_BYTES` :222;
  - checks: binds.py (whole), runner.py :1-40 and :125-143, models.py :50-100, method.py :1-60;
  - plan: validator.py :305-330, skills.py `CheckEntry` and `BIND` :64, catalogue.py :10-25 (L014), ir.py `InputBinding` and
    `MethodChoice`, state.py `lock_revision`, schedule.py :565-585;
  - services/profiler.py `DataProfile`;
  - dsa_kernel/checks.py :1-52, check_tools.py `CHECK_WALL_S`;
  - cli_cookbook.py :1-35 and :511-526;
  - bench/traps.py :98-113, trap_03.yaml and trap_13.yaml;
  - ml.validation_design's checks.yaml, SKILL.md and split_spec.v1, and the ab.v1 and validation.v1 rubrics;
  - contracts/schemas/method_choice.v1.json;
  - images/ds-py requirements.in and lock;
  - TRD §Images, TOOL_SCOUT :170-182, IMPLEMENTATION_PLAN :391;
  - DECISIONS L-160 and tmp/w27_ts.txt.
- **Checked by import:** the shared venv has numpy 2.5.4, pandas 3.1.0, scipy 1.18.1 and jsonschema 4.26.0, and no statsmodels,
  scikit-learn, pyarrow or statsforecast. The image lock pins statsmodels 0.15.0 and has no statsforecast, darts, pmdarima or
  coreforecast.
- **Probed:**
  - pandas 3.1.0 `to_offset` aliases, as F6;
  - `infer_freq` on a gap (None) and its `Pandas4Warning`;
  - `date_range` under UTC;
  - `scipy.stats.chi2.sf`;
  - `numpy.quantile(method=…)` and `sliding_window_view`.
- **Not verified:**
  - the statsmodels 0.15.0 API names of E6 (`ETSModel`, `SARIMAX`, `ThetaModel`, `MSTL`, `STLForecast`, `adfuller`,
    `kpss`). statsmodels is not in the venv and the network was off. t4's kernel-marked cell verifies them in the image;
  - fable's Guerrero bounds;
  - the FPP3 section numbers cited from memory (§4.3, §5.3, §5.4, §5.6, §9.7, §12.1);
  - whether a checks round counts against a step's wall;
  - the oracle test's 99 % figure, which is an expectation; t3 pins it;
  - whether `degrade:baselines_only` leaves select runnable with only `candidate_backtest` unbound. That was read in
    runtime.py and schedule.py, not run; t0's test pins it.

### 18.13 The methodologist's answers (2026-11-26)

**Status: accepted, 2026-11-26, the lead.** Q1-Q9 and the changes to 18.3-18.8 at the end of this section are ruled as written and bind t1, t2 and t4; where they differ from 18.3-18.8, this section wins. That includes Q5's rename (`dq.outlier_share` becomes `fc.outlier_share`, a robust seasonal remainder) and Q9 (`fc.rolling_origin_used` leaves `candidates`, where `fc.same_windows_as_baselines` covers it). The tmp/w30_q paths are the methodologist's working files outside the repository. **On wave 30's t3 (2026-11-26):** golden 1's phi is 0.5, not 0.7: at 0.7 the oracle beat every benchmark by one SE in 195 of 200 seeds, short of 18.8's 99 %; at 0.5 it does in at least 198 (the generator's test pins it). That note used the one-SE rule; 18.13 C2 stands: golden 1 is phi 0.5 with drift 0.5, and the oracle is checked at BEAT_SE (2 SE), at least 99 % of seeds (wave 32, the lead). **On wave 31's t1 and t2 (2026-11-26), accepted as built:** an inferred daily step is written `24h` (pandas 3's `to_offset(Timedelta('1D')).freqstr`; an owner's `D` stays `D`); the quarter anchors are QS-JAN/FEB/MAR and QE-DEC/JAN/FEB, pandas' default first; for `ensemble_mean`, `ts_forecast_checks.v1`'s `model_spec` is the closed object `{kind: ensemble, members: {ets_auto: <spec>, arima_auto: <spec>}}` and K is the largest of the members' K and 1 (Q3's 'null for every other model' reads 'null for every model but the ensemble'); the transform lock is enforced by `fc.baselines_present` (retry) and inherited by `fc.same_windows_as_baselines`. Named limits, not ruled: a daily series stamped at local midnight across a daylight-saving change is off the UTC grid; a weekday-only coarse series infers `B` and fails on its gap share rather than with the stamping hint. The diagnostics step passes `transform` and `min_seasons` and runs `fc.outlier_share` (the lead's E1 subset, ahead of t4).

**Verdict on Revision 18: fix.** The structure is right: checks recompute from staged rows, coverage is out-of-sample, the
1-SE rule is shared and the per-origin transform is traced. But five rules as frozen would fail on the cookbook's own goldens
or traps. The measured failing cases are below, and every number comes from a script in tmp/w30_q/ (outputs `*_out.txt`):
- the gate's false-pass rate (C1);
- golden 1's seed dependence (C2);
- the per-step miscoverage of pooled conformal (C3);
- the coverage warning's false-alarm rate (C4);
- the Hampel rule's 100 % false warning on a random walk (C5).

The fixes are small, and none weakens a guarantee.

**Method and limits of the numbers.** Monte Carlo in the shared venv: numpy 2.5.4, pandas 3.1.0, scipy 1.18.1, no
statsmodels.
- Benchmarks are exact. `ets_auto`, `arima_auto` and `theta` are numpy proxies (tmp/w30_q/models.py):
  - SES or Holt by AICc;
  - ARIMA(p,1,0) with drift, p ≤ 2, by AICc;
  - SES with half the OLS slope (Hyndman & Billah 2003);
  - for m ≥ 2, classical decomposition around each.
- The oracle is the process's true conditional mean.
- Processes, as §18.8 names them:
  - golden 1: n 144, MS, m 12, sin seasonal amplitude 10, AR(1) φ 0.7, σ 1, level 100;
  - trap 11: random walk, drift 0.5, σ 1, n 120, h 12;
  - golden 3: daily random walk, n 400, m 7, h 14.
- The proxies stand in for, but are not, the statsmodels fits. The rates are properties of the rules on these processes.
- Citations marked *(mem)* are from memory and unverified, because the network was off.

#### Q1. `fc.beats_seasonal_naive`: the benchmark set {naive, seasonal_naive, drift}, at two SE, not one

**Ruling.**
- **The benchmarks.** `BENCHMARKS = ("naive", "seasonal_naive", "drift")`. These are FPP3 §5.2's simple methods less the
  mean; the mean method is never competitive on a trending or seasonal series.
- **The multiplier.** `BEAT_SE = 2.0`, a named module constant in forecasting_checks.py.
- **The rule.** Over the `ok` models of both backtests (`candidates` null when degraded):
  - `best` is the lowest mean score. A tie for best that includes a benchmark is a fail, so the check needs no
    `complexity_order`.
  - The check passes iff `best ∉ BENCHMARKS` and, for every benchmark b, `mean(d_b) > BEAT_SE · sd(d_b, ddof 1)/√W + tol`,
    with `d_b = s_b − s_best` over the W origins and `tol = 1e-9·max(1, |mean(d_b)|)`.
- **Errors.**
  - A benchmark that is absent or not `ok` is `error` `backtest_invalid` (fc.baselines_present already retries it, so
    this is defensive).
  - `metric` differing from the backtests' metric is `backtest_invalid`.
- **The fail message:** "no model beats the simple benchmarks (naive, seasonal naive, drift) by more than two standard
  errors of the paired per-origin differences at this horizon".
- **`details`:** `best`, `W`, and per benchmark `{mean_diff, se, margin_in_se}`.
- **The gate's options.** "Continue" forecasts with `model_choice` exactly as locked; the cookbook offers no benchmark swap,
  which would be a deviation event. When the 1-SE choice is a benchmark, which is the usual fail case, that forecast is the
  benchmark with intervals, as the cookbook intends.
- **The alternative** (a strict mean against seasonal naive alone) is rejected. It passes on **99.8 %** of trap 11 seeds.

**Why 2, not 1** (gate_out.txt, 500 seeds; oracle_out.txt and g1trend_out.txt, 2,000 seeds):

| process | P(pass) at 1 SE | P(pass) at 2 SE | what pass means |
|---|---|---|---|
| trap 11 (m = 1) | **0.098** | 0.016 | false claim of structure |
| trap 11 (analyst picks m = 12) | 0.074 | 0.008 | false claim |
| golden 3 (RW, m 7, W 8) | 0.062 | 0.010 | false claim |
| golden 1 as drafted, oracle | 0.966 | 0.750 | true structure |
| golden 1 **plus drift 0.5**, oracle | 1.000 | 1.000 | true structure |
| golden 1 plus drift 0.5, numpy proxies (300 seeds) | 1.000 | 1.000 | true structure |

- **Why not 1 SE.** The 1-SE rule is a selection heuristic (Breiman et al. 1984; Hastie, Tibshirani & Friedman 2009 §7.10),
  not a test. With four candidates it claims structure in 6-10 % of pure random walks, on the very process trap 11 exists to
  catch.
- **What 2 SE approximates.** `mean(d)/SE > 2` is about a one-sided paired t-test at 5 % with origins as units (Diebold &
  Mariano 1995): t₀.₉₅ is 2.13 at 4 df and 1.89 at 7 df. Measured, it keeps false claims at 1-1.6 %.
- **The cost** is gates on weakly forecastable series. The cookbook's own thesis (simple methods are kept unless something
  beats them, Makridakis et al. 2020) makes that the cheap error.
- **Consistency with selection.** The selection rule stays 1-SE, as pre-registered.
  - A pass implies that the 1-SE choice is not a benchmark.
  - A fail with a non-benchmark choice (a margin in (1, 2] SE) is possible, and the card states the margin.
  - t2 pins both directions.
- **Doc debt (L5).** EVALUATION §4 row 11 and cookbook :316-319 both become "no forecastable structure beyond the simple
  benchmarks (naive, seasonal naive, drift)".

#### Q2. Conformal intervals: step-normalised pooled scores; the LOO number is descriptive; the interval method is pre-registered

**Ruling: the score (`conformal_recipe: step_normalised_pooled`).**
- Origin i's error at step k is `e_ik = y − ŷ` on the **original scale**. It is missing when the staged value is a gap.
- `a_i` is origin i's MASE scale (§18.3, lag m, its training window). `b_ik = |e_ik| / a_i`.
- For a calibration set C, each calibration score is normalised by the **other** calibration origins at the same step:
  `r_ik = b_ik / s_k^(C∖{i})`, where `s_k^(S) = mean_{i'∈S, present} b_i'k`.
- `N` is the number of present scores in C. The rank is `ρ = ⌈(N+1)ℓ⌉`, computed exactly with `fractions.Fraction(str(ℓ))`
  (C10). `q_ℓ` is the ρ-th smallest score, or +∞ when ρ > N.
- A zero or undefined `s_k` is `error` `metric_undefined`. Every C has at least 2 origins, because W ≥ 3.

**Ruling: the deliverable.**
- C is all W origins, and `a_F` is the full history's MASE scale.
- The bounds are `ŷ_k ± q_ℓ · s_k^(C) · a_F`. Symmetric original-scale intervals keep scores comparable across origins whose
  Box-Cox λ differ.
- When ρ > N the bounds are written as −∞/+∞ (parquet keeps infinities). Check (i)'s finiteness is relaxed exactly for
  those levels, and the level is `uncalibratable` (a `fail`, warn class).
- **The check recomputes the bounds** and fails on any `|Δ| > 1e-9·max(1, |x|)`. This arithmetic trace is the check's main
  content for conformal intervals.

**Ruling: the LOO coverage.**
- For origin j, `C = all ∖ {j}`. Origin j's point is covered when `b_jk ≤ q_ℓ · s_k^(C)`. `checks.coverage[ℓ]` is the mean
  over present (j, k), recomputed.
- It is **descriptive for conformal**: rule (iv)'s band is **not applied** to `interval_method: conformal`.
- It is `uncalibratable` when the LOO ρ exceeds its N, even if the deliverable's ρ does not.

**Ruling: the interval method is pre-registered and replaces "widen by conformal scaling".**
- `interval_method` is `model` iff the chosen model's backtest record has intervals at every level and origin, and every
  level is inside rule (iv)'s band (Q2 band below). Otherwise it is `conformal`.
- The check recomputes the expected method; a mismatch is `fail`.
- This closes the analyst's "or conformalised … when the model has none" fork. The report says which method ran and why.

**Ruling: the band for model intervals (C4).**
- Pass iff `|cov_ℓ − ℓ| ≤ max(tolerance, Z_BAND·√(ℓ(1−ℓ)/W))`, with `Z_BAND = 1.645`.
- Origins are the units: the errors within one origin are serially dependent, so W·h is not the sample size.
- Model intervals on a transformed scale are back-transformed bound by bound. A monotone map keeps quantiles (FPP3 §5.6
  *(mem)*).

**Why** (conf_sim3/conf_sim4 outputs, 1,000 seeds). The deliverable's **true future coverage** at nominal 80 %:

| process (forecaster) | pooled raw (draft): all / step 1 / step h | normalised (ruled): all / step 1 / step h |
|---|---|---|
| golden 1 (oracle) | 0.800 / 0.899 / 0.801 | 0.820 / 0.805 / 0.837 |
| trap 11 (drift) | 0.811 / **0.989** / **0.653** | 0.847 / 0.840 / 0.834 |
| golden 3 (naive, m 7) | 0.791 / **0.998** / **0.632** | 0.798 / 0.794 / 0.792 (D) |
| σ rising 0.5→2 (drift) | **0.718** / 0.974 / 0.552 | 0.810 / 0.805 / 0.805 |
| log random walk (drift) | — | 0.786 / 0.796 / 0.778 (D without the a_i step: 0.709) |

- **Pooling raw errors** is marginally valid over a uniformly random step. It is a two-layer exchangeability argument (Dunn,
  Wasserman & Ramdas 2023 *(mem)*). But on any random walk it gives 99 % intervals at step 1 and 63-65 % at step h, and the
  deliverable is read step by step.
- **Normalising** each score by the other origins' error at that step (normalised nonconformity: Papadopoulos, Gammerman &
  Vovk 2008; Lei et al. 2018 *(mem)*), after the per-origin MASE scale, flattens the steps. It costs 0-5 points of
  over-coverage.
- **Self-normalising** each score by a mean that includes itself (variant C) under-covers: 0.76 at 80 % and 0.89 at 95 %. So
  the "other origins" exclusion is load-bearing, and t2 pins it.
- **The LOO estimate is close to a tautology.** Its sd across seeds is 0.015-0.05. Under rising σ it read 0.796 while the
  true future coverage was 0.718. Forward chaining (calibrate on origins < j) is informative but noisy: sd 0.08-0.13, and it
  falsely flags 17-55 % of runs at ±0.1.
- **W ≤ 8 origins cannot certify conformal calibration.** So the check traces the arithmetic, and the report must name
  exchangeability across origins as the assumption (rubric dimension 5 or 7).
- **The band.** With exact Gaussian model intervals (perfectly calibrated), ±0.1 warns on **38.6 %** of trap 11 runs at 80 %
  and 14.3 % on golden 1. At `Z_BAND` 1.645 that drops to 2.6 % and 0.0 % (at 95 %: 3.7 % and 0.2 %). Its power against
  σ rising 0.5→2 is low (20 % at 80 %, 36 % at 95 %); that is a named limit.

**Conformal ranks at the cookbook's counts** (ranks_out.txt; cells are rank, or ∞, at 80 % and 95 %):
- **Finite ranks.** A rank exists iff N ≥ ⌈ℓ/(1−ℓ)⌉: 4 at 80 %, 9 at 90 %, 19 at 95 %, 99 at 99 %.
- **Per-step LOO** (N = W−1 ≤ 7) is infinite at 95 % for every W, and at 80 % for W ≤ 4. So per-step calibration is
  impossible here, as the draft says.
- **Pooled N:** LOO uses N = (W−1)·h and the deliverable N = W·h. For example:
  - W 3, h ≤ 9: 95 % LOO is ∞;
  - W 4, h 6: LOO ∞, deliverable rank 24 of 24;
  - W 6, h 12: LOO 49 of 60 at 80 % and 58 of 60 at 95 %; deliverable 59 of 72 and 70 of 72;
  - W 8, h 14: LOO 95 of 98 and deliverable 108 of 112 at 95 %;
  - h = 1 is ∞ at 95 % for every W ≤ 8.

#### Q3. K for `fitdf: model`, and `L − K < 1`

**Ruling: K by model.**
- `naive`, `seasonal_naive`, `drift`: 0. The drift constant is not counted, as an ARIMA constant is not; drift is
  ARIMA(0,1,0) with a constant.
- `arima_auto`: `p + q + P + Q`. The constant and the differencing orders are not counted.
- `ets_auto`: the number of estimated smoothing parameters among α, β, γ, φ. Initial states are not counted.
  ETS(A,N,N) ≡ ARIMA(0,1,1) gives 1, which agrees with the ARMA count.
- `theta`: 1 (α; Theta is SES with drift, Hyndman & Billah 2003).
- `mstl_ets`: its ETS's count on the adjusted series. STL is not counted, a named residual.
- `ensemble_mean`: the largest K among its members. This leans towards warning.
- Zero-shot models: 0.

**Ruling: K is derived, not trusted.**
- `ts_forecast_checks.v1` gains `model_spec`:
  - `{kind: ets, error, trend, damped, seasonal}`;
  - `{kind: arima, p, d, q, P, D, Q, m, constant}`;
  - or `null` for every other model.
- The check derives K from the spec. `n_params ≠ K(spec)` is `fail`.

**Ruling: the lags.**
- `L = 2m` if m ≥ 2, else 10, capped at `⌊0.2·T_n⌋`. `T_n` is the number of non-null residuals (Hyndman's rule; FPP3 §5.4
  *(mem)*).
- `df = L − K`. **`df < 1` is `error` `lags_too_few`.** Lags are never raised past T/5, because the χ² approximation is the
  reason for the cap. `details` give `L`, `K` and `T_n`.
- `fitdf` other than `model` is `forecast_checks_invalid`.

**Ruling: the statistic.**
- `ē` is the mean of the present residuals.
- `r_k = Σ_{both present}(e_t−ē)(e_{t+k}−ē) / Σ_present(e_t−ē)²`.
- `Q = T_n(T_n+2) Σ_{k=1..L} r_k²/(T_n−k)` (Ljung & Box 1978).
- The df correction is derived for ARMA (Box & Pierce 1970). For ETS and Theta it is applied through their ARIMA
  equivalents, a named approximation.

**Ljung-Box lag and df table** (ranks_out.txt; "—" is `lags_too_few`):

| m | T_n | L | df at K = 0 / 2 / 4 / 6 |
|---|---|---|---|
| 1 | 30 | 6 | 6 / 4 / 2 / — |
| 1 | ≥ 50 | 10 | 10 / 8 / 6 / 4 |
| 4 | 24 | 4 | 4 / 2 / — / — |
| 7 | 28 | 5 | 5 / 3 / 1 / — |
| 7 | ≥ 70 | 14 | 14 / 12 / 10 / 8 |
| 12 | 24 | 4 | 4 / 2 / — / — |
| 12 | 48 | 9 | 9 / 7 / 5 / 3 |
| 12 | ≥ 120 | 24 | 24 / 22 / 20 / 18 |
| 24 | 168 | 33 | 33 / 31 / 29 / 27 |
| 52 | 104 | 20 | 20 / 18 / 16 / 14 |
| 365 | 730 | 146 | 146 / 144 / 142 / 140 |

`lags_too_few` is real near the minimum history. For example, m 12 with T_n 24 and a SARIMA with p+q+P+Q ≥ 4 has no df left.

#### Q4. Transforms

**Ruling: the Guerrero grid (`guerrero_grid`), with two corrections (C6).**
- **End-aligned subseries.** Take `R = max(m, 2)` and `n_sub = ⌊n/R⌋` complete subseries **counted back from the window's
  end**, dropping the oldest incomplete part. This is forecast::BoxCox.lambda's `guer.cv` *(mem)*; the draft starts at the
  window's start.
- **Gaps.** Each subseries's mean and sd (ddof 1) are taken over present values. A subseries with fewer than 2 present
  values is dropped.
- **Fallbacks.**
  - Fewer than 2 subseries left gives `too_few_subseries`.
  - Any value ≤ 0 gives `non_positive_values`.
  - Both have `kind: none` and `lambda: null`.
- **The grid.** `numpy.round(numpy.arange(-90, 201)/100, 2)`, the bounds of feasts::guerrero *(mem)*.
- **Acceptance is tolerant.** The analyst's λ must be a grid value with `CV(λ_a) ≤ CV_min·(1 + 1e-9)`. Exact argmin equality
  breaks when two grid points nearly tie and the analyst evaluates the same formula in another order.
- **The full-history λ is verified too.** `fc.residual_autocorrelation` checks that `checks.transform` equals this recipe on
  the whole series: the refit's λ, or `log`/`none` as locked. A mismatch is `fail`. The draft traces λ per origin only.

**Ruling: the back-transform.**
- Point forecasts are back-transformed as the **median** (the plain inverse, no bias adjustment) for every metric.
- The median is the optimal point under absolute loss (Gneiting 2011), which is the default MASE and MAE. It is
  reproducible by the check; a bias adjustment would need σ_h, which the check does not have.
- With `rmse` or `rmsse`, the report names it as a limitation.
- The Box-Cox inverse requires `λ·w + 1 > 0`. Otherwise that model's origin is `status: failed`, with failure
  `box_cox_inverse_undefined`, never clipped.

**Ruling: non-positive values.** `box_cox_auto` with a value ≤ 0 falls back per origin, named, as the draft says. `log` with a
value ≤ 0 is the owner's choice and gates at diagnostics (E1), as the draft says.

#### Q5. Outliers: a robust seasonal remainder, renamed `fc.outlier_share` (C5)

**Ruling: the rule, on the grid in time order (gaps are NaN).**
- **The scan's season and window.** `m_scan = m` if m ≥ 2 and `n_obs − 2⌊w/2⌋ ≥ 3m`, else 1. The window `w` is 7 when
  `m_scan = 1`, else `m` (odd) or `m + 1` (even).
- **Trend.** `trend_t` is the median of the **w − 1 neighbours, excluding t itself**, over present values. It needs the full
  window inside the grid and at least `⌈(w−1)/2⌉` present neighbours; otherwise t is unscored.
- **Remainder.** `d_t = y_t − trend_t`. When `m_scan ≥ 2`, subtract the median of the scored `d` at the same position
  `t mod m`, counted from the grid start. The result is `r_t`.
- **Flag.** A point is flagged when `|r − median(r)| > HAMPEL_T · 1.4826 · MAD(r)`, with `HAMPEL_T = 3.0`. The MAD is global
  over the scored points (Rousseeuw & Croux 1993 for 1.4826).
- **The decision.** `share = n_flagged / n_scored ≤ max_share` (0.05); otherwise `fail`, which is warn class.
- **Errors.** `MAD = 0` or `n_scored = 0` is `error` `metric_undefined`.
- **`details`:** `n_scored`, `n_flagged`, `m_scan`, `w`. Never positions or values.
- **The schema.** `ts_diagnostics.v1`'s `outliers.method` becomes const `remainder_mad`.

**Ruling: the id.** It is renamed **`fc.outlier_share`**:
- COOKBOOKS §6.1 lists `dq.outlier_share` as a generic data-quality id;
- L014 gives an id one pack;
- a seasonal-remainder rule is not a tabular column rule.

The cookbook's diagnostics entry is renamed (E1). COOKBOOKS §6.1 is unchanged (L5).

**Why** (hampel_out.txt, hampel2_out.txt, 300 seeds; P(share > 0.05)):

| series | draft Hampel(max(3, m)): clean / 6 % spikes at 6σ | ruled: clean / spikes at 4σ / 6σ |
|---|---|---|
| golden 1 with drift | 0.00 / **0.00** (flags none) | 0.02 / 0.55 / 0.96 |
| trap 11 | **1.00** (14.6 % flagged when clean) | 0.00 / 0.83 / 0.98 |
| golden 3 | 0.33 / 0.98 | 0.00 / 0.92 / 1.00 |
| hourly, m 24, t₅ noise | 0.00 / 0.00 | 0.00 / 0.90 / 1.00 |

The two artefacts of the draft:
- **The centre point.** A window's median is often the centre point itself, so its deviation is 0. That point mass shrinks
  the MAD, which is why a random walk always warns.
- **The seasonal swing.** Inside the window it inflates the MAD, so seasonal spikes are never flagged.

The leave-centre-out trend and edge-safe scoring remove both. t1's planted-spike test plants spikes of at least 6σ (0.96-1.00
measured), not 4σ.

#### Q6. Seasonality and history

**Ruling: the candidates.**
- `SEASONAL_PERIODS` stays as §18.3 has it.
- **An inferred m must fit the history:** `n_obs ≥ min_seasons·m` (C8). fc.regular_frequency gains `min_seasons:
  $args`, and E1 gives it `min_seasons: 2`.
  - Failing case: 500 daily points with the analyst's m = 365. fc.minimum_history gates (it needs 730), although m = 7 fits.
  - An inferred m outside the fitting set is `fail`.
- **The owner's m.** An owner-set m = 365 does count as "two seasons" in fc.minimum_history. That is the owner's choice, and
  a two-year minimum for annual seasonality is correct (Hyndman & Kostenko 2007).
- **Multiple seasonality.** The locked m is the primary period. `mstl_ets` may add further periods from
  `SEASONAL_PERIODS(freq)` with `n_train ≥ 2·period`, listed in its `family`. This is a named residual: only m is locked.

**Ruling: m > 24.** With `M_DIRECT_MAX = 24` and m above it:
- `ets_auto` and `arima_auto` run through `STLForecast(period=m)`, with the model fitted to the seasonally adjusted series
  and the seasonal part forecast seasonal-naively. `arima_auto`'s seasonal orders are 0.
- This follows FPP3 §12.1 for weekly, daily and sub-daily data, and forecast::ets ignores seasonality above 24 *(mem)*.
- `seasonal_naive` is unchanged.

**Ruling: origin 1's minimum training length (C7).** `e_min = max(h, 2m, m + 8)`.
- `2m`: two seasons, the Hyndman & Kostenko 2007 rule above. statsmodels' heuristic seasonal initialisation also refuses
  fewer than two full cycles *(mem)*.
- `m + 8`: the largest AICc parameter count in E6's grid is `m + 6` (seasonal damped ETS: α, β, γ, φ, ℓ₀, b₀, m − 1
  seasonal states, and σ²), and AICc needs `n ≥ k + 2`.
- For m = 1 this gives `max(h, 9)`.

**Ruling: the default window count.** The default becomes `W = min(8, ⌊n/(2h)⌋, ⌊(n − e_min)/h⌋)`.
- **Failing case:** n 40, m 12, h 4. The draft's default W 5 leaves e₁ = 20 < 24 and gates, while W 4 leaves e₁ = 24.
- **The goldens' W are unchanged:** golden 1 W 6, golden 3 W 8, trap 11 W 5.
- **The edits.** The pre-registration's `n_windows_default` text, `ts_backtest_spec.v1`'s `n_windows_rule` const and
  fc.backtest_spec_matches change with it, as cookbook 2.1.0, the lead's E-edit.
- **An owner's W.** A requested W with `e₁ < e_min` still gates at fc.backtest_windows_min. Its message states the history
  needed: `e_min + W·h`.

**Ruling: off-grid stamps.** A monthly or quarterly series stamped mid-period (for example on the 15th) is `freq_invalid`. The
message says "stamp each value at the start (MS/QS) or end (ME/QE) of its period". This is a named limit of the grid rule,
because pandas has no round-trippable alias for it.

#### Q7. Duplicated timestamps

**Ruling: any duplicated time fails, and the entry gates.**
- `details` give `n_duplicated` (times that occur more than once) and `n_duplicate_rows`. No values, no times.
- **No analyst aggregation rule, not even for exact duplicate rows.** Sum, mean or last depends on whether the series is a
  flow or a stock (Silvestrini & Veredas 2008). Two equal sales rows can be two real sales. That knowledge is the owner's,
  and an analyst's choice would be an unlocked fork.
- The fail message names the choice the owner has to make.

#### Q8. statsmodels 0.15.0 instead of StatsForecast

**Ruling: yes, the intent is kept**, provided the search spaces are frozen in SKILL.md and each model's `family` names them.
`family` reads, for example, "statsmodels ETSModel, AICc over the 15-model grid", so no report claims StatsForecast.

**`ets_auto`.**
- error ∈ {add, mul}; trend ∈ {none, add, add damped}; seasonal ∈ {none, add, mul}.
- A multiplicative error or season is used only when every window value is > 0.
- ETS(A, ·, M) is excluded, forecast::ets's restricted set (Hyndman, Koehler, Ord & Snyder 2008 *(mem)*). There is no
  multiplicative trend.
- A season needs 2 ≤ m ≤ 24 and `n_train ≥ 2m`.
- The grid holds at most 15 models. Selection is by AICc on each origin's window, and ties go to the earliest in the
  enumeration order.

**`arima_auto`.**
- d ∈ {0, 1, 2} by repeated KPSS at 5 % (Hyndman & Khandakar 2008).
- D ∈ {0, 1}: D = 1 iff the STL seasonal strength is ≥ 0.64 (feasts' `unitroot_nsdiffs` *(mem)*).
- p, q ∈ {0, 1, 2}, and P, Q ∈ {0, 1} when 2 ≤ m ≤ 24.
- A constant when d + D ≤ 1.
- That is at most 36 models, by AICc, with ties to the earliest.

**Failures.**
- A fit that fails or does not converge leaves the AICc table and is counted in `family`.
- If every fit fails, the model is `status: failed` with its reason. Since it is required, fc.baselines_present retries;
  this is named, never silent.

**Why the intent holds.**
- AutoETS and AutoARIMA mean "the AICc-best model in the class, refitted per origin". The stepwise search is a speed heuristic
  that can miss that optimum (Hyndman & Khandakar 2008). An exhaustive bounded grid finds the optimum inside its bounds.
- The narrower bounds (auto.arima's maxima are p, q ≤ 5 and P, Q ≤ 2) are the named difference. The CPU fit is unmeasured
  (§18.7).

**The sMAPE term.** It is 0 when y = ŷ = 0. That is a convention: Hyndman & Koehler 2006 note that sMAPE is undefined there.
The report names it whenever any term hit it, with the count in `details`.

#### Q9. Drop `fc.rolling_origin_used` from candidates

**Ruling: accepted (E3).**
- The baselines' entry (abort) ties their origins to the spec, and `fc.same_windows_as_baselines` ties the candidates'
  origins to the baselines'. Equality is transitive, so the second entry adds no evidence.
- Neither check can see what a model was trained on (no refit), so neither is a leakage control.
- A candidate on the wrong windows is an analyst protocol error. It should retry and then `degrade:baselines_only`, which is
  named and bannered; an abort is wrong for it.
- No second id is needed.

#### Changes to 18.3-18.8 (each with its failing case)

- **C1.** `fc.beats_seasonal_naive` uses `BEAT_SE = 2` (Q1).
  - Failing case: on trap 11's process, 9.8 % of runs claim structure at 1 SE (1.6 % at 2 SE).
  - Trap 11's twin fixture must beat every benchmark by more than **2** SE.
- **C2. Golden 1 adds `drift 0.5`** (§18.8; the knob exists).
  - Failing case: at the drafted params the oracle passes 96.6 % at 1 SE, under §18.8's own 99 % claim, and 75 % at 2 SE.
    The numpy proxies pass 39.8 % at 1 SE.
  - With drift 0.5: oracle 100 % of 2,000 seeds at 1, 1.5 and 2 SE, proxies 100 % of 300 seeds, and golden 1's
    `n_windows` stays 6.
  - The oracle test asserts at least 99 % of 200 seeds at `BEAT_SE`.
- **C3.** Conformal intervals use Q2's step-normalised score (the draft's pooling of raw errors goes).
  - The check recomputes the deliverable bounds, rule (iv) is not applied to conformal, and `interval_method` follows the
    pre-registered rule.
  - Failing case: trap 11's process with the drift forecaster has 80 % intervals covering 98.9 % at step 1 and 65.3 % at
    step 12.
- **C4.** The band for model intervals is `max(tolerance, 1.645·√(ℓ(1−ℓ)/W))`.
  - Failing case: on trap 11's process, perfectly calibrated Gaussian intervals warn on 38.6 % of runs at ±0.1.
- **C5.** `dq.outlier_share` becomes `fc.outlier_share`, with Q5's remainder rule.
  - Failing case: the drafted Hampel warns on 100 % of clean trap 11 series (14.6 % flagged) and flags 0 % of 8σ spikes on
    golden 1.
- **C6.** Guerrero is end-aligned with tolerant argmin acceptance, and the full-history λ is verified at forecast.
  - Failing case: two grid λ whose CV differ by 1 ulp fail an analyst whose arithmetic is correct.
  - Second failing case: a full-history λ chosen freely passes today.
- **C7.** `e_min = max(h, 2m, m + 8)` and the default `W` formula change as in Q6.
  - Failing case: n 40, m 12, h 4 gates, although W 4 fits.
- **C8.** An inferred m must satisfy `n_obs ≥ min_seasons·m`.
  - Failing case: 500 daily points with m 365. This is an analyst error caught by a gate, which joins L4.
  - I now **support L4's split**: a retry-class `fc.diagnostics_traced` for the arithmetic and analyst-choice conditions,
    with `fc.regular_frequency` kept for the owner-facing gap, duplicate and grid rules.
- **C9.** `ensemble_mean`'s members are pre-registered as exactly `[ets_auto, arima_auto, theta]`. If any is not `ok`, the
  ensemble is `failed`; members are never re-picked.
  - Failing case: "the top baselines" picked on the backtest that then scores them is a fork.
  - On trap 11 it raised the 1-SE false-pass rate from 9.0 % to 10.5 % (400 seeds; at 2 SE both are about 1 %, within
    noise). The effect is small, but the fork is real.
- **C10.** Conformal ranks use exact rationals, `Fraction(str(ℓ))`.
  - Failing case: ℓ 0.035 at N 199 gives 8 in floats and 7 exactly. There are 197 mismatches over 999 three-decimal levels
    × N ≤ 1,000, and none at 0.8, 0.9, 0.95 or 0.99.
- **C11.** `ts_forecast_checks.v1` gains `model_spec`, and K is derived from it (Q3).
  - Failing case: an analyst stating K = 0 for a SARIMA(2,1,1)(1,1,1) turns a warn into a pass.
- **C12. Golden 1's `expect.checks` leaves out the three warn-class statistical ids.**
  - The ids are `fc.residual_autocorrelation` (a 5 % test by construction), `fc.interval_coverage` (0-0.2 % measured on golden 1) and
    `fc.outlier_share` (2 % measured).
  - Asserting `pass` on one seed is the seed-dependent truth §7 forbids.
  - Their rates are pinned in the generator's oracle test instead.
- **C13. Doc and text.**
  - EVALUATION §4 row 11 and cookbook :316-319 change as in Q1.
  - The cookbook's "widen by conformal scaling" (:333) becomes "intervals are model-based when their backtest coverage is
    inside the band at every level, else step-normalised conformal; the report says which".
  - `ts_diagnostics.v1` `outliers.method` becomes `remainder_mad`.
  - No new error code is needed: `metric_undefined`, `forecast_checks_invalid` and `lags_too_few` are already in §18.3's
    list.

**Unchanged, confirmed.**
- §18.3's grid order, scores, gap handling and origin formula; the 1-SE selection rule as pre-registered; the sMAPE
  convention; Q7's gate; Q9's drop.
- §18.7: these rulings add no step and no entry, and C5 is a rename.

**Scripts** (tmp/w30_q/): ranks.py, models.py, gate_sim.py, oracle_sim.py, g1trend.py, conf_sim.py, conf_sim2.py,
conf_sim3.py, conf_sim4.py, hampel_sim.py, hampel_sim2.py, last.py, each with its `*_out.txt`. No pytest was run, because the
task named no test paths.

### 18.14 Erratum (2026-11-30, the lead, checkpoint C1): the threshold check binds the locked rule; the recipe check's fixture profile

1. `model.threshold_from_validation` (17.5's table; amends the rows at lines 3841, 4223 and 4415, which bind `choice: $artifact.final_choice`
   only) now also binds `rule: $args.rule` and `cost_ratio: $args.cost_ratio`, both defaulting to null on the entry. A cookbook
   passes the pre-registered values (`ml.tabular_classification` 1.5.0: `$prereg.threshold_rule`, `$prereg.cost_ratio`). With a rule the
   check fails when `threshold.rule` differs from it and, for `cost`, when `threshold.cost_ratio` is not exactly the locked
   (positive) ratio; with `rule` null nothing is compared and the message says so. `final_choice.v1`'s `threshold.rule` is
   the enum `f1_max`, `youden`, `cost`.
2. The recipe check's `table_no_row` rule (section 9.2, which names 8.3 (b)'s table rule) reads the cookbook's own fixture profile
   `contracts/golden/data_profile.<cookbook id>.json` when that file exists, else the shared `contracts/golden/data_profile.v1.json`;
   an explicit `profile` argument still serves every recipe. `data_profile.ml.tabular_classification.json` is the kernel profile
   of that cookbook's known-signal golden table.

### 18.15 Erratum (2026-11-30, the lead, checkpoint C1, L-167): a masked `DSA_CHECKS` line; `split_spec.v1`'s fields in the pack text

1. §3 step 3 said the `DSA_CHECKS` line survives `mask_pii` because it holds only ids, statuses and hex; the "not verified"
   note in the bake-off section left that open. Live demo (c) showed otherwise: under `redacted` presidio read the line as
   `DSA_CHECKS {"<ORGANIZATION>"}`. Step 4 now reads: under masking, one line holding a mask token (`<[A-Z][A-Z_]*>`, the
   replacement `dsa_kernel.pii.mask` writes) is not compared at all, and `checks.json`, bound by the collected sha256, alone
   gives the ids and statuses; every other line failure is still `checks_output_invalid: line`. Unmasked rounds are unchanged.
   Code: `tools/check_tools.py` (c5, 21c7339).
2. `ml.validation_design` 1.1.0 → 1.1.1 (amends the split_spec.v1 entry of the L-33 bump): no cell can read a pack's template,
   so step 6 of the pack text now names every field `split_spec.v1.schema.json` requires (`schema_version`, `method_choice`,
   `scheme`, `n_splits`, `repeats`, `tuning`, `holdout`, `holdout_fingerprint`, `holdout_fingerprint_basis`,
   `fold_assignment_digest`, `checks`, `seed`) and its optional ones; `test_wave1_ml` fails when a required field is missing
   from the text. The template is unchanged.
3. `ml.evaluation` 1.0.0 → 1.0.1, the same cause: demo (c) run 3 passed `split` and `features`, then its `baselines` output
   read `{"baseline_metrics": [{"model": ...}]}` where `cv_metrics.v1` has `models: [{name, ...}]`, so
   `model.implausible_score` gave `metrics_invalid` and the step gated for review. §1 of the pack text now names every field
   `cv_metrics.v1`, `final_choice.v1` and `classification_metrics.v1` require, at every depth; `test_wave1_ml` fails when one
   is missing. Templates and checks unchanged.
4. Named gap C1-G2, not fixed here: under `redacted` the checks.run filter (M5a §7.3) withholds a `schema.json` message, whose
   text is template-only, so a fix round learns nothing about which field failed. A change needs a security review.

### 18.16 Erratum (2026-11-30, the lead with the owner's go, checkpoint C1, L-167): `final_choice.v1` takes the `prereg` echo; the calibration rule is checked

1. Compile stage 6 (M5a 4.2) gives every confirmatory analyst step with a `result.json` output the gating
   `stat.prereg_followed`, which needs a `prereg` member in one of those outputs. `finalize`'s only `result.json` is
   `final_choice`, and `final_choice.v1` was `additionalProperties: false` at the root, so no run could pass `finalize` (live
   demo (c) run 5 gated there with `no_member`). `final_choice.v1` now has an optional root `prereg` (an object: the analyst
   charter's echo of the `# prereg` line). Nothing else at any depth is added; the no-holdout-field rule stands.
2. The pre-registered `calibration_method_rule` (`sigmoid_if_pooled_oof_rows_below_1000_else_isotonic`) had no check: run 5
   fitted isotonic on 960 pooled out-of-fold rows. `final_choice.v1`'s `calibration` gains an optional `n_oof_rows` (an
   integer, at least 1), and `model.calibration_reported` takes `rule` (`$args.rule`, default null): with a rule it fails when
   `n_oof_rows` is absent or below 1, or the method is not the one the rule names for that count. The count is the analyst's
   statement, like every number in the pack (§17.5's residual). `ml.tabular_classification` 1.5.0 → 1.5.1 hands
   `$prereg.calibration_method_rule` to the check in `finalize`; `ml.evaluation` 1.0.1 → 1.0.2 names both fields in its text.
   The trap 21 twin's `final_choice` gains `n_oof_rows: 1600` (2000 rows minus the 400-row holdout, no purge).
