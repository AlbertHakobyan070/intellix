"""A pack check binds a table through `$dataset.<name>`, never `$artifact.<name>` (checks/binds.py: `$artifact` decodes only a
`*.json` or a `report.md`; a `dataset.tabular` or `table.parquet` is staged into the checks kernel through `$dataset`).

Live 2026-11-24 (L-154): viz.charts bound `data: $artifact.dataset` and `chart_data: $artifact.chart_data`, so six of
viz.chart's acceptance checks were `error` on every live run; hermetic runs never staged a table. This walks every cookbook
step's acceptance checks and every binding name the step can see (run inputs, earlier outputs, its own outputs) by kind."""

from __future__ import annotations

from pathlib import Path

from ds_agents.plan.catalogue import load_catalogue

ROOT = Path(__file__).resolve().parents[2]
TABLES = {"dataset.tabular", "table.parquet"}


def test_no_check_binds_a_table_as_an_artifact() -> None:
    cat = load_catalogue(ROOT)
    bad = []
    for cid, cookbook in sorted(cat.cookbooks.items()):
        spec = cookbook.spec
        produced = {f"{s.id}.{o.name}": o.kind for s in spec.steps for o in s.outputs}
        required = {r.name: r.kind for r in spec.requires}
        for step in spec.steps:
            kinds = {i.name: produced.get(i.from_) if i.from_ else required.get(i.name) for i in step.inputs}
            kinds.update({o.name: o.kind for o in step.outputs})
            for acc in step.acceptance:
                info = cat.checks.get(acc.check)
                if info is None or info.entry is None:
                    continue
                for param, binding in info.entry.binds.items():
                    if binding.startswith("$artifact.") and kinds.get(binding[len("$artifact."):]) in TABLES:
                        bad.append(f"{cid} {step.id} {acc.check}: {param} = {binding} (use $dataset.)")
    assert not bad, "\n".join(bad)


def test_no_pack_check_receives_a_bare_step_reference_through_args() -> None:
    """A bare `$steps.<step>.<output>` resolves to the artifact's alias, a string (runtime.resolve_refs); a pack function that
    reads the record gets `art://...` (live 2026-11-24: stats.test_selection's `choice: $args.choice` fed
    `$steps.select.method`, so stat.effect_ci_present raised AttributeError on every run). Bind `$artifact.<input>` instead."""
    cat = load_catalogue(ROOT)
    bad = []
    for cid, cookbook in sorted(cat.cookbooks.items()):
        for step in cookbook.spec.steps:
            for acc in step.acceptance:
                info = cat.checks.get(acc.check)
                if info is None or info.entry is None:
                    continue
                for param, binding in info.entry.binds.items():
                    value = acc.args.get(binding[len("$args."):]) if binding.startswith("$args.") else None
                    if isinstance(value, str) and value.startswith("$steps.") and value.count(".") == 2:
                        bad.append(f"{cid} {step.id} {acc.check}: {param} = {binding} <- {value} (an alias string)")
    assert not bad, "\n".join(bad)
