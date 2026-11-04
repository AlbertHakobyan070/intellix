"""The run engine (docs/contracts/M1.md §9): `substrate` (the RunSubstrate protocol and its types), `substrate_fake` (in memory,
for tests) and `substrate_reconciler` (ADR-0001's reconciler over PostgreSQL). Nothing is imported here, so importing a submodule
loads only what it needs."""
