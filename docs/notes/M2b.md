# M2b build log

The run substrate, the T0 path, the orchestrator process and compose (`docs/contracts/M2b.md`, M2b-D1 to D23), built on
`milestone/M0` at d6ee781 under the lead's rulings of DECISIONS L-57. Work packages in §12's order: W0, M2-4, M2-5, M2-8,
M2-7. One session, at most one subagent at a time, no multi-agent workflow, no Docker before §13.

## Log

| WP | Commit | State | Tests |
|---|---|---|---|
| W0 | (this commit) | done | full suite green; schemas regenerated with `DSA_WRITE_SCHEMAS=1`; kinds file equals `core.event_kinds` |

## Decisions (B-rows)

| # | Decision | Why | Owner check |
|---|---|---|---|
| B-1 | W0 edits two lines of `tests/events/test_kinds.py`, which W0 does not own: `test_the_m1_file_holds_exactly_the_kinds_of_0005` now compares only the kinds whose piece is `M1` with 0005, and `test_a_later_piece_adds_kinds_...` compares with the real files' kinds instead of 0005's | Both compared *every* registered kind with 0005, so the first later `kinds.d` file (M2b's, §4) broke them, against `kinds.py`'s own rule that a later piece adds a file of its own. The tests' intent is kept. Precedent: L-55 / B-36 (M2a narrowed an M1 schema test the same way) | lead: approve, or have the architect own it |
| B-2 | W0 regenerated only the ten schema files §12 lists. `DSA_WRITE_SCHEMAS=1` also rewrote seven others with LF line ends; they were restored byte for byte (no content change) | W0 owns only the listed files | — |
| B-3 | `OutputEntry` is defined before `StepEnded` in `events/models.py` (§4 lists it after) | pydantic needs the field type defined first; the fields and names are §4's | — |

## Open items

## §13 live checks not run by this session
