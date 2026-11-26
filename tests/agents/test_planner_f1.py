"""M4b Revision 31 F1, the planner half (the lead's rulings R4 and R5, 2026-11-26, L-164). Hermetic, on test_planner's rig.

R4: a `json` param is never asked in chat. A draft that leaves one out gets one `plan.repair` with the violation
`<cookbook>.<param>: a json param is written by the planner, never asked`; still unwritten after `MAX_PLAN_REPAIRS`, the
outcome is `none` with `<cookbook>:t2_param_unwritten:<param>`. R5: the T2 catalogue block gives a json param its description,
so the planner sees the shape it must write. The catalogue is test_intake_t1_json's tree, `claims` given a description."""
from __future__ import annotations

import json

import pytest

from ds_agents.agents import planner
from ds_agents.agents.planner import t2_catalogue_block
from ds_agents.plan.catalogue import load_catalogue
from ds_agents.plan.selection import CookbookCandidate
from tests.agents.test_intake_t1_json import CLAIMS, DV, build_tree
from tests.agents.test_planner import Roles, classification, go, passing, sel, world
from tests.engine import test_runtime as m3b

make = m3b.make
SHAPE = "a list of 1 to 8 claim objects, written at the plan step"
UNWRITTEN = f"{DV}.claims: a json param is written by the planner, never asked"


@pytest.fixture(scope="module")
def catalogue(tmp_path_factory):
    root = build_tree(tmp_path_factory.mktemp("f1b") / "content")
    path = root / "cookbooks" / "math" / "derive_verify.md"
    text = path.read_text(encoding="utf-8")
    assert 'required: true, label: "Claims"' in text
    path.write_text(text.replace('required: true, label: "Claims"', f'required: true, description: "{SHAPE}", label: "Claims"'),
                    encoding="utf-8")
    cat = load_catalogue(root)
    assert cat.issues == () and cat.cookbooks[DV].spec.params["claims"].description == SHAPE
    return cat


def never(item):
    raise AssertionError(f"a json param was asked: {item.text}")


def dv_cls():
    return classification(cookbook_candidates=(CookbookCandidate(id=DV, score=0.9),), missing_params=(f"{DV}.claims",))


def test_the_t2_catalogue_gives_a_json_param_its_description_and_no_other_param_one(catalogue):
    (line,) = [json.loads(x) for x in t2_catalogue_block(catalogue).splitlines()[1:] if json.loads(x)["id"] == DV]
    params = {p["name"]: p for p in line["params"]}
    assert params["claims"]["type"] == "json" and params["claims"]["description"] == SHAPE
    assert all("description" not in p for name, p in params.items() if name != "claims")


async def test_a_draft_that_leaves_out_a_json_param_is_repaired_and_never_asked(make, catalogue):
    roles = Roles(plan_draft=[sel((DV, {"rows": 5}))], plan_repair=[sel((DV, {"claims": CLAIMS, "rows": 5}))],
                  plan_review=passing())
    w = world(make, roles=roles, answer=never, catalogue=catalogue)
    out = await go(w, cls=dv_cls())
    assert out.kind == "proposed", out.rejections
    assert out.plan.model_dump(mode="json")["params"][DV]["claims"] == CLAIMS
    assert w.ctx.batches == []
    (call,) = roles.of("plan.repair")
    assert UNWRITTEN in call.messages[1]["content"]
    assert sum("plan_repairs" in str(kw) for kw in w.rig.ledger.kinds("reserve")) == 1


async def test_a_json_param_never_written_ends_none_after_the_cap_and_opens_no_batch(make, catalogue):
    roles = Roles(plan_draft=[sel((DV, {"rows": 5}))], plan_repair=[sel((DV, {"rows": 5}))])
    w = world(make, roles=roles, answer=never, catalogue=catalogue)
    out = await go(w, cls=dv_cls())
    assert (out.kind, out.plan, out.review) == ("none", None, None)
    assert out.rejections == (f"{DV}:t2_param_unwritten:claims",)
    assert len(roles.of("plan.repair")) == planner.MAX_PLAN_REPAIRS and not roles.of("plan.review")
    assert w.ctx.batches == []
