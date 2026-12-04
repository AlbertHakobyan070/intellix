# Add a cookbook

Intellix grows one cookbook at a time, when a real problem needs one
([ADR-0019](../adr/0019-checkpoint-c1-portfolio-pause.md)). The order of work is the
[add-a-cookbook runbook](../runbooks/add-a-cookbook.md), and the file format is [COOKBOOKS.md](../COOKBOOKS.md).

In short:

1. **Check you need one.** An existing cookbook with different parameters, or one extra check or table row in an
   existing cookbook, is usually enough.
2. **Write `cookbooks/<area>/<name>.md`** with `status: draft`, starting from a neighbor in the same area. Method
   choices go in CSV decision tables, never in prose or code.
3. **Reuse a skill pack** from `skills/`; add one only for a new table, check or template.
4. **Add goldens**: at least one known-truth golden (seeded generated data, an expected effect and a tolerance) and one
   trap golden (a planted fault that a named check must catch).
5. **Run the local checks**: `dsa cookbook test <area>.<name>`, `pytest -q skills`, and
   `pytest -q tests/content/test_catalogue_compiles.py`.
6. **Get a methodology review** (the `cookbook-factory` workflow or the methodologist agent), fix every blocking
   finding, and only then set `status: stable`.
7. **Let the regression gate pass** (`dsa bench hermetic --without-pg` in CI). From then on every change anywhere is
   checked against this cookbook's goldens.

A cookbook-only change needs no image rebuild: `compose.yaml` mounts `cookbooks/`, `skills/` and `contracts/` read-only
into the services that load them.
