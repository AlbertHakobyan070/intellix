# M3a — the compiler half of M3: notes

Branch `claude/milestone-m3a-e855a0`. Track M3a of `docs/blueprints/SCHEDULE.md` (amendment A1): work packages M3-1,
M3-3, M3-8, then M3-2 of `docs/IMPLEMENTATION_PLAN.md` §M3. Contract: `docs/contracts/M3a.md`.

Base: `milestone/M0` at `94b18f3` (fast-forward), then M1's reviewed contract (`claude/milestone-m1-7bda7d` at
`ff86b4c`, which contains `d36bc64`) merged as `be5a877`. The base for `review-milestone` is the merge commit of M1's
build into `claude/milestone-m3a-e855a0`, so that the review sees only M3a's changes (the lead's L-28,
2026-11-03T20:45Z).

Status: contract frozen after a pre-build review, amended after a third and a fourth check, then amended for the lead's
L-30 to L-41. Wave 1 (M3-1, M3-3 and M3-8) is complete on the side branch `claude/m3a-wave1` at `75fb78d`, with
`milestone/M0` at `857eee5` merged as `3364d8a`. Each package was reviewed and fixed, and the decisions this took are
below (up to M3a-D51). Wave 1 was merged into `milestone/M0` at `42bc1d4` (L-58). Wave 2 (M3-2) is being built: see
"Wave 2" at the end.

Mutation passes, 2026-11-05, run one at a time. Both harnesses live in the session scratchpad and never write to the
worktree.
- M3-3's `run_mutants.py` catches 44 of its 45 real mutants. The survivor, `late-reads-first-only`, is equivalent
  under V002.
- M3-1's `mutate.py` caught 122 of 125 on `4438e3d`. The three survivors then got tests, and 17 mutations were added
  for the fixed code. On `d4491c2` it catches 142 of 142.

## Working rules from the lead (2026-11-03)

- Never run `docker compose` without `-p <own project>`: `compose.yaml` is `name: dsagents`, the owner's live stack, and
  after the M1 merge a bare command recreates `dsagents-postgres-1` and kills the reconciler's live run (until about
  2026-11-04T14:15Z). M3a is pure code: its agents run no `docker compose` and build no image. A containerised check,
  if one is ever needed, follows M1 §10.3/§12: tag `dsa/core:m3a-check`, `-p dsa-m3a-check` on every command, one
  invocation with a trap teardown.
- At most four agents at a time. Do not touch `dsa-reconciler-run`, `dsagents-postgres-1`, the role
  `dsa_bakeoff_runner` or `prototypes/`. No Docker Desktop restart, no `wsl --shutdown`. Migrations only in 0030-0034.
- **Wave 1 on a side branch (the lead's L-29, 2026-11-03T20:50Z).**
  - M1's `d08abe8` holds every M1 work package except M1-5 (events), and no M3a package imports `ds_agents.events`.
  - Wave 1 (M3-1, M3-3 and M3-8) is built on the local side branch `claude/m3a-wave1`, made from `b5dfad7` with M1
    merged at `d08abe8` (`7ee9cf5`). It is never pushed, and `claude/milestone-m3a-e855a0` stays at `b5dfad7`.
  - When M1's build commit lands, it is merged into `claude/milestone-m3a-e855a0` first; that merge commit is the
    review base (L-28). Then this side branch is merged in, and the suite runs again on the merged tree before Wave 2.
  - A fourth-check change to the contract is committed on the side branch, where the build reads it.
- **Tests and Docker until M1's build is merged (L-29).** Tests run as `uv run pytest -q -m "not live and not pg"`:
  after the `d08abe8` merge, the default run also selects M1's pg tests, which start or reuse the `dsa-test-pg`
  container that M1's own runs share. No Docker command of any kind runs in this worktree, and `docker compose` least
  of all: the worktree now carries M1's `compose.yaml`, and the reconciler's live run needs `dsagents-postgres-1`
  until about 2026-11-04T14:15Z (L-20). Every build agent's prompt carries both rules.
- **Ownership and amendments (the lead's L-38 and L-40, 2026-11-03T23:25Z).** M1 narrows its `tests/engine/**` and
  `tests/plan/**` globs to its own files (M1-D36), so `tests/engine/test_schedule.py`, `test_schedule_props.py` and the
  Verify phase's `test_compile_schedule.py` are M3a's. Contract amendments are committed on `claude/m3a-wave1`, on its
  tip, never on `claude/milestone-m3a-e855a0`, and each gets a narrow read-only check before Wave 2. Until the side
  branch merges, its tip is M3a's contract of record, which the lead's M2b and M3b relays cite.
- **Memory hold (the lead, 2026-11-04T01:31Z).** It lasts until the lead lifts it, after the reconciler's run ends
  (about 14:15Z) and the PC restarts. The PC was out of RAM, and an NTFS nonpaged-pool leak grows with file churn.
  - No mutation testing.
  - At most one pytest process at a time, on targeted test files, with no `-n` or xdist.
  - No new Workflow or parallel agents that run tests.
  - No `uv venv` and no pip installs.

  Code and doc work and single targeted test runs continue. The Wave 1 workflow (`whnu35jnq`) was stopped at 01:32Z,
  and Wave 1 continues with one agent at a time.

## Decisions taken without the owner, and why

The owner delegated decisions on 2026-11-03 (via the lead session, `docs/notes/DECISIONS.md`). Each entry gives when
it was taken (UTC), the decision, the alternatives, why with evidence, how to reverse it, and the owner's review.

### M3a-D1 — The branch starts from `milestone/M0`, not from `main`

- **When:** 2026-11-03T12:55Z.
- **Decision:** fast-forward the worktree branch from `main` (`6e428d2`) to `milestone/M0` (`94b18f3`), then merge
  `claude/milestone-m1-7bda7d` as the brief asked.
- **Alternatives:** merge only the M1 branch.
- **Why:** the brief says the worktree is cut from `milestone/M0`, but the app cut it from `main`. The M1 branch was cut
  at `39dc3e2`, before `SCHEDULE.md`, ADR-0010 and `DECISIONS.md` landed on `milestone/M0`, and the brief names all
  three. `main` is an ancestor of `milestone/M0`, so the fast-forward rewrites nothing. `uv lock --check` passes after
  both merges.
- **Reverse:** nothing to undo; the merged commits are already upstream of every track.
- **Owner review:** open.

Decisions D2-D34 were taken while freezing `docs/contracts/M3a.md`, all at **2026-11-03T14:40Z** unless an entry says
otherwise. Each points to its contract section. A pre-build review then amended D7, D9, D11, D13, D16, D17, D19, D21,
D26, D27, D29, D30, D31 and D34, and added D35-D40, at **2026-11-03T18:00Z**. The original entries stand as written,
and "Amendments after the pre-build review", at the end, records each change. A second re-check amended D12, D16,
D29, D31 and D39 again and added D41-D43, at **2026-11-03T18:45Z** ("Second re-check after the amendments"). A third,
narrow check amended D9, D16, D27, D29, D31, D38, D41, D42 and D43 and added D44, at **2026-11-03T20:35Z** ("Third
check before the build"). A fourth check amended D9, D16, D31, D38 and D43 and added D45, at **2026-11-03T21:35Z**
("Fourth check before the build"). The lead's decisions L-30 to L-41 amended D19, D21, D22, D25, D31 and D38 and added
D46-D48, at **2026-11-04T00:35Z** ("The lead's decisions L-30 to L-41"). A fifth check of `17bc924` and `e0ea60b`
amended D19, D22, D25, D31, D36, D47 and D48, at **2026-11-04T01:50Z** ("Fifth check before Wave 2"). M3-3's second
code review led to clarifications of D16, D29 and D30, at **2026-11-04T01:55Z** ("Clarifications from M3-3's second
review").

### M3a-D2 — The workflows run as limited copies, with one commit per work package (§10)

- **Decision:** run copies of `build-milestone` and `review-milestone` that start at most four agents at once.
  - The copy's Scope phase transcribes the frozen §10 instead of re-deriving the contract.
  - Every work package is committed on its own when its review loop ends.
  - The Close phase keeps this decisions section.
- **Alternatives:** the saved scripts as they are. Those start six review dimensions in parallel and make one commit at
  close.
- **Why:** the brief caps agents at four and asks for a commit at every WP boundary.
- **Reverse:** run the saved scripts.
- **Owner review:** open.

### M3a-D3 — Content is normalised before any digest (§2.1)

- **Decision:**
  - strict UTF-8, with a BOM refused;
  - CRLF becomes LF, and a lone CR is refused;
  - cookbooks must be NFC;
  - the same rule applies to every text file in a pack, chosen by suffix.
- **Alternatives:**
  - hash raw bytes, as `decision_table.py` does;
  - add a repo-wide `.gitattributes` with `eol=lf`.
- **Why:** the repo has no `.gitattributes`, the PC has `core.autocrlf=true`, and the working tree is CRLF while the
  index is LF. `test_selector.csv` hashes to `b1d1108f…` here and `2f0fb888…` in git, so raw-byte digests differ
  between this PC and CI and break plan determinism. A `.gitattributes` is a repo-wide file outside M3a's ownership,
  and it would not protect a checkout made some other way.
- **Reverse:** hash raw bytes and add `.gitattributes`. Every pinned digest changes.
- **Owner review:** open.
- **Follow-up:** the content track updates `skills/_shared/decision_table.py` to the same rule.

### M3a-D4 — A strict YAML subset, and `pyyaml` becomes a runtime dependency (§2.2, §9)

- **Decision:**
  - YAML 1.2 core scalars, with no timestamps;
  - `yes`, `no`, `on` and `off` stay strings;
  - anchors, aliases and explicit tags are refused;
  - duplicate keys and non-string keys are errors;
  - line numbers are file lines;
  - `pyyaml>=6,<7` moves from the dev extra to `dependencies`.
- **Alternatives:**
  - plain `yaml.safe_load`;
  - `ruamel.yaml`, which is not in `uv.lock`.
- **Why:** `safe_load` on the shipped cookbooks gives `True` keys for `on:` and `datetime.date` values, and M1's `jcs`
  rejects both (checked with PyYAML 6.0.3). It also silently keeps the last of two duplicate keys. The compiler runs in
  the image, which installs no extras.
- **Reverse:** loosen the resolvers. Changing the dependency line touches only `pyproject.toml` and the lock.
- **Owner review:** open.

### M3a-D5 — Exact digest formulas, and the table key is the basename (§2.8)

- **Decision:**
  - a cookbook digests as `digest({front_matter, body})`;
  - a pack digests as `digest({"files": [[path, sha256], …]})`, skipping caches;
  - a table digests as the sha256 of its normalised bytes;
  - a table key is the file basename, which must be unique across loaded packs (L013).
- **Alternatives:**
  - concatenate the front matter and the body bytes;
  - a pairwise Merkle tree;
  - key tables by `<pack>/<file>.csv`.
- **Why:** COOKBOOKS §7 leaves the exact bytes open. The reference evaluator keys by basename and writes
  `rule_or_rationale = table:<basename>@…` (decision_table.py:205, :314), and M1-D4 keeps its record unchanged.
- **Reverse:** a new formula changes every pin. Pack-qualified keys need the reference changed too.
- **Owner review:** open.

### M3a-D6 — Schemas live in `contracts/schemas/` (§9)

- **Decision:** `cookbook.v1.json` and every other M3a model schema go under `contracts/schemas/`, following M1 §2.7.
- **Alternatives:** `contracts/cookbook.v1.json`, as TRD stage 2 and IMPLEMENTATION_PLAN say.
- **Why:** this is M1's frozen rule for every later frozen model. `contracts/<schema_id>.json` is reserved for artifact
  schemas (M1 §2.1).
- **Reverse:** move the file. The docs keeper syncs the TRD and the plan text.
- **Owner review:** open.

### M3a-D7 — The `$` grammar: interpolation, arithmetic, unknown roots (§2.3)

- **Decision:**
  - a reference is a whole string;
  - `$params.<name>` inside a longer string is interpolated, as JCS text for non-strings;
  - compile-time arithmetic over `$params` is allowed in budgets and also in tool and check `args`;
  - `$diagnostics` and any other unknown root is L007.
- **Alternatives:**
  - forbid interpolation, which breaks ab_test's hypothesis `claim`;
  - allow arithmetic in budgets only, as COOKBOOKS §2.2 does, which breaks `3 * $params.horizon` in the ts cookbook;
  - accept `$diagnostics` as an alias.
- **Why:** the shipped cookbooks use the first two. Both are resolved at compile time from params, so they stay data,
  not code. `$diagnostics` has no definition anywhere, and guessing what it means would put an undefined binding into
  plans.
- **Reverse:** tighten the grammar. The content then needs fixes.
- **Owner review:** open.
- **Follow-up:** COOKBOOKS §2.2 is synced at close.

### M3a-D8 — `PlanRevision.params` is namespaced by cookbook id (§4.4)

- **Decision:** `params = {<cookbook id>: {<param>: value}}`, defaults and nulls included.
- **Alternatives:** a flat map, which collides: `metric` exists in three cookbooks; prefixed keys.
- **Why:** M1 types the field as `dict[str, Json]` and leaves the shape to M3. Nesting needs no new rule for names.
- **Reverse:** flatten with a prefix. Digests change.
- **Owner review:** open.

### M3a-D9 — A parameter question is a compile-time question, not a plan step (§4.3)

- **Decision:** a `gate` step of kind `question` whose fields are all params of its cookbook asks those params through
  `NeedsAnswers`, and is dropped once they are answered.
- **Alternatives:**
  - a run-time gate step, then a recompile into a new revision. That can loop, and it races the steps downstream;
  - rewrite the `$params` references downstream into late `$steps` references.
- **Why:** `db.select_engine`'s `elicit` fills params that `select` reads at compile time (`$params.*`). COOKBOOKS §9.2
  already has missing params "become question cards; compilation waits for the answers". M1's `OwnerAsk.fields` reads
  "the param NAMEs the answer fills". One mechanism covers both.
- **Reverse:** keep such steps in the plan and add a recompile rule in the scheduler.
- **Owner review:** open.

### M3a-D10 — The T1 path is the whole cookbook, under `run.tier`, checked by V012 (§3, §5)

- **Decision:** at T1 the selected cookbook compiles with `run.tier == "T1"` in the condition context. A cookbook offers
  a T1 path by guarding its other executor steps, and V012 enforces exactly one executor. `t1_selection` picks the
  top stable T1 candidate deterministically.
- **Alternatives:** a new front-matter key naming the single T1 step.
- **Why:** D8 says T1 is "one cookbook step" and TRD says "single-step entry", but no key exists. `run` is already a
  condition root (M1 ROOTS). The three exemplars that claim T1 have 2-5 executor steps, so they fail V012 until the
  content guards them (M4b owns the T1 cookbooks).
- **Reverse:** add the front-matter key additively.
- **Owner review:** open.

### M3a-D11 — Implicit bindings from references; no inserted profile step (§4.4)

- **Decision:**
  - every `$inputs`, `$steps` and `$profile` reference in `args`, check `args` or a late `when` adds an input binding
    and a dependency;
  - `$profile` needs the cookbook's own `profiler.profile` step;
  - the compiler inserts no profile step.
- **Alternatives:**
  - leave references unbound. Then `step_key` would not cover what a step reads, and the memo could reuse a stale
    result. 7 shipped tool steps read artifacts only through references;
  - insert a profiler step when one is missing, as TRD stage 3 and COOKBOOKS §9.4 suggest.
- **Why:** M1's `step_key` hashes only the bound inputs (M1 §2.5). Inserting a profile step needs `DataProfile` caching,
  which belongs to M4b, and every shipped cookbook that profiles has its own step.
- **Reverse:** M4b may add insertion, additively.
- **Owner review:** open.

### M3a-D12 — Compile-time tables are recorded; ties stay with the cookbook (§4.3)

- **Decision:**
  - a `tables.evaluate` step whose inputs are all known at compile time is evaluated then;
  - the result goes into `PlanRevision.choices`, and the step carries `choice_id`;
  - a recorded owner or LLM choice replaces the table's record when it passes validation;
  - M3a makes no compile-time `method.select` call.
- **Alternatives:**
  - leave every table to run time, so the plan gate shows no choice;
  - resolve ties in the compiler, which would resolve `db.select_engine`'s tie twice, since its `resolve_tie` step
    does the same.
- **Why:** TRD stage 4 records compile-time choices so the plan gate shows them, and M1-D25's step key covers a step's
  choices. Only `db.select_engine`'s `select` qualifies today.
- **Reverse:** M5-3 adds `NeedsChoice`.
- **Owner review:** open.

### M3a-D13 — Where the critic runs (§4.5, §6.3)

- **Decision:**
  - `critic.plan` runs in the plan lifecycle before the plan gate, and is not a step;
  - `critic.results` is each step's in-step `CriticSpec`;
  - `critic.grounding` is a step inserted at T2+ that depends on every deliverable producer;
  - the scheduler opens the report gate after it. The default is approve after 24 h if the critic passed; otherwise the
    gate never expires.
- **Alternatives:** three inserted steps (TRD stage 6 reads that way); a report gate at T1.
- **Why:** SPEC §5's lifecycle runs the critic plan pass before approval, while `schedule()` receives an already
  approved plan. The results pass is part of TRD's step runtime (item 4). The report-gate defaults come from the TRD
  Gates table.
- **Reverse:** insert `critic.plan` or `critic.results` steps additively.
- **Owner review:** open.

### M3a-D14 — Which gates policy adds (§4.5)

- **Decision:**
  - one `approve_l3` before-gate per step with an L3 tool;
  - a free step gets a `review` after-gate and may use L2 at most;
  - L2 is listed at the plan gate;
  - L4 gets a `confirm_l4` per action at run time.
- **Alternatives:** `approve_l3` grouped across steps; free steps allowed at L3.
- **Why:** `Step.gate` holds one `GateSpec` (M1 §2.3). TRD says L4 gates are "runtime, per destructive action". A step
  the planner wrote with external writes would need two gates on one step.
- **Reverse:** widen `Step.gate` (M1, through an ADR) or relax V013.
- **Owner review:** open.

### M3a-D15 — Resource classes by rule (§4.5)

- **Decision:** the first rule that holds decides:
  1. a gate step gets `interactive`, and holds no capacity;
  2. an `argus.*` grant gets `argus`;
  3. T1 gets `interactive`;
  4. everything else is `batch`.

  The compiler never assigns `gpu`.
- **Alternatives:** an authored resource field.
- **Why:** TRD says only that classes "are assigned". The hints are: "interactive reserved for T0/T1", "research steps
  run on the argus queue", and the prototype's "gates hold no slot". No content needs gpu yet.
- **Reverse:** change the rule. Step keys are unaffected (`resource` is excluded from them).
- **Owner review:** open.

### M3a-D16 — The lock point, `confirmatory`, and the lock revision (§4.5, §6)

- **Decision:**
  - the lock step is the `requires_lock` step; otherwise the first `agent_task` that depends on every step a `$steps`
    value of the pre-registration names; otherwise the first analyst `agent_task`;
  - that step and its descendants are confirmatory;
  - at the lock step, `schedule()` emits `LockPreregistration`. The applier builds `lock_revision()`, which replaces
    the `$steps` strings with fact values, and applies it as the next revision with no new plan gate;
  - at most one confirmatory cookbook per plan.
- **Alternatives:**
  - COOKBOOKS §1.2's default, "first analysis-desk agent_task after every decision step", which picks the wrong step
    in all three confirmatory exemplars;
  - resolve the values in place without a revision;
  - gate the lock revision.
- **Why:**
  - the plan gate already showed which fields are locked and where each value comes from. The lock only fills them in
    mechanically, which is not a deviation;
  - a new revision makes confirmatory step keys cover the resolved values;
  - the plan has one `Preregistration` (M1).
- **Reverse:** gate the lock revision in M3-6.
- **Owner review:** open. It touches CLAUDE.md's "pre-registration is locked at the plan gate": the fields and their
  sources are locked there, and the values derived from upstream steps are filled in at the lock point.

### M3a-D17 — Budget rules (§4.6)

- **Decision:**
  - **Required fields.** Agent-run steps author `usd`, `tokens` and `wall_s`.
  - **Defaults.** A tool step defaults to `usd 0`, `tokens 0`, `wall_s 120`, `tool_calls 1`. A gate step is zeros.
  - **Run caps:**
    - `usd` = min(the sum of the cookbooks' tier usd, the tier cap);
    - `wall_s` = min(the sum of the cookbooks' tier wall_s, D8's wall cap);
    - `tool_calls` and `sandbox_cpu_s` = the tier caps;
    - `tokens` = the sum over steps.
  - **V011.** Sums, or the critical path for wall time, must be ≤ 0.85 × cap.
  - **Data-size factor.** 1.
- **Alternatives:**
  - take the cookbook's budget as the cap, even above the tier cap;
  - sum wall time across steps instead of taking the critical path.
- **Why:**
  - content must never raise a CONSENSUS D8 cap;
  - parallel steps overlap in time;
  - TRD's "data-size factor" is defined nowhere;
  - M1 makes tool steps' `tool_calls` default to 30, which alone would exceed 0.85 × T1's cap of 30.
- **Reverse:** change the formulas. V011 results change.
- **Owner review:** open. ab_test and ts at T1 exceed the T1 caps as written.

### M3a-D18 — The p90 → p80 conversion (§4.6)

- **Decision:**
  - `p80 = p50 · (p90/p50)^(z.80/z.90)`, computed in `decimal`;
  - the constants are pinned as `0.8416212335729143` and `1.2815515655446004`;
  - the result passes through `round_computed`;
  - `p50 = 0` requires `p90 = 0`.
- **Alternatives:** linear interpolation; `statistics.NormalDist` at run time.
- **Why:** D12's prior is lognormal. `NormalDist` gives last digits that differ from the tabulated values, so the
  constants are pinned for determinism. M1 assigns the conversion to M3.
- **Reverse:** a new formula changes ETA priors and digests.
- **Owner review:** open.

### M3a-D19 — Pins, `seed_root`, the engines pin (§4.7)

- **Decision:**
  - pins cover only what the plan uses;
  - `seed_root` is the first 52 bits of `digest({params, inputs})`;
  - the engines pin is `digest(snapshot without resolved_at)`.
- **Alternatives:**
  - pin every loaded pack;
  - a random seed;
  - a seed from the plan digest, which would be circular;
  - hash the whole snapshot.
- **Why:**
  - an unrelated pack's edit must not change a plan;
  - the seed is defined nowhere, and it must be equal across runs of the same request (the determinism gate);
  - `resolved_at` is the wall clock (registry.py:345), so every resolution would pin differently.
- **Reverse:** change the formula. Digests change.
- **Owner review:** open.

### M3a-D20 — Agent profiles and tool levels come from TRD §Security (§4.2)

- **Decision:** `policy.v1.json` transcribes TRD's agent profiles and level table verbatim. Five tools in the profiles
  have no listed level and are levelled by D17's definitions: `memory.search`, `ask_owner`, `knowledge.ask` and
  `evidence.lookup` are L0 ("read and compute"), and `evidence.write` is L1 ("write the project workspace").
  `sandbox.exec.*` is L1, the conservative choice.
- **Alternatives:**
  - leave those tools unlevelled. V006 would then fail every agent step that uses them, including the inserted
    `critic.grounding`;
  - wait for M3-4's registry or M5-1's profiles.
- **Why:** V005 and V006 need data before M3b and M5 exist. The levels follow from D17's own definitions, not from
  guesses about the tools' internals.
- **Reverse:** M3-4 or M5-1 supply replacements through `PolicyContext`.
- **Owner review:** open.

### M3a-D21 — V015 and V016 (§5)

- **Decision:**
  - **The roles table.** A step's roles come from a step-to-roles table (CONSENSUS §3 "Used by").
  - **Grounding.** A binding's grounding provider counts for locality.
  - **Cloud models.** Model ids ending in `:cloud` or `-cloud` count as cloud, whatever their provider's locality.
  - **Retention.** V016 matches `claude-fable-*` and `claude-mythos-*`.
- **Alternatives:**
  - primaries only;
  - ignore grounding;
  - match Fable 5.1 only, as TRD says.
- **Why:**
  - the facade grounds before it checks data policy (llm.py:243-252), so grounding is a leak path;
  - F-01 (DECISIONS) records that `:cloud` Ollama models report `local`;
  - Anthropic's retention-required "Covered" set is Fable 5, Fable 5.1, Mythos 5 and Mythos 5.1.
- **Reverse:** narrow the rules.
- **Owner review:** open.

### M3a-D22 — Validator names and codes (§4.8, §5)

- **Decision:**
  - the error type is `PlanViolation{code, step, message}`;
  - `C0xx` codes are for compile issues and `W001` for the deprecated banner;
  - three new codes: V017 outcome-blind profiling, V018 late references, V019 sandbox images;
  - V004 is checked at link time.
- **Alternatives:**
  - TRD's `ValidationError`, which collides with pydantic's;
  - fold the new rules into existing codes.
- **Why:**
  - COOKBOOKS §1.2 and EVALUATION trap 16 require the outcome-blind rule, and late references need checking;
  - a sandbox step needs a pinned image for its step key;
  - `InputBinding` carries no kind, so V004 cannot run on the plan alone.
- **Reverse:** rename. The codes are additive.
- **Owner review:** open.

### M3a-D23 — Two rules are not enforced (§5)

- **Decision:** COOKBOOKS §9.6's "every output consumed or a deliverable" is not enforced, and `column_ref` existence is
  checked at run time.
- **Alternatives:** enforce both.
- **Why:**
  - 7 shipped outputs, mostly figures, are by-products;
  - the plan carries no column names before the profile exists.
- **Reverse:** add V-codes later.
- **Owner review:** open.

### M3a-D24 — Compile results; fields left out of `PlannerSelection` (§3, §4.1)

- **Decision:** `CompileResult` is `Compiled | NeedsAnswers | Invalid`. `PlannerSelection` has no `include_optional`
  and no `preregistration_draft`.
- **Alternatives:** TRD's full sketch, including `NeedsChoice`.
- **Why:**
  - no document gives `include_optional` or `preregistration_draft` any meaning;
  - a field without semantics would be ignored silently;
  - M3a makes no compile-time `method.select` call (D12).
- **Reverse:** M5 adds them with defaults.
- **Owner review:** open.

### M3a-D25 — The shape of `RunState` (§6.1)

- **Decision:**
  - per-step attempts across revisions;
  - `facts`: artifact JSON for late conditions;
  - a memo limited to the run and its fork ancestors;
  - `attached` refs, to resume orphaned attempts;
  - questions, `replan_pending` and no `running_by_resource`.
- **Alternatives:** TRD's sketch, with one `StepState` per step and no revision or key.
- **Why:**
  - rule 8 and capacity need the revision, key and resource of each attempt;
  - a late `when` needs values while `schedule()` stays pure;
  - the global `step_memo` index would reuse results from unrelated runs;
  - the prototype resumes attempts that have no local task (kernel.py:177-197).
- **Reverse:** reshape the model. It is frozen for M3b.
- **Owner review:** open.

### M3a-D26 — Attempt numbers and the failure vocabulary (§6.1)

- **Decision:**
  - attempt numbers are unique per `(run, step)` across revisions, as ADR-0011 records;
  - `max_attempts` counts failed attempts within the current revision;
  - one `Failure` vocabulary, which also fixes the shape of `step_attempts.error`.
- **Alternatives:** restart attempt numbers per revision, as the prototype does.
- **Why:**
  - restarting would collide with journal rows from an earlier revision;
  - `RetryPolicy.on` needs failure classes.
- **Reverse:** none without an ADR, since ADR-0011 depends on it.
- **Owner review:** open.

### M3a-D27 — Deterministic gate and question ids (§6.4)

- **Decision:** scheduler gates and `AskOwner` questions get ids of the form `gate_`/`q_` plus 26 Crockford symbols
  taken from the sha256 of `run|slot`. These are ULID-shaped (the first symbol is 0-7) but carry no time.
- **Alternatives:**
  - a slot column plus a unique index, which needs a migration in M3b's range;
  - a slot kept inside the payload.
- **Why:** `schedule()` cannot mint ULIDs, and `core.gates` has no natural key. Hashed ids make the insert idempotent
  with no DDL change.
- **Reverse:** add a slot column in 0035-0039.
- **Owner review:** open.

### M3a-D28 — The new actions (§6.2)

- **Decision:**
  - new actions: `ExpireGate`, `LockPreregistration` and `ReadyStep`;
  - `AskOwner` asks a `core.questions` question with `retry | skip | abort`, defaulting to `abort`.
- **Alternatives:**
  - expire gates inside the driver's wait loop only;
  - add no `step.ready` source;
  - ask owners through a gate.
- **Why:**
  - `RunState.now` exists so that expiry can be decided purely;
  - AGENT_STUDIO needs `step.ready`, which means ready but not started;
  - a question is the type that carries options and a default;
  - abort keeps state and lets nothing proceed without the owner.
- **Reverse:** drop the actions. The applier changes.
- **Owner review:** open.

### M3a-D29 — Drain (§6.3)

- **Decision:**
  - drain starts nothing;
  - `waiting_gate` attempts are cancelled with failure `drained`;
  - running attempts finish;
  - drained attempts never count against `max_attempts`.
- **Alternatives:** cancel every live attempt (TRD's "plus cancels"); keep `waiting_gate` attempts alive.
- **Why:**
  - SPEC and PRD FR-64 say "the current step finishes, state is kept";
  - an owner wait can last 24 h, which would stall the drain for that long.
- **Reverse:** change the rule.
- **Owner review:** open.

### M3a-D30 — Terminal rules (§6.3)

- **Decision:**
  - **Completed:** nothing is live, every step is done or skipped, and the report gate, if the plan has one, is
    approved.
  - **Cancelled, not resumable:** a rejection blocks the rest. This is bake-off c7, which asserts `cancelled`.
  - **Failed, with a named reason:** a stall, `no_capacity`, `missing_output`, or `on_exhausted: abort`.
- **Alternatives:** TRD rule 7, "every deliverable-producing step terminal and the report gate decided".
- **Why:**
  - completing while branches still run would cancel them silently;
  - c7 is M3-7's permanent regression test.
- **Reverse:** relax the rule to deliverable steps only.
- **Owner review:** open.

### M3a-D31 — What holds capacity (§6.3)

- **Decision:** capacity counts only `running` attempts of non-gate steps.
- **Alternatives:** count every live attempt.
- **Why:** with every live attempt counted, three gate waits would block unrelated branches, which breaks the
  invariant "a gate on A never delays B". The prototype also gives gates no slot (kernel.py:142-146).
- **Reverse:** none. The invariant depends on it.
- **Owner review:** open.

### M3a-D32 — M3-8's scope, and the facade handoff (§7)

- **Decision:**
  - M3-8 adds `DriverResponse.content` and owns that one field in `base.py`;
  - it fills the field with `to_dict(mode="json")` blocks and applies the fallback echo rule;
  - it surfaces `input_transformations`;
  - the input side goes to M3-4: `normalize_messages`, `LLMResult.content`, the text projection and the scrubber
    exemption.
- **Alternatives:**
  - put the blocks in `extra`. That would write signatures into every `llm.call` event;
  - widen M3-8 to `llm.py`.
- **Why:**
  - the plan gives M3-8 only `anthropic_native.py` and its test;
  - `llm.py` has no owner in M3a;
  - M3-4 is the only consumer;
  - `to_dict` reproduces the API JSON, while `model_dump` adds `None` fields and writes `from_`.
- **Reverse:** move the field.
- **Owner review:** open.

### M3a-D33 — Map and reduce run as one attempt (§6.3)

- **Decision:** a `map` or `reduce` step is one attempt, and the runtime loops over the items.
- **Alternatives:** the scheduler fans out child steps.
- **Why:** nothing specifies fan-out ids or a join, and no content uses map yet.
- **Reverse:** add fan-out additively, with new actions.
- **Owner review:** open.

### M3a-D34 — `on_fail: degrade:<name>` is refused for now (§2.5)

- **Decision:** an acceptance `on_fail: degrade:<name>` is L004.
- **Alternatives:** map it to `degrade` and drop the name.
- **Why:** M1's `OnFail` cannot carry the name, and dropping it would degrade silently. No shipped cookbook uses it.
- **Reverse:** M1, through an ADR, or M5 adds a field for the name.
- **Owner review:** open.

## Amendments after the pre-build review

**When:** 2026-11-03T18:00Z. A read-only workflow reviewed the frozen candidate through four lenses: M1 consistency,
the scheduler, the compiler and content, and completeness. It returned 96 findings with evidence: 6 blockers, 48
major and 42 minor, about 60 once duplicates are merged. Every finding was triaged against the contract and the cited
files, and every one was acted on. The review's working copy is in the session scratchpad
(`review-findings.md`), outside the repo. A second, read-only re-check of the amended text against M1-2 as built
follows before the freeze commit. Finding ids below (F1-F96) refer to that list. Owner review is open for every entry.

### Amended decisions

- **M3a-D7 (the `$` grammar).** Strings are classified in a fixed order: a whole reference, then arithmetic, then
  interpolation, then a literal. Arithmetic now needs at least one `$params` operand and a binary operator, so
  `2026-12-15` stays a string. Every other `$` followed by `[a-z_]` is L007, `$diagnostics.n_points` included, and
  conditions are read only by `conditions.parse`. **Why:** F40 and F41: whole strings with an unknown root slipped
  through, dates evaluated as arithmetic, and `3 * $params.h` was both interpolated and arithmetic. **Alternatives:**
  an escape syntax for a literal `$` (not needed by any shipped content). **Reverse:** relax the stray-`$` rule.
- **M3a-D9 (parameter questions).** A question now asks only the fields that neither the selection nor the answers
  supply, with per-field defaults: `gate.default[field]`, else the ParamSpec default. A timeout answers each field
  with its default, or null. Stage 2 reports its first C003 or C004 before any question, checking cookbooks in
  selection order and params in name order. **Why:** F5, F43, F50 and F85: re-asking extracted values, overwriting them
  with null on a timeout, undefined defaults, and an Invalid/NeedsAnswers result that depended on dict order.
  **Alternatives:** questions win over violations (the owner then answers questions on a request that fails anyway).
  **Reverse:** swap the precedence in stage 2.
- **M3a-D11 (implicit inputs).** An implicit input whose source is already bound, under any name, adds nothing. C006
  is one name with two different sources, and a reference resolves through the input bound to its source. **Why:**
  F2, F38 and F75: `db.select_engine`'s `adr` step failed C006 at every tier although `select.db_choice` was bound as
  `db_choice_table`. **Alternatives:** require authors to name inputs after outputs (breaks the shipped cookbook).
  **Reverse:** restore name-based implicit inputs.
- **M3a-D13 (the report gate).** The report gate opens once, has no timeout in M3a, and so never auto-approves. M5
  adds `("critic.grounding", "grounding")` to `late_bound_reads` and the timeout when the verdict passes. **Why:** F26
  and F68: `critic.grounding` has no checks, so "succeeded" did not mean "passed", and a report with unjudged claims
  would have been approved after 24 h (TRD Gates; CONSENSUS §3 "never passed"; IMPLEMENTATION_PLAN M5-4).
  **Alternatives:** make `critic.grounding` fail on a non-passing verdict now (needs M5's verdict schema).
  **Reverse:** restore `REPORT_GATE_TIMEOUT_S` when `critic.grounding` succeeded.
- **M3a-D16 (the lock).** The lock-step rules look only at the confirmatory cookbook, and `requires_lock` elsewhere is
  C009 (F74). `schedule()` calls the pure `lock_revision` itself: a `KeyError` or `ValidationError` is the named run
  failure `lock_failed:<S>:<detail>` (F23; the shipped ml cookbook hits it through `holdout_fingerprint`). The first
  locked block is kept as `RunState.locked`. A later re-lock that yields other values, or a plan whose literal
  pre-registration differs from it, is the run failure `lock_deviation`, until M3-6 adds a deviation gate (F34).
  Unauthored pre-registration fields take M1's defaults (F9). **Alternatives:** a deviation gate now (M3-6's surface,
  not M3a's). **Reverse:** drop `RunState.locked` and the deviation check.
- **M3a-D17 (budgets).** Agent-run steps must author `tool_calls`, and a step granted `sandbox.exec*` must author
  `sandbox_cpu_s > 0` (C008). V011 sums in `Decimal`. **Why:** F11 and F78: M1's default of 30 tool calls always
  failed V011 at T1, and a default of 0 sandbox seconds becomes a step cap that refuses every sandbox reservation (M1
  §7.2). F56: a float sum flipped the verdict at the 85 % boundary. **Alternatives:** derive defaults from the tier cap
  divided by the step count (arbitrary, and it hides the author's estimate). **Reverse:** restore the defaults.
- **M3a-D19 (pins).** Kept: `seed_root` hashes every param, so a fork or a replan that edits any param changes every
  step key and reuses nothing. The engines pin now also excludes defaults (F8), forks and replans reuse their parent's
  stored snapshot (F95), and pins list only what the catalogue holds (F46). **Why (F35):** a step can read values its
  key does not list (a `$prereg` string kept in its args), so a key that ignored params would allow wrong reuse.
  **Alternatives:** seed from cookbooks and inputs only, and add each step's cookbook params and the pre-registration
  to M1's step-key payload. That needs an M1 §2.5 change through an ADR, which the lead can raise. **Reverse:** that
  ADR. **Owner review:** open, and the cost of the current choice is re-runs and re-charges on a forked param edit.
- **M3a-D21 (V015).** `step_roles` also adds the roles behind every granted tool, starting with `knowledge.ask` →
  `knowledge.route knowledge.digest knowledge.synthesize util.digest_output`. **Why:** F72: under `local_only`,
  `knowledge.ask` reaches `knowledge.synthesize`, which may bind noetrix grounding. Tools whose own provider is cloud
  (`noetrix.*`, `argus.research`) are not roles, so they go to the lead as an open question. **Reverse:** drop the
  grant clause.
- **M3a-D26 (failures).** A new failure, `rejected`, for a gate-kind step whose own ask is rejected or expires with
  reject. Such an attempt ends `cancelled`, never counts, and makes the step rejected. **Why:** F25: there was no way to
  record it, so bake-off c7 with a gate step could not end `cancelled`. **Reverse:** remove the member.
- **M3a-D27 (gate ids).** Step gate slots are keyed by step key: `f"{S}:{key}:before:{kind}"` and
  `f"{S}:{step_key}:after:{kind}"`. A decision carries over to a new revision exactly when the step key does, and a
  memo hit passes the before-gate. **Why:** F29: revision-keyed slots re-asked every approval and review after the
  automatic lock revision, and could reject an L3 step whose write had already happened. **Alternatives:** keep the
  revision in the slot and copy decisions across revisions (needs an action and a migration). **Reverse:** put `R`
  back in the slots.
- **M3a-D29 (drain).** A gate-kind step's attempt is `waiting_gate` while its ask is open, so drain cancels it.
  **Why:** F25: otherwise a drain waited for the owner. **Reverse:** keep gate-kind attempts `running`.
- **M3a-D30 (terminal rules).** Every run failure (`missing_output`, an `abort`, the owner's abort, `lock_failed`,
  `lock_deviation`) cancels the live attempts and is its call's only outcome. The report gate counts as approved when
  it expired with approve. **Why:** F24, F18 and F67: otherwise attempts kept calling providers after `run.failed`, and
  an auto-approved report ended `stalled`. **Reverse:** per-cause handling.
- **M3a-D31 (capacity).** The scheduler rule is unchanged. The substrate must also release a slot while an attempt
  waits (`waiting_gate`) and re-acquire it on resume. That amends ADR-0001 item 9 ("held for the step's lifetime"),
  so it goes to the lead. **Why:** F31 and F69: otherwise a run-time gate on branch A still blocks B in the substrate,
  and capacity is exceeded when it resumes. The gate-isolation invariant is restated as "B's actions equal those with
  A and its descendants removed" (F20, F65), because the old wording failed under the frozen capacity rule.
  **Reverse:** the lead declines the ADR-0001 amendment, and D31's isolation then holds only at the scheduler.
- **M3a-D34 (`on_fail: degrade`).** Bare `degrade` is L004 too, for the same reason as `degrade:<name>`: it names no
  degradation. **Why:** F90: CONSENSUS D7 and M1's `OnFail` list it, and its removal was not recorded. **Reverse:** as
  D34.

### M3a-D35 — A live attempt of an earlier revision keeps its step live (§6.3)

- **When:** 2026-11-03T18:00Z.
- **Decision:** a step with a live attempt of any revision is live, and gets no per-step rule in the new revision. The
  old attempt is kept and resumed until its key in the new revision is known. It is then kept if the key is equal, and
  cancelled (superseded) if it differs, or as soon as its branch is rejected or cascade-skipped. A kept attempt that
  succeeds reaches the new revision through the memo.
- **Alternatives:** cancel every older attempt whose upstream will re-run (frees capacity sooner, but throws away
  work the memo might reuse).
- **Why:** F1, F17 and F64 (blockers): `schedule()` started a second live attempt of a kept step after every replan
  or lock revision, which `step_one_live` refuses. F21: an undecided attempt was neither resumed nor cancelled, so after
  a restart it held capacity forever.
- **Reverse:** count only the current revision's attempts, and cancel older ones eagerly.
- **Owner review:** open.

### M3a-D36 — Scheduler gates take approve or reject only (§6.3)

- **When:** 2026-11-03T18:00Z.
- **Decision:** before-, after- and report gates accept approve or reject. M3-6 answers an edit with a conflict, and
  `schedule()` raises `ValueError` on an `edited` scheduler gate.
- **Alternatives:** turn an edit into a new plan revision (the TRD covers plan edits, not action gates); treat an edit
  as a rejection (a silent fallback).
- **Why:** F32 and F82: an edited scheduler gate waited forever. The UI offers edit on every gate, and the DDL allows
  `edited` for every kind but `confirm_l4`.
- **Reverse:** define what an edit means for each gate kind and handle it.
- **Owner review:** open.

### M3a-D37 — Pack exclusion and the content root (§2.9)

- **When:** 2026-11-03T18:00Z.
- **Decision:** a pack with any issue is left out whole. A duplicate table basename or check id puts both packs out.
  The catalogue is visited in sorted order. A cookbook's table path resolves only inside the pack it names. A content
  root without `cookbooks/`, `skills/` or `contracts/` raises L005.
- **Alternatives:** leave out only the bad file (the pack's remaining content then depends on which file failed).
- **Why:** F16, F54 and F89: which pack survived depended on NTFS against ext4 directory order. F80: the container has
  no `contracts/`, and every `schema_id` would have failed V010 without a word.
- **Reverse:** per-file exclusion, with the pack-by-pack order fixed.
- **Owner review:** open. The `stat.two_sample.*` ids now put the whole `stats.test_selection` pack out until the
  content track renames them.

### M3a-D38 — L4 grants and tool-step services (§4.4, §5)

- **When:** 2026-11-03T18:00Z.
- **Decision:** V005 admits an L4 grant only when the agent is in `l4_agents`; a pattern match is not enough. A tool
  step's own service is levelled like a grant, counting for V006, V007, `side_effect_max` and the `approve_l3` gate,
  and `profiler.profile` and `tables.evaluate` are L1.
- **Alternatives:** list L4 tools in the profiles explicitly (TRD gives them only to data_engineer, behind confirm
  gates).
- **Why:** F71: `artifact.*` matched `artifact.delete`, so the analyst could hold an L4 tool. F6: `kind: tool, tool:
  git.push` compiled with no gate.
- **Reverse:** restore the "or" in V005, and grants-only levelling.
- **Owner review:** open.

### M3a-D39 — Recorded method choices are rebuilt from the table (§4.3 stage 4)

- **When:** 2026-11-03T18:00Z.
- **Decision:** the compiler builds the table's record and takes from a recorded choice only `decided_by`,
  `rule_or_rationale`, and either `chosen` (among the record's tie options) or an override `rule_id` (one of its
  alternatives, whose row then supplies `selected`, `why_not` and `source`). Any other difference is C007.
- **Alternatives:** compare a list of fields (easier to get wrong, and it misses new fields).
- **Why:** F45 and F73: a recorded choice could carry `selected: mongodb` under the winner's `rule_id`. That breaks
  "method choices come from decision tables" (CLAUDE.md; COOKBOOKS.md §4).
- **Reverse:** accept the recorded record as is.
- **Owner review:** open.

### M3a-D40 — An absent `$project` field is null (§4.3 stage 2)

- **When:** 2026-11-03T18:00Z.
- **Decision:** a `$project.<field>` default whose field is absent behaves as `default: null`. C004 is only a present
  field of the wrong type.
- **Alternatives:** keep C004 for an absent field (every request routed to `db.select_engine` in the default `chat`
  project, whose settings are `{}`, would be Invalid).
- **Why:** F77: the elicit question does not ask `deploy_target`, so C004 would fail every request in the default
  `chat` project, and the table handles a missing `deploy.target` through its wildcard rows.
- **Reverse:** restore C004 for absent fields.
- **Owner review:** open.

### Review findings handled by choosing among options

- F3: replayed blocks are the scrubbed ones. A block the scrubber altered becomes M3-4's named degradation, and no
  unscrubbed copy is ever stored. (The finding proposed a fixed "text projection". Whether the API accepts a tool-use
  continuation without its thinking block depends on the model and the thinking mode, and that was not verified here,
  so M3-4 verifies it and designs the recovery.)
- F44: every null is left out of a table's evaluation inputs, at compile time and at run time. The step's `args` keep
  them. A null-valued key counts as missing, which a run-time evaluator can apply without knowing where a null came
  from.
- F54: a table resolves by pack and key, so a path naming the wrong pack is V010. No new C-code is needed.
- F60: `OutputSpec` has no `deliverable` field, so authoring one is L004. No exemplar sets it on a step output.
- F65: the isolation invariant takes F20's wording (A removed from the plan), not "B is never later".

## Second re-check after the amendments

**When:** 2026-11-03T18:45Z. A second read-only workflow ran three reviewers over the amended text: the rewritten
scheduler, the compiler and content fixes, and conformance with M1-2 as built on `claude/milestone-m1-7bda7d`
(`30d7786`). It returned 42 findings (1 blocker, 13 major, 28 minor), ids R1-R42 in the session's
`recheck-findings.md`. It also listed five first-round findings as only partly resolved: F6, F20, F22, F49 and F65.

Every finding was acted on. Before each fix, the claim behind it was checked against the files:
- `git archive` writes CRLF on this PC, because the system gitconfig sets `core.autocrlf=true`;
- M1's `Pins` validator requires its lists sorted;
- `OwnerAsk` has rules for its defaults;
- `EtaPrior` checks its order;
- `load_ledger_kinds` returns `LedgerKind` objects.

Owner review is open for every entry.

### Amended decisions (second round)

- **M3a-D12 and D39 (recorded choices).** An override to an alternative also takes that row's `tie` and `options`,
  derived as the reference evaluator derives them. An override to a tie row takes `chosen` from among those options.
  **Why:** R18: the override kept the winner's `tie`, so overriding db's choice to its default row gave an engine called
  "tie". **Reverse:** compare the recorded record as given.
- **The F44 choice is reversed (null table inputs).** Only nulls in the compiled `args.inputs` are left out. A value
  that M3-4 resolves at run time is passed as it is, null included. **Why:** R23: leaving every null out made
  COOKBOOKS §4.2's `null` cell unmatchable, and it changed the `missing_inputs` of the shipped `cv_scheme.golden.json`
  case. **Reverse:** leave every null out again, and amend COOKBOOKS §4.2 and the golden.
- **M3a-D16 (the lock).**
  - Confirmatory step keys are unknown while the pre-registration holds a `$steps.` string. So no confirmatory step
    starts before the lock, and no old confirmatory attempt is cancelled before it (R7).
  - A skipped lock step skips its dependents (R8).
  - The lock waits while a replan is pending, or is requested in the same call, so revisions are made one at a time
    (R2).
  - It waits only for facts that can exist. A skipped producer, or a done one without the output, is `lock_failed`
    (R6).
  - `RunState.locked` comes only from a locked revision with no `$steps.` string (R3). Before this, every lock with a
    late value became a deviation.

  **Reverse:** each clause on its own.
- **M3a-D29 (drain).** A drain's `CompleteRun(resumable=True)` leaves the run's gates and questions open. **Why:** R4:
  a cancelled gate counts as rejected, so `/continue` turned a drain into a rejection. **Reverse:** cancel them, and
  count a cancelled gate as open.
- **M3a-D31 (gate isolation).** The invariant now compares against the same state with A rejected, not with A
  removed. B is every step that is neither A nor a descendant of A. A budget left-out ignores resume `StartStep`s.
  **Why:** R1 (a blocker): removing A's descendants changes critical paths, and a resume of A's attempt held back B's
  budget left-out, so no correct scheduler could pass the frozen test. **Reverse:** a weaker property ("B is never
  later").

### M3a-D41 — A lock revision continues its parent (§6.3)

- **When:** 2026-11-03T18:45Z.
- **Decision:** for a revision whose reason is "preregistration locked", `base` is its parent. Every non-confirmatory
  step keeps its attempts of `base` (`cur(S)` includes them). Its owner questions and the report slot carry over too,
  because those slots use `{base}`. Only confirmatory steps start fresh, because only their keys change.
- **Alternatives:**
  - carry results over only through the memo, as the first-round text did. That re-ran exhausted, skipped and degraded
    steps, charged them again, and asked the owner's questions again;
  - make the lock an in-place update of one revision. That breaks revision immutability and the plan digest.
- **Why:** R2: the lock revision is a mechanical continuation. M1's `step_key` covers the pre-registration only for
  confirmatory steps, so every other key is unchanged (checked with M1's built `step_key`).
- **Reverse:** drop `base`.
- **Owner review:** open.

### M3a-D42 — A rejected or failed replan ends the run (§6.5)

- **When:** 2026-11-03T18:45Z.
- **Decision:** when the owner rejects a replan proposal, the run ends `cancelled` (`replan_rejected:<step>`). When the
  repair fails, it ends `failed` (`replan_failed:<step>`). Either way the open gates and questions are cancelled.
- **Alternatives:**
  - clear `replan_pending` and treat the failed step as skipped (a silent fallback);
  - ask the owner retry, skip or abort (a second question about what the owner just answered).
- **Why:** R10: `replan_pending` never ended, so the run waited with nothing for the owner to act on.
- **Reverse:** one of the alternatives, in M3-5 or M3-6.
- **Owner review:** open.

### M3a-D43 — Load-time checks mirror M1's IR rules (§2.4)

- **When:** 2026-11-03T18:45Z.
- **Decision:** the loader checks M1's IR constraints, and a violation is L004:
  - a plan id is at most 128 characters;
  - the NAME and SCHEMA_ID fields;
  - DESK;
  - `max_attempts >= 1` and `0 <= min_score <= 1`;
  - `OwnerAsk`'s default rules, with `timeout_s >= 1`.

  Free-step ids are at most 123 characters (C011), and `usd >= 0` (C008). `CompileRequest` validates its revisions
  and input names.
- **Alternatives:** let `compile_plan` raise M1's pydantic errors, which §4.1 calls compiler bugs.
- **Why:** R32, R36, R38 and R41: content that loaded could crash `compile_plan` on M1's validators. This was
  reproduced on M1-2's code.
- **Reverse:** drop the checks.
- **Owner review:** open.

### Other second-round fixes (no new decision)

- `Pins` lists are sorted by their first element (R35).
- p80 is clamped into `[p50, p90]` (R37).
- `load_tier_caps` takes M1's `load_ledger_kinds()` (R39).
- Tables must be NFC (R40).
- Live check 2 makes its LF copy with `git -c core.autocrlf=false archive` (R19).
- The content track drops ml's `mlflow.log` and adds T3 budget entries (R20, R25).
- A tool step's service counts as a grant wherever a grant is read (F6).
- `depends_on` is sorted once plan order exists (F49).
- The lock waits for facts that can exist (F22).
- The rest are wording fixes: R5, R9, R11-R17, R21, R22, R24, R26-R31, R33, R34 and R42.

## Third check before the build

**When:** 2026-11-03T20:35Z. A third, narrow read-only workflow ran two reviewers over the text the second round
changed: the scheduler (base continuation, the lock rule and the other §6 changes), and the compiler and load-time
rules read against M1-2 as built (`b3185ee`). Each reviewer checked its claims with a literal model of the text; the
scheduler model also ran random plans. It returned 18 findings (4 major, 14 minor), ids TS1-TS9 and TC1-TC9 in the
session's `third-check-findings.md`, and it confirmed most second-round fixes as resolved (its list is in the same
file).

Every finding was acted on. Before each fix, the claim behind it was checked against the contract text and, where it
depends on M1, against M1's branch (now at `d08abe8`):
- M1 §7.3's `reserve` checks only kinds with a quantity above 0, and a commit never refuses, so `budget_left` can be
  negative;
- M1's NAME is `^[a-z][a-z0-9_]*$` and STEP_ID needs a dot, so a free step `Tidy-Up` and the source `zz.out` fail M1's
  models;
- §4.5 makes every transitive dependent of the lock step confirmatory, so "every step below a skipped lock step" and
  "every confirmatory step below it" are the same set;
- the four exemplars author `tables.evaluate` args as a literal table path and an `inputs` mapping, so the new load
  rule refuses nothing that ships;
- §2.2 already refuses int literals beyond `2**53 - 1`, so only computed values needed a rule.

Owner review is open for every entry.

### Amended decisions (third round)

- **M3a-D16 (the lock).**
  - The lock also waits until every step that its references name is done or skipped (TS1). A dependency can be
    skipped before its own dependencies finish, so a satisfied lock step did not imply a finished producer: the run
    failed `lock_failed` while the producer's before-gate was still open, and gate isolation broke on the same input.
    The reviewer's model found no failure with the fix over 6000 random lock plans.
  - A skipped lock step skips every step that depends on it, directly or transitively, not only its direct dependents
    (TS3). Those steps are all confirmatory (§4.5), and their keys never become known without the lock, so a run
    whose confirmatory branch was skipped ended `failed` (`stalled`). For owner review: a step that reads the
    confirmatory branch only through optional inputs, such as a report, is skipped with it, because it is
    confirmatory too.

  **Alternatives** for TS3: key confirmatory steps by the unresolved pre-registration once the lock step is skipped,
  so that they run (R7 chose never to run confirmatory work against an unlocked pre-registration); or make only the
  lock step's descendants through non-optional inputs confirmatory (§4.5), so that an optional reader runs.
  **Reverse:** each clause on its own.
- **M3a-D27 (a decision carries over with the step key).** A kept attempt of an older revision that ends `cancelled`
  with failure `rejected`, which is a gate-kind step's rejected ask, makes the step rejected when nothing has run in
  the current revision and its step key equals the current one (TS6). Before this, the step started again and the
  owner was asked again. **Reverse:** drop the state-table clause.
- **M3a-D29 (drain).** `CancelAttempt`'s applier also cancels the attempt's own open gates, which have ULID ids: its
  in-step gates and a gate-kind step's ask (TS4). Scheduler gates and `AskOwner` questions still stay open across a
  drain. Before this, after `/continue` a gate-kind step's first card stayed open with no attempt behind it, and a
  second card opened. **Reverse:** leave in-step gates open, and have M3-6 route an answer on an old card to the
  step's new attempt.
- **M3a-D31 (budget left-outs).** A candidate left out by budget is a budget left-out when no non-gate attempt is
  running and item 6 takes no candidate (TS7). This replaces "this call emits no `StartStep` that is not a resume",
  which read the call's final output, and a run failure empties that output: two inputs had two readings, and one
  had no consistent output. **Reverse:** restore the output-based wording, with a rule for which reading wins.
- **M3a-D38 (a tool step's service).** A tool step's own `tool` counts as a grant in exactly six rules: V006, V007,
  `side_effect_max`, the `approve_l3` gate, the plan gate's L2 list and the `argus` resource rule (TC8). This is D38's
  closed list, with the two rules the second round added. The second round's "everywhere a grant is read" made all
  eight exemplar tool steps fail V005, which gives a step without an agent no grants. **Reverse:** not needed; the
  wording now matches D38.
- **M3a-D41 (lock continuation).** `cur(S)` takes the base revision's attempts for confirmatory steps too (TS5). In
  `base` a confirmatory step can only have been skipped, because its key is unknown there, so only its skips carry
  over. Before this, the lock revision skipped it again, writing a second skipped row and a second `step.skipped`,
  one level per call. **Reverse:** confirmatory steps start fresh in the lock revision again.
- **M3a-D42 (a replan ends the run).** A rejected proposal or a failed repair first cancels every live attempt of the
  run, with `cancel_step(ref, "run_failed")`, then the run's gates and questions (TS2). A `RequestReplan` does not
  stop other branches, so before this they kept calling providers, and being charged, after the run had ended. That
  broke M3a-D30's "every run failure cancels the live attempts". **Reverse:** none that keeps D30.
- **M3a-D43 (load-time checks).**
  - Free steps get every check that a loaded cookbook step gets, reported as C011: a NAME id, §2.4's field comments
    and M1 IR rules, L006 for their compile-time conditions, L007, L008's names and L009 (TC1). Free steps come from
    `plan.draft`, an LLM, and never pass through `load_cookbook`, so `retry.max_attempts: 0` crashed `compile_plan`
    with M1's `ValidationError`.
  - A cookbook's `budgets` entries need a number `usd` and an int `wall_s`, both at least 0 (TC2).
  - A `tables.evaluate` step's `args` hold a literal table path and an `inputs` mapping (TC3).
  - An arithmetic result, or a budget sum, outside I-JSON's range is C008 (TC4).

  **Why:** each input crashed `compile_plan` on M1's models or on canonical JSON, which §4.1 calls a compiler bug.
  **Reverse:** drop each check.
- **M3a-D9 (parameter questions).**
  - A null in the selection supplies nothing, as it already did for parameter questions (TC5). Before this, a
    selection null for a required param, or for one with a non-null default, was C003 before the question that R22's
    rule meant to ask. Null is allowed only where the default is already null, so a selection loses nothing it could
    express.
  - A parameter question's `when` is evaluated over stage 3's compile-time context (params, `run.tier`, `prefs`), and
    L006 makes it compile-time only (TC6). Before this, a `run.tier` condition read a missing path, and the question
    disappeared without a message.
  - A field that two parameter questions of a cookbook would ask is asked once, by the first in authored order (TC7).
    Before this, two `ParamQuestion`s tied in the sort key.

  **Reverse:** each clause on its own.

### M3a-D44 — The scheduler's budget fit checks only the kinds a candidate spends (§6.3)

- **When:** 2026-11-03T20:35Z.
- **Decision:** a start candidate fits the budget when, in every kind in which its own estimate is above 0, the
  cumulative estimate of the candidates taken in the call is at most `budget_left` of that kind. A candidate whose
  estimate is 0 in every kind, a gate step included, always fits, even when `budget_left` is below 0.
- **Alternatives:**
  - every kind must fit, as the frozen text said. A run that overspent `llm_usd` by a cent then turns every zero-cost
    gate or tool step into a budget left-out, and a gate step requests a replan;
  - stop the run at once when any kind of `budget_left` is below 0. That is stricter than M1, whose ledger admits such
    a step.
- **Why:** TS8: M1 §7.3's `reserve` checks only kinds with a quantity above 0, and a commit never refuses, so
  `budget_left` can be negative. The scheduler now admits what the ledger admits, and the next step that spends money
  is still a budget left-out.
- **Reverse:** restore the all-kinds fit.
- **Owner review:** open.

### Other third-round fixes (no new decision)

- `finish_attempt` adds a `MemoEntry` for a succeeded attempt, as M3-7 builds the memo. The Verify test's memo
  carry-over crosses a hand-built replan revision, because a lock revision continues its parent instead (TS9).
- The CLI prints an issue that has no line as `path: code message` (TC9).
- §12's hand-offs to M3-5, M3-6 and M3-7 repeat the D29 and D42 changes.

## Fourth check before the build

**When:** 2026-11-03T21:35Z. A fourth, narrow read-only check ran two reviewers over `b5dfad7`'s own text, each with a
literal model: the scheduler (6000 random runs, 19437 gate-isolation checks) and the compiler and loader (field by
field against M1 at `d08abe8`). It returned 10 findings (1 blocker, 2 major, 7 minor), ids F4S1-F4S5 and F4C1-F4C5 in
the session's `fourth-check-findings.md`. It confirmed every third-round fix on its own input, and every §6.6
invariant except gate isolation over all runs. This amendment is committed on the Wave 1 side branch, where the build
reads the contract (L-29). M3-1 and M3-3 were already being built, and their reviews check the code against this text.

Every finding was checked against the text before the fix. Owner review is open for every entry.

### Amended decisions (fourth round)

- **M3a-D31 (budget left-outs).** Only a non-gate candidate that item 6 takes holds back the budget left-outs (F4S2).
  A gate step holds no capacity or budget, so taking one frees nothing. Before this, a superseded gate-kind attempt
  that the owner rejected instead restarted the step, and that start turned a step on another branch from a budget
  left-out into a `ReadyStep`. This was 68 of the model's 70 gate-isolation failures. **Reverse:** count gate
  candidates again, and weaken §6.6.
- **M3a-D16 (the lock).** "This call requests a replan" now means that the terminal-failure rule gives a
  `RequestReplan` in this call, even when a run failure then empties the output (F4S3). The output-based reading gave
  two consistent outputs for one input, and two different `FailRun`s for another. **Reverse:** none that gives one
  output.
- **M3a-D43 (free steps).** C011 also applies §2.2's L003 number rules, because a selection is JSON (F4C1): `1e400`
  parses as infinity, which crashed `compile_plan` in `round_computed`, and an int beyond `2**53 - 1` crashed it in
  `plan_digest`. Every free-step input needs a `from` that names an existing step output or a request input (F4C2).
  **Reverse:** drop each rule.
- **M3a-D38 (a tool step's service).** A tool step's `tool` never matches `sandbox.exec*` (F4C3). Every sandbox rule
  (V019, `step_image`, C008's `sandbox_cpu_s`) reads grants, so such a step compiled with no pinned image and a
  `sandbox_seconds` cap of 0. No shipped tool step uses a sandbox tool. **Alternative:** add those three rules to the
  closed list. **Reverse:** that alternative.
- **M3a-D9 (parameter questions).** A question's `fields` are unique (L004), so a repeated field is not asked twice
  (F4C4). An unknown param name is C003 whatever its value, a null included (F4C5), so one selection cannot give
  `Invalid` under one reading and `Compiled` under another. **Reverse:** each clause on its own.

### M3a-D45 — A skipped step stays skipped when a dependency is later rejected (§6.3)

- **When:** 2026-11-03T21:35Z.
- **Decision:** the state table's last rejected clause reads "a dependency of `S` is rejected and `latest(S)` is not
  `skipped`". Every skip is decided by steps that are done or skipped, so the steps that a skipped step lets start,
  through optional inputs, never depend on the rejected step.
- **Alternatives:**
  - delay the late `when` and the cascade skip until every dependency is done or skipped. That also passed the model's
    6000 runs, but it fails on hand-built states, and it makes optional readers wait for a gate whose answer cannot
    change what they read;
  - weaken §6.6's gate isolation to "B is never later". That gives up the guarantee "a gate blocks only its branch".
- **Why:** F4S1, a blocker. A step c, skipped because b was skipped, let its optional reader d start while gate a,
  another dependency of c, was open. With a rejected instead, c read as rejected, so d was rejected, and a step x on
  another branch got the capacity. No implementation could pass the frozen property. With this clause and the D31
  change, the model found no gate-isolation failure in 17691 checks over 6000 runs.
- **For owner review:** when the owner rejects a gate, a descendant that a skip has already made independent of it
  keeps running. The run still ends `cancelled`, because the gate's own step is rejected.
- **Reverse:** drop the clause, and weaken §6.6.
- **Owner review:** open.

### Other fourth-round fixes (no new decision)

- `finish_attempt` replaces a step's fact for an output instead of adding a second one, and M3-7 loads facts from each
  done step's `latest(S)` only: one fact per (step, output) (F4S4).
- `apply_action`'s degraded row also gets a fact for each output that the plan's late reads list, with a value whose
  digest is the row's synthetic `sha256` (F4S5). Before this, a simulation waited forever on a fact hold over a
  degraded producer.

## The lead's decisions L-30 to L-41

**When:** 2026-11-04T00:35Z. The lead decided the items that M3a's freeze left to other tracks
(`docs/notes/DECISIONS.md` L-30 to L-41, `bf904c4` on `milestone/M0`, 2026-11-03T23:25Z), after two read-only checks
of its own: a critic, then seven refuters and a reconciler. The M3a part came as one amendment, committed on the Wave 1
side branch on its tip after `17bc924` (L-40). M3-1 and M3-3 were still being built, and their reviews check the code
against this text. A narrow read-only check of this commit and `17bc924` runs before Wave 2.

Each claim the new text rests on was checked first:
- M1's `plan_payload` leaves `goal` and `success_criteria` out of the plan digest, and `step_key` covers the
  pre-registration only for a confirmatory step (`canonical.py`);
- `ds_agents_engines.json` declares the `noetrix` provider `cloud`;
- the only `$prereg` string in shipped content is the `holdout_fingerprint_match` check of ml's `evaluate`, which
  depends on the lock step;
- no agent profile in `policy.v1.json` (§4.2) grants `vault.ingest`;
- M1's `start_step` raises `RunNotStartable` outside `STARTABLE` or under a drain (`substrate.py`; `8338b57`, already
  on this branch).

The lead registered every decision for the owner's review, so owner review is open for every entry.

### Amended decisions (the lead's round)

- **M3a-D19 (`seed_root`), L-35.** The seed is the digest of the goal, the inputs and the success criteria, and params
  leave it.
  - A param reaches a step only through the step's own IR fields, which its key covers (M1 §2.5).
  - V021 covers `$prereg`, the one value a step reads beyond its own fields.
  - The goal goes in because every step contract shows it and no key covers it.
  - The success criteria go in so that a later prompt can show them without changing the formula.

  **Why:** with params in the seed, a fork that edits one param reused nothing (the cost this entry's first amendment
  recorded), against the bake-off's c9 rule. **Cost:** the goal and the success criteria reach the plan digest through
  `pins.seed_root`, although M1's `plan_payload` leaves the fields out. One request still gives one digest, and a fork
  or a replan keeps its parent revision's goal and success criteria. **Alternatives:** keep params in the seed; key
  each step by its own params, which needs an ADR on M1 §2.5. **Reverse:** restore the params formula and the
  memo rows.
- **M3a-D21 (V015), L-34.** Its open question, tools whose own provider is cloud (`noetrix.*`, `argus.research`), is
  closed by M3a-D46. V015 itself is unchanged.
- **M3a-D22 (validator codes), L-34 and L-35.** The new codes are V017-V021. V020 is tool reach under `local_only`
  (M3a-D46). V021 refuses a `$prereg.` string, at any depth of a step's `args` or check `args`, outside a confirmatory
  step. **Why (V021):** a `$prereg` value comes from the pre-registration, which only a confirmatory step's key covers,
  so in any other step it is a value the key does not list. It refuses no shipped content. **Reverse:** drop V021, and
  restore D19's params seed with it.
- **M3a-D25 (the memo), L-35.** The memo holds every succeeded attempt of this run, of any revision. It also holds the
  succeeded attempts of the run's `fork_of` ancestors, except their attempts of `fork_of.at_step` and its descendants
  in the revision being scheduled. The nearest run wins a shared step key, and within a run the first succeeded
  attempt wins. This run's own attempts are never excluded, so a replan inside a fork still carries over.
  - **Why:** without params in the seed, a fork's steps keep their keys unless their definitions use an edited param,
    and a fork with no edit keeps every key. Without the exclusion, a fork would reuse the results it exists to
    recompute. This is the bake-off's c9 rule.
  - **Alternative:** reuse only the steps strictly upstream of `at_step`.
  - Wave 1's `state.py` needs no change, because `schedule()` reads the memo it is given.
  - **Reverse:** restore the memo rows.
- **M3a-D31 (capacity), L-31 and L-32.** ADR-0001 item 9 now says what D31 needed (`0fd87d6`): a slot is held only
  while its attempt is `running`. The `StartStep` applier passes `status="waiting_gate"` for a gate-kind step's attempt
  (M1-D35). Every slot acquisition, a resume and a return from `waiting_gate` included, also waits until the run's slot
  holders of that class are fewer than `Capacity.per_class`, and all its holders fewer than `max_parallel_steps`. The
  run's single driver counts them in memory, with no await between the check and the increment, and the wait emits
  `step.queued`. **Why:** the substrate's slots are global, while `schedule()` counts per run, and a resume or a
  return from a gate takes a slot without passing `schedule()`'s capacity check. Without the per-run count, the run's
  own `Capacity` could be exceeded. **Reverse:** `git revert 0fd87d6` on `milestone/M0`, and restore the row.
- **M3a-D38 (a tool step's service), L-34.** The closed list of rules in which a tool step's own `tool` counts as a
  grant has seven entries: V020 joins it, so a tool step whose `tool` reaches beyond the PC fails under `local_only`.
  **Reverse:** drop V020 from the list.

### M3a-D46 — Tool reach under `local_only`: V020 (§4.2, §4.4, §5)

- **When:** 2026-11-04T00:35Z, from the lead's L-34.
- **Decision:**
  - `PolicyContext.tool_forwards_to` maps tool patterns to a reach (`cloud`, `shared_vault` or `provider:<name>`),
    and the first match wins.
  - Under `local_only`, V020 fails a grant, or a tool step's own `tool`, whose reach is `cloud`, `shared_vault`, or a
    provider whose locality is not `local`. A provider that is not configured counts as cloud.
  - `policy.v1.json` gives `argus.*` `cloud`, `noetrix.*` `provider:noetrix` and `vault.ingest` `shared_vault`.
    `knowledge.ask` has no row.
  - A tool with no row passes: V020 fails open until M3-4's registry makes `forwards_to` required.
  - V020 only validates, and changes no IR field, pin or digest.
  - M3a added one thing: a model validator refuses any other reach value, so a typo fails loudly instead of
    passing.
- **Alternatives:** extend the frozen V015; refuse from the live registry; keep the `cloud_ok` default.
- **Why:**
  - V015 covers engine roles only, and these tools are not roles. ARGUS runs its own engine registry, which DS can
    neither pin nor check; `ds_agents_engines.json` declares `noetrix` cloud; the vault feeds every project's
    grounding.
  - D17 and NFR-5 say local models only, so this adds refusals and needs no ADR.
  - A refusal read from the live registry would raise `JournalDivergence` after a locality change (M1 §9.2).
- **For owner review:** until M3-4, the table is a deny list: a new tool that reaches the cloud passes V020 unless it
  has a row. No shipped surface makes a project `local_only` before M7-5c, and the owner is asked not to set it by hand
  before M3-4 (L-34).
- **Reverse:** drop V020 and `tool_forwards_to`.
- **Owner review:** open.

### M3a-D47 — Run status and attempt errors for M3-7 (§6.5)

- **When:** 2026-11-04T00:35Z, from the lead's L-30, L-31 and L-40.
- **Decision:**
  - No gate, question or replan proposal sets the run's status. `awaiting_gate` belongs to the plan lifecycle before
    the first approved revision (M3b).
  - `start_step` raises `RunNotStartable` and inserts nothing when the run's status is outside `STARTABLE` or a drain
    is requested. M3-7 then drops the action and re-reads the run.
  - A draining run is rescheduled at once: `schedule()` then emits only drain actions, and a resume never raises. For
    any other status, M3-7 applies no `StartStep` until a wake (a NOTIFY for the run, or one of its tasks ending).
  - M3-7 writes `error = {failure, message}` for every failure that is not a cancellation. M2-4's `cancel_step` writes
    it for a cancellation, from the reason its caller passes.
- **Alternatives:** add `awaiting_gate` to `STARTABLE`, and set it for every gate.
- **Why:**
  - A gate must block only its own branch (SPEC §6; bake-off c2). `STARTABLE` excludes `awaiting_gate`
    (`substrate.py:31`), so a run-level gate status would stop unrelated branches.
  - `schedule()` cannot see the run status, so the applier handles the refusal, and it needs a wake to try again.
- **Reverse:** re-add M2a's `running → awaiting_gate`, and reopen M1-D32's question.
- **Owner review:** open.

### M3a-D48 — Ids that `schedule()` does not derive (§6.3, §6.4, §6.5, §12)

- **When:** 2026-11-04T00:35Z, from the lead's L-37.
- **Decision:**
  - The ids of the gates that `schedule()` does not derive, in-step gates and a gate-kind step's ask, are fixed by
    M3b's contract, which opens them. Four phrases that gave them ULIDs or M2a §5.5's `new_ulid` now say so.
  - M2a amends its §5.5 to match (M2a-D32).
  - M3b's rule: a re-drive after a crash never opens a second gate or question for the same decision. By default the
    ids derive from a slot, and a random ULID must say where it is recorded and read back.
- **Alternatives:** `new_ulid` for every in-step gate, with M3-6 looking up an existing ask after a crash.
- **Why:** `core.gates` and `core.questions` have no attempt column (migration 0001), so a re-drive cannot find a random
  id, and a second `gate.opened` would enqueue a second card (M2a §6.1). Nothing orders by an id's time.
- **Reverse:** restore the ULID phrases and M2a §5.5's sentence.
- **Owner review:** open.

### Other changes in this round (no new decision)

- §2.7 and §10's M3-1 row: no test asserts how the reference `DecisionTable.load` hashes, or that its record's digest
  differs from `load_table`'s on a CRLF checkout. content-m3a moves `load()` to the normalised bytes (L-33), and such a
  test would then fail.
- §10's M3-2 row: tests for V020, V021 and the param-free `seed_root`. No test pins the shipped packs' load issues as
  an exact set, because content-m3a removes `stats.test_selection`'s L014.
- §12:
  - the Lead / M1 row now points to L-30 to L-41;
  - the M3-4, M3-5, M3-6, M3-7, M2b, content-track (now `content-m3a`), M4b, M5, M7 and docs-keeper rows carry the
    lead's relays (L-33 to L-41);
  - the report gate has no deadline until M5 (L-36).

## Fifth check before Wave 2

**When:** 2026-11-04T01:50Z. A narrow read-only check ran two reviewers over `17bc924` and `e0ea60b` together, each with
a literal model:
- the scheduler: 2000 random runs, with 6004 gate-isolation checks and 0 failures in the base configuration;
- the compiler and validator: M1's canonical functions on hand-built plans, and V020 and V021 traced over the shipped
  content.

It confirmed every fourth-round fix (F4S1-F4S5, F4C1-F4C5) on its own inputs. It found that the lead's rows are
transcribed faithfully, and that no shipped plan fails V020 or V021. It returned 10 minor findings, ids S0-S5 and C0-C3
in the session's `fifth-check-findings.md`. Each was checked against the text before the fix. The lead's memory hold
began while it ran: the check ran no pytest, and one Python process at a time. Owner review is open for every entry.

### Amended decisions (fifth round)

- **M3a-D19 (`seed_root`).** A param edit re-keys the steps whose key-covered fields it changes, as M1 §2.5's key
  defines them (C0):
  - the step's own IR fields, other than `title`;
  - its method choices;
  - the pre-registration, for a confirmatory step;
  - every pin.

  A `SkillRef` `when` over a param re-keys every step through `Pins.skills`. An ml `metric` edit re-keys every
  confirmatory step. A compile-time `when` that drops a step changes its dependents' `depends_on`. The text had said
  "re-keys only the steps that use it", so §10's seed_root test would have failed on a correct compiler for such a
  param. No param changes an output without changing its key. **Reverse:** restore the shorter sentence.
- **M3a-D22 (V021).** V021 also checks the first segment after `$prereg.`: it names a field of M1's `Preregistration`
  or a key of its `locked`. M3-4 reads that field, else `locked[<k>]` (C1). Before this, a misspelt `$prereg` name
  compiled and failed only inside a confirmatory step after the lock, once the steps before it had run and been
  charged. **Reverse:** drop the name check.
- **M3a-D25 (the memo).** When the revision being scheduled has no step `fork_of.at_step`, no ancestor attempt is
  excluded, and M3-7 recomputes the excluded set for every revision (S4). The lead's "in the revision being scheduled"
  stays. **Alternative:** fix the set in the parent's revision `fork_of.revision`. Then it never shifts, but it no
  longer follows the DAG that actually runs. **Reverse:** that alternative.
- **M3a-D31 (gate isolation).** For a step that is not of kind gate, §6.6's property takes only a waiting attempt in
  `cur(A)` (S1). An older attempt whose key changed is superseded anyway, and at run time only a gate-kind step's
  attempt can end `rejected`, so the "rejected instead" state could not occur. The model found 2 failures of this kind
  in 6873 checks, and none with the restatement. **Reverse:** drop in-step gates of non-gate steps from the property
  altogether.
- **M3a-D36 and D48 (gates).** `RunState.gates` holds every gate row of the run, and `schedule()` reads only the ids
  it derives. It raises `ValueError` only when a gate it derives is `edited` (S2). L-37's default derives M3b's ids
  from slots too, so "rows with scheduler ids" no longer told M3-7 which rows to load. An owner's edited plan gate
  would then have made every `schedule()` call raise. **Reverse:** a filter that M3b's id scheme provides.
- **M3a-D47 (run status).** No *open* gate, question or replan proposal sets the run's status. Their decisions end a
  run only through `CompleteRun`, `FailRun` and the `RequestReplan` applier (S5). The line had contradicted the
  replan applier, which ends a run whose proposal the owner rejects. **Reverse:** none needed; L-30 meant the waiting
  status.

### Other fifth-round fixes (no new decision)

- `apply_action`'s degraded row replaces any fact of that (step, output), as `finish_attempt` does (S0). Before this,
  a degraded step that had succeeded in an earlier revision got a second fact, which `RunState` refuses.
- `finish_attempt`'s comment says that `MarkSucceeded` adds no fact. So a test that brings an attempt back through the
  memo, after a later attempt replaced its fact, sets that fact again (S3; M3-7 reads facts from the bytes).
- §12's content-m3a row also carries L-33's bare 64-hex `split_spec.v1` digests and COOKBOOKS §4.4 and §7's formulas
  (C2). The Lead / M1 row names SCHEDULE's `content-m3a` row.
- The docs keeper also syncs TRD's fork bullet with §4.7 and §6.1 (C3).
- §12's M3-4 row resolves `$prereg` from the pre-registration, not through an input (C1).

## Clarifications from M3-3's second review

**When:** 2026-11-04T01:55Z. M3-3's second code review reported three places where the contract text allowed two
outputs for one input. Each was checked against §6.3 and settled by the reading that M3-3's code already took, except
the retry rule, which needs a code change. M3-3's next review checks this text with the code. Owner review is open for
every entry.

- **M3a-D30 (`missing_output`).** §6.3's Inputs now say where the run failure is found: only by item 3 and by item 5's
  memo rule, when the reading step's turn reaches it. Until then the state table treats that step's key as unknown.
  Before this, the before-gate and the older-attempt `rejected` clauses also needed `key(S)`, and two literal
  readings gave different outputs. **Reverse:** find it in the state table, ahead of every rule.
- **M3a-D16 (`lock_deviation`).** The deviation of a literal pre-registration is the call's only failure, decided
  after item 1 and before items 2-8. The text had also listed it among the failures ordered by plan order, so an abort
  found earlier in plan order could have won. **Reverse:** order it at its `requires_lock` step like the other run
  failures.
- **M3a-D29 (a retry).** A start is a retry when the newest attempt in `cur(S)` that is not `cancelled` with failure
  `drained` is `failed`, and that failure decides the `oom` profile rule. §6.5's `step.retry` event follows it.
  Before this, "a retry" was undefined. The code read `latest(S)`, so an `oom` retry drained while it waited on an
  in-step gate restarted after `/continue` on the default profile, although drained attempts do not count.
  **Reverse:** read `latest(S)`.

## Clarifications from M3-3's third review

**When:** 2026-11-05T01:54Z. M3-3's third code review returned "fix" with three minor findings. Two were code that
did not do what the contract said, and one was contract text that two readings could take. Each was settled by the
contract's intent, and the code, tests and text were changed together. M3-3's next review checks them. Owner review
is open for every entry.

- **M3a-D16 (the lock's facts).** The lock rule now passes `lock_revision` only the facts of the named outputs that
  their done producers have. Before this, a fact left by an earlier attempt of a producer that is now skipped, or
  done without that output, was still locked, though §6.3 said `lock_revision` raises `KeyError` for it. Tests: a
  skipped producer and one without the output each fail with `lock_failed` despite a stale fact. **Reverse:** pass
  `state.facts`, and say that a stale fact is locked.
- **M3a-D35 (item 3's order).** Item 3 checks the rejected-or-skipped bullet before the key bullet, which is the
  order the code already used, and the text now says so. An attempt that this bullet supersedes has its key read by
  no rule, so item 3 never finds `missing_output` for it. The Dependencies paragraph's reason for a skipped
  `requires_lock` step now holds only under a pre-registration with a `$steps.` string, which is the only case it
  covers; the rule itself is unchanged. **Reverse:** check the key first, so that a missing output wins.
- **M3a-D25 (the memo's nearest run).** `finish_attempt` keeps an existing memo entry only when it comes from this
  run. A fork ancestor's entry with the same step key is replaced, since §6.1 says the nearest run wins; §6.4's note
  says so. Before this, the helper kept any first entry, so a test or simulation that seeded an ancestor's entry
  reused the ancestor's outputs. **Reverse:** keep any first entry, and say that the helper does not follow the
  nearest-run rule.

## Decisions after M3-1's review

**When:** 2026-11-05T02:39Z. M3-1's first review returned "fix". It found one major problem with four triggers, seven
minor ones, two test gaps and twelve places where the frozen text reads two ways. The code fixes follow the review.
The contract changes are below. Owner review is open for every entry.

### M3a-D49 — Content nests at most 32 deep (§2.2, §2.6)

- **Decision:**
  - YAML is refused while composing once a collection is nested more than 32 deep (L003);
  - a schema template is refused before parsing on the same rule (L005);
  - the `RecursionError` → L002 catch goes, so a `RecursionError` propagates.
- **Alternatives:**
  - catch pydantic's `ValidationError` and the parsers' `RecursionError` and report them;
  - pick a larger cap.
- **Why:**
  - without a fixed cap, whether a file loads depended on how deep the caller's stack was. The review showed a pack
    kept when called directly and left out 150 frames deeper, so one content tree could give two catalogues;
  - front matter nested 96 to 98 deep passed `CookbookSpec` and then crashed `load_catalogue`;
  - catching the errors removes the crash but keeps the stack dependence;
  - 32 is M1's cap for conditions, and it sits far below both pydantic's limit and Python's recursion limit.
- **Reverse:** remove the cap, and catch both errors where the loaders build their models.
- **Owner review:** open.

**Readings fixed (contract §2.9).** Each takes the reading M3-1's code took, except the budgets rule.
- An `OSError` propagates and is not a content issue. **Reverse:** report it as an L-code and leave the file out.
- `__pycache__` and dot directories under `skills/` are skipped, and dot files under `tables/` are not tables (the
  review's finding 7 was the L013 side of this). **Reverse:** treat them as packs and tables.
- An empty `checks.yaml`, a non-mapping root or a non-mapping entry is L014; duplicates count loaded packs only.
  **Reverse:** read an empty file as no checks.
- Line numbers count `\n` only (finding 3 fixes the code to match). **Reverse:** count PyYAML's line breaks.
- L012 headings are `### ` at column 1 under exactly `## Procedure`. **Reverse:** allow indented headings.
- Mapping keys are literal; `$params.<name>` and `$inputs.<name>` take no path; `$params.x.y` in a longer string
  keeps `.y` as text. **Reverse:** make the last one L007.
- A cookbook's `budgets` take literals only, so the code changes (finding 8). §2.3's table names step budgets only,
  and §2.4 already requires `usd` and `wall_s` to be numbers. **Reverse:** list cookbook budgets in §2.3's table.
- `fields: []` makes a run-time question. **Reverse:** make it L004.
- A value change that canonical JSON does not see leaves the digest unchanged. **Reverse:** none without changing
  M1's `digest()`.

## Decisions after M3-8's review

**When:** 2026-11-05T04:05Z. M3-8's review of 8debf29 returned "fix": three minor findings and five contract
questions. Findings 1 and 3 are code fixes: a non-object content entry raises `DriverError`, and the module docstring
states the contract. The contract changes are below. Two items wait for the lead (§12). Owner review is open for
every entry.

### M3a-D50 — `content` is verbatim, a fallback turn included (§7 rule 2)

- **Decision:** `content` keeps every block in its API position. The echo rule that dropped the declined model's
  blocks before the last `fallback` block is gone.
- **Alternatives:**
  - keep the echo rule;
  - keep it but cover `mcp_tool_use` and orphaned results, which were the review's questions C2 and C3.
- **Why:**
  - anthropic 1.17.0's `BetaFallbackBlockParam` (`types/beta/beta_fallback_block_param.py`) says to echo the turn
    back verbatim, the fallback block in its original position. The server validates thinking runs against that
    boundary, and a turn whose blocks were removed or moved is rejected;
  - CONSENSUS D11 found that Claude 5.5 rejects edited history, which is why history is append-only;
  - no document gave the echo rule a source;
  - every Anthropic entry of `ds_agents_engines.json` sends the server-side fallback beta, so the rule would have
    altered every fallback turn that M3-4 replays;
  - neither the reviewer nor I could check the API offline. Live check 4 replays no fallback turn, so the first live
    fallback turn should confirm this decision.
- **Reverse:** restore the echo rule from 8debf29.
- **Lead:** approved 2026-11-05, after checking `BetaFallbackBlockParam`'s docstring in SDK 1.17.0.
- **Owner review:** open.

**Rule 5's wording.** The round trip compares the two requests as canonical JSON, not byte for byte. `to_dict` writes
keys in the SDK's field order, so the values and the block order are the API's, but the key order may not be.
**Reverse:** compare raw bytes, which needs the API's own key order.

**For the lead (§12):**
- **Stream fidelity.** The SDK merges stream deltas only into block types it knows, so a block it does not know loses
  its streamed body in `content`, with no signal. The proposal is `extra["stream_unmerged"]` as a named degradation.
  The reviewer could not confirm that the API streams deltas for such blocks.
- **Unreported transformations.** `input_transformations` needs the beta `thinking-binding-controls-2026-08-01`, and
  no engine entry sends it.

## The lead's review of Wave 1

**When:** 2026-11-05T06:05Z. The lead reviewed Wave 1 at `d5c9e07` and found it OK to merge after three small
fixes:
- the stream path's unmerged deltas (M3a-D51, below);
- tables parsed from the bytes the pack digest hashed, which M3-1 owns;
- `_HEADING` requiring a space, done in `ce94b4f`.

The lead approved M3a-D50 and the stream-fidelity proposal. The other open items stay open for Wave 2 or later:
`input_transformations`, L-50's data policy, and the mid-stream error mapping.

### M3a-D51 — Unmerged stream deltas are named, never shown (§7 rule 6)

- **Decision:**
  - on the stream path, the driver reads the stream's events. A `content_block_delta` whose pair (block type, delta
    type) the path's SDK accumulator does not merge marks its block;
  - `extra["stream_unmerged"]` lists the marked blocks as `{"index": i, "type": t}`, in index order, and holds no
    block text;
  - M3-4 does not replay such a turn verbatim.
- **Alternatives:**
  - mark every block of a type the SDK does not know, whether or not a delta reached it;
  - merge unknown deltas in the driver. Their semantics are unknown, so that would be a guess;
  - fail the call. The text answer is unaffected, so that would lose a good reply.
- **Why:**
  - the SDK's accumulators drop the streamed body of a block type they do not know, and `content` then claimed to be
    the API's JSON when it was not. Nothing may degrade silently;
  - the lead ruled that the value carries only indexes and types: events are logged and mirrored, and `local_only`
    text is project data.
- **Reverse:** drop the key, and say in §7 that stream-path `content` may lose unknown blocks' bodies.
- **Lead:** approved 2026-11-05.
- **Owner review:** open.

## Wave 2

**When:** started 2026-11-05T14:32Z, after the lead merged Wave 1 (L-58) and started Wave 2.

- **Branch layout:**
  - Wave 2 is built on `claude/m3a-wave2`, made from `milestone/M0` at `d6ee781`, which holds Wave 1 merged at
    `42bc1d4`. So no merge commit was needed;
  - `claude/m3a-wave1` stays at `d32f9fb`.
- **L-50 in V015 and V020:**
  - `local` in `provider_locality` means this PC. A provider on any other host, one on the home network included, is
    `cloud`, so V015 and V020 refuse it under `local_only` (§4.2's comment, V015, V020);
  - the compile-time request names providers only, so labelling a host is the engines file's job;
  - L-50's other parts (`strict`, providers that train on prompts, the vault PII scan) are not V015 or V020. Wave 2
    leaves them to M3-4, where L-50 names its ADR;
  - **Reverse:** count a home-network host as local.
- **Plan.** M3-2 is built in three steps. Each is one Sonnet implementer working test first, committed on its own:
  - A: `policy.py`, `policy.v1.json`, `policy_context.v1.json` and `validator.py` (V001-V021), with
    `tests/plan/test_validator.py`;
  - B: `compiler.py`, `compile_request.v1.json`, `compile_result.v1.json`, `contracts/golden/compile.v1.json`,
    `tests/fixtures/cookbooks/compile/**`, `tests/plan/test_compiler.py` and `test_determinism.py`;
  - C: `cli_plan.py` and `tests/test_cli_plan.py`;
  - then one review, a fix round, a mutation pass and the full suite.
- **Lane rules:**
  - one subagent and one test process at a time, and no workflow;
  - stop at 88% weekly usage, after finishing the current commit, and at once at 90%;
  - hand over before this session's context reaches about 90%.
- **State:** all of M3-2 is built and committed, and the review is next (see "Hand-over" below).
  - step A, `b15e9c6`: policy and validator;
  - step B, `8b09fac`: the compiler;
  - step C, `0f83077`: `dsa plan compile`;
  - the free-step fix, `7b1df41`.

  The full hermetic suite at `7b1df41` gave 4449 passed, 18 skipped and 539 deselected, and ruff is clean.

**Hand-over** (2026-11-05, written for a fresh session).
- **Remaining Wave 2 steps, in order:**
  1. One `dsa-reviewer` for M3-2, read-only, with no pytest while another test process runs. It reviews the Wave 2
     diff from `d6ee781` against §1, §4, §5, §8 to §11, and checks every reading listed in this section.
     - Include this point: `cookbook.v1.json` lost the strict reference patterns in `7b1df41` (they now live only
       in a `StepSpec` validator), so the language-neutral schema is looser than the model. JSON Schema's
       `if`/`then` on `kind` could keep them.
     - `compiler.py` is about 1,390 lines.
  2. A fix round on one Sonnet implementer.
  3. A mutation pass over `policy.py`, `validator.py`, `compiler.py` and `cli_plan.py`. Adapt M3-1's harness
     (`mutate.py`, `mutations.py`, a mirror and `pristine/`) from
     `A:\DS_Vault\caches\tmp\claude\bcb8d7174d067613\558b05d2-0adf-4066-8bab-dd3052589e56\scratchpad\checks\M3-1\`.
     It writes only scratchpad copies, so run it on one worker.
  4. Run the full suite and ruff, then report to the lead: commits, tests, mutation scores, open items and blockers.
- **Lane rules:**
  - one subagent and one test process at a time, and no workflow;
  - commit with `-F` and do not push;
  - never `.env` or `.env.example`;
  - stop at 88% weekly usage. It was 77% at 14:55Z, after steps A to C cost about 1 point;
  - keep commit memory under 60%.
- **Open items carried:**
  - `input_transformations` needs a beta that no engine entry sends (engines file);
  - L-50's `strict`, providers that train on prompts, and the vault PII scan go to M3-4;
  - the mid-stream SSE error is mapped to a non-transient error.

**Step C's readings** (`cli_plan.py`):
1. `CompileRequestFile` is defined in `cli_plan.py` from §8's field list.
   - `provider_locality` defaults to `{}`, so no provider counts as local. The contract gives a default only for
     `gate_policy`;
   - input aliases are `art://<project>/<run_id>/_run/<name>`.
2. Stdout is the `CompileResult` dump, so `warnings` appears whenever the status has that field.
3. Stderr lines are `path:line: code message`, with no column.
4. `--selection` replaces `selection` even when the request has a `classification`.
5. A non-T1 classification, or none, without a selection exits 2 with §8's message.
6. Non-fatal catalogue issues go to stderr, and the compile continues.
7. The request is normalised with `require_nfc=False`.
8. An absolute `engines_snapshot` path stays absolute.

`request_t2.yaml` sits under `tests/fixtures/cookbooks/compile/`. `ds_agents.budget` is imported lazily, so other
`dsa` commands do not load psycopg.

**The free-step fix's readings** (`7b1df41`):
- free steps accept `^[a-z][a-z0-9_]*(?:\.[a-z0-9_]+)+$` in `from` and `^[a-z][a-z0-9_]*(?:\.[a-z0-9_]+)*$` in
  `depends_on`;
- the kind rule runs after the field rules;
- a standalone `InputSpec` no longer enforces `SOURCE`; only `StepSpec` does.

**Step B's blocker, the free-step patterns:**
- §4.4 lets a free step name `<plan step id>.<output>` in `from` and plan step ids in `depends_on`. But M3-1's
  `StepSpec` uses `NameStr` for `depends_on` and `InputSpec.from_` uses `SOURCE` (`^name\.name$`), so a dotted plan id
  is refused. The compiler already accepts plan ids, and its tests bypass the model patterns;
- **reading:** relax the two patterns for `kind: free` steps only; cookbook steps keep the strict ones. This follows
  §4.4's intent. The change is in M3-1's `cookbooks.py` and `cookbook.v1.json`, with a test. **Reverse:** take the
  plan-id form out of §4.4.

**Step B's readings** (`compiler.py`). Each takes one reading where §4 reads two ways. The review checks them, and
owner review is open.
1. A free step's C011 runs in two parts. The checks that need only the step, the first cookbook's params and the
   context run at stage 1. The existence of `from`, `depends_on` and `$steps` targets is checked at stage 3. A free
   step reads only cookbook steps and earlier free steps.
2. `answers` naming an unselected cookbook is C003.
3. A `requires` entry binds to an earlier producer by kind only.
4. V004 has `step=None`, and an incompatible run input does not fall through to the producer search.
5. A recorded override keeps the built record's `alternatives`, and takes `why_not` and `source` from the table row.
   A `chosen` pick must be in a tie's options; a tie may leave it None.
6. Any `requires_lock` step in a cookbook whose block is not confirmatory is C009, informational blocks included.
7. `critic.grounding` is appended before the lock is computed, so it is confirmatory when it descends from the lock
   step.
8. Nulls:
   - a param is nullable when its resolved default is null or its `required_if` is false;
   - C004 applies only to a `$project` default;
   - a literal default of the wrong type is C003.
9. `Pins.images` holds `ds-py` only when some step has a `sandbox.exec*` grant and the request has the image.
10. Late `when` rewrites apply to the `steps.`, `profile.` and `inputs.` roots; `params.*` stays as written (§4.4).
11. A `$steps` reference to a dropped step inside the pre-registration is left to V018, not C006.
12. The lock step is searched for in the confirmatory cookbook only. A `$steps` value naming no step gives "no lock
    step", C009.

The golden digests come from this compiler: they pin regressions and are not an independent computation.

**Step A's readings** (`policy.py`, `validator.py`). Each takes one reading where §4.2 or §5 reads two ways. The
review checks them, and owner review is open.
1. The validator never emits V004, because a built plan keeps no kind on an input; the compiler (step B) builds that
   violation.
2. An L4 grant passes V005 when its agent is in `l4_agents`. Other grants must match `agent_tools`, and an agentless
   step skips V005.
3. V001 reports a `depends_on` to a missing step as `order:`. A cycle is one plan-level violation, and a
   self-dependency counts as one.
4. V006 compares a grant by its own `level`, and a tool step's `tool` by `tool_levels`.
5. A V010 table step is `tool == "tables.evaluate"` with a string `args.table`: a key, or a pack path whose pack must
   match. `choices` are not checked.
6. V011 sums `Decimal(repr(x))`, and its longest path follows `depends_on`.
7. V015 needs any one local engine: the primary or a fallback. V016 checks the primary and every fallback. Both report
   once per step and role.
8. V016 strips up to the first `/`, then `anthropic.`.
9. V018 resolves a path against the longest step id that is a dot-prefix of it. Pre-registration reads are the
   plan's, with the lock step as the reader.
10. V021 checks only `$prereg.` strings.
11. V019 reads "uses image `ds-py`" from `pins.images`.
12. `step_roles` for `knowledge` is the researcher's full role list.
13. `wall_caps` lives in `policy.v1.json` but is not a `PolicyContext` field.

`step_roles` lives in `validator.py`, because §5 names it and §1 gives it no module.

### The lead's review of M3-2 and the fix round

**When:** 2026-11-05. The lead reviewed M3-2 at `7b1df41` and found it OK after one fix round. One Sonnet implementer
did it test first. Each fix has a regression test, which failed before its fix, except the no-block C009 case (fix 4),
which already passed:
1. **(medium) A table in another pack.** Stage 3 rewrote `args.table` to the bare key, so stage 4 skipped a step whose
   table lives in another pack than its path names, and stage 9's V010 could not see the pack. Stage 4 now reports
   V010 `table <key> is in pack <pack>, not <named pack>` (contract §4.3 stage 4). A key missing from the catalogue is
   still V010 at stage 9.
2. **(minor) `sandbox_cpu_s` resolving to 0.** `_step_budget` checked the raw value before `$params` resolution. After
   resolution, a step granted `sandbox.exec*` with `sandbox_cpu_s <= 0` is now C008. This covers free steps too, and
   the stage-1 literal check stays.
3. **(minor) CRLF checkouts.** `test_determinism.py`'s `edit_text` uses `\r\n` forms when the file holds `\r\n`. No
   `.gitattributes` was added.
4. M3a-D52, below.
5. M3a-D53, below.

**Sign-off.** The lead signs off `7b1df41`'s edits to M3-1-owned files: `cookbooks.py`, `cookbook.v1.json`,
`planner_selection.v1.json` and `test_loader.py`. The fix round edits `cookbooks.py`, `cookbook.v1.json`,
`planner_selection.v1.json` and `test_selection.py` (M3-1) under the same ruling. `compile_request.v1.json` also
regenerates, because it embeds `StepSpec`.

### M3a-D52 — An informational block ignores `requires_lock` (§4.5, §4.8)

- **Decision:**
  - a `requires_lock` step whose own cookbook has a pre-registration block that is informational (its
    `confirmatory_when` is false for the given params) is not an error. The flag is ignored, and the IR step gets
    `requires_lock=False`;
  - a `requires_lock` step whose cookbook has no pre-registration block is still C009;
  - this is the lead's ruling on Step B's reading 6.
- **Alternatives:** keep Step B's reading 6, which made any `requires_lock` step in a non-confirmatory cookbook C009.
- **Why:** an informational block is a valid authored state, chosen by params such as `confirm` or `mode`. With
  reading 6, the same cookbook compiled for some params and failed for others because of a flag that matters only when
  the block is confirmatory.
- **Note:** dropping the flag writes no warning. The plan already shows that it has no pre-registration and no
  confirmatory step. A W-code would make it visible at the plan gate, if the lead wants that.
- **Reverse:** make every `requires_lock` step in a non-confirmatory cookbook C009 (reading 6).
- **Lead:** ruled 2026-11-05.
- **Owner review:** open.

### M3a-D53 — The cookbook schema keeps the strict reference patterns by `kind` (§2.4, §9)

- **Decision:**
  - `StepSpec` emits JSON Schema `if`/`then`/`else` on `kind` through `ConfigDict(json_schema_extra=...)`:
    - for `kind: free`, `depends_on.items` takes `FREE_DEPENDENCY` and `inputs.items.properties.from` takes
      `FREE_SOURCE`;
    - for every other kind, they take `NAME` and `SOURCE`;
  - the schema files still regenerate byte-equal from the model;
  - a `pattern` constrains strings only, so `from: null` stays valid;
  - the model validator `_the_reference_patterns` stays, so a refusal is still a field's error.
- **Alternatives:** keep the looser schema of `7b1df41`, with the patterns only in the model validator.
- **Why:** the language-neutral schema must not accept what the model refuses (CLAUDE.md, ADR-0007).
- **Tests:** schema-only tests in `test_selection.py` read the committed `cookbook.v1.json`. `jsonschema` is not a
  dependency, so a small helper evaluates exactly this structure. They cover:
  - a cookbook step's dotted `depends_on` and a dot-less `from` are refused;
  - a bad free id is refused;
  - dotted free plan ids are accepted;
  - `from: null` is accepted.

  One more test checks that the file's patterns are the module's constants.
- **Reverse:** remove `json_schema_extra` and regenerate.
- **Lead:** ruled 2026-11-05.
- **Owner review:** open.

### The mutation pass (hand-over step 3)

- **Harness:** M3-1's runner, adapted. It ran on one worker over a `git archive` mirror of `77460b0` and wrote only
  scratchpad copies. The test map was: compiler → `test_compiler.py` and `test_determinism.py`; validator and policy
  → `test_validator.py` and `test_compiler.py`; `cli_plan.py` → `test_cli_plan.py`. The 365 hand-written mutations
  are about 245 compiler, 71 policy and validator, and 30 CLI. None was skipped or broken.
- **Score:** before new tests, 281 of 354 non-equivalent mutants were caught (79.4%). After 61 new test functions in
  `test_compiler.py`, `test_validator.py` and `test_cli_plan.py`, all 354 are caught (100%).
- **The 11 equivalent mutants:**
  - a self-ancestor check that `reader_ancestors` already covers (validator);
  - a free-step self-reference that `target is None` already refuses;
  - two `$profile` branches that L008 makes unreachable for loaded cookbooks;
  - `critic.grounding`'s `reached`, which nothing reads;
  - a 1e-16 change to Z that `round_computed` hides;
  - the two p80 clamps, which act only when `p90 < p50`, a case stage 1 and the loader refuse;
  - grants that are already built sorted;
  - choice tables that the steps loop already pins;
  - `_step_budget`'s kind guard, because `StepSpec` refuses `tools` on a tool step.
- **Observations, not bugs:**
  - `_wire`'s `cb.profiler is None` branch is dead. A catalogue built without the loader and holding an ambiguous
    profiler would leave `$profile.x` as literal text;
  - four `_free_problems` checks cannot be reached through `StepSpec`: `gate`, two critics, the `depends_on` shape and
    the `from` shape. The tests reach them with `object.__setattr__`.

**State after the fix round:** M3-2 is reviewed, fixed and mutation-tested. Wave 2 waits for the lead's merge.
- the fix round: `2957231`;
- notes: `77460b0`;
- the mutation tests and these notes: the commit after `77460b0`. Full suite there: 5048 passed, 18 skipped, 9 deselected, 8 xfailed; ruff clean.

**Hand-over** (2026-11-06; supersedes the steps above). The lead stopped the lane at 83% weekly usage.
- Every Wave 2 step is done: review, fix round, mutation pass, full suite and ruff. Nothing of Wave 2 is left.
- The next work is the lead's call after the weekly reset (2026-11-08): the merge of `claude/m3a-wave2`, then
  M3a's next wave.
- **Open items carried:**
  - M3a-D52 drops an informational block's `requires_lock` with no warning. A W-code would show it at the plan gate,
    if the lead wants one;
  - `_wire`'s dead `cb.profiler is None` branch (above);
  - `input_transformations` needs a beta that no engine entry sends (engines file);
  - L-50's `strict`, providers that train on prompts, and the vault PII scan go to M3-4;
  - the mid-stream SSE error is mapped to a non-transient error.
- **Worktree note:** this session took `claude/m3a-wave2` into worktree `vigorous-shirley-b1f3c6`, and left
  `milestone-m3a-e855a0` on a detached HEAD at `cc5e873`, which was clean.
