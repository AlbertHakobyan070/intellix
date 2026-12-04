# Runbook: add one cookbook for one real problem

> Follows [`adr/0019-checkpoint-c1-portfolio-pause.md`](../adr/0019-checkpoint-c1-portfolio-pause.md): after the pause the
> catalogue grows one cookbook at a time, when a real problem needs it, never in waves. The format is
> [`../COOKBOOKS.md`](../COOKBOOKS.md); this page is the order of work. Never change a CONSENSUS decision on the way: that
> needs an ADR.

## 0. Do you need one?

Add a cookbook only if the problem cannot be met by an existing one.

- An existing cookbook with different `params` fits: use it. Open its file and read `match` and `params`.
- The problem is one extra check, table row or report line inside a cookbook that is otherwise right: change that cookbook
  and its pack (bump its version, step 9), do not add a second one.
- A different workflow, outputs or pre-registration is needed: add one. Check the catalogue (`../COOKBOOKS.md` section 10) for
  an entry already planned for it, and reuse its id.
- It needs a library or runtime the `ds-py` image lacks: stop. That is a separate, deferred item in the ADR; ask the owner.

## 1. Write the cookbook file

1. Create `cookbooks/<area>/<name>.md` for the id `<area>.<name>` (name `[a-z][a-z0-9_]*`).
2. Start from a neighbour in the same area, for example `cookbooks/stats/hypothesis_test.md` or
   `cookbooks/stats/ab_test.md`. Fill every required front-matter field of `../COOKBOOKS.md` section 1.1.
3. Set `status: draft` while you build. A draft never auto-selects. `digest` is never written by hand.
4. Write the body sections of section 1.3: one `### <step id>` per step, plus interpretation language and pitfalls.
5. Method choices come from decision tables (CSV, section 4), never from prose or code in the file.

## 2. The skill pack, only if needed

6. Reuse a pack in `skills/` first (list the folder). Add a pack only for a new decision table, check or template; follow
   `../COOKBOOKS.md` section 5. A pack imports nothing from another pack, only `skills/_shared`.
7. A new check goes in the checks library (section 6) and the pack's `checks/checks.yaml`, with its `checks/test_*.py`.
   Every number the cookbook reports must trace to a check, a table row or a citation. Cite a source for each
   non-obvious statistical rule.

## 3. Goldens and traps

8. Add `cookbooks/<area>/goldens/<name>.yaml` files (format: `../COOKBOOKS.md` section 8.1), listed in the front matter
   `goldens`. At least one known-truth golden (data from a generator with a seed, an expected effect and tolerance) and one
   trap golden (a planted fault a named check must catch). Pick the trap from `../EVALUATION.md` section 4 or add a row
   there with how it is planted. Set a `budget_max`.

## 4. Local checks

Set the temp variables to a folder on `A:`, as in the session runbook, and run from the checkout.

9. Bump `version` and add a `changelog` entry for any change to an existing cookbook (section 7).
10. Run the cookbook's own goldens and traps (the pure half; never `--live` here):
    `dsa cookbook test <area>.<name>`
11. Run the pack's checks, if you touched `skills/`: `python -m pytest -q skills`
12. Run the catalogue test: `python -m pytest -q tests/content/test_catalogue_compiles.py`. Every `stable` cookbook must
    compile with each golden; there is no exception list. A cookbook that cannot is `draft`.
13. Run ruff on any Python you touched: `ruff check <files>`.
14. The hermetic gate in CI (`dsa bench hermetic --without-pg`) runs the goldens and the determinism checks for every `stable`
    cookbook, so a change to one cannot break another unnoticed; a `draft` is not run until it is promoted. Push the branch and
    wait for it to pass; a red gate blocks the merge.

## 5. Methodologist review

15. Run the `cookbook-factory` workflow with `{ids: ["<area>.<name>"]}` (`.claude/workflows/cookbook-factory.js`). It authors,
    proves the goldens, then has the `dsa-ds-methodologist` agent try to break the cookbook, with a bounded fix loop. If
    you wrote the files by hand, still run the review: launch the `dsa-ds-methodologist` agent on the files.
16. Fix every blocking finding and re-run steps 10 to 12. Only then set `status: stable`.
17. A live check is the owner's: the cookbook runs once on a real or realistic input through the stack, and the result goes in
    the milestone or decision note.

## 6. A recipe, if the owner wants one

18. A recipe tells the owner how to ask for the cookbook. It is a separate file, `recipes/<area>/<id>.md`, in the format of
    `../RECIPE_BOOK.md` section 2. Its `cookbook` must exist and pass its goldens. Skip it unless the owner asks.

## 7. Deploy

The lead deploys; a session commits locally and never pushes. Follow `../blueprints/SESSION_RUNBOOK.md` section 6.

19. Merge to the tree the stack is built from. Build from a clean tree: `DSA_VERSION` is the image tag and `DSA_GIT_SHA` is
    the full sha of that tree, set together.
20. Rebuild the `dsa/core` image only if Python under `src/` changed. A cookbook-only change needs no rebuild: `compose.yaml`
    mounts `cookbooks/`, `skills/` and `contracts/` read-only into the services that load them (orchestrator and api).
    A new sandbox image is never part of this path (`dsa images build`, only when step 0 sent you there).
21. Run the runsheet check before the deploy: both `DSA_OTEL_TRACES_URL` and `DSA_MLFLOW_URL` stay empty unless the build
    deliberately sets them. Print no values.
22. Restart the services that mount the content so they reload it, then run `dsa doctor` and confirm each service reports healthy (`dsa healthcheck <service>` runs inside its container).
23. Check the cookbook is live: it shows in the console catalogue, and one T1 run (or `dsa cookbook test <id> --live`, run
    where the stack's CAS is reachable) completes. Record the result in `docs/notes/DECISIONS.md`.
24. Roll back by reverting the merge and restarting; the content mounts mean no image change is undone.
