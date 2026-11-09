# Codebase review plan (proposal)

> Status: **proposal**, written 2026-11-10 by an independent reviewer (Fable). Nothing here is decided. It changes no
> CONSENSUS decision (D1-D22) and no accepted ADR; where a change would touch one, the text says so.
> Companion: [`guardrails.md`](guardrails.md). Paths are relative to the repo root `A:/DS_Agents/app`.

## 0. Summary

The project has a strong review *design* (adversarial per-work-package review, a six-lens milestone review, a verified
findings table) and a weaker review *practice*: the milestone review workflow has run once (M0); since then reviews have
been single-reviewer passes recorded as rows in notes, with finding ids that already collided once. Three gaps matter most:

1. **No finding ledger.** Findings live in five note files and `DECISIONS.md` under per-milestone `B-` numbers that restart
   or collide (`docs/notes/DECISIONS.md` L-70: "B-46 (first logged as B-20, which M2a already used)"). Nothing lists what
   is open across milestones. (§3)
2. **Review is diff-scoped only.** Both workflows review a diff or a work package (`.claude/workflows/review-milestone.js:61`,
   `build-milestone.js:151-155`). Defects that live *between* packages (B-48 "`orchestrator.serve()` wires no effect",
   B-51 "the core image ships only the intake charter", both found live, `docs/notes/M3b.md:30-33`) have no reviewer. (§2)
3. **The strongest check is ad hoc.** The practice that caught the worst bugs, an independent verifier reverting each fix to
   see a test turn red (L-66, L-70), is not a phase of any workflow and has no tool support (no mutation tool in
   `pyproject.toml`). (§4)

The plan below keeps what works (the M0 review table format, the per-WP review, the "live check fails but tests pass →
add the test first" rule of `docs/blueprints/SESSION_RUNBOOK.md` §5) and adds: a ledger, a review calendar per package and
lens, a definition of what a sweep produces, and a closure rule.

## 1. Terms

- **Lens**: one question asked of the code (for example "can this lose work on a crash?"). A review names its lenses.
- **Sweep**: a review of a whole package or the whole tree under one or more lenses, not tied to a diff.
- **Finding**: a defect a reviewer can point at (file and line) with a failure scenario. A claim without a location is a
  question, not a finding (the rule M0's review already applied, `docs/reviews/M0-review.md:5`).
- **Closure**: a finding is closed when a regression test exists that fails on the old code and passes on the new one, and
  an independent reader has seen both states (L-66's practice), or when the owner or lead records "accepted" with a reason.
- **Guarantee-carrying module**: a module whose bug would weaken a CLAUDE.md guarantee (list in §2.2).

## 2. What gets reviewed, when, by which lens

### 2.1 Three cadences

| Cadence | Scope | Trigger | Who | Output |
|---|---|---|---|---|
| **Per work package** (exists) | the WP's owned files | `build-milestone` Review phase | the kind's reviewer (`build-milestone.js:102-103`) | REVIEW verdict; findings → ledger |
| **Per milestone** (exists on paper, run once) | `git diff <base>...HEAD` | before sign-off | `review-milestone` or, under budget, one `dsa-reviewer` plus one verifier (§4) | `docs/reviews/M<n>-review.md` |
| **Periodic sweep** (new) | one package or one lens across the tree | calendar (§2.3) or a trigger (§2.4) | the lens owner (§2.2) | `docs/reviews/sweep-<date>-<scope>.md` |

The per-milestone review today is done by the lead with "one dsa-reviewer" (L-55, L-56, L-58, L-60) because the
multi-agent workflow was cut for usage (L-45, L-46; `docs/notes/M2b.md:5`). That is a reasonable budget call, but its
output never reached `docs/reviews/` (only `M0-review.md` exists there; `git log -- docs/reviews` shows one review commit).
Rule: **whatever the review method, the record goes to `docs/reviews/`** in the M0 table format, so `docs/reviews/README.md`
stays true.

### 2.2 Lenses and the packages they apply to

Each lens has one owning agent type and a short question list. A sweep report names the lens, the questions asked, and
for each question: clean, finding ids, or not checked (with why).

| Lens | Question list (the reviewer must answer each) | Owner | Packages where it is mandatory |
|---|---|---|---|
| **Correctness** | Does the code do what the contract says, at the edges (empty, maximum, unicode, concurrent)? Are error paths typed and surfaced (CLAUDE.md "Errors are explicit")? | `dsa-reviewer` | all |
| **Crash safety** | kill -9, lease loss, sleep, Docker restart at every write boundary: is work lost, duplicated or re-charged? Is every external write behind the outbox? | `dsa-reviewer` | `engine/`, `events/`, `budget/`, `outbox.py`, `gateway/outbox_consumer.py`, `sandboxd/` |
| **Security** | the `dsa-security-auditor` list (`.claude/agents/dsa-security-auditor.md:10-14`) plus: what untrusted text reaches a prompt, a card, a file name, a shell? | `dsa-security-auditor` | `engine/runtime.py`, `engine/protocol.py`, `tools/`, `policy/`, `llm.py`, `redact.py`, `gateway/`, `sandboxd/`, `kernel_agent/`, `images/`, `compose.yaml`, `.claude/settings.json` |
| **Contract drift** | For every model, route, event kind, SQL object and CLI command in `docs/contracts/M<n>*.md`: does the code match name, field, type and semantics? Are amendments ("dated paragraphs", L-73) reflected? Are schemas and goldens regenerated and compared? | `dsa-reviewer` (+ `dsa-architect` for rulings) | all, at milestone close |
| **Test quality** | Can each test fail? (seeded-flaw check: revert the fix, or mutate one operator.) Hermetic? Timing-sensitive? Does it assert behaviour, not source text (M0 #19, #20)? Is every acceptance row covered by a named test (as `tests/security/test_suite_shape.py:22-68` does for A8)? | `dsa-test-engineer` | all |
| **Dead code and drift** | Unused modules, prototypes still imported or collected, settings read by nobody, event kinds emitted by nobody, docs that name files that no longer exist | `dsa-docs-keeper` | tree-wide |
| **Methodology** | the `dsa-ds-methodologist` list | `dsa-ds-methodologist` | `cookbooks/`, `skills/`, `checks/`, report templates |
| **UX** | the `ux` dimension of `review-milestone.js:22` | `dsa-ui-builder` | `gateway/cards.py`, `gate_cards.py`, `api/static/` |

The **security lens is mandatory for the backend packages listed**, not only for `infra` WPs. Today the reviewer for a
`backend` WP is `dsa-reviewer` (`build-milestone.js:102`), so `engine/runtime.py` (where injected text meets the model) and
`policy/data_policy.py` (the egress filter) get a security read only if `review-milestone` runs its `security` dimension,
which it has not since M0.

### 2.3 Calendar

| When | What |
|---|---|
| Every WP | per-WP review (exists) |
| Every milestone close | contract-drift sweep of the milestone's contract files; the per-milestone review record |
| **Before each milestone's live acceptance** | crash-safety sweep of any guarantee-carrying module the milestone touched (this is where B-48 and B-51 would have been found: "what does the orchestrator actually wire?") |
| **After M4 signs off, then every two milestones** (M6, M8, M10) | whole-tree sweep: security (all listed packages), test quality (a sample of 10% of test files chosen by a seeded random draw, plus every test added under a fix), dead code |
| **Quarterly once the product runs daily** | security sweep plus a dependency and image refresh review (`uv.lock`, image digests, `docs/TRD.md` "Pinned versions") |
| **On trigger** (§2.4) | the lens the trigger names |

### 2.4 Triggers for an unscheduled sweep

- A live check fails while tests pass (runbook §5 rule) → test-quality sweep of that package.
- A `security.injection_suspect` event in a real run → security sweep of the tool that produced the text.
- A finding of severity critical anywhere → crash-safety and security sweep of the same package.
- A flaky test is seen twice (§5) → test-quality sweep of that file.
- A contract amendment after freeze → contract-drift sweep of the files the amendment names.

## 3. The findings ledger

One file, `docs/reviews/LEDGER.md` (or `ledger.jsonl` with a rendered table, if the lead prefers machine-readable rows).
Every finding from every source (per-WP review, milestone review, sweep, live check, owner report) gets a **global id**
`F-<nnnn>` that never restarts. The per-milestone `B-` rows stay as they are (history), each linking to its `F-` id.

Columns: id · date · source (review record or note) · severity · file:line at the time · one-line title · state · closure
evidence (test id, commit) · owner (agent type or lead) · guarantee touched (one of CLAUDE.md's bullets, or none).

States: `open` → `fixed-unverified` → `closed` (verifier saw red then green) | `accepted` (lead or owner reason) |
`duplicate-of F-n` | `invalid` (reason).

Rules:
1. No finding is `closed` without a named test and a verifier note. `fixed-unverified` is allowed for one milestone.
2. A milestone does not sign off with an `open` critical or major on a guarantee-carrying module. (Today: the Close phase
   commits even when `unresolved` is non-empty, `build-milestone.js:214-215, 244-250`; the runbook's definition of done
   asks for "no open critical/major findings", §4, but nothing enforces it.)
3. The ledger's open count by severity is printed in every milestone note.
4. Known limits accepted by ruling (for example L-66's "a retry whose model rewords any byte of the args is a new write
   under the same approval", `docs/notes/M3b.md:35`) are ledger rows in state `accepted` with a revisit milestone, so they
   cannot be forgotten. Today they are sentences in notes.

Seed the ledger from: `docs/reviews/M0-review.md` (40 rows), the `B-` rows of `docs/notes/M2a.md`, `M2b.md`, `M3b.md`,
`docs/contracts/M4b.md` and `DECISIONS.md` (129 `B-` mentions across 9 files), and the open items B-50, B-51 and the
`F-01`..`F-10` research findings of `DECISIONS.md` ("Open findings").

## 4. The verifier phase (make the best practice a step)

Evidence that it works: L-66 ("an independent verifier that reverted each fix to see a test turn red … caught one approval
paying for two external writes"), L-70 ("the lead's own mutations … turned 1 and 5 tests red"), L-71 (a flaky failure
measured 5/20 vs 4/20 before being blamed). Evidence that it is optional today: L-67 ("no independent verifier ran before
the budget stop"), and neither workflow has such a phase.

Proposal, for `build-milestone` (a workflow change, no CONSENSUS impact):
- After each fix round, a **Verify-fix** agent (fresh context, read-only tools, `dsa-test-engineer` or `dsa-reviewer`)
  receives only the finding and the test id. It checks out the pre-fix state of the owned files in a scratch copy, runs the
  test (must fail), restores, runs again (must pass), and reports. A fix whose test passes on both states is not a fix.
- For guarantee-carrying modules, add a **mutation floor**: the verifier applies three hand-chosen mutations to the fixed
  function (drop a guard, flip a comparison, remove an `await`) and reports how many tests turn red. Zero red is a finding
  (test-quality lens). This is what L-58 and L-61 did by hand ("44/45", "354/354"); no tool is configured, which is fine for
  a floor of three.
- Budget rule: the verifier is the **last** thing cut, after parallelism and after extra finder rounds. Cutting the
  multi-agent review (L-45) was right; cutting the verifier would have hidden L-66's double write.

## 5. Flaky tests

Today: B-50 fails about one run in five (`docs/notes/M3b.md:32`); `tests/gateway/test_app.py::test_a_stale_previous_heartbeat…`
"failed once under a concurrent suite" (L-61). Both are tracked as prose. No marker, no register, no deadline.

Proposal:
- A `flaky` row kind in the ledger with: test id, first seen, failure rate measured (n of N, as L-71 did), suspected cause,
  deadline (one milestone).
- No automatic re-run in CI that hides a failure. If a re-run policy is ever added, the first failure still writes a line.
- A flaky test on a guarantee-carrying module (B-50 is on the fork memo) counts as a major finding, because a race in a
  test often is a race in the code.

## 6. What a sweep produces

`docs/reviews/sweep-<YYYY-MM-DD>-<scope>.md`, one page or two:

1. Header: scope (packages, commit sha), lenses, who, effort spent.
2. The question list of each lens with a one-word answer per question (clean / F-ids / not checked, why).
3. The ranked findings table in the M0 format (`docs/reviews/M0-review.md:7`): #, severity, file:line, title, failure
   scenario, fix. Each row gets its `F-` id in the ledger the same day.
4. "Not verified": what the reviewer could not reach (needs Docker, needs the owner, needs a key).
5. Verdict: ship / fix first, and which rows block.

The report is written **by the reviewer**, not by a docs keeper from JSON, so the scenario text is the reviewer's own
(M0's `review-milestone` hands JSON to `dsa-docs-keeper`, `review-milestone.js:87-89`; fine for a table, but the reviewer
should sign the record).

## 7. Ranked proposals

| # | Severity | Proposal | Evidence | Lands |
|---|---|---|---|---|
| RP-1 | high | Create the global findings ledger (§3) and seed it; sign-off rule 2 enforced in `build-milestone` Close | `DECISIONS.md` L-70 (id collision); `docs/reviews/` has one file; `build-milestone.js:214-215` logs unresolved and still closes | M6 process (docs + workflow); seed now |
| RP-2 | high | Make the verifier a workflow phase with the mutation floor (§4) | L-66, L-67, L-70; no mutation tool in `pyproject.toml` | M6 (workflow change) |
| RP-3 | high | Integration ("what is wired?") sweep before each live acceptance (§2.3) | B-48, B-51 (`docs/notes/M3b.md:30-33`) found only live | from M4b's acceptance on |
| RP-4 | medium | Security lens mandatory for the listed backend packages regardless of WP kind (§2.2) | `build-milestone.js:102` (backend → `dsa-reviewer` only); `review-milestone` not run since M0 | M5 build (prompt-side packages land there) |
| RP-5 | medium | Every review record to `docs/reviews/`, whatever the method (§2.1) | `docs/reviews/README.md` promise vs one file | now |
| RP-6 | medium | Flaky register with measured rates and a deadline (§5) | B-50; L-61 | now |
| RP-7 | medium | Test-quality sweep sampling 10% of test files per whole-tree sweep; "can it fail?" check | M0 review #17, #19, #20; L-70 "largely self-confirming"; `docs/notes/M3b.md:34` | M6 |
| RP-8 | low | Dead-code lens: `prototypes` is in `testpaths` and `pythonpath` (`pyproject.toml:60-62`) and runs in CI forever; decide which prototypes stay (ADR-0001 Follow-up 6 deleted one, L-48) | `pyproject.toml:60-62`; L-48 | M6 |
| RP-9 | low | Reviewer signs the sweep record (§6) | `review-milestone.js:87-89` | with RP-5 |

## 8. Open questions

- Does the lead want the ledger in Markdown (readable in a diff) or JSONL (countable)? Both work; JSONL needs a 20-line
  render script, which would be a new file under `scripts/`.
- Which modules are "guarantee-carrying" is my list (§2.2 crash-safety and security rows). The architect should confirm it
  against the CONSENSUS decisions, and it should be a list in the ledger file, not in a reviewer's head.
- Should the periodic sweep count against the usage budget of the milestone that is running, or have its own line? L-45/L-46
  show that anything without its own line gets cut first.

## 9. Not verified

- Whether any review record for M1-M4 exists outside `docs/reviews/` and the notes (for example in a worktree or a chat
  transcript). I searched `docs/reviews/` and the notes only.
- Which prototypes remain under `prototypes/` and whether all are still collected (I did not list that directory).
- Whether GitHub branch protection requires CI on `main` (a repository setting, not visible in the tree).
