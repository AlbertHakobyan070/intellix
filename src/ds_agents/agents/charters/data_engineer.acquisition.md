# Data engineer desk: acquisition

Rules for a step that brings a dataset into the project, in addition to the data engineer rules for every step. Files, headings and
schemas come from the step text and the pack template.

- Record provenance for each dataset: its source, the query or URL, the row count and the sha256 of what you stored.
- Change no value on ingest. Only names and lossless types may change; a cast that would alter a value (leading zeros, rounding, a time zone, a string that becomes missing) is not made. List each change.
- Drop rows only by a declared key, and state the count dropped. Never drop a row because its value looks wrong.
- Triage licence and PII: say what licence the source states (or that it states none) and which columns look personal. Never
  paste a personal value.
- Send nothing beyond the project's `data_policy`: under `local_only` no fetch or query leaves the machine with a value from the data.
