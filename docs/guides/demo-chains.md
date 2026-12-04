# Run the demo chains

The demo chains are five end-to-end jobs that exercise the whole system on data whose answer is known in advance. They
were the acceptance test of checkpoint C1 ([ADR-0019](../adr/0019-checkpoint-c1-portfolio-pause.md), item 2): each must
run live, produce a deliverable in which every number traces to a cell or a citation, and replay identically.

`scripts/demo_chains.py` runs them against a live stack and audits each completed run with `dsa replay --audit`.

## The chains

| Chain | Request | What it proves | Checked by |
|---|---|---|---|
| (a) T1 smoke | "plot sales by month" on one small CSV, and "is the mean of B different from the mean of A?" on another | the T1 path: profile, chart and test, no planner model | `tests/live/test_smoke_t1.py`: twelve monthly totals in the chart, a paired t test with the known mean difference |
| (b) `ab_readout` | "Did B lift conversion over A?" on 4,000 users per arm | a pre-registered A/B readout, locked at the plan gate | method is `two_proportion_z`; the estimate equals the generator's oracle within 1e-9 |
| (c) `churn_classifier` | "Predict whether a customer churns ... evaluate on held-out data" | a classifier whose holdout is scored exactly once against a pre-registered fingerprint | `n_scorings == 1`; ROC AUC above 0.5 and not above the data's oracle AUC plus 0.05 |
| (d) `vault_grounded_test` | "Do arms a and b differ in the mean of y? Ground the choice of test in my vault's notes" | a method choice grounded in the Noetrix vault, then run in a kernel | method is `welch_t` (never `student_t`); the mean difference within 1e-4 of truth; a supported claim cites a vault item (`nx…`) |
| (e) `argus_literature` | a literature review of double machine learning | a vault gap topped up by an ARGUS research run, imported as evidence and cited | a supported claim cites an ARGUS finding (`ar…`) |

The data is generated, never downloaded (`tests/live/chain_data.py`):

- (b) uses the bench generator `bench/generators/ab_conversion.py` with seed 21 (10% against 12% conversion).
- (c) draws a churn table from a logistic model with fixed coefficients (seed 20261130, 1,200 rows) and computes the
  ROC AUC of the true probabilities as the ceiling a fitted model should approach.
- (d) uses the committed trap fixture `tests/fixtures/stats/trap15.csv`: unequal group sizes and spreads, where Welch's t
  is right and Student's t is the trap.

## Before you run

- The stack is up (`docker compose -p dsagents up -d`) and `dsa doctor` passes.
- Noetrix and ARGUS are running for chains (d) and (e). `dsa doctor` reports them as `warn`, not `fail`, when they are
  down, so the script still starts; those two chains then fail at their citation assertions.
- A model provider is configured in the active engines profile.
- The chains create a project `demos` with policy `cloud_ok` if it does not exist (`DSA_CHAINS_PROJECT` picks another).
  A `local_only` project is refused, because its downloads are withheld.

!!! warning "Reference-machine paths"
    The live tests read the console's sign-in settings from the reference checkout's env file, and chain (a) reads its
    two CSVs and `truths.json` from a local session folder that is not in the repository (`LIVE_ENV` and `SESSION_DIR`
    in `tests/live/test_smoke_t1.py`). On another machine, point those constants at your own files, or skip chain (a)
    with `--skip-smoke`.

## Run

```bash
python scripts/demo_chains.py                 # doctor, chain (a), chains (b)-(e), replay audits
python scripts/demo_chains.py --skip-smoke    # chains (b)-(e) only
python scripts/demo_chains.py -k "b or d"     # a pytest -k expression over the chain tests
```

The script spends real model budget. For scale, the C1 demo work from 2026-12-01 to 2026-12-04 spent 8.13 USD over 20
runs in the demo project, failed attempts included, and the completed literature chain cost 0.095 USD
(`docs/notes/DECISIONS.md`, L-168).

## What the harness does on your behalf

The tests start each run through the console API exactly as the console's New screen does, then poll it:

- **The plan gate** is approved.
- **Questions** are answered from each chain's fixed table (for example `arm_column: arm`, `control_arm: A`). A
  question about an evidence conflict takes its documented default, and that is recorded. Any other question fails the
  chain: nothing is guessed.
- **The report gate** is approved only if its line reads
  `0 numbers cut, 0 claims unsupported, 0 unjudged, 0 citations unresolved`. Any other gate kind fails the chain.
- **The deliverable** is fetched through its signed download URL, and every claim the grounding critic judged must be
  `supported`.

Each chain writes `var/chains/<chain>.json` (`DSA_CHAINS_OUT` moves it) with the run id, final status, banners, the
decisions taken and, when the chain stopped early, why. A chain that stops early also cancels its run, so nothing is left
waiting at a gate. The record never stores a URL or a quote.

## Reading the summary

After pytest, the script runs `dsa replay <run> --audit` in the orchestrator container for every completed chain and
prints one block per chain:

```text
chain                status     run
ab_readout           completed  run_...  <the audit's last line: its counts>
                     decision: plan gate: approve
                     decision: report gate: approve
```

- `status` is the run's final status; anything but `completed` fails the chain.
- The audit column is the last line of `dsa replay --audit`, which holds its counts. A non-zero exit (a divergent
  request or artifact, an attempted provider call, or nothing compared) fails the chain.
- `decision:` lines list every gate approved and every conflict default taken.

The script ends with `all chains passed` and exit 0, or `failed: <chain>: <stage>, ...` and exit 1.

## The recorded C1 results

These are the runs that closed checkpoint C1, driven through the same console API before this script existed
(`docs/notes/DECISIONS.md`, entries L-167 to L-169). Figures are as recorded on those dates.

| Chain | Run (live image) | Outcome | Replay audit |
|---|---|---|---|
| (a) | every deploy | the T1 smoke test passed 2 of 2 after each deploy | — |
| (b) | `run_01M8Z9T62RC94ZR9TVKJX18QJT` (`m7-b5b5c85`) | `two_proportion_z`; estimate 0.02175, equal to the bench truth; every memo number traced | 31/31 requests, 12/12 artifacts |
| (c) | `run_01M8ZQ5KH4PF4FW92JWNCTRXAG` | holdout scored once with the pre-registered fingerprint; ROC AUC 0.762 against an oracle of 0.8047; the model card's numbers all traced (0 cut, 0 unsupported, 0 unjudged) | 106/106, 42/42 |
| (d) | `run_01M90C1VHC8GFS7BHBTJ8PR7P4` | Welch's t, p 0.5398, mean difference 0.713 (95% CI −1.714 to 3.141); cites vault item `nx002`; 11 of 11 claims supported | 94/94, 15/15 |
| (e) | `run_01M90NWNK0X2FVERKSMMGCZ5RV` (`m7-516815f`) | vault gap, so ARGUS ran; the brief cites `ar001`, `ar002`, `nx001`, `nx002`; 4 of 4 claims supported | 30/30, 10/10 |

Getting there took several failed runs per chain, and the decision log keeps each one with its cause: a masked checks
line, guessed field names, a step budget spent across retries, a draft cookbook the planner could not select. Those
failures are why the cookbooks and checks now name every field they expect.

Two findings from these runs are open: the **critic gap** (see [the critic](../concepts/critic.md#a-known-gap)) and, in
chain (c), the logistic baseline beat the tuned model on the holdout, which the model card could not report because
that field was withheld from its input.
