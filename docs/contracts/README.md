# Frozen contracts

One file per milestone, `M<n>.md`, written by the Scope phase of the `build-milestone` workflow **before any
implementation starts**: the pydantic models, SQL DDL, HTTP routes, event kinds and CLI commands the milestone
introduces or changes, with exact names, fields and types. Implementers match them exactly; a needed change goes
back to the architect (and, if it touches a CONSENSUS decision, to an ADR). Contracts of earlier milestones stay
valid unless a later file says otherwise.
