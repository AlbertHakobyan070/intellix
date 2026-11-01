# ADR {{adr_id}} — database engine for {{project}}

_Status: {{status}} · Date: {{date}} · Run: {{run_id}} · Decision record `{{rule_or_rationale}}`_

## Context

| Input | Value | Source |
|---|---|---|
| Workload kind | {{workload_kind}} | {{workload_kind_source}} |
| Data shape | {{data_shape}} | {{data_shape_source}} |
| Volume (now → 12 months) | {{volume_now_gb}} GB → {{volume_12m_gb}} GB | {{volume_source}} |
| Concurrency | {{concurrency}} | {{concurrency_source}} |
| Consistency need | {{consistency}} | {{consistency_source}} |
| Operations capacity | {{ops_capacity}} | {{ops_source}} |
| Deployment target | {{deploy_target}} | CONSENSUS D19 stage {{stage}} |
| Data policy | {{data_policy}} | project.yaml |

Missing inputs at decision time: {{missing_inputs}}.

## Decision

**{{engine}}**, modelled as _{{modeling}}_, deployed as _{{deployment}}_.

## Alternatives considered

{{#alternatives}}
- **{{name}}** — not chosen: {{why_not}}
{{/alternatives}}

Table source: {{source}}.

## Consequences

- Operations: {{ops_consequences}}
- Backup and restore: {{backup_plan}}
- Migration path: {{migration_path}}
- Cost at the target: {{cost_note}}

## Reversal trigger

{{reversal_trigger}}  <!-- a measurable condition, e.g. "> 10 concurrent dashboard readers" or "> 200 GB" -->

## Hand-off

Next cookbook: `{{next_cookbook}}`.
