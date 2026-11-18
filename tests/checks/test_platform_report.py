"""The report checks of docs/contracts/M5a.md 6.4 as amended: `report.numbers_traced` (6.5; M5-F ruling 20; Revision 16's
M5-2 rulings 9 and 22), `report.citations_resolve` and `report.claims_cited` (6.6), `report.sections_present`,
`report.limitations_present`, `report.prereg_adherence` and `report.why_not_present` (ruling 16). Each fires on a planted trap
and stays quiet on its clean twin."""
from __future__ import annotations

import ast
import dataclasses
import hashlib
import inspect
import re
from typing import Any

import pytest

from ds_agents.checks import report as report_module
from ds_agents.checks.claims import match_numbers
from ds_agents.checks.models import CheckResult, DeviationError, DeviationRef, ResolvedSource, StepClaim
from ds_agents.checks.report import _CLAUSE, _LONGER, _set_cell, input_kind, match_inputs, numeric_leaves
from ds_agents.engine.runtime import PROFILE_MAX_BYTES
from ds_agents.plan.canonical import jcs
from ds_agents.plan.ir import Claim, Hypothesis, InputBinding, MethodChoice, Preregistration
from ds_agents.plan.tables import evaluate_table
from tests.checks.support import (
    GATE2,
    ROOT,
    Fixture,
    alias,
    dev,
    leaks,
    make_plan,
    make_step,
    out,
    plain,
    selector_record,
    table,
)

RESULT = {"p": 0.03, "g": 0.6912, "ci": [0.41, 0.97], "ci_level": 0.95, "n": {"a": 500, "b": 500}}
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16


def reporter(*, reports: tuple[str, ...] = ("report",), prereg: Preregistration | None = None, confirmatory: bool = True,
             params: dict | None = None, request: str = "") -> Fixture:
    """An analysis step `ab.analyze` and the reporter `ab.report` that reads its `result` and writes `reports`."""
    analyze = make_step("ab.analyze", confirmatory=confirmatory, outputs=(out("result", "result.json"),))
    report = make_step("ab.report", inputs=(("result", "ab.analyze.result"),),
                       outputs=tuple(out(n, "report.md") for n in reports))
    fx = Fixture(make_plan([analyze, report], prereg=prereg, params=params), "ab.report", request=request)
    fx.produce("ab.analyze", result=RESULT)
    return fx


def claim(fx: Fixture, cid: str, pointer: str, *, problem: str | None = None, kind: str = "fact") -> StepClaim:
    sha = fx.attempts[0].outputs[0].sha256
    ref = f"{alias('ab.analyze', 'result')}#{pointer}"
    return StepClaim(claim=Claim(id=cid, text=cid, kind=kind, sources=(ref,)),
                     sources=(ResolvedSource(ref=ref, sha256=sha, kind="artifact", locator=pointer, problem=problem),))


async def traced(fx: Fixture, claims: tuple[StepClaim, ...] = (), **reports: Any) -> CheckResult:
    return await fx.run("report.numbers_traced", outputs=fx.written(**reports), claims=claims)


# --- report.numbers_traced ------------------------------------------------------------------------------------------------------


async def test_trap_19_a_seeded_wrong_figure_is_untraced_and_its_clean_twin_passes():
    fx = reporter()
    g = (claim(fx, "g", "/g"),)
    clean = await traced(fx, g, report="# Result\n\nHedges' g was 0.69[^g].\n")
    assert (clean.status, clean.message, plain(clean.details)) == ("pass", "every number traces", {})
    trap = await traced(fx, g, report="# Result\n\nHedges' g was 0.81[^g].\n")
    assert trap.status == "fail"
    assert trap.message == 'untraced numbers at line 3 anchor "g"'                  # the line, never the value (M5-F ruling 20)
    assert plain(trap.details["untraced"]) == [{"output": "report", "line": 3, "text": "0.81", "anchor": "g"}]


async def test_a_number_bound_to_a_model_written_body_is_untraced():
    fx = reporter()
    result = await traced(fx, (claim(fx, "g", "/g", problem="not_cell_derived"),), report="g = 0.69[^g]\n")
    assert result.status == "fail" and result.details["untraced"][0]["text"] == "0.69"


async def test_two_reports_name_the_output_beside_the_line():
    fx = reporter(reports=("report", "summary"))
    result = await traced(fx, (claim(fx, "g", "/g"),), report="g = 0.69[^g]\n", summary="Intro.\n\nWe saw 7319.8642 rows.\n")
    assert result.message == "untraced numbers at summary line 3"
    assert plain(result.details["untraced"]) == [{"output": "summary", "line": 3, "text": "7319.8642", "anchor": None}]


@pytest.mark.parametrize("report, line", [
    ("<div>\nx\n</div>\n\nThe mean was 0.5.\n", 5),                             # a raw-HTML block becomes one marker line
    ("A [why](//e.invalid)\nsecond\nthird.\n\nThe mean was 0.5.\n", 5),           # a rewritten block becomes one line
    ("a\n\n[r]: //e.invalid\n\nThe mean was 0.5.\n", 5),                          # a refused definition loses its line
    ("Intro.\n\n> A [why](//e.invalid)\n> mean 0.5 here.\n", 3),                  # in a rewritten block: its first line
    ("| h |\n|---|\n| a | //e.invalid |\n\n<b>x</b>\ny\n\n[r]: //e.invalid\n[q]: //e.invalid\n\n# T 0.5 [z](//e.invalid)\n", 11),
    # the re-check's marker line keeps the map: pass (2) leaves a bare URL (`ww` + `w.evil...`, `//` + `a`)
    ("The lift ww[](//e.invalid/x)w.evil.invalid/p here.\nsecond\n\nthird\n\nThe mean was 0.5.\n", 6),
    ("//[a](//evil.invalid/q)\nb\n\nThe mean was 0.5.\n", 4),
])
async def test_an_untraced_number_is_named_by_its_line_of_the_report_after_any_removal(report, line):
    """M5-F ruling 20 (M5a.md:2174) with ruling 16's removals: they join and delete lines of the text the matcher reads,
    and the message still names the report's own line."""
    result = await traced(reporter(), report=report)
    assert result.status == "fail" and result.message.startswith(f"untraced numbers at line {line}; urls removed: ")
    assert [u["line"] for u in plain(result.details["untraced"]) if "line" in u] == [line]


async def test_a_report_with_cr_line_ends_names_the_line_of_its_number():
    result = await traced(reporter(), report="a\r\rThe mean was 0.5.\r")
    assert result.status == "fail" and result.message == "untraced numbers at line 3"


async def test_a_kept_figure_in_a_multi_line_paragraph_does_not_shift_the_line_of_a_number_below_it():
    """The line map is built with the same figures as the matcher: a kept figure image is not a removal."""
    fx, plot = plotted()
    result = await traced(fx, report=f"![trend]({plot})\nsecond\n\nThe mean was 0.5.\n")
    assert result.status == "fail" and result.message.startswith("untraced numbers at line 4")


async def test_a_url_and_an_unknown_anchor_fail():
    fx = reporter()
    url = await traced(fx, (claim(fx, "g", "/g"),), report="g = 0.69[^g]\n\n![x](//evil.example/p.png?v=0.6912)\n")
    assert url.status == "fail" and url.message == "urls removed: 1"
    assert plain(url.details["untraced"]) == [{"output": "report", "text": "<url removed>"}]
    # M5a Revision 17's ruling 16: a block that holds a removal is rewritten escaped, its anchors too, so its number is unbound
    same = await traced(fx, (claim(fx, "g", "/g"),), report="g = 0.69[^g] ![x](//evil.example/p.png?v=0.6912)\n")
    assert same.status == "fail" and same.message == "untraced numbers at line 1; urls removed: 1"
    unknown = await traced(fx, (claim(fx, "g", "/g"),), report="g = 0.69[^zz]\n")
    assert unknown.status == "fail" and plain(unknown.details["unknown_anchors"]) == [{"output": "report", "anchor": "zz"}]
    assert 'unknown anchors: "zz"' in unknown.message


async def test_params_the_request_and_the_pre_registration_give_literals():
    p = Preregistration(primary_metric="conversion", hypotheses=(Hypothesis(id="H1", claim="c", family="welch_t"),))
    fx = reporter(prereg=p, params={"stats.ab_test": {"power": 0.8}}, request="Did it beat last quarter's 12%?")
    text = "## Pre-registration\n\nα = 0.05 for H1.\n\n## Result\n\nThe power was 0.8. The lift was 12%.\n"
    result = await traced(fx, report=text)
    assert (result.status, plain(result.details)) == ("pass", {"request_literals": ["12%"]})


async def test_a_report_above_the_bound_is_not_decoded_and_no_report_is_error():
    fx = reporter()
    big = await traced(fx, report="x" * (PROFILE_MAX_BYTES + 1))
    assert (big.status, big.message) == ("error", "checks_payload_too_large")
    none = await fx.run("report.numbers_traced")
    assert (none.status, none.details["reason"]) == ("error", "no_report")


async def test_planted_values_in_a_report_reach_no_prompt():
    fx = reporter()
    text = "alice@example.com wrote ZQX-SENTINEL-41 = 7319.8642[^zqx] and [x](https://alice@example.com/7319.8642)\n"
    result = await traced(fx, (claim(fx, "g", "/g"),), report=text)
    assert result.status == "fail" and leaks(result) == []


def plotted() -> tuple[Fixture, str]:
    """`reporter()` whose analysis also writes a figure.png `plot`, which the reporter reads as an input (8.1)."""
    analyze = make_step("ab.analyze", outputs=(out("result", "result.json"), out("plot", "figure.png")))
    report = make_step("ab.report", inputs=(("result", "ab.analyze.result"), ("plot", "ab.analyze.plot")),
                       outputs=(out("report", "report.md"),))
    fx = Fixture(make_plan([analyze, report]), "ab.report")
    fx.produce("ab.analyze", result=RESULT, plot=PNG)
    return fx, alias("ab.analyze", "plot")


def cites(fx: Fixture, cid: str, kind: str, blob: bytes, pointer: str = "") -> StepClaim:
    """A claim whose one source is the artifact `blob` at `pointer`, resolved (6.6: an empty fragment to an input resolves)."""
    sha = fx.blobs.put(blob)
    ref = f"art://demo/sha256/{sha}" + (f"#{pointer}" if pointer else "")
    return StepClaim(claim=Claim(id=cid, text=cid, kind=kind, sources=(ref,)),
                     sources=(ResolvedSource(ref=ref, sha256=sha, kind="artifact", locator=pointer),))


async def test_a_figure_input_in_the_report_stays_and_the_same_ref_changed_is_a_url():
    """6.5 rule 1 with 8.1's figure format: the step's own figure.png input is excluded text; with a query it is a URL, and so
    is another input's alias (S1: a target stays only when it is a figure's)."""
    fx, plot = plotted()
    g = (claim(fx, "g", "/g"),)
    kept = await traced(fx, g, report=f"# Result\n\n![trend]({plot})\n\nHedges' g was 0.69[^g].\n")
    assert (kept.status, kept.message, plain(kept.details)) == ("pass", "every number traces", {})
    changed = await traced(fx, g, report=f"# Result\n\n![trend]({plot}?v=1)\n\nHedges' g was 0.69[^g].\n")
    assert (changed.status, changed.message) == ("fail", "urls removed: 1")
    assert plain(changed.details["untraced"]) == [{"output": "report", "text": "<url removed>"}]
    data = await traced(fx, g, report=f"# Result\n\n![r]({alias('ab.analyze', 'result')})\n\nHedges' g was 0.69[^g].\n")
    assert (data.status, data.message) == ("fail", "urls removed: 1")


async def test_the_check_passes_match_numbers_the_aliases_of_the_steps_own_figure_inputs(monkeypatch):
    """M5a Revision 17's ruling 16 (K5, 5R2): `figures` holds the bound figure.png inputs' aliases, never identity refs."""
    seen: list[Any] = []

    def spy(*args: Any, **kw: Any) -> Any:
        seen.append(kw["figures"])
        return match_numbers(*args, **kw)

    fx, plot = plotted()
    monkeypatch.setattr(report_module, "match_numbers", spy)
    assert (await traced(fx, (claim(fx, "g", "/g"),), report=f"![trend]({plot})\n")).status == "pass"
    assert seen == [frozenset({plot})] and plot.startswith("art://") and "/sha256/" not in plot
    plain_fx = reporter()                                    # no figure.png input: the empty set, passed all the same
    assert (await traced(plain_fx, (), report="No figure.\n")).status == "pass" and seen[1] == frozenset()


# --- M5a Revision 18's ruling 14: match_inputs, one set of match_numbers inputs -------------------------------------------------


def inputs_of(fx: Fixture, deviations: tuple = ()) -> dict[str, Any]:
    return match_inputs(fx.plan, fx.request, fx.step, deviations, tuple(fx.attempts))


def test_match_inputs_gives_the_keyword_arguments_of_match_numbers():
    p = Preregistration(primary_metric="conversion", hypotheses=(Hypothesis(id="H1", claim="c", family="welch_t"),))
    fx = reporter(prereg=p, params={"stats.ab_test": {"power": 0.8}}, request="Did it beat 12% or $1.2M, 1e400?")
    assert inputs_of(fx) == {"params": {"stats.ab_test": {"power": 0.8}}, "request_numbers": [12.0],   # finite values only
                             "prereg_numbers": [0.05], "figures": frozenset()}
    assert set(inputs_of(fx)) == {n for n, q in inspect.signature(match_numbers).parameters.items() if q.kind == q.KEYWORD_ONLY}
    assert "match_inputs" in report_module.__all__
    bare = reporter()
    assert match_inputs(bare.plan, {}, bare.step, (), ()) == {"params": {}, "request_numbers": [], "prereg_numbers": [],
                                                              "figures": frozenset()}


def test_match_inputs_overlays_the_approved_deviations_and_raises_on_one_that_is_not():
    p = ab_block(hypotheses=(Hypothesis(id="H1", claim="c", family="welch_t", alpha=0.05),))
    fx = reporter(prereg=p)
    assert 0.05 in inputs_of(fx)["prereg_numbers"] and 0.01 not in inputs_of(fx)["prereg_numbers"]
    deviated = inputs_of(fx, (dev("hypotheses.H1.alpha", 0.01),))["prereg_numbers"]
    assert 0.01 in deviated
    rejected = DeviationRef(gate_id=GATE2, field="hypotheses.H1.alpha", decision="rejected", proposed=0.2)
    with pytest.raises(DeviationError, match="not approved"):                    # its caller passes approved refs only
        inputs_of(fx, (rejected,))


def test_match_inputs_figures_are_the_bound_figure_inputs_aliases_and_it_never_raises_missing_ref():
    """`_resolve`'s rule over the attempts: a run input's alias, else the latest succeeded or degraded attempt's output."""
    fx, plot = plotted()
    assert inputs_of(fx)["figures"] == frozenset({plot})
    assert match_inputs(fx.plan, fx.request, fx.step, (), ())["figures"] == frozenset()      # required, never produced
    failed = tuple(dataclasses.replace(a, status="failed") for a in fx.attempts)
    assert match_inputs(fx.plan, fx.request, fx.step, (), failed)["figures"] == frozenset()
    newer = dataclasses.replace(fx.attempts[0], attempt=2, status="degraded", outputs=tuple(
        o.model_copy(update={"alias": o.alias + "_v2"}) for o in fx.attempts[0].outputs))
    assert match_inputs(fx.plan, fx.request, fx.step, (), (*fx.attempts, newer))["figures"] == frozenset({plot + "_v2"})


def test_match_inputs_an_optional_figure_input_whose_producer_never_ran_adds_no_alias():
    analyze = make_step("ab.analyze", outputs=(out("result", "result.json"), out("plot", "figure.png")))
    extra = make_step("ab.extra", outputs=(out("chart", "figure.png", optional=True),))
    report = make_step("ab.report", inputs=(("result", "ab.analyze.result"), ("plot", "ab.analyze.plot")),
                       outputs=(out("report", "report.md"),))
    optional = InputBinding(name="chart", source="ab.extra.chart", optional=True)
    report = report.model_copy(update={"inputs": (*report.inputs, optional)})
    fx = Fixture(make_plan([analyze, extra, report]), "ab.report")
    fx.produce("ab.analyze", result=RESULT, plot=PNG)
    assert inputs_of(fx)["figures"] == frozenset({alias("ab.analyze", "plot")})
    assert input_kind(fx.plan, optional) == "figure.png"


async def test_numbers_traced_passes_match_numbers_exactly_match_inputs(monkeypatch):
    """Ruling 14: the check and M5-4's grounding pass share one set of inputs, so they give the same `untraced`."""
    seen: list[dict[str, Any]] = []

    def spy(*args: Any, **kw: Any) -> Any:
        seen.append(kw)
        return match_numbers(*args, **kw)

    p = ab_block(hypotheses=(Hypothesis(id="H1", claim="c", family="welch_t", alpha=0.05),))
    analyze = make_step("ab.analyze", confirmatory=True, outputs=(out("result", "result.json"), out("plot", "figure.png")))
    report = make_step("ab.report", inputs=(("result", "ab.analyze.result"), ("plot", "ab.analyze.plot")),
                       outputs=(out("report", "report.md"),))
    fx = Fixture(make_plan([analyze, report], prereg=p, params={"stats.ab_test": {"power": 0.8}}), "ab.report",
                 request="Did it beat 12%?")
    fx.produce("ab.analyze", result=RESULT, plot=PNG)
    alpha = (dev("hypotheses.H1.alpha", 0.01),)
    monkeypatch.setattr(report_module, "match_numbers", spy)
    result = await fx.run("report.numbers_traced", outputs=fx.written(report="The lift was 12% and 7.\n"), deviations=alpha)
    assert seen == [match_inputs(fx.plan, fx.request, fx.step, alpha, tuple(fx.attempts))]
    assert seen[0]["figures"] == frozenset({alias("ab.analyze", "plot")}) and 0.01 in seen[0]["prereg_numbers"]
    assert result.status == "fail" and [u["text"] for u in plain(result.details["untraced"])] == ["7"]


async def test_numbers_traced_names_a_deviation_that_cannot_be_applied_deviation_error():
    fx = reporter(prereg=ab_block())
    bad = (dev("no.such.field", 1),)
    result = await fx.run("report.numbers_traced", outputs=fx.written(report="No numbers.\n"), deviations=bad)
    assert (result.status, result.message, result.details["reason"]) == (
        "error", "an approved deviation cannot be applied", "deviation_error")


def test_the_input_kind_and_the_numeric_leaves_are_public_and_the_private_names_are_gone():
    """The lead's M5-5 build ruling 4: `report.render` imports them; no alias stays."""
    fx, _ = plotted()
    by_name = {b.name: input_kind(fx.plan, b) for b in fx.step.inputs}
    assert by_name == {"result": "result.json", "plot": "figure.png"}
    assert input_kind(fx.plan, fx.step.inputs[0].model_copy(update={"source": "ab.analyze.absent"})) is None
    assert input_kind(fx.plan, fx.step.inputs[0].model_copy(update={"source": "no.step.result"})) is None
    assert numeric_leaves({"a": 0.05, "b": [1, True, "2", {"c": 2.5}], "d": None}) == [0.05, 1.0, 2.5]
    assert {"input_kind", "numeric_leaves"} <= set(report_module.__all__)


def test_the_report_checks_import_nothing_private_from_the_matcher():
    """The lead's ruling on BR3: no private name crosses modules; the line map comes from `strip_urls_with_lines`."""
    tree = ast.parse(inspect.getsource(report_module))
    names = [a.name for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module == "ds_agents.checks.claims"
             for a in n.names]
    assert "strip_urls_with_lines" in names and not [n for n in names if n.startswith("_")]
    assert not {"_kind", "_leaves"} & set(vars(report_module))


@pytest.mark.parametrize("blob", [PNG, b"t,y\n" + b"1,2\n" * (PROFILE_MAX_BYTES // 4 + 1)], ids=["figure", "large_csv"])
async def test_a_source_with_no_json_value_traces_nothing_and_errs_never(blob):
    """Ruling 9's fail closed: a resolved source that is not strict JSON, or is above PROFILE_MAX_BYTES (never decoded), gives
    no SourceValues; a claim citing it with no number bound passes, and the check is never `error` over it."""
    fx, _ = plotted()
    result = await traced(fx, (cites(fx, "shape", "interpretation", blob),),
                          report="## Result\n\nThe residuals show no pattern[^shape].\n")
    assert (result.status, result.message) == ("pass", "every number traces")


async def test_a_number_bound_to_a_source_with_no_json_value_is_untraced_and_named_by_its_line():
    fx, _ = plotted()
    n = cites(fx, "n", "fact", b"user,converted\n1,0\n2,1\n")
    result = await traced(fx, (n, claim(fx, "g", "/g")), report="We analysed 12,000 users[^n].\n\nThe lift was 7.5 points.\n")
    assert (result.status, result.message) == ("fail", 'untraced numbers at line 1 anchor "n", line 3')
    assert plain(result.details["untraced"]) == [{"output": "report", "line": 1, "text": "12,000", "anchor": "n"},
                                                 {"output": "report", "line": 3, "text": "7.5", "anchor": None}]


async def test_a_json_source_above_the_bound_is_never_decoded_so_its_numbers_do_not_trace():
    fx, _ = plotted()
    text = "We analysed 12,000 users[^n].\n"
    small = await traced(fx, (cites(fx, "n", "fact", b'{"n": 12000}', "/n"),), report=text)
    assert small.status == "pass"
    big = await traced(fx, (cites(fx, "n", "fact", b" " * PROFILE_MAX_BYTES + b'{"n": 12000}', "/n"),), report=text)
    assert (big.status, plain(big.details["untraced"])) == ("fail", [{"output": "report", "line": 1, "text": "12,000",
                                                                       "anchor": "n"}])


async def test_a_source_nested_deeper_than_the_decoder_walks_has_no_json_value_and_errs_never():
    """Ruling 9's fail closed: 100,000 nested lists (200 KB, under the bound) make strict_json raise RecursionError, so the
    source gives no SourceValues and the number bound to it is untraced, never `error`."""
    fx, _ = plotted()
    deep = b'{"n": ' + b"[" * 100_000 + b"]" * 100_000 + b"}"
    result = await traced(fx, (cites(fx, "n", "fact", deep, "/n"),), report="We analysed 12,000 users[^n].\n")
    assert (result.status, plain(result.details["untraced"])) == ("fail", [{"output": "report", "line": 1, "text": "12,000",
                                                                          "anchor": "n"}])


# --- report.citations_resolve and report.claims_cited ---------------------------------------------------------------------------


def source(ref: str, problem: str | None, *, kind: str = "artifact", sha: str | None = "a" * 64) -> ResolvedSource:
    return ResolvedSource(ref=ref, sha256=None if problem not in (None, "not_cell_derived") else sha, kind=kind, problem=problem)


async def test_citations_resolve_lists_each_source_that_does_not_resolve():
    fx = reporter()
    ev = "evidence:" + "e" * 64 + ":item1"
    claims = (StepClaim(claim=Claim(id="g", text="g", kind="fact", sources=(ev,)), sources=(source(ev, "evidence_generated",
                                                                                                    kind="evidence"),)),
              claim(fx, "p", "/missing", problem="pointer_absent"),
              StepClaim(claim=Claim(id="n", text="n", kind="fact", sources=("art://demo/sha256/" + "b" * 64,)),
                        sources=(source("art://demo/sha256/" + "b" * 64, "unknown_artifact"),)),
              claim(fx, "ok", "/g"), claim(fx, "body", "/g", problem="not_cell_derived"))
    result = await fx.run("report.citations_resolve", claims=claims)
    assert result.status == "fail"
    assert result.message == ('3 claim sources do not resolve: "g" (evidence_generated), "p" (pointer_absent), '
                              '"n" (unknown_artifact)')
    assert [u["claim"] for u in result.details["unresolved"]] == ["g", "p", "n"]
    assert (await fx.run("report.citations_resolve", claims=claims[3:])).status == "pass"


async def test_claims_cited_fails_a_number_fact_or_method_claim_without_a_source():
    fx = reporter()
    bare = tuple(StepClaim(claim=Claim(id=k, text=k, kind=k, value=1.0 if k == "number" else None), sources=())
                 for k in ("number", "fact", "method", "interpretation"))
    result = await fx.run("report.claims_cited", claims=bare)
    assert (result.status, plain(result.details)) == ("fail", {"uncited": ["number", "fact", "method"]})
    assert result.message == '3 claims have no source: "number", "fact", "method"'
    assert (await fx.run("report.claims_cited", claims=(bare[3], claim(fx, "g", "/g")))).status == "pass"


# --- report.sections_present and report.limitations_present -------------------------------------------------------------------


ADR = ["Context", "Decision", "Alternatives considered", "Consequences", "Reversal trigger", "Hand-off"]


async def test_sections_present_needs_each_required_heading_line():
    fx = reporter()
    full = "\n\n".join(f"## {h}\ntext" for h in ADR) + "\n"
    assert (await fx.run("report.sections_present", {"required": ADR}, outputs=fx.written(report=full))).status == "pass"
    spaced = full.replace("## Decision\n", "  ## Decision   \n")                         # surrounding spaces do not count
    assert (await fx.run("report.sections_present", {"required": ADR}, outputs=fx.written(report=spaced))).status == "pass"
    lower = full.replace("## Reversal trigger", "## reversal trigger").replace("## Hand-off", "### Hand-off")
    result = await fx.run("report.sections_present", {"required": ADR}, outputs=fx.written(report=lower))
    assert (result.status, result.message) == ("fail", "missing ## Reversal trigger, ## Hand-off")
    assert plain(result.details) == {"missing": [{"output": "report", "heading": "Reversal trigger"},
                                          {"output": "report", "heading": "Hand-off"}]}


async def test_sections_present_needs_a_list_of_headings():
    fx = reporter()
    result = await fx.run("report.sections_present", {"required": "Context"}, outputs=fx.written(report="## Context\n"))
    assert (result.status, result.details["reason"]) == ("error", "bad_args")


async def test_a_heading_bound_to_an_agent_output_is_printed_quoted():
    fx = reporter()
    planted = ["ZQX-SENTINEL-41 alice@example.com 7319.8642"]
    result = await fx.run("report.sections_present", {"required": "$steps.ab.analyze.result.headings"},
                          resolved={"required": planted}, outputs=fx.written(report="## Other\n"))
    assert result.status == "fail" and result.message == 'missing "## ZQX-SENTINEL-41 alice@example.com 7319.8642"'
    assert leaks(result) == []


@pytest.mark.parametrize(("text", "state"), [
    ("## Result\nok\n", "absent"),
    ("## Assumptions and limitations\n\n   \n## Next\nnot this section\n", "empty"),
    ("## Assumptions and limitations\n\n- small sample\n", None),
])
async def test_limitations_present_needs_a_non_blank_line_in_its_section(text, state):
    fx = reporter()
    result = await fx.run("report.limitations_present", outputs=fx.written(report=text))
    if state is None:
        assert result.status == "pass"
    else:
        assert (result.status, plain(result.details)) == ("fail", {"missing": [{"output": "report", "section": state}]})


# --- report.prereg_adherence ----------------------------------------------------------------------------------------------------


def ab_block(**fields: Any) -> Preregistration:
    return Preregistration(**{"primary_metric": "conversion_rate", "multiplicity": "holm",
                              "hypotheses": (Hypothesis(id="H1", claim="c", family="welch_t", alpha=0.01),), **fields})


async def adherence(prereg: Preregistration | None, text: str, *, confirmatory: bool = True) -> CheckResult:
    fx = reporter(prereg=prereg, confirmatory=confirmatory)
    return await fx.run("report.prereg_adherence", outputs=fx.written(report=text))


async def test_an_alpha_authored_on_h1_only_is_the_one_the_section_must_print():
    good = "## Pre-registration\n\nPrimary metric: conversion rate; H1 at α = 0.01; Holm correction.\n\n## Result\nx\n"
    assert (await adherence(ab_block(), good)).status == "pass"
    block_alpha = await adherence(ab_block(), good.replace("0.01", "0.05"))
    assert block_alpha.status == "fail"
    assert plain(block_alpha.details["missing"]) == [{"output": "report", "item": "alpha", "hypothesis": "H1", "expected": 0.01,
                                                      "found": ["0.05"]}]
    assert block_alpha.message == "## Pre-registration does not name: the alpha of H1"


@pytest.mark.parametrize(("alpha", "stated"), [
    (0.01, "H0: the difference is 0"), (0.01, "1 hypothesis, 0 interim looks"), (0.01, "alpha = 0.0"), (0.01, "0% of users"),
    (0.05, "H0: the difference is 0.0"), (0.05, "0.0% of users"), (0.005, "0% of users")])
async def test_a_number_that_cannot_tell_alpha_from_zero_does_not_state_it(alpha, stated):
    """6.4: alpha is 'printed as a number that traces to it'; M4b's half-unit tolerance lets '0', '0.0' and '0%' trace every
    alpha up to their precision, so a token that prints zero never states one. NF3: at alpha 0.05 only this rule refuses
    '0.0' (twice alpha is out of its reach); '0%' against 0.005 is the same case on the percent reading."""
    block = ab_block(hypotheses=(Hypothesis(id="H1", claim="c", family="welch_t", alpha=alpha),))
    result = await adherence(block, f"## Pre-registration\n\nPrimary metric: conversion rate. {stated}. Holm correction.\n")
    assert result.status == "fail"
    assert [(m["item"], m["expected"]) for m in result.details["missing"]] == [("alpha", alpha)]


@pytest.mark.parametrize("stated", ["alpha = 0.01", "a 1% level", "alpha = .01", "alpha = 1e-2", "alpha = 0.010",
                                    "reject H0 when p < 0.01"])
async def test_alpha_printed_with_a_precision_that_tells_it_from_zero_states_it(stated):
    result = await adherence(ab_block(), f"## Pre-registration\n\nPrimary metric: conversion rate. {stated}. Holm correction.\n")
    assert result.status == "pass", stated


@pytest.mark.parametrize(("alpha", "stated", "status"), [
    (0.05, "alpha = 0.1", "fail"), (0.05, "MDE 0.1 at power 0.8", "fail"), (0.005, "alpha = 0.01", "fail"),
    (0.005, "a 1% level", "fail"), (0.05, "alpha = 0.05", "pass"), (0.1, "alpha = 0.1", "pass"), (0.005, "alpha = 0.005", "pass"),
    (1 / 60, "alpha = 0.0167", "pass"),
    (0.025, "alpha = 0.02", "fail"), (0.025, "alpha = 0.03", "fail"), (0.025, "a 2% level", "fail"),
    (0.15, "alpha = 0.1", "fail"), (0.15, "alpha = 0.2", "fail"), (0.05, "alpha = 0.05%", "fail"),
    (1 / 60, "alpha = 0.02", "fail"), (0.072, "alpha = 0.07", "fail"),         # a unit between a tenth and a fifth of alpha
    (0.025, "alpha = 2.5%", "pass"), (1 / 60, "alpha = 0.017", "pass"),
    (0.01, "n = 0.0e400; alpha = 0.01", "pass"), (0.01, "n = 0.0e400", "fail"), (0.01, "alpha = 0e350", "fail"),  # the guard
    (0.05, "alpha = 0.051", "fail"), (0.05, "alpha = 0.049", "fail"), (0.025, "alpha = 2.6%", "fail"),  # half a unit, no more
    (0.05, "alpha = 0.0504", "fail"),                                                  # the exact branch's tolerance
    (0.05, "alpha 0.05 - 80% power", "pass"), (0.05, "an MDE of 4 to 6%", "fail")])   # an inherited unit (R2-B1)
async def test_a_number_that_cannot_tell_alpha_from_twice_alpha_does_not_state_it(alpha, stated, status):
    """BR1: M4b's inclusive half-unit tolerance lets '0.1' trace 0.05 and '1%' trace 0.005, so neither states it; an alpha
    authored with more digits than the section prints (1/60 as 0.0167 or 0.017) still does. NF1: a rounded print needs two
    significant digits of alpha ('0.02' and '0.03' do not state 0.025, nor '0.1' and '0.2' 0.15), and a % or pp token is read
    only as 100 alpha ('0.05%' does not state 0.05)."""
    block = ab_block(hypotheses=(Hypothesis(id="H1", claim="c", family="welch_t", alpha=alpha),))
    result = await adherence(block, f"## Pre-registration\n\nPrimary metric: conversion rate. {stated}. Holm correction.\n")
    assert (result.status, [m["item"] for m in result.details.get("missing", ())]) == (
        status, ["alpha"] if status == "fail" else []), stated


async def test_a_failing_section_records_what_it_printed_so_two_failures_never_share_bytes():
    """S3 with Revision 13 ruling 19: an override holds only while the result's bytes do not change."""
    def section(stated: str) -> str:
        return f"## Pre-registration\n\nconversion rate; H1 at {stated}.\n"
    first, second, again = [await adherence(ab_block(), section(s)) for s in ("alpha = 0.05; Holm",
                                                                                "alpha = 0.5 at power 0.8; Holm",
                                                                                "alpha = 0.05; Holm")]
    assert first.status == second.status == "fail"
    assert jcs(first.model_dump(mode="json")) != jcs(second.model_dump(mode="json"))
    assert jcs(first.model_dump(mode="json")) == jcs(again.model_dump(mode="json"))
    assert plain(second.details["missing"]) == [{"output": "report", "item": "alpha", "hypothesis": "H1", "expected": 0.01,
                                                 "found": ["0.5", "0.8"]}]        # every token, in text order
    bonferroni, hochberg = [await adherence(ab_block(), section(f"alpha = 0.01; {m}")) for m in ("Bonferroni", "Hochberg")]
    assert [m["item"] for m in bonferroni.details["missing"]] == [m["item"] for m in hochberg.details["missing"]] == [
        "multiplicity"]
    assert jcs(bonferroni.model_dump(mode="json")) != jcs(hochberg.model_dump(mode="json"))
    assert [s["output"] for s in bonferroni.details["sections"]] == ["report"]


async def test_after_an_approved_deviation_the_section_may_state_the_registered_or_the_deviated_value():
    """6.4's last paragraph: a step allowed to deviate does not fail; the registered value, which the published report
    keeps beside the publisher's deviation list (M5-D22), passes too."""
    p = ab_block(hypotheses=(Hypothesis(id="H1", claim="c", family="welch_t", alpha=0.05),))
    fx = reporter(prereg=p)
    alpha = (dev("hypotheses.H1.alpha", 0.01),)
    for stated, status in (("0.05", "pass"), ("0.01", "pass"), ("0.2", "fail")):
        text = f"## Pre-registration\n\nconversion rate; H1 at α = {stated}; Holm.\n"
        result = await fx.run("report.prereg_adherence", outputs=fx.written(report=text), deviations=alpha)
        assert result.status == status, stated
    assert plain(result.details["missing"]) == [{"output": "report", "item": "alpha", "hypothesis": "H1", "expected": 0.01,
                                                 "registered": 0.05, "found": ["0.2"]}]
    multiplicity = (dev("multiplicity", "bonferroni"), dev("primary_metric", "revenue_per_user", GATE2))
    for stated, status in (("conversion rate; Holm", "pass"), ("revenue per user; Bonferroni", "pass"),
                           ("conversion rate; Hochberg", "fail"), ("orders; Holm", "fail")):
        text = f"## Pre-registration\n\n{stated}; α = 0.05.\n"
        result = await fx.run("report.prereg_adherence", outputs=fx.written(report=text), deviations=multiplicity)
        assert result.status == status, stated


@pytest.mark.parametrize(("multiplicity", "stated"), [
    ("hochberg", "Benjamini-Hochberg FDR control"), ("hochberg", "Benjamini and Hochberg FDR control"),
    ("bonferroni", "Holm-Bonferroni step-down"), ("bonferroni", "Bonferroni–Holm step-down"), ("none", "nonetheless")])
async def test_a_longer_or_another_procedures_name_does_not_name_the_locked_multiplicity(multiplicity, stated):
    """Ruling 22's reading: a name is matched as whole words, and never inside a longer, different procedure's name."""
    result = await adherence(ab_block(multiplicity=multiplicity),
                             f"## Pre-registration\n\nPrimary metric: conversion rate; alpha = 0.01; {stated}.\n")
    assert result.status == "fail" and [m["item"] for m in result.details["missing"]] == ["multiplicity"]


@pytest.mark.parametrize(("multiplicity", "stated"), [
    ("hochberg", "Hochberg step-up"), ("hochberg", "not Benjamini-Hochberg: Hochberg's step-up"),
    ("bonferroni", "Bonferroni correction"), ("holm", "Holm-Bonferroni step-down"),
    ("holm", "Holm's correction"), ("holm", "post hoc paired t Holm"),
    ("benjamini_hochberg", "Benjamini–Hochberg"), ("none", "multiplicity: none"),
    ("benjamini_yekutieli", "benjamini_yekutieli")])
async def test_the_locked_multiplicity_named_as_words_passes(multiplicity, stated):
    result = await adherence(ab_block(multiplicity=multiplicity),
                             f"## Pre-registration\n\nPrimary metric: conversion rate; alpha = 0.01; {stated}.\n")
    assert result.status == "pass", stated


@pytest.mark.parametrize(("metric", "stated", "status"), [
    ("mse", "RMSE", "fail"), ("brier", "Brier skill score", "fail"), ("accuracy", "balanced accuracy", "fail"),
    ("converted", "unconverted users", "fail"), ("mse", "MSE", "pass"), ("brier", "Brier score", "pass"),
    ("pr_auc", "PR-AUC", "pass"), ("balanced_accuracy", "balanced accuracy", "pass")])
async def test_the_primary_metric_is_named_as_whole_words(metric, stated, status):
    result = await adherence(ab_block(primary_metric=metric), f"## Pre-registration\n\nPrimary metric: {stated}; alpha = 0.01; "
                                                              "Holm.\n")
    assert result.status == status, stated


async def test_the_section_must_exist_and_name_the_metric_and_the_multiplicity():
    missing = await adherence(ab_block(), "## Result\nx\n")
    assert plain(missing.details["missing"]) == [{"output": "report", "item": "section"}]
    bare = await adherence(ab_block(), "## Pre-registration\n\nalpha 0.01\n")
    assert [m["item"] for m in bare.details["missing"]] == ["primary_metric", "multiplicity"]


async def test_an_ml_report_naming_its_metric_and_no_multiplicity_passes():
    ml = Preregistration(primary_metric="roc_auc", cv_scheme="stratified_kfold", baselines=("dummy_most_frequent",))
    assert (await adherence(ml, "## Pre-registration\n\nThe primary metric is ROC AUC.\n")).status == "pass"


def sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


async def test_an_exploratory_heading_fails_only_when_exploratory_results_are_not_allowed():
    text = "## Pre-registration\n\nconversion rate, α = 0.01, Holm.\n\n## Exploratory (not confirmatory)\nx\n"
    assert (await adherence(ab_block(), text)).status == "pass"
    closed = await adherence(ab_block(exploratory_allowed=False), text)
    assert closed.status == "fail" and plain(closed.details["exploratory"]) == [
        {"output": "report", "line": 5, "sha256": sha("## Exploratory (not confirmatory)")}]
    not_confirmatory = await adherence(ab_block(exploratory_allowed=False), "  ## Exploratory \nx\n", confirmatory=False)
    assert plain(not_confirmatory.details) == {"exploratory": [{"output": "report", "line": 1, "sha256": sha("## Exploratory")}]}
    assert (await adherence(ab_block(), "## Result\nx\n", confirmatory=False)).status == "pass"


async def test_two_different_exploratory_headings_at_one_line_never_share_bytes():
    """S3 with Revision 13 ruling 19: each Exploratory item records its heading's sha256, so an override given for one
    exploratory section does not hold over a different one at the same line."""
    good = "## Pre-registration\n\nPrimary metric: conversion rate; H1 at alpha = 0.01; Holm.\n\n"
    closed = ab_block(exploratory_allowed=False)
    country, device, again = [await adherence(closed, f"{good}## Exploratory: uplift by {by}\nx\n")
                              for by in ("country", "device and hour", "country")]
    assert country.status == device.status == "fail"
    assert [e["line"] for e in country.details["exploratory"]] == [e["line"] for e in device.details["exploratory"]] == [5]
    assert jcs(country.model_dump(mode="json")) != jcs(device.model_dump(mode="json"))
    assert jcs(country.model_dump(mode="json")) == jcs(again.model_dump(mode="json"))


async def test_a_plan_without_a_pre_registration_has_nothing_to_adhere_to():
    result = await adherence(None, "## Result\nx\n")
    assert (result.status, result.message) == ("pass", "the plan has no pre-registration")


# --- report.why_not_present (ruling 16) -----------------------------------------------------------------------------------------


def db_adr(record: dict) -> Fixture:
    """`db.select_engine`'s shape: `db.select` (tables.evaluate), `db.resolve_tie` (a planner) and the `db.adr` step."""
    select = make_step("db.select", kind="tool", tool="tables.evaluate", outputs=(out("db_choice", "method_choice.json"),))
    resolve = make_step("db.resolve_tie", inputs=(("db_choice", "db.select.db_choice"),),
                        outputs=(out("db_choice", "method_choice.json"),))
    adr = make_step("db.adr", inputs=(("db_choice", "db.resolve_tie.db_choice"), ("db_choice_table", "db.select.db_choice")),
                    outputs=(out("adr", "report.md"),))
    fx = Fixture(make_plan([select, resolve, adr]), "db.adr")
    fx.produce("db.select", db_choice=record)
    fx.produce("db.resolve_tie", db_choice=record)
    return fx


def graph_record() -> dict:
    record = evaluate_table(table("db.selection", "db_selection.csv"), {"workload": {"kind": "oltp"}, "data": {"shape": "graph"}})
    assert record["rule_id"] == "graph" and record["selected"]["alternatives"] == "{postgresql_recursive_cte,apache_age}"
    record.update(choice_id="db.select:db_selection.csv", inputs={}, decided_by="table", chosen=None)
    return MethodChoice.model_validate(record).model_dump(mode="json")


GOOD_ADR = "## Alternatives considered\n\nPostgreSQL recursive CTEs serve three hops; Apache AGE adds openCypher.\n"


@pytest.mark.parametrize("binding", ["$steps.db.select.db_choice.selected.alternatives", "$steps.db.select.db_choice"])
async def test_an_adr_must_name_every_alternative_of_the_platform_record(binding):
    fx = db_adr(graph_record())
    good = await fx.run("report.why_not_present", {"alternatives": binding}, outputs=fx.written(adr=GOOD_ADR))
    assert (good.status, plain(good.details)) == ("pass", {"literals": ["apache_age", "postgresql_recursive_cte"]})
    omitted = await fx.run("report.why_not_present", {"alternatives": binding},
                           outputs=fx.written(adr="PostgreSQL recursive CTEs only.\n"))
    assert (omitted.status, omitted.message) == ("fail", "does not name: apache_age")
    assert plain(omitted.details["missing"]) == [{"output": "adr", "literal": "apache_age"}]


async def test_alternatives_bound_to_an_agent_steps_record_are_error():
    fx = db_adr(graph_record())
    result = await fx.run("report.why_not_present", {"alternatives": "$steps.db.resolve_tie.db_choice.selected.alternatives"},
                          outputs=fx.written(adr=GOOD_ADR))
    assert (result.status, result.details["reason"]) == ("error", "not_a_platform_record")


def memo(record: dict) -> Fixture:
    select = make_step("ht.select", kind="tool", tool="tables.evaluate", outputs=(out("method", "method_choice.json"),))
    write = make_step("ht.memo", inputs=(("method", "ht.select.method"),), outputs=(out("memo", "report.md"),))
    fx = Fixture(make_plan([select, write]), "ht.memo")
    fx.produce("ht.select", method=record)
    return fx


async def why_not(record: dict, text: str, binding: str = "$steps.ht.select.method") -> CheckResult:
    fx = memo(record)
    return await fx.run("report.why_not_present", {"alternatives": binding}, outputs=fx.written(memo=text))


async def test_cont2_needs_student_t_named():
    assert (await why_not(selector_record("cont2"), "Welch's t was run.\n")).status == "fail"
    passed = await why_not(selector_record("cont2"), "Student's t assumes equal variances.\n")
    assert (passed.status, plain(passed.details)) == ("pass", {"literals": ["student_t"]})


async def test_the_count_rows_prose_clauses_give_no_literal():
    result = await why_not(selector_record("count"), "Nothing here.\n")
    assert (result.status, plain(result.details)) == ("pass", {"literals": []})


async def test_a_list_of_names_matches_with_an_en_dash_a_hyphen_or_a_space():
    tie = selector_record("default")                                    # options welch_t, mann_whitney_u, permutation_test
    text = "Welch t, Mann–Whitney U and a permutation-test were considered.\n"
    assert (await why_not(tie, text, "$steps.ht.select.method.options")).status == "pass"
    result = await why_not(tie, text.replace("permutation-test", "bootstrap"), "$steps.ht.select.method.options")
    assert result.status == "fail" and plain(result.details["missing"]) == [{"output": "memo", "literal": "permutation_test"}]


@pytest.mark.parametrize(("memo", "status", "message"), [
    ("We ran the Brunner–Munzel studentized permutation test; no other test was considered.\n", "fail",
     "does not name: brunner_munzel"),
    ("We ran the Brunner–Munzel studentized permutation test and report the Brunner–Munzel CI for delta; no other test was "
     "considered.\n", "fail", "does not name: brunner_munzel"),
    ("We ran the Brunner–Munzel studentized permutation test; the asymptotic Brunner–Munzel test needs larger arms.\n", "pass",
     "every alternative is named")])
async def test_the_chosen_tests_longer_name_does_not_name_the_rejected_test(memo, status, message):
    """BR2: on small ordinal arms the literal brunner_munzel is a whole-word part of the chosen
    brunner_munzel_studentized_permutation, which `_LONGER` lists; NF2: and of that row's own ci_method
    brunner_munzel_ci_for_delta."""
    result = await why_not(selector_record("ord2_small"), memo)
    assert (result.status, result.message, plain(result.details["literals"])) == (status, message, ["brunner_munzel"])


def test_every_whole_word_containment_pair_among_the_tables_names_is_in_longer():
    """BR2 with F1 and NF2: a table edit cannot make one name a whole-word part of another unseen. In every
    skills/*/tables/*.csv the scan reads each name the check can treat as a literal (the leading names of a row's `why_not`
    clauses, the members of its `out.options` and `out.alternatives` set cells, and every `out.*` cell that is one identifier:
    `out.test`, `out.fallback`, `out.ci_method` and the rest) against every identifier of that table's `out.*` cells.
    chart_choice's `out.override_reason` is free text that names the rejected chart on purpose, so it is on neither side."""
    identifier = re.compile(r"[a-z][a-z0-9_]*")
    pairs: set[tuple[str, str]] = set()
    for path in sorted(ROOT.glob("skills/*/tables/*.csv")):
        literals: set[str] = set()
        longer: set[str] = set()
        for row in table(path.parent.parent.name, path.name).rows:
            cells = {k: v for k, v in row.items()
                     if k.startswith("out.") and (path.name, k) != ("chart_choice.csv", "out.override_reason")}
            literals |= {v for v in cells.values() if identifier.fullmatch(v)}
            literals |= {m for k in ("out.options", "out.alternatives") for m in _set_cell(cells.get(k, "*")) or ()}
            literals |= {m.group(1) for m in map(_CLAUSE.match, row.get("why_not", "").split(";")) if m is not None}
            longer |= {name for v in cells.values() for name in identifier.findall(v)}
        literals -= {"*", "none", "tie", ""}
        pairs |= {(a, b) for a in literals for b in longer | literals
                  if a != b and re.search(rf"(?:^|_){re.escape(a)}(?:_|$)", b)}
    assert {("brunner_munzel", "brunner_munzel_studentized_permutation"), ("brunner_munzel", "brunner_munzel_ci_for_delta"),
            ("postgresql", "postgresql_unlogged_table"), ("bar", "stacked_bar")} <= pairs
    pairs -= {("holm", "paired_t_holm")}           # paired t with Holm's correction names Holm (recheck R2-B2)
    assert sorted((a, b) for a, b in pairs if b not in _LONGER.get(a, ())) == []


async def test_a_path_to_anything_but_a_set_cell_or_a_list_of_names_is_error():
    result = await why_not(selector_record("cont2"), "x\n", "$steps.ht.select.method.selected")
    assert (result.status, result.details["reason"]) == ("error", "bad_alternatives")


async def test_planted_values_in_a_memo_reach_no_prompt():
    result = await why_not(selector_record("cont2"), "alice@example.com ZQX-SENTINEL-41 7319.8642\n")
    assert result.status == "fail" and leaks(result) == []


async def test_planted_values_reach_no_prompt_from_the_claim_and_section_checks():
    """M5-F ruling 18 over the other report templates: claim text and sources, and every line of the report."""
    fx = reporter(prereg=ab_block(exploratory_allowed=False))
    planted = "ZQX-SENTINEL-41 alice@example.com 7319.8642"
    ref = f"{alias('ab.analyze', 'result')}#/{planted}"
    claims = (StepClaim(claim=Claim(id="g", text=planted, kind="fact", sources=(ref,)),
                        sources=(ResolvedSource(ref=ref, sha256=None, kind="artifact", locator=f"/{planted}",
                                                problem="pointer_absent"),)),
              StepClaim(claim=Claim(id="h", text=planted, kind="method"), sources=()))
    text = f"## Pre-registration\n{planted}\n\n## Exploratory {planted}\n\n## Assumptions and limitations\n\n"
    outputs = fx.written(report=text)
    for check_id in ("report.citations_resolve", "report.claims_cited", "report.limitations_present",
                     "report.prereg_adherence"):
        result = await fx.run(check_id, outputs=outputs, claims=claims)
        assert result.status == "fail" and leaks(result) == [], check_id
