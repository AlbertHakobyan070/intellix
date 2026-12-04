# M3a frozen contracts: loader, compiler, validator, scheduler, Anthropic driver

The M3a session froze this contract on branch `claude/milestone-m3a-e855a0`, acting as architect, before any
implementation. The owner delegated decisions on 2026-11-03 through the lead. Every decision taken here without the
owner is recorded in `docs/notes/M3a.md`, under "Decisions taken without the owner, and why", with its alternatives,
evidence and how to reverse it.

**Scope.** This is track M3a of `docs/blueprints/SCHEDULE.md` (amendment A1). It covers work packages M3-1, M3-3 and
M3-8, then M3-2, of `docs/IMPLEMENTATION_PLAN.md` §M3, and all of them are pure code.

**Base.** `milestone/M0` at 94b18f3, plus M1's reviewed contract, merged as be5a877. Code starts from M1's build
commit. ADR-0011 (`docs/adr/0011-call-key-includes-run-id.md`, on `milestone/M0` at c8098e1, after this branch's
base; M1-2 implements it in `canonical.py`) applies: `call_key = sha256(f"{run_id}:{step_key}:{attempt}:{call_seq}")`, computed by M1's
`canonical.call_key(*, run_id, step_key, attempt, call_seq)`. M3a keeps attempt numbers unique per `(run_id,
step_id)` across revisions (§6.1), and cross-run reuse goes only through the step memo (§6.1). The outbox's
`dedupe_key`, which is the `call_key` for L3+ writes, therefore includes the run id as well.

**Sources, in this order:**
- CONSENSUS D7, D8, D10, D11, D12 and D17;
- ADR-0001, ADR-0007, ADR-0010 and ADR-0011;
- `docs/contracts/M1.md`: the IR (§2.1-§2.3), canonical JSON and digests (§2.4), keys (§2.5), the condition grammar
  (§2.6), schemas (§2.7), run-time types (§2.8) and `RunSubstrate` (§9);
- TRD: Plan IR, Compiler and validator, Scheduling, Step runtime, Gates and questions, Budgets, Engines and Security;
- COOKBOOKS §1-§9;
- SPEC §5-§9;
- the executable references `skills/_shared/decision_table.py` and `skills/_shared/condition.py`.

**How to read this file.** M1's rules apply:
- Sections marked **Frozen** are binding. Implementers match names, fields, types, defaults and behaviour exactly.
- A needed change goes back to the architect. A change that touches a CONSENSUS decision needs an ADR.
- Later milestones may *add* to what is here, but never change it without an ADR. Allowed additions are a field with
  a default, an enum member, an action, a validator code or a kind.
- The Scope phase of `build-milestone` transcribes §10's work packages. It does not rewrite frozen sections.

## 0. Decisions in this contract, at a glance

Each one is recorded in full in `docs/notes/M3a.md`.

| # | Decision | Section |
|---|---|---|
| M3a-D2 | `build-milestone` and `review-milestone` run as copies with at most four agents at once. Scope transcribes §10, and every work package is committed on its own | §10 |
| M3a-D3 | Content is text-normalised before any digest: strict UTF-8, no BOM, CRLF becomes LF, a lone CR is an error, and cookbooks must be NFC. A Windows checkout and CI then hash the same content | §2.1 |
| M3a-D4 | Front matter is read by a strict YAML subset: YAML 1.2 core scalars, no timestamps, no anchors or tags, an error on duplicate keys, string keys only. `pyyaml` becomes a runtime dependency | §2.2, §9 |
| M3a-D5 | The cookbook, pack and table digests have exact formulas. The table key is the file's basename, which must be unique across loaded packs | §2.8 |
| M3a-D6 | Every M3a schema, `cookbook.v1.json` included, lives in `contracts/schemas/` under M1's §2.7 rule | §9 |
| M3a-D7 | The `$` grammar. A reference is a whole string. `$params` is interpolated inside longer strings. Compile-time arithmetic needs a `$params` operand and is allowed in budgets and in tool and check `args`. Any other `$` (`$diagnostics`, an unknown root, an embedded late reference) is rejected | §2.3 |
| M3a-D8 | `PlanRevision.params` is namespaced by cookbook id | §4.4 |
| M3a-D9 | A `question` gate step whose fields are all params is a compile-time parameter question (`NeedsAnswers`). It asks only fields nobody supplied, with per-field defaults, each field once, and never becomes a plan step. A null in the selection supplies nothing. Violations win over questions | §4.3 |
| M3a-D10 | T1 compiles the whole selected cookbook with `run.tier` in the condition context, and V012 requires exactly one executor step. `t1_selection()` is pure, with no LLM. *Note (2026-11-26, the lead, wave 25b; M4b Revision 30 item 1):* a T1 plan whose steps are all tool steps needs no executor (the data card) | §3, §5 |
| M3a-D11 | References imply input bindings and dependencies, so step keys cover what a step reads. A source already bound under another name adds nothing. `$profile` needs the cookbook's own profiler step; no profile step is inserted | §4.4 |
| M3a-D12 | A decision table whose inputs are known at compile time is evaluated then and recorded in `PlanRevision.choices`. Its tool step carries `choice_id`. Ties stay with the cookbook; M3a makes no compile-time `method.select` call | §4.3 |
| M3a-D13 | Critic placement. `critic.plan` runs in the plan lifecycle, outside the DAG. `critic.results` is the in-step `CriticSpec`. `critic.grounding` is a step inserted at T2+ and followed by a report gate that the scheduler opens, which does not auto-approve until M5 freezes the grounding verdict | §4.5, §6.3 |
| M3a-D14 | Gates from policy. Each L3 step gets an `approve_l3` before-gate. A free step gets a `review` after-gate and may use L2 at most. L4 is gated per action at run time. L2 is listed at the plan gate | §4.5 |
| M3a-D15 | Resource classes are assigned by a fixed rule | §4.5 |
| M3a-D16 | The lock point and `confirmatory` follow fixed rules, within the confirmatory cookbook. `$steps` values in the pre-registration are resolved at the lock step by a mechanical lock revision (`LockPreregistration`). The lock waits for the steps its references name. A failed lock, or a re-lock that changes the values, is a named run failure. A skipped lock step skips every step below it. A lock revision continues its parent | §4.5, §6 |
| M3a-D17 | Budget rules: defaults (agent-run steps author `tool_calls`, and a `sandbox.exec*` grant needs `sandbox_cpu_s`), run caps, the V011 formulas in `Decimal`, and a data-size factor of 1 | §4.6 |
| M3a-D18 | ETA p90 is converted to p80 with a pinned lognormal formula | §4.6 |
| M3a-D19 | Pins cover only what the plan uses and the catalogue holds. `seed_root` is derived from the goal, the inputs and the success criteria, not from params, so a param edit re-keys only the steps whose key-covered fields, method choices, pre-registration (when confirmatory) or pins it changes. A fork or a replan keeps its parent revision's goal. The engines pin excludes `resolved_at` and defaults | §4.7 |
| M3a-D20 | Agent tool profiles and tool levels are transcribed from TRD §Security into `policy.v1.json`. The tools TRD does not level (`memory.search`, `ask_owner`, `knowledge.ask`, `evidence.lookup`, `evidence.write`, and the tool-step services `profiler.profile` and `tables.evaluate`) are levelled by the D17 definition | §4.2 |
| M3a-D21 | V015: a step-to-roles table that also covers granted tools; the grounding provider counts; `:cloud` model ids count as cloud. V016 matches Fable and Mythos model ids. A tool that itself reaches a service beyond the PC is V020's (M3a-D46) | §5 |
| M3a-D22 | New validator codes V017-V021. The error type is `PlanViolation`, with C and W codes. V004 is checked at link time | §4.8, §5 |
| M3a-D23 | Not enforced: "every output consumed or a deliverable" (COOKBOOKS §9.6). `column_ref` existence is checked at run time | §5 |
| M3a-D24 | `CompileResult` is `Compiled \| NeedsAnswers \| Invalid`. `PlannerSelection` has no `include_optional` and no `preregistration_draft` (M5 adds them) | §3, §4.1 |
| M3a-D25 | `RunState` holds attempts per step plus facts, a memo and attached refs. The memo is every succeeded attempt of the run and of its fork ancestors, except the ancestors' attempts in the fork step's subtree, the nearest run first. It has no `running_by_resource` | §6.1 |
| M3a-D26 | Attempt numbers are unique per `(run, step)` across revisions, while `max_attempts` counts per revision. One failure vocabulary, with `rejected` for a gate-kind step's rejected ask | §6.1 |
| M3a-D27 | Scheduler gate and question ids are ULID-shaped hashes of a slot, so `OpenGate` and `AskOwner` are idempotent without a migration. Step gates are keyed by step key, so a decision carries over with the step, a gate-kind step's rejected ask included | §6.3, §6.4 |
| M3a-D28 | New actions: `ExpireGate`, `LockPreregistration` and `ReadyStep`. `AskOwner` uses a question with `retry \| skip \| abort` | §6.2 |
| M3a-D29 | Drain starts nothing, cancels `waiting_gate` attempts (gate-kind steps' included) and lets running attempts finish. Drained attempts do not count against `max_attempts`. Scheduler gates and questions stay open for `/continue`, while a cancelled attempt's own gates are cancelled with it | §6.3 |
| M3a-D30 | Terminal rules. Completed means every step is done or skipped and the report gate is approved. A rejection gives cancelled. A stall gives failed. Every run failure cancels the live attempts and is its call's only outcome | §6.3 |
| M3a-D31 | Capacity counts only running attempts of non-gate steps. Gate steps and `waiting_gate` attempts hold no capacity. The substrate holds a slot only while its attempt is `running` (ADR-0001 item 9, amended in `0fd87d6`), and every slot acquisition also waits for the run's own per-class and total counts | §6.3, §6.5 |
| M3a-D32 | M3-8 adds `DriverResponse.content` and owns that one field in `base.py`. The input side and the facade go to M3-4 | §7 |
| M3a-D33 | A `map` or `reduce` step runs as one attempt; the scheduler does not fan it out | §6.3 |
| M3a-D34 | `on_fail: degrade` and `degrade:<name>` are rejected at load until the IR can carry the name | §2.4 |
| M3a-D35 | A live attempt of an earlier revision makes its step live. It is kept and resumed until its key in the new revision is known, and is cancelled when that key differs or its branch is rejected or skipped | §6.3 |
| M3a-D36 | Scheduler gates take approve or reject only. `schedule()` raises on an edited one | §6.3 |
| M3a-D37 | A pack with any issue is left out whole, a duplicate table basename or check id puts both packs out, and the content root must hold `cookbooks/`, `skills/` and `contracts/` | §2.9 |
| M3a-D38 | V005 admits an L4 grant only for `l4_agents`. A tool step's own service is levelled and gated like a grant, in a closed list of seven rules that includes V020, and is never a `sandbox.exec*` tool | §2.4, §4.4, §5 |
| M3a-D39 | A recorded method choice can only pick the table's own options or rows. Everything else is rebuilt from the table | §4.3 |
| M3a-D40 | An absent `$project` field behaves as `default: null` | §4.3 |
| M3a-D41 | A lock revision continues its parent (`base`): every step keeps its attempts there (a confirmatory step has only skips), and questions and the report slot carry over. Confirmatory step keys are unknown until the lock, and the lock waits while a replan is pending | §6.3 |
| M3a-D42 | A replan the owner rejects ends the run `cancelled`; a repair that fails ends it `failed`. Either way the live attempts are cancelled first | §6.5 |
| M3a-D43 | Load-time checks mirror M1's IR rules (ids, names, ask defaults, bounds), so no loaded cookbook makes `compile_plan` raise. Free steps get the same checks as C011, and out-of-range numbers are C008 | §2.4, §4.4 |
| M3a-D44 | The scheduler's budget fit checks only the kinds a candidate spends, as M1's `reserve` does, so a zero-cost step still starts when the run has overspent | §6.3 |
| M3a-D45 | A step skipped before one of its dependencies is rejected stays skipped, so a gate changes nothing outside its branch | §6.3 |
| M3a-D46 | V020: under `local_only`, a grant or a tool step's own `tool` fails when its reach in `PolicyContext.tool_forwards_to` is `cloud`, `shared_vault` or a provider that is not local. A tool with no row passes until M3-4's registry makes the field required | §4.2, §4.4, §5 |
| M3a-D47 | No open gate, question or replan proposal sets the run's status: their decisions end a run only through `CompleteRun`, `FailRun` and the `RequestReplan` applier. M3-7 drops a `StartStep` that `start_step` refuses with `RunNotStartable` and re-reads the run. M3-7 writes `error` for every failure that is not a cancellation, and `cancel_step` writes it for a cancellation | §6.5 |
| M3a-D48 | The ids of gates that `schedule()` does not derive (in-step gates, a gate-kind step's ask) are fixed by M3b's contract | §6.3, §6.4, §6.5 |
| M3a-D49 | Content nests at most 32 deep: deeper YAML is L003 and a deeper schema template L005, so whether a file loads never depends on the caller's stack | §2.2, §2.6 |
| M3a-D50 | `content` keeps every block verbatim, a `fallback` block included: the SDK says to echo a fallback turn verbatim, and history is append-only | §7 |
| M3a-D51 | On the stream path, every block with a delta the SDK did not merge is named in `extra["stream_unmerged"]` as `{index, type}`, never with its text | §7 |
| M3a-D52 | A `requires_lock` step whose cookbook's pre-registration block is informational is ignored, not C009; a `requires_lock` step whose cookbook has no block stays C009 | §4.5, §4.8 |
| M3a-D53 | `cookbook.v1.json` keeps the strict reference patterns with `if`/`then`/`else` on `kind`: a cookbook step's `depends_on` and `from` are NAME and SOURCE, a free step's are plan step ids. The model emits it, so the schema regenerates byte-equal | §2.4, §9 |

## 1. Scope, modules, purity (Frozen)

| Module | WP | I/O | Contents |
|---|---|---|---|
| `ds_agents/plan/content.py` | M3-1 | none | `normalise_text`, the YAML subset, the `$` grammar and arithmetic, `ContentIssue`, `ContentError` |
| `ds_agents/plan/cookbooks.py` | M3-1 | reads one file | cookbook front-matter models, `load_cookbook`, body sections, the cookbook digest |
| `ds_agents/plan/skills.py` | M3-1 | reads one pack directory | `PackSpec`, `load_pack`, the pack digest, check-registry ids, schema templates |
| `ds_agents/plan/tables.py` | M3-1 | `load_table` reads one file | `DecisionTable`, parsing, validation, `evaluate_table`, goldens |
| `ds_agents/plan/catalogue.py` | M3-1 | reads the content tree | `Catalogue`, `load_catalogue`, the schema registry |
| `ds_agents/plan/selection.py` | M3-1 | none | `Classification`, `PlannerSelection`, `t1_selection` |
| `ds_agents/plan/policy.py` + `policy.v1.json` | M3-2 | `load_policy_defaults` reads the packaged `policy.v1.json` | `PolicyContext`, `TierCaps`, `StepRoles` |
| `ds_agents/plan/compiler.py` | M3-2 | none | `CompileRequest`, `CompileResult`, `compile_plan` |
| `ds_agents/plan/validator.py` | M3-2 | none | `PlanViolation`, `validate_plan`, `engines_pin` |
| `ds_agents/cli_plan.py` | M3-2 | yes | `dsa plan compile` |
| `ds_agents/engine/state.py` | M3-3 | none | `RunState` and its parts, ids, helpers, `apply_action`, `finish_attempt` |
| `ds_agents/engine/actions.py` | M3-3 | none | the `Action` union |
| `ds_agents/engine/schedule.py` | M3-3 | none | `schedule()` |
| `ds_agents/engines/drivers/anthropic_native.py` | M3-8 | the SDK | raw content-block pass-through |
| `ds_agents/engines/drivers/base.py` | M3-8 | none | `DriverResponse.content`, one additive field |

**Pure** means no I/O, no clock, no randomness, no environment reads and no LLM. It also means no output order that
depends on set or dict iteration. Every function in a row whose I/O column says "none" is pure. M3a appends no events,
writes no rows and adds no migration.

**Imports from M1**, by the names in M1's contract. The exact module of each name is checked against M1's build
commit. From `ds_agents.plan.ir`:
- `Frozen` and `Json`;
- the literal types: `SideEffect`, `StepKind`, `AgentId`, `OnFail`, `Tier`, `DataPolicy`, `ResourceClass`,
  `Multiplicity`, `StopRule` and `ArtifactKind`;
- every model in §2.3;
- `Capacity`, `DEFAULT_CAPACITY`, `GateState`, `GateDecision`, `GateKind`, `GateStatus` and `GATE_ID`.

From `ds_agents.plan.canonical`: `jcs`, `nfc`, `digest`, `plan_digest`, `round_computed`, `step_seed`, `step_key`,
`call_key`, `substrate_ref` and `CanonicalizationError`.

From `ds_agents.plan.conditions`: the `Cond` models, `parse`, `render`, `evaluate`, `paths`, `validate_roots`, `ROOTS`
and `ConditionSyntaxError`.

If M1 does not export one of the §2.1 identifier patterns, the M3a module defines a private copy of M1's regex,
verbatim. From the engines layer, import only `ds_agents.engines.schema`, never `registry`: `registry` loads `.env`
at import.

## 2. Content loading (Frozen; M3-1)

### 2.1 Text normalisation (`content.py`; M3a-D3)

```python
class ContentIssue(Frozen):
    code: str                     # ^L[0-9]{3}$ (§2.5)
    path: str                     # POSIX path relative to the content root (the directory holding cookbooks/, skills/, contracts/)
    line: int | None = None       # 1-based line in that file
    column: int | None = None     # 1-based
    message: str

class ContentError(ValueError):
    issues: tuple[ContentIssue, ...]   # >= 1, sorted by (path, line or 0, column or 0, code, message)

def normalise_text(data: bytes, *, path: str, require_nfc: bool) -> str: ...
```

The steps, in order:
1. Decode as strict UTF-8. A bad sequence is L001, reported at its line.
2. A leading UTF-8 BOM is L001.
3. Replace every `\r\n` with `\n`. Any `\r` still left is L001.
4. With `require_nfc`, text that is not NFC is L001, reported at the first line that is not.

A digest is taken over `text.encode("utf-8")`. These rules apply to:
- cookbooks and tables, which are read with `require_nfc=True` (a `DecisionTable` is `Frozen`, which
  NFC-normalises its cells);
- SKILL.md, `checks.yaml`, rubrics, schema templates and request files;
- every pack file whose lower-case suffix is one of `.csv .json .md .mustache .py .r .rmd .sql .toml .txt .yaml .yml`.

Any other pack file is hashed as raw bytes. As a result, a Windows checkout with `core.autocrlf=true` and an LF
checkout give the same digests. "The digest changes on any byte" therefore means any byte of the normalised content.

### 2.2 The YAML subset (`content.py`; M3a-D4)

```python
LineMap = dict[tuple[str | int, ...], int]    # JSON path of a node -> 1-based file line where the node starts
def load_yaml(text: str, *, path: str, first_line: int) -> tuple[Json, LineMap]: ...
```

`load_yaml` is a PyYAML 6 `SafeLoader` subclass with exactly these implicit resolvers:

| Scalar | Matches |
|---|---|
| null | `~`, `null`, `Null`, `NULL`, the empty scalar |
| bool | `true True TRUE false False FALSE` |
| int | `[-+]?[0-9]+` |
| float | `[-+]?(\.[0-9]+\|[0-9]+(\.[0-9]*)?)([eE][-+]?[0-9]+)?` |

The resolvers are registered in the table's order, so a scalar that matches both int and float is an int. The subclass
also replaces the int and float constructors: an int is `int(text, 10)`, with its sign and any leading zeros (`010`
is 10, `08` is 8), and a float is `float(text)`.

Every other plain scalar is a string: `yes`, `no`, `on`, `off`, `2026-11-01`, `0x1F`, `1_000` and `.inf` included.

These are L003:
- an explicit tag, an anchor or an alias;
- a duplicate key, reported at the second occurrence;
- a key that is not a string after resolution;
- an int with `|n| > 2**53 - 1`;
- a float that is not finite;
- a collection nested more than 32 deep, the root being depth 1, reported at the first node past that depth and found
  while composing (M3a-D49). A `RecursionError` is therefore never a content issue: it propagates.

YAML syntax errors are L002, reported at the parser's mark. A document whose root is not a mapping is L004. Line
numbers are file lines: `first_line` is the line of the YAML text's first line, which is 2 for front matter that
opens with `---` on line 1. The output contains only `dict`, `list`, `str`, `int`, `float`, `bool` and `None`.

### 2.3 `$` references and arithmetic (`content.py`; M3a-D7)

```
REF       = \$(params|inputs|steps|profile|prereg|project|run)(\.[a-z_][a-z0-9_]*)+       (whole string)
PARAMREF  = \$params\.[a-z][a-z0-9_]*
NUMBER    = -?(0|[1-9][0-9]*)(\.[0-9]+)?
expr      = term { ("+" | "-") term } ;   term = factor { "*" factor } ;   factor = NUMBER | PARAMREF   (spaces allowed)
```

Each front-matter string outside the condition fields is classified in this order:
1. A string that fully matches `REF` is a **reference**.
2. A string that fully matches `expr` and contains at least one `PARAMREF` and at least one binary `+`, `-` or `*` is
   **arithmetic**. It is evaluated at compile time in `decimal` with `prec=28`, after its params are substituted. Each
   param must be an int or a float: bool and null are C008. The result is an int when every operand is an int;
   otherwise it is `round_computed(float(result))`. So `2026-12-15` and `1-2` are literals. An int result with
   `|n| > 2**53 - 1`, or a float result that is not finite, is C008, because M1's `Json` and canonical JSON refuse it.
3. A string that contains `PARAMREF` is **interpolated** at compile time. Each maximal match is replaced by the
   param's text: a string as itself, any other value as `jcs(value).decode()` (`5`, `0.05`, `true`, `null`,
   `["a","b"]`).
4. Anything else is a literal.

In every such string, each `$` followed by `[a-z_]` must start a whole-string `REF`, or a `PARAMREF` inside an
arithmetic or interpolated string. Any other `$` is L007: `$diagnostics.n_points`, for example, and `$steps.x.y` inside
a longer string.

**Placement.** Anything not allowed here is L007.

| Where | Allowed |
|---|---|
| param `default` | a literal, or a whole `$project.<field>` |
| step `budget` values | literals, whole `$params` references, arithmetic |
| tool `args`, acceptance `args` | literals, interpolated strings, arithmetic, and whole references with the roots `params`, `inputs`, `steps`, `profile`, `prereg` and `run` (`run.seed` only) |
| `preregistration` values | literals, interpolated strings, and whole references with the roots `params` and `steps` |
| `title`, `gate.prompt` | literals and interpolated strings |
| `gate.options` | literals |
| any `when`, `required_if`, `confirmatory_when`, `skills[].when`, `applies_when` | only the condition grammar of M1 §2.6, read by `conditions.parse`; its paths may start with `$`, and the classification above does not apply |

**What each reference names.** A violation is L008.
- `$params.<name>`, whole or embedded: a declared param of the cookbook.
- `$steps.<step>.<output>[.<path>]`: a step id of the same cookbook and one of that step's outputs.
- `$inputs.<name>`: a `requires` name.
- `$profile.<path>`: the output of kind `profile.json` of the cookbook's one `profiler.profile` tool step. A cookbook
  that uses `$profile` or a `profile.*` condition with no such step, or with more than one, fails.

### 2.4 Cookbook front matter (`cookbooks.py`; `contracts/schemas/cookbook.v1.json`)

The models below are `Frozen`, with lists as tuples. `CookbookSpec.model_json_schema()` is `cookbook.v1.json`. A
pydantic error is L004, reported at the line of the offending node (the nearest `LineMap` entry on its `loc`).

```python
class Match(Frozen):
    intents: tuple[str, ...] = ()
    keywords: tuple[str, ...] = ()
    data_kinds: tuple[str, ...] = ()
    question_kinds: tuple[str, ...] = ()

class ParamSpec(Frozen):
    type: str          # ^(string|int|float|bool|enum|column_ref|column_list|table_ref|date|duration|json|list\[(string|int|float|bool|date|duration|column_ref|json)\])$
    description: str | None = None
    required: bool = False
    required_if: str | None = None     # condition over params only
    forbidden_if: str | None = None    # condition over params only (note of 2026-11-26 below); not in the "exactly one of" rule
    default: Json = None               # presence matters: model_fields_set tells "default: null" from no default
    values: tuple[str, ...] | None = None   # enum only, and required for enum
    min: float | None = None           # int and float, and the elements of list[int] / list[float]
    max: float | None = None
    # exactly one of: required true | required_if | default present
    # Note (2026-11-26, the lead): `forbidden_if` is a condition over params in the language and evaluation of
    # `required_if` (evaluated over the merged params). When it holds and the request (the selection or the answers) gives
    # the param a non-null value, the compiler refuses with C003 "<cookbook>: param '<name>' is set, which <condition>
    # forbids": it names the param, never a value. A null or absent value passes, and a default is not a value the request
    # gives. It combines with required, required_if or default. A param whose required_if and forbidden_if can both hold for
    # the same params is L004 at load, checked by enumerating the params both conditions read (absent, null and each value)
    # when every one is an enum or a bool, up to 4096 assignments; over any other param the overlap is not checked at load
    # (the limit). It is part of the front matter, so it enters the cookbook digest (2.8) only of a cookbook that declares it.

class RequiresSpec(Frozen):
    name: str                          # NAME
    kind: ArtifactKind
    contract: str | None = None        # SCHEMA_ID
    when: str | None = None

class ProducesSpec(Frozen):
    name: str
    kind: ArtifactKind
    schema_: str | None = Field(None, alias="schema")   # SCHEMA_ID
    deliverable: bool = False
    optional: bool = False
    when: str | None = None

class HypothesisSpec(Frozen):
    id: str                            # ^H[0-9]+$
    claim: str
    family: str
    sided: str = "two"                 # literal, or a $params reference
    alpha: float | str | None = None   # literal, or a $params reference

class PreregSpec(BaseModel):           # frozen=True, extra="allow": every other key is a locked field
    confirmatory_when: str             # a condition with compile-time roots, or "true"/"false"
    primary_metric: str
    hypotheses: tuple[HypothesisSpec, ...] = ()
    alpha: float | str | None = None
    multiplicity: str = "holm"
    stop_rule: str = "fixed_horizon"
    cv_scheme: str | None = None
    holdout_fingerprint: str | None = None
    baselines: tuple[str, ...] | str = ()
    guardrails: tuple[str, ...] | str = ()
    exploratory_allowed: bool = True
    outcome_blind_profile: bool = True

class SkillRef(Frozen):
    id: str
    when: str                          # compile-time condition

class InputSpec(Frozen):
    name: str
    from_: str | None = Field(None, alias="from")   # "<step>.<output>" of the same cookbook; a free step's is
                                                    # "<plan step id>.<output>" (§4.4). The schema checks both by `kind`
                                                    # with `if`/`then`/`else` on StepSpec (M3a-D53)
    optional: bool = False

class OutputSpec(Frozen):                # no `deliverable`: deliverables are declared in `produces` (authoring it is L004)
    name: str
    kind: ArtifactKind
    schema_: str | None = Field(None, alias="schema")

class AcceptanceSpec(Frozen):
    check: str                         # CHECK_ID, or "critic"
    args: dict[str, Json] = {}
    on_fail: Literal["retry", "gate", "abort", "warn"] | None = None   # "degrade" and "degrade:<name>" are L004 (M3a-D34)
    blocking: bool | None = None
    when: str | None = None            # compile-time condition
    rubric: str | None = None          # critic only, and required there: "skills/<pack>/rubrics/<file>.md"
    min_score: float | None = None     # critic only

class BudgetSpec(Frozen):
    usd: float | str | None = None     # str: a $params reference or arithmetic
    tokens: int | str | None = None
    wall_s: int | str | None = None
    tool_calls: int | str | None = None
    sandbox_cpu_s: int | str | None = None

class RetrySpec(Frozen):
    max_attempts: int = 2
    on: tuple[Literal["transient", "acceptance_failed", "timeout", "oom"], ...] = ("transient", "acceptance_failed")
    fresh_context: bool = True
    larger_profile_on_oom: bool = True

class EtaSpec(Frozen):
    p50_s: float                       # >= 0
    p90_s: float                       # >= p50_s; p50_s == 0 requires p90_s == 0 (L009)

class AskSpec(Frozen):                 # M1 OwnerAsk's rules hold at load (L004)
    kind: Literal["approve", "question", "choose"]
    prompt: str
    fields: tuple[str, ...] = ()       # NAMEs, unique
    options: tuple[str, ...] = ()      # choose: at least two
    default: Json = None               # approve: "approve" | "reject", required. choose: one of options, or null.
                                       # question: a {field: value} mapping with keys within fields, required ({} allowed),
                                       # except in a parameter question (§4.3 stage 2), which may omit it
    timeout_s: int = 86_400            # >= 1

class StepSpec(Frozen):
    id: str                            # NAME, unique in the cookbook
    title: str | None = None
    kind: Literal["agent_task", "tool", "knowledge", "gate", "map", "reduce", "free"]
    when: str | None = None
    depends_on: tuple[str, ...] = ()   # NAMEs; a free step's are plan step ids (M3a-D53)
    agent: AgentId | None = None
    desk: str | None = None            # short form "statistics", or "<agent>.<desk>"
    skills: tuple[str | SkillRef, ...] | None = None    # None: the cookbook's skills
    tool: str | None = None            # TOOL_NAME
    args: dict[str, Json] = {}
    inputs: tuple[InputSpec, ...] = ()
    outputs: tuple[OutputSpec, ...] = ()
    tools: tuple[str, ...] = ()        # TOOL_NAMEs
    side_effect_max: SideEffect = "L1"
    acceptance: tuple[AcceptanceSpec, ...] = ()
    budget: BudgetSpec | None = None
    retry: RetrySpec | None = None
    on_exhausted: str = "replan"       # ^(replan|skip|ask_owner|abort|degrade:[a-z][a-z0-9_]*)$
    eta_prior: EtaSpec | None = None
    gate: AskSpec | None = None
    over: str | None = None            # map: an input NAME
    item: str | None = None            # map: a NAME
    requires_lock: bool = False

class KnowledgeSpec(Frozen):
    noetrix_queries: tuple[str, ...] = ()
    argus: Literal["never", "allowed_for_current_fact", "allowed"] = "never"

class ChangelogEntry(Frozen):
    version: str                       # SEMVER
    date: str                          # ^\d{4}-\d{2}-\d{2}$ (a string: the YAML subset has no timestamps)
    note: str

class CookbookSpec(Frozen):
    id: str                            # ^[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*$
    version: str                       # SEMVER
    title: str
    area: str
    status: Literal["draft", "stable", "deprecated"]
    tier_min: Literal["T1", "T2", "T3"]
    desk: str                          # "<agent>.<desk>"
    match: Match
    params: dict[str, ParamSpec]       # keys are NAMEs
    requires: tuple[RequiresSpec, ...]
    produces: tuple[ProducesSpec, ...]
    preregistration: PreregSpec | None
    skills: tuple[str, ...]
    steps: tuple[StepSpec, ...]        # >= 1
    budgets: dict[Literal["T1", "T2", "T3"], BudgetSpec]   # usd and wall_s required in each entry
    eta_priors: dict[str, EtaSpec]     # keys are step ids
    knowledge: KnowledgeSpec
    goldens: tuple[str, ...]           # not checked by the loader (cookbook-factory proves them)
    changelog: tuple[ChangelogEntry, ...]
```

Per kind:

| Kind | Rules |
|---|---|
| `agent_task`, `map`, `reduce` | `agent` is required. `map` needs `over` and `item` |
| `knowledge` | `agent` is absent or `researcher` |
| `tool` | `tool` is required, and `agent`, `skills`, `tools`, `acceptance` with a critic, and `gate` are absent. A `tables.evaluate` step's `args` hold `table`, a literal `skills/<pack>/tables/<file>.csv`, and `inputs`, an authored mapping. `tool` never matches `sandbox.exec*`: a kernel runs only in an agent-run step, whose grant pins its image (V019) |
| `gate` | `gate` is required, and `acceptance`, `tools`, `tool` and `args` are absent |
| `free` | never in a cookbook; free steps exist only in `PlannerSelection.free_steps` |

`gate` appears only on kind `gate`. A step has at most one `check: critic` entry.

M1's IR rules are checked at load (L004), so no loaded cookbook makes `compile_plan` raise:
- `len(<cookbook id>) + 1 + len(<step id>) <= 128` (M1's STEP_ID);
- the names of `requires`, `produces`, step inputs and step outputs are NAMEs, and every `schema` and `contract` is a
  SCHEMA_ID;
- a short-form `desk` is a NAME, and a long form matches M1's DESK;
- `RetrySpec.max_attempts >= 1`, and `0 <= AcceptanceSpec.min_score <= 1`;
- an `AskSpec` meets M1's `OwnerAsk` rules, as its comments say;
- each `budgets` entry's `usd` is a number and its `wall_s` an int, neither of them a bool, and both are at least 0.

Free steps get the same checks as C011 (§4.4).

### 2.5 Load rules and codes

`load_cookbook(path: Path, *, root: Path) -> LoadedCookbook` raises `ContentError`.

```python
class LoadedCookbook(Frozen):
    spec: CookbookSpec
    digest: str                        # §2.8
    path: str                          # "cookbooks/<area>/<name>.md"
    front_matter: dict[str, Json]      # the parsed YAML, as digested
    sections: dict[str, str]           # step id -> its Procedure section text (the runtime gives it to the step's agent)
```

| Code | Rule |
|---|---|
| L001 | encoding (§2.1) |
| L002 | YAML syntax |
| L003 | the YAML subset (§2.2) |
| L004 | front-matter shape: the §2.4 models, the per-kind rules and M1's IR rules (§2.4) |
| L005 | layout. The file starts with a `---` line and front matter ends at the next `---` line. The path is `cookbooks/<area>/<id without area>.md`, and `area` equals the id prefix and the directory. No `digest` key is authored. Every pack path in `provides` exists. Symbolic links are refused, and so is a path with a `.` or `..` segment, before any file is read |
| L006 | a condition fails `conditions.parse`, or uses a root its place forbids. Compile-time roots are `params`, `run` (`run.tier` only) and `prefs`. Late roots are `steps`, `inputs` and `profile`; a late condition may also read `params`. `required_if` reads `params` only. `confirmatory_when`, `skills[].when`, acceptance `when`, every `requires`/`produces` `when` and a parameter question's `when` (§4.3 stage 2) are compile-time only. A `params.<name>` path must name a declared param of the cookbook |
| L007 | the `$` grammar and placement (§2.3) |
| L008 | the graph inside one cookbook: unknown step ids in `depends_on`, `from` or a reference; an unknown output; an unknown `requires` name; a `produces` entry that no step outputs; an `eta_priors` key that is not a step; a `$profile` without exactly one profiler step; a `$params` reference to an undeclared param; a `question` gate that has at least one field naming a param of the cookbook and at least one field that does not |
| L009 | an ETA prior: `p90_s < p50_s`, or `p50_s == 0 < p90_s` |
| L010 | table layout: every rule of `decision_table.py`'s `validate()` that L011 does not cover |
| L011 | table cell syntax: every `parse_cell` failure, in a condition cell or in a tie row's `out.options` |
| L012 | body: every step id appears as `` `<id>` `` in exactly one `### ` heading of `## Procedure`. A step's section runs from its heading line to the next heading of level 3 or less |
| L013 | two pack directories, loaded or not, have tables with the same basename. Both packs get the issue |
| L014 | `checks.yaml`: a top-level key that is not a CHECK_ID, an `on_fail_default` outside `retry gate abort warn`, a `blocking_default` that is not a bool, or one id defined in two packs. In that last case both packs get the issue |

### 2.6 Skill packs (`skills.py`; `contracts/schemas/skill_pack.v1.json`)

```python
class Provides(Frozen):
    tables: tuple[str, ...] = ()       # pack-relative POSIX paths
    checks: tuple[str, ...] = ()
    rubrics: tuple[str, ...] = ()
    templates: tuple[str, ...] = ()

class PackSpec(Frozen):                # the SKILL.md front matter; its schema is skill_pack.v1.json
    name: str                          # equals the directory name: ^[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*$
    version: str                       # SEMVER
    description: str
    provides: Provides
    loads_for: tuple[str, ...] = ()
    desk: str | None = None
    applies_when: str | None = None    # a condition over ROOTS (parsed, not evaluated in M3a)

class CheckInfo(Frozen):
    id: str                            # CHECK_ID
    pack: str
    on_fail_default: Literal["retry", "gate", "abort", "warn"] | None = None
    blocking_default: bool | None = None

class LoadedPack(Frozen):
    spec: PackSpec
    digest: str                        # §2.8
    path: str                          # "skills/<pack>"
    checks: tuple[CheckInfo, ...]      # from checks/checks.yaml if present, sorted by id
    tables: tuple[str, ...]            # table keys (basenames), sorted
    rubrics: tuple[str, ...]           # "skills/<pack>/rubrics/<file>.md", sorted
    schema_ids: tuple[str, ...]        # from templates/*.schema.json whose "$id" is "art-contract:<SCHEMA_ID>", sorted

def load_pack(path: Path, *, root: Path) -> LoadedPack: ...
```

From `checks.yaml`, M3a reads only the ids and the two defaults above. M5-2 freezes the entry format. A
`templates/*.schema.json` whose `$id` is not `art-contract:<SCHEMA_ID>` is L005, and so is one that is not valid JSON
(any `ValueError` of the parser), is not an object, or nests more than 32 deep. The depth is found by a scan before
parsing (M3a-D49). A `SKILL.md` that is not a regular file is L005. `skills/_shared` is not a pack.

### 2.7 Decision tables and CSV semantics (`tables.py`)

`tables.py` is a port of `skills/_shared/decision_table.py`, the executable specification of COOKBOOKS §4. It has the
same layout rules, cell grammar, first-match semantics, alternatives, tie and options handling, record fields and
golden runner. Three things differ:
- the digest is the sha256 of the normalised bytes (§2.1). The reference's `DecisionTable.load` still hashes the raw
  bytes, until content-m3a changes it to the normalised bytes (L-33). So no test asserts how `DecisionTable.load`
  hashes, or that its record's `digest` and `rule_or_rationale` (which embeds `digest[:12]`) differ from
  `load_table`'s on a CRLF checkout: such a test fails once both changes share a tree. Tests assert `load_table`'s
  digests;
- a BOM is L001;
- errors are `ContentIssue`s with CSV file lines, the header being line 1.

The shipped `*.golden.json` files must keep passing through `tables.py`. M3-1's cross-check runs the reference as
`DecisionTable.from_text(<normalised text>, name=<key>, digest=<normalised digest>)` and then requires equal records,
every field included.

```python
class DecisionTable(Frozen):
    key: str                           # the file basename, "test_selector.csv"
    pack: str
    path: str                          # "skills/<pack>/tables/<file>.csv"
    digest: str                        # sha256 of the normalised bytes
    conditions: tuple[str, ...]        # condition columns (input paths), header order
    outputs: tuple[str, ...]           # output names without "out.", header order
    rows: tuple[dict[str, str], ...]   # raw cells by column name, file order

def parse_table(text: str, *, pack: str, path: str, digest: str) -> DecisionTable: ...   # ContentError L010/L011
def load_table(path: Path, *, root: Path, pack: str) -> DecisionTable: ...
def evaluate_table(table: DecisionTable, inputs: Mapping[str, Json]) -> dict[str, Json]: ...
    # the reference record exactly: {table, digest, rule_id, selected, alternatives, rule_or_rationale,
    # why_not, source, tie, options, missing_inputs}; rule_or_rationale = f"table:{key}@{digest[:12]}#{rule_id}"
def run_goldens(table: DecisionTable, golden: Json) -> tuple[str, ...]: ...   # failure messages; () = all pass
```

A cookbook names a table by path, `skills/<pack>/tables/<file>.csv`. The `<pack>` must be in the cookbook's `skills`
(C010). The path resolves to the catalogue table with key `<file>.csv` only when that table's pack is `<pack>`;
otherwise the table is missing (V010). The plan uses the key everywhere: in `Pins.tables`, `MethodChoice.table` and
`args.table` after compilation.

### 2.8 Digests (M3a-D5)

| Content | Digest |
|---|---|
| Cookbook | `digest({"front_matter": <parsed YAML>, "body": <normalised text after the closing "---" line and its newline>})`, using M1's `digest()` (RFC 8785 over NFC JSON). Changing key order, YAML whitespace or comments leaves it unchanged. Any change to a value or to the body changes it |
| Pack | `digest({"files": [[<pack-relative POSIX path>, <sha256 hex>], ...]})`, sorted by path in code-point order. It covers `SKILL.md` and every regular file under `tables/`, `checks/`, `templates/` and `rubrics/`, recursively. It skips any path with a segment that starts with `.` or equals `__pycache__`, and files ending in `.pyc` or `.pyo`. A path outside `[A-Za-z0-9_./-]` is L005 |
| Table | `sha256(normalised bytes)` |

### 2.9 The catalogue (`catalogue.py`)

```python
@dataclass(frozen=True)
class Catalogue:
    cookbooks: Mapping[str, LoadedCookbook]      # by id; only files that loaded without issues
    packs: Mapping[str, LoadedPack]              # by pack id
    tables: Mapping[str, DecisionTable]          # by key
    checks: Mapping[str, CheckInfo]              # by check id, over every loaded pack
    schema_ids: frozenset[str]                   # contracts/*.json and contracts/schemas/*.json whose stem is a SCHEMA_ID, plus every pack's schema_ids
    issues: tuple[ContentIssue, ...]             # everything that did not load, sorted

def load_catalogue(root: Path) -> Catalogue: ...
```

`load_catalogue` reads `root/cookbooks/<area>/*.md` (not `goldens/`), every `root/skills/<pack>/` except `_shared`,
and `root/contracts/` (its top level and its `schemas/` directory, where the pydantic-generated schemas live). It visits areas, files and pack directories in sorted code-point order. If
`root/cookbooks`, `root/skills` or `root/contracts` is not a directory, it raises `ContentError` (L005).

A cookbook with issues is left out and its issues are kept. A pack with any issue is left out whole, with its tables,
checks, rubrics and schema ids, and its issues are kept: this covers a bad SKILL.md, table, `checks.yaml` or template,
and L013 and L014, which put both packs out. The catalogue is never silently partial: compiling a cookbook that is
missing reports C001 with its issues, and `dsa plan compile` prints every issue.

**Readings fixed after M3-1's review.** These were open to two readings; each takes the one M3-1's code took, except
the budgets rule, which follows §2.3's table.
- An `OSError` while reading a file is not a content issue. It propagates from the loaders and from `load_catalogue`.
- Under `skills/`, `load_catalogue` also skips directories named `__pycache__` or starting with `.`, as §2.8 does. A
  file under `tables/` whose name starts with `.` is not a table, so L013 does not count it.
- `checks.yaml` (L014): an empty file, a root that is not a mapping and an entry that is not a mapping are L014. The
  duplicate-id rule counts loaded packs only.
- Line numbers count `\n` only. U+0085, U+2028 and U+2029 do not end a line, though PyYAML reads one inside a plain
  scalar as a line break (L002).
- An L012 heading starts with `### ` at column 1, inside the section whose heading is exactly `## Procedure`.
- §2.3 classifies string values; mapping keys are always literal. `$params.<name>` and `$inputs.<name>` take no
  further path (L008). Inside a longer string, `$params.x.y` interpolates `x` and keeps `.y` as text, since a
  `PARAMREF` match is maximal.
- A cookbook's `budgets` entries take literals only: §2.3's table allows references and arithmetic in step `budget`
  values, and M3a-D7's "budgets" means those (L007).
- A `question` gate with `fields: []` is a run-time question (§4.3).
- A value change that canonical JSON does not see, such as 10 to 10.0, leaves a cookbook's digest unchanged (§2.8).

## 3. Classification and PlannerSelection (Frozen; `selection.py`, M3-1)

```python
class CookbookCandidate(Frozen):
    id: str                            # cookbook id
    score: float                       # 0 <= score <= 1

class Classification(Frozen):          # intake's output (M2-5 produces it; intake.classify is a JSON role)
    schema_v: Literal[1] = 1
    tier: Tier
    confidence: float                  # 0 <= confidence <= 1
    cookbook_candidates: tuple[CookbookCandidate, ...] = ()   # best first; ids unique
    params: dict[str, dict[str, Json]] = {}   # cookbook id -> extracted param values
    missing_params: tuple[str, ...] = ()      # "<cookbook id>.<param>"
    risk_flags: tuple[str, ...] = ()          # NAMEs; vocabulary frozen by M2b (the producer)
    route_hints: tuple[str, ...] = ()         # NAMEs; vocabulary frozen by M2b
    signals: dict[str, Json] = {}             # the features the decision used (run.classified data)
    forced: bool = False                      # an owner flag (/ask /task /plan /project) set the tier
    degraded: bool = False                    # rules_classification produced it

class CookbookSelection(Frozen):
    id: str
    params: dict[str, Json] = {}              # by the cookbook's own param names

class PlannerSelection(Frozen):        # plan.draft's output at T2/T3; t1_selection() at T1; recorded as a spec.json
    schema_v: Literal[1] = 1            # artifact with schema_id "planner_selection.v1" by its producer
    tier: Literal["T1", "T2", "T3"]
    cookbooks: tuple[CookbookSelection, ...]  # >= 1; ids unique; order is the link order
    free_steps: tuple[StepSpec, ...] = ()     # kind "free" only (§4.4)
    rationale: str = ""

def t1_selection(classification: Classification, catalogue: Catalogue) -> PlannerSelection | None: ...
```

`t1_selection` takes the first candidate, in the classification's order, that is in the catalogue with status
`stable` and `tier_min == "T1"`. It returns `PlannerSelection(tier="T1", cookbooks=(CookbookSelection(id,
classification.params.get(id, {})),), rationale="t1:<id>")`. With no such candidate it returns `None`, and the
caller asks the owner; it never escalates silently.

`classification.v1.json` and `planner_selection.v1.json` are the models' schemas.

## 4. The compiler (Frozen; `compiler.py`, `policy.py`, M3-2)

### 4.1 Entry point and results

```python
class CompileRequest(Frozen):
    run_id: str                                 # RUN_ID
    project: str                                # PROJECT_ID
    revision: int = 1                           # >= 1
    parent_revision: int | None = None          # None, or 1 <= parent_revision < revision (a model validator, as M1's)
    reason: str = "initial"
    goal: str
    success_criteria: tuple[str, ...] = ()
    data_policy: DataPolicy
    selection: PlannerSelection
    answers: dict[str, dict[str, Json]] = {}    # owner answers: cookbook id -> {param: value}
    choices: tuple[MethodChoice, ...] = ()      # recorded choices; decided_by != "table"
    inputs: tuple[RunInput, ...] = ()           # names unique (a model validator); stage 8 sorts them
    project_settings: dict[str, Json] = {}      # the $project.<field> and prefs.* source (core.projects.settings)
    images: dict[str, str] = {}                 # image name -> IMAGE_DIGEST (M4-3's build record)
    engines: EnginesSnapshot                    # the resolved snapshot the run pins (engines/schema.py)
    allow_draft: bool = False                   # the owner asked for a draft cookbook

class PlanViolation(Frozen):                    # validator.py
    code: str                                   # ^[VCW][0-9]{3}$
    step: str | None = None                     # plan step id, or None for the plan
    message: str

class ParamQuestion(Frozen):
    cookbook: str
    param: str
    type: str                                   # the ParamSpec type
    prompt: str | None = None                   # a parameter-question gate step's prompt (interpolated)
    options: tuple[str, ...] = ()               # enum values
    default: Json = None
    has_default: bool = False
    required: bool = True
    timeout_s: int | None = None                # the gate step's timeout, else None (settings questions.timeout_s)

class Compiled(Frozen):
    status: Literal["compiled"] = "compiled"
    plan: PlanRevision
    digest: str                                 # plan_digest(plan)
    warnings: tuple[PlanViolation, ...] = ()

class NeedsAnswers(Frozen):
    status: Literal["needs_answers"] = "needs_answers"
    questions: tuple[ParamQuestion, ...]        # >= 1; sorted by (cookbook, param)

class Invalid(Frozen):
    status: Literal["invalid"] = "invalid"
    violations: tuple[PlanViolation, ...]       # >= 1; sorted by (code, step or "", message)
    warnings: tuple[PlanViolation, ...] = ()

CompileResult = Annotated[Compiled | NeedsAnswers | Invalid, Field(discriminator="status")]

def compile_plan(request: CompileRequest, catalogue: Catalogue, context: PolicyContext) -> CompileResult: ...
```

`compile_plan` is pure and deterministic: the same request, the same catalogue content and the same context give the
same result, byte for byte, across processes and hash seeds. It makes no LLM call at any tier (M3-2's acceptance
"fake driver counts 0").

What it leaves to the caller (the lifecycle, M3b or M5):
- **TRD stage 0** (classify), and the LLM half of stage 1 (`plan.draft`);
- the `plan_revisions` row and its events (stage 9's I/O);
- `critic.plan`, the plan gate and auto-approval.

A pydantic error while it builds the IR is a compiler bug. It propagates and is never turned into a violation. The
one exception is the pre-registration: stage 6 builds M1's `Preregistration` first and reports its `ValidationError`
as C009 (§4.5).

### 4.2 The policy context (`policy.py`, `policy.v1.json`; M3a-D20)

```python
class TierCaps(Frozen):
    usd: float                                  # llm_usd tier cap
    tool_calls: int                             # tool_calls tier cap
    sandbox_cpu_s: int                          # sandbox_seconds tier cap
    wall_s: int | None                          # D8: T1 300, T2 3600, T3 None (no wall cap)

class StepRoles(Frozen):                        # V015: the engine roles a step can call
    agents: dict[AgentId, tuple[str, ...]]
    tools: dict[str, tuple[str, ...]]           # a tool name -> roles: a tool step's service, or a granted tool
    kinds: dict[StepKind, tuple[str, ...]]      # roles every step of that kind can call
    critic_spec: tuple[str, ...]                # added when Step.critic is set
    critic_grounding: tuple[str, ...]           # the inserted critic.grounding step

class PolicyContext(Frozen):
    no_retention: bool = False                  # core.projects.no_retention (V016)
    gate_policy: GatePolicy                     # becomes PlanRevision.policy (settings gates.auto_approve)
    caps: dict[Literal["T1", "T2", "T3"], TierCaps]
    provider_locality: dict[str, Literal["local", "cloud"]]   # EnginesConfig.providers[*].locality, by provider name
        # "local" means this PC (L-50): a provider on any other host, one on the home network included, is "cloud"
    agent_tools: dict[AgentId, tuple[str, ...]] # fnmatchcase patterns (V005)
    l4_agents: tuple[AgentId, ...] = ()         # profiles that admit every L4 tool behind confirm gates
    tool_levels: tuple[tuple[str, SideEffect], ...]   # (fnmatchcase pattern, level); first match wins
    tool_forwards_to: tuple[tuple[str, str], ...] = ()  # (fnmatchcase pattern, reach); first match wins (V020).
                                                # reach: "cloud", "shared_vault" or "provider:<name>", the name
                                                # non-empty; a model validator refuses any other value
    step_roles: StepRoles
    tool_wall_s: int = 120                      # wall_s of a tool step without one
    grounding_budget: Budget                    # critic.grounding's budget
    grounding_tools: tuple[str, ...] = ("artifact.read", "evidence.lookup")

def load_policy_defaults() -> dict[str, Json]: ...      # reads the packaged policy.v1.json
def load_tier_caps(kinds: Mapping[str, LedgerKind], wall_caps: Mapping[str, int | None]) -> dict[str, TierCaps]: ...
    # kinds: ds_agents.budget.kinds.load_ledger_kinds() (M1 §7.1; it raises LedgerKindError for a kind two files
    # define). For t in T1, T2, T3: TierCaps(usd=float(kinds["llm_usd"].caps[t]), tool_calls=int(kinds["tool_calls"]
    # .caps[t]), sandbox_cpu_s=int(kinds["sandbox_seconds"].caps[t]), wall_s=wall_caps[t]). Pure. policy.py imports
    # LedgerKind under TYPE_CHECKING only, because ds_agents/budget/__init__.py imports pg_ledger (psycopg)
```

`policy.v1.json` is packaged data like M1's `kinds.d`. Its initial content:

| Key | Value |
|---|---|
| `agent_tools` | TRD §Security's profiles verbatim. intake: `catalog.search memory.search noetrix.search ask_owner`. planner: the same plus `method.choose`. researcher: `noetrix.* web.search web.fetch argus.research evidence.write ask_owner`. data_engineer: `sandbox.exec.* artifact.* lake.write_table data.fetch_url data.api_pull data.sql_read data.sql_write image.build git.push knowledge.ask ask_owner`. analyst: `sandbox.exec.* artifact.* lake.write_table math.verify method.choose knowledge.ask ask_owner`. reporter: `artifact.read evidence.lookup report.render sandbox.exec.py`. critic: `artifact.read evidence.lookup checks.run math.verify sandbox.exec.ro` |
| `l4_agents` | `["data_engineer"]` |
| `tool_levels` | L0: `artifact.read catalog.search noetrix.search noetrix.evidence_pack noetrix.chunk checks.run math.verify method.choose`, plus by the D17 definition `memory.search ask_owner knowledge.ask evidence.lookup`. L1: `sandbox.exec sandbox.exec.* artifact.write lake.write_table report.render mlflow.mirror`, plus `evidence.write` and the tool-step services `profiler.profile tables.evaluate`, which write an artifact. L2: `web.search web.fetch data.fetch_url data.api_pull data.sql_read argus.research image.build`. L3: `data.sql_write vault.ingest git.push dashboard.publish`. L4: `artifact.delete lake.drop data.sql_ddl_drop` |
| `tool_forwards_to` | `argus.*` → `cloud`: ARGUS runs its own engine registry, which DS can neither pin nor check. `noetrix.*` → `provider:noetrix`, refused today because `ds_agents_engines.json` declares `noetrix` cloud. `vault.ingest` → `shared_vault`: the vault feeds every project's grounding. `knowledge.ask` has no row: V015 covers its roles (M3a-D21), and M3-4 enforces its run-time routes (M3a-D46) |
| `step_roles` | agents: analyst `specialist.reason code.write code.repair method.select util.digest_output util.extract util.title`; data_engineer `specialist.reason design.schema code.write code.repair util.digest_output util.extract util.title`; researcher `knowledge.route knowledge.digest knowledge.synthesize util.digest_output util.extract util.title`; reporter `report.section report.summary util.digest_output util.extract util.title`; planner `method.select util.digest_output util.extract util.title`; critic `review.critique util.digest_output util.extract util.title`; intake `intake.clarify util.extract util.title`. tools: `profiler.profile` `data.profile_summary`; `knowledge.ask` `knowledge.route knowledge.digest knowledge.synthesize util.digest_output`. kinds: `knowledge` the researcher roles. critic_spec: `review.critique`. critic_grounding: `review.grounding util.digest_output` (CONSENSUS §3 "Used by") |
| `tool_wall_s` | 120 |
| `grounding_budget` | `{usd: 0.20, tokens: 80000, wall_s: 300, tool_calls: 10, sandbox_cpu_s: 0}` |
| `wall_caps` | `{T1: 300, T2: 3600, T3: null}` (D8) |

A tool with no matching level pattern has no level: stage 6 reports V006 for it (§4.5). A tool with no matching
`tool_forwards_to` pattern has no reach and passes V020: the table is a deny list, so V020 fails open until M3-4's
tool registry makes `forwards_to` a required field. M3-4's tool registry and M5-1's `config/agents/` replace these
tables additively, through `PolicyContext`.

### 4.3 Stages

`compile_plan` runs these stages in order.

**Stopping rule.** Stage 1 returns at its first violation. Stage 2 returns `Invalid` at its first violation, and
otherwise `NeedsAnswers` if it has any question. Each of stages 3 to 7 collects every violation it finds, and the
compile stops after the first of those stages that found any. Stage 9 collects all of its violations.

**Plan order** is computed once, at the end of stage 3, and every later use of "plan order" means it. Take the steps
of each cookbook in selection order and authored order, then the free steps in selection order. Sort that sequence
stable-topologically: repeatedly take the first step whose dependencies are all taken. A cycle is V001, naming the
steps left, and is reported by stage 3. Stage 6 appends `critic.grounding` last.

1. **Selection.**
   - Every selected id must be in the catalogue. C001 otherwise, quoting its load issues.
   - Ids must be unique, and `tier_min <= selection.tier`. C002 otherwise; T0 is never compiled.
   - Status must be `stable`, or `draft` with `allow_draft`. A `deprecated` cookbook compiles with W001.
   - Free steps must satisfy §4.4 (C011).
2. **Params**, per cookbook, in selection order, and within a cookbook in param-name order. The first C003 or C004
   returns `Invalid`. Only when there is none are the questions of every cookbook collected, and any question at all
   returns `NeedsAnswers`.
   - Values are merged in this order: defaults, then the selection's params that are not null (a null there supplies
     nothing, as for parameter questions), then `answers[cookbook id]`, nulls included. A
     `$project.<field>` default is read from `project_settings`. An absent field behaves as `default: null`; a present
     field that fails the param's type is C004.
   - Unknown names, whatever their value (a null included), type errors, enum or range errors, and a null given to a
     param that is neither nullable nor conditionally absent are C003.
   - Typing:
     - `int`: a JSON int. A float is C003, even an integral one;
     - `float`: an int or a float, stored as a float;
     - `bool`: a JSON bool, and bool is never an int;
     - `string`, `column_ref` and `table_ref`: a str. `column_ref` existence is checked at run time (M3a-D23);
     - `column_list`: a list of str;
     - `enum`: a str in `values`;
     - `date`: a str matching `^\d{4}-\d{2}-\d{2}$` that is a calendar date;
     - `duration`: an ISO 8601 duration or a pandas offset alias `^\d*[A-Za-z]+(-[A-Z]{3})?$`;
     - `json`: any `Json`;
     - `list[T]`: a list whose items each satisfy `T`;
     - null is allowed only when `default` is null, or when `required_if` is false, and it bypasses `min`, `max` and
       `values`.
   - `required_if` is evaluated over the merged params.
   - **Parameter questions** (M3a-D9). A `kind: gate` step with `gate.kind: question` whose fields are all params of
     its cookbook never becomes a plan step. If its `when` holds over `{"params": <the merged params>, "run": {"tier":
     tier}, "prefs": project_settings}`, the context of stage 3, each field is asked unless `answers[cookbook]` holds
     it (null included, as a timeout writes it) or the selection's params hold it with a non-null value. A field that
     more than one parameter question of a cookbook would ask is asked once, by the first of them in authored order.
     Per field:
     - `default` is `gate.default[field]`, with `has_default = True`, when `gate.default` is a mapping that holds the
       field;
     - otherwise it is the param's default as resolved above (a `$project.<field>` default read from
       `project_settings`, null when the field is absent), with `has_default = True`, when the param has one;
     - otherwise `has_default` is False;
     - `required` is the param's `required`, or its `required_if` result;
     - `prompt` and `timeout_s` are the gate step's.

     Once no field is left to ask, the step is dropped and the supplied values are the params. On a timeout, M3-6
     answers each asked field with its default, or null where it has none, and recompiles. A required param left
     null is then C003.
   - A required param that is still missing, and that no parameter question asks, is also asked, with `prompt` None
     and `timeout_s` None.
3. **Expand**, per cookbook.
   - Compile-time conditions are evaluated with `{"params": <the cookbook's params>, "run": {"tier": tier},
     "prefs": project_settings}`.
   - A false `when` drops the `requires` entry, `produces` entry, step, skill ref or acceptance entry it guards.
   - A `produces` entry that its own `when` keeps, but none of whose producing steps survives, is dropped too. If it
     is a deliverable, that is V014, reported here.
   - Late conditions stay as ASTs, with their paths rewritten (§4.4).
   - Steps become IR steps (§4.4). Free steps are appended after every cookbook. Plan order is then computed.
4. **Choose** (M3a-D12). A `tables.evaluate` tool step is evaluated at compile time when, after substitution, its
   `args.inputs` holds no reference at all.
   - A step whose table is not in the catalogue, in the pack its path names, is not evaluated: it gets no choice and
     no `choice_id`. Stage 9 reports a table key missing from the catalogue (V010), and a recorded choice for the
     step is C007 (an unknown `choice_id`). A key that is in the catalogue but in another pack is V010 here
     (`table <key> is in pack <its pack>, not <the named pack>`), because stage 3 rewrote `args.table` to the bare key,
     so stage 9 cannot see the named pack.
   - The step's `args.inputs` keeps every substituted value, nulls included. The inputs passed to `evaluate_table`
     leave out every key, at any depth, whose value is null in the compiled `args.inputs` (a `$params` reference
     that resolved to null, or an authored null), so it is reported in `missing_inputs`. M3-4 applies the same rule
     at run time to those keys, and passes every value it resolves then as it is, null included, so a `null` cell
     matches it (COOKBOOKS §4.2).
   - The step's record becomes a `MethodChoice` in `PlanRevision.choices`, with `decided_by="table"`,
     `chosen=None`, `inputs` set to the inputs passed and `choice_id = "<plan step id>:<table key>"`.
   - If `CompileRequest.choices` holds that `choice_id`, the compiler still builds the table's record and takes only
     these fields from the recorded choice:
     - `decided_by`, which is not `table`;
     - `rule_or_rationale`;
     - on a tie, `chosen`, which must be in the built record's `options`;
     - or an override `rule_id` naming one of the built record's alternatives. Then `rule_id`, `selected`, `why_not`
       and `source` are that row's, and `tie` and `options` are derived from that row's `out.tie` and `out.options`
       as the reference evaluator derives them. An override to a tie row also takes `chosen`, which must be in
       those options.

     In every other field, `selected`, `why_not`, `source`, `tie` and `options` included, the recorded choice must
     equal the record so derived. Anything else, or an unknown `choice_id`, is C007.
   - The step's `args` gain `"choice_id"`. The tool writes `PlanRevision.choices[choice_id]` as its
     `method_choice.v1` artifact instead of evaluating again (M3-4).
   - A tie stays a tie. The cookbook resolves it, as `db.select_engine`'s `resolve_tie` step does. Compile-time
     `method.select` is M5-3's addition (a `NeedsChoice` result).
5. **Link** (V004, and V010 for `requires` contracts, are checked here).
   - A cookbook's `requires` entry binds to the run input of the same name. An incompatible kind is V004.
   - With no run input of that name, it binds to the unique `produces` entry of an earlier selected cookbook with a
     compatible kind. That source is the producing step's output. None, or more than one, is C005.
   - Amended 2026-11-24 by M4b Revision 29 ruling 2: when no earlier cookbook produces a compatible output, the sole run input
     of a compatible kind binds (source `run.<its name>`). Two or more are C005 naming them; none is C005 as before
     (`plan/compiler.py:1160-1167`).
   - Kinds are compatible when they are equal, or when a `table.parquet` producer feeds a `dataset.tabular` consumer
     (M1 §2.2).
   - A kept `requires` entry whose `contract` is not in `catalogue.schema_ids` is V010.
   - Step inputs bound by name inherit the source of their `requires` entry.
6. **Policy.** Gates, `critic.grounding`, resources, tool grants, the lock point and the pre-registration (§4.5).
7. **Budget and ETA** (§4.6).
8. **Assemble.**
   - `Pins` and `seed_root` (§4.7).
   - `PlanRevision(schema_v=1, run_id, project, revision, parent_revision, reason, tier, goal, success_criteria,
     data_policy, pins, params, inputs (sorted by name), budgets, policy=context.gate_policy, preregistration,
     choices (sorted by choice_id), steps)`.
9. **Validate.** `validate_plan` (§5). Its violations give `Invalid`; none give `Compiled(plan, plan_digest(plan),
   warnings)`.

### 4.4 Cookbook steps to IR steps

| IR field | Rule |
|---|---|
| `id` | `f"{cookbook id}.{step id}"`. A free step becomes `f"free.{id}"`. The inserted step is `critic.grounding` |
| `title` | the authored title, interpolated, else the cookbook-local step id. For `critic.grounding` it is `"Grounding review"` |
| `kind`, `agent` | as authored. A `knowledge` step's agent defaults to `researcher`. `critic.grounding` is an `agent_task` run by `critic` |
| `desk` | agent-run kinds only. A short form gives `f"{agent}.{desk}"`. An omitted desk takes the cookbook's `desk` when its agent prefix equals the step's agent, and is `None` otherwise. A free step's omitted desk is `None` |
| `skills` | agent-run kinds only. Authored entries replace the cookbook's `skills`, and `None` takes them; a free step's and `critic.grounding`'s `None` is `()`. `SkillRef`s are kept when their `when` holds. Sorted and unique. Every id must be a loaded pack (V010) |
| `origin` | `Origin(cookbook, version, step)` for cookbook steps, `None` otherwise |
| `when` | a late condition, with its paths rewritten: `steps.<step>.<output>…` becomes `steps.<plan step id>.<output>…`, and `profile.<path>` becomes `steps.<profiler plan step id>.<profile output>.<path>`. `params.*` and `inputs.*` are unchanged. A compile-time condition never reaches the IR |
| `tool`, `args` | tool steps. `$params` references are substituted, strings interpolated and arithmetic evaluated. `$steps.<step>…` is rewritten to the plan id and `$profile.<path>` to `$steps.<profiler plan id>.<output>.<path>`. `$inputs`, `$prereg` and `$run` stay as strings. `args.table` becomes the table key, and stage 4 may add `choice_id`. A table path whose `<pack>` is not in the cookbook's `skills` is C010, reported by stage 3 |
| `ask` | gate steps that are not parameter questions: `OwnerAsk(kind, prompt (interpolated), fields, options, default, timeout_s)` |
| `inputs` | authored inputs: `from: "<step>.<output>"` becomes `"<plan id>.<output>"`, and a name with no `from` takes its `requires` binding. Then the implicit inputs (M3a-D11): every `$inputs.<n>` gives `(n, <requires n's source>)`, every `$steps.<s>.<o>…` gives `(o, "<plan s>.<o>")`, and every `$profile` gives `(<profile output>, "<profiler plan id>.<output>")`, all from `args`, acceptance `args` and the step's `when`, in that order. An implicit input whose source is already the source of one of the step's inputs (authored, or implicit and added earlier) is not added again. C006 is one name bound to two different sources. At run time a reference resolves through the input bound to its source, whatever that input's name. Sorted by name |
| `outputs` | `ArtifactContract(name, kind, schema_id, optional, deliverable)`, sorted by name. `deliverable` and `optional` come from the surviving `produces` entry of the same name, applied to the last surviving step in authored order that outputs it |
| `depends_on` | the authored dependencies, the input sources' steps, and the steps named by references and by the late `when`, all as plan ids and sorted in plan order, once stage 3 has computed it (stage 5 re-sorts after adding link sources). A dependency on a dropped step is removed. A non-optional input, reference or late path to a dropped step or a dropped `requires` entry is C006, while an optional input to one is removed |
| `tools` | `ToolGrant(name, level, args={})` for each authored tool, sorted by name. The level is the first match in `context.tool_levels`. A tool with no match is V006, reported by stage 6, and gets no grant. A tool step's own `tool` is levelled the same way and counts as one of its grants in exactly these seven rules: V006, V007, `side_effect_max`, the `approve_l3` gate, the plan gate's L2 list, the `argus` resource rule and V020. No `ToolGrant` is added for it |
| `side_effect_max` | as authored. `critic.grounding` is `L0` |
| `checks` | non-critic acceptance entries, in authored order: `CheckSpec(id, args, on_fail)`. `args` are resolved like tool `args`. `on_fail` is the authored value, else the check's `on_fail_default`, else `"retry"`. When `blocking` (authored, else `blocking_default`) is `False`, `on_fail` becomes `"warn"` |
| `critic` | the `check: critic` entry: `CriticSpec(rubric, min_score (default 0.7), blocking (default False))`. The rubric must be in a loaded pack (V010), and its pack in the cookbook's `skills` (C010, reported by stage 3) |
| `budget` | §4.6 |
| `retry` | `RetryPolicy` from `RetrySpec`, else `RetryPolicy()`. `critic.grounding` gets `RetryPolicy(max_attempts=2, on=("transient",))` |
| `on_exhausted` | as authored. `critic.grounding` gets `"degrade:ungrounded_report"` |
| `gate` | §4.5 |
| `resource` | §4.5 |
| `confirmatory`, `requires_lock` | §4.5 |
| `map_over`, `map_item` | from `over` and `item` |
| `eta_prior` | §4.6 |

**Params** (M3a-D8): `PlanRevision.params = {<cookbook id>: {<param>: <value>}}`. Every param is included, defaults
and nulls too.

**Free steps** are `StepSpec`s with `kind: "free"`:
- an `id` that is a NAME of at most 123 characters, so that `free.<id>` meets M1's STEP_ID;
- an agent of `analyst`, `data_engineer`, `researcher` or `reporter`;
- no `when`, `gate`, `tool` or `requires_lock`;
- every input has a `from`, naming `"<plan step id>.<output>"` of an existing step and output, or `"run.<name>"` of a
  request input;
- `depends_on` naming plan step ids;
- a budget with `usd`, `tokens`, `wall_s` and `tool_calls`, plus `sandbox_cpu_s > 0` when it grants `sandbox.exec*`;
- every other rule a loaded cookbook step meets, because free steps never pass through `load_cookbook`:
  - §2.4's field comments and its list of M1's IR rules: a desk, input and output NAMEs, `schema` ids, `check` ids,
    `tools` as TOOL_NAMEs, `on_exhausted`, `over` and `item`, `retry.max_attempts`, `min_score`, a critic's
    `rubric`, and at most one critic;
  - L006 for its `skills[].when` and acceptance `when`, which are compile-time only;
  - L007's `$` grammar and placement;
  - L008's names: a `$params` name that the cookbook selected first declares, and a `$steps.<plan step id>.<output>`
    of an existing step and output;
  - L009 for its `eta_prior`;
  - §2.2's L003 number rules, because a selection is JSON, which the YAML subset never reads: every int satisfies
    `|n| <= 2**53 - 1` and every float is finite (`budget`, `eta_prior`, `retry.max_attempts` and `min_score` among
    them).

A violation is C011. So no selection that passes C011 makes `compile_plan` raise. A free step's references allow
only the `params` and `steps` roots (C011), and its `$params.x`
means the params of the cookbook selected first.

### 4.5 Policy: gates, critic, resources, lock point (M3a-D13 to D16)

**Gates.**
- A step with an L3 tool (a grant, or a tool step's own `tool`) gets `GateSpec(when="before", kind="approve_l3",
  prompt="External writes: " + ", ".join(<the names of those L3 tools, sorted>), default="reject")`.
- A free step gets `GateSpec(when="after", kind="review", prompt="Review the output of " + <its plan step id>,
  default="reject")`. A free step with an L3 or L4 tool is C011.
- L2 tools, a tool step's own `tool` included, are listed at the plan gate (M3-6) and add nothing to the IR.
- L4 tools get a `confirm_l4` gate per action at run time (M3-6). V007 checks the declaration.
- The compiler never adds a `phase` gate; that is M9.

**`critic.grounding`.** At T2 and T3, when the plan has at least one deliverable output, the compiler appends
`critic.grounding`:
- its inputs are one binding per deliverable output, `(<output name>, "<producer>.<output name>")` (two deliverables
  with one name is C010);
- its single output is `ArtifactContract(name="grounding", kind="result.json")`;
- its tools are `context.grounding_tools` and its budget is `context.grounding_budget`;
- its `depends_on` is every producer of a deliverable.

The scheduler opens the report gate after it (§6.3). `critic.plan` is not a step: the lifecycle runs it before the
plan gate. `critic.results` is each step's `CriticSpec`, run inside the step (TRD Step runtime, item 4).

**Resource classes** (M3a-D15). The first rule that holds decides:
1. kind `gate` gives `interactive`, which holds no capacity (§6.3);
2. a grant, or a tool step's `tool`, matching `argus.*` gives `argus`;
3. tier T1 gives `interactive`;
4. everything else is `batch`.

The compiler never assigns `gpu`; M4 adds that rule.

**Pre-registration** (M3a-D16):
- A cookbook's block is **confirmatory** when its `confirmatory_when` holds at compile time. A non-confirmatory
  block is informational: it gives no `Preregistration` and no confirmatory step.
- At most one selected cookbook may be confirmatory (C009).
- **Values.** `$params` references and interpolations are resolved. `$steps.<step>.<output>…` is rewritten to the
  plan id and kept as a string until the lock. Known keys map onto M1's `Preregistration` and `Hypothesis` fields;
  every other key goes to `locked`, with its value resolved the same way, and `confirmatory_when` is consumed. Only
  authored keys are passed (`model_fields_set`), so a field the block does not author takes M1's default: `alpha`
  is 0.05.
- A non-string field that receives a late reference is C009: `alpha`, `multiplicity`, `stop_rule`, `sided` and the
  list fields. So are a value that fails M1's model, an authored null included, and a missing `primary_metric`.
  Stage 6 builds the `Preregistration` before the plan, and its `ValidationError` is C009 (§4.1).
- **The lock step.** Both rules below consider only the steps of the confirmatory cookbook (`origin.cookbook`). A
  `requires_lock` step whose own cookbook's block is informational is not an error: the flag is ignored and the IR
  step gets `requires_lock=False` (M3a-D52). A `requires_lock` step whose cookbook has no pre-registration block is
  C009.
  - It is the step marked `requires_lock`; two such steps are C009.
  - Otherwise it is the first `agent_task` in plan order whose transitive dependencies include every step named by a
    `$steps` value of the block.
  - With no `$steps` value, it is the first `agent_task` in plan order whose agent is `analyst`.
  - With no candidate, the compile fails with C009.
- The lock step gets `requires_lock=True`. It and every step that depends on it, transitively, get
  `confirmatory=True`.

### 4.6 Budgets and ETA (M3a-D17, M3a-D18)

**Step budgets.**
- Agent-run kinds (`agent_task`, `knowledge`, `map`, `reduce`, `free`) must author `usd`, `tokens`, `wall_s` and
  `tool_calls` (C008). `sandbox_cpu_s` defaults to 0, and a step granted a tool matching `sandbox.exec*` must
  author it above 0 (C008): it becomes the step's `sandbox_seconds` cap (M1 §7.2).
- A tool step fills each missing field with `usd 0, tokens 0, wall_s context.tool_wall_s, tool_calls 1,
  sandbox_cpu_s 0`.
- A gate step is all zeros.
- Arithmetic and references resolve as in §2.3.
- `tokens`, `wall_s`, `tool_calls` and `sandbox_cpu_s` must come out integral and at least 0, and `usd` at least 0
  (C008). `usd` passes through `round_computed`.

**Run caps (`PlanRevision.budgets`).** Let `C = context.caps[tier]` and let `B` be each selected cookbook's
`budgets[tier]`. A missing tier entry is C008.
- `usd = round_computed(min(Σ B.usd, C.usd))`
- `wall_s = min(Σ B.wall_s, C.wall_s)`, or `Σ B.wall_s` when `C.wall_s` is `None`
- `tokens = Σ step.tokens`. A sum above `2**53 - 1`, here or in `Σ B.wall_s`, is C008
- `tool_calls = C.tool_calls`
- `sandbox_cpu_s = C.sandbox_cpu_s`

The data-size factor of TRD stage 7 is 1 until M8 defines it.

**V011** checks these. Sums are taken over `Decimal(repr(x))` of each step value, each `0.85 ×` product is passed
through `round_computed`, and the comparison is in `Decimal(repr(·))`. Retries are not summed: the 15 % reserve covers
them.
- `Σ step.usd ≤ 0.85 × budgets.usd`
- `Σ step.tool_calls ≤ 0.85 × budgets.tool_calls`
- `Σ step.sandbox_cpu_s ≤ 0.85 × budgets.sandbox_cpu_s`
- the longest path through the DAG by `wall_s` is `≤ 0.85 × budgets.wall_s`

**ETA.** A step's prior is its own `eta_prior`, else the cookbook's `eta_priors[<step id>]`, else `None`.
`EtaPrior(p50_s, p80_s)` with:
- `p80_s = 0` when `p50_s == 0` (L009 guarantees `p90_s == 0`);
- otherwise `p80_s = min(p90_s, max(p50_s, round_computed(float(p50 · exp((Z80 / Z90) · ln(p90 / p50))))))`,
  computed in `decimal` with
  `prec=28` from `Decimal(repr(x))` inputs, using the constants `Z80 = Decimal("0.8416212335729143")` and
  `Z90 = Decimal("1.2815515655446004")`.

Then `p50 ≤ p80 ≤ p90` holds by the clamp, which M1's `EtaPrior` needs (`p80_s >= p50_s`).

### 4.7 Pins, seed, engines (M3a-D19)

- `Pins.cookbooks` holds `(id, version, digest)` for each selected cookbook.
- `Pins.skills` holds `(pack, digest)` for every pack the plan uses: one named by any `Step.skills`, one owning a
  table or a rubric the plan uses, or one providing a check the plan uses.
- `Pins.tables` holds `(key, digest)` for each table used by a `tables.evaluate` step or a choice.
- Pins list only packs and tables that are in the catalogue. A missing one is left out here and reported by V010.
- Each of `Pins.cookbooks`, `Pins.skills`, `Pins.tables` and `Pins.images` is sorted by its first element in
  code-point order and holds each first element once, as M1's `Pins` validator requires. So `Pins.cookbooks` is not
  in selection order.
- `Pins.images` holds `(name, digest)` for each image a step uses (`step_image`, §6.4), taken from
  `CompileRequest.images`.
- `Pins.seed_root = int(digest({"goal": goal, "inputs": [[name, sha256], ...] sorted by name, "success_criteria":
  list(success_criteria)})[:13], 16)`, over the request's `goal`, `inputs` and `success_criteria`. That is 52 bits,
  deterministic for a request and its data. Every step key covers it (M1 §2.5). Params are not in it (M3a-D19, L-35):
  - a param reaches a step's key only through what M1 §2.5's key covers: the step's own IR fields (its `title`
    aside, which no prompt shows), its method choices, the pre-registration when the step is confirmatory, and every
    pin. So a fork or a replan that edits a param re-keys:
    - the steps whose IR fields or choices change. A compile-time `when` that drops a step also changes its
      dependents' `depends_on` and inputs;
    - every confirmatory step, when the param reaches the pre-registration or `confirmatory_when`;
    - every step, when the edit adds or removes a pin: a `SkillRef` `when`, or the last user of a pack, table or
      image dropped.

    The memo still serves the other steps whose inputs are unchanged;
  - a `$prereg` string is the one value a step reads that its own fields do not hold. V021 confines it to
    confirmatory steps, whose keys cover the pre-registration;
  - the goal is in the seed because every step contract shows it (TRD Step runtime) and no key covers it otherwise;
  - `success_criteria` is in it so that a later prompt can show them without changing the formula.

  The cost: the goal and the success criteria reach the plan digest through `pins.seed_root`, although M1's
  `plan_payload` leaves the fields themselves out. One request still gives one digest.
- `Pins.engines_snapshot = engines_pin(request.engines)`, defined as
  `digest(snapshot.model_dump(mode="json", exclude={"resolved_at"}, exclude_defaults=True))`, so a field that a later
  engines schema adds with a default leaves every pin unchanged. The caller stores the full snapshot in the CAS. A
  fork or a replan pins its parent's stored snapshot and does not resolve it again (M3-5, M3-7). In the same way it
  keeps its parent revision's `goal` and `success_criteria`, and never takes the project's current goal (M3-5).

### 4.8 Compile codes

| Code | Meaning |
|---|---|
| C001 | a selected cookbook is unknown, failed to load (its issues are quoted), or is a draft without `allow_draft` |
| C002 | duplicate selection ids, a tier below `tier_min`, or T0 |
| C003 | a param error: unknown name, type, enum, range or null |
| C004 | a `$project.<field>` default that is present and fails the param's type |
| C005 | a `requires` entry that is unbound or ambiguous |
| C006 | a dependency on a dropped step or dropped `requires` entry, or one input name bound to two different sources |
| C007 | a recorded choice that is invalid |
| C008 | budget: a missing required field or tier entry (`tool_calls` included for agent-run steps), a missing or zero `sandbox_cpu_s` with a `sandbox.exec*` grant, a non-integral or negative result, or non-numeric arithmetic. Also any arithmetic result or budget sum outside I-JSON's range (§2.3, §4.6) |
| C009 | pre-registration: two confirmatory blocks, two lock steps, a `requires_lock` step whose cookbook has no pre-registration block, no lock step, a non-string field that is late, or a model error |
| C010 | a table or rubric outside the cookbook's packs, or two deliverables sharing a name under `critic.grounding` |
| C011 | an invalid free step |
| W001 | a deprecated cookbook was compiled (the plan gate shows the banner) |

## 5. The validator (Frozen; `validator.py`, M3-2)

```python
def engines_pin(snapshot: EnginesSnapshot) -> str: ...
def validate_plan(plan: PlanRevision, *, catalogue: Catalogue, context: PolicyContext,
                  engines: EnginesSnapshot) -> tuple[PlanViolation, ...]: ...
    # ValueError if engines_pin(engines) != plan.pins.engines_snapshot; violations sorted as in Invalid
```

Each code has at least one hermetic test.

| Code | Rule | Message (prefix) |
|---|---|---|
| V001 | acyclic, and every `depends_on` entry precedes its step in plan order | `cycle:` / `order:` |
| V002 | step ids are unique, and no step id is a dot-prefix of another (so late paths and nested facts are unambiguous) | |
| V003 | every input is bound. `run.<n>` names a plan input; `"<S>.<o>"` names a step `S` that is an ancestor and has output `o` | |
| V004 | artifact kinds are compatible (checked at link time, §4.3 stage 5) | |
| V005 | a grant at level L4 passes only when `step.agent` is in `context.l4_agents`; a pattern match is not enough. Every other grant must match a pattern of `context.agent_tools[step.agent]`. Steps without an agent hold no grants (a tool step's own `tool` is not one here) | |
| V006 | a tool step's `tool` has a level in `context.tool_levels`, and `side_effect_max` ≥ the highest level among the step's grants and its `tool`. (An authored grant with no level never reaches the IR: stage 6 reports it) | `no level for tool X` |
| V007 | an L3 grant or L3 `tool` needs `gate` with `kind="approve_l3"` and `when="before"`. An L4 grant or `tool` needs `side_effect_max == "L4"`; the runtime opens `confirm_l4` per action | |
| V008 | every `confirmatory` step needs `preregistration`, and every `requires_lock` step is confirmatory, with at most one in the plan | |
| V009 | every `CheckSpec.id` is in `catalogue.checks` | |
| V010 | every skill is a loaded pack; every output `schema_id` is in `catalogue.schema_ids`; every table key is in `catalogue.tables`, in the pack its path names; every rubric is in a loaded pack. (`requires` contracts are checked at link time, §4.3 stage 5) | |
| V011 | budgets fit (§4.6) | |
| V012 | at T1, exactly one executor step: kind `agent_task`, `knowledge`, `free`, `map` or `reduce`. Tool and gate steps are not executors. *Note (2026-11-26, the lead, wave 25b; M4b Revision 30 item 1):* V012 fails only on more than one executor, or on none while some step is not a tool step; a plan of tool steps only (`eda.data_card`) is valid, and no placeholder agent step is added | |
| V013 | a `free` step has `gate.kind == "review"` with `when == "after"`, and `side_effect_max` ≤ L2 | |
| V014 | the plan has at least one deliverable output. (A deliverable `produces` entry whose producer was dropped is reported by §4.3 stage 3) | |
| V015 | under `local_only`, every role in `step_roles(step)` has an engine on a local provider: the primary or a fallback of its `ResolvedBinding`, where locality is read from `context.provider_locality` and a model id ending in `:cloud` or `-cloud` counts as cloud. `local` means this PC (L-50), so a provider on a home-network host does not count. A binding with `grounding` also needs its grounding provider to be local | `no local engine for role X` |
| V016 | with `context.no_retention`, no role in `step_roles(step)` binds a model whose id, after stripping a `<provider>/` or `anthropic.` prefix, starts with `claude-fable-` or `claude-mythos-` | `role X binds M, which requires data retention` |
| V017 | outcome-blind: when `preregistration.outcome_blind_profile` holds, every `profiler.profile` tool step that is not the lock step or a descendant of it has `args.outcome_blind == true` | |
| V018 | late references resolve. Every `steps.` path in a `when` and every `$steps.` string in `args`, check `args` or the pre-registration names a plan step `P` (by the unique step-id prefix) that is an ancestor of the reader (of the lock step, for pre-registration values) and one of `P`'s outputs. When the reference goes past the output name, or is a `when` or pre-registration path (a fact, §6.5), that output's kind ends in `.json`. A further segment into a `method_choice.json` output must be a `MethodChoice` field | |
| V019 | a step with a grant matching `sandbox.exec*` uses image `ds-py`, which must be in `plan.pins.images`; so does a `profiler.profile` tool step, whose cell runs in a ds-py kernel (note of 2026-11-26, the lead: `eda.data_card` is the first plan with no grant to pin it; the compiler pins `ds-py` for either) | |
| V020 | under `local_only`, no grant and no tool step's own `tool` reaches beyond the PC (L-50: no cloud model and no home-network host): its first match in `context.tool_forwards_to` is not `cloud`, not `shared_vault`, and not `provider:<p>` with `context.provider_locality.get(p) != "local"`, so a provider that is not configured counts as cloud. A tool with no match passes: V020 fails open until M3-4's registry makes `forwards_to` a required field. `cloud_ok` and `redacted` ignore the table. V020 only validates; it changes no IR field, pin or digest (M3a-D46) | `tool X reaches P` |
| V021 | beside V018, for the pre-registration: every `$prereg.` string, at any depth of a step's `args` or of its checks' `args`, belongs to a confirmatory step, and its first segment after `$prereg.` names a field of M1's `Preregistration` or a key of its `locked`. At run time M3-4 reads `$prereg.<k>…` from that field, else from `locked[<k>]` | |

`step_roles(step)` is the union of:
- `agents[step.agent]`;
- `tools[step.tool]`, and `tools[g.name]` for every grant `g`;
- `kinds[step.kind]`;
- `critic_spec` when `step.critic` is set;
- `critic_grounding` for `critic.grounding`.

A role missing from the snapshot is V015 under `local_only` and is ignored otherwise.

*Note (2026-11-26, the lead), F6 of the owner's session.* A `local_only` data card run failed at `intake.t0` with "V015:
no local engine for role data.profile_summary": `step_roles` gives `profiler.profile` that role, which the profiler
service never calls (the data card makes no model call, M4b Revision 30 item 1). V015 now skips, under `local_only`, the one
(tool, role) pair of `validator.V015_EXEMPT`: `data.profile_summary` of a step whose own tool is `profiler.profile`. Its
failure policy is skip_item (the raw profile is shown), and the facade refuses every cloud engine under `local_only`
(M3-4), so no cloud call can follow. Every other role is checked as before, a skippable one included: a `knowledge.ask`
tool step whose `knowledge.digest` has no local engine is still V015 (each digest would be skipped at run time and the
step fail late), as is `data.profile_summary` brought by an agent, a grant or a critic. The `step_roles` table, policy.v1.json and the compile goldens
are unchanged. No banner is added: the card has no AI summary under any policy, so nothing degrades.

Not enforced (M3a-D23):
- COOKBOOKS §9.6's "every output consumed or a deliverable": the exemplars' figures are by-products;
- `column_ref` existence, which needs column names the plan does not carry. The step runtime checks it.

## 6. Scheduling (Frozen; `engine/state.py`, `actions.py`, `schedule.py`, M3-3)

### 6.1 `RunState` (`state.py`; M3a-D25, M3a-D26)

```python
AttemptStatus = Literal["running", "waiting_gate", "succeeded", "degraded", "failed", "skipped", "cancelled"]
Failure = Literal["transient", "acceptance_failed", "timeout", "oom",      # RetryPolicy.on members
                  "budget", "error",                                       # never retried: straight to on_exhausted
                  "drained", "superseded", "cancelled", "rejected"]        # cancellations; never counted
                  # "rejected": a gate-kind step's own ask was rejected, or expired with reject (§6.3)

class OutputRef(Frozen):
    name: str                          # NAME
    sha256: str                        # SHA256

class Attempt(Frozen):
    revision: int                      # >= 1
    attempt: int                       # >= 1; unique per (run, step) across revisions (ADR-0011)
    status: AttemptStatus
    step_key: str                      # SHA256
    resource: ResourceClass
    outputs: tuple[OutputRef, ...] = ()   # sorted by name, unique; only for succeeded and degraded
    failure: Failure | None = None     # set exactly for failed and cancelled
    degradation: str | None = None     # set exactly for degraded (a NAME)

class StepState(Frozen):
    step_id: str                       # STEP_ID; may name a step absent from the current revision
    attempts: tuple[Attempt, ...]      # >= 1; sorted by attempt; numbers unique; at most one live (running|waiting_gate)

class MemoEntry(Frozen):
    step_key: str
    source_ref: str                    # substrate_ref of the succeeded attempt (this run or a fork ancestor)
    outputs: tuple[OutputRef, ...]

class Fact(Frozen):
    step_id: str
    output: str
    value: Json                        # the artifact's JSON body; the loader checked its sha256

class QuestionState(Frozen):
    question_id: str                   # ^q_[0-9A-HJKMNP-TV-Z]{26}$, from question_id()
    status: Literal["open", "answered", "defaulted", "cancelled"]
    option: Literal["retry", "skip", "abort"] | None = None   # set for answered and defaulted

class RunState(Frozen):
    run_id: str                        # RUN_ID
    revision: int                      # the approved revision schedule() runs
    now: AwareDatetime                 # database clock
    draining: bool = False
    replan_pending: bool = False       # a RequestReplan was applied for this revision
    steps: tuple[StepState, ...] = ()  # sorted by step_id, unique; steps with no attempt are absent
    gates: tuple[GateState, ...] = ()  # the run's gates, any revision; schedule() reads only the ids it derives
                                       # (§6.4); sorted by gate_id
    questions: tuple[QuestionState, ...] = ()   # AskOwner questions; sorted by question_id
    budget_left: dict[str, float]      # llm_usd, tool_calls, sandbox_seconds required; finite
    memo: tuple[MemoEntry, ...] = ()   # sorted by step_key, unique
    facts: tuple[Fact, ...] = ()       # sorted by (step_id, output), unique
    attached: tuple[str, ...] = ()     # substrate refs this driver runs a task for; sorted, unique
    locked: Preregistration | None = None   # the run's first locked block with no $steps. string (§6.5)
```

The model validators check formats, sort order and uniqueness, and at most one live attempt per step across
revisions (the `step_one_live` index). There is no `running_by_resource`: it derives from the live attempts.

The memo holds only `succeeded` attempts (M3a-D25, L-35):
- every succeeded attempt of this run, of any revision;
- the succeeded attempts of the run's `fork_of` ancestors, except those of `fork_of.at_step` and its descendants in the
  revision being scheduled. When that revision has no step `fork_of.at_step`, none are excluded. This run's own
  attempts are never excluded, so a replan inside a fork still carries over.

When several attempts share a `step_key`, the nearest run wins: this run, then its parent, and so on. Within one run,
the first succeeded attempt wins, as `finish_attempt` keeps the first entry. This is the bake-off's c9 rule. M3-7
builds the memo that way, so unrelated runs never share results (TRD "Rerun: fresh samples").

### 6.2 Actions (`actions.py`; M3a-D28)

Every action is `Frozen` with a `kind` discriminator.

```python
class StartStep(Frozen):
    kind: Literal["start_step"] = "start_step"
    step_id: str; revision: int; attempt: int; resource: ResourceClass
    step_key: str                      # canonical.step_key(plan=, step_id=, inputs=, image=)
    inputs: tuple[tuple[str, str], ...]   # (input name, sha256) the key covers, sorted by name; () when resume
    image: str | None                  # IMAGE_DIGEST (step_image); None when resume
    resume: bool = False               # re-attach a task to an existing live attempt of any revision; no new row.
                                       # revision, attempt, resource and step_key are the attempt's own
    fresh_context: bool = True
    larger_profile: bool = False       # an "oom" retry with larger_profile_on_oom

class CancelAttempt(Frozen):
    kind: Literal["cancel_attempt"] = "cancel_attempt"
    step_id: str; revision: int; attempt: int
    reason: Literal["superseded", "drained", "run_failed"]

class OpenGate(Frozen):
    kind: Literal["open_gate"] = "open_gate"
    gate_id: str                       # gate_id(run_id, slot)
    gate_kind: GateKind                # the GateSpec kind, or "report"
    step_id: str | None                # None for the report gate
    revision: int
    attempt: int | None                # after-gates only
    when: Literal["before", "after", "run"]
    default_action: Literal["approve", "reject"]
    timeout_s: int | None              # None: never expires
    prompt: str

class ExpireGate(Frozen):
    kind: Literal["expire_gate"] = "expire_gate"
    gate_id: str
    action: Literal["approve", "reject"]

class MarkSucceeded(Frozen):          # memo carry-over: a replan or a fork reuse
    kind: Literal["mark_succeeded"] = "mark_succeeded"
    step_id: str; revision: int; attempt: int; resource: ResourceClass
    step_key: str
    source_ref: str
    outputs: tuple[OutputRef, ...]

class MarkSkipped(Frozen):
    kind: Literal["mark_skipped"] = "mark_skipped"
    step_id: str; revision: int; attempt: int; resource: ResourceClass
    step_key: str                      # skip_key(run_id, revision, step_id)
    reason: str                        # "when_false" | "upstream_skipped:<step>" | "exhausted:<failure>" | "owner:skip"
    # MarkSucceeded, MarkSkipped and MarkDegraded always carry attempt=next(S): each is a new row

class MarkDegraded(Frozen):
    kind: Literal["mark_degraded"] = "mark_degraded"
    step_id: str; revision: int; attempt: int; resource: ResourceClass
    step_key: str
    failed_attempt: int | None         # None when the step never started (budget)
    degradation: str                   # NAME from on_exhausted "degrade:<name>"

class ReplanFailure(Frozen):
    step_id: str; attempt: int; failure: Failure   # attempt: the failed one, or next(S) for a budget left-out

class RequestReplan(Frozen):
    kind: Literal["request_replan"] = "request_replan"
    revision: int
    failures: tuple[ReplanFailure, ...]   # >= 1, sorted by (plan order, attempt)

class AskOwner(Frozen):
    kind: Literal["ask_owner"] = "ask_owner"
    question_id: str                   # question_id(run_id, slot)
    step_id: str; revision: int; attempt: int   # the failed attempt, or next(S) for a budget left-out
    failure: Failure
    prompt: str                        # f"Step {step_id} failed ({failure}). Retry, skip or abort?"
    options: tuple[Literal["retry", "skip", "abort"], ...] = ("retry", "skip", "abort")
    default: Literal["abort"] = "abort"

class LockPreregistration(Frozen):
    kind: Literal["lock_preregistration"] = "lock_preregistration"
    revision: int
    step_id: str                       # the lock step

class ReadyStep(Frozen):              # ready but held back by capacity or budget: the source of step.ready
    kind: Literal["ready_step"] = "ready_step"
    step_id: str; revision: int; attempt: int

class CompleteRun(Frozen):
    kind: Literal["complete_run"] = "complete_run"
    revision: int
    status: Literal["completed", "cancelled"]
    resumable: bool = False
    reason: str

class FailRun(Frozen):
    kind: Literal["fail_run"] = "fail_run"
    revision: int
    reason: str                        # "abort:<S>:<failure>" | "owner_abort:<S>" | "missing_output:<D>.<o>" |
                                       # "lock_failed:<S>:<detail>" | "lock_deviation:<S>" | "no_capacity:<class>" |
                                       # "stalled:<steps>"
    step_id: str | None = None

Action = Annotated[StartStep | CancelAttempt | OpenGate | ExpireGate | MarkSucceeded | MarkSkipped | MarkDegraded
                   | RequestReplan | AskOwner | LockPreregistration | ReadyStep | CompleteRun | FailRun,
                   Field(discriminator="kind")]
```

`action.v1.json` is `TypeAdapter(Action).json_schema()`. M3b names its step-runtime protocol types `Act`, `Submit`
and `TurnAction`, never `Action` (TRD Step runtime).

### 6.3 `schedule()` rules (`schedule.py`)

```python
def schedule(plan: PlanRevision, state: RunState, capacity: Capacity = DEFAULT_CAPACITY) -> tuple[Action, ...]: ...
    # ValueError if state.run_id != plan.run_id or state.revision != plan.revision
```

**Terms.** For a plan step `S` in the current revision `R = plan.revision`:
- `base` is `plan.parent_revision` when `plan.reason` is `"preregistration locked"`, else `R`. A lock changes only
  confirmatory steps' keys (M1 §2.5), so a lock revision continues its parent;
- `cur(S)` is `S`'s attempts with revision `R` or `base`. A confirmatory step has at most skipped rows in `base`,
  because its key is unknown there (below), so only its skips carry over. `latest(S)` is the one with the highest
  number;
- `old(S)` is `S`'s live attempt of a revision below `R` that is not in `cur(S)`, if there is one;
- `next(S)` is `1 + max(attempt)` over all revisions, or 1;
- `live` means status `running` or `waiting_gate`;
- `key(S)` is the step key `R` gives `S`, `canonical.step_key(plan=plan, step_id=S, inputs={name: sha256},
  image=step_image(plan, S))`. It is known once every dependency of `S` is satisfied and, for a confirmatory `S`,
  once `plan.preregistration` holds no `$steps.` string.

`S` is in the first of these states that holds:

| State | When |
|---|---|
| **live** | `latest(S)` is live, or `old(S)` exists |
| **rejected** | `S`'s before- or after-gate is rejected; or `latest(S)` is `cancelled` with failure `rejected`; or `cur(S)` is empty and `S`'s newest attempt, of an older revision, is `cancelled` with failure `rejected` and has the step key `key(S)`; or a dependency of `S` is rejected and `latest(S)` is not `skipped` |
| **done** | `latest(S)` is `succeeded` or `degraded`, and `S` has no after-gate or its after-gate is approved. Its outputs are `latest(S).outputs` |
| **gated** | `latest(S)` is `succeeded` or `degraded`, and its after-gate is absent or open |
| **skipped** | `latest(S)` is `skipped` |
| **failed** | `latest(S)` is `failed` and not retryable (below) |
| **pending** | anything else: no attempt in `R`, a `cancelled` `latest(S)`, or a retryable failure |

A step skipped before one of its dependencies is rejected stays skipped (M3a-D45). Every skip is decided by steps
that are done or skipped, so the steps that a skipped step lets start never depend on the rejected step, and a gate
changes nothing outside its branch (§6.6).

**Dependencies.** A dependency `D` of `S` is satisfied when `D` is done, or when `D` is skipped, is not a
`requires_lock` step, and every input of `S` from `D` is optional (or `S` has none). A skipped `D` that feeds a
non-optional input skips `S` too, and so does a skipped `requires_lock` step that `S` depends on directly or
transitively: every such `S` is confirmatory (§4.5), and under a pre-registration with a `$steps.` string its `key(S)`
never becomes known without the lock.

**Inputs.**
- `run.<n>` takes `plan.inputs[n].sha256`.
- `"<D>.<o>"` takes `D`'s output `o`.
- An optional input whose source is skipped or lacks the output is left out.
- A done source that lacks a non-optional output is the run failure `missing_output:<D>.<o>`. It is found only by
  item 3 and by item 5's memo rule, when the reading step's turn reaches it. Until then the state table treats that
  step's key as unknown.

**Retry.** A failed `latest(S)` is retryable when all of these hold:
- its failure is in `S.retry.on`;
- the failed attempts in `cur(S)` number fewer than `S.retry.max_attempts`;
- the failure is not `budget` or `error`.

A failed `latest(S)` whose owner question (below) has the option `retry` is retryable too. Cancelled attempts never
count.

**Scheduler gates** are the before-gate, the after-gate and the report gate. Their slots, for `gate_id(run_id, slot)`:
- before-gate: `f"{S}:{key(S)}:before:{kind}"`;
- after-gate: `f"{S}:{latest(S).step_key}:after:{kind}"`;
- report gate: `f"{base}:_run:report"`.

A step's decision therefore carries over to a new revision exactly when its step key does. A gate counts as
**approved** when its status is `approved`, or `expired` with action approve, and as **rejected** when it is
`rejected`, `cancelled`, or `expired` with action reject. Scheduler gates take approve or reject only: M3-6 answers an
edit on one with a conflict error, and `schedule()` raises `ValueError` when a gate it derives is `edited`.

**Gate-kind steps.** A `kind: gate` step runs as an attempt that waits on its own ask. The applier creates the attempt
`waiting_gate`, and M3-6 opens the ask with an id that `schedule()` does not derive, which M3b's contract fixes
(M3a-D48); `schedule()` ignores it. An answer, or an expiry with
approve or choose_default, ends the attempt `succeeded`. A rejection, or an expiry with reject, ends it `cancelled`
with failure `rejected`, so `S` is rejected.

**Run failure.** When item 3, 5 or 6 (a budget left-out) finds a run failure (`missing_output`, an on_exhausted `abort`, the owner's
`abort`, `lock_failed` or `lock_deviation`), the call emits only `CancelAttempt(reason="run_failed")` for every live
attempt and then one `FailRun` for the first such failure in plan order, with `step_id` set to its step. Only draining
(item 1) comes before it. A plan whose `preregistration` holds no `$steps.` string, while `state.locked` is set and
differs from it, is the run failure `lock_deviation:<its requires_lock step, or "plan" when it has none>` at once:
after item 1 and before items 2-8, as the call's only failure.

**Order of evaluation.** One call evaluates, without mutating anything:

1. **Draining** (M3a-D29). When `state.draining` holds, `schedule` emits only these, in order:
   - `CancelAttempt(reason="drained")` for each `waiting_gate` attempt, gate-kind steps' included;
   - a resume `StartStep` for each `running` attempt not in `attached`;
   - once no attempt is live, `CompleteRun(status="cancelled", resumable=True, reason="drained")`.
2. **Gate expiry.** Each scheduler gate that this call derives (items 5 and 7), that is open and whose
   `deadline_at ≤ now`, gets `ExpireGate(gate_id, action=<its default>)`. The rest of the call treats it as open.
3. **Old live attempts**, of a step absent from the plan, or `old(S)`:
   - a step absent from the plan gets `CancelAttempt(reason="superseded")`;
   - once `key(S)` is known, the attempt is kept when its `step_key` equals `key(S)`, and gets
     `CancelAttempt(reason="superseded")` when it differs;
   - it also gets `CancelAttempt(reason="superseded")` as soon as a dependency of `S` in `R` is rejected, or a
     skipped step skips `S` (Dependencies);
   - otherwise it is kept. A kept attempt that succeeds reaches `R` through the memo, and one cancelled with failure
     `rejected` makes `S` rejected (the state table). One that fails or is otherwise cancelled leaves `S` pending in
     `R`.

   The third bullet is checked before the second. An attempt that it supersedes has its key read by no rule, so item 3
   never finds `missing_output` for it.
4. **Resume.** Every live attempt, of any revision, that this call does not cancel and whose `substrate_ref` is not in
   `attached` gets `StartStep(resume=True, …)` with its own revision, attempt, resource and `step_key`, `inputs=()`
   and `image=None`.
5. **Each step, in plan order**, by its state:
   - **pending**: the late `when`, the cascade skip, the lock step, the memo, the before-gate and the candidate rule,
     in that order. The first rule that acts or waits ends the step's turn;
   - **failed**: the terminal-failure rule;
   - **gated**: the after-gate rule;
   - **live**, **done**, **skipped** and **rejected**: nothing.

   Each rule is described below.
6. **Start.** Sort the candidates by:
   - remaining critical-path length, descending: the longest sum, in integer milliseconds, of `round(eta_prior.p50_s
     × 1000)` (0 without a prior) from `S` to a sink;
   - then plan order, then id.

   For each candidate in that order, take it if all of these hold, counting `S` itself; otherwise leave it out and go
   on to the next:
   - for a non-gate step, the running non-gate attempts of `S.resource` (any revision), plus the non-gate candidates
     of `S.resource` taken in this call, are at most `capacity.per_class[S.resource]`;
   - for a non-gate step, the running non-gate attempts in all classes, plus the non-gate candidates taken in this
     call, are at most `capacity.max_parallel_steps`;
   - in every kind in which `S`'s own estimate `{llm_usd: usd, tool_calls: tool_calls, sandbox_seconds:
     sandbox_cpu_s}` is above 0, the cumulative estimate of the candidates taken in this call is at most `budget_left`
     of that kind, because M1 §7.3's `reserve` checks only such kinds (M3a-D44). Sums are in `Decimal(repr(x))`. A
     gate step's estimate is 0, and a candidate whose estimate is 0 in every kind always fits, even when
     `budget_left` is below 0. A candidate whose budget question has the option `retry` is exempt from this
     condition; its estimate still counts in the cumulative estimate of the candidates taken after it.

   Each taken candidate gets `StartStep(attempt=next(S), …)`. A start is a **retry** when the newest attempt in
   `cur(S)` that is not `cancelled` with failure `drained` is `failed`, so a drain between two attempts changes
   nothing (M3a-D29). A retry also gets `fresh_context=S.retry.fresh_context`, and a retry whose failure is `oom` gets
   `larger_profile=S.retry.larger_profile_on_oom`. Capacity counts only `running` attempts of
   non-gate steps; gate steps and `waiting_gate` attempts hold none (M3a-D31).

   A candidate left out by capacity or budget gets `ReadyStep(attempt=next(S))`. When no `running` attempt of a
   non-gate step exists and item 6 takes no non-gate candidate, each candidate left out by budget gets the
   terminal-failure rule instead, as a **budget left-out**. A gate step holds no capacity or budget, so taking one
   frees nothing for a candidate left out by budget. This depends only on item 6's own choices, never on the call's
   final output, which a run failure can empty.
7. **Report gate** (M3a-D13). When the plan has `critic.grounding`, that step is done or skipped, and the report gate
   is absent from `state.gates`: emit `OpenGate(gate_id(run, f"{base}:_run:report"), gate_kind="report", step_id=None,
   revision=R, attempt=None, when="run", default_action="approve", timeout_s=None, prompt="Approve the report")`. It
   never expires in M3a, because auto-approval needs the grounding verdict, which M5 freezes (§12).
8. **Terminal** (M3a-D30). This applies only when this call produced only `ReadyStep` actions or none, and no attempt
   is live. The first case that holds decides:
   - every plan step is done or skipped, and the report gate, when the plan has one, is approved:
     `CompleteRun(status="completed", reason="done")`;
   - nothing is waiting, and some step or the report gate is rejected: `CompleteRun(status="cancelled",
     resumable=False, reason="rejected:<the first rejected step in plan order, or report>")`. This is bake-off c7.
     "Waiting" means an open scheduler gate this call derives, an open question whose slot this call derives (an
     `ask_owner` slot of the terminal-failure rule), `replan_pending`, or a fact hold;
   - nothing is waiting, and candidates were left out only by capacity:
     `FailRun(reason="no_capacity:<class>")`;
   - nothing is waiting: `FailRun(reason="stalled:<steps that cannot progress>")`;
   - otherwise the result is `()`, which means wait.

**The per-step rules of item 5.**
- **Late `when`.** For a step with a late `when`, wait while a step named by its `steps.` paths is neither done nor
  skipped. Then build the context. A done step that has the named output contributes its fact; if that fact is not in
  `state.facts`, it is a **fact hold**: wait. A done step without that output (optional and not produced, or degraded
  without it) and a skipped step contribute missing paths, for which M1 §2.6 makes comparisons and `exists` false. The
  context is `ctx = {"params": plan.params.get(S.origin.cookbook, {}) if S.origin else {}, "steps": <the facts nested
  by step-id segments, then output>, "inputs": {n: {"kind": k, "sha256": s}}}`. If `conditions.evaluate(S.when, ctx)`
  is false, emit `MarkSkipped(reason="when_false")`; if it is true, go on to the next rule.
- **Cascade skip.** A skipped step `D` that skips `S` (Dependencies) gives
  `MarkSkipped(reason="upstream_skipped:<D>")`, naming the first such `D` in plan order.
- **Lock step.** This applies when `S.requires_lock` holds, `plan.reason` is not `"preregistration locked"`, and some
  string in `plan.preregistration` fully matches a `$steps.` reference. Wait while `replan_pending` holds, or while
  the terminal-failure rule gives a `RequestReplan` in this call (for a failed step in item 5, or a budget left-out in
  item 6), even when a run failure then empties the call's output, so that revisions are made one at a time. Wait,
  too, until every dependency of `S` is satisfied
  and every step that a reference names is done or skipped: a dependency can be skipped before its own dependencies
  finish, so a satisfied `S` does not imply a finished producer. Then, while a reference names a done producer that
  has that output and its fact is not in `state.facts`, it is a **fact hold**: wait. A skipped producer, or a done
  one without that output, is not waited for, and a fact of it left by an earlier attempt is not used: `lock_revision`
  raises `KeyError` for it. Then compute `L = lock_revision(plan, F, revision=R + 1)`, where `F` holds the facts of
  the named outputs that their done producers have:
  - a `KeyError` (an output that its done producer lacks, or a missing path) or a `ValidationError` is the run
    failure `lock_failed:<S>:<the path or field>`;
  - when `state.locked` is None or equals `L.preregistration`, emit `LockPreregistration(R, S)`;
  - otherwise it is the run failure `lock_deviation:<S>`, until M3-6 adds a deviation gate for it (§12).

  `S` is not started in revision `R`. The applier applies `L` as the next revision, which continues its parent
  (`base`, Terms).
- **Memo.** Once `key(S)` is known, a key found in `state.memo` gives `MarkSucceeded(step_key, source_ref, outputs)`.
  A memo hit uses no capacity or budget, and it passes the before-gate, since nothing is executed.
- **Before-gate**, once `key(S)` is known:
  - absent from the state: `OpenGate(…, step_id=S, revision=R, attempt=None, when="before",
    default_action=S.gate.default, timeout_s=S.gate.timeout_s, prompt=S.gate.prompt)`;
  - open: wait;
  - approved: go on.

  A rejected before-gate never reaches this rule: it makes `S` rejected (the state table).
- **Candidate.** A step that reaches this rule with `key(S)` known is a start candidate.
- **After-gate**, for a gated step: when absent from the state, `OpenGate(…, step_id=S, revision=R,
  attempt=latest(S).attempt, when="after", default_action=S.gate.default, timeout_s=S.gate.timeout_s,
  prompt=S.gate.prompt)`; when open, wait. An approved after-gate makes `S` done and a rejected one makes it rejected,
  so neither reaches this rule.
- **Terminal failure.** For a failed step, `failure = latest(S).failure` and `a = latest(S).attempt`. For a budget
  left-out, `failure = "budget"` and `a = next(S)`. Then by `S.on_exhausted`:
  - `replan`: `RequestReplan` once, collecting every such failure of this call as `ReplanFailure(S, a, failure)`,
    unless `replan_pending`;
  - `skip`: `MarkSkipped(reason="exhausted:<failure>")`;
  - `degrade:<n>`: `MarkDegraded(failed_attempt=a, degradation=n)`, with `failed_attempt=None` for a budget left-out;
  - `ask_owner`: `AskOwner(question_id(run, slot), attempt=a)` unless that question exists, with
    `slot = f"{base}:{S}:{a}:ask_owner"`, or `f"{base}:{S}:{a}:budget:ask_owner"` for a budget left-out. An open question
    waits. The answer, or the default on expiry, decides: `retry` makes `S` retryable (a failed step) or exempt from
    the budget fit (a budget left-out); `skip` gives `MarkSkipped(reason="owner:skip")`; and `abort` is the run
    failure `owner_abort:<S>`;
  - `abort`: the run failure `abort:<S>:<failure>`.

  `MarkSucceeded`, `MarkSkipped` and `MarkDegraded` always carry `attempt=next(S)`, as a new row.

**Output order.** The actions come out grouped in this order:
1. `ExpireGate`
2. `CancelAttempt`
3. `MarkSkipped`
4. `MarkSucceeded`
5. `MarkDegraded`
6. `AskOwner`
7. `RequestReplan`
8. `OpenGate`
9. `LockPreregistration`
10. resume `StartStep`
11. `StartStep`
12. `ReadyStep`
13. `CompleteRun` or `FailRun`

Within a group, actions sort by (plan order, step id, attempt, gate_id). Steps absent from the plan sort after plan
steps, by id. An action with no step (the report gate's `OpenGate` and `ExpireGate`, `RequestReplan`, and the
terminal actions) sorts after every step action of its group, by gate_id. An `ExpireGate` takes its step from its
`GateState.step_id`. Nothing iterates a set or dict in output order.

**Reasons.** `upstream_skipped:<D>` names the first such `D` in plan order. `no_capacity:` lists the left-out
candidates' classes, sorted and joined by `,`. `stalled:` lists the plan steps that are neither done, skipped nor
rejected, in plan order, joined by `,`. A `missing_output` failure is ordered and named (`step_id`) by the reading
step. `lock_failed`'s detail is the `$steps.` string as written, or the first `ValidationError` entry's `loc` joined
by `.`.

**Map and reduce** (M3a-D33). Each runs as one attempt; the runtime loops over items. The scheduler does not fan out.

### 6.4 Helpers (`state.py`; M3a-D27)

```python
CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
def _ulid_shaped(text: str) -> str: ...
    # n = int.from_bytes(sha256(text.encode("ascii")).digest()[:16], "big"); 26 symbols, most significant first:
    # "".join(CROCKFORD[(n >> (5 * i)) & 31] for i in reversed(range(26)))   -> first symbol 0-7, a valid ULID shape
def gate_id(run_id: str, slot: str) -> str: ...          # "gate_" + _ulid_shaped(f"{run_id}|{slot}")  (M1 GATE_ID)
def question_id(run_id: str, slot: str) -> str: ...      # "q_" + _ulid_shaped(f"{run_id}|{slot}")     (core.questions.id)
def skip_key(run_id: str, revision: int, step_id: str) -> str: ...
    # digest({"run_id": run_id, "revision": revision, "step_id": step_id, "status": "skipped"})
def step_image(plan: PlanRevision, step: Step) -> str | None: ...
    # dict(plan.pins.images).get("ds-py") if any grant matches "sandbox.exec*" else None (V019 makes it present)
def late_bound_reads(plan: PlanRevision) -> tuple[tuple[str, str], ...]: ...
    # (step id, output) pairs whose JSON the facts must carry: every steps. path of a Step.when and every $steps.
    # string in plan.preregistration; sorted
def lock_revision(plan: PlanRevision, facts: Sequence[Fact], *, revision: int) -> PlanRevision: ...
    # a copy with every whole "$steps.<…>" string of the pre-registration replaced by the fact value at that path,
    # revision=revision, parent_revision=plan.revision, reason="preregistration locked"; KeyError naming the path
    # when a fact is missing; M1's model validators run (holdout_fingerprint's SHA256 check among them).
    # Pure: schedule() calls it too, to turn a failed lock into the run failure lock_failed (§6.3)
def apply_action(plan: PlanRevision, state: RunState, action: Action) -> RunState: ...
    # the reference bookkeeping (tests, M8's simulation): StartStep adds a running attempt, or a waiting_gate one
    # for a gate-kind step (resume: no change); CancelAttempt sets cancelled with failure drained, superseded or
    # (for run_failed) cancelled; OpenGate adds an open GateState with deadline now + timeout_s; ExpireGate sets
    # expired with the default decision, decided_by "timeout"; MarkSucceeded / MarkSkipped / MarkDegraded add the
    # row, a degraded row with one OutputRef(o, digest({"degradation": n, "step_id": S, "output": o})) per
    # non-optional output o of S (the real applier records the degradation's own outputs) and, for each such o that
    # late_bound_reads(plan) lists, Fact(S, o, {"degradation": n, "step_id": S, "output": o}), replacing any fact of
    # that (S, o), whose digest is that OutputRef's sha256; AskOwner adds an open
    # question; RequestReplan sets replan_pending; LockPreregistration sets locked (when None) and revision to R + 1,
    # and the caller then schedules lock_revision(plan, state.facts, revision=R + 1); ReadyStep and the terminal
    # actions change nothing. Every GateDecision that apply_action or a test builds has
    # payload_sha256 = digest({"gate_id": gate_id}); the real applier uses the row's payload_sha256
def finish_attempt(state: RunState, step_id: str, attempt: int, *, status: AttemptStatus,
                   outputs: Sequence[OutputRef] = (), failure: Failure | None = None,
                   degradation: str | None = None, facts: Mapping[str, Json] = {}) -> RunState: ...
    # a test and simulation helper; adds Fact(step_id, o, value) for each entry of facts, replacing any fact of that
    # (step_id, o), and, for status succeeded,
    # MemoEntry(step_key, substrate_ref(run_id, revision, step_id, attempt), outputs) unless state.memo holds that
    # step_key from this run (an ancestor's entry is replaced: the nearest run wins, §6.1), as M3-7 builds the memo
    # from succeeded attempts (§6.5). apply_action's MarkSucceeded adds no fact,
    # so a test that brings back, through the memo, an attempt whose fact a later attempt replaced sets that fact
    # again (M3-7 reads it from the bytes)
```

Scheduler gate ids and question ids are hashes of their slot (§6.3). ULIDs are not used, so the applier can insert
them with `ON CONFLICT DO NOTHING`. Gates opened inside a step at run time (`approve_l2`, `confirm_l4`, `deviation`,
`method_choice`, and a gate-kind step's own ask) have an id that `schedule()` does not derive, which M3b's contract
fixes (M3a-D48), and `schedule()` ignores any gate id it did not derive. M2a §5.5 says the same (M2a-D32).

### 6.5 For M3-7: building the state and applying actions

| `RunState` field | Source |
|---|---|
| `run_id`, `revision` | `core.runs`: the approved revision |
| `now` | `SELECT now()` |
| `draining` | `core.runs.drain_requested` |
| `replan_pending` | the applier's record that it applied a `RequestReplan` for this revision |
| `steps` | `core.step_attempts`, every revision. `failure` comes from `error->>'failure'`. M3-7 writes `error = {"failure": <Failure>, "message": …}` for every failure that is not a cancellation, and M2-4's `cancel_step` writes it for a cancellation, from the reason its caller passes (M3a-D47, §12) |
| `gates` | every `core.gates` row of the run; `schedule()` reads only the ids it derives (§6.4) |
| `questions` | `core.questions` rows with `question_id()` ids |
| `budget_left` | `PgLedger` run-scope remaining for `llm_usd`, `tool_calls` and `sandbox_seconds` |
| `memo` | §6.1's rule: every succeeded attempt of this run, of any revision, and those of its `fork_of` ancestors except their attempts of `fork_of.at_step` and its descendants in the revision being scheduled (none excluded when that revision has no step `fork_of.at_step`), recomputed for every revision. One entry per `step_key`: the nearest run first, then the first succeeded attempt within a run |
| `facts` | `late_bound_reads(plan)` of each done step's `latest(S)` (§6.3) that has that output, from the artifact's bytes, with the sha256 checked: one fact per (step, output) |
| `attached` | the driver's live tasks |
| `locked` | the `preregistration` of the run's first revision that has `plan_revisions.locked_at` set and holds no `$steps.` string, else None |

| Action | Applier (M3-7, with M3-6 for gates and questions) | Event | Idempotent on |
|---|---|---|---|
| `StartStep` | `start_step(run_id, revision, step_id, attempt, resource, step_key)`, then launch the task with its inputs, image and profile. For a gate-kind step's attempt the applier passes `status="waiting_gate"` (M1-D35), and the attempt takes no substrate slot. An attempt holds its resource-class slot only while it is `running`: it releases the slot on entering `waiting_gate` and re-acquires it when it resumes (ADR-0001 item 9, amended in `0fd87d6`). Every slot acquisition, a resume and a return from `waiting_gate` included, also waits until the run's slot holders of that class are fewer than `Capacity.per_class` of it, and all its slot holders fewer than `max_parallel_steps`. The run's single driver counts them in memory, with no await between the check and the increment, and the wait emits `step.queued` (M3a-D31). `start_step` raises `RunNotStartable` and inserts nothing when the run's status is outside `STARTABLE` or a drain is requested (M1 §9.4 step 3). M3-7 then drops the action and re-reads the run. A draining run is rescheduled at once: draining comes from `drain_requested`, `schedule()` then emits only drain actions, and a resume never raises (M1 §9.4 step 2). For any other status, M3-7 applies no `StartStep` until a wake (a NOTIFY for the run, or one of its tasks ending), because `schedule()` cannot see the run status (M3a-D47). `resume=True` re-launches the task with the image `step_image` gives for the attempt's own revision (its `plan_revisions` row) and with its inputs rebuilt as §6.3 builds them for that revision: each `run.<n>` from that row's `inputs`, each `"<D>.<o>"` from D's outputs. M3-7 checks that `step_key` over them equals the attempt's `step_key`; a mismatch raises | `step.started`, plus `step.retry` when the start is a retry (§6.3 item 6) | the attempt's primary key |
| `CancelAttempt` | `cancel_step(ref, reason)`, at the next call boundary. The attempt's own open gates (its in-step gates, and a gate-kind step's ask), whose ids `schedule()` does not derive and M3b's contract fixes (M3a-D48), are cancelled with it. Scheduler gates and `AskOwner` questions are not touched (M3a-D29) | `step.cancelled` | attempt status |
| `OpenGate` | `INSERT core.gates (id = gate_id, run_id, kind, revision, step_id, payload, payload_sha256 = digest(payload), default_action, deadline_at = now() + timeout_s or NULL) ON CONFLICT (id) DO NOTHING`, plus the card | `gate.opened` | gate id |
| `ExpireGate` | under the row lock, if the gate is still open and `deadline_at <= now()`: the default decision with `decided_by="timeout"` | `gate.expired`, `gate.decided` | gate status |
| `MarkSucceeded` | a succeeded row with the memo's outputs, its aliases registered in this run | `step.completed` (and `artifact.registered`) | primary key |
| `MarkSkipped` | a skipped row | `step.skipped` | primary key |
| `MarkDegraded` | run the named degradation (M3b's registry), then a degraded row with its outputs | `step.degraded` | primary key |
| `RequestReplan` | the lifecycle's replan (`plan.repair`, `plan_repairs`); set `replan_pending`. A proposal the owner rejects ends the run `cancelled` (resumable false, reason `replan_rejected:<first step of the request>`), and a repair that fails ends it `failed` (reason `replan_failed:<first step>`). Either way the applier first calls `cancel_step(ref, "run_failed")` for every live attempt of the run (M3a-D30), then cancels the run's open gates and questions | later `plan.revision_proposed` | `(run, revision)` |
| `AskOwner` | `INSERT core.questions (id, batch_id, run_id, step_id, question = prompt, options = [{"id": o, "label": o} …], default_option = 'abort', deadline_at = now() + questions.timeout_s) ON CONFLICT (id) DO NOTHING`; M3-6 chooses `batch_id` | `question.asked` | question id |
| `LockPreregistration` | apply `lock_revision()` as the next approved revision, with `plan_revisions.locked_at` set and no new plan gate (M3a-D16) | `plan.revision_proposed`, `plan.revision_applied`, `plan.locked` | `(run, revision)` |
| `ReadyStep` | append the event once | `step.ready` | `(run, revision, step, attempt)` |
| `CompleteRun` / `FailRun` | set the run's status, conditional on the revision. Except after `CompleteRun(resumable=True)` (a drain, which `/continue` resumes), cancel the run's open gates and questions | `run.completed`, `run.cancelled` or `run.failed` | run status |

**Run status** (M3a-D47). No open gate, question or replan proposal sets the run's status: the run keeps its status
while they wait, and their decisions end it only through `CompleteRun`, `FailRun` and the `RequestReplan` applier.
`awaiting_gate` belongs to the plan lifecycle before the first approved revision (M3b).

### 6.6 Invariants (M3-3's acceptance)

These are property-tested with Hypothesis over random DAGs, given as hand-built `PlanRevision`s, random completion
orders, random gate decisions and random capacities. The test applies `apply_action` and `finish_attempt`.
- **Determinism.** Equal inputs give equal outputs. The golden file `contracts/golden/schedule.v1.json` is checked in
  subprocesses with two different `PYTHONHASHSEED` values.
- **No early starts.** No `StartStep` that is not a resume names a step before its dependencies in `R` are satisfied.
- **At most one live attempt** per step, across revisions.
- **Capacity.** No `StartStep` that is not a resume takes a class, or the run, above capacity, counted as in §6.3
  item 6.
- **Gate isolation.** Take a step A whose gate is open: a before- or after-gate, or A's own live attempt in
  `waiting_gate`, which for a step that is not of kind gate must be in `cur(A)`. An older attempt whose key changed is
  superseded anyway, and only a gate-kind step's attempt can end `rejected` at run time. Let B be the steps that are
  neither A nor A's descendants. The actions that name a step of B equal those of the same state in which A is
  rejected instead: that gate `rejected`, or that attempt `cancelled` with failure `rejected`. The plan is unchanged,
  so every critical path and every candidate is too.
- **Termination.** Within `steps × (max_attempts + 3)` rounds, a terminal action or a wait on an external input is
  reached.
- **Fixpoint.** Applying the actions and rescheduling reaches a state `S*` with
  `apply_all(S*, schedule(S*)) == S*`.

## 7. The Anthropic driver (Frozen; M3-8, M3a-D32)

**`base.py`.** One additive field, after `extra`:

```python
content: list[dict] | None = None   # the API's content blocks, JSON-safe and in API order; None for drivers without blocks
```

**`anthropic_native.py`** fills `content` on both the stream and the non-stream path:

1. `blocks = [b.to_dict(mode="json", warnings=False) for b in message.content]`. This is exactly the API JSON:
   - a thinking block keeps its `signature`, even when its text is empty;
   - a `redacted_thinking` block keeps `data`;
   - a `fallback` block keeps its `from` key;
   - a block type the SDK does not know round-trips;
   - nothing is filtered, merged or re-encoded.
2. **Verbatim, a `fallback` block included** (M3a-D50, which replaced an echo rule that dropped the declined model's
   blocks). `content` keeps every block in its API position. The SDK's `BetaFallbackBlockParam` says to echo the turn
   back verbatim: the server validates thinking runs against the fallback boundary, and it rejects a turn whose
   blocks were removed or moved. History is append-only, too (CONSENSUS D11).
3. `it = message.to_dict(mode="json", warnings=False).get("input_transformations")`. When `it` is non-empty it is
   copied to `extra["input_transformations"]`, so a dropped block is never dropped silently. (Only `BetaMessage` has
   the attribute; on a plain `Message` the field, when sent, lives in the model's extras, and `to_dict` covers both.)
4. These behave exactly as today: `text` (the joined text blocks), usage, finish reasons, refusals, error mapping,
   streaming above 16000, the beta namespace, system hoisting and the first-user-message rule.
   **Revision 1 (ADR-0014 §5):** `request` and `complete` gain the keyword `tools: list[dict] | None = None`, and add
   `kwargs["tools"] = tools` when it is given. Still no `tool_choice`, no `thinking` key (adaptive by default on Sonnet 5.5)
   and no `strict`. The response path already returns `tool_use` blocks in `content`, maps `stop_reason` `tool_use`, and
   merges `input_json_delta` when streaming. The other drivers and the `Driver` Protocol are untouched.
5. Messages with list content already pass through unchanged. The test proves it by feeding `content` back in as
   `{"role": "assistant", "content": blocks}` and comparing the two requests as canonical JSON (RFC 8785). `to_dict`
   writes keys in the SDK's field order, so the values and the block order are the API's, but the key order may not
   be.
6. **Stream fidelity** (M3a-D51). This applies on the stream path, a budget above `STREAM_ABOVE`.
   - The SDK's accumulator merges a delta only into block types it knows, so a block of another type keeps only its
     `content_block_start` payload. `connector_text`, for example, ends as `{"text": "", ...}`.
   - The driver therefore reads the stream's events. A `content_block_delta` counts as not merged when its block's
     type and its delta's type are not a pair that the accumulator of that path (plain or beta) merges. The driver
     keeps that table, and a test checks it against the SDK.
   - When some delta was not merged, `extra["stream_unmerged"]` is a list of `{"index": i, "type": t}`, one per such
     block, in index order. It holds no block text, because events are logged and mirrored and `local_only` text is
     project data.
   - M3-4 never replays such a turn verbatim; it handles the turn under a named degradation.

**Left to M3-4 (M3b),** frozen here as shapes:
- `normalize_messages` accepts `content: list[dict]` for role `assistant` only, unchanged (**Revision 1:** and, for role
  `user`, a list of `tool_result` blocks optionally followed by `text` blocks; M3b §7);
- `LLMResult.content` comes from the successful attempt;
- a non-Anthropic engine in the chain gets a text projection: the concatenated `text` blocks;
- replayed blocks are exempt from NFC. M3-4 replays the blocks `durable_call` returns, scrubbed as M1 §9.2 says, and
  stores no unscrubbed copy anywhere. A `thinking` or `redacted_thinking` block that the scrubber altered (it holds a
  scrubber marker) cannot be replayed verbatim: M3-4 handles that turn under a named degradation with its event, and
  designs the recovery;
- a step history keeps one stable leading run of system messages and has no grounding that varies between turns;
- a history always ends with a user turn;
- the 120k context budget counts earlier turns' thinking.

The seven existing tests keep their assertions. Their shared `message()` fixture changes from `SimpleNamespace` to
SDK objects, because `to_dict` is an SDK method.

**The facade root (Revision 1).** The facade's signature is M3b §7's: `complete` and `acomplete` gain `tools: list[dict] |
None = None`, refuse it on an engine whose provider `kind` is not `anthropic` (a recorded, failed attempt, no request),
give `validate` the canonical `{"tool_calls"}` text for a `tool_use` reply with `strip_*` skipped, and nudge with
`_TOOL_NUDGE`. Without `tools` nothing changes.

### 7.1 Engines: native tool carriage (Frozen; Revision 1, ADR-0014 §2)

Additive to the engines contract (`engines/schema.py`, `engines/roles.py`, `engines/registry.py`, `ds_agents_engines.json`):

| Where | Contract |
|---|---|
| `ProviderSpec.native_tools: bool = False` | The provider carries step turns as native tool use. A validator allows `true` only when `kind == "anthropic"`; on any other kind the config is invalid (OpenAI native tools stay M9). `ds_agents_engines.json` sets it on `anthropic`; setting it to `false` is the kill switch: snapshots resolved after the change are `json`, and runs already pinned are untouched |
| `ResolvedBinding.carriage: Literal["json", "native"] = "json"` | How the role's step turns travel (M3b §6.3). The runtime reads it only from the run's pinned snapshot blob; a blob without the field reads as `json` |
| `roles.TURN_ROLES = frozenset({"specialist.reason", "code.write", "code.repair"})` | The step-runtime turn roles, a subset of `MUST_RAISE_ROLES`. No role, tier, JSON flag, policy class or degradation changes (M1 §1), so `contracts/golden/roles.v1.json` is unchanged |
| `registry.resolve_snapshot` | Sets `carriage="native"` for a role in `TURN_ROLES` when its primary and every surviving fallback are on providers with `native_tools`; every other binding stays `json` |
| Mixed chain | A role in `TURN_ROLES` whose resolved chain mixes native and non-native providers raises `EngineConfigError("role R: a turn role's engines must all be native-tools providers or none")`. It surfaces in `/engines` and at run start, never mid-run. A cross-family fallback for a turn role on Anthropic is therefore a named config error, never a silent switch |

**Digests.** `engines_pin` and the plan pins dump with `exclude_defaults=True` (`plan/validator.py:57`, `plan/canonical.py:213`,
`agents/intake.py:320`), and `EnginesSnapshot` holds no `ProviderSpec`, so every `json` snapshot keeps its digest. A new
snapshot whose turn roles are on Anthropic gets a new pin: its input changed, so "same inputs, same digest" holds.
Snapshots, plans and runs pinned before this revision are never re-pinned.

## 8. `dsa plan compile` (Frozen; `cli_plan.py`, M3-2)

```
dsa plan compile REQUEST [--selection FILE] [--root DIR]
```

- **Registration.** `register(subparsers)` follows M1 §10.1's loader.
- **`REQUEST`** is a YAML file read with §2.2's subset. It validates against `CompileRequestFile`:
  - `run_id` (default `"run_" + "0" * 26`), `project`, `goal`, `success_criteria`, `data_policy`, `no_retention`
    (default false), `selection` (optional), `classification` (optional), `answers`, `choices`, `images`,
    `project_settings` and `allow_draft`;
  - `inputs`, each `{name, kind, sha256}`, with the alias derived as `art://<project>/<run_id>/_run/<name>`;
  - `engines_snapshot`, the path of a resolved `EnginesSnapshot` JSON file, relative to `REQUEST`;
  - `provider_locality` and `gate_policy` (default `{auto_approve_max_usd: 0}`).
- **`--selection FILE`** is a `PlannerSelection` JSON file, and it replaces `selection`. Without any selection, a
  `classification` with tier T1 goes through `t1_selection`; when that returns None, stdout gets
  `{"status": "no_t1_candidate"}` and the exit code is 1. Anything else exits 2 with "a selection is required: T2/T3
  never call the planner here".
- **`--root`** is the content root, a directory holding `cookbooks/`, `skills/` and `contracts/`. Its default is the
  parent of `paths().cookbooks`, which is the main checkout on the PC, not a worktree. Tests and the live checks pass
  it explicitly.
- **Context.** `PolicyContext` is built from `load_policy_defaults()`, from `load_tier_caps` over M1's
  `load_ledger_kinds()`, and from the request's `provider_locality`, `no_retention` and `gate_policy`.
- **Output.** stdout gets `json.dumps({"status", "digest"?, "plan"?, "questions"?, "violations"?, "warnings"?},
  indent=2, sort_keys=True, ensure_ascii=False)`. Catalogue issues go to stderr, one per line, as
  `path:line: code message`, or `path: code message` when `line` is None.
- **Exit codes:**
  - 0 compiled;
  - 1 `needs_answers`, `invalid` or `no_t1_candidate`;
  - 2 a usage error, an unreadable or invalid request, selection or snapshot, or a `--root` that `load_catalogue`
    refuses (its `ContentError` issues go to stderr in the same format); a one-line message, no traceback.

## 9. Schemas, goldens, dependencies, migrations, events (Frozen)

**Schemas.** They are generated with M1 §2.7's rule: `json.dumps(schema, indent=2, sort_keys=True,
ensure_ascii=True) + "\n"`, LF, regenerated byte-equal by the owner's test, and rewritten when
`DSA_WRITE_SCHEMAS=1`. All of them are under `contracts/schemas/` (M3a-D6):
- `cookbook.v1.json`, `skill_pack.v1.json`, `classification.v1.json` and `planner_selection.v1.json` (M3-1);
- `run_state.v1.json` and `action.v1.json` (M3-3);
- `compile_request.v1.json`, `compile_result.v1.json` (the `CompileResult` adapter) and `policy_context.v1.json`
  (M3-2).

**Goldens** (ADR-0007), in `contracts/golden/`:

| File | Owner | Cases |
|---|---|---|
| `content_digests.v1.json` | M3-1 | fixture files and their cookbook, pack and table digests, with the same digests from CRLF copies |
| `tables.v1.json` | M3-1 | table text and inputs, with the expected record |
| `schedule.v1.json` | M3-3 | a plan, a state and a capacity, with the expected actions |
| `compile.v1.json` | M3-2 | a fixture request, with the expected status, digest and codes |

**Dependencies.** `pyyaml>=6,<7` moves to the runtime `dependencies` of `pyproject.toml` (M3-1), and `uv.lock` is
re-locked. Nothing else is added: tables use `csv`, ETA uses `decimal`, and patterns use `fnmatch.fnmatchcase`.

**Migrations.** None. M3a's range 0030-0034 stays unused, and M3b has 0035-0039 (SCHEDULE A3).

**Events.** M3a appends none and adds no kind. §6.5 lists the v1 kinds the appliers use.

## 10. Work packages (Frozen)

**Waves:**
- Wave 1, in parallel: M3-1, M3-3 and M3-8.
- Wave 2: M3-2, which depends on M3-1 and M3-3.

**Rules for every work package:**
- Agents edit only the files their package owns.
- They run no `docker compose` and build no image.
- They edit no M1 file and no `conftest.py`; fixtures live in the test modules.
- Everything is hermetic: no network and no real LLM.
- Each package is committed on its own (M3a-D2).

| WP | Owns | Depends on | Acceptance tests |
|---|---|---|---|
| M3-1 Loader, tables, selection | `src/ds_agents/plan/content.py`, `cookbooks.py`, `skills.py`, `tables.py`, `catalogue.py`, `selection.py`; `contracts/schemas/cookbook.v1.json`, `skill_pack.v1.json`, `classification.v1.json`, `planner_selection.v1.json`; `contracts/golden/content_digests.v1.json`, `tables.v1.json`; `tests/plan/test_loader.py`, `test_tables.py`, `test_selection.py`; `tests/fixtures/cookbooks/**` except `compile/`; `pyproject.toml` (the one dependency line) and `uv.lock` | M1's build commit (M1-1 to M1-8) | every L-code with its line and column: malformed front matter, duplicate keys, `yes`/`on` staying strings, a date as a string, an alias, a tag, a non-finite number; a table without a default row (L010); a cookbook digest that ignores key order, whitespace and comments and changes on any value or body byte; CRLF and LF copies giving equal digests; a BOM refused; pack digests that skip `__pycache__`; `tables.py` against every shipped table golden and against the reference evaluator on every row, run as §2.7 says, with no assertion on how `DecisionTable.load` hashes (§2.7, L-33); `load_catalogue` keeping issues and leaving out bad items; `t1_selection`; schemas regenerated byte-equal |
| M3-3 Scheduler | `src/ds_agents/engine/schedule.py`, `state.py`, `actions.py`; `contracts/schemas/run_state.v1.json`, `action.v1.json`; `contracts/golden/schedule.v1.json`; `tests/engine/test_schedule.py`, `test_schedule_props.py` | M1's build commit (M1-1 to M1-8) | §6.6 by Hypothesis; examples for every rule of §6.3: draining, expiry, superseded and kept attempts, resume, late `when` with facts and the fact hold, cascade skips, the lock, before- and after-gates, the memo, capacity and budget left-outs, budget exhaustion, every `on_exhausted`, owner answers, the report gate, each terminal outcome including c7's `cancelled`, `missing_output`; deterministic ids; `lock_revision`; the golden under two hash seeds; schemas byte-equal |
| M3-8 Anthropic driver | `src/ds_agents/engines/drivers/anthropic_native.py`; `src/ds_agents/engines/drivers/base.py` (the `content` field only); `tests/test_anthropic_driver.py` | — | SDK `Message` and `BetaMessage` objects with thinking (signature, empty text), `redacted_thinking`, text and an unknown block type equal the API JSON; round trip into the next request on the plain, stream and beta paths; `fallback` keeps `from`; a mid-output fallback's turn kept verbatim; `input_transformations` surfaced; the seven existing tests' assertions unchanged; `tests/test_llm_facade.py` unchanged and green |
| M3-2 Compiler, validator, CLI | `src/ds_agents/plan/compiler.py`, `validator.py`, `policy.py`, `policy.v1.json`; `src/ds_agents/cli_plan.py`; `contracts/schemas/compile_request.v1.json`, `compile_result.v1.json`, `policy_context.v1.json`; `contracts/golden/compile.v1.json`; `tests/plan/test_compiler.py`, `test_validator.py`, `test_determinism.py`; `tests/test_cli_plan.py`; `tests/fixtures/cookbooks/compile/**` | M3-1, M3-3 | one test per V-code and per C-code; the determinism gate: three compiles give one digest, permuted front-matter keys and YAML whitespace give the same digest, and a changed table row, cookbook version or input byte changes it; a T1 compile with a counting fake driver at 0; `NeedsAnswers` for a required param and for a parameter question, then a compile from the answers; a compile-time table choice and a recorded override; the lock step and confirmatory flags on fixtures modelled on the four exemplars; p90 to p80 values; `dsa plan compile` exit codes 0/1/2, `no_t1_candidate` and its output shape. V020: `argus.research` granted to a researcher step is refused; a tool step whose `tool` is `argus.research` is refused; `noetrix.search` is refused when `noetrix` is cloud and passes when it is local; a tool step whose `tool` is `vault.ingest` is refused (no profile grants `vault.ingest`, so a grant would also fail V005); an unconfigured `provider:<p>` is refused; `knowledge.ask` passes; `cloud_ok` and `redacted` ignore the table. V021: one case. `seed_root`: two compiles that differ in one param give the same `seed_root`; when their pins are equal, every step whose IR fields (other than `title`, `eta_prior` and `resource`) and method choices are unchanged, and that is not confirmatory or sees an unchanged pre-registration, keeps its step key for the same inputs and image. No test pins the shipped packs' current load issues as an exact set, because content-m3a removes `stats.test_selection`'s L014: tests use M3-1's loader-test pattern, fewer issues, never new ones. `tests/fixtures/cookbooks/compile/` is a content root, with `cookbooks/`, `skills/` and `contracts/`, and its `contracts/` holds at least one file, because git keeps no empty directory |

The **Verify** phase (test engineer) owns `tests/engine/test_compile_schedule.py`. It compiles a fixture 7-step plan
and drives `schedule()` to `CompleteRun(completed)` through `apply_action` and `finish_attempt`, with one before-gate,
one late `when`, one retry and one memo carry-over across a replan revision that the test builds by hand (a lock
revision continues its parent instead, M3a-D41). It also runs the whole suite, `ruff` and `pytest skills`.

## 11. Acceptance

**Hermetic.** §10's tests, the whole existing suite and `ruff check src tests`, all green on the PC.

**Live (the milestone's table, run at close):**

| # | Check | How |
|---|---|---|
| 1 | Determinism on the PC | `dsa plan compile tests/fixtures/cookbooks/compile/request_t2.yaml --root tests/fixtures/cookbooks/compile` run three times prints one digest, equal to `compile.v1.json` |
| 2 | The same digest across line endings | the same request with `--root` on an LF copy of that tree prints the same digest. Make the copy with `git -c core.autocrlf=false archive HEAD tests/fixtures/cookbooks/compile \| tar -x -C <scratchpad>`: a plain `git archive` writes CRLF on the PC, whose system gitconfig sets `core.autocrlf=true` |
| 3 | No LLM call at T1 | the T1 fixture request through the CLI, with the same `--root` and the engines facade patched to raise on any call (a hermetic proxy for "fake driver counts 0") |
| 4 | Blocks round-trip against the real API | needs `ANTHROPIC_API_KEY`. A two-turn conversation through `AnthropicDriver` with turn 1's `content` replayed in turn 2 returns 200. Without a key it is recorded as not run, and stays open for the owner |

## 12. Handoffs and deferred

| To | What |
|---|---|
| M3b, M3-4 | the input side and facade (§7), including the scrubbed-replay rule; the facade's ground-before-policy order (`llm.py`, grounding before the `local_only` refusal); `tables.evaluate` with `choice_id`, and the same null-omission rule at run time (§4.3 stage 4); resolving `$steps`, `$inputs` and `$run` at run time, each through the input bound to its source, and `$prereg.<k>…` from the pre-registration field `<k>`, else `locked[<k>]` (V021); the runtime's failure classes; the named degradations (including `ungrounded_report`); `column_ref` checks; the tool registry that supersedes `tool_levels` and `tool_forwards_to`, with `forwards_to` a required field, and the journaled `local_only` refusal (M3a-D46); `data_policy` required on `complete()` and `acomplete()`; prompts built only from what the step key covers (the body section and SKILL.md verbatim; `plan.params` never shown); an in-step gate opens only while no call and no external job is in flight; `QuotaExhausted` is retryable and never ends an attempt (L-41) |
| M3b, M3-6 | gate and question payloads and cards; scheduler gates take approve or reject only (an edit is a conflict); a gate-kind step's ask, ending its attempt `succeeded` or `cancelled` with failure `rejected`; parameter-question timeouts that answer every asked field with its default (§4.3 stage 2); mapping `OwnerAsk` approve/choose to gate kinds; the plan gate and auto-approval (T1 only for L2+); setting `plan_revisions.locked_at` at the approval of a plan whose `preregistration` holds no `$steps.` string, and at a lock revision; a deviation gate to replace the run failure `lock_deviation`; the report-gate payload, and a card with no countdown and no "default: approve", although the row stores `default_action` approve and timeout None (L-36); applying `lock_revision`; hiding, never cancelling, open scheduler gates and questions that the current revision no longer derives (a step that is gone, or a changed step key); `questions.timeout_s`; `batch_id` for `AskOwner` questions; ending the run, after cancelling its live attempts, when the owner rejects a replan proposal or a repair fails (§6.5); the ids of the gates that `schedule()` does not derive, which M3b's contract fixes (M3a-D48, L-37) |
| M3b, M3-7 | §6.5; `step_one_live`; facts loading (only for outputs that exist); `RunState.locked`; memo scope (§6.1); the `error` jsonb shape; gate-kind attempts created `waiting_gate` (`status="waiting_gate"`, M1-D35) without slots; a non-gate attempt holding its slot only while `running` (ADR-0001 item 9, amended in `0fd87d6`); the per-run slot counts (M3a-D31); `wait_gate`'s in-step wait; `RunNotStartable` (M3a-D47); resume re-launching from the attempt's own revision, with its inputs rebuilt and its step key checked; cancelling an attempt's own in-step gates and ask with it (§6.5); the live 7-step run and its c7 port never wait for a report gate to expire (L-36) |
| M3b, M3-5 | a fork or replan pins its parent's stored engines snapshot and does not resolve it again; it keeps its parent revision's `goal` and `success_criteria` (§4.7) and compiles from its parent's pinned content, and every revision it builds passes `validate_plan`; a replan the owner rejects, or a repair that fails, cancels the run's live attempts and ends the run (§6.5) |
| M2b | M2-5: producing `Classification`, including the `risk_flags` and `route_hints` vocabularies and `rules_classification`. M2-4: `cancel_step` writes `step_attempts.error = {"failure": …, "message": …}`, mapping every reason its callers pass: `owner` and `run_failed` to `cancelled`, then `superseded`, `drained`, and `rejected` if a gate-kind ask is ended through it. An unmapped reason raises. `settle_drain` writes no attempt error. M2-7: compose mounts `app/cookbooks`, `app/skills` and `app/contracts` read-only under `/srv/dsa`, because `load_catalogue` needs all three (§2.9). None is mounted today |
| M4b | T1 cookbooks that guard their non-T1 executor steps with `run.tier` conditions; `DataProfile` and profile caching; `dsa cookbook test`; a `gpu` resource rule. M4-7 also takes db's `resolve_tie` `when`, after M1's Close (L-39): it runs only for an open tie (`$steps.select.db_choice.tie == true and $steps.select.db_choice.chosen is null`) |
| M5 | `preregistration_draft` and `include_optional` (additive); compile-time `method.select` (`NeedsChoice`); core checks (`report.*`, `repro.*`, `schema.*`); `config/agents/` replacing `agent_tools`; `critic.plan` in the lifecycle; runtime tables (M5-3); the grounding verdict's schema, then report-gate auto-approval: add `("critic.grounding", "grounding")` to `late_bound_reads` and give the report gate a timeout only when the verdict passes; the bytes behind each fingerprint kind (L-33); M5-6's `plan.draft` passes `data_policy`; a fork that re-runs a locked confirmatory step is exploratory or a deviation, decided with the methodologist; pins for the system message (charters, desk text, tool catalogue, protocol). SPEC §4 and §6 open a report gate only when the critic degrades, unlike TRD Gates and §6.3 item 7. Keeping SPEC's model would change §6.3 and needs an ADR (L-36) |
| M7 | `step.ready` means "ready but held back", so the Studio draws a handoff on a consumer attempt's first `step.ready` or `step.started`; only `critic.grounding` is a step, so "reviewing" for `critic.results` and `critic.plan` comes from `critic.verdict` or a `review.critique` call on the reviewed step or the plan phase; the report gate (`step_id` None) belongs to the reporter, and a review gate to its free step's agent. The lead amends AGENT_STUDIO §4, §5 and live check 3 on `milestone/M0` (L-40) |
| M8 | `EtaPrior` p50/p80; `schedule()` with `apply_action` for the Monte Carlo |
| Content track (`content-m3a`) | The lead named the piece `content-m3a` (L-39; a SCHEDULE Tracks row). It fixes the exemplars: `$diagnostics` becomes `$steps.diagnostics.diagnostics.<f>`, and ts's `lags: 2 * $diagnostics.season_length` becomes separate args (arithmetic never reads a late value); ab's `.method.test` becomes `.selected.test`; ts's `backtest` produce; tool names (`mlflow.log` dropped from ml's `baselines`, `tune` and `evaluate`, and `mlflow.mirror` not granted (L-39); `owner.ask` → `ask_owner`, `method.select` → `method.choose`, a data_engineer `report.render`); `tool_calls` on every agent-run step, and `sandbox_cpu_s > 0` on every step granted `sandbox.exec*`; db's `adr` uses `chosen` when the owner picked one at the plan gate; budgets over the caps; a `T3` budget entry for db, ab and ts, which are `tier_min: T1` and so may run at T3 (C008 without one); the `stat.two_sample.*` ids against CHECK_ID; artifact schemas. Also update `decision_table.py`'s digest to normalised bytes (L-33), make `split_spec.v1`'s `holdout_fingerprint` and `fold_assignment_digest` bare 64-hex with a pack version bump (L-33), make COOKBOOKS §4.4 and §7 state §2.8's digest formulas (L-33), and sync COOKBOOKS.md §2.2, §3, §9 with M3a-D7, D9 and D11. Unregistered core check ids and missing packs wait for M5-2 and M5-7, and the ts tool levels (`ts.backtest_spec`, `ts.select_by_backtest`) wait for M3-4's registry |
| Lead (open, from M3-8's review) | **Unreported transformations:** `input_transformations` (§7 rule 3) is reported only under the beta `thinking-binding-controls-2026-08-01`, and no entry of `ds_agents_engines.json` sends it, so the server's transformations stay unreported. That file is outside M3a. (The other item, stream fidelity, was decided as M3a-D51, §7 rule 6) |
| Lead / M1 | Every item is decided: `docs/notes/DECISIONS.md` L-30 to L-41, on `milestone/M0` at `bf904c4`. The amendments they need are in this contract (M3a-D19, D21, D22, D25, D31, D38 and D46-D48) and in M1's and M2a's own amendment commits and SCHEDULE's `content-m3a` row (L-40) |
| Docs keeper (close) | the TRD's Compiler and validator section (V017-V021, `PlanViolation`, `PolicyContext.tool_forwards_to`, the schema path) and its Scheduling section (`RunState`, the action list, the state table, gate slots, gate-kind steps); TRD Data policy: a V020 bullet beside V015 and V016; TRD Gates' report row: no deadline until M5 (L-36); TRD Journal, replay, fork: a fork compiles the whole plan with the edited params and its parent's goal, success criteria and pinned content (§4.7), and reuses by step key every step outside `fork_of.at_step` and its descendants (§6.1), so an edit that changes an upstream step's key re-runs that step (L-35) |

## 13. Revisions

**Revision 1 (2026-11-11, the lead, ADR-0014: Anthropic step turns travel as native tool use, pinned per run; L-96).** Accepted
by the owner on 2026-11-11 (proposed by the lead under the owner's delegation). §7 rule 4: the Anthropic driver's `tools=` keyword
(no `tool_choice`, `thinking` or `strict`). §7 "Left to M3-4": `normalize_messages` also accepts user `tool_result` lists.
§7: the facade root points at M3b §7 Revision 1 (the `tools` keyword, the non-`anthropic` refusal, the canonical validate
text, `_TOOL_NUDGE`). New §7.1: `ProviderSpec.native_tools` with its `kind == "anthropic"` validator,
`ResolvedBinding.carriage`, `TURN_ROLES`, `resolve_snapshot`'s carriage rule and the mixed-chain `EngineConfigError`. The
step-runtime side is M3b Revision 1. Re-pinned: the generated `contracts/schemas/compile_request.v1.json` gains
`$defs.ResolvedBinding.properties.carriage` (`enum ["json", "native"]`, default `"json"`), because `CompileRequest` embeds
`ResolvedBinding`; regenerated with `DSA_WRITE_SCHEMAS=1` through `test_the_compile_request_schema_is_the_generated_one`.
Nothing else in this file changes.

**Revision 2 (2026-12-04, the lead, L-168: a step's `usd` cap may differ by tier).** `BudgetSpec.usd` also takes a map from
tier to number, `{T1: 0.21, T2: 0.60}`; the compiler (`_step_budget`) takes the run tier's entry, and a tier the map does not
name is C008 (`budget.usd names no cap for tier <tier>`). A number, a `$params` reference and arithmetic are unchanged. Why:
V011 holds a plan's step caps to 0.85 x its run budget, and the run budget is capped by the ledger's tier ceiling (T1 0.25), so
a cookbook that compiles at T1 could not give a T2 run's LLM step room for a fix round (live demo (b): one analyze attempt cost
0.19). The T1 ceiling and V011 are unchanged. Re-pinned: the generated `cookbook.v1.json`, `planner_selection.v1.json` and
`compile_request.v1.json` gain the map member of `$defs.BudgetSpec.properties.usd`, regenerated with `DSA_WRITE_SCHEMAS=1`.
Tests: `test_the_analyze_step_cap_follows_the_run_tier` (T1 0.21, T2 0.60) and
`test_a_tier_the_usd_map_does_not_name_is_refused_with_c008` (tests/content/test_wave1.py).
