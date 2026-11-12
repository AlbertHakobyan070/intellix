# ADR-0013: The skew flag before the lock reads within-arm shape, not the pooled outcome

| | |
|---|---|
| Status | Accepted (2026-11-10, the lead; `docs/notes/DECISIONS.md` L-86). M4b-D18 stands as written until package M4-7s lands the change (M4b Revision 17) |
| Date | 2026-11-10 |
| Decides | How `profile.outcome.skew_severe` is computed for an unpaired design, and the wording of M4b-D18's outcome-blind rule (`docs/contracts/M4b.md` §0 D18, §7). The paired rule, the cut of 2, the field, its type, the JSON schema and every decision-table row are unchanged |

## Context

- The profiler runs **before** the pre-registration lock. `stats.test_selection`'s table
  (`skills/stats.test_selection/tables/test_selector.csv`) reads one shape flag from it, `profile.outcome.skew_severe`.
  With `profile.n_min < 30` the flag decides `cont2` (Welch) against `cont2_small_skew` (Brunner-Munzel),
  `cont2_tiny_skew` (studentized permutation Brunner-Munzel below 10) and `contk_small_skew` (Kruskal-Wallis).
  Count and ordinal rows match `*` on the flag, so for them it is informational only.
- Today (`images/ds-py/dsa_kernel/design.py`, `_skew_severe`, `_long`, `_wide`): `skew_severe` is
  `|G1| > 2` (Fisher's bias-adjusted G1, `scipy.stats.skew(bias=False)`) on the **pooled** outcome over all arms for an
  unpaired design, and on the within-unit differences for a paired two-arm design. It is null below 5 values (Dalen's
  bound makes `|G1| > 2` unreachable at n <= 4), for a numerically constant sample, and for a non-finite G1.
- M4b-D18 calls the profile outcome-blind: "it holds no statistic of the outcome conditional on an arm or any other
  grouping", and says G1 "carries no effect estimate" because it is location- and scale-invariant.
- A methodology review found the defect. Under an alternative the pooled outcome is a mixture of the arms, so a location
  shift between arms changes pooled G1. The effect therefore steers which row fires: a data-dependent test choice made
  before the lock, in the direction of the effect. The invariance D18 relies on holds for one sample, not for a mixture.
  The cookbook already admits this as a limitation (`cookbooks/stats/hypothesis_test.md`, the "not independent of the
  effect" paragraph, and the `pooled skew` limitation line enforced by `stat.assumptions_logged`).
- An `adr-panel` run produced three proposals (arm-mean residuals with scipy's G1; pooled within-arm k-statistics, G1_w;
  arm-median residuals) and three independent judges re-ran them. This ADR follows the judges' corrections.

## Decision

1. **Unpaired designs (long form with an arm column, or wide form read unpaired), numeric outcome with more than two
   distinct non-null values:** `skew_severe = |G1_w| > 2`, where G1_w is the pooled within-arm skewness:
   - Eligible arms `A` are the arms with **at least 3** non-null values. Arms with 1 or 2 values carry no shape
     information; they are left out of G1_w and still count in `arms.counts` and `arms.n_min`.
   - For each eligible arm i, with n_i values and `d = y_i - mean(y_i)` (centred **first**):
     `k2_i = n_i/(n_i-1) * mean(d**2)` and `k3_i = n_i**2/((n_i-1)(n_i-2)) * mean(d**3)`
     (Fisher's unbiased k-statistics; equal to `scipy.stats.kstat` in exact arithmetic).
   - `k2_w = sum_i (n_i-1) k2_i / (N_A - |A|)` (the within-arm variance), `k3_w = sum_i (n_i-2) k3_i / sum_i (n_i-2)`,
     `G1_w = k3_w / k2_w**1.5`, with `N_A = sum_i n_i` over `A`.
   - Null when `N_A < 5` (the Dalen gate, as today), when `k2_w` is numerically zero (every eligible arm constant:
     `k2_w <= (1e-9 * max(1, max_i max|d_i|))**2`, the existing `_CONST_TOL` scale), or when G1_w is not finite.
   - **Do not call `scipy.stats.kstat` on uncentred values.** It works from raw power sums and cancels catastrophically:
     on one lognormal sample of 30 the raw ratio is 1.4242 at an offset of 1e4, 218.56 at 1e6 and -5.4e7 at 1e8, while
     the centred form equals scipy's G1 (1.4241098168) at every offset (check_g1w.py below; judge_build/verify2.py found
     the same, 175.4 at 1e6 on its sample).
2. **One arm or no arm column:** G1_w is Fisher's G1 of the values, identical to today (verified to 10 decimals at offsets
   0 to 1e8). Implement it as the same helper with one group, or keep `g1_or_none`; either way a test pins the identity.
3. **Paired two-arm design:** unchanged, `|G1| > 2` on the within-unit differences over complete pairs. Paired with
   k > 2: null, as today.
4. **Non-numeric outcomes** keep today's path: `skew_severe` null. The numeric guard must sit before any per-arm
   arithmetic in both `_long` and `_wide` (a literal port that casts string arms to float raises).
5. Only the boolean leaves the kernel cell. G1_w, the k-statistics, the arm means used to centre and the residuals are
   never stored, printed, logged or put in a prompt.
6. The cut stays 2 and the n >= 5 null gate stays. `profile.py`'s `__version__` goes from 1.0.0 to 1.1.0 so that the pin
   file's `profiler_version` separates the two rules on replay.

**New M4b-D18 outcome-blind sentence and skew clause** (replaces the first sentence through "so it carries no effect
estimate"; the rest of the D18 row is unchanged):

> **`DataProfile` v1 is outcome-blind for decisions: no field holds a location, scale, rate or rank statistic of the
> outcome conditional on an arm or any other grouping, and `outcome.skew_severe` and `arms.*` are unchanged when a
> constant is added to every outcome of one arm.** Arm sizes and pooled-outcome statistics are allowed, as
> `stats.test_selection` SKILL §1 defines them, because a decision table needs them before the lock; they are not
> effect-invariant (`outcome.min_expected_count` is Cochran's expected count from the pooled rate, which a binary effect
> moves, and the long-form outcome column's `numeric` summary is pooled over arms). In the wide layout … (unchanged).
> Before the lock `skew_severe` is a boolean only, for a numeric outcome with more than two distinct values:
> for an unpaired design `|G1_w| > 2`, G1_w the pooled within-arm skewness (each arm's Fisher k-statistics k3 and k2 of
> its own mean-centred values, over arms with at least 3 values, weighted by n_i - 2 and n_i - 1; the residual pooling of
> Rochon, Gondan & Kieser 2012's Strategy II with a degrees-of-freedom correction), which equals Fisher's G1 when there is
> one arm; for a paired two-arm design `|G1| > 2` on the within-unit differences over complete pairs, **the one allowed
> statistic that contrasts arms**, because the table's paired rows decide on the skew of the differences. Arm means are
> computed inside the cell only to centre, and never leave it. The flag is invariant to an additive shift of any arm; it
> is **not** invariant to arm-wise scale or shape, so a multiplicative effect or one dominant-spread arm can still move it
> (SKILL §1 names the limitation).

The invariance is stated for `skew_severe` and `arms.*` only. A wider claim ("no stored field changes") is false today:
on `revenue_int30.csv` with +1000 on arm b the outcome column's pooled mean goes 98.10 -> 598.10 and its std
138.14 -> 527.14, and adding 0.5 to one arm of an integer outcome changes `outcome.type` from None to `continuous`
(judge/goldens4.py, judge_stat/d18_fields.py).

## Evidence

All scripts are under `A:/DS_Vault/caches/tmp/claude/3aade6d28422c42d/7cb11e27-c4ec-410d-9f36-a76c7fa02c14/scratchpad/adr13/`
(written `adr13/` below), run with `uv run python` from `A:/DS_Agents/app`, seeds fixed inside each script. They are
scratch files, not committed; numbers below are their printed output. Monte Carlo SE of a rate near 0.05 is about 0.0034
at R = 4000 and 0.0015 at R = 20000.

**The defect (pooled G1 depends on the effect).**

| Case | Pooled | G1_w | Script |
|---|---|---|---|
| a = linspace(-1, 1, 80), b = linspace(-1, 1, 10) + c, both arms exactly symmetric; G1 at c = 0 / 4 / 6 / 10 | 0.000 / 1.895 / 2.203 / 2.395 (rule `cont2` -> `cont2_small_skew` between c = 4 and 6) | below 1e-15 at every c | golden_shift.py, adr_writer/check_g1w.py |
| `revenue_int30.csv`, + 1000 on every y of arm b | 2.957 -> 0.109 (`cont2_small_skew` -> `cont2`) | 3.1276 -> 3.1276 | adr_writer/check_g1w.py |
| Lognormal arms 15/15, common random numbers, share of replicates whose flag flips between shift 0 and d = 0.5 / 1 / 2 SD (R = 20000) | 0.139 / 0.309 / 0.468 | 0 (any invariant rule) | sim_flag.py |
| Same, arms 8/8 / 30/30 / 100/100 / 40/15 at d = 2 | 0.329 / 0.630 / 0.798 / 0.536 | 0 | sim_flag.py |
| k = 3, n = 15, one arm shifted, d = 0.5 / 1 / 2 | 0.130 / 0.315 / 0.527 | 0 | sim_flag2.py |

The pooled flag falls as the effect grows (lognormal 15/15: fires 0.550 at d = 0, 0.082 at d = 2, sim_flag.py), so large
effects on skewed small arms are routed to Welch, the weaker test there. Exact invariance of G1_w under common random
numbers was confirmed by a judge: 0 flips in 20,000 replicates at d = 1 and 3 for 15/15, 8/8 and 25/6 lognormal
(judge_stat/verify.py T4). One proposal's steering table for G1_w (sim_k3_steer.py) drew each shift with its own seed,
so its rates (0.619 / 0.619 / 0.638) show noise, not invariance; it is superseded by T4.

**Calibration: the cut of 2 keeps its meaning with no effect** (identical arms, R = 20000, judge_stat/verify.py T2):

| Null case | Pooled | G1_w |
|---|---|---|
| lognormal, k = 2, n = 5 | 0.269 | 0.300 |
| lognormal, k = 5, n = 5 | 0.497 | 0.505 |
| lognormal, k = 20, n = 5 | 0.860 | 0.828 |
| t3, k = 10, n = 8 | 0.157 | 0.160 |
| normal, k = 2, n = 5 | 0.0068 | 0.0155 |

The normal 5/5 excess routes symmetric tiny data to the permutation Brunner-Munzel row, which keeps its level.

**Two-stage type I error with the row as shipped** (flag and n < 10: studentized permutation Brunner-Munzel; otherwise
Welch; H0 identical arms; R = 4000, 499 permutations; judge/tiny_perm.py, output judge/tiny_perm.out). Over 18 cells
(lognormal sigma 1 and 1.5, exponential; arms 5/5, 6/6, 8/8, 9/9, 9/5, 5/9) the overall error is at most 0.0485 for
G1_w and 0.0498 for pooled; the conditional rate given a flag is at most 0.0632 for G1_w (exponential 5/9). A second
run (judge_stat/rest.py, rest.out) agrees: overall G1_w against pooled within 0.0017 at n < 10, with both signs. So
giving up the pooled selector's symmetry in the pooled sample (the Hogg, Fisher & Randles 1975 argument) costs nothing
measurable at the tiny row's sizes.

At 10 <= n < 30 with asymptotic Brunner-Munzel (sim_typeI_k3.py, R = 6000), G1_w's overall error was above pooled's in
all 16 skewed cells, by +0.0003 to +0.0037 (worst 0.0645 against 0.0623, exponential 10/25, where Welch alone is
0.0623). Each per-cell difference is inside Monte Carlo noise; the consistent sign is the evidence. Welch given no flag
reached 0.0963 (G1_w) against 0.0748 (pooled), lognormal sigma 1.5, 10/25: Rochon et al.'s conditional distortion.

**Power on lognormal arms, real routing** (judge_stat/rest.out, T6, R = 3000):

| Arms, shift | Pooled | G1_w |
|---|---|---|
| 15/15, d = 0.5 | 0.617 | 0.673 |
| 25/8, d = 0.5 | 0.600 | 0.652 |
| 8/8, d = 1 | 0.736 | 0.792 |

**Shipped fixtures and goldens: no `rule_id` and no flag changes.** G1 values, pooled -> G1_w (adr_writer/check_g1w.py;
judge/goldens4.py for the rest): `revenue_int30` and `trap14_phacking` 2.957 -> 3.128; `tiny_skew5` 2.861 -> 3.062;
`hetero_null55` 4.882 -> 4.314; `contk_small_skew_spreads` (contk_spreads.csv) 4.206 -> 3.809; `trap15` 0.120 -> -0.467;
`headers_free` 1.098 -> 1.166; `clustered_null` -0.032 -> -0.049; `count_zero_arm_unequal` 2.273 -> 2.093 (still true;
the count row reads `*`). Paired goldens are untouched by construction. The closest to the cut is `count_zero_arm_unequal` (2.093, routing unaffected); every continuous golden is at least 0.8 from it.

**Known limits, measured.**
- Scale effect (lognormal 20/20, arm b multiplied by 1 / 4 / 10): G1_w 0.633 / 0.659 / 0.686, pooled 0.636 / 0.736 / 0.760
  (judge_stat/verify.py T3). Less leak than pooled, not zero.
- Symmetric arms with unequal spreads, normal sd 1 x 40 against sd 4 x 15: G1_w 0.024, pooled 0.049 (judge/sens4.py and
  judge_build/verify.py, two runs: 0.025 and 0.0238). SKILL §1's "5.7 %" for pooled `|G1| > 2` on N(0, 1) x 40 against
  N(0.5, 4) x 15 is a pooled-rule figure; G1_w ignores the 0.5 shift by construction.
- Dominant-spread arm (judge/dominant_arm.py; re-run in check_g1w.py): a = 10 x (0, 1, 2, 3, 4, 6, 9, 14), own G1 1.169,
  plus k - 1 arms of linspace(-0.01, 0.01, 8): G1_w 1.653 / 2.025 / 2.614 / 3.697 at k = 2 / 3 / 5 / 10. No arm is
  severely skewed, yet the flag is true from k = 3. Pooled moments weight the widest arm's third moment by about
  sqrt(k).

**References** (checked by the panel, abstracts or summaries only unless stated):
- Rochon, Gondan & Kieser 2012, BMC Med Res Methodol 12:81 (PMC3444333; a judge fetched the text): Strategy II applies
  the pre-test to residuals pooled from both samples, each value minus its own sample mean. Overall two-stage error
  acceptable, conditional error distorted; they advise against pre-testing on formal grounds.
- Rasch, Kubinger & Moder 2011, Stat Papers 52:219-231, doi 10.1007/s00362-009-0224-x: pre-tests on the same data leave
  the final risks unknown; Welch unconditionally.
- Hogg, Fisher & Randles 1975, JASA 70:656-661: the attribution was checked on MaRDI; the claim that a selector symmetric
  in the pooled sample keeps a rank test distribution-free under the strong null comes from a secondary source and is
  **unverified** here. The tiny-row simulation above makes it immaterial for this decision.

## Consequences

Files that must change (none edited by this ADR; listed for the lead):

1. `images/ds-py/dsa_kernel/design.py`
   - A helper `g1_within(groups) -> float | None` implementing Decision 1 with centred closed forms, plus
     `_skew_severe` reading it (or taking the groups). About 15 lines; no new import.
   - `_long`, unpaired with an arm column: pass the per-arm arrays (grouped by the arm levels) instead of `y.to_numpy()`;
     only when `_numeric(y)`, else the path that gives null today. The no-arm-column branch is unchanged.
   - `_wide`, unpaired: pass one array per value column (NaN dropped) instead of `pooled`, under the same `numeric` guard.
   - `_outcome` keeps `num and distinct > 2` as the outer guard.
   - Module docstring lines 12-13: the D18 sentence above, short form.
2. `images/ds-py/dsa_kernel/profile.py`: `__version__` 1.0.0 -> 1.1.0. Then the image is rebuilt, `images.v1.json`
   re-pinned with the new `profiler_version`, and `tests/services/test_profiler.py`'s literal `"dsa_kernel.profile 1.0.0"`
   expectations (lines 465, 607 and the pins at 566, 705, 720) follow. The rebuild needs Docker, which the lead runs.
3. `contracts/schemas/data_profile.v1.json`: **no change** (the field has no description; type stays boolean or null).
   `contracts/golden/data_profile.v1.json`: no change; it is a schema golden with no data behind its `skew_severe: false`.
4. `tests/services/test_profiler.py` (M4-7p owner):
   - new: shift invariance. For each arm level of `revenue_int30`, `hetero_null55`, `contk_spreads`, `tiny_skew5` and
     c in (1e-3, 50, 1000): `outcome_and_arms` before and after adding c to that arm give equal `skew_severe` and equal
     `arms`. Compare the boolean, never G1 bit for bit (float drift up to about 4e-9 at shifts of 1e9);
   - new: one-arm identity, `g1_within([y]) == g1_or_none(y)` for y and y + 1e6 (catches the raw-kstat bug);
   - new: a string outcome with arms gives `skew_severe` null (long and wide);
   - new: all arms constant but different (a: 1, 1, 1; b: 2, 2, 2, 2) gives null (pooled gave false);
   - new: arms of 2, 2 and 4 values give null (the eligible values number 4 < 5);
   - new, documented limit: the dominant-arm case at k = 5 gives `skew_severe` true; the test pins it so a change is
     deliberate;
   - rename `test_revenue_int30_is_whole_numbers_so_type_none_and_the_pooled_skew_is_severe_for_int_and_float`
     (`within_arm_skew`); the comment at line 199 stays true (the unpaired reading of the paired fixtures keeps its
     flags). The raw `g1(pooled(...))` asserts at lines 134-138 test the helper on fixed data and stay.
5. `cookbooks/stats/goldens/`: no expectation flips. Add
   - `shift_invariant_skew.yaml`: inline a = linspace(-1, 1, 80), b = linspace(-1, 1, 10) + 10, expect `rule_id: cont2`
     (fails today: `cont2_small_skew`);
   - `revenue_int30_shifted.yaml`: `revenue_int30.csv` with + 1000 on arm b (a committed CSV with its generator, or inline),
     expect `skew_severe` true and `rule_id: cont2_small_skew` (fails today: `cont2`);
   - `tiny_skew5.yaml` line 1: "pooled G1 2.86" -> "within-arm G1 3.06".
6. `tests/fixtures/stats/gen_revenue_int30.py` docstring: add "within-arm G1 3.13". The paired generators' "pooled G1"
   docstrings are informational and may stay.
7. `skills/stats.test_selection/SKILL.md` §1, the `profile.skew_severe` row: "computed on the pooled outcome" -> the G1_w
   rule; "(it reads no outcome by arm)" -> "invariant to an additive shift of any arm; not to arm-wise scale or shape";
   null cases: fewer than 5 eligible values, every eligible arm constant, non-finite; the 5.7 % figure labelled as the
   pooled rule's, with G1_w's 0.024 beside it.
8. `skills/stats.test_selection/tables/test_selector.csv` and `test_selector.golden.json`: **no change** (the flag is a
   table input; its meaning is defined in SKILL §1).
9. The `pooled skew` limitation chain. The effect-dependence it discloses is removed for additive effects; a scale
   and spread dependence remains. Proposed, for the lead to confirm:
   - `cookbooks/stats/hypothesis_test.md` line 163: rewrite the "not independent of the effect" paragraph to say the
     unpaired flag is the within-arm skewness, invariant to a location shift, and still not independent of a
     multiplicative effect or unequal spreads; drop the 27 + 3 rows example (it is a pooled-rule example); bump the
     cookbook version with a changelog note.
   - `skills/stats.test_selection/checks/hypothesis_checks.py` (`POOLED_SKEW_RULES`, the R16 check at lines ~304-346) and
     `checks/test_hypothesis_checks.py` (lines 489-549): the required line's token changes from `pooled skew` to
     `within-arm skew`; the trigger stays (same three rules; unequal arms or k >= 3), because the remaining limits
     (dominant-spread amplification, Kruskal-Wallis liberal under unequal spreads) bite there.
   - `tests/test_cookbook_content.py:206`: keep "not independent of the effect" only if the new paragraph keeps that
     phrase for the scale case; otherwise assert the new wording.
   - `src/ds_agents/agents/charters/analyst.statistics.md:72`: same token and reason.
10. `docs/contracts/M4b.md`:
    - §0 D18: the sentence above.
    - §7 the `skew_severe` comment (lines ~804-814): "on the pooled values" -> the G1_w rule; and correct the null clause,
      which says "fewer than 3 values" while `_skew_severe` returns null below 5 (the code and the cookbook say 5).
    - §11 M4-7p acceptance: "pooled G1 2.96" -> "within-arm G1 3.13"; the paired fixtures' "pooled" figures are the
      unpaired reading and stay; add the invariance tests of item 4.
    - §11 cookbook goldens line ~1123: "pooled G1 2.86" -> "within-arm G1 3.06"; add the two goldens of item 5.
    - §13.12 (line ~1227) and the SKILL §1 handoff in §14 (lines ~1299-1314): "pooled outcome" -> the G1_w rule; the quoted
      pooled firing rates are kept as history of the pooled rule.
    - A revision entry, text to add: "**Revision N (date, the lead, ADR-0013).** M4b-D18 and §7: the unpaired
      `skew_severe` is `|G1_w| > 2`, the pooled within-arm skewness from centred per-arm k-statistics over arms with at
      least 3 values; one arm or no arm column is unchanged; paired is unchanged. `skew_severe` and `arms.*` are invariant
      to an additive shift of one arm (tested); pooled-outcome fields are not, and D18 no longer implies they are.
      `dsa_kernel.profile` 1.1.0. No table row, schema or golden expectation changes; two failing-today goldens are added."
11. `docs/TRD.md`: no section names the pooled rule (the profile is specified in M4b §7); nothing to update unless the
    lead finds a reference.

## Alternatives considered

Judges' scores are out of 10 (three judges, in their order).

| Option | Scores | Why not |
|---|---|---|
| Keep pooled G1 | none (the defect) | The effect steers the row: flip rates up to 0.80 at d = 2; lowest power of all candidates on skewed small arms. Its one advantage, the symmetric-selector property, shows no measurable gain at the tiny row's sizes |
| Max over arms of per-arm \|G1\| (arms >= 5) | rejected by all three proposals | A maximum over k statistics: on normal data it fires 0.022 / 0.096 at k = 2 / 10, n = 8 (sim_flag2.py) and 0.323 at k = 20, n = 5 (T2); MAX_ARMS is 20. Worst two-stage error (Welch given no flag up to 0.129). Arms below 5 vanish from it, which is gameable by trimming rows |
| G1 of arm-mean residuals with scipy's one-sample correction (proposal 1) | 5, 6, 4 | No correction for the k estimated means: G1 shrinks by about (n-2)/sqrt(n(n-1)) per arm, so at n = 5 it fires 0.139 against pooled 0.269 on lognormal 5/5 (T2) and starves `cont2_tiny_skew`. Its "<= 0.1 % false flags as k grows" was this shrinkage, not specificity. Its D18 wording ("no stored field changes") and field-by-field invariance test are false on the current schema. Its "no fixture flag changes" missed `count_zero_arm_unequal` (true -> false). G1_w is its corrected form |
| G1 of arm-median residuals (proposal 3) | 5.5, 4.5, 8 | Each arm keeps its mean-minus-median offset, which scales with its spread, so spread reads as skew: normal sd 1 x 15 against sd 4 x 5 fires 0.239 (pooled 0.147, G1_w 0.096); under a multiplicative effect it leaks more than pooled (0.805 against 0.760 at x10). A one-value arm contributes a structural zero and pads the n >= 5 gate. No published calibration. Its strengths (bit-identical shifts on integer data, cheapest code, the realistic `revenue_int30` + 1000 golden, the `profiler_version` bump, careful D18 scoping) are kept in this ADR |
| Pooled within-arm skewness G1_w (proposal 2) | 8, 7.5, 6 | **Adopted**, with the judges' fixes: centre before the k-statistics (the third judge's 6 is the raw-kstat cancellation, fixed here), the narrower D18 sentence, the numeric guard, arms >= 3 stated in D18 |
| Arm-standardised residuals | rejected in proposal 2 | Location- and scale-invariant, but cannot reach 2 at n = 5 per arm (0.000 on lognormal); flips three goldens (`hetero_null55`, `tiny_skew5`, `contk_small_skew_spreads`) |
| Medcouple or Bowley on arm-median residuals | rejected in proposal 2 | Need a new cut with no published equivalent of `|G1| > 2`; fire 0.220 / 0.516 on normal k = 2, n = 10; blind to the single outlier that breaks the t reference (`tiny_skew5` flips to `cont2`); degenerate under ties. No scipy medcouple |
| Drop the pre-test, Welch unconditionally (Rasch et al. 2011) | not proposed | A change to the table and the cookbook, not to D18. Recorded as an open question below |

## Follow-ups

- The implementer of item 1 reports the commit; the lead rebuilds `ds-py`, re-pins, and runs `dsa cookbook test
  stats.hypothesis_test` (pure half) with the two new goldens.
- Separate methodology ticket, same defect class, not decided here: `outcome.min_expected_count` uses the pooled rate,
  so a binary effect steers `bin2_sparse` (Boschloo) against `bin2` (z test): 1/20 against 1/20 gives 1.0, 1/20 against
  9/20 gives 5.0 on the shipped `design.py` (judge_stat/d18_fields.py). Cochran's definition is pooled under H0 by
  design; the ticket decides whether that is acceptable before the lock.
- Separate ticket: the long-form outcome column's pooled `numeric` summary mixes the arms before the lock. No table reads
  it, but the model can see it. Decide whether to null it for the outcome column, as the wide layout already does.
- Open question for the owner: keep the skew rows at all, or Welch unconditionally below 30 (Rasch et al. 2011).

## Open risks

- **Two-stage testing remains.** The flag is computed on the data it routes. Conditional error is distorted for every
  candidate (G1_w given a flag up to 0.063 at n < 10; Welch given no flag up to 0.096 at 10/25). Small, unbalanced,
  skewed arms that do not flag fall to a liberal Welch whatever the flag: exponential 5/25, Welch alone 0.097, two-stage
  about 0.09 for every rule (judge_stat/rest.out). This ADR removes the dependence on an additive effect, not the pre-test.
- **Scale and shape still move the bit.** A multiplicative treatment effect (the usual revenue case), unequal spreads, or
  one dominant-spread arm among k can set or clear the flag (numbers in Evidence). It is one bit about within-arm shape
  and spread; it carries no direction or size of a location effect. Under the pooled rule it carried a bit monotone in
  the effect.
- **The estimator is novel as a selector.** k3 and k2 are textbook; the (n_i - 2) and (n_i - 1) weighting and the ratio are
  the panel's construction, validated by simulation only (any convex weighting of unbiased k3_i is unbiased under a
  common shape). Rochon et al.'s Strategy II is the nearest precedent.
- **Slightly higher overall type I than pooled at 10 <= n < 30** on skewed nulls with unequal arms (+0.0003 to +0.0037 over
  16 cells, consistent sign).
- **Arms of 1 or 2 values are excluded silently** from the shape estimate. Trimming an arm to 2 rows removes it; at that
  size `n_min` already selects the tiny rows, where a lost true flag means Welch.
- **D18 now admits a computation by arm** (centring). The invariance tests, not prose, keep it from widening; a later
  change that stores any arm statistic must fail them.
- **Floating point:** the invariance is exact in arithmetic, not bit for bit (G1_w drifts in the last digits under
  non-integer shifts). Tests compare the boolean, on fixtures at least 0.8 from the cut.
- **Not verified:** the medcouple and robust variants were simulated with a naive implementation only; the
  Hogg-Fisher-Randles pooled-selector claim (secondary source); whether any doc outside M4b, SKILL §1, the cookbook and
  the charter quotes the pooled rule (the lead's grep should confirm before merge).

## Scripts

`adr13/` = `docs/adr/evidence/0013/` (copied from the panel's scratch folder as run; the scripts load `images/ds-py/dsa_kernel/design.py` by path and some name their old scratch location)

- Defect and steering: `golden_shift.py`, `sim_flag.py` (arg 20000), `sim_flag2.py`, `sim.py`, `sim_extra.py`.
- G1_w: `flags.py`, `identity.py`, `sim_k3.py`, `sim_typeI_k3.py` (+ `.out`), `sim_steer.py` (+ `.out`).
- Rejected variants: `sim_z.py`, `variant_e.py`, `hetero_k3.py`, `fixtures_flip.py`, `fixtures.py`, `fixtures_wide.py`,
  `wide_unpaired.py`.
- Judges: `judge_stat/verify.py` (T2-T6), `judge_stat/rest.py` (+ `rest.out`, `slow.out`), `judge_stat/d18_fields.py`,
  `judge/tiny_perm.py` (+ `.out`), `judge/sens4.py`, `judge/goldens4.py`, `judge/dominant_arm.py`, `judge/flags4.py`,
  `judge_build/verify.py`, `judge_build/verify2.py`, `judge_build/goldens_check.py`.
- This ADR's own check of the adopted formula: `adr_writer/check_g1w.py` (seed 20261110).
