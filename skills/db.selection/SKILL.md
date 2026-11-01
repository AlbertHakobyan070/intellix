---
name: db.selection
version: 1.0.0
description: Select a database engine and a modelling style from the workload, the data shape, the volume, the concurrency, the consistency need, the team's operations capacity and the deployment target; always say why the alternatives were not chosen.
provides:
  tables: [tables/db_selection.csv]
  checks: []
  rubrics: [rubrics/db_selection.v1.md]
  templates: [templates/db_selection_adr.md]
loads_for: [db.select_engine, dwh.requirements, db.erd_normalized, de.elt_medallion]
desk: data_engineer.db_design
---

# db.selection

Engine choice is the most expensive decision to reverse in a data project, and
the one most often made by fashion. This pack makes it a table lookup over
measurable facts and forces the "why not" to be written down.

## 1. Inputs the table reads, and how `design.schema` elicits them

| Input path | Values | Elicited from |
|---|---|---|
| `workload.kind` | `oltp`, `olap`, `mixed`, `analytics_local` | the goal: transactions per second vs scans; "just for my analysis" → `analytics_local` |
| `data.shape` | `relational`, `document`, `graph`, `timeseries`, `vector`, `keyvalue`, `wide_events` | the ERD draft and the dominant query: joins, nested documents, multi-hop traversals, time buckets, nearest neighbours |
| `data.volume_gb` | number | the profile (row counts × widths) projected one year ahead |
| `workload.concurrency` | number of concurrent users or writers | the owner's answer; dashboards count their viewers |
| `workload.consistency` | `strong`, `eventual` | whether a stale read can cause a wrong action |
| `ops.capacity` | `low`, `high` | one owner on a PC is `low`; a team with on-call is `high` |
| `deploy.target` | `pc`, `vps`, `aws` | the project's deployment stage (CONSENSUS D19) |

Missing inputs are allowed: the table falls through to rows with `*` and the
`MethodChoice.missing_inputs` list tells the planner what to ask. With nothing
known the result is the tie `{postgresql, duckdb}` and the owner decides.

## 2. Procedure

1. Evaluate `tables/db_selection.csv` → `MethodChoice {engine, modeling, deployment,
   alternatives, why_not, source}`.
2. Write the decision as an ADR with `templates/db_selection_adr.md`: context (the
   inputs), decision (engine + modelling style), the alternatives with the
   table's `why_not`, consequences (operations, migration path, cost), and the
   trigger that would reverse it (for example "more than 10 concurrent dashboard
   users" moves DuckDB → ClickHouse).
3. Hand over to `db.erd_normalized` (relational), `dwh.kimball_star` /
   `dwh.data_vault` (warehouse), or the engine's own modelling guide for the
   other shapes.
4. The plan gate shows the engine **and** the why_not sentence; the owner can pick
   an alternative, which is recorded as an owner choice in the revision.

## 3. Principles behind the rows

- **Shape before workload.** A graph, time-series, vector, document or key-value
  shape decides first; the workload rows apply to relational data.
- **Postgres is the relational default** for OLTP and for documents that need
  transactions (Kleppmann 2017, ch. 7). DuckDB is the local analytics default: it
  reads Parquet in place inside the project kernel (Raasveldt & Mühleisen 2019).
- **A server engine only when something needs it**: volume above ~200 GB or many
  concurrent readers (ClickHouse), live time-series ingest (TimescaleDB), large
  vector collections (Qdrant; Pinecone when ops capacity is low and data may leave).
- **PACELC, not CAP slogans** (Abadi 2012): a single-node Postgres trades
  availability for consistency, which a single owner accepts; distributed engines
  trade latency.
- **Operations capacity is an input**, not an afterthought.

## 4. Pitfalls

Choosing by hype; sharding before measuring; one engine for OLTP and heavy OLAP;
a document store for relational data (joins and constraints lost); a vector
database for ten thousand embeddings; ignoring that the owner must run it.

## 5. References

Kleppmann 2017 *Designing Data-Intensive Applications* (ch. 2, 3, 7) · Abadi 2012
(PACELC) · Kimball & Ross 2013 · Linstedt & Olschimke 2015 (Data Vault 2.0) ·
Raasveldt & Mühleisen 2019 (DuckDB) · Malkov & Yashunin 2018 (HNSW) · Robinson,
Webber & Eifrem 2015 · Sadalage & Fowler 2012 · Özcan, Tian & Tözün 2017 (HTAP).
