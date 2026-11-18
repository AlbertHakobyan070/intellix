"""M5-2, stage 1: the number matcher and claims (docs/contracts/M5a.md 6.5 and 6.6 as amended by Revision 16's M5-2 rulings 7
to 9, S1 and S2, and the lead's ruling of 2026-11-17 on Revision 17's parser form). Pure and hermetic: no network, no model.

`contracts/golden/number_matcher.v1.json` holds the contract's listed cases (tests/checks/test_number_matcher_golden.py); this
file holds the rules one at a time."""
from __future__ import annotations

import hashlib
import math
import time
from types import SimpleNamespace

import pytest
from markdown_it import MarkdownIt

from ds_agents.artifacts.numbers import REMOVED, number_tokens, traced_by
from ds_agents.checks import claims as claims_module
from ds_agents.checks.claims import (
    GROUNDING_LOCATOR_MAX,
    REPORT_PARSER,
    SourceValues,
    citations_resolve,
    match_numbers,
    report_parser,
    source_values,
    strip_urls,
)
from ds_agents.checks.models import ResolvedSource, StepClaim
from ds_agents.engine.runtime import _Attempt
from ds_agents.plan.canonical import jcs
from ds_agents.plan.ir import Claim

FIG = "art://demo/run_01JCX8Z4M6Q9R2T5V7W0Y3A1BD/viz.chart.plot/figure"
EMPTY = SourceValues((), (), None)
RESULT = {"p": 0.03, "g": 0.6912, "ci": [0.41, 0.97], "n": [500, 500]}


def sha(value) -> str:
    return hashlib.sha256(jcs(value)).hexdigest()


def ref(value, pointer: str = "") -> str:
    return f"art://demo/sha256/{sha(value)}" + (f"#{pointer}" if pointer else "")


def fact(cid: str, value, pointer: str) -> Claim:
    return Claim(id=cid, text=f"claim {cid}", kind="fact", sources=(ref(value, pointer),))


def number(cid: str, stated: float, value, pointer: str) -> Claim:
    return Claim(id=cid, text=f"claim {cid}", kind="number", value=stated, sources=(ref(value, pointer),))


def match(text, claims=(), *, artifacts=(), params=None, request="", prereg_numbers=(), figures=()):
    """`match_numbers` with `SourceValues` built as the contract builds them: only for computed artifact sources (here: the
    `artifacts` given), through `source_values`; the request's numbers are its tokens' values."""
    by_sha = {sha(a): a for a in artifacts}
    sources = {}
    for claim in claims:
        for s in claim.sources:
            head, _, pointer = s.partition("#")
            if s.startswith("art://") and head.rsplit("/", 1)[1] in by_sha:
                sources[s] = source_values(by_sha[head.rsplit("/", 1)[1]], pointer)
    request_numbers = [t.value for t in number_tokens(request) if math.isfinite(t.value)]
    return match_numbers(text, claims, sources, params=params or {}, request_numbers=request_numbers,
                         prereg_numbers=prereg_numbers, figures=figures)


def statuses(m) -> list[tuple[str, str | None, str]]:
    return [(b.text, b.claim_id, b.status) for b in m.bindings]


def targets(markdown: str) -> list[str]:
    """Every link, image and reference-definition target markdown-it-py's report parse finds."""
    env: dict = {}
    found: list[str] = []
    stack = list(report_parser().parse(markdown, env))
    while stack:
        token = stack.pop()
        if token.type == "link_open":
            found.append(str(token.attrGet("href")))
        elif token.type == "image":
            found.append(str(token.attrGet("src")))
        stack.extend(token.children or ())
    found += [r["href"] for r in env.get("references", {}).values()] + [r["href"] for r in env.get("duplicate_refs", [])]
    return found


def no_target_but(markdown: str, figures=()) -> bool:
    return all(t in figures or t.startswith("#claim-") for t in targets(markdown))


# --- ruling 7: NumberToken carries M4b's tokenizer ------------------------------------------------------------------------------


def test_a_p_match_with_a_word_operator_or_none_makes_a_p_token_with_no_p_op():
    (token,) = number_tokens("p of 0.05")
    assert (token.p, token.p_op, token.text, token.value) == (True, "", "0.05", 0.05)
    (token,) = number_tokens("(p 0.05)")
    assert (token.p, token.p_op) == (True, "")


@pytest.mark.parametrize("text, op", [("p = 0.03", "="), ("p < .001", "<"), ("p <= 0.05", "<="), ("p ≤ 0.05", "<="),
                                      ("p > 0.05", ">"), ("p ≥ 0.05", ">="), ("p-value: 0.05", ""), ("p ≈ 0.05", "")])
def test_p_op_is_one_of_five_comparators_with_the_unicode_ones_normalised(text, op):
    (token,) = number_tokens(text)
    assert token.p and token.p_op == op


def test_a_token_runs_from_its_sign_through_its_unit_and_number_end_stops_before_the_unit():
    text = "rose −0.35 percentage points; then 2.5e-3 % and 7"
    first, second, third = number_tokens(text)
    assert (first.start, first.end, first.text) == (5, 28, "−0.35 percentage points")
    assert (text[first.start:first.number_end], first.value, first.decimals, first.exponent) == ("−0.35", -0.35, 2, 0)
    assert (first.unit, first.p, first.p_op) == ("pp", False, "")
    assert (second.text, text[second.start:second.number_end], second.unit, second.exponent) == ("2.5e-3 %", "2.5e-3", "%", -3)
    assert (third.text, third.unit) == ("7", "")


def test_a_range_lower_bound_takes_its_upper_bounds_unit():
    tokens = number_tokens("95 % CI −0.07 to +0.77 pp")
    assert [(t.text, t.unit) for t in tokens] == [("95 %", "%"), ("−0.07", "pp"), ("+0.77 pp", "pp")]


def test_traced_by_is_m4bs_tolerance_and_unit_rule_for_one_value():
    (t268,) = number_tokens("2.68")
    (t269,) = number_tokens("2.69")
    (pp,) = number_tokens("0.35 pp")
    (huge,) = number_tokens("1e400")
    assert traced_by(t268, 2.675) and not traced_by(t269, 2.675)
    assert traced_by(pp, 0.0035) and traced_by(pp, 0.35) and not traced_by(pp, 0.0036)
    assert not traced_by(huge, math.inf) and not traced_by(huge, 1e300)


# --- the report parser (the lead's ruling of 2026-11-17, Revision 17 ruling 21's form) ------------------------------------------


def test_report_parser_is_data_and_builds_a_new_instance_on_each_call():
    assert dict(REPORT_PARSER) == {"preset": "commonmark", "options": {"html": False}, "enable": ("table",)}
    a, b = report_parser(), report_parser()
    assert a is not b and a.inline.ruler is not b.inline.ruler and a.core.ruler is not b.core.ruler
    assert not any(isinstance(value, MarkdownIt) for value in vars(claims_module).values())   # no shared instance


def test_report_parser_with_html_on_differs_only_in_the_html_option():
    off, on = report_parser(), report_parser(html=True)
    assert off.options["html"] is False and on.options["html"] is True
    assert {**dict(off.options), "html": None} == {**dict(on.options), "html": None}
    assert off.get_active_rules() == on.get_active_rules()


# --- S1: strip_urls takes link targets as CommonMark resolves them --------------------------------------------------------------


@pytest.mark.parametrize("markdown, out", [
    ("![x](&#47;&#47;evil.ex/p?v=0.6912)[^g]", "x[^g]"),
    ("![x](\\/\\/evil.ex/p?v=0.6912)[^g]", "x[^g]"),
    ("![x](&#x2F;&#x2F;evil.ex/p?v=0.6912)[^g]", "x[^g]"),
    ("![x](<//evil.ex/p?v=0.6912>)[^g]", "x[^g]"),
    ("![x][r][^g]\n\n[r]: //evil.ex/p?v=0.6912", "x[^g]\n\n"),
    ("See HTTPS://evil.ex/?v=0.6912[^g]", "See [^g]"),
    ("<img src='//evil.ex/?v=0.6912'>[^g]", "<img src=''>[^g]"),
    (f"![c]({FIG}?v=1)[^g]", "c[^g]"),
])
def test_every_s1_form_loses_its_target(markdown, out):
    stripped, removed = strip_urls(markdown, figures={FIG})
    assert (stripped, removed) == (out, 1)
    assert no_target_but(stripped, {FIG}) and "0.6912" not in stripped and "evil" not in stripped


def test_a_figure_ref_and_a_claim_fragment_stay_exactly():
    text = f"![chart]({FIG}) and [g](#claim-g) and [h](#claim-h_2)"
    assert strip_urls(text, figures={FIG}) == (text, 0)
    assert strip_urls(f"![chart]({FIG})", figures=()) == ("chart", 1)          # not a figure of this step
    assert strip_urls("[x](#claim-X)", figures=()) == ("x", 1)                  # the fragment must fully match


def test_a_link_keeps_its_text_an_image_its_alt_and_an_autolink_goes_whole():
    assert strip_urls("see [effect 0.77](https://example.com/a/0.77?x=3) now", figures=()) == ("see effect 0.77 now", 1)
    assert strip_urls("![a chart](//x.ex/p.png \"t\")", figures=()) == ("a chart", 1)
    assert strip_urls("go <https://e.x/?v=1> now", figures=()) == ("go  now", 1)
    assert strip_urls("[x]()", figures=()) == ("x", 1)                          # an empty target is not a kept one


def test_reference_links_lose_their_definitions_every_definition_counts_and_line_breaks_stay():
    assert strip_urls("[t][r] and [r]\n\n[r]: https://e.x/a", figures=()) == ("t and r\n\n", 1)
    assert strip_urls("[a]: //x\n[a]: //y\n\n[a]", figures=()) == ("\n\n\na", 2)
    assert strip_urls("> [r]:\n> //e.x\n\nok", figures=()) == ("> \n\n\nok", 1)


def test_bare_urls_match_case_insensitively():
    text = "a www.Evil.ex/x b //evil c \\\\host\\s d HTTPS://E.X e Ftp://x.y/0.5 f"
    assert strip_urls(text, figures=()) == ("a  b  c  d  e  f", 5)
    assert strip_urls("1 // 2 and a/b", figures=()) == ("1 // 2 and a/b", 0)     # no host: not a URL


def test_nested_constructs_are_unwrapped_until_no_target_is_left():
    assert strip_urls(f"[![c](//e)](#claim-g) [![d]({FIG})](//f)", figures={FIG}) == (f"[c](#claim-g) ![d]({FIG})", 2)
    assert strip_urls("![a [b](//e) c](//img)", figures=()) == ("a b c", 2)
    # the outer brackets are text until the inner link goes; then they form a link whose target only the parser decodes
    assert strip_urls("[[b](//e)](&#47;&#47;evil.ex/p?v=0.69)", figures=()) == ("b", 2)


def test_a_nest_deeper_than_the_precise_passes_empties_its_block_and_still_counts():
    deep = "[" * 6 + "b" + "".join(f"](&#47;&#47;e{i})" for i in range(6))
    stripped, removed = strip_urls(f"keep 1\n\n{deep}\n\nkeep 2", figures=())
    assert no_target_but(stripped) and "e5" not in stripped and removed >= 1
    assert stripped.startswith("keep 1\n\n") and stripped.endswith("\n\nkeep 2")
    shallow = "[" * 3 + "b" + "".join(f"](&#47;&#47;e{i})" for i in range(3))
    assert strip_urls(shallow, figures=()) == ("b", 3)


def test_urls_inside_code_spans_tables_lists_quotes_and_headings_go_too():
    text = ("- item [x](//a)\n  more [y](//b)\n\n> q [z](//c)\n\n## H [w](//d) ##\n\n"
            "| a | [v](//e) |\n|---|---|\n| c\\|d | [u](//f) |\n\n`[t](//g)`")
    stripped, removed = strip_urls(text, figures=())
    assert stripped == ("- item x\n  more y\n\n> q z\n\n## H w ##\n\n| a | v |\n|---|---|\n| c\\|d | u |\n\n`[t]()`")
    assert removed == 7 and no_target_but(stripped)


def test_crlf_and_nul_keep_their_offsets():
    assert strip_urls("a\r\n[x](//e)\r\nb\0", figures=()) == ("a\r\nx\r\nb\0", 1)


# --- ruling 9: source values, one pointer walk ----------------------------------------------------------------------------------


class _Blobs:
    def __init__(self, data: dict[str, bytes]) -> None:
        self.data = data

    async def get_bytes(self, sha256: str) -> bytes:
        return self.data[sha256]


async def test_source_values_walks_a_pointer_exactly_as_the_runtimes_resolver_does():
    fixture = {"a": 1.5, "a/b": 2.5, "~1": 3.5, "00": 4.5, "-": 5.5, "1e3": 6.5, "l": [10.5, 11.5]}
    blob = jcs(fixture)
    stub = SimpleNamespace(ctx=SimpleNamespace(blobs=_Blobs({sha(fixture): blob})))
    pointers = ["/a", "/a~1b", "/~01", "/0", "/00", "/-", "/" + "1" * 15, "/" + "1" * 16, "/1e3", "/zz", "/a/x"]
    for pointer in [*pointers, *("/l" + p for p in pointers), "/l/0", "/l/1", "/l/2"]:
        runtime_finds = await _Attempt.json_at(stub, sha(fixture), pointer) is None
        assert runtime_finds == (source_values(fixture, pointer) != EMPTY), pointer
    assert source_values(fixture, "/~01").values == (3.5,)                       # ~1 is decoded before ~0
    assert source_values(fixture, "").values == (1.5, 2.5, 3.5, 4.5, 5.5, 6.5, 10.5, 11.5)   # the whole artifact
    assert source_values(fixture, "a") == EMPTY                                  # not a pointer: fail closed


def test_source_values_fields():
    assert source_values(RESULT, "/g") == SourceValues((0.6912,), (), 0.03, scalar=True)
    assert source_values(RESULT, "/p") == SourceValues((0.03,), (0.03,), 0.03, scalar=True)   # a p anchor at /p traces
    assert source_values(RESULT, "/ci") == SourceValues((0.41, 0.97), (), 0.03, array_len=2)
    assert source_values({"n": {"control": 500, "treatment": 520}}, "/n") == SourceValues((500.0, 520.0), (), None)
    assert source_values({"ci": [0.1, 0.2], "ci_level": 0.95, "p": True}, "") == SourceValues((0.1, 0.2, 0.95), (), None, 0.95)
    assert source_values({"tests": [{"p": 0.01, "t": 2.0}], "srm_p": 0.4}, "").p_values == (0.01, 0.4)
    assert source_values({"x": [[1, 2]], "y": [], "z": [1, "a"], "w": [True]}, "/x").array_len is None
    assert all(source_values({"y": [], "z": [1, "a"], "w": [True]}, p).array_len is None for p in ("/y", "/z", "/w"))
    assert source_values({"a": [[[[[[[1]]]]]]], "b": [[[[[2]]]]]}, "").values == (2.0,)     # depth <= 6 below the locator
    assert len(source_values({"x": list(range(2500))}, "/x").values) == 2000
    assert source_values({"n": 10 ** 400, "m": 1}, "").values == (1.0,)


# --- rules 2 to 6 ---------------------------------------------------------------------------------------------------------------


def test_an_anchor_binds_the_last_token_before_it_after_the_previous_anchor():
    m = match("p = 0.03[^p] and g = 0.6912[^g].", [fact("p", RESULT, "/p"), fact("g", RESULT, "/g")], artifacts=[RESULT])
    assert statuses(m) == [("0.03", "p", "traced"), ("0.6912", "g", "traced")]
    m = match("0.41 0.97[^ci] 0.6912[^g]", [fact("ci", RESULT, "/ci"), fact("g", RESULT, "/g")], artifacts=[RESULT])
    assert statuses(m) == [("0.41", "ci", "traced"), ("0.97", "ci", "traced"), ("0.6912", "g", "traced")]


@pytest.mark.parametrize("text", ["0.41. Then 0.97[^ci]", "| 0.41 | 0.97[^ci] |", "- 0.41\n- 0.97[^ci]", "0.41\n\n0.97[^ci]"])
def test_an_array_anchor_binds_only_within_its_sentence(text):
    m = match(text, [fact("ci", RESULT, "/ci")], artifacts=[RESULT])
    assert statuses(m) == [("0.41", None, "untraced"), ("0.97", "ci", "traced")]


def test_a_fact_claim_traces_only_a_scalar_or_an_all_numeric_array():
    m = match("g 0.6912[^g]. n 500[^n].", [fact("g", RESULT, ""), fact("n", {"n": {"a": 500}}, "/n")],
              artifacts=[RESULT, {"n": {"a": 500}}])
    assert statuses(m) == [("0.6912", "g", "untraced"), ("500", "n", "untraced")]


def test_a_number_claim_states_a_leaf_traces_its_tokens_and_a_coarse_locator_traces_nothing():
    m = match("g = 0.69[^g], h = 0.68[^h], k = 0.5[^k].",
              [number("g", 0.6912, RESULT, "/g"), number("h", 0.6912, RESULT, "/g"), number("k", 0.5, RESULT, "/g")],
              artifacts=[RESULT])
    assert statuses(m) == [("0.69", "g", "traced"), ("0.68", "h", "untraced"), ("0.5", "k", "untraced")]
    assert m.false_claims == ("k",) and m.coarse == ()
    wide = {"x": list(range(1, GROUNDING_LOCATOR_MAX + 2))}
    m = match("c 3[^c]", [number("c", 3, wide, "/x")], artifacts=[wide])
    assert statuses(m) == [("3", "c", "untraced")] and m.coarse == ("c",) and m.false_claims == ()
    m = match("0.41 to 0.99[^ci]", [number("ci", 0.41, RESULT, "/ci")], artifacts=[RESULT])
    assert statuses(m) == [("0.41", "ci", "traced"), ("0.99", "ci", "untraced")]
    m = match("0.40 to 0.97[^ci]", [number("ci", 0.5, {"ci": [0.4, 0.97, 0.5]}, "/ci")], artifacts=[{"ci": [0.4, 0.97, 0.5]}])
    assert m.untraced == ("0.40", "0.97")                    # no bound token prints the claim's value


def test_an_evidence_source_never_traces_a_number_and_neither_does_an_unbuilt_source():
    bundle_ref = f"evidence:{'a' * 64}:item_1"
    claim = Claim(id="g", text="g", kind="fact", sources=(bundle_ref,))
    m = match_numbers("Hedges g = 0.6912[^g]", [claim], {bundle_ref: SourceValues((0.6912,), (), None, scalar=True)},
                      params={}, request_numbers=[])
    assert statuses(m) == [("0.6912", "g", "untraced")] and m.untraced == ("0.6912",)
    m = match("Hedges g = 0.6912[^g]", [fact("g", RESULT, "/g")])               # an artifact.write body: no SourceValues
    assert statuses(m) == [("0.6912", "g", "untraced")]


def test_unknown_anchors_bind_and_an_anchor_inside_code_is_ignored():
    m = match("x 0.5[^zz] y 0.6[^zz] and 0.7 `[^yy]` and\n```\n[^ww]\n```\n", [])
    assert m.unknown_anchors == ("zz",)
    assert statuses(m) == [("0.5", "zz", "untraced"), ("0.6", "zz", "untraced"), ("0.7", None, "untraced")]


def test_a_number_in_code_is_traced_or_cut_as_at_t1():
    m = match("The mean was `7319.86`.", [])
    assert m.untraced == ("7319.86",)
    assert m.cut_text == f"The mean was `{REMOVED}`.\n\n## Numbers removed\n\n- 7319.86\n"


def test_a_param_literal_needs_its_key_as_a_word_in_the_sentence():
    params = {"stats.ab_test": {"n": 40, "alpha": 0.05, "planned_ratios": [0.5, 0.5]}}
    m = match("n = 40 users. And 40 more. The planned ratios were 0.5 and 0.5. α = 0.05. Alpha 0.05.", params=params)
    assert [b.status for b in m.bindings] == ["literal", "untraced", "literal", "literal", "literal", "literal"]


def test_inside_pre_registration_any_param_or_prereg_number_is_literal_and_outside_it_is_not():
    text = "## Pre-registration\n\nWe lock 0.8 and 0.05.\n\n## Result\n\nWe saw 0.8 and 0.05."
    m = match(text, params={"power": 0.8}, prereg_numbers=(0.05,))
    assert [b.status for b in m.bindings] == ["literal", "literal", "untraced", "untraced"]


def test_a_level_before_ci_is_literal_only_with_its_next_anchors_ci_level():
    md_result = {"mean_difference": 0.35, "ci": [0.11, 0.59], "ci_level": 0.95}
    claims = [fact("md", md_result, "/mean_difference"), fact("ci", md_result, "/ci")]
    m = match("Mean difference 0.35[^md] (95% CI 0.11 to 0.59)[^ci].", claims, artifacts=[md_result])
    assert [b.status for b in m.bindings] == ["traced", "literal", "traced", "traced"]
    bare = {"mean_difference": 0.35, "ci": [0.11, 0.59]}
    claims = [fact("md", bare, "/mean_difference"), fact("ci", bare, "/ci")]
    m = match("Mean difference 0.35[^md] (95% CI 0.11 to 0.59)[^ci].", claims, artifacts=[bare])
    assert [b.status for b in m.bindings] == ["traced", "untraced", "traced", "traced"]


def test_the_first_matching_case_wins_so_a_param_literal_is_no_request_literal():
    m = match("alpha was 0.05 and the lift 12%.", params={"alpha": 0.05}, request="alpha 0.05? lift 12%?")
    assert [b.status for b in m.bindings] == ["literal", "literal"] and m.request_literals == ("12%",)


def test_a_p_token_is_never_literal():
    m = match("p = 0.05 and alpha p 0.05", params={"alpha": 0.05}, request="p = 0.05")
    assert m.untraced == ("0.05", "0.05") and m.request_literals == ()


def test_untraced_entries_are_in_text_order_and_cut_text_lists_them():
    m = match("a 1.5 then ![x](//e) and 2.5 %", [])
    assert m.untraced == ("1.5", "<url removed>", "2.5")
    assert m.cut_text == (f"a {REMOVED} then x and {REMOVED} %\n\n## Numbers removed\n\n- 1.5\n- <url removed>\n- 2.5\n")
    assert match("a figure ![c](" + FIG + ") here", figures={FIG}).untraced == ()
    assert match("a figure ![c](" + FIG + ") here").untraced == ("<url removed>",)
    clean = match("no numbers here")
    assert (clean.cut_text, clean.untraced, clean.bindings) == ("no numbers here", (), ())


def test_bindings_offsets_are_in_the_text_after_url_removal():
    m = match("![x](//e) g 0.6912[^g]", [fact("g", RESULT, "/g")], artifacts=[RESULT])
    (b,) = m.bindings
    assert (b.start, b.end, b.text) == (4, 10, "0.6912") and "x g 0.6912[^g]"[b.start:b.end] == "0.6912"


# --- 6.6: citations_resolve -----------------------------------------------------------------------------------------------------


def test_citations_resolve_lists_each_source_that_did_not_resolve():
    good = ResolvedSource(ref=ref(RESULT, "/g"), sha256=sha(RESULT), kind="artifact", locator="/g")
    written = ResolvedSource(ref=ref({"x": 1}), sha256=sha({"x": 1}), kind="artifact", problem="not_cell_derived")
    absent = ResolvedSource(ref=ref(RESULT, "/zz"), sha256=None, kind="artifact", locator="/zz", problem="pointer_absent")
    generated = ResolvedSource(ref=f"evidence:{'b' * 64}:i1", sha256=None, kind="evidence", locator="i1",
                               problem="evidence_generated")
    other_run = ResolvedSource(ref="art://demo/run_01JCX8Z4M6Q9R2T5V7W0Y3A1BE/stats.x.y/result", sha256=None, kind="artifact",
                               problem="unknown_artifact")
    odd = ResolvedSource(ref=ref({"y": 2}), sha256=sha({"y": 2}), kind="artifact", problem="some_new_code")
    claims = (StepClaim(claim=Claim(id="a", text="a", kind="fact", sources=(good.ref, written.ref, absent.ref)),
                        sources=(good, written, absent)),
              StepClaim(claim=Claim(id="b", text="b", kind="fact", sources=(generated.ref, other_run.ref, odd.ref)),
                        sources=(generated, other_run, odd)))
    assert citations_resolve(claims) == (("a", absent), ("b", generated), ("b", other_run), ("b", odd))
    assert citations_resolve(()) == ()


# --- S1's time rule, restated by the lead (2026-11-17) -------------------------------------------------------------------------


def _run(unit: str, n: int) -> str:
    return (unit * (n // len(unit) + 1))[:n]


def _cost(text: str) -> float:
    t0 = time.perf_counter()
    strip_urls(text, figures=())
    match_numbers(text, [], {}, params={}, request_numbers=[])
    return time.perf_counter() - t0


@pytest.mark.parametrize("unit", ["[", "](", "\\", "&#", "`"])
def test_strip_urls_and_match_numbers_scale_linearly_on_adversarial_runs(unit, record_property):
    small, large = _cost(_run(unit, 20_000)), _cost(_run(unit, 200_000))
    if unit == "[":
        t0 = time.perf_counter()
        MarkdownIt("commonmark", {"html": False}).enable("table").parse(_run("[", 200_000))
        record_property("markdown_it_one_parse_200k_brackets_s", round(time.perf_counter() - t0, 3))
    record_property(f"cost_{len(unit)}_{ord(unit[0])}", (round(small, 3), round(large, 3)))
    assert large <= 20 * max(small, 0.1), (unit, small, large)
