"""M5-5 rulings 3, 8, 11 and 12 (docs/contracts/M5a.md Revision 17): `render/verify.py`, `contracts/schemas/report_verify.v1.json`
and the `verify_payload` half of `contracts/golden/render.v1.json`.

Each case's `expected` `ReportVerify` is written out by hand below (statuses, the order, every `TapSource` member), never
produced by `verify_payload`; DSA_WRITE_SCHEMAS=1 rewrites the schema and that half of the golden from them. A case's `match`
is a fixture in `number_matcher.v1.json`'s `expected` format, not `match_numbers`' output: `verify_payload` reads its
`bindings`, `untraced`, `false_claims` and `coarse` only.

Seams for `tests/render/test_html.py` (the `to_html` half): `GOLDEN`, `SOURCE`, `golden_half` and `write_golden_half`."""
from __future__ import annotations

import ast
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

import ds_agents
from ds_agents import render
from ds_agents.checks.claims import NumberBinding, NumberMatch
from ds_agents.checks.models import StepClaims
from ds_agents.plan import ir
from ds_agents.plan.canonical import jcs
from ds_agents.render import verify
from ds_agents.render.verify import ANCHOR, ReportVerify, TapClaim, TapSource, verify_payload
from tests.plan.test_schemas import serialise

ROOT = Path(__file__).resolve().parents[2]
GOLDEN = ROOT / "contracts" / "golden" / "render.v1.json"
SCHEMA = ROOT / "contracts" / "schemas" / "report_verify.v1.json"
HALVES = ("to_html", "verify_payload")
SOURCE = ("docs/contracts/M5a.md Revision 17, M5-5 ruling 12: to_html cases {name, markdown, verify, figures, banners, html} "
          "whose html is the exact to_html text, and verify_payload cases {name, markdown, match, claims, values, quotes, "
          "report, judged, step_id, expected} whose match is a fixture in number_matcher.v1.json's expected format, whose "
          "claims are StepClaims JSON mapped to {claim id: StepClaim} in order, whose values and quotes are [claim_id, ref, "
          "value] triples and whose expected ReportVerify is written by hand in tests/render/test_verify.py, not produced by "
          "verify_payload.")


# --- the golden file: one writer for both halves (stage 3 fills `to_html`) ---------------------------------------------------


def golden_half(key: str, path: Path = GOLDEN) -> list[dict]:
    """The cases of one half of render.v1.json; [] while the file does not exist."""
    assert key in HALVES, key
    return json.loads(path.read_text(encoding="utf-8"))[key] if path.exists() else []


def write_golden_half(key: str, cases: list[dict], path: Path = GOLDEN) -> None:
    """Replaces the half `key` of render.v1.json and keeps the other byte-equal: the other half is what the file holds, written
    again by the dump that wrote it (`number_matcher.v1.json`'s: indent 1, ASCII, one final newline)."""
    assert key in HALVES, key
    document = {"source": SOURCE, **{half: golden_half(half, path) for half in HALVES}, key: cases}
    path.write_bytes((json.dumps(document, indent=1, ensure_ascii=True) + "\n").encode("ascii"))


# --- the hand-written cases ---------------------------------------------------------------------------------------------------

STEP = "report.write"
REPORT = "report"
SHA_A, SHA_B, SHA_C, SHA_D, SHA_E = ("a" * 64, "b" * 64, "c" * 64, "d" * 64, "e" * 64)
ART_G = f"art://demo/sha256/{SHA_A}#/g"                  # a computed artifact at a pointer
ART_CI = f"art://demo/sha256/{SHA_A}#/ci"
ART_WHOLE = f"art://demo/sha256/{SHA_A}"
WRITTEN = f"art://demo/run_01JCX8Z4M6Q9R2T5V7W0Y3A1BD/{STEP}/notes"    # an artifact.write body: resolved, not computed
TOOL = f"art://demo/sha256/{SHA_C}"                      # a tool result's identity
TOOL_AT = f"art://demo/sha256/{SHA_C}#/rows"             # a tool result resolves only whole
GONE = f"art://demo/sha256/{SHA_D}#/g"
EV = f"evidence:{SHA_E}:item_1"
EV_2 = f"evidence:{SHA_E}:item_2"
EV_GONE = f"evidence:{SHA_D}:item_9"
F5_QUOTE = "क़" * 1500                               # each U+0958 is two characters in NFC (a composition exclusion)
SURROGATE = "before \ud800 after"


def resolved(ref: str, sha: str | None, kind: str = "artifact", locator: str | None = None, *, call_seq: int | None = None,
             problem: str | None = None) -> dict:
    """A `ResolvedSource` as JSON; the locator defaults to the ref's pointer (an evidence ref's item id)."""
    if locator is None:
        locator = ref.rsplit(":", 1)[1] if kind == "evidence" else ref.partition("#")[2]
    return {"ref": ref, "sha256": sha, "kind": kind, "locator": locator, "call_seq": call_seq, "problem": problem}


def claim(cid: str, *sources: dict, kind: str = "fact", value: float | None = None) -> dict:
    """A `StepClaim` as JSON."""
    return {"claim": {"id": cid, "text": f"claim {cid}", "kind": kind, "value": value, "sources": [s["ref"] for s in sources]},
            "sources": list(sources)}


def tap(source: dict, *, value=None, step_id: str | None = None, quote: str | None = None) -> dict:
    """The expected `TapSource`: the resolved source's own five members, and the three the rules of ruling 3 give."""
    return {"ref": source["ref"], "sha256": source["sha256"], "kind": source["kind"], "locator": source["locator"],
            "value": value, "step_id": step_id, "call_seq": source["call_seq"], "quote": quote}


def tapped(cid: str, status: str, *sources: dict, kind: str = "fact", value: float | None = None) -> dict:
    return {"id": cid, "text": f"claim {cid}", "kind": kind, "value": value, "status": status, "sources": list(sources)}


def case(name: str, markdown: str, claims: list[dict], expected: list[dict], *, tokens=(), judged=None, values=(), quotes=(),
         step_id: str | None = STEP, untraced=(), false_claims=(), coarse=()) -> dict:
    """One golden case. `tokens` is `(text, claim id, status)` per binding, found in `markdown` in order."""
    bindings, cursor = [], 0
    for text, claim_id, status in tokens:
        start = markdown.index(text, cursor)
        cursor = start + len(text)
        bindings.append({"start": start, "end": cursor, "text": text, "claim_id": claim_id, "status": status})
    return {"name": name, "markdown": markdown,
            "match": {"bindings": bindings, "untraced": list(untraced), "unknown_anchors": [], "false_claims": list(false_claims),
                      "request_literals": [], "cut_text": markdown, "coarse": list(coarse)},
            "claims": {"schema_v": 1, "step_id": STEP, "attempt": 1, "claims": claims},
            "values": [list(v) for v in values], "quotes": [list(q) for q in quotes], "report": REPORT,
            "judged": dict(judged or {}), "step_id": step_id,
            "expected": {"schema_v": 1, "report": REPORT, "claims": expected, "untraced": list(untraced), "banners": []}}


def cases() -> list[dict]:
    g, ci, whole = resolved(ART_G, SHA_A), resolved(ART_CI, SHA_A), resolved(ART_WHOLE, SHA_A)
    written = resolved(WRITTEN, SHA_B, problem="not_cell_derived")
    tool = resolved(TOOL, SHA_C, "tool_result", call_seq=3, problem="not_cell_derived")
    tool_at = resolved(TOOL_AT, None, "tool_result", call_seq=3, problem="tool_result_pointer")
    gone = resolved(GONE, None, problem="unknown_artifact")
    ev, ev_2 = resolved(EV, SHA_E, "evidence"), resolved(EV_2, SHA_E, "evidence")
    ev_gone = resolved(EV_GONE, None, "evidence", problem="evidence_unknown")
    every_source = [g, written, tool, tool_at, gone, ev, ev_2, ev_gone]
    every_key = [(s["ref"], f"held for {s['kind']}") for s in every_source]
    return [
        # the judge's four outcomes, and a resolved claim it never saw: "unjudged", never "traced"
        case("judge_outcomes",
             "g was 0.69[^sup], the interval 0.41 to 0.97[^par]; see[^uns], [^unj] and [^mis].",
             [claim("sup", g), claim("par", ci), claim("uns", whole), claim("unj", g), claim("mis", g)],
             [tapped("sup", "supported", tap(g, value=0.6912)), tapped("par", "partial", tap(ci, value=[0.41, 0.97])),
              tapped("uns", "unsupported", tap(whole, value={"g": 0.6912, "note": "<value>"})),
              tapped("unj", "unjudged", tap(g)), tapped("mis", "unjudged", tap(g))],
             tokens=[("0.69", "sup", "traced"), ("0.41", "par", "traced"), ("0.97", "par", "traced")],
             judged={"sup": "supported", "par": "partial", "uns": "unsupported", "unj": "unjudged"},
             values=[("sup", ART_G, 0.6912), ("par", ART_CI, [0.41, 0.97]),
                     ("uns", ART_WHOLE, {"g": 0.6912, "note": "<value>"})]),
        # no source with a sha256, or no source at all: "unresolved", whatever the judge and `values` hold
        case("unresolved_before_everything",
             "The effect[^unr] is large[^nos]; g was 0.5[^both].",
             [claim("unr", gone), claim("nos", kind="interpretation"), claim("both", gone, tool_at, ev_gone)],
             [tapped("unr", "unresolved", tap(gone)), tapped("nos", "unresolved", kind="interpretation"),
              tapped("both", "unresolved", tap(gone), tap(tool_at, step_id=STEP), tap(ev_gone))],
             tokens=[("0.5", "both", "untraced")], untraced=["0.5"], false_claims=["unr"],
             judged={"unr": "supported", "nos": "supported", "both": "supported"},
             values=[("unr", GONE, 0.5), ("both", GONE, 0.5)], quotes=[("both", EV_GONE, "a quote")]),
        # a false claim, a coarse one and one with an untraced binding stay "untraced" though the judge said "supported";
        # a claim whose bindings are all traced keeps the judge's word, and another claim's untraced binding is not its own
        case("untraced_wins_over_the_judge",
             "g = 0.69[^fal]; the sample mean 0.81[^coa]; lift 5%[^utb] and 0.35[^utb]; p = 0.03[^ok].",
             [claim("fal", g, kind="number", value=0.6913), claim("coa", whole), claim("utb", g), claim("ok", g)],
             [tapped("fal", "untraced", tap(g, value=0.6912), kind="number", value=0.6913),
              tapped("coa", "untraced", tap(whole)), tapped("utb", "untraced", tap(g, value=0.6912)),
              tapped("ok", "supported", tap(g, value=0.6912))],
             tokens=[("0.69", "fal", "traced"), ("0.81", "coa", "traced"), ("5%", "utb", "untraced"),
                     ("0.35", "utb", "traced"), ("0.03", "ok", "traced")],
             untraced=["5"], false_claims=["fal"], coarse=["coa"],
             judged={"fal": "supported", "coa": "supported", "utb": "supported", "ok": "supported"},
             values=[("fal", ART_G, 0.6912), ("utb", ART_G, 0.6912), ("ok", ART_G, 0.6912)]),
        # the order: the anchor pattern's first match per id over the raw text (a code span's anchor counts, an id that is no
        # claim and a text that is no anchor do not), then the claims no anchor names, in the mapping's order
        case("order_by_first_anchor",
             "Code `[^c]` first, then 1[^b], then 2[^a] and 3[^b] again; [^zz], [^B] and [^1x] name no claim.",
             [claim("z"), claim("a", g), claim("y"), claim("b", g), claim("c", g)],
             [tapped("c", "unjudged", tap(g)), tapped("b", "unjudged", tap(g)), tapped("a", "unjudged", tap(g)),
              tapped("z", "unresolved"), tapped("y", "unresolved")]),
        # every TapSource rule in one claim: `value` only for a computed artifact source, `quote` only for a resolved evidence
        # source (in NFC), `step_id` only for a tool result, each mapping holding a key for every source
        case("source_rules",
             "The lift held[^s].",
             [claim("s", *every_source)],
             [tapped("s", "supported", tap(g, value="held for artifact"), tap(written), tap(tool, step_id=STEP),
                     tap(tool_at, step_id=STEP), tap(gone), tap(ev, quote="held for evidence"),
                     tap(ev_2, quote="held for evidence"), tap(ev_gone))],
             judged={"s": "supported"}, values=[("s", *k) for k in every_key], quotes=[("s", *k) for k in every_key]),
        # no `step_id` argument: a tool result's `step_id` is None; a missing `values` or `quotes` key gives None
        case("no_step_id_and_missing_keys",
             "The lift held[^s].",
             [claim("s", g, tool, ev)],
             [tapped("s", "partial", tap(g), tap(tool), tap(ev))],
             judged={"s": "partial"}, step_id=None,
             values=[("other", ART_G, 1), ("s", ART_CI, 2)], quotes=[("other", EV, "not this claim's"), ("s", EV_2, "nor this")]),
        # F5: the quote is normalised, then cut; a decomposed "e" + U+0301 becomes one character
        case("quote_normalised_then_cut",
             "Sourced[^long] and [^acute].",
             [claim("long", ev), claim("acute", ev_2)],
             [tapped("long", "supported", tap(ev, quote="क़" * 500)),
              tapped("acute", "supported", tap(ev_2, quote="café"))],
             judged={"long": "supported", "acute": "supported"},
             quotes=[("long", EV, F5_QUOTE), ("acute", EV_2, "café")]),
        # C7: a quote that does not survive NFC (a lone surrogate) gives None, as a source with a problem does
        case("quote_with_a_lone_surrogate",
             "Sourced[^q].",
             [claim("q", ev)],
             [tapped("q", "supported", tap(ev))],
             judged={"q": "supported"}, quotes=[("q", EV, SURROGATE)]),
    ]


CASES = {c["name"]: c for c in cases()}


def number_match(d: dict) -> NumberMatch:
    return NumberMatch(bindings=tuple(NumberBinding(**b) for b in d["bindings"]), untraced=tuple(d["untraced"]),
                       unknown_anchors=tuple(d["unknown_anchors"]), false_claims=tuple(d["false_claims"]),
                       request_literals=tuple(d["request_literals"]), cut_text=d["cut_text"], coarse=tuple(d["coarse"]))


def kwargs(c: dict) -> dict:
    """A case's inputs, rebuilt as ruling 12 says: the claims mapped by id in `StepClaims` order, the triples as mappings."""
    claims = {sc.claim.id: sc for sc in StepClaims.model_validate(c["claims"]).claims}
    return {"markdown": c["markdown"], "match": number_match(c["match"]), "claims": claims,
            "values": {(cid, ref): value for cid, ref, value in c["values"]}, "report": c["report"], "judged": c["judged"],
            "step_id": c["step_id"], "quotes": {(cid, ref): quote for cid, ref, quote in c["quotes"]}}


def run(name: str) -> ReportVerify:
    return verify_payload(**kwargs(CASES[name]))


def by_id(result: ReportVerify) -> dict[str, TapClaim]:
    return {c.id: c for c in result.claims}


# --- ruling 12: the golden and the schema ------------------------------------------------------------------------------------


def test_the_golden_holds_the_hand_written_cases():
    if os.environ.get("DSA_WRITE_SCHEMAS") == "1":
        write_golden_half("verify_payload", cases())
    document = json.loads(GOLDEN.read_text(encoding="utf-8"))
    assert list(document) == ["source", *HALVES] and document["source"] == SOURCE
    assert document["verify_payload"] == cases()
    data = GOLDEN.read_bytes().replace(b"\r\n", b"\n")
    assert data == (json.dumps(document, indent=1, ensure_ascii=True) + "\n").encode("ascii")


@pytest.mark.parametrize("c", golden_half("verify_payload"), ids=lambda c: c["name"])
def test_every_golden_case_replays(c):
    result = verify_payload(**kwargs(c))
    assert jcs(result.model_dump(mode="json")) == jcs(c["expected"])
    assert ReportVerify.model_validate_json(result.model_dump_json()) == result      # every result validates as ReportVerify
    assert ReportVerify.model_validate(c["expected"]) == result


def test_the_golden_names_its_cases_once_and_covers_every_status_m5_produces():
    names = [c["name"] for c in golden_half("verify_payload")]
    assert len(names) == len(set(names)) == len(cases())
    statuses = {t["status"] for c in cases() for t in c["expected"]["claims"]}
    assert statuses == {"supported", "partial", "unsupported", "unjudged", "untraced", "unresolved"}   # never "traced"


def test_the_writer_replaces_one_half_and_keeps_the_other_byte_equal(tmp_path):
    path = tmp_path / "render.v1.json"
    write_golden_half("verify_payload", cases(), path)                   # no file yet: the other half starts empty
    assert golden_half("to_html", path) == [] and golden_half("verify_payload", path) == cases()
    html_cases = [{"name": "x", "markdown": "café − 0.5 \ud800", "verify": None, "figures": {}, "banners": [],
                   "html": "<p>1e-07 0.1</p>"}]
    write_golden_half("to_html", html_cases, path)
    before = path.read_bytes()
    write_golden_half("verify_payload", cases(), path)
    assert path.read_bytes() == before and golden_half("to_html", path) == html_cases
    write_golden_half("verify_payload", [], path)
    assert golden_half("to_html", path) == html_cases and golden_half("verify_payload", path) == []
    assert json.loads(path.read_text(encoding="utf-8"))["source"] == SOURCE


def test_schema_file_is_the_generated_one():
    expected = serialise(ReportVerify.model_json_schema())
    if os.environ.get("DSA_WRITE_SCHEMAS") == "1":
        SCHEMA.write_bytes(expected)
    assert SCHEMA.is_file(), f"{SCHEMA} is missing; run with DSA_WRITE_SCHEMAS=1"
    assert SCHEMA.read_bytes().replace(b"\r\n", b"\n") == expected      # git on Windows may check it out with CRLF
    schema = json.loads(expected)
    assert set(schema["$defs"]) >= {"TapClaim", "TapSource"} and schema["additionalProperties"] is False
    assert schema["properties"]["schema_v"]["const"] == 1 and "banners" not in schema["required"]


# --- ruling 3: the models -----------------------------------------------------------------------------------------------------


def test_the_models_are_rulings_3s():
    status = TapClaim.model_fields["status"].annotation
    assert status.__args__ == ("traced", "untraced", "unsupported", "unjudged", "supported", "unresolved", "partial")
    assert list(TapSource.model_fields) == ["ref", "sha256", "kind", "locator", "value", "step_id", "call_seq", "quote"]
    assert list(TapClaim.model_fields) == ["id", "text", "kind", "value", "status", "sources"]
    assert list(ReportVerify.model_fields) == ["schema_v", "report", "claims", "untraced", "banners"]
    assert all(issubclass(m, ir.Frozen) for m in (TapSource, TapClaim, ReportVerify))
    bare = ReportVerify(report="report", claims=(), untraced=())
    assert bare.banners == () and bare.schema_v == 1                     # the publisher's banners go to to_html
    source = {"ref": EV, "sha256": SHA_E, "kind": "evidence", "locator": "item_1", "value": None, "step_id": None,
              "call_seq": None}
    assert TapSource(**source, quote="q" * 1000).quote == "q" * 1000
    with pytest.raises(ValidationError):
        TapSource(**source, quote="q" * 1001)
    with pytest.raises(ValidationError):
        TapSource(**source, quote=None, extra=1)


# --- ruling 3: verify_payload -------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("c", cases(), ids=lambda c: c["name"])
def test_every_hand_written_case_holds(c):
    result = verify_payload(**kwargs(c))
    assert isinstance(result, ReportVerify) and result.banners == ()
    assert jcs(result.model_dump(mode="json")) == jcs(c["expected"])
    assert result.untraced == tuple(c["match"]["untraced"])


def test_each_status_comes_from_the_match_and_the_judge():
    judged = by_id(run("judge_outcomes"))
    assert {k: c.status for k, c in judged.items()} == {
        "sup": "supported", "par": "partial", "uns": "unsupported", "unj": "unjudged", "mis": "unjudged"}
    assert {c.status for c in run("unresolved_before_everything").claims} == {"unresolved"}
    assert by_id(run("untraced_wins_over_the_judge"))["ok"].status == "supported"


def test_a_call_without_judged_raises_type_error():
    k = kwargs(CASES["judge_outcomes"])
    del k["judged"]
    with pytest.raises(TypeError, match="judged"):
        verify_payload(**k)
    k = kwargs(CASES["judge_outcomes"])
    del k["report"]
    with pytest.raises(TypeError, match="report"):
        verify_payload(**k)
    with pytest.raises(TypeError):                                       # report and judged are keyword-only
        verify_payload("x", number_match(CASES["judge_outcomes"]["match"]), {}, {}, "report", {})


def test_a_resolved_claim_missing_from_judged_is_unjudged_never_traced():
    k = kwargs(CASES["judge_outcomes"])
    result = verify_payload(**{**k, "judged": {}})
    assert [c.status for c in result.claims] == ["unjudged"] * 5
    assert all(c.status != "traced" for name in CASES for c in run(name).claims)


def test_a_judged_value_outside_the_four_outcomes_is_refused():
    k = kwargs(CASES["judge_outcomes"])
    for bad in ("traced", "untraced", "unresolved", "yes"):
        with pytest.raises(ValueError, match="judged") as error:
            verify_payload(**{**k, "judged": {"sup": bad}})
        assert not isinstance(error.value, ValidationError) and "yes" not in str(error.value)


def test_a_false_a_coarse_and_an_untraced_bound_claim_are_untraced_though_judged_supported():
    c = CASES["untraced_wins_over_the_judge"]
    assert {c["judged"][k] for k in ("fal", "coa", "utb")} == {"supported"}
    assert c["match"]["false_claims"] == ["fal"] and c["match"]["coarse"] == ["coa"]
    assert [b["status"] for b in c["match"]["bindings"] if b["claim_id"] == "utb"] == ["untraced", "traced"]
    assert [b["status"] for b in c["match"]["bindings"] if b["claim_id"] == "fal"] == ["traced"]    # false_claims alone decides
    assert [b["status"] for b in c["match"]["bindings"] if b["claim_id"] == "coa"] == ["traced"]    # coarse alone decides
    got = by_id(run("untraced_wins_over_the_judge"))
    assert [got[k].status for k in ("fal", "coa", "utb")] == ["untraced"] * 3
    assert by_id(run("unresolved_before_everything"))["unr"].status == "unresolved"   # in false_claims: first match wins


def test_an_anchored_claim_comes_before_an_unanchored_one_whatever_the_mapping_order():
    c = CASES["order_by_first_anchor"]
    assert [x["claim"]["id"] for x in c["claims"]["claims"]] == ["z", "a", "y", "b", "c"]
    assert [x.id for x in run("order_by_first_anchor").claims] == ["c", "b", "a", "z", "y"]
    k = kwargs(c)
    again = verify_payload(**{**k, "claims": dict(reversed(k["claims"].items()))})
    assert [x.id for x in again.claims] == ["c", "b", "a", "y", "z"]
    assert verify_payload(**{**k, "markdown": ""}).claims[0].id == "z"   # no anchor: the mapping's order


def test_step_id_is_set_only_on_a_tool_result_source():
    (s,) = run("source_rules").claims
    assert [(x.kind, x.step_id) for x in s.sources] == [
        ("artifact", None), ("artifact", None), ("tool_result", STEP), ("tool_result", STEP), ("artifact", None),
        ("evidence", None), ("evidence", None), ("evidence", None)]
    assert [x.call_seq for x in s.sources] == [None, None, 3, 3, None, None, None, None]
    (s,) = run("no_step_id_and_missing_keys").claims
    assert [x.step_id for x in s.sources] == [None, None, None]


def test_an_artifact_write_source_and_a_tool_result_source_get_no_value_though_values_holds_one():
    c = CASES["source_rules"]
    assert {(cid, ref) for cid, ref, _ in c["values"]} >= {("s", WRITTEN), ("s", TOOL), ("s", EV)}
    by_ref = {x.ref: x for x in run("source_rules").claims[0].sources}
    assert by_ref[WRITTEN].kind == "artifact" and by_ref[WRITTEN].sha256 == SHA_B and by_ref[WRITTEN].value is None
    assert by_ref[TOOL].sha256 == SHA_C and by_ref[TOOL].value is None
    assert [by_ref[r].value for r in (TOOL_AT, GONE, EV, EV_2, EV_GONE)] == [None] * 5
    assert by_ref[ART_G].value == "held for artifact"                    # the one computed artifact source


def test_an_evidence_source_with_a_problem_keeps_quote_none_and_only_evidence_gets_one():
    c = CASES["source_rules"]
    assert {(cid, ref) for cid, ref, _ in c["quotes"]} >= {("s", EV_GONE), ("s", ART_G), ("s", TOOL)}
    by_ref = {x.ref: x for x in run("source_rules").claims[0].sources}
    assert by_ref[EV_GONE].kind == "evidence" and by_ref[EV_GONE].quote is None
    assert [by_ref[r].quote for r in (ART_G, WRITTEN, TOOL, TOOL_AT, GONE)] == [None] * 5
    assert by_ref[EV].quote == by_ref[EV_2].quote == "held for evidence"


def test_a_quote_is_normalised_then_cut_to_1000_characters():
    long, acute = run("quote_normalised_then_cut").claims
    quote = long.sources[0].quote
    assert len(F5_QUOTE) == 1500 and len(quote) == 1000 and quote == "क़" * 500      # F5: 3000 after NFC
    assert acute.sources[0].quote == "café"
    assert ReportVerify.model_validate_json(run("quote_normalised_then_cut").model_dump_json()).claims[0] == long


def test_a_quote_holding_a_lone_surrogate_gives_none_and_validates():
    result = run("quote_with_a_lone_surrogate")                          # C7: no raise
    assert "\ud800" in CASES["quote_with_a_lone_surrogate"]["quotes"][0][2]
    assert result.claims[0].status == "supported" and result.claims[0].sources[0].quote is None
    assert ReportVerify.model_validate_json(result.model_dump_json()) == result


def test_quotes_defaults_to_an_empty_read_only_mapping():
    k = kwargs(CASES["source_rules"])
    del k["quotes"], k["step_id"]
    (s,) = verify_payload(**k).claims
    assert [x.quote for x in s.sources] == [None] * 8 and [x.step_id for x in s.sources] == [None] * 8
    default = verify_payload.__kwdefaults__["quotes"]
    assert dict(default) == {}
    with pytest.raises(TypeError):
        default[("s", EV)] = "x"


def test_the_same_inputs_give_the_same_payload():
    for name in CASES:
        assert jcs(run(name).model_dump(mode="json")) == jcs(run(name).model_dump(mode="json"))


# --- rulings 8 and 11: the anchor pattern and the module layout ---------------------------------------------------------------


def test_the_anchor_pattern_is_built_from_the_plan_irs_name():
    assert isinstance(ANCHOR, re.Pattern) and ANCHOR.pattern == r"\[\^(" + ir.NAME[1:-1] + r")\]"
    assert ANCHOR.pattern == r"\[\^([a-z][a-z0-9_]*)\]"
    assert ANCHOR.findall("a[^g] b[^ci_2] [^G] [^1a] [^] [ ^g] [^a-b] [^g](x)") == ["g", "ci_2", "g"]


def test_the_package_re_exports_verifys_names_only():
    assert sorted(verify.__all__) == ["ANCHOR", "ReportVerify", "TapClaim", "TapSource", "verify_payload"]
    assert sorted(render.__all__) == sorted(verify.__all__)
    assert all(getattr(render, name) is getattr(verify, name) for name in verify.__all__)


def test_verify_imports_only_pydantic_and_the_four_modules_of_ruling_11():
    allowed = {"pydantic", "ds_agents.plan.ir", "ds_agents.plan.canonical", "ds_agents.checks.models", "ds_agents.checks.claims"}
    found = set()
    for path in (Path(verify.__file__), Path(render.__file__)):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                found |= {a.name for a in node.names}
            elif isinstance(node, ast.ImportFrom):
                found.add("." * node.level + (node.module or ""))
    third_party = {m for m in found if m.split(".")[0] not in sys.stdlib_module_names}
    assert third_party <= allowed | {"ds_agents.render.verify"}, third_party
    assert (Path(verify.__file__).read_text(encoding="utf-8").split('"""')[1]).startswith("The grounding payload")


def test_a_fresh_interpreter_that_imports_verify_loads_no_renderer():
    """Ruling 11: a critic import (M5-4) never loads xhtml2pdf, reportlab or Pillow, nor the two renderer modules."""
    src = str(Path(ds_agents.__file__).resolve().parents[1])
    code = ("import json, sys\nimport ds_agents.render.verify\n"
            "roots = ('xhtml2pdf', 'reportlab', 'PIL')\n"
            "print(json.dumps(sorted(m for m in sys.modules if m.split('.')[0] in roots or "
            "m in ('ds_agents.render.markup', 'ds_agents.render.pdf'))))\n")
    env = {**os.environ, "PYTHONPATH": src, "PYTHONDONTWRITEBYTECODE": "1"}
    done = subprocess.run([sys.executable, "-B", "-c", code], env=env, capture_output=True, text=True, timeout=120, check=False)
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == []
