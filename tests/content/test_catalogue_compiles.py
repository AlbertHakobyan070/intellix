"""Every stable cookbook in cookbooks/ loads its goldens and compiles with each of them (wave 18: ml.tabular_classification
went live as stable, failing C008, with no goldens; L-154 set it and db.select_engine back to draft).

Hermetic: the catalogue and `compile_plan` only, through `dsa cookbook test`'s offline request (`cli_cookbook._context`,
`_snapshot`, `_request`, `_input_bytes`), at the cookbook's `tier_min`. A question the compile still asks (`NeedsAnswers`) is
answered with its default or a typed placeholder. `Compiled` and `NeedsChoice` pass; `Invalid` fails, naming the cookbook, the
golden and every violation. There is no exception list: a cookbook that cannot compile, or ships no goldens, is `draft`.
Cookbooks the loader refuses are not in the catalogue (tests/content/test_wave1.py's LOADER_GAPS covers them).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from ds_agents import cli_cookbook as cc
from ds_agents.plan.catalogue import load_catalogue
from ds_agents.plan.compiler import NeedsAnswers, compile_plan

ROOT = Path(__file__).resolve().parents[2]
PLACEHOLDER = {"column_ref": "y", "string": "x", "int": 1, "float": 1.0, "bool": False}


def _answer(cookbook_id: str, q):
    if q.has_default:
        return q.default
    if q.options:
        return q.options[0]
    if q.type not in PLACEHOLDER:
        pytest.fail(f"{cookbook_id}: the compile asks {q.param} ({q.type}), which has no placeholder: answer it in the golden")
    return PLACEHOLDER[q.type]


def test_every_stable_cookbook_compiles() -> None:
    cat = load_catalogue(ROOT)
    context = cc._context()
    snapshot = cc._snapshot(context)
    stable = sorted(cid for cid, cb in cat.cookbooks.items() if cb.spec.status == "stable")
    assert stable, "no stable cookbook in the catalogue"
    failures: list[str] = []
    for cid in stable:
        cookbook = cat.cookbooks[cid]
        try:
            _, goldens = cc.load_goldens(ROOT, cat, cid)
        except cc.CookbookTestError as error:
            failures.append(f"{cid}: goldens do not load ({error.code}: {error}); a stable cookbook compiles its goldens")
            continue
        for golden in goldens:
            request = cc._request(cookbook, golden, cc._input_bytes(golden, ROOT), snapshot)
            selection = request.selection.model_copy(update={"tier": cookbook.spec.tier_min})
            request = request.model_copy(update={"selection": selection})
            result = compile_plan(request, cat, context)
            if isinstance(result, NeedsAnswers):
                answers = {q.param: _answer(cid, q) for q in result.questions}
                result = compile_plan(request.model_copy(update={"answers": {cid: answers}}), cat, context)
            assert result.status in ("compiled", "needs_choice", "invalid"), f"{cid} {golden.golden}: {result.status}"
            violations = getattr(result, "violations", ())
            failures += [f"{cid} [{golden.golden}] {v.code} {v.step or '-'}: {v.message}" for v in violations]
    assert not failures, "stable cookbooks that do not compile:\n" + "\n".join(failures)
