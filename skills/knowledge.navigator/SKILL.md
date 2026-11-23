---
name: knowledge.navigator
version: 0.1.0
description: Route a research sub-question to the source that can answer it (compute, the vault, light web, ARGUS, the owner, memory, or labelled model knowledge) from its kind, by data table, and weigh the evidence found by the authority of its source.
provides:
  tables: [tables/rules_routing.csv, tables/web_authority.csv]
  checks: []
  rubrics: [rubrics/knowledge_navigator.v1.md]
  templates: []
loads_for: []
---

# knowledge.navigator

The route table (docs/contracts/M6.md section 2.2) lives in `agents/researcher.py`'s procedure and `knowledge/router.py`; this pack
holds the two decision tables the router and the credibility rules read, so that a keyword or a domain class is data and not code.

W0k-a ships each table as its header and its mandatory default row; M6-1 writes `tables/rules_routing.csv` (the keyword rules, section
2.5) and M6-2 writes `tables/web_authority.csv` (the domain classes, section 3.3), each reviewed by the methodologist before it merges.

## 1. `tables/rules_routing.csv`

Inputs are the precomputed booleans of `knowledge.router.features` (`q.names_data`, `q.derivation_words`, ...); the output is
`out.kind`, one of the nine question kinds. First match wins; the last row is `default` and gives `method`.

## 2. `tables/web_authority.csv`

Inputs `source.registrable_domain` and `source.host_label` (any label or hyphen part left of the registrable domain;
the caller evaluates each one and the weakest class wins, so a forum, mailing-list, blog, issue-tracker or wiki label anywhere in
the host scores as a forum unless the domain is a named blog or forum); outputs `out.authority` (`owner`, `official`, `book_paper`, `blog`, `forum`) and `out.base`, the
credibility base of that class. The default row is `forum` 0.35. Known limit: classification is by host only; a forum, archive or
tracker under a path of an official host (`www.postgresql.org/message-id/`, `bz.apache.org/bugzilla/`) scores as its host.
