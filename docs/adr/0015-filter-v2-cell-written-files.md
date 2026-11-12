# ADR-0015: What cloud models may see of the JSON files a cell writes (FILTER_V2)

| | |
|---|---|
| Status | Proposed (2026-11-12, the lead). Package M5-F merges into `milestone/M0` only after the owner accepts option A, B or C; under option D its rules are re-ruled |
| Date | 2026-11-12 |
| Decides | Whether FILTER_V2 may preview `result.json`, `spec.json` and `method_choice.json` to cloud models, and on what floor; and whether a model-written `report.md` may pass, secret-scrubbed only (M5-F ruling 23). Both revise M4a-D11; the first also narrows CONSENSUS D17's "≤ 20 masked rows" for files a cell writes |
| Sources | `docs/contracts/M5a.md` M5-D9, §7.7 and Revision 12's M5-F rulings 1 to 7, 11, 15, 17, 18, 19, 23 and 24 (branch `m5/wave1`); `docs/contracts/M4a.md` M4a-D10, M4a-D11, §6.2, §13.8 and Revisions 17-18; `docs/debate/CONSENSUS.md` D17; `docs/TRD.md` Data policy |

## Context

- **Today (M4):** under `cloud_ok` and `redacted`, a cell's `result.json`, `spec.json` and `method_choice.json` reach a cloud
  model only as `[metadata only: <kind>]`; under `local_only` they pass secret-scrubbed to local engines. M4a-D11 chose this
  "because the orchestrator cannot mask", and named its revision: "allow masked preview rows once a masking path outside the
  kernel exists". PII masking (presidio) runs only inside the kernel (M4a-D10), on text a cell prints. A file a cell writes and
  the platform collects goes to storage raw, so no masking ever touches it.
- **M5 needs these previews (M5-D9).** The critic, the reporter, the grounding judge and later steps must see a result's numbers
  to check it, report it and trace every number in a deliverable to a cell. With metadata only they are blind.
- **No masking path outside the kernel exists**, so FILTER_V2 cannot mask strings. It can only drop them, keep numbers, and
  rebuild keys. That is a new disclosure decision, so it needs this ADR, not a contract revision alone. M5a §15's "None is
  required" is withdrawn (Revision 12, M5-F ruling 4).
- **How the floor was found.** A design check, two independent reviews (security, and contract) and a drafter wrote the rules,
  taking the stricter option wherever the reviews disagreed. The lead accepted them with two overrides: previews of these files
  are not cut to 600 characters, because the filter already bounds them (ruling 17); and a platform check's fix-round message
  prints plan values, decision-table values and platform-computed counts bare under `cloud_ok` (ruling 18). The lead also ruled
  alone on items only one review raised, among them ruling 23.

## Decision (the floor M5-F builds)

**`local_only`:** these files stay secret-scrubbed and go to local engines only, now up to 24,000 characters (ruling 17).

**`cloud_ok`:**
1. Every string value becomes `"<value>"`, at any depth.
2. Numbers, booleans and null pass, except a value under a `pii`-flagged column name, which becomes `"<value>"`.
3. Keys: a flagged column name passes as written (column names are shown under `cloud_ok`, TRD); a flagged arm label becomes
   `lab_<hash>`; a key that looks like an identifier (`^[a-z][a-z_]{0,63}$`: lowercase letters and underscores, no digits) passes,
   so labels and names written as such keys (`control`, `welch_t`) are visible; any other key becomes `k<position>`.
4. Each array keeps at most 20 items; the whole preview stays within 4,000 characters and is always valid JSON.

**`redacted`:**
1. Only aggregates (`{title, values, n}` bundles and tables) that pass M4a's small-cell rule under the **producing** step's limits
   are kept: every `n` at least 10 and at most the producing step's profiled row count. A blind producer shows nothing: small
   data, an unprofiled input, no profiled input, a run input, or limits that could not be computed. At most 50 rows and 4,000
   characters. Strings, and any value under a flagged name, inside a kept aggregate become `"<value>"`.
2. Every other member is dropped, including any member under a `pii`-flagged key, and one constant marker says so (never a count).
3. Keys are rebuilt as under `cloud_ok`, except that a flagged column name becomes `col_<hash>`.

**Platform method records** (`tables.evaluate`'s `method_choice.json`, which the platform writes): shown whole under `cloud_ok`,
including the chosen method and its alternatives; under `redacted`, the values of `inputs` become `"<value>"` and every other field
passes.

**A model-written `report.md`** (ruling 23): a `report.md` from a step with no `sandbox.exec*` grant is shown, secret-scrubbed only
and up to 24,000 characters, under every policy, because that step's model saw only filtered values (M3b-D11's reasoning for
claim text).

## The residual

What can still reach a cloud model (the kernel path might mask 1 and 2, unverified for single words; M4a Revision 18 hides 5):

1. **Identifier-shaped keys a cell chose:** any lowercase text of letters and underscores up to 64 characters, such as
   `alice_smith` or a city.
2. **Personal data stored as numbers:** `pii.scan` reads only text, so it never flags number, boolean or parsed-date columns; a
   phone, card or customer number stored as a number passes under `cloud_ok`, whatever its key.
3. **More than 20 values of a column under `cloud_ok`:** the 20-item cap is per array, so a cell that splits values across
   several arrays or object members can show more, within 4,000 characters.
4. **An aggregate's `n` is the cell's own claim** (M4a §6.2). Under `redacted` a kept aggregate can still encode a value in an
   `n`, show sub-groups smaller than 10 under a larger `n`, or show an order statistic equal to one row's value. M4a lists this
   residual for kernel output as an open item (§13.8 item 8); it carries over to these files.
5. **One bit in a platform method record under `redacted`:** the record names the decision-table row it matched. For a
   small-data step that can reveal whether the outcome is severely skewed, which Revision 18 hides in that step's profile preview.
6. **A platform method record copies its inputs.** Today every shipped `tables.evaluate` step binds only the profile and the
   plan's parameters. A cookbook that bound a cell-written file or a run input there (`$steps`, `$run` and `$inputs` references
   read a file's JSON) would show its strings whole under `cloud_ok`. The lead adds a compile check that allows only `$profile`
   and `$params` in a `tables.evaluate` step's `inputs` (M5-3, in the next contract revision). M5a Revision 13 rules it as C013.
7. **A pre-registration value locked from a step's output** (added 2026-11-12 by M5a Revision 13, S2). A `$steps`-locked value,
   such as `cv_scheme: $steps.split.split_spec.scheme` (`ml/tabular_classification.md`), is written by that step's model or cell
   and copied into the plan's pre-registration when it locks. It then reaches later prompts (`# Pre-registration`, `# prereg`,
   the `prereg.deviate` approval text, the progress digest) and the deviation card unfiltered, under `cloud_ok` and `redacted`
   too. Revision 13 wraps and scans it as data, which guards against injection, not disclosure. No shipped locked value is free
   text today; M5-7's cookbooks may add some. The lead adds to option A a bound: M5-7 gives each such source a blocking platform
   check that admits only a closed set or a number, so no free text is locked.

## Options

- **A (recommended): accept the floor and residuals 1 to 7, with residual 6's compile check and residual 7's bound.** The
  critic, the reporter and the grounding judge see results' numbers, identifier-shaped labels and the platform's method names,
  never a cell's free strings (residual 7's bound keeps it so for locked values). On residual 5 the reviews split. One (R2)
  argued that the record is platform-computed and the selected test must reach the analyst anyway. The other (R1), which ruling
  19 took, said accepting it re-exposes what Revision 18 hides, so the decision is yours. For that decision the lead recommends
  accepting it, on R2's ground.
- **B: A, plus identifier-like strings and keys under `cloud_ok`** (`John`, `Yerevan`, `cust_00123` and `alice.smith` would pass).
  Previews read better, but first names, cities and customer ids reach cloud prompts unmasked, against D17's "masked".
- **C: A, but remove residual 5** by having the decision table read the redacted profile's nulls for small-data steps. This
  changes method choices for small-data steps (an M4a revision, reviewed by the methodologist).
- **D: keep M4a-D11 as it is.** No previews of these files, and no model-written `report.md`, under `cloud_ok` and `redacted`.
  M5's critic and reporter see metadata only, grounded reports carry fewer traced numbers, and M5-F's rules are re-ruled.

A later option, for any of these: a masking service outside the kernel (presidio on the host or in its own container), which
would let masked strings and rows through as D17 describes.

## Consequences

- M5-F merges only after the owner accepts A, B or C, and only together with M5-R (ruling 15), in one drained deploy.
- Under A and C, free string values in results are hidden; cookbook result templates should carry reportable values as numbers in
  `{title, values, n}` aggregates (M5-1 ruling 14's named gap).
- `dsa replay --audit` of a run recorded before FILTER_V2 or before M5-1's charter edits diverges at its first affected preview
  or model call (ruling 24).

## Follow-ups

- On the owner's answer: set Status, record the decision row in `docs/notes/DECISIONS.md`, and state the accepted residual in
  M5a §7.7 (Revision 12, M5-F rulings 3 and 19).
- Residual 6's compile check (M5-3), in the next M5a revision.
