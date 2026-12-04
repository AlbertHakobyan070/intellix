# From request to plan

Intellix does not let a model decide, turn by turn, what to do next. A request is compiled into a typed plan, and the
plan is data: it can be shown, approved, diffed, hashed and replayed. This page follows one request from the chat
message to a locked plan revision.

## 1. Every message becomes a run

Intake classifies the request into a tier. The tier sets the path, the gates and the default budget
([SPEC §4](../SPEC.md#4-requests-and-tiers)).

| Tier | What happens | Planner model? |
|---|---|---|
| **T0 answer** | One answer, at most one knowledge route, labeled with its source | no |
| **T1 task** | One single-step cookbook, picked by its trigger match | no |
| **T2 workflow** | The planner picks one or two cookbooks plus knowledge steps; the critic reviews the plan and the results | yes, for selection only |
| **T3 project** | Phases, each a gated T2-style plan | yes; never entered automatically |

You can force a tier. The system never enters T3 on its own and never escalates twice in a row.

## 2. Cookbooks: the vetted workflows

A **cookbook** is one Markdown file, `cookbooks/<area>/<name>.md`. Its YAML front matter is the part the compiler
reads: id, semantic version, match rules, typed parameters, the artifacts it requires and produces, the steps, budgets,
ETA priors, knowledge queries and goldens. Its body is the procedure that the agent running a step reads: purpose,
per-step instructions, interpretation language and pitfalls. The format is specified in
[COOKBOOKS.md](../COOKBOOKS.md); `ls cookbooks/*/` shows which ones exist today.

A cookbook pulls competence from **skill packs** (`skills/<pack>/`): decision tables, deterministic checks, report
templates and critic rubrics. Packs never import each other, only `skills/_shared`.

Only cookbooks marked `status: stable` are offered to the T2 planner (`planner._t2_specs`). A draft cannot be selected.
That rule was observed live: the first literature-review demo run failed at intake because the cookbook was still a
draft (`docs/notes/DECISIONS.md`, entry L-168).

## 3. Decision tables choose methods

Method choices (which test, which model family, which CV scheme, which database engine) come from CSV decision tables,
not from free-form reasoning ([COOKBOOKS §4](../COOKBOOKS.md#4-csv-decision-tables)):

- Rows are tried top to bottom; the first match wins, later matches are listed as alternatives.
- The last row is a mandatory all-wildcard `default`, so a choice always exists.
- Every row carries `why_not` (why the alternatives lose under these conditions) and `source` (a citation).
- Condition cells use a small grammar (`*`, literals, sets, ranges, comparisons) that is parsed to an AST and stored in
  the plan. It is never evaluated as code.
- A missing input is reported, never guessed.

The outcome is a `MethodChoice` record (`method_choice.v1`) that names the table, its digest and the rule that fired.
For example, in `skills/stats.test_selection/tables/test_selector.csv` a binary outcome in two independent groups
matches rule `bin2` (`two_proportion_z`), unless an expected cell count is below 5, in which case the earlier row
`bin2_sparse` selects Boschloo's exact test. A model is
consulted only when a row is marked as a tie, and then only among that row's options (role `method.select`). If that
call fails, you choose.

## 4. Compilation

The compiler ([COOKBOOKS §9](../COOKBOOKS.md#9-how-compilation-works); code in `src/ds_agents/plan/`) runs seven
stages:

1. **Select**: T1 by trigger match; T2 and T3 by the planner's structured reply, restricted to the stable catalog.
2. **Resolve parameters**: types, defaults, conditional requirements and column references. A missing required parameter
   becomes a question card. Compilation waits for your answer; it never guesses.
3. **Expand** each cookbook's steps under its conditions. Steps that depend on the data profile stay late-bound.
4. **Link** inputs to outputs by artifact kind; add the profiler step when one is needed.
5. **Apply policy**: gates, side-effect levels, the critic's passes, budgets with a reserve, and the lock point.
6. **Validate**: acyclic, every input bound, tools within the agent's profile, every table and check id known, budgets
   within the tier cap.
7. **Freeze**: the revision digest is sha256 over RFC 8785 canonical JSON of the steps, pins, parameters, the resolved
   pre-registration and every recorded choice.

!!! note "The determinism statement"
    `compile(cookbook digests, params, profile digest, project prefs, recorded choices, engines snapshot) → digest` is a
    pure function. Models appear only at Select and at table ties, and both are recorded in the revision. The regression
    gate compiles every golden of every stable cookbook under several hash seeds and requires one digest.

## 5. What a plan revision pins

A revision records the cookbook, pack and table digests it was compiled from, the engines snapshot and the kernel image
digests ([COOKBOOKS §7](../COOKBOOKS.md#7-versions-and-digests)). A later edit to a cookbook or a table never changes an
old run: a resume, replay or fork uses the pinned digests. An edit at the plan gate, an owner answer or a tie resolution
appends a new revision with a parent, and the gate shows the diff.

## Try it

```bash
dsa plan compile <request.yaml>        # prints the digest and the validation result
dsa cookbook test stats.ab_test        # a cookbook's goldens and traps, offline
```

Next: [gates and pre-registration](gates.md).
