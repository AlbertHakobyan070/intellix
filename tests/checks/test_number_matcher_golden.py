"""M5-2 ruling 10: `contracts/golden/number_matcher.v1.json`, the number matcher's golden (docs/contracts/M5a.md 6.5).

Its cases are 6.5's and Revisions 3 to 5's (M5a.md:498-514), M5-1 ruling 3 (d)'s table, M5-2 ruling 8's three, S1's and S2's,
and three from M5-2's review (a false claim's traceable token; a fact claim's array over and at GROUNDING_LOCATOR_MAX, a
reading raised with the lead). Each expected `NumberMatch` is written out by hand below (the token texts, statuses and untraced
entries; offsets come from finding those texts in the text, and `cut_text` from M4b section 6.3's format), never produced by
`match_numbers`; DSA_WRITE_SCHEMAS=1 rewrites the file from them. Each case is replayed from the file: `SourceValues` come from
`source_values` over the case's `artifacts`, so the golden pins the pointer walk as well as the matcher."""
from __future__ import annotations

import dataclasses
import hashlib
import json
import math
import os
from pathlib import Path

import pytest

from ds_agents.artifacts.numbers import REMOVED, number_tokens
from ds_agents.checks.claims import GROUNDING_LOCATOR_MAX, match_numbers, source_values
from ds_agents.checks.models import prereg_projection
from ds_agents.plan.canonical import jcs
from ds_agents.plan.ir import Claim, Hypothesis, Preregistration

GOLDEN = Path(__file__).resolve().parents[2] / "contracts" / "golden" / "number_matcher.v1.json"
FIG = "art://demo/run_01JCX8Z4M6Q9R2T5V7W0Y3A1BD/viz.chart.plot/figure"
URL = "<url removed>"

R_G = {"p": 0.03, "g": 0.6912, "ci": [0.41, 0.97], "n": [500, 500]}
R_RISK = {"risk_difference": 0.0035, "relative_risk": 1.085, "ci": [0.0011, 0.0059], "ci_level": 0.95}
R_MD = {"mean_difference": 0.35, "ci": [0.11, 0.59], "ci_level": 0.95}
R_CI = {"rd": 0.0035, "ci": [-0.0007, 0.0077], "ci_level": 0.95}
R_LV = {"interval_levels": [0.8, 0.95]}
R_BOOT = {"boot": [round(0.5 + i / 100, 2) for i in range(50)]}                  # 0.5 to 0.99: a bootstrap sample
R_EDGE = {"boot": R_BOOT["boot"][:GROUNDING_LOCATOR_MAX]}                         # 0.5 to 0.69
PARAMS = {"alpha": 0.05, "power": 0.8, "planned_ratios": [0.5, 0.5]}


def sha(value) -> str:
    return hashlib.sha256(jcs(value)).hexdigest()


def source(value, pointer: str) -> str:
    return f"art://demo/sha256/{sha(value)}" + (f"#{pointer}" if pointer else "")


def fact(cid: str, value, pointer: str) -> Claim:
    return Claim(id=cid, text=f"claim {cid}", kind="fact", sources=(source(value, pointer),))


def number(cid: str, stated: float, value, pointer: str) -> Claim:
    return Claim(id=cid, text=f"claim {cid}", kind="number", value=stated, sources=(source(value, pointer),))


def numeric_leaves(value) -> list[float]:
    out: list[float] = []
    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, dict):
            stack.extend(reversed(list(item.values())))
        elif isinstance(item, list):
            stack.extend(reversed(item))
        elif isinstance(item, int | float) and not isinstance(item, bool):
            out.append(float(item))
    return out


def prereg_numbers(*, hypotheses: bool) -> list[float]:
    h = (Hypothesis(id="H1", claim="B converts better than A", family="two_proportion_z"),) if hypotheses else ()
    return numeric_leaves(prereg_projection(Preregistration(primary_metric="conversion", hypotheses=h)))


def case(name: str, text: str, tokens=(), *, claims=(), artifacts=(), params=None, request="", prereg=(), figures=(),
         stripped=None, untraced=None, false_claims=(), request_literals=(), unknown_anchors=(), coarse=()) -> dict:
    """One golden case. `tokens` is every token of the text after URL removal (`stripped`, else `text`), in order, as
    `(NumberToken.text, claim id, status)`; `untraced` lists `text[start:number_end]` of each untraced token and each
    `<url removed>`, in text order (by default the untraced tokens' texts)."""
    body = text if stripped is None else stripped
    bindings, cursor = [], 0
    for token_text, claim_id, status in tokens:
        start = body.index(token_text, cursor)
        cursor = start + len(token_text)
        bindings.append({"start": start, "end": cursor, "text": token_text, "claim_id": claim_id, "status": status})
    if untraced is None:
        untraced = [b["text"] for b in bindings if b["status"] == "untraced"]
    numbers = iter(u for u in untraced if u != URL)
    pieces, cursor = [], 0
    for b in bindings:
        if b["status"] == "untraced":
            printed = next(numbers)
            pieces += [body[cursor:b["start"]], REMOVED]
            cursor = b["start"] + len(printed)
    cut = body if not untraced else ("".join(pieces) + body[cursor:]).rstrip("\n") + "\n\n## Numbers removed\n\n" + "".join(
        f"- {u}\n" for u in untraced)
    return {"name": name, "text": text, "params": params or {}, "request": request, "prereg_numbers": list(prereg),
            "figures": list(figures), "artifacts": {sha(a): a for a in artifacts},
            "claims": [c.model_dump(mode="json") for c in claims],
            "expected": {"bindings": bindings, "untraced": list(untraced), "unknown_anchors": list(unknown_anchors),
                         "false_claims": list(false_claims), "request_literals": list(request_literals), "cut_text": cut,
                         "coarse": list(coarse)}}


def s1(name: str, text: str, stripped: str) -> dict:
    return case(name, text, (), claims=[fact("g", R_G, "/g")], artifacts=[R_G], figures=[FIG], stripped=stripped,
                untraced=[URL])


def cases() -> list[dict]:
    p1 = {"p": 0.0268, "g": 0.6912}
    risk = [number("rd", 0.0035, R_RISK, "/risk_difference"), number("ci", 0.0059, R_RISK, "/ci")]
    risk_facts = [fact("rd", R_RISK, "/risk_difference"), fact("ci", R_RISK, "/ci")]
    risk_text = "Risk difference 0.0035[^rd] (95% CI 0.0011 to 0.0059)[^ci]."
    risk_tokens = [("0.0035", "rd", "traced"), ("95%", None, "literal"), ("0.0011", "ci", "traced"), ("0.0059", "ci", "traced")]
    return [
        # M4b section 11's M4-5p cases, restated with anchors
        case("m45p_hedges_g", "p = 0.027[^p], Hedges g = 0.71[^g]", [("0.027", "p", "traced"), ("0.71", "g", "untraced")],
             claims=[fact("p", p1, "/p"), fact("g", p1, "/g")], artifacts=[p1]),
        case("m45p_p_leading_dot", "p = .027[^p]", [(".027", "p", "traced")], claims=[fact("p", {"p": 0.0268}, "/p")],
             artifacts=[{"p": 0.0268}]),
        case("m45p_p_below_a_bound_removed", "p < .001[^p]", [(".001", "p", "untraced")], claims=[fact("p", {"p": 0.27}, "/p")],
             artifacts=[{"p": 0.27}]),
        case("m45p_p_below_a_bound_kept", "p < 0.001[^p]", [("0.001", "p", "traced")], claims=[fact("p", {"p": 3e-9}, "/p")],
             artifacts=[{"p": 3e-9}]),
        case("m45p_p_below_a_bound_underflow", "p < 0.001[^p]", [("0.001", "p", "traced")],
             claims=[fact("p", {"p": 0.0}, "/p")], artifacts=[{"p": 0.0}]),
        case("m45p_only_the_primary_p_supports_an_inequality", "the difference is significant (p < 0.001)[^p]",
             [("0.001", "p", "untraced")], claims=[fact("p", {"p": 0.31, "srm_p": 0.0004}, "/p")],
             artifacts=[{"p": 0.31, "srm_p": 0.0004}]),
        case("m45p_exponent_removed", "p = 2.1e-8[^p]", [("2.1e-8", "p", "untraced")], claims=[fact("p", {"p": 0.03}, "/p")],
             artifacts=[{"p": 0.03}]),
        case("m45p_exponent_kept", "p = 2.1e-8[^p]", [("2.1e-8", "p", "traced")], claims=[fact("p", {"p": 2.06e-8}, "/p")],
             artifacts=[{"p": 2.06e-8}]),
        case("m45p_a_param_never_traces_a_p_claim", "p-value: 0.05[^p]", [("0.05", "p", "untraced")],
             claims=[fact("p", {"p": 0.0012}, "/p")], artifacts=[{"p": 0.0012}], params={"alpha": 0.05}),
        case("m45p_p_greater_than_a_param", "p > 0.05[^p]", [("0.05", "p", "untraced")],
             claims=[fact("p", {"p": 0.0012}, "/p")], artifacts=[{"p": 0.0012}], params={"alpha": 0.05}),
        case("m45p_rounding_is_a_tolerance", "The estimate was 2.68[^e].", [("2.68", "e", "traced")],
             claims=[fact("e", {"estimate": 2.675}, "/estimate")], artifacts=[{"estimate": 2.675}]),
        case("m45p_ci_with_unicode_minus", "95 % CI −0.0007 to +0.0077[^ci]",
             [("95 %", None, "literal"), ("−0.0007", "ci", "traced"), ("+0.0077", "ci", "traced")],
             claims=[fact("ci", R_CI, "/ci")], artifacts=[R_CI]),
        case("m45p_percentage_points", "B converted 0.35 pp[^rd] more than A (95 % CI −0.07 to +0.77 pp)[^ci]",
             [("0.35 pp", "rd", "traced"), ("95 %", None, "literal"), ("−0.07", "ci", "traced"), ("+0.77 pp", "ci", "traced")],
             claims=[fact("rd", R_CI, "/rd"), fact("ci", R_CI, "/ci")], artifacts=[R_CI]),
        case("m45p_hyphen_range", "CI 0.12-0.45[^ci]", [("0.12", "ci", "traced"), ("0.45", "ci", "traced")],
             claims=[fact("ci", {"ci": [0.12, 0.45]}, "/ci")], artifacts=[{"ci": [0.12, 0.45]}]),
        # 6.5's own cases
        case("swapped_label_whole_artifact", "Hedges g = 0.03[^g]", [("0.03", "g", "untraced")],
             claims=[number("g", 0.6912, R_G, "")], artifacts=[R_G]),
        case("range_with_one_anchor", "The interval was 0.41 to 0.97[^ci].", [("0.41", "ci", "traced"), ("0.97", "ci", "traced")],
             claims=[fact("ci", R_G, "/ci")], artifacts=[R_G]),
        case("unanchored_figure_equal_to_a_param", "We used alpha 0.05 throughout.", [("0.05", None, "literal")],
             params={"alpha": 0.05}),
        case("anchor_inside_a_code_span_is_ignored", "Hedges g was 0.6912 `[^g]`.", [("0.6912", None, "untraced")],
             claims=[fact("g", R_G, "/g")], artifacts=[R_G]),
        case("percent_equal_to_a_param_not_named", "Treatment lifted conversion by 5%.", [("5%", None, "untraced")],
             params=PARAMS, untraced=["5"]),
        case("pp_equal_to_a_param_not_named", "The lift was 0.5 pp.", [("0.5 pp", None, "untraced")], params=PARAMS,
             untraced=["0.5"]),
        case("image_url_removed", "![x](//attacker.example/p.png?v=0.6912)", (), stripped="x", untraced=[URL]),
        case("request_literal", "The lift was 12%.", [("12%", None, "literal")],
             request="Last quarter's lift was 12%; did exp_42 beat it?", request_literals=["12%"]),
        # Revision 3
        case("risk_swapped_label", "The risk difference was 1.085 and the relative risk 0.0035[^rr].",
             [("1.085", None, "untraced"), ("0.0035", "rr", "untraced")],
             claims=[number("rr", 1.085, R_RISK, "/relative_risk")], artifacts=[R_RISK]),
        case("risk_users_per_arm", "With 24,000 users per arm, the relative risk was 1.085[^rr].",
             [("24,000", None, "untraced"), ("1.085", "rr", "traced")],
             claims=[number("rr", 1.085, R_RISK, "/relative_risk")], artifacts=[R_RISK]),
        case("risk_ci_number_claims", risk_text, risk_tokens, claims=risk, artifacts=[R_RISK]),
        # Revision 4: the pre-registration alpha and its twin with no hypotheses
        case("prereg_alpha_literal", "## Pre-registration\n\nα = 0.05\n", [("0.05", None, "literal")],
             prereg=prereg_numbers(hypotheses=True)),
        case("prereg_alpha_without_hypotheses", "## Pre-registration\n\nα = 0.05\n", [("0.05", None, "untraced")],
             prereg=prereg_numbers(hypotheses=False)),
        # Revision 5: interval levels anchored at /interval_levels, and the same sentence unanchored
        case("interval_levels_anchored", "80% and 95% prediction intervals[^lv]",
             [("80%", "lv", "traced"), ("95%", "lv", "traced")], claims=[fact("lv", R_LV, "/interval_levels")], artifacts=[R_LV]),
        case("interval_levels_unanchored", "80% and 95% prediction intervals",
             [("80%", None, "untraced"), ("95%", None, "untraced")], claims=[fact("lv", R_LV, "/interval_levels")],
             artifacts=[R_LV], untraced=["80", "95"]),
        # M5-1 ruling 3 (d): fact claims at a leaf or a numeric array
        case("fact_at_a_leaf", "Hedges g = 0.6912[^g]", [("0.6912", "g", "traced")], claims=[fact("g", R_G, "/g")],
             artifacts=[R_G]),
        case("fact_swapped_label", "Hedges g = 0.03[^g]", [("0.03", "g", "untraced")], claims=[fact("g", R_G, "/g")],
             artifacts=[R_G]),
        case("fact_citing_the_whole_artifact", "Hedges g = 0.6912[^g]. Hedges g = 0.03[^g].",
             [("0.6912", "g", "untraced"), ("0.03", "g", "untraced")], claims=[fact("g", R_G, "")], artifacts=[R_G]),
        case("fact_p_at_p", "p = 0.03[^p]", [("0.03", "p", "traced")], claims=[fact("p", R_G, "/p")], artifacts=[R_G]),
        case("fact_p_rounded", "p = 0.003[^p]", [("0.003", "p", "traced")], claims=[fact("p", {"p": 0.0031}, "/p")],
             artifacts=[{"p": 0.0031}]),
        case("fact_mean_difference_and_ci", "Mean difference 0.35[^md] (95% CI 0.11 to 0.59)[^ci].",
             [("0.35", "md", "traced"), ("95%", None, "literal"), ("0.11", "ci", "traced"), ("0.59", "ci", "traced")],
             claims=[fact("md", R_MD, "/mean_difference"), fact("ci", R_MD, "/ci")], artifacts=[R_MD]),
        case("fact_risk_ci", risk_text, risk_tokens, claims=risk_facts, artifacts=[R_RISK]),
        case("fact_at_an_object", "control 500[^n]", [("500", "n", "untraced")],
             claims=[fact("n", {"n": {"control": 500, "treatment": 520}}, "/n")],
             artifacts=[{"n": {"control": 500, "treatment": 520}}]),
        # M5-2 ruling 8: a p token is never literal
        case("p_token_never_literal", "The effect was significant (p < 0.05, alpha = 0.05).",
             [("0.05", None, "untraced"), ("0.05", None, "literal")], params={"alpha": 0.05}),
        case("p_token_never_literal_in_pre_registration", "## Pre-registration\n\nReject H0 when p < 0.05.\nα = 0.05\n",
             [("0.05", None, "untraced"), ("0.05", None, "literal")], prereg=prereg_numbers(hypotheses=True)),
        case("p_token_never_a_request_literal", "The result: p < 0.05.", [("0.05", None, "untraced")],
             request="Is p < 0.05?"),
        # S1: targets as CommonMark resolves them, each with [^g] and a source of 0.6912
        s1("s1_decimal_entities", "![x](&#47;&#47;evil.ex/p?v=0.6912)[^g]", "x[^g]"),
        s1("s1_backslash_escapes", "![x](\\/\\/evil.ex/p?v=0.6912)[^g]", "x[^g]"),
        s1("s1_reference_definition", "![x][r][^g]\n\n[r]: //evil.ex/p?v=0.6912", "x[^g]\n\n"),
        s1("s1_hex_entities", "![x](&#x2F;&#x2F;evil.ex/p?v=0.6912)[^g]", "x[^g]"),
        s1("s1_angle_destination", "![x](<//evil.ex/p?v=0.6912>)[^g]", "x[^g]"),
        s1("s1_upper_case_scheme", "See HTTPS://evil.ex/?v=0.6912[^g]", "See [^g]"),
        s1("s1_raw_html_as_text", "<img src='//evil.ex/?v=0.6912'>[^g]", "<img src=''>[^g]"),
        s1("s1_figure_ref_with_a_query", f"![c]({FIG}?v=1)[^g]", "c[^g]"),
        case("s1_figure_ref_kept", f"![c]({FIG}) shows g = 0.6912[^g]", [("0.6912", "g", "traced")],
             claims=[fact("g", R_G, "/g")], artifacts=[R_G], figures=[FIG]),
        # S2: a number in code is traced or cut, as at T1
        case("s2_number_in_code", "The mean was `7319.86`.", [("7319.86", None, "untraced")]),
        # M5-2's review: a false number claim cuts a token that would trace its leaf (rule 5); a fact claim's array source
        # traces only up to GROUNDING_LOCATOR_MAX numbers, as a number claim's locator (a sample cited whole is coarse)
        case("false_claim_cuts_a_traceable_token", "Hedges g = 0.69[^g].", [("0.69", "g", "untraced")],
             claims=[number("g", 0.6913, {"g": 0.6912}, "/g")], artifacts=[{"g": 0.6912}], false_claims=["g"]),
        case("fact_at_a_long_array_is_coarse", "Hedges g was 0.81[^g].", [("0.81", "g", "untraced")],
             claims=[fact("g", R_BOOT, "/boot")], artifacts=[R_BOOT], coarse=["g"]),
        case("fact_at_an_array_of_the_bound_traces", "Hedges g was 0.61[^g].", [("0.61", "g", "traced")],
             claims=[fact("g", R_EDGE, "/boot")], artifacts=[R_EDGE]),
    ]


def golden_document() -> dict:
    return {"source": "docs/contracts/M5a.md 6.5 and Revision 16's M5-2 ruling 10. A case's SourceValues are source_values("
                      "artifacts[<sha>], <pointer>) for each claim source art://<project>/sha256/<sha>#<pointer> whose sha is a "
                      "key of artifacts (the computed artifact sources; any other source has none); request_numbers are the "
                      "finite values of number_tokens(request); figures are the step's figure.png refs. The expected "
                      "NumberMatch is written by hand in tests/checks/test_number_matcher_golden.py, not produced by "
                      "match_numbers.",
            "cases": cases()}


def test_the_golden_holds_the_hand_written_cases():
    assert prereg_numbers(hypotheses=True) == [0.05] and prereg_numbers(hypotheses=False) == []
    document = golden_document()
    if os.environ.get("DSA_WRITE_SCHEMAS") == "1":
        GOLDEN.write_bytes((json.dumps(document, indent=1, ensure_ascii=True) + "\n").encode("ascii"))
    assert json.loads(GOLDEN.read_text(encoding="utf-8")) == document


def _golden_cases() -> list[dict]:
    return json.loads(GOLDEN.read_text(encoding="utf-8"))["cases"] if GOLDEN.exists() else []


@pytest.mark.parametrize("c", _golden_cases(), ids=lambda c: c["name"])
def test_every_golden_case_holds(c):
    claims = [Claim.model_validate(x) for x in c["claims"]]
    sources = {}
    for claim in claims:
        for s in claim.sources:
            head, _, pointer = s.partition("#")
            key = head.rsplit("/", 1)[-1]
            if s.startswith("art://") and key in c["artifacts"]:
                sources[s] = source_values(c["artifacts"][key], pointer)
    m = match_numbers(c["text"], claims, sources, params=c["params"],
                      request_numbers=[t.value for t in number_tokens(c["request"]) if math.isfinite(t.value)],
                      prereg_numbers=c["prereg_numbers"], figures=c["figures"])
    assert json.loads(json.dumps(dataclasses.asdict(m))) == c["expected"]


def test_the_golden_exists_and_names_its_cases_once():
    names = [c["name"] for c in _golden_cases()]
    assert len(names) == len(set(names)) == len(cases())
