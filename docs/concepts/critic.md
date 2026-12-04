# The critic and the report gate

The agents that write a plan, the code and the report are not the ones that judge them. An independent critic reviews
the work in three passes, and deterministic checks run before any model judgment. Before a deliverable reaches you, a
report gate shows what the critic cut.

## Deterministic checks first

Every step declares acceptance checks by id (`schema.*`, `dq.*`, `stat.*`, `leak.*`, `model.*`, `report.*`, ...), each
with an `on_fail` policy (`retry`, `degrade`, `gate`, `abort`, `warn`). Platform checks live in
`src/ds_agents/checks/`; pack checks live beside their skill pack in `skills/<pack>/checks/` and run inside the
kernel. The report checks matter most for trust (`src/ds_agents/checks/report.py`):

| Check | Fails when |
|---|---|
| `report.numbers_traced` | a number in the report cannot be matched to an artifact value, a parameter or the pre-registration |
| `report.citations_resolve` | a claim's citation does not resolve to an evidence item |
| `report.claims_cited` | a claim of kind number, fact or method has no source |
| `report.prereg_adherence` | a confirmatory report does not restate its pre-registered metric, α and correction |
| `report.limitations_present` | the "Assumptions and limitations" section is missing, or omits rows viewed before the lock |

A failed check sends the step back for a bounded retry with the check's message, not to a human.

## Three passes

From the critic's module, `src/ds_agents/agents/critic.py`, and [SPEC §9](../SPEC.md#9-review):

1. **Plan.** Methodology, pre-registration completeness, CV and leakage design, power, side effects. Runs before the
   plan gate on T2 and above.
2. **Results.** After the checks, a judge scores the step's outputs against the pack's rubric. Rows the judge reports
   it could not see make the verdict `unreviewed`, never `pass`. Scoring uses exact fractions, not floats.
3. **Grounding.** Every claim and number in the deliverable is checked against the artifacts and the evidence. A number
   that does not trace is cut from the report and listed; a claim whose sources do not support it is marked
   `unsupported`; a claim the judge could not decide is `unjudged`.

The critic should run on a different model family from the writers. The engines snapshot tells it which families are
bound; when the judge shares a family with a writer, a diversity banner says so.

## The report gate

After grounding, the report gate shows a one-line summary built by `report_prompt` in
`src/ds_agents/engine/state.py`, of the form:

```text
Report: 0 numbers cut, 0 claims unsupported, 0 unjudged, 0 citations unresolved; status pass
```

The status is `pass`, `attention` or `unreviewed` (`GroundingVerdict` in `src/ds_agents/checks/models.py`).

When the grounding pass finds a conflict the report hid, or a degradation banner the report did not state, those counts
are added to the line. The gate auto-approves only when the critic passed; otherwise it stays open for you. The demo
chain harness (`tests/live/test_chains.py`) refuses to approve any report gate whose line is not all zeros.

## A known gap

The critic is not yet as strict about itself as it is about the writers. In the C1 demo runs the results critic could
end `not_reviewed` (it reported evidence it had not seen), and the grounding judge could leave claims unjudged, without
the report gate treating that as a named degradation. In the completed A/B demo run the grounding judge left four claims
unjudged (the two arms' rates and sizes), and the report gate was approved on its default after a human read it. This is recorded as the **critic gap** in
`docs/notes/DECISIONS.md` (L-168) and is the first item to fix when work resumes. The chain harness now requires every
judged claim to be `supported` and zero `unjudged`, so a chain cannot pass on this gap.

Next: [replay and determinism](replay.md).
