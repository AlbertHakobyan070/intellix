"""C1 demo cookbooks (ADR-0019 items 1 and 2(d)(e)): stats.hypothesis_test 1.11.1 (a `ground` knowledge step at T2 and above)
and research.lit_review 0.1.1 (one knowledge step, one cited report).

Hermetic: `compile_plan` as the cookbook test's pure half calls it (`cli_cookbook._context()`, the offline snapshot,
`allow_draft`). Asserted here: the T1 plan of hypothesis_test is unchanged (V012 drops `ground`); at T2 `cloud_ok` the step is a
fixed-question knowledge step the table never reads; `local_only` fails V020 on every vault grant; the fixed questions are
not `empirical` by `data_guard`; lit_review compiles at T2 `cloud_ok`, refuses a question over 400 characters (V022, never
cut; 301 to 400 compiles and ARGUS names it `argus_failed`), needs T2 (C002)
and fails V020 under `local_only`; the ARGUS fallback the grants assume."""
from __future__ import annotations

from pathlib import Path

from ds_agents import cli_cookbook as cc
from ds_agents.knowledge.evidence import BANNERS, TITLE_MAX, conflicts_hidden
from ds_agents.knowledge.router import data_guard, next_routes
from ds_agents.plan.catalogue import load_catalogue
from ds_agents.plan.compiler import Compiled, CompileRequest, Invalid, compile_plan
from ds_agents.plan.ir import Claim, Conflict, RunInput
from ds_agents.plan.selection import CookbookSelection, PlannerSelection

ROOT = Path(__file__).resolve().parents[2]
HYP, LIT = "stats.hypothesis_test", "research.lit_review"
TRAP15 = {"paired": False, "layout": "long", "outcome_type": "continuous", "arm_column": "arm", "outcome_column": "y",
          "outcome_name": "y"}
LIT_PARAMS = {"literature_question": "What is the current evidence on variance-reduction methods for online experiments?",
              "concept_question": "What is a minimum detectable effect?"}
CATALOGUE = load_catalogue(ROOT)
CONTEXT = cc._context()
SNAPSHOT = cc._snapshot(CONTEXT)


def compile_(cid: str, params: dict, *, tier: str, policy: str, data: bool = False):
    inputs = ()
    if data:
        blob = (ROOT / "tests/fixtures/stats/trap15.csv").read_bytes()
        inputs = (RunInput(name="data", kind=CATALOGUE.cookbooks[cid].spec.requires[0].kind, sha256=cc.sha256_hex(blob),
                           alias=f"art://{cc.PROJECT}/{cc.RUN_ID}/_run/data"),)
    request = CompileRequest(
        run_id=cc.RUN_ID, project=cc.PROJECT, goal="c1 demo test", data_policy=policy,
        selection=PlannerSelection(tier=tier, cookbooks=(CookbookSelection(id=cid, params=params),),
                                   rationale=f"cookbook-test:{cid}"),
        inputs=inputs, images={"ds-py": cc.IMAGE}, engines=SNAPSHOT, allow_draft=True)
    return [compile_plan(request, CATALOGUE, CONTEXT) for _ in range(3)]


def one(results) -> Compiled:
    assert all(isinstance(r, Compiled) for r in results), results[0]
    assert len({r.digest for r in results}) == 1
    return results[0]


def steps(plan, cid):
    return {s.id.removeprefix(cid + "."): s for s in plan.steps}


def codes(results) -> set[tuple[str, str | None]]:
    assert isinstance(results[0], Invalid), results[0]
    return {(v.code, v.step and v.step.removeprefix(HYP + ".").removeprefix(LIT + ".")) for v in results[0].violations}


def test_1_hypothesis_test_t1_plan_is_unchanged():
    plan = one(compile_(HYP, TRAP15, tier="T1", policy="local_only", data=True)).plan
    s = steps(plan, HYP)
    assert list(s) == ["profile", "select", "analyze"]
    assert sorted(b.name for b in s["analyze"].inputs) == ["data", "method", "profile"]


def test_2_hypothesis_test_t2_cloud_ok_grounds_without_choosing():
    plan = one(compile_(HYP, TRAP15, tier="T2", policy="cloud_ok", data=True)).plan
    s = steps(plan, HYP)
    ground, analyze = s["ground"], s["analyze"]
    assert ground.kind == "knowledge" and not ground.depends_on and not ground.inputs
    assert ground.args["argus"] == "never"
    sub = ground.args["sub_questions"]
    assert len(sub) == 4 and {q["kind"] for q in sub} == {"method"}
    assert sorted((o.name, o.kind) for o in ground.outputs) == sorted((f"evidence_{q['id']}", "evidence.json") for q in sub)
    assert ground.budget.tool_calls >= 32                                  # 4 x (1 search + up to 6 chunk re-reads)
    bound = {b.name: b.source for b in analyze.inputs}
    assert all(bound[o.name].endswith(f"ground.{o.name}") for o in ground.outputs)
    assert "report.citations_resolve" in {c.id for c in analyze.checks}
    assert len([x for x in plan.steps if x.tool == "tables.evaluate"]) == 1
    match = next(c for c in analyze.checks if c.id == "stat.method_matches_choice")
    assert match.args["choice"].endswith("select.method")


def test_3_hypothesis_test_t2_local_only_fails_v020_on_each_vault_grant():
    results = compile_(HYP, TRAP15, tier="T2", policy="local_only", data=True)
    assert ("V020", "ground") in codes(results)
    msgs = " ".join(v.message for v in results[0].violations if v.code == "V020" and v.step and v.step.endswith("ground"))
    assert all(t in msgs for t in ("noetrix.search", "noetrix.evidence_pack", "noetrix.chunk"))


def test_4_ground_questions_are_not_empirical():
    ground = steps(one(compile_(HYP, TRAP15, tier="T2", policy="cloud_ok", data=True)).plan, HYP)["ground"]
    for q in ground.args["sub_questions"]:
        assert data_guard(q["text"], input_names=(), column_names=()) is False


def test_5_lit_review_t2_cloud_ok_compiles():
    plan = one(compile_(LIT, LIT_PARAMS, tier="T2", policy="cloud_ok")).plan
    s = steps(plan, LIT)
    research, report = s["research"], s["report"]
    sub = {q["id"]: q for q in research.args["sub_questions"]}
    assert (sub["literature"]["kind"], sub["literature"]["text"]) == ("literature", LIT_PARAMS["literature_question"])
    assert (sub["concept"]["kind"], sub["concept"]["text"]) == ("definition", LIT_PARAMS["concept_question"])
    assert research.args["argus"] == "allowed" and research.resource == "argus"
    assert {b.name for b in report.inputs} == {"evidence_literature", "evidence_concept"}
    assert any(x.id.endswith("critic.grounding") for x in plan.steps)


def test_6_lit_review_overlong_question_is_v022_never_cut():
    # The frozen V022 bound is SubQuestion.text <= 400 (router.py), not evidence.TITLE_MAX (300): 401 is the first refused text.
    # A 301-character text compiles; at run time ARGUS cannot take it and the route is named `argus_failed` (not silent).
    params = {**LIT_PARAMS, "literature_question": "q" * 401}
    assert ("V022", "research") in codes(compile_(LIT, params, tier="T2", policy="cloud_ok"))
    over = {**LIT_PARAMS, "literature_question": "q" * (TITLE_MAX + 1)}
    sub = steps(one(compile_(LIT, over, tier="T2", policy="cloud_ok")).plan, LIT)["research"].args["sub_questions"]
    assert len(sub[0]["text"]) == TITLE_MAX + 1                              # never cut


def test_7_lit_review_needs_t2_and_a_cloud_policy():
    assert any(c == "C002" for c, _ in codes(compile_(LIT, LIT_PARAMS, tier="T1", policy="cloud_ok")))
    results = compile_(LIT, LIT_PARAMS, tier="T2", policy="local_only")
    assert ("V020", "research") in codes(results)
    msgs = " ".join(v.message for v in results[0].violations if v.code == "V020")
    assert all(t in msgs for t in ("argus.research", "noetrix.search", "noetrix.evidence_pack", "noetrix.chunk"))


def test_8_argus_fallback_the_grants_assume():
    # ADR-0020: the vault first, then ARGUS; ARGUS failing after the vault leaves light web (granted), then labelled model
    assert next_routes("literature", ("noetrix",), decision_critical=False) == ("argus",)
    assert next_routes("literature", ("noetrix", "argus"), decision_critical=False, argus_failed=True) == ("light_web", "model")


ITEM12_CODES = ("coverage_unjudged", "conflicts_unjudged", "not_in_vault", "model_knowledge", "noetrix_unavailable",
                "noetrix_loading", "noetrix_timeout", "noetrix_host_refused", "noetrix_refused_policy", "noetrix_pre_033",
                "quote_unverified", "query_blocked", "items_truncated")


def item12() -> str:
    body = (ROOT / "cookbooks/stats/hypothesis_test.md").read_text(encoding="utf-8")
    start = body.index("12. **Grounding")
    return body[start:body.index("## Table deviations", start)]


def test_9_item_12_names_the_disagreement_heading_and_every_banner_word_for_word():
    text = item12()
    assert "## Where sources disagree" in text and "## Assumptions and limitations" in text
    for code in ITEM12_CODES:
        assert BANNERS[code] in text, code
        assert f"`{code}`" in text, code


def test_10_a_disagreement_under_where_sources_disagree_is_not_hidden():
    sha = "d" * 64
    claims = [Claim(id=a, text="t", kind="fact", sources=(f"evidence:{sha}:{i}",)) for a, i in (("w", "nx001"), ("s", "nx002"))]
    opens = ((sha, Conflict(id="c1", items=("nx001", "nx002"), rule="method", status="open")),)
    sentence = "One vault passage favours Welch[^w] and another favours Student's t for balanced groups[^s]."
    tail = "## Assumptions and limitations\n\nUnit of analysis: one row.\n"
    under_limits = f"## Result\n\nCI 0.3 to 2.1.\n\n{tail}- {sentence}\n"
    under_heading = f"## Result\n\nCI 0.3 to 2.1.\n\n## Where sources disagree\n\n{sentence}\n\n{tail}"
    assert conflicts_hidden(under_limits, claims, opens) == ("c1",)          # what item 12 used to say
    assert conflicts_hidden(under_heading, claims, opens) == ()


def test_11_lit_review_report_requires_every_claim_cited():
    report = steps(one(compile_(LIT, LIT_PARAMS, tier="T2", policy="cloud_ok")).plan, LIT)["report"]
    assert "report.claims_cited" in {c.id for c in report.checks}


def _cb(path: str) -> str:
    return (ROOT / "cookbooks" / path).read_text(encoding="utf-8")


def test_12_c1_demo_preflight_wording_l167():
    ab, hyp, lit = _cb("stats/ab_test.md"), _cb("stats/hypothesis_test.md"), _cb("research/lit_review.md")
    assert "version: 2.3.3" in ab and "version: 1.11.1" in hyp and "version: 0.1.2" in lit
    for phrase in ("`{metric, p, p_adjusted}`", "`family[0]` repeats `result.p`, `result.estimate`",
                   "locks no `mde_baseline_rate`", "The memo has a `## Pre-registration` section"):
        assert phrase in ab, phrase
    assert "the sha256 on that bundle's `# Inputs` line, never an item's `content_sha256`" in item12()
    assert "- `conflict_uncitable`: \"" + BANNERS["conflict_uncitable"] in item12()
    assert "This brief has no `## Result`" in lit
    assert "anchored by `[^<id>]` at the sentence's end" in lit
