---
id: db.select_engine
version: 1.1.3
title: Database engine selection — workload and data shape to an engine, a modelling style and an ADR
area: db
status: draft
tier_min: T1
desk: data_engineer.db_design
match:
  intents: [choose_database, database_selection, storage_design]
  keywords: [which database, postgres or, mongodb, duckdb, clickhouse, vector database, graph database, time series database, data store, warehouse engine]
  data_kinds: [none, tabular, documents, graph, timeseries, embeddings]
  question_kinds: [method, owner_context]
params:
  workload_kind: {type: enum, values: [oltp, olap, mixed, analytics_local], default: null}
  data_shape: {type: enum, values: [relational, document, graph, timeseries, vector, keyvalue, wide_events], default: null}
  volume_gb: {type: float, min: 0, default: null, description: "projected volume 12 months out"}
  concurrency: {type: int, min: 0, default: null, description: "concurrent users or writers"}
  consistency: {type: enum, values: [strong, eventual], default: null}
  ops_capacity: {type: enum, values: [low, high], default: low}
  deploy_target: {type: enum, values: [pc, vps, aws], default: $project.deploy_stage}
requires: []
produces:
  - {name: db_choice, kind: method_choice.json, schema: method_choice.v1}
  - {name: adr, kind: report.md, deliverable: true}
preregistration: null
skills: [db.selection]
steps:
  - id: elicit
    kind: gate
    when: "params.workload_kind is null or params.data_shape is null"
    gate:
      kind: question
      prompt: "To pick a database I need the workload (transactions, analytics, both, or just local analysis) and the data shape (relational, documents, graph, time series, vectors, key-value). What are they? Volume, concurrency and consistency help too."
      fields: [workload_kind, data_shape, volume_gb, concurrency, consistency]
      default: {workload_kind: null, data_shape: null}
      timeout_s: 86400
    eta_prior: {p50_s: 0, p90_s: 0}
  - id: select
    kind: tool
    tool: tables.evaluate
    depends_on: [elicit]
    args:
      table: skills/db.selection/tables/db_selection.csv
      inputs:
        workload: {kind: $params.workload_kind, concurrency: $params.concurrency, consistency: $params.consistency}
        data: {shape: $params.data_shape, volume_gb: $params.volume_gb}
        ops: {capacity: $params.ops_capacity}
        deploy: {target: $params.deploy_target}
    outputs: [{name: db_choice, kind: method_choice.json, schema: method_choice.v1}]
  - id: resolve_tie
    kind: agent_task
    when: "$steps.select.db_choice.tie == true"
    agent: planner
    skills: [db.selection]
    depends_on: [select]
    inputs: [{name: db_choice, from: select.db_choice}]
    outputs: [{name: db_choice, kind: method_choice.json, schema: method_choice.v1}]
    tools: [ask_owner]
    side_effect_max: L0
    acceptance:
      - {check: schema.method_choice_within_options, on_fail: retry}
    budget: {usd: 0.05, tokens: 20000, wall_s: 120, tool_calls: 3}
    retry: {max_attempts: 1, on: [acceptance_failed], fresh_context: true}
    on_exhausted: ask_owner
    eta_prior: {p50_s: 20, p90_s: 60}
  - id: adr
    kind: agent_task
    agent: data_engineer
    desk: db_design
    skills: [db.selection]
    depends_on: [select, resolve_tie]
    inputs: [{name: db_choice, from: resolve_tie.db_choice, optional: true}, {name: db_choice_table, from: select.db_choice}]
    outputs: [{name: adr, kind: report.md}]
    tools: [artifact.read, artifact.write, knowledge.ask]
    side_effect_max: L1
    acceptance:
      - {check: report.sections_present, args: {required: [Context, Decision, Alternatives considered, Consequences, Reversal trigger, Hand-off]}, on_fail: retry}
      - {check: report.why_not_present, args: {alternatives: $steps.select.db_choice.selected.alternatives}, on_fail: retry}
      - {check: report.claims_cited, on_fail: warn}
      - {check: critic, rubric: skills/db.selection/rubrics/db_selection.v1.md, min_score: 0.7, blocking: true}
    budget: {usd: 0.15, tokens: 50000, wall_s: 300, tool_calls: 6}
    retry: {max_attempts: 2, on: [acceptance_failed], fresh_context: true}
    on_exhausted: ask_owner
    eta_prior: {p50_s: 60, p90_s: 180}
budgets:
  T1: {usd: 0.25, wall_s: 600}
  T2: {usd: 0.60, wall_s: 1200}
eta_priors:
  select: {p50_s: 1, p90_s: 2}
  resolve_tie: {p50_s: 20, p90_s: 60}
  adr: {p50_s: 60, p90_s: 180}
knowledge:
  noetrix_queries: ["OLTP vs OLAP row store column store", "PACELC consistency latency trade-off", "when to use a document database", "vector database HNSW index", "time series database hypertable"]
  argus: allowed_for_current_fact
goldens: [goldens/db_oltp_relational.yaml, goldens/db_local_analytics.yaml, goldens/db_graph_traversal.yaml, goldens/db_unknown_inputs_tie.yaml]
changelog:
  - {version: 1.1.3, date: 2026-11-30, note: "the four goldens listed in the front matter are restored from m5/db-goldens (6dbd9b3), where they were written and never merged; they still fail compile (V011, V012) until B-80 gives the cookbook a T1 shape; the cookbook body is unchanged"}
  - {version: 1.1.0, date: 2026-11-01, note: "table-driven selection with why_not, ADR template, tie resolution through method.select or the owner"}
  - {version: 1.1.1, date: 2026-11-12, note: "grant lines follow the M5 agent profiles (M5a W0c: tool names renamed or removed)"}
  - {version: 1.1.2, date: 2026-11-24, note: "back to draft: at T1 it does not compile (V012: two executor steps, select and adr; V011: a 540 s longest path against 0.85 x the 300 s T1 cap) and its goldens are absent; stable again when it compiles at its tier_min (L-154)"}
---

# Database engine selection

## Purpose

Turn "which database should I use?" into a decision the owner can read, defend
and later reverse on evidence: an engine, a modelling style, the alternatives
with the reason each one lost, and the trigger that would change the answer.
The work is a table lookup; the value is in collecting honest inputs and writing
the ADR.

## When to use, when not

Use it at the start of a project that will store data beyond the project's own
DuckDB file, before `db.erd_normalized` or the warehouse cookbooks. Do not use it
to re-litigate an existing production database (that is a migration question
with different costs), nor for the project's internal analytics store, which is
always the per-project DuckDB (CONSENSUS D4).

## Procedure

### `elicit`

Ask only for what the table needs and only when it is missing. The question card
offers the enumerations as buttons with short glosses ("analytics for me on this
PC" = `analytics_local`). Volume is projected one year out from the profile when
data already exists. Operations capacity defaults to `low` for a single owner;
the deployment target comes from the project's stage.

### `select`

`skills/db.selection/tables/db_selection.csv`, first match: shape-specific rows
first (graph → Neo4j; small vectors → pgvector; large vectors → Qdrant, or
Pinecone when ops capacity is low and the target is AWS; time series →
TimescaleDB; documents → MongoDB only with eventual consistency, otherwise
Postgres JSONB; key-value → Redis), then workload rows for relational data
(OLTP → Postgres in 3NF; large or many-user OLAP → ClickHouse; local or
single-analyst OLAP → DuckDB over Parquet; mixed → Postgres plus a DuckDB/Parquet
analytical replica). The `MethodChoice` keeps the later-matching rows as
alternatives and the row's `why_not` and `source`.

### `resolve_tie`

With nothing known the table returns the tie `{postgresql, duckdb}`. The planner
asks `method.select` to choose among exactly those options with the inputs it
has; under the degradation `owner_choice_gate` the owner picks. No engine
outside the options can be chosen here.

### `adr`

`data_engineer` (role `design.schema`) fills
`skills/db.selection/templates/db_selection_adr.md`: inputs with their sources,
the decision, each alternative with the table's reason plus any project-specific
one, consequences at the deployment target (operations, backup and restore, cost,
migration path), the reversal trigger as a measurable condition, and the
hand-off cookbook. A `local_only` data policy forbids a managed cloud engine; the
critic blocks it.

## Interpretation language

"Postgres, modelled in third normal form, because the workload is transactional
with strong consistency and 15 GB projected; not MySQL (fewer extensions we will
need: pgvector, Timescale), not MongoDB (the data is relational; we would lose
joins and constraints). Revisit if analytical queries exceed a few seconds on
the replica or the volume passes 200 GB."

## Pitfalls

Choosing by familiarity or fashion; a vector database for ten thousand
embeddings; a document store for relational data; sharding before measuring;
ignoring who will run backups; forgetting that the project's own analytics
already live in DuckDB.

## References

Kleppmann 2017 (ch. 2, 3, 7) · Abadi 2012 (PACELC) · Kimball & Ross 2013 ·
Raasveldt & Mühleisen 2019 · Malkov & Yashunin 2018 · Robinson, Webber & Eifrem
2015 · Sadalage & Fowler 2012 · Özcan, Tian & Tözün 2017.
