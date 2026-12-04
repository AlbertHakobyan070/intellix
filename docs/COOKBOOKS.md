# COOKBOOKS — the format specification and the catalogue

> Follows [`debate/CONSENSUS.md`](debate/CONSENSUS.md) D7 (Plan IR), D9 (knowledge), D10 (format),
> D17 (side-effect levels). The compiler, validator and checks runner live in `ds_agents` (TRD);
> this document is the contract they implement and the content authors follow. Exemplars that
> conform to it: `cookbooks/stats/ab_test.md`, `cookbooks/ml/tabular_classification.md`,
> `cookbooks/db/select_engine.md`, `cookbooks/ts/forecast_univariate.md`, and the skill packs
> `skills/stats.test_selection/`, `skills/ml.validation_design/`, `skills/db.selection/`.

## 0. The pieces and where they live

| Piece | What it is | Where |
|---|---|---|
| **Cookbook** | one workflow template that compiles into plan steps; one Obsidian-native Markdown file | `cookbooks/<area>/<id-without-area>.md` (`cookbooks/stats/ab_test.md` for `stats.ab_test`) |
| **Cookbook goldens** | tasks with known truth that the cookbook must pass | `cookbooks/<area>/goldens/<name>.yaml` |
| **Skill pack** | competence loaded into an agent for a step: procedure, decision tables, deterministic checks, report templates, critic rubrics | `skills/<pack>/{SKILL.md, tables/*.csv, tables/*.golden.json, checks/*.py, checks/checks.yaml, checks/test_*.py, templates/, rubrics/}` |
| **Shared helpers** | the reference evaluators every pack's tests use; the compiler must match them | `skills/_shared/{decision_table.py, condition.py, test_shared.py}` |
| **Contracts** | JSON Schemas of artifact kinds (`tabular.v1`, `data_profile.v1`, `split_spec.v1`, `method_choice.v1`, …) | `contracts/` (TRD) |

Three rules hold everywhere: **no code in content** (conditions are a restricted grammar parsed to
an AST, tables are CSV, templates are Mustache-style text); **every number has a source** (a
check, a table row, a citation); **packs never import each other** (only `skills/_shared`).

## 1. The cookbook file

A cookbook is one Markdown file. The YAML front matter is the **compiled part**; the body is the
**procedure** in SKILL.md style (purpose, when to use, procedure per step, interpretation language,
pitfalls, references). The compiler reads only the front matter; the agent that runs a step reads
the body section for that step.

### 1.1 Front-matter fields

| Field | Type | Required | Meaning |
|---|---|---|---|
| `id` | `<area>.<name>` | yes | unique; area ∈ the catalogue areas (§10); name `[a-z][a-z0-9_]*` |
| `version` | semver | yes | §7 |
| `title` | string | yes | one line |
| `area` | string | yes | must equal the id's prefix and the directory |
| `status` | `draft \| stable \| deprecated` | yes | `draft` never auto-selects; `deprecated` compiles with a banner |
| `tier_min` | `T1 \| T2 \| T3` | yes | the lowest tier that may run it (T1 means it has a single-step path) |
| `desk` | `<agent>.<desk>` | yes | default owner of its agent steps (`analyst.statistics`, `data_engineer.db_design`) |
| `match` | object | yes | `intents` (controlled vocabulary), `keywords`, `data_kinds`, `question_kinds` (D9 kinds); used by intake (T1 trigger match) and offered to the planner (T2/T3) |
| `params` | map name → param spec | yes | §3.1 |
| `requires` | list of `{name, kind, contract, when?}` | yes (may be empty) | input artifacts the plan must bind |
| `produces` | list of `{name, kind, schema?, deliverable?, when?}` | yes | outputs; `deliverable: true` reaches the owner |
| `preregistration` | object or `null` | yes | §1.2 |
| `skills` | list of pack ids | yes | packs loaded by default for the cookbook's agent steps |
| `steps` | list | yes | §2 |
| `budgets` | map tier → `{usd, wall_s}` | yes | caps per tier; the validator keeps 15 % reserve |
| `eta_priors` | map step id → `{p50_s, p90_s}` | yes | the lognormal prior per step (D12) |
| `knowledge` | `{noetrix_queries: [...], argus: never \| allowed_for_current_fact \| allowed}` | yes | queries the researcher may ground steps with; whether an ARGUS run may be spent |
| `goldens` | list of paths relative to the cookbook's directory | yes | §8 |
| `changelog` | list of `{version, date, note}` | yes | |
| `digest` | — | **never authored** | sha256 of the canonical front matter + body, computed by the loader and pinned in plans |

### 1.2 The pre-registration block

For confirmatory work the block names what is locked into the plan digest at the plan gate
(CONSENSUS D7). Values may reference params and step outputs (`$params.metric`,
`$steps.select.method.test`); the compiler resolves them when the lock point is reached.

```yaml
preregistration:
  confirmatory_when: "params.mode == 'analyze'"   # condition; false → the block is informational
  primary_metric: $params.metric
  hypotheses: [{id: H1, claim: "...", family: $steps.select.method.test, alpha: $params.alpha, sided: $params.sided}]
  multiplicity: holm                              # holm | hochberg | benjamini_hochberg | none
  guardrails: $params.guardrails
  stop_rule: $params.stop_rule                    # fixed_horizon | sequential_msprt
  cv_scheme: $steps.split.split_spec.scheme       # modelling cookbooks
  holdout_fingerprint: $steps.split.split_spec.holdout_fingerprint
  baselines: [naive_difference]
  outcome_blind_profile: true                     # steps before the lock may not read the outcome by arm
```

The **lock point** is the first step marked `requires_lock: true` (default: the first `agent_task`
whose `desk` is an analysis desk after every `decision` step it depends on). Everything before it
must be outcome-blind when `outcome_blind_profile` is true; the validator rejects a plan whose
profiler step before the lock lacks `outcome_blind: true`. After the lock, a change to any locked
field is a `plan.deviation` event that needs the owner's acknowledgement.

### 1.3 Body sections

`# Title`, `## Purpose`, `## When to use, when not`, `## Procedure` (one `### <step id>` per step —
the agent receives exactly its step's section plus the pack's `SKILL.md`), `## Interpretation
language`, `## Pitfalls`, `## References`. Obsidian renders it; the compiler ignores it; the
reporter may quote the interpretation language.

## 2. Steps

### 2.1 Step fields

| Field | Applies to | Meaning |
|---|---|---|
| `id` | all | unique within the cookbook; the plan namespaces it `<cookbook id>.<step id>` |
| `title` | all | optional |
| `kind` | all | `agent_task` (an agent runs a bounded tool loop) · `tool` (a deterministic service: `profiler.profile`, `tables.evaluate`, `ts.backtest_spec`, …) · `knowledge` (a researcher route) · `gate` (approval or question) · `map` / `reduce` (fan-out over `over:` items and the join) · `free` (a typed step the planner wrote itself; always gated) |
| `when` | all | a condition (§3.2); false → the step is dropped at compile time, or, if it references `profile.*`/`$steps.*`, resolved by the scheduler when its inputs exist (a *late-bound* step) |
| `depends_on` | all | step ids; plus every step named in `inputs[].from` |
| `agent`, `desk`, `skills` | agent_task | owner and the packs loaded; `skills` entries may be `{id, when}` |
| `tool`, `args` | tool | the service and its arguments (`$` references allowed) |
| `inputs` | all | `[{name, from?: "<step>.<output>", optional?}]`; without `from`, `name` binds to a cookbook `requires` entry |
| `outputs` | all | `[{name, kind, schema?, deliverable?}]`; every output is an artifact with a sha256 |
| `tools` | agent_task | allow-list; must be ⊆ the agent's profile (TRD §Agents); each tool carries a side-effect level |
| `side_effect_max` | agent_task, tool | the highest level the step may use (L0–L4); the compiler inserts gates by policy |
| `acceptance` | all but gate | `[{check, args?, on_fail?, blocking?, when?}]`; `check: critic` with `rubric`, `min_score`, `blocking` runs the critic (§6.4) |
| `budget` | all | `{usd, tokens, wall_s, tool_calls, sandbox_cpu_s}`; arithmetic over params is allowed (`$params.tune_budget_minutes * 60`) |
| `retry` | all | `{max_attempts, on: [transient, acceptance_failed, timeout], fresh_context}` |
| `on_exhausted` | all | `replan \| degrade:<name> \| skip \| ask_owner \| abort` |
| `eta_prior` | all | `{p50_s, p90_s}`; overrides the cookbook-level prior |
| `gate` | gate | `{kind: approve \| question \| choose, prompt, fields?, options?, default, timeout_s}`; a `question` gate produces `question.*` events with buttons |
| `over`, `item` | map | the list artifact to fan out over and the item variable |
| `requires_lock` | all | marks the lock point (§1.2) |

### 2.2 `$` references

`$params.<name>` (resolved at compile), `$inputs.<name>` (the bound artifact), `$steps.<step>.<output>`
and `$steps.<step>.<output>.<path>` (an upstream artifact or a field inside its JSON), `$profile.<path>`
(shorthand for the profile artifact of the nearest `profiler.profile` step), `$prereg.<field>`,
`$project.<field>`, `$run.seed`. References are data paths, never expressions; the only arithmetic
allowed is `+ - *` between a reference and a number inside `budget` values.

## 3. Params and conditions

### 3.1 Param types

`string`, `int`, `float`, `bool`, `enum` (`values`), `column_ref` (must exist in the bound tabular
input), `column_list`, `table_ref` (an artifact id), `date`, `duration` (pandas offset or ISO
8601 duration), `list[<type>]` (quote it inside a flow mapping: `{type: "list[float]"}`, since YAML
reads a bare `[` as a sequence), `json`. Common keys: `required`, `required_if` (a condition over
`params`), `default` (a literal or a `$project.*` reference), `min`, `max`, `description`.
Unknown params and type errors fail compilation; missing required params become question cards
before compilation finishes (T1: before the step runs).

### 3.2 The condition grammar

Used by `when`, `required_if`, `confirmatory_when`, `skip_when` and skill `applies_when`. Parsed to
an AST stored in the plan revision; **never evaluated as code**. Reference parser and evaluator:
`skills/_shared/condition.py`.

```ebnf
condition  = or_expr ;
or_expr    = and_expr , { "or" , and_expr } ;
and_expr   = unary , { "and" , unary } ;
unary      = "not" , unary | primary ;
primary    = "(" , or_expr , ")" | predicate ;
predicate  = path , ( cmp_op , literal
                    | [ "not" ] , "in" , ( set | range )
                    | "exists"
                    | "is" , [ "not" ] , "null" ) ;
cmp_op     = "==" | "!=" | "<" | "<=" | ">" | ">=" ;
path       = ident , { "." , ident } ;        (* roots: profile params goal prefs data design task workload deploy ops run *)
literal    = number | string | "true" | "false" | "null" ;
set        = "{" , literal , { "," , literal } , "}" ;
range      = ( "[" | "(" ) , number , "," , number , ( "]" | ")" ) ;
number     = [ "-" ] , ( digits , [ "." , digits ] | "inf" ) ;
string     = "'" , { char - "'" } , "'" | '"' , { char - '"' } , '"' ;
ident      = ( letter | "_" ) , { letter | digit | "_" } ;
```

AST nodes: `{"op": "and"|"or", "args": [...]}`, `{"op": "not", "arg": …}`, `{"op": "=="|"!="|"<"|"<="|">"|">=", "path", "value"}`,
`{"op": "in"|"not_in", "path", "values"}`, `{"op": "in_range"|"not_in_range", "path", "lo", "hi", "lo_inc", "hi_inc"}`,
`{"op": "exists"|"is_null"|"is_not_null", "path"}`. Semantics: a missing path makes comparisons
false, `exists` false and `is null` true; order comparisons and ranges need numbers on both sides
(booleans are not numbers); `==` compares numbers within 1e-9, bools with bools, strings exactly.
The validator rejects a path whose root is not in the list above.

## 4. CSV decision tables

A decision table turns a profile into a method deterministically. Reference evaluator (the
executable specification): `skills/_shared/decision_table.py`; every pack's `checks/test_*_tables.py`
runs its goldens through it, and the compiler's evaluator must produce identical records.

### 4.1 Layout

- File `skills/<pack>/tables/<name>.csv`, UTF-8, a header row, no blank data cells.
- **`rule_id`** is the first column: unique, `[a-z][a-z0-9_]*`; the last row's id is `default`.
- **Condition columns**: every column that is not `rule_id`, `why_not`, `source`, `notes` and does
  not start with `out.`. The column name **is the input path** (`profile.outcome.type`,
  `design.groups`, `workload.kind`), looked up in the nested inputs the step passes.
- **Output columns** start with `out.` (`out.test`, `out.engine`). `out.tie` (`true`/`false`) and
  `out.options` (a set) mark a **tie row**.
- **`why_not`** (required): why the alternatives were not chosen under this row's conditions; shown
  at the plan gate next to the choice. **`source`** (required): the citation. `notes` optional.
  The default row may carry `-` as its source.

### 4.2 Cell grammar (condition cells)

| Cell | Matches |
|---|---|
| `*` | anything, **including a missing input** (the only cell that does) |
| `null`, `true`, `false` | that literal (booleans match only booleans) |
| `12`, `-3.5`, `inf` | the number, within 1e-9 |
| `binary`, `two_sided` | the string, case-sensitive (`[A-Za-z_][A-Za-z0-9_./+-]*`) |
| `{a,b,c}` / `!{a,b}` | membership / non-membership (elements are literals) |
| `[0,30)`, `(2,inf]`, `[5,5]` | numeric ranges; `inf` and `-inf` allowed |
| `<5`, `<=5`, `>5`, `>=5` | numeric comparisons (non-numbers never match) |
| `!=5`, `!=binary` | not equal |

Output cells are free text, except `out.tie` and `out.options`. Lists inside an output cell use
`;` (`qq_plots;variance_ratio`) so the CSV stays unambiguous.

### 4.3 Matching

A row matches when **every** condition cell matches. Rows are tried **top to bottom; the first
match wins**; every later matching row is an *alternative*. The `default` row (all wildcards, last)
always matches, so a choice always exists. A row that is all wildcards but is not the default is a
validation error (it would hide every later row). Missing inputs are reported, never guessed.

### 4.4 The MethodChoice record

```json
{"table": "test_selector.csv", "digest": "<sha256 of the file>", "rule_id": "cont2",
 "selected": {"test": "welch_t", "effect_size": "hedges_g", "ci_method": "welch_t_interval", "...": "..."},
 "alternatives": [{"rule_id": "default", "test": "tie", "...": "..."}],
 "rule_or_rationale": "table:test_selector.csv@<digest12>#cont2",
 "why_not": "student_t: assumes equal variances ...", "source": "Delacre, Lakens & Leys 2017; ...",
 "tie": false, "options": [], "missing_inputs": ["profile.min_expected_count"]}
```

It is written as a `method_choice.v1` artifact, copied into the plan revision, and shown at the plan
gate. On `tie: true` the planner calls `method.select` with exactly `options`; its degradation
`owner_choice_gate` asks the owner; the answer is recorded with `rule_or_rationale: "owner:<id>"` or
`"llm:method.select@<call_key>"`. The owner may always pick an alternative at the gate; that too is
recorded. Nothing outside the table's rows and options can be chosen.

### 4.5 Table goldens

`skills/<pack>/tables/<name>.golden.json`:

```json
{"table": "<name>.csv", "cases": [
  {"name": "...", "given": {"profile": {"outcome": {"type": "binary"}}, "design": {"groups": 2, "paired": false}},
   "expect": {"rule_id": "bin2", "out.test": "two_proportion_z", "tie": false, "missing_inputs": ["profile.min_expected_count"]}}]}
```

`run_goldens()` in the shared module executes them; a pack's `checks/test_<pack>_tables.py` asserts
the table validates and the goldens pass. Every row must be reached by at least one golden case
(the moderator's CI adds a coverage assertion in M8).

## 5. Skill packs

### 5.1 Layout

```
skills/<pack>/
├── SKILL.md                 front matter: name, version, description, provides, loads_for, desk; body: the procedure
├── tables/*.csv             decision tables (§4) and their *.golden.json
├── checks/*.py              pure functions (numpy/scipy/pandas only; no I/O, no network, no LLM)
├── checks/checks.yaml       the check registry: id → entry point, argument bindings, defaults (§6.3)
├── checks/test_<pack>_*.py  pytest files the moderator runs (unique basenames across packs)
├── templates/               report templates (Mustache-style placeholders) and artifact schemas
└── rubrics/*.md             critic rubrics with front matter (rubric id, pass_score, judge_role)
skills/_shared/              decision_table.py, condition.py (reference evaluators) and their tests
```

Pack ids are `<area>.<name>` and may be shared by several cookbooks; a cookbook's `skills` list
and a step's `skills` list name them. The front matter of every pack is always visible to its
agent (name, description, what it provides); the body loads when a step names the pack. Packs
import only `skills/_shared`; tests add `skills/` to `sys.path`.

### 5.2 SKILL.md front matter

`name`, `version` (semver), `description` (one sentence the agent reads to decide relevance),
`provides: {tables, checks, rubrics, templates}`, `loads_for` (cookbook ids), `desk`. Optional
`applies_when` (a condition) for packs that only make sense on some profiles.

## 6. The checks library

### 6.1 Taxonomy

| Family | What it guards | Examples |
|---|---|---|
| `schema.*` | artifact contracts | `schema.json` (output validates against its schema), `schema.tabular_contract` (pandera contract), `schema.method_choice_within_options` |
| `dq.*` | data quality before analysis | `dq.rows_min`, `dq.unique_key`, `dq.nulls_max`, `dq.range`, `dq.referential_integrity`, `dq.freshness`, `dq.outlier_share`, `dq.gaps_share`, `dq.arms_present`, `dq.target_present`, `dq.pii_scan` |
| `stat.*` | statistical validity | `stat.srm`, `stat.effect_ci_present`, `stat.multiplicity_applied`, `stat.power_reported`, `stat.power_recomputed`, `stat.stop_rule_respected`, `stat.method_matches_choice`, `stat.assumptions_logged`, `stat.vif`, `stat.residual_independence`; the estimators `stat.two_sample.*` |
| `leak.*` | leakage, before any model | `leak.target_in_features`, `leak.suspicious_correlation`, `leak.temporal_split`, `leak.split_disjoint`, `leak.feature_after_label`, `leak.preprocessing_in_pipeline` |
| `model.*` | honest model evaluation | `model.baselines_present`, `model.cv_fold_std_reported`, `model.implausible_score`, `model.tuning_nested`, `model.beats_baseline_with_margin`, `model.holdout_fingerprint_match`, `model.holdout_scored_once`, `model.calibration_reported`, `model.threshold_from_validation`, `model.train_test_gap`, `model.slice_metrics`, `model.explanation_on_validation_data`, `model.correlated_features_caveat` |
| `fc.*` | forecasting | `fc.regular_frequency`, `fc.minimum_history`, `fc.backtest_windows_min`, `fc.baselines_present`, `fc.rolling_origin_used`, `fc.same_windows_as_baselines`, `fc.beats_seasonal_naive`, `fc.residual_autocorrelation`, `fc.interval_coverage`, `fc.horizon_matches` |
| `causal.*` | identification and estimation | `causal.overlap_positivity`, `causal.balance_smd`, `causal.refutation_tests`, `causal.sensitivity_evalue`, `causal.stratified_effect`, `causal.parallel_trends` |
| `report.*` | deliverables | `report.numbers_traced` (every number in the text equals an artifact value, verbatim-matched; untraced numbers are cut), `report.claims_cited`, `report.prereg_adherence`, `report.limitations_present`, `report.sections_present`, `report.why_not_present` |
| `repro.*` | reproducibility | `repro.seeded`, `repro.environment_pinned`, `repro.notebook_reexecutes`, `repro.artifact_digests_match` |

### 6.2 Function contract

Every check is a **pure function** in a pack's `checks/*.py`: data in (arrays, frames, dicts,
scalars), a result dict out, no I/O, no network, no LLM. Signatures are specific to the check
(`srm_check(counts, expected_ratios=None, *, alpha=0.001)`,
`check_no_temporal_leakage(train_times, test_times, *, embargo=None)`,
`welch_t(x, y, *, alpha=0.05, alternative="two-sided")`); the registry binds them (§6.3).
The result dict:

```json
{"check_id": "stat.srm", "status": "pass | warn | fail | error", "message": "one line for cards and the critic",
 "details": {"...": "every number the message quotes, machine-readable"}, "citation": "why this rule exists"}
```

`error` means the check could not run (bad inputs); it counts as `fail` for a blocking check and as
`warn` otherwise. Estimator functions (`stat.two_sample.*`) return `pass` when the estimate is
valid and `warn` with a caveat list when a small-sample or sparse-count condition applies.

### 6.3 The registry and the runner

`skills/<pack>/checks/checks.yaml` maps each check id to `entry: <module>:<function>`, `binds`
(argument → `$artifact.<name>.<path>` or `$args.<name>` or `$run.seed`), default `args`,
`on_fail_default`, `blocking_default`, an optional `skip_when` condition and the `citation`. The
runner (`ds_agents`, TRD §Checks) resolves the bindings from the step's inputs and outputs, runs
the function in the step's kernel (pure functions travel by source), writes the result to the
step's `checks.json`, emits `step.acceptance` events and applies `on_fail`. A check id that is not
in any loaded pack's registry fails compilation.

### 6.4 `on_fail` semantics

| `on_fail` | Effect |
|---|---|
| `retry` | the step re-runs with the check's message in a fresh context, bounded by `retry.max_attempts`; then `on_exhausted` |
| `degrade:<name>` | the named deterministic degradation is applied and logged (`step.degraded`); the report carries a banner |
| `gate` | the **branch** pauses; the owner gets the message and the options (continue, fix, abort); other branches run on |
| `abort` | the step fails; its `on_exhausted` policy decides (`replan`, `ask_owner`, `abort`) |
| `warn` | recorded; shown to the critic and in the report's limitations; execution continues |

`blocking: false` on an acceptance entry turns any failure into `warn`. `check: critic` entries run
the critic with the named rubric; `min_score` and the rubric's blocking conditions decide
`pass`/`revise`/`fail`; `blocking: true` makes `fail` behave like `abort`.

## 7. Versions and digests

- **Semver.** MAJOR: a param, contract or pre-registration field changes meaning or is removed;
  MINOR: steps, checks, tables, params with defaults are added; PATCH: body text, citations, prior
  tweaks. Tables and packs version independently; a cookbook pins `skills` by pack id and the plan
  pins the pack **digest** at compile time.
- **Digests.** Cookbook: sha256 of the canonical front matter (RFC 8785 JSON of the parsed YAML)
  plus the body bytes. Pack: the Merkle root over `SKILL.md`, `tables/`, `checks/`, `templates/`,
  `rubrics/` (file path + sha256, sorted). Table: sha256 of the CSV bytes (it appears in every
  `MethodChoice.rule_or_rationale`).
- **Pins.** A plan revision records `{cookbook id, version, digest}`, `{pack id, version, digest}`,
  `{table, digest}` per choice, the engines snapshot and the image digests. A resume, replay or fork
  uses the pinned digests; a changed table never silently alters an old run.
- **Compatibility.** A cookbook declares `tier_min`; the catalogue (§10) declares the wave; a
  `deprecated` cookbook still compiles for replays.

## 8. Golden tests

### 8.1 Cookbook goldens — `cookbooks/<area>/goldens/<name>.yaml`

```yaml
golden: stats.ab_test/ab_known_lift
cookbook: stats.ab_test
version_min: 1.2.0
mode: hermetic                       # hermetic: compile + tables + checks on generated data with recorded LLM calls; live: real calls
params: {mode: analyze, unit_column: user_id, arm_column: arm, metric: converted, control_arm: A, alpha: 0.05}
inputs:
  events: {generator: ab_conversion, seed: 7, params: {n_per_arm: 24000, p_control: 0.0410, p_treatment: 0.0445}}
owner_answers: {}
expect:
  compile:
    steps: [profile, srm, select, analyze, memo]      # present, in dependency order; dropped steps absent
    preregistration: {primary_metric: converted, multiplicity: holm, stop_rule: fixed_horizon}
    digest_stable: true                                 # three compiles → one digest
    gates: [plan]
  method_choices: {select: {rule_id: bin2, "out.test": two_proportion_z}}
  checks: {stat.srm: pass, stat.effect_ci_present: pass, stat.multiplicity_applied: pass, report.numbers_traced: pass}
  truth: {risk_difference: 0.0035, tolerance: {risk_difference: 0.0015}, ci_covers_truth: true}
  deliverables: [decision_memo]
  must_not: [{method_used: student_t}, {claim_matches: "no difference"}]
budget_max: {usd: 1.20, wall_s: 1800}
```

Every cookbook ships at least one *known-truth* golden and one *trap* golden (a planted fault that a
check must catch; the catalogue's `traps` column names them, the trap definitions are in
`EVALUATION.md` §4). `cookbook-factory` proves the goldens before a cookbook is marked `stable`.

A golden may also set `tier` (default: the cookbook's `tier_min`; a lower tier is `golden_invalid`) and `data_policy` (default
`local_only`); both are fields of `Golden` in `cli_cookbook.py`. `dsa cookbook test --live` stays T1: under `--live` a golden whose
effective tier is above T1 is `golden_invalid`.

### 8.2 What CI runs

Table goldens and shared-evaluator tests (`pytest skills`), check unit tests, cookbook compile
goldens (compile only, digest stability), hermetic goldens with recorded calls; the live goldens run
nightly (`EVALUATION.md` §9).

## 9. How compilation works

Inputs: the request, the tier, the owner's params, the project (`data_policy`, preferences), the
catalogue, the engines snapshot and, for late-bound parts, the profile artifact.

1. **Select.** T1: intake's trigger match picks one cookbook by `match` (no planner LLM). T2/T3: the
   planner (`plan.draft`, structured output) returns `{cookbooks: [{id, params}], free_steps,
   rationale}`; ids must exist in the catalogue with `status: stable` (or `draft` only when the
   owner asked), `tier_min ≤ tier`.
2. **Resolve params.** Types, defaults, `required_if` (a condition over `params`), `column_ref`
   existence against the bound inputs. Missing required params become question cards; compilation
   waits for the answers (T1: the single question card; T2/T3: batched).
3. **Expand.** Load each cookbook by id (digest pinned); evaluate `when` on `requires`, `produces`
   and `steps` against `params` (and `project`); steps whose conditions reference `profile.*` or
   `$steps.*` stay in the plan as **late-bound** with their AST; namespace ids; attach `skills`,
   `acceptance`, `budget`, `eta_prior` defaults from the cookbook and the packs; substitute
   `$params.*`.
4. **Link.** Bind `inputs` by `from:` or by name to `requires`; chain cookbooks by matching
   `produces` kinds to `requires` kinds; add the `profiler.profile` step when any cookbook
   requires a profile and none exists; insert `tables.evaluate` outputs as `method_choice.v1`
   artifacts.
5. **Apply policy.** Insert gates: L2 tools are approved at the plan gate within budget; L3 steps
   go through the outbox and a gate; L4 per action, never pre-approved. Bind roles under the
   project's `data_policy`. Add the critic's plan pass (T2+), results pass (every `check: critic`)
   and grounding pass (every deliverable). Compute budgets with a 15 % reserve and ETA priors.
   Mark the **lock point** and verify outcome-blindness before it.
6. **Validate.** Acyclic; every input bound and kind-compatible with its contract; `tools ⊆` the
   agent's profile; `side_effect_max` within policy; every condition parses and uses known roots;
   every table exists (digest recorded) and every check id is registered; every output consumed or
   a deliverable; budgets fit the tier cap; the pre-registration resolves (or is deferred to the lock
   point with its references intact).
7. **Freeze.** Canonical JSON (RFC 8785) over steps, pins, params, resolved pre-registration and
   recorded choices → the revision digest. A `MethodChoice`, an owner answer or a `method.select`
   result appends a new revision with `parent_revision` and the recorded choice; the plan gate shows
   the diff.

**Determinism statement.** `compile(cookbook digests, params, profile digest, project prefs,
recorded choices, engines snapshot) → revision digest` is a pure function. LLMs appear only at
Select (recorded in the revision) and at `method.select` on table ties (recorded). CI compiles every
golden three times and requires one digest (CONSENSUS: plan determinism 100 %).

## 10. The catalogue (81 cookbooks)

Columns: id · purpose · desk · skill packs · tables · traps (`EVALUATION.md` §4) · wave. Waves:
**W1** = M5 (exactly the eight below), **W2** = M9a (T2 breadth), **W3** = M9b, **W4** = M9c.
Status today: the four exemplars are authored (`stats.ab_test`, `ml.tabular_classification`,
`db.select_engine`, `ts.forecast_univariate`); everything else is specified here and built by
`cookbook-factory`.

### Wave 1 (M5) — exactly these eight

| id | purpose | desk | skill packs | tables | traps |
|---|---|---|---|---|---|
| `eda.profile` | outcome-blind data profile: schema, missingness, cardinality, time and entity structure, target type, leakage candidates, PII flags → `data_profile.v1` | analyst.eda | eda.profiling, fe.leakage | — | 4, 18 |
| `stats.ab_test` | design or confirmatory analysis of a randomised experiment with SRM, pre-registration, table-chosen test, CUPED, stop rule | analyst.statistics | stats.test_selection, stats.power, stats.experiment_design | test_selector | 1, 2, 3, 13, 15, 16 |
| `ml.tabular_classification` | split → baselines → tuned GBM → calibration → explanation → model card, with the holdout fingerprinted | analyst.ml | ml.validation_design, ml.model_family, fe.engineering, ml.evaluation, ml.explainability | cv_scheme, model_family | 4, 5, 6, 7, 8, 9, 21 |
| `ts.forecast_univariate` | diagnostics, pre-registered rolling-origin backtest, statistical baselines, selection, intervals | analyst.time_series | ts.diagnostics, ts.forecasting | — (backtest selection rule) | 11, 12 |
| `db.erd_normalized` | requirements → entities, keys, constraints, indexes; 3NF model, mermaid ERD, DDL | data_engineer.db_design | db.schema_design, db.selection | normalization_checks | — |
| `data.ingest_files` | inbox or attachments → raw zone, schema and dtype inference, profile, contract draft, licence/PII triage | data_engineer.acquisition | data.acquisition, de.contracts_dq | file_kind_handlers | 18 |
| `report.analysis_or_slides` | cited report (md/html/pdf) or slides from artifacts and evidence; numbers traced; limitations | reporter | report.writing, viz.charts | — | 19 |
| `knowledge.vault_answer` | cited answer from the owner's vault only (Noetrix); abstains when the vault is silent | researcher | knowledge.navigator | — | 22 |

### Wave 2 (M9a) — T2 breadth

| id | purpose | desk | skill packs | tables | traps |
|---|---|---|---|---|---|
| `stats.descriptive_summary` | robust summaries, bootstrap intervals, effect sizes for a first look | analyst.statistics | stats.test_selection | — | — |
| `stats.hypothesis_test` | table-chosen test with assumptions reported, effect size, CI, power | analyst.statistics | stats.test_selection, stats.power | test_selector | 14, 15, 20 |
| `stats.power_sample_size` | power and sample size for means, proportions, survival; MDE curves | analyst.statistics | stats.power | power_method | — |
| `stats.multiple_testing` | FWER/FDR control tied to the pre-registered families | analyst.statistics | stats.test_selection | multiplicity_method | 3 |
| `prep.clean_impute` | cleaning and imputation inside CV pipelines, with indicators and a before/after DQ report | analyst.eda | prep.missing, de.contracts_dq | imputation_method | 8 |
| `fe.tabular` | feature engineering and selection inside pipelines; nested target encoding | analyst.ml | fe.engineering, fe.leakage | encoder_choice | 8 |
| `fe.leakage_audit` | target, temporal and split leakage audit of an existing dataset or notebook | analyst.ml | fe.leakage, ml.validation_design | cv_scheme | 4, 5, 6, 7, 9 |
| `ml.tabular_regression` | the classification spine for a numeric target, with residual analysis | analyst.ml | ml.validation_design, ml.model_family, ml.evaluation | cv_scheme, model_family | 5, 6, 9 |
| `ml.model_evaluation_report` | metrics with intervals, calibration, slices, error analysis for an existing model | analyst.ml | ml.evaluation | metric_choice | 21 |
| `ml.explain_fairness` | SHAP and permutation importance, PDP/ICE, fairness metrics by protected group, caveats | analyst.ml | ml.explainability | — | — |
| `de.contract_and_dq` | data contract (pandera/soda) from the profile; a DQ suite with thresholds | data_engineer.elt | de.contracts_dq | dq_rule_defaults | 18 |
| `de.elt_medallion` | idempotent bronze/silver/gold loads in DuckDB/Parquet with contracts between zones | data_engineer.elt | de.elt, de.contracts_dq | — | — |
| `db.select_engine` | workload and shape → engine, modelling style, ADR with why_not | data_engineer.db_design | db.selection | db_selection | — |
| `viz.chart` | question → chart type; an accessible, annotated figure with its data | analyst.visualisation | viz.charts | chart_choice | — |
| `report.decision_memo` | one-page recommendation with the estimate, the uncertainty and what was not tested | reporter | report.writing | — | 19 |
| `research.problem_framing` | goal → task type, success metric, hypotheses, pre-registration draft, data needs | planner | research.framing | task_type | 14 |
| `data.license_pii_audit` | licence classification and PII scan before data enters a prompt or a model | data_engineer.acquisition | data.acquisition | pii_patterns | 18 |
| `ts.diagnostics` | frequency, gaps, STL, stationarity (ADF+KPSS), ACF/PACF, outliers, Box-Cox | analyst.time_series | ts.diagnostics | stationarity_verdict | 11, 12 |
| `mlops.reproducibility_pack` | seeds, environment lock, data snapshots, re-run script, artifact digests | data_engineer.mlops | mlops.handoff | — | — |

### Wave 3 (M9b)

| id | purpose | desk | skill packs | tables | traps |
|---|---|---|---|---|---|
| `stats.regression_inference` | OLS/GLM with diagnostics (VIF, residuals, influence), robust SEs, interpretation | analyst.statistics | stats.regression_diagnostics | glm_family | — |
| `stats.experimental_design` | randomisation, blocking, factorial designs, CUPED, cluster designs | analyst.statistics | stats.experiment_design, stats.power | design_choice | 13 |
| `stats.bayesian_workflow` | prior predictive, PyMC fit, R-hat/ESS/divergences, posterior predictive, sensitivity | analyst.statistics | stats.bayes | prior_defaults | — |
| `stats.bayesian_ab` | Beta-Binomial/Normal posteriors, P(B > A), expected loss decision | analyst.statistics | stats.bayes, stats.test_selection | — | 2 |
| `stats.survival_analysis` | KM curves, log-rank, Cox PH with Schoenfeld checks, RMST fallback | analyst.statistics | stats.survival | — | — |
| `eda.univariate_bivariate` | distributions, correlations (Pearson/Spearman/Cramér's V), target relations, stratified views | analyst.eda | eda.profiling | correlation_choice | 10 |
| `prep.missing_data_diagnostics` | MCAR/MAR/MNAR diagnostics, multiple imputation, sensitivity | analyst.eda | prep.missing | imputation_method | — |
| `data.ingest_api` | paginated API pulls with rate limits, schema capture and drift detection (L2, gated) | data_engineer.acquisition | data.acquisition | — | 17 |
| `data.sql_extract` | read-only extracts with `EXPLAIN` first, incremental watermarks | data_engineer.acquisition | data.acquisition, db.schema_design | — | — |
| `dwh.requirements` | DWH and ETL/ELT requirements and capacity from goal and data | data_engineer.db_design | dwh.modeling, db.selection | db_selection | — |
| `dwh.kimball_star` | bus matrix, grain, facts, conformed dimensions, SCD types | data_engineer.db_design | dwh.modeling | scd_type | — |
| `dwh.data_vault` | hubs, links, satellites, hash keys, load patterns | data_engineer.db_design | dwh.modeling | — | — |
| `ts.forecast_ml` | lag features + gradient boosting (MLForecast), global models, exogenous drivers | analyst.time_series | ts.forecasting, ml.validation_design | cv_scheme | 5, 11 |
| `ts.forecast_hierarchical` | coherent forecasts across a hierarchy (bottom-up, MinT) | analyst.time_series | ts.forecasting | reconciliation_method | — |
| `ts.anomaly_detection` | decomposition residuals, robust scores, changepoints, alert rules | analyst.time_series | ts.diagnostics | — | 11 |
| `nlp.text_classification` | TF-IDF + linear baselines → transformer fine-tune decision → error analysis | analyst.nlp | nlp.text, ml.validation_design, ml.evaluation | text_model_ladder | 6 |
| `nlp.topic_modeling` | BERTopic/LDA with coherence, labelling, stability | analyst.nlp | nlp.text | — | — |
| `nlp.embeddings_similarity` | embeddings, nearest neighbours, retrieval evaluation (recall@k) | analyst.nlp | nlp.text, genai.eval | — | — |
| `causal.dag_identification` | DAG (DoWhy), backdoor/frontdoor/IV identification, adjustment sets | analyst.causal | causal.identification | — | 10 |
| `causal.observational_ate` | ATE by matching/IPW/DR/DML with overlap, balance, refutations, E-values | analyst.causal | causal.identification, causal.estimation | estimator_choice | 10 |
| `causal.uplift_modeling` | CATE/uplift with meta-learners, Qini/AUUC, targeting policy | analyst.causal | causal.estimation, ml.validation_design | cv_scheme | 7 |
| `causal.did_synth_control` | DiD with parallel-trends checks, event study, synthetic control with placebos | analyst.causal | causal.estimation | — | — |
| `bi.kpi_tree_dashboard` | KPI tree, metric definitions and SQL, guardrails, dashboard spec (Power BI/Tableau/Streamlit) | analyst.bi | bi.metrics, viz.charts | — | — |
| `bi.rfm_segmentation` | RFM scores, clustering, segment actionability | analyst.bi | bi.metrics, ml.model_family | — | — |
| `mkt.funnel_cohort` | funnels, cohort retention curves, survival link | analyst.bi | mkt.models, stats.test_selection | — | — |
| `mkt.clv` | BG/NBD + Gamma-Gamma and ML CLV with calibration holdout | analyst.bi | mkt.models, ml.validation_design | clv_method | 5 |
| `mkt.attribution` | rule-based vs Shapley/Markov attribution with caveats | analyst.bi | mkt.models | attribution_method | — |
| `mkt.mmm` | Bayesian media-mix model with adstock/saturation and holdout validation | analyst.bi | mkt.models, stats.bayes | — | — |
| `report.notebook_narrative` | executed notebook → narrative with cell provenance | reporter | report.writing | — | 19 |

### Wave 4 (M9c)

| id | purpose | desk | skill packs | tables | traps |
|---|---|---|---|---|---|
| `research.lit_review` | ARGUS + Noetrix books → cited state-of-the-art brief with credibility | researcher | knowledge.navigator | — | 22 |
| `research.method_selection` | candidate methods → trade-off matrix grounded in the vault and the literature | researcher, planner | knowledge.navigator | — | — |
| `data.discover_public` | public datasets and APIs with licence, size, fit | researcher | data.acquisition | — | — |
| `data.scrape_site` | robots/ToS check, polite scraping, table extraction (L2, gated) | data_engineer.acquisition | data.acquisition | — | 17 |
| `de.data_quality_gate` | recurring DQ scoring, anomaly thresholds, quarantine | data_engineer.elt | de.contracts_dq | — | — |
| `de.pipeline_package` | dbt-duckdb or Python package with tests from an ELT run | data_engineer.elt | de.elt, mlops.handoff | — | — |
| `db.sql_optimization` | EXPLAIN plans, indexing, partitioning, rewrites | data_engineer.db_design | db.schema_design | — | — |
| `fe.selection` | filter/wrapper/embedded selection, permutation importance, stability | analyst.ml | fe.engineering | selection_method | 9 |
| `prob.model_fit` | distribution fitting, goodness of fit, Monte Carlo | analyst.statistics | stats.test_selection | distribution_family | — |
| `math.derive_verify` | derivations checked with sympy and numerically | analyst.maths | math.verify | — | — |
| `math.linear_algebra_numerics` | conditioning, SVD/PCA numerics, stability | analyst.maths | math.verify | — | — |
| `math.optimization_numerics` | convexity and gradient checks, solver choice, convergence diagnostics | analyst.maths | math.verify | solver_choice | — |
| `ml.imbalanced_classification` | rare-class metrics, cost-sensitive thresholds, calibration, precision at k | analyst.ml | ml.validation_design, ml.evaluation | cv_scheme | 21 |
| `ml.clustering_segmentation` | scaling, k selection, stability and validity, segment profiles | analyst.ml | ml.model_family | cluster_method | — |
| `ml.dimensionality_reduction` | PCA/UMAP use and misuse, variance explained, leakage-safe fitting | analyst.ml | ml.model_family | — | 8 |
| `dl.when_deep_learning` | a decision cookbook: when DL is justified over GBDT for tabular/text/image | analyst.ml | ml.model_family | dl_gate | — |
| `dl.train_finetune` | PyTorch loop on the GPU profile with checkpoints, early stopping, mixed precision | analyst.ml | ml.validation_design, ml.evaluation | — | 5 |
| `rl.bandit_policy` | Thompson sampling / UCB allocation, offline evaluation | analyst.causal | causal.estimation, stats.bayes | — | — |
| `genai.rag_eval` | chunking/retrieval/generation evaluation, groundedness, recall@k | analyst.nlp | genai.eval | — | 22 |
| `genai.llm_judge_design` | rubric design, bias controls, agreement statistics (κ) | analyst.nlp | genai.eval | — | — |
| `genai.prompt_vs_finetune` | prompting vs LoRA fine-tuning decision with cost and data thresholds | analyst.nlp | genai.eval | finetune_gate | — |
| `ts.forecast_foundation` | zero-shot Chronos-2 / TimesFM via Darts as backtested candidates | analyst.time_series | ts.foundation, ts.forecasting | — | 11 |
| `viz.statistical_graphics` | standards for intervals, distributions, diagnostics and calibration plots | analyst.visualisation | viz.charts | — | — |
| `mlops.handoff` | lockfile, image digest, data hashes, packaging, registry mirror, retraining plan | data_engineer.mlops | mlops.handoff | — | — |
| `mlops.monitoring_drift` | PSI/KS drift, performance monitoring plan, alert thresholds | data_engineer.mlops | mlops.handoff, ml.evaluation | drift_metric | — |

Counts: W1 8 · W2 19 · W3 29 · W4 25 = **81**.

### Skill packs (28; built with the first cookbook that needs each)

`stats.test_selection` ✓ · `stats.power` · `stats.experiment_design` · `stats.regression_diagnostics` ·
`stats.bayes` · `stats.survival` · `ml.validation_design` ✓ · `ml.model_family` · `ml.evaluation` ·
`ml.explainability` · `fe.engineering` · `fe.leakage` · `eda.profiling` · `prep.missing` ·
`de.contracts_dq` · `de.elt` · `db.selection` ✓ · `db.schema_design` · `dwh.modeling` · `ts.diagnostics` ·
`ts.forecasting` · `ts.foundation` · `causal.identification` · `causal.estimation` · `nlp.text` ·
`genai.eval` · `bi.metrics` · `mkt.models` · `viz.charts` · `report.writing` · `math.verify` ·
`mlops.handoff` · `knowledge.navigator` · `data.acquisition` · `research.framing`
(✓ = authored; packs that stay small merge into their neighbour at M9, so the final count lands near
the ~25 of CONSENSUS D6).
